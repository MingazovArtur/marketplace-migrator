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
