# M6 runbook, Part B (T4)

**The owner switches the machine by hand. Hard stop: 3 hours after the switch.** What is measured,
and by which rules, is in [bench/M6_PLAN.md](../bench/M6_PLAN.md). The system is measured as it is:
no setting, limit or script changes during the session.

One call runs one piece of at most 8 minutes and pushes it. *Repeat* means: the same command again
until it prints `PASSED` or `FAILED`. A failed piece stays, it is not run again for a better number.

| Step | Command | Expected | Stop rule |
| --- | --- | ---: | --- |
| 1 | `{ date -u; lscpu; nproc; free -h; nvidia-smi; } 2>&1 \| tee docs/verification/M6-B-machine.txt` | 2 min | not a Tesla T4: stop |
| 2 | `UNTIL=cluster make studio-up`, `UNTIL=images make studio-up`, `make studio-up`, saved in `docs/verification/M6-B-studio-up.txt` | 16 min | images over 20 min: stop |
| 3 | `make test-live` | 1 min | fails: stop |
| 4 | `make bench-cold ARGS="--count 5"` *(repeat, 10 calls)* | 28 min | two failed starts: stop, save the vLLM log |
| 5 | `make bench-throughput` *(repeat, 20 or 21 calls)* | 41 to 93 min | not started 80 min after the switch: ask the owner |
| 6 | Hours in `bench/GPU_LOG.md`, commit, push, check with `git log origin/main -1` | 5 min | |

Expected: **93 to 145 minutes**, about 1.6 to 2.4 hours, if nothing breaks. That fits in 3 hours. If something is unfinished
at 2 h 50 min, go to step 6.

Then switch back to CPU, and stop: Part C needs the owner's OK.

## Where the estimate comes from

- Step 2: 07:32:59 to 07:49:03 on 2026-12-28 (`docs/verification/M5-B-studio-up.txt`).
- Step 4: three starts took 15 min 8 s from the first request to the last answer
  (`bench/results/2026-12-25T183653-cold`), plus the quiet time before the first. About 5.5 minutes each.
- Step 5: one stream writes about 47 tokens/s and 16 together 168.5
  (`docs/verification/M6-numbers.md`). So 300 answers of 128 tokens take about 14 minutes at 1 client
  and between 4 and 14 at 2 and at 4. 1,000 answers at 8 take between 13 and 45. Together 34 to 86
  minutes, plus about 20 s for each of the 20 blocks for warm-up and saving. 8 clients at the speed of one
  is the worst case. The owner chose these sizes on 2026-12-28, before any T4 measurement of M6. 2, 4 and 8 clients have never been measured.

## Part C, a first estimate

It depends on what Part B shows and what the owner approves. Based on the saved T4 times of cold starts
(5.5 min each), `test-stop` (26 min) and a cycle with its drain (15 min). The quality test has never run
against vLLM: its 20 minutes are a guess.

| Use | T4 hours |
| --- | ---: |
| Each change tried: 5 starts, level 8, the live, stop and cycle tests | 1.4 to 1.9 |
| Final design: 20 cold starts | 1.8 |
| Final design: throughput, fallback (25 min), quality (about 20 min) | 1.4 to 2.3 |
| Each session: cluster rebuild and saving | 0.4 |

With three changes in two sessions: about 8.2 to 10.6 hours.

| | T4 hours | Credits at 0.55 an hour |
| --- | ---: | ---: |
| Part B, expected | 1.6 to 2.4 | 0.9 to 1.3 |
| Part B, hard stop | 3 | 1.7 |
| Part C, three changes | 8.2 to 10.6 | 4.5 to 5.8 |
| **M6, expected** | **9.8 to 13.0** | **5.4 to 7.2** |

PLAN.md allows 27 hours. 0.55 is the owner's figure. Check it against the current price before the switch.
