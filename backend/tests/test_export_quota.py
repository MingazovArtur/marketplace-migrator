"""Коммит 10 (Uzum): бесплатный лимит выгрузки — services/export_quota.

Проверяем на реальной sqlite-схеме (create_all только двух таблиц квоты):
  - лимит 50 SKU/месяц: 51-й новый SKU → QuotaExceededError (403 QUOTA_EXCEEDED);
  - дедуп пары (товар, площадка): повторная выгрузка не списывает;
  - списание только после успеха (consume после check — по контракту);
  - другие площадки — без квот (check/consume нет-опы);
  - месяц-ключ 'YYYY-MM' (граница месяца = новый лимит).
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import services.export_quota as quota
from database.models import Base, ExportQuotaItem, ExportQuotaUsage


@pytest.fixture()
def quota_db(tmp_path, monkeypatch):
    """Изолированная sqlite-схема только из таблиц квоты + патч SessionLocal."""
    engine = create_engine(f"sqlite:///{tmp_path / 'quota.db'}")
    Base.metadata.create_all(
        engine,
        tables=[ExportQuotaUsage.__table__, ExportQuotaItem.__table__],
    )
    TestSession = sessionmaker(bind=engine)
    monkeypatch.setattr(quota, "SessionLocal", TestSession)
    monkeypatch.setattr(quota.settings, "UZUM_FREE_SKU_PER_MONTH", 50)
    yield TestSession
    engine.dispose()


def _products(n: int, first_id: int = 1) -> list[dict]:
    return [{"id": first_id + i, "name": f"Товар {i}", "price": 1000} for i in range(n)]


def test_first_50_sku_within_limit(quota_db):
    """50 SKU за месяц проходят; списание ровно 50."""
    products = _products(50)
    quota.check_quota(1, "uzum", products)  # не падает
    consumed = quota.consume_quota(1, "uzum", products)
    assert consumed == 50

    usage = quota.get_quota_usage(1, "uzum")
    assert usage["used"] == 50
    assert usage["remaining"] == 0
    assert usage["limit"] == 50
    assert usage["month"] == quota.current_month()


def test_51st_sku_exceeds_limit(quota_db):
    """51-й SKU за месяц → QuotaExceededError 403 QUOTA_EXCEEDED."""
    quota.consume_quota(1, "uzum", _products(50))

    with pytest.raises(quota.QuotaExceededError) as exc_info:
        quota.check_quota(1, "uzum", _products(1, first_id=51))

    assert exc_info.value.status_code == 403
    assert exc_info.value.error_code == "QUOTA_EXCEEDED"
    assert "бесплатный лимит" in exc_info.value.message.lower()
    assert exc_info.value.details["limit"] == 50
    assert exc_info.value.details["used"] == 50
    assert exc_info.value.details["needed"] == 1


def test_reexport_same_products_free(quota_db):
    """Повторная выгрузка тех же товаров не списывает (дедуп пары товар+площадка)."""
    products = _products(10)
    assert quota.consume_quota(1, "uzum", products) == 10

    # повтор — 0 новых SKU, лимит не тратится
    assert quota.consume_quota(1, "uzum", products) == 0
    quota.check_quota(1, "uzum", products)  # не падает: все уже посчитаны

    usage = quota.get_quota_usage(1, "uzum")
    assert usage["used"] == 10

    # частичное пересечение: 10 старых + 5 новых = только 5 списываются
    assert quota.consume_quota(1, "uzum", products + _products(5, first_id=101)) == 5
    assert quota.get_quota_usage(1, "uzum")["used"] == 15


def test_check_counts_only_new_sku(quota_db):
    """check считает только НОВЫЕ товары: 40 списано, из них 30 повтор — ок."""
    quota.consume_quota(1, "uzum", _products(40))
    # выгрузка 30 старых + 5 новых: 45 ≤ 50 — проходит
    quota.check_quota(1, "uzum", _products(30) + _products(5, first_id=501))
    # 30 старых + 11 новых: 51 > 50 — превышение
    with pytest.raises(quota.QuotaExceededError):
        quota.check_quota(1, "uzum", _products(30) + _products(11, first_id=601))


def test_quota_per_user(quota_db):
    """Лимит индивидуален: чужие списания не влияют."""
    quota.consume_quota(1, "uzum", _products(50))
    with pytest.raises(quota.QuotaExceededError):
        quota.check_quota(1, "uzum", _products(1, first_id=999))

    # у второго пользователя лимит полный
    quota.check_quota(2, "uzum", _products(50))
    assert quota.get_quota_usage(2, "uzum")["used"] == 0


def test_other_platforms_no_quota(quota_db):
    """Пока только uzum имеет квоту: ozon/wb — check и consume нет-опы."""
    quota.check_quota(1, "ozon", _products(10_000))
    assert quota.consume_quota(1, "wildberries", _products(100)) == 0
    usage = quota.get_quota_usage(1, "ozon")
    assert usage["limit"] is None and usage["remaining"] is None


def test_zero_limit_blocks_everything(quota_db, monkeypatch):
    monkeypatch.setattr(quota.settings, "UZUM_FREE_SKU_PER_MONTH", 0)
    with pytest.raises(quota.QuotaExceededError):
        quota.check_quota(1, "uzum", _products(1))


def test_empty_products_noop(quota_db):
    quota.check_quota(1, "uzum", [])
    assert quota.consume_quota(1, "uzum", []) == 0
    assert quota.get_quota_usage(1, "uzum")["used"] == 0


def test_month_key_format():
    assert len(quota.current_month()) == 7
    assert quota.current_month()[4] == "-"


def test_migration_chain_intact():
    """Миграция квоты встраивается в голову alembic-цепочки (c2d3e4f5a6b7)."""
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "f5a6b7c8d9e0_export_quota_usage.py"
    )
    src = migration.read_text(encoding="utf-8")
    assert 'revision = "f5a6b7c8d9e0"' in src
    assert 'down_revision = "c2d3e4f5a6b7"' in src
    assert "uq_export_quota_item" in src  # UNIQUE — защита дедупа от гонок


# ---------------- Коммит 10.1: платформа — измерение агрегата ----------------


def test_usage_aggregate_is_per_platform(quota_db, monkeypatch):
    """Коммит 10.1: usage агрегат (user, month, platform) — списания разных
    площадок не смешиваются (Коммит 11 включит kaspi без миграций)."""
    # симулируем вторую квотируемую площадку (как сделает Коммит 11)
    monkeypatch.setattr(quota, "platform_limit", lambda p: 50 if p in ("uzum", "kaspi") else None)

    quota.consume_quota(1, "uzum", _products(30))
    quota.consume_quota(1, "kaspi", _products(20))

    assert quota.get_quota_usage(1, "uzum")["used"] == 30
    assert quota.get_quota_usage(1, "kaspi")["used"] == 20

    # лимит uzum исчерпан независимо от kaspi
    with pytest.raises(quota.QuotaExceededError):
        quota.check_quota(1, "uzum", _products(21, first_id=1000))
    # а kaspi ещё есть запас
    quota.check_quota(1, "kaspi", _products(30, first_id=2000))


def test_items_dedup_is_per_platform_pair(quota_db, monkeypatch):
    """Дедуп — пара (товар, площадка): тот же товар на другой площадке
    в том же месяце списывается отдельно."""
    monkeypatch.setattr(quota, "platform_limit", lambda p: 50 if p in ("uzum", "kaspi") else None)

    products = _products(10)
    assert quota.consume_quota(1, "uzum", products) == 10
    # тот же набор на kaspi — это НОВЫЕ пары, списываются
    assert quota.consume_quota(1, "kaspi", products) == 10
    # повтор на той же площадке — бесплатно
    assert quota.consume_quota(1, "kaspi", products) == 0


def test_usage_table_schema_has_platform():
    """Модель и миграция несут platform в usage-агрегате (реестр схемы)."""
    from database.models import ExportQuotaUsage

    cols = {c.name for c in ExportQuotaUsage.__table__.columns}
    assert "platform" in cols
    uq = next(
        c
        for c in ExportQuotaUsage.__table__.constraints
        if c.__class__.__name__ == "UniqueConstraint"
    )
    assert [c.name for c in uq.columns] == ["user_id", "month", "platform"]


def test_platform_migration_chain():
    """Миграция 10.1 встраивается после f5a6b7c8d9e0 (голова цепочки)."""
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parent.parent
        / "alembic"
        / "versions"
        / "a0b1c2d3e4f5_export_quota_usage_platform.py"
    )
    src = migration.read_text(encoding="utf-8")
    assert 'revision = "a0b1c2d3e4f5"' in src
    assert 'down_revision = "f5a6b7c8d9e0"' in src
    assert 'server_default="uzum"' in src  # существующие строки → uzum
