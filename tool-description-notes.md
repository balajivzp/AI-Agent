# Search tool description experiment

## Change under test

**Before**

> Search resolved support tickets using a short phrase. Category is optional.

**After**

> Search resolved support tickets using one distinctive keyword, such as editor or invoice. Multiword phrases must match literally. Category is optional.

PostgreSQL searches for a case-insensitive literal substring in the subject, body, and resolution text. The revised description explains what the query actually does and gives Gemini an example of a short search term.

## Observed behavior

On editor ticket 10, the baseline run, `15a55385b43b44d995cde9880c3936ba`, used three searches. `paste plain text` and `editor formatting` returned zero matches. `paste` found the workaround. The revised run, `5293da4f3a6f471d8e3e58d58bf25411`, found the same workaround with its first query, `plain text`, in iteration 2. Both reply proposals included the Windows and Mac shortcuts.

The successful revised query still used two words. The improvement in this run was an earlier literal match. On ticket 4, the revised variant added an unsuccessful search before escalating. The detailed comparison is in [eval-results.md](eval-results.md).
