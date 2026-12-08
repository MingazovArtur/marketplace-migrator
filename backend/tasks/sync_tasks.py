"""Celery-beat задачи синхронизации (Коммит 15).

sync_tick — ежедневный тик планировщика (celery beat, 06:00 Europe/Moscow):
идемпотентен на (user, platform, date); Kaspi — регенерация полного
прайс-листа + подписанная ссылка + TG; авто-выгрузки НЕТ (feed — только
с consent Коммита 13). Заодно — плановая чистка ledger'а Коммита 13
(retention 180 дней) и feed-страж.

Запуск beat: docker compose up celery_beat (сервис добавлен в compose).
Без beat-воркера тик можно дёрнуть руками:
docker compose exec backend python -c "from tasks import sync_tick; sync_tick.apply().get()"
"""

import logging

from celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="tasks.sync_tick")
def sync_tick():
    """Ежедневный тик: полный прайс-лист Kaspi + TG-уведомления + ретеншн."""
    from services import kaspi_write, sync_scheduler

    stats = sync_scheduler.run_sync_tick()
    purged = kaspi_write.purge_old_ops()
    logger.info("sync_tick: %s, purged_ops=%d", stats, purged)
    return stats
