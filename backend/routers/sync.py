"""Синхронизация: настройки (opt-in) + подписанные артефакты (Коммит 15).

Маршруты:
  GET  /api/sync/settings          — настройки пользователя
  PUT  /api/sync/settings          — opt-in расписание/TG/auto-commit (consent)
  GET  /api/sync/runs              — свои последние запуски тика
  GET  /api/sync/artifact/{token}  — скачивание артефакта по подписанной
                                     ссылке из TG-сообщения (TTL 7 дней)

Честная рамка auto-commit: недоступен до write-каналов Коммитов 14/9 и
НЕ применяется к созданию карточек Kaspi (модерация до 3 раб. дней).
Настройка хранится (consent фиксируется), тик пишет честный статус —
обещаний больше, чем делает, нет.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from core.auth import get_current_user
from core.rate_limit import limiter
from core.time import utcnow
from database.models import SyncRun, User, UserSyncSettings
from database.session import SessionLocal
from services import sync_scheduler
from services import telegram as tg_service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sync", tags=["Sync"])

SUPPORTED_PLATFORMS = ("kaspi",)
PRESETS = ("daily", "weekly")


class SyncSettingsRequest(BaseModel):
    """Opt-in настройки: всё выключено, пока пользователь явно не включил.

    auto_commit_consent: отдельное ЯВНОЕ согласие на авто-фиксацию (для
    площадок с write-контуром; сейчас недоступно — хранится на будущее).
    tg_consent: согласие на Telegram-уведомления в указанный chat_id.
    """

    platform: str = Field(..., max_length=20)
    preset: str = Field(default="daily", max_length=10)
    enabled: bool = False
    auto_commit: bool = False
    auto_commit_consent: bool = False
    tg_chat_id: str | None = Field(default=None, max_length=32)
    tg_consent: bool = False


def _public(s: UserSyncSettings) -> dict:
    return {
        "platform": s.platform,
        "preset": s.preset,
        "enabled": bool(s.enabled),
        "auto_commit": bool(s.auto_commit),
        "auto_commit_available": s.platform in sync_scheduler.AUTO_COMMIT_PLATFORMS,
        "tg_chat_id": s.tg_chat_id,
        "tg_enabled": bool(s.tg_chat_id and s.tg_consent_at),
        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
    }


@limiter.limit("30/minute")
@router.get("/settings")
def get_settings(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Настройки синхронизации пользователя (создаём дефолт-строку kaspi)."""
    with SessionLocal() as db:
        rows = (
            db.query(UserSyncSettings)
            .filter(UserSyncSettings.user_id == current_user.id)
            .all()
        )
        if not rows:
            row = UserSyncSettings(user_id=current_user.id, platform="kaspi")
            db.add(row)
            db.commit()
            db.refresh(row)
            rows = [row]
        return {"items": [_public(s) for s in rows], "tg_configured": tg_service.configured()}


@limiter.limit("10/minute")
@router.put("/settings")
def put_settings(
    request: Request,
    body: SyncSettingsRequest,
    current_user: User = Depends(get_current_user),
):
    """Сохранить opt-in настройки (явные consent'ы фиксируются датой)."""
    if body.platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(
            status_code=400,
            detail=f"Синхронизация доступна для: {', '.join(SUPPORTED_PLATFORMS)}",
        )
    if body.preset not in PRESETS:
        raise HTTPException(status_code=400, detail="preset: daily или weekly")
    if body.tg_chat_id and not body.tg_chat_id.strip().lstrip("-").isdigit():
        raise HTTPException(
            status_code=400,
            detail="tg_chat_id — числовой ID чата (узнать: @userinfobot)",
        )

    now = utcnow()
    with SessionLocal() as db:
        row = (
            db.query(UserSyncSettings)
            .filter(
                UserSyncSettings.user_id == current_user.id,
                UserSyncSettings.platform == body.platform,
            )
            .one_or_none()
        )
        if row is None:
            row = UserSyncSettings(user_id=current_user.id, platform=body.platform)
            db.add(row)

        row.preset = body.preset
        row.enabled = body.enabled

        # Telegram: согласие фиксируется только при явном tg_consent + chat_id
        if body.tg_consent and body.tg_chat_id:
            row.tg_chat_id = body.tg_chat_id.strip()
            row.tg_consent_at = row.tg_consent_at or now
        elif not body.tg_chat_id:
            # стёрли chat_id — выключаем уведомления
            row.tg_chat_id = None
            row.tg_consent_at = None

        # Auto-commit: только с явным consent; иначе — выключен
        if body.auto_commit and body.auto_commit_consent:
            row.auto_commit = True
            row.auto_commit_consent_at = row.auto_commit_consent_at or now
        else:
            row.auto_commit = False

        db.commit()
        db.refresh(row)
        return _public(row)


@limiter.limit("30/minute")
@router.get("/runs")
def get_runs(
    request: Request,
    limit: int = 20,
    current_user: User = Depends(get_current_user),
):
    """Свои последние запуски тика (статусы, артефакты, TG)."""
    with SessionLocal() as db:
        runs = (
            db.query(SyncRun)
            .filter(SyncRun.user_id == current_user.id)
            .order_by(SyncRun.id.desc())
            .limit(min(limit, 100))
            .all()
        )
        return {
            "items": [
                {
                    "platform": r.platform,
                    "run_date": r.run_date,
                    "status": r.status,
                    "changed_count": r.changed_count,
                    "tg_sent": bool(r.tg_sent),
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in runs
            ]
        }


@limiter.limit("30/minute")
@router.get("/artifact/{link_token}")
def download_artifact(
    request: Request,
    link_token: str,
    current_user: User = Depends(get_current_user),
):
    """Артефакт тика по подписанной ссылке из TG (TTL 7 дней).

    Авторизация сохранена (ссылка подписана токеном, но контур не публичный:
    токен одноразово длинный, владелец тот же аккаунт).
    """
    from pathlib import Path

    owner_id, path = sync_scheduler.resolve_artifact(link_token)
    if not path:
        raise HTTPException(
            status_code=410,
            detail="Ссылка истекла (живёт 7 дней) — дождитесь следующего тика или соберите прайс-лист вручную",
        )
    # R56 (аудит 08.12): ссылка привязана к аккаунту (user_id|path в Redis).
    # owner_id=None — легаси-запись до деплоя, разрешаем до истечения TTL.
    if owner_id is not None and owner_id != current_user.id:
        raise HTTPException(status_code=404, detail="Ссылка не найдена")
    file = Path(path)
    if not file.is_file():
        raise HTTPException(status_code=410, detail="Файл удалён — соберите прайс-лист заново")
    return FileResponse(
        file,
        media_type="application/xml; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{sync_scheduler.artifact_filename(path)}"'
        },
    )
