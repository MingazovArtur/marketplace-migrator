"""R58: дедупликация шаблонов — по наполнению и по названию.

Юнит-уровень (без БД/роутеров): name_key, content_fingerprint, find_duplicate
(включая ленивый fingerprint для записей до R58). Поведенческие сценарии
(409 от эндпоинтов) — в e2e/test_user_templates_flow.py и
test_specs_templates_flow.py.
"""

import io

from openpyxl import Workbook

from services.template_filler import (
    content_fingerprint,
    find_duplicate,
    name_key,
)


def _tpl_bytes(header, row, *, bold_header=False) -> bytes:
    """XLSX с одним листом «Список товаров», шапкой и строкой данных."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Список товаров"
    ws.append(header)
    ws.append(row)
    if bold_header:
        from openpyxl.styles import Font

        for c in ws[1]:
            c.font = Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


TPL_A = _tpl_bytes(["Артикул", "Наименование товара"], ["EXAMPLE-1", "Пример"])
# Тот же текст — те же ЗНАЧЕНИЯ (наполнение), но другой файл (форматирование)
TPL_A_FORMATTED = _tpl_bytes(
    ["Артикул", "Наименование товара"], ["EXAMPLE-1", "Пример"], bold_header=True
)
# Другое наполнение
TPL_B = _tpl_bytes(["Артикул", "Наименование товара"], ["EXAMPLE-2", "Другой состав"])


def test_name_key_normalizes_case_and_spaces():
    assert name_key("  Одежда / Футболки ") == name_key("одежда  /  ФУТБОЛКИ")
    assert name_key("Одежда / Футболки") != name_key("Одежда / Кроссовки")
    assert name_key("") == name_key(None)


def test_fingerprint_same_values_different_formatting_is_equal():
    """«По наполнению»: оформление в отпечаток не входит."""
    assert content_fingerprint(TPL_A) == content_fingerprint(TPL_A_FORMATTED)


def test_fingerprint_different_values_differs():
    assert content_fingerprint(TPL_A) != content_fingerprint(TPL_B)


def test_find_duplicate_by_content():
    entries = [
        {
            "platform": "yandex",
            "category_name": "Одежда / Футболки",
            "content_hash": None,
            "file": "yandex_odezhda.xlsx",
        }
    ]
    # reader возвращает байты «отсутствующего на диске» файла — тот же состав
    dup = find_duplicate(
        entries,
        "yandex",
        "Совсем другое название",
        content_fingerprint(TPL_A),
        reader=lambda m: TPL_A_FORMATTED,
    )
    assert dup["reason"] == "content"
    assert dup["existing_name"] == "Одежда / Футболки"


def test_find_duplicate_by_name():
    entries = [
        {
            "platform": "yandex",
            "category_name": "Одежда / Футболки",
            "content_hash": "hash-of-A",
            "file": "yandex_odezhda.xlsx",
        }
    ]
    # Наполнение другое (не совпало), но имя занято
    dup = find_duplicate(
        entries,
        "yandex",
        "одежда / ФУТБОЛКИ",
        content_fingerprint(TPL_B),
        reader=lambda m: TPL_B,
    )
    assert dup["reason"] == "name"
    assert dup["existing_name"] == "Одежда / Футболки"


def test_find_duplicate_none_when_fresh():
    entries = [
        {
            "platform": "yandex",
            "category_name": "Одежда / Футболки",
            "content_hash": "hash-of-A",
            "file": "yandex_odezhda.xlsx",
        }
    ]
    assert (
        find_duplicate(
            entries,
            "yandex",
            "Обувь / Кроссовки",
            content_fingerprint(TPL_B),
            reader=lambda m: TPL_B,
        )
        is None
    )


def test_find_duplicate_scoped_by_platform():
    """Тот же файл и то же имя на ДРУГОЙ площадке — легально (лейны разные)."""
    entries = [
        {
            "platform": "ozon",
            "category_name": "Одежда / Футболки",
            "content_hash": "hash-of-A",
            "file": "ozon_odezhda.xlsx",
        }
    ]
    assert (
        find_duplicate(
            entries,
            "yandex",
            "Одежда / Футболки",
            content_fingerprint(TPL_A),
            reader=lambda m: TPL_A,
        )
        is None
    )


def test_lazy_reader_failure_is_not_fatal():
    """Недоступный файл у записи без content_hash — дедуп по наполнению для
    неё невозможен, но проверка по названию продолжает работать."""

    class Boom(Exception):
        pass

    def bad_reader(m):
        raise Boom()

    entries = [
        {
            "platform": "yandex",
            "category_name": "Одежда / Футболки",
            "content_hash": None,
            "file": "yandex_odezhda.xlsx",
        }
    ]
    dup = find_duplicate(
        entries,
        "yandex",
        "Одежда / Футболки",
        content_fingerprint(TPL_A),
        reader=bad_reader,
    )
    # Контент-дедуп не сработал (reader упал), имя — сработало
    assert dup["reason"] == "name"
