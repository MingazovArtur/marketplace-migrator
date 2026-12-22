"""Uzum write-контур (Коммит 14): dry-run, guards, ledger, rollback.

Слои: routers/uzum_write.py — HTTP-обвязка; здесь — вся логика. Образец —
services/kaspi_write.py (Коммит 13), отличия по ТЗ Коммита 14:
  - ops = операции над SKU магазина Uzum (цены/остатки), а не наши товары:
    дифф old→new считается по кэшам клиента (SKU 1 ч, остатки 15 мин),
    commit старые значения НЕ пересчитывает («bypass при commit»);
  - lease/CAS-джобы в uzum_jobs (очередь uzum_api, см. services/uzum_jobs);
  - rollback через API ВОЗМОЖЕН: реверс-джоба отправляет старые значения
    теми же методами с теми же guards и аудит-цепочкой; неизвестные
    старые значения → честный отказ с инструкцией;
  - consent: live-commit требует явного согласия «понимаю, что цены/
    остатки изменятся в магазине» (первый — модальное подтверждение);
  - edit-permission не угадываем: 403 SKU_UPDATE на commit → джоба
    останавливается, ключ → edit_denied, подсказка в UI.

Guard'ы (ТЗ 14.4; границы — из спеки, ничего не выдумано):
  blocking:
    BAD_PRICE          — sellPrice/fullPrice вне 1..999999000 или не целые
                         (спека §6: integer, minimum 1, maximum 999999000);
    BAD_AMOUNT         — остаток < 0 или вне int32 (спека §7);
    BARCODE_MISSING    — у stock-операции нет штрихкода (ни в операции,
                         ни в кэше магазина) — спека §7: barcode обязателен;
    BARCODE_DUPLICATE  — один штрихкод на две+ операции партии (спека §7:
                         «должно быть уникальным»);
    BARCODE_FOREIGN    — штрихкод не принадлежит магазину ключа;
    SKU_NOT_FOUND      — skuId нет в карточках магазина (кэш SKU);
    SKU_PRODUCT_MISMATCH — skuId не входит в productId карточки (ТЗ:
                         consistency-проверка).
  confirmable:
    PRICE_DEVIATION    — |new-old|/old > UZUM_MAX_PRICE_CHANGE_PCT (30%),
                         подтверждение per-item (confirm_id = code:index).

Ledger uzum_write_ops: идемпотентность sha256(user, shop, sku/barcode,
field, new_value, body-hash, UTC-день) — дубль → skipped БЕЗ вызова;
аудит всех операций включая skipped/blocked; retry только failed ≤5 с
backoff; ретеншн 180 дней (beat tasks.purge_uzum_ops). В error — только
санитизированные сообщения (код ошибки, без ключа и тел ответов).

Квота-заглушка до Коммита 9: UZUM_FREE_SKU_PER_MONTH через export_quota
items-дедуп (платформа 'uzum'; id элемента — детерминированный int32-хеш
uzum skuId: колонка квоты Integer, а skuId Uzum — int64).
"""

import hashlib
import json
import logging
import secrets
from datetime import timedelta

from core.exceptions import AppException
from core.redis_client import redis_client
from core.time import utcnow
from database.models import UzumWriteOp
from database.session import SessionLocal
from services import export_quota, uzum_credentials, uzum_jobs
from services import uzum_api_client as api

logger = logging.getLogger(__name__)

# ==================== Константы контура ====================

# Спека §6: integer, minimum 1, maximum 999999000
PRICE_MIN = 1
PRICE_MAX = 999999000
# Спека §7: amount — int32, остатки >= 0
INT32_MAX = 2147483647

USER_LOCK_TTL_SEC = 300  # per-user лок: SET NX EX 300
RETRY_MAX_ATTEMPTS = 5  # retry только failed, максимум 5
RETRY_BACKOFF_MIN = 5  # первая пауза retry, минуты (×2 рост)
OP_RETENTION_DAYS = 180  # аудит ledger: 180 дней, потом purge
TERMINAL_OP_STATUSES = ("ok", "skipped", "blocked", "rolled_back")

GUARD_BLOCKING = "blocking"
GUARD_NON_CONFIRMABLE = "non_confirmable"
GUARD_CONFIRMABLE = "confirmable"

GUARD_LEVELS = {
    "BAD_PRICE": GUARD_BLOCKING,
    "BAD_AMOUNT": GUARD_BLOCKING,
    "BARCODE_MISSING": GUARD_BLOCKING,
    "BARCODE_DUPLICATE": GUARD_NON_CONFIRMABLE,
    "BARCODE_FOREIGN": GUARD_NON_CONFIRMABLE,
    "SKU_NOT_FOUND": GUARD_NON_CONFIRMABLE,
    "SKU_PRODUCT_MISMATCH": GUARD_NON_CONFIRMABLE,
    "PRICE_DEVIATION": GUARD_CONFIRMABLE,
}

USER_LOCK_PREFIX = "uzum:write:lock:"

CONSENT_TEXT = (
    "Я понимаю, что цены/остатки изменятся в моём магазине Uzum: операции "
    "применяются к живому каталогу через Seller Open API."
)


class UzumWriteBusy(AppException):
    """Per-user лок: уже идёт commit этого пользователя (409)."""

    def __init__(self):
        super().__init__(
            message=(
                "Уже идёт отправка в Uzum (не более одной одновременно) — " "повторите через минуту"
            ),
            status_code=409,
            error_code="UZUM_WRITE_BUSY",
        )


class UzumWriteGuard(AppException):
    """Есть guard'ы, требующие явного подтверждения (409 UZUM_WRITE_GUARD)."""

    def __init__(self, pending: list[str], details: dict):
        super().__init__(
            message=(
                "Есть предупреждения, требующие подтверждения: "
                + ", ".join(pending)
                + ". Отметьте их в форме (confirm_guards) или исправьте значения."
            ),
            status_code=409,
            error_code="UZUM_WRITE_GUARD",
            details=details,
        )


# ==================== Идемпотентность и квота ====================


def price_fragment(op_row: dict, src: dict) -> dict:
    """NewPriceSku (спека §6): {skuId, fullPrice, sellPrice, skuTitle}.

    Чистая функция — контракт-тест валидирует её против закоммиченного
    снапшота спеки (tests/test_uzum_contract.py).
    """
    fragment = {
        "skuId": op_row.get("sku_id"),
        "fullPrice": _int_or_none(src.get("full_price")) or _int_or_none(op_row.get("new_value")),
        "sellPrice": _int_or_none(op_row.get("new_value")),
    }
    # Опциональные поля OMIT при отсутствии: спека не объявляет nullable
    if op_row.get("sku_title"):
        fragment["skuTitle"] = op_row["sku_title"]
    return fragment


def stock_fragment(op_row: dict) -> dict:
    """RestSellerSkuFbsAmountDto (спека §7): barcode обязателен, amount int32."""
    fragment = {
        "barcode": op_row.get("barcode"),
        "amount": _int_or_none(op_row.get("new_value")) or 0,
    }
    if op_row.get("sku_id") is not None:
        fragment["skuId"] = op_row["sku_id"]
    if op_row.get("sku_title"):
        fragment["skuTitle"] = op_row["sku_title"]
    return fragment


def idempotency_key(user_id: int, shop_id: int, row: dict, body_fragment: dict) -> str:
    """sha256(user, shop, sku/barcode, field, new_value, body-hash, UTC-день).

    Один день в ключе: повторная отправка того же значения на следующий
    день — осознанное действие (цена могла измениться на маркете), а в
    тот же день — защита от дабл-клика/повторной доставки.
    """
    body_hash = hashlib.sha256(
        json.dumps(body_fragment, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    day = utcnow().strftime("%Y-%m-%d")
    sku_or_barcode = str(row.get("sku_id") or "") or str(row.get("barcode") or "")
    material = (
        f"{user_id}|{shop_id}|{sku_or_barcode}|{row.get('field')}|"
        f"{row.get('new_value')}|{body_hash}|{day}"
    )
    return hashlib.sha256(material.encode()).hexdigest()


def quota_item_id(sku_id) -> int:
    """Детерминированный int32-id для export_quota_items.product_id.

    Колонка квоты — Integer (int32), skuId Uzum — int64: прямой INSERT
    переполнился бы в Postgres. Хеш стабилен (дедуп работает), в UI
    квота показывает только счётчики.
    """
    digest = hashlib.sha256(f"uzum-sku:{sku_id}".encode()).hexdigest()[:8]
    return int(digest, 16) % 2147483647 or 1


# ==================== Guards ====================


def evaluate_op_guards(
    op: dict,
    *,
    sku_row: dict | None,
    barcode: str | None,
    barcode_counts: dict[str, int],
    shop_barcodes: set[str],
) -> list[dict]:
    """Все guard'ы одной операции. Чистая функция (тестируется напрямую).

    sku_row — строка кэша SKU (None → SKU_NOT_FOUND); barcode —
    разрешённый штрихкод операции (явный или из кэша магазина);
    shop_barcodes — все штрихкоды магазина ключа (стоки + карточки).
    """
    guards: list[dict] = []

    def _add(code: str, message: str, **extra):
        guards.append({"code": code, "level": GUARD_LEVELS[code], "message": message, **extra})

    if sku_row is None:
        _add(
            "SKU_NOT_FOUND",
            f"SKU {op.get('sku_id')} не найден в карточках магазина — обновите "
            "каталог (кнопка «Обновить каталог») или проверьте skuId",
        )
        return guards

    if op.get("field") == "price":
        for name, value in (
            ("sellPrice", op.get("sell_price")),
            ("fullPrice", op.get("full_price")),
        ):
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool):
                _add("BAD_PRICE", f"{name} должно быть целым числом сумов")
            elif not (PRICE_MIN <= value <= PRICE_MAX):
                _add(
                    "BAD_PRICE",
                    f"{name} вне допустимых границ {PRICE_MIN}..{PRICE_MAX} "
                    "(целые сумы, спека Uzum)",
                )
        old_price = sku_row.get("price")
        new_price = op.get("sell_price")
        if (
            isinstance(old_price, (int, float))
            and old_price > 0
            and isinstance(new_price, int)
            and PRICE_MIN <= new_price <= PRICE_MAX
            and abs(new_price - old_price) / old_price * 100 > settings_price_pct()
        ):
            _add(
                "PRICE_DEVIATION",
                f"Цена отличается от текущей в магазине больше чем на "
                f"{settings_price_pct():.0f}% ({int(old_price)} → {new_price} сум)",
                old_price=int(old_price),
                new_price=new_price,
            )

    if op.get("field") == "stock":
        amount = op.get("amount")
        if not isinstance(amount, int) or isinstance(amount, bool):
            _add("BAD_AMOUNT", "Остаток должен быть целым числом")
        elif amount < 0 or amount > INT32_MAX:
            _add("BAD_AMOUNT", f"Остаток должен быть в границах 0..{INT32_MAX} (int32)")
        if not barcode:
            _add(
                "BARCODE_MISSING",
                "У операции остатка нет штрихкода — он обязателен (спека Uzum: "
                "barcode уникален в батче); обновите каталог, если SKU без ШК",
            )
        elif barcode_counts.get(barcode, 0) > 1:
            _add("BARCODE_DUPLICATE", f"Штрихкод {barcode} указан в нескольких операциях партии")
        elif barcode not in shop_barcodes:
            _add(
                "BARCODE_FOREIGN",
                f"Штрихкод {barcode} не принадлежит магазину ключа — проверьте "
                "выбор магазина и каталог",
            )

    # consistency: skuId входит в productId карточки магазина
    declared_product = op.get("product_id")
    card_product = (sku_row or {}).get("product_id")
    if (
        declared_product is not None
        and card_product is not None
        and int(declared_product) != int(card_product)
    ):
        _add(
            "SKU_PRODUCT_MISMATCH",
            f"SKU {op.get('sku_id')} принадлежит карточке "
            f"{card_product}, а не {declared_product}",
        )
    return guards


def settings_price_pct() -> float:
    from core.config import settings

    return float(settings.UZUM_MAX_PRICE_CHANGE_PCT)


# ==================== Dry-run preview (ноль write-вызовов) ====================


def _token_or_409(user_id: int) -> str:
    token = uzum_credentials.get_active_token(user_id)
    if not token:
        raise AppException(
            message=(
                "Сначала сохраните ключ Uzum API (кабинет Uzum → «Ключи API», "
                "затем поле «Ключ» на этой странице)"
            ),
            status_code=409,
            error_code="UZUM_TOKEN_MISSING",
        )
    return token


def _resolve_barcode(op: dict, sku_row: dict | None, stocks_by_sku: dict) -> str | None:
    """Штрихкод операции: явный или из кэшей магазина (стоки → карточки)."""
    explicit = str(op.get("barcode") or "").strip()
    if explicit:
        return explicit
    if op.get("sku_id") is not None:
        stock = stocks_by_sku.get(int(op["sku_id"]))
        if stock and stock.get("barcode"):
            return str(stock["barcode"])
    if sku_row and sku_row.get("barcode") is not None:
        return str(sku_row["barcode"])
    return None


def _build_rows(user_id: int, token: str, shop_id: int, ops: list[dict]) -> list[dict]:
    """Дифф old→new + guards по каждой операции (кэши клиента, ноль write)."""
    sku_rows = api.sku_index(user_id, token, shop_id)
    stocks = api.stocks_all(user_id, token)
    sku_by_id = {int(r["sku_id"]): r for r in sku_rows}
    stocks_by_sku = {int(s["sku_id"]): s for s in stocks if s.get("sku_id") is not None}
    stocks_by_barcode = {str(s["barcode"]): s for s in stocks if s.get("barcode")}
    shop_barcodes = set(stocks_by_barcode) | {
        str(r["barcode"]) for r in sku_rows if r.get("barcode") is not None
    }

    # дубли штрихкодов в партии (после разрешения)
    resolved: list[str | None] = []
    for op in ops:
        resolved.append(
            _resolve_barcode(
                op,
                sku_by_id.get(int(op["sku_id"])) if op.get("sku_id") is not None else None,
                stocks_by_sku,
            )
        )
    barcode_counts: dict[str, int] = {}
    for bc in resolved:
        if bc:
            barcode_counts[bc] = barcode_counts.get(bc, 0) + 1

    rows = []
    for idx, op in enumerate(ops):
        sku_row = sku_by_id.get(int(op["sku_id"])) if op.get("sku_id") is not None else None
        barcode = resolved[idx]
        guards = evaluate_op_guards(
            op,
            sku_row=sku_row,
            barcode=barcode,
            barcode_counts=barcode_counts,
            shop_barcodes=shop_barcodes,
        )
        for g in guards:
            if g["level"] == GUARD_CONFIRMABLE:
                g["confirm_id"] = f"{g['code']}:{idx}"

        if op.get("field") == "price":
            old_value = sku_row.get("price") if sku_row else None
            new_value = op.get("sell_price")
        else:
            old_value = None
            if op.get("sku_id") is not None and op["sku_id"] in stocks_by_sku:
                old_value = stocks_by_sku[op["sku_id"]].get("amount")
            elif barcode and barcode in stocks_by_barcode:
                old_value = stocks_by_barcode[barcode].get("amount")
            new_value = op.get("amount")

        blocking = any(g["level"] in (GUARD_BLOCKING, GUARD_NON_CONFIRMABLE) for g in guards)
        rows.append(
            {
                "index": idx,
                "field": op.get("field"),
                "sku_id": op.get("sku_id"),
                "product_id": (sku_row or {}).get("product_id") or op.get("product_id"),
                "barcode": barcode,
                "sku_title": (sku_row or {}).get("sku_title"),
                "old_value": None if old_value is None else str(old_value),
                "new_value": None if new_value is None else str(new_value),
                "guards": guards,
                "would": "blocked" if blocking else "apply",
            }
        )
    return rows


def preview(
    user_id: int,
    shop_id: int,
    ops: list[dict],
    *,
    kind: str = "write",
    rollback_of: str | None = None,
) -> dict:
    """Dry-run: дифф old→new + guards. НОЛЬ write-вызовов (кэши клиента).

    Чтения (кэш SKU 1 ч / остатки 15 мин / магазины 24 ч) — допустимы,
    списываются из дневного лимита чтений.
    """
    api.ensure_enabled()
    token = _token_or_409(user_id)

    if not ops:
        raise AppException(
            message="Не выбраны операции", status_code=400, error_code="VALIDATION_ERROR"
        )
    if len(ops) > _max_ops():
        raise AppException(
            message=f"Максимум {_max_ops()} операций за одну отправку",
            status_code=400,
            error_code="VALIDATION_ERROR",
        )

    shops_list = api.shops(user_id, token)
    if not any(int(s.get("id")) == int(shop_id) for s in shops_list if isinstance(s, dict)):
        raise AppException(
            message=(
                f"Магазин {shop_id} не найден в списке ваших магазинов Uzum — "
                "обновите ключ или выберите магазин из списка"
            ),
            status_code=400,
            error_code="UZUM_SHOP_NOT_FOUND",
        )

    rows = _build_rows(user_id, token, int(shop_id), ops)
    job_id = secrets.token_urlsafe(12)
    payload = {
        "shop_id": int(shop_id),
        "ops": ops,
        "rows": rows,
        "rollback_of": rollback_of,
    }
    uzum_jobs.create_job(user_id, int(shop_id), kind, payload, job_id)

    from services import funnel

    funnel.emit(
        "uzum_write_dryrun",
        user_id=user_id,
        props={
            "ops": len(ops),
            "blocked": sum(1 for r in rows if r["would"] == "blocked"),
            "kind": kind,
        },
    )
    job = uzum_jobs.get_job(job_id)
    return public_job(job)


def _max_ops() -> int:
    from core.config import settings

    return int(settings.UZUM_WRITE_MAX_OPS)


# ==================== Публичное представление джобы ====================


def job_summary(job) -> dict:
    payload = job.payload or {}
    rows = payload.get("rows") or []
    if job.result:
        counts = dict.fromkeys(("ok", "failed", "skipped", "blocked", "pending"), 0)
        for key, value in job.result.items():
            counts[key] = value
        return counts
    return {
        "total": len(rows),
        "would_apply": sum(1 for r in rows if r.get("would") == "apply"),
        "blocked": sum(1 for r in rows if r.get("would") == "blocked"),
        "confirmable": sorted(
            {
                g.get("confirm_id") or g["code"]
                for r in rows
                for g in r.get("guards", [])
                if g.get("level") == GUARD_CONFIRMABLE
            }
        ),
    }


def public_job(job) -> dict:
    """Ответ API: строки диффа + guards + итог (без служебных полей)."""
    if job is None:
        raise AppException(message="Задача не найдена", status_code=404, error_code="NOT_FOUND")
    cred = uzum_credentials.credential_info(job.user_id)
    return {
        "job_id": job.id,
        "kind": job.kind,
        "status": job.status,
        "shop_id": job.shop_id,
        "rows": (job.payload or {}).get("rows") or [],
        "summary": job_summary(job),
        "result": job.result,
        "error": job.error,
        "rollback_of": (job.payload or {}).get("rollback_of"),
        "consent_required": bool(cred.get("consent_required")),
        "created_at": job.created_at.isoformat() if job.created_at else None,
    }


def assert_job_owner(job, user_id: int) -> None:
    if job.user_id != user_id:
        raise AppException("Задача не найдена", status_code=404, error_code="NOT_FOUND")


# ==================== Commit: ledger + постановка в очередь ====================


class _UserLock:
    """Per-user лок: SET NX EX 300 (одна отправка одновременно)."""

    def __init__(self, user_id: int):
        self.key = f"{USER_LOCK_PREFIX}{user_id}"

    def acquire(self) -> None:
        got = redis_client.set(self.key, "1", nx=True, ex=USER_LOCK_TTL_SEC)
        if not got:
            raise UzumWriteBusy()

    def release(self) -> None:
        try:
            redis_client.delete(self.key)
        except Exception:  # pragma: no cover
            logger.warning("uzum_write: не удалось снять лок %s", self.key)


def _unconfirmed_guards(job, confirm_guards: set) -> list[str]:
    """Подтверждаемые guard'ы (per-item confirm_id), которых нет в списке."""
    return sorted(
        {
            g["confirm_id"]
            for r in (job.payload or {}).get("rows", [])
            for g in r.get("guards", [])
            if g.get("level") == GUARD_CONFIRMABLE and g.get("confirm_id") not in confirm_guards
        }
    )


def commit(user_id: int, job_id: str, confirm_guards: list[str], consent: bool) -> dict:
    """Подтверждение: серверная валидация confirm + consent → ledger → очередь.

    Старые значения НЕ пересчитываем («bypass при commit», ТЗ 14.4):
    отправляются ровно те новые значения, что были в preview.
    """
    api.ensure_enabled()
    _token_or_409(user_id)

    job = uzum_jobs.get_job(job_id)
    if job is None:
        raise AppException(
            message="Задача не найдена — сделайте новый предпросмотр",
            status_code=404,
            error_code="NOT_FOUND",
        )
    assert_job_owner(job, user_id)
    if job.status != uzum_jobs.STATUS_PREVIEW:
        raise AppException(
            message=(
                f"Джоба уже в состоянии «{job.status}» — повторная отправка той же "
                "джобы запрещена (идемпотентность ledger); сделайте новый предпросмотр"
            ),
            status_code=409,
            error_code="UZUM_WRITE_STATE",
        )

    if not consent:
        raise AppException(
            message=(
                "Требуется явное согласие: «"
                + CONSENT_TEXT
                + "» — отметьте чекбокс согласия в форме."
            ),
            status_code=409,
            error_code="UZUM_WRITE_CONSENT_REQUIRED",
        )

    confirmed = set(confirm_guards or [])
    pending = _unconfirmed_guards(job, confirmed)
    if pending:
        raise UzumWriteGuard(pending, {"guards": pending})

    # Первый live-commit: фиксируем consent (идемпотентно)
    consent_at = uzum_credentials.accept_consent(user_id)

    lock = _UserLock(user_id)
    lock.acquire()
    try:
        summary = _commit_ledger(user_id, job, confirmed)
        queued = uzum_jobs.queue_job(job_id)
        if not queued:
            raise AppException(
                message="Джоба уже не в состоянии preview — повторите предпросмотр",
                status_code=409,
                error_code="UZUM_WRITE_STATE",
            )
        from tasks import uzum_write_commit_task

        uzum_write_commit_task.apply_async((user_id, job_id), queue="uzum_api")
    finally:
        lock.release()

    from services import funnel

    funnel.emit(
        "uzum_write_commit",
        user_id=user_id,
        props={"job_id": job_id, "ops": summary.get("total", 0), "kind": job.kind},
    )
    uzum_credentials.mark_used(user_id)
    job = uzum_jobs.get_job(job_id)
    return {
        "job_id": job_id,
        "status": uzum_jobs.STATUS_QUEUED,
        "summary": summary,
        "consent_at": consent_at.isoformat() if consent_at else None,
        "quota": export_quota.get_quota_usage(user_id, "uzum"),
    }


def _body_fragment(row: dict) -> dict:
    """Тело операции для body-hash идемпотентности (фрагмент запроса)."""
    if row.get("field") == "price":
        return {
            "skuId": row.get("sku_id"),
            "fullPrice": _int_or_none(row.get("full_price")),
            "sellPrice": _int_or_none(row.get("new_value")),
        }
    return {"barcode": row.get("barcode"), "amount": _int_or_none(row.get("new_value"))}


def _int_or_none(value):
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _commit_ledger(user_id: int, job, confirmed: set) -> dict:
    """Ledger-проход: blocked/skipped/pending по строкам джобы (sync)."""
    payload = job.payload or {}
    shop_id = int(payload.get("shop_id") or 0)
    rows = payload.get("rows") or []
    ops_payload = payload.get("ops") or []

    summary = {"total": len(rows), "ok": 0, "failed": 0, "skipped": 0, "blocked": 0, "pending": 0}
    pending_sku_ids: list[int] = []
    now = utcnow()
    with SessionLocal() as session:
        for row in rows:
            op = (
                ops_payload[row["index"]]
                if row.get("index") is not None and row["index"] < len(ops_payload)
                else {}
            )
            guards = row.get("guards", [])
            non_ok = [g for g in guards if g.get("level") != GUARD_CONFIRMABLE]
            fragment = _body_fragment(
                {**row, **{k: op.get(k) for k in ("sell_price", "full_price")}}
            )
            key = idempotency_key(user_id, shop_id, row, fragment)

            if non_ok:
                # blocked: аудит обязателен, отправки нет
                _upsert_op(
                    session,
                    user_id,
                    job.id,
                    row,
                    key,
                    status="blocked",
                    error="; ".join(g["message"] for g in non_ok)[:512],
                    confirmed=sorted(confirmed),
                )
                summary["blocked"] += 1
                continue

            existing = (
                session.query(UzumWriteOp).filter(UzumWriteOp.idempotency_key == key).one_or_none()
            )
            if existing is not None and existing.status in ("ok", "pending", "skipped"):
                existing.job_id = job.id
                summary["skipped"] += 1
                continue
            if existing is not None and existing.status == "failed":
                if existing.attempts >= RETRY_MAX_ATTEMPTS:
                    _upsert_op(
                        session,
                        user_id,
                        job.id,
                        row,
                        key,
                        status="blocked",
                        error="Превышен лимит попыток (5)",
                        confirmed=[],
                        attempts=existing.attempts,
                    )
                    summary["blocked"] += 1
                    continue
                if existing.next_retry_at and existing.next_retry_at > now:
                    summary["skipped"] += 1
                    continue

            _upsert_op(
                session,
                user_id,
                job.id,
                row,
                key,
                status="pending",
                error=None,
                confirmed=sorted(confirmed),
            )
            summary["pending"] += 1
            if row.get("sku_id") is not None:
                pending_sku_ids.append(int(row["sku_id"]))
        session.commit()

    # Квота-заглушка (ТЗ 14.1): UZUM_FREE_SKU_PER_MONTH через items-дедуп
    if pending_sku_ids:
        export_quota.check_quota(
            user_id, "uzum", [{"id": quota_item_id(s)} for s in pending_sku_ids]
        )
    return summary


def _upsert_op(
    session,
    user_id: int,
    job_id: str,
    row: dict,
    key: str,
    *,
    status: str,
    error: str | None,
    confirmed: list[str],
    attempts: int | None = None,
) -> UzumWriteOp:
    """Создать/обновить операцию ledger (аудит каждой, включая blocked)."""
    existing = session.query(UzumWriteOp).filter(UzumWriteOp.idempotency_key == key).one_or_none()
    if existing is not None:
        existing.job_id = job_id
        existing.status = status
        existing.error = error
        existing.confirmed_guards = confirmed
        existing.updated_at = utcnow()
        if attempts is not None:
            existing.attempts = attempts
        return existing
    op = UzumWriteOp(
        user_id=user_id,
        job_id=job_id,
        field=row.get("field") or "",
        shop_id=row.get("shop_id"),
        product_id=row.get("product_id"),
        sku_id=row.get("sku_id"),
        barcode=row.get("barcode"),
        old_value=row.get("old_value"),
        new_value=row.get("new_value"),
        idempotency_key=key,
        status=status,
        confirmed_guards=confirmed,
        error=error,
        attempts=attempts or 0,
    )
    session.add(op)
    session.flush()
    return op


# ==================== Воркер: отправка батчей (очередь uzum_api) ====================


class _FatalJobError(Exception):
    """Провал всей джобы: ключ отозван / edit_denied (стоп обработки)."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def process_job(user_id: int, job_id: str) -> dict | None:
    """Воркер uzum_api: claim (lease/CAS) → батчи → finish по attempt.

    Возвращает итог {ok, failed, skipped, blocked, pending} или None
    (повторная доставка при живом lease / джоба закрыта → no-op).
    Вызывается tasks.uzum_write_commit_task.
    """
    attempt = uzum_jobs.claim_job(job_id)
    if attempt is None:
        return None

    job = uzum_jobs.get_job(job_id)
    if job is None:
        return None

    result = {"ok": 0, "failed": 0, "skipped": 0, "blocked": 0, "pending": 0}
    fatal: str | None = None
    try:
        token = uzum_credentials.get_active_token(user_id)
        if not token:
            raise _FatalJobError("Ключ Uzum API отсутствует или отозван — джоба остановлена")
        _send_batches(user_id, token, job, result)
        status = uzum_jobs.STATUS_DONE
    except _FatalJobError as e:
        fatal = e.message
        status = uzum_jobs.STATUS_FAILED
    except AppException as e:  # pragma: no cover — неожиданная ошибка контура
        fatal = e.message[:512]
        status = uzum_jobs.STATUS_FAILED

    uzum_jobs.set_result(job_id, result, fatal)
    finished = uzum_jobs.finish_job(job_id, status, attempt)

    if finished:
        # Событие воронки — ровно одно, на выигранный finish
        from services import funnel

        funnel.emit(
            "uzum_write_fail" if (result["failed"] or fatal) else "uzum_write_ok",
            user_id=user_id,
            props={
                "job_id": job_id,
                "ok": result["ok"],
                "failed": result["failed"],
                "pending": result["pending"],
                "kind": job.kind,
            },
        )
        if job.kind == "rollback" and result["ok"]:
            _mark_original_rolled_back(user_id, job)
    uzum_credentials.mark_used(user_id)
    return result


def _send_batches(user_id: int, token: str, job, result: dict) -> None:
    """Ledger pending-операции → батчи (спека §6–§7) → API-вызовы.

    Плоские dict вместо ORM-инстанцев (после commit сессия отсоединяет
    объекты — тот же урок, что kaspi_write._commit_sync). Батчи по
    лимитам: цены — один POST на карточку (skuList), остатки — чанки
    UZUM_WRITE_STOCK_BATCH. edit_denied (403 SKU_UPDATE) останавливает
    джобу целиком; дневной лимит — оставшиеся pending (завтра).
    """
    from core.config import settings

    payload = job.payload or {}
    shop_id = int(payload.get("shop_id") or 0)
    rows_by_key = {(r.get("field"), r.get("sku_id")): r for r in payload.get("rows") or []}
    ops_by_key = {}
    for op in payload.get("ops") or []:
        ops_by_key[(op.get("field"), op.get("sku_id"))] = op

    # Плоский снимок pending-оперций ledger (id — ключ финализации)
    with SessionLocal() as session:
        pending = (
            session.query(UzumWriteOp)
            .filter(
                UzumWriteOp.user_id == user_id,
                UzumWriteOp.job_id == job.id,
                UzumWriteOp.status == "pending",
            )
            .all()
        )
        flat = [
            {
                "id": op.id,
                "field": op.field,
                "sku_id": op.sku_id,
                "barcode": op.barcode,
                "product_id": op.product_id,
                "new_value": op.new_value,
                "attempts": op.attempts or 0,
            }
            for op in pending
        ]

    price_batches: dict[int, list] = {}
    stock_items: list = []
    for op in flat:
        row = rows_by_key.get((op["field"], op["sku_id"])) or {}
        src = ops_by_key.get((op["field"], op["sku_id"])) or {}
        if op["field"] == "price":
            product_id = op["product_id"] or row.get("product_id")
            if product_id is None:
                result["failed"] += 1
                _finish_op(op["id"], "failed", "Нет productId карточки для цены — обновите каталог")
                continue
            fragment = price_fragment({**op, "sku_title": row.get("sku_title")}, src)
            price_batches.setdefault(int(product_id), []).append((op, fragment))
        else:
            if not op["barcode"]:
                result["failed"] += 1
                _finish_op(op["id"], "failed", "Нет штрихкода для обновления остатка")
                continue
            fragment = stock_fragment({**op, "sku_title": row.get("sku_title")})
            stock_items.append((op, fragment))

    # Батчи: (метод, тело-спеки, [op dicts])
    batches: list[tuple[str, dict, list]] = []
    for product_id, items in price_batches.items():
        batches.append(
            (
                "price",
                {"productId": product_id, "skuList": [f for _, f in items]},
                [op for op, _ in items],
            )
        )
    batch_size = max(1, int(settings.UZUM_WRITE_STOCK_BATCH))
    for i in range(0, len(stock_items), batch_size):
        chunk = stock_items[i : i + batch_size]
        batches.append(
            (
                "stock",
                {"skuAmountList": [f for _, f in chunk]},
                [op for op, _ in chunk],
            )
        )

    stop_reason: str | None = None
    ok_sku_ids: list[int] = []
    for method, body, ops in batches:
        if stop_reason:
            # не отправлены из-за стоп-причины (дневной лимит/edit_denied)
            result["pending"] += len(ops)
            continue
        _bump_attempts([op["id"] for op in ops])
        try:
            if method == "price":
                api.set_prices(user_id, token, shop_id, body)
            else:
                api.set_stocks(user_id, token, body)
        except api.UzumEditDenied:
            # ТЗ 14.2: 403 SKU_UPDATE на live-commit — стоп джобы, edit_denied
            uzum_credentials.set_status(user_id, uzum_credentials.STATUS_EDIT_DENIED)
            for op in ops:
                result["failed"] += 1
                _finish_op(
                    op["id"],
                    "failed",
                    "edit_denied: ключ без права редактирования (403 SKU_UPDATE)",
                )
            stop_reason = "edit_denied"
            continue
        except AppException as e:
            code = getattr(e, "error_code", "")
            retryable = code in (
                "UZUM_API_UNAVAILABLE",
                "UZUM_API_CB",
                "UZUM_API_RATE_LIMITED",
                "UZUM_API_BUDGET",
                "UZUM_API_DAILY",
                "UZUM_API_KILLED",
            )
            for op in ops:
                result["failed"] += 1
                # Санитизация: код + краткий текст, БЕЗ тел ответов
                _finish_op(op["id"], "failed", f"{code}: {e.message}"[:512], retryable=retryable)
            if code in ("UZUM_API_BUDGET", "UZUM_API_DAILY"):
                # Дневной лимит исчерпан: остальные — pending (завтра, ТЗ 14.4)
                stop_reason = code
            continue
        for op in ops:
            result["ok"] += 1
            _finish_op(op["id"], "ok", None)
            if op["sku_id"] is not None:
                ok_sku_ids.append(int(op["sku_id"]))

    if ok_sku_ids:
        # Квота-заглушка: списание после успешных отправок (дедуп в items)
        export_quota.consume_quota(user_id, "uzum", [{"id": quota_item_id(s)} for s in ok_sku_ids])
    if stop_reason == "edit_denied":
        raise _FatalJobError(
            "Ключ Uzum без права редактирования (403 SKU_UPDATE) — джоба "
            "остановлена. Выпустите ключ с разрешением в кабинете Uzum "
            "(раздел «Ключи API») и сохраните его заново."
        )


def _bump_attempts(op_ids: list[int]) -> None:
    """Попытка отправки фиксируется ДО вызова (аудит честного счётчика)."""
    if not op_ids:
        return
    with SessionLocal() as session:
        session.query(UzumWriteOp).filter(UzumWriteOp.id.in_(op_ids)).update(
            {"attempts": UzumWriteOp.attempts + 1, "updated_at": utcnow()},
            synchronize_session=False,
        )
        session.commit()


def _finish_op(op_id: int, status: str, error: str | None, *, retryable: bool = False) -> None:
    """Финализировать операцию ledger по id (аудит всегда, включая blocked)."""
    with SessionLocal() as session:
        row = session.get(UzumWriteOp, op_id)
        if row is None:
            return
        row.status = status
        row.error = error
        if status == "failed" and retryable:
            backoff_min = RETRY_BACKOFF_MIN * (2 ** max(0, (row.attempts or 1) - 1))
            row.next_retry_at = utcnow() + timedelta(minutes=backoff_min)
        elif status == "ok":
            row.next_retry_at = None
        session.commit()


def _mark_original_rolled_back(user_id: int, rollback_job) -> None:
    """Успешный rollback → исходные ok-операции получают rolled_back_at."""
    original_id = (rollback_job.payload or {}).get("rollback_of")
    if not original_id:
        return
    now = utcnow()
    with SessionLocal() as session:
        (
            session.query(UzumWriteOp)
            .filter(
                UzumWriteOp.user_id == user_id,
                UzumWriteOp.job_id == original_id,
                UzumWriteOp.status == "ok",
            )
            .update({"rolled_back_at": now}, synchronize_session=False)
        )
        session.commit()


# ==================== Retry / Rollback / Ledger ====================


def retry(user_id: int, job_id: str) -> dict:
    """Повтор ТОЛЬКО failed операций: attempts < 5, backoff выдержан."""
    api.ensure_enabled()
    _token_or_409(user_id)

    job = uzum_jobs.get_job(job_id)
    if job is None:
        raise AppException(message="Задача не найдена", status_code=404, error_code="NOT_FOUND")
    assert_job_owner(job, user_id)
    if job.status not in (uzum_jobs.STATUS_DONE, uzum_jobs.STATUS_FAILED):
        raise AppException(
            message=f"Повтор доступен только для завершённых джоб (статус «{job.status}»)",
            status_code=409,
            error_code="UZUM_WRITE_STATE",
        )

    now = utcnow()
    with SessionLocal() as session:
        failed = (
            session.query(UzumWriteOp)
            .filter(
                UzumWriteOp.user_id == user_id,
                UzumWriteOp.job_id == job_id,
                UzumWriteOp.status == "failed",
            )
            .all()
        )
        retryable = [
            op
            for op in failed
            if op.attempts < RETRY_MAX_ATTEMPTS
            and (op.next_retry_at is None or op.next_retry_at <= now)
        ]
        exhausted = [op for op in failed if op.attempts >= RETRY_MAX_ATTEMPTS]
        for op in exhausted:
            op.status = "blocked"
            op.error = (op.error or "") + " — превышен лимит попыток (5)"
        for op in retryable:
            op.status = "pending"
            op.error = None
        session.commit()

    if not retryable:
        return {
            "job_id": job_id,
            "retried": 0,
            "exhausted": len(exhausted),
            "message": "Нет операций для повтора (только failed с непревышенным лимитом и выдержанным backoff)",
        }

    uzum_jobs.retry_queue(job_id)
    from tasks import uzum_write_commit_task

    uzum_write_commit_task.apply_async((user_id, job_id), queue="uzum_api")
    return {"job_id": job_id, "retried": len(retryable), "exhausted": len(exhausted)}


ROLLBACK_INSTRUCTION = (
    "Операция не может быть отменена автоматически: старое значение "
    "неизвестно (у операции не было данных «до»). Проверьте текущее "
    "значение в кабинете Uzum и при необходимости отправьте правку "
    "вручную через предпросмотр. История — в аудите (джоба {job_id})."
)


def rollback(user_id: int, job_id: str) -> dict:
    """Реверс-джоба: старые значения теми же методами и guards (ТЗ 14.4).

    Успешные (ok) операции с известным old_value → новая preview-джоба
    kind='rollback' (те же guards — отклонение >30% подтверждается и в
    обратную сторону). Неизвестные старые значения → честный отказ с
    инструкцией. Откат самой реверс-джобы не делается (аудит-цепочка).
    """
    api.ensure_enabled()
    _token_or_409(user_id)

    job = uzum_jobs.get_job(job_id)
    if job is None:
        raise AppException(message="Задача не найдена", status_code=404, error_code="NOT_FOUND")
    assert_job_owner(job, user_id)
    if job.kind != "write":
        raise AppException(
            message="Реверс-джобы откатывать нельзя — создайте обычную отправку "
            "(история цепочки отката в аудите)",
            status_code=409,
            error_code="UZUM_WRITE_STATE",
        )

    with SessionLocal() as session:
        ops = (
            session.query(UzumWriteOp)
            .filter(UzumWriteOp.user_id == user_id, UzumWriteOp.job_id == job_id)
            .all()
        )
        candidates = [op for op in ops if op.status == "ok"]
        refused = [
            {
                "sku_id": op.sku_id,
                "field": op.field,
                "reason": "старое значение неизвестно",
                "instruction": ROLLBACK_INSTRUCTION.format(job_id=job_id),
            }
            for op in candidates
            if _int_or_none(op.old_value) is None
        ]
        reversible = [op for op in candidates if _int_or_none(op.old_value) is not None]

    if not reversible:
        raise AppException(
            message=(
                "Нечего откатывать: нет успешных операций с известными старыми "
                "значениями" + (f" ({len(refused)} с неизвестными)" if refused else "")
            ),
            status_code=400,
            error_code="UZUM_NOTHING_TO_ROLLBACK",
        )

    reverse_ops = []
    for op in reversible:
        if op.field == "price":
            reverse_ops.append(
                {
                    "field": "price",
                    "sku_id": op.sku_id,
                    "product_id": op.product_id,
                    "sell_price": int(op.old_value),
                }  # type: ignore[arg-type]
            )
        else:
            reverse_ops.append(
                {
                    "field": "stock",
                    "sku_id": op.sku_id,
                    "barcode": op.barcode,
                    "amount": int(op.old_value),
                }  # type: ignore[arg-type]
            )

    reverse = preview(
        user_id, int(job.shop_id or 0), reverse_ops, kind="rollback", rollback_of=job_id
    )

    from services import funnel

    funnel.emit(
        "uzum_write_rollback",
        user_id=user_id,
        props={"job_id": job_id, "ops": len(reverse_ops), "refused": len(refused)},
    )
    return {
        "job_id": reverse["job_id"],
        "rollback_of": job_id,
        "ops": len(reverse_ops),
        "refused": refused,
        "note": (
            "Создан предпросмотр реверс-джобы: старые значения проходят те же "
            "проверки — подтвердите guards и отправьте (кнопка «Отправить»). "
            "После успешного отката исходные операции получат статус rolled_back."
        ),
    }


def list_ops(user_id: int, skip: int = 0, limit: int = 50) -> dict:
    """Ledger пользователя (ownership: только свои операции)."""
    with SessionLocal() as session:
        query = (
            session.query(UzumWriteOp)
            .filter(UzumWriteOp.user_id == user_id)
            .order_by(UzumWriteOp.id.desc())
        )
        total = query.count()
        ops = query.offset(skip).limit(min(limit, 200)).all()
        return {
            "total": total,
            "items": [
                {
                    "id": op.id,
                    "job_id": op.job_id,
                    "field": op.field,
                    "shop_id": op.shop_id,
                    "product_id": op.product_id,
                    "sku_id": op.sku_id,
                    "barcode": op.barcode,
                    "old_value": op.old_value,
                    "new_value": op.new_value,
                    "status": op.status,
                    "attempts": op.attempts,
                    "error": op.error,
                    "confirmed_guards": op.confirmed_guards or [],
                    "rolled_back_at": op.rolled_back_at.isoformat() if op.rolled_back_at else None,
                    "created_at": op.created_at.isoformat() if op.created_at else None,
                    "updated_at": op.updated_at.isoformat() if op.updated_at else None,
                }
                for op in ops
            ],
        }


def purge_old_ops() -> int:
    """Ретеншн 180 дней: ТОЛЬКО терминальные (pending/failed переживают)."""
    cutoff = utcnow() - timedelta(days=OP_RETENTION_DAYS)
    with SessionLocal() as session:
        removed = (
            session.query(UzumWriteOp)
            .filter(
                UzumWriteOp.created_at < cutoff,
                UzumWriteOp.status.in_(TERMINAL_OP_STATUSES),
            )
            .delete(synchronize_session=False)
        )
        session.commit()
    if removed:
        logger.info(
            "uzum_write: purge_old_ops удалил %d терминальных операций (ретеншн %d дн.)",
            removed,
            OP_RETENTION_DAYS,
        )
    return removed
