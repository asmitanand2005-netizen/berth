# Blocked: the CPU fallback missed its limit

**One task is blocked: the claim that the fallback's p95 time to first token is under 2 s.**
The rest of the M5 preparation is finished.

## What happened

Qwen3-0.6B, 2 CPUs, 2 requests at once, 256-token prompts, limit 2 s:

| Run (2026-12-25, UTC) | Answered | p50 | p95 | Max | Result |
| --- | --- | ---: | ---: | ---: | --- |
| [05:43](bench/results/2026-12-25T0543-c72546b-fallback.json) | 200 of 200 | 1.25 s | 1.93 s | 2.19 s | passed |
| [09:55](bench/results/2026-12-25T0955-9701768-fallback.json) | 200 of 200 | 1.06 s | 1.93 s | 2.02 s | passed |
| [12:09](bench/results/2026-12-25T120923-fallback-256/summary.json) | 178 of 178 | 1.68 s | **2.12 s** | 2.25 s | **failed** |

The last run had 200 requests planned. It stopped early because it could no longer pass.

## What I checked

- **The time was lost inside llama.cpp.** Its own log shows a prompt p95 of 1.20 s, against
  1.03 s at 09:55. The median did not change (0.92 s). It was the same process on the same CPU.
- **No sign that my new code causes it.** Eight short runs, one thing swapped at a time:
  p95 was 1.80 to 1.82 s with the old and the new benchmark code, 1.81 and 1.85 s with the old
  router, 1.80 and 1.81 s with the new one.
  [Data](bench/results/2026-12-25T122848-fallback-diagnosis/README.md)
- **The p50 says little here.** Requests fall into a fast group (about 0.9 s) and a slow one
  (about 1.7 s) of similar size, so the median jumps between them.
- **llama.cpp got less CPU in the failed run:** 1.93 CPUs, against 1.96 at 09:55 and 1.98 to
  1.99 in the short runs.
- **Not proven:** what took that CPU. Kubernetes, the editor and the monitoring share these
  4 CPUs, which are 2 physical cores.

So the setup is close enough to the limit that ordinary activity on the machine decides
whether it passes. The short runs do not cancel the failed one, and I did not repeat the full
run to get a better number.

## What the owner has to decide

| Option | For | Against |
| --- | --- | --- |
| **A. One request at a time on CPU** (recommended) | Two prompts no longer compete, which is what makes the slow ones slow | Half the capacity, more 503s. PLAN.md and the router change |
| B. 3 CPUs for llama.cpp | Keeps two at once | 3 CPUs did not help with 4 at once, and leaves about 0.25 CPU for vLLM while it loads |
| C. Keep it, decide with the T4 machine's own run | That run is the first M5 step anyway, and its CPU may differ | If it passes narrowly there, the same problem remains |
| D. Publish the measured number instead of "under 2 s" | Honest and needs no new design | Gives up the limit in PLAN.md |

A needs a full run (200 requests, about 2 pieces) before it can be claimed. None of these is
built.

Test for A: `make bench-fallback ARGS="--runs 0.6B:2:1"`
