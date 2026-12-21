"""R59 (N1 ревью 21.12): реестр export_jobs — CAS-статусы и ретеншн.

Проверяются: claim на отсутствующей строке создаёт её (прямой вызов
задачи без роутера), повторный claim отклоняется, finish требует running,
недопустимый терминальный статус отвергается, purge_old_jobs удаляет
только старые строки.
"""

from datetime import UTC, datetime, timedelta

import pytest

from database.models import ExportJob
from database.session import SessionLocal, engine
from services import export_jobs


@pytest.fixture(autouse=True)
def _export_jobs_table():
    ExportJob.__table__.create(bind=engine, checkfirst=True)
    yield
    with SessionLocal() as db:
        db.query(ExportJob).delete()
        db.commit()


def test_claim_creates_missing_row_then_cas():
    """Прямой вызов задачи (без create_job из роутера) не ломается:
    claim сам создаёт pending-строку и забирает её."""
    assert export_jobs.get_job_status("direct-1") is None
    assert export_jobs.claim_job("direct-1", 42, "ozon") is True
    assert export_jobs.get_job_status("direct-1") == "running"


def test_second_claim_rejected_while_running():
    export_jobs.create_job("job-1", 42, "ozon")
    assert export_jobs.claim_job("job-1", 42, "ozon") is True
    # Повторная доставка: CAS не проходит — no-op
    assert export_jobs.claim_job("job-1", 42, "ozon") is False
    assert export_jobs.get_job_status("job-1") == "running"


def test_finish_requires_running_and_validates_status():
    export_jobs.create_job("job-2", 42, "ozon")
    assert export_jobs.claim_job("job-2", 42, "ozon") is True
    assert export_jobs.finish_job("job-2", export_jobs.STATUS_DONE) is True
    # Повторный finish уже не срабатывает (done — терминальный)
    assert export_jobs.finish_job("job-2", export_jobs.STATUS_DONE) is False

    with pytest.raises(ValueError):
        export_jobs.finish_job("job-2", "not-a-status")


def test_purge_old_jobs_keeps_fresh_rows():
    export_jobs.create_job("old-1", 42, "ozon")
    export_jobs.create_job("fresh-1", 42, "ozon")
    with SessionLocal() as db:
        db.get(ExportJob, "old-1").created_at = datetime.now(UTC) - timedelta(days=31)
        db.commit()

    assert export_jobs.purge_old_jobs(days=30) == 1
    assert export_jobs.get_job_status("old-1") is None
    assert export_jobs.get_job_status("fresh-1") == "pending"
