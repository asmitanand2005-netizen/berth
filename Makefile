.PHONY: studio-up studio-down test test-shell test-router test-live test-scale test-scale-full test-faults image-tags venv bench-fallback

studio-up: ## Create or repair the cluster for the current machine
	@scripts/studio-up.sh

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

test-scale: venv ## 10 cold-warm-cold cycles with a short cooldown, about 45 minutes
	@~/berth-cache/venv/bin/python tests/scale.py cycles $(ARGS)

test-scale-full: venv ## One cycle at the 300 s cooldown, about 25 minutes
	@~/berth-cache/venv/bin/python tests/scale.py full

test-faults: venv ## Kill the GPU pod, break its start-up, stop KEDA. About 15 minutes
	@~/berth-cache/venv/bin/python tests/faults.py

bench-fallback: venv ## Choose the CPU model. ARGS="--help" for options
	@~/berth-cache/venv/bin/python bench/fallback.py $(ARGS)
