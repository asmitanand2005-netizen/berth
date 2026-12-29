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

## Part C

**The owner switches the machine by hand, and switches back as soon as a session is done.** In Part B the T4 was
idle for about 4.9 of its 6.5 hours. Changes 2 and 3 wait on the branches `m6-change-2` and `m6-change-3`, so
that `main` has only what has been measured or is being measured. The rules are in
[bench/M6_PLAN.md](../bench/M6_PLAN.md), section 5.

### Session 1: the three changes, one at a time. Hard stop 5.5 hours after the switch

| Step | Command | Expected | Stop rule |
| --- | --- | ---: | --- |
| 1 | `{ date -u; lscpu; nproc; free -h; nvidia-smi; } 2>&1 \| tee docs/verification/M6-C-machine.txt` | with 2 | not a Tesla T4: stop |
| 2 | `UNTIL=cluster make studio-up`, `UNTIL=images make studio-up`, `make studio-up`, `make test-live` | 20 to 35 min | images over 20 min, or a check fails: stop |
| 3 | **Change 1:** `make bench-throughput ARGS="--levels 8:1000:8"` *(repeat)* | 14 min | |
| 4 | `make test-stop` *(repeat)*, `make test-scale ARGS="--count 1"` *(repeat)* | 42 min | fails: stop, show the owner |
| 5 | **Change 2:** `git merge --no-edit m6-change-2 && git push && make studio-up` | 3 min | |
| 6 | `make bench-cold ARGS="--fill --count 5"` *(repeat)* | 33 min | `start-1` does not print `"compiled_model": "loaded"`, or two failed starts: stop |
| 7 | Steps 3 and 4 again, and `make test-live` | 57 min | |
| 8 | **Change 3:** `git merge --no-edit m6-change-3 && git push && make studio-up` | 3 min | |
| 9 | `make bench-cold ARGS="--count 5"` *(repeat)* | 27 min | out of GPU memory: revert, that is the result |
| 10 | Steps 3 and 4 again, and `make test-live` | 57 min | |
| 11 | Hours in `bench/GPU_LOG.md`, commit, push | 5 min | |

Expected: **4.4 to 4.6 hours.** A change that misses its rule is reverted in Git before the next one, and its
numbers stay. Not started with change 3 after 3.75 hours: go to step 11.

**`PASSED` does not mean "keep".** The scripts check that a run measured what it claims. These rules
(section 5 of the plan) are checked by hand in `summary.json`, before the next change:

| After step | Keep the change if | Compared with |
| --- | --- | --- |
| 3 | the run says `PASSED`, and level 8 has 1,000 `requests`, of which at most 10 are not `ok` | nothing |
| 6 | at least 4 of the 5 `every_total_s` are below 207.22 s, the fastest start before | `2026-12-28T124448-cold` |
| 7 | level 8: `output_tokens_per_s` at least 95% and `ttft_p99_s` at most 110%. A `null` p99 (more than 10 failures) misses this. Otherwise the owner decides | the run of step 3. Part B has no p99 at 8 clients |
| 9 | at least 4 of the 5 are below the fastest counted start before | the run of step 6, or Part B if change 2 was reverted |
| 10 | as after step 7 | the run of step 7, or of step 3 if change 2 was reverted |

Steps 4, 7 and 10 must also pass their tests. To revert change 2 or 3, right after it was measured (a merge
needs `-m 1`):

```
git revert -m 1 --no-edit "$(git log --first-parent --merges -1 --format=%H)" && git push && make studio-up
```

After change 2 is reverted, merging `m6-change-3` adds only the KV cache size.

The start before change 2 is the one of Part B. Its router was older, which matters for less than 2 s of a start.
After the fill, note the size in the line `saved ... bytes`: saving needs about twice that in memory.
In steps 6 and 9, look at `compiled_model`, `memory_peak_bytes`, `times_at_the_memory_limit` and
`killed_for_memory`.

### Session 2: the final design. Hard stop 4.5 hours after the switch

| Step | Command | Expected |
| --- | --- | ---: |
| 1 | As steps 1 and 2 above | 20 to 35 min |
| 2 | **Change 3, still open:** `make test-stop` *(repeat, all 6 pieces)* | 26 min |
| 3 | `make bench-cold ARGS="--count 20"` *(repeat)* | 109 min |
| 4 | `make bench-throughput` *(repeat)* | 31 min |
| 5 | `make bench-fallback` *(repeat)* | 22 min |
| 6 | `make bench-quality` *(repeat)* | 20 min, a guess: it has never run against vLLM |
| 7 | Hours, commit, push | 5 min |

Expected: **3.9 to 4.1 hours.**

Step 2 decides about change 3. In session 1 it failed at the stop at 95 s (D25), so the last stop is now at 70 s. It
starts a new run with all 6 pieces. The last one, `answering`, stops the pod during a running answer and must have
run, so repeat the command until it prints `PASSED` or `FAILED`, even if a `starting-...` piece fails. Only a pod that
is not gone after its stop ends it early. `PASSED`: change 3 is kept, go on. Anything else: stop before step 3 and
show the owner, because the 20 starts must run on the final design.

### Where the times come from

- Cluster: from the boot of the T4 to the first test, 20 min in M5's second session and 34 min in Part B.
- Measured on the T4: 5 cold starts 27.3 min, all throughput levels 30.6 min, `test-stop` 26.2 min, fallback 21.8 min.
- 8 clients alone: 8 blocks of about 65 s, plus about 5 min to wake the GPU. One cycle with its drain: about 15 min.
- Nothing is taken off for faster starts, because nobody has measured them yet.

| | T4 hours | Credits at 0.55 an hour (unverified) |
| --- | ---: | ---: |
| Session 1, as logged | 4.9 | 2.7 |
| Session 2, expected | 3.9 to 4.1 | 2.1 to 2.3 |
| **Part C** | **8.8 to 9.0** | **4.8 to 5.0** |
| M6 with the 6.5 hours of Part B | 15.3 to 15.5 of 27 | |
