"""
Реестр поддерживаемых платформ.
ЕДИНСТВЕННОЕ место регистрации новой площадки (backend).
"""

from enum import StrEnum


class Platform(StrEnum):
    OZON = "ozon"
    WILDBERRIES = "wildberries"
    YANDEX = "yandex"
    MAGNIT = "magnit"
    MEGAMARKET = "megamarket"
    HOLODILNIK = "holodilnik"
    ALIEXPRESS = "aliexpress"
    UZUM = "uzum"

    @classmethod
    def all_values(cls):
        return [p.value for p in cls]


# ❗ БЕЗ ПРОБЕЛОВ В КЛЮЧАХ И ЗНАЧЕНИЯХ
PLATFORM_CONFIG = {
    "ozon": {
        "name": "Ozon",
        "color": "#005bff",
        "logo": "O",
        "import_methods": ["api", "file", "yml"],
    },
    "wildberries": {
        "name": "Wildberries",
        "color": "#cb11ab",
        "logo": "WB",
        "import_methods": ["api", "file"],
    },
    "yandex": {
        "name": "Яндекс Маркет",
        "color": "#fc3f1d",
        "logo": "Я",
        "import_methods": ["api", "file", "yml"],
    },
    "magnit": {
        "name": "Магнит Маркет",
        "color": "#e31235",
        "logo": "ММ",
        "import_methods": ["file"],
    },
    "megamarket": {
        "name": "Мегамаркет",
        "color": "#8b3ffd",
        "logo": "СММ",
        "import_methods": ["file", "yml"],
    },
    "holodilnik": {
        "name": "Холодильник.ру",
        "color": "#0072bc",
        "logo": "ХЛ",
        "import_methods": ["file", "yml"],
    },
    "aliexpress": {
        "name": "AliExpress",
        "color": "#ff4747",
        "logo": "AE",
        "import_methods": ["file", "yml"],
    },
    "uzum": {
        "name": "Uzum Market",
        "color": "#7000ff",
        "logo": "UZ",
        "import_methods": ["file"],
    },
}

PRICE_RULES = {
    "ozon": 1.0,
    "wildberries": 1.15,
    "yandex": 1.0,
    "magnit": 1.0,
    "megamarket": 1.0,
    "holodilnik": 1.0,
    "aliexpress": 1.0,
    # Uzum Market: цены в целых сумах UZS, БЕЗ множителя —
    # конвертацию RUB→UZS селлер выбирает сам (коммит 10, quota-MVP)
    "uzum": 1.0,
}
