"""R58: zip-бомбы в ШАБЛОН-лейне (аудит R56 §4.5, бэклог).

Отдельно от test_xlsx_zip_bomb.py (R44 — импорт-лейн, parsers/tables):
здесь — контейнерный гвард для шаблонов площадок (services/xlsx_safe,
лимит 256 МБ) и его применение в template_filler
(validate_template_bytes / _count_columns / fill_official_template).

Векторы — «патченные» архивы: реальный XLSX, у которого в центральном
каталоге подменена пара (file_size, compress_size). zipfile читает
размеры именно оттуда, поэтому подмена эквивалентна реальной бомбе без
расхода памяти на её создание.
"""

import io
import struct

import pytest
from openpyxl import Workbook

from services.xlsx_safe import UnsafeZipError, assert_safe_zip, open_safe_workbook

# Смещения полей в записи центрального каталога ZIP (PK\x01\x02):
# сигнатура 4 + версия 4 + флаги 2 + метод 2 + время 4 + crc 4
# + compressed size 4 → потом наш размер.
_CD_UNCOMPRESSED_OFF = 24
_CD_COMPRESSED_OFF = 20


def _small_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Список товаров"
    ws.append(["Артикул", "Наименование товара"])
    ws.append(["EXAMPLE-1", "Пример из шаблона"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _patch_zip_field(data: bytes, offset: int, value: int) -> bytes:
    """Подменить 32-битное поле в ПЕРВОЙ записи центрального каталога."""
    pos = data.index(b"PK\x01\x02")
    mutated = bytearray(data)
    struct.pack_into("<I", mutated, pos + offset, value)
    return bytes(mutated)


def test_small_xlsx_passes():
    # не поднимает исключений на легальном файле
    assert_safe_zip(_small_xlsx())


def test_ratio_bomb_rejected():
    """Запись >= 8 МБ со сжатием > 100:1 — отказ (классическая zip-бомба)."""
    bomb = _patch_zip_field(_small_xlsx(), _CD_UNCOMPRESSED_OFF, 16 * 1024 * 1024)
    with pytest.raises(UnsafeZipError, match="похоже на zip-бомбу"):
        assert_safe_zip(bomb)


def test_total_volume_bomb_rejected():
    """Суммарный несжатый объём > 256 МБ — отказ даже при честном ratio.

    compress_size поднят до 20 МБ, чтобы ratio = 300МБ/20МБ = 15 проходил
    ветку ratio и сработал именно лимит суммарного объёма.
    """
    data = _small_xlsx()
    data = _patch_zip_field(data, _CD_COMPRESSED_OFF, 20 * 1024 * 1024)
    bomb = _patch_zip_field(data, _CD_UNCOMPRESSED_OFF, 300 * 1024 * 1024)
    with pytest.raises(UnsafeZipError, match="потолок несжатого объёма"):
        assert_safe_zip(bomb)


def test_total_limit_override_for_import_lane():
    """R58: импорт-лейн делегирует со своим лимитом — 512 МБ (R44)."""
    data = _small_xlsx()
    # compress 10 МБ → ratio 300/10 = 30 < 100 (ratio-ветка не мешает);
    # решает именно потолок суммарного объёма
    data = _patch_zip_field(data, _CD_COMPRESSED_OFF, 10 * 1024 * 1024)
    data = _patch_zip_field(data, _CD_UNCOMPRESSED_OFF, 300 * 1024 * 1024)
    # 300 МБ < 512 МБ (импорт-лейн) — проходит; > 256 МБ (шаблон-лейн) — нет
    assert_safe_zip(data, total_limit=512 * 1024 * 1024)
    with pytest.raises(UnsafeZipError):
        assert_safe_zip(data)  # дефолт 256 МБ


def test_import_lane_now_catches_ratio_bombs():
    """Бонус унификации: импорт-лейн (parsers) получает и ratio-проверку.

    Вектор проходит СТАРЫЙ чек parsers (объём 16 МБ < 512 МБ), но падает
    на ratio — до R58 такой файл открылся бы.
    """
    from parsers.tables import _assert_xlsx_size_safe

    bomb = _patch_zip_field(_small_xlsx(), _CD_UNCOMPRESSED_OFF, 16 * 1024 * 1024)
    with pytest.raises(ValueError, match="архив-бомбу"):
        _assert_xlsx_size_safe(bomb)


def test_open_safe_workbook_rejects_bomb_before_openpyxl():
    bomb = _patch_zip_field(_small_xlsx(), _CD_UNCOMPRESSED_OFF, 16 * 1024 * 1024)
    with pytest.raises(UnsafeZipError):
        open_safe_workbook(bomb)


def test_open_safe_workbook_accepts_legit_bytes_and_path(tmp_path):
    data = _small_xlsx()
    wb = open_safe_workbook(data, read_only=True)
    try:
        assert wb.sheetnames
    finally:
        wb.close()

    p = tmp_path / "tpl.xlsx"
    p.write_bytes(data)
    wb2 = open_safe_workbook(p, read_only=False)
    try:
        assert wb2.active is not None
    finally:
        wb2.close()


def test_validate_template_bytes_reports_bomb():
    """Интеграция: загрузка шаблона с бомбой получает человекочитаемую 400."""
    from services.template_filler import validate_template_bytes

    bomb = _patch_zip_field(_small_xlsx(), _CD_UNCOMPRESSED_OFF, 16 * 1024 * 1024)
    problem = validate_template_bytes(bomb, platform="ozon")
    assert problem is not None
    assert "контейнера" in problem
