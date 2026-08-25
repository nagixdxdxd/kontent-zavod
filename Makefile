.PHONY: up down migrate bot worker lint test fmt bootstrap test-video

up:
	docker compose -p kontent_zavod up -d --build

down:
	docker compose -p kontent_zavod down

migrate:
	alembic upgrade head

bot:
	python -m app.bot.bot

worker:
	python -m arq app.queue.worker.WorkerSettings

lint:
	ruff check .

fmt:
	ruff format .

test:
	pytest tests/ -v

bootstrap:
	bash scripts/bootstrap.sh

test-video:
	python -m scripts.seed_test_task
