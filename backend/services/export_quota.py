"""Бесплатные лимиты выгрузки по площадкам (Коммит 10: quota-заглушка Uzum).

Продуктовая рамка: платных тарифов ещё нет (оплата — отдельный коммит),
поэтому выгрузка на Uzum ограничена бесплатным лимитом
UZUM_FREE_SKU_PER_MONTH (дефолт 50) уникальных SKU на пользователя
в календарный месяц. Превышение — 403 QUOTA_EXCEEDED с честным текстом
«бесплатный лимит исчерпан, оплата появится скоро».

Механика списания:
  - считаем ПАРЫ (товар, площадка): повторная выгрузка того же товара на
    ту же площадку в том же месяце ничего не списывает (дедуп в
    export_quota_items, UNIQUE-индекс);
  - списание — только после УСПЕШНОЙ генерации файла (ошибка генерации
    не съедает лимит);
  - проверка (check) — до генерации: использовано + новые товары > лимит
    → QuotaExceededError (403, envelope QUOTA_EXCEEDED).

Хранение (реестр схемы, Коммит 10.1): export_quota_usage — агрегат
(user_id, month, platform) → sku_count для быстрых чтений;
export_quota_items — дедуп-журнал, UNIQUE (user, month, platform,
product). Месяц — 'YYYY-MM' по UTC (календарный месяц без часовых
поясов: лимит «мягкий», границу дня/часового пояса не считаем).

Остальные площадки (пока) без квот: PLATFORM_LIMITS содержит только
uzum; добавление новой площадки = одна строка в словаре (Коммит 11
включит kaspi без новых миграций — платформа уже измерение агрегата).

Сессии: sync SessionLocal (как funnel.py) — вызовы из async-роутов
идут через asyncio.to_thread.
"""

import logging
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError

from core.config import settings
from core.exceptions import AppException
from database.models import ExportQuotaItem, ExportQuotaUsage
from database.session import SessionLocal

logger = logging.getLogger(__name__)


class QuotaExceededError(AppException):
    """Бесплатный лимит выгрузки на площадку исчерпан (403 QUOTA_EXCEEDED)."""

    def __init__(self, platform: str, limit: int, used: int, needed: int, month: str):
        name = {"uzum": "Uzum", "kaspi": "Kaspi"}.get(platform, platform)
        super().__init__(
            message=(
                f"Бесплатный лимит {name} исчерпан: использовано {used} из {limit} SKU "
                f"в месяце {month}, для этой выгрузки нужно ещё {needed}. "
                "Оплата появится скоро — следите за обновлениями"
            ),
            status_code=403,
            error_code="QUOTA_EXCEEDED",
            details={
                "platform": platform,
                "limit": limit,
                "used": used,
                "needed": needed,
                "month": month,
            },
        )


def current_month() -> str:
    """Ключ месяца 'YYYY-MM' (UTC) — период действия бесплатного лимита."""
    return datetime.now(UTC).strftime("%Y-%m")


def platform_limit(platform: str) -> int | None:
    """Лимит площадки или None (площадка без квот)."""
    if platform == "uzum":
        return max(0, int(settings.UZUM_FREE_SKU_PER_MONTH))
    # Коммит 11 (Kaspi файловая полоса): прайс-лист — тот же бесплатный
    # лимит; измерение 'kaspi' в агрегате quota_usage уже было, миграций нет
    if platform == "kaspi":
        return max(0, int(settings.KASPI_FREE_SKU_PER_MONTH))
    return None


def _product_ids(products: list[dict]) -> list[int]:
    """Уникальные id товаров выгрузки (что и считаем SKU)."""
    seen: list[int] = []
    for p in products or []:
        pid = p.get("id")
        if pid is not None and pid not in seen:
            seen.append(pid)
    return seen


def get_quota_usage(user_id: int, platform: str) -> dict:
    """Сколько уже списано в текущем месяце: {limit, used, remaining, month}."""
    month = current_month()
    limit = platform_limit(platform)
    with SessionLocal() as db:
        row = (
            db.query(ExportQuotaUsage)
            .filter(
                ExportQuotaUsage.user_id == user_id,
                ExportQuotaUsage.month == month,
                ExportQuotaUsage.platform == platform,
            )
            .one_or_none()
        )
        used = int(row.sku_count) if row else 0
    return {
        "platform": platform,
        "month": month,
        "limit": limit,
        "used": used,
        "remaining": None if limit is None else max(0, limit - used),
    }


def check_quota(user_id: int, platform: str, products: list[dict]) -> None:
    """Проверка ДО генерации: raises QuotaExceededError, если не влезаем.

    Дедуп: товары, уже списанные в этом месяце, не считаются заново —
    повторная выгрузка/catalog-refresh не тратит лимит.
    """
    limit = platform_limit(platform)
    if limit is None:
        return

    ids = _product_ids(products)
    if not ids:
        return

    month = current_month()
    with SessionLocal() as db:
        row = (
            db.query(ExportQuotaUsage)
            .filter(
                ExportQuotaUsage.user_id == user_id,
                ExportQuotaUsage.month == month,
                ExportQuotaUsage.platform == platform,
            )
            .one_or_none()
        )
        used = int(row.sku_count) if row else 0
        already_counted = (
            db.query(ExportQuotaItem)
            .filter(
                ExportQuotaItem.user_id == user_id,
                ExportQuotaItem.month == month,
                ExportQuotaItem.platform == platform,
                ExportQuotaItem.product_id.in_(ids),
            )
            .count()
        )

    new_count = len(ids) - already_counted
    if used + new_count > limit:
        raise QuotaExceededError(platform, limit, used, new_count, month)


def consume_quota(user_id: int, platform: str, products: list[dict]) -> int:
    """Списание ПОСЛЕ успешной выгрузки. Возвращает число новых списанных SKU.

    Идемпотентно: пары (user, month, platform, product) с UNIQUE-индексом;
    проигравший INSERT (гонка двух выгрузок) — просто не считаем повторно.
    """
    limit = platform_limit(platform)
    if limit is None:
        return 0

    ids = _product_ids(products)
    if not ids:
        return 0

    month = current_month()
    inserted = 0
    with SessionLocal() as db:
        existing = {
            pid
            for (pid,) in db.query(ExportQuotaItem.product_id).filter(
                ExportQuotaItem.user_id == user_id,
                ExportQuotaItem.month == month,
                ExportQuotaItem.platform == platform,
                ExportQuotaItem.product_id.in_(ids),
            )
        }
        for pid in ids:
            if pid in existing:
                continue
            db.add(ExportQuotaItem(user_id=user_id, month=month, platform=platform, product_id=pid))
            try:
                db.flush()
                inserted += 1
            except IntegrityError:
                # гонка: параллельная выгрузка уже списала этот товар
                db.rollback()
                continue

        if inserted:
            row = (
                db.query(ExportQuotaUsage)
                .filter(
                    ExportQuotaUsage.user_id == user_id,
                    ExportQuotaUsage.month == month,
                    ExportQuotaUsage.platform == platform,
                )
                .one_or_none()
            )
            if row is None:
                db.add(
                    ExportQuotaUsage(
                        user_id=user_id, month=month, platform=platform, sku_count=inserted
                    )
                )
            else:
                row.sku_count = int(row.sku_count or 0) + inserted
        db.commit()

    logger.info(
        "quota: user=%s platform=%s month=%s списано %d SKU (дедуп %d)",
        user_id,
        platform,
        month,
        inserted,
        len(ids) - inserted,
    )
    return inserted
