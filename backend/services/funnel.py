"""Воронка публичного превью-контура (Коммит 2).

Журнал событий product_events (модель в database/models.py, миграция
c2d3e4f5a6b7) + агрегация для админки (GET /api/admin/funnel).

Два типа событий:
  - серверные (emit вызывается из роутов public/): public_upload,
    public_parse_ok, public_parse_fail, public_target_change,
    public_columns_applied, public_claim_ok, public_claim_fail;
  - клиентские beacon (POST /api/public/event, whitelist ниже):
    preview_view, gate_click, register_from_public.

Принцип fire-and-forget: emit НИКОГДА не роняет запрос — любая ошибка
(БД недоступна, кривой props) логируется и проглатывается. Метрика не
должна ломать продукт.

ip_hash = sha256(ip + SECRET_KEY)[:16] — уникальные посетители без
хранения самих IP (152-ФЗ); SECRET_KEY уже есть в окружении, отдельная
соль не заводится.

Дельта 11.3 (находка M2): email_hash = sha256("email:" + email +
SECRET_KEY)[:16] — тот же приём для адресов листа ожидания. Префикс
"email:" в соли исключает коллизии/сшивку с ip_hash (разные домены
входов не сравнимы между собой). Сырые email в product_events больше
не попадают: подписка — только через POST /api/public/waitlist
(waitlist_signups + consent), сюда — лишь псевдоним.
"""

import hashlib
import logging
from datetime import timedelta

from fastapi import Request
from sqlalchemy import func

from core.config import settings
from core.time import utcnow
from database.models import ProductEvent, User
from database.session import SessionLocal

logger = logging.getLogger(__name__)

# Серверные события: имена фиксированы, роуты публичного контура
SERVER_EVENTS = frozenset(
    {
        "public_upload",
        "public_parse_ok",
        "public_parse_fail",
        "public_target_change",
        "public_columns_applied",
        "public_claim_ok",
        # ревью M1: идемпотентный повтор claim / параллельный проигравший —
        # отдельное имя, чтобы public_claim_ok считался ровно один раз
        "public_claim_repeat",
        "public_claim_fail",
        # Конструктор карточки (Коммит 16): воронка «сессия → карточки →
        # проверка → перенос»; repeat/fail — по образцу claim превью
        "constructor_session_start",
        "constructor_autosave",
        "constructor_validate",
        "constructor_card_created",
        "constructor_claim_ok",
        "constructor_claim_repeat",
        "constructor_claim_fail",
        # Коммит 16.1: замыкание воронки — успешная выгрузка шаблона из
        # карточек конструктора (эмитится в контуре экспорта, ровно один
        # раз на выгрузку с карточками конструктора)
        "constructor_export",
        # Kaspi write-контур (Коммит 13): dry-run → commit → модерация →
        # rollback; guard_blocked — отдельное событие для измерения качества
        # данных; feed_enabled — включение авто-загрузки прайс-листа (consent)
        "kaspi_write_dryrun",
        "kaspi_write_ok",
        "kaspi_write_fail",
        "kaspi_write_guard_blocked",
        "kaspi_write_rollback",
        "kaspi_feed_enabled",
        # Планировщик синхронизации (Коммит 15): тик, готовый прайс-лист,
        # отправка TG, попытка auto-commit (available=false — честная метрика
        # «сколько ждут write-канал»)
        "sync_tick",
        "sync_pricelist_ready",
        "sync_tg_sent",
        "sync_auto_commit",
        # Коммит 17: проверки перед выгрузкой — прогон чеклиста и правка
        # статусов документов (сколько пользователей готовит документы)
        "preexport_check_run",
        "cert_status_set",
        # Uzum Seller Open API write-контур (Коммит 14): dry-run → commit →
        # итог воркера (ok/fail — ровно один, на выигранный finish по
        # attempt) → rollback (создание реверс-джобы)
        "uzum_write_dryrun",
        "uzum_write_commit",
        "uzum_write_ok",
        "uzum_write_fail",
        "uzum_write_rollback",
    }
)

# Клиентские beacon-события: всё вне списка — 400 (анти-спам журнала)
CLIENT_EVENT_WHITELIST = frozenset(
    {
        "preview_view",
        "gate_click",
        "register_from_public",
        # Коммит 10 (Uzum): спрос на «перенос под ключ» с SEO-страниц Uzum —
        # измеряем и после запуска бесплатных лимитов (waitlist-блок на страницах)
        "uzum_waitlist",
        # Коммит 16.1: спрос на платные паки — форма email на /pricing.
        # Дельта 11.3 (M2): email из beacon УДАЛЁН — новые артефакты шлют
        # подписку на POST /api/public/waitlist (consent + waitlist_signups,
        # эмит pack_waitlist с {utm_campaign, email_hash} — оттуда). Здесь —
        # ВРЕМЕННАЯ легаси-полоса: старый артефакт /seo-waitlist.js закэширован
        # браузерами как immutable (regex-локация nginx, 30 дней; точная
        # локация с no-cache — в этом же патче, но уже выданные копии не
        # отозвать). Роутер _misc.scrub пропускает только utm_campaign;
        # удалить из whitelist — после 2027-01-08 (полный оборот кэша).
        "pack_waitlist",
    }
)

# Лимит на props клиентского события (байт сериализованного JSON)
CLIENT_PROPS_MAX_BYTES = 2048


def hash_ip(ip: str | None) -> str:
    """sha256(ip + SECRET_KEY)[:16] — псевдонимизация IP для метрики."""
    if not ip:
        return ""
    return hashlib.sha256(f"{ip}:{settings.SECRET_KEY}".encode()).hexdigest()[:16]


def hash_email(email: str) -> str:
    """sha256("email:" + email + SECRET_KEY)[:16] — псевдоним адреса (11.3).

    Как hash_ip, но с префиксом домена входа: ip_hash и email_hash не
    сшиваются между собой (одна и та же строка-вход даёт разные хеши).
    Используется ТОЛЬКО для funnel-props подписки (pack_waitlist) —
    сырой email живёт в waitlist_signups, не в аналитике.
    """
    return hashlib.sha256(f"email:{email}:{settings.SECRET_KEY}".encode()).hexdigest()[:16]


def emit(
    event: str,
    *,
    token: str | None = None,
    user: User | None = None,
    user_id: int | None = None,
    request: Request | None = None,
    props: dict | None = None,
) -> None:
    """Записать событие воронки. Fire-and-forget: ошибки только логируются.

    Синхронная вставка через SessionLocal — из async-роутов вызывать
    через asyncio.to_thread (запись мелкая, но sync-драйвер).

    user_id (Коммит 16.1, фикс ревью): для celery-задач, где ORM-объекта
    User нет, а атрибуция события нужна (constructor_export из
    generate_xlsx_export_task) — взаимозаменяем с user=.
    """
    try:
        ip_hash = ""
        if request is not None:
            from core.rate_limit import get_client_ip

            ip_hash = hash_ip(get_client_ip(request))

        with SessionLocal() as db:
            db.add(
                ProductEvent(
                    event=event[:40],
                    session_token=(token or None),
                    user_id=(user.id if user is not None else user_id),
                    ip_hash=ip_hash,
                    props=props or {},
                )
            )
            db.commit()
    except Exception as e:  # noqa: BLE001 — принципиально: метрика не роняет запрос
        logger.warning("funnel.emit(%s) не записан: %s", event, e)


def funnel_summary(days: int = 14) -> dict:
    """Сводка воронки для админки: по дням, тоталы и конверсии.

    Конверсии считаются по «нижнему» событию к «верхнему»:
      upload_to_preview — public_parse_ok / public_upload
        (пользователь загрузил файл и получил разбираемое превью);
      preview_to_gate   — preview_view / public_parse_ok
        (открыл превью и дошёл до гейта регистрации);
      gate_to_claim     — public_claim_ok / gate_click
        (кликнул в гейт и довёл перенос до аккаунта).
    """
    now = utcnow()
    since = now - timedelta(days=days)

    with SessionLocal() as db:
        rows = (
            db.query(
                func.date(ProductEvent.created_at).label("day"),
                ProductEvent.event,
                func.count(ProductEvent.id),
            )
            .filter(ProductEvent.created_at >= since)
            .group_by("day", ProductEvent.event)
            .order_by("day")
            .all()
        )

    days_counts: dict[str, dict[str, int]] = {}
    totals: dict[str, int] = {}
    for day, event, count in rows:
        key = str(day)
        days_counts.setdefault(key, {})
        days_counts[key][event] = count
        totals[event] = totals.get(event, 0) + count

    def _ratio(top: str, bottom: str) -> float:
        top_n = totals.get(top, 0)
        bottom_n = totals.get(bottom, 0)
        return round(top_n / bottom_n, 3) if bottom_n else 0.0

    return {
        "days": [{"date": day, "counts": counts} for day, counts in days_counts.items()],
        "totals": totals,
        "conversion": {
            "upload_to_preview": _ratio("public_parse_ok", "public_upload"),
            "preview_to_gate": _ratio("preview_view", "public_parse_ok"),
            "gate_to_claim": _ratio("public_claim_ok", "gate_click"),
            # Коммит 16.1: воронка конструктора «зашёл с SEO → собрал → выгрузил»
            "constructor_session_to_card": _ratio(
                "constructor_card_created", "constructor_session_start"
            ),
            "constructor_card_to_export": _ratio("constructor_export", "constructor_card_created"),
        },
    }
