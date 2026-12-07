# Project command catalogue. Run `make help` to list targets.

SHELL := /bin/bash
.DEFAULT_GOAL := help
.PHONY: help up down ps logs reset migrate migration run worker test test-unit test-integration record-histories lint format check tf-fmt tf-validate tf-test tf-check sandbox-up sandbox-down netbox-up netbox-down netbox-seed

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-17s\033[0m %s\n", $$1, $$2}'

## --- Local stack (docker compose) ---
up: ## Start the stack and wait until every service is healthy
	docker compose up -d --wait

down: ## Stop the stack (data is kept)
	docker compose down

ps: ## Show services and their status
	docker compose ps -a

logs: ## Follow logs (last 100 lines per service)
	docker compose logs -f --tail=100

reset: ## DELETE all local data (volumes), then start from scratch
	@read -p "This deletes all local databases. Continue? [y/N] " ans && [ "$$ans" = y ]
	docker compose down -v
	docker compose up -d --wait

## --- NetBox (optional source of truth, ADR-0011) ---
NETBOX_COMPOSE := docker compose -f docker-compose.netbox.yml

netbox-up: ## Start NetBox on http://localhost:8081 (first start: a few minutes of migrations)
	$(NETBOX_COMPOSE) up -d --wait --wait-timeout 900

netbox-down: ## Stop NetBox (data is kept)
	$(NETBOX_COMPOSE) down

netbox-seed: ## Load the demo prefixes and hosts that match the sandbox VPC
	uv run python scripts/seed_netbox.py

## --- Application ---
migrate: ## Apply database migrations (alembic upgrade head)
	uv run alembic upgrade head

migration: ## Generate a migration from model changes: make migration m="add x"
	@[ -n "$(m)" ] || { echo 'usage: make migration m="short description"'; exit 1; }
	uv run alembic revision --autogenerate -m "$(m)"

run: migrate ## Run the API with auto-reload on http://localhost:8000
	uv run uvicorn --factory netops.bootstrap:create_app --reload --host 127.0.0.1 --port 8000

worker: migrate ## Run the Temporal worker (restart it after rotating credentials)
	uv run python -m netops.worker

## --- Code quality ---
test: ## Run every test with coverage (integration tests need Docker)
	uv run pytest --cov

test-unit: ## Fast tests only: no Docker needed
	uv run pytest -m "not integration"

test-integration: ## Integration tests against a throw-away PostgreSQL (Docker)
	uv run pytest -m integration

record-histories: ## Re-record workflow histories after an intended, patched workflow change
	NETOPS_RECORD_HISTORIES=1 uv run pytest tests/workflows/test_replay.py -k record_history

lint: ## Lint, check formatting and type-check
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	uv run lint-imports

format: ## Auto-fix lint issues and format the code
	uv run ruff check --fix .
	uv run ruff format .

check: lint test ## Python: lint + tests (Terraform: make tf-check)

## --- Terraform (no cloud account needed: tests use a simulated AWS provider) ---
TF_DIRS := $(wildcard infra/terraform/modules/*) $(wildcard infra/terraform/envs/*)
TF_MODULES := $(wildcard infra/terraform/modules/*)
# Download the AWS provider once for every directory
export TF_PLUGIN_CACHE_DIR ?= $(HOME)/.terraform.d/plugin-cache

tf-fmt: ## Check Terraform formatting (fix with: terraform fmt -recursive infra/terraform)
	terraform fmt -check -recursive -diff infra/terraform

tf-validate: ## Validate every Terraform module and environment
	@mkdir -p "$$TF_PLUGIN_CACHE_DIR"
	@set -e; for dir in $(TF_DIRS); do \
		echo "== $$dir"; \
		terraform -chdir=$$dir init -backend=false -input=false >/dev/null; \
		terraform -chdir=$$dir validate -no-color; \
	done

tf-test: tf-validate ## Run the Terraform module tests (terraform test, simulated AWS)
	@set -e; for dir in $(TF_MODULES); do \
		echo "== $$dir"; \
		terraform -chdir=$$dir test -no-color; \
	done

tf-check: tf-fmt tf-test ## Everything CI runs on Terraform

## --- Sandbox (REAL AWS resources: they cost money while they exist) ---
SANDBOX_DIR := infra/terraform/envs/sandbox

sandbox-up: ## Create the state bucket and the sandbox network (PAID: run sandbox-down after)
	@[ -f $(SANDBOX_DIR)/terraform.tfvars ] || { echo "Copy $(SANDBOX_DIR)/terraform.tfvars.example to terraform.tfvars and adapt it first."; exit 1; }
	@echo "This creates REAL AWS resources (load balancer and its public IPs: about 0.8 USD a day)."
	@echo "Check the sandbox allowed regions and services, and keep 'make sandbox-down' in mind."
	@read -p "Continue? [y/N] " ans && [ "$$ans" = y ]
	scripts/bootstrap-backend.sh create
	terraform -chdir=$(SANDBOX_DIR) init -input=false -reconfigure
	terraform -chdir=$(SANDBOX_DIR) apply -input=false

sandbox-down: ## Destroy the sandbox network, every change it carries and the state bucket
	@read -p "Destroy EVERY sandbox resource and its Terraform states? [y/N] " ans && [ "$$ans" = y ]
	terraform -chdir=$(SANDBOX_DIR) init -input=false -reconfigure
	terraform -chdir=$(SANDBOX_DIR) destroy -input=false -auto-approve
	FORCE=1 scripts/bootstrap-backend.sh destroy
