"""Проверки перед выгрузкой (Коммит 17): EAN/GTIN checksum + чеклист
сертификатов по ТН ВЭД.

Цель — меньше отказов модерации площадок: типовые причины отказа
(битый штрихкод, отсутствие обязательного сертификата/декларации)
ловим ДО отправки файла. Проверки справочные и НЕ являются юридической
консультацией: финальное решение об обязательных требованиях принимают
орган по сертификации и таможня (дисклеймер — в UI и _meta справочника).

Три блока проверок (все — warning по умолчанию, blocking НЕ вводим:
сервис бесплатный, проверки не становятся paywall):

1. Штрихкоды (GS1): BARCODE_MISSING / BARCODE_CHECKSUM / BARCODE_DUPLICATE
   (дубль внутри батча). Контрольная цифра — переиспользуем
   services.barcode.validate_barcode (EAN-13/UPC-A/EAN-8 mod-10; длины
   9–11/14 — checksum_warning: проверить нельзя, честно предупреждаем).
   Severity повышается до error только для площадок из конфига
   PLATFORM_BARCODE_STRICT (изначально пусто — площадки сами решают).

2. ТН ВЭД: TNVED_MISSING_REGULATED — кода нет, а категория регулируемая
   (матчинг по suggested-кодам из services.tnved_mapper.suggest_tnved —
   тот же движок, что у /api/tnved/suggest); предупреждаем и предлагаем
   топ-3 кода. Если код есть — список требуемых документов из справочника.

3. Сертификаты: CERT_MISSING / CERT_EXPIRED / CERT_UNKNOWN (код ТН ВЭД
   не покрыт справочником — честное предупреждение, сервис НЕ выдумывает
   требования). Статусы per-product хранит пользователь
   (product_cert_docs, PATCH /api/products/{id}/certs).

Справочник — снапшот backend/static/cert_rules.json (дата и источники в
_meta: ПП РФ 2425, решения ЕЭК/КТС, ТР ТС 007/008/009/017/019/025,
004+020). Матчинг: побеждает самый длинный совпавший префикс (2–4 знака).
Кэш справочника — 24 ч (TTL, как у справочников Kaspi §2).

Единая точка входа run() подключается в export_validator.validate_products
→ проверки автоматически появляются во всех поверхностях: export-preview,
конструктор, публичное превью, Kaspi dry-run, отчёт выгрузки.
"""

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from core.config import settings
from services.barcode import validate_barcode

logger = logging.getLogger(__name__)

# Кэш справочника: 24 ч (файл меняется редко — коммит снапшота)
RULES_CACHE_TTL_SEC = 24 * 3600

_rules_lock = threading.Lock()
_rules_cache: dict | None = None
_rules_cached_at: float = 0.0

DOC_TYPES = ("certificate", "declaration", "sgr", "refusal_letter")
DOC_TYPE_LABELS = {
    "certificate": "Сертификат соответствия",
    "declaration": "Декларация о соответствии",
    "sgr": "Свидетельство о госрегистрации (СГР)",
    "refusal_letter": "Отказное письмо",
}
CERT_STATUSES = ("have", "missing", "unknown", "not_required")


# ---------------------------------------------------------------------------
# Справочник cert_rules.json (снапшот с источниками — гейт Коммита 17)
# ---------------------------------------------------------------------------


def _rules_path() -> Path:
    return settings.BASE_DIR / "static" / "cert_rules.json"


def _load_rules_cached() -> dict:
    """Справочник с кэшем 24 ч. Структура: {_meta, rules: [...]}.

    БД-обёртка не нужна: файл — часть кодовой базы (снапшот коммитится
    вместе с сервисом), чтение лёгкое, TTL спасает от stat() на каждый
    запрос и от рассинхрона при горячей замене файла.
    """
    global _rules_cache, _rules_cached_at
    now = time.monotonic()
    if _rules_cache is not None and now - _rules_cached_at < RULES_CACHE_TTL_SEC:
        return _rules_cache
    with _rules_lock:
        if _rules_cache is not None and time.monotonic() - _rules_cached_at < RULES_CACHE_TTL_SEC:
            return _rules_cache
        try:
            raw = json.loads(_rules_path().read_text(encoding="utf-8"))
            rules = raw.get("rules") or []
            # Сортировка по длине префикса: матчинг «самый длинный побеждает»
            raw["rules_sorted"] = sorted(
                rules, key=lambda r: -len(str(r.get("tnved_prefix") or ""))
            )
            _rules_cache = raw
            _rules_cached_at = time.monotonic()
        except (OSError, ValueError) as e:
            logger.error("preexport: cert_rules.json не читается: %s", e)
            if _rules_cache is None:
                _rules_cache = {"_meta": {}, "rules": [], "rules_sorted": []}
        return _rules_cache


def reset_rules_cache() -> None:
    """Сброс кэша (тесты и hot-reload снапшота)."""
    global _rules_cache, _rules_cached_at
    with _rules_lock:
        _rules_cache = None
        _rules_cached_at = 0.0


def _normalize_code(raw: str | None) -> str:
    """ТН ВЭД-код к нормальной форме: цифры, без хвостов-разделителей."""
    code = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return code


def match_rules(tnved_code: str | None) -> list[dict]:
    """Все записи справочника, чей префикс совпал; самый длинный первым.

    2-значный префикс ловит главу (61 — одежда), 4-значный — товарную
    позицию (6109 — футболки 1-го слоя): сначала точные позиции, глава —
    фолбэк. Пусто = код не покрыт снапшотом.
    """
    code = _normalize_code(tnved_code)
    if len(code) < 2:
        return []
    hits = [
        r
        for r in _load_rules_cached().get("rules_sorted", [])
        if code.startswith(str(r["tnved_prefix"]))
    ]
    if not hits:
        return []
    # Только самая длинная совпавшая группа префиксов: для 6109 берём
    # запись позиции (сертификат 1-го слоя), НЕ добавляя главу 61
    # (декларация) — иначе чеклист врал бы «нужны оба документа».
    # Несколько записей одной длины (косметика: декларация + примечание
    # о СГР) остаются все — это честные альтернативы.
    best_len = len(str(hits[0]["tnved_prefix"]))
    return [r for r in hits if len(str(r["tnved_prefix"])) == best_len]


def is_regulated_category(name: str, category: str = "") -> list[dict]:
    """Регулируемая ли категория: suggested-коды ТН ВЭД из того же движка,
    что /api/tnved/suggest, пересекаются со справочником?

    Возвращает suggested-записи, попавшие в регулируемые префиксы
    (пустой список = категория не регулируемая).
    """
    from services.tnved_mapper import suggest_tnved

    regulated_prefixes = {str(r["tnved_prefix"]) for r in _load_rules_cached().get("rules", [])}
    hits = []
    for s in suggest_tnved(name, category)[:3]:
        code = _normalize_code(s.get("code"))
        if any(code.startswith(p) for p in regulated_prefixes if len(code) >= len(p)):
            hits.append(s)
    return hits


# ---------------------------------------------------------------------------
# Блок 1: штрихкоды (GS1 mod-10 через services.barcode)
# ---------------------------------------------------------------------------


def _barcode_severity(platform: str) -> str:
    """error только для площадок из PLATFORM_BARCODE_STRICT; иначе warning."""
    return "error" if platform in settings.PLATFORM_BARCODE_STRICT else "warning"


def check_barcodes(products: list[dict], platform: str) -> dict[int, list[dict]]:
    """BARCODE_MISSING / BARCODE_CHECKSUM / BARCODE_DUPLICATE (внутри батча)."""
    severity = _barcode_severity(platform)
    issues: dict[int, list[dict]] = {}
    seen: dict[str, int] = {}

    for p in products:
        pid = p.get("id")
        barcode = str(p.get("barcode") or "").strip()
        if not barcode:
            issues.setdefault(pid, []).append(
                {
                    "field": "barcode",
                    "level": severity,
                    "code": "BARCODE_MISSING",
                    "message": "Штрихкод (EAN/GTIN) не указан — площадки сверяют его с базой GS1",
                    "fix_hint": "Добавьте штрихкод в карточку товара (EAN-13/UPC-A)",
                }
            )
            continue

        verdict = validate_barcode(barcode)
        # warn — контрольная цифра не сошлась / не-EAN длина; error — формат
        # битый (не цифры, длина вне 8–14): в общем экспорте штрихкод
        # опционален, но если он заполнен и битый — честно предупреждаем
        if verdict["level"] in ("warn", "error"):
            issues.setdefault(pid, []).append(
                {
                    "field": "barcode",
                    "level": severity,
                    "code": "BARCODE_CHECKSUM",
                    "message": verdict["hint"],
                    "fix_hint": "Проверьте контрольную цифру в генераторе GS1",
                }
            )

        if barcode in seen:
            # Дубль внутри батча: предупреждение получает ПОСЛЕДУЮЩИЙ товар
            # с этим кодом (первый остаётся «чистым» — поведение зафиксировано
            # тестом test_duplicate_barcodes_within_batch); в message —
            # ссылка на первый товар с этим штрихкодом
            issues.setdefault(pid, []).append(
                {
                    "field": "barcode",
                    "level": severity,
                    "code": "BARCODE_DUPLICATE",
                    "message": f"Штрихкод {barcode} уже использован в этой выгрузке (товар #{seen[barcode]})",
                    "fix_hint": "У каждого товара — свой уникальный штрихкод",
                }
            )
        else:
            seen[barcode] = pid
    return issues


# ---------------------------------------------------------------------------
# Блок 2+3: ТН ВЭД и сертификаты (по снапшоту cert_rules.json)
# ---------------------------------------------------------------------------


def _parse_expires(raw) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def check_tnved_and_certs(
    products: list[dict],
    cert_docs: dict[int, dict] | None = None,
) -> tuple[dict[int, list[dict]], list[dict]]:
    """Требуемые документы по ТН ВЭД + статусы сертификатов пользователя.

    Возвращает (issues_by_product, checklist). cert_docs — опционально:
    {product_id: {doc_type: {status, number, expires_at}}} из
    product_cert_docs; без статусов (анонимное превью) CERT_MISSING не
    эмитится — только чеклист «что потребуется».
    """
    issues: dict[int, list[dict]] = {}
    checklist: list[dict] = []
    # cert_docs=None — у поверхности нет БД (анонимное превью): отдаём
    # чеклист «что потребуется», но CERT_MISSING не эмитим — статусов
    # пользователь ещё не заполнял, это не «документа нет»
    emit_cert_issues = cert_docs is not None
    cert_docs = cert_docs or {}

    for p in products:
        pid = p.get("id")
        tnved = _normalize_code(p.get("okpd_code"))
        docs_by_type = cert_docs.get(pid) or {}

        # Кода нет: категория регулируемая → предупредить и предложить коды
        if not tnved:
            suggestions = is_regulated_category(p.get("name") or "", p.get("category") or "")
            if suggestions:
                codes = ", ".join(
                    f"{_normalize_code(s['code'])} ({s.get('description', '')[:40]})"
                    for s in suggestions[:3]
                )
                issues.setdefault(pid, []).append(
                    {
                        "field": "okpd_code",
                        "level": "warning",
                        "code": "TNVED_MISSING_REGULATED",
                        "message": f"Код ТН ВЭД не указан, а категория, похоже, регулируемая — потребуется документ подтверждения. Возможные коды: {codes}",
                        "fix_hint": "Подберите код ТН ВЭД (кнопка «Подобрать» в товаре) — чеклист документов подставится сам",
                    }
                )
            continue

        matched = match_rules(tnved)
        if not matched:
            # Гейт Коммита 17: непокрытый код — честное предупреждение,
            # сервис не выдумывает требования
            issues.setdefault(pid, []).append(
                {
                    "field": "okpd_code",
                    "level": "warning",
                    "code": "CERT_UNKNOWN",
                    "message": f"Код ТН ВЭД {tnved} не покрыт справочником сервиса — требования к сертификатам проверьте самостоятельно",
                    "fix_hint": "Справочник покрывает топ-категории; точный перечень — по ПП РФ 2425 и ТР ТС/ЕАЭС",
                }
            )
            checklist.append(
                {
                    "product_id": pid,
                    "tnved": tnved,
                    "covered": False,
                    "required": [],
                }
            )
            continue

        required_rows = []
        for rule in matched:
            doc_type = rule["doc_type"]
            status_row = docs_by_type.get(doc_type) or {}
            status = status_row.get("status") or "unknown"
            expires_at = _parse_expires(status_row.get("expires_at"))
            required_rows.append(
                {
                    "doc_type": doc_type,
                    "doc_label": DOC_TYPE_LABELS.get(doc_type, doc_type),
                    "regulation": rule["regulation"],
                    "note": rule.get("note", ""),
                    "status": status,
                    "number": status_row.get("number"),
                    "expires_at": status_row.get("expires_at"),
                }
            )
            if status == "not_required":
                continue
            if not emit_cert_issues:
                continue
            if status == "missing":
                issues.setdefault(pid, []).append(
                    {
                        "field": "certs",
                        "level": "warning",
                        "code": "CERT_MISSING",
                        "message": f"{DOC_TYPE_LABELS.get(doc_type, doc_type)} ({rule['regulation']}) отмечен как отсутствующий",
                        "fix_hint": "Отметьте статус в чеклисте или загрузите документ в кабинет площадки",
                    }
                )
            elif status == "unknown":
                issues.setdefault(pid, []).append(
                    {
                        "field": "certs",
                        "level": "warning",
                        "code": "CERT_MISSING",
                        "message": f"Статус «{DOC_TYPE_LABELS.get(doc_type, doc_type)}» не отмечен в чеклисте",
                        "fix_hint": "Отметьте статус документа в чеклисте перед выгрузкой",
                    }
                )
            elif status == "have" and expires_at and expires_at <= datetime.now(expires_at.tzinfo):
                issues.setdefault(pid, []).append(
                    {
                        "field": "certs",
                        "level": "warning",
                        "code": "CERT_EXPIRED",
                        "message": f"{DOC_TYPE_LABELS.get(doc_type, doc_type)} истёк {expires_at.date().isoformat()}",
                        "fix_hint": "Продлите документ и обновите срок в чеклисте",
                    }
                )

        checklist.append(
            {
                "product_id": pid,
                "tnved": tnved,
                "covered": True,
                "required": required_rows,
            }
        )

    return issues, checklist


# ---------------------------------------------------------------------------
# Единая точка входа
# ---------------------------------------------------------------------------


def run(
    products: list[dict],
    platform: str,
    cert_docs: dict[int, dict] | None = None,
) -> dict:
    """Все проверки перед выгрузкой.

    Возвращает {issues_by_product: {id: [issue]}, checklist: [...],
    barcode_strict: bool}. Формат issue совместим с export_validator
    ({field, level, message} + код и fix_hint для IssuesChips).
    """
    issues: dict[int, list[dict]] = {}

    for pid, rows in check_barcodes(products, platform).items():
        issues.setdefault(pid, []).extend(rows)
    tnved_issues, checklist = check_tnved_and_certs(products, cert_docs)
    for pid, rows in tnved_issues.items():
        issues.setdefault(pid, []).extend(rows)

    return {
        "issues_by_product": {str(k): v for k, v in issues.items()},
        "checklist": checklist,
        "barcode_strict": platform in settings.PLATFORM_BARCODE_STRICT,
    }
