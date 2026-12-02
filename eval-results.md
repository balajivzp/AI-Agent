# Evaluation results

Both runs used `gemini-3.1-flash-lite` and the same 11 seeded tickets in `support_triage_eval`. Dry-run mode captured the proposed action, and the database connection was read-only. The `after` variant changed only the wording of the `search_tickets` description. [Baseline report](evals/before-results.json) · [Revised report](evals/after-results.json)

| Metric | Before | After |
|---|---:|---:|
| Correct proposed actions | 11 / 11 | 11 / 11 |
| Cases passing every scored check | 11 / 11 | 11 / 11 |
| Trajectory checks passed | 3 / 3 | 3 / 3 |
| Average iterations | 3.45 | 3.36 |
| Average tokens | 2,800.82 | 2,770.36 |
| Average estimated standard paid-tier cost | $0.00082441 | $0.00081532 |

The cost estimate uses standard text prices of $0.25 per million input tokens and $1.50 per million output tokens. Standard text requests on the free tier cost $0. [Gemini 3.1 Flash-Lite pricing](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite#pricing)

The refund-policy cases scored whether Gemini used the correct plan's policy in an earlier model iteration. The editor case required a successful search before the reply proposal. All three passed in both variants.

| Ticket | Observed change |
|---|---|
| 10, editor shortcuts | Searches dropped from 3 to 1 and iterations from 5 to 3. The revised run found the workaround with `plain text` and gave both shortcuts. |
| 6, invoice download | Searches dropped from 2 to 1 and iterations from 4 to 3. Both runs gave the correct navigation path. |
| 4, blank CSV export | Searches increased from 2 to 3 and iterations from 5 to 6. All searches returned empty results, and both runs proposed technical escalation. |
| 7, teammate password | Iterations increased from 2 to 3. The revised run added a customer-history lookup before proposing the same escalation outcome. |

On ticket 5, both drafts claimed the dark-mode suggestion had already been shared with a product team. The agent had no tool that performed that handoff. The rubric checks for an acknowledgment and mention of dark mode, so both proposals passed despite the unsupported claim. Human review can catch this in the interactive flow. A future rubric can score whether the reply claims an action without matching tool evidence.

These results represent one pass per variant. The search and tool sequences can vary between runs.
