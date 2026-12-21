"""
Валидатор товаров перед выгрузкой в формат площадок.
Проверяет карточки на соответствие требованиям личных кабинетов маркетплейсов.
"""

import logging
import re

logger = logging.getLogger(__name__)

# Требования площадок к полям карточки
VALIDATION_RULES = {
    "wildberries": {"name_max": 100, "desc_max": 1000, "photos_min": 1, "photos_max": 30},
    "ozon": {"name_max": 255, "desc_max": 3000, "photos_min": 1, "photos_max": 15},
    "yandex": {"name_max": 255, "desc_max": 6000, "photos_min": 1, "photos_max": 30},
    "magnit": {"name_max": 255, "desc_max": 500, "photos_min": 1, "photos_max": 10},
    "megamarket": {"name_max": 200, "desc_max": 3000, "photos_min": 1, "photos_max": 10},
    "holodilnik": {"name_max": 255, "desc_max": 3000, "photos_min": 1, "photos_max": 10},
    "aliexpress": {"name_max": 255, "desc_max": 5000, "photos_min": 1, "photos_max": 15},
    # Uzum (Коммит 10): шаблон не публикует лимиты длины — берём безопасные
    # консервативные границы; фото до 5 МБ JPEG/PNG/WebP, первое — главное.
    "uzum": {"name_max": 255, "desc_max": 5000, "photos_min": 1, "photos_max": 15},
}

FORBIDDEN_PHOTO_HOSTS = ("disk.yandex.", "yadi.sk", "drive.google.", "dropbox.com")


def validate_product(product: dict, platform: str) -> list[dict]:
    """Возвращает список проблем карточки: [{field, level: error|warning, message}]."""
    rules = VALIDATION_RULES.get(platform, VALIDATION_RULES["ozon"])
    issues = []

    # Название
    name = (product.get("name") or "").strip()
    if not name:
        issues.append({"field": "name", "level": "error", "message": "Пустое название товара"})
    elif len(name) > rules["name_max"]:
        issues.append(
            {
                "field": "name",
                "level": "warning",
                "message": f"Название {len(name)} симв. (лимит {rules['name_max']}) — будет обрезано",
            }
        )

    # Цена
    price = float(product.get("price") or 0)
    if price <= 0:
        issues.append({"field": "price", "level": "error", "message": "Цена не задана (0 ₽)"})

    # Фото
    photos = [str(u).strip() for u in (product.get("photos") or []) if str(u).strip()]
    if len(photos) < rules["photos_min"]:
        # Для Мегамаркета, AliExpress и Uzum отсутствие главного фото блокирует загрузку шаблона
        lvl = "error" if platform in ("megamarket", "aliexpress", "uzum") else "warning"
        issues.append(
            {
                "field": "photos",
                "level": lvl,
                "message": (
                    "Не указан URL основного фото" if lvl == "error" else "Нет ни одного фото"
                ),
            }
        )
    elif len(photos) > rules["photos_max"]:
        issues.append(
            {
                "field": "photos",
                "level": "warning",
                "message": f"Фото {len(photos)} (лимит {rules['photos_max']}) — лишние отброшены",
            }
        )

    # Проверка запрещённых облачных ссылок для Мегамаркета и AliExpress
    if photos and platform in ("megamarket", "aliexpress"):
        bad_urls = [
            u
            for u in photos
            if any(host in u.lower() for host in FORBIDDEN_PHOTO_HOSTS)
            or (platform == "aliexpress" and "cloud.mail.ru" in u.lower())
        ]
        if bad_urls:
            issues.append(
                {
                    "field": "photos",
                    "level": "warning",
                    "message": (
                        f"Ссылки на закрытые облачные хранилища (Яндекс.Диск / Google Drive / Dropbox) "
                        f"отклоняются площадкой {platform}. Используйте прямые HTTPS-ссылки на .jpg/.png."
                    ),
                }
            )

    # Специфичные проверки Мегамаркета по документации
    if platform == "megamarket":
        sku = str(product.get("sku") or product.get("external_id") or "")
        if "#" in sku or "%" in sku:
            issues.append(
                {
                    "field": "sku",
                    "level": "warning",
                    "message": "В «Коде товара продавца» Мегамаркета запрещены символы # и % (будут очищены автоматически)",
                }
            )
        barcode = str(product.get("barcode") or "").strip()
        if barcode.startswith("2"):
            issues.append(
                {
                    "field": "barcode",
                    "level": "warning",
                    "message": "Штрихкод начинается с «2» (внутренний) — Мегамаркет требует GTIN (префикс 460–469) или запрос штрихкода в ЛК",
                }
            )

    # Специфичные проверки AliExpress по документации
    if platform == "aliexpress":
        sku = str(product.get("sku") or product.get("external_id") or "")
        if len(sku) > 50:
            issues.append(
                {
                    "field": "sku",
                    "level": "warning",
                    "message": "Артикул (seller SKU ID) длиннее 50 символов — будет обрезан до 50 знаков",
                }
            )
        wg = product.get("package_weight_grams") or product.get("weight_grams") or 0
        if float(wg) <= 0:
            issues.append(
                {
                    "field": "weight",
                    "level": "warning",
                    "message": "Вес не указан — для AliExpress вес и габариты не могут быть равны 0 (будет подставлен дефолт)",
                }
            )

    # Специфичные проверки Uzum Market (Коммит 10) — по официальному шаблону:
    # обязательные ИКПУ/страна/вес/габариты/фото, UZ-поля с фолбэком на RU
    if platform == "uzum":
        from services.xlsx_generator.uzum import IKPU_RE, country_of, ikpu_of

        # ИКПУ — классификатор tasnif.soliq.uz, без него кабинет отклоняет файл
        ikpu = ikpu_of(product)
        if not ikpu:
            issues.append(
                {
                    "field": "okpd_code",
                    "level": "error",
                    "message": (
                        "ИКПУ не указан — Uzum требует код из классификатора "
                        "tasnif.soliq.uz (16–18 цифр). Найдите товар в каталоге "
                        "и добавьте код в карточку"
                    ),
                }
            )
        elif not IKPU_RE.match(ikpu):
            issues.append(
                {
                    "field": "okpd_code",
                    "level": "error",
                    "message": (
                        f"ИКПУ «{ikpu[:24]}» не похож на код классификатора "
                        "tasnif.soliq.uz (ожидается 16–18 цифр)"
                    ),
                }
            )

        # Страна производства — обязательное поле шаблона
        if not country_of(product):
            issues.append(
                {
                    "field": "country",
                    "level": "error",
                    "message": "Страна производства не указана — обязательное поле шаблона Uzum",
                }
            )

        # Вес и габариты — обязательны (логистика Uzum), граммы/миллиметры
        wg = product.get("package_weight_grams") or product.get("weight_grams")
        if not wg or float(wg) <= 0:
            issues.append(
                {
                    "field": "weight",
                    "level": "error",
                    "message": "Вес не указан — Uzum требует вес в граммах (в упаковке)",
                }
            )
        dims_missing = [
            label
            for label, v in (
                ("высота", product.get("package_height_mm")),
                ("ширина", product.get("package_width_mm")),
                ("длина", product.get("package_length_mm")),
            )
            if not v or float(v) <= 0
        ]
        if dims_missing:
            issues.append(
                {
                    "field": "package",
                    "level": "error",
                    "message": (
                        "Габариты упаковки не указаны (мм) — Uzum требует "
                        f"высоту/ширину/длину; не заполнено: {', '.join(dims_missing)}"
                    ),
                }
            )

        # Фото — обязательны, как у Мегамаркета/AliExpress (без фото файл не примут)
        # (базовая проверка photos_min уже сработала уровнем error для uzum
        # через rules — тут только формат главного фото)
        photos = [str(u).strip() for u in (product.get("photos") or []) if str(u).strip()]
        bad_ext = [u for u in photos if not re.search(r"\.(jpe?g|png|webp)(\?|$)", u.lower())]
        if photos and len(bad_ext) == len(photos):
            issues.append(
                {
                    "field": "photos",
                    "level": "warning",
                    "message": (
                        "Ссылки на фото без .jpg/.png/.webp — Uzum принимает только "
                        "JPEG, PNG и WebP до 5 МБ (1080×1440)"
                    ),
                }
            )

        # UZ-поля: генератор подставит RU-текст — честно предупреждаем
        attrs = {str(a.get("name", "")).strip().lower() for a in (product.get("attributes") or [])}
        uz_missing = [
            label
            for label, key in (("название", "название uz"), ("описание", "описание uz"))
            if key not in attrs
        ]
        if uz_missing:
            issues.append(
                {
                    "field": "name",
                    "level": "warning",
                    "message": (
                        "Нет узбекского текста (" + ", ".join(uz_missing) + ") — "
                        "в выгрузку подставится русский; переведите для витрины UZ"
                    ),
                }
            )

        # Фильтры категории: подгружаются макросом шаблона при загрузке в кабинет —
        # заполняются вручную после загрузки (предупреждение, не блокировка).
        # Блокирующую проверку «категория не указана» делает общий блок ниже.
        if product.get("mapped_category") or product.get("category"):
            issues.append(
                {
                    "field": "category",
                    "level": "warning",
                    "message": (
                        "Обязательные фильтры категории Uzum заполните в кабинете "
                        "после загрузки (макрос шаблона подгрузит список)"
                    ),
                }
            )

        # Коммит 10.1, реестр отклонений №4: ставка НДС не входит в файл
        # шаблона — селлер выбирает её в кабинете ПОСЛЕ загрузки (пост-
        # загрузочный чеклист). Предупреждение с fix_hint, не блокировка.
        issues.append(
            {
                "field": "vat",
                "level": "warning",
                "message": (
                    "Ставку НДС выберите в кабинете Uzum после загрузки — "
                    "файл шаблона её не содержит"
                ),
            }
        )

        # Штрихкод: EAN-13/UPC-A; занятый/невалидный код Uzum заменит своим —
        # предупреждение не нужно, пустое поле легально (инструкция п. 8)

    # Описание
    if not (product.get("description") or "").strip():
        level = "error" if platform == "uzum" else "warning"
        issues.append({"field": "description", "level": level, "message": "Пустое описание"})

    # Категория
    if not (product.get("mapped_category") or product.get("category")):
        level = "error" if platform == "uzum" else "warning"
        issues.append({"field": "category", "level": level, "message": "Категория не указана"})

    return issues


def has_errors(issues: list[dict]) -> bool:
    return any(i["level"] == "error" for i in issues)


def validate_products(products: list[dict], platform: str) -> dict:
    """Сводка валидации: сколько готово / с предупреждениями / с ошибками.

    Коммит 17: сюда же дописываются issues из preexport_checks.run()
    (EAN/GTIN checksum + чеклист сертификатов по ТН ВЭД) — единый источник
    => проверки автоматически видны во всех поверхностях: export-preview,
    конструктор, публичное превью, Kaspi dry-run, отчёт выгрузки.
    Сертификатные статусы (CERT_MISSING/CERT_EXPIRED) подключаются
    отдельным параметром cert_docs поверхностями, у которых есть БД
    (роуты экспорта); анонимный превью-контур получает barcode/TNVED-
    предупреждения и чеклист без статусов.
    """
    from services import preexport_checks

    # R56 (аудит 08.12): товары без id (анонимное публичное превью —
    # собираются из файла, public_preview.py) получают синтетический ключ
    # anon-N — как в constructor.validate_cards. Иначе pid=None у всех
    # товаров склеивал их issues в один ключ "None", и preexport-проверки
    # РАЗМНОЖАЛИСЬ на каждый товар (битый EAN одного товара показывался
    # у всего батча, with_warnings считал все товары).
    keyed_products = []
    product_keys: list[str] = []
    for i, p in enumerate(products):
        if p.get("id") is not None:
            keyed_products.append(p)
            product_keys.append(str(p["id"]))
        else:
            keyed_products.append(dict(p, id=f"anon-{i}"))
            product_keys.append(f"anon-{i}")

    preexport = preexport_checks.run(keyed_products, platform)

    issues_by_product = []
    ready = with_warnings = with_errors = 0

    for p, preexport_key in zip(products, product_keys, strict=False):
        issues = validate_product(p, platform) + preexport["issues_by_product"].get(
            preexport_key, []
        )
        levels = {i["level"] for i in issues}
        if "error" in levels:
            with_errors += 1
        elif issues:
            with_warnings += 1
        else:
            ready += 1
        if issues:
            issues_by_product.append(
                {
                    "product_id": p.get("id"),
                    "name": (p.get("name") or "")[:60],
                    "issues": issues,
                }
            )

    result = {
        "total": len(products),
        "ready": ready,
        "with_warnings": with_warnings,
        "with_errors": with_errors,
        "issues": issues_by_product[:50],
        # Коммит 17: чеклист требуемых документов (для блока в UI) и
        # признак strict-режима штрихкодов площадки
        "preexport": {
            "checklist": preexport["checklist"],
            "barcode_strict": preexport["barcode_strict"],
        },
    }

    # Коммит 10.1, реестр отклонений №3: счётчик товаров, у которых русский
    # текст попадёт в узбекские колонки (нет перевода) — в отчёт выгрузки
    # и предпросмотр (фронт показывает с fix_hint «переведите»)
    if platform == "uzum":
        from services.xlsx_generator.uzum import uz_placeholder_columns

        result["uz_placeholder_count"] = sum(1 for p in products if uz_placeholder_columns(p))

    return result
