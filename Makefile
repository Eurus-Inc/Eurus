.PHONY: install build test check deps-up deps-down vm-up vm-down control ai ai-worker web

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
deps-up:
	$(COMPOSE) up -d

deps-down:
	docker compose -f deploy/compose/docker-compose.yml --profile storage --profile identity --profile graph --profile apps down

# Start / stop the container VM sized for an 8 GB machine.
vm-up:
	colima start --cpu 2 --memory 3 --disk 12

vm-down:
	colima stop

# Uploaded files: one folder for both apps on a laptop (control writes, the AI worker reads; decision D-7t).
OBJECT_DIR ?= $(CURDIR)/.data/objects

control:
	EURUS_PLATFORM_OBJECT_DIR=$(OBJECT_DIR) npm run dev --workspace apps/control

ai:
	cd apps/ai && EURUS_DEV_DEFAULTS=1 EURUS_MODEL_GATEWAY_TEST_ADAPTERS=1 uv run python -m eurus_ai

ai-worker:
	cd apps/ai && EURUS_DEV_DEFAULTS=1 EURUS_MODEL_GATEWAY_TEST_ADAPTERS=1 EURUS_AI_ROLE=worker \
		EURUS_PLATFORM_OBJECT_DIR=$(OBJECT_DIR) uv run python -m eurus_ai

web:
	npm run dev --workspace apps/web
