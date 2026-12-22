"""Телеметрия вызовов Uzum Seller API — вместо пробы живым ключом (14.5).

Теория пробы опровергнута на Kaspi (docs/kaspi-api.md §9): наш ключ —
чужие деньги и чужой дневной лимит. Вместо неё — агрегированная
телеметрия от реальных пользователей (BYO): распределение статусов,
наблюдаемые бакеты/бurst/replenish/daily, p95 latency, доля edit_denied.

Приватность: БЕЗ ключей, БЕЗ ПДн, БЕЗ тел товаров. user_id_hash =
sha256("uzum:" + user_id + SECRET_KEY)[:16] — тот же приём, что ip_hash
в product_events (152-ФЗ). Ретеншн 90 дней: beat-задача
tasks.purge_uzum_observations; записи пишет клиент (fire-and-forget —
телеметрия не роняет запрос).
"""

import hashlib
import logging
from datetime import timedelta

from sqlalchemy import func

from core.config import settings
from core.time import utcnow
from database.models import UzumApiObservation, UzumCredential
from database.session import SessionLocal

logger = logging.getLogger(__name__)

OBS_RETENTION_DAYS = 90


def user_hash(user_id: int) -> str:
    """Псевдоним пользователя для телеметрии (не PII)."""
    return hashlib.sha256(f"uzum:{user_id}:{settings.SECRET_KEY}".encode()).hexdigest()[:16]


def record(
    user_id: int,
    endpoint: str,
    status: int,
    latency_ms: int | None,
    bucket: dict | None = None,
    *,
    error_code: str | None = None,
    request_id: str | None = None,
) -> None:
    """Записать наблюдение. Fire-and-forget: ошибки только логируются."""
    try:
        with SessionLocal() as db:
            db.add(
                UzumApiObservation(
                    user_id_hash=user_hash(user_id),
                    endpoint=str(endpoint)[:64],
                    status=int(status),
                    latency_ms=latency_ms,
                    bucket_snapshot=bucket or None,
                    error_code=(str(error_code)[:64] if error_code else None),
                    request_id=(str(request_id)[:64] if request_id else None),
                )
            )
            db.commit()
    except Exception as e:  # noqa: BLE001 — телеметрия не роняет запрос
        logger.warning("uzum_telemetry.record(%s) не записан: %s", endpoint, e)


def admin_summary() -> dict:
    """Сводка для админ-панели «Uzum API» (14.5).

    Распределение статусов (401/403/429/5xx/прочие), наблюдаемые
    параметры бакета (последний срез), p95 latency, доля ключей
    edit_denied и состояние флагов.
    """
    since = utcnow() - timedelta(days=OBS_RETENTION_DAYS)
    with SessionLocal() as db:
        status_rows = (
            db.query(UzumApiObservation.status, func.count(UzumApiObservation.id))
            .filter(UzumApiObservation.created_at >= since)
            .group_by(UzumApiObservation.status)
            .all()
        )
        distribution = {str(code): count for code, count in status_rows}

        latencies = [
            int(ms)
            for (ms,) in db.query(UzumApiObservation.latency_ms)
            .filter(
                UzumApiObservation.created_at >= since,
                UzumApiObservation.latency_ms.isnot(None),
            )
            .order_by(UzumApiObservation.latency_ms)
            .all()
        ]
        p95 = None
        if latencies:
            p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))]

        # Наблюдаемые параметры бакета: последний непустой срез
        last_bucket = (
            db.query(UzumApiObservation.bucket_snapshot)
            .filter(
                UzumApiObservation.created_at >= since,
                UzumApiObservation.bucket_snapshot.isnot(None),
            )
            .order_by(UzumApiObservation.id.desc())
            .first()
        )
        observed_bucket = last_bucket[0] if last_bucket else None

        # Ошибки контура за период (для доли edit_denied по ключам ниже)
        error_rows = (
            db.query(UzumApiObservation.error_code, func.count(UzumApiObservation.id))
            .filter(
                UzumApiObservation.created_at >= since,
                UzumApiObservation.error_code.isnot(None),
            )
            .group_by(UzumApiObservation.error_code)
            .all()
        )
        error_distribution = {str(code): count for code, count in error_rows}

        # Доля ключей edit_denied (по credential-таблице, не по наблюдениям)
        total_creds = db.query(func.count(UzumCredential.id)).scalar() or 0
        edit_denied = (
            db.query(func.count(UzumCredential.id))
            .filter(UzumCredential.status == "edit_denied")
            .scalar()
            or 0
        )

    total = sum(distribution.values())
    buckets_5xx = sum(count for code, count in distribution.items() if str(code).startswith("5"))
    return {
        "period_days": OBS_RETENTION_DAYS,
        "total_calls": total,
        "status_distribution": {
            "401": distribution.get("401", 0),
            "403": distribution.get("403", 0),
            "429": distribution.get("429", 0),
            "5xx": buckets_5xx,
            "other": total
            - distribution.get("401", 0)
            - distribution.get("403", 0)
            - distribution.get("429", 0)
            - buckets_5xx,
        },
        "error_distribution": error_distribution,
        "observed_bucket": observed_bucket,
        "p95_latency_ms": p95,
        "credentials": {
            "total": total_creds,
            "edit_denied": edit_denied,
            "edit_denied_share": round(edit_denied / total_creds, 3) if total_creds else 0.0,
        },
    }


def purge_old_observations() -> int:
    """Ретеншн 90 дней (152-ФЗ баланс). Возвращает число удалённых."""
    cutoff = utcnow() - timedelta(days=OBS_RETENTION_DAYS)
    with SessionLocal() as db:
        removed = (
            db.query(UzumApiObservation)
            .filter(UzumApiObservation.created_at < cutoff)
            .delete(synchronize_session=False)
        )
        db.commit()
    if removed:
        logger.info(
            "uzum_telemetry: удалено наблюдений старше %d дн.: %d",
            OBS_RETENTION_DAYS,
            removed,
        )
    return removed
