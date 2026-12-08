"""Лист ожидания платных паков (Дельта 11.3, находка M2 ревью 08.12).

Выделенная подписка вместо PII в аналитике: раньше форма /pricing отправляла
email beacon-ом в product_events.props (аналитическая таблица без
consent/retention, публичный эндпоинт — любой мог вписать туда чужой
email). Теперь:

  - POST /api/public/waitlist (routers/public/_waitlist.py): валидация
    email + обязательный consent, запись в waitlist_signups с датой
    согласия, дубль → 200 идемпотентно (строка не трогается);
  - в funnel уходит ТОЛЬКО {utm_campaign, email_hash} — псевдоним
    sha256, как ip_hash (services/funnel.py);
  - rate-limit 5/сутки/IP: КАЖДАЯ попытка (валидная и нет) считается —
    аноним не должен бесплатно вписывать чужие адреса.

Хранилище счётчиков — общий Redis-клиент (core/redis_client.py), ключ
pubprev:rl:waitlist:day:{ip} (тот же неймспейс, что у лимитов превью).
Redis недоступен → 503 PUBLIC_STORE_UNAVAILABLE (fail-closed: без лимита
принимать подписки нельзя — это и есть анти-спам щит; авторизованный
контур не затрагивается).

Retention/purge (docs/engineering.md §19, политика /privacy): хранение
≤ 12 месяцев; удаление по запросу пользователя и плановая чистка —
scripts/purge_waitlist.py (вызывает purge_by_email / purge_stale).
"""

import logging
import re
from datetime import timedelta

import redis
from sqlalchemy.exc import IntegrityError

from core.config import settings
from core.exceptions import AppException
from core.redis_client import redis_client
from core.time import utcnow
from database.models import WaitlistSignup
from database.session import SessionLocal

logger = logging.getLogger(__name__)

# Тот же паттерн, что в артефакте /seo-waitlist.js (frontend/tools/seo/
# waitlist-script.mjs): домен обязан быть, TLD ≥ 2 символов, без пробелов
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")

# Суточный счётчик: атомарный INCR + EXPIRE (тот же приём, что
# core/rate_limit.py В-6/В-7 и services/public_preview.py — процесс,
# умерший между INCR и EXPIRE, не оставляет счётчик без TTL)
_INCR_WITH_TTL = """
local c = redis.call('INCR', KEYS[1])
if c == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return c
"""

# Регистрация Lua-скрипта — на ВЫЗОВЕ лимита, а не на импорте модуля:
# тесты подменяют redis_client целиком, и скрипт должен привязаться к
# подмене (тот же приём, что public_preview._atomic_incr_with_ttl).


def _waitlist_error(code: str, status_code: int, message: str, headers: dict | None = None):
    """Конверт ошибок публичного контура: {error:{code,message,details}}."""
    return AppException(
        message=message, status_code=status_code, error_code=code, details={}, headers=headers
    )


def normalize_email(raw: str) -> str:
    """strip + lower + проверка формата → нормализованный адрес.

    Нормализация до проверки уникальности: «User@Example.com » и
    «user@example.com» — один и тот же подписчик (идемпотентность).
    Некорректный адрес → 400 INVALID_EMAIL.
    """
    email = (raw or "").strip().lower()[:254]
    if not EMAIL_RE.match(email):
        raise _waitlist_error(
            "INVALID_EMAIL",
            400,
            "Проверьте адрес электронной почты — похоже, в нём опечатка.",
        )
    return email


def check_waitlist_rate_limit(ip: str) -> None:
    """Лимит подписок: PUBLIC_WAITLIST_PER_DAY в сутки с одного IP.

    Считаем КАЖДУЮ попытку (валидную и нет) — как лимит загрузок превью:
    аноним не должен бесплатно перебирать/вписывать чужие адреса. Свой
    счётчик вместо slowapi: нужны точный код RATE_LIMITED в конверте,
    заголовок Retry-After и предсказуемые тесты.
    """
    day_key = f"pubprev:rl:waitlist:day:{ip}"
    try:
        script = redis_client.register_script(_INCR_WITH_TTL)
        day_count = int(script([day_key], [86400]))
    except redis.RedisError as e:
        logger.warning("waitlist: Redis недоступен: %s", e)
        raise _waitlist_error(
            "PUBLIC_STORE_UNAVAILABLE",
            503,
            "Сервис подписки временно недоступен — попробуйте позже",
        ) from e

    if day_count > settings.PUBLIC_WAITLIST_PER_DAY:
        try:
            ttl = int(redis_client.ttl(day_key))
            retry = ttl if ttl > 0 else 3600
        except redis.RedisError:
            retry = 3600
        raise _waitlist_error(
            "RATE_LIMITED",
            429,
            f"Слишком много попыток: не более {settings.PUBLIC_WAITLIST_PER_DAY} "
            "подписок в сутки с одного IP",
            headers={"Retry-After": str(retry)},
        )


def signup(email: str, utm_campaign: str | None) -> bool:
    """Записать подписку. True — создана, False — дубль (идемпотентно).

    Дубль НЕ трогает существующую строку: первая запись и её consent_at
    юридически значимы (повторный submit с другой меткой кампании не
    перезаписывает историю согласия). Гонка двух параллельных запросов
    на один адрес закрывается UNIQUE(email): проигравший IntegrityError
    трактует как дубль.
    """
    utm = (
        {"utm_campaign": utm_campaign.strip()[:128]}
        if utm_campaign and utm_campaign.strip()
        else {}
    )
    with SessionLocal() as db:
        exists = db.query(WaitlistSignup.id).filter(WaitlistSignup.email == email).first()
        if exists:
            return False
        try:
            db.add(WaitlistSignup(email=email, utm=utm))
            db.commit()
            return True
        except IntegrityError:
            # Параллельный insert того же адреса выиграл гонку — это дубль
            db.rollback()
            return False


def purge_by_email(email: str) -> int:
    """Удалить подписку по точному адресу (запрос пользователя, /privacy п. 6).

    Email нормализуется тем же правилом, что при записи. Возвращает
    количество удалённых строк (0 — не найдено).
    """
    normalized = (email or "").strip().lower()[:254]
    with SessionLocal() as db:
        deleted = (
            db.query(WaitlistSignup)
            .filter(WaitlistSignup.email == normalized)
            .delete(synchronize_session=False)
        )
        db.commit()
        return int(deleted)


def purge_stale(months: int | None = None) -> int:
    """Плановая чистка по retention: подписки старше `months` месяцев.

    Политика /privacy: хранение ≤ 12 месяцев с момента подписки —
    уведомление о запуске паков либо уже отправлено, либо адрес неактуален.

    Коммит 15.1 (F1): months=None → WAITLIST_RETENTION_MONTHS из настроек
    (12 по умолчанию) — задача beat tasks.purge_waitlist и CLI-скрипт
    работают с одной политикой, не дублируя магическое число. months < 1
    трактуется как «политика выключена» — защита от опечатки в .env,
    которая одним значением стёрла бы весь лист ожидания.
    """
    if months is None:
        months = settings.WAITLIST_RETENTION_MONTHS
    if months < 1:
        logger.warning("waitlist: purge_stale пропущен — WAITLIST_RETENTION_MONTHS=%r", months)
        return 0
    cutoff = utcnow() - timedelta(days=30 * months)
    with SessionLocal() as db:
        deleted = (
            db.query(WaitlistSignup)
            .filter(WaitlistSignup.created_at < cutoff)
            .delete(synchronize_session=False)
        )
        db.commit()
    if deleted:
        logger.info("waitlist: purge_stale удалил %d подписок (retention %d мес.)", deleted, months)
    return int(deleted)
