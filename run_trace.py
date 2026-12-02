import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from uuid import uuid4


TRACE_DIR = Path(__file__).resolve().with_name("traces")

# Gemini 3.1 Flash-Lite standard text pricing in USD per million tokens.
INPUT_PRICE = 0.25
OUTPUT_PRICE = 1.50


@contextmanager
def record_run(ticket_id, model, settings):
    started = perf_counter()
    trace = {
        "run_id": uuid4().hex,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "ticket_id": ticket_id,
        "model": model,
        "settings": settings,
        "iterations": [],
        "total_tokens": 0,
        "stop_reason": "interrupted",
    }

    try:
        yield trace
    except Exception as error:
        trace["stop_reason"] = "error"
        trace["error_type"] = type(error).__name__
        raise
    finally:
        trace["duration_seconds"] = round(perf_counter() - started, 3)
        input_tokens = sum(step["input_tokens"] for step in trace["iterations"])
        output_tokens = sum(step["output_tokens"] for step in trace["iterations"])
        trace["estimated_standard_cost_usd"] = round(
            (input_tokens * INPUT_PRICE + output_tokens * OUTPUT_PRICE) / 1_000_000,
            8,
        )

        TRACE_DIR.mkdir(exist_ok=True)
        path = TRACE_DIR / f"{trace['run_id']}.json"
        path.write_text(json.dumps(trace, indent=2) + "\n", encoding="utf-8")
        print(f"Trace saved to {path}")


@contextmanager
def record_iteration(trace, number, messages):
    started = perf_counter()
    step = {
        "number": number,
        "tools": [],
        "input_tokens": 0,
        "output_tokens": 0,
        "tokens_used": 0,
    }
    trace["iterations"].append(step)

    try:
        yield step
    finally:
        step["elapsed_seconds"] = round(perf_counter() - started, 3)
        step["message_count"] = len(messages)
        step["cumulative_tokens"] = trace["total_tokens"]
        print(
            f"Iteration {number} | messages={len(messages)} "
            f"| tokens={trace['total_tokens']}"
        )