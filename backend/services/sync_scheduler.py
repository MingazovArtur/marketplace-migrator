"""Планировщик синхронизации (Коммит 15, file-lane): тик + артефакты.

Что делает тик (celery beat, раз в день; см. tasks/sync_tasks.py):
  1. Идемпотентность: (user, platform, date) — sync_runs UNIQUE; повторный
     запуск в тот же день пропускается (тихо, без дублей работы/писем).
  2. Diff источника: товары с updated_at > last_export_at (или ни разу не
     выгружавшиеся) — «что изменилось с прошлой выгрузки».
  3. Kaspi (единственная площадка тика): регенерация ПОЛНОГО прайс-листа —
     merge товаров со снапшотом каталога; снапшот отсутствует/старше 24 ч →
     SKIP + TG-алерт «обновите снапшот» (частичный файл не генерируем
     НИКОГДА — товары вне файла снимаются с продажи, §5.2).
  4. Артефакт + подписанная ссылка (TTL 7 дней) + TG «прайс-лист готов,
     загрузите в кабинет». Автозагрузки НЕТ — только feed Коммита 13 с
     явным consent.
  5. Auto-commit: только площадки с write-контуром и явным consent;
     создание карточек Kaspi — НЕ auto (модерация до 3 раб. дней);
     до Коммитов 14/9 auto-commit фактически недоступен — настройка
     хранится, тик честно пишет auto_commit_unavailable.
  6. Дополнительно: квота исчерпана → уведомление; feed включён и снапшот
     устарел → уведомление (тот же алерт, что и 409 feed).

События воронки: sync_tick, sync_pricelist_ready, sync_tg_sent,
sync_auto_commit (все с user_id).
"""

import logging
import secrets

from core.config import settings
from core.redis_client import redis_client
from core.time import utcnow
from database.models import KaspiCatalogItem, Product, SyncRun, UserSyncSettings
from database.session import SessionLocal
from services import export_quota, funnel, notifications
from services import kaspi_file_lane as lane

logger = logging.getLogger(__name__)

SNAPSHOT_MAX_AGE_HOURS = 24
ARTIFACT_TTL_SEC = 7 * 24 * 3600  # подписанная ссылка живёт 7 дней
ARTIFACT_PREFIX = "kaspi:sync:artifact:"

# Честная рамка auto-commit (ТЗ): площадки с write-контуром, но НЕ Kaspi
# (создание карточек — модерация до 3 раб. дней); до Коммитов 14/9
# auto-commit недоступен вовсе — настройка хранится, поведение честное.
AUTO_COMMIT_PLATFORMS: frozenset[str] = frozenset()


# ---------------------------------------------------------------------------
# Тик
# ---------------------------------------------------------------------------


def run_sync_tick() -> dict:
    """Один проход планировщика. Идемпотентен на (user, platform, date)."""
    stats = {"processed": 0, "done": 0, "no_changes": 0, "skipped_stale": 0, "tg_sent": 0}
    with SessionLocal() as db:
        rows = (
            db.query(UserSyncSettings)
            .filter(UserSyncSettings.enabled.is_(True))
            .order_by(UserSyncSettings.id)
            .all()
        )
        for s in rows:
            stats["processed"] += 1
            if _weekly_not_today(s):
                continue
            result = _sync_user(db, s)
            stats[result["status"]] = stats.get(result["status"], 0) + 1
            if result.get("tg_sent"):
                stats["tg_sent"] += 1

    funnel.emit("sync_tick", props=stats)
    _alert_stale_feeds()
    return stats


def _weekly_not_today(s: UserSyncSettings) -> bool:
    """Weekly-расписание: тик работает по понедельникам (UTC)."""
    if s.preset != "weekly":
        return False
    return utcnow().weekday() != 0  # 0 = понедельник


def _today() -> str:
    return utcnow().strftime("%Y-%m-%d")


def _sync_user(db, s: UserSyncSettings) -> dict:
    """Синхронизация одного пользователя/площадки (сейчас — только kaspi)."""
    today = _today()
    # Идемпотентность: строка дня уже есть → тихо пропускаем
    exists = (
        db.query(SyncRun)
        .filter(
            SyncRun.user_id == s.user_id,
            SyncRun.platform == s.platform,
            SyncRun.run_date == today,
        )
        .one_or_none()
    )
    if exists is not None:
        return {"status": "already_ran", "tg_sent": False}

    if s.platform != "kaspi":
        # Другие площадки появятся с write-каналом (Коммиты 14/9) — пока
        # честно фиксируем, что тику для них нечего делать
        run = SyncRun(user_id=s.user_id, platform=s.platform, run_date=today,
                      status="no_changes", changed_count=0)
        db.add(run)
        db.commit()
        return {"status": "no_changes", "tg_sent": False}

    # Auto-commit: настройка может быть включена, но контура пока нет —
    # честный статус, без молчаливой «работы»
    if s.auto_commit:
        funnel.emit("sync_auto_commit", user_id=s.user_id,
                    props={"platform": s.platform, "available": False})

    result = _sync_kaspi(db, s.user_id)
    tg_sent = False
    if result.get("notify_text"):
        sent = notifications.notify(s.user_id, result.get("notify_kind", "sync"),
                                    result["notify_text"])
        if sent:
            tg_sent = True
            funnel.emit("sync_tg_sent", user_id=s.user_id,
                        props={"kind": result.get("notify_kind", "sync")})

    db.add(
        SyncRun(
            user_id=s.user_id,
            platform=s.platform,
            run_date=today,
            status=result["status"],
            changed_count=result.get("changed_count", 0),
            artifact=result.get("artifact"),
            tg_sent=tg_sent,
        )
    )
    db.commit()
    result["tg_sent"] = tg_sent
    return result


# ---------------------------------------------------------------------------
# Kaspi: полный прайс-лист + подписанная ссылка
# ---------------------------------------------------------------------------


def _sync_kaspi(db, user_id: int) -> dict:
    """Регенерация полного прайс-листа (merge со снапшотом).

    Снапшот отсутствует/старше 24 ч → skip + алерт; частичный файл не
    генерируем никогда (§5.2: вне файла = снятие с продажи).
    """
    snapshot_rows = (
        db.query(KaspiCatalogItem)
        .filter(KaspiCatalogItem.user_id == user_id)
        .all()
    )
    if not snapshot_rows:
        return _stale_result(user_id, None)
    newest = max((r.uploaded_at for r in snapshot_rows if r.uploaded_at), default=None)
    age_hours = (utcnow() - newest).total_seconds() / 3600 if newest else None
    if age_hours is None or age_hours > SNAPSHOT_MAX_AGE_HOURS:
        return _stale_result(user_id, age_hours)

    snapshot = [
        {
            "sku": r.sku,
            "model": r.model or "",
            "brand": r.brand or "",
            "price": r.price,
            "pp": dict(r.pp or {}),
            "preorder": r.preorder,
        }
        for r in snapshot_rows
    ]

    products = db.query(Product).filter(Product.user_id == user_id).all()
    # Дифф источника: что менялось с последней выгрузки (для счётчика)
    changed = [
        p for p in products
        if p.last_export_at is None or (p.updated_at and p.updated_at > p.last_export_at)
    ]

    built = lane.build_rows(list(products), {"warehouses": [], "preorder_days": None},
                            lane.resolve_bindings(list(products), snapshot))
    rows = lane.merge_full_catalog(built["rows"], snapshot, {"warehouses": []})
    if not rows:
        return {"status": "no_changes", "changed_count": 0, "notify_text": None}

    # Артефакт: XML (автозагрузки нет — файл для ручной загрузки в кабинет)
    xml = lane.build_pricelist_xml(rows, [], company="", merchantid="")
    artifact_name = f"sync_{_today()}_{secrets.token_hex(4)}.xml"
    artifact_dir = lane.kaspi_files_dir() / "sync"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    artifact_path = artifact_dir / artifact_name
    artifact_path.write_bytes(xml)

    # Подписанная ссылка TTL 7 дней: токен → «user_id|путь» (Redis).
    # R56 (аудит 08.12): ссылка привязана к аккаунту — раньше путь по
    # токену мог скачать любой аутентифицированный пользователь
    link_token = secrets.token_urlsafe(24)
    redis_client.set(
        ARTIFACT_PREFIX + link_token, f"{user_id}|{artifact_path}", ex=ARTIFACT_TTL_SEC
    )

    # Квота: артефакт тика — как выгрузка (дедуп по парам в месяце);
    # исчерпана → честно уведомляем, но файл всё равно готов
    try:
        export_quota.consume_quota(user_id, "kaspi",
                                   [{"id": r["product_id"]} for r in rows if r.get("product_id")])
        usage = export_quota.get_quota_usage(user_id, "kaspi")
        if usage.get("limit") is not None and usage["remaining"] == 0:
            notifications.notify(
                user_id, "quota_exhausted",
                "Бесплатный лимит Kaspi на месяц исчерпан — прайс-лист собран, "
                "но следующие выгрузки будут отклонены до нового месяца.",
            )
    except Exception as e:  # noqa: BLE001 — квота не должна ронять тик
        logger.warning("sync: квота user=%s — %s", user_id, e)

    funnel.emit("sync_pricelist_ready", user_id=user_id,
                props={"rows": len(rows), "changed": len(changed)})
    base_url = (settings.PUBLIC_URL or "").rstrip("/")
    return {
        "status": "done",
        "changed_count": len(changed),
        "artifact": f"sync/{artifact_name}",
        "notify_text": (
            f"Прайс-лист Kaspi готов: {len(rows)} позиций "
            f"(изменилось с прошлой выгрузки: {len(changed)}). "
            f"Скачайте по ссылке (действует 7 дней): {base_url}/api/sync/artifact/{link_token} "
            "и загрузите в кабинете: Управление товарами → Прайс-лист "
            "(обновление ~15 минут)."
        ),
        "notify_kind": "sync_pricelist_ready",
    }


def _stale_result(user_id: int, age_hours: float | None) -> dict:
    """Снапшот устарел: SKIP + TG-алерт (частичный файл не генерируем)."""
    text = (
        "Синхронизация Kaspi пропущена: снапшот каталога "
        + (f"старше {age_hours:.0f} ч" if age_hours else "не загружен")
        + ". Обновите его: кабинет Kaspi → Прайс-лист → Скачать в Excel → "
        "загрузите на сайте. Без полного каталога прайс-лист не собираем — "
        "товары вне файла снимаются с продажи."
    )
    logger.warning("sync: stale snapshot user=%s age=%s", user_id, age_hours)
    return {
        "status": "skipped_stale_snapshot",
        "changed_count": 0,
        "notify_text": text,
        "notify_kind": "kaspi_feed_stale",
    }


# ---------------------------------------------------------------------------
# Feed-страж: включённый feed + устаревший снапшот → ежедневный алерт
# ---------------------------------------------------------------------------


def _alert_stale_feeds() -> None:
    """Feed включён, а снапшот >24 ч → алерт (feed отдаёт 409 — молчать нельзя)."""
    from database.models import KaspiFeedToken

    try:
        with SessionLocal() as db:
            feeds = (
                db.query(KaspiFeedToken)
                .filter(KaspiFeedToken.enabled.is_(True), KaspiFeedToken.revoked_at.is_(None))
                .all()
            )
            for feed in feeds:
                newest = (
                    db.query(KaspiCatalogItem)
                    .filter(KaspiCatalogItem.user_id == feed.user_id)
                    .order_by(KaspiCatalogItem.uploaded_at.desc())
                    .first()
                )
                if newest is None or newest.uploaded_at is None:
                    continue
                age = (utcnow() - newest.uploaded_at).total_seconds() / 3600
                if age > SNAPSHOT_MAX_AGE_HOURS:
                    notifications.notify(
                        feed.user_id,
                        "kaspi_feed_stale",
                        f"Авто-feed Kaspi не отдаётся: снапшоту {age:.0f} ч (>24). "
                        "Обновите снапшот каталога, иначе Kaspi получит 409 вместо файла.",
                    )
    except Exception:  # noqa: BLE001 — страж не роняет тик
        logger.warning("sync: feed-страж не выполнен", exc_info=True)


# ---------------------------------------------------------------------------
# Подписанные ссылки на артефакты
# ---------------------------------------------------------------------------


def resolve_artifact(link_token: str) -> tuple[int | None, str | None]:
    """Токен → (user_id, путь файла). TTL проверяет Redis.

    Возвращает (None, None) — ссылка мертва/истекла. R56 (аудит 08.12):
    в Redis пишется «user_id|path» — ссылка привязана к аккаунту.
    user_id=None: легаси-запись до деплоя (TTL 7 дней — вымрет сама)
    либо повреждённое значение; роутер решает, как обрабатывать.
    """
    try:
        raw = redis_client.get(ARTIFACT_PREFIX + link_token)
    except Exception:  # pragma: no cover
        return None, None
    if raw is None:
        return None, None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="ignore")
    owner, sep, path = raw.partition("|")
    if sep and owner.isdigit():
        return int(owner), path
    return None, str(raw)


def artifact_filename(path: str) -> str:
    return path.rsplit("/", 1)[-1] if path else "kaspi_pricelist.xml"


# ---------------------------------------------------------------------------
# Уведомление о смене статуса модерации Kaspi (вызывает задача Коммита 12
# при финализации импорта)
# ---------------------------------------------------------------------------


def notify_moderation_result(user_id: int, job_id: str, ok: int, failed: int) -> None:
    """Модерация завершилась: сколько карточек прошло/отклонено."""
    if ok:
        notifications.notify(
            user_id, "kaspi_moderation",
            f"Модерация Kaspi завершена: прошло {ok}, отклонено {failed} "
            f"(джоба {job_id}). Отклонённые карточки — в кабинете: "
            "«Требуют доработок», поля выделены красным.",
        )
    else:
        notifications.notify(
            user_id, "kaspi_moderation",
            f"Модерация Kaspi: все {failed} карточек отклонены (джоба {job_id}). "
            "Причины — в кабинете: «Требуют доработок».",
        )
