import os

from celery import Celery
from celery.schedules import crontab
from celery.signals import beat_init, worker_init
from kombu import Queue

# R58 (Redis ACL, бэклог аудита R56 §4.5): если задан REDIS_PASSWORD и URL
# не содержит учетных данных — пароль инъектируется в broker/result URL.
# Компоуз остается с «чистыми» URL; учетные данные не светятся в YAML.
from core.config import _inject_redis_password
from core.redis_preflight import ensure_redis_auth

# Берем URL из переменных окружения (задается в docker-compose)
_env_password = os.getenv("REDIS_PASSWORD", "")
broker_url = _inject_redis_password(
    os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"), _env_password
)
result_backend = _inject_redis_password(
    os.getenv("CELERY_RESULT_BACKEND", broker_url), _env_password
)

# R62 (§26.8): celery читает broker-URL из env ПОВЕРХ Celery(broker=...).
# Инцидент 23.12 (после R61): app.conf.broker_url — это СВОЙСТВО
# (celery/app/utils.py Settings.broker_url), которое первым делом берёт
# os.environ['CELERY_BROKER_URL'] и лишь потом self.first('broker_url', ...).
# Компоуз передаёт «чистый» URL без пароля (секреты не светятся в YAML и
# docker inspect — R58), инъекция выше кладёт пароль только в аргумент
# конструктора Celery(...) и в локальные переменные модуля. В итоге
# префлайт (broker_url из модуля) зелёный, а consumer/mingle/gossip/publisher
# строят пулы по conf-свойству из env — БЕЗ пароля: kombu отправляет HELLO 3
# без AUTH, сервер отвечает NOAUTH «Authentication required», воркеры крутят
# 100 ретраев. То же свойство у result_backend: задачи выполнялись, но
# результат не записывался — «HELLO must be called with the client already
# authenticated» (§26.7). Лечение: переписать env на инъектированный URL —
# тогда env-приоритет celery работает НА нас, а не против.
if os.environ.get("CELERY_BROKER_URL") != broker_url:
    os.environ["CELERY_BROKER_URL"] = broker_url
if os.environ.get("CELERY_RESULT_BACKEND") != result_backend:
    os.environ["CELERY_RESULT_BACKEND"] = result_backend
# Редкий случай split read/write (broker_read_url/broker_write_url): свои
# env-переменные у них приоритетнее общих — если заданы, инъектируем и их.
for _split_var in ("CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"):
    _raw_split = os.environ.get(_split_var)
    if _raw_split:
        os.environ[_split_var] = _inject_redis_password(_raw_split, _env_password)

celery_app = Celery(
    "marketplace_migrator",
    broker=broker_url,
    backend=result_backend,
    include=["tasks"],
)


# R61 (§26.7): fail-fast при расхождении пароля Redis. Инцидент 23.12:
# redis с --requirepass, а REDIS_PASSWORD до воркеров не доехал (env_file
# не видит shell) — kombu молча крутил «Authentication required» (100
# ретраев по 30 с), и деградация была видна только в логах. Теперь первый
# PING по финальному broker URL роняет воркер/beat с рецептом лечения
# вместо 50 минут молчаливых ретраев. Сигналы срабатывают ТОЛЬКО в
# реальных процессах celery (worker/beat), на импорте в тестах — нет;
# транзиентная недоступность НЕ фатальна (см. core/redis_preflight.py).
def _preflight_redis_auth(**_kwargs) -> None:
    ensure_redis_auth(broker_url, source="celery")


worker_init.connect(_preflight_redis_auth)
beat_init.connect(_preflight_redis_auth)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Moscow",
    enable_utc=True,
    task_track_started=True,
    worker_prefetch_multiplier=1,
    # R58 (бэклог аудита R56 §4.5): at-least-once вместо at-most-once.
    # Раньше task_acks_late был включен только у purge-тасок (0062): падение
    # воркера mid-flight теряло задачу навсегда. Теперь глобально: воркер
    # падает — задача возвращается в очередь и перезапускается.
    # Требование к задачам — идемпотентность; текущие очереди ей удовлетворяют:
    #   default     — sync-тик (идемпотентен по user/platform/date), purge-*;
    #   specs       — upsert спеков;
    #   xlsx_export — файл имени task-id перезаписывается;
    #   kaspi_api   — операции идут через ledger с дедупликацией ключей.
    # task_reject_on_worker_lost: процесс убит (OOM/kill -9) — тоже requeue,
    # иначе acks_late не спасает от SIGKILL (worker_lost результату не доверяем).
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Выделенные очереди: default (миграции, фото), specs (долгая загрузка
    # спеков площадок — 30+ минут на Ozon), xlsx_export (тяжёлый openpyxl),
    # kaspi_api (сетевые вызовы к Kaspi Shop API: импорт + поллинг
    # модерации — изолируем от миграций, Коммит 12) и uzum_api
    # (Коммит 14: write-джобы Uzum Seller Open API — сетевые вызовы к
    # Uzum, concurrency 1, изолированы от миграций/экспортов).
    # Спеки идут в отдельный воркер, чтобы миграции не стояли за ними в
    # общей очереди pool=solo (иначе миграция «зависает на 0%» на полчаса).
    task_default_queue="default",
    task_queues=(
        Queue("default", routing_key="default"),
        Queue("specs", routing_key="specs"),
        Queue("xlsx_export", routing_key="xlsx_export"),
        Queue("kaspi_api", routing_key="kaspi_api"),
        Queue("uzum_api", routing_key="uzum_api"),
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
        # Коммит 14: write-джобы Uzum — отдельная очередь (concurrency 1)
        "tasks.uzum_write_commit_task": {
            "queue": "uzum_api",
            "routing_key": "uzum_api",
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
        # Коммит 14: ретеншн ledger'а uzum_write_ops (180 дн.) и телеметрии
        # uzum_api_observations (90 дн.) — лёгкие DELETE, очередь default
        "tasks.purge_uzum_ops": {
            "queue": "default",
            "routing_key": "default",
        },
        "tasks.purge_uzum_observations": {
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
        # Коммит 14: те же слоты ретеншна для Uzum (одна задача — один слот,
        # разнесены с остальными чистками)
        "purge-uzum-ops": {
            "task": "tasks.purge_uzum_ops",
            "schedule": crontab(hour=3, minute=25),
        },
        "purge-uzum-observations": {
            "task": "tasks.purge_uzum_observations",
            "schedule": crontab(hour=3, minute=35),
        },
    },
)
