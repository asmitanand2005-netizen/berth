# Why did the 12:09 fallback run miss 2 s?

Diagnosis, not a published result. Four short runs (60 requests, 256-token prompts, 2 at
once), alternating the benchmark code of commit 9701768 ("old") and of `m5-prep` ("new").
Both used the same cluster and the new router.

| Run | Answered | p95 | Max |
| --- | --- | ---: | ---: |
| old 1 | 60 of 60 | 1.8224 s | 1.8636 s |
| new 1 | 60 of 60 | 1.8007 s | 2.02 s |
| old 2 | 60 of 60 | 1.7960 s | 1.8762 s |
| new 2 | 60 of 60 | 1.8177 s | 1.96 s |

- `llama-prompt-times.txt`: llama.cpp's own log of the 09:55 to 10:12 and 12:09 to 12:24 runs.
- `cpu-every-half-second.txt`: time, busy CPU seconds of the whole machine, of llama.cpp, and
  stolen by the host, for each half second.
- `output.txt`: what the four runs printed (filtered).
