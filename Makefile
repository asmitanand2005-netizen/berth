.PHONY: studio-up studio-down test test-shell test-router test-live router-tag venv bench-fallback

studio-up: ## Create or repair the cluster for the current machine
	@scripts/studio-up.sh

studio-down: ## Delete the cluster, keep the Studio disk
	@scripts/studio-down.sh

test: ## All tests, side by side. Needs Docker, not a cluster
	@$(MAKE) --no-print-directory --jobs=2 --output-sync=target test-shell test-router

test-shell: ## Shell unit tests and ShellCheck
	@tests/run.sh

test-router: venv ## Router and benchmark tests, and lint
	@cd router && ~/berth-cache/venv/bin/ruff check --config pyproject.toml . ../bench ../tests && ~/berth-cache/venv/bin/ruff format --check --config pyproject.toml . ../bench ../tests
	@cd router && ~/berth-cache/venv/bin/pytest

router-tag: ## Point deploy/base at the current router source
	@scripts/router-tag.sh

venv:
	@scripts/venv.sh

test-live: venv ## Checks against the running cluster
	@~/berth-cache/venv/bin/python tests/live.py

bench-fallback: venv ## Choose the CPU model. ARGS="--help" for options
	@~/berth-cache/venv/bin/python bench/fallback.py $(ARGS)
