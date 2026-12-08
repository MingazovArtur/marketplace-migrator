"""Celery-beat задачи синхронизации (Коммит 15).

sync_tick — ежедневный тик планировщика (celery beat, 06:00 Europe/Moscow):
идемпотентен на (user, platform, date); Kaspi — регенерация полного
прайс-листа + подписанная ссылка + TG; авто-выгрузки НЕТ (feed — только
с consent Коммита 13) + feed-страж.

Коммит 15.1 (F1): плановая чистка ledger'а Коммита 13 (retention 180 дней)
переехала из тика в ОТДЕЛЬНУЮ задачу tasks.purge_kaspi_ops (03:10 MSK):
ретеншн-политики не смешиваются с бизнес-тиком — сбой чистки не роняет
прайс-листы, а тяжёлый DELETE не тормозит генерацию артефактов тика.

Запуск beat: docker compose up celery_beat (сервис добавлен в compose).
Без beat-воркера тик можно дёрнуть руками:
docker compose exec backend python -c "from tasks import sync_tick; sync_tick.apply().get()"
"""

import logging

from celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="tasks.sync_tick")
def sync_tick():
    """Ежедневный тик: полный прайс-лист Kaspi + TG-уведомления + feed-страж."""
    from services import sync_scheduler

    stats = sync_scheduler.run_sync_tick()
    logger.info("sync_tick: %s", stats)
    return stats
