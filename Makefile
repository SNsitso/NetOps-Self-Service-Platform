# Project command catalogue. Run `make help` to list targets.

SHELL := /bin/bash
.DEFAULT_GOAL := help
.PHONY: help up down ps logs reset test lint format check

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-8s\033[0m %s\n", $$1, $$2}'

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

## --- Code quality ---
test: ## Run the test suite
	uv run pytest

lint: ## Lint, check formatting and type-check
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	uv run lint-imports

format: ## Auto-fix lint issues and format the code
	uv run ruff check --fix .
	uv run ruff format .

check: lint test ## Everything CI runs: lint + tests
