"""Уведомления пользователей (Коммит 13: каркас, Коммит 15: Telegram).

Принципы (ТЗ):
  - fire-and-forget: уведомление НИКОГДА не роняет бизнес-операцию;
  - в сообщениях НЕТ секретов (токены, пароли) и ПДн лишних профилей;
  - rate-limit на чат — на стороне транспорта (telegram.py, Коммит 15).

Коммит 13 заводит интерфейс (log-only), чтобы feed/тикеры могли звать
notify() до появления TG: алерт о stale-снапшоте обязан существовать с
первого дня авто-feed, иначе инвариант «частичный файл не отдаём»
остаётся невидимым для продавца.
"""

import logging

logger = logging.getLogger(__name__)


def notify(user_id: int, kind: str, text: str) -> bool:
    """Отправить уведомление пользователю. True — доставлено транспортом.

    kind: kaspi_feed_stale | kaspi_moderation | sync_pricelist_ready |
          sync_job_done | sync_job_failed | quota_exhausted | ...
    """
    # Коммит 15 подключает сюда Telegram (tg_chat_id из user_sync_settings);
    # до этого — журнал операции (виден админу и в логах деплоя)
    logger.info("notify user=%s kind=%s: %s", user_id, kind, text)
    try:
        from services import telegram

        return telegram.send_to_user(user_id, kind, text)
    except ImportError:
        return False
    except Exception:  # noqa: BLE001 — уведомление не роняет операцию
        logger.warning("notify user=%s kind=%s — транспорт недоступен", user_id, kind)
        return False
