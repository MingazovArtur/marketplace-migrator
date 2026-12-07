"""Служебные константы и конвертеры парсера Яндекс Маркета.

Вынесено из монолита parsers/yandex.py (Р24): маркеры служебных строк
шаблона (строка 3 — подсказки), детекторы строки-примера Makita,
перевод единиц из шаблона (см→мм, кг→г) и парсер колонки
«Характеристики товара» формата 'Имя|Значение[|ед.]'.

R55: маркеры строки-примера выделены из YANDEX_SKIP_MARKERS в отдельный
кортеж YANDEX_EXAMPLE_MARKERS — они больше НЕ отбрасывают строку молча
(инцидент 07.12: файл-шаблон с единственным примером давал «0 товаров»),
а используются только для ДЕТЕКТА примера в парсере.
"""

# Маркеры служебных строк шаблона Яндекса (строка 3 — расшифровка полей).
# Строку с такими текстами пропускаем всегда: это не товар.
YANDEX_SKIP_MARKERS = (
    "значение поля выгружено",
    "заполняется автоматически",
    "уникальный идентификатор товара, для которого",
    "по схеме: тип товара + бренд",
    "ссылка на изображение товара. можно указать",
    "не более 6000 символов",
)

# R55: детект штатной строки-примера из официального шаблона Яндекса —
# НАМЕРЕННО узкий (функция ниже): пара SKU=123456 + «Makita» в названии.
# Ссылки example-shop.ru детектором НЕ являются: их часто оставляют в
# отредактированной строке, и по ссылкам пример не отличить от товара
# пользователя (проверено сценарием «пример + реальный товар» 07.12).
YANDEX_EXAMPLE_SKU = "123456"
YANDEX_EXAMPLE_NAME_HINT = "makita"


def _is_yandex_example_row(sku: str, name: str) -> bool:
    """R55: строка-пример шаблона («Дрель Makita 6413», SKU 123456)?

    Пользовательская строка, в которой поменяли SKU ИЛИ название, — уже
    товар пользователя, а не пример: сам Яндекс создал бы её в каталоге.
    """
    return sku == YANDEX_EXAMPLE_SKU and YANDEX_EXAMPLE_NAME_HINT in name.lower()


def _cm_to_mm(val_str: str) -> int | None:
    """Переводит сантиметры из шаблона Яндекса (65.55) в миллиметры (656)."""
    if not val_str:
        return None
    try:
        cm = float(str(val_str).replace(",", ".").replace(" ", ""))
        return int(round(cm * 10)) if cm > 0 else None
    except (ValueError, TypeError):
        return None


def _kg_to_grams(val_str: str) -> int | None:
    """Переводит килограммы из шаблона Яндекса (1.001) в граммы (1001)."""
    if not val_str:
        return None
    try:
        kg = float(str(val_str).replace(",", ".").replace(" ", ""))
        return int(round(kg * 1000)) if kg > 0 else None
    except (ValueError, TypeError):
        return None


def _parse_yandex_characteristics(raw_str: str) -> list[dict[str, str]]:
    """
    Парсит колонку «Характеристики товара» формата Яндекс Маркета:
      'Цвет|Красный;Длина|100|см' -> [{'name': 'Цвет', 'value': 'Красный'}, {'name': 'Длина', 'value': '100 см'}]
    """
    if not raw_str:
        return []
    attrs: list[dict[str, str]] = []
    for item in str(raw_str).split(";"):
        item = item.strip()
        if not item or "|" not in item:
            continue
        parts = [p.strip() for p in item.split("|") if p.strip()]
        if len(parts) >= 2:
            name = parts[0]
            value = f"{parts[1]} {parts[2]}".strip() if len(parts) >= 3 else parts[1]
            attrs.append({"name": name, "value": value})
    return attrs
