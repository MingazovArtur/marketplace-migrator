"""Uzum Seller Open API: асинхронная отправка write-джоб (Коммит 14).

Очередь uzum_api (concurrency 1 — ТЗ 14.3: сетевые вызовы к Uzum
изолированы от миграций и экспортов, по одному батчу на пользователя):

  uzum_write_commit_task — claim джобы (lease/CAS, services/uzum_jobs)
    → батчи цен/остатков через клиент → ledger-итог {ok, failed,
    skipped, blocked, pending} → finish ТОЛЬКО с текущим attempt
    (опоздавший воркер не закрывает джобу поверх перехвата).

Идемпотентность: повторная доставка задачи (task_acks_late) при живом
lease завершается no-op (claim → None); протухший lease перехватывается
одним CAS. Ключ пользователя НЕ хранится в задаче: воркер каждый раз
расшифровывает его из vault по user_id (инвариант: ключ только в
заголовке Authorization).
"""

import logging

from celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, name="tasks.uzum_write_commit_task")
def uzum_write_commit_task(self, user_id: int, job_id: str):
    """Отправка write-джобы Uzum: claim → батчи → finish по attempt.

    Возвращает итог воркера {ok, failed, skipped, blocked, pending}
    или {"status": "skipped"} для повторной доставки при живом lease.
    """
    from services import uzum_write

    result = uzum_write.process_job(user_id, job_id)
    if result is None:
        logger.info("uzum_api: повторная доставка джобы %s — no-op (lease жив/закрыта)", job_id)
        return {"status": "skipped", "job_id": job_id}
    logger.info(
        "uzum_api: джоба %s user=%s итог: ok=%s failed=%s pending=%s",
        job_id,
        user_id,
        result.get("ok"),
        result.get("failed"),
        result.get("pending"),
    )
    return {"status": "done", "job_id": job_id, "result": result}
