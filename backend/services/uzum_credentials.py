"""Хранилище ключей Uzum Seller Open API — BYO (Коммит 14, прод-бета).

Криптография — services/token_vault.py (MultiFernet, формат "mf1:",
действующий ключ UZUM_TOKEN_ENC_KEY + ротация UZUM_TOKEN_ENC_KEYS).
Правила контура (проверяются тестами):
  - наружу ключ НЕ выходит: API отдаёт только маску «••••1234»;
  - в логах ключа нет: пишем user_id + маску;
  - флаг UZUM_API_ENABLED=False → ключ «не существует» (гейт в
    get_active_token, как у Kaspi);
  - prod + флаг + без ключей шифрования — fail-fast на старте HTTP
    (core/config.py ensure_production_security, Коммит 14).

Отличие от Kaspi (по ТЗ Коммита 14): одна строка на пользователя
(UNIQUE user_id) со статусной машиной active|paused|edit_denied|
revoked вместо истории строк с revoked_at. edit_denied ставится
write-контуром при 403 SKU_UPDATE на первом live-commit; пользователь
меняет статус сам, добавив новый ключ (save сбрасывает в active).

Сессии: sync SessionLocal — роутеры зовут через asyncio.to_thread.
"""

import logging
from datetime import datetime

from core.config import settings
from core.exceptions import AppException
from core.time import utcnow
from database.models import UzumCredential
from database.session import SessionLocal
from services import token_vault

logger = logging.getLogger(__name__)

STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"
STATUS_EDIT_DENIED = "edit_denied"
STATUS_REVOKED = "revoked"

# Статусы, в которых ключ считается «действующим» для чтения
_USABLE = (STATUS_ACTIVE, STATUS_PAUSED, STATUS_EDIT_DENIED)


def _load_keys() -> list[bytes]:
    return token_vault.load_keys(settings.UZUM_TOKEN_ENC_KEY, settings.UZUM_TOKEN_ENC_KEYS)


def encrypt_token(token: str) -> str:
    keys = _load_keys()
    if not keys:
        raise AppException(
            message=(
                "Ключи шифрования не настроены (UZUM_TOKEN_ENC_KEY). "
                "Администратор должен задать их в .env, прежде чем принимать "
                "ключи продавцов Uzum."
            ),
            status_code=503,
            error_code="UZUM_VAULT_UNCONFIGURED",
        )
    return token_vault.encrypt(token, keys)


def decrypt_token(token_enc: str) -> str:
    keys = _load_keys()
    if not keys:
        raise ValueError("Ключи шифрования не настроены — нельзя расшифровать")
    return token_vault.decrypt(token_enc, keys)


def mask_token(token: str) -> str:
    return token_vault.mask_token(token)


# ==================== CRUD ====================


def get_credential(user_id: int) -> UzumCredential | None:
    """Строка ключа пользователя (включая revoked — для info/статусов)."""
    with SessionLocal() as db:
        row = db.query(UzumCredential).filter(UzumCredential.user_id == user_id).one_or_none()
        if row is None:
            return None
        db.expunge(row)
        return row


def get_active_credential(user_id: int) -> UzumCredential | None:
    """Действующий ключ (revoked не считается; edit_denied — считается:
    чтение диагностикой доступно, запись остановит write-контур)."""
    row = get_credential(user_id)
    if row is None or row.status == STATUS_REVOKED:
        return None
    return row


def get_active_token(user_id: int) -> str | None:
    """Расшифрованный ключ или None (нет/отозван/флаг выключен).

    Гейт флага здесь: выключенный контур не расшифровывает ключи
    НИКОГДА (включая отложенные celery-задачи, поставленные до
    выключения).
    """
    if not settings.UZUM_API_ENABLED:
        return None
    row = get_active_credential(user_id)
    if row is None:
        return None
    return decrypt_token(row.token_enc)


def save_credential(user_id: int, token: str, *, shops: list[dict] | None = None) -> dict:
    """Сохранить ключ (живая проверка GET /v1/shops уже пройдена роутером).

    Upsert единственной строки пользователя: новый ключ = active
    (сбрасывает edit_denied/paused), фиксирует shops_cache_at.
    """
    token_enc = encrypt_token(token)
    masked = mask_token(token)
    now = utcnow()
    with SessionLocal() as db:
        row = db.query(UzumCredential).filter(UzumCredential.user_id == user_id).one_or_none()
        if row is None:
            row = UzumCredential(user_id=user_id)
            db.add(row)
        row.token_enc = token_enc
        row.token_last4 = masked
        row.status = STATUS_ACTIVE
        row.shops_cache_at = now
        row.last_used_at = now
        db.commit()
    logger.info("uzum_credentials: сохранён ключ user=%s mask=%s", user_id, masked)
    _purge_caches(user_id)
    return credential_info(user_id)


def revoke_credential(user_id: int) -> bool:
    """Отозвать ключ: status=revoked + чистка кэшей. True — ключ был."""
    with SessionLocal() as db:
        updated = (
            db.query(UzumCredential)
            .filter(UzumCredential.user_id == user_id, UzumCredential.status != STATUS_REVOKED)
            .update({"status": STATUS_REVOKED, "updated_at": utcnow()}, synchronize_session=False)
        )
        db.commit()
    if updated:
        logger.info("uzum_credentials: ключ отозван user=%s", user_id)
        _purge_caches(user_id)
    return bool(updated)


def set_status(user_id: int, status: str) -> bool:
    """Сменить статус (edit_denied из write-контура; paused — ручной)."""
    if status not in (STATUS_ACTIVE, STATUS_PAUSED, STATUS_EDIT_DENIED, STATUS_REVOKED):
        raise ValueError(f"Недопустимый статус uzum_credentials: {status!r}")
    with SessionLocal() as db:
        updated = (
            db.query(UzumCredential)
            .filter(UzumCredential.user_id == user_id, UzumCredential.status != STATUS_REVOKED)
            .update({"status": status, "updated_at": utcnow()}, synchronize_session=False)
        )
        db.commit()
    if status == STATUS_EDIT_DENIED and updated:
        logger.warning("uzum_credentials: ключ без права записи (403 SKU_UPDATE) user=%s", user_id)
    return bool(updated)


def accept_consent(user_id: int) -> datetime | None:
    """Зафиксировать согласие на live-изменения (первый commit с consent).

    Возвращает consent_at (существующий или новый). Идемпотентно:
    повторный commit consent не перезаписывает.
    """
    now = utcnow()
    with SessionLocal() as db:
        row = db.query(UzumCredential).filter(UzumCredential.user_id == user_id).one_or_none()
        if row is None:
            return None
        if row.consent_at is None:
            row.consent_at = now
            db.commit()
            logger.info("uzum_credentials: зафиксирован consent user=%s", user_id)
        return row.consent_at


def mark_used(user_id: int) -> None:
    """Коснуться last_used_at (диагностика/commit — не на каждый вызов)."""
    try:
        with SessionLocal() as db:
            db.query(UzumCredential).filter(UzumCredential.user_id == user_id).update(
                {"last_used_at": utcnow()}, synchronize_session=False
            )
            db.commit()
    except Exception:  # pragma: no cover — телеметрия использования не роняет контур
        logger.warning("uzum_credentials: не удалось обновить last_used_at user=%s", user_id)


def credential_info(user_id: int) -> dict:
    """Публичная информация: маска + статусы (не ключ!)."""
    row = get_credential(user_id)
    if row is None or row.status == STATUS_REVOKED:
        return {
            "has_token": False,
            # consent не зафиксирован (нет строки ключа) — честно требуем
            "consent_required": True,
            "beta": True,
            "enabled": settings.UZUM_API_ENABLED,
        }
    return {
        "has_token": True,
        "masked_last4": row.token_last4,
        "status": row.status,
        "shops_cache_at": row.shops_cache_at.isoformat() if row.shops_cache_at else None,
        "consent_at": row.consent_at.isoformat() if row.consent_at else None,
        "consent_required": row.consent_at is None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "beta": True,
        "enabled": settings.UZUM_API_ENABLED,
    }


def _purge_caches(user_id: int) -> None:
    """Кэши контура привязаны к ключу: смена/отзыв → чистим Redis."""
    try:
        from core.redis_client import redis_client

        for pattern in (
            f"uzum:api:shops:{user_id}",
            f"uzum:api:bucket:{user_id}",
            f"uzum:api:sku:{user_id}:*",
            f"uzum:api:stocks:{user_id}:*",
        ):
            if pattern.endswith("*"):
                for key in redis_client.scan_iter(match=pattern):
                    redis_client.delete(key)
            else:
                redis_client.delete(pattern)
    except Exception:  # pragma: no cover — кэш не должен ронять сохранение
        logger.warning("uzum_credentials: не удалось сбросить кэши user=%s", user_id)
