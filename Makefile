.DEFAULT_GOAL := help
.PHONY: help install format check check-all check-cloud long test mutants services demo drill drill-cloud infra web catalogue up down

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its packages and
# pytest plugins ahead of the virtual environment's.
unexport PYTHONPATH

# The services of `make services`, where the tests look for them. Other ports or another password
# than compose.yaml's: make check-all SQLSERVER_PORT=14330
TEST_SERVICES := \
	AXD_TEST_SQLSERVER=127.0.0.1:$(or $(SQLSERVER_PORT),1433) \
	AXD_TEST_SQLSERVER_PASSWORD=$(or $(AXD_SIM_SA_PASSWORD),Admin-Of-Invented-Data-1) \
	AXD_TEST_MLFLOW=http://127.0.0.1:$(or $(MLFLOW_PORT),5000) \
	AXD_TEST_BIGQUERY=http://127.0.0.1:$(or $(BIGQUERY_PORT),9050) \
	AXD_TEST_STORAGE=http://127.0.0.1:$(or $(STORAGE_PORT),4443)
# Every published file names the commit it was made with.
COMMIT := $(shell git rev-parse --short HEAD 2>/dev/null)

help:
	@echo "install      install dependencies from uv.lock"
	@echo "format       format and auto-fix lint findings"
	@echo "check        format, lint, import rules, types, tests and coverage; what needs a service is skipped"
	@echo "services     SQL Server, MLflow and stand-ins for BigQuery and Cloud Storage in Docker, for check-all"
	@echo "check-all    what CI runs: check with nothing skipped (needs make services)"
	@echo "check-cloud  the tests that only Google can answer (after terraform apply, see docs/google-cloud.md)"
	@echo "long         names the files of code that are longer than 500 lines; there should be none"
	@echo "test         tests only"
	@echo "mutants      does a test notice when a line of the core is wrong (ten minutes)"
	@echo "demo         12 stores and 4 years without Docker: the first Monday, a week, and how good it was"
	@echo "drill        breaks four things on purpose and checks that they recover (three minutes)"
	@echo "drill-cloud  two computers and one lake in Cloud Storage; without LAKE=gs://BUCKET, in its stand-in"
	@echo "infra        checks the Terraform and tests it without Google (needs terraform)"
	@echo "web          Dagster's pages on http://127.0.0.1:3000 (after make demo)"
	@echo "catalogue    write docs/catalogue.md and the dataset's contract from the models"
	@echo "up, down     the whole platform in Docker, reading AX from a SQL Server"

install:
	uv sync --locked

format:
	uv run ruff format .
	uv run ruff check --fix .

check:
	uv run ruff format --check .
	uv run ruff check .
	$(MAKE) long
	uv run lint-imports
	uv run mypy
	uv run pytest -n auto --cov --cov-report=term:skip-covered

# A file of more than 500 lines does more than one thing. This names it.
long:
	@git ls-files 'src/*.py' 'src/*.sql' 'warehouse/*.sql' | xargs wc -l \
		| awk '$$2 != "total" && $$1 > 500 {print $$2, $$1; long = 1} END {exit long}'

# BigQuery's emulator gets slower with everything it was ever asked, so it begins anew.
services:
	docker compose --profile google up --detach --wait sqlserver mlflow storage
	docker compose --profile google up --detach --wait --force-recreate bigquery

check-all:
	CI=true $(TEST_SERVICES) $(MAKE) check

# Terraform knows where Google's services are, and as whom to use them.
said_by_terraform = $(shell terraform -chdir=infra output -raw $(1))

check-cloud:
	AXD_TEST_LAKE=$(call said_by_terraform,lake)/test \
	AXD_TEST_LAKE_ACCOUNT=$(call said_by_terraform,landing_account) \
	AXD_TEST_DATASET=$(call said_by_terraform,project).axdemand_test \
	AXD_TEST_DATASET_ACCOUNT=$(call said_by_terraform,warehouse_account) \
	uv run pytest -m cloud --tb=short

test:
	uv run pytest -n auto

# The floor only moves up. mutmut keeps the copies it once made of files that it does not change, so
# it starts from nothing.
mutants:
	rm -rf mutants
	uv run mutmut run
	uv run mutmut export-cicd-stats
	uv run python -c "import json; s = json.load(open('mutants/mutmut-cicd-stats.json')); n = s['killed'] / s['total']; print(f'{n:.0%} of {s[\"total\"]} mutants killed'); raise SystemExit(n < 0.96)"

demo:
	uv run axd sim build --size demo --anew
	uv run axd night
	uv run axd sim play --nights 7
	uv run axd status
	uv run axd sim judge

drill:
	@scripts/drill.sh

# LAKE=gs://BUCKET ACCOUNT=axd-landing@... for Google's own. Otherwise the stand-in, which it starts.
drill-cloud:
	$(if $(LAKE),,docker compose --profile google up --detach --wait storage)
	uv run python scripts/drill_cloud.py $(LAKE) $(if $(ACCOUNT),--account $(ACCOUNT))

infra:
	terraform -chdir=infra fmt -check -diff -recursive
	terraform -chdir=infra init -backend=false -input=false
	terraform -chdir=infra validate
	terraform -chdir=infra test

web:
	uv run axd web

catalogue:
	uv run axd catalogue write

up:
	COMMIT=$(COMMIT) docker compose up --build --detach --wait
	docker compose run --rm axd status

down:
	docker compose --profile google down
