.PHONY: sync lint typecheck test check dry-run up down docker-build docker-run

sync:
	uv sync

lint:
	uv run ruff format --check src tests
	uv run ruff check src tests

typecheck:
	uv run mypy src tests

test:
	uv run pytest --cov=marketplace_digest --cov-report=term-missing

check: lint typecheck test

dry-run:
	uv run marketplace-digest --input data/marketplace_sales.csv --dry-run

up:
	docker compose up -d postgres langfuse

down:
	docker compose down

docker-build:
	docker build -t marketplace-digest:latest .

docker-run:
	docker run --rm marketplace-digest:latest --input data/marketplace_sales.csv --dry-run
