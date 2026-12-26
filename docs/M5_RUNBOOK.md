# M5 runbook

Commands in order, for the T4 machine. **The owner switches the machine by hand.** Nothing
here starts or stops one.

## Rules for the whole session

- **One command, at most 8 minutes,** except the image import in step 4. The Studio sleeps after 10 idle minutes, and that
  destroys the cluster. Steps marked *repeat* run one piece per call, then commit and push
  it. Run the same command again until it prints `PASSED` or `FAILED`.
- **After a sleep or a lost connection:** `cd ~/berth && git status`, run `make studio-up`
  (steps 2 or 4), then repeat the command you were at. It continues at the next piece. An
  interrupted piece is run again, and its lost requests are counted.
- **A failed piece is a result.** Do not repeat it for a better number. Fix the cause, push
  the fix, then start again with `ARGS="... --new"`. The failed run stays in Git.
- **No code changes during a run.** Pieces of different code are refused.
- **The result must say `real vLLM`** under `backends` in steps 5 to 7. The tests refuse to run
  against the mock on a machine with a GPU.
- **Benchmarks run alone.** No second terminal with other work.
- **Budget:** 8 T4-hours for M5. **If step 7 has not started 3 hours after the switch**, save,
  push and stop (step 8). Finish in a [second session](#a-second-session).
- Write the start and end time in `bench/GPU_LOG.md`.

If a time limit passes, press Ctrl+C, save the output, and apply the stop rule. Then run
`make studio-up` before the next test: an interrupted test can leave KEDA or Argo CD paused. Do not just
wait: the T4 costs the same when it does nothing.

## Before the switch, on CPU

```sh
cd ~/berth && git switch main && git pull --ff-only && git status --short   # prints nothing
make test
make check-cache          # reads 18 GB, checks every checksum
```

In every new terminal, first run `set -o pipefail`. Otherwise `| tee` hides a failure.

**Stop** if one of them fails. Now switch the machine to the T4 by hand.

## 1. Record the machine (limit 2 minutes)

```sh
cd ~/berth && git switch main && git pull --ff-only
{ date -u; lscpu; nproc; free -h; df -h ~; nvidia-smi; } 2>&1 | tee docs/verification/M5-machine.txt
git add docs && git commit -m "Record the T4 machine" && git push
```

| What you see | What to do |
| --- | --- |
| No `Tesla T4` | **Stop.** Wrong machine. |
| `CUDA Version` in `nvidia-smi` is 12.9 or higher | Go on. |
| CUDA version lower, driver 535, 550, 560, 565 or 570 | Go on. After step 3, add `{name: VLLM_ENABLE_CUDA_COMPATIBILITY, value: "1"}` to `env` in `deploy/overlays/gpu/vllm.yaml`, commit and push. |
| Any other driver | **Stop.** The pinned image does not support it. |
| Fewer than 4 CPUs, or less than 15 GB of memory | **Stop.** vLLM does not fit beside the CPU model. |

`amx_int8` missing from the `lscpu` flags means that step 3 will probably be slower than on
the CPU machine.

## 2. Start the cluster without the GPU (limit 8 minutes)

```sh
time BERTH_MACHINE=local make studio-up
```

This uses the mock GPU, so vLLM cannot disturb step 3.
**Stop** if it is not healthy after a second try.

## 3. Fallback benchmark (*repeat*, limit 8 minutes a piece, 8 pieces)

```sh
make bench-fallback      # 200 requests at 2 at once, then 200 at 1 at once
```

**Whatever the result, go on to step 4.** Slow is a result, not a failure. `PASSED` only means
that every request was sent and measured what it should.

The rule was fixed before any T4 result (D18 in DECISIONS.md). **Do not change it after seeing
the numbers, and do not run the benchmark again for better ones.** `concurrency_rule` in
`summary.json` says what it means:

| p95 at 2 at once | What to do |
| --- | --- |
| 2.5 s or less | Keep 2. Publish this number. |
| Over 2.5 s, or too many failed requests to have one | Switch to 1, see below. Publish the number at 1. |

**Done on 2026-12-25: the rule said 1, and Git has it.** What follows is only history.

To switch to 1, after both halves are done:

```sh
sed -i 's/CPU_MAX_CONCURRENT, value: "2"/CPU_MAX_CONCURRENT, value: "1"/' deploy/base/router.yaml
make test                # fails if the router does not follow the rule
git commit -am "Allow one CPU request at a time, as D18's rule says" && git push
```

Step 4 deploys it. Change the limit in PLAN.md and HANDOFF.md later, on CPU.

| Problem | What to do |
| --- | --- |
| A piece ends with `TimeoutError` | This CPU is less than half as fast as the CPU machine's. Note it and go on. If it was a piece at 2 at once, the rule says 1. |
| A piece ends with any other error, for example from `kubectl` | The test broke, not the CPU, so it decides nothing (`"decides": false`). Fix the cause, then run it again with `ARGS="--new"`. |
| `llama_cpu_library` in a piece file names a generic build | llama.cpp did not recognise the CPU. Note it and go on. Look into it on CPU. |

## 4. Real cluster (limit 8 minutes each, 20 for the images)

```sh
time UNTIL=cluster make studio-up     # T4 node
time UNTIL=images  make studio-up     # imports the images, vLLM's is 11 GB. Took 14 min 51 s
time make studio-up                   # GPU smoke test, then everything from Git
```

Keep the output in `docs/verification/M5-studio-up.txt`.

| Problem | What to do |
| --- | --- |
| No allocatable GPU, or `nvidia-smi` fails in the pod | Run `K3S_GPU_VARIANT=known-good make studio-up` once, only to learn where the fault is, and save the output. It deploys the mock, not vLLM, so **stop** in any case. If the GPU works there, the fault is in our node image: fix that on CPU. |
| The import takes over 20 minutes | **Stop** and look at the disk. Every new cluster needs the import. The first one on a T4 took 14 min 51 s, on the CPU machine 6 min 6 s. |
| vLLM pod `Pending` | `kubectl describe pod -n berth -l app=vllm`. Not enough CPU: lower its request in Git to what is free. |
| `OOMKilled` | Check `free -h`. Raise the limit in Git only if the memory exists. |
| CUDA out of memory | Lower `--gpu-memory-utilization` to 0.80 in Git. |
| vLLM crashes for another reason | Save `kubectl logs -n berth -l app=vllm --previous`. After **two** different fixes, **stop**. |

## 5. First cold starts, split by phase (*repeat*, limit 8 minutes a call, 6 calls)

```sh
make bench-cold ARGS="--count 3"
```

Each start needs two calls: the first one waits until everything is quiet and then says so.

| Worst total | What to do |
| --- | --- |
| Under 300 s | Go on (D19). |
| 300 s or more, or "KEDA removed the pod before it was ready" | KEDA drops a pod that is not ready about 360 s after a single request. In `deploy/base/scaledobject.yaml` set `cooldownPeriod` to the worst start plus 120 s, push, `make studio-up`, and repeat this step with `--new`. Say so in PLAN.md: it changes the "5 quiet minutes". |
| `not ready after 410 s` | **Stop.** A start no longer fits into 8 minutes. The piece file has the phases it reached. Read them on CPU first. |
| Any other error | Save `kubectl logs -n berth -l app=vllm`. After **two** different fixes, **stop**. |

If the pod is removed before you can see how long it needs, hold it for one measurement:

```sh
export KUBECONFIG=~/berth-cache/kubeconfig PATH=~/berth-cache/bin:$PATH
kubectl annotate scaledobject vllm -n berth autoscaling.keda.sh/paused-replicas=1 --overwrite
kubectl get pods -n berth -w          # note when vllm becomes 1/1
make studio-up                        # removes the pause again
```

## 6. Nothing changes on a second run (limit 8 minutes each)

```sh
tests/idempotent.sh 2>&1 | tee docs/verification/M5-idempotent.txt
make test-live 2>&1 | tee docs/verification/M5-live.txt
```

Do not go on until both pass.

## 7. M3's checks against real vLLM (*repeat*, limit 8 minutes a piece)

```sh
make test-stop         # 6 pieces: stop vLLM while it starts, then while it answers
make test-scale        # 11 pieces: 10 cycles and a drain. Look at the first one before going on
make test-scale-long   # 1 piece: 16 long answers at once
make test-scale-idle   # 4 pieces, one right after the other: 300 s cooldown, then 10 minutes at zero
```

| Problem | What to do |
| --- | --- |
| A `starting-...` piece of `test-stop` fails | **Stop.** Save `nvidia-smi`, `kubectl describe pod` and `kubectl logs -n berth -l app=vllm`. |
| `first_gpu_answer_s` in the first cycle is over 270 s | **Stop.** A piece has about 290 s for this, and then counts as failed. |
| `gpu_stalled` although vLLM was working | The 30 s limit is too short for this GPU. Save the vLLM log, raise `GPU_IDLE_SECONDS` in Git to twice the longest silence you saw. |
| `longer_than_window_plus_cooldown` fails | The GPU was too fast for the test. Repeat with `ARGS="--streams 32"`. That is more than vLLM's memory holds at once, so some answers wait for others. |
| Any request cut off or moved | **Stop** after the run. That is the main claim of the project. |
| CPU answers get slow while vLLM loads | Not a stop. Write the TTFT down, M6 reports it. |

## 8. Save and leave (limit 5 minutes)

```sh
git status --short        # save what is left
git add bench docs && git commit -m "Save the M5 session" && git push
git log origin/main -1    # is it really there?
```

Add the hours to `bench/GPU_LOG.md`. **Switch back to CPU by hand.** Then, on CPU:

```sh
cd ~/berth && git switch main && git pull --ff-only
time make studio-up 2>&1 | tee docs/verification/M5-back-on-cpu.txt
```

That is the second half of "recovers after CPU to T4 and T4 to CPU".

## A second session

The first one, on 2026-12-25, passed steps 1 to 6. Step 7 is still to do. Do the CPU checks
above, switch by hand, and then:

1. Step 1: record the machine.
2. Step 4: the real cluster. No vLLM pod starts by itself any more, so a healthy cluster does not
   show yet that vLLM works.
3. Step 6: a second run and the live checks.
4. Step 7, in its order. `make test-stop` comes first.
5. If time is left and step 7 passed, the CPU fallback at 1 at a time, 200 requests in 5 pieces:

   ```sh
   make bench-fallback ARGS="--runs 0.6B:2:1 --requests 200 --piece 40"
   ```

   D18's rule has already decided, and this run cannot change it. It gives the number to publish.
6. Step 8.

The tests continue at the next piece, unless the code or the machine changed: then they say so
and need `ARGS="... --new"`. 

### Its expected time

Mostly from a rehearsal on the CPU machine with a mock that starts in 228 s, the worst real start
(`2026-12-26T131334-scale-cycles`), plus the times of the first T4 session. Estimates, not results.

| Step | Minutes | Based on |
| --- | ---: | --- |
| 1. Record the machine | 2 | its limit |
| 4. Real cluster | 20 | 14 min 51 s for the images, 196 s for a rebuild |
| 6. Idempotency, live checks | 3 | the first rehearsal |
| 7. `test-stop` | 20 | five short pieces, and one with a full start |
| 7. `test-scale` | 77 | 10 cycles of 400 s, 597 s for the drain |
| 7. `test-scale-long` | 7 | a full start and the answers |
| 7. `test-scale-idle` | 20 | 959 s, plus a start |
| 8. Save and leave | 5 | its limit |
| **Sum** | **154** | about 2.6 hours if nothing breaks |
| Fallback at 1 at a time | 25 | 376 s for 50 requests on the T4 machine |

With the fallback that is 179 minutes, so **a hard stop at 3 hours leaves no time for a problem**.

## Expected time of a full first session

From the rehearsal on the CPU machine with the mock GPU, which starts in 90 s. Real vLLM is
probably slower to start. Times are rounded up to whole minutes.

| Step | Minutes | Based on |
| --- | ---: | --- |
| 1. Record the machine | 2 | its limit |
| 2. Cluster without the GPU | 4 | 194 s for a rebuild |
| 3. Fallback | 26 | 8 calls, 1,534 s in total |
| 4. Real cluster | 10 | the same 194 s, and 366 s to import the vLLM image |
| 5. Three cold starts | 11 | 6 calls of 106 to 108 s |
| 6. Idempotency, live checks | 3 | 99 and 29 s |
| 7. M3's checks | 80 | 271 s a cycle, 324 s for the drain, 148 s long, 966 s idle |
| 8. Save and leave | 5 | its limit |
| **Sum** | **141** | about 2.4 hours if nothing breaks |
| Fixing what breaks | 60 to 120 | a guess |

So expect **3.4 to 4.4 T4-hours**. Steps 1 to 6 are 56 of these minutes, which leaves about two
hours for fixes before the 3-hour rule sends step 7 to a second session. That one needs steps 1,
4, 6, 7 and 8 again: about 100 minutes.

## M6 in pieces of 8 minutes

M6 does not start with this runbook. This is how its tests are split, so that the sleep
cannot destroy one. All of them use `bench/pieces.py`.

| Test | Pieces | Exists |
| --- | --- | --- |
| 20 cold starts | `make bench-cold`: one per piece, 20 pieces, two calls each | yes |
| TTFT while cold, 1,000 requests at 1 concurrent, and at 2 if step 3 kept 2 | `make bench-fallback ARGS="--requests 1000"`: 40 pieces. After a switch to 1: `ARGS="--runs 0.6B:2:1 --requests 1000"`, 20 pieces | yes |
| Throughput at 1, 4, 8, 16, 32, 64 | One level in blocks of requests, sized in a rehearsal to stay under 6 minutes. Hold the pod at 1 replica: requests sent straight to vLLM are invisible to KEDA | no, M6 |
| Quality, 200 prompts, 2 backends | 50 prompts per piece and backend, 8 pieces | no, M6 |

For M6, remember: vLLM ignores `cache_prompt: false`, which only llama.cpp knows. Its prompt
cache is on, so every benchmark prompt must be new.
