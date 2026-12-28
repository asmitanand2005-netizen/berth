# Nothing is blocked

**Solved on 2026-12-25 by the owner's decision, D18 in DECISIONS.md.** The CPU fallback had
missed its 2 s limit. The limit is gone, and the number to publish comes from the T4 machine. There,
D18's rule set the router to 1 request at a time.

## What had happened

Qwen3-0.6B, 2 CPUs, 2 requests at once, 256-token prompts, on the CPU machine:

| Run (2026-12-25, UTC) | Answered | p50 | p95 | Max |
| --- | --- | ---: | ---: | ---: |
| [05:43](bench/results/2026-12-25T0543-c72546b-fallback.json) | 200 of 200 | 1.25 s | 1.93 s | 2.19 s |
| [09:55](bench/results/2026-12-25T0955-9701768-fallback.json) | 200 of 200 | 1.06 s | 1.93 s | 2.02 s |
| [12:09](bench/results/2026-12-25T120923-fallback-256/summary.json) | 178 of 178, stopped early | 1.68 s | 2.12 s | 2.25 s |

## What is known about the cause

- The time was lost inside llama.cpp: its own prompt p95 was 1.20 s, against 1.03 s at 09:55.
  The median did not change (0.92 s).
- It got less CPU in the slow run: 1.93 CPUs, against 1.96 at 09:55. What took it is not proven.
- There was no sign that new code caused it. Eight short runs, one thing swapped at a time, had
  p95s of 1.80 to 1.85 s. [Data](bench/results/2026-12-25T122848-fallback-diagnosis/README.md)
- Requests fall into a fast group (about 0.9 s) and a slow one (about 1.7 s) of similar size, so
  the median jumps between them and says little.
