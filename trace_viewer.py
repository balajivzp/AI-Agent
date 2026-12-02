import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Show one agent run as a tree.")
    parser.add_argument("trace_file", type=Path)
    args = parser.parse_args()
    trace = json.loads(args.trace_file.read_text(encoding="utf-8"))

    print(f"Run {trace['run_id']} | ticket {trace['ticket_id']} | {trace['model']}")
    for step in trace["iterations"]:
        print(
            f"├─ Iteration {step['number']} | {step['elapsed_seconds']:.3f}s "
            f"| {step['tokens_used']} tokens | {step['message_count']} messages "
            f"| compacted {step.get('compacted_results', 0)}"
        )
        for event in step["tools"]:
            print(f"│  ├─ {event['name']} {json.dumps(event['args'])} [{event['state']}]")
            print(f"│  │  └─ {json.dumps(event['result'])}")
        if step.get("final_text"):
            print(f"│  └─ Final text: {json.dumps(step['final_text'])}")

    print(f"├─ Stop: {trace['stop_reason']}")
    if trace.get("error_type"):
        print(f"├─ Error type: {trace['error_type']}")
    print(
        f"└─ {trace['duration_seconds']:.3f}s | {trace['total_tokens']} tokens "
        f"| estimated standard cost ${trace['estimated_standard_cost_usd']:.6f}"
    )


if __name__ == "__main__":
    main()