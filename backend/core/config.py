"""
Конфигурация приложения.

Все секреты и параметры окружения читаются из переменных окружения
и файла .env через pydantic-settings. В коде секретов НЕТ.
"""

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

logger = logging.getLogger(__name__)

# Заглушка ТОЛЬКО для разработки. В production с ней запуск невозможен.
DEV_SECRET_FALLBACK = "dev-only-insecure-key-change-me"

# Маркер-плейсхолдер из .env.example. Скопированный «как есть» файл .env.example
# не должен молча становиться рабочей конфигурацией (R-35 из код-ревью):
# раньше JWT_SECRET=CHANGE_ME__… проходил все проверки — значение не равно
# DEV_SECRET_FALLBACK, и прод поднимался с плейсхолдером в качестве секрета.
PLACEHOLDER_MARK = "CHANGE_ME"


class Settings(BaseSettings):
    """Настройки приложения. Приоритет: env-переменные > .env > дефолты.
    Все поля в UPPERCASE, чтобы совпадать с .env и обращениями в коде."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),  # ищем в backend/ и в корне проекта
        env_file_encoding="utf-8",
        case_sensitive=False,  # для env-чтения регистр не важен
        extra="ignore",  # игнорируем лишние переменные из .env
    )

    # --- Окружение ---
    ENVIRONMENT: str = "development"  # development | production

    # --- Куки аутентификации ---
    # Secure-флаг: включать ТОЛЬКО после настройки HTTPS (иначе браузер не примет куку по HTTP)
    COOKIE_SECURE: bool = False
    COOKIE_SAMESITE: str = "lax"

    # --- Безопасность (секреты) ---
    SECRET_KEY: str = DEV_SECRET_FALLBACK
    JWT_SECRET: str = ""  # алиас для совместимости с .env.example и docker-compose.prod.yml
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 часа

    # --- База данных ---
    DATABASE_URL: str = ""  # пусто -> sqlite-fallback для разработки
    POSTGRES_USER: str = "migrator_user"
    POSTGRES_PASSWORD: str = ""
    POSTGRES_DB: str = "marketplace_migrator"
    # R-35 (В-10 ревью): бюджет соединений. Раньше каждый из двух движков
    # держал 10+20: до 60 соединений на процесс, 3 uvicorn-воркера в проде
    # + celery-воркеры → гарантированное исчерпание max_connections=100.
    # Дефолты ужаты (бюджет — комментарий в database/session.py).
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10

    # --- Логирование ---
    # R-35 (В-12): уровень для configure_logging() (core/logging_config.py)
    LOG_LEVEL: str = "INFO"

    # --- Redis (Celery + rate-limit) ---
    REDIS_URL: str = "redis://redis:6379/0"

    # --- Email (SMTP) ---
    SMTP_ENABLED: bool = False
    EMAIL_VERIFICATION_REQUIRED: bool = False
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = ""
    SMTP_FROM_NAME: str = "Marketplace Migrator"
    SMTP_TLS: bool = True

    # --- Базовый URL для ссылок в письмах и статики ---
    PUBLIC_URL: str = "http://localhost:5173"

    # --- Домен ---
    APP_DOMAIN: str = ""

    # --- CORS (all-eating: JSON-массив или CSV) ---
    CORS_ORIGINS: Annotated[list[str], NoDecode] = []

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_cors(cls, v):
        """Принимает:
        - Python list (из тестов)
        - JSON-массив: '["https://a.ru","http://b.ru"]'
        - CSV-строку: 'https://a.ru,http://b.ru'
        - пустую строку → []
        """
        if isinstance(v, list):
            return v
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return []
            if v.startswith("["):
                try:
                    parsed = json.loads(v)
                    return parsed if isinstance(parsed, list) else []
                except json.JSONDecodeError:
                    return []
            return [x.strip() for x in v.split(",") if x.strip()]
        return []

    # --- Sentry (опционально) ---
    SENTRY_DSN: str = ""
    SENTRY_ENVIRONMENT: str = "development"
    SENTRY_RELEASE: str = "local"

    # --- Ключи маркетплейсов (серверный fallback для загрузки спеков) ---
    OZON_CLIENT_ID: str = ""
    OZON_API_KEY: str = ""

    # --- Шифрование чувствительных данных ---
    FERNET_KEY: str = ""

    # --- Админ-бутстрап (опционально) ---
    ADMIN_USERNAME: str = ""
    ADMIN_EMAIL: str = ""
    ADMIN_PASSWORD: str = ""

    # --- Публичный превью-контур (Коммит 2) ---
    # Анонимный «попробовать до регистрации»: загрузка файла ≤50 строк,
    # превью миграции без записи в БД, claim — перенос в аккаунт после
    # регистрации. Полное описание: docs/engineering.md, services/public_preview.py.
    PUBLIC_DEMO_ENABLED: bool = True
    PUBLIC_MAX_FILE_SIZE_MB: int = 5
    PUBLIC_MAX_ROWS: int = 50
    PUBLIC_TTL_HOURS: int = 24
    PUBLIC_PAYLOAD_MAX_BYTES: int = 1_500_000
    PUBLIC_UPLOAD_PER_DAY: int = 5
    PUBLIC_FREE_SKU: int = 10
    # Тизер пакетов для гейта (JSON-строка — как CORS_ORIGINS, чтобы .env
    # не требовал кавычек и экранирования)
    PUBLIC_PACKS_TEASER: str = (
        '[{"sku": 100, "price_rub": 990}, {"sku": 500, "price_rub": 2490},'
        ' {"sku": 2000, "price_rub": 6990}]'
    )

    # --- Uzum Market (Коммит 10: пятая рабочая площадка) ---
    # Площадка живёт на официальном .xlsm-шаблоне Uzum (эталон в
    # static/templates/uzum_official.xlsm). Импорт RU-каталога → нормализация →
    # маппинг категорий → валидация по спекам Uzum → готовый файл для кабинета.
    # Флаг выключает uzum в селекторах цели и экспорте (parse-источник остаётся).
    UZUM_ENABLED: bool = True
    # Бесплатный лимит выгрузки на uzum: уникальных SKU (пар товар+площадка)
    # на пользователя в календарный месяц. Превышение — 403 QUOTA_EXCEEDED.
    # Списание — при успешной выгрузке; повторная выгрузка того же товара
    # в том же месяце не списывает (дедуп в export_quota_items).
    UZUM_FREE_SKU_PER_MONTH: int = 50

    # --- Kaspi: файловая полоса (Коммит 11) ---
    # Тот же бесплатный лимит, та же механика export_quota (платформа
    # 'kaspi' — измерение агрегата уже есть, миграций не нужно).
    KASPI_FREE_SKU_PER_MONTH: int = 50
    # Пороги матчинга наших товаров к карточкам снапшота каталога Kaspi:
    # auto — привязываем молча, review — продавец подтверждает, ниже —
    # «совпадения нет, карточку создайте в кабинете» (гайд §6: дубли
    # привязываются автоматически — guard защищает от ложных привязок).
    KASPI_MATCH_AUTO_THRESHOLD: float = 0.85
    KASPI_MATCH_REVIEW_THRESHOLD: float = 0.60

    # --- Безопасность парсинга (Коммит 8, F2: zip-bomb guard) ---
    # Потолок СУММАРНОГО несжатого объёма записей zip-архива XLSX/XLSM.
    # Дефолт 512 МБ — прежняя модульная константа parsers/tables.py, вынесена
    # в конфиг (Коммит 10), чтобы ops мог менять лимит без правки кода.
    XLSX_UNCOMPRESSED_MAX_BYTES: int = 512 * 1024 * 1024

    # --- Пути ---
    BASE_DIR: Path = Path(__file__).resolve().parent.parent

    @property
    def photos_dir(self) -> Path:
        return self.BASE_DIR / "photos"

    @property
    def media_dir(self) -> Path:
        return self.BASE_DIR / "media"

    @property
    def data_dir(self) -> Path:
        return self.BASE_DIR / "data"

    @property
    def resolved_database_url(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        return f"sqlite:///{self.BASE_DIR / 'migrator.db'}"

    @model_validator(mode="after")
    def _ensure_secret_is_set(self) -> "Settings":
        """Унифицируем SECRET_KEY и JWT_SECRET; проверяем секреты (R-35)."""
        if self.SECRET_KEY == DEV_SECRET_FALLBACK and self.JWT_SECRET:
            self.SECRET_KEY = self.JWT_SECRET

        # 1) Плейсхолдеры CHANGE_ME из .env.example — сам маркер независимо
        #    от того, в каком из полей он оказался
        with_placeholder = [
            name
            for name, value in (
                ("SECRET_KEY", self.SECRET_KEY),
                ("JWT_SECRET", self.JWT_SECRET),
                ("DATABASE_URL", self.DATABASE_URL),
                ("ADMIN_PASSWORD", self.ADMIN_PASSWORD),
            )
            if PLACEHOLDER_MARK in (value or "")
        ]
        if with_placeholder:
            msg = (
                "Обнаружены ненастоящие значения из .env.example (CHANGE_ME): "
                + ", ".join(with_placeholder)
                + '. Сгенерируйте реальные: python -c "import secrets; print(secrets.token_hex(32))"'
            )
            if self.ENVIRONMENT == "production":
                raise ValueError(msg)
            logger.warning(msg)

        # Пояснение: проверка "production + плейсхолдеры" остаётся здесь
        # (а не в ensure_production_security), потому что с CHANGE_ME не
        # работает ни один процесс — включая коннект alembic к БД по
        # DATABASE_URL; гейтить это нужно на входе везде.

        # 2) Подсказка на типовую ошибку compose: БД создаётся с POSTGRES_PASSWORD,
        #    а бэкенд подключается по паролю из DATABASE_URL — при рассинхроне
        #    подключение падает на runtime невнятной ошибкой аутентификации
        if self.DATABASE_URL and self.POSTGRES_PASSWORD:
            db_password = urlparse(self.DATABASE_URL).password or ""
            if db_password and db_password != self.POSTGRES_PASSWORD:
                logger.warning(
                    "Пароль в DATABASE_URL не совпадает с POSTGRES_PASSWORD — "
                    "подключение к БД, создаваемой docker compose, завершится "
                    "ошибкой аутентификации."
                )

        # R44 → R50: гейты "прод без SECRET_KEY" и "прод без COOKIE_SECURE"
        # переехали из model_validator в ensure_production_security():
        # Settings импортируют ВСЕ процессы (alembic-миграции, celery-воркеры,
        # CLI-скрипты), а куки и JWT-подпись — прерогатива HTTP-приложения.
        # Гейт в конструкторе блокировал миграции БД при кривом .env и
        # усугублял аварию (нельзя накатить фикс-миграцию). Теперь fail-fast
        # происходит только при старте main.py.
        if self.SECRET_KEY == DEV_SECRET_FALLBACK:
            logger.warning("⚠️ Используется DEV-значение SECRET_KEY. Задайте SECRET_KEY в .env!")
        return self


@lru_cache
def get_settings() -> Settings:
    """Singleton настроек."""
    return Settings()


settings = get_settings()


def ensure_production_security(s: "Settings | None" = None) -> None:
    """Fail-fast гейты прода — вызывает ТОЛЬКО точка входа HTTP-приложения.

    R50: раньше оба гейта жили в model_validator Settings и срабатывали
    при любом импорте core.config — первым падал one-shot сервис migrate
    (alembic), блокируя depends_on весь стек: миграции БД и celery-воркеры
    не раздают HTTP, куки и JWT им не нужны, но не могли стартовать из-за
    флагов HTTP-безопасности. Теперь:

      * migrate / celery / CLI — работают с любым .env (миграцию можно
        накатить даже посреди инцидента с конфигом);
      * main.py — fail-fast ДО приёма трафика: прод без секретов и без
        Secure-кук не стартует (R44/F3, чеклист HTTPS-GO-LIVE).
    """
    cfg = s if s is not None else settings
    if cfg.ENVIRONMENT != "production":
        return
    if cfg.SECRET_KEY == DEV_SECRET_FALLBACK:
        raise RuntimeError(
            "ENVIRONMENT=production, но SECRET_KEY (или JWT_SECRET) не задан. "
            "Укажите SECRET_KEY в .env или переменной окружения."
        )
    # R44 (F3 ревью): прод работает за HTTPS (deploy/https) — кука без
    # Secure уезжает на http-запросах до редиректа 301. Fail-fast, чтобы
    # забытый .env-флаг не разворачивался молча.
    if not cfg.COOKIE_SECURE:
        raise RuntimeError(
            "ENVIRONMENT=production требует COOKIE_SECURE=true: сайт работает "
            "за HTTPS, кука без флага Secure отправляется и по http до "
            "редиректа. Добавьте COOKIE_SECURE=true в .env."
        )


def ensure_data_dirs() -> None:
    """Создать каталоги данных (photos/media/data) к старту приложения.

    R43: раньше mkdir выполнялся на уровне МОДУЛЯ core.config — то есть при
    любом импорте, включая alembic/env.py в one-shot сервисе migrate.
    На Linux-стенде с docker-compose.yml (bind-mount ./backend:/app,
    каталог на хосте принадлежит root) контейнер после R29 работает от
    non-root `app` → `mkdir /app/photos` падал PermissionError: [Errno 13],
    миграции не накатывались, backend ждал service_completed_successfully
    и весь стек не поднимался (локально на Docker Desktop bind-mount не
    энфорсит Unix-права, поэтому баг воспроизводился только на сервере).

    Теперь: импорт конфига свободен от побочных эффектов (ФС не трогаем —
    alembic для миграций каталоги вообще не нужны), а каталоги создаёт
    стартующий процесс приложения (main.py). Права на bind-mount готовит
    стартовый сервис volumes_fix (docker-compose.yml, R43).
    """
    for d in (settings.photos_dir, settings.media_dir, settings.data_dir):
        d.mkdir(parents=True, exist_ok=True)


# --- Обратная совместимость ---
BASE_DIR = settings.BASE_DIR
PHOTOS_DIR = settings.photos_dir
MEDIA_DIR = settings.media_dir
DATA_DIR = settings.data_dir
SECRET_KEY = settings.SECRET_KEY
ALGORITHM = settings.JWT_ALGORITHM
ACCESS_TOKEN_EXPIRE_MINUTES = settings.ACCESS_TOKEN_EXPIRE_MINUTES
DATABASE_URL = settings.resolved_database_url
