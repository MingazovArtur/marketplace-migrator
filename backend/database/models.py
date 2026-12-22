"""
Модели базы данных SQLAlchemy
"""

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import declarative_base, relationship

from core.time import utcnow

# P-1 (неделя 3): денежные поля хранятся как NUMERIC(12,2).
# FLOAT двоичный — цены типа 19.99 копятся с ошибкой (sum → 199.89999999999998).
# 12,2 покрывает суммы до 9 999 999 999.99 ₽; БД считает/суммирует точно.
MONEY = Numeric(12, 2)

Base = declarative_base()


class User(Base):
    """Модель пользователя"""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    username = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    is_active = Column(Boolean, default=True)
    role = Column(String, default="user", nullable=False)  # "user" или "admin"
    # письмо о завершении пакетной миграции
    notify_batch_done = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=utcnow)
    # когда подтвердил email (R35: перенесено к хвосту класса — поле
    # появилось позже базовых, держим в порядке «базовые → добавленные»)
    email_verified_at = Column(DateTime, nullable=True)

    # Постмортем ревью 03.12, В-1: версия сессий пользователя. Кладётся в
    # access-JWT (claim "ver") при логине, сверяется в get_current_user.
    # Инкремент при смене пароля мгновенно убивает ВСЕ ранее выданные
    # токены (иначе украденный access-JWT живёт до 24 часов после сброса).
    token_version = Column(Integer, nullable=False, default=0, server_default=text("0"))

    products = relationship("Product", back_populates="owner")


class AccessLog(Base):
    """Журнал доступа: кто, когда, с какого IP (152-ФЗ / безопасность)."""

    __tablename__ = "access_logs"

    id = Column(Integer, primary_key=True, index=True)
    # Без FK на users.id — осознанно (R35): журнал доступа должен переживать
    # удаление пользователя (аудит 152-ФЗ), иначе onDelete б пересёк историю.
    user_id = Column(Integer, nullable=True, index=True)
    username = Column(String(100), nullable=True)
    action = Column(
        String(50), nullable=False
    )  # register | consent_accepted | login_success | login_failed | logout
    ip = Column(String(64), nullable=True)
    user_agent = Column(String(512), nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class Category(Base):
    """Справочник категорий маркетплейсов"""

    __tablename__ = "categories"

    id = Column(Integer, primary_key=True, index=True)
    platform = Column(String, nullable=False)
    category_id = Column(String, nullable=False)
    name = Column(String, nullable=False)
    parent_id = Column(String, nullable=True)
    full_path = Column(String, nullable=True)
    level = Column(Integer, default=0)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (Index("idx_platform_category", "platform", "category_id"),)


class CategoryMapping(Base):
    """Маппинг категорий между площадками"""

    __tablename__ = "category_mappings"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    source_platform = Column(String, nullable=False)
    source_category_id = Column(String, nullable=False)
    target_platform = Column(String, nullable=False)
    target_category_id = Column(String, nullable=False)
    confidence = Column(Float, default=1.0)  # не деньги: 0..1 — Float корректен
    is_manual = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (
        Index("idx_mapping_lookup", "source_platform", "source_category_id", "target_platform"),
    )


class Product(Base):
    """Модель товара (расширенная под богатую модель данных)"""

    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    source = Column(String, nullable=False)
    price = Column(MONEY, nullable=False)  # P-1: было Float
    status = Column(String, default="pending", index=True)  # ← index=True
    description = Column(String, default="")
    photos_count = Column(Integer, default=0)
    category = Column(String, default="Не указана")
    mapped_category = Column(String, nullable=True)
    error_message = Column(String, nullable=True)
    barcode = Column(String, nullable=True)  # Штрихкод / EAN
    weight_grams = Column(Integer, nullable=True)  # Вес товара, г
    package_weight_grams = Column(Integer, nullable=True)  # Вес в упаковке, г
    package_width_mm = Column(Integer, nullable=True)  # Ширина упаковки, мм
    package_height_mm = Column(Integer, nullable=True)  # Высота упаковки, мм
    package_length_mm = Column(Integer, nullable=True)  # Длина упаковки, мм
    vat_rate = Column(String, nullable=True)  # НДС: none | 10 | 22
    okpd_code = Column(String, nullable=True)  # Код ОКПД/ТН ВЭД (маркировка)
    units_per_item = Column(Integer, nullable=True, default=1)  # Единиц в одном товаре
    created_at = Column(DateTime, default=utcnow)

    # --- Богатая модель данных ---
    sku = Column(String, nullable=True, index=True)
    external_id = Column(String, nullable=True, index=True)
    brand = Column(String, nullable=True)
    photos = Column(JSON, default=list)
    sku_count = Column(Integer, default=1)
    stock = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Инкрементальный экспорт (v4): когда и на какую площадку товар
    # выгружался в последний раз. «Только изменённые» = updated_at > last_export_at
    # либо товар ещё не выгружался вовсе.
    last_export_at = Column(DateTime, nullable=True)
    last_export_platform = Column(String, nullable=True)

    # Коммит 16 (конструктор карточки): спец-данные карточки, созданной
    # в конструкторе на сайте. Структура:
    #   {"platform": "ozon",
    #    "category_code": "<id категории из platform_category_specs>",
    #    "category_name": "…",
    #    "attributes": {"<код атрибута>": "значение" | ["a", "b"]},
    #    "overrides": {}}
    # Канонические поля (название/цена/SKU/бренд/фото/логистика) живут в
    # ОБЫЧНЫХ колонках Product — конструктор лишь дополняет их словарём
    # атрибутов выбранной площадки. NULL у товаров, созданных импортом.
    constructor = Column(JSON, nullable=True)

    owner = relationship("User", back_populates="products")
    attributes = relationship(
        "ProductAttribute", back_populates="product", cascade="all, delete-orphan"
    )
    variants = relationship(
        "ProductVariant", back_populates="product", cascade="all, delete-orphan"
    )


class ProductAttribute(Base):
    """Характеристика товара (Размер, Цвет, Материал и т.д.)"""

    __tablename__ = "product_attributes"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(
        Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String, nullable=False)  # "Размер", "Цвет", "Материал"
    value = Column(String, nullable=False)  # "XL", "Красный", "Хлопок"
    platform_attribute_id = Column(
        String, nullable=True
    )  # ID характеристики на площадке (для Ozon/WB)
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime, default=utcnow)

    # Связь с товаром
    product = relationship("Product", back_populates="attributes")

    __table_args__ = (Index("idx_product_attr_name", "product_id", "name"),)


class ProductVariant(Base):
    """Вариация товара (отдельный SKU: размер/цвет/цена/остаток)"""

    __tablename__ = "product_variants"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(
        Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sku = Column(String, nullable=False, index=True)  # ШК/артикул варианта
    size = Column(String, nullable=True)  # "92", "XL"
    color = Column(String, nullable=True)  # "Розовый"
    price = Column(MONEY, nullable=True)  # P-1: было Float
    stock = Column(Integer, nullable=True)
    external_id = Column(String, nullable=True)  # ID варианта на площадке
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime, default=utcnow)

    product = relationship("Product", back_populates="variants")

    __table_args__ = (Index("idx_variant_product_sku", "product_id", "sku"),)


class FileOperationLog(Base):
    """Журнал операций импорта/экспорта файлов"""

    __tablename__ = "file_operation_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    operation = Column(String, nullable=False)  # import_file | import_api | import_yml | export
    platform = Column(String, nullable=True)
    filename = Column(String, nullable=True)
    mode = Column(String, nullable=True)  # create | upsert
    status = Column(String, default="success")  # success | partial | error
    total_rows = Column(Integer, default=0)
    imported = Column(Integer, default=0)
    updated = Column(Integer, default=0)
    failed = Column(Integer, default=0)
    errors = Column(JSON, default=list)  # первые N ошибок
    created_at = Column(DateTime, default=utcnow, index=True)


class MigrationLog(Base):
    """Журнал миграций товаров"""

    __tablename__ = "migration_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    product_id = Column(Integer, nullable=False, index=True)
    product_name = Column(String, nullable=True)
    source_platform = Column(String, nullable=True)
    target_platform = Column(String, nullable=False)
    old_price = Column(MONEY, nullable=True)  # P-1: было Float
    new_price = Column(MONEY, nullable=True)  # P-1: было Float
    old_category = Column(String, nullable=True)
    new_category = Column(String, nullable=True)
    status = Column(String, default="success")  # success | error
    error_message = Column(String, nullable=True)
    is_batch = Column(Boolean, default=False)
    batch_id = Column(String, nullable=True)  # task_id для группировки пакета
    created_at = Column(DateTime, default=utcnow, index=True)


class ImportExportStats(Base):
    """Статистика операций (импорт/экспорт/миграция) для дашборда"""

    __tablename__ = "import_export_stats"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    operation = Column(
        String, nullable=False, index=True
    )  # import_file | import_api | import_yml | export | migrate | media_download
    platform = Column(String, nullable=True)
    status = Column(String, default="success")  # success | partial | error
    total_items = Column(Integer, default=0)  # строк/товаров в операции
    success_items = Column(Integer, default=0)
    failed_items = Column(Integer, default=0)
    duration_ms = Column(Integer, default=0)  # время обработки, мс
    created_at = Column(DateTime, default=utcnow, index=True)


class PasswordResetToken(Base):
    """Одноразовый токен сброса пароля (TTL 1 час)."""

    __tablename__ = "password_reset_tokens"

    id = Column(Integer, primary_key=True, index=True)
    # unique=True на user_id убран (review-30, K-1): таблица
    # — история токенов, повторный запрос сброса падал с
    # IntegrityError. Активный токен по-прежнему один — старые
    # помечаются used_at при генерации нового.
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash = Column(String(64), nullable=False, unique=True)  # SHA-256 от токена
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    user = relationship("User", backref="reset_tokens")


class PlatformCategorySpec(Base):
    """
    Спецификация категории площадки: обязательные поля, атрибуты, словари значений.
    Источник: официальный API площадки.

    ГЛОБАЛЬНЫЙ справочник: структура категорий площадки одинакова для всех
    продавцов, поэтому строка одна на пару (platform, category_id).
    user_id — только аудит: кто загрузил/обновил спек (nullable).
    """

    __tablename__ = "platform_category_specs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id"), nullable=True, index=True
    )  # кто загрузил (аудит)
    platform = Column(String, nullable=False, index=True)  # ozon | yandex | wildberries
    category_id = Column(String, nullable=False, index=True)  # id категории на площадке
    category_name = Column(String, nullable=False)  # человекочитаемое имя
    parent_category_id = Column(String, nullable=True)  # родительская категория
    spec = Column(JSON, nullable=False, default=dict)  # вся спека (см. ниже структуру)
    fetched_at = Column(DateTime, default=utcnow)  # когда подтянули с API
    version = Column(String, nullable=True)  # хэш для детекта изменений

    user = relationship("User", backref="category_specs")

    __table_args__ = (UniqueConstraint("platform", "category_id", name="uq_platform_category"),)


class ExportDefault(Base):
    """
    Дефолты экспорта: глобальные (category_name=NULL) и по категориям.

    Применяются при массовом дозаполнении пропусков и при миграции:
    только ПУСТЫЕ/нулевые поля товара заполняются из дефолтов.
    Уже указанные значения не перезаписываются.
    """

    __tablename__ = "export_defaults"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category_name = Column(String, nullable=True)  # NULL = глобальные
    vat_rate = Column(String, nullable=True)  # none/22/10/7/5
    okpd_code = Column(String, nullable=True)  # ТН ВЭД
    package_weight_grams = Column(Integer, nullable=True)
    package_width_mm = Column(Integer, nullable=True)
    package_height_mm = Column(Integer, nullable=True)
    package_length_mm = Column(Integer, nullable=True)
    brand = Column(String, nullable=True)  # значение бренда по умолчанию
    marking = Column(String, nullable=True, default="Нет")  # Нужен код маркировки
    # Разрядность 10,2 (не MONEY=12,2) — осознанное решение (R35): это
    # дефолтная цена для дозаполнения пустых полей, а не цена товара;
    # при необходимости дефолтов свыше 99 999 999.99 потребуется миграция
    # на MONEY — синхронно с migration_profiles.price_default ниже.
    price_default = Column(Numeric(10, 2), nullable=True)  # цена по умолчанию (только для нулевых)

    __table_args__ = (
        UniqueConstraint("user_id", "category_name", name="uq_export_defaults_user_category"),
    )


class MigrationProfile(Base):
    """
    Профиль миграции (v4) — типовой набор «площадка + дефолты», чтобы
    повторять частую миграцию в один клик.

    Применение (POST /migration-profiles/{id}/apply) проставляет сохранённые
    значения как ГЛОБАЛЬНЫЕ дефолты пользователя (ExportDefault, category=NULL)
    и возвращает площадку — фронт подставляет её в окно миграции.
    """

    __tablename__ = "migration_profiles"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(200), nullable=False)
    platform = Column(String, nullable=False)  # ozon | wildberries | yandex | ...
    # Снимок дефолтов на момент создания профиля (те же поля, что ExportDefault)
    vat_rate = Column(String, nullable=True)
    okpd_code = Column(String, nullable=True)
    package_weight_grams = Column(Integer, nullable=True)
    package_width_mm = Column(Integer, nullable=True)
    package_height_mm = Column(Integer, nullable=True)
    package_length_mm = Column(Integer, nullable=True)
    brand = Column(String, nullable=True)
    marking = Column(String, nullable=True, default="Нет")
    price_default = Column(Numeric(10, 2), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    user = relationship("User", backref="migration_profiles")

    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_migration_profile_user_name"),)


class BulkEditSnapshot(Base):
    """
    Снапшот значений перед операцией правки товаров (undo «Отменить»).

    Пишется ЛЮБОЙ правкой (v4: аудит-лог + undo) — массовым обновлением,
    одиночной правкой, логистикой, массовым подбором ТН ВЭД, дозаполнением
    дефолтов. Для каждого затронутого товара сохраняются прежние значения
    РОВНО тех полей, которые менялись (payload.fields). POST /products/undo
    восстанавливает значения из выбранного (или последнего неотменённого)
    снапшота.

    Ротация: хранятся последние SNAPSHOTS_PER_USER (см. services/edit_history.py)
    — старые удаляются, чтобы таблица не росла бесконечно.
    """

    __tablename__ = "bulk_edit_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at = Column(DateTime, default=utcnow)
    # Тип операции для истории: bulk_update | edit | logistics | tnved | defaults
    action = Column(String(40), nullable=False, default="bulk_update")
    # Человекочитаемое описание для списка «История изменений»
    label = Column(String(300), nullable=True)
    # Отменён ли снапшот (undo прошёл) — остаётся в истории как совершённый
    undone = Column(Boolean, nullable=False, default=False)
    # {"fields": ["price", "okpd_code"], "items": [
    #     {"id": 1, "price": 1200.0, "okpd_code": "6109"}, ...]}
    payload = Column(JSON, nullable=False)

    user = relationship("User", backref="bulk_edit_snapshots")


class ProductEvent(Base):
    """Событие воронки публичного превью (Коммит 2).

    Единый журнал серверных событий контура (public_upload, public_parse_ok,
    public_claim_ok, …) и клиентских beacon-событий (preview_view, gate_click,
    register_from_public — приходят через POST /api/public/event и сверяются
    с whitelist в services/funnel.py).

    user_id ON DELETE SET NULL: удаление пользователя не стирает метрику
    воронки — история анонимного трафика живёт дольше аккаунтов.
    ip_hash — sha256(ip + SECRET_KEY)[:16]: считаем уникальных посетителей,
    не храня сами IP (152-ФЗ).
    """

    __tablename__ = "product_events"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime, default=utcnow, index=True)
    event = Column(String(40), nullable=False, index=True)
    # token сессии превью (secrets.token_urlsafe(24) — ≤ 32 симв.)
    session_token = Column(String(48), nullable=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    ip_hash = Column(String(16), nullable=True)
    props = Column(JSON, default=dict)


class ExportQuotaUsage(Base):
    """Агрегат бесплатного лимита выгрузок: (user_id, month, platform) → sku_count.

    Коммит 10 (Uzum): счётчик уникальных SKU, списанных за календарный
    месяц (ключ 'YYYY-MM', UTC). Дедуп пар (товар, площадка) — в
    ExportQuotaItem; эта таблица — быстрое чтение «сколько уже израсходовано».
    Коммит 10.1: платформа — измерение агрегата (usage per platform), как
    предписывал реестр схемы квоты; Коммит 11 (Kaspi) добавляет лимит одной
    строкой в PLATFORM_LIMITS без новых миграций.
    """

    __tablename__ = "export_quota_usage"
    __table_args__ = (
        UniqueConstraint("user_id", "month", "platform", name="uq_export_quota_usage"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 'YYYY-MM' — календарный месяц действия лимита
    month = Column(String(7), nullable=False, index=True)
    # площадка агрегата ('uzum'; Коммит 11 добавит 'kaspi')
    platform = Column(String(20), nullable=False, default="uzum", index=True)
    sku_count = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class ExportQuotaItem(Base):
    """Журнал списаний квоты: пара (товар, площадка) в месяце — один раз.

    Повторная выгрузка того же товара на ту же площадку в том же месяце
    не списывает лимит (UNIPLE-индекс — защита и от гонок параллельных
    выгрузок: проигравший INSERT ловим как IntegrityError).
    """

    __tablename__ = "export_quota_items"
    __table_args__ = (
        UniqueConstraint("user_id", "month", "platform", "product_id", name="uq_export_quota_item"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    month = Column(String(7), nullable=False, index=True)
    # площадка списания ('uzum'; Коммит 11 добавит 'kaspi')
    platform = Column(String(20), nullable=False, index=True)
    product_id = Column(Integer, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow, index=True)


class ExportJob(Base):
    """Реестр фоновых XLSX-экспортов: CAS-статусы + lease для redelivery (R59/R60).

    R58 включил task_acks_late + task_reject_on_worker_lost глобально
    (at-least-once): упавший воркер больше не теряет задачу — брокер
    доставляет её повторно. Без реестра повторная доставка выполняла бы
    генерацию заново: файл перезаписывался бы (имя = task_id), но событие
    воронки и списание квоты шли бы повторно. Джоба claim'ится одним
    UPDATE ... WHERE status='pending' (pending → running); вторая доставка
    того же task_id видит running/done и завершается no-op. Строку
    создаёт роутер (pending) до apply_async; прямой вызов задачи
    (тесты, резервный контур) создаёт её сам в claim.

    R60 (ТЗ 21.1): claim арендует джобу — lease_expires_at = now +
    EXPORT_LEASE_TTL_SEC, attempt += 1 (attempt — токен доставки для
    finish_job). Повторная доставка может перехватить ПРОТУХШИЙ lease
    одним CAS (WHERE status='running' AND lease_expires_at < now):
    воркер, забравший джобу, умер (requeue после kill, visibility_timeout
    Redis-брокера, рестарт стека) — зависший running получает второй шанс.
    finish_job закрывает джобу только с текущим attempt: опоздавший первый
    воркер не закрывает её поверх перехвата, событие воронки эмитится
    ровно один раз — на выигранный finish.

    Ретеншн: purge_old_jobs удаляет строки старше EXPORT_JOBS_RETENTION_DAYS
    (30 дн.) — статус уже не важен, джобы старше месяца мертвы в любом
    случае (файлы экспортов живут 24 ч).
    """

    __tablename__ = "export_jobs"
    __table_args__ = (
        Index("ix_export_jobs_user_created", "user_id", "created_at"),
        Index("ix_export_jobs_status_created", "status", "created_at"),
    )

    # id = Celery task_id (тот же при повторной доставке)
    id = Column(String(64), primary_key=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    platform = Column(String(32), nullable=False)
    # pending | running | done | failed
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    # R60: номер доставки, забравшей джобу (attempt = токен для finish_job).
    # Растёт на каждом claim/перехвате; 0 — джобу ещё никто не забирал.
    attempt = Column(Integer, nullable=False, default=0, server_default="0")
    # R60: lease — до какого момента running-джоба считается «у живого
    # воркера». Протухший lease перехватывается повторной доставкой одним
    # CAS; NULL — джоба не в running (pending/терминальные) или строка
    # создана до R60.
    lease_expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class KaspiCatalogItem(Base):
    """Снапшот каталога продавца на Kaspi (Коммит 11, файловая полоса).

    Источник — Excel-прайс-лист, выгруженный из кабинета Kaspi
    (Управление товарами → Прайс-лист → Скачать в Excel, гайд §5.1).
    Нужен для двух вещей:
      - матчинга наших товаров к существующим карточкам (анти-дубли:
        гайд §6/§7.2 — дубль привязывается к карточке автоматически,
        наш guard обновляет карточку по её SKU вместо создания новой);
      - delist-guard: товары, отсутствующие в новом прайс-листе,
        снимаются с продажи (гайд §5.2) — снапшот знает полный каталог.

    Одна актуальная версия на пользователя: upload заменяет снапшот
    целиком (delete + insert в services/kaspi_file_lane.replace_catalog).
    pp — JSON вида {"PP1": 234 | "yes" | "no", ...} по колонкам §5.1.
    """

    __tablename__ = "kaspi_catalog_items"
    __table_args__ = (UniqueConstraint("user_id", "sku", name="uq_kaspi_catalog_item"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Артикул в системе продавца (колонка SKU прайс-листа Kaspi)
    sku = Column(String(64), nullable=False, index=True)
    model = Column(String(512), default="")
    brand = Column(String(256), default="")
    # Цена в тенге (целое число, как в прайс-листе)
    price = Column(Integer, nullable=True)
    # Остатки/доступность по складам PP1–PP5: число (остаток) | "yes"/"no"
    pp = Column(JSON, default=dict)
    # Дни предзаказа (0–30; None = без предзаказа)
    preorder = Column(Integer, nullable=True)
    uploaded_at = Column(DateTime, default=utcnow, index=True)


class WaitlistSignup(Base):
    """Лист ожидания платных паков (Дельта 11.3, находка M2 ревью 08.12).

    До 11.3 email с формы /pricing уходил beacon-ом в product_events.props —
    аналитическую таблицу без consent/retention, через публичный эндпоинт
    (любой мог вписать туда чужой email). Теперь подписка — осознанное
    действие: чекбокс согласия на форме, выделенный эндпоинт
    POST /api/public/waitlist (валидация + rate-limit 5/сутки/IP), email
    живёт ТОЛЬКО здесь и только с датой согласия; в аналитику уходит
    псевдоним email_hash (sha256, как ip_hash у ProductEvent) и utm_campaign.

    Дубль email → 200 идемпотентно: строка не трогается — первая запись и
    её consent_at юридически значимы, повторные submit ничего не меняют.

    Retention/purge (docs/engineering.md §19, публичная политика /privacy):
    хранение ≤ 12 месяцев с момента подписки; удаление по запросу
    пользователя — scripts/purge_waitlist.py --email; плановая чистка —
    --retention-months. utm — только метка кампании, не ПДн профиля.
    """

    __tablename__ = "waitlist_signups"

    id = Column(Integer, primary_key=True, index=True)
    # Нормализованный адрес (strip + lower) — уникальность и идемпотентность
    email = Column(String(254), nullable=False, unique=True, index=True)
    # Момент согласия (чекбокс на форме) — доказательство волеизъявления
    consent_at = Column(DateTime, default=utcnow, nullable=False)
    # Метка источника: {"utm_campaign": "..."} — без ПДн
    utm = Column(JSON, default=dict)
    created_at = Column(DateTime, default=utcnow, index=True)


class ProductCertDoc(Base):
    """Статус документа подтверждения соответствия у товара (Коммит 17).

    Пользователь сам отмечает, какие документы есть (чеклист перед
    выгрузкой: «сертификат / декларация / СГР / отказное письмо»).
    Список ТРЕБУЕМЫХ документов не выдумывается: он выводится из кода
    ТН ВЭД товара по снапшоту static/cert_rules.json (ПП РФ 2425,
    ТР ТС/ЕАЭС — источники в _meta файла). Сервис справочный: чеклист
    помогает подготовиться к модерации площадки и не является
    юридической консультацией.

    Одна строка на (товар, тип документа): upsert из
    PATCH /api/products/{id}/certs. Номер и срок — опциональные поля
    (для собственного чеклиста продавца; наружу только владельцу).
    """

    __tablename__ = "product_cert_docs"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(
        Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # certificate | declaration | sgr | refusal_letter
    doc_type = Column(String(16), nullable=False)
    # have | missing | unknown | not_required (статус по чеклисту)
    status = Column(String(16), nullable=False, default="unknown")
    number = Column(String(64), nullable=True)
    expires_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("product_id", "doc_type", name="uq_product_cert_doc"),
        Index("ix_product_cert_docs_product", "product_id"),
    )


class KaspiCredential(Base):
    """Токен продавца Kaspi Shop API — BYO (Коммит 12).

    Один активный токен на пользователя (unique user_id): перезапись
    POST /api/kaspi-api/credentials заменяет токен целиком. Токен хранится
    ТОЛЬКО зашифрованным (MultiFernet, services/kaspi_credentials.py),
    наружу отдаётся маска «••••1234» (masked_last4). Токен никогда:
      - не попадает в URL/логи/аудит (клиент шлёт его заголовком
        X-Auth-Token, логгер клиента исключает заголовки);
      - не возвращается API (GET отдаёт только маску и время проверки).

    revoke (DELETE) не удаляет строку: revoked_at фиксирует историю,
    расшифровка отзывает токен из кэша спеков, новый POST создаёт новую
    строку (старые остаются с revoked_at — аудит 152-ФЗ).
    """

    __tablename__ = "kaspi_credentials"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # MultiFernet-шифрование: "mf1:<multi-fernet-token>" (см. kaspi_credentials)
    token_enc = Column(String(512), nullable=False)
    # Маска для UI: последние 4 символа токена
    masked_last4 = Column(String(8), nullable=False, default="")
    # Результат последней проверки токена живым вызовом (GET categories)
    last_checked_at = Column(DateTime, nullable=True)
    last_check_ok = Column(Boolean, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    # Активная запись: NULL = действует; не-NULL = отозвана (история)
    revoked_at = Column(DateTime, nullable=True, index=True)


class KaspiWriteOp(Base):
    """Ledger операций создания карточек Kaspi через API (Коммит 13).

    Аудит-цепочка КАЖДОЙ операции, включая skipped/blocked: у Kaspi нет
    метода удаления карточки (гайд §8) — ledger остаётся единственным
    доказательством «что мы создавали и что с этим стало» для rollback-
    инструкции и разбора модерации.

    Идемпотентность: idempotency_key = sha256(user_id, sku, barcode,
    body-hash, UTC-день). Повторный commit того же товара тем же телом
    в тот же день → статус skipped БЕЗ вызова API (гайд §6: дубль и так
    привяжется к карточке автоматически — платная ошибка нам не нужна).

    Retry: только failed, максимум 5 попыток, next_retry_at = backoff.
    Rollback создания: API не удаляет карточки → статус rolled_back +
    инструкция ручной деактивации в кабинете (см. kaspi_write.ROLLBACK_…).

    Ретеншн: 180 дней, чистка purge_old_ops() (beat-задача Коммита 15.1
    tasks.purge_kaspi_ops, 03:10 MSK; удаляются только терминальные
    статусы — pending/failed переживают чистку). В error — только
    санитизированные сообщения: БЕЗ токена и БЕЗ тел ответов Kaspi.
    """

    __tablename__ = "kaspi_write_ops"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_kaspi_write_op_idempotency"),
        Index("ix_kaspi_write_ops_user_created", "user_id", "created_at"),
        Index("ix_kaspi_write_ops_job", "job_id"),
        Index("ix_kaspi_write_ops_status", "status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Наша write-джоба (Redis kaspi:write:job:{id}), НЕ import code Kaspi
    job_id = Column(String(48), nullable=False)
    product_id = Column(Integer, nullable=True)
    sku = Column(String(64), nullable=False)
    barcode = Column(String(32), nullable=True)
    # sha256(user, sku, barcode, body-hash, UTC-day)
    idempotency_key = Column(String(64), nullable=False)
    # pending | ok | failed | skipped | blocked | rolled_back
    status = Column(String(16), nullable=False, default="pending")
    # Код загрузки Kaspi (из ответа §3.2) и per-SKU state результата §3.3
    import_code = Column(String(128), nullable=True)
    import_state = Column(String(32), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    # Подтверждённые продавцом guard'ы (подтверждаемые: PRICE_DEVIATION,
    # PARTIAL_PRICELIST) — аудиту нужно «что именно подтвердили»
    confirmed_guards = Column(JSON, default=list)
    # Санитизированная причина отказа/ошибки (без токена и тел ответов)
    error = Column(String(512), nullable=True)
    # Rollback: инструкция по деактивации применена продавцом вручную
    rolled_back_at = Column(DateTime, nullable=True)
    next_retry_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class KaspiFeedToken(Base):
    """Токен публичного авто-feed прайс-листа (Коммит 13, opt-in).

    Продавец ЯВНО включает авто-загрузку (consent): Kaspi сам забирает
    XML каждые 60 минут (гайд §5.2) с подписанного публичного URL
    /api/public/kaspi-feed/{token}.xml. В БД — только sha256(token):
    сам токен существует единожды (в ответе при включении) и живёт в URL.

    Гарантия полного каталога: feed = merge товаров пользователя со
    снапшотом каталога; снапшот отсутствует или старше 24 ч → 409 и
    TG-алерт «обновите снапшот» — частичный файл не отдаём НИКОГДА
    (товары вне файла снимаются с продажи, §5.2).

    Revoke: enabled=False + purge (URL умирает, Kaspi получает 404).
    """

    __tablename__ = "kaspi_feed_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_kaspi_feed_token_hash"),
        Index("ix_kaspi_feed_tokens_user", "user_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # sha256(urlsafe-токена): перечисление URL невозможно, честный 404
    token_hash = Column(String(64), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    consent_at = Column(DateTime, default=utcnow, nullable=False)
    company = Column(String(256), default="")
    merchantid = Column(String(64), default="")
    last_fetched_at = Column(DateTime, nullable=True)
    fetch_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=utcnow)
    revoked_at = Column(DateTime, nullable=True)


class KaspiPricelistState(Base):
    """Последний прайс-лист, СОБРАННЫЙ НАМИ (Коммит 13): база диффа.

    Дифф preview (POST /api/kaspi/pricelist/preview) сравнивает новые
    строки с последним подтверждённым файлом: что добавится, что сменит
    цену (old→new), что снимется (delist). Пишется при подтверждении
    джобы файловой полосы и при генерации feed — «загруженное нами»
    это наш артефакт, а не кабинет (историю кабинета мы не видим).
    """

    __tablename__ = "kaspi_pricelist_state"
    __table_args__ = (UniqueConstraint("user_id", name="uq_kaspi_pricelist_state_user"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # [{sku, price, product_id}] — только нужное для диффа
    rows = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime, default=utcnow)


class UserSyncSettings(Base):
    """Настройки синхронизации пользователя (Коммит 15, opt-in).

    Всё выключено по умолчанию: расписание — явный opt-in (preset
    daily/weekly), Telegram — свой chat_id + opt-in (сообщения о джобах,
    модерации, прайс-листах, квоте, feed), auto-commit — отдельный ЯВНЫЙ
    consent (auto_commit_consent_at). Честная рамка: auto-commit доступен
    только для площадок с write-контуром; создание карточек Kaspi —
    никогда автоматически (модерация до 3 раб. дней); до Коммитов 14/9
    auto-commit фактически недоступен — настройка хранится, поведение
    честное (тик фиксирует auto_commit_unavailable).

    tg_chat_id получается у @userinfobot / пересылкой сообщения боту —
    это ID чата, не ПДн профиля.
    """

    __tablename__ = "user_sync_settings"
    __table_args__ = (
        UniqueConstraint("user_id", "platform", name="uq_user_sync_settings"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # пока единственная площадка тика: kaspi (цены/остатки — прайс-лист)
    platform = Column(String(20), nullable=False)
    preset = Column(String(10), nullable=False, default="daily")  # daily | weekly
    enabled = Column(Boolean, nullable=False, default=False)
    # auto-commit: off по умолчанию; включается ТОЛЬКО с явным consent
    auto_commit = Column(Boolean, nullable=False, default=False)
    auto_commit_consent_at = Column(DateTime, nullable=True)
    # Telegram (opt-in): chat_id + момент согласия
    tg_chat_id = Column(String(32), nullable=True)
    tg_consent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class SyncRun(Base):
    """Журнал запусков тика синхронизации (Коммит 15).

    Идемпотентность: одна строка на (user, platform, date) — повторный
    тик в тот же день не дублирует работу (UNIQUE). Заодно — «админ-лист
    последних запусков» (GET /api/admin/sync) и история для продавца.
    """

    __tablename__ = "sync_runs"
    __table_args__ = (
        UniqueConstraint("user_id", "platform", "run_date", name="uq_sync_run_day"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    platform = Column(String(20), nullable=False)
    # 'YYYY-MM-DD' (UTC) — календарный день идемпотентности
    run_date = Column(String(10), nullable=False)
    # done | skipped_stale_snapshot | no_changes | auto_commit_unavailable
    status = Column(String(32), nullable=False)
    changed_count = Column(Integer, nullable=False, default=0)
    # путь артефакта прайс-листа (media/kaspi/sync/...) для подписанной ссылки
    artifact = Column(String(256), nullable=True)
    tg_sent = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=utcnow, index=True)


class UzumCredential(Base):
    """Ключ продавца Uzum Seller Open API — BYO (Коммит 14, прод-бета).

    Одна строка на пользователя (UNIQUE user_id — по ТЗ Коммита 14):
    перезапись ключа обновляет строку, история смен — в журнале операций
    (uzum_write_ops) и логах. Ключ хранится ТОЛЬКО зашифрованным
    (MultiFernet, services/uzum_credentials.py), наружу — маска
    «••••1234» (token_last4). Ключ никогда не попадает в URL/логи/аудит/
    SSE/тикеты: клиент шлёт его заголовком Authorization без Bearer.

    Статусная машина (status):
      active    — действует (per-user активация: ключ + consent);
      paused    — выключен (аномалии/руками, пользователь включает сам);
      edit_denied — первый live-commit получил 403 SKU_UPDATE: ключ
                  читает, но не пишет (подсказка: выпустить ключ с
                  разрешением в кабинете «Ключи API»);
      revoked   — отозван пользователем (DELETE credentials).

    shops_cache_at — когда последний раз снимали список магазинов
    (GET /v1/shops, кэш 24 ч в Redis); consent_at — момент явного
    согласия «понимаю, что цены/остатки изменятся в магазине»
    (первый live-commit, модальное подтверждение в UI).
    """

    __tablename__ = "uzum_credentials"
    __table_args__ = (UniqueConstraint("user_id", name="uq_uzum_credentials_user"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # MultiFernet-шифрование: "mf1:<multi-fernet-token>" (см. token_vault)
    token_enc = Column(String(512), nullable=False)
    # Маска для UI: последние 4 символа ключа
    token_last4 = Column(String(8), nullable=False, default="")
    # Статус ключа: active | paused | edit_denied | revoked
    status = Column(String(16), nullable=False, default="active", index=True)
    shops_cache_at = Column(DateTime, nullable=True)
    # Явный consent на live-изменения (первый commit с consent=true)
    consent_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class UzumJob(Base):
    """Write-джоба Uzum: lease/CAS по образцу export_jobs (Коммит 14).

    Поток: preview (status='preview', payload = ops + дифф + guards) →
    commit (валидация confirm_guards + consent → 'queued', постановка
    в очередь uzum_api) → воркер claim_job (CAS queued → running,
    attempt+1, lease_expires_at = now + UZUM_WRITE_LEASE_TTL_SEC) →
    finish_job (CAS running → done|failed ТОЛЬКО с текущим attempt:
    опоздавший первый воркер не закрывает джобу поверх перехвата).

    Повторная доставка (task_acks_late) при живом lease завершается
    no-op; протухший lease (воркер умер после claim) перехватывается
    одним CAS (WHERE status='running' AND lease_expires_at < now).
    Событие воронки эмитится ровно один раз — на выигранный finish.

    kind='rollback' — реверс-джоба (старые значения теми же методами,
    теми же guards); payload.rollback_of ссылается на исходную джобу.
    """

    __tablename__ = "uzum_jobs"
    __table_args__ = (
        Index("ix_uzum_jobs_user_created", "user_id", "created_at"),
        Index("ix_uzum_jobs_status_created", "status", "created_at"),
    )

    # id = job_id (стабилен при повторной доставке задачи)
    id = Column(String(48), primary_key=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    shop_id = Column(BigInteger, nullable=True)
    # write | rollback
    kind = Column(String(16), nullable=False, default="write")
    # preview | queued | running | done | failed
    status = Column(String(16), nullable=False, default="preview", server_default="preview")
    # номер доставки, забравшей джобу (токен для finish_job)
    attempt = Column(Integer, nullable=False, default=0, server_default="0")
    lease_expires_at = Column(DateTime, nullable=True)
    # Снапшот preview: {shop_id, ops[], rows[] (old/new/guards), rollback_of?}
    payload = Column(JSON, nullable=False, default=dict)
    # Итог воркера: {ok, failed, skipped, blocked, pending}
    result = Column(JSON, nullable=True)
    # Санитизированная причина провала (без ключа и тел ответов)
    error = Column(String(512), nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class UzumWriteOp(Base):
    """Ledger write-операций Uzum (образец kaspi_write_ops, Коммит 14).

    Аудит-цепочка КАЖДОЙ операции, включая skipped/blocked; в error —
    только санитизированные сообщения (код ошибки Uzum, без ключа и без
    тел ответов). Идемпотентность:
    idempotency_key = sha256(user, shop, sku/barcode, field, new_value,
    body-hash, UTC-день) — дубль → skipped БЕЗ вызова API. Retry: только
    failed, ≤5 попыток, backoff (next_retry_at). Ретеншн 180 дней
    (терминальные; pending/failed переживают чистку) — beat-задача
    tasks.purge_uzum_ops.

    Значения old/new хранятся строками (цены — целые сумы, остатки —
    целые штуки): old_value — источник для реверс-джобы rollback.
    """

    __tablename__ = "uzum_write_ops"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_uzum_write_op_idempotency"),
        Index("ix_uzum_write_ops_user_created", "user_id", "created_at"),
        Index("ix_uzum_write_ops_job", "job_id"),
        Index("ix_uzum_write_ops_status", "status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_id = Column(String(48), nullable=False)
    # price | stock
    field = Column(String(8), nullable=False)
    shop_id = Column(BigInteger, nullable=True)
    # productId карточки Uzum (int64) — NULL, если в операции не указан
    product_id = Column(BigInteger, nullable=True)
    sku_id = Column(BigInteger, nullable=True, index=True)
    barcode = Column(String(32), nullable=True)
    # Строковые представления старого/нового значения (для диффа и rollback)
    old_value = Column(String(64), nullable=True)
    new_value = Column(String(64), nullable=True)
    idempotency_key = Column(String(64), nullable=False)
    # pending | ok | failed | skipped | blocked | rolled_back
    status = Column(String(16), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    # Подтверждённые продавцом guard'ы (для аудита «что именно подтвердили»)
    confirmed_guards = Column(JSON, default=list)
    error = Column(String(512), nullable=True)
    rolled_back_at = Column(DateTime, nullable=True)
    next_retry_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class UzumApiObservation(Base):
    """Телеметрия вызовов Uzum Seller API вместо пробы живым ключом (14.5).

    ТЕОРИЯ ПРОБЫ опровергнута на Kaspi (docs/kaspi-api.md §9): наш ключ —
    чужие деньги и чужой лимит. Здесь — агрегированная телеметрия от
    пользователей (BYO): распределение статусов, наблюдаемые бакеты,
    latency. БЕЗ ключей и БЕЗ ПДн: user_id_hash = sha256(user_id +
    SECRET_KEY)[:16] (как ip_hash в product_events), тел товаров нет.

    bucket_snapshot — срез адаптивного бакета на момент ответа
    ({tokens, replenish_rate, burst, daily_limit, daily_remaining}).
    Ретеншн 90 дней: beat-задача tasks.purge_uzum_observations.
    """

    __tablename__ = "uzum_api_observations"
    __table_args__ = (
        Index("ix_uzum_api_observations_status_created", "status", "created_at"),
        Index("ix_uzum_api_observations_user", "user_id_hash"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id_hash = Column(String(16), nullable=False, index=True)
    # endpoint Uzum (например 'GET /v1/shops') — без query и без ключа
    endpoint = Column(String(64), nullable=False)
    status = Column(Integer, nullable=False)
    latency_ms = Column(Integer, nullable=True)
    bucket_snapshot = Column(JSON, nullable=True)
    # Классификация ошибки контура (UZUM_TOKEN_INVALID / edit_denied / …)
    error_code = Column(String(64), nullable=True)
    # Наш X-Request-Id исходящего запроса — для тикетов и разбора
    request_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)
