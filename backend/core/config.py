"""
Конфигурация приложения.

Все секреты и параметры окружения читаются из переменных окружения
и файла .env через pydantic-settings. В коде секретов НЕТ.
"""

import ipaddress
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
    # R54: tri-state. None (не задан в .env) — авто-режим: резолвится
    # на старте HTTP-приложения (ensure_production_security) по схеме
    # публичных адресов: https → true, localhost/LAN → false.
    # Явное true/false всегда перекрывает авто-режим.
    COOKIE_SECURE: bool | None = None
    COOKIE_SAMESITE: str = "lax"

    @field_validator("COOKIE_SECURE", mode="before")
    @classmethod
    def _parse_cookie_secure(cls, v):
        """Пустая строка («COOKIE_SECURE=» без значения в .env) = флаг
        не задан → авто-режим (None). Иначе bool("") валит валидацию
        tri-state поля и роняет весь старт приложения."""
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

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
    # R58 (Redis ACL, бэклог аудита R56 §4.5): пароль Redis. Пусто — без AUTH
    # (dev: 127.0.0.1, компенсировано сетью). В проде обязателен (гейт ниже),
    # инъектируется в REDIS_URL для всех клиентов приложения.
    REDIS_PASSWORD: str = ""

    @property
    def redis_url_with_auth(self) -> str:
        """REDIS_URL с паролем, если REDIS_PASSWORD задан (R58).

        Единая точка для всех клиентов приложения (redis_client, rate_limit,
        cache_service, export/_support, demo_data): URL в конфигах остается
        «чистым», секрет не светится ни в .env-URL, ни в YAML компоуза.
        """
        return _inject_redis_password(self.REDIS_URL, self.REDIS_PASSWORD)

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
    # Лист ожидания паков (Дельта 11.3): подписки в сутки с одного IP —
    # считается каждая попытка (анти-инъекция чужих адресов)
    PUBLIC_WAITLIST_PER_DAY: int = 5
    # Коммит 15.1 (F1): retention подписок листа ожидания в месяцах —
    # политика docs/engineering.md §19 и /privacy п. 4 (≤ 12 мес.). Раньше
    # чистка была только ручной (scripts/purge_waitlist.py); теперь по
    # расписанию celery beat 03:20 MSK (tasks.purge_waitlist), а скрипт
    # и сервис default-ят на это значение (services.waitlist.purge_stale).
    WAITLIST_RETENTION_MONTHS: int = 12
    # Коммит 17: площадки, где битый/дублевый штрихкод — ошибка, а не
    # предупреждение (по умолчанию ПУСТО: все проверки перед выгрузкой —
    # warning, честно: каждая площадка сама решает, что блокирует).
    # Формат — как CORS_ORIGINS: JSON-массив или CSV в .env.
    PLATFORM_BARCODE_STRICT: Annotated[set[str], NoDecode] = set()

    @field_validator("PLATFORM_BARCODE_STRICT", mode="before")
    @classmethod
    def _parse_barcode_strict(cls, v):
        """['ozon'] | 'ozon,kaspi' | '["ozon"]' | '' → set."""
        if isinstance(v, set):
            return v
        if isinstance(v, (list, tuple)):
            return {str(x).strip().lower() for x in v if str(x).strip()}
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return set()
            if v.startswith("["):
                try:
                    parsed = json.loads(v)
                    return (
                        {str(x).strip().lower() for x in parsed if str(x).strip()}
                        if isinstance(parsed, list)
                        else set()
                    )
                except json.JSONDecodeError:
                    return set()
            return {x.strip().lower() for x in v.split(",") if x.strip()}
        return set()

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

    # --- Kaspi Shop API: BYO-token адаптер (Коммит 12) ---
    # Флаг ВЫКЛЮЧЕН по умолчанию: до первых живых партнёрских токенов
    # контур не делает НИ ОДНОГО сетевого вызова (гейт во всех роутах и
    # клиенте). Токен продавца (BYO — bring your own) хранится только
    # зашифрованным (MultiFernet, ключи ниже) и ходит в Kaspi исключительно
    # заголовком X-Auth-Token — никогда в URL/логах/аудите.
    KASPI_API_ENABLED: bool = False
    # Whitelist origin: все запросы клиента идут только на этот хост по https
    # (SSRF-инвариант core/ssrf.py: фиксированный API-хост вне контроля
    # пользователя). Менять можно только на kaspi.kz-домен — не на произвольный.
    KASPI_API_BASE_URL: str = "https://kaspi.kz"
    # Мягкий бюджет вызовов на пользователя в сутки (deficit-токен bucket
    # в Redis). Гайд §8 не публикует лимиты API — до первого живого токена
    # (проба, docs/kaspi-api.md §9) держим консервативный дефолт 500/день.
    KASPI_API_CALLS_PER_DAY: int = 500
    # Шифрование токенов: MultiFernet. KASPI_TOKEN_ENC_KEY — действующий
    # Fernet-ключ (urlsafe base64); KASPI_TOKEN_ENC_KEYS — список через
    # запятую (действующий + предыдущие, для ротации без даунтайма).
    # prod + KASPI_API_ENABLED без ключей = fail-fast (ensure_production_security).
    KASPI_TOKEN_ENC_KEY: str = ""
    KASPI_TOKEN_ENC_KEYS: str = ""
    # Максимальный размер ответа API (гайд §8: лимит не указан — cap из ТЗ)
    KASPI_API_MAX_RESPONSE_BYTES: int = 2 * 1024 * 1024

    # --- Uzum Seller Open API: BYO-ключ, прод-бета (Коммит 14) ---
    # Снапшот официальной спеки — docs/uzum-seller-api.md +
    # docs/uzum-seller-openapi.json (снято 2026-12-22). Интеграция
    # проверяется контракт-тестами и stub-сервером; живую валидацию
    # делают пользователи на проде со своими ключами (BYO).
    # Флаг — kill-switch, а не гейт разработки: выключается мгновенно
    # при инциденте (runtime-кнопка админа + этот env-флаг как главный
    # выключатель). По умолчанию ВЫКЛЮЧЕН: ни одного сетевого вызова.
    UZUM_API_ENABLED: bool = False
    # Base URL из servers спеки (см. docs/uzum-seller-api.md §2); меняется
    # только на uzum.uz-домен (whitelist против SSRF в клиенте).
    UZUM_API_BASE_URL: str = "https://api-seller.uzum.uz/api/seller-openapi"
    # Шифрование ключей: MultiFernet (действующий + ротация), как у Kaspi.
    # prod + UZUM_API_ENABLED без ключей = fail-fast (ensure_production_security).
    UZUM_TOKEN_ENC_KEY: str = ""
    UZUM_TOKEN_ENC_KEYS: str = ""
    # Cap ответа и таймаут (SSRF-контур: https-only, без редиректов)
    UZUM_API_MAX_RESPONSE_BYTES: int = 2 * 1024 * 1024
    UZUM_API_TIMEOUT_SEC: float = 10.0
    # Circuit breaker per-user: 5xx → контур закрыт на N секунд
    UZUM_API_BREAKER_SEC: int = 30
    # Консервативные стартовые лимиты ДО первых ответов (ТЗ 14.1):
    # 1 r/s, 500 чтений/день, 200 write-операций/день на пользователя.
    # После ответов лимиты адаптируются по заголовкам X-RateLimit-*
    # (docs/uzum-seller-api.md §8); корректировка дефолтов — Коммит 14.1
    # по агрегированной телеметрии (не поднимаем до этого).
    UZUM_API_RPS_START: float = 1.0
    UZUM_API_READS_PER_DAY: int = 500
    UZUM_API_WRITES_PER_DAY: int = 200
    # Lease write-джоб (по образцу EXPORT_LEASE_TTL_SEC): TTL обязан быть
    # БОЛЬШЕ p99 выполнения батча (обоснование и замер — docs §27.7).
    UZUM_WRITE_LEASE_TTL_SEC: int = 900
    # Guard: подтверждаемое отклонение цены (>30% от текущей в магазине)
    UZUM_MAX_PRICE_CHANGE_PCT: float = 30.0
    # Максимум операций в одной write-джобе (как MAX_WRITE_PRODUCTS Kaspi)
    UZUM_WRITE_MAX_OPS: int = 200
    # Размер батча POST /v2/fbs/sku/stocks (сколько SKU за один запрос)
    UZUM_WRITE_STOCK_BATCH: int = 100

    # --- Telegram-бот уведомлений (Коммит 15) ---
    # Токен бота из @BotFather. Пусто — уведомления только в журнал
    # (services/notifications.py честно деградирует, бизнес-операции не страдают).
    TG_BOT_TOKEN: str = ""
    # Rate-limit сообщений на чат в час (защита от спама ботами)
    TG_PER_CHAT_PER_HOUR: int = 20

    # --- Безопасность парсинга (Коммит 8, F2: zip-bomb guard) ---
    # Потолок СУММАРНОГО несжатого объёма записей zip-архива XLSX/XLSM.
    # Дефолт 512 МБ — прежняя модульная константа parsers/tables.py, вынесена
    # в конфиг (Коммит 10), чтобы ops мог менять лимит без правки кода.
    XLSX_UNCOMPRESSED_MAX_BYTES: int = 512 * 1024 * 1024

    # --- Личные шаблоны пользователей (R59, находка M1 ревью 21.12) ---
    # Rate-limit 10/мин на загрузку ограничивает СКОРОСТЬ, но не накопление:
    # без квоты аккаунт мог забить диск сотнями файлов по 15 МБ. Лимит на
    # пользователя: MAX_USER_TEMPLATES (штук) и MAX_USER_TEMPLATES_BYTES
    # (суммарный объём файлов). Проверка — ДО записи файла, по index.json +
    # фактическим размерам (записи без файла не считаются — как в листинге);
    # превышение → 400 TEMPLATE_QUOTA_EXCEEDED с деталями {count, bytes,
    # limit}. Удаление шаблона освобождает квоту. Админская полоса общих
    # эталонов этим лимитом НЕ ограничена (другое хранилище и другой risk-
    # профиль: эталоны грузят администраторы).
    MAX_USER_TEMPLATES: int = 50
    MAX_USER_TEMPLATES_BYTES: int = 200 * 1024 * 1024  # 209715200

    # --- Lease зависших running-джоб экспорта (R60, ТЗ 21.1) ---
    # Сколько повторная доставка готова считать running-джобу «у живого
    # воркера»: claim ставит lease_expires_at = now + TTL; по истечении
    # джоба может быть перехвачена одним CAS (см. services/export_jobs.py).
    # TTL обязан быть БОЛЬШЕ p99 генерации (замер — docs/engineering.md
    # §26.4: ~1-2,5 с на 2 000 синтетических товаров, линейно по партии),
    # иначе живой долгой генерации грозит перехват. Heartbeat не нужен,
    # пока TTL с запасом покрывает генерацию; 900 с = 15 мин — порядок
    # величины с запасом >10x даже для партий в десятки тысяч товаров.
    EXPORT_LEASE_TTL_SEC: int = 900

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

        # R54: вне production авто-режим (None) резолвится сразу в False —
        # роутеры и тесты всегда видят bool. В production None сохраняется
        # до ensure_production_security(): только точка входа HTTP-приложения
        # знает, локальный это стенд или публичный домен.
        if self.ENVIRONMENT != "production" and self.COOKIE_SECURE is None:
            self.COOKIE_SECURE = False
        return self


@lru_cache
def _inject_redis_password(url: str, password: str) -> str:
    """Вставить :password@ в redis://-URL, если пароль задан и URL его не содержит.

    Р58 (Redis ACL). Правила:
      - пароль пуст или URL уже содержит «@» (учетные данные есть) — как есть;
      - не-redis:// схема — как есть (инъекция чужих схем не нужна);
      - спецсимволы пароля кодируются (quote) — URL остается валидным.
    """
    if not password or not url:
        return url
    parsed = urlparse(url)
    if parsed.scheme not in ("redis", "rediss") or parsed.username or "@" in (url or ""):
        return url
    from urllib.parse import quote

    auth = f":{quote(str(password), safe='')}"
    return url.replace(f"{parsed.scheme}://", f"{parsed.scheme}://{auth}@", 1)


def get_settings() -> Settings():
    """Singleton настроек."""
    return Settings()


settings = get_settings()


# ---------------------------------------------------------------------------
# R54: локальный стенд или публичный деплой?
# ---------------------------------------------------------------------------
# Инцидент 07.12: локальный docker compose с .env от прода (ENVIRONMENT=
# production, COOKIE_SECURE не задан) — backend падал на старте с
# RuntimeError «требует COOKIE_SECURE=true», фронт показывал «Failed to
# fetch», войти было невозможно. При этом Secure-куки по http://localhost
# в лучшем случае бессмысленны: автоопределение лучше аварийного стопа.

_LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"}


def _host_is_local(host: str | None) -> bool:
    """localhost / loopback / приватная сеть / отсутствующий хост — «локально»."""
    if not host:
        return True
    host = host.strip().lower().rstrip(".")
    if host in _LOCAL_HOSTNAMES:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback
    except ValueError:
        pass
    return host.endswith(".local") or host.endswith(".internal")


def _iter_public_urls(cfg: "Settings"):
    """Все заданные публичные адреса конфига: PUBLIC_URL, CORS_ORIGINS, APP_DOMAIN."""
    yield cfg.PUBLIC_URL
    yield from cfg.CORS_ORIGINS or []
    if cfg.APP_DOMAIN:
        # APP_DOMAIN может быть и «домен», и «https://домен» — нормализуем
        yield cfg.APP_DOMAIN if "://" in cfg.APP_DOMAIN else f"http://{cfg.APP_DOMAIN}"


def is_local_deployment(cfg: "Settings | None" = None) -> bool:
    """Все публичные адреса — локальные (localhost/loopback/приватная сеть)?

    Пустой конфиг (ничего не задано) считается локальным: дефолты настроек
    указывают на localhost. Как только среди адресов есть публичный домен/IP
    или https-схема — деплой считается боевым.
    """
    cfg = cfg if cfg is not None else settings
    for url in _iter_public_urls(cfg):
        if not url:
            continue
        try:
            host = urlparse(str(url)).hostname
        except ValueError:
            continue
        if not _host_is_local(host):
            return False
    return True


def _has_https_public_url(cfg: "Settings") -> bool:
    """Хоть один публичный адрес настроен по https (сайт за HTTPS)."""
    return any(url and urlparse(str(url)).scheme == "https" for url in _iter_public_urls(cfg))


def ensure_production_security(s: "Settings | None" = None) -> None:
    """Fail-fast гейты прода — вызывает ТОЛЬКО точка входа HTTP-приложения.

    R50: раньше оба гейта жили в model_validator Settings и срабатывали
    при любом импорте core.config — первым падал one-shot сервис migrate
    (alembic), блокируя depends_on весь стек: миграции БД и celery-воркеры
    не раздают HTTP, куки и JWT им не нужны, но не могли стартовать из-за
    флагов HTTP-безопасности. Теперь:

      * migrate / celery / CLI — работают с любым .env (миграцию можно
        накатить даже посреди инцидента с конфигом);
      * main.py — гейт ДО приёма трафика.

    R54: гейт COOKIE_SECURE больше не роняет приложение вслепую. Флаг
    стал tri-state (None = авто): если он не задан в .env, значение
    выводится из контекста деплоя и ЛОГИРУЕТСЯ. Аварийный отказ старта
    остался ровно для одного случая — явный COOKIE_SECURE=false при
    ENVIRONMENT=production на публичном https-домене (осознанная
    небезопасная конфигурация, R44/F3).
    """
    cfg = s if s is not None else settings
    if cfg.ENVIRONMENT != "production":
        return
    if cfg.SECRET_KEY == DEV_SECRET_FALLBACK:
        raise RuntimeError(
            "ENVIRONMENT=production, но SECRET_KEY (или JWT_SECRET) не задан. "
            "Укажите SECRET_KEY в .env или переменной окружения."
        )

    # R58 (Redis ACL, бэклог аудита R56 §4.5): прод-Redis без пароля —
    # компрометация любого соседнего контейнера внутренней сети даёт полный
    # доступ к брокеру (подмена/кража задач), jti-блэклисту и счётчикам
    # rate-limit. Требуем ACL-пароль наравне с остальными секретами.
    if not cfg.REDIS_PASSWORD:
        raise RuntimeError(
            "ENVIRONMENT=production, но REDIS_PASSWORD не задан — Redis работает "
            "без ACL. Сгенерируйте пароль (например, python -c "
            '"import secrets; print(secrets.token_hex(16))"), укажите его '
            "в .env и перезапустите стек: docker compose up -d (redis поднимется "
            "с --requirepass)."
        )

    # Коммит 12: прод с включённым Kaspi API и без ключей шифрования токенов
    # — fail-fast. Токены продавцов нельзя хранить открытым текстом, а без
    # KASPI_TOKEN_ENC_KEY/KASPI_TOKEN_ENC_KEYS контур их и не примет: гейт
    # здесь, чтобы невключённый флаг не мешал деплою остального стека.
    if cfg.KASPI_API_ENABLED and not (cfg.KASPI_TOKEN_ENC_KEY or cfg.KASPI_TOKEN_ENC_KEYS):
        raise RuntimeError(
            "ENVIRONMENT=production с KASPI_API_ENABLED=true, но не заданы "
            "KASPI_TOKEN_ENC_KEY/KASPI_TOKEN_ENC_KEYS — токены продавцов Kaspi "
            "нельзя хранить без шифрования. Сгенерируйте ключ: "
            'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" '
            "и задайте KASPI_TOKEN_ENC_KEY в .env (старые ключи — в "
            "KASPI_TOKEN_ENC_KEYS через запятую), либо выключите KASPI_API_ENABLED."
        )

    # Коммит 14: тот же fail-fast для ключей Uzum Seller Open API — гейт
    # только на старте HTTP (migrate/celery живут, см. R50 выше)
    if cfg.UZUM_API_ENABLED and not (cfg.UZUM_TOKEN_ENC_KEY or cfg.UZUM_TOKEN_ENC_KEYS):
        raise RuntimeError(
            "ENVIRONMENT=production с UZUM_API_ENABLED=true, но не заданы "
            "UZUM_TOKEN_ENC_KEY/UZUM_TOKEN_ENC_KEYS — ключи продавцов Uzum "
            "нельзя хранить без шифрования. Сгенерируйте ключ: "
            'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" '
            "и задайте UZUM_TOKEN_ENC_KEY в .env (старые ключи — в "
            "UZUM_TOKEN_ENC_KEYS через запятую), либо выключите UZUM_API_ENABLED."
        )

    local = is_local_deployment(cfg)

    if cfg.COOKIE_SECURE is None:
        # Авто-режим (R54): флага нет в .env — выводим из контекста.
        if _has_https_public_url(cfg):
            cfg.COOKIE_SECURE = True
            logger.info(
                "COOKIE_SECURE не задан: включён АВТОМАТИЧЕСКИ — среди "
                "PUBLIC_URL/CORS_ORIGINS есть https-адрес (сайт за HTTPS)."
            )
        elif local:
            cfg.COOKIE_SECURE = False
            logger.warning(
                "⚠️ ENVIRONMENT=production на локальном стенде (все адреса — "
                "localhost/приватные): COOKIE_SECURE выключен автоматически "
                "(Secure-куки не работают по http://localhost — иначе вход "
                "станет невозможен). Для боевого деплоя за HTTPS задайте "
                "COOKIE_SECURE=true и публичный домен в PUBLIC_URL."
            )
        else:
            cfg.COOKIE_SECURE = False
            # Дельта 11.2 (L1): предупреждение называет точные переменные —
            # «кривой» prod-.env с http-адресами не должен проходить молча.
            logger.warning(
                "⚠️ COOKIE_SECURE не задан, публичный домен работает по http "
                "(без HTTPS): кука уходит без флага Secure. Прод-деплой "
                "требует https в PUBLIC_URL/CORS_ORIGINS или явный "
                "COOKIE_SECURE=true — включите HTTPS (deploy/https, "
                "setup-https.sh, чек-лист — HTTPS-GO-LIVE-CHECKLIST.md)."
            )
        return

    # Явное значение в .env — уважаем, но проверяем против контекста.
    if cfg.COOKIE_SECURE is False and not local:
        if _has_https_public_url(cfg):
            # R44 (F3): прод за HTTPS с осознанно выключенным Secure-флагом —
            # кука уезжает на http-запросах до редиректа 301. Именно этот
            # случай гейтился с самого R44.
            raise RuntimeError(
                "ENVIRONMENT=production с явным COOKIE_SECURE=false при "
                "https-домене: кука без флага Secure отправляется и по http "
                "до редиректа. Уберите флаг (включится авто-режим) или "
                "задайте COOKIE_SECURE=true."
            )
        # Публичный домен без HTTPS: false — единственное рабочее значение
        # (Secure-куки по http браузер отвергнет), предупреждаем и пускаем.
        # Дельта 11.2 (L1): в тексте — точные переменные для чек-листа деплоя.
        logger.warning(
            "⚠️ COOKIE_SECURE=false при ENVIRONMENT=production и публичном "
            "домене без HTTPS: кука уходит без флага Secure. Прод-деплой "
            "требует https в PUBLIC_URL/CORS_ORIGINS и COOKIE_SECURE=true — "
            "включите HTTPS (deploy/https, setup-https.sh) и переведите "
            "куки на Secure."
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
