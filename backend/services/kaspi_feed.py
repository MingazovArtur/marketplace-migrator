"""Публичный авто-feed прайс-листа Kaspi (Коммит 13, opt-in).

Kaspi сам забирает XML каждые 60 минут (гайд §5.2) с подписанного URL
GET /api/public/kaspi-feed/{token}.xml. Токен — secrets.token_urlsafe(24),
в БД только sha256 (перечисление чужих URL невозможно, revoke = честный 404).

Гарантия ПОЛНОГО каталога (главный инвариант):
  feed = merge(товары пользователя, снапшот каталога). Товары вне файла
  снимаются с продажи (§5.2) — поэтому частичный файл не отдаём НИКОГДА:
  снапшот отсутствует или старше 24 ч → 409 KASPI_FEED_STALE + алерт
  владельцу «обновите снапшот» (services/notifications, TG с Коммита 15).
"""

import asyncio
import hashlib
import logging
import secrets

from sqlalchemy import select

from core.exceptions import AppException
from core.time import utcnow
from database.models import KaspiFeedToken, KaspiPricelistState
from database.session import SessionLocal
from services import funnel
from services import kaspi_file_lane as lane

logger = logging.getLogger(__name__)

# Снапшот старше этого — feed не отдаём (частичный файл = снятие товаров)
SNAPSHOT_MAX_AGE_HOURS = 24


class KaspiFeedStale(AppException):
    """Снапшот каталога отсутствует/устарел — частичный файл не отдаём (409)."""

    def __init__(self, age_hours: float | None):
        detail = (
            f"снапшоту {age_hours:.0f} ч" if age_hours is not None else "снапшота нет"
        )
        super().__init__(
            message=(
                f"Feed не собран: {detail} (лимит 24 ч). Обновите снапшот каталога: "
                "кабинет Kaspi → Прайс-лист → Скачать в Excel → загрузите файл здесь. "
                "Без полного каталога файл не отдаём — товары вне файла снимаются "
                "с продажи."
            ),
            status_code=409,
            error_code="KASPI_FEED_STALE",
            details={"snapshot_age_hours": age_hours},
        )


def _hash_token(token: str) -> str:
    return hashlib.sha256(f"kaspi-feed:{token}".encode()).hexdigest()


def enable_feed(user_id: int, *, company: str, merchantid: str, consent: bool) -> dict:
    """Включить авто-feed: явный consent → новый токен (старые отзываются)."""
    if not consent:
        raise AppException(
            message=(
                "Авто-загрузка — осознанный шаг: отметьте согласие. Kaspi будет "
                "сам забирать прайс-лист с публичной ссылки каждые 60 минут."
            ),
            status_code=400,
            error_code="CONSENT_REQUIRED",
        )

    token = secrets.token_urlsafe(24)  # 32 символа энтропии
    now = utcnow()
    with SessionLocal() as session:
        # один действующий токен на пользователя: старые отзываем
        session.query(KaspiFeedToken).filter(
            KaspiFeedToken.user_id == user_id,
            KaspiFeedToken.revoked_at.is_(None),
        ).update({"revoked_at": now, "enabled": False}, synchronize_session=False)
        session.add(
            KaspiFeedToken(
                user_id=user_id,
                token_hash=_hash_token(token),
                enabled=True,
                consent_at=now,
                company=(company or "")[:256],
                merchantid=(merchantid or "")[:64],
            )
        )
        session.commit()

    funnel.emit("kaspi_feed_enabled", user_id=user_id, props={})
    return {
        "enabled": True,
        "feed_url": f"/api/public/kaspi-feed/{token}.xml",
        "instruction": (
            "Вставьте ссылку в кабинете: Товары → Загрузить прайс-лист → "
            "Автоматическая загрузка. Kaspi проверяет файл каждые 60 минут."
        ),
        # Токен показывается РОВНО один раз — восстановить нельзя, только
        # перевыпустить (старая ссылка умрёт)
        "token_shown_once": True,
    }


def disable_feed(user_id: int) -> dict:
    """Revoke: ссылка умирает (404), частичный файл не грозит и после."""
    now = utcnow()
    with SessionLocal() as session:
        updated = (
            session.query(KaspiFeedToken)
            .filter(
                KaspiFeedToken.user_id == user_id,
                KaspiFeedToken.revoked_at.is_(None),
            )
            .update({"revoked_at": now, "enabled": False}, synchronize_session=False)
        )
        session.commit()
    return {"enabled": False, "revoked": bool(updated)}


def feed_status(user_id: int) -> dict:
    """Состояние feed для UI (без токена — он не хранится в открытом виде)."""
    with SessionLocal() as session:
        row = (
            session.query(KaspiFeedToken)
            .filter(
                KaspiFeedToken.user_id == user_id,
                KaspiFeedToken.revoked_at.is_(None),
                KaspiFeedToken.enabled.is_(True),
            )
            .order_by(KaspiFeedToken.id.desc())
            .one_or_none()
        )
        if row is None:
            return {"enabled": False}
        return {
            "enabled": True,
            "company": row.company or "",
            "merchantid": row.merchantid or "",
            "consent_at": row.consent_at.isoformat() if row.consent_at else None,
            "last_fetched_at": row.last_fetched_at.isoformat() if row.last_fetched_at else None,
            "fetch_count": row.fetch_count or 0,
        }


def resolve_feed_token(token: str) -> KaspiFeedToken | None:
    """Публичный резолв токена: sha256 → действующая запись или None."""
    with SessionLocal() as session:
        row = (
            session.query(KaspiFeedToken)
            .filter(
                KaspiFeedToken.token_hash == _hash_token(token),
                KaspiFeedToken.enabled.is_(True),
                KaspiFeedToken.revoked_at.is_(None),
            )
            .one_or_none()
        )
        if row is None:
            return None
        session.expunge(row)
        return row


async def build_feed(db, feed_row: KaspiFeedToken) -> bytes:
    """Полный каталог одним XML (§5.2): merge товаров + снапшота.

    Снапшот обязателен и свеж (<24 ч): без него «полный каталог» — ложь,
    а файл без карточек снапшота снял бы их с продажи. Частичный файл
    не отдаём никогда — KaspiFeedStale (409) + алерт владельцу.
    """
    from database.models import KaspiCatalogItem, Product

    rows_snapshot = (
        (
            await db.execute(
                select(KaspiCatalogItem).where(KaspiCatalogItem.user_id == feed_row.user_id)
            )
        )
        .scalars()
        .all()
    )
    if not rows_snapshot:
        _alert_stale(feed_row.user_id, None)
        raise KaspiFeedStale(None)

    newest = max((r.uploaded_at for r in rows_snapshot if r.uploaded_at), default=None)
    age_hours = (utcnow() - newest).total_seconds() / 3600 if newest else None
    if age_hours is None or age_hours > SNAPSHOT_MAX_AGE_HOURS:
        _alert_stale(feed_row.user_id, age_hours)
        raise KaspiFeedStale(age_hours)

    snapshot = [
        {
            "sku": r.sku,
            "model": r.model or "",
            "brand": r.brand or "",
            "price": r.price,
            "pp": dict(r.pp or {}),
            "preorder": r.preorder,
        }
        for r in rows_snapshot
    ]

    # строки наших товаров — как в файловой полосе (build_rows + merge)
    products = (
        (await db.execute(select(Product).where(Product.user_id == feed_row.user_id)))
        .scalars()
        .all()
    )
    built = lane.build_rows(
        list(products), {"warehouses": [], "preorder_days": None},
        lane.resolve_bindings(list(products), snapshot),
    )
    rows = lane.merge_full_catalog(built["rows"], snapshot, {"warehouses": []})

    xml = lane.build_pricelist_xml(
        rows,
        [],  # остатки уже в строках merge (stock снапшота)
        company=feed_row.company or "",
        merchantid=feed_row.merchantid or "",
    )
    await asyncio.to_thread(_record_state, feed_row.user_id, rows)
    await asyncio.to_thread(_mark_fetched, feed_row.id)
    return xml


def _alert_stale(user_id: int, age_hours: float | None) -> None:
    """Алерт владельцу: снапшот устарел, feed не отдаётся (TG с Коммита 15)."""
    from services import notifications

    notifications.notify(
        user_id,
        "kaspi_feed_stale",
        "Авто-feed Kaspi не отдан: снапшот каталога "
        + (f"старше {age_hours:.0f} ч" if age_hours else "не загружен")
        + ". Обновите снапшот (кабинет → Прайс-лист → Скачать в Excel → загрузите на сайте).",
    )
    logger.warning("kaspi_feed: stale snapshot user=%s age=%s", user_id, age_hours)


def _record_state(user_id: int, rows: list[dict]) -> None:
    """Feed — тоже «собранный нами прайс-лист»: фиксируем для дифф-preview."""
    with SessionLocal() as session:
        existing = (
            session.query(KaspiPricelistState)
            .filter(KaspiPricelistState.user_id == user_id)
            .one_or_none()
        )
        payload = [
            {"sku": r["sku"], "price": r.get("price"), "product_id": r.get("product_id")}
            for r in rows
        ]
        if existing is None:
            session.add(KaspiPricelistState(user_id=user_id, rows=payload))
        else:
            existing.rows = payload
        session.commit()


def _mark_fetched(feed_id: int) -> None:
    with SessionLocal() as session:
        row = session.get(KaspiFeedToken, feed_id)
        if row is not None:
            row.last_fetched_at = utcnow()
            row.fetch_count = (row.fetch_count or 0) + 1
            session.commit()
