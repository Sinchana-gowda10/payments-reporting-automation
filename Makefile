# Developer and operator shortcuts (Linux/macOS, or Git Bash with make on Windows).
#   make setup test lint audit health dashboard diagnose docker-build

# Re-evaluated on every use, so it picks up the virtualenv once `make setup` has created it.
PYTHON ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; \
	elif [ -x .venv/Scripts/python.exe ]; then echo .venv/Scripts/python.exe; else echo python3; fi)
IMAGE ?= payaudit:local

.PHONY: help setup data test lint shellcheck audit health dashboard diagnose sla cleanup secret-scan \
	docker-build docker-run clean

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  %-14s %s\n", $$1, $$2}'

setup: ## create .venv and install runtime + dev dependencies
	[ -d .venv ] || python3 -m venv .venv
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -r requirements.txt -r requirements-dev.txt

data: ## generate the synthetic sources (database, CSV, Excel, invoice lines)
	$(PYTHON) generate_data.py

test: ## unit + end-to-end tests with coverage
	$(PYTHON) -m pytest --cov --cov-report=term-missing:skip-covered

lint: shellcheck ## ruff + shellcheck
	$(PYTHON) -m ruff check .

shellcheck: ## shellcheck every script
	shellcheck -x scripts/*.sh

audit: ## end-to-end audit run (logs/ + output/audit/)
	PYTHON=$(PYTHON) scripts/run_audit.sh

health: ## healthcheck of the last run (exit 0 healthy, 1 unhealthy, 2 no run)
	PYTHON=$(PYTHON) scripts/healthcheck.sh

dashboard: ## rebuild output/audit/dashboard/index.html
	$(PYTHON) -m payaudit dashboard

diagnose: ## incident summary from the latest run and log
	$(PYTHON) -m payaudit diagnose

sla: ## dispute SLA report
	$(PYTHON) -m payaudit disputes sla-report

cleanup: ## apply log/artifact retention
	PYTHON=$(PYTHON) scripts/cleanup.sh

secret-scan: ## scan tracked files and unpushed commits for secrets
	scripts/secret_scan.sh

docker-build: ## build the container image
	docker build --build-arg GIT_COMMIT=$$(git rev-parse --short HEAD) -t $(IMAGE) .

docker-run: ## one containerised audit run + healthcheck
	docker run --rm -v payaudit-output:/app/output -v payaudit-data:/app/data -v payaudit-logs:/app/logs $(IMAGE) audit
	docker run --rm -v payaudit-output:/app/output -v payaudit-data:/app/data -v payaudit-logs:/app/logs $(IMAGE) health

clean: ## remove generated audit output and logs
	rm -rf output/audit logs
