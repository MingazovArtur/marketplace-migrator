"""Celery-beat задачи ретеншна (Коммит 15.1, находка F1 ревью 08.12).

Проблема F1: purge_old_ops (kaspi_write_ops, 180 дней) и чистка листа
ожидания (waitlist_signups, 12 мес.) существовали, но вызывались ТОЛЬКО
вручную (scripts/ + вызов из sync-тика); beat_schedule содержал один
sync-daily-tick. Политика retention «есть на бумаге, нет в рантайме» —
152-ФЗ риск: сроки хранения из /privacy не соблюдаются без человека.

Расписание (Europe/Moscow, разнесено с sync-тиком 06:00 и между собой):
  03:10  tasks.purge_kaspi_ops   — терминальные kaspi_write_ops старше
                                   OP_RETENTION_DAYS (180 дн.);
  03:20  tasks.purge_waitlist    — waitlist_signups старше
                                   WAITLIST_RETENTION_MONTHS (12 мес.).

Обе задачи идемпотентны (повторный прогон удаляет 0), очередь default
(лёгкие DELETE по индексу, не заслуживают отдельного воркера),
acks_late + autoretry с backoff: сбой БД в 03:10 не должен ждать
вмешательства человека до следующей ночи.

Ручной прогон (без beat-воркера):
  docker compose exec backend python -c \
    "from tasks import purge_kaspi_ops, purge_waitlist; \
     purge_kaspi_ops.apply().get(); purge_waitlist.apply().get()"
"""

import logging

from celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(
    name="tasks.purge_kaspi_ops",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
    acks_late=True,
)
def purge_kaspi_ops() -> int:
    """Ретеншн ledger'а Kaspi: только терминальные статусы, старше 180 дн.

    pending/failed переживают чистку НИКОГДА не удаляются — см.
    services/kaspi_write.py::purge_old_ops (retry-цепочка + аудит).
    """
    from services import kaspi_write

    removed = kaspi_write.purge_old_ops()
    logger.info("purge_kaspi_ops: удалено терминальных операций: %d", removed)
    return removed


@celery_app.task(
    name="tasks.purge_waitlist",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
    acks_late=True,
)
def purge_waitlist() -> int:
    """Ретеншн листа ожидания паков: подписки старше N месяцев (§19, /privacy).

    Мес. берутся из WAITLIST_RETENTION_MONTHS (default 12) — единая
    политика для beat-задачи и CLI (services/waitlist.py::purge_stale).
    """
    from services.waitlist import purge_stale

    removed = purge_stale()
    logger.info("purge_waitlist: удалено подписок: %d", removed)
    return removed


@celery_app.task(
    name="tasks.purge_uzum_ops",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
    acks_late=True,
)
def purge_uzum_ops() -> int:
    """Ретеншн ledger'а Uzum write-операций: терминальные старше 180 дн.

    Коммит 14 (образец Коммита 15.1): pending/failed никогда не удаляются
    — см. services/uzum_write.py::purge_old_ops.
    """
    from services import uzum_write

    removed = uzum_write.purge_old_ops()
    logger.info("purge_uzum_ops: удалено терминальных операций: %d", removed)
    return removed


@celery_app.task(
    name="tasks.purge_uzum_observations",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=3,
    acks_late=True,
)
def purge_uzum_observations() -> int:
    """Ретеншн телеметрии Uzum API: наблюдения старше 90 дней (ТЗ 14.5).

    Без ключей и ПДн, но вечное хранение не нужно — 152-ФЗ баланс.
    """
    from services import uzum_telemetry

    removed = uzum_telemetry.purge_old_observations()
    logger.info("purge_uzum_observations: удалено наблюдений: %d", removed)
    return removed
