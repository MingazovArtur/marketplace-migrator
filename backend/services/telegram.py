"""Telegram-бот уведомлений (Коммит 15).

Инварианты (ТЗ):
  - БЕЗ секретов и лишних ПДн в сообщениях: тексты формируют вызывающие
    (kaspi_feed/sync_scheduler/…), scrub() дополнительно вычищает
    известные формы токенов Kaspi/бота из текста — двойная защита;
  - rate-limit на чат: TG_PER_CHAT_PER_HOUR/час (Redis-счётчик) — бот
    не должен превратиться в спам;
  - фиксированный origin api.telegram.org (SSRF-инвариант core/ssrf.py:
    захардкоженный API-хост вне контроля пользователя), без редиректов,
    таймаут 10 с;
  - fire-and-forget: сбой отправки логируется и проглатывается —
    уведомление никогда не роняет бизнес-операцию;
  - TG_BOT_TOKEN пуст → send честно возвращает False (контур выключен).

chat_id берётся из user_sync_settings (opt-in пользователя).
"""

import logging
import re
from datetime import UTC, datetime

import httpx

from core.config import settings
from core.redis_client import redis_client

logger = logging.getLogger(__name__)

TG_ORIGIN = "https://api.telegram.org"
TG_TIMEOUT_SEC = 10.0
MAX_MESSAGE_LEN = 3500  # лимит TG — 4096, режем с запасом на подпись

# Известные формы секретов: вычищаем из текста сообщения (страховка)
_SECRET_PATTERNS = (
    re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{20,}"),  # токен бота в URL-форме
    re.compile(r"\b(kps|kaspi)[-_][A-Za-z0-9_-]{16,}\b", re.IGNORECASE),  # наши токены
    re.compile(r"X-Auth-Token\s*[:=]\s*\S+", re.IGNORECASE),
)

_INCR_WITH_TTL = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return c
"""


def scrub(text: str) -> str:
    """Вычистить известные формы секретов из текста уведомления."""
    cleaned = text or ""
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[скрыто]", cleaned)
    return cleaned[:MAX_MESSAGE_LEN]


def _rate_key(chat_id: str) -> str:
    hour = datetime.now(UTC).strftime("%Y%m%d%H")
    return f"tg:rl:{chat_id}:{hour}"


def _rate_ok(chat_id: str) -> bool:
    try:
        used = int(redis_client.get(_rate_key(chat_id)) or 0)
    except Exception:  # pragma: no cover — Redis недоступен
        return True  # fail-open: уведомление важнее лимита при сбое Redis
    return used < max(1, int(settings.TG_PER_CHAT_PER_HOUR))


def _rate_spend(chat_id: str) -> None:
    try:
        redis_client.eval(_INCR_WITH_TTL, 1, _rate_key(chat_id), 2 * 3600)
    except Exception:  # pragma: no cover
        logger.warning("telegram: не удалось списать rate-limit чата %s", chat_id)


def configured() -> bool:
    return bool((settings.TG_BOT_TOKEN or "").strip())


def send_message(chat_id: str, text: str) -> bool:
    """Одно сообщение в чат. False — не отправлено (токена нет/лимит/сбой)."""
    token = (settings.TG_BOT_TOKEN or "").strip()
    if not token or not chat_id:
        return False
    if not _rate_ok(chat_id):
        logger.info("telegram: чат %s превысил лимит сообщений — пропускаем", chat_id)
        return False

    # Токен бота живёт ТОЛЬКО в URL пути к api.telegram.org (единственный
    # способ вызова Bot API) — в тексте сообщения и логах его нет
    url = f"{TG_ORIGIN}/bot{token}/sendMessage"
    try:
        with httpx.Client(timeout=TG_TIMEOUT_SEC, follow_redirects=False) as client:
            resp = client.post(
                url,
                json={"chat_id": chat_id, "text": scrub(text), "disable_web_page_preview": True},
            )
        _rate_spend(chat_id)
        if resp.status_code >= 400:
            logger.warning("telegram: %s для чата %s", resp.status_code, chat_id)
            return False
        return True
    except httpx.HTTPError as e:
        logger.warning("telegram: сеть — %s", e)
        return False


def send_to_user(user_id: int, kind: str, text: str) -> bool:
    """Уведомление пользователю в его opt-in чат (вызов из notifications.py)."""
    from database.models import UserSyncSettings
    from database.session import SessionLocal

    with SessionLocal() as db:
        row = (
            db.query(UserSyncSettings)
            .filter(
                UserSyncSettings.user_id == user_id,
                UserSyncSettings.tg_chat_id.isnot(None),
                UserSyncSettings.tg_consent_at.isnot(None),
            )
            .order_by(UserSyncSettings.id.desc())
            .first()
        )
        chat_id = row.tg_chat_id if row else None
    if not chat_id:
        return False
    return send_message(chat_id, f"[{kind}] {text}" if kind else text)
