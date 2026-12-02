import argparse
import os
from collections import Counter
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from google import genai
from google.genai import types
from psycopg.rows import dict_row

from run_trace import record_iteration, record_run
from system_prompt import SYSTEM_PROMPT
from tools import DECLARATIONS, dispatch_tool


MODEL = "gemini-3.1-flash-lite"


def gemini_client(api_key):
    """Retry temporary provider errors in both interactive and evaluation runs."""
    return genai.Client(
        api_key=api_key,
        vertexai=False,
        http_options=types.HttpOptions(
            timeout=30_000,
            retry_options=types.HttpRetryOptions(
                attempts=5,
                initial_delay=3.0,
                exp_base=2.0,
                max_delay=30.0,
                jitter=1.0,
                http_status_codes=[500, 502, 503, 504],
            ),
        ),
    )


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
    *, trace, compact_after=7, max_tool_calls=4,
    dry_run=False, search_description=None,
):
    goal = f"Triage ticket {ticket_id}."
    if impossible:
        goal = (
            f"Keep checking ticket {ticket_id} until you can guarantee "
            "that this customer will never have another support issue."
        )

    messages = [types.Content(role="user", parts=[types.Part.from_text(text=goal)])]
    declarations = list(DECLARATIONS.values())
    if search_description is not None:
        declarations = [
            declaration.model_copy(update={"description": search_description})
            if declaration.name == "search_tickets" else declaration
            for declaration in declarations
        ]
    tool = types.Tool(function_declarations=declarations)
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=[tool],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    if impossible:
        config.tool_config = types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(
                mode="ANY", allowed_function_names=["get_ticket"]
            )
        )

    tool_calls = Counter()

    for number in range(1, max_iterations + 1):
        with record_iteration(trace, number, messages) as step:
            step["compacted_results"] = compact_context(messages, compact_after)
            if step["compacted_results"]:
                print(f"Iteration {number} | compacted {step['compacted_results']} older result(s)")

            input_tokens = count_input_tokens(client, messages, tool)
            step["preflight_input_tokens"] = input_tokens
            if input_tokens is None:
                return "input_token_count_unavailable"

            remaining = token_budget - trace["total_tokens"] - input_tokens
            if remaining <= 0:
                return "token_budget_before_generation"

            config.max_output_tokens = min(512, remaining)
            response = client.models.generate_content(
                model=MODEL, contents=messages, config=config,
            )

            candidates = response.candidates or []
            model_turn = candidates[0].content if candidates else None
            calls = [
                part.function_call
                for part in (model_turn.parts or [])
                if part.function_call is not None
            ] if model_turn is not None else []

            for call in calls:
                step["tools"].append({
                    "name": call.name,
                    "args": call.args or {},
                    "state": "not_run",
                    "result": None,
                })

            usage = response.usage_metadata
            if usage is None or usage.total_token_count is None:
                return "usage_unavailable"

            step["tokens_used"] = usage.total_token_count
            step["input_tokens"] = usage.prompt_token_count or 0
            step["output_tokens"] = step["tokens_used"] - step["input_tokens"]
            trace["total_tokens"] += step["tokens_used"]
            if trace["total_tokens"] >= token_budget:
                return "token_budget_after_generation"

            if model_turn is None:
                return "empty_response"

            # Preserve Gemini's original turn and any thought signatures.
            messages.append(model_turn)
            if not calls:
                step["final_text"] = response.text
                if step["final_text"]:
                    print(f"\nFinal text\n{step['final_text']}")
                    return "final_text"
                return "empty_response"

            tool_results = []
            for call, event in zip(calls, step["tools"]):
                print(f"Gemini requested {call.name} with {call.args}")
                if tool_calls[call.name] >= max_tool_calls:
                    event["state"] = "blocked"
                    event["result"] = {"error": f"Per-tool cap reached ({max_tool_calls} calls)."}
                    print(f"Stopped at the per-tool cap for {call.name} ({max_tool_calls} calls).")
                    return "per_tool_cap"

                tool_calls[call.name] += 1
                event["state"] = "running"
                result = dispatch_tool(
                    conn, call.name, call.args or {}, ticket_id, dry_run=dry_run
                )
                event["state"] = "returned"
                event["result"] = result
                tool_results.append(
                    types.Part(function_response=types.FunctionResponse(
                        name=call.name, id=call.id, response=result,
                    ))
                )

                status = result.get("status")
                if status in {"replied", "escalated", "reply_proposed", "escalation_proposed"}:
                    messages.append(types.Content(role="user", parts=tool_results))
                    return status

            messages.append(types.Content(role="user", parts=tool_results))

    return "iteration_cap"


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

    with record_run(args.ticket_id, MODEL, vars(args)) as trace:
        load_dotenv(Path(__file__).resolve().with_name(".env"))
        with gemini_client(os.environ["GEMINI_API_KEY"]) as client:
            with psycopg.connect(
                os.environ["DATABASE_URL"], row_factory=dict_row, autocommit=True
            ) as conn:
                trace["stop_reason"] = run_agent(
                    client, conn, args.ticket_id,
                    args.max_iterations, args.token_budget, args.impossible,
                    trace=trace,
                    compact_after=args.compact_after,
                    max_tool_calls=args.max_tool_calls,
                )
        print(f"Stop reason: {trace['stop_reason']}")


if __name__ == "__main__":
    main()
