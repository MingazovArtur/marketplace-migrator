"""Kaspi Shop API: асинхронный импорт и поллинг модерации (Коммит 12).

Очередь kaspi_api (изолирует сетевые вызовы к Kaspi от миграций):
  - kaspi_api_import_task  — create_import + поллинг статуса с backoff;
  - kaspi_api_recheck_task — почасовая перепроверка модерации (гайд §6:
    проверка новой карточки — до 3 РАБОЧИХ дней; одна задача столько не
    живёт, поэтому после окна поллинга ставим перепроверки по расписанию).

Состояние джобы — Redis (kaspi:api:job:{id}, TTL 72 ч): статус, код
загрузки, per-SKU результат. Токен в состояние НЕ пишется (инвариант:
токен только в заголовке X-Auth-Token) — воркер каждый раз расшифровывает
его из vault по user_id.

Idempotency: job_id — ключ; повторный запуск с тем же job_id не создаёт
вторую загрузку в Kaspi (в состоянии уже есть import_code → сразу поллинг).
"""

import logging
import time

from celery_app import celery_app
from core.exceptions import AppException
from services import kaspi_api_client as api
from services import kaspi_credentials

logger = logging.getLogger(__name__)

# Статусы состояния джобы (публичные):
#   dispatching → uploaded (модерация) → finished | failed
JOB_TERMINAL = {"finished", "failed"}


def _state(user_id: int, job_id: str, total: int) -> dict:
    return {
        "job_id": job_id,
        "user_id": user_id,
        "status": "dispatching",
        "import_code": None,
        "total": total,
        "done": 0,
        "result": None,
        "error": None,
        "created_at": time.time(),
        "updated_at": time.time(),
    }


def _save(state: dict) -> None:
    state["updated_at"] = time.time()
    api.save_job_state(state)


def _token(user_id: int) -> str:
    """Токен для джобы или честная ошибка (токен отозвали пока джоба стояла)."""
    token = kaspi_credentials.get_active_token(user_id)
    if not token:
        raise AppException(
            message="Токен Kaspi API отсутствует или отозван — джоба остановлена",
            status_code=409,
            error_code="KASPI_TOKEN_MISSING",
        )
    return token


def _finish_with_result(user_id: int, token: str, state: dict) -> dict:
    """Статус FINISHED → детальный результат по SKU (§3.3) → финализация."""
    result = api.import_result(user_id, token, state["import_code"])
    state["result"] = result
    state["status"] = "finished"
    state["done"] = state.get("total") or 0
    _save(state)
    _notify_write_contour(user_id, state)
    return state


def _notify_write_contour(user_id: int, state: dict) -> None:
    """Разбудить ledger Коммита 13 (lazy import: в 12 контура ещё нет)."""
    try:
        from services import kaspi_write

        kaspi_write.apply_import_result(user_id, state)
    except ImportError:
        pass
    except Exception:  # pragma: no cover — обновление ledger не роняет джобу
        logger.warning("kaspi_api: не удалось обновить ledger user=%s", user_id, exc_info=True)


@celery_app.task(bind=True, name="tasks.kaspi_api_import_task")
def kaspi_api_import_task(self, user_id: int, items: list[dict], job_id: str):
    """create_import (§3.2) → поллинг §3.4 с backoff → результат §3.3."""
    state = api.load_job_state(job_id) or _state(user_id, job_id, len(items))

    # Idempotency: повторный запуск (retry/Celery redelivery) не создаёт
    # вторую загрузку — если import_code уже есть, сразу уходим в поллинг
    if state.get("status") in JOB_TERMINAL:
        return state

    try:
        token = _token(user_id)
        if not state.get("import_code"):
            created = api.create_import(user_id, token, items)
            state["import_code"] = created.get("code")
            state["status"] = "uploaded"
            _save(state)

        return _poll_until_window_ends(user_id, token, state)
    except AppException as e:
        state["status"] = "failed"
        state["error"] = e.message
        _save(state)
        # Модерация длинная — финальный провал джобы разберёт продавец
        # (Retry в UI Коммита 13); здесь фиксируем и выходим без retry-цикла
        logger.warning("kaspi_api: джоба %s упала: %s", job_id, e.message)
        return state


@celery_app.task(bind=True, name="tasks.kaspi_api_recheck_task")
def kaspi_api_recheck_task(self, user_id: int, job_id: str, recheck_no: int = 1):
    """Почасовая перепроверка модерации (до RECHECK_MAX_HOURS часов).

    Одна задача не может поллить 3 рабочих дня — после окна поллинга
    импорт-задача планирует recheck каждый час; каждый recheck — один
    дешёвый вызов §3.4.
    """
    state = api.load_job_state(job_id)
    if state is None or state.get("status") in JOB_TERMINAL:
        return state

    try:
        token = _token(user_id)
        status = api.import_status(user_id, token, state["import_code"])
        if str(status.get("status", "")).upper() == "FINISHED":
            return _finish_with_result(user_id, token, state)

        if recheck_no >= api.RECHECK_MAX_HOURS:
            # 3 рабочих дня истекли — честно оставляем «в модерации»:
            # продавец видит статус и инструкцию, ложного провала нет
            state["status"] = "moderation_timeout"
            _save(state)
            return state

        state["status"] = "uploaded"
        _save(state)
        kaspi_api_recheck_task.apply_async(
            (user_id, job_id, recheck_no + 1), countdown=api.RECHECK_INTERVAL_SEC
        )
        return state
    except AppException as e:
        # Сетевая ошибка перепроверки — не провал модерации: повторим через час
        logger.warning("kaspi_api: recheck %s упал: %s", job_id, e.message)
        if recheck_no < api.RECHECK_MAX_HOURS:
            kaspi_api_recheck_task.apply_async(
                (user_id, job_id, recheck_no + 1), countdown=api.RECHECK_INTERVAL_SEC
            )
        return state


def _poll_until_window_ends(user_id: int, token: str, state: dict) -> dict:
    """Плотный поллинг по расписанию backoff, потом — почасовой recheck."""
    attempt = 0
    while attempt < len(api.POLL_SCHEDULE_SEC):
        time.sleep(api.backoff_delay(attempt))
        attempt += 1
        try:
            status = api.import_status(user_id, token, state["import_code"])
        except AppException as e:
            # 429/5xx/сеть — не провал загрузки: пауза и повтор (backoff)
            logger.info("kaspi_api: poll %s попытка %d: %s", state["job_id"], attempt, e.message)
            continue
        if str(status.get("status", "")).upper() == "FINISHED":
            return _finish_with_result(user_id, token, state)

    # Окно плотного поллинга кончилось — модерация длинная (до 3 раб. дней):
    # ставим почасовую перепроверку и выходим
    state["status"] = "uploaded"
    _save(state)
    kaspi_api_recheck_task.apply_async((user_id, state["job_id"], 1), countdown=api.RECHECK_INTERVAL_SEC)
    return state
