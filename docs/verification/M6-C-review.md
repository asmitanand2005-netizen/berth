# Independent review of M6 part C, 2026-12-29

A reviewer with a fresh context, read-only, two passes: `0073bdb..73cfd9e` with the branches `m6-change-2` and
`m6-change-3`, then the fixes. `../REVIEW_RULES.md` did not exist. **No blocker in either pass.**

## Fixed

| Finding | Fix |
| --- | --- |
| `test-stop` stops a pod 120 s after its start and needs one that has not answered. With changes 2 and 3 a start may take only about 100 s (Part B's fastest: 201 s, minus about 54 s compile, 16 s measuring and up to 30 s of warm-up). The test would fail because the changes work | The last stop is at 95 s. All old checks and limits stay. New check: the pod must hold GPU memory by then |
| The runbook did not say how to judge or revert a change. `PASSED` does not apply the keep rules, and a plain `git revert` of a merge fails | A table of the keep rules with their baselines, and the exact command, rehearsed in a clone |
| `bench-cold --fill` could pass although no start loaded the cache | The run fails then. The runbook names the field to read after `start-1` |
| No saved `make test` | `M6-C-make-test.txt` |
| D24 gave the whole compile stage as the saving, and did not mention a file that only grows or a kill for memory | D24 corrected |
| Second pass: the rule for change 1 could accept a run with missing requests | The runbook asks for `PASSED` and 1,000 requests |

## Left as they are

Both are older than part C.

- A DNS lookup that hangs can also hold up the CPU fallback, because lookups share one thread pool. In the
  reviewer's simulation 8 lookups of the CPU server timed out, with the old router as well.
- If a client leaves in the same moment in which the GPU's response arrives, that response may not be closed. Read
  in the source, not reproduced.

## Known risks

- 95 s is only about 5 s before the fastest start that is thought possible. If a pod has answered by then, the test
  fails, as it should. Look at the start time first.
- With a loaded cache, no fixed moment tests a stop while compiling. In step 4 of the session, before change 2, it does.

## Only the T4 can show

Whether vLLM loads its cache, its size, the time saved, the memory peak against 7 GiB, and a start with the fixed
KV cache size.
