# Check of every number in the docs, 2026-12-28

Checked: PLAN, STATUS, HANDOFF, DECISIONS, BLOCKED, CLAUDE, `bench/GPU_LOG.md`, `docs/M5_RUNBOOK.md`,
`images/NOTES.md` and the README of the fallback diagnosis. Percentiles were computed again from the
raw requests, not copied from the summaries. Limits and settings (300 s cooldown, 512 tokens) are not
results and were only compared with the manifests.

**Result: every published benchmark figure matches its file.** What did not match, or had no file:

| Where | It said | Found | Now |
| --- | --- | --- | --- |
| BLOCKED | the project keeps 2 CPU requests at once | the limit is 1 since the first T4 session | fixed |
| HANDOFF | "Two failed runs are kept" | five more runs did not pass or were not finished | all listed |
| HANDOFF, STATUS | a stray `</think>`, not explained | explained, see below | fixed |
| STATUS | a rehearsed cycle takes about 400 s | 368 and 371 s (`2026-12-26T131334-scale-cycles`) | fixed |
| DECISIONS D6 | three hashes of Grafana renders | output was never saved | removed |
| DECISIONS D12 | the vLLM image never ran on a GPU | it has, since 2026-12-25 | fixed |
| DECISIONS D13 | both limits are guesses until M5 | still guesses, a freeze has not run with vLLM | fixed |
| DECISIONS D18 | no full fallback number at 1 at once | there is one since 2026-12-28 | added |
| PLAN | four fallback runs on the CPU machine | a fifth, with 4 slots: p95 1.78 s, 200 of 200 (`2026-12-24T1130`) | now says "with 2 slots" |
| M5 runbook | 194 s and 196 s for a rebuild | no saved output. Saved: 193 s (`M5-B-back-on-cpu.txt`) | replaced |
| M5 runbook | 597 s for the drain, 959 s for idle | call times were not saved | table removed, the session is over |

**No result file, kept, and why**

- 25 credits at about 0.55 an hour: from the owner. Not checked against a bill.
- T4 hours: machine clocks and commit times, marked "about".
- What the M5 session was expected to take: marked as estimates.

**The stray `</think>`.** Checked on the CPU machine through the router, with the GPU held at zero: the
question of the live checks, 60 tokens, seeds 0 to 29, all answers in `M6-think-tag.json`. With `ignore_eos` 2 of 30 answers contained the
tag, always after the finished answer. Without it 0 of 30 did. Only tests send `ignore_eos`.

**Two speeds of real vLLM that were in saved files but not in the docs.** One stream wrote 3,800 tokens
in 80.5 s, about 47 tokens/s (`2026-12-28T075011-scale-stop`). 16 streams together wrote 60,800 in
360.8 s, 168.5 tokens/s (`2026-12-28T092835-scale-long`). These are not the M6 throughput results.
