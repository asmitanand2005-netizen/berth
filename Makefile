.PHONY: studio-up studio-down test

studio-up: ## Create or repair the cluster for the current machine
	@scripts/studio-up.sh

studio-down: ## Delete the cluster, keep the Studio disk
	@scripts/studio-down.sh

test: ## Shell unit tests and ShellCheck. Needs Docker, not a cluster
	@tests/run.sh
