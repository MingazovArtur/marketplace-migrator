"""Общий MultiFernet-хранилище BYO-токенов маркетплейсов.

Выделено из services/kaspi_credentials.py (Коммит 12) при появлении
второго потребителя — Uzum Seller Open API (Коммит 14): схема шифрования
и правила ротации одинаковы, дублировать 60 строк криптокода в каждом
контуре опаснее, чем shared-модуль.

Схема: MultiFernet поверх Fernet (AES-128-CBC + HMAC). Действующий ключ
шифрует, полный список расшифровывает (ротация без даунтайма). Формат
строки: "mf1:<multi-fernet-token>". Значение без префикса — legacy-
plaintext НЕ поддерживается: таблицы credential-контуров новые,
компромиссов нет (в отличие от core/crypto.py, который мигрировал
старые celery-payload'ы).

Модуль не знает имён env-переменных: контур передаёт список ключей
(acting + rotation) сам, а значит и свои коды ошибок навешивает сам
(kaspi → KASPI_VAULT_UNCONFIGURED, uzum → UZUM_VAULT_UNCONFIGURED).
"""

import logging

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

logger = logging.getLogger(__name__)

_PREFIX = "mf1:"


def load_keys(active: str, rotation: str) -> list[bytes]:
    """Список Fernet-ключей: действующий первым, затем ротационные.

    Первый ключ — ДЕЙСТВУЮЩИЙ (шифрование); остальные — только
    расшифровка. Дубликаты и пустые значения выкидываем, порядок
    сохраняем. Не-ASCII ключи пропускаем с предупреждением.
    """
    raw_list = [k.strip() for k in (rotation or "").split(",")]
    single = (active or "").strip()
    ordered = []
    for key in ([single] if single else []) + [k for k in raw_list if k]:
        if key not in ordered:
            ordered.append(key)
    keys = []
    for key in ordered:
        try:
            keys.append(key.encode("ascii"))
        except UnicodeEncodeError:
            logger.warning("token_vault: не-ASCII ключ шифрования пропущен")
    return keys


def encrypt(token: str, keys: list[bytes]) -> str:
    """Зашифровать токен MultiFernet'ом (первый ключ — действующий)."""
    if not keys:
        raise ValueError("Ключи шифрования не настроены")
    return _PREFIX + MultiFernet([Fernet(k) for k in keys]).encrypt(token.encode("utf-8")).decode(
        "ascii"
    )


def decrypt(value: str, keys: list[bytes]) -> str:
    """Расшифровать токен. Подмена/порча/чужие ключи → ValueError."""
    if not value or not value.startswith(_PREFIX):
        raise ValueError("Токен хранится в неизвестном формате — перезадайте его")
    if not keys:
        raise ValueError("Ключи шифрования не настроены — нельзя расшифровать")
    try:
        return (
            MultiFernet([Fernet(k) for k in keys])
            .decrypt(value[len(_PREFIX) :].encode("ascii"))
            .decode("utf-8")
        )
    except InvalidToken as e:
        raise ValueError("Не удалось расшифровать токен (ключи сменились?)") from e


def mask_token(token: str) -> str:
    """Маска для UI: «••••1234». Сам токен наружу не выходит."""
    tail = (token or "")[-4:]
    return f"••••{tail}" if tail else "••••"
