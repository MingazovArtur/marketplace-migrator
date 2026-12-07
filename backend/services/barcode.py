"""Валидация штрихкодов для Kaspi НКТ (Коммит 11, файловая полоса).

Гайд Kaspi (docs/kaspi-api.md §4): barcode в НКТ — 8–14 символов; статус
INCORRECT_BARCODE приходит при выходе за диапазон. Стандарты GS1, которые
проверяются контрольной цифрой: EAN-13 (13), UPC-A (12), EAN-8 (8).
Остальные длины диапазона (9–11, 14) — «не-EAN формат»: контрольную цифру
проверить нельзя, честно помечаем предупреждением (checksum_warning),
валидацию длины это не отменяет.

Функции чистые (без БД/сети) — покрываются юнит-тестами напрямую.
"""

import re

# Гайд §4: 8–14 символов (INCORRECT_BARCODE за пределами диапазона)
BARCODE_MIN_LEN = 8
BARCODE_MAX_LEN = 14

_DIGITS_RE = re.compile(r"^\d+$")

# Длины с алгоритмом GS1 mod-10 (контрольная цифра)
_GS1_LENGTHS = {8: "EAN-8", 12: "UPC-A", 13: "EAN-13"}


def _gs1_checksum_ok(digits: str) -> bool:
    """Контрольная цифра GS1 mod-10 (EAN/UPC): вес 3 на нечётных с конца."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        weight = 3 if i % 2 == 1 else 1
        total += int(ch) * weight
    return total % 10 == 0


def validate_barcode(barcode: str | None) -> dict:
    """Полная проверка штрихкода для Kaspi.

    Возвращает словарь:
      value        — нормализованное значение (strip) или '';
      valid        — проходит требование НКТ «8–14 символов»;
      standard     — 'EAN-13' | 'UPC-A' | 'EAN-8' | None (не-EAN длина);
      checksum_ok  — контрольная цифра сошлась (None — проверить нельзя);
      level        — 'ok' | 'warn' | 'error' — для бейджа в UI;
      hint         — человекочитаемое пояснение.

    Уровни: error — НКТ ответит INCORRECT_BARCODE; warn — длина в диапазоне,
    но это не EAN/UPC или контрольная цифра не сошлась (товар может не
    найтись в НКТ — статус NOT_FOUND с временным кодом); ok — GS1-формат
    с корректной контрольной цифрой.
    """
    value = (barcode or "").strip()
    if not value:
        return {
            "value": "",
            "valid": False,
            "standard": None,
            "checksum_ok": None,
            "level": "error",
            "hint": "Штрихкод не указан — для привязки к карточке Kaspi укажите его в товаре",
        }

    if not _DIGITS_RE.match(value):
        return {
            "value": value,
            "valid": False,
            "standard": None,
            "checksum_ok": None,
            "level": "error",
            "hint": "Штрихкод должен состоять только из цифр (требование НКТ)",
        }

    if not (BARCODE_MIN_LEN <= len(value) <= BARCODE_MAX_LEN):
        return {
            "value": value,
            "valid": False,
            "standard": None,
            "checksum_ok": None,
            "level": "error",
            "hint": (
                f"НКТ принимает штрихкоды из {BARCODE_MIN_LEN}–{BARCODE_MAX_LEN} символов, "
                f"здесь {len(value)} — НКТ ответит INCORRECT_BARCODE"
            ),
        }

    standard = _GS1_LENGTHS.get(len(value))
    if standard is None:
        return {
            "value": value,
            "valid": True,
            "standard": None,
            "checksum_ok": None,
            "level": "warn",
            "hint": (
                "Длина в допуске НКТ, но это не EAN-8/EAN-13/UPC-A: контрольную "
                "цифру проверить нельзя, товара может не оказаться в НКТ"
            ),
        }

    checksum_ok = _gs1_checksum_ok(value)
    if checksum_ok:
        return {
            "value": value,
            "valid": True,
            "standard": standard,
            "checksum_ok": True,
            "level": "ok",
            "hint": f"Валидный {standard} — привязка к НКТ пройдёт",
        }
    return {
        "value": value,
        "valid": True,
        "standard": standard,
        "checksum_ok": False,
        "level": "warn",
        "hint": f"Похоже на {standard}, но контрольная цифра не сходится — проверьте штрихкод",
    }


def ean13_checksum_digit(first12: str) -> str:
    """Контрольная цифра EAN-13 по первым 12 цифрам (для фикстур тестов)."""
    total = 0
    for i, ch in enumerate(first12):
        weight = 3 if i % 2 == 1 else 1
        total += int(ch) * weight
    return str((10 - total % 10) % 10)
