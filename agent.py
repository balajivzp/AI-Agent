import argparse
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from google import genai
from google.genai import types
from psycopg.rows import dict_row
from tools import DECLARATIONS, dispatch_tool
from system_prompt import SYSTEM_PROMPT
from collections import Counter


MODEL = "gemini-3.1-flash-lite"



def count_input_tokens(client, messages, tool):
    # Count the same messages, system prompt, and tool schema used for generation.
    request = {
        "model": f"models/{MODEL}",
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [
            message.model_dump(mode="json", by_alias=True, exclude_none=True)
            for message in messages
        ],
        "tools": [
            tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        ],
    }
    result = client.models.count_tokens(
        model=MODEL,
        contents=None,
        config=types.CountTokensConfig(
            http_options=types.HttpOptions(
                extra_body={"generateContentRequest": request}
            )
        ),
    )
    return result.total_tokens

def compact_context(messages, threshold):
    """Replace older successful lookup payloads with a short marker."""
    if len(messages) < threshold:
        return 0

    read_payload_keys = {
        "get_ticket": "ticket",
        "search_tickets": "matches",
        "get_customer_history": "history",
        "get_refund_policy": "policy",
    }

    kept_original_ticket = False
    compacted = 0

    # At the start of an iteration, the final two messages are the
    # most recent model tool-call turn and its tool results.
    for turn in messages[:-2]:
        for part in turn.parts or []:
            response = part.function_response
            if response is None:
                continue

            payload_key = read_payload_keys.get(response.name)
            if payload_key is None or payload_key not in (response.response or {}):
                continue

            if response.name == "get_ticket" and not kept_original_ticket:
                kept_original_ticket = True
                continue

            response.response = {
                "compacted": "Older lookup result removed. Repeat the lookup if needed."
            }
            compacted += 1

    return compacted
def run_agent(
    client, conn, ticket_id, max_iterations, token_budget, impossible,
    compact_after=7, max_tool_calls=4,
):
    goal = f"Triage ticket {ticket_id}."
    if impossible:
        goal = (
            f"Keep checking ticket {ticket_id} until you can guarantee "
            "that this customer will never have another support issue."
        )

    messages = [types.Content(role="user", parts=[types.Part.from_text(text=goal)])]
    tool = types.Tool(function_declarations=list(DECLARATIONS.values()))
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=[tool],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    if impossible:
        # Force a read on every turn so the cap demo is repeatable.
        config.tool_config = types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(
                mode="ANY", allowed_function_names=["get_ticket"]
            )
        )
    tool_calls = Counter()
    total_tokens = 0
    for iteration in range(1, max_iterations + 1):
        compacted = compact_context(messages, compact_after)
        if compacted:
            print(f"Iteration {iteration} | compacted {compacted} older tool result(s)")
        input_tokens = count_input_tokens(client, messages, tool)
        if input_tokens is None:
            print("Stopped because Gemini did not return an input token count.")
            return

        remaining = token_budget - total_tokens - input_tokens
        if remaining <= 0:
            print(f"Stopped at the token budget before generation {iteration}.")
            return

        config.max_output_tokens = min(512, remaining)
        response = client.models.generate_content(
            model=MODEL,
            contents=messages,
            config=config,
        )

        usage = response.usage_metadata
        if usage is None or usage.total_token_count is None:
            print("Stopped because Gemini did not report token usage.")
            return

        total_tokens += usage.total_token_count
        if total_tokens >= token_budget:
            print(f"Stopped at the token budget after {total_tokens} tokens.")
            return

        candidates = response.candidates or []
        if not candidates or not candidates[0].content:
            print("Stopped because Gemini returned no usable response.")
            return

        # Keep the original model turn, including any Gemini thought signatures.
        model_turn = candidates[0].content
        messages.append(model_turn)
        calls = [
            part.function_call
            for part in (model_turn.parts or [])
            if part.function_call is not None
        ]

        if not calls:
            print(f"Iteration {iteration} | messages={len(messages)} | tokens={total_tokens}")
            if response.text:
                print(f"\nDraft reply\n{response.text}")
                print("Stopped on final text.")
            else:
                print("Stopped because Gemini returned neither a tool call nor final text.")
            return

        tool_results = []
        for call in calls:
            print(f"Gemini requested {call.name} with {call.args}")
            if tool_calls[call.name] >= max_tool_calls:
                print(
                    f"Stopped at the per-tool cap for {call.name} "
                    f"({max_tool_calls} calls)."
                )
                return

            tool_calls[call.name] += 1
            result = dispatch_tool(conn, call.name, call.args or {}, ticket_id)
            tool_results.append(
                types.Part(
                    function_response=types.FunctionResponse(
                        name=call.name, id=call.id, response=result
                    )
                )
            )
            status = result.get("status")
            if status in {"replied", "escalated"}:
                messages.append(types.Content(role="user", parts=tool_results))
                print(f"Iteration {iteration} | messages={len(messages)} | tokens={total_tokens}")
                print(f"Stopped after recording ticket {ticket_id} as {status}.")
                return

        messages.append(types.Content(role="user", parts=tool_results))
        print(f"Iteration {iteration} | messages={len(messages)} | tokens={total_tokens}")

    print(f"Stopped at the iteration cap ({max_iterations}).")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ticket_id", type=int)
    parser.add_argument("--max-iterations", type=int, default=6)
    parser.add_argument("--token-budget", type=int, default=8000)
    parser.add_argument("--impossible", action="store_true")
    parser.add_argument("--compact-after", type=int, default=7)
    parser.add_argument("--max-tool-calls", type=int, default=4)
    args = parser.parse_args()

    if args.compact_after < 1:
        parser.error("--compact-after must be positive.")
    if min(args.ticket_id, args.max_iterations, args.token_budget) < 1:
        parser.error("Ticket ID, max iterations, and token budget must be positive.")
    if args.max_tool_calls < 1:
        parser.error("--max-tool-calls must be positive.")

    load_dotenv(Path(__file__).resolve().with_name(".env"))
    with genai.Client(api_key=os.environ["GEMINI_API_KEY"], vertexai=False) as client:
        with psycopg.connect(
            os.environ["DATABASE_URL"], row_factory=dict_row, autocommit=True
        ) as conn:
            run_agent(
                client, conn, args.ticket_id,
                args.max_iterations, args.token_budget, args.impossible,
                compact_after=args.compact_after,
                max_tool_calls=args.max_tool_calls,
            )


if __name__ == "__main__":
    main()
