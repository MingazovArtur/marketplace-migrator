"""R59/R60: реестр export_jobs — CAS-статусы, lease и ретеншн.

Проверяются: claim на отсутствующей строке создаёт её (прямой вызов
задачи без роутера), повторный claim при живом lease отклоняется,
протухший lease перехватывается повторной доставкой (R60), finish
требует running + текущий attempt (опоздавший воркер отклонён),
недопустимый терминальный статус отвергается, purge_old_jobs удаляет
только старые строки.
"""

from datetime import timedelta

import pytest

from core.config import settings
from core.time import utcnow
from database.models import ExportJob
from database.session import SessionLocal, engine
from services import export_jobs


@pytest.fixture(autouse=True)
def _export_jobs_table():
    # drop+create, а не create(checkfirst): юнит-БД — персистентный файл
    # (/tmp/mm-unit-tests.db), таблица могла быть создана прошлыми прогонами
    # со старой схемой (до attempt/lease_expires_at) — пересоздание
    # самовосстанавливает схему под текущую модель.
    ExportJob.__table__.drop(bind=engine, checkfirst=True)
    ExportJob.__table__.create(bind=engine)
    yield
    with SessionLocal() as db:
        db.query(ExportJob).delete()
        db.commit()


def _expire_lease(job_id: str) -> None:
    """Симуляция «воркер умер, lease истёк»: сдвинуть аренду в прошлое."""
    with SessionLocal() as db:
        job = db.get(ExportJob, job_id)
        job.lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()


def test_claim_creates_missing_row_then_cas():
    """Прямой вызов задачи (без create_job из роутера) не ломается:
    claim сам создаёт pending-строку и забирает её (attempt 1)."""
    assert export_jobs.get_job_status("direct-1") is None
    assert export_jobs.claim_job("direct-1", 42, "ozon") == 1
    assert export_jobs.get_job_status("direct-1") == "running"


def test_second_claim_rejected_while_lease_live():
    """Живой lease не перехватывается: быстрая повторная доставка
    (requeue сразу после падения процесса) — no-op, attempt не растёт."""
    export_jobs.create_job("job-1", 42, "ozon")
    assert export_jobs.claim_job("job-1", 42, "ozon") == 1
    # Повторная доставка при живом lease: оба CAS не проходят — no-op
    assert export_jobs.claim_job("job-1", 42, "ozon") is None
    assert export_jobs.get_job_status("job-1") == "running"
    with SessionLocal() as db:
        assert db.get(ExportJob, "job-1").attempt == 1


def test_stale_lease_reclaimed_by_redelivery():
    """R60 (ТЗ 21.1): крах воркера после claim → lease протух → повторная
    доставка перехватывает джобу (attempt 2) и может завершить её."""
    export_jobs.create_job("job-r", 42, "ozon")
    first = export_jobs.claim_job("job-r", 42, "ozon")
    assert first == 1

    _expire_lease("job-r")  # время прошло — аренда мертва

    second = export_jobs.claim_job("job-r", 42, "ozon")
    assert second == 2  # перехват: тот же task_id, новый токен доставки
    assert export_jobs.get_job_status("job-r") == "running"
    assert export_jobs.finish_job("job-r", export_jobs.STATUS_DONE, second) is True


def test_late_finish_rejected_after_reclaim():
    """Опоздавший первый воркер не закрывает джобу поверх перехвата:
    finish со старым attempt отклонён, событие воронки эмитится только
    на выигранный finish."""
    export_jobs.create_job("job-l", 42, "ozon")
    stale_attempt = export_jobs.claim_job("job-l", 42, "ozon")
    _expire_lease("job-l")
    fresh_attempt = export_jobs.claim_job("job-l", 42, "ozon")
    assert fresh_attempt != stale_attempt

    # первый воркер «очнулся» и пытается закрыть чужой lease
    assert export_jobs.finish_job("job-l", export_jobs.STATUS_DONE, stale_attempt) is False
    assert export_jobs.get_job_status("job-l") == "running"

    # выигрывает текущий держатель lease
    assert export_jobs.finish_job("job-l", export_jobs.STATUS_DONE, fresh_attempt) is True
    assert export_jobs.get_job_status("job-l") == "done"
    # повторный finish (уже терминальная) — тоже отклонён
    assert export_jobs.finish_job("job-l", export_jobs.STATUS_DONE, fresh_attempt) is False


def test_finish_requires_running_and_validates_status():
    export_jobs.create_job("job-2", 42, "ozon")
    attempt = export_jobs.claim_job("job-2", 42, "ozon")
    assert export_jobs.finish_job("job-2", export_jobs.STATUS_DONE, attempt) is True
    # Повторный finish уже не срабатывает (done — терминальный)
    assert export_jobs.finish_job("job-2", export_jobs.STATUS_DONE, attempt) is False

    with pytest.raises(ValueError):
        export_jobs.finish_job("job-2", "not-a-status", attempt)


def test_ttl_came_from_config():
    """Lease живёт настройки.EXPORT_LEASE_TTL_SEC (конфиг, дефолт 900 —
    замер-обоснование в docs §26.4), а не захардкожен в сервисе."""
    assert settings.EXPORT_LEASE_TTL_SEC == 900
    export_jobs.create_job("job-ttl", 42, "ozon")
    export_jobs.claim_job("job-ttl", 42, "ozon")
    with SessionLocal() as db:
        lease = db.get(ExportJob, "job-ttl").lease_expires_at
    assert lease is not None
    # хранилище — naive-UTC (core.time.utcnow, см. докстринг хелпера)
    assert lease - utcnow() > timedelta(seconds=890)


def test_purge_old_jobs_keeps_fresh_rows():
    export_jobs.create_job("old-1", 42, "ozon")
    export_jobs.create_job("fresh-1", 42, "ozon")
    with SessionLocal() as db:
        db.get(ExportJob, "old-1").created_at = utcnow() - timedelta(days=31)
        db.commit()

    assert export_jobs.purge_old_jobs(days=30) == 1
    assert export_jobs.get_job_status("old-1") is None
    assert export_jobs.get_job_status("fresh-1") == "pending"
