# Uzum Market Seller Open API — снапшот официальной документации

> **Гейт входа интеграции (Коммит 14).** Всё ниже — снято с официальной
> спеки Uzum, ничего не выдумано. Живая валидация — пользователями на проде
> со своими ключами (BYO), наша сторона проверяется контракт-тестами против
> закоммиченного снапшота.

- **Дата снятия:** 2026-12-22
- **Источник (Swagger UI):** <https://api-seller.uzum.uz/api/seller-openapi/swagger/swagger-ui/webjars/swagger-ui/index.html>
- **Спека (OpenAPI 3.0, JSON):** <https://api-seller.uzum.uz/api/seller-openapi/swagger/api-docs>
  (путь раскрыт через `swagger-config` самого UI: `/api/seller-openapi/swagger/v3/api-docs/swagger-config`)
- **Снапшот:** `docs/uzum-seller-openapi.json`,
  sha256 `02c0c6e070508c00c16daa2df5e262fa4a4352bd3f9385b125bdb8503063c78f`
- **Примеры тел (derived from schema):** `backend/tests/fixtures/uzum/*.json`

## 1. Авторизация

- Заголовок **`Authorization: <API_TOKEN>`** — значение ключа целиком,
  **БЕЗ префикса `Bearer`**. Заголовок `token` не используется.
- Ключ выдаётся в кабинете продавца: **«Ключи API»** (см. видео-инструкцию
  Uzum «Как получить API-ключ»).
- **401 Unauthorized** — «Заголовок Authorization отсутствует или пуст»
  (спека, `Unauthorized` response): наш запрос ушёл без ключа или ключ
  невалиден. Подсказка пользователю: *«заголовок Authorization
  отсутствует/пуст — проверьте ключ»*.
- **403 Forbidden** — права ключа:
  - `GET /v3/fbs/sku/stocks` → `fbs-2-seller-access-denied`: нужны права
    **`SKU_READ`**;
  - `POST /v2/fbs/sku/stocks` → `fbs-2-seller-access-denied`: нужны права
    **`SKU_UPDATE`** (плюс `storage-service-04` — «Селлер заблокирован»).
- **Edit-permission не угадываем:** ключ может читать, но не писать.
  Первый live-commit при 403 останавливает джобу, ключ помечается
  `edit_denied`, пользователь получает подсказку выпустить ключ с
  разрешением в кабинете «Ключи API» (см. §9).

## 2. Base URL и ловушка путей

- Base URL из `servers` спеки: **`https://api-seller.uzum.uz/api/seller-openapi`**.
- **Ловушка (задокументирована):** `/v3/api-docs` на хосте
  `api-seller.uzum.uz` — это спека **сервиса отзывов**, а не каталога
  продавца. Спека Seller Open API живёт под префиксом
  `/api/seller-openapi/...` (и отдаётся с RBAC-гейтом на прямые
  doc-пути; рабочий путь — `swagger/api-docs`, см. выше).
- Интеграция строится строго по снятой спеке; base URL настраивается
  `UZUM_API_BASE_URL` (по умолчанию — значение из `servers`).

## 3. Магазины — `GET /v1/shops`

Возвращает массив `{id: int64, name: string}` — «список собственных
магазинов» (`getOwnedShops`). Используется:
- при сохранении ключа (живая проверка: 200 → ключ валиден);
- для выбора `shopId` во всех остальных методах.

## 4. Карточки/SKU магазина — `GET /v1/product/shop/{shopId}`

- `shopId` — path, int64.
- **`page` и `size` — ОБЯЗАТЕЛЬНЫЕ** query-параметры (int32). Остальные
  параметры опциональны: `searchQuery`, `sortBy` (DEFAULT|ORDERS|PRICE|ID|
  ROI|CONVERSION|LEFTOVERS|CREATED_AND_TITLE), `order` (ASC|DESC),
  `productRank` (A..D|N), `filter` (ALL|ACTIVE|…|WITHOUT_REQUIRED_FILTERS).
- Ответ: `{productList: [ProductDto], totalProductsAmount: int32}`.
  `ProductDto` содержит `productId: int64`, `title`, `category` и
  `skuList: [SkuDto]`; **SkuDto** (поля, которые мы используем):
  `skuId: int64`, `barcode: int64` (числовой!), `price: int64` (текущая
  цена продажи, в сумах), `skuTitle`, `productTitle`, `article`, `ikpu`,
  `quantityFbs: int32`.
- Пагинация до конца: `page` начинается с 0 (дефолт стоков — 0), идём
  страницами пока не наберём `totalProductsAmount`.
- Кэш SKU — 1 ч (per-user, Redis).

## 5. Остатки (чтение) — `GET /v3/fbs/sku/stocks`

- Query: `page` (int32, дефолт 0), `size` (int32, дефолт 50),
  `skuIdFrom` (int64) — продолжение постраничной выборки.
  **`GET /v2/fbs/sku/stocks` — `deprecated: true` — НЕ ИСПОЛЬЗУЕМ**
  (в спеке помечен «Получение остатков по SKU (устарело)»).
- Ответ-конверт: `{payload: {skuAmountList: [SkuAmountDto]}, errors: [],
  timestamp, trace, error}`. `SkuAmountDto`: `skuId: int64`,
  `barcode: string` (строка здесь!), `amount: int32`, `fbsLinked`,
  `dbsLinked`, `skuTitle`, `productTitle`, `sellerSkuCode`.
- 400: `fbs-12-illegal-argument` — ошибка валидации page/size/skuIdFrom.

## 6. Цены — `POST /v1/product/{shopId}/sendPriceData`

Тело — **`SendPriceData`**: `{productId: int64, skuList: [NewPriceSku]}`.
**`NewPriceSku`** (required: `skuId`):

| Поле | Тип | Границы |
|---|---|---|
| `skuId` | integer int64 | — |
| `fullPrice` | integer int64 | **1..999999000** (сумы, целые) |
| `sellPrice` | integer int64 | **1..999999000** (сумы, целые) |
| `skuTitle` | string | — |

Guard-контур Коммита 14: границы — из спеки; отклонение цены
> `UZUM_MAX_PRICE_CHANGE_PCT` (30%) от текущей цены из кэша —
подтверждаемое предупреждение (per-item).

## 7. Остатки (запись) — `POST /v2/fbs/sku/stocks`

Тело — **`SkuStockUpdateApiRequestDto`**:
`{skuAmountList: [RestSellerSkuFbsAmountDto]}` (`minItems: 1`).
**`RestSellerSkuFbsAmountDto`** (required: `amount`, `barcode`):

| Поле | Тип | Примечание |
|---|---|---|
| `barcode` | string | **обязателен, уникален в батче** — «ШК ску на стороне маркета» |
| `amount` | integer **int32** | остатки FBS, `>= 0` |
| `skuId` | integer int64 | необязателен для обновления |
| `skuTitle`, `productTitle` | string | необязательны |

- 400: `storage-service-05` (ошибка валидации), `storage-service-09`
  (ошибка при обновлении остатка).
- 403: нет прав `SKU_UPDATE` → edit_denied (см. §1).

## 8. Rate-limit заголовки и X-Request-Id

Каждый ответ несёт шесть заголовков токен-бакета (описаны в
`components/headers` спеки):

| Заголовок | Смысл (из спеки) |
|---|---|
| `X-RateLimit-Remaining` | оставшееся количество запросов на ближайшую секунду |
| `X-RateLimit-Replenish-Rate` | скорость пополнения лимита запросов |
| `X-RateLimit-Burst-Capacity` | максимальное количество запросов за одну секунду |
| `X-RateLimit-Requested-Tokens` | количество токенов, запрашиваемых за текущий запрос |
| `X-RateLimit-Limit-Per-Day` | лимит запросов в день |
| `X-RateLimit-Remaining-Per-Day` | оставшееся количество запросов в день |

Адаптивный бакет Коммита 14 стартует консервативно (1 r/s, 500 чтений/день,
200 write-операций/день на пользователя) и подстраивается по этим
заголовкам; при 429 — пауза до пополнения по `Replenish-Rate`, дневной
бюджет — по `Remaining-Per-Day`. `X-Request-Id` — наш сквозной
идентификатор запроса: попадает в логи, телеметрию и шаблон тикета
поддержки.

## 9. Интеграция (Коммит 14): рамка прод-беты

- **Dry-run по умолчанию.** Live-commit требует: просмотренный preview +
  `confirm_guards[]` + явный consent «понимаю, что цены/остатки изменятся
  в магазине»; первый live-commit — модальное подтверждение.
- **Квота-заглушка** до Коммита 9: `UZUM_FREE_SKU_PER_MONTH` (50)
  через `export_quota` items-дедуп.
- **Телеметрия вместо пробы** (`uzum_api_observations`, ретеншн 90 дней):
  распределение 401/403/429/5xx, наблюдаемые бакеты, p95 latency —
  админ-панель «Uzum API» + kill-switch. Коммит 14.1 (через 2 недели
  прод-данных) корректирует стартовые лимиты по агрегированной телеметрии.
- **Деградация:** сеть/таймаут/5xx/breaker → честная ошибка + файловая
  полоса `.xlsm` (`GET /api/export/xlsx/uzum`) продолжает работать.
- Живой E2E не проводился (нет нашего токена): проверено контракт-тестами
  против этого снапшота и локальным stub-сервером; прод-валидация —
  пользователями через diagnostics + dry-run + feedback-loop.

## 10. Открытые вопросы (не выдумывать)

- Скидки: семантика пары `fullPrice`/`sellPrice` в спеке не описана —
  шлём `fullPrice` = цена до скидки, если пользователь указал, иначе
  равной `sellPrice`; уточним по телеметрии/тикетам.
- Сброс дневного лимита: часовой пояс `*-Per-Day` в спеке не указан —
  считаем консервативно (свои UTC-счётчики) до первых телеметрических
  данных.
- Индексация `page` для продуктов: обязательный параметр без дефолта;
  используем 0-based по аналогии со стоками (дефолт 0).
