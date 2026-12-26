.PHONY: install lint typecheck test check dry-run run docker-build docker-run

install:
	uv sync

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests

typecheck:
	uv run mypy src tests

test:
	uv run pytest --cov=marketplace_digest --cov-report=term-missing

check: lint typecheck test

dry-run:
	uv run marketplace-digest --input data/marketplace_sales.csv --dry-run

run:
	uv run marketplace-digest --input data/marketplace_sales.csv

docker-build:
	docker build -t marketplace-digest:latest .

docker-run:
	docker compose run --rm digest
