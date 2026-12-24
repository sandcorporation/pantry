export TEST_CPU_LIMIT ?= 1.0
export DEV_DB_PORT ?= 25432
# `.env` 를 올린 셸의 빈 값도 로컬 기본값으로 채운다.
export DB_HOST := $(or $(DB_HOST),127.0.0.1)
export DB_PORT := $(or $(DB_PORT),$(DEV_DB_PORT))
export DB_NAME := $(or $(DB_NAME),pantry)
export DB_USER := $(or $(DB_USER),pantry)
export DB_PASSWORD := $(or $(DB_PASSWORD),local-only)
UV ?= uv run --locked

.PHONY: check lint ci-lint typecheck test db down run migrate

check: lint ci-lint typecheck test

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .

# CI 규칙: 잡 한도 · 고정 대기 금지 · 마이그레이션 누락·충돌(DB 없이 돈다).
ci-lint:
	python3 scripts/ci/check_timeouts.py
	python3 scripts/ci/check_waits.py
	$(UV) python manage.py makemigrations --check --dry-run --settings=config.settings_test

typecheck:
	$(UV) mypy

# CI 는 서비스 컨테이너의 DB 를 쓴다.
db:
	@if [ -z "$$CI" ]; then docker compose up -d --wait db && $(UV) python -m config.test_db_template; fi

test: db
	$(UV) pytest -q $(PYTEST_ARGS)

down:
	docker compose down -v

# 로컬 실행: `.env` 값을 셸에 올린 뒤 부른다.
migrate: db
	$(UV) python manage.py migrate

run: db
	$(UV) python manage.py runserver 127.0.0.1:8000
