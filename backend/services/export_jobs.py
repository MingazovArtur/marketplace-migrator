"""Реестр фоновых XLSX-экспортов (R59): CAS-статы + идемпотентность redelivery.

Зачем: R58 включил task_acks_late + task_reject_on_worker_lost глобально
(at-least-once) — упавший воркер больше не теряет задачу, брокер доставляет
её повторно. Повторный прогон генерации сам по себе не страшен (файл
перезаписывается, имя = task_id; квота дедуплицируется по парам
товар+площадка), но событие воронки «constructor_export» ушло бы дважды,
а без единого статуса джобы невозможно отличить «повторная доставка» от
«первый запуск».

Механика (CAS — compare-and-swap одним UPDATE, без SELECT-then-UPDATE):
  create_job(task_id, user_id, platform)  — INSERT pending (роутер до
      apply_async; IntegrityError = строка уже есть, это нормально);
  claim_job(task_id, ...)                 — UPDATE ... WHERE status='pending'
      → rowcount 1 = мы первые, выполняем; 0 = уже running/done/failed →
      вызывающий завершается no-op;
  finish_job(task_id, status)             — UPDATE ... WHERE status='running'
      → терминальный статус; rowcount 0 = джобу уже закрыли (не должно
      случаться, но код не падает);
  purge_old_jobs()                        — ретеншн 30 дней (статус не важен:
      джобы старше месяца мертвы, файлы экспортов живут 24 ч).

Прямой вызов задачи без строки (юнит-тесты, резервный контур) не ломается:
claim_job сначала создаёт pending-строку, затем делает CAS.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError

from database.models import ExportJob
from database.session import SessionLocal

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

# Ретеншн реестра: 30 дней. Файлы экспортов живут 24 ч (EXPORTS_TTL_SEC),
# задачи-результаты в Redis — столько же; джоба старше месяца нужна разве
# что для разового разбора инцидента.
EXPORT_JOBS_RETENTION_DAYS = 30


def create_job(task_id: str, user_id: int, platform: str) -> None:
    """INSERT строки-джобы со статусом pending (идемпотентно по PK).

    Роутер вызывает ДО apply_async: строка живёт, даже если воркер так и не
    взял задачу (наблюдаемость), а claim в задаче — единая точка перехода
    pending → running. IntegrityError (повторный apply с тем же task_id)
    — штатная ситуация, не ошибка.
    """
    with SessionLocal() as db:
        try:
            db.add(
                ExportJob(
                    id=str(task_id),
                    user_id=int(user_id),
                    platform=str(platform),
                    status=STATUS_PENDING,
                )
            )
            db.commit()
        except IntegrityError:
            db.rollback()


def claim_job(task_id: str, user_id: int | None = None, platform: str | None = None) -> bool:
    """CAS pending → running. True = задача выполняется этой доставкой.

    False = повторная доставка (или джоба уже закрыта) — вызывающий обязан
    завершиться no-op, не повторяя генерацию и побочные эффекты.
    """
    job_id = str(task_id)
    with SessionLocal() as db:
        # Прямой вызов без предварительного create_job (тесты/резервный
        # контур): создаём строку сами — без неё CAS всегда был бы 0.
        exists = db.get(ExportJob, job_id)
        if not exists:
            try:
                db.add(
                    ExportJob(
                        id=job_id,
                        user_id=int(user_id or 0),
                        platform=str(platform or ""),
                        status=STATUS_PENDING,
                    )
                )
                db.commit()
            except IntegrityError:
                # Конкурентная доставка вставила первой — идём в CAS ниже
                db.rollback()

        res = db.execute(
            update(ExportJob)
            .where(ExportJob.id == job_id, ExportJob.status == STATUS_PENDING)
            .values(status=STATUS_RUNNING, updated_at=datetime.now(UTC))
        )
        db.commit()
        claimed = (res.rowcount or 0) == 1
        if not claimed:
            current = db.get(ExportJob, job_id)
            logger.info(
                "export_jobs: claim %s отклонён — статус %s (повторная доставка → no-op)",
                job_id,
                getattr(current, "status", None),
            )
        return claimed


def finish_job(task_id: str, status: str = STATUS_DONE) -> bool:
    """CAS running → done|failed. True = переход выполнен этой доставкой."""
    if status not in (STATUS_DONE, STATUS_FAILED):
        raise ValueError(f"Недопустимый терминальный статус export_jobs: {status!r}")
    with SessionLocal() as db:
        res = db.execute(
            update(ExportJob)
            .where(ExportJob.id == str(task_id), ExportJob.status == STATUS_RUNNING)
            .values(status=status, updated_at=datetime.now(UTC))
        )
        db.commit()
        return (res.rowcount or 0) == 1


def get_job_status(task_id: str) -> str | None:
    """Текущий статус джобы (для лога no-op и диагностики)."""
    with SessionLocal() as db:
        job = db.get(ExportJob, str(task_id))
        return getattr(job, "status", None) if job else None


def purge_old_jobs(days: int = EXPORT_JOBS_RETENTION_DAYS) -> int:
    """Удалить строки реестра старше N дней. Возвращает число удалённых."""
    cutoff = datetime.now(UTC) - timedelta(days=max(1, int(days)))
    with SessionLocal() as db:
        res = db.execute(delete(ExportJob).where(ExportJob.created_at < cutoff))
        db.commit()
        removed = res.rowcount or 0
        if removed:
            logger.info("🧹 export_jobs: удалено записей старше %s дн.: %d", days, removed)
        return removed
