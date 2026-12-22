"""Реестр фоновых XLSX-экспортов (R59/R60): CAS-статы, идемпотентность
redelivery и lease-перехват зависших running-джоб.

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
  claim_job(task_id, ...)                 — CAS#1 pending → running
      (attempt += 1, lease_expires_at = now + EXPORT_LEASE_TTL_SEC);
      rowcount 1 = мы первые, выполняем. CAS#2 — перехват протухшего
      lease: UPDATE ... WHERE status='running' AND lease_expires_at < now
      → новый lease, attempt += 1 (воркер, забравший джобу, умер, а
      доставка пришла позже — requeue после kill -9, visibility_timeout
      Redis-брокера, рестарт стека). 0 по обоим CAS = повторная доставка
      при живом lease (или джоба уже закрыта) → вызывающий завершается
      no-op. Возвращает attempt (токен доставки) или None;
  finish_job(task_id, status, attempt)    — CAS running → done|failed
      ТОЛЬКО с текущим attempt: опоздавший первый воркер не закрывает
      джобу поверх перехвата (rowcount 0 → событие воронки не эмитится);
  purge_old_jobs()                        — ретеншн 30 дней (статус не важен:
      джобы старше месяца мертвы, файлы экспортов живут 24 ч).

TTL > p99 генерации (замер — docs §26.4), поэтому heartbeat не нужен:
живой воркер никогда не теряет lease, а протухший — только у мёртвого.
Быстрая повторная доставка (requeue сразу после падения процесса) видит
ЖИВОЙ lease и завершается no-op — как и в R59: задача не выполняется
дважды, пользователь повторяет запрос (новый task_id = новая джоба).

Прямой вызов задачи без строки (юнит-тесты, резервный контур) не ломается:
claim_job сначала создаёт pending-строку, затем делает CAS.
"""

import logging
from datetime import timedelta

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError

from core.config import settings
from core.time import utcnow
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


def claim_job(task_id: str, user_id: int | None = None, platform: str | None = None) -> int | None:
    """Забрать джобу: CAS#1 pending → running, CAS#2 — перехват протухшего lease.

    Возвращает attempt (номер доставки = токен для finish_job) или None:
    None = повторная доставка при живом lease либо джоба уже закрыта —
    вызывающий обязан завершиться no-op, не повторяя генерацию и побочные
    эффекты.
    """
    job_id = str(task_id)
    ttl = max(0, int(settings.EXPORT_LEASE_TTL_SEC))
    now = utcnow()
    lease_until = now + timedelta(seconds=ttl)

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

        # CAS#1: первый запуск pending → running (аренда + токен доставки)
        res = db.execute(
            update(ExportJob)
            .where(ExportJob.id == job_id, ExportJob.status == STATUS_PENDING)
            .values(
                status=STATUS_RUNNING,
                attempt=ExportJob.attempt + 1,
                lease_expires_at=lease_until,
                updated_at=now,
            )
        )
        claimed = (res.rowcount or 0) == 1

        # CAS#2: перехват протухшего lease — джоба running, но аренда
        # истекла (воркер умер после claim). NULL-lease не перехватывается
        # (строки до R60 / не-running).
        if not claimed:
            res = db.execute(
                update(ExportJob)
                .where(
                    ExportJob.id == job_id,
                    ExportJob.status == STATUS_RUNNING,
                    ExportJob.lease_expires_at < now,
                )
                .values(
                    attempt=ExportJob.attempt + 1,
                    lease_expires_at=lease_until,
                    updated_at=now,
                )
            )
            claimed = (res.rowcount or 0) == 1
            if claimed:
                logger.warning(
                    "export_jobs: перехвачен протухший lease джобы %s "
                    "(воркер умер после claim; повторная доставка добила её)",
                    job_id,
                )
        db.commit()

        if not claimed:
            current = db.get(ExportJob, job_id)
            logger.info(
                "export_jobs: claim %s отклонён — статус %s, lease жив "
                "(повторная доставка → no-op)",
                job_id,
                getattr(current, "status", None),
            )
            return None

        # attempt после нашего CAS: identity map истёк после commit,
        # доступ к атрибуту перечитывает строку из БД
        return db.get(ExportJob, job_id).attempt


def finish_job(task_id: str, status: str, attempt: int) -> bool:
    """CAS running → done|failed ТОЛЬКО с текущим attempt (токеном доставки).

    True = переход выполнен этой доставкой (событие воронки эмитить можно
    только здесь). False = attempt не совпадает (джобу перехватили —
    опоздавший воркер не закрывает её поверх чужого lease) либо джоба
    уже закрыта.
    """
    if status not in (STATUS_DONE, STATUS_FAILED):
        raise ValueError(f"Недопустимый терминальный статус export_jobs: {status!r}")
    with SessionLocal() as db:
        res = db.execute(
            update(ExportJob)
            .where(
                ExportJob.id == str(task_id),
                ExportJob.status == STATUS_RUNNING,
                ExportJob.attempt == int(attempt),
            )
            .values(status=status, lease_expires_at=None, updated_at=utcnow())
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
    cutoff = utcnow() - timedelta(days=max(1, int(days)))
    with SessionLocal() as db:
        res = db.execute(delete(ExportJob).where(ExportJob.created_at < cutoff))
        db.commit()
        removed = res.rowcount or 0
        if removed:
            logger.info("🧹 export_jobs: удалено записей старше %s дн.: %d", days, removed)
        return removed
