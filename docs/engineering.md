# Инженерные основы: разработка, тесты, CI, гигиена репозитория

Этот документ — единая точка входа для инженерных практик проекта.
Патч «Неделя 4: инженерные основы» (код-ревью): тесты, CI, pre-commit,
разбиение монолитных файлов, DNS-pinning в SSRF-защите, чистка репозитория.

---

## 1. Локальная разработка

### Первый запуск

```bash
# backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
cp ../.env.example ../.env   # и заполнить секреты

# frontend
cd frontend
npm ci
```

Dev-контейнеры (backend + все celery-воркеры) работают от непривилегированного
пользователя `app` (R29, как в проде). Volume'ы `media` и `ozon_templates`,
созданные до R29 от root, после перехода нужно пересоздать:
`docker compose down -v` (dev-данные медиа будут потеряны) или разово
`docker compose run --rm -u root backend chown -R app:app /app/media /app/templates/ozon`.

Порты dev-стека (PostgreSQL 5432, Redis 6379, backend 8000) с R29 публикуются
только на `127.0.0.1` — dev-стек не торчит в локальную сеть (В-4 ревью).
Если нужен доступ с другого устройства, верните `"5432:5432"` и т.п. в
`docker-compose.yml`.

### Тесты

```bash
cd backend
make test          # или: python -m pytest

cd ../frontend
npm run test       # Vitest: хук debounce, чистые функции api/client, useProducts
```

Тесты не требуют БД, Redis и интернета: покрывают чистую логику
(SSRF-валидация и DNS-pinning, шифрование Celery-payload, денежные
преобразования Decimal→float, восстановление зависших статусов, хелперы
генерации XLSX). Фронтенд-тесты (Vitest + Testing Library, jsdom) тоже
без сети — API замокан. Новая функциональность без тестов — не мержится.

### Линтеры

```bash
cd backend
make lint          # CI-гейт: полный набор (ужесточён в Round 34)
make lint-full     # алиас make lint (истор. имя; чист с Round 21)
make format        # black + ruff --fix

cd ../frontend
npm run lint       # eslint
npm run format     # prettier
```

**Стилевой долг** (полный набор ruff): 447 замечаний в старом коде
(замер до Round 17) — в основном `W293/W292` (пробелы/переводы строк),
`B008` (FastAPI `Depends()` в дефолтах — норма для FastAPI), `UP006/UP035`
(старые аннотации), `I001` (сортировка импортов). План (выполнен:
Round 21 — 0 замечаний; Round 34 — CI-гейт переведён на полный набор):

1. CI гейтится только на `E9,F63,F7,F82` (падения и критические ошибки);
2. новые файлы обязаны проходить полный набор (все файлы недели 4 проходят);
3. долг закрывается постепенно: `ruff check --fix` по каталогу за PR
   (`routers/`, затем `services/`, затем `parsers/`), один каталог — один PR.

Round 17 закрыл линию `routers/` (п. 3): `backend/routers/` чист по полному
набору. Что сделано:

- `B008` исключён из набора (`pyproject.toml` → `ignore`): FastAPI
  `Depends()` в дефолтах параметров — идиоматичный паттерн фреймворка
  (см. выше), не долг;
- B904: `raise ... from e` (или `from None`, где исключение не связано) —
  20 мест: честная цепочка причин в traceback, API-ответы не изменились;
- SIM105: `try/except: pass` вокруг необязательной записи статистики →
  `with contextlib.suppress(Exception)` (5 мест, `_bulk`/`_delete`/`_single`);
- F401/F841: мёртвый импорт `write_rows` удалён из `routers/templates.py`
  (функция жива в `services/xlsx_io.py`); имя `total` в delete-all убрано —
  COUNT-запрос сохранён (побочный эффект монолита), счётчик берётся из
  rowcount;
- F401-реэкспорты в `routers/import_router/__init__.py` и
  `routers/products/__init__.py` объявлены через `__all__` (прецедент —
  `routers/photos/__init__.py`, Р21): точки патчинга тестов
  (`repo`/`stats_repo`/`op_log`) и публичный API пакетов — явно;
- I001/W292: сортировка импортов (`photos/__init__.py`, `products/_lists.py`)
  и перевод строки в конце файла (`defaults.py`, `templates.py`,
  `import_router/_file_import.py`).

Round 18 закрыл линию `services/` (31 замечание — см. выше):

- B007/B905/UP006/UP035/UP045/E712/I001/W292 — правки в духе
  Round 17 (E712: SQLAlchemy-фильтр `Category.is_active == True` →
  `.is_(True)` — каноничное `IS true`, NULL-строки не проходят так же);
- B905: `zip(..., strict=...)` — `strict=True` только там, где равенство
  длин гарантировано конструкцией (`asyncio.gather` возвращает ровно по
  результату на задачу, `ozon_specs/_attributes.py`); `strict=False` —
  там, где усечение по короткому — текущее поведение (`xlsx_io.write_columns`
  принимает произвольный dict-of-columns);
- F841 — мёртвые переменные удалены (`warning`/`normalized_flag` в
  attribute_normalizer — никогда не читались, `status_word` в email_service);
  `c_sku` в aliexpress/_workbook: вызов `ws.cell(...)` с побочным эффектом
  (создаёт ячейку) сохранён, убрано только имя;
- F401 — мёртвые импорты: `_norm` в xlsx_generator/megamarket.py,
  `_wb_headers` в wb_specs/__init__.py (тесты ходят напрямую в
  `services.wb_specs._http`, публичный `__all__` не менялся);
- F601 — 4 дубликата ключей в TNVED-справочнике (`видеорегистратор`,
  `крекеры`, `уайт-спирит`, `ацетон`) — данные монолита 1:1, помечены
  `# noqa: F601`: в dict-литерале ключ встаёт на позицию первого вхождения,
  значение — последнего; порядок ключей материален
  (test_key_order_and_cross_values), удаление любого вхождения меняло бы
  позицию или значение;
- SIM105 — `media_service.py`: закрытие HTTP-ответа через
  `contextlib.suppress(Exception)`.

Round 19 закрыл линию `parsers/` (145 замечаний — финальная линия плана п. 3):

- W293/W292/I001/UP006/UP035/UP045/F401 — хвостовые пробелы (включая
  пустые строки внутри docstring — ruff их не чинит автоматически,
  почищены вручную: docstring не читается в рантайме), EOF-newline,
  сортировка импортов, `typing.Dict/List/Optional` → `dict/list/str | None`,
  мёртвые импорты (`typing.Optional/Any`, `utils.SERVICE_MARKERS`,
  `utils.find_column`) — безопасные фиксы ruff + ручные docstring'и;
- B904 (7): `raise ... from e` (или `from None` для `TimeoutException`/
  `TransportError` без переменной) в ozon.py, yandex/_parser.py,
  yml_parser.py (×5);
- B023 (4): `get_val` в ozon.py и yandex/_parser.py — раннее связывание
  переменной цикла дефолт-аргументом (`def get_val(key, *, row=row)`):
  get_val вызывается только внутри своей итерации, поведение 1:1,
  но замыкание больше не зависит от позднего связывания;
- B905 (2): `Row.to_dict` → `strict=False` (Row может быть собран с
  непрямоугольными данными — прежнее тихое усечение сохранено),
  `Table.dropna_all` → `strict=True` (инвариант класса: `_indices`
  всегда длины `_rows`, конструктор/copy/dropna_all/iloc согласованы);
- SIM102/SIM117/F541 — объединение вложенных `if` (factory/_smart.py),
  объединение вложенных `with` (yml_parser.py), снят пустой f-префикс
  (wildberries.py).

Round 20 закрыл линию `tests/` (45 замечаний):

- I001 (13) — сортировка импортов, включая объединение дублирующихся
  `from ... import`-блоков (products_repo, aliexpress) и разделение
  aliased-импортов по операторам (дефолт ruff `combine-as-imports=false`)
  в matching/photos/yandex_parser;
- F401 (18): мёртвый `pytest` в test_wb_specs_split.py удалён (весь файл
  на `asyncio.run`); остальные 16 — smoke-импорты split-тестов (aliexpress
  `_sheets`/`_utils`, columns ×7, factory `_smart`, products_repo ×6)
  помечены `# noqa: F401` с обоснованием: импорт под-модулей/имён путём
  импортёров и есть проверка разбиения, удаление ослабило бы тест
  (прецедент round18 — F841 с побочным эффектом сохраняет вызов);
- B006 — `_patch(payload={"sub": "1", ...})` в test_cookie_auth.py →
  None-паттерн (все вызовы без аргументов, персистентностью default
  между вызовами никто не пользуется);
- B007 (4) — распаковка 6-элементных кортежей YANDEX_TEMPLATE_COLUMNS в
  test_xlsx_yandex_split.py: неиспользуемые имена с `_`-префиксом,
  распаковка сохранена — она проверяет арность элементов;
- SIM300 (4) — yoda-условия развёрнуты (`{...} == pkg.X`,
  `t == "Статус карточки"`) — коммутативные `==` на set/str;
- C402/C408/C416/UP012 — `dict(genexpr пар)` → `dict(repo.batches[0])`,
  `dict(kwargs)` → литерал, `[v for v in x]` → `list(x)`,
  `.encode("utf-8")` → `.encode()`;
- F841 — `req = make_request(...)` в test_media_owner_ok удалён (req не
  использовался, make_request без побочных эффектов);
- невалидная noqa-директива test_columns_split.py:67 (без списка кодов)
  убрана — на строке замечаний нет.

Остаток долга после Round 20 — 28 замечаний: `alembic/` (9), `core/` (7),
`database/` (4), `tasks/`/`connectors/` (по 3), `models/`, `celery_app.py`
(по 1) — последний эшелон, закрывается финальной линией.

Round 21 закрыл остаток (28 замечаний в 7 каталогах) — **стилевой долг
ruff по всему backend погашен полностью (447 → 0)**:

- I001 (10) — сортировка импортов: 6 миграций alembic, core/auth.py,
  database/models.py, database/repository/stats.py,
  tasks/catalog_tasks/_reconcile.py, tasks/matching/_match.py,
  tasks/recovery.py;
- W292 (9) — EOF-newline (миграции, celery_app.py, core/, database/,
  models/schemas.py, connectors/); W291 (1) — хвостовой пробел в
  docstring baseline-миграции (внутри строки, ruff не чинит — вручную,
  прецедент round19);
- F401 — `datetime` в database/repository/stats.py (используется только
  `timedelta`) удалён;
- UP042 — `Platform(str, Enum)` → `Platform(StrEnum)` (Python 3.12):
  единственное наблюдаемое различие — `str()`/f-string на самом члене
  (`'Platform.OZON'` vs `'ozon'`); по коду члены Platform нигде не
  форматируются в строки (роутеры принимают `platform: str`, ключи
  dict-литералов в templates.py сравниваются по str-hash/eq,
  `all_values()` возвращает `.value`), в тестах Platform не используется;
- B904 (2) — core/auth.py (`from None`: except без переменной, причина
  сознательно отброшена — невалидный sub), connectors/yandex_seller.py
  (`from e`);
- SIM102 — yandex_seller.py: вложенные `if` в цикле по commodityCodes
  объединены (короткое замыкание `and` сохраняет порядок проверок);
- E741 — error_handler.py: `l` → `part` в генераторе по `err["loc"]`.

Стилевой долг полного набора ruff (`E,F,W,I,UP,B,C4,SIM` кроме `E501,B008`)
после Round 21 — **0 замечаний во всём backend**. CI-гейт
(`--select E9,F63,F7,F82`), compileall, pytest (338) и OpenAPI-снапшот
(100 маршрутов, sha256 неизменен) — зелёные.

### Pre-commit

```bash
pip install pre-commit
pre-commit install        # хуки на каждый коммит
pre-commit run --all-files
```

Хуки: гигиена файлов (пробелы, YAML/JSON, конфликт-маркеры, запрет файлов
>1 МБ), ruff + black (backend), eslint + prettier (frontend). Все
авто-фиксы применяются к коммиту автоматически.

**Важно:** автоправки первой установки уже внесены — Round 22 сделал
запланированный этим абзацем единый коммит `style: pre-commit autofix`:
black по backend (89 файлов), prettier по frontend (25 файлов),
EOF-newline для 21 конфига (Dockerfile×4, compose×2, nginx×3,
alembic.ini, vite.config.js, email-шаблоны, data-JSON). `pre-commit
run --all-files` сейчас чист, отдельные правки не нужны.

Долг frontend-eslint, зафиксированный после Round 22 (11 warnings), закрыт
Round 23 — `npm run lint` теперь 0/0:

- `no-console` (8): диагностика catch-блоков переведена на
  `utils/logger.js` — единая точка логирования (console инкапсулирован
  только там, `eslint-disable no-console` на уровне файла); вызовы
  семантически 1:1 (`logger.error/warn` = прежние `console.error/warn`);
- `react-hooks/exhaustive-deps` (2): `v` в ExportModal (`validation ||
  preview?.validation || {}`) стабилизирован `useMemo` — зависимые
  memo (errorCountByCanon, blockingFields) больше не пересчитываются на
  каждый рендер; значения те же (чистые функции от v);
- `react-refresh/only-export-components` (1): `resetOnboarding` +
  `STORAGE_KEY` вынесены из OnboardingTour.jsx в
  `onboarding/onboardingStorage.js` (файл компонента экспортирует только
  компонент; STORAGE_KEY экспортирован — импортёр OnboardingTour,
  потребитель reset — HelpPage).

### Зависимости (dependabot)

На момент Round 24 открыто 16 dependabot-PR: backend pip (pydantic,
celery, kombu, bcrypt, python-multipart), frontend npm (eslint 10 major,
eslint-plugin-react-hooks 7, eslint-config-prettier 10, minor-группа),
GitHub Actions (checkout 7, setup-node 7, setup-python 7, codeql 4),
Docker (python 3.15-slim, node 26-alpine, nginx 1.31-alpine). Линия
закрывается по категориям — от наиболее к наименее верифицируемым
локальными гейтами.

Round 24 закрыл backend-pip часть (PR #8, #9, #10, #11, #13) — подняты
нижние границы в `requirements.txt` до фактически установленных в
dev-окружении версий (pydantic 2.14.3, celery 5.7.0, kombu 5.7.0,
bcrypt 5.0.0, python-multipart 0.0.33): все контрольные прогоны этих
раундов уже выполнялись на них, изменений установленного кода нет
(`pip install --dry-run` — nothing to install). Гейты после правки:
`pip check` — 0 broken, ruff/CI-гейт 0, pytest 338, OpenAPI-снапшот
идентичен (100 маршрутов, sha256 неизменен). Остаток линии: frontend-npm
(включая миграцию eslint на flat config), Actions, Docker.

Round 25 закрыл frontend-npm часть (PR #12, #15, #16):

- обновлены react/react-dom 19.3.1, @types 19.3, vite 8.3,
  @vitejs/plugin-react 6.3, eslint-plugin-react-refresh 0.5.7,
  eslint-plugin-react 7.37.5, oxlint; добавлены явно `@eslint/js`,
  `globals`, `@testing-library/dom` (peer у jest-dom@7 и
  @testing-library/react@16, устанавливается только при явном объявлении);
- `.eslintrc.json` → `eslint.config.js` (flat config — с ESLint 9 формат
  по умолчанию, eslintrc-файлы не читаются): тот же набор правил
  (`eslint:recommended` + `plugin:react/recommended` + `prettier` последним;
  env browser/node/es2021 → `globals` + `ecmaVersion: latest`); lint-скрипт
  без удалённого флага `--ext`; pre-commit eslint-хук аналогично;
- **eslint-plugin-react-hooks 5→7**: v7 расширил recommended-пресет
  15 compiler-правилами (purity, immutability, refs, …) в error — чтобы
  обновление НЕ меняло набор проверок, подключены только правила пресета
  v5 (rules-of-hooks error, exhaustive-deps warn); включение compiler-правил
  v7 — отдельная линия долга с анализом каждого замечания;
- **PR #14 (eslint 10) не мержится**: последний eslint-plugin-react 7.37.5
  не поддерживает ESLint 10 (peer `^9.7`; detect-путь вызывает удалённый
  `context.getFilename()`) — его мерж сломал бы `npm ci` (ERESOLVE) и
  линт. ESLint остаётся на 9.39.5; когда плагин выпустит поддержку 10.x —
  минорный раунд (в recommended 10 добавлено `preserve-caught-error`:
  throw в catch должен сохранять caught-ошибку в `cause` — правка одной
  строки в `api/sse.js` при переходе);
- единственная правка кода под новый recommended: `catch (e) { /* ignore */ }`
  → `catch {` в onboardingStorage.js (`no-unused-vars` в ESLint 9+
  проверяет caught-переменные — caughtErrors: all; optional catch binding,
  поведение 1:1).

Гейты Round 25: `npm run lint` 0/0 (exit 0), Vitest 34, build, prettier —
зелёные; `npm ci` на чистой копии без флагов — успешно (peer-дерево
конфликтов не имеет); backend-гейты контрольные зелёные (pytest 338,
OpenAPI-снапшот идентичен). Остаток линии: Actions (PR #2, #4, #5, #7),
Docker (PR #1, #3, #6).

Round 26 закрыл GitHub Actions часть (PR #2, #4, #5, #7) — ci.yml
(`checkout` v4→v7 ×3, `setup-python` v5→v7, `setup-node` v4→v7) и
codeql.yml (`checkout` v4→v7, `codeql-action` init/analyze v3→v4).
Мажорные переходы проверены по action.yml целевых тегов: все используемые
inputs (`python-version`/`node-version`, `cache`, `cache-dependency-path`,
`languages`, `build-mode`, `queries`, `category`) сохранены; рантайм
node24 требует runner v2.327.1+ (GitHub-hosted — свежие). Checkout v7
отказывает pwn-паттернам `pull_request_target` по умолчанию — наши
триггеры (`push`/`pull_request`) не затронуты; setup-node v7 удалил
`NODE_AUTH_TOKEN`-fallback (registry-url не используем) и v6-кэш npm по
`packageManager`-полю (в package.json его нет). CodeQL Action v3
депрекация декабрь 2026 — v4 обязателен. Статическая верификация: YAML
парсинг, actionlint 1.7.7 — 0 замечаний; полный прогон гейтов после
правки зелёный (pytest 338, Vitest 34, lint/build).

Round 27 закрыл Docker-часть (PR #1, #3, #6) — линия dependabot
завершена. Прод-рантаймы подняты на актуальные мажорные: `python:3.12-slim`
→ `3.15-slim` (backend/Dockerfile + Dockerfile.prod), `node:20-alpine` →
`26-alpine` (frontend/Dockerfile + build-стейдж Dockerfile.prod),
`nginx:1.27-alpine` → `1.31-alpine` (runtime-стейдж Dockerfile.prod).
До правки выполнена верификация совместимости:

- **python 3.15**: симуляция `pip install -r requirements.txt
  -r requirements-dev.txt` на целевой версии (`pip download
  --python-version 315 --only-binary=:all:`) — резолв всего дерева
  успешен, 73 wheels, у всех скомпилированных пакетов есть cp315/abi3
  (asyncpg 0.32.0, greenlet 3.5.6, pillow 13.0.0, psycopg2-binary
  2.9.13, pydantic-core 2.50.4, markupsafe 3.0.4, cffi 2.1.1 — cp315;
  bcrypt 5.0.0 — cp39-abi3, cryptography 50.0.2 — cp315-abi3), ни одна
  нижняя граница requirements не занижена; grep по backend на модули,
  удалённые в 3.13+ (PEP 594, lib2to3, distutils, pkg_resources) и
  deprecated-вызовы (`datetime.utcnow`, `get_event_loop`) — 0
  совпадений (`core/time.py`-хелпер уже на `datetime.now(UTC)`);
  полный pytest на Python 3.13 (ближайший доступный к 3.15 в
  dev-окружении) — 338 passed, exit 0;
- **node 26**: engines всей тулчейны допускают 26 (vite 8.3.8 /
  plugin-react 6.3.0 / oxlint 1.93.0 — `^20.19.0 || >=22.12.0`;
  vitest 5.1.0 — `^22.12.0 || ^24.0.0 || >=26.0.0`; eslint 9.39.5,
  react-hooks 7.1.1, prettier, testing-library — `>=18`), поле
  `engines` в package.json проекта не задано;
- **nginx 1.31**: конфиги (deploy/nginx) уже на современном синтаксисе
  (`listen 443 ssl` + `http2 on`, без deprecated `listen … ssl http2`
  и `ssl on`); изменённый с 1.27 на 1.31 комментарий в
  https.conf.disabled.

CI-покрытие прод-рантаймов: до раунда backend-гейт гонял pytest только
на 3.12, frontend — только на Node 22, при этом docker-job проверяет
сборку, но не тесты. Добавлены матрицы в ci.yml: backend
Python [3.12, 3.15] (3.12 — минимальная версия разработки), frontend
Node [22, 26]. Гейты раунда: ruff 0, black 223 unchanged, pytest 338
(3.12) и 338 (3.13 — контрольный на промежуточной мажорной),
OpenAPI-снапшот идентичен, ESLint 0/0, Vitest 34, build, prettier,
`npm ci` на чистой копии, actionlint 0 замечаний. Образы локально не
собираются (Docker недоступен в dev-окружении): финальное
подтверждение — docker-job и матрицы CI на GitHub сразу после пуша.

Линия dependabot (16 открытых PR инвентаризации Round 24) закрыта
полностью: backend-pip (Round 24), frontend-npm (Round 25), GitHub
Actions (Round 26), Docker (Round 27); PR #14 (eslint 10) —
осознанная блокировка upstream до поддержки eslint-plugin-react
(см. Round 25).

Round 28 (hotfix сборки) — параметризуемый индекс PyPI. Инцидент:
локальная сборка backend-образа после Round 27 падала на
`pip install` — `SSLError(SSLEOFError(UNEXPECTED_EOF_WHILE_READING))`
на `/simple/…/` при доступных Docker Hub (образ python:3.15-slim
скачался), npm registry (frontend собрался) и GitHub (push прошёл).
Причина — сетевая, не кода: pypi.org из сетей РФ обрывается на этапе
TLS с 01.06.2026 (DPI; Habr/Meduza/vc.ru). CI GitHub собирает образы
из чистой сети раннеров — репозиторий не затронут. Правка:
`ARG PIP_INDEX_URL=https://pypi.org/simple` + проброс в ENV в
backend/Dockerfile(.prod) (дефолт = официальный индекс, поведение
1:1); в docker-compose.yml (backend — long-form build + args) и
docker-compose.prod.yml (build.args) — `PIP_INDEX_URL:
${PIP_INDEX_URL:-https://pypi.org/simple}`, чтобы `docker compose
up --build` подхватывал env. Зеркала проверены полным резолвом
prod-дерева на py3.15 (`pip download --only-binary=:all:` — 62 wheels,
exit 0) и сверкой checksums с официальными колёсами: рекомендованное
`https://mirrors.cloud.tencent.com/pypi/simple` (набор версий 1:1 с
официальным), запасное `https://repo.huaweicloud.com/repository/pypi/simple`
(отстаёт на минорные версии отдельных пакетов); зеркало Яндекса
удалено (404), Tsinghua отдаёт 403 на скачивание файлов. Локальная
сборка в сетях с блокировкой (PowerShell):
`$env:PIP_INDEX_URL="https://mirrors.cloud.tencent.com/pypi/simple"`
+ `docker compose up --build`.

## 2. CI (GitHub Actions)

`.github/workflows/ci.yml`, четыре job'а на каждый push/PR:

| Job | Что делает |
|---|---|
| **backend** | `ruff check .` (полный набор, ужесточён Round 34) + `python -m pytest` (матрица Python 3.12 / 3.15 — 3.15 = рантайм прод-образа, Round 27) |
| **migrations** | `alembic upgrade head` на чистой БД PostgreSQL 15 из services (Round 35: до этого миграции в CI не проверялись) |
| **frontend** | `npm ci` + `npm run lint` + `npm run test` (Vitest) + `npm run build` (матрица Node 22 / 26 — 26 = рантайм build-стейджа прод-образа, Round 27) |
| **docker** | сборка `backend/Dockerfile.prod` и `frontend/Dockerfile.prod` |

Требование: **main всегда зелёный**. Красный CI — блокер для мержа.

## 3. Структура кода (после недели 4)

Девятнадцать монолитов разбиты на пакеты с сохранением публичного API импортов
(ни один импортёр не менялся):

| Было | Стало | Публичный API |
|---|---|---|
| `tasks.py` (1331 строк) | пакет `tasks/`: `recovery`, `matching`, `progress`, `migrate_tasks`, `media_tasks`, `catalog_tasks`, `export_tasks` | `from tasks import get_progress, migrate_product_task, ...` |
| `database/repository.py` (1087) | пакет `repository/`: `products`, `operation_logs`, `attributes`, `variants`, `stats` | `from database.repository import repo, op_log, attr_repo, variant_repo, stats_repo` |
| `services/xlsx_generator.py` (1455) | пакет `xlsx_generator/`: `columns`, `common`, `yandex`, `ozon`, `simple` | `from services.xlsx_generator import generate_export` |
| `routers/export.py` (985) — Р1 | пакет `routers/export/`: `_support`, `_queries`, `_xlsx_dispatch`, `templates`, `preview`, `files`, `xlsx` | `from routers import export; export.router` |
| `services/template_filler.py` (993) — Р2 | пакет `template_filler/`: `_common`, `_sheet_scan`, `_storage`, `_values`, `_filler` | `from services.template_filler import fill_official_template, ...` |
| `services/category_service.py` (709) — Р6 | пакет `category_service/`: `_mocks`, `_api_loaders`, `_storage`, `_service` | `from services.category_service import category_service, CategoryService` |
| `routers/categories.py` (687) — Р7 | пакет `routers/categories/`: `_support`, `specs_refresh`, `specs_admin`, `specs`, `catalog`, `mappings` | `from routers import categories; categories.router` |
| `services/ozon_specs.py` (635) — Р8 | пакет `ozon_specs/`: `_http`, `_tree`, `_attributes`, `_storage`, `_refresh` | `from services.ozon_specs import refresh_ozon_specs` |
| `services/specs_monitor.py` (419) — Р9 | пакет `specs_monitor/`: `_keys`, `_lifecycle`, `_pause`, `_queries` | `from services import specs_monitor` |
| `routers/products.py` (791) — Р10 | пакет `routers/products/`: `_support`, `_bulk`, `_lists`, `_single`, `_delete` | `from routers import products; products.router`, `products.repo` (точки патчинга тестов) |
| `services/tnved_mapper.py` (694) — Р11 | пакет `tnved_mapper/`: `_database_a`, `_database_b`, `_database` (склейка `{**A, **B}`), `_lookup` | `from services.tnved_mapper import suggest_tnved, get_tnved_description, search_tnved, TNVED_DATABASE` |
| `services/spec_validator.py` (618) — Р12 | пакет `spec_validator/`: `_canon`, `_ozon_base`, `_attributes`, `_entry` | `from services.spec_validator import validate_product_by_spec, validate_products_by_specs` (импортёр routers/export/preview.py) |
| `routers/import_router.py` (612) — Р13 | пакет `routers/import_router/`: `_support`, `_preview`, `_key_import`, `_file_import` | `from routers import import_router; import_router.router`, `import_router.repo`/`op_log`/`stats_repo` (точки патчинга) |
| `database/repository/products.py` (593) — Р14 | пакет `repository/products/`: `_serialize`, `_filters`, `_async_reads`, `_sync_reads`, `_writes`, `_bulk_import`, сборка класса `_repository` (миксины) | `from database.repository.products import ProductRepository, repo`; статические `ProductRepository._to_dict/_variant_rows/_attr_rows` (через класс — variants.py/attributes.py/test_money_helpers.py) |
| `tasks/migrate_tasks.py` (529) — Р15 | пакет `migrate_tasks/`: `_notify`, `_single`, `_batch` | `from tasks.migrate_tasks import migrate_batch_task, migrate_product_task` (импортёр tasks/__init__.py); Celery-имена явные `tasks.*` |
| `services/yandex_specs.py` (443) — Р16 | пакет `yandex_specs/`: `_http`, `_tree`, `_parameters`, `_storage`, `_refresh` | `from services.yandex_specs import refresh_yandex_specs` (импортёр tasks/catalog_tasks/_refresh.py — локальный импорт в теле задачи) |
| `services/wb_specs.py` (313) — Р17 | пакет `wb_specs/`: `_http`, `_subjects`, `_characteristics`, `_storage`, `_refresh` | `from services.wb_specs import refresh_wildberries_specs` (импортёр tasks/catalog_tasks/_refresh.py — локальный импорт в теле задачи) |
| `services/xlsx_generator/aliexpress.py` (604) — Р18 | под-пакет `xlsx_generator/aliexpress/`: `_layout`, `_rows`, `_workbook`, `_sheets`, `_utils` | `from services.xlsx_generator.aliexpress import build_aliexpress_workbook, ...` (импортёры export_builder.py, routers/export/files.py, routers/templates.py, xlsx_generator/__init__.py) |
| `services/xlsx_generator/columns.py` (597) — Р19 | под-пакет `xlsx_generator/columns/`: `_styles`, `_ozon`, `_yandex` | `from services.xlsx_generator.columns import ...` (импортёры common/yandex/ozon/simple) |
| `tasks/matching.py` (459) — Р20 | пакет `matching/`: `_text`, `_cache`, `_match`, `_attrs` | `from tasks.matching import _pick_target_category, _ensure_canonical_attributes, _base_source, _safe_float, _spec_cache_invalidate, _stem_ru` (импортёры tasks/migrate_tasks/_single+/_batch, tasks/catalog_tasks/_refresh, tests/test_money_helpers.py) |
| `routers/photos.py` (298) — Р21 | пакет `routers/photos/`: `_support`, `_proxy`, `_manage`, `_upload`, `_download` | `from routers import photos; photos.router` (импортёр main.py не менялся); порядок include_router — как порядок объявления в монолите |
| `tasks/catalog_tasks.py` (297) — Р22 | пакет `catalog_tasks/`: `_refresh`, `_reconcile` | `from tasks.catalog_tasks import refresh_specs_task` (импортёр tasks/__init__.py); Celery-имя явное `tasks.refresh_specs_task` |
| `services/xlsx_generator/yandex.py` (362) — Р23 | под-пакет `xlsx_generator/yandex/`: `_values`, `_instruction`, `_book` | `from services.xlsx_generator.yandex import build_yandex_workbook` (импортёр xlsx_generator/__init__.py, резервная ветка generate_export) |
| `parsers/yandex.py` (342) — Р24 | пакет `parsers/yandex/`: `_support`, `_parser` | `from parsers.yandex import YandexFileParser` (импортёр parsers/factory/_registry.py) |
| `parsers/factory.py` (334) — Р25 | пакет `parsers/factory/`: `_smart`, `_registry`, `_api` | `from parsers.factory import parse_file, preview_file, get_parser` (импортёр parsers/__init__.py); PARSERS и классы реэкспортированы |

Фронтенд (Р3–Р5): `pages/SpecsPage.jsx` (1115) → оркестрация 437 строк +
`components/specs/`; `pages/ProductsPage.jsx` (1095) → 641 строка +
`components/products/` (таблица/пагинация/баннер/хуки); `src/api.js` (1016,
82 метода) → пакет `src/api/` из 10 доменных модулей с агрегатором
`api/index.js` (`import { api } from '../api'` работает без изменений).

Фронтенд-модернизация (Round 7):

- **React Router 7 (BrowserRouter, Round 38)** — маршруты вместо стейта `currentView`:
  рабочие виды `/dashboard`, `/products`, `/import`, `/mapping`, `/specs`,
  `/specs-monitor` (только админ), `/templates`, `/history`; публичные
  страницы `/privacy`, `/terms`, `/help`, `/verify-email`,
  `/forgot-password`, `/reset-password`. Round 38 (SEO-инфра): BrowserRouter
  с basename `/app` (прод; в dev — `/`) вместо HashRouter: корень сайта `/` —
  индексируемый статический маркетинг (генератор `frontend/tools/seo`,
  выход `dist-seo`, честный 404 вне `/app`), письма и легаси-хэш-ссылки
  ведут на `/app/…` (redirect-скрипт — генерируемый артефакт
  `public/legacy-redirect.js` из `redirect-map.json`, подключается внешним
  тегом, CSP — `script-src 'self'` без хэшей; дрифт ловят
  `tools/seo/redirect-map.drift.test.mjs` и CI-гейт с `git diff`, ревью
  Коммита 2 — I3). Восстановление последней вкладки сохранено
  (localStorage `marketplace_active_view`, значения 1:1 = имена маршрутов);
- **TanStack Query v5** — серверный кэш вместо ручных useState+useEffect:
  ключи `['products', …]` (список страницы + App-список), `['stats']`,
  `['gaps']`, `['spec-names']`, `['edit-history']`; мутации заканчиваются
  инвалидацией префикса — проброс `refreshKey` из App в ProductsPage
  удалён; при логауте кэш очищается целиком (`queryClient.clear()`);
- **Debounce поиска** — `hooks/useDebouncedValue` (300 мс): в queryKey
  уходит задержанное значение, инпут остаётся мгновенным;
- **Vitest** — `vitest.config.js` (jsdom) + `src/test/setup.js`, тесты в
  `src/**/*.test.{js,jsx}`; в CI добавлен шаг `npm run test`. Ревью Коммита 2
  (I3): включён и `tools/seo/**/*.test.mjs` — дрифт-гейт артефакта
  `legacy-redirect.js` против `redirect-map.json`. Сборка —
  `npm run build` = `node tools/seo/build.mjs && vite build`: генерация
  артефакта до vite, чтобы тот скопировал его из `public/` в `dist/`.

Push вместо polling + миниатюры (Round 8):

- **SSE-прогресс задач** — `backend/core/sse.py::task_events` (первый кадр
  мгновенно, дедуп неизменных снимков, keepalive каждые 15 с, лимит жизни
  потока 600 с, терминальный статус закрывает поток). Эндпоинты:
  `GET /api/migrate/batch/{id}/events` (completed/failed),
  `GET /api/specs/{p}/refresh/{id}/events` (+paused — терминальный:
  продолжение на странице мониторинга), `GET /api/admin/specs-tasks/events`
  (мониторинг без терминала: поток живёт до лимита, фронт переподключается).
  Заголовок `X-Accel-Buffering: no` отключает буферизацию nginx; старые
  polling-эндпоинты `/progress` остаются рабочим резервом;
- **api/sse.js** — клиент поверх fetch+ReadableStream (EventSource не умеет
  наши cookie+CSRF): `watchTask` — SSE с автопереподключением, при сбое
  SSE до первого события или 3 сбоев подряд — тихий откат на polling тех же
  данных, общий timeout на SSE и резерв. Потребители: useMigration,
  MigrateModal, BatchMigrateModal (проп `pollProgress` из App удалён),
  SpecsPage, SpecsMonitorPage (setInterval'ы удалены);
- **Миниатюры /media/thumbs** — WebP ≤ 320px, генерируются Pillow'ом при
  первом запросе и кэшируются на диске (`media/thumbs/<путь оригинала>.webp`,
  атомарный os.replace). Права идентичны /media: ownership проверяется по
  пути ОРИГИНАЛА; дерево thumbs/ напрямую через /media/{path} не отдаётся
  (маршрут /media/thumbs/{path} объявлен до catch-all, а catch-all режет
  `thumbs/`). Pillow вернулся в requirements (движок миниатюр);
  галерея PhotosModal грузит миниатюры, цепочка ошибок: миниатюра →
  оригинал → прокси.

Правила:

- имена Celery-задач заданы явно (`name="tasks.*"`) и НЕ зависят от пути
  модуля — маршрутизация очередей в `celery_app.py` стабильна;
- порядок include_router в пакетах роутеров МАТЕРИАЛЕН: в
  `routers/categories/` фиксированные пути (`/specs/{p}/names`,
  `/key-source`, `/refresh/...`) регистрируются ДО catch-all
  `/specs/{p}/{category_id:path}` — иначе они ловятся как category_id
  (тест test_fixed_spec_paths_not_swallowed_by_catch_all);
- тесты роутеров собирают маршруты через OpenAPI-схему
  (`tests/_route_helpers.py::served_routes`) — плоский обход
  `router.routes` ломается на Starlette >= 1.10;
- в `routers/media.py` порядок МАТЕРИАЛЕН: `/media/thumbs/{path}` объявлен
  ДО catch-all `/media/{path}`, а catch-all отклоняет `thumbs/` — иначе
  миниатюры раздавались бы без ownership-контроля оригинала
  (тест test_thumbs_tree_not_served_by_catch_all);
- SSE-тайминги (POLL/HEARTBEAT/MAX_STREAM_SECONDS) — константы модуля
  `core/sse.py`, а не дефолты в сигнатуре: эндпоинты их не дублируют,
  тесты подменяют monkeypatch'ем (иначе SSE-тесты спят на реальных интервалах);
- новые модули держим < 500 строк (справочник ТН ВЭД разбит на две части
  именно поэтому); `spec_validator.py` (618) и `import_router.py` (612)
  разбиты в Р12–Р13, `repository/products.py` (593) и `migrate_tasks.py`
  (529) — в Р14–Р15, `yandex_specs.py` (443) и `wb_specs.py` (313) — в
  Р16–Р17 (три sibling-сервиса спецификаций — ozon/yandex/wb — в
  одинаковом пакетном виде), `xlsx_generator/aliexpress.py` (604) и
  `xlsx_generator/columns.py` (597) — в Р18–Р19 (под-пакеты внутри
  пакета — прецедент `database/repository/products/`),
  `tasks/matching.py` (459), `routers/photos.py` (298) и
  `tasks/catalog_tasks.py` (297) — в Р20–Р22,
  `xlsx_generator/yandex.py` (362), `parsers/yandex.py` (342) и
  `parsers/factory.py` (334) — в Р23–Р25 (последний эшелон: парсеры
  и генераторы); все модули backend < 500 строк — исключение только
  `database/models.py` (409): единый файл моделей SQLAlchemy —
  единственная точка truth для Alembic autogenerate, разбиение
  нецелесообразно; линия разбиения монолитов закрыта (последний
  заметный не-пакетный сервис — `services/media_service.py`, 211,
  ниже порога очереди);
- в `database/repository/products/` класс собран из шести доменных
  миксинов (`_repository.py`), тела методов перенесены 1:1 без
  переопределений: и `self._to_dict` внутри методов, и статические
  `ProductRepository._variant_rows/_attr_rows/_to_dict` через КЛАСС
  (repository/variants.py, attributes.py, tests/test_money_helpers.py)
  работают как в монолите; MRO: `_SerializeMixin` первым;
- в `tasks/migrate_tasks/` Celery-задачи декорируются в подмодулях
  `_single`/`_batch`: имена явные (`name="tasks.*"`), регистрация
  срабатывает при импорте пакета (`celery_app.py: include=["tasks"]` →
  `tasks/__init__.py` → `migrate_tasks/__init__.py`), маршрутизация
  очередей от пути модуля не зависит; тесты подменяют зависимости
  (`repo`/`stats_repo`/`op_log`/`defaults_service`/`_pick_target_category`)
  в этих подмодулях и выполняют задачи eager-вызовом `.apply(throw=True)`;
- в `services/tnved_mapper/` порядок ключей справочника МАТЕРИАЛЕН
  (search_tnved отдаёт первые 10 совпадений в порядке справочника):
  части `_database_a`/`_database_b` — последовательные строки монолита,
  склейка `{**A, **B}` в `_database.py` воспроизводит порядок и значения
  байт-в-байт (позиция дублированного ключа — из A, значение — из B;
  тест test_key_order_and_cross_values);
- в `services/specs_monitor/` redis_client импортирован отдельно в
  `_lifecycle`/`_pause`/`_queries` — тесты подменяют клиент в этих модулях
  (helper `_set_redis` в tests/test_specs_monitor.py), патч на пакете
  после разбиения больше не работает;
- в `routers/products/` порядок include_router МАТЕРИАЛЕН: параметрические
  GET/PATCH/DELETE `/products/{product_id}` (`_single`) включаются ПОСЛЕ
  `_bulk` и `_lists`, где объявлены фиксированные GET-пути `/edit-history`,
  `/category-counts`, `/categories-suggest` — иначе они ловятся как
  product_id и отдают 422 (тест
  test_fixed_get_paths_not_swallowed_by_parametric);
- в `services/spec_validator/` канонические атрибуты (Бренд/Модель/Тип/
  Маркировка) проверяются ОДИН раз в конце `_validate_attributes` через
  filled_canons: пустой СИНОНИМ («Модель» при заполненном «Объединить
  на одной карточке») ошибкой не считается; severity=error дают только
  13 канонических колонок XLS-шаблона Ozon, прочие required-атрибуты —
  warning (v3, согласование с XLS-шаблоном);
- в `routers/import_router/` все 3 маршрута фиксированные — порядок
  include_router на матчинг не влияет (сохранён как в монолите:
  preview, import, file); точки патчинга `repo`/`op_log`/`stats_repo` —
  модули database.repository, те же объекты, что в подмодулях; логгеры
  подмодулей — иерархические дети `routers.import_router` (конфиг
  логирования по имени родителя продолжает действовать);
- в `services/yandex_specs/` и `services/wb_specs/` (как и в `ozon_specs/`)
  кооперативная пауза на разных границах: Яндекс — между чанками записи
  (блок дообрабатывается и коммитится, `DB_CHUNK` в `_refresh` — тесты
  подменяют его monkeypatch'ем), WB — перед каждым предметом (построчный
  upsert, отклик почти мгновенный); задержка `WB_REQUEST_DELAY` между
  предметами — константа `_refresh` (тесты подменяют её на 0, чтобы не
  спать на реальных интервалах); HTTP-запросы замокаются в тех подмодулях,
  где они используются (`_tree._post_ym`, `_parameters._post_ym`,
  `_subjects`/`_characteristics` — стаб-клиент), а не на пакете;
- в `services/xlsx_generator/columns/` (Р19) данные шаблонов разложены по
  площадкам (`_ozon`/`_yandex`), а общие тексты групп Ozon (G_*) и
  подсказки — в `_styles`: `OZON_BASE_COLUMNS` ссылается на те же
  объекты `G_NAME`/`G_PRICE`/…, что и монолит (реэкспорт через
  `__init__` пакета), порядок кортежей перенесён 1:1 —
  YANDEX_GROUP_MERGES (10 групп) покрывают все 48 колонок без дыр;
- в `tasks/matching/` (Р20) P-3 кэш живёт в `_cache`, и тесты наполняют
  оригинальные сторы напрямую (`_fill_cache` в test_matching_split.py)
  со свежей TTL-меткой — `_spec_cache_load` выходит по метрике, не
  открывая сессию БД; `_match.py` импортировал `_spec_cache_names`/
  `_spec_name_exists`/… ПО ССЫЛКЕ (`from … import`), поэтому
  `monkeypatch.setattr(cache_mod, "_spec_cache_names", …)` на него НЕ
  действует — работаем с оригинальными словарями и чистим их
  `_spec_cache_invalidate()`; точки патчинга
  `_pick_target_category`/`_ensure_canonical_attributes` в тестах
  миграций — подмодули tasks/migrate_tasks/_single и _batch (имена
  импортированы туда), при разбиении не сдвинулись;
- в `routers/photos/` (Р21) порядок include_router МАТЕРИАЛЕН:
  фиксированный GET `/photos/proxy` подключается ПЕРЕД параметрическими
  `/{product_id}/photos*` — как порядок объявления в монолите (тест
  test_proxy_route_registered_before_parametric); rate-limiter
  остаётся на эндпоинте `_proxy` (slowapi + Redis, тестовое окружение
  без Redis — в сплит-тесте не вызывается, SSRF-фильтр покрыт
  test_ssrf.py); `_build_public_media_url` — в `_support`: полный URL
  нужен и `_upload`, и `_download` (dev-фронт :5173 не подставляется
  в XLSX-экспорт);
- в `tasks/catalog_tasks/` (Р22) тело `refresh_specs_task` перенесено
  в `_refresh` 1:1, включая ЛОКАЛЬНЫЕ импорты загрузчиков спеков в теле
  (`from services.ozon_specs import refresh_ozon_specs` и sibling):
  точки патчинга тестов — модули services.* (строковые пути
  `monkeypatch.setattr("services.ozon_specs.refresh_ozon_specs", …)`),
  eager-вызов `.apply(throw=True)`; обработчик `worker_ready`
  (`_reconcile_specs_registry_on_worker_start`) подключается к сигналу
  при импорте `_reconcile` — `__init__` пакета импортирует его для
  side-effect, как раньше при импорте монолита;
- в `xlsx_generator/yandex/` (Р23) правило категорий (17 групп по
  ключевым словам имени) — в `_values`, а не в `_book`: сборщик
  получает категорию только через `_yandex_cell_value(key="category")`;
  мёртвый хвостовой комментарий монолита «===== Сборка книги Ozon =====»
  (ниже него кода не было) удалён — на AST не влияет; эталонный шаблон
  (has_official_template) по-прежнему приоритетнее резервного билдера —
  ветка в xlsx_generator/__init__.py не менялась;
- в `parsers/yandex/` (Р24) маркеры служебных строк шаблона
  (YANDEX_SKIP_MARKERS: подсказки строки 3 + пример Makita строки 4) и
  конвертеры единиц (см→мм, кг→г) — в `_support`, класс парсера —
  в `_parser`: сборка XLSX-файлов в тестах (test_yandex_parser_split)
  проверяет конец-в-конец выбор листа/шапки, пропуск примера,
  карту колонок и единицы;
- в `parsers/factory/` (Р25) `SmartMarketplaceParser` абстрактен
  (BaseFileParser.platform без реализации) — инстанцируются только
  подклассы из `_registry` (Megamarket/Holodilnik/Aliexpress — только
  platform), как и в монолите; реестр PARSERS (7 площадок) и фасад
  get_parser/parse_file/preview_file — в `_registry` и `_api`, импортёры
  через `from parsers import …` не менялись;
- маппинг «модуль → домен» описан в docstring каждого пакета.

Хвост средних находок ревью (Round 30):

- **Потолок строк импорта (С-2)** — `parsers/tables.py`:
  `MAX_TABLE_ROWS = 50_000` проверяется в `read_csv_table` и
  `ExcelBook.parse` по ИСХОДНОМУ объёму (в XLSX — до nrows-обрезки,
  чтобы «прогревочный» вызов поиска шапки с nrows=30 не пропускал
  гигантов); превышение — ValueError с внятным сообщением → 400;
- **Ленивая чистка экспортов (С-7)** — `tasks/export_tasks.py`:
  `_cleanup_old_exports()` удаляет из `/app/media/exports` файлы старше
  24 ч (TTL синхронизирован с Redis-ключом владельца задачи из
  `routers/export/_support.py`) и вызывается после сохранения каждого
  нового экспорта — celery-beat в стеке нет; ошибки чистки логируются,
  но не валят задачу;
- **Централизованный 401 (С-3)** — `api/client.js::doFetch` при 401 на
  любом не-auth эндпоинте диспатчит window-событие `auth:expired`
  (семейство `/api/auth/*` — исключение: там 401 штатный — «неверный
  пароль»/«не вошли»); `App.jsx` по событию выходит из залогиненного
  режима и открывает модалку входа. Истёкшая кука больше не оставляет
  пользователя в «залогиненном» UI с потоком ошибок до перезагрузки.

## 4. SSRF и DNS-rebinding (E-4)

`core/ssrf.py` — теперь полная защита от DNS-rebinding (TOCTOU):

- `safe_get()` резолвит имя **один раз**, валидирует **все** A/AAAA-записи
  и **пиннит** их на время запроса через обёртку `socket.getaddrinfo`;
- соединение физически не может уйти на адрес, отличный от проверенного
  (даже если DNS «переключится» между проверкой и запросом);
- пин пересчитывается на **каждом** переходе редиректа;
- SNI, проверка TLS-сертификата и заголовок Host сохранены без изменений.

Тесты: `backend/tests/test_ssrf.py` (включая сценарии имитации
DNS-rebinding без сети).

С R29 единая точка входа для всех внешних загрузок — `safe_get()`:
прокси фото и YML-фиды (парсер `parsers/yml_parser.py` ранее нёс свою
урезанную копию проверки URL без пиннинга и с неограниченной рекурсией
по редиректам — теперь делегирует `core/ssrf.py`).

## 5. Гигиена репозитория

### Что вычищено (неделя 4)

Из git удалены (файлы остаются в истории — см. следующий раздел):

- корневые curl-пейлоады: `login.json` (содержал `admin/admin123`!), `bulk.json`, `migrate.json`;
- сэмплы и мусор: `magnit_sample.xlsx` (715 КБ, дублирован в `backend/data/`), `template_wb.xlsx`, `upload_wb2.xlsx`, `4.xlsx`, `init_test.sql`, `settings.json`, корневые `package.json`/`package-lock.json`;
- runtime-данные: `backend/photos/mock_*/` (62 файла, 1.8 МБ мок-фото), `backend/migrator.db`;
- ad-hoc скрипт `backend/test_magnit.py`.

`.gitignore` дополнен так, чтобы всё это не вернулось. Pre-commit hook
`check-added-large-files` (>1 МБ) — страховка от повторного попадания
бинарников.

### Правила

- в git не попадают: `.env`, сэмплы данных, скриншоты, бинарники, БД;
- тестовые фикстуры живут в `backend/tests/` (маленькие, текстовые);
- если файлу >1 МБ — это не git, это объектное хранилище.

## 6. Чистка истории git (опционально, деструктивно)

Секретов в истории **нет** (проверено: `.env` никогда не коммитился),
но в истории остались тяжёлые бинарники (~4 МБ: дубли xlsx-сэмплов и
мок-фото) и `login.json` с дефолтным паролем dev-админа.

Если репозиторий приватный и команда маленькая — можно оставить как есть.
Если хочется вычистить (и уменьшить клон):

```bash
pip install git-filter-repo

# СНАЧАЛА: свежий клон отдельно (не рабочий!), все ветки локально
git clone --mirror <url> marketplace-migrator.git
cd marketplace-migrator.git

# убрать бинарники и junk из ВСЕЙ истории
git filter-repo --invert-paths \
  --path magnit_sample.xlsx \
  --path template_wb.xlsx \
  --path upload_wb2.xlsx \
  --path init_test.sql \
  --path login.json \
  --path bulk.json \
  --path migrate.json \
  --path settings.json \
  --path package-lock.json \
  --path backend/4.xlsx \
  --path backend/data/magnit_sample.xlsx \
  --path backend/migrator.db \
  --path backend/test_magnit.py \
  --path-glob 'backend/photos/mock_*'

# проверить размер и целостность
git count-objects -vH
git log --oneline | head

# публикация (ПЕРЕЗАПИСЫВАЕТ историю — согласовать с командой!)
git push --force --mirror
```

После force-push **все** клоны нужно пересоздать (`git pull` не сработает),
открытые PR переоткрыть. GitHub после переписания всё ещё хранит старые
объекты в кэше — недоступные коммиты удаляются support-запросом или сами
через ~90 дней; параноикам — сменить все секреты всё равно (см. §7).

## 7. Чек-лист секретов (после любой утечки/публики репо)

1. Сменить `SECRET_KEY`/`JWT_SECRET`, `POSTGRES_PASSWORD`, `ADMIN_PASSWORD` (и пароль dev-админа `admin123`, если использовался).
2. Перевыпустить API-ключи маркетплейсов, хранящиеся в БД (шифруются `SECRET_KEY` — смена ключа делает старые токены нечитаемыми, их нужно ввести заново).
3. `ENVIRONMENT=production` в проде — с ним приложение не стартует с dev-ключами.
4. Сетевой гейт на плейсхолдеры (Round 35): `core/config.py` проверяет маркер
   `CHANGE_ME` из `.env.example` в `SECRET_KEY`/`JWT_SECRET`/`DATABASE_URL`/
   `ADMIN_PASSWORD` — вне production предупреждение, в production отказ запуска.
   Отдельное предупреждение — при несовпадении пароля в `DATABASE_URL`
   с `POSTGRES_PASSWORD`.

## 8. Шпаргалка

| Действие | Команда |
|---|---|
| Тесты | `cd backend && make test` |
| Гейт CI локально | `cd backend && make lint` |
| Полный линт | `cd backend && make lint-full` |
| Хуки коммита | `pre-commit run --all-files` |
| Celery-воркер (dev) | `celery -A celery_app worker -Q default --loglevel=info` |
| Celery-воркер (спеки) | `celery -A celery_app worker -Q specs --loglevel=info -n specs_worker@%h` (env `SPECS_WORKER=1` — включает сверку реестра на старте) |
| Celery-воркер (xlsx) | `celery -A celery_app worker -Q xlsx_export --loglevel=info -n xlsx@%h` |

## 9. Реестр ревью-находок

Постмортем ревью 03.12 (полный отчёт — в переписке/документе «Код-ревью
и постмортем», ревизия 75b88ec) рекомендовал вести реестр, чтобы исчез
класс задач «а это уже сделано?» — именно он съел два дня при применении
патча review-30. Реестр ведём здесь: ID, суть, статус, чем закрыто.

Статусы: **закрыто** (коммит), **отвергнуто** (обоснование), **отложено** (бэклог).

| ID | Приоритет | Суть | Статус | Чем закрыто / комментарий |
|---|---|---|---|---|
| В-1 | высокий | Смена пароля не отзывает выданные сессии (JWT живёт 24 ч) | закрыто | round37: `users.token_version` + claim `ver` + инкремент в reset-password; тесты `test_token_version.py` |
| В-2 | высокий | Regex-локация статики перехватывает `/media/*.jpg` → 404 оригиналов | закрыто | round37: `^~` на `/api/` и `/media/` в обоих nginx-конфигах |
| В-3 | высокий | «Push-триггер CI сломан опечаткой `branches: ain]`» | отвергнуто | Ложная находка: в файле `branches: [main]` (проверено по байтам и raw-GitHub). Опечатка существовала только в отображении текста при ревью. Из рекомендации принят шаг «ровно один head» в job'е миграций |
| С-1 | средний | Недоступность Redis → 500 на все авторизованные запросы | закрыто | round37: fail-open + warning вокруг jti-проверки в `get_current_user` |
| С-2 | средний | 500 от необработанных исключений без CORS/X-Request-ID | закрыто | round37: `_cors_and_request_id_headers` в `core/error_handler.py` |
| С-3 | средний | `allkeys-lru` на Redis-брокере Celery — вытеснение очередей | закрыто | round37: `noeviction` в `docker-compose.prod.yml` |
| С-4 | средний | Незакрытый чек-лист перехода на HTTPS | закрыто | round37: `deploy/https/HTTPS-GO-LIVE-CHECKLIST.md` |
| С-5 | средний | certbot renew не перезагружает nginx | закрыто | round37: цикл graceful reload раз в 12 ч в сервисе nginx |
| С-6 | средний | Нет базовых security-заголовков | закрыто | round37: сниппет `security-headers.inc` (+CSP) в обоих конфигах |
| Н-1 | низкий | Относительные Location в редиректах отклоняются SSRF-модулем | отложено | `urljoin` перед валидацией в `core/ssrf.safe_get` |
| Н-2 | низкий | `http_exception_handler` терял заголовки (WWW-Authenticate) | закрыто | round37: `headers=exc.headers` |
| Н-3 | низкий | Проверка типа токена — чёрный список, а не белый | отложено | Белый список `type=access` при появлении новых типов токенов |
| Н-4 | низкий | Timing-оракул перечисления логинов в /login | отложено | Фиктивный bcrypt-hash для несуществующих пользователей |
| Н-5 | низкий | Минимальный пароль 6 символов без требований к составу | отложено | Поднять до 8–10 + словарная проверка (zxcvbn) |
| Н-6 | низкий | Синхронный Redis в async rate-limit-handler | отложено | `asyncio.to_thread`, как в ban_check |
| Н-7 | низкий | `/photos/proxy` без аутентификации | отложено | Осознанный компромисс; HMAC-подписанные URL при росте нагрузки |
| K-1 (review-30) | — | UNIQUE(user_id) в password_reset_tokens | закрыто | 25a4598 (снятие UNIQUE) + round37: регресс-тест двойного сброса |
| M1 (review 08.12) | средний | SEO-копия обещала «первые 10 SKU бесплатно» и паки 100/990, 500/2 490, 2 000/6 990 ₽ — биллинга и лимита нет | закрыто | 0056 (Дельта 11.2): копия 6 посадочных perenos-* и /pricing переписана без цен; «/pricing исчезла из pages.json» — находка частично ложная (slug непрерывно в pages.json, проверено по 0045→0055); «SPA PricingPage» не существует — форма на статике |
| L1 (review 08.12) | низкий | Авто-режим COOKIE_SECURE: prod-.env с http-адресами → Secure=false, предупреждение не говорит, что чинить | закрыто | 0056: предупреждения называют https в PUBLIC_URL/CORS_ORIGINS + COOKIE_SECURE=true, тесты усилены, deploy-минимум — §18 |
| L2 (review 08.12) | низкий | Переписанная история ломает базу diff-ревью | закрыто | анкер-тег review-2026-12-08 на проверенной голове 49cfc5a; конвенция тегов — §18 |
| M2 (review 08.12) | средний | PII в аналитике: /seo-waitlist.js клал email в props события pack_waitlist (product_events — таблица без consent/retention), эндпоинт публичный → инъекция чужих email | закрыто | 0057 (Дельта 11.3): выделенный консент-эндпоинт POST /api/public/waitlist + waitlist_signups(email unique, consent_at, utm, created_at); в funnel — только {utm_campaign, email_hash}; rate-limit 5/сутки/IP (каждая попытка); легаси-beacon скрабится до {utm_campaign} до оборота immutable-кэша артефакта (≤ 2027-01-08); nginx: точная локация no-cache для /seo-waitlist.js — §19 |
| M1 (review 21.12) | низкий-средний | Нет квоты личных шаблонов: rate 10/мин ограничивает скорость, но не накопление — аккаунт мог забить диск сотнями файлов по 15 МБ | закрыто | 0066 (R59, §26.1): MAX_USER_TEMPLATES=50 + MAX_USER_TEMPLATES_BYTES=200 МБ; проверка в personal-upload ДО записи (index + размеры), 400 TEMPLATE_QUOTA_EXCEEDED {count, bytes, limit}; удаление освобождает квоту; админ-полоса личным капом не ограничена |
| N1 (review 21.12) | низкий | acks_late + redelivery: export-таска могла исполниться повторно (файлы/события) | закрыто | 0066 (R59, §26.2): реестр export_jobs + CAS pending→running→done одним UPDATE … WHERE status; повторная доставка → no-op; тест redelivery (генератор, квота и событие не повторяются, файл не плодится) |
| N2 (review 21.12) | nit | Эндпоинты /export/ozon-template/* обслуживают все площадки | закрыто | 0069 (R60, §26.5): канон /api/templates/{official,personal}/*; прежние пути — legacy-алиасы (те же хендлеры) с заголовками Deprecation/Sunset (2027-03-22, +90 дн.) через middleware; фронтенд переключён на канон; гейт маршрутов и e2e alias-тест держат обе группы |
| N3 (review 21.12) | nit | Имя занято другим файлом → жёсткий 409 без replace/version | закрыто | 0069 (R60, §26.5): явный replace — PUT /api/templates/{personal,official}/{platform}/{category} с confirm_replace=true (валидация + bomb-guard + дедуп против ДРУГИХ записей, квота пересчитана с исключением замещаемой, старый файл удалён, index атомарно через tmp+os.replace); без флага — прежний 409; версионирование сознательно не вводим |
| L2 (review 21.12) | низкий | Анкер-тег не создан | закрыто | Анкер-тег `review-2026-12-21` на проверенной голове 2125f20 (создаёт владелец: `git tag review-2026-12-21 2125f20 && git push origin review-2026-12-21`) |
| N4 (review 22.12) | nit | backend/celerybeat-schedule (shelve-артефакт beat) попал в трекинг (случайно, коммитом 0067) и менялся при каждом локальном прогоне стека | закрыто | 0069 (R60): git rm --cached + .gitignore (включая .bak/.dat/.dir-варианты) + гейт tests/test_repo_hygiene.py (git ls-files/check-ignore; в docker-образе без .git — skip, в CI активен) |
| M1 (review 22.12) | средний | Зависшие running-джобы экспорта: воркер упал ПОСЛЕ claim → джоба навсегда running, повторная доставка — no-op, экспорт пользователя тихо терялся до ручного повтора | закрыто | 0068 (R60, §26.4): lease-механика — claim ставит lease_expires_at = now + EXPORT_LEASE_TTL_SEC (900 с) и attempt += 1; перехват протухшего lease одним CAS (WHERE status='running' AND lease_expires_at < now); finish_job только с текущим attempt — опоздавший воркер не закрывает джобу, событие воронки ровно одно; heartbeat не нужен при TTL > p99 (замер — §26.4) |
| 16.2 (ревью 4×, закрыто 22.12) | низкий | SEO-матрица конструктора: 5 страниц, ревью просит 9 (+ magnit-market, megamarket, aliexpress, holodilnik) | закрыто отклонением | 0070 (R60, §26.6): сознательное отклонение — конструктор поддерживает 4 площадки (CONSTRUCTOR_PLATFORMS; ozon/wb/yandex — спеки категорий, uzum — эталон), для остальных 4 посадочная обещала бы несуществующее (CTA ?target= молча подставил бы первую доступную); дрифт-гейт переписан под CONSTRUCTOR_PLATFORMS — матрица растёт вместе с поддержкой, страницы без поддержки запрещены |

Правило: новая находка ревью попадает в таблицу в тот же день, закрывший
коммит — в колонку «Чем закрыто». Отложенные пункты переносятся в
бэклог задачи, а не живут в голове.

## 10. Публичный превью-контур (Коммит 2)

Анонимная «песочница» до регистрации: загрузил файл маркетплейса → превью
миграции (категории, валидация, заполненность, правила цен) → регистрация
→ claim (перенос товаров в аккаунт). Ничего не пишется в БД до claim.

### Точки входа

| Метод/путь | Auth | Лимит | Назначение |
|---|---|---|---|
| GET /api/public/config | нет | 60/min/IP | флаги, лимиты, площадки, гейт |
| POST /api/public/preview | нет | 5/day + 1/10sec/IP | файл → 201 {token, payload} |
| GET /api/public/preview/{token} | нет | 60/min/IP | payload повторно |
| POST /api/public/preview/{token}/target | нет | 30/min/IP | пересчёт по новой цели |
| POST /api/public/preview/{token}/columns | нет | 30/min/IP | маппинг unknown-шаблона |
| POST /api/public/preview/{token}/claim | да | 10/min/user | перенос в аккаунт (идемпотентен) |
| GET /api/public/sample?platform= | нет | 30/min/IP | эталонный XLSX (кэш неделя) |
| POST /api/public/event | нет | 60/min/IP | beacon клиентских событий (pack_waitlist — легаси-скраб, §19) |
| POST /api/public/waitlist | нет | 5/day/IP (каждая попытка) | consent-подписка листа ожидания паков (Дельта 11.3) |
| GET /api/admin/funnel?days=14 | admin | — | сводка воронки |

Все публичные ответы: `Cache-Control: no-store`, без Set-Cookie. Суточный
и антибурст лимиты загрузок считаются вручную (Redis-счётчики
`pubprev:rl:*`) — код RATE_LIMITED в конверте + Retry-After.

### Устройство

- `services/public_preview.py` — весь пайплайн: валидация файла (расширение
  + magic-bytes + размер), лимит строк, детекция источника (скоринг по 7
  парсерам + маркеры шапки), сборка payload, Redis-сессии `pubprev:{token}`
  (TTL = PUBLIC_TTL_HOURS, бюджет PUBLIC_PAYLOAD_MAX_BYTES), claim через
  тот же персист, что файловый импорт (`_persist_imported_products`).
- `services/funnel.py` — события `product_events` (fire-and-forget,
  ошибки логируются, запрос не роняется) + агрегация для админки.
  ip_hash = sha256(ip + SECRET_KEY)[:16] — сами IP не храним (152-ФЗ).
- `routers/public/` — `_preview.py` / `_claim.py` / `_misc.py` (структура
  как у routers/products/).
- `core/redis_client.py` — ЕДИНЫЙ Redis-клиент: раньше отдельные пулы
  создавали rate_limit, cache_service, specs_monitor и demo_data; теперь
  публичный контур берёт общий клиент, не плодя пятый пул.
- Redis недоступен → 503 PUBLIC_STORE_UNAVAILABLE только на публичных
  роутах (fail-closed); авторизованный контур не трогаем — баны/лимиты
  там по-прежнему fail-open.

### Sample-файлы

`backend/static/samples/{ozon,wildberries,yandex,magnit}.xlsx` — эталонные
файлы, которые гарантированно детектятся правильной площадкой. Генерация:
`cd backend && python tools/make_samples.py` (после изменения демо-данных
перегенерировать и закоммитить — файлы статичны и кэшируются на неделю).

### Конфиг

Все настройки — `PUBLIC_*` в `core/config.py` и `.env.example`
(PUBLIC_DEMO_ENABLED, PUBLIC_MAX_FILE_SIZE_MB, PUBLIC_MAX_ROWS,
PUBLIC_TTL_HOURS, PUBLIC_PAYLOAD_MAX_BYTES, PUBLIC_UPLOAD_PER_DAY,
PUBLIC_FREE_SKU, PUBLIC_PACKS_TEASER).

Тесты: `tests/e2e/test_public_preview_flow.py` — обязательный набор
сценариев ТЗ (лимиты, форматы, magic-bytes, 410, идемпотентный claim,
CSV cp1251, unknown-шаблон, баны, Redis down, beacon, PRICE_RULES,
запрещённые фото-хостинги).

## 11. Публичное демо: фронтенд S0–S3 и claim (Коммиты 4–5)

Гостевой маршрут `/demo` (в проде `/app/demo`, в dev `/`): аноним загружает
свой файл и видит ценность переноса до регистрации.

### Компоненты

- `src/api/public.js` — обёртки `/api/public/*`: `credentials: 'omit'`,
  БЕЗ CSRF-заголовка (анон не таскает куку сессии), конверт ошибок →
  `PublicApiError {code, status, retryAfter}` (429 несёт Retry-After).
  `claimPreview` — единственный метод С кукой и CSRF (auth-эндпоинт).
- `src/hooks/usePublicPreview.js` — машина состояний:
  `upload (S0) → parsing (S1) → mapping (S2m, unknown-шаблон) | value (S2)
  → gate (S3)`. Токен — в `sessionStorage['mm_pub_token']` (НЕ в URL);
  resume при монтировании `/demo` (410 → тихий сброс в S0). Beacon
  `preview_view` шлётся ровно один раз на просмотр (ref-guard),
  `gate_click` — при открытии гейта.
- `src/components/public/` — PublicDemoPage (оркестратор), UploadZone
  (drag-drop + предпроверки ≤5 МБ/расширение + sample-селектор),
  ColumnMapper (unknown-шаблон), ValueScreen (сводка/issue-чипы/цель/
  было→стало/правила), IssuesChips (визуальный язык gap-chip),
  BeforeAfterTable, GateModal.
- Claim-мост (Коммит 5): AuthModal показывает баннер при живом токене демо;
  эффект в `App.jsx` после входа вызывает `POST …/claim` (идемпотентность —
  Lua CAS на бэкенде, Коммит 2): успех → тост «Перенесено N (M)» →
  `/products`; 410 → «Сессия истекла» → `/demo`; 409/503 → один ретрай,
  затем тост-ошибка. Ссылка `?claim=<token>` сохраняет токен в
  sessionStorage и чистит query. Beacon `register_from_public` — после
  успешного claim.

### События воронки (дубль для фронтенда)

preview_view, gate_click, register_from_public — клиентские beacon
(whitelist на бэкенде); серверные public_* — см. §10. Админка: секция
«Воронка публичного демо» (Коммит 7, I4) в /admin — таблица дни × события
и конверсии upload→preview→gate→claim из `GET /api/admin/funnel?days=14`.

## 12. SEO-контент-матрица (Коммит 6)

- `frontend/tools/seo/pages.json` — 22 записи: главная, legal
  (/privacy, /terms, /help — статика корня), 12 страниц направлений
  (/perenos-<src>-<dst> ×6, /shablon-<dst>-iz-<src> ×6), 4 страницы
  ошибок загрузки, /pricing, 404. Индексируемых — 21 (404 — noindex).
- Таблицы обязательных атрибутов — из снапшотов
  `frontend/content/seo/attrs/<platform>.json` (коммитятся; генерация —
  `cd backend && python tools/dump_seo_attrs.py`, bootstrap-режим берёт
  базовые колонки из xlsx_generator, на стенде со спеками — из БД).
  Билд падает, если у attr_table-блока нет снапшота.
- FAQ — блок `faq` (details/summary, без JS) + FAQPage JSON-LD; гейт
  билда требует 3–5 вопросов.
- Редиректы легаси-хэшей: `redirect-map.json` теперь per-page базы
  (privacy/terms/help → `/`, email-страницы → `/app/`); артефакт
  `public/legacy-redirect.js` перегенерируется build.mjs (дрифт-гейт —
  vitest + CI).
- nginx: `location / { try_files $uri $uri/ $uri.html =404; }` — чистые
  URL статических страниц. SPA-роуты /privacy /terms /help остаются как
  dev-фолбэк (vite fallback) и noindex-копия под /app/….

## 13. volumes_fix: права на volume'ах и bind-mount после R29 (R42–R43)

Причина: контейнеры non-root (R29), а volume'ы `media`/`ozon_templates`,
созданные ДО перехода, хранят root-owned файлы — запись эталона падала
`PermissionError` (500). Фикс в двух слоях:

1. **Автозащита при старте** — one-shot сервис `volumes_fix` в
   docker-compose.yml и docker-compose.prod.yml: стартует от root
   (`user: "0:0"`), делает `find … ! -user app -exec chown app:app {} +`
   (после первого запуска — чистый scan без chown), завершается;
   backend ждёт `service_completed_successfully`.
2. **Понятная ошибка вместо трейсбека** — `_storage.py` оборачивает
   запись/удаление эталона: OSError → 503 TEMPLATE_STORAGE_UNAVAILABLE с
   инструкцией (регресс-тесты в test_template_filler_split.py).

### R43: тот же класс бага на bind-mount ./backend (падение migrate)

05.12 прод не поднялся: one-shot сервис migrate падал на
`PermissionError: [Errno 13] Permission denied: '/app/photos'` —
`core/config.py` делал `mkdir` каталогов данных на уровне МОДУЛЯ, т.е.
при любом импорте, включая alembic/env.py. На Linux-сервере bind-mount
`./backend:/app` принадлежит root (checkout делался root'ом), контейнер
после R29 работает от `app` → mkdir запрещён. Локально на Docker Desktop
(Windows/macOS) права bind-mount не энфорсятся — «в проде падает,
локально нет». Три слоя фикса:

1. **Импорт конфига без побочных эффектов** — mkdir убран из модуля
   `core/config.py` в `ensure_data_dirs()`; её вызывает main.py при
   старте приложения (fail-fast: OSError → RuntimeError с инструкцией).
   Alembic каталоги не нужны вовсе. Регресс-тесты — tests/test_config_dirs.py
   (импорт в subprocess с недоступным BASE_DIR не падает и не создаёт каталогов).
2. **volumes_fix готовит и bind-mount** — сервис дополнительно монтирует
   `./backend:/app` и создаёт `/app/photos`, `/app/data` владельцем app
   (named volume'ы media/ozon_templates монтируются поверх, как у backend).
3. **Образы самодостаточны** — Dockerfile и Dockerfile.prod предсоздают
   media/templates/ozon/photos/data с владельцем app (для `docker run`
   без компоуза и для первичной инициализации named volume'ов).

Разовое лечение живого стенда без пересборки:
`docker compose run --rm -u 0 backend chown -R app:app /app/templates/ozon /app/media`
(или просто `docker compose up -d` — volumes_fix сделает сам).

### R43: setex → set(ex=...) по всему коду

redis-py deprecate'ит `setex`; DeprecationWarning'и замусоривали вывод
pytest. Заменены все собственные вызовы (rate_limit, cache_service,
specs_monitor, public_preview, demo_data, export/_support); тестовые
фейки повторяют сигнатуру настоящего клиента, фейк публичного контура
наменно НЕ имеет метода setex — обращение к deprecated-API роняет тест.

## 14. R44: устаревший https.conf (прод-инцидент 05.12) + security-находки ревью

### Инцидент: «на проде не работают кнопки и вход»

После деплоя R43 (полная пересборка, впервые с R38 пересобрался и фронт)
на https://migplace.ru/ открылся статический SEO-лендинг (это НОРМА по
схеме R38: корень — индексируемый маркетинг, SPA — под /app/), но ВСЕ
кнопки молча перезагружали ту же страницу, войти было невозможно.

Причина: `deploy/nginx/conf.d/https.conf` на сервере — ФАЙЛ ГЕНЕРАЦИИ
`setup-https.sh` (sed шаблона на момент HTTPS go-live, ДО R38). git pull
его не обновляет — шаблон https.conf.disabled обновился в R38, а
сгенерированная копия на сервере осталась со старой схемой
«SPA на / с catch-all /index.html», без `location /app/`. Новый фронт-образ
кладёт dist-seo в корень раздачи: catch-all старого конфига отдавал
статическую страницу и на `/`, и на ЛЮБОЙ /app/… путь. Локально (vite
dev :5173, без nginx) — воспроизведения нет.

Фикс-инструмент: `bash deploy/https/refresh-https-conf.sh` — идемпотентно
перегенерирует https.conf из текущего шаблона (домен — из существующего
конфига или аргументом), валидирует nginx -t (откат при ошибке) и делает
graceful reload. Запускать после каждого деплоя, если менялись nginx-шаблоны.

Заодно выровнен дрейф шаблонов: `location /` в https.conf.disabled получил
`$uri.html` (чистые URL /pricing, /help — без этого они 404 на HTTPS,
который и обслуживает домен) + gzip application/xml (sitemap).

### F1: formula-injection в выгрузках XLSX (medium)

Название/бренд/артикул из чужих файлов записывались в выгрузку как есть:
строка `=HYPERLINK(...)` становится в openpyxl ЖИВОЙ формулой
(data_type='f', `<f>` в XML) — продавец открывает выгрузку, формула
исполняется. Фикс: `services/xlsx_safe.safe_cell` — после присваивания
принудительный `data_type='s'` (значение не искажается). Применён во всех
writer'ах: simple/ozon/megamarket-билдеры, словари-справочники,
template_filler. Тесты — tests/test_xlsx_formula_injection.py
(пейлоады = + - @ по OWASP, проверка XML на <f> + data_type).

### F2: zip-бомбы XLSX и лимит-после-материализации (medium, DoS)

XLSX — zip: 5 МБ архива (лимит публичного демо) при DEFLATE ~1000:1
разворачивается в гигабайты XML. Замер на инцидент-фикстуре R44:
архив 4.46 МБ → sheet1.xml 622 МБ → пик RSS 1.65 ГБ при mem_limit
бэкенда 1536m — один анонимный запрос OOM-kill'ит прод (лимит строк
проверялся ПОСЛЕ полной материализации листа в список). Три слоя фикса
в parsers/tables.py (+ ozon/yandex парсеры):

1. **Пре-чек бомбы** — `MAX_XLSX_UNCOMPRESSED_MB = 512`: сумма file_size
   из zip-централа (без распаковки), ValueError до openpyxl;
2. **read_only=True** — лист парсится потоком (замер: пик RSS +16 МБ
   вместо +1.5 ГБ на той же бомбе);
3. **Ранний стоп** — лимит строк проверяется на max_rows+1 строке
   стрима, хвост не читается (семантика хвостовых пустых строк pandas
   сохранена: pending_empty-буфер). ozon/yandex получили тот же лимит
   MAX_TABLE_ROWS в цикле данных (раньше не был ограничен вовсе).

Тесты — tests/test_xlsx_zip_bomb.py (бомба ~600 МБ нулей стримом,
семантика пустых строк, повторные parse, CSV-ранний-стоп).

### F3: COOKIE_SECURE в production (medium, deploy)

Дефолт `COOKIE_SECURE=False`, прод-валидатор проверял SECRET_KEY, но не
куки. Теперь `ENVIRONMENT=production` без `COOKIE_SECURE=true` — отказ
старта с внятной ошибкой (сайт за HTTPS, кука без Secure уезжает на
http-запросах до 301). Тесты — test_config_guard.py.

> **Уточнение R54 (07.12):** безусловный отказ старта ронял и локальные
> стенды с прод-.env (Secure-куки по http://localhost невозможны) —
> инцидент «Failed to fetch». Теперь флаг tri-state: не задан —
> резолвится автоматически по контексту деплоя; отказ старта только
> для явного `false` при https-домене. Подробности — §16.

### F5: пароль в argv set_password.py (low)

`python scripts/set_password.py admin пароль` светил пароль в `ps axuw`
и history. Теперь пароль — только getpass (tty, с подтверждением) или
`--stdin` (пайп для скриптов); сигнатура set_password(login, pwd) для
e2e-тестов не менялась.

### F6: nginx-нитки (nit, частично принято)

- gzip_types + application/xml text/xml text/plain — sitemap.xml/robots.txt
  жмутся (default.conf + https-шаблон);
- HSTS preload — осознанно НЕ включаем: заявка на hstspreload.org с
  многолетним выводом домена; включается осознанным решением позже;
- style-src 'unsafe-inline' — принято (инлайн-стили React/статических
  страниц), без изменений.

### F4: fail-open банов при недоступном Redis — принято без изменений кода

Осознанный tradeoff (review-30): бан-проверка не роняет сайт при
отказе Redis. Риск-компенсенсация — операционная: алерт на память/ошибки
Redis (noeviction при 150 МБ пишет отказ — виден в логах), запас памяти
хоста. В коде R44 не трогалось.

## 15. Реестр принятых отклонений Uzum (Коммиты 10 / 10.1)

Формат записи: допущение → почему принято → как закреплено в коде/тестах.
Статус всех записей — «принято» (пересматривается при смене шаблона Uzum
или появлении Seller Open API, Коммит 14). Коммит 14 реализован (22.12,
§27): спека снята, write-канал цен/остатков доступен в бете; отклонения
§15 остаются в силе до live-валидации пользователями (первые тикеты/
телеметрия → Коммит 14.1).

### №1. Эталон шаблона снят не из кабинета seller.uzum.uz

Допущение: регистрация на портале продавца Uzum недоступна (кабинет не
принимает новых селлеров из РФ), поэтому официальный шаблон
`backend/static/templates/uzum_official.xlsm` снят со стороннего
генератора acm.co.uz, который собирает карточки строго в официальном
формате Uzum (.xlsm с VBA-макросами подгрузки фильтров).
Почему принято: структура файла совпадает с официальной инструкцией
шаблона (лист «Лист1», шапка в строке 2, селектор категории в C1,
RU/UZ-пары колонок, словари категорий на «Лист2»); прямой доступ к
кабинету отсутствует.
Закреплено: тест `test_etalon_file_committed` (эталон в репо, размер);
integrity-гейт №2 ниже; при появлении эталона из кабинета — замена файла
без изменения кода (структура та же).

### №2. Выгрузка — .xlsm с VBA-макросами (не .xlsx)

Допущение: кабинет Uzum ожидает шаблон с макросами подгрузки фильтров;
мы открываем эталон с `keep_vba=True` и отдаём .xlsm.
Почему принято: без vbaProject.bin кабинет не подгрузит фильтры
категории — теряется главный смысл официального шаблона.
Закреплено (Коммит 10.1):
- integrity-гейт `services/xlsx_generator/uzum.py:uzum_macros_intact` —
  sha256 `xl/vbaProject.bin` выгрузки == эталону; генератор ПАДАЕТ
  (ValueError), если макросы изменились. openpyxl хранит vbaProject.bin
  как непрозрачный блоб: не модифицирует и не исполняет;
- CI-тест `test_uzum_deviation_gates.py`: зелёный на эталоне, красный на
  подменённом vbaProject.bin;
- MIME отдачи — `application/vnd.ms-excel.sheet.macroEnabled.12`
  (`routers/export/_support.py:XLSM_MIME` + `export_mime()`), а не
  spreadsheetml.sheet;
- fallback при недоступном эталоне — честный .xlsx (расширение и MIME
  следуют фактическому формату), ZIP-файл категорий сохранён.

### №3. Русский текст в узбекских колонках (UZ-поля)

Допущение: шаблон требует RU+UZ пары полей (название/описание/краткое/
состав), но перенос из RU-каталогов идёт без узбекского перевода —
генератор подставляет русский текст (placeholder).
Почему принято: блокировка выгрузки из-за отсутствия перевода ломает
основной сценарий продукта (миграция RU → UZ); кабинет принимает файл.
Закреплено (Коммит 10.1):
- валидатор — warning «переведите» (не блок), код `UZ_TEXT_MISSING`;
- счётчик `uz_placeholder_count` в отчёте предпросмотра/выгрузки
  (`validate_products(..., "uzum")` → ключ в сводке) + плашка в
  ExportModal с fix_hint;
- список UZ-колонок с фолбэком — `uz_placeholder_columns()` (единый
  источник для валидатора и генератора).

### №4. НДС и фильтры категории заполняются вручную после загрузки

Допущение: ставка НДС и обязательные фильтры-характеристики категории
не входят в файл шаблона — селлер выбирает их в кабинете после загрузки.
Почему принято: так устроен официальный шаблон; выдумывать значения НДС
за селлера нельзя.
Закреплено (Коммит 10.1): warning-проверки с fix_hint — `UZUM_FILTERS_MANUAL`
(Коммит 10) и `UZUM_VAT_MANUAL` (10.1) в public_preview._ISSUE_CODES;
пост-загрузочный чеклист в ExportModal (плашка макросов + 2 шага).

### Схема бесплатной квоты (реестр, Коммит 10.1)

- `export_quota_usage` — агрегат **(user_id, month, platform) → sku_count**
  (быстрое чтение «сколько израсходовано»; UNIQUE по тройке);
- `export_quota_items` — дедуп-журнал **UNIQUE (user_id, month, platform,
  product_id)** (повторная выгрузка той же пары в том же месяце бесплатна;
  UNIQUE гасит гонки параллельных выгрузок).
Миграция `a0b1c2d3e4f5` добавила platform в usage. Новая площадка с
квотой (Коммит 11 — kaspi) = одна строка в `platform_limit()`, без
новых миграций. Списание — только после успешной генерации файла.

## 16. R54: локальный стенд с прод-.env — «Failed to fetch» на входе (инцидент 07.12)

### Инцидент: «не могу войти, постоянно Failed to fetch»

Локальный `docker compose` подняли с `.env` от прода (`ENVIRONMENT=
production`, `COOKIE_SECURE` не задан). Вход невозможен: модалка логина
отвечает «Failed to fetch» (браузер не достучался до API вообще).

Три независимые причины, сработавшие одновременно:

1. **Гейт R44/F3 ронял backend на старте.** `ensure_production_security()`
   требовал `COOKIE_SECURE=true` в любом production — включая локальный
   стенд, где кука с Secure по `http://localhost` невозможна в принципе
   (браузер её отвергает). Backend падал с RuntimeError → «Failed to
   fetch» ещё до любых запросов.
2. **Даже с живым backend — CORS.** Прод-режим строил CORS строго из
   `CORS_ORIGINS`; локальный фронт на `localhost:5173` блокировался —
   fetch падал с CORS-ошибкой, на фронте то же «Failed to fetch».
3. **IP-баны за перебор пароля.** Пользователь, у которого «не
   логинится», перебирает пароль чаще 5 раз в минуту; каждый 429 на
   `/api/auth/*` писался как нарушение: 3 нарушения/час → бан IP на 15
   минут, 10/день → на сутки. Живой и правильный пароль не помогал.
   Бонусом: сброс пароля НЕ снимал пер-аккаунтный локдаун (R51-5,
   20 неудач/15 мин) — обещание из текста 429 «…или восстановите
   пароль» не выполнялось ещё 15 минут.

### Фиксы (R54)

**COOKIE_SECURE — tri-state с авто-режимом** (`core/config.py`).
`None` (флаг не задан в .env) резолвится на старте HTTP-приложения по
контексту деплоя (`is_local_deployment()`): есть https-адрес среди
`PUBLIC_URL`/`CORS_ORIGINS`/`APP_DOMAIN` → Secure включён автоматически;
все адреса локальные (localhost/loopback/приватная сеть) → Secure
выключен с предупреждением; публичный домен по http → Secure выключен
с предупреждением «включите HTTPS». Аварийный отказ старта остался
ровно для одного случая — явный `COOKIE_SECURE=false` при https-домене
(R44/F3, осознанная небезопасная конфигурация). Вне production None
резолвится в False ещё в конструкторе — роутеры всегда видят bool.
Пустая строка `COOKIE_SECURE=` в .env = флаг не задан (валидатор).

**docker-compose.prod.yml**: `COOKIE_SECURE: ${COOKIE_SECURE:-true}`
убран — значение приходит только из .env (env_file), дефолт «true»
ломал вход на http-стендах без HTTPS (браузер отвергает Secure-куки
по http) и блокировал авто-режим.

**CORS для локального прода** (`main.py`): `_PROD_LOCAL_STAND` —
production на локальном стенде получает dev-origins (localhost:5173/
3000), иначе фронт на localhost получал CORS-блокировку. Публичный
домен в конфиге → строгий CORS как раньше.

**429 на /api/auth/* не эскалирует в бан IP** (`core/rate_limit.py`):
защита от брутфорса конкретного логина — пер-аккаунтный локдаун
(R51-5, по ИМЕНИ аккаунта), IP-бан на auth только наказывал
легитимных. Остальные пути (миграции, импорт, публичный контур)
эскалируют как раньше.

**Сброс/смена пароля снимает локдаун логина**: `reset-password`
(токен из письма) и ops-скрипт `set_password.py` чистят счётчик
неудач; ошибки Redis не роняют операцию — локдаун истечёт по TTL.

**Причина отказа входа — в серверный лог** (`routers/auth.py`):
клиент по-прежнему получает общее «Неверный логин или пароль» (без
oracle на существование аккаунта), но в логе видно: «нет такого
пользователя» или «пароль не подошёл» — при разборе «не могу войти»
этого достаточно, чтобы отделить опечатку от блокировки.

### Тесты

`tests/test_r54_local_stand_login.py` (юнит: авто-режим по всем веткам,
матрица is_local_deployment, 429 без бана, сброс/смена пароля снимают
локдаун, причина отказа в логе) + `tests/e2e/test_incident_r54.py`
(сквозной сценарий: локдаун → сброс по токену → вход сразу 200;
set_password-скрипт) + обновлённые `test_config_guard.py` и
`test_cors_origins.py`. Смоук-сценарии старта: прод-.env на локальном
стенде — стартует с предупреждением; https-домен — Secure включён
авто; явный false при https — отказ (R44/F3 сохранён).

## 17. R55: два инцидента 07.12 — «0 товаров» из шаблона Яндекса и сырой 401 в модалке спеков

### Инцидент 1: официальный шаблон Яндекса → «Строк в файле: 0»

Пользователь скачал свежий официальный XLSX-шаблон Яндекс Маркета
(4 листа: Инструкция / Enums / Список товаров / Настройки; строка 1 —
группы полей, строка 2 — шапка, строка 3 — расшифровка полей, строка 4 —
заполненный пример «Дрель Makita 6413», SKU 123456) и загрузил его в
окно импорта. Предпросмотр показал «Строк в файле: 0» — при живом
валидном товаре в файле.

Причина: парсер `parsers/yandex` отбрасывал строку-пример ДВАЖДЫ —
маркерами `YANDEX_SKIP_MARKERS` («дрель makita…», «example-shop.ru»)
и явным гвардом `sku == "123456" and "makita" in name`. Файл, в котором
кроме примера ничего нет, становился «пустым». Обходной путь — импорт
товара из Мегамаркета → миграция → выгрузка Яндекса → обратный импорт —
работал, потому что наша выгрузка пример не содержит.

Фикс (как ведёт себя сам Яндекс: «мы создадим такой товар в вашем
каталоге», лист «Инструкция»):

- строка-пример — обычный валидный товар: если она ЕДИНСТВЕННАЯ в
  файле, она импортируется + предупреждение
  `example_row_imported` («замените её на свои товары»);
- если рядом есть реальные товары — пример пропускается с
  предупреждением `example_row_skipped` (забытая в шаблоне дрель не
  попадает в каталог и выгрузки), но НЕ молча;
- детект примера сужен до пары SKU+название
  (`_is_yandex_example_row`): строка, в которой пользователь поменял
  SKU ИЛИ название, — уже его товар. Детект по ссылкам example-shop.ru
  убран: ссылки остаются в отредактированных строках, и по ним пример
  не отличить от товара пользователя (проверено сценарием);
- маркеры примера удалены из `YANDEX_SKIP_MARKERS` (остались только
  маркеры строки-подсказок).

### Инцидент 2: неверный Client ID Ozon → сырой текст httpx в модалке

Пользователь ввёл неверный Client ID; Ozon ответил 403/401 на
`/v1/description-category/tree`, а модалка загрузки спеков показала
сырой `Client error '401 Unauthorized' for url … For more information
check: developer.mozilla.org…`. Причина (неверный ключ) из сообщения
не видна.

Фикс: `tasks/catalog_tasks/_errors.py::humanize_specs_error` — единый
перевод исключений API в внятные сообщения для всех трёх загрузчиков
(ozon/yandex/wildberries), вызывается в except-ветке refresh_specs_task
для `message`, `error_details` и реестра мониторинга:

- 401/403 → «{Площадь} отклонил ключ доступа (код): неверный ключ или
  у него нет прав» + где проверить (кабинет площадки, экран API-ключей);
- 429 → «ограничил частоту, подождите»; 5xx → «API временно недоступен»;
  404 → «метод API изменился»; сеть/таймаут → «не удалось соединиться»;
- ValueError проходит как есть (валидация ключей уже человеческим
  текстом); неизвестное исключение → тип без стека;
- сырой текст сохраняется в `error_details[0]['raw']` для поддержки,
  в логах воркера — полный traceback.

Фронтенд не менялся: SSE уже прокидывает `message` в `progress.error`.

### Тесты

`test_yandex_parser_split.py` (+детектор примера, официальная структура
шаблона, импорт единственного примера, пропуск примера при реальных
товарах, отредактированный пример = товар пользователя),
`test_specs_refresh_errors.py` (все ветки humanize по площадкам),
`test_catalog_tasks_split.py` (+401/503 через eager-вызов задачи:
внятный message, raw в error_details, реестр мониторинга), e2e
`test_import_export_flow.py` (+предпросмотр официального шаблона).
Весь бекенд: 817 passed.

## 18. Дельта 11.2 (ревью 08.12): честная копия паков, pricing-поверхность, анкеры ревью

### Проверка находок (что подтвердилось)

**M1 — подтверждена частично.** Копия на шести посадочных perenos-*
(lead + FAQ) и на /pricing обещала «первые 10 SKU — бесплатно» и паки
«100 SKU за 990 ₽, 500 за 2 490 ₽, 2 000 за 6 990 ₽» — при том, что
биллинга нет и лимита 10 SKU нет. НЕ подтвердились два сопутствующих
утверждения ревью: «статическая /pricing исчезла из pages.json» — slug
pricing непрерывно присутствует в pages.json во всех коммитах
0045→0055, sitemap его содержит, drift-тест рендерит pricing.html;
«CTA на waitlist-форму SPA (/app/pricing#waitlist)» — маршрута
/app/pricing в SPA нет и не было: waitlist-форма живёт на СТАТИЧЕСКОЙ
/pricing (блок pack_form + артефакт /seo-waitlist.js, событие
pack_waitlist в whiteliste воронки). CTA ведёт на /pricing.

**L1 — подтверждена.** Авто-режим COOKIE_SECURE (R54) выводит флаг из
схемы PUBLIC_URL/CORS_ORIGINS: «кривой» prod-.env с http-адресами даёт
Secure=false. Поведение осознанное (ломать вход на http-стенде
нельзя — см. §16), но предупреждение обязано называть точные
переменные, а деплой-документация — требование «https в PUBLIC_URL или
явный COOKIE_SECURE=true».

**L2 — подтверждена.** История main переписывалась (вычищение
бинарников, §6), хэши коммитов плывут — diff-ревью не имеют стабильной
базы.

### Фиксы (патч 0056)

**pages.json — честная копия без цен паков** (M1):

- 6 посадочных perenos-*: lead без «Первые 10 SKU — бесплатно»; FAQ
  «Сколько товаров можно перенести бесплатно?» отвечает «сейчас все
  переносы бесплатны и без карты — лимита по числу товаров нет; паки
  для больших каталогов появятся позже — оставьте почту на странице
  „Тарифы“»; вопрос «Как попробовать до оплаты?» переименован в «Как
  попробовать?» (оплаты нет — не намекаем на неё);
- /pricing: секция «Планируемые паки» → «Что будет платным» без объёмов
  и цен; секция «Сколько это стоит рядом с альтернативами» (построена
  целиком на плановых ценах 9,9/3,5 ₽ за карточку) удалена; FAQ без
  «10 SKU в месяц» и «2 000 SKU». Плановые цифры остаются только в
  бэклоге/архиве ТЗ 9.

**layout.mjs**: блок pack_form получил id="waitlist" — глубокие ссылки
/pricing#waitlist скролляют к форме (CTA с посадочных и из SPA).

**konstruktor-seo.drift.test.mjs**: постоянный гейт честности —
pages.json не содержит «990 | 2 490 | 6 990 | 10 SKU», pricing.html
содержит секцию «Что будет платным» и анкер waitlist. Цены вернутся в
живую копию только осознанно — вместе с биллингом и правкой гейта.

**core/config.py (L1)**: оба предупреждения о публичном http-домене
(авто-режим и явный false) называют точные переменные: «прод-деплой
требует https в PUBLIC_URL/CORS_ORIGINS и COOKIE_SECURE=true», путь к
setup-https.sh и чек-листу.

**Анкер-тег ревью (L2)**: каждая проверенная голова помечается тегом
review-YYYY-MM-DD. Ревью 08.12.2026 → аннотированный тег
review-2026-12-08 на 49cfc5a (голова, которую смотрело ревью;
следующий патч ложится сверху). Следующее ревью диффуется от
последнего тега:

```bash
git diff $(git tag -l 'review-*' | sort | tail -1)..HEAD   # база ревью
git tag -a review-$(date +%F) -m 'ревью <кратко>' && git push origin review-<дата>
```

### Deploy-минимум (прод) — по находке L1

- [ ] `PUBLIC_URL` — `https://<домен>` (или явный `COOKIE_SECURE=true`);
- [ ] `CORS_ORIGINS` — https-оригиналы прод-домена (http://localhost…
      допустимы только для локальной разработки фронта);
- [ ] `SECRET_KEY` задан (не DEV-значение — гейт R50);
- [ ] после HTTPS — прогон `deploy/https/HTTPS-GO-LIVE-CHECKLIST.md`.

### Тесты и приёмка

- grep по pages.json не находит «990|2 490|6 990|10 SKU»;
- SEO-билд (`node tools/seo/build.mjs`) + drift-тесты vitest:
  pricing.html содержит data-pack-waitlist, внешний /seo-waitlist.js,
  артефакт = генерация, копия без цен паков;
- pytest: усилены `test_auto_disables_secure_for_public_http_domain` и
  `test_explicit_false_public_http_domain_warns_and_passes` —
  предупреждение обязано называть PUBLIC_URL и COOKIE_SECURE=true;
- curl /pricing → 200 + H1 «Тарифы» (статика dist-seo, nginx $uri.html).

## 19. Дельта 11.3 (ревью 08.12): waitlist без PII в аналитике

### Находка M2

Артефакт `/seo-waitlist.js` (Коммит 16.1) отправлял submit формы
/pricing beacon-ом в `POST /api/public/event` с props
`{email, utm_campaign}` — email попадал в `product_events.props`:
аналитическая таблица без consent-поля и retention-политики, при этом
эндпоинт публичный — спамер мог вписывать в журнал чужие адреса
(«инъекция» PII от имени жертв). Формально: обработка ПДн без
волеизъявления (152-ФЗ) в таблице, которую никто не чистит.

### Решение: выделенная консент-подписка

**Таблица `waitlist_signups`** (миграция `e6f7a8b9c0d1`):
`email` (нормализованный strip+lower, UNIQUE — уникальность и есть
идемпотентность), `consent_at` (момент согласия — доказательство
волеизъявления), `utm` (только метка кампании), `created_at`.

**Эндпоинт `POST /api/public/waitlist`** (`routers/public/_waitlist.py`,
в `services/waitlist.py`): порядок проверок — rate-limit (5/сутки/IP,
`PUBLIC_WAITLIST_PER_DAY`, счётчик КАЖДОЙ попытки, как у загрузок
превью: аноним не должен бесплатно перебирать чужие адреса) → валидация
email (400 `INVALID_EMAIL`) → consent (400 `CONSENT_REQUIRED`, ключ
без default — отсутствие флага это «нет согласия», не 422) → запись.
Дубль → 200 идемпотентно, строка НЕ трогается (первая запись и её
consent_at юридически значимы); первая запись → 201. Тела ответов
одинаковые `{success: true}` — перечислить подписчиков по ответу
нельзя. Redis недоступен → 503 `PUBLIC_STORE_UNAVAILABLE` (fail-closed:
без анти-спам щита подписки не принимаем).

**Воронка**: `pack_waitlist` эмитится роутером ТОЛЬКО на новую запись,
props = `{utm_campaign, email_hash}`; `email_hash` =
sha256("email:"+email+SECRET_KEY)[:16] (`funnel.hash_email` — тот же
приём, что ip_hash, префикс домена входа исключает сшивку хешей между
собой). Сырой email в `product_events` больше не попадает.

### Легаси-полоса beacon (временная)

Старый артефакт закэширован браузерами как `public, immutable` на 30
дней (regex-локация статики §«Статика с долгим кэшем» — имя файла не
хэшируется, ошибки кэширования не инвалидируются). Выданные копии не
отозвать, поэтому `pack_waitlist` ОСТАЁТСЯ в CLIENT_EVENT_WHITELIST,
но роутер `/api/public/event` скрабит props до `{utm_campaign}` (≤128
символов): метрика спроса не рвётся, ни один адрес в БД не попадает.
**Удалить полосу (событие из whitelist + скраб) — после 2027-01-08**,
когда кэш коммита 16.1 гарантированно оборотился.

### nginx: кэш нехэшируемого артефакта

Оба конфига (`default.conf`, `https.conf.disabled`) получили точную
локацию `location = /seo-waitlist.js` с `Cache-Control: no-cache`
(приоритет точного совпадения над regex): правки артефакта теперь
доезжают до клиентов при следующей загрузке страницы, а не через 30
дней. Урок на будущее: immutable — только для файлов с хэшем в имени.

### Retention / purge (реестр 152-ФЗ)

- **Состав данных** (политика /privacy, п. 2.4): email листа ожидания —
  адрес с формы на /pricing с явного согласия (дата фиксируется),
  цель — уведомление о запуске платных пакетов.
- **Срок хранения** (политика /privacy, п. 4): ≤ 12 месяцев с момента
  подписки; уведомление о запуске паков либо отправлено, либо адрес
  неактуален.
- **Purge по запросу** (политика /privacy, п. 6 — права субъекта):
  `docker compose exec backend python scripts/purge_waitlist.py
  --email <адрес>` (+ `--dry-run`); плановая чистка — тот же скрипт без
  аргументов (политика `WAITLIST_RETENTION_MONTHS`, 12) или beat-задача
  `tasks.purge_waitlist` 03:20 MSK (Коммит 15.1, §22). Скрипт печатает
  удаляемые строки (email, consent_at, utm) — след операции остаётся в
  логах контейнера.
- Воронка (product_events) ПДн не содержит: ip_hash и email_hash —
  псевдонимы под солью SECRET_KEY, retention журнала — как у журнальных
  данных (≤ 12 месяцев, п. 4 политики).

**Таблица retention (обновление Коммита 15.1):**

| Данные | Срок | Что удаляется | Кто запускает |
|---|---|---|---|
| waitlist_signups | 12 мес. (`WAITLIST_RETENTION_MONTHS`) | подписки старше cutoff (все) | beat `tasks.purge_waitlist` 03:20 MSK + CLI-скрипт |
| kaspi_write_ops | 180 дн. (`OP_RETENTION_DAYS`) | ТОЛЬКО терминальные статусы ok/skipped/blocked/rolled_back; pending/failed — никогда | beat `tasks.purge_kaspi_ops` 03:10 MSK |
| product_events | ≤ 12 мес. (журнальные) | — (политика п. 4; ПДн нет — хеши) | — |

### Тесты и приёмка

- e2e `tests/e2e/test_waitlist_flow.py`: 201/200-идемпотентность дубля,
  400 INVALID_EMAIL (в т.ч. мусор без собаки/TLD), 400 CONSENT_REQUIRED
  (отсутствие ключа = False), 429 RATE_LIMITED с Retry-After на 6-й
  попытке, счётчик считает невалидные попытки, props события — только
  {utm_campaign, email_hash} и без сырого email, легаси-beacon скрабится,
  Redis down → 503;
- юнит `tests/test_funnel_whitelist.py`: pack_waitlist остаётся в
  клиентском whitelist (легаси-полоса, см. выше) + контракт hash_email
  (16 hex, детерминизм, отличие от hash_ip того же входа);
- drift-гейт `konstruktor-seo.drift.test.mjs`: pricing.html содержит
  чекбокс consent и ссылку на /privacy; артефакт шлёт только на
  /api/public/waitlist, /api/public/event в нём отсутствует, копия в
  dist-seo идентична;
- curl POST /api/public/waitlist: дубль → 200, без consent → 400
  CONSENT_REQUIRED, 6-я попытка с IP → 429 + Retry-After.

## 20. Kaspi Shop API: BYO-токен и write-контур (Коммиты 12–13)

### Коммит 12: адаптер за флагом

`KASPI_API_ENABLED=false` — контур полностью выключен: все `/api/kaspi-api/*`
→ 404 `KASPI_API_DISABLED`, гейт стоит и в роутерах, и в самом клиенте
(defense in depth — отложенные celery-задачи тоже не ходят в сеть). Токены
продавцов — MultiFernet (`KASPI_TOKEN_ENC_KEY`/`KASPI_TOKEN_ENC_KEYS`,
ротация без даунтайма), наружу только маска «••••1234»; прод + флаг +
нет ключей = fail-fast при старте. Клиент: whitelist origin (только
https-домены kaspi.kz), без редиректов, таймаут 10 с, ответ ≤2 МБ, бюджет
500 вызовов/день/пользователь, circuit breaker 30 с после 5xx, 429 →
Retry-After. Справочники §2 — кэш per-user 24 ч (`services/kaspi_specs.py`).
Импорт — очередь `kaspi_api` (отдельный воркер), поллинг модерации
(гайд §6: до 3 раб. дней) backoff'ом + почасовой recheck до 72 ч, SSE
`/import-jobs/{id}/events`. Подробности: `docs/kaspi-api.md` §9 (там же —
план пробы первым живым токеном: гайд лимиты не публикует).

### Коммит 13: ledger создания карточек

`kaspi_write_ops` — аудит-цепочка каждой операции (включая skipped/blocked):
идемпотентность sha256(user, sku, barcode, body-hash, UTC-день) — повтор
того же тела в тот же день → `skipped` БЕЗ вызова API; retry только
`failed`, ≤5 попыток, backoff; rollback — API Kaspi карточки не удаляет
(гайд §8) → статус `rolled_back` + инструкция ручной деактивации, привязка
штрихкода НКТ не откатывается (нужен masterSku из кабинета — тоже
инструкция). Guard'ы (dry-run, ноль write-вызовов):

| Уровень | Guard'ы | Поведение |
|---|---|---|
| blocking | BAD_PRICE (≤0/нецелые тенге), NEGATIVE_STOCK, NO_CATEGORY | отправка невозможна |
| non-confirmable | DUPLICATE_BARCODE, DUPLICATE_CARD (матч со снапшотом), BAD_CATEGORY, MANDATORY_MISSING, ENUM_INVALID, BAD_SKU, BAD_PHOTOS (https) | подтвердить нельзя — чините данные |
| confirmable | PRICE_DEVIATION (>30% от карточки снапшота) | явный чекбокс (confirm_guards) |

Прайс-лист: методов цен/остатков в API нет (§5) — дифф-предпросмотр
`POST /api/kaspi/pricelist/preview` против последнего СОБРАННОГО нами
файла (`kaspi_pricelist_state`), файл собирает файловая полоса Коммита 11
(confirm фиксирует состояние), инструкция «15 мин / авто 60 мин».

Авто-feed (opt-in): `POST /api/kaspi-write/feed` (явный consent) →
подписанный публичный URL `/api/public/kaspi-feed/{token}.xml` (в БД
sha256, токен показывается один раз). Инвариант полного каталога: feed =
merge(товары, снапшот); снапшота нет или он старше 24 ч → 409
`KASPI_FEED_STALE` + алерт владельцу — частичный файл не отдаём НИКОГДА
(§5.2: товары вне файла снимаются с продажи). Revoke = честный 404.

### Реестр 152-ФЗ (дополнение к §19)

- **kaspi_credentials**: токен продавца — секрет (не ПДн профиля),
  шифруется MultiFernet; отозванные строки остаются (revoked_at) —
  история изменений токена. Срок: пока токен действует (пользователь
  может отозвать в любой момент DELETE /api/kaspi-api/credentials).
- **kaspi_write_ops**: журнал операций (sku, barcode, статусы, sanitized
  error — БЕЗ токенов и тел ответов Kaspi). Retention 180 дней
  (`kaspi_write.purge_old_ops`, отдельная beat-задача Коммита 15.1
  `tasks.purge_kaspi_ops` 03:10 MSK; удаляются ТОЛЬКО терминальные
  статусы ok/skipped/blocked/rolled_back — pending/failed переживают
  чистку: retry-цепочка и аудит незавершённых операций) — баланс
  между разбором инцидентов и вечным хранением.
- **kaspi_feed_tokens**: sha256-хеши публичных ссылок (не секреты),
  consent_at фиксирует согласие на авто-загрузку; отозванные остаются.
- **kaspi_pricelist_state**: агрегат «последний собранный файл» (sku →
  цена) — техническое состояние, ПДн не содержит.

### Тесты и приёмка

- юнит `tests/test_kaspi_api_client.py` (SSRF/бюджет/CB/429/токен-гигиена),
  `tests/test_kaspi_credentials.py` (MultiFernet + ротация + маска),
  `tests/test_kaspi_write.py` (матрица guard'ов, тела §3.2,
  идемпотентный ключ, инструкции rollback, дифф прайс-листа);
- e2e `tests/e2e/test_kaspi_api_flow.py` (флаг off = 404 без сети,
  credentials/спеки/джобы/IDOR), `tests/e2e/test_kaspi_write_flow.py`
  (dry-run ноль write, commit + ledger, дубль-key → skipped без вызова,
  guard 409 → подтверждение, partial-failure → retry только failed,
  rollback-цепочка, ownership, feed полный/409/404/consent, дифф
  прайс-листа);
- регресс: 11 (файловая полоса) / конструктор / Uzum / waitlist —
  полный прогон зелёный, новых миграций у полосы нет (diff в preview —
  обратная совместимость ответов).

## 21. Планировщик синхронизации + Telegram (Коммит 15)

### Модель (всё opt-in)

`user_sync_settings` (user_id, platform, preset daily/weekly, enabled,
auto_commit + auto_commit_consent_at, tg_chat_id + tg_consent_at):
по умолчанию выключено всё. UI — блок «Синхронизация Kaspi» в профиле
(ProfileMenu → SyncSettingsBlock): расписание, свой chat_id
(@userinfobot), отдельный чекбокс согласия на auto-commit с честной
пометкой «пока недоступно».

### Тик (celery beat, 06:00 МСК)

`tasks.sync_tick` → `services/sync_scheduler.run_sync_tick()`:
идемпотентность (user, platform, date) — UNIQUE в `sync_runs`, повторный
запуск в тот же день тихо пропускается; weekly-пресет работает по
понедельникам. Kaspi: регенерация ПОЛНОГО прайс-листа (merge товаров со
снапшотом каталога; снапшот >24 ч → skip + уведомление «обновите
снапшот», частичный файл не генерируем — §5.2) → артефакт XML в
media/kaspi/sync/ + подписанная ссылка TTL 7 дней
(GET /api/sync/artifact/{token}) + TG «прайс-лист готов, загрузите в
кабинет» (обновление ~15 минут). Автозагрузки НЕТ — только авто-feed
Коммита 13 с явным consent. Заодно тик запускает feed-страж:
включённый feed + устаревший снапшот → ежедневный алерт (иначе feed
молча отдаёт 409). Чистка ledger'а Коммита 13 с Коммита 15.1 живёт
в отдельной beat-задаче (§22), а не в тике.

### Auto-commit — честная рамка

Доступен только площадкам с write-контуром (`AUTO_COMMIT_PLATFORMS`);
создание карточек Kaspi — никогда автоматически (модерация до 3 раб.
дней, гайд §6). До Коммитов 14/9 контуров нет: настройка хранится
(consent с датой), тик пишет честный статус и событие
sync_auto_commit (available=false) — обещаний больше, чем дел, нет.

### Telegram-бот

`TG_BOT_TOKEN` из env (@BotFather); пусто — уведомления только в журнал
(`services/notifications.py` — единая точка, каркас с Коммита 13).
Виды уведомлений: джоба done/failed, смена статуса модерации Kaspi
(apply_import_result), прайс-лист готов, квота исчерпана, feed устарел.
Правила: без токенов и ПДн (telegram.scrub вычищает известные формы
секретов — двойная защита), rate-limit 20/час/чат (Redis), фиксированный
origin api.telegram.org, таймаут 10 с, fire-and-forget (сбой отправки
не роняет операцию). Токен бота живёт только в URL Bot API — в телах
сообщений и логах его нет.

### Админ и наблюдаемость

GET /api/admin/sync — включённые настройки (chat_id замаскирован) и
последние запуски тика. События воронки: sync_tick, sync_pricelist_ready,
sync_tg_sent, sync_auto_commit. Docker: сервис celery_beat в dev и prod
compose (без него beat_schedule не выполняется; тик можно дёрнуть руками:
`docker compose exec backend python -c "from tasks import sync_tick;
sync_tick.apply().get()"`).

### Реестр 152-ФЗ (дополнение)

- `user_sync_settings`: настройки сервиса + tg_chat_id (числовой ID чата,
  не ПДн профиля) с датами согласий; удаление — каскадом с аккаунтом.
- `sync_runs`: журнал запусков (статусы/счётчики) — операционные данные,
  retention не ограничиваем отдельно (малый объём: ≤1 строка/день/юзер).

### Тесты

- юнит `tests/test_sync_scheduler.py`: дедуп тика, stale skip + алерт,
  полный каталог merge + подписанная ссылка, auto_commit off по
  умолчанию/честный статус, weekly-расписание, TG scrub/rate-limit/
  токен-не-в-логах/opt-in чат;
- e2e `tests/e2e/test_sync_flow.py`: настройки API (consent'ы, 400 на
  мусор), полный тик (done → артефакт по ссылке → дедуп), stale skip,
  410 мёртвой ссылки, админ-список (маска chat_id, 403 обычному).

## 22. Ретеншн по расписанию (Коммит 15.1, находка F1 ревью 08.12)

### Проблема

`kaspi_write.purge_old_ops` (180 дней) и чистка листа ожидания
(`services/waitlist.purge_stale`, 12 мес.) существовали, но запускались
ТОЛЬКО вручную (CLI-скрипт / вызов из sync-тика): `beat_schedule`
содержал единственную запись `sync-daily-tick`. Политика хранения из
/privacy п. 4 «≤ 12 месяцев» держалась на том, что кто-то вспомнит про
скрипт — классический 152-ФЗ риск: заявленный срок хранения не
гарантирован исполнением.

### Решение

- **Конфиг**: `WAITLIST_RETENTION_MONTHS: int = 12` (единая политика —
  её читают и сервис, и CLI, и задача beat; `months < 1` трактуется как
  «выключено» — защита от опечатки в .env, одним значением стирающей
  весь лист). `OP_RETENTION_DAYS = 180` остаётся константой контура
  kaspi_write (не настраивается: срок привязан к политике аудита).
- **Сервисы**: `waitlist.purge_stale(months=None)` — None → политика из
  настроек; скрипт `scripts/purge_waitlist.py` делегирует в сервис (CLI
  сохранён: `--email`, `--retention-months N`, `--dry-run`; без
  аргументов — плановая чистка по политике). `kaspi_write.purge_old_ops`
  удаляет ТОЛЬКО терминальные статусы (`TERMINAL_OP_STATUSES` =
  ok/skipped/blocked/rolled_back): pending/failed переживают чистку
  НИКОГДА не удаляются — иначе теряем retry-цепочку и аудит незавершённых
  операций (модерация Kaspi до 3 раб. дней — операция живёт дольше 180
  дней и обязана остаться доступной для разбора).
- **Задачи**: `tasks/purge_tasks.py` — `tasks.purge_kaspi_ops` и
  `tasks.purge_waitlist` (очередь default, `autoretry_for=(Exception,)`,
  backoff, `max_retries=3`, `acks_late`); регистрация в `tasks/__init__`.
- **Расписание** (Europe/Moscow, разнесено с тиком 06:00 и между собой —
  одна задача один слот, сбой одной чистки не сдвигает остальные):
  `purge-kaspi-ops` ежедневно 03:10, `purge-waitlist` 03:20. Обе
  идемпотентны: повторный прогон удаляет 0.
- **sync_tick** больше не чистит ledger (переехало в отдельную задачу):
  ретеншн-политики не смешиваются с бизнес-тиком.
- Compose не меняется: сервис `celery_beat` уже есть в dev и prod.

### Тесты

- юнит `tests/test_purge_tasks.py`: обе записи beat (03:10/03:20,
  разнос с тиком), маршрутизация в default, retry-семантика задач
  (acks_late/autoretry/max_retries), purge удаляет только старше cutoff
  и только терминальные, pending/failed выживают, повторный прогон = 0,
  purge_stale default-ит на настройку + guard от months<1, задачи
  делегируют в сервисы, CLI работает через сервис.

### Реестр находок

| # | Находка | Серьёзность | Статус |
|---|---|---|---|
| F1 (ревью 08.12) | retention-чистки (kaspi_write_ops 180 дн., waitlist 12 мес.) существуют, но вызываются только вручную; beat_schedule = один sync-тике — заявленные /privacy сроки хранения не исполняются автоматически | средний | ЗАКРЫТО (Коммит 15.1): beat `purge-kaspi-ops` 03:10 + `purge-waitlist` 03:20 MSK, единый конфиг WAITLIST_RETENTION_MONTHS, только терминальные статусы, идемпотентность |

## 23. Проверки перед выгрузкой: EAN/GTIN + чеклист сертификатов по ТН ВЭД (Коммит 17)

Цель: меньше отказов модерации площадок → доверие и конверсия. Проверки
справочные, бесплатные и НЕ блокируют выгрузку (сервис бесплатный —
проверки не становятся paywall); не юридическая консультация.

### Снапшот справочника (гейт коммита)

`backend/static/cert_rules.json` — датированный снапшот (2026-12-08,
version 1): 34 правила по префиксам ТН ВЭД 2–4 знака (побеждает самый
длинный: 6109 «футболки 1-го слоя» → сертификат, а не декларация главы
61) по топ-категориям площадок: одежда/обувь (61/62/63/64/4203,
6107-6109/6207/6208/6302), детские (6111/6209/8715), игрушки (9503),
электроника (8471/8504/8509/8516/8517/8518/8528), косметика
(3303-3307), мебель (9401/9403), посуда (6911/6912/7013/7323/7418/3924),
СИЗ (6506). Источники — в `_meta.sources` с URL: ПП РФ № 2425
(ред. 23.04.2026), Решение Коллегии ЕЭК № 76 от 26.08.2025 (игрушки),
Решение ЕЭК № 91 (перечни к ТР ТС 004/020), ТР ТС 007/008/009/017/
019/025, решение КТС № 299 (СГР косметики). Сервис ничего не выдумывает:
непокрытый код → честный `CERT_UNKNOWN` с fix_hint.

### Сервис и единая точка входа

`services/preexport_checks.py`:
- **Штрихкоды**: переиспользует `barcode.validate_barcode` (GS1 mod-10:
  EAN-13/EAN-8/UPC-A; длины 9–11/14 — checksum_warning; не-цифры/длина
  вне 8–14 — предупреждение о формате). Коды: `BARCODE_MISSING`,
  `BARCODE_CHECKSUM`, `BARCODE_DUPLICATE` (внутри батча — у второго
  товара). Severity по `PLATFORM_BARCODE_STRICT` (парсер как
  CORS_ORIGINS: list/CSV/JSON; дефолт — пустое множество → все warning,
  честно: площадки сами решают).
- **ТН ВЭД**: кода нет + категория регулируемая (suggested-коды из того
  же движка, что /api/tnved/suggest) → `TNVED_MISSING_REGULATED` (warning)
  с топ-3 кодами; код есть → чеклист документов по снапшоту.
- **Сертификаты**: `CERT_MISSING` (статус missing/unknown в чеклисте
  пользователя), `CERT_EXPIRED` (срок прошёл), `CERT_UNKNOWN` (код вне
  снапшота) — warning с fix_hint. Без cert_docs (анонимное превью)
  CERT-коды не эмитятся — статусы ещё не заполнялись.
- `run(products, platform, cert_docs=None)` — единая точка: подключена в
  `export_validator.validate_products` → проверки автоматически во всех
  поверхностях: export-preview, конструктор (validate_cards, батчевые
  проверки с anon-ключами), публичное превью (aggregate_issues отдаёт
  коды в IssuesChips), Kaspi dry-run (job.preexport + public_job),
  отчёт выгрузки (validate_export: preexport-блок со статусами из БД).
  Кэш справочника 24 ч (TTL, как справочники Kaspi §2).

### Модель и эндпоинты

- Миграция `c3d4e5f6a7b8`: `product_cert_docs` (product_id FK CASCADE,
  doc_type certificate|declaration|sgr|refusal_letter, status
  have|missing|unknown|not_required, number, expires_at, updated_at;
  UNIQUE(product_id, doc_type)).
- `GET /api/preexport/checks?ids=&platform=` (30/min/user, батч ≤ 500,
  IDOR: чужие ID молча исключаются) → {issues, checklist, disclaimer}.
- `PATCH /api/products/{id}/certs` (60/min, ownership-404) — upsert
  статусов/номера/срока.
- `GET /api/preexport/cert-rules?tnved=` (60/min) — запись справочника:
  matched + snapshot_date + sources + disclaimer.
- Воронка: `preexport_check_run`, `cert_status_set` (SERVER_EVENTS).

### UI и SEO

- `PreexportChecklist` (export-modal): чипы проблем в языке IssuesChips
  + на каждый требуемый документ radio have/missing/unknown/
  not_required + номер/срок + «Сохранить» (PATCH) + дисклеймер.
  Превью отдаёт `product_ids` выборки для блока.
- Конструктор: issues дописываются в «Проверку карточки», чеклист
  документов активной карточки — в блоке валидации (read-only, статусы —
  в окне выгрузки).
- Kaspi dry-run: `PreexportChips` — «Справочно перед отправкой (не
  блокирует)», warning-и НЕ guard'ы.
- Публичное превью: warning-и preexport видны анониму (строитель
  доверия до регистрации), чипы по кодам из aggregate_issues.
- SEO-страница `/proverka-kartochki-pered-vygruzkoy` (pages.json, CTA →
  /app/demo, дисклеймер + снапшот-честность в контенте) + перелинковка
  со всех страниц ошибок oshibki-zagruzki-*; drift-гейт
  `preexport-seo.drift.test.mjs` (6 инвариантов, включая sitemap).

### Тесты

- юнит `tests/test_preexport_checks.py`: GS1-векторы (валидные
  EAN-13/EAN-8/UPC-A, ведущие нули, битая контрольная цифра, длины
  9/14, не-цифры), дубли в батче, strict-платформа эскалирует severity,
  самый длинный префикс побеждает, регулируемые/нерегулируемые
  категории, CERT_UNKNOWN/CERT_MISSING/CERT_EXPIRED/not_required,
  схема снапшота (дата/источники/префиксы/enum), TTL кэша + reset,
  парсер конфига;
- e2e `tests/e2e/test_preexport_flow.py`: сценарий приёмки (битый EAN +
  9503 без сертификата → чеклист → проставил have+срок → warning ушёл →
  превью без ошибок), CERT_EXPIRED, ownership (404 чужому), валидация
  enum/дат/батча, cert-rules (покрыт/не покрыт), funnel-события,
  публичное превью показывает warning-и без CERT_MISSING;
- фронт: `PreexportChecklist.test.jsx` (чипы, radio, PATCH, дисклеймер,
  зелёная сводка), drift-гейт SEO.

### Реестр бэклога

| # | Пункт | Статус |
|---|---|---|
| 17 (B) | Проверки перед выгрузкой: checksum EAN/GTIN + чеклист сертификатов по ТН ВЭД | ГОТОВО (этот коммит): снапшот-гейт соблюдён, непокрытые коды честно предупреждаются, проверки бесплатны и не блокируют |
| 18 (D) | AI-дозаполнение/перевод UZ | бэклог |
| 19 (E) | public API/webhooks | бэклог |
| 20 (A) | агентский режим | бэклог |
| 14, 9 | по гейтам (write-каналы площадок) | ожидание |

## 24. R56: полный код-ревью и аудит безопасности 0c55b88 (08.12)

Полный аудит коммита 0c55b88 (патчи 0062+0063): 5 доменов — аутентификация/
сессии, IDOR/доступ (169 эндпоинтов, все 40 файлов роутеров), инъекции/файлы/
SSRF, фронтенд (XSS/токены), инфраструктура/секреты. Итог: критических и
высоких проблем в текущем коде НЕТ; найдено 1 поведение-баг в свежем коде,
несколько средних hardening-пунктов — закрыты этим коммитом; критичная
находка осталась в git-ИСТОРИИ (см. ниже, требует действий владельца).

### Баг свежего кода (0063): склейка preexport-issues в ключ «None»

Товары анонимного публичного превью собираются из файла БЕЗ id
(`public_preview.py`). В `preexport_checks` ключом issues служил
`p.get("id")` → у всех товаров ключ `None` → в `validate_products`
`str(None)=="None"` матчился КАЖДЫМ товаром: битый EAN одного товара
показывался у всего батча, `with_warnings` считал все товары. В
конструкторе (`constructor.validate_cards`) эта яма уже была обойдена
синтетическими ключами `anon-{idx}` — теперь тот же приём в
`export_validator.validate_products`: товарам без id выдаётся ключ
`anon-{i}`, атрибуция индивидуальна. Регрессионные тесты:
`test_validate_products_anon_ids_not_merged`, `..._mixed_ids_stable`.

### Закрытые аудитом пункты (hardening)

- **formula-injection, 4 обходящих writer'а**: guard `safe_cell`
  (R44/F1) применялся в simple/ozon/megamarket/template_filler, но
  мимо него писали `xlsx_io._fill` (ВСЕ синхронные выгрузки + отчёт
  миграции), резервный билдер Яндекса, билдер AliExpress, Kaspi
  прайслист и searchkeys. Новый хелпер `xlsx_safe.safe_append`
  (ws.append + принудительный `data_type="s"`) во всех пяти контурах;
  тест формулы расширен на все новые writer'ы.
- **rate-limit и баны не видели cookie-сессии**:
  `get_jwt_payload_cached` при token=None читал только Authorization
  Bearer → браузерный контур (httpOnly-cookie) лимитировался по IP
  (офис за NAT — один бакет), бан `user:{id}` на него не действовал.
  Теперь fallback на куку `access_token` (Bearer приоритетнее);
  `ban_check` в main.py идёт через тот же хелпер.
- **timing-оракул логина**: bcrypt.checkpw не вызывался для
  несуществующего username → латентность выдавала наличие аккаунта.
  Теперь проверка против фиктивного хэша той же стоимости
  (`_DUMMY_BCRYPT_HASH`).
- **sync-artifact не был привязан к аккаунту**: в Redis лежал только
  путь; любой аутентифицированный с токеном скачивал файл. Теперь
  `«user_id|path»`, роутер сверяет владельца (легаси-записи без
  владельца разрешены до истечения TTL 7 дней).
- **LIKE-инъекция wildcard'ами**: `%`/`_` в поиске товаров не
  экранировались (`repository/products/_filters`) → `escape_like`
  (как в categories_suggest).
- **мелочи**: пред-check размера фото ДО чтения в память;
  YML-URL в op_log без query/userinfo (`_loggable_url`);
  `business_id` Яндекса — только цифры; `create_admin.py` — getpass
  (argv-режим с предупреждением); bcrypt rounds=12 закреплён;
  `alembic.ini` без пароля; `backend/.dockerignore` (раньше
  `COPY . .` запекал локальные migrator.db/photos/xlsx в образ, а
  `.gitignore` игнорировал сам .dockerignore); поле API-ключа в
  RefreshSpecsModal — `type="password"`.

### Находка вне кода: КРИТИЧНО, git-история (действия владельца)

Тег **v2.0** на origin указывает на цепочку коммитов MVP, где в
`.env.example` лежали РЕАЛЬНЫЕ `JWT_SECRET`, `POSTGRES_PASSWORD`,
`ADMIN_PASSWORD` (+ прод-IP в CORS). BFG-чистка main НЕ затронула тег.
Там же в истории main: `backend/migrator.db` (4 аккаунта: email +
bcrypt-хэши), реальный каталог продавца Магнит (xlsx), `login.json` с
admin/admin123. Пока тег и старые цепочки достижимы — секреты считать
скомпрометированными. План (выполняется владельцем, НЕ патчем):

1. Ротация на проде: `SECRET_KEY`/`JWT_SECRET`, `POSTGRES_PASSWORD`,
   пароль админа (если живы старые значения).
2. `git push origin :refs/tags/v2.0` + локально удалить тег.
3. `git filter-repo --path .env.example --path backend/migrator.db
   --path magnit_sample.xlsx --path 4.xlsx --path login.json
   --invert-paths --force` (+ `--refs` для всех веток), force-push;
   либо архивировать историю в приватный тег/репо и перезапустить
   публичную историю с текущего коммита.
4. gitleaks в pre-commit и CI.

### Ложная находка (задокументирована)

«Сломанный CI-триггер `branches: ain]`» из отчёта субагента —
артефакт отображения: последовательность `[m` глотается рендером
терминала как ANSI-код; в файле корректное `branches: [main]`
(проверено od). CI/CodeQL работают на push в main.

### Остаточные риски (осознанные, без изменений)

- Логин возвращает `access_token` в теле JSON рядом с httpOnly-кукой —
  это документированный Bearer-контур для программных клиентов; фронт
  токен не хранит. Убрать тело = сломать API-клиенты.
- Регистрация прямо сообщает «email уже существует» (перечисление
  аккаунтов) — продуктовый трейд-офф; лимит 10/day/IP.
- `EMAIL_VERIFICATION_REQUIRED` объявлен, но нигде не проверяется —
  флаг либо внедрить, либо удалить (бэклог).
- `X-Real-IP` доверяется безусловно — при прямом доступе к :8000 мимо
  nginx лимиты обходятся заголовком; в prod-компоузе порт наружу не
  публикуется (internal-сеть), риск только при изменении сетевой
  конфигурации.
- Redis 5→8 (dependabot, мажор) и закрепление зависимостей (pip-compile
  lock) — плановое обслуживание, не безопасность.

## 25. R58: личные шаблоны пользователей + закрытие бэклога аудита R56 (08.12)

Патч 0065. Две части: фича из запроса владельца («самим загружать шаблоны,
дубликаты не грузить, проверка по наполнению и названию») и пять пунктов
бэклога аудита R56 §7.

### 25.1 Личные шаблоны (`services/template_filler/_user_store.py`)

- Каталог `users/{user_id}/` со своим `index.json` (отдельный файл на
  пользователя — параллельные загрузки двух людей не трут общий индекс);
  volume `user_templates` в обоих компоузах, `volumes_fix` чинит права.
- Резолюция при выгрузке: ЛИЧНЫЙ шаблон владельца приоритетнее общего
  эталона, для остальных личный невидим. `user_id` проходит сквозь
  `generate_export` → `fill_official_template`/`has_official_template`/
  `template_path` → задачи xlsx_export и матчинг категорий.
- API: `POST /api/export/my-templates/upload` (10/min, любое время жившего
  пользователя), `list`, `status` (какой шаблон сработает: personal/global),
  `download`, `DELETE`. Uzum исключён (встроенный .xlsm с VBA), неизвестные
  площадки — 400.
- Фронт: раздел «Мои шаблоны» на странице шаблонов (форма + список +
  статус-подсказка «что сработает при выгрузке»); админ-форма общих эталонов
  скрыта от не-админов.

### 25.2 Дедупликация загрузок (`_dedup.py`)

- По наполнению: SHA-256 канонических ЗНАЧЕНИЙ ячеек всех листов (без
  формата — «по наполнению»); одинаковый файл под любым названием → 409
  «наполнение совпадает» с указанием существующего имени.
- По названию: casefold + пробелы в рамках площадки и scope; чужой файл
  под занятым названием → 409 «другим наполнением».
- Скоуп: общие эталоны и личные шаблоны одного пользователя — раздельные
  полосы (личная копия файла, совпавшего с эталоном, — не дубликат).
  Площадки между собой не пересекаются (лейны разные).
- Обновление = удалить + загрузить (осознанные два клика вместо молчаливой
  перезаписи чужим файлом). Записи до R58 без `content_hash`: fingerprint
  снимается лениво по файлу (`find_duplicate(reader=...)`).

### 25.3 Zip-бомбы (бэклог R56 §4.5): унификация с R44

Единая реализация — `services/xlsx_safe.py` (R58): `assert_safe_zip`
(центральный каталог ДО openpyxl: суммарный несжатый объём, ≤ 4096 записей,
записи ≥ 8 МБ со сжатием ≤ 100:1; `total_limit` параметризован) и
`open_safe_workbook` (bytes/путь, read_only/data_only — семантику выбирает
лейн). Импорт-лейн (R44, parsers/tables) ДЕЛЕГИРУЕТ сюда, сохраняя свой
конфиг-лимит (XLSX_UNCOMPRESSED_MAX_BYTES, 512 МБ) и семантику
read_only+data_only; бонус — импорт получает и ratio/entries-проверки.
Шаблон-лейн (лимит 256 МБ, формулы сохраняются — каркас редактируется):
`validate_template_bytes` (загрузка), `_count_columns` (сохранение) и
`fill_official_template` (каждое открытие — файл мог быть загружен до
введения проверок). Векторы тестов — архивы с подменённым центральным
каталогом (test_template_zip_bomb.py; импорт-лейн — test_xlsx_zip_bomb.py,
R44, не менялся).

### 25.4 Redis ACL (бэклог R56 §4.5)

- `REDIS_PASSWORD` (пусто = без AUTH, dev); `_inject_redis_password`
  вставляет `:password@` в redis://-URL без учётных данных (спецсимволы
  квотируются). Потребители: `redis_client`, `rate_limit.storage_uri`,
  `cache_service`, `export/_support`, `demo_data`, `celery_app`
  (broker/result).
- Прод: гейт `ensure_production_security` требует пароль наравне с
  SECRET_KEY; compose поднимает redis с `--requirepass $$REDIS_PASSWORD`
  (интерполяция в YAML не участвует — секрет не светится), healthcheck
  с `-a`; `.env.example` дополнен.

### 25.5 at-least-once в Celery (бэклог R56 §4.5)

`task_acks_late=True` + `task_reject_on_worker_lost=True` глобально
(было per-task у purge из 0062): падение воркера mid-flight больше не
теряет задачу — она возвращается в очередь. Очереди идемпотентны
(sync-тик по user/platform/date, upsert спеков, xlsx-файл имени task-id,
kaspi-ledger с дедупликацией ключей); prefetch=1 был и остаётся. Для
xlsx-очереди идемпотентность усилена в R59 (§26.2): реестр `export_jobs`
с CAS-статусом превращает повторную доставку той же задачи в no-op.

### 25.6 pip-compile lock (бэклог R56 §7)

- `requirements.in` — исходник (полы зависимостей), `requirements.txt` —
  ГЕНЕРИРУЕТСЯ (`make lock`, pip-compile, 64 пинов с хешами) и
  коммитится; Dockerfile не менялся (ставит requirements.txt = лок).
  `requirements-test.txt` синхронизирован по своему правилу.
- Мажоры dependabot закрыты полным прогоном: pydantic 2.14.4,
  sqlalchemy 2.1.10, **redis 8.2.0** (5→8 выведен из «отдельной задачи»:
  1000+ тестов зелёные, sync-контур `redis-py` в 8.x не менялся).
  Лок побайтово совпадает с протестированным venv (drift: none).
- Лок собран под Python 3.12 (песочница), образ — 3.15: пины несут
  маркеры окружения; перегенерация под 3.15 — `make lock` в образе.

### 25.7 Прочее

- `GET /api/preexport/checks`: `max_length` ids синхронизирован с
  `CHECKS_BATCH_LIMIT` (500×13 симв.) — батч из 500 id проходит по длине
  и доходит до человекочитаемого 400 лимита партии, а не фастапи-422.
- Линт-долг: `zip(strict=)` в export_validator, сортировка импортов
  (yandex/_book, _storage), black — ruff чист.

### Тесты

Новые: zip-бомбы (4 вектора), дедуп-хелперы (7), e2e личных шаблонов (10:
scope/ownership/дедуп/резолюция/заполнение), celery-conf (5), config-гейт
Redis (3+), батч-лимит preexport (3), TemplatesPage vitest (6). Обновлены:
export_tasks (фальшивка генератора + user_id), r54 (REDIS_PASSWORD в
прод-kwargs), routes-preserved (5 новых маршрутов), config_guard.
Полный прогон: 1034 passed, 0 failed (vitest: 119 passed).

## 26. R59: квоты личных шаблонов + идемпотентность redelivery (21.12)

Патч 0066. Внешнее ревью головы 2125f20 (Qwen4-Max) подтвердило две
находки — M1 (нет квоты личных шаблонов) и N1 (acks_late + redelivery
могли повторно исполнить export-задачу). Обе закрыты этим коммитом; N2/N3
признаны осознанными ограничениями и зафиксированы в реестре (§9).

### 26.1 Квота личных шаблонов (M1)

- Лимиты: `MAX_USER_TEMPLATES=50` и `MAX_USER_TEMPLATES_BYTES=200 МБ`
  (`209715200`) на пользователя. Rate-limit 10/мин ограничивал только
  скорость: без квоты аккаунт мог забить диск сотнями файлов по 15 МБ.
- Проверка — ДО записи файла и до дорогой канонизации наполнения (дедуп
  читает все свои файлы): `assert_user_template_quota`
  (`services/template_filler/_user_store.py`) считает штуки и байты по
  `index.json` + фактическим размерам файлов. Записи без файла не
  считаются — тот же критерий, что в листинге («мёртвая» запись не
  съедает квоту). Вторая линия — внутри `save_user_template` (для любого
  вызывающего, не только роутера).
- Превышение → 400 `TEMPLATE_QUOTA_EXCEEDED` с деталями
  `{count, bytes, incoming_bytes, limit: {count, bytes}}`; сообщение
  называет измерение («по количеству» / «по объёму») и подсказывает
  удалить старый шаблон. Удаление освобождает квоту.
- Админская полоса общих эталонов личным капом НЕ ограничена: другое
  хранилище, другой risk-профиль (эталоны грузят администраторы).

### 26.2 Идемпотентность redelivery export-задачи (N1)

- Новый реестр `export_jobs` (миграция `e1f2a3b4c5d6`): `id` = Celery
  `task_id`, `user_id`, `platform`, статус
  `pending | running | done | failed`, `created_at/updated_at`. Роутер
  `POST /api/export/xlsx/{platform}/async` создаёт pending-строку после
  `apply_async` — статус виден в БД, а не только в result backend.
  Ошибка реестра не роняет запрос: claim в задаче создаёт строку сам.
- Задача `tasks.generate_xlsx_export_task`: `claim_job` — ОДИН
  `UPDATE ... WHERE status='pending'` (CAS, без SELECT-then-UPDATE).
  `rowcount=1` → эта доставка выполняет генерацию; `0` → повторная
  доставка (или джоба уже закрыта) → no-op: генератор не вызывается,
  квота не списывается, событие воронки не эмитится.
- `finish_job` — CAS `running → done|failed`; `constructor_export`
  эмитится только на выигранном переходе (структурная гарантия «не чаще
  одного раза на task_id»). При ошибке генерации джоба закрывается
  `failed` (best effort), исходное исключение пробрасывается.
- Ретеншн: `purge_old_jobs` (30 дней; статус не важен — джобы старше
  месяца мертвы, файлы экспортов живут 24 ч) вызывается лениво из той же
  чистки, что и файлы экспортов.
- Осознанный трейд-офф R59: если воркер упал ПОСЛЕ claim, джоба
  оставалась `running`, и повторная доставка была no-op — задача не
  выполняется дважды, но экспорт пользователя терялся до ручного
  повтора. Синхронный контур файл собирает резервным `asyncio.to_thread`
  (как и раньше), асинхронный пользователь повторяет запрос (новый
  task_id = новая джоба). Вариант «протухшего lease» реализован в R60
  (§26.4): повторная доставка с истёкшей арендой теперь ПЕРЕХВАТЫВАЕТ
  зависший running и завершает его.

### 26.3 Redis ACL в дев-компоузе (дополнение §25.4, R59)

Разрыв, найденный при деплое 0066 на локальном стенде: гейт R58 требует
REDIS_PASSWORD при ENVIRONMENT=production, а обвязка --requirepass была
только в docker-compose.prod.yml. Локальный прод-стенд (паттерн R54:
все адреса localhost, ENVIRONMENT=production) не мог пройти гейт; при
этом просто вписать пароль в .env без requirepass на сервере нельзя —
redis-py/kombu шлют AUTH, сервер без пароля отвечает «Client sent AUTH,
but no password is set», воркеры не подключаются.

Фикс — docker-compose.yml (redis), УСЛОВНАЯ обвязка как в проде:
пароль задан → `redis-server --requirepass "$REDIS_PASSWORD"`; пуст
(обычный dev, ENVIRONMENT=development) → сервер без аутентификации,
как до R58 (порт и так только 127.0.0.1, R29). Healthcheck подставляет
`-a` только при заданном пароле. `$$`-экранирование — как в проде:
значение разворачивает шелл контейнера, в YAML-интерполяции секрет
не светится. Клиенты (backend redis-py, celery broker/result) получают
пароль из env_file .env и инъекцию `_inject_redis_password` (§25.4).

Попутно закрыт вопрос «откуда `:**@` в celery-баннере»: это
kombu `Connection.as_uri()` — маскирует НЕсуществующие учётные данные
даже у URL без пароля (`redis://redis:6379/0` отображается как
`redis://:**@redis:6379/0`); строка `.> results:` — сырая строка конфига.
Проверено на venv проекта: до и после инъекции реальные URL в
conf.broker_url/result_backend — ожидаемые.

### 26.4 Lease-перехват зависших running-джоб (R60, ТЗ 21.1)

Дыра R59: воркер упал ПОСЛЕ claim → джоба навсегда `running`, а ЛЮБАЯ
повторная доставка видела не-pending и завершалась no-op — экспорт
пользователя тихо терялся до ручного повтора. Закрыто lease-механикой
(миграция `b3c4d5e6f7a8`: колонки `attempt`, `lease_expires_at`):

- `claim_job` — ДВА CAS одним UPDATE каждый, без SELECT-then-UPDATE:
  CAS#1 `pending → running` (первый запуск) ставит
  `lease_expires_at = now + EXPORT_LEASE_TTL_SEC` и `attempt += 1`;
  CAS#2 — перехват протухшего lease
  `WHERE status='running' AND lease_expires_at < now` → новый lease,
  `attempt += 1`. NULL-lease не перехватывается (строки до R60 /
  не-running). Возвращает attempt — токен доставки для finish_job;
  `None` = живой lease у другого воркера или джоба закрыта → no-op.
- `finish_job(task_id, status, attempt)` — CAS `running → done|failed`
  ТОЛЬКО с текущим attempt: опоздавший первый воркер (его токен устарел
  после перехвата) не закрывает джобу поверх чужого lease;
  `constructor_export` эмитится только на выигранный finish —
  структурная гарантия «не чаще одного раза на task_id» сохранена.

**Когда перехват срабатывает.** «Тихие» повторные доставки приходят
ПОЗЖЕ истечения lease: visibility_timeout Redis-транспорта (дефолт
Celery — 1 ч) > TTL 900 с; рестарт стека/брокера — минуты; за это время
аренда мёртвого воркера гарантированно протухла. Быстрая же повторная
доставка (requeue сразу после `kill -9` воркера, `task_reject_on_worker_lost`)
видит ЖИВОЙ lease и завершается no-op — как в R59: задача не выполняется
дважды, пользователь повторяет запрос (новый task_id = новая джоба).
Автодоводка этого случая (self.retry с countdown до истечения lease)
сознательно не делается: сотни пустых ретраев в очереди и логах ради
экономии одного клика — плохой размен; экспорт не критичен к минуте.

**Heartbeat не нужен при TTL > p99 генерации.** Замер
(синтетический прогон в песочнице, openpyxl-контур без сети/БД,
Python 3.12):

| Платформа | Партия | Спек | Wall time |
|---|---|---|---|
| ozon | 500 | 30 атрибутов | 0,24 с |
| ozon | 1 000 | 30 атрибутов | 0,48 с |
| ozon | 2 000 | 30 атрибутов | 0,92 с |
| ozon | 2 000 | без спека | 0,22 с |
| wildberries | 2 000 | 30 атрибутов | 0,86 с |
| yandex | 2 000 | 30 атрибутов | 2,32 с |

Масштабирование линейное (~0,5–1,2 мс/товар): даже 20 000 товаров и
прод-диск на порядок медленнее песочницы — это десятки секунд, не
четверть часа. `EXPORT_LEASE_TTL_SEC=900` (15 мин) покрывает p99 с
запасом >10×; если реальные партии вырастут — поднимите TTL в .env,
это конфиг, а не код. Пока TTL > p99, живой воркер НИКОГДА не теряет
lease (heartbeat избыточен), а протухший — только у мёртвого.

Сквозные сценарии закреплены тестами: перехват протухшего lease
повторной доставкой с завершением и ОДНИМ событием воронки; живой
lease не перехватывается (attempt не растёт); опоздавший finish
отклонён; purge не трогает свежие строки.

### 26.5 Гигиена шаблонного стора: канон путей, явный replace, beat-артефакт (R60, N2+N3+N4)

Три гигиенические находки ревью (N2, N3 от 21.12; N4 от 22.12) закрыты
одним пакетом:

**N2 — канонические пути.** Канон: `/api/templates/official/*` (админ)
и `/api/templates/personal/*` (пользователи). Прежние
`/api/export/ozon-template/*` и `/api/export/my-templates/*` —
legacy-алиасы: ТЕ ЖЕ хендлеры, зарегистрированные повторно; в OpenAPI
помечены `deprecated`. Заголовки `Deprecation: true` и
`Sunset: Mon, 22 Mar 2027 00:00:00 GMT` (+90 дней с публикации канона
2026-12-22) проставляет middleware в main.py — именно middleware, а не
per-route dependency: заголовки обязаны стоять и на ошибках, и на
прямых `Response` (download отдаёт Response сам, dependency-инъекция
такой ответ не покрывает). Фронтенд переключён на канон
(src/api/exports.js). Коллизий с `/api/templates/{platform}`
(генератор чистых шаблонов, routers/templates.py, только GET в один
сегмент) нет. После Sunset-даты алиасы удаляются; гейт маршрутов
(test_export_router_split.py) держит ОБЕ группы до тех пор.

**N3 — явный replace.** `PUT /api/templates/personal/{platform}/
{category}` и админ-ский `PUT /api/templates/official/{platform}/
{category}` с form-флагом `confirm_replace=true`. {id} из ТЗ —
естественный ключ файлового стора (platform, category): числовых id
там нет; категория идёт path-конвертером Starlette (`:path`), т.к. имена
содержат « / » и не влезают в один сегмент. Семантика: заменять можно
только существующее (иначе 404); без флага — прежний 409 «на имя»
(молчаливая перезапись запрещена); валидация структуры + zip-bomb-guard
+ дедуп против ДРУГИХ записей того же scope (content-дубль → 409,
свой контент под своим именем менять можно); квота личных пересчитана
с исключением замещаемой записи (replace не требует освободить место
под себя: `template_usage(exclude_key=…)`); новый файл пишется ДО
смены индекса, index обновляется атомарно (tmp + `os.replace` — и в
личном, и в админском сторе), затем удаляется старый файл (сбой между
индексом и unlink оставляет мёртвый файл-орфан, квоту он не ест).
Версионирование сознательно НЕ вводим: история изменений эталонов не
нужна для операции «площадка обновила шаблон, админ перезалил» —
git-модель версионирования тут нагрузка без ценности; точку входа для
будущей истории (content_hash уже в index.json) ничего не блокирует.

**N4 — beat-артефакт.** `backend/celerybeat-schedule` (shelve-БД
расписания celery beat, пишется в cwd при каждом запуске) случайно
попал в трекинг коммитом 0067 (`git add -A`) и с тех пор менялся при
каждом локальном прогоне — мусорные диффы и риск закоммитить локальное
расписание. Убран из трекинга (`git rm --cached`, файл остаётся на
диске), .gitignore расширен (`backend/celerybeat-schedule` и
`.*`-варианты shelve: .bak/.dat/.dir). Гейт `tests/test_repo_hygiene.py`
(2 теста): `git ls-files` по артефакту пуст + `git check-ignore` для
всех вариантов; в docker-образе без .git — skip, в CI (actions/checkout)
гейт активен.

### 26.6 SEO-матрица конструктора: сознательное отклонение от 9 страниц (16.2, R60)

Находка 16.2 (открыта в 4 ревью подряд): посадочных страниц конструктора
5 (хаб + ozon/wildberries/yandex-market/uzum), ревью просит матрицу из
9 — добавить magnit-market, megamarket, aliexpress, holodilnik по
шаблону 16.1 (H1/title/description/canonical, HowTo+FAQ JSON-LD, CTA с
target+utm, перелинковка; attrs-снапшоты где спеки есть, где нет —
честный блок «требования смотрите в кабинете»).

**Решение: сознательное отклонение — матрица остаётся из 5 страниц.**
Причина не в копирайтинге, а в честности продукта:

- Конструктор поддерживает ровно 4 площадки — `CONSTRUCTOR_PLATFORMS`
  (backend/services/constructor.py). Для ozon/wildberries/yandex есть
  категории со спеками (`platform_category_specs`), uzum — дерево
  эталонного шаблона. У magnit/megamarket/aliexpress/holodilnik
  категорий в конструкторе нет: селектор пуст, карточку собрать нельзя.
- CTA по шаблону 16.1 — `/app/constructor?target={platform}`. Для
  неподдерживаемой площадки фронт молча подставляет первую доступную
  (useConstructor.js: `find(p => p.enabled && p.id === seoTarget)` →
  undefined → ozon). Посадочная «Конструктор карточки для Мегамаркета»
  обещала бы то, чего продукт не делает, и сливала бы трафик в
  «чужой» конструктор — это ровно тот класс нечестной копии, от которого
  проект уходил (M1 review 08.12: «факты, а не вода»).
- Экспорт в эти 4 площадки РАБОТАЕТ (генераторы simple/megamarket/
  aliexpress), и для них уже есть честные страницы направлений
  (/perenos-*-magnit и др.). Не работает именно КОНСТРУКТОР карточек.
- Расширение конструктора — продуктовая задача (спеки категорий,
  формы, валидация, тесты), не SEO-копия; валидационные лимиты в
  `VALIDATION_RULES` для всех 8 площадок уже есть, но без категорий
  конструктор для них бесполезен.

**Что сделано вместо 9 страниц:** дрифт-гейт
`konstruktor-seo.drift.test.mjs` переписан под `CONSTRUCTOR_PLATFORMS`
— гейт парсит константу из исходника бэкенда и (1) требует посадочную
для КАЖДОЙ поддержанной площадки, (2) ЗАПРЕЩАЕТ страницы
`konstruktor-kartochki-*` для неподдержанных (маппинг платформа→slug
заготовлен для всех 8 площадок реестра Platform). Матрица растёт
вместе с конструктором автоматически: добавили magnit в
CONSTRUCTOR_PLATFORMS → гейт упадёт, пока нет посадочной; добавили
посадочную без поддержки → гейт упадёт с отсылкой к этому разделу.
Sitemap перегенерируется билдом из pages.json (дист — артефакт), для
5 текущих страниц уже содержит все URL.

Точка пересмотра: расширение `CONSTRUCTOR_PLATFORMS` (спеки категорий
для новой площадки) — тогда матрица достроится по шаблону 16.1, attrs-
снапшоты снимет `backend/tools/dump_seo_attrs.py` (для площадок без
спеков — честный блок «требования смотрите в кабинете», атрибуты не
выдумываем).

### 26.7 REDIS_PASSWORD: единый источник для сервера и клиентов (R61)

Инцидент 23.12 (логи стенда): после R59 redis в dev-компоузе поднялся с
--requirepass, а все celery-воркеры отвалились «Cannot connect to
redis://:**@redis:6379/0: Authentication required» (100 ретраев по 30 с),
и первый же POST /api/migrate/<id> стал отдавать 500 — result-backend
20 раз переподключался и сдался: «HELLO must be called with the client
already authenticated» + «Retry limit exceeded ... must be restarted».

Корень — два РАЗНЫХ канала доставки одного секрета:

  * redis-сервер: `${REDIS_PASSWORD:-}` — интерполяция компоуза, видит
    И .env, И shell-окружение (R59);
  * клиенты (backend/celery*/migrate): только `env_file: .env` — видит
    ИСКЛЮЧИТЕЛЬНО файл.

Пароль, заданный в shell при `docker compose up -d` (или .env,
изменённый без пересоздания контейнеров — `docker compose restart`
переменные НЕ перечитывает), включал requirepass на сервере, но не
доезжал до клиентов: URL без пароля → AUTH не отправляется вовсе →
NOAUTH. Отсюда же «:**@» в баннере воркеров — это kombu as_uri()
маскирует даже несуществующие учётные данные (§26.3).

Фикс — пароль теперь прокинут в `environment` КАЖДОГО сервиса-клиента
той же интерполяцией `${REDIS_PASSWORD:-}`, что и redis-серверу (в
docker-compose.prod.yml так было с R58): источник один, разъехаться не
может — изменение значения меняет конфиг всех сервисов сразу, `up -d`
пересоздаёт их атомарно. Гейт `test_compose_redis_env.py` не даёт
добавить сервис-клиент Redis без явного REDIS_PASSWORD (оба компоуза).

Второй слой защиты — fail-fast префлайт (`core/redis_preflight.py`):
один PING по ФИНАЛЬНОМУ URL клиента (пароль уже инъектирован) на старте
backend (main.py, сразу после ensure_production_security) и в
воркерах/beat (сигналы worker_init/beat_init; на импорте в тестах не
срабатывают). AUTH-расхождение (AuthenticationError; ResponseError про
AUTH — включая обратный случай R59 «Client sent AUTH, but no password
is set») — RuntimeError с рецептом лечения: такая конфигурация не
самовосстановится никогда. Транзиентная недоступность (ConnectionError/
TimeoutError) — только warning: это ретраит сам celery, ронять процесс
нельзя (иначе порядок старта зависимостей стал бы хрупким).

Восстановление стенда после инцидента: значение REDIS_PASSWORD в .env →
`docker compose up -d` (пересоздаёт контейнеры с новым env).
«Отравленное» состояние result-backend'а («The Celery application must
be restarted») лечится тем же — пересоздание контейнера = свежий
процесс celery.

### 26.8 CELERY_BROKER_URL из env побеждает инъекцию в Celery(broker=…) (R62)

Инцидент 23.12, второй заход (стенд поднят патчем 0072): префлайт R61
зелёный («Redis preflight: AUTH/соединение проверены»), а ВСЕ воркеры
по-прежнему крутят `consumer: Cannot connect to redis://:**@redis:6379/0:
Authentication required` — 100 ретраев по нарастающей. R61 выровнял
доставку пароля до контейнеров, но пароль по-прежнему не попадал в
подключения consumer'а — и это не расхождение сервер/клиент, а два
РАЗНЫХ URL в одном процессе.

Корень — приоритет конфигурации в самом celery: `app.conf.broker_url` —
это СВОЙСТВО (celery/app/utils.py, Settings.broker_url), которое первым
делом читает `os.environ['CELERY_BROKER_URL']` и лишь потом
`self.first('broker_url', …)`. Значение, переданное конструктору
`Celery(broker=…)`, оно молча переопределяет. Наш компоуз передаёт env с
«чистым» URL без пароля (секреты не светятся в YAML и `docker inspect` —
R58), а инъекция R58 в celery_app.py кладёт пароль только в аргумент
конструктора и в локальные переменные модуля. В итоге:

  * префлайт и `main.py` (R61) пингуют `broker_url` из модуля — с паролем,
    зелёные; отсюда «невозможная» картина «preflight OK, consumer NOAUTH»;
  * consumer/mingle/gossip/publisher строят пулы kombu по conf-свойству
    из env — БЕЗ пароля: redis-py 8.x поднимает RESP3-хендшейк `HELLO 3`
    без AUTH, сервер с `--requirepass` отвечает NOAUTH — воркеры и
    publisher (result-backend, `CELERY_RESULT_BACKEND` — тот же класс
    свойства) остаются без клиента.

Воспроизведено на стенде-имитации (mini-RESP-сервер с requirepass,
логирующий каждую команду; celery 5.7.0 + kombu 5.7.0 + redis-py 8.2.0 —
версии лока): до фикса пулы воркера создаются с `password=None`, клиент
шлёт `HELLO 3` и `PING` без AUTH — вплоть до строки ошибки; после фикса
все подключения воркера идут `HELLO 3 AUTH default <пароль>`.
Побочно объяснился баннер: `transport: redis://:**@…` при фактически
пустом пароле — `as_uri()` маскирует несуществующие учётные данные
(§26.3), т.е. «**» в баннере НЕ доказывает наличие пароля.

Фикс — после инъекции модуль переписывает env на итоговые URL:
`os.environ['CELERY_BROKER_URL'] = broker_url` (и `CELERY_RESULT_BACKEND`;
редкие split read/write `CELERY_BROKER_READ_URL`/`CELERY_BROKER_WRITE_URL`,
если заданы, инъекцируются отдельно — у них свой приоритет в свойствах
`broker_read_url`/`broker_write_url`). Тогда env-приоритет celery
работает НА нас: все потребители — конструктор, conf-свойства,
`connection_for_read/write`, баннер — видят один и тот же URL с паролем.
Guard на равенство: без REDIS_PASSWORD перезапись не нужна и не
происходит (юнит-тесты не «загрязняют» окружение).

### Тесты

Новые: `test_user_template_quota.py` (5: кап по штукам, кап по байтам,
освобождение после delete, мёртвая запись индекса, персональность),
`test_export_jobs.py` (7: claim без строки, повторный claim при живом
lease, перехват протухшего lease, отклонённый опоздавший finish,
finish/валидация статуса, TTL из конфига, ретеншн), redelivery в
`test_export_tasks.py` (3: no-op без повторного
генератора/квоты/события и без лишнего файла; перехват протухшего lease
с завершением и одним событием; `failed` при ошибке
генерации), e2e-квоты (3: конверт 400 + освобождение, байтовый кап,
админ-полоса вне личного капа). R60 (lease) — `test_export_jobs.py` и
`test_export_tasks.py` расширены: перехват протухшего lease с завершением
и одним событием воронки, живой lease не перехватывается, опоздавший
finish отклонён, TTL читается из настроек. R60/N2+N3+N4 — e2e
`test_user_templates_flow.py` (+6: алиасы с Deprecation/Sunset на 200/404/
прямых Response и канон без них; replace меняет content_hash и байты,
квота пересчитана с исключением замещаемой, старый файл один на диске;
409 без confirm + 404 несуществующего; content-дубль против другой
записи — 409, свой контент под своим именем — можно; ownership — 404
чужому; админ-PUT: 403 не-админу, 409/404, hash/байты новые), гейт
маршрутов расширён каноном, `test_repo_hygiene.py` (2: артефакт beat
не в трекинге, .gitignore покрывает варианты shelve). 16.2 — дрифт-гейт
`konstruktor-seo.drift.test.mjs` переписан под CONSTRUCTOR_PLATFORMS (+1 тест
синхронности: посадочная для каждой поддержанной площадки, страницы
без поддержки запрещены; прежние инварианты 16.1 проверяются динамически
по матрице). R61 — `test_redis_preflight.py` (6: HELLO-NOAUTH фатален
с рецептом; AUTH-без-requirepass фатален; посторонний ResponseError и
недоступность/таймаут НЕ фатальны; успешный PING проходит),
`test_compose_redis_env.py` (2: каждый сервис с CELERY_BROKER_URL/
CELERY_RESULT_BACKEND/REDIS_URL объявляет REDIS_PASSWORD явно — оба
компоуза; redis берёт пароль интерполяцией), `test_celery_conf.py`
(+1: worker_init/beat_init подключены к префлайту, обработник пингует
broker URL). R62 — `test_celery_conf.py` (+2: env переписан на
инъектированный URL, и celery-свойства `conf.broker_url`/
`conf.result_backend` видят пароль; без REDIS_PASSWORD перезапись —
no-op, окружение не трогается), `requirements-test.txt` +jsonschema
(контракты Uzum импортируют его на уровне модуля — дрейф между
лок-файлами ловился только ревью).

## 27. Uzum Seller Open API: BYO-ключ, прод-бета (Коммит 14, 22.12)

Гейт входа выполнен: снята официальная спека (docs/uzum-seller-api.md —
выжимка + docs/uzum-seller-openapi.json — снапшот, sha256
`02c0c6e0…63c78f`, снято 2026-12-22; фикстуры tests/fixtures/uzum/*.json,
derived from schema). Гейт «первый пользовательский seller-токен» СНЯТ:
интеграция строится по спеке, проверяется контракт-тестами и локальным
stub-сервером, живую валидацию делают пользователи на проде со своими
ключами (BYO). Наша задача — сделать это безопасным.

### 27.1 Release-posture: бета, opt-in, kill-switch

- **UZUM_API_ENABLED=False (дефолт) — kill-switch, а не гейт разработки.**
  Выключается мгновенно при инциденте: runtime-кнопка админа (Redis-ключ
  `uzum:api:kill`, 503 UZUM_API_KILLED без рестарта) + env-флаг как
  главный выключатель (404 UZUM_API_DISABLED). Гейт в каждом методе
  клиента и каждого эндпоинта, включая отложенные celery-задачи.
- **UI-бейдж «Бета»**: интеграция проверена контракт-тестами по официальной
  спеке; живые ключи пользователей; ссылка на поддержку с шаблоном тикета
  (время+TZ, метод, URL без ключа, статус, X-Request-Id, shopId).
- **Dry-run по умолчанию.** Live-commit = просмотренный preview +
  `confirm_guards[]` (per-item) + явный consent «понимаю, что цены/остатки
  изменятся в магазине»; consent_at фиксируется на первом live-commit
  (модальное подтверждение в UI). Повторный commit той же джобы — 409
  UZUM_WRITE_STATE (идемпотентность ledger).
- **Консервативные стартовые лимиты** до первых ответов: 1 r/s
  (UZUM_API_RPS_START), 500 чтений/день (UZUM_API_READS_PER_DAY), 200
  write-операций/день (UZUM_API_WRITES_PER_DAY) на пользователя; после
  ответов лимиты адаптируются по заголовкам (ниже). Дефолты НЕ поднимаем
  до Коммита 14.1.
- **Квота до Коммита 9**: stopgap UZUM_FREE_SKU_PER_MONTH=50 через
  export_quota items-дедуп (платформа 'uzum'; item id — детерминированный
  int32-хеш uzum skuId: колонка квоты Integer, skuId Uzum — int64).
- Прод + UZUM_API_ENABLED без ключей шифрования → fail-fast на старте
  HTTP (ensure_production_security, migrate/celery живут — R50).

### 27.2 Credentials и самодиагностика (ключ проверяет сам пользователь)

- `uzum_credentials`: UNIQUE user_id (одна строка на пользователя, ТЗ),
  token_encrypted (MultiFernet mf1: — общий сервис token_vault.py,
  выделен из kaspi_credentials при появлении второго потребителя),
  token_last4 (маска «••••1234»), shops_cache_at, status
  (active|paused|edit_denied|revoked), consent_at, last_used_at.
- `POST /api/uzum-api/credentials` (5/мин): ключ → живой GET /v1/shops →
  200: сохраняем + кэш магазинов; 401 → «заголовок Authorization
  отсутствует/пуст — проверьте ключ»; 403 → «ключ не имеет доступа к
  магазинам». GET — маска+статусы; DELETE — revoke + чистка кэшей.
- `POST /api/uzum-api/diagnostics` (10/мин): shops + stocks(page=0,size=1)
  + products(page=0,size=1) — только чтения; masked-отчёт {shops,
  stocks_ok, products_ok, latency_ms, request_ids} + подсказки 401/403.
- Ключ — ТОЛЬКО заголовок Authorization без Bearer (спека §1): никогда в
  URL/логах/аудите/SSE/тикетах (тесты TokenHygiene).
- **Edit-permission не угадываем**: 403 SKU_UPDATE на live-commit → джоба
  останавливается, ключ → edit_denied, тост «выпустите ключ с разрешением
  в кабинете „Ключи API“». Чтение при edit_denied остаётся доступным.

### 27.3 Клиент: строго по спеке + адаптивные лимиты

Методы (все — по снятой спеке, deprecated GET /v2/fbs/sku/stocks НЕ
используется — контракт-тест): shops (кэш 24 ч), products (page/size
обязательны, пагинация до конца, кэш SKU 1 ч), stocks v3 (кэш 15 мин),
set_prices (POST /v1/product/{shopId}/sendPriceData, SendPriceData),
set_stocks (POST /v2/fbs/sku/stocks, SkuStockUpdateApiRequestDto).

- **Адаптивный token-bucket**: после КАЖДОГО ответа читаем X-RateLimit-
  Remaining / Replenish-Rate / Burst-Capacity / Requested-Tokens /
  Limit-Per-Day / Remaining-Per-Day (описаны в components/headers спеки),
  состояние per-user в Redis (`uzum:api:bucket:{user}`). Пейсинг 1/rate:
  до первых ответов — UZUM_API_RPS_START, после — наблюдаемый
  Replenish-Rate. 429 — пауза до пополнения (<= 3 повторов в wait-режиме
  воркера/диагностики). Дневной бюджет: свой счётчик + наблюдаемый
  Remaining-Per-Day=0 → 429 UZUM_API_DAILY.
- **SSRF-контур**: https-only, whitelist uzum.uz-доменов
  (UZUM_API_BASE_URL), follow_redirects=False, таймаут 10 с, cap ответа
  2 МБ. X-Request-Id (контекст HTTP-запроса или uuid) — в заголовке,
  телеметрии, логах и шаблоне тикета.
- **Breaker 5xx — 30 с per-user** (`uzum:api:cb:{user}`); деградация →
  503 UZUM_API_CB/UNAVAILABLE + честный текст «файловая полоса .xlsm
  работает» (GET /api/export/xlsx/uzum, Коммит 10).
- **Очередь uzum_api, concurrency 1** (worker в обоих compose) — пейсинг
  бакета не рвётся параллельными воркерами; джобы — lease/CAS по образцу
  export_jobs (см. 27.4).

### 27.4 Write-контур: ledger, dry-run, guards, rollback

- **uzum_jobs** (lease/CAS как export_jobs R60): preview → queued (commit)
  → running (claim: attempt+1, lease=now+UZUM_WRITE_LEASE_TTL_SEC) →
  done|failed. Протухший lease перехватывается одним CAS (воркер умер
  после claim); finish — только с текущим attempt: опоздавший воркер не
  закрывает джобу поверх перехвата, событие воронки uzum_write_ok/fail —
  ровно одно, на выигранный finish.
- **uzum_write_ops** (образец kaspi_write_ops): idempotency_key =
  sha256(user, shop, sku/barcode, field, new_value, body-hash, UTC-день);
  дубль → skipped БЕЗ вызова; retry только failed ≤5 с backoff (5 мин ×2);
  ретеншн 180 дней, beat tasks.purge_uzum_ops 03:25; в error — только код
  ошибки и краткий текст, БЕЗ ключа и тел ответов. Аудит ВСЕХ операций,
  включая skipped/blocked.
- **Guards** (границы — из спеки): blocking BAD_PRICE (целые сумы
  1..999999000), BAD_AMOUNT (>=0, int32); non-confirmable BARCODE_MISSING
  / BARCODE_DUPLICATE / BARCODE_FOREIGN (принадлежит магазину ключа) /
  SKU_NOT_FOUND / SKU_PRODUCT_MISMATCH; confirmable PRICE_DEVIATION
  (>UZUM_MAX_PRICE_CHANGE_PCT=30% от текущей цены, per-item confirm_id).
  Edit-permission — не guard: 403 на commit → edit_denied (27.2).
- **Rollback через API возможен**: реверс-джоба (kind=rollback,
  rollback_of) отправляет СТАРЫЕ значения теми же методами с теми же
  guards (отклонение >30% подтверждается и в обратную сторону); старое
  значение неизвестно → честный отказ с инструкцией (refused[]). После
  успешного отката исходные ok-операции получают rolled_back_at.
- Preview: дифф old→new из кэшей клиента (SKU 1 ч / остатки 15 мин),
  commit старые значения НЕ пересчитывает («bypass при commit»).
- Per-user лок SET NX EX 300 на commit/retry (409 UZUM_WRITE_BUSY).

### 27.5 Телеметрия вместо пробы + петля настройки

- `uzum_api_observations`: user_id_hash (sha256+SECRET_KEY, без PII),
  endpoint, status, latency_ms, bucket_snapshot, error_code, request_id;
  ретеншн 90 дней (beat tasks.purge_uzum_observations 03:35).
- Админ-панель «Uzum API» (GET /api/admin/uzum-api): распределение
  401/403/429/5xx, наблюдаемые бакеты, p95 latency, доля edit_denied;
  кнопка kill-switch (POST /api/admin/uzum-api/kill-switch, действие в
  access_logs).
- **Коммит 14.1** (через 2 недели прод-данных): стартовые лимиты и
  батч-размеры корректируются по агрегированной телеметрии — запись
  замеров с датой сюда; до этого консервативные дефолты не поднимаем.
- Feedback-loop: шаблон тикета в UI ошибок (buildFeedbackTicket);
  еженедельный разбор первых 10 тикетов → фиксы/тексты.

### 27.6 Тесты без живого токена (все зелёные)

- **Контракт-тесты** (tests/test_uzum_contract.py): исходящие тела
  set_prices/set_stocks валидируются jsonschema против закоммиченной
  спеки (SendPriceData/NewPriceSku/SkuStockUpdateApiRequestDto/
  RestSellerSkuFbsAmountDto; $ref '#/components/schemas/*' разворачиваются
  резолвером); фикстуры валидны по тем же схемам; факты спеки (auth без
  Bearer, page/size обязательны, v2 GET deprecated, границы цен,
  barcode+amount required); deprecated v2 GET не вызывается.
- **Stub-сервер** (httpx.MockTransport в юнит-тестах и e2e): адаптивный
  бакет, пауза по replenish, дневной бюджет, breaker, деградация, 401/403/
  429/5xx, ноль write при dry-run и диагностике, гигиена ключа.
- **Юнит** (guards/ledger/lease/квота/rollback) + **e2e** (полный флоу на
  TestClient: credentials → диагностика → preview → commit → воркер →
  rollback → kill-switch → админ). jsonschema добавлен в requirements.in
  (лок requirements.txt перегенерирован).
- Живой E2E не требуется: прод-валидация пользователями через
  diagnostics + dry-run + feedback-loop.

### 27.7 Lease TTL: обоснование (замер по образцу §26.4)

UZUM_WRITE_LEASE_TTL_SEC=900 (как EXPORT_LEASE_TTL_SEC). Оценка p99
выполнения write-батча: максимум UZUM_WRITE_MAX_OPS=200 операций = 2
чанка остатков (UZUM_WRITE_STOCK_BATCH=100) + N карточек цен, при
худшем консервативном пейсинге 1 r/s ≈ 200 сетевых слотов ≈ 200 с + паузы
429 (<= 30 с каждая) и ретраи (<= 3 × ожидание пополнения) — верхняя
граница порядка 300–400 с. TTL 900 с покрывает её с запасом > 2×; живой
воркер не теряет lease, heartbeat не нужен. Замер уточняется телеметрией
в Коммите 14.1 (latency_ms по endpoint'ам); при наблюдаемом p99 батча >
600 с — поднимаем TTL, не пейсинг.

### 27.8 Открытые вопросы (не выдумывать — docs/uzum-seller-api.md §10)

Семантика fullPrice/sellPrice (скидки) в спеке не описана — шлём
fullPrice = sellPrice, если не указано иное; часовой пояс *-Per-Day не
указан — считаем по своим UTC-счётчикам до телеметрии; оба пункта
уточняются по тикетам/телеметрии в 14.1.

---

## 28. ТЗ 14.2 «Uzum как обычная площадка: единый флоу, plain-copy»

Зафиксированные решения (одно из двух вариантов редиректа по ТЗ — выбран
первый, зафиксирован здесь):

- **Редирект старых ссылок:** `/uzum-api` (гость и авторизованный) →
  `/products?target=uzum`. Query `?target=<platform>` открывает модалку
  выгрузки с предвыбранной площадкой и очищается сразу (replace) —
  рефреш/шаринг ссылки не переоткрывают мастера. Гость после редиректа
  попадает на общий вход (catch-all гостевого контура).
- **IA:** пункт «Uzum API» удалён из дерева; страница `pages/UzumApiPage.jsx`
  удалена. `UzumApiTokenCard` и `UzumWritePanel` пересобраны как встраиваемые
  блоки (профиль → «Подключения площадок» = новый общий компонент
  `PlatformConnections`; ExportModal → API-режим Uzum). Kaspi и будущие
  API-полосы подключаются в тот же блок без новых меню.
- **Copy:** таблица замен ТЗ 14.2 применена полностью; квота/баланс в UI
  выгрузки не добавлялись (у файловой полосы такого блока нет — отображение
  «как для других площадок» = отсутствию блока; лимиты остаются на сервере,
  ошибки лимитов — человеческим языком через `uzumHumanErrors`).
- **Гейты CI:** `tools/check-uzum-plain-copy.mjs` (запрещённые строки вне
  свёрнутого блока «Детали для поддержки»; X-Request-Id разрешён только в
  `SupportDetailsBlock.jsx`) и `tools/check-dead-routes.mjs` (литерал
  `/uzum-api` — только в редирект-маппинге App.jsx).

---

## 29. ТЗ 14.3 «IA: один раздел Аналитика вместо Дашборд + Аналитика»

Зафиксированные решения:

- **Маршруты:** `/analytics` — единственный раздел; вкладка в URL
  (`?tab=overview` дефолт | `?tab=quality`), переключение без перезагрузки.
  `/dashboard` → redirect `/analytics?tab=overview`; `getHomeRedirect`
  маппит сохранённое `dashboard` туда же, `analytics` добавлен в
  KNOWN_VIEWS (раньше сохранённая аналитика отбрасывалась в «Товары»).
  «Дашборд» удалён из дерева; «Аналитика» активна для обеих вкладок.
- **Вкладки:** обе смонтированы, неактивная скрыта `display:none`
  (`.analytics-tab-hidden`) — сохраняется скролл и состояние данных при
  возврате. «Обзор» = StatsGrid + StatsDashboard + быстрые действия
  (Импорт `/products?import=1`, Выгрузка `/products?export=1`, Конструктор
  `/constructor`), заголовок plain «Что происходит сейчас». «Качество
  каталога» = бывшая страница «Аналитика» без изменений по сути.
- **«Исправить пропуски»:** ведёт в «Товары» — фильтра по gap в «Товарах»
  на момент коммита нет, новый фильтр в этом коммите не добавлялся (ТЗ:
  «если уже есть — сохранить, если нет — не добавлять»).
- **Copy:** описание раздела — «Сводка операций и качество каталога перед
  выгрузкой»; технические термины (compute_fill/FILL_FIELDS) — только в
  коде. Данные и эндпоинты не менялись; админ-funnel остался в админ-панели.
- **Гейт:** tools/check-dead-routes.mjs — правило `dashboard` (литерал
  `/dashboard` только в редирект-маппинге App.jsx).

---

## 30. ТЗ 14.4 «Импорт — мастер в Товарах, не пункт меню»

Зафиксированные решения:

- **Маршруты:** пункт «Импорт» удалён из дерева; `/import` (и сохранённые
  query-варианты) → redirect `/products?import=1`; параметр `import=1`
  открывает мастер поверх списка и очищается сразу (эффект query-параметров
  в App, общий с `target`/`export` из ТЗ 14.2/14.3). `getHomeRedirect`
  маппит сохранённое `import` туда же.
- **Empty-state каталога:** две CTA — «Импортировать каталог» (мастер) и
  «Собрать карточку вручную» (конструктор). Мастер первой миграции
  продолжает авто-показываться (порог 0 товаров) и доступен из «Справки».
- **Мастер (ImportModal):** вкладки «Файл Excel/CSV» (рекомендуемый) |
  «API-ключ» | «YML-фид»; поведение вкладок = существующие флоу (превью →
  коммит, лимиты, те же эндпоинты). Фокус-трап при открытии; Esc — с
  подтверждением при незакоммиченном превью. Мобильная ширина — один
  столбец, вкладки сегмент-контролом.
- **После коммита:** тост «Импортировано N товаров» + переход в список.
  Фильтра «по новому импорту» в «Товарах» нет и в этом коммите он не
  добавлялся. «Незавершённый маппинг» → CTA «Перейти в Маппинг»:
  единственный доступный клиенту сигнал — `getCategoryAnalytics`
  (`mapped_pct === 0` у какой-либо категории); горячая клавиша (K) не
  добавлялась (в приложении нет инфраструктуры хоткеев).
- **Тестовые ключи:** только dev (`utils/importHints.js`,
  `import.meta.env.DEV` + DCE); в проде подсказка «Ключ создаётся в
  кабинете площадки: настройки → API-ключи» + ссылка на /help. Гейт
  `tools/check-no-testkey-in-bundle.mjs` после `vite build` проверяет
  отсутствие test:test / mock_wb_key в собранных assets.
