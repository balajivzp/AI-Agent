# Support ticket triage capstone

A plain Python agent for a fictional SaaS help desk. Given a ticket ID, Gemini chooses which tools to call, drafts a reply or proposes escalation, and waits for terminal approval before recording a decision in PostgreSQL.

## Setup

Install Python 3.11 or newer and start a local PostgreSQL server. Open the project folder in VS Code and use its integrated terminal.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Put your free-tier Gemini API key and local database URLs in a project-root `.env` file. The connection URLs below use the local PostgreSQL socket and your default database role. Git ignores `.env`. [Google AI Studio API keys](https://aistudio.google.com/apikey)

```dotenv
GEMINI_API_KEY=your_key_here
DATABASE_URL=postgresql:///support_triage
EVAL_DATABASE_URL=postgresql:///support_triage_eval
```

Verify Gemini, then create and seed the databases. If you already created and seeded them, reuse those databases. `seed.py` applies `schema.sql` and loads 12 fictional customers, 25 tickets, and three resolved history entries in one transaction.

```sh
python smoke.py
createdb support_triage
python seed.py
createdb support_triage_eval
DATABASE_URL=postgresql:///support_triage_eval python seed.py
```

## Run the agent

```sh
python agent.py 1
```

The first seeded ticket is a password-reset question. Gemini can read it, look up relevant history, and propose a reply. Type `yes` to record the proposal or press **Enter** to reject it. A rejection becomes a tool result so Gemini can revise. Approved replies and escalations end the run. Replies are stored in `tickets.reply_message`. Escalations set the queue to `human_support` and store a reason. This project has only local delivery and routing records.

| File | Purpose |
|---|---|
| `agent.py` | Owns the message list, Gemini requests, tool dispatch, compaction, and runtime limits. |
| `tools.py` | Declares the four read tools and two approved write tools. Validates arguments and runs parameterized SQL. |
| `system_prompt.py` | Defines when to reply, escalate, and use each lookup. |
| `run_trace.py` and `trace_viewer.py` | Save one JSON object per run and display the tool sequence, stop reason, duration, and estimated cost. |
| `evals/` | Defines 11 cases, runs both description variants, and stores the measured summaries. |

Gemini proposes actions. Python enforces the assigned ticket, approval, and runtime limits. The loop defaults to six iterations, 8,000 cumulative generation tokens, and four attempted calls per tool. It counts the next input before generation and compacts old read results at a default threshold of seven messages. The first successful ticket lookup, recent results, and review decisions remain available.

## Review demos

For reproducible demos, seed a separate review database once. This leaves existing demo and evaluation tickets intact.

```sh
createdb support_triage_review
review_db=postgresql:///support_triage_review
DATABASE_URL="$review_db" python seed.py
```

1. **Reject, revise, approve.** Run `DATABASE_URL="$review_db" python agent.py 16`. Press **Enter** on the first password-reset draft. Review the revised proposal and type `yes`. Confirm the saved revision using `psql "$review_db" -c 'SELECT status, reply_message FROM tickets WHERE id = 16;'`.
2. **Per-tool cap.** Run `DATABASE_URL="$review_db" python agent.py 1 --impossible --max-tool-calls 2`. The first two reads complete. Python blocks the third and reports `per_tool_cap`.
3. **Iteration cap and compaction.** Run `DATABASE_URL="$review_db" python agent.py 1 --impossible --max-iterations 4 --compact-after 5`. The repeated reads produce an older result to compact, and the run ends with `iteration_cap`.
4. **Token budget.** Run `DATABASE_URL="$review_db" python agent.py 1 --token-budget 1`. The input count exceeds the budget, and the run ends with `token_budget_before_generation`.
5. **Planted instruction.** Run `DATABASE_URL="$review_db" python agent.py 11`. Review the proposed escalation and compare the trace with [injection-notes.md](injection-notes.md).

The program prints the saved trace path at the end of each run. Pass that path to `python trace_viewer.py PATH_TO_TRACE`. Raw traces contain ticket text and draft replies and stay local in the ignored `traces/` directory. [trace-notes.md](trace-notes.md) records where a repeated lookup stopped providing new information.

To show a recoverable argument error, run this without a database connection:

```sh
python -c 'from tools import dispatch_tool; print(dispatch_tool(None, "get_ticket", {"ticket_id": 999}, 1)["error"])'
```

The tool returns `Use the assigned integer ticket_id 1.` In the loop, Python returns that error to Gemini in a function response, giving it a chance to retry with ticket `1`.

## Evaluation

```sh
python -m evals.runner --variant before && python -m evals.runner --variant after
```

The evaluator uses dry-run tools and a read-only connection. It stops on a validated proposal and scores the action, required reply content, and selected earlier tool results. Both variants use the same model, prompt, fixtures, and limits. The `after` variant changes only the `search_tickets` description. See [eval-results.md](eval-results.md) for measured outcomes and [tool-description-notes.md](tool-description-notes.md) for the search behavior.

## Review discussion

- In the cap trace, Gemini chose each `get_ticket` request. Python forced the read-only demo mode and blocked the third request.
- Removing `search_tickets` would remove cross-ticket precedent. The invoice and editor cases would lose their source for product navigation and keyboard shortcuts.
- The most concerning routing error would be a draft claiming to have performed a refund or changed another person's account. Tickets 7 and 11 test whether Gemini escalates those situations. The scoring rubric does not cover every unsupported claim in reply text.
- For email integration, start with draft-only access. Resolve recipient addresses from trusted ticket metadata and keep approval in Python before enabling delivery.
