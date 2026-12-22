"""Реестр write-джоб Uzum: lease/CAS по образцу export_jobs (Коммит 14).

Та же механика, что services/export_jobs.py (R59/R60 → ТЗ Коммита 14
«джобы с lease/CAS по образцу export_jobs: перехват протухшего lease,
finish по attempt»), со статусом preview перед постановкой в очередь:

  create_job(user_id, shop_id, kind, payload) — INSERT preview (роутер
      preview: ops + дифф + guards фиксируются снапшотом);
  queue_job(job_id)     — CAS preview → queued (commit: confirm_guards и
      consent проверены, задача поставлена в очередь uzum_api);
  claim_job(job_id)     — CAS#1 queued → running (attempt += 1,
      lease_expires_at = now + UZUM_WRITE_LEASE_TTL_SEC); CAS#2 —
      перехват протухшего lease (running + lease_expires_at < now).
      None = повторная доставка при живом lease либо джоба закрыта →
      вызывающий обязан завершиться no-op;
  finish_job(job_id, status, attempt) — CAS running → done|failed
      ТОЛЬКО с текущим attempt: опоздавший первый воркер не закрывает
      джобу поверх перехвата; True = событие воронки эмитить можно
      только здесь (ровно одно на джобу).

TTL > p99 батча (обоснование — docs/engineering.md §27.7): heartbeat
не нужен, живой воркер не теряет lease.
"""

import logging
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from core.config import settings
from core.time import utcnow
from database.models import UzumJob
from database.session import SessionLocal

logger = logging.getLogger(__name__)

STATUS_PREVIEW = "preview"
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

UZUM_JOBS_RETENTION_DAYS = 30


def create_job(user_id: int, shop_id: int | None, kind: str, payload: dict, job_id: str) -> None:
    """INSERT джобы-превью (payload = снапшот ops/rows/guards)."""
    with SessionLocal() as db:
        try:
            db.add(
                UzumJob(
                    id=str(job_id),
                    user_id=int(user_id),
                    shop_id=int(shop_id) if shop_id is not None else None,
                    kind=str(kind),
                    status=STATUS_PREVIEW,
                    payload=payload,
                )
            )
            db.commit()
        except IntegrityError:
            db.rollback()


def get_job(job_id: str) -> UzumJob | None:
    """Строка джобы (отсоединённая; payload уже загружен)."""
    with SessionLocal() as db:
        row = db.get(UzumJob, str(job_id))
        if row is None:
            return None
        db.expunge(row)
        return row


def queue_job(job_id: str) -> bool:
    """CAS preview → queued (commit). False — джоба не в preview."""
    with SessionLocal() as db:
        res = db.execute(
            update(UzumJob)
            .where(UzumJob.id == str(job_id), UzumJob.status == STATUS_PREVIEW)
            .values(status=STATUS_QUEUED, updated_at=utcnow())
        )
        db.commit()
        return (res.rowcount or 0) == 1


def retry_queue(job_id: str) -> bool:
    """Повторная постановка завершённой джобы: done|failed → queued.

    Вызывается uzum_write.retry после перевода failed-операций ledger
    в pending. attempt продолжает расти (claim → +1): токен доставки
    прежней доставки не закроет джобу поверх новой.
    """
    with SessionLocal() as db:
        res = db.execute(
            update(UzumJob)
            .where(UzumJob.id == str(job_id), UzumJob.status.in_((STATUS_DONE, STATUS_FAILED)))
            .values(status=STATUS_QUEUED, result=None, error=None, updated_at=utcnow())
        )
        db.commit()
        return (res.rowcount or 0) == 1


def claim_job(job_id: str) -> int | None:
    """Забрать джобу: CAS#1 queued → running, CAS#2 — перехват протухшего lease.

    Возвращает attempt (токен доставки для finish_job) или None (no-op).
    """
    jid = str(job_id)
    ttl = max(0, int(settings.UZUM_WRITE_LEASE_TTL_SEC))
    now = utcnow()
    lease_until = now + timedelta(seconds=ttl)

    with SessionLocal() as db:
        res = db.execute(
            update(UzumJob)
            .where(UzumJob.id == jid, UzumJob.status == STATUS_QUEUED)
            .values(
                status=STATUS_RUNNING,
                attempt=UzumJob.attempt + 1,
                lease_expires_at=lease_until,
                updated_at=now,
            )
        )
        claimed = (res.rowcount or 0) == 1

        if not claimed:
            # CAS#2: перехват протухшего lease — джоба running, но воркер,
            # забравший её, умер (requeue после kill -9, visibility_timeout)
            res = db.execute(
                update(UzumJob)
                .where(
                    UzumJob.id == jid,
                    UzumJob.status == STATUS_RUNNING,
                    UzumJob.lease_expires_at < now,
                )
                .values(
                    attempt=UzumJob.attempt + 1,
                    lease_expires_at=lease_until,
                    updated_at=now,
                )
            )
            claimed = (res.rowcount or 0) == 1
            if claimed:
                logger.warning(
                    "uzum_jobs: перехвачен протухший lease джобы %s "
                    "(воркер умер после claim; повторная доставка добила её)",
                    jid,
                )
        db.commit()

        if not claimed:
            current = db.get(UzumJob, jid)
            logger.info(
                "uzum_jobs: claim %s отклонён — статус %s, lease жив (no-op)",
                jid,
                getattr(current, "status", None),
            )
            return None

        return db.get(UzumJob, jid).attempt


def finish_job(job_id: str, status: str, attempt: int) -> bool:
    """CAS running → done|failed ТОЛЬКО с текущим attempt.

    True = переход выполнен этой доставкой (эмит воронки — только здесь).
    """
    if status not in (STATUS_DONE, STATUS_FAILED):
        raise ValueError(f"Недопустимый терминальный статус uzum_jobs: {status!r}")
    with SessionLocal() as db:
        res = db.execute(
            update(UzumJob)
            .where(
                UzumJob.id == str(job_id),
                UzumJob.status == STATUS_RUNNING,
                UzumJob.attempt == int(attempt),
            )
            .values(status=status, lease_expires_at=None, updated_at=utcnow())
        )
        db.commit()
        return (res.rowcount or 0) == 1


def set_result(job_id: str, result: dict, error: str | None = None) -> None:
    """Записать итог {ok, failed, skipped, blocked, pending} (до finish)."""
    with SessionLocal() as db:
        db.get(UzumJob, str(job_id))  # noqa: B018 — фиксация наличия строки
        db.execute(
            update(UzumJob)
            .where(UzumJob.id == str(job_id))
            .values(result=result, error=(error[:512] if error else None), updated_at=utcnow())
        )
        db.commit()


def purge_old_jobs(days: int = UZUM_JOBS_RETENTION_DAYS) -> int:
    """Ретеншн реестра: 30 дней (ledger живёт дольше — 180)."""
    cutoff = utcnow() - timedelta(days=max(1, int(days)))
    from sqlalchemy import delete

    with SessionLocal() as db:
        res = db.execute(delete(UzumJob).where(UzumJob.created_at < cutoff))
        db.commit()
        removed = res.rowcount or 0
    if removed:
        logger.info("🧹 uzum_jobs: удалено джоб старше %s дн.: %d", days, removed)
    return removed
