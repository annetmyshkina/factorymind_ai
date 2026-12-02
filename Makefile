.DEFAULT_GOAL := help

# Команды приложения
.PHONY: help install run dev worker notification-worker telemetry-health-worker crm-worker lint format check lint-fix test coverage logs frontend-install frontend-dev frontend-build simulator-run simulator-start simulator-stop simulator-logs observability-start observability-stop observability-logs

# Команды работы с базой данных
.PHONY: db-init db-check db-revision db-history db-upgrade db-shell db-start

# Команды работы mosquitto
.PHONY: mqtt-start mqtt-stop mqtt-logs mqtt-check

help:
	@echo "FactoryMind AI — команды разработки"
	@echo ""
	@echo "Общие команды:"
	@echo "  make install             - установить зависимости"
	@echo "  make run                 - запустить FastAPI"
	@echo "  make dev                 - запустить backend и frontend вместе (Ctrl+C — стоп)"
	@echo "  make worker              - запустить worker экспериментов"
	@echo "  make notification-worker - запустить worker Telegram-уведомлений"
	@echo "  make telemetry-health-worker - запустить контроль доставки телеметрии"
	@echo "  make crm-worker          - запустить синхронизацию задач CRM"
	@echo "  make lint                - проверить код"
	@echo "  make format              - отформатировать код"
	@echo "  make check               - выполнить все проверки"
	@echo "  make test                - запустить тесты"
	@echo "  make coverage            - тесты с покрытием (порог 85%)"
	@echo "  make frontend-install    - установить зависимости web-интерфейса"
	@echo "  make frontend-dev        - запустить web-интерфейс с API proxy"
	@echo "  make frontend-build      - собрать web-интерфейс для /ui"
	@echo "  make simulator-run       - запустить симулятор локально"
	@echo "  make simulator-start     - собрать и запустить симулятор в Docker"
	@echo "  make simulator-stop      - остановить Docker-симулятор"
	@echo "  make simulator-logs      - показать поток событий симулятора"
	@echo "  make observability-start - запустить Prometheus и Grafana"
	@echo "  make observability-stop  - остановить Prometheus и Grafana"
	@echo "  make observability-logs  - показать логи Prometheus и Grafana"
	@echo ""
	@echo "Работа с базой данных:"
	@echo "  make db-init             - инициализировать Alembic"
	@echo "  make db-check            - проверить подключение и ревизию"
	@echo "  make db-revision message=\"описание\" - создать миграцию"
	@echo "  make db-history          - показать историю миграций"
	@echo "  make db-upgrade          - применить миграции"
	@echo ""
	@echo "Справка:"
	@echo "  make help                - показать список команд"
	@echo "  make mqtt-start           - запустить MQTT-брокер"
	@echo "  make mqtt-stop            - остановить MQTT-брокер"
	@echo "  make mqtt-logs            - показать логи MQTT-брокера"
	@echo "  make mqtt-check           - проверить состояние брокера"

install:
	uv sync --all-groups

run:
	uv run uvicorn app.main:app --reload

dev:
	bash scripts/dev.sh

worker:
	uv run python -m app.experiments.worker

notification-worker:
	uv run python -m app.notifications.worker

telemetry-health-worker:
	uv run python -m app.telemetry.health_worker

crm-worker:
	uv run python -m app.crm.worker

lint:
	uv run ruff check .

lint-fix:
	uv run ruff check . --fix

format:
	uv run ruff format .

check: lint
	uv run ruff format --check .
	uv run pytest

test:
	uv run pytest

coverage:
	uv run pytest --cov=app --cov=simulator --cov-report=term-missing

frontend-install:
	cd frontend && npm ci

frontend-dev:
	cd frontend && npm run dev

frontend-build:
	cd frontend && npm run build

simulator-run:
	uv run --env-file .env python -m simulator

simulator-start:
	docker compose --profile simulation up -d --build simulator

simulator-stop:
	docker compose --profile simulation stop simulator

simulator-logs:
	docker compose --profile simulation logs -f simulator

observability-start:
	docker compose --profile observability up -d prometheus grafana

observability-stop:
	docker compose --profile observability stop prometheus grafana

observability-logs:
	docker compose --profile observability logs -f prometheus grafana

db-init:
	uv run alembic init migrations

db-check:
	uv run alembic current

db-revision:
	uv run alembic revision --autogenerate -m "$(message)"

db-history:
	uv run alembic history

db-upgrade:
	uv run alembic upgrade head

db-shell:
	docker compose exec db sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

db-start:
	docker compose up -d db

logs:
	@for file in logs/app.log logs/errors.log; do \
		if [ -f "$$file" ]; then \
			echo "===== $$file ====="; \
			tail -n 20 "$$file"; \
		else \
			echo "Файл $$file пока не создан: $$file"; \
		fi; \
	done

mqtt-start:
	docker compose up -d mosquitto

mqtt-stop:
	docker compose stop mosquitto

mqtt-logs:
	docker compose logs -f mosquitto

mqtt-check:
	docker compose ps mosquitto
