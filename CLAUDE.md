# Berth

Scale-to-zero LLM serving on k3d. Read PLAN.md before doing anything. It is the
source of truth for scope, defaults and "Done when" checks.

## How to work

- One milestone at a time. Show a short plan, wait for my OK, then build.
- At the end of each milestone, run every "Done when" check and show the real
  output. Tick a box in PLAN.md only after its check has passed.
- Then stop. Explain the three design choices that mattered most, and ask me two
  interview questions about them.
- Write tests with the code. Make small commits. Ask before the first push.
- If PLAN.md is wrong or something can't work, say so and propose a change.
  Don't quietly work around it.
- Don't add features that PLAN.md doesn't list.

## Hard rules

- **GPU:** never start a T4 machine or switch the Studio's machine type, including
  through the Lightning SDK or CLI. Ask me, and I'll do it by hand.
- Before asking for a T4 session, list the exact commands to run, the expected
  hours and what already passed on CPU.
- When a GPU session ends, save the results, log the hours in `bench/GPU_LOG.md`,
  and remind me to switch back to CPU.
- **Numbers:** never invent, estimate or round up a result. Every published number
  needs a file in `bench/results`. Report failed and dropped requests too.
- **Cluster:** no manual `kubectl` fixes in the final state. If you patch something
  by hand to debug it, move the fix into Git or the Makefile.
- **Secrets:** never commit them. Use Kubernetes Secrets and a git-ignored `.env`.
- **Cost:** no paid services.
- **Versions:** pin images, Helm charts and Python packages. Check current docs for
  vLLM, KEDA, k3d, llama.cpp and Argo CD instead of relying on memory.

## Easy mistakes in this project

- Scaling on a raw request counter. Use a windowed increase.
- Letting Argo CD manage `replicas` on the vLLM Deployment.
- Marking vLLM ready before it has answered a real request.
- Buffering streamed responses in the router.
- Measuring TTFT to the first chunk instead of the first nonempty content token.
- Storing weights or results inside the cluster, which a machine switch destroys.

## Commands

Keep this list in step with the Makefile.

- `make studio-up`: create or repair the cluster for the current machine. Argo CD deploys
  the pushed branch, so push changes to `deploy/` first
- `make studio-down`: delete the cluster and keep the Studio disk
- Images, charts, tools, weights and the kubeconfig live in `~/berth-cache`
- `make test`: shell, router and benchmark tests, plus lint
- `make test-live`: checks against the running cluster, including the dashboard
- `make check-cache`: checksums of everything on the Studio disk, and the free space
- `make test-scale`, `make test-scale-long`, `make test-scale-idle`: scale-to-zero checks
- `make test-stop`: stop the GPU pod while it starts and while it answers
- `make test-faults`: crash, delete or freeze the mock GPU, break its start-up, stop KEDA
- `make image-tags`: run after changing `router/` or `mock_gpu/`, so Git names the new images
- `tests/idempotent.sh`: run `studio-up` again and fail if anything changed
- `make bench-fallback`: time to first token on CPU
- `make bench-cold`: cold starts, split by stage
- `make bench-throughput`: tokens/s and time to first token of the GPU at 1, 2, 4 and 8 clients
- `make bench-quality`: 200 fixed questions to both models
- The tests and benchmarks above run one piece of at most 8 minutes per call, then commit
  and push it. Repeat the same command until it prints PASSED or FAILED
