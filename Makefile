.PHONY: studio-up studio-down test test-shell test-router test-live test-scale test-scale-long test-scale-idle test-stop test-faults image-tags venv bench-fallback bench-cold bench-throughput bench-quality check-cache

studio-up: ## Create or repair the cluster for the current machine
	@scripts/studio-up.sh

check-cache: ## Check every cached weight and the vLLM image against its checksum
	@bash -c 'set -euo pipefail; source scripts/lib.sh; check_cache'

studio-down: ## Delete the cluster, keep the Studio disk
	@scripts/studio-down.sh

test: ## All tests, side by side. Needs Docker, not a cluster
	@$(MAKE) --no-print-directory --jobs=2 --output-sync=target test-shell test-router

test-shell: ## Shell unit tests and ShellCheck
	@tests/run.sh

test-router: venv ## Router and benchmark tests, and lint
	@cd router && ~/berth-cache/venv/bin/ruff check --config pyproject.toml . ../bench ../tests ../mock_gpu ../deploy && ~/berth-cache/venv/bin/ruff format --check --config pyproject.toml . ../bench ../tests ../mock_gpu ../deploy
	@cd router && ~/berth-cache/venv/bin/pytest

image-tags: ## Point Git at the current source of our own images
	@scripts/image-tags.sh

venv:
	@scripts/venv.sh

test-live: venv ## Checks against the running cluster
	@~/berth-cache/venv/bin/python tests/live.py
	@~/berth-cache/venv/bin/python tests/dashboard.py

# The tests below run in pieces of at most 8 minutes. One call runs one piece, saves it
# and pushes it. Repeat the same command until it says PASSED or FAILED.

test-scale: venv ## 10 cold-warm-cold cycles and a drain, 11 pieces. ARGS="--count 3"
	@~/berth-cache/venv/bin/python tests/scale.py cycles $(ARGS)

test-scale-long: venv ## Answers longer than the cooldown, 1 piece
	@~/berth-cache/venv/bin/python tests/scale.py long $(ARGS)

test-scale-idle: venv ## Back to zero at the cooldown in Git, then 10 quiet minutes, 4 pieces
	@~/berth-cache/venv/bin/python tests/scale.py idle $(ARGS)

test-stop: venv ## Stop the GPU pod while it starts and while it answers. Mock 3 pieces, vLLM 6
	@~/berth-cache/venv/bin/python tests/scale.py stop $(ARGS)

test-faults: venv ## Crash, delete, freeze, failed start-up, KEDA stopped, 5 pieces
	@~/berth-cache/venv/bin/python tests/faults.py $(ARGS)

bench-fallback: venv ## TTFT of the CPU model, 1 at a time, 5 pieces. ARGS="--help" for options
	@~/berth-cache/venv/bin/python bench/fallback.py $(ARGS)

bench-cold: venv ## Cold starts split by phase, one per piece. ARGS="--count 3"
	@~/berth-cache/venv/bin/python bench/cold.py $(ARGS)

bench-throughput: venv ## Tokens/s and TTFT of the GPU at 1, 2, 4 and 8 clients, 16 pieces
	@~/berth-cache/venv/bin/python bench/throughput.py $(ARGS)

bench-quality: venv ## 200 fixed questions to both models, 8 pieces
	@~/berth-cache/venv/bin/python bench/quality.py $(ARGS)
