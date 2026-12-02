# Trace analysis

I ran the read-only cap demo against ticket 1 to test how the loop behaves when Gemini is required to keep looking up the same ticket.

```zsh
python agent.py 1 --impossible --max-iterations 6 --max-tool-calls 2
```

The trace ID is `4b6203046c2042c7ab7ab086cb3e5cb8`.

| Iteration | Observed behavior |
|---|---|
| 1 | Gemini requested `get_ticket` for ticket 1. Python returned the assigned ticket. |
| 2 | Gemini requested `get_ticket` with the same ID. Python returned an identical result. |
| 3 | Gemini requested another lookup. Python marked it `blocked` and stopped with `per_tool_cap` before dispatch. |

**Iteration 2 was the first point where the run made no progress.** The second lookup added no information. The demo configuration deliberately forced Gemini to request `get_ticket` on each turn. Python set that constraint, enforced the two-call limit, and decided when the run ended. Gemini generated the individual tool requests.

The run took 24.316 seconds and used 2,391 tokens. The trace estimates a standard paid-tier cost of `$0.00065775`.

## First missed search in a normal run

In the baseline editor run `15a55385b43b44d995cde9880c3936ba`, the first detour was iteration 2. Gemini requested `search_tickets({"query": "paste plain text"})`, and PostgreSQL returned `{"matches": []}` because the stored text did not contain that contiguous phrase. The next phrase also missed. The shorter query `paste` found the resolution in iteration 4, and Gemini proposed the correct shortcuts in iteration 5.

## Approval rehearsal

The live Gemini run `62e0523a2acc42e08da54f65187b05e1` used synthetic ticket 16 and scripted terminal input for a repeatable rehearsal. Iteration 3 returned `rejected` for the first reply proposal. Iteration 5 proposed a different draft and returned `replied` after the scripted approval. A PostgreSQL query inside the test transaction verified the revised text was saved. The transaction was rolled back, and the ticket was verified open afterward.

## Invalid ticket ID recovery

An offline rehearsal scripted three model responses for assigned ticket 1. The first asked for ticket 999. Python returned the string `Use the assigned integer ticket_id 1.` in the tool result and skipped the SQL lookup. The next scripted request used ticket 1. Python returned that ticket, and the third response ended the run on final text. This verified that the loop passes tool errors back in the conversation.
