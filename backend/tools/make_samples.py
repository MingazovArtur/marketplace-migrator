#!/usr/bin/env python3
"""Генератор эталонных sample-файлов публичного превью-контура (Коммит 2).

    cd backend && python tools/make_samples.py

Пишет static/samples/{ozon,wildberries,yandex,magnit}.xlsx — по одному
файлу на площадку, с шапкой ТОЧНО того формата, который понимает парсер
этой площадки (заголовки совпадают с шаблонами GET /api/templates/{platform}),
и 8 демо-строками. Такие файлы гарантированно проходят детекцию источника
в services/public_preview.detect_and_parse.

Файлы коммитятся в репо: GET /api/public/sample раздаёт их с
Cache-Control: public, max-age=604800 (неделя) — содержимое меняется
только с релизом. После изменения демо-данных перегенерируйте и закоммитьте.
"""

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from openpyxl import Workbook  # noqa: E402

OUT_DIR = BACKEND / "static" / "samples"

# Шапки = заголовки шаблонов импорта площадок (routers/templates.py);
# парсеры ищут колонки по этим именам (parsers/ozon.py, wildberries.py, …)
SAMPLES: dict[str, dict] = {
    "ozon": {
        "headers": [
            "Ozon Product ID",
            "Артикул",
            "Название товара",
            "Цена",
            "Категория",
            "Бренд",
            "Вес в упаковке, г",
            "Ссылка на главное фото",
        ],
        "rows": [
            [
                "oz-1001",
                "SAMPLE-001",
                "Чайник электрический Bosch TWK3A011",
                2990,
                "Техника для кухни > Чайники",
                "Bosch",
                1200,
                "https://example.com/samples/kettle.jpg",
            ],
            [
                "oz-1002",
                "SAMPLE-002",
                "Футболка хлопковая мужская",
                990,
                "Одежда > Футболки",
                "BasicWear",
                200,
                "https://example.com/samples/tshirt.jpg",
            ],
            [
                "oz-1003",
                "SAMPLE-003",
                "Лампа настольная светодиодная",
                1450,
                "Дом и сад > Освещение",
                "Люмсвет",
                700,
                "https://example.com/samples/lamp.jpg",
            ],
            [
                "oz-1004",
                "SAMPLE-004",
                "Кружка керамическая 350 мл",
                450,
                "Посуда > Кружки",
                "Гжель",
                350,
                "https://example.com/samples/mug.jpg",
            ],
            [
                "oz-1005",
                "SAMPLE-005",
                "Наушники беспроводные TWS",
                2190,
                "Электроника > Наушники",
                "SoundMax",
                260,
                "https://example.com/samples/tws.jpg",
            ],
            [
                "oz-1006",
                "SAMPLE-006",
                "Носки хлопковые, 5 пар",
                390,
                "Одежда > Носки",
                "StepSoft",
                150,
                "https://example.com/samples/socks.jpg",
            ],
            [
                "oz-1007",
                "SAMPLE-007",
                "Полотенце банное 70x140",
                690,
                "Дом и сад > Текстиль",
                "Cottona",
                550,
                "https://example.com/samples/towel.jpg",
            ],
            [
                "oz-1008",
                "SAMPLE-008",
                "Кофе зерновой, 1 кг",
                1590,
                "Продукты > Кофе",
                "RoastBerry",
                1050,
                "https://example.com/samples/coffee.jpg",
            ],
        ],
    },
    "wildberries": {
        "headers": [
            "Наименование",
            "Цена с учетом скидок",
            "Баркод",
            "Описание",
            "Ссылка на фото",
            "Категория",
            "Бренд",
        ],
        "rows": [
            [
                "Платье летнее женское",
                2500,
                "WB-12345678",
                "Лёгкое летнее платье из натурального хлопка. Размер 44-46.",
                "https://example.com/samples/dress.jpg",
                "Одежда > Платья",
                "Fashion Brand",
            ],
            [
                "Рюкзак городской 20 л",
                3400,
                "WB-22345678",
                'Водоотталкивающий рюкзак с отделом для ноутбука 15".',
                "https://example.com/samples/backpack.jpg",
                "Аксессуары > Рюкзаки",
                "TravelPro",
            ],
            [
                "Кроссовки беговые",
                5600,
                "WB-32345678",
                "Мужские кроссовки с амортизирующей подошвой.",
                "https://example.com/samples/sneakers.jpg",
                "Обувь > Кроссовки",
                "RunFast",
            ],
            [
                "Набор контейнеров 3 шт",
                890,
                "WB-42345678",
                "Набор герметичных контейнеров для продуктов.",
                "https://example.com/samples/containers.jpg",
                "Дом > Хранение",
                "FreshBox",
            ],
            [
                "Шапка вязаная",
                750,
                "WB-52345678",
                "Тёплая шапка с помпоном, ушанка-бини.",
                "https://example.com/samples/beanie.jpg",
                "Одежда > Головные уборы",
                "WarmStyle",
            ],
            [
                "Скраб для тела кофейный",
                590,
                "WB-62345678",
                "Скраб с молотым кофе и маслом кокоса, 200 мл.",
                "https://example.com/samples/scrub.jpg",
                "Красота > Уход за телом",
                "NatureLab",
            ],
            [
                "Подставка для телефона",
                350,
                "WB-72345678",
                "Держатель-подставка с регулировкой угла.",
                "https://example.com/samples/stand.jpg",
                "Электроника > Аксессуары",
                "GadgetLine",
            ],
            [
                "Термокружка 450 мл",
                1190,
                "WB-82345678",
                "Стальная термокружка, держит тепло 6 часов.",
                "https://example.com/samples/tumbler.jpg",
                "Посуда > Термокружки",
                "ThermoKeep",
            ],
        ],
    },
    "yandex": {
        "headers": [
            "Название товара",
            "Стоимость",
            "Ваш SKU",
            "Описание",
            "URL картинки",
            "Категория",
            "Производитель",
        ],
        "rows": [
            [
                "Наушники беспроводные Sony WH-1000XM4",
                24990,
                "SONY-WH1000XM4",
                "Премиальные беспроводные наушники с шумоподавлением.",
                "https://example.com/samples/headphones.jpg",
                "Электроника > Аудио > Наушники",
                "Sony",
            ],
            [
                "Умные часы Galaxy Watch 6",
                18990,
                "GW6-44-BLK",
                "Смарт-часы с AMOLED-экраном и GPS.",
                "https://example.com/samples/watch.jpg",
                "Электроника > Часы",
                "Samsung",
            ],
            [
                "Мешок для стирки, 2 шт",
                390,
                "WSH-BAG-2",
                "Мешки для деликатной стирки.",
                "https://example.com/samples/washbag.jpg",
                "Дом > Хозяйственные товары",
                "CleanHome",
            ],
            [
                "Триммер для бороды BT5000",
                3290,
                "BRAUN-BT5000",
                "Аккумуляторный триммер, 40 длин стрижки.",
                "https://example.com/samples/trimmer.jpg",
                "Красота > Бритвы и триммеры",
                "Braun",
            ],
            [
                "Термос-стакан Barista 350 мл",
                1290,
                "TS-BAR-350",
                "Термостакан с двойными стенками.",
                "https://example.com/samples/thermocup.jpg",
                "Посуда > Термостаканы",
                "BaristaPro",
            ],
            [
                "Органайзер для косметики",
                890,
                "ORG-COSM-L",
                "Прозрачный органайзер с отделениями.",
                "https://example.com/samples/organizer.jpg",
                "Дом > Хранение",
                "TidyBox",
            ],
            [
                "Зарядная станция на 3 устройства",
                2190,
                "CHG-ST-3IN1",
                "Беспроводная зарядка 15 Вт.",
                "https://example.com/samples/charger.jpg",
                "Электроника > Зарядные устройства",
                "PowerHub",
            ],
            [
                "Матрас для йоги TPE",
                1690,
                "YM-TPE-6MM",
                "Нескользящий коврик 183x61 см.",
                "https://example.com/samples/yogamat.jpg",
                "Спорт > Йога",
                "FlexFit",
            ],
        ],
    },
    "magnit": {
        "headers": [
            "Артикул продавца",
            "Название товара",
            "Цена, руб",
            "Остаток",
            "Категория",
            "Ссылка на фото",
            "Описание",
        ],
        "rows": [
            [
                "MM-100500",
                "Футболка хлопковая мужская, р-р S-XXL",
                990,
                25,
                "Одежда > Футболки",
                "https://example.com/samples/tshirt.jpg",
                "Футболка из 100% хлопка. Размеры S, M, L, XL, XXL.",
            ],
            [
                "MM-100501",
                "Сковорода с антипригарным покрытием 24 см",
                1790,
                12,
                "Дом > Посуда",
                "https://example.com/samples/pan.jpg",
                "Сковорода из литого алюминия.",
            ],
            [
                "MM-100502",
                "Пазл «Город» 1000 деталей",
                890,
                40,
                "Детям > Настольные игры",
                "https://example.com/samples/puzzle.jpg",
                "Пазл из картона премиум-класса.",
            ],
            [
                "MM-100503",
                "Маска для сна с охлаждающим эффектом",
                490,
                60,
                "Красота > Уход",
                "https://example.com/samples/mask.jpg",
                "Гелевая маска для сна.",
            ],
            [
                "MM-100504",
                "Зонт автоматический, чёрный",
                1290,
                18,
                "Аксессуары > Зонты",
                "https://example.com/samples/umbrella.jpg",
                "Зонт-трость с ветрозащитным куполом.",
            ],
            [
                "MM-100505",
                "Беспроводная мышь Silent Click",
                690,
                33,
                "Электроника > Комплектующие",
                "https://example.com/samples/mouse.jpg",
                "Бесшумная мышь, USB-приёмник.",
            ],
            [
                "MM-100506",
                "Штопор сомелье, нерж. сталь",
                590,
                22,
                "Дом > Бар",
                "https://example.com/samples/corkscrew.jpg",
                "Штопор с двойным рычагом.",
            ],
            [
                "MM-100507",
                "Бутылка для воды 750 мл Tritan",
                550,
                45,
                "Спорт > Бутылки",
                "https://example.com/samples/bottle.jpg",
                "Спортивная бутылка с клапаном.",
            ],
        ],
    },
}


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for platform, spec in SAMPLES.items():
        wb = Workbook()
        ws = wb.active
        ws.title = "Товары"
        ws.append(spec["headers"])
        for row in spec["rows"]:
            ws.append(row)
        for i in range(1, len(spec["headers"]) + 1):
            from openpyxl.utils import get_column_letter

            ws.column_dimensions[get_column_letter(i)].width = 24
        path = OUT_DIR / f"{platform}.xlsx"
        wb.save(path)
        print(f"✅ {path.relative_to(BACKEND)} ({len(spec['rows'])} строк)")
    print(f"\nГотово: {len(SAMPLES)} файла в {OUT_DIR.relative_to(BACKEND)}")


if __name__ == "__main__":
    main()
