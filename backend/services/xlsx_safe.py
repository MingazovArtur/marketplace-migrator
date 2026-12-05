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
