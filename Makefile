.PHONY: install build test check deps-up deps-down control ai web

install:
	npm install
	cd apps/ai && uv sync

build:
	npm run build

test:
	npm test
	cd apps/ai && uv run pytest -q

check:
	npm run check:boundaries
	cd apps/ai && uv run ruff check .

deps-up:
	docker compose -f deploy/compose/docker-compose.yml up -d

deps-down:
	docker compose -f deploy/compose/docker-compose.yml down

control:
	npm run dev --workspace apps/control

ai:
	cd apps/ai && uv run uvicorn eurus_ai.main:app --reload --port 8090

web:
	npm run dev --workspace apps/web
