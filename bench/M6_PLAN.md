# M6 measurement plan

Written on 2026-12-28, before any M6 measurement. **Metrics, sample sizes and rules do not change
after a result is seen.** A mistake found later is written down here with its date, and the old text
stays.

The old targets (35 s, 1.8 s, 180 tokens/s, 750 ms) are not pass rules. Whatever is measured is
published, also what got worse.

## Rules for every run

- Fixed plan in `run.json` before the first request, one piece of at most 8 minutes per call, and
  every request written down before it is sent (`bench/pieces.py`).
- A failed piece or request is a result. It is never repeated for a better number. A failed or
  refused request counts as infinitely slow in every percentile.
- Percentiles are nearest rank, over all requests of a level together, never averaged over pieces.
- Only runs with `"gpu": "real vLLM"` are published. Runs with the mock only test the scripts.
- "Passed" means that the run measured what it claims. It does not mean fast.

## 1. Cold start, by stage

| | |
| --- | --- |
| Metric | Seconds from sending one request with the GPU pod at zero until the GPU has answered a client, and the same split into stages |
| How | `make bench-cold`. Stages come from Kubernetes (whole seconds) and the timestamps of vLLM's log. A stage without its log lines is `null`, and what no stage covers is reported as `unattributed_s` |
| Also saved | CPU seconds used, memory peak, and seconds stalled on CPU, disk and memory, from the container's cgroup |
| Sample | Part B: 5 starts. Final design: 20 starts |
| Reported | Median and worst of the total and of each stage, and every single start |
| Failed starts | Have no total, so the median and worst are of the complete starts. The number of failed ones stands next to them |
| Passes if | Every start ended with a complete GPU answer, the CPU answered the first request, and no container restarted. Failed starts are listed and counted |
| Not included | Start of the Studio, the cluster and the image import. Image and weights are on the disk |

The first start after a rebuild may read weights from disk and later ones from memory. Starts are
numbered, so this stays visible.

## 2. Throughput and time to first token

| | |
| --- | --- |
| Metric | Output tokens per second of all clients together, and p50, p95, p99 and max time to the first nonempty token |
| How | `make bench-throughput`. 1, 2, 4 and 8 clients, each sending its next request when the last one ends, through the router. 256 prompt tokens, 128 output tokens, `ignore_eos`, temperature 0, streamed |
| Sample | 1,000 requests at 8 clients, in 8 blocks of 125. 300 each at 1, 2 and 4 clients, in 4 blocks of 75. The blocks of the levels take turns, so a slow drift hits all levels. Warm-up requests (2 per client and block) are saved but not counted |
| Precision | p99 of 1,000 is the 11th worst request, and of 300 the 4th worst, which is rough. Each is published with its sample size and the max |
| Tokens/s | Output tokens of complete answers, divided by the summed time of the blocks |
| Also saved | GPU use, CPUs used by the vLLM container, and prefix-cache hits |
| Passes if | All planned requests of each level were sent, each complete GPU answer has the planned size, and at most 1% of prompt tokens came from the prefix cache |
| Headline | Only levels with all their requests and all blocks passed. The highest tokens/s among those with a **p99 time to first token of 1.0 s or less**. If no level qualifies, that is the result |

## 3. CPU fallback latency

| | |
| --- | --- |
| Metric | Time to the first nonempty token with the GPU pod held at zero: p50, p95, max |
| How | `make bench-fallback`: 1 request at a time (D18), 256 prompt tokens, 64 output tokens, on the T4 machine |
| Sample | 200 requests in 5 pieces of 40 |
| Baseline | `bench/results/2026-12-28T095058-fallback-256`: p50 1.93 s, p95 2.59 s, max 3.23 s. Not repeated in Part B |
| Passes if | All 200 were sent and had the planned size, with no prompt cache |

## 4. Quality gap between the two models

`../M6_BLIND_QUALITY.md` did not exist when this was written, so this design is ours.

| | |
| --- | --- |
| Metric | Share of correct answers of each backend, and the difference |
| How | `make bench-quality`. 200 fixed multiple-choice questions from the public ARC-Challenge test set (`bench/quality_prompts.json`), the same text to both, temperature 0, 8 output tokens |
| Blind | A fixed rule scores the answers and does not see which model wrote them: the first single letter A to D counts. No letter counts as wrong and is reported apart |
| Reported | Both shares, how often only one was right, and the difference with a 95% interval (paired bootstrap, 10,000 draws, seed 1) |
| Passes if | All 400 answers arrived from the planned backend. Any gap is a valid result |
| Limit | Tests short factual reasoning, not writing. Says nothing about long answers |

**Changed on 2026-12-28, after the rehearsal on the CPU machine and before the GPU model answered any
question.** 47 of 200 CPU answers were cut off at 8 tokens before they named a letter, and the rule
could take the article "A" for an answer. New: 256 output tokens, the request "Reply with one letter
only: A, B, C or D.", and this rule: the last letter named as the answer ("answer is C"), else a letter
at the very start, else the only letter in the answer, else none. The wording was tried on 40 questions of the *validation* split, looking
only at whether a letter could be read (`docs/verification/M6-quality-wording.json`). The rule was then
corrected once more after the review: only "A" can be an article, and a letter that is the only one in
the answer counts. For openness: the rehearsal had printed the CPU model's score under the old rule,
42% (`docs/verification/M6-quality-old-rule.json`). The 200 questions, the sample and the reporting stay the same.

## 5. When a change is kept (Part C)

One change at a time. The measurement before and after each has 5 cold starts, on the same machine
type. A change is kept only if all of these hold:

1. **It helps.** For a cold-start change, at least 4 of the 5 starts after are faster than *every* start
   before. A change without any effect passes this by luck in 2.4% of cases (6 of 252 orders). For a
   throughput change, tokens/s rises by more than 5% at the headline level of Part B, or at 8 clients
   if there is no headline, with as many requests as that level had in Part B. For a CPU change, the fallback's p95
   falls by more than 10%, with 200 requests before and after.
2. **Nothing else pays for it unseen.** If the change can touch throughput, level 8 is measured again
   with 1,000 requests, as in Part B: tokens/s may fall by at most 5% and p99 may rise by at most 10%. More than that
   is shown to the owner, who decides.
3. **All existing tests pass:** `make test`, `make test-live`, and on the T4 `make test-stop` and one
   cycle of `make test-scale`.

Rejected changes and their numbers are published too.

Sections 1, 2 and 5 were made clearer on 2026-12-28 after an independent review, before any M6
measurement. After one more rehearsal, a request that the CPU answered became a failed GPU request:
infinitely slow, without tokens, and reported apart (`answered_by_cpu`). Before, it failed the whole block.
The headline no longer needs zero failed requests, because more than 3 failures in 300, or 10 in 1,000, already leave a level
without a p99. The rule for cold starts was "the median after is lower than the fastest start before",
which luck passes in 8.3% of cases.

**Decided by the owner on 2026-12-28, before any T4 measurement of M6:** the p99 limit of 1.0 s stays, and
8 clients get 1,000 requests instead of 300. A change in Part C is compared with as many requests.

**Two rules added on 2026-12-28, approved by the owner after Part B and before any run of Part C.** Nothing
above changes.

1. **Change 1, the router's connection retry, has its own keep rule**, because it is meant to remove failures
   and not to raise tokens/s. It is kept if both hold:
   - On CPU, a test in which the first connection to the GPU fails and the GPU still answers.
   - On the T4, 1,000 requests at 8 clients with at most 10 failures. Refused requests and CPU answers count
     as failures, as in section 2.

   The router logs which step failed (DNS or connect) and counts every failed attempt. The benchmark reports
   those counts next to the failures, so that a retry cannot hide the problem. A clean T4 run alone proves
   little: in Part B this happened once in 1,000 requests at 8 clients.
2. **Change 2, the compile cache, gets one start that is not counted**, to fill the cache before its 5 measured
   starts. It is reported separately. The change also needs a check of the memory peak against the 7 GiB limit,
   and a test that a half-written cache is handled.

Approved: changes 1 (retry), 2 (compile cache) and 3 (`--kv-cache-memory`), one at a time, in this order. Each
is compared with the state before it. Fewer CUDA graph sizes (change 4) is not approved.

## 6. Cost

Calculated, not measured: `credits_per_hour / (tokens_per_s * 3600 * use) * 1e6` at 100% and 10% use,
from the headline of section 2. The price per hour comes from the owner's bill.

Since 2026-12-28: 0.55 credits an hour, **unverified**. Every published cost says so until the bill confirms it.
