import os

from celery import Celery
from celery.schedules import crontab
from kombu import Queue

# Берем URL из переменных окружения (задается в docker-compose)
broker_url = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
result_backend = os.getenv("CELERY_RESULT_BACKEND", broker_url)

celery_app = Celery(
    "marketplace_migrator",
    broker=broker_url,
    backend=result_backend,
    include=["tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Moscow",
    enable_utc=True,
    task_track_started=True,
    worker_prefetch_multiplier=1,
    # Выделенные очереди: default (миграции, фото), specs (долгая загрузка
    # спеков площадок — 30+ минут на Ozon), xlsx_export (тяжёлый openpyxl)
    # и kaspi_api (сетевые вызовы к Kaspi Shop API: импорт + поллинг
    # модерации — изолируем от миграций, Коммит 12).
    # Спеки идут в отдельный воркер, чтобы миграции не стояли за ними в
    # общей очереди pool=solo (иначе миграция «зависает на 0%» на полчаса).
    task_default_queue="default",
    task_queues=(
        Queue("default", routing_key="default"),
        Queue("specs", routing_key="specs"),
        Queue("xlsx_export", routing_key="xlsx_export"),
        Queue("kaspi_api", routing_key="kaspi_api"),
    ),
    task_routes={
        "tasks.refresh_specs_task": {
            "queue": "specs",
            "routing_key": "specs",
        },
        "tasks.generate_xlsx_export_task": {
            "queue": "xlsx_export",
            "routing_key": "xlsx_export",
        },
        "tasks.kaspi_api_import_task": {
            "queue": "kaspi_api",
            "routing_key": "kaspi_api",
        },
        "tasks.kaspi_api_recheck_task": {
            "queue": "kaspi_api",
            "routing_key": "kaspi_api",
        },
        "tasks.sync_tick": {
            "queue": "default",
            "routing_key": "default",
        },
        # Коммит 15.1: ретеншн-чистки — очередь default (лёгкие DELETE
        # по индексу, отдельный воркер не нужен)
        "tasks.purge_kaspi_ops": {
            "queue": "default",
            "routing_key": "default",
        },
        "tasks.purge_waitlist": {
            "queue": "default",
            "routing_key": "default",
        },
    },
    # Коммит 15: celery-beat расписание. Тик синхронизации — ежедневно
    # в 06:00 Europe/Moscow (ночью дешевле ловить устаревшие снапшоты до
    # начала рабочего дня продавца). Тик идемпотентен на (user, platform,
    # date) — повторный запуск безвреден. Нужен beat-воркер: сервис
    # celery_beat в docker-compose.
    beat_schedule={
        "sync-daily-tick": {
            "task": "tasks.sync_tick",
            "schedule": crontab(hour=6, minute=0),
        },
        # Коммит 15.1 (F1): ретеншн по расписанию — до рабочей смены и
        # разнесён между собой и с sync-тиком 06:00 (одна задача — один
        # слот: сбой/тормоз одной чистки не сдвигает остальные). Обе
        # идемпотентны: повторный прогон удаляет 0.
        "purge-kaspi-ops": {
            "task": "tasks.purge_kaspi_ops",
            "schedule": crontab(hour=3, minute=10),
        },
        "purge-waitlist": {
            "task": "tasks.purge_waitlist",
            "schedule": crontab(hour=3, minute=20),
        },
    },
)
