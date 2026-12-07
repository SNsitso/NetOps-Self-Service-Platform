# Project command catalogue. Run `make help` to list targets.

SHELL := /bin/bash
.DEFAULT_GOAL := help
.PHONY: help up down ps logs reset migrate migration run worker test test-unit test-integration record-histories lint format check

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

check: lint test ## Everything CI runs: lint + tests
