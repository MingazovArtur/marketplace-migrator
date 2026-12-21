"""Guard от formula-injection при записи пользовательских строк в XLSX (F1).

Находка ревью (R44, F1): значения товаров приходят из ЧУЖИХ файлов/фидов
(название, бренд, артикул…). Строка, начинающаяся с «=», записывается
openpyxl как ЖИВАЯ формула (data_type='f', в XML — <f>…</f>): продавец
открывает выгрузку в Excel/LibreOffice и формула исполняется
(=HYPERLINK, =WEBSERVICE, DDE «+cmd|…»). Проверено экспериментально:
ws.cell(value='=HYPERLINK("http://e","x")') уходит в файл формулой.

Фикс: после присваивания значения принудительно ставим data_type='s'
(строка) — значение сохраняется текстом без искажения содержимого.
«+», «-», «@», tab, CR — по OWASP CSV/Excel-injection: в XLSX-книге они
строками и не исполняются, но Excel-редактирование ячейки и вставка
«как значения» в другие книги могут интерпретировать их как формулу,
поэтому гвардим и их (дёшево и предсказуемо).

Числа не затрагиваются: guard применяется только к str.

Модуль нейтрален по импортам (без зависимостей от пакетов проекта) —
его тянут и services/xlsx_generator/*, и services/template_filler/*
(у них встречные импорты, общую точку делать в любом из них нельзя).
"""

import io
import zipfile

from openpyxl.worksheet.worksheet import Worksheet

# Префиксы, с которых Excel/LibreOffice начинают трактовать ввод как формулу
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def is_formula_like(value) -> bool:
    """Строка, начинающаяся с формульного префикса (OWASP: = + - @ tab CR)."""
    return isinstance(value, str) and value.startswith(FORMULA_PREFIXES)


def safe_cell(ws: Worksheet, row: int, column: int, value, font=None):
    """Записать значение в ячейку, нейтрализовав formula-injection.

    Замена паттерна `ws.cell(row=r, column=c, value=v)` в местах, где
    пишутся строки из пользовательских данных. Возвращает ячейку
    (для последующего назначения font/стилей).
    """
    cell = ws.cell(row=row, column=column, value=value)
    if is_formula_like(value):
        cell.data_type = "s"
    if font is not None:
        cell.font = font
    return cell


def safe_append(ws: Worksheet, row_values) -> int:
    """ws.append() с нейтрализацией formula-injection (R56, аудит 08.12).

    Аудит нашёл 4 контура, писавших пользовательские строки через
    ws.append() мимо safe_cell (xlsx_io._fill → все синхронные выгрузки
    и отчёт миграции, Kaspi-прайслист и searchkeys): ws.append, как и
    ws.cell, помечает строку с «=» живой формулой. Здесь — тот же фикс:
    после вставки строки formula-like значения принудительно становятся
    текстом (data_type='s'), содержимое не меняется.

    Возвращает номер вставленной строки.
    """
    ws.append(row_values)
    row_idx = ws.max_row
    for cell in ws[row_idx]:
        if is_formula_like(cell.value):
            cell.data_type = "s"
    return row_idx


# ==================== Zip-бомбы (R58, бэклог аудита R56 §4.5) ====================
#
# Аудит R56: шаблоны, загруженные админом (а с R58 — и пользователями),
# открываются openpyxl без каких-либо проверок контейнера. XLSX — это ZIP;
# zip-бомба (крошечный файл, распаковывающийся в гигабайты) кладёт воркер
# на парсинге sharedStrings.xml. Гвард читает ЦЕНТРАЛЬНЫЙ КАТАЛОГ архива
# (zipfile.infolist) и отклоняет патологию ДО передачи байтов в openpyxl:
#
#   - суммарный заявленный несжатый объём > 256 МБ — отказ
#     (легальный шаблон до 15 МБ сжатия не распаковывается шире ~50 МБ;
#     256 МБ — щедрый потолок с 16-кратным запасом);
#   - записей в архиве > 4096 — отказ (XLSX из ~30 записей);
#   - отдельная запись >= 8 МБ сжатого < 100:1 — отказ: маленькие XML
#     сжимаются лучше 100:1 свободно, мегабайтные — уже нет; порог 8 МБ
#     исключает ложные срабатывания на легальных шаблонах.
#
# Проверяются ЗАЯВЛЕННЫЕ размеры. Центральный каталог, вручащий меньшие
# значения (несоответствие local/central header), — отдельный класс атак:
# чтение zipfile по нему ограничено, а суммарный объём на выходе при
# честных заголовках накрывается лимитом выше.

# Лимиты (константы, не настройки: менять их — осознанное решение по аудиту)
ZIP_TOTAL_UNCOMPRESSED_LIMIT = 256 * 1024 * 1024
ZIP_MAX_ENTRIES = 4096
ZIP_RATIO_FLOOR = 8 * 1024 * 1024  # ratio проверяем только у записей >= 8 МБ
ZIP_MAX_RATIO = 100


class UnsafeZipError(ValueError):
    """Архив выглядит как zip-бомба (превышены лимиты контейнера XLSX)."""


def assert_safe_zip(data: bytes, *, total_limit: int | None = None) -> None:
    """Проверить контейнер XLSX на zip-бомбу по центральному каталогу.

    total_limit — потолок суммарного несжатого объёма; None → дефолт модуля
    (256 МБ, шаблон-лейн). R58: импорт-лейн (parsers/tables) делегирует
    сюда со своим конфиг-лимитом (XLSX_UNCOMPRESSED_MAX_BYTES, 512 МБ) —
    реализация одна, потолки у лейнов разные.

    Поднимает UnsafeZipError при превышении лимитов; BadZipFile от
    zipfile (не-архив) пробрасывается как есть — это «не XLSX», а не бомба.
    """
    limit = total_limit or ZIP_TOTAL_UNCOMPRESSED_LIMIT
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
    if len(infos) > ZIP_MAX_ENTRIES:
        raise UnsafeZipError(
            f"В архиве {len(infos)} записей (лимит {ZIP_MAX_ENTRIES}) — "
            "файл не похож на шаблон XLSX"
        )
    total = 0
    for info in infos:
        total += info.file_size
        if total > limit:
            raise UnsafeZipError(
                f"Несжатый объём архива превышает потолок несжатого объёма "
                f"{limit // (1024 * 1024)} МБ "
                f"(заявлено {total // (1024 * 1024)} МБ) — "
                "похоже на zip-бомбу; разделите его на части"
            )
        if info.file_size >= ZIP_RATIO_FLOOR:
            ratio = info.file_size / (info.compress_size or 1)
            if ratio > ZIP_MAX_RATIO:
                raise UnsafeZipError(
                    f"Запись «{info.filename}»: {info.file_size // (1024 * 1024)} МБ "
                    f"из {info.compress_size // 1024} КБ (сжатие {ratio:.0f}:1) — "
                    "похоже на zip-бомбу"
                )


def _read_source(source) -> bytes:
    """bytes — как есть; путь (str/Path) — прочитать с диска."""
    if isinstance(source, (bytes, bytearray)):
        return bytes(source)
    with open(source, "rb") as fh:
        return fh.read()


def open_safe_workbook(
    source,
    *,
    read_only: bool = True,
    data_only: bool = False,
    total_limit: int | None = None,
):
    """Открыть XLSX с пре-чеком контейнера на zip-бомбу.

    source — bytes или путь (str/Path). Единая реализация для обоих лейнов
    (R58): шаблоны площадок открывают напрямую (формулы сохраняются —
    каркас редактируется при заполнении), импорт пользовательских файлов —
    parsers.tables.open_safe_workbook (read_only+data_only, свой лимит).

    На файлах, собранных нами самими, гвард не нужен.
    """
    from openpyxl import load_workbook

    data = _read_source(source)
    assert_safe_zip(data, total_limit=total_limit)
    return load_workbook(io.BytesIO(data), read_only=read_only, data_only=data_only)
