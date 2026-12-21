"""Конфигурация E2E-тестов бекенда (полное приложение на SQLite).

Запуск:

    cd backend && python -m pytest tests/e2e   # только E2E
    cd backend && make test-e2e                # то же через Makefile
    cd backend && python -m pytest             # всё вместе (юнит + E2E)

Чем отличается от юнит-тестов (tests/):
  - поднимается НАСТОЯЩЕЕ приложение main.app через TestClient;
  - БД — файл SQLite во временном каталоге (движок database.session уже
    умеет sqlite+aiosqlite, см. requirements.txt: «локальная разработка
    без Postgres»); таблицы создаёт Base.metadata.create_all — в тестах
    это допустимо, схему прода по-прежнему ведёт только Alembic;
  - Redis не нужен: ban-check/jti-блэклист подменяются заглушками
    (в проде они fail-open, здесь — то же самое, только быстро и тихо),
    rate-limiter выключается штатным флагом Limiter.enabled;
  - Celery-задачи миграции выполняются синхронно через task.apply()
    (eager) — проверяется та же бизнес-логика, что у воркера;
  - эталонные шаблоны площадок пишутся во временный каталог
    (OZON_TEMPLATES_DIR), репозиторий не загрязняется.

Почему это работает при смешанном запуске «python -m pytest» без
аргументов: каталог e2e стоит в коллекции ПЕРВЫМ (алфавит), этот conftest
успевает выставить DATABASE_URL=sqlite ДО первого импорта приложения;
стартовый админ создаётся фикстурой _create_schema ПОСЛЕ create_all —
bootstrap_initial_admin при import main в такой конфигурации сработал бы
раньше создания таблиц и молча пропустил бы админа.
"""

import io
import os
import sys
import tempfile
from pathlib import Path

# --- Окружение выставляем ДО импорта любых модулей приложения -------------
# (родительский tests/conftest.py уже задал sqlite-URL для юнит-тестов — здесь
# он осознанно переопределяется на файл SQLite для этого процесса pytest)

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# Round 39b: без хардкода /tmp (на Windows Path("/tmp/…") резолвится в C:\tmp\…,
# создание каталога в корне диска может требовать прав администратора) —
# по умолчанию системный temp-каталог: /tmp на Linux/macOS, %TEMP% на Windows.
# Переопределяется переменной E2E_TMP_DIR.
_E2E_TMP = Path(
    os.environ.get("E2E_TMP_DIR", str(Path(tempfile.gettempdir()) / "mm-e2e"))
).resolve()
_E2E_TMP.mkdir(parents=True, exist_ok=True)

DB_PATH = _E2E_TMP / "mm_e2e.db"
TEMPLATES_PATH = _E2E_TMP / "templates"

os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH}"
os.environ["SECRET_KEY"] = "e2e-secret-key-not-for-production"
os.environ["ENVIRONMENT"] = "test"
# Эталонные шаблоны площадок — во временный каталог, не в /app/templates
os.environ["OZON_TEMPLATES_DIR"] = str(TEMPLATES_PATH)
# R58: личные шаблоны пользователей — рядом с эталонами (общий tmp-корень),
# но отдельным деревом users/. Дерево чистится тестами своего модуля.
os.environ["USER_TEMPLATES_DIR"] = str(TEMPLATES_PATH.parent / "users")
# Стартовый админ (main.bootstrap_initial_admin создаёт его при импорте) —
# так в тестах есть администратор без ручной правки роли в БД
os.environ["ADMIN_USERNAME"] = "e2e-admin"
os.environ["ADMIN_EMAIL"] = "e2e-admin@example.com"
os.environ["ADMIN_PASSWORD"] = "e2e-admin-pass-123"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from database.models import Base, PlatformCategorySpec  # noqa: E402
from database.session import SessionLocal, engine  # noqa: E402


# --- Схема БД и стартовый админ (один раз на сессию, до первого запроса) ------
@pytest.fixture(scope="session", autouse=True)
def _create_schema():
    """Создаёт схему и стартового админа.

    Админ — напрямую, а не через bootstrap_initial_admin(): тот срабатывает
    при import main, а в СМЕШАННОМ запуске (python -m pytest без аргументов)
    юнит-модули импортируют приложение ещё во время collection — до того,
    как эта фикстура создаст таблицы, и bootstrap молча пропустил бы админа.
    """
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    from core.auth import get_password_hash
    from database.models import User

    with SessionLocal() as db:
        if not db.query(User).filter(User.username == "e2e-admin").first():
            db.add(
                User(
                    email="e2e-admin@example.com",
                    username="e2e-admin",
                    hashed_password=get_password_hash("e2e-admin-pass-123"),
                    role="admin",
                    is_active=True,
                )
            )
            db.commit()
    yield


# --- Отключение внешних зависимостей: Redis/ban/rate-limit ------------------
@pytest.fixture(autouse=True)
def _no_redis_no_rate_limit(monkeypatch):
    import core.rate_limit as rate_limit
    import main as main_module
    from core.rate_limit import limiter

    # ban-check middleware: баны не срабатывают (в проде при недоступном
    # Redis это fail-open — поведение то же, но без попыток коннекта)
    monkeypatch.setattr(main_module, "is_banned", lambda identifier: False)
    # jti-блэклист logout: тесты logout идут со своей заглушкой
    monkeypatch.setattr(rate_limit, "is_token_revoked", lambda jti: False)
    # SlowAPI: лимиты не работают без хранилища — штатный флаг Limiter
    monkeypatch.setattr(limiter, "enabled", False)


@pytest.fixture(autouse=True)
def _clean_cookie_jar(client):
    """Чистит куки клиента перед каждым тестом.

    TestClient хранит куки между запросами: access_token от логина в одном
    тесте «удостоверял» бы анонимные запросы в следующем. Тесты всегда
    ходят с явным Bearer-заголовком, куки — только предмет проверок логина.
    """
    client.cookies.clear()
    yield
    client.cookies.clear()


@pytest.fixture(autouse=True)
def _eager_celery_migrate(monkeypatch):
    """Миграция без брокера: .delay() выполняет задачу синхронно (task.apply).

    Прод: роутер кладёт задачу в очередь Celery, воркер выполняет её.
    E2E: та же задача выполняется в процессе теста — проверяется та же
    бизнес-логика (repo/спеки/дефолты/логи), только без брокера.
    """
    from routers import migrate_router
    from tasks import migrate_batch_task, migrate_product_task

    monkeypatch.setattr(
        migrate_router,
        "migrate_product_task",
        type(
            "EagerTask",
            (),
            {"delay": staticmethod(lambda *a, **kw: migrate_product_task.apply(args=a, kwargs=kw))},
        ),
    )
    monkeypatch.setattr(
        migrate_router,
        "migrate_batch_task",
        type(
            "EagerTask",
            (),
            {"delay": staticmethod(lambda *a, **kw: migrate_batch_task.apply(args=a, kwargs=kw))},
        ),
    )


@pytest.fixture(scope="session")
def client() -> TestClient:
    import main

    return TestClient(main.app)


# --- Хелперы: ответы ----------------------------------------------------------


def err_message(response) -> str:
    """Текст ошибки из ответа.

    Централизованный обработчик (core/error_handler.py) переупаковывает
    HTTPException в конверт {"success": false, "error": {"message": ...}} —
    тесты читают сообщение через этот хелпер, чтобы не зависеть от конверта.
    """
    try:
        body = response.json()
    except ValueError:
        return response.text
    if isinstance(body.get("error"), dict):
        return str(body["error"].get("message", ""))
    return str(body.get("detail", body))


# --- Хелперы: пользователи ---------------------------------------------------


def register_user(client: TestClient, username: str, password: str = "pass-123456"):
    """POST /api/auth/register → ответ регистрации."""
    return client.post(
        "/api/auth/register",
        json={
            "email": f"{username}@e2e.io",
            "username": username,
            "password": password,
            "consent": True,
        },
    )


def login_headers(client: TestClient, username: str, password: str = "pass-123456") -> dict:
    """Регистрирует (если нужно) пользователя, логинит, возвращает Bearer-заголовки."""
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, f"login({username}) != 200: {r.status_code} {r.text}"
    token = r.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def admin_headers(client: TestClient) -> dict:
    """Стартовый админ из ADMIN_* (создан bootstrap_initial_admin при импорте main)."""
    return login_headers(client, "e2e-admin", "e2e-admin-pass-123")


@pytest.fixture()
def user_headers(client: TestClient) -> dict:
    """Свежий обычный пользователь (каждый тест получает своего — изоляция данных)."""
    import uuid

    username = f"e2e-user-{uuid.uuid4().hex[:8]}"
    r = register_user(client, username)
    assert r.status_code == 201, r.text
    return login_headers(client, username)


# --- Хелперы: спеки и файлы импорта ------------------------------------------


def seed_specs(platform: str, categories: list[dict], user_id: int = None) -> None:
    """Записывает спеки площадки в БД — то, что в проде делает refresh_specs_task
    (загрузка с API площадки в сетевом доступе тестам недоступна).

    Формат элемента: {"category_id", "category_name", "spec"{, "parent_category_id"}}.
    Идемпотентно: существующая пара (platform, category_id) перезаписывается
    (UNIQUE-констрейнт не должен ронять повторный посев в другой сессии).
    """
    with SessionLocal() as db:
        for c in categories:
            db.query(PlatformCategorySpec).filter(
                PlatformCategorySpec.platform == platform,
                PlatformCategorySpec.category_id == c["category_id"],
            ).delete(synchronize_session=False)
            db.add(
                PlatformCategorySpec(
                    user_id=user_id,
                    platform=platform,
                    category_id=c["category_id"],
                    category_name=c["category_name"],
                    parent_category_id=c.get("parent_category_id"),
                    spec=c.get("spec") or {},
                )
            )
        db.commit()
    # инвариант кэша имён в воркере миграции (tasks/matching/_cache.py):
    # после посева кэш обязан быть пустым, иначе возьмёт устаревший снимок
    from tasks.matching import _cache as spec_cache

    spec_cache._spec_cache_invalidate()


def make_ozon_import_xlsx(rows: list[dict]) -> bytes:
    """Мини-файл импорта Ozon: заголовки как в шаблоне /api/templates/ozon.

    Колонки «Артикул» и «Название товара» обязательны для парсера
    (parsers/ozon.py), остальные подставляются по алиасам.
    """
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Шаблон"
    ws.append(
        [
            "Артикул",
            "Название товара",
            "Цена",
            "Категория",
            "Бренд",
            "Вес в упаковке, г",
            "Ссылка на главное фото",
        ]
    )
    for row in rows:
        ws.append(
            [
                row.get("sku", ""),
                row.get("name", ""),
                row.get("price", 0),
                row.get("category", "Не указана"),
                row.get("brand", ""),
                row.get("weight", None),
                row.get("photo", ""),
            ]
        )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_template_xlsx(header: list[str], row: list) -> bytes:
    """Простой XLSX с одной строкой заголовков и одной строкой данных
    (для загрузки эталонного шаблона площадки админом)."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(header)
    ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --- Хелперы: миграция и экспорт ---------------------------------------------


def migrate_product(client: TestClient, headers: dict, product_id: int, platform: str, **edited):
    """POST /api/migrate/{id} (задача выполняется eagerly)."""
    return client.post(
        f"/api/migrate/{product_id}",
        json={"platform": platform, "edited_data": edited or None},
        headers=headers,
    )


def migrate_batch(client: TestClient, headers: dict, product_ids: list[int], platform: str):
    """POST /api/migrate/batch (задача выполняется eagerly)."""
    return client.post(
        "/api/migrate/batch",
        json={"product_ids": product_ids, "platform": platform},
        headers=headers,
    )


def get_product(client: TestClient, headers: dict, product_id: int) -> dict:
    r = client.get(f"/api/products/{product_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()
