"""Юнит-тесты ретеншна по расписанию (Коммит 15.1, находка F1).

Контракты ТЗ:
  - beat_schedule содержит purge-kaspi-ops (03:10) и purge-waitlist
    (03:20) — разнесены между собой и с sync-тиком 06:00;
  - purge_old_ops удаляет ТОЛЬКО терминальные статусы (ok/skipped/
    blocked/rolled_back) старше 180 дней; pending/failed переживают
    чистку (retry-цепочка + аудит незавершённых операций);
  - идемпотентность: повторный прогон удаляет 0;
  - purge_stale(months=None) берёт WAITLIST_RETENTION_MONTHS из настроек;
    свежие подписки не трогает; months<1 — защита от стирания всего листа;
  - celery-задачи делегируют в сервисы (queue default, acks_late,
    autoretry, max_retries=3);
  - CLI-скрипт purge_waitlist.py работает через сервис.
"""

from datetime import timedelta

import pytest

import tasks.purge_tasks as purge_tasks
from celery_app import celery_app
from core.time import utcnow
from services import kaspi_write, waitlist

# ---------------------------------------------------------------------------
# Стенд: SQLite-сессия, подменённая в оба сервиса
# ---------------------------------------------------------------------------


@pytest.fixture()
def db(monkeypatch, tmp_path):
    import sqlalchemy as sa

    from database.models import Base

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'purge.db'}")
    Base.metadata.create_all(engine)
    factory = sa.orm.sessionmaker(bind=engine)
    # Сервисы импортируют SessionLocal при вызове? Нет — на уровне модуля:
    monkeypatch.setattr(kaspi_write, "SessionLocal", factory)
    monkeypatch.setattr(waitlist, "SessionLocal", factory)
    return factory


def _op(db, *, days_old: int, status: str, sku: str = "SKU-1") -> None:
    """Операция в ledger с заданным возрастом и статусом."""
    from database.models import KaspiWriteOp

    with db() as session:
        session.add(
            KaspiWriteOp(
                user_id=1,
                job_id="job-1",
                sku=sku,
                idempotency_key=f"key-{status}-{sku}-{days_old}",
                status=status,
                created_at=utcnow() - timedelta(days=days_old),
            )
        )
        session.commit()


# ---------------------------------------------------------------------------
# Расписание beat
# ---------------------------------------------------------------------------


def test_beat_schedule_contains_both_purge_entries():
    """03:10 kaspi-ops и 03:20 waitlist — разнесены между собой и с тиком 06:00."""
    schedule = celery_app.conf.beat_schedule

    kaspi = schedule.get("purge-kaspi-ops")
    assert kaspi and kaspi["task"] == "tasks.purge_kaspi_ops"
    assert kaspi["schedule"].hour == {3} and kaspi["schedule"].minute == {10}

    wl = schedule.get("purge-waitlist")
    assert wl and wl["task"] == "tasks.purge_waitlist"
    assert wl["schedule"].hour == {3} and wl["schedule"].minute == {20}

    # Тик остаётся на 06:00 и не совпадает по минуте ни с одной чисткой
    tick = schedule["sync-daily-tick"]
    assert tick["schedule"].hour == {6} and tick["schedule"].minute == {0}
    slots = {
        (frozenset(kaspi["schedule"].hour), frozenset(kaspi["schedule"].minute)),
        (frozenset(wl["schedule"].hour), frozenset(wl["schedule"].minute)),
        (frozenset(tick["schedule"].hour), frozenset(tick["schedule"].minute)),
    }
    assert len(slots) == 3


def test_purge_tasks_routed_to_default_queue():
    routes = celery_app.conf.task_routes
    for name in ("tasks.purge_kaspi_ops", "tasks.purge_waitlist"):
        assert routes[name]["queue"] == "default"


def test_purge_tasks_retry_semantics():
    """ТЗ: autoretry_for=(Exception,), backoff, max_retries=3, acks_late."""
    for task in (purge_tasks.purge_kaspi_ops, purge_tasks.purge_waitlist):
        assert task.acks_late is True
        assert task.max_retries == 3
        assert task.autoretry_for == (Exception,)
        assert task.retry_backoff


# ---------------------------------------------------------------------------
# kaspi_write_ops: только терминальные и только старше cutoff
# ---------------------------------------------------------------------------


def test_purge_old_ops_keeps_pending_and_failed(db):
    """pending/failed НЕ удаляются никогда — даже старше 180 дней."""
    _op(db, days_old=400, status="pending")
    _op(db, days_old=400, status="failed", sku="SKU-2")

    removed = kaspi_write.purge_old_ops()

    assert removed == 0
    from database.models import KaspiWriteOp

    with db() as session:
        statuses = sorted(op.status for op in session.query(KaspiWriteOp).all())
    assert statuses == ["failed", "pending"]


def test_purge_old_ops_removes_only_stale_terminal(db):
    """Терминальные старше 180 дней удаляются; свежие и pending остаются."""
    _op(db, days_old=400, status="ok", sku="OLD-OK")
    _op(db, days_old=400, status="skipped", sku="OLD-SKIP")
    _op(db, days_old=400, status="blocked", sku="OLD-BLOCK")
    _op(db, days_old=400, status="rolled_back", sku="OLD-RB")
    _op(db, days_old=10, status="ok", sku="NEW-OK")  # свежая — живёт
    _op(db, days_old=400, status="pending", sku="OLD-PEND")  # незавершённая — живёт

    removed = kaspi_write.purge_old_ops()

    assert removed == 4
    from database.models import KaspiWriteOp

    with db() as session:
        skus = sorted(op.sku for op in session.query(KaspiWriteOp).all())
    assert skus == ["NEW-OK", "OLD-PEND"]


def test_purge_old_ops_idempotent(db):
    """Повторный прогон по уже очищенному ledger'у удаляет 0."""
    _op(db, days_old=400, status="ok")
    assert kaspi_write.purge_old_ops() == 1
    assert kaspi_write.purge_old_ops() == 0


# ---------------------------------------------------------------------------
# waitlist: политика из настроек, идемпотентность, защита от вытирания
# ---------------------------------------------------------------------------


def _signup(db, email: str, months_old: float) -> None:
    from database.models import WaitlistSignup

    with db() as session:
        session.add(
            WaitlistSignup(
                email=email,
                utm={},
                created_at=utcnow() - timedelta(days=30 * months_old),
            )
        )
        session.commit()


def test_purge_stale_defaults_to_settings_months(db, monkeypatch):
    """months=None → WAITLIST_RETENTION_MONTHS из настроек (единая политика)."""
    from core.config import settings

    _signup(db, "old@example.io", months_old=13)  # старше 12 мес.
    _signup(db, "fresh@example.io", months_old=2)  # свежая — живёт

    monkeypatch.setattr(settings, "WAITLIST_RETENTION_MONTHS", 12, raising=False)
    assert waitlist.purge_stale() == 1

    from database.models import WaitlistSignup

    with db() as session:
        emails = [row.email for row in session.query(WaitlistSignup).all()]
    assert emails == ["fresh@example.io"]


def test_purge_stale_explicit_months_wins(db):
    _signup(db, "old@example.io", months_old=13)
    assert waitlist.purge_stale(months=6) == 1
    assert waitlist.purge_stale(months=6) == 0  # идемпотентно


def test_purge_stale_guard_against_zero_months(db, monkeypatch):
    """WAITLIST_RETENTION_MONTHS=0 (опечатка в .env) не стирает весь лист."""
    from core.config import settings

    _signup(db, "a@example.io", months_old=36)
    monkeypatch.setattr(settings, "WAITLIST_RETENTION_MONTHS", 0, raising=False)
    assert waitlist.purge_stale() == 0

    from database.models import WaitlistSignup

    with db() as session:
        assert session.query(WaitlistSignup).count() == 1


# ---------------------------------------------------------------------------
# Celery-задачи делегируют в сервисы
# ---------------------------------------------------------------------------


def test_purge_kaspi_ops_task_delegates(monkeypatch):
    calls = []
    monkeypatch.setattr(kaspi_write, "purge_old_ops", lambda: calls.append(1) or 7)
    assert purge_tasks.purge_kaspi_ops.apply(throw=True).get() == 7
    assert calls == [1]


def test_purge_waitlist_task_delegates(monkeypatch):
    calls = []
    monkeypatch.setattr(waitlist, "purge_stale", lambda *a, **kw: calls.append(kw) or 3)
    assert purge_tasks.purge_waitlist.apply(throw=True).get() == 3
    # Без аргументов: политика из настроек, а не магическое число в задаче
    assert calls == [{}]


# ---------------------------------------------------------------------------
# CLI-скрипт работает через сервис
# ---------------------------------------------------------------------------


def test_cli_script_delegates_to_service(monkeypatch, tmp_path):
    """scripts/purge_waitlist.py без аргументов = плановая чистка по политике."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "scripts" / "purge_waitlist.py"
    spec = importlib.util.spec_from_file_location("ops_script_purge_waitlist_c151", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    deleted = []
    # Сервис вызывается ровно с эффективным числом месяцев из настроек;
    # argparse читает sys.argv — подменяем на чистый вызов без флагов
    monkeypatch.setattr("sys.argv", ["purge_waitlist.py"])
    monkeypatch.setattr(mod, "_find_stale", lambda months: [])
    monkeypatch.setattr("services.waitlist.purge_stale", lambda months: deleted.append(months) or 0)
    from core.config import settings

    assert mod.main() == 0  # ничего не найдено — выход 0
    assert deleted == []  # purge_stale не звали (строк нет)

    # Теперь со строками: сервис получает месяцы политики
    class _Row:
        email = "old@example.io"
        consent_at = None
        utm = {}

    monkeypatch.setattr(mod, "_find_stale", lambda months: [_Row()])
    # Заглушка честно «удаляет» всё найденное → выход 0
    monkeypatch.setattr("services.waitlist.purge_stale", lambda months: deleted.append(months) or 1)
    assert mod.main() == 0
    assert deleted == [settings.WAITLIST_RETENTION_MONTHS]
