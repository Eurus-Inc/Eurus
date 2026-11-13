.PHONY: install build test check e2e deps-up deps-down vm-up vm-down control ai worker web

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

# A project-local Docker config avoids credential helpers left over from other Docker installs.
export DOCKER_CONFIG := $(CURDIR)/.docker-config
export DOCKER_HOST ?= unix://$(HOME)/.colima/default/docker.sock
COMPOSE = docker compose -f deploy/compose/docker-compose.yml $(foreach p,$(PROFILES),--profile $(p))

# PostgreSQL + Redis by default. Add groups with PROFILES="storage identity graph".
# The real processes together (needs `make deps-up`): upload, index, ask, streamed cited answer.
e2e: build
	node tools/e2e/walking-skeleton.mjs

deps-up:
	$(COMPOSE) up -d

deps-down:
	docker compose -f deploy/compose/docker-compose.yml --profile storage --profile identity --profile graph --profile apps down

# Start / stop the container VM sized for an 8 GB machine.
vm-up:
	colima start --cpu 2 --memory 3 --disk 12

vm-down:
	colima stop

control:
	npm run dev --workspace apps/control

ai:
	cd apps/ai && uv run uvicorn eurus_ai.main:app --reload --port 8090

worker:
	cd apps/ai && uv run python -m eurus_ai.worker

web:
	npm run dev --workspace apps/web
