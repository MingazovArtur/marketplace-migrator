"""Тяжёлый XLSX-экспорт в выделенной очереди xlsx_export (изолирует openpyxl)."""

import logging
import time
import uuid
from pathlib import Path

from celery_app import celery_app
from services import export_jobs
from services.xlsx_generator import generate_export

logger = logging.getLogger(__name__)

EXPORTS_DIR = Path("/app/media/exports")

# Сколько живёт файл экспорта на диске. Синхронизировано с TTL Redis-ключа
# владельца задачи: routers/export/_support.py:EXPORT_TASK_TTL_SEC (24 ч)
EXPORTS_TTL_SEC = 24 * 3600


def _cleanup_old_exports(exports_dir: Path | None = None, ttl_sec: int = EXPORTS_TTL_SEC) -> int:
    """
    Ленивая чистка каталога экспортов (R30, С-7 ревью): удаляет файлы
    старше ttl_sec, возвращает число удалённых.

    В стеке нет celery-beat, поэтому чистка привязана к моменту сохранения
    нового экспорта: каждая завершённая выгрузка заодно подметает
    просроченные файлы (в т.ч. чужих задач). Ошибки чистки не должны
    валить сам экспорт — логируем и продолжаем.
    """
    directory = Path(exports_dir) if exports_dir else EXPORTS_DIR
    try:
        if not directory.is_dir():
            return 0
        cutoff = time.time() - ttl_sec
        removed = 0
        for entry in directory.iterdir():
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            except OSError as e:
                logger.warning(f"🧹 Чистка: не удалось удалить {entry.name}: {e}")
        if removed:
            logger.info(f"🧹 Чистка экспортов: удалено {removed} файлов старше {ttl_sec // 3600} ч")
        return removed
    except OSError as e:
        logger.warning(f"🧹 Чистка экспортов пропущена: {e}")
        return 0


def _ensure_exports_dir() -> Path:
    """Создаёт каталог экспортов при первом запуске задачи (без side-effect на импорте)."""
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return EXPORTS_DIR


@celery_app.task(bind=True, name="tasks.generate_xlsx_export_task")
def generate_xlsx_export_task(
    self,
    products: list,
    specs_by_category: dict,
    platform: str,
    user_id: int,
    constructor_cards: int = 0,
):
    """
    Фоновая генерация тяжёлых XLSX/ZIP отчётов и шаблонов в выделенной очереди xlsx_export.
    Изолирует openpyxl от основного веб-процесса FastAPI.

    constructor_cards (Коммит 16.1) — сколько из товаров в партии являются
    карточками конструктора: роут считает по ORM-признаку Product.constructor
    и передаёт сюда, чтобы после успешной генерации замкнуть воронку
    событием constructor_export (в product_dicts признака нет).

    R59 (N1 ревью 21.12): идемпотентность redelivery. Celery с
    task_acks_late (+ reject_on_worker_lost) доставляет задачу повторно
    после падения воркера — повторный прогон не должен плодить файлы и
    события. Джоба claim'ится CAS-ом pending → running (services/
    export_jobs.py): вторая доставка того же task_id видит не-pending и
    завершается no-op, не вызывая генератор.

    R60 (ТЗ 21.1): claim арендует джобу (lease_expires_at = now +
    EXPORT_LEASE_TTL_SEC, attempt += 1). Повторная доставка с ПРОТУХШИМ
    lease перехватывает зависший running и завершает его; finish_job
    принимает только текущий attempt — опоздавший первый воркер не
    закрывает джобу поверх перехвата, событие воронки — ровно одно.
    """
    # В eager-режиме и при прямом вызове request.id может быть None —
    # генерируем уникальный id, чтобы каждая такая «доставка» была своей
    # джобой (ложных no-op быть не должно).
    job_id = self.request.id or f"direct-{uuid.uuid4().hex}"

    attempt = export_jobs.claim_job(job_id, user_id, platform)
    if attempt is None:
        job_status = export_jobs.get_job_status(job_id)
        reason = "job_already_claimed" if job_status == "running" else "job_already_finished"
        logger.warning(
            f"♻️ Повторная доставка export-задачи {job_id}: джоба в статусе "
            f"{job_status!r}, lease жив — no-op (R59/R60, redelivery idempotency)"
        )
        return {
            "status": "skipped",
            "reason": reason,
            "job_status": job_status,
            "platform": platform,
            "user_id": user_id,
        }

    t0 = time.perf_counter()
    total = len(products)
    logger.info(
        f"📊 Старт фоновой генерации XLSX для платформы '{platform}' (товаров: {total}, user={user_id})"
    )

    self.update_state(
        state="PROGRESS",
        meta={
            "total": total,
            "done": 0,
            "percent": 0,
            "message": "Сборка структуры openpyxl...",
            # Владелец в meta — для IDOR-проверки статуса задачи до её завершения
            # (get_progress эти поля наружу не отдаёт)
            "user_id": user_id,
        },
    )

    try:
        data, filename = generate_export(products, specs_by_category, platform, user_id=user_id)

        # Сохранение файла на общий том /app/media/exports
        file_path = _ensure_exports_dir() / f"{job_id}_{filename}"
        with open(file_path, "wb") as f:
            f.write(data)

        # Коммит 10: списание бесплатного лимита — только после успешной
        # генерации и записи файла (ошибка не тратит лимит). Дедуп пар
        # (товар, площадка) — повторные выгрузки того же месяца бесплатны.
        try:
            from services import export_quota

            export_quota.consume_quota(user_id, platform, products)
        except Exception as e:  # noqa: BLE001 — квота не роняет готовый экспорт
            logger.warning(f"quota consume failed (user={user_id}, {platform}): {e}")

        # R30 (С-7): заодно подметаем просроченные файлы (ленивая чистка без beat)
        _cleanup_old_exports()

        # R59: ретеншн реестра джоб — та же ленивая чистка (строки старше 30
        # дней). Ошибка чистки не роняет экспорт.
        try:
            export_jobs.purge_old_jobs()
        except Exception as e:  # noqa: BLE001 — реестр вспомогательный
            logger.warning(f"export_jobs purge failed: {e}")

        # R59/R60: закрываем джобу до побочных эффектов — событие воронки
        # эмитится только на выигранном переходе running → done С ТЕКУЩИМ
        # attempt (ровно один раз на task_id; перехваченная джоба не
        # эмитит повторно, опоздавший воркер — тем более).
        finished = export_jobs.finish_job(job_id, export_jobs.STATUS_DONE, attempt)
        if not finished:
            logger.warning(
                f"export_jobs: джоба {job_id} не в running с attempt={attempt} "
                "(перехвачена или закрыта) — событие воронки не эмитится "
                "(защита от дублей)"
            )

        # Коммит 16.1: в выгрузке есть карточки конструктора — событие воронки
        # «собрал → выгрузил» (fire-and-forget: метрика не роняет готовый файл).
        # Фикс ревью: user_id передаётся явно — раньше async-события теряли
        # атрибуцию (user_id=NULL), несимметрично sync-пути выгрузки.
        if constructor_cards and finished:
            try:
                from services import funnel

                funnel.emit(
                    "constructor_export",
                    user_id=user_id,
                    props={"platform": platform, "cards": constructor_cards, "credits": 0},
                )
            except Exception as e:  # noqa: BLE001 — метрика не роняет экспорт
                logger.warning(f"constructor_export не записан (user={user_id}): {e}")

        duration_ms = int((time.perf_counter() - t0) * 1000)
        logger.info(
            f"✅ XLSX успешно сгенерирован в Celery: {filename} ({len(data)} байт, {duration_ms} мс)"
        )

        return {
            "status": "completed",
            "filename": filename,
            "file_path": str(file_path),
            "size": len(data),
            "total": total,
            "percent": 100,
            "duration_ms": duration_ms,
            # IDOR-защита (В-2): владелец проверяется при скачивании/статусе,
            # fallback для случая, когда Redis-ключ уже истёк
            "user_id": user_id,
        }
    except Exception as e:
        # R59/R60: закрываем джобу failed с текущим attempt (best effort —
        # исходное исключение важнее статуса реестра; ределивери увидит
        # failed и не повторит побочные эффекты, а пользователь сможет
        # запросить выгрузку заново)
        try:
            export_jobs.finish_job(job_id, export_jobs.STATUS_FAILED, attempt)
        except Exception as close_err:  # noqa: BLE001
            logger.warning(f"export_jobs: не удалось закрыть джобу {job_id}: {close_err}")
        logger.error(f"❌ Ошибка генерации XLSX в Celery: {e}", exc_info=True)
        raise e
