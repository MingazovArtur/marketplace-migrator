"""Хранилище токенов Kaspi Shop API — BYO, MultiFernet (Коммит 12).

Схема шифрования: MultiFernet поверх Fernet (AES-128-CBC + HMAC).
Действующий ключ — KASPI_TOKEN_ENC_KEY; KASPI_TOKEN_ENC_KEYS — полный
список через запятую (действующий + предыдущие): ротация ключей без
даунтайма — расшифровка пробует все, новые записи шифруются первым.

Формат строки: "mf1:<multi-fernet-token>". Значение без префикса —
legacy-plaintext не поддерживаем: таблица новая, компромиссов нет
(в отличие от core/crypto.py, который мигрировал старые payload'ы).

Правила контура (проверяются тестами):
  - наружу токен НЕ выходит: API отдаёт только маску masked_last4;
  - в логах токена нет: vault логирует user_id + маску;
  - флаг KASPI_API_ENABLED=False → save_credential отвечает 404
    KASPI_API_DISABLED (как и весь контур: флаг не включён — токены
    не принимаем и в БД не пишем);
  - прод + флаг + без ключей шифрования заблокирован fail-fast
    (core/config.py ensure_production_security).
"""

import logging

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from core.config import settings
from core.exceptions import AppException
from core.time import utcnow
from database.models import KaspiCredential
from database.session import SessionLocal

logger = logging.getLogger(__name__)

_PREFIX = "mf1:"


def _load_keys() -> list[bytes]:
    """Список Fernet-ключей: KASPI_TOKEN_ENC_KEYS (все) + KASPI_TOKEN_ENC_KEY.

    Первый ключ — ДЕЙСТВУЮЩИЙ (шифрование); остальные — только расшифровка
    (ротация). Дубликаты и пустые значения выкидываем, порядок сохраняем.
    """
    raw_list = [k.strip() for k in (settings.KASPI_TOKEN_ENC_KEYS or "").split(",")]
    single = (settings.KASPI_TOKEN_ENC_KEY or "").strip()
    ordered = []
    for key in ([single] if single else []) + [k for k in raw_list if k]:
        if key not in ordered:
            ordered.append(key)
    keys = []
    for key in ordered:
        try:
            keys.append(key.encode("ascii"))
        except UnicodeEncodeError:
            logger.warning("kaspi_credentials: не-ASCII ключ шифрования пропущен")
    return keys


def encrypt_token(token: str) -> str:
    """Зашифровать токен MultiFernet'ом (первый ключ — действующий)."""
    keys = _load_keys()
    if not keys:
        raise AppException(
            message=(
                "Ключи шифрования токенов не настроены (KASPI_TOKEN_ENC_KEY). "
                "Администратор должен задать их в .env, прежде чем принимать "
                "токены продавцов."
            ),
            status_code=503,
            error_code="KASPI_VAULT_UNCONFIGURED",
        )
    mf = MultiFernet([Fernet(k) for k in keys])
    return _PREFIX + mf.encrypt(token.encode("utf-8")).decode("ascii")


def decrypt_token(token_enc: str) -> str:
    """Расшифровать токен. Подмена/порча → ValueError (падаем громко)."""
    if not token_enc or not token_enc.startswith(_PREFIX):
        raise ValueError("Токен Kaspi хранится в неизвестном формате — перезадайте его")
    keys = _load_keys()
    if not keys:
        raise ValueError("Ключи шифрования токенов не настроены — нельзя расшифровать")
    mf = MultiFernet([Fernet(k) for k in keys])
    try:
        return mf.decrypt(token_enc[len(_PREFIX) :].encode("ascii")).decode("utf-8")
    except InvalidToken as e:
        raise ValueError("Не удалось расшифровать токен Kaspi (ключи сменились?)") from e


def mask_token(token: str) -> str:
    """Маска для UI: «••••1234». Сам токен наружу не выходит."""
    tail = (token or "")[-4:]
    return f"••••{tail}" if tail else "••••"


# ==================== CRUD (sync SessionLocal — celery/роутеры через to_thread) ====================


def get_active_credential(user_id: int) -> KaspiCredential | None:
    """Действующий токен пользователя (revoked — не считается)."""
    with SessionLocal() as db:
        row = (
            db.query(KaspiCredential)
            .filter(
                KaspiCredential.user_id == user_id,
                KaspiCredential.revoked_at.is_(None),
            )
            .order_by(KaspiCredential.id.desc())
            .one_or_none()
        )
        if row is None:
            return None
        db.expunge(row)
        return row


def get_active_token(user_id: int) -> str | None:
    """Расшифрованный токен или None (нет/отозван/флаг выключен).

    Гейт флага здесь же: контур выключен → токен «как бы отсутствует»
    (ни один вызов не должен расшифровывать токен при выключенном флаге).
    """

    if not settings.KASPI_API_ENABLED:
        return None
    row = get_active_credential(user_id)
    if row is None:
        return None
    return decrypt_token(row.token_enc)


def save_credential(user_id: int, token: str, *, check_ok: bool) -> dict:
    """Сохранить токен: старый отзывается, новый становится действующим.

    Один действующий токен на пользователя: unique-индекс на
    (user_id) WHERE revoked_at IS NULL. Вызывается ТОЛЬКО после живой
    проверки токена в Kaspi (validate_token) — check_ok фиксирует её
    результат для UI.
    """
    token_enc = encrypt_token(token)
    masked = mask_token(token)
    now = utcnow()
    with SessionLocal() as db:
        db.query(KaspiCredential).filter(
            KaspiCredential.user_id == user_id,
            KaspiCredential.revoked_at.is_(None),
        ).update({"revoked_at": now}, synchronize_session=False)
        db.add(
            KaspiCredential(
                user_id=user_id,
                token_enc=token_enc,
                masked_last4=masked,
                last_checked_at=now,
                last_check_ok=check_ok,
            )
        )
        db.commit()
    # маска в лог — не токен (инвариант: токен не попадает в логи)
    logger.info("kaspi_credentials: сохранён токен user=%s mask=%s", user_id, masked)
    _invalidate_spec_cache(user_id)
    return {"has_token": True, "masked_last4": masked, "last_checked_at": now.isoformat()}


def revoke_credential(user_id: int) -> bool:
    """Отозвать действующий токен (история остаётся). True — был токен."""
    now = utcnow()
    with SessionLocal() as db:
        updated = (
            db.query(KaspiCredential)
            .filter(
                KaspiCredential.user_id == user_id,
                KaspiCredential.revoked_at.is_(None),
            )
            .update({"revoked_at": now}, synchronize_session=False)
        )
        db.commit()
    if updated:
        logger.info("kaspi_credentials: токен отозван user=%s", user_id)
        _invalidate_spec_cache(user_id)
    return bool(updated)


def credential_info(user_id: int) -> dict:
    """Публичная информация о токене: маска + время проверки (не токен!)."""
    row = get_active_credential(user_id)
    if row is None:
        return {"has_token": False}
    return {
        "has_token": True,
        "masked_last4": row.masked_last4,
        "last_checked_at": row.last_checked_at.isoformat() if row.last_checked_at else None,
        "last_check_ok": row.last_check_ok,
    }


def _invalidate_spec_cache(user_id: int) -> None:
    """Кэш спеков привязан к токену: смена/отзыв → чистим (kaspi_specs)."""
    try:
        from services import kaspi_specs

        kaspi_specs.invalidate(user_id)
    except Exception:  # pragma: no cover — кэш не должен ронять сохранение
        logger.warning("kaspi_credentials: не удалось сбросить кэш спеков user=%s", user_id)
