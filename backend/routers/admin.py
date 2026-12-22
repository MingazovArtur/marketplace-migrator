"""Админ-панель: управление пользователями, общая статистика, журнал доступа.

Все эндпоинты закрыты dependency get_current_admin_user — роль читается
из БД на каждом запросе, поэтому понижение роли применяется мгновенно
и не зависит от содержимого JWT (асимметрия из R-35 В-9).

Изменения пользователей пишутся в журнал доступа (152-ФЗ) с двух
сторон: кто менял и кого меняли — суть изменения попадает в запись
администратора (в схеме журнала отдельного поля «детали» нет).
"""

import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, or_

from core.auth import get_current_admin_user
from core.time import utcnow
from database.access_log import get_client_ip, log_access
from database.models import AccessLog, ImportExportStats, MigrationLog, Product, User
from database.session import SessionLocal

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["Admin"])

VALID_ROLES = {"user", "admin"}
_LOGIN_ACTIONS = ("login_success", "demo_login")


class AdminUserUpdate(BaseModel):
    """Изменение пользователя от имени админа: роль и/или активность."""

    role: str | None = None
    is_active: bool | None = None


def _user_dict(u: User, *, products_count: int | None = None, last_login_at=None) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "role": u.role,
        "is_active": bool(u.is_active),
        "email_verified": bool(u.email_verified_at),
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "products_count": products_count,
        "last_login_at": last_login_at.isoformat() if last_login_at else None,
    }


@router.get("/users")
def list_users(
    search: str = Query("", max_length=100),
    skip: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    current_user: User = Depends(get_current_admin_user),
):
    """Список пользователей с числом товаров и временем последнего входа."""
    db = SessionLocal()
    try:
        q = db.query(User)
        if search.strip():
            like = f"%{search.strip()}%"
            q = q.filter(or_(User.username.ilike(like), User.email.ilike(like)))

        total = q.count()
        users = q.order_by(User.id).offset(skip).limit(limit).all()

        product_counts: dict = {}
        last_logins: dict = {}
        user_ids = [u.id for u in users]
        if user_ids:
            product_counts = dict(
                db.query(Product.user_id, func.count(Product.id))
                .filter(Product.user_id.in_(user_ids))
                .group_by(Product.user_id)
                .all()
            )
            last_logins = dict(
                db.query(AccessLog.user_id, func.max(AccessLog.created_at))
                .filter(
                    AccessLog.user_id.in_(user_ids),
                    AccessLog.action.in_(_LOGIN_ACTIONS),
                )
                .group_by(AccessLog.user_id)
                .all()
            )

        return {
            "success": True,
            "total": total,
            "users": [
                _user_dict(
                    u,
                    products_count=int(product_counts.get(u.id, 0)),
                    last_login_at=last_logins.get(u.id),
                )
                for u in users
            ],
        }
    finally:
        db.close()


@router.patch("/users/{user_id}")
def update_user(
    user_id: int,
    payload: AdminUserUpdate,
    request: Request,
    current_user: User = Depends(get_current_admin_user),
):
    """Смена роли и/или активности пользователя.

    Защита от само-блокировки: собственную роль и активность менять нельзя.
    Деактивация применяется мгновенно — get_current_user отклоняет токены
    неактивных пользователей на каждом запросе (R-35, К-3).
    """
    if payload.role is None and payload.is_active is None:
        raise HTTPException(status_code=400, detail="Не указаны изменения (role или is_active)")
    if payload.role is not None and payload.role not in VALID_ROLES:
        raise HTTPException(status_code=400, detail="role должен быть 'user' или 'admin'")

    db = SessionLocal()
    try:
        target = db.query(User).filter(User.id == user_id).first()
        if target is None:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        if target.id == current_user.id:
            raise HTTPException(
                status_code=400,
                detail="Нельзя менять собственную роль/активность — можно остаться без админов",
            )

        changed = []
        if payload.role is not None and payload.role != target.role:
            target.role = payload.role
            changed.append(f"role={payload.role}")
        if payload.is_active is not None and bool(payload.is_active) != bool(target.is_active):
            target.is_active = bool(payload.is_active)
            changed.append(f"is_active={payload.is_active}")

        if not changed:
            return {"success": True, "user": _user_dict(target), "changed": []}

        db.commit()
        db.refresh(target)

        # Аудит (152-ФЗ): запись у администратора (кто + что сделал),
        # запись у цели (кого меняли). Суть — в user_agent-поле записи админа.
        ip = get_client_ip(request)
        ua = request.headers.get("user-agent") or ""
        detail = "; ".join(changed)
        log_access(
            user_id=current_user.id,
            username=current_user.username,
            action="admin_update_user",
            ip=ip,
            user_agent=f"{ua} | -> user#{target.id}({target.username}): {detail}",
        )
        log_access(
            user_id=target.id,
            username=target.username,
            action="admin_update_user",
            ip=ip,
            user_agent=f"{ua} | by admin#{current_user.id}({current_user.username})",
        )
        logger.info(f"admin {current_user.username} обновил user#{target.id}: {detail}")

        return {"success": True, "user": _user_dict(target), "changed": changed}
    finally:
        db.close()


@router.get("/stats")
def admin_stats(current_user: User = Depends(get_current_admin_user)):
    """Сводка по всему сервису: пользователи, товары, миграции, активность."""
    db = SessionLocal()
    try:
        since_7d = utcnow() - timedelta(days=7)

        users_total = db.query(func.count(User.id)).scalar() or 0
        new_users_7d = (
            db.query(func.count(User.id)).filter(User.created_at >= since_7d).scalar() or 0
        )
        active_users_7d = (
            db.query(func.count(func.distinct(AccessLog.user_id)))
            .filter(
                AccessLog.user_id.isnot(None),
                AccessLog.created_at >= since_7d,
                AccessLog.action.in_(_LOGIN_ACTIONS),
            )
            .scalar()
            or 0
        )
        products_total = db.query(func.count(Product.id)).scalar() or 0
        migrations_total = db.query(func.count(MigrationLog.id)).scalar() or 0
        operations_7d = (
            db.query(func.count(ImportExportStats.id))
            .filter(ImportExportStats.created_at >= since_7d)
            .scalar()
            or 0
        )
        platforms_7d = (
            db.query(ImportExportStats.platform, func.count(ImportExportStats.id))
            .filter(
                ImportExportStats.created_at >= since_7d,
                ImportExportStats.platform.isnot(None),
            )
            .group_by(ImportExportStats.platform)
            .all()
        )

        return {
            "success": True,
            "users_total": int(users_total),
            "new_users_7d": int(new_users_7d),
            "active_users_7d": int(active_users_7d),
            "products_total": int(products_total),
            "migrations_total": int(migrations_total),
            "operations_7d": int(operations_7d),
            "platforms_7d": [
                {"platform": p, "count": int(c)}
                for p, c in sorted(platforms_7d, key=lambda r: -r[1])
            ],
        }
    finally:
        db.close()


@router.get("/access-logs")
def access_logs(
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_admin_user),
):
    """Последние записи журнала доступа (кто/когда/откуда)."""
    db = SessionLocal()
    try:
        rows = db.query(AccessLog).order_by(AccessLog.id.desc()).limit(limit).all()
        return {
            "success": True,
            "logs": [
                {
                    "id": r.id,
                    "user_id": r.user_id,
                    "username": r.username,
                    "action": r.action,
                    "ip": r.ip,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ],
        }
    finally:
        db.close()


@router.get("/funnel")
def admin_funnel(
    days: int = Query(14, ge=1, le=90),
    current_user: User = Depends(get_current_admin_user),
):
    """Сводка воронки публичного превью (Коммит 2).

    События пишут роуты /api/public/* (серверные) и POST /api/public/event
    (клиентские beacon); агрегация — services/funnel.funnel_summary().
    """
    from services.funnel import funnel_summary

    return {"success": True, **funnel_summary(days)}


@router.get("/sync")
def admin_sync(
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(get_current_admin_user),
):
    """Синхронизация (Коммит 15): настройки пользователей + последние запуски.

    Без ПДн и секретов: chat_id замаскирован (последние 4), auto_commit —
    булево + дата consent'а (сам consent — настройка, не содержание).
    """
    from database.models import SyncRun, UserSyncSettings

    with SessionLocal() as db:
        settings = (
            db.query(UserSyncSettings)
            .filter(UserSyncSettings.enabled.is_(True))
            .order_by(UserSyncSettings.id.desc())
            .limit(limit)
            .all()
        )
        runs = db.query(SyncRun).order_by(SyncRun.id.desc()).limit(limit).all()
        return {
            "success": True,
            "settings": [
                {
                    "user_id": s.user_id,
                    "platform": s.platform,
                    "preset": s.preset,
                    "auto_commit": bool(s.auto_commit),
                    "tg": bool(s.tg_chat_id and s.tg_consent_at),
                    "tg_chat_masked": f"••••{(s.tg_chat_id or '')[-4:]}",
                    "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                }
                for s in settings
            ],
            "runs": [
                {
                    "user_id": r.user_id,
                    "platform": r.platform,
                    "run_date": r.run_date,
                    "status": r.status,
                    "changed_count": r.changed_count,
                    "tg_sent": bool(r.tg_sent),
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in runs
            ],
        }


# ---------------------------------------------------------------------------
# Uzum Seller Open API (Коммит 14): телеметрия + kill-switch
# ---------------------------------------------------------------------------


class UzumKillSwitchRequest(BaseModel):
    """Runtime kill-switch: выключить/включить контур мгновенно (14.1/14.5)."""

    enabled: bool


@router.get("/uzum-api")
def admin_uzum_api(current_user: User = Depends(get_current_admin_user)):
    """Телеметрия контура вместо пробы живым ключом (ТЗ 14.5).

    Распределение 401/403/429/5xx, наблюдаемые bucket/burst/replenish/
    daily, p95 latency, доля edit_denied — БЕЗ ключей и ПДн
    (user_id_hash, ретеншн 90 дней). Кнопка «выключить флаг» — рядом.
    """
    from services import uzum_api_client, uzum_telemetry

    return {
        "success": True,
        "flag_enabled": uzum_api_client.settings.UZUM_API_ENABLED,
        "kill_switch_active": uzum_api_client.kill_switch_active(),
        "telemetry": uzum_telemetry.admin_summary(),
    }


@router.post("/uzum-api/kill-switch")
def admin_uzum_kill_switch(
    body: UzumKillSwitchRequest,
    request: Request,
    current_user: User = Depends(get_current_admin_user),
):
    """Мгновенно погасить/включить контур Uzum API (runtime, без рестарта).

    env-флаг UZUM_API_ENABLED остаётся главным выключателем (404 на
    выключенном контуре); kill-switch — аварийная кнопка «выключить
    сейчас» при инциденте (503 UZUM_API_KILLED). Действие журналируется.
    """
    from services import uzum_api_client

    if body.enabled:
        uzum_api_client.kill_switch_off()
        action = "uzum_kill_switch_off"
    else:
        uzum_api_client.kill_switch_on()
        action = "uzum_kill_switch_on"
    log_access(
        user_id=current_user.id,
        username=current_user.username,
        action=action,
        ip=get_client_ip(request),
        user_agent=f"admin kill-switch: enabled={body.enabled}",
    )
    logger.warning("🎛 ADMIN UZUM KILL-SWITCH: user=%s enabled=%s", current_user.id, body.enabled)
    return {
        "success": True,
        "flag_enabled": uzum_api_client.settings.UZUM_API_ENABLED,
        "kill_switch_active": uzum_api_client.kill_switch_active(),
    }
