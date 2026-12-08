# Kaspi Магазин: снапшот официальной документации (для Коммитов 11–13)

> **Источник**: официальный справочный центр Kaspi для партнёров
> <https://guide.kaspi.kz/partner/ru/shop/api/goods> и связанные разделы.
> Снапшот снят 2026-12-06 (разделы «Товары → API», «Товары → Прайс-лист»,
> «Товары → Добавление»). Тела вопросов скопированы дословно; примеры
> запросов/ответов — из раскрывающихся блоков «Посмотреть пример».
> Ничего не выдумано: чего в гайде нет — того здесь нет (см. «Открытые
> вопросы» в конце). Фикстуры ответов для тестов — в
> `backend/tests/fixtures/kaspi/` (обезличенные, без токенов селлера).

---

## 1. Авторизация

Все API-запросы Магазина Kaspi.kz используют один заголовок:

```
X-Auth-Token: <токен>
Accept: application/json
```

**Получение токена** (гайд, «API → Общие вопросы»):

- Получить токен может **только руководитель компании**.
- Веб-версия кабинета продавца → **Настройки → Токен API → «Сформировать»**.
- Токен не меняется при повторной генерации; у кого он есть — тот получает
  доступ к данным кабинета (не публиковать, не писать в логи).

## 2. Справочники каталога (read-only)

### 2.1. Категории

```
GET /shop/api/products/classification/categories HTTP/1.1
Host: kaspi.kz
Accept: application/json
X-Auth-Token: token
```

Ответ — плоский список `{code, title}`:

```json
[
  {"code": "Master - Exercise notebooks", "title": "Тетради"},
  {"code": "Master - Head units", "title": "Автомагнитолы"},
  {"code": "Master - Car alarms", "title": "Автосигнализации"},
  {"code": "Master - Blenders", "title": "Блендеры"}
]
```

Из JSON-схемы импорта: **принимаются только листевые категории** («Only
leaf categories are accepted»); паттерн кода:
`^Master ?-[a-zA-Z_\s\d-]+$`.

### 2.2. Характеристики категории

```
GET /shop/api/products/classification/attributes?c=Master%20-%20Exercise%20notebooks
Host: kaspi.kz
Accept: application/json
X-Auth-Token: token
```

Ответ — атрибуты категории:

```json
[
  {
    "code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*type",
    "type": "enum",
    "multiValued": false,
    "mandatory": true
  },
  {
    "code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*format",
    "type": "enum",
    "multiValued": true,
    "mandatory": true
  },
  {
    "code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*fields",
    "type": "boolean",
    "multiValued": false,
    "mandatory": true
  },
  {
    "code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*number of sheets",
    "type": "number",
    "multiValued": false,
    "mandatory": true
  }
]
```

`type` ∈ `boolean | enum | string | number`; `multiValued`/`mandatory` —
`true/false`.

### 2.3. Возможные значения характеристики

```
GET /shop/api/products/classification/attribute/values?c=Master%20-%20Exercise%20notebooks&a=Exercise%20notebooks*Obsie%20harakteristiki.exercise%20notebooks*cover
Host: kaspi.kz
Accept: application/json
X-Auth-Token: token
```

Ответ:

```json
[
  {"code": "мягкая", "name": "мягкая"},
  {"code": "твердая", "name": "твердая"}
]
```

## 3. Создание товара через API (write)

### 3.1. JSON-схема импорта

```
GET /shop/api/products/import/schema
Host: kaspi.kz
Accept: application/json
X-Auth-Token: token
```

Схема (JSON Schema draft-04), дословно из гида — ключевые ограничения:

- корень — массив товаров `minItems: 1`, `maxItems: 10000`;
- `sku` — string 1–64, уникальный идентификатор для поиска в каталоге;
- `title` — string 1–1024, без категорийного префикса;
- `brand` — string 1–256;
- `category` — string 1–512, код из справочника, паттерн
  `^Master ?-[a-zA-Z_\s\d-]+$`, только листевые;
- `description` — string 1–1024 (короткое описание);
- `weight` — **строкой** закодированное double (optional);
- `attributes` — массив 1–256: `{code, value}`; `code` — 1–256, паттерн
  `^([a-zA-Z_\s\d&.\-#%\/,]+\*)+[a-zA-Z_\s\d&.\-#%\/,]+$`
  (разделитель секций — `*`); `value` — string 1–256 | массив строк 1–32
  (только multiValued) | number | boolean;
- `images` — массив 1+, `{url}`: string 1–1024, `format: uri`, паттерн
  `^https?://`; **redirects supported** (валидна = скачиваемая картинка);
- `required: ["sku", "title", "brand", "category", "attributes", "images"]`;
- `additionalProperties: false` на всех уровнях.

### 3.2. Импорт товаров

```
POST /shop/api/products/import HTTP/1.1
Host: kaspi.kz
Accept: application/json
X-Auth-Token: token
Content-Type: text/plain

// body — JSON-массив товаров
[
  {
    "sku": "Testsku",
    "title": "test notebook",
    "brand": "test",
    "category": "Master - Exercise notebooks",
    "description": "Some description",
    "attributes": [
      {"code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*type",
       "value": "тетрадь-блокнот"},
      {"code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*format",
       "value": "А5"},
      {"code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*fields",
       "value": true},
      {"code": "Exercise notebooks*Obsie harakteristiki.exercise notebooks*number of sheets",
       "value": 48}
    ],
    "images": [
      {"url": "https://resources.cdn-kaspi.kz/img/m/p/h44/h88/63854412398622.jpg"}
    ]
  }
]
```

**Важно**: `Content-Type: text/plain` (так в официальном примере), тело —
JSON-массив. Ответ — **код загрузки** (асинхронная модерация):

```json
{"code": "testproduct", "status": "UPLOADED"}
```

### 3.3. Результат загрузки (детальный, по SKU)

```
GET /shop/api/products/import/result?i=testproduct
Host: kaspi.kz
Accept: application/json
X-Auth-Token: token
```

Ответ: `errors` / `warnings` / `skipped` / `total` (количества) +
`result` по каждому SKU:

```json
{
  "errors": 0,
  "warnings": 0,
  "skipped": 0,
  "total": 1,
  "result": {
    "Testsku": {"state": "FINISHED"}
  }
}
```

### 3.4. Статус обработки загрузки

```
GET /shop/api/products/import?i=testproduct
Host: kaspi.kz
Accept: application/json
X-Auth-Token: token
```

Ответ: `{code, status, description}`:

```json
{"code": "testproduct", "status": "FINISHED"}
```

Статусы в гайде: `UPLOADED` (из ответа импорта) → `FINISHED`.

### 3.5. Варианты (размеры/цвета одной карточки)

Гайд «Я могу с помощью API объединить разные размеры или цвета…»:

- у всех товаров одной модели указывайте **одинаковый `Manufacturer code`**
  (характеристика) и оставляйте поле `familyId` пустым;
- при последующих загрузках с тем же manufacturer code новые размеры/цвета
  добавляются в ранее созданные карточки.

Пример кода характеристики обуви: `Shoes*Model`, `Shoes*Gender`,
`Shoes*Material` (из примера запроса с категорией
`Master - Girl knee boots`).

## 4. Штрихкоды (НКТ — Национальный каталог товаров)

```
POST /shop/api/v2/nct HTTP/1.1
Host: kaspi.kz/shop
Content-Type: application/vnd.api+json
X-Auth-Token: token

{
  "items": [
    {"masterSku": "100039335", "barcode": "0745125484556"},
    {"masterSku": "128000782", "barcode": "4820072970485"}
  ]
}
```

`masterSku` — код товара в Магазине; `barcode` — **8–14 символов**.

Ответ (успех):

```json
{
  "merchantUid": "190072",
  "items": [
    {"masterSku": "128000782", "barcode": "4820072970485", "status": "OK"}
  ]
}
```

Статусы per-item:

| Статус | Значение |
|---|---|
| `OK` | успешная привязка |
| `ALREADY_ADDED` | штрихкод уже добавлен к этому товару |
| `FOUND_MULTIPLE` | к штрихкоду привязано несколько товаров в базе НКТ |
| `INCORRECT_BARCODE` | меньше 8 или больше 14 символов |
| `EMPTY_MASTER_SKU` | неверный код товара |
| `NOT_FOUND` | штрихкода нет в НКТ — будет присвоен временный код |
| `MASTER_SKU_NOT_FOUND` | код товара не найден |
| `NON_UNIQUE_MASTER_SKU` | отправлен неуникальный код товара |

## 5. Прайс-лист (цены и остатки)

**В API Магазина методов цен/остатков НЕТ** (раздел «API» гида содержит
только справочники каталога, создание товара, штрихкоды и заказы). Цены и
остатки передаются только прайс-листом — это закрывает открытый вопрос
реестра корректировок: флаг `KASPI_PRICE_API_ENABLED` не нужен, основной
путь Коммита 13 — генерация прайс-листа.

### 5.1. Excel-прайс-лист (ручная загрузка)

Скачать: кабинет → **Управление товарами → Прайс-лист → Скачать в Excel**
(пустой шаблон или с текущим каталогом). Excel-прайс-лист **недоступен**,
если: цены/сроки предзаказа различаются по городам, складов больше 5, или
их названия отличаются от `PP1`–`PP5`.

Колонки (заголовки менять нельзя):

| Колонка | Смысл |
|---|---|
| `SKU` | артикул товара в системе продавца |
| `model` | название и модификация товара |
| `brand` | бренд; «Без бренда» — если не нужно разрешение на торговлю |
| `price` | цена в тенге |
| `PP1`–`PP5` | идентификаторы складов: остаток (число) или `yes`/`no`; **все 5 столбцов обязательны**, лишние — пустыми |
| `preorder` | дни предзаказа (макс 30); пусто = без предзаказа |

Правила файла: не менять количество листов; данные на первом листе; не
удалять/создавать столбцы; заголовки не менять; без Tab-отступов и
переносов строк внутри ячеек.

Загрузка: **Управление товарами → Прайс-лист → Загрузить прайс-лист**.
Каталог обновляется **в течение 15 минут**; ошибки — Товары → История
загрузок → вкладка «Обработано».

### 5.2. XML-прайс-лист (автоматическая загрузка)

Схема `kaspiShopping` (XSD: <http://kaspi.kz/kaspishopping.xsd>), полный
пример из гида:

```xml
<?xml version="1.0" encoding="utf-8"?>
<kaspi_catalog date="string"
               xmlns="kaspiShopping"
               xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
               xsi:schemaLocation="kaspiShopping http://kaspi.kz/kaspishopping.xsd">
  <company>CompanyName</company>
  <merchantid>CompanyID</merchantid>
  <offers>
    <offer sku="232130213">
      <model>iphone 5s white 32gb</model>
      <brand>Apple</brand>
      <availabilities>
        <availability available="yes" storeId="myFavoritePickupPoint1" preOrder="3" stockCount="234"/>
        <availability available="yes" storeId="myFavoritePickupPoint2" preOrder="20" stockCount="234"/>
      </availabilities>
      <price>6418</price>
    </offer>
    <offer sku="232130223">
      <model>iphone 6s white 32gb</model>
      <brand>Apple</brand>
      <availabilities>
        <availability available="yes" storeId="myFavoritePickupPoint1" preOrder="3" stockCount="234"/>
        <availability available="yes" storeId="myFavoritePickupPoint2" preOrder="20" stockCount="234"/>
      </availabilities>
      <cityprices>
        <cityprice cityId="750000000">193000</cityprice>
        <cityprice cityId="710000000">195000</cityprice>
      </cityprices>
    </offer>
  </offers>
</kaspi_catalog>
```

Поля:

- `offer@sku` — артикул: цифры и латиница, **макс 20 символов**, уникален;
- `model`, `brand` — как в Excel;
- `availabilities/availability` — `available` (`yes|no`), `storeId` (код
  склада из раздела «Склады и магазины» кабинета), `preOrder` (атрибут не
  передаётся, если предзаказа нет; макс 30), `stockCount` — остаток;
- `price` — цена, если одинакова во всех городах;
- `cityprices/cityprice@cityId` — цена по городу: **включает НДС**, без
  пробелов, десятичных знаков и посторонних символов;
- цены/сроки предзаказа **per-склад — только в XML** (склады при этом
  должны быть в разных городах).

Автозагрузка: выложить XML на свой http/https-сервер → кабинет →
**Товары → Загрузить прайс-лист → Автоматическая загрузка** → вставить
ссылку. Kaspi забирает файл **каждые 60 минут**, если есть изменения.

Важно: товары из файла, которых нет в продаже, переходят в
«Нераспознанные товары → Без привязки» (выставить вручную); товары,
ранее загруженные/добавленные вручную, но отсутствующие в прайс-листе,
**снимаются с продажи**.

### 5.3. Коды городов (для `cityprice@cityId`)

Из гида («Как получить код города для API-запроса»): Актау 471010000,
Актобе 151010000, Алматы 750000000, Астана 710000000, Атырау 231010000,
Жезказган 351810000, Караганда 351010000, Кокшетау 111010000, Конаев
191610000, Костанай 391010000, Кызылорда 431010000, Павлодар 551010000,
Петропавловск 591010000, Семей 632810000, Талдыкорган 191010000, Тараз
311010000, Туркестан 512610000, Уральск 271010000, Усть-Каменогорск
631010000, Шымкент 511010000. Полный список — в документе по ссылке из
гида.

## 6. Онбординг товаров в кабинете (без API)

- **Привязка к существующей карточке** (buybox): Управление товарами →
  Добавить товар → поиск → проверка описания/характеристик → цена («одна
  для всех городов» или по городам) + остатки на складах → проверка
  **до 15 минут** → в продаже. Для части брендов/категорий нужно
  разрешение (форма в кабинете).
- **Создание новой карточки**: Управление товарами → Добавление товара →
  «Добавить новую карточку товара» (или Kaspi AI): категория+бренд,
  название, фото (первое — главное; видео MP4 ≤30 МБ или YouTube),
  характеристики (основные зависят от категории; для Одежды/Обуви —
  вариативные: цвет/размер/артикул, объединяются в одной карточке), цена,
  остатки → проверка **до 3 рабочих дней**; отклонённые — «Требуют
  доработок» (поля выделены красным + комментарий).
- **Массовая загрузка ZIP-шаблоном**: Управление товарами → Добавить
  товар → Перейти к шаблонам → выгрузка шаблонов → выбрать категорию →
  «Скачать» → заполнить + ZIP вместе с папкой изображений →
  «Нераспознанные товары → Загрузить информацию о товарах» → проверка до
  3 рабочих дней. Причины отказа (гайд q2960): не ZIP; в архиве другие
  шаблоны или нет изображений; неверные названия изображений; пустые
  обязательные поля или **больше 10 столбцов**; шаблон уже
  публиковался; дублирующийся артикул; неверные название/характеристики/
  категория; фотографии не по требованиям.
- **Созданный дубль**: «Я создал новую карточку, но такая уже есть» —
  товар автоматически привязывается к существующей карточке и выставляется
  на продажу.

## 7. Выводы для коммитов 11–13 (по этому снапшоту)

1. **Коммит 11 (создание)**: тело — строго по §3.2 (sku/title/brand/
   category/description/attributes/images); `Content-Type: text/plain`;
   ответ → код загрузки → поллинг `/import/result?i=` (§3.3) до
   FINISHED/ошибок; категории/характеристики/значения — из справочников
   §2 (кэш 24 ч, коды из API, не выдумывать).
2. **Коммит 11 (анти-дубли)**: дубль по гайду «привязывается
   автоматически» (§6) — наш barcode-guard перед созданием остаётся
   правильной защитой от платных ошибок.
3. **Коммит 13 (цены/остатки)**: API-метода нет (§5) — только прайс-лист:
   Excel (структура §5.1, обновление 15 мин) и/или XML (§5.2, авто
   каждые 60 мин). `KASPI_PRICE_API_ENABLED` не вводим.
4. **Варианты размеров/цветов** — Manufacturer code (§3.5): в бэклоге,
   как и решено (не в Коммите 11).
5. **Токен**: `X-Auth-Token` (§1), кабинет → Настройки → Токен API.

## 8. Открытые вопросы (в гайде отсутствуют — не выдумывать)

- Лимиты API (rate limits) и поведение при 429 — в гайде не указаны.
- Код ошибки API при невалидном токене — не указан (проверить тестовым
  токеном при внедрении Коммита 12).
- Максимальный размер ответа справочников (категорий/характеристик) —
  не указан; закладывать cap ответа 2 МБ из ТЗ.
- Полный список городов — «в документе» по ссылке из гида (§5.3 —
  топ-20).
- Метод удаления/деактивации товара через API — отсутствует (rollback
  создания = инструкция ручной деактивации в кабинете).

## 9. Коммит 12: интеграция (BYO-токен адаптер)

Реализовано по этому снапшоту (`backend/services/kaspi_api_client.py`):

- **Флаг** `KASPI_API_ENABLED=false` — контур выключен по умолчанию:
  все `/api/kaspi-api/*` → 404 `KASPI_API_DISABLED`, ноль сетевых
  вызовов (гейт и в роутерах, и в клиенте — defense in depth).
- **Whitelist origin**: `KASPI_API_BASE_URL` — только https и только
  домены `kaspi.kz`; редиректы не следуются (`follow_redirects=False`),
  таймаут 10 с, потолок ответа 2 МБ. Фиксированный API-хост — разрешённое
  исключение SSRF-инварианта `core/ssrf.py` (URL не вводит пользователь).
- **Токен** — только заголовком `X-Auth-Token`; хранение — MultiFernet
  (`KASPI_TOKEN_ENC_KEY` / `KASPI_TOKEN_ENC_KEYS`, ротация без даунтайма);
  наружу отдаётся маска «••••1234»; в логи/аудит токен не попадает
  (лог: method+path+status). Прод + флаг + без ключей шифрования —
  fail-fast при старте (ensure_production_security).
- **Бюджет**: `KASPI_API_CALLS_PER_DAY=500` вызовов/день/пользователь
  (Redis-счётчик) — до пробы живым токеном; **circuit breaker**: 30 с
  после 5xx; **429** → `Retry-After` (дефолт 60 с), backoff поллинга.
- **Импорт** (§3.2): `Content-Type: text/plain`, ≤ 10000 items, weight —
  строкой; асинхронно: очередь `kaspi_api` (отдельный воркер,
  concurrency 1), состояние джобы в Redis 72 ч, поллинг §3.4 с backoff
  5→15→30→60→120→300→600 с, дальше почасовой recheck до 72 ч (модерация
  §6 — до 3 рабочих дней), результат §3.3 по SKU. SSE-прогресс:
  `GET /api/kaspi-api/import-jobs/{id}/events`.
- **Справочники** (§2): кэш per-user в Redis 24 ч
  (`services/kaspi_specs.py`) — категории/характеристики/значения для
  форм и guard'ов Коммита 13. Сброс кэша — при смене/отзыве токена.
- **Квоты/цены**: методов цен/остатков нет (§5) — прайс-лист остаётся
  файловой полосой Коммита 11; `KASPI_PRICE_API_ENABLED` не вводился.

### 9.1. План пробы (первый живой партнёрский токен)

Гайд §8 не публикует лимиты — дефолты консервативны. При первом реальном
токене:

1. Прогнать `validate_token` → зафиксировать фактический код ошибки
   невалидного токена (гипотеза 401/403 — маппинг в `KASPI_TOKEN_INVALID`).
2. Замерить поведение 429: есть ли `Retry-After`, его формат (секунды/
   дата) — уточнить `_parse_retry_after`.
3. Снять реальные категории/характеристики: размер ответа (влияет ли
   cap 2 МБ), типичная латентность (влияет на таймаут 10 с).
4. Отправить тестовый импорт 1 товара: фактические `state`-значения
   результата §3.3 (гипотеза `FINISHED`), скорость модерации.
5. По итогам — скорректировать `KASPI_API_CALLS_PER_DAY` и расписание
   recheck; изменения зафиксировать здесь (§8/§9.1).
