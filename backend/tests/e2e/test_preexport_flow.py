"""E2E проверки перед выгрузкой (Коммит 17).

Сценарий приёмки из ТЗ: товар с битым EAN и регулируемой категорией без
сертификата → /api/preexport/checks показывает warning-и и чеклист →
проставил «have» + срок → warning ушёл → выгрузка проходит. Плюс:
ownership PATCH, справочник cert-rules, события воронки, публичное
превью показывает warning-и (строитель доверия до регистрации).
"""

import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from database.models import Product
from database.session import SessionLocal
from services.barcode import ean13_checksum_digit

VALID_EAN13 = "400638133393" + ean13_checksum_digit("400638133393")


def _uid(headers: dict) -> int:
    from jose import jwt

    from core.config import settings

    token = headers["Authorization"].removeprefix("Bearer ")
    return int(jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])["sub"])


def _mk_product(
    uid: int, *, name="Кукла мягконабивная", barcode="1234567890123", tnved=None
) -> int:
    """Товар пользователя; битый EAN по умолчанию (12 знаков — не-EAN длина)."""
    with SessionLocal() as db:
        p = Product(
            user_id=uid,
            name=name,
            source="ozon",
            price=Decimal("1500"),
            status="success",
            sku=f"E2E-{uuid.uuid4().hex[:8]}",
            brand="B",
            stock=1,
            photos=[],
            barcode=barcode,
            okpd_code=tnved,
            category="Игрушки",
            description="Описание",
        )
        db.add(p)
        db.commit()
        return p.id


def _checks(client: TestClient, headers: dict, ids: list[int], platform="ozon"):
    return client.get(
        "/api/preexport/checks",
        params={"platform": platform, "ids": ",".join(str(i) for i in ids)},
        headers=headers,
    )


# ---------------------------------------------------------------------------
# Приёмка: битый EAN + детская категория без сертификата → чеклист → починил
# ---------------------------------------------------------------------------


def test_acceptance_broken_ean_and_cert_checklist(client: TestClient, user_headers: dict):
    uid = _uid(user_headers)
    # Кукла: не-EAN длина штрихкода (12 знаков) + регулируемый ТН ВЭД 9503
    pid = _mk_product(uid, barcode="1234567890123", tnved="9503002100")

    r = _checks(client, user_headers, [pid])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert body["disclaimer"], "дисклеймер обязателен (справочность)"

    codes = [i["code"] for i in body["issues"][0]["issues"]]
    assert "BARCODE_CHECKSUM" in codes

    entry = body["checklist"][0]
    assert entry["tnved"] == "9503002100"
    assert entry["covered"] is True
    assert entry["required"][0]["doc_type"] == "certificate"
    assert entry["required"][0]["regulation"] == "ТР ТС 008/2011"
    assert entry["required"][0]["status"] == "unknown"  # ещё не заполняли

    # Шаг 2: проставил «have» + будущий срок → warning сертификата ушёл
    r = client.patch(
        f"/api/products/{pid}/certs",
        json={
            "docs": [
                {
                    "doc_type": "certificate",
                    "status": "have",
                    "number": "ЕАЭС RU С-RU.АЯ12.В.00001/25",
                    "expires_at": "2099-01-01",
                }
            ]
        },
        headers=user_headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["docs"][0]["status"] == "have"

    # Штрихкод починили тоже
    with SessionLocal() as db:
        db.query(Product).filter(Product.id == pid).update({"barcode": VALID_EAN13})
        db.commit()

    r = _checks(client, user_headers, [pid])
    body = r.json()
    assert body["issues"] == [], f"после фиксов warning-ов быть не должно: {body['issues']}"
    assert body["checklist"][0]["required"][0]["status"] == "have"
    assert body["checklist"][0]["required"][0]["number"] == "ЕАЭС RU С-RU.АЯ12.В.00001/25"

    # Выгрузка проходит: preview отдаёт товар готовым (валидационных ошибок нет)
    r = client.get("/api/export/preview/ozon", params={"product_ids": pid}, headers=user_headers)
    assert r.status_code == 200, r.text
    assert r.json()["validation"]["with_errors"] == 0


def test_cert_expired_after_patch(client: TestClient, user_headers: dict):
    uid = _uid(user_headers)
    pid = _mk_product(uid, barcode=VALID_EAN13, tnved="9503002100")

    r = client.patch(
        f"/api/products/{pid}/certs",
        json={"docs": [{"doc_type": "certificate", "status": "have", "expires_at": "2020-01-01"}]},
        headers=user_headers,
    )
    assert r.status_code == 200, r.text

    r = _checks(client, user_headers, [pid])
    codes = [i["code"] for i in r.json()["issues"][0]["issues"]]
    assert codes == ["CERT_EXPIRED"]


# ---------------------------------------------------------------------------
# Ownership и валидация
# ---------------------------------------------------------------------------


def test_checks_and_patch_require_ownership(client: TestClient, user_headers: dict):
    from conftest import login_headers, register_user

    uid = _uid(user_headers)
    pid = _mk_product(uid, barcode=VALID_EAN13, tnved="9503002100")

    stranger_name = f"str-{uuid.uuid4().hex[:8]}"
    register_user(client, stranger_name)
    stranger_headers = login_headers(client, stranger_name)

    # Чужие ID в checks молча исключаются: 404, существование не раскрываем
    r = _checks(client, stranger_headers, [pid])
    assert r.status_code == 404

    # PATCH чужого товара — 404
    r = client.patch(
        f"/api/products/{pid}/certs",
        json={"docs": [{"doc_type": "certificate", "status": "have"}]},
        headers=stranger_headers,
    )
    assert r.status_code == 404


def test_patch_validates_enum_and_date(client: TestClient, user_headers: dict):
    uid = _uid(user_headers)
    pid = _mk_product(uid, barcode=VALID_EAN13)

    r = client.patch(
        f"/api/products/{pid}/certs",
        json={"docs": [{"doc_type": "passport", "status": "have"}]},
        headers=user_headers,
    )
    assert r.status_code == 400

    r = client.patch(
        f"/api/products/{pid}/certs",
        json={"docs": [{"doc_type": "certificate", "status": "have", "expires_at": "не-дата"}]},
        headers=user_headers,
    )
    assert r.status_code == 400


def test_checks_validates_batch_and_ids(client: TestClient, user_headers: dict):
    r = client.get(
        "/api/preexport/checks",
        params={"platform": "ozon", "ids": "abc"},
        headers=user_headers,
    )
    assert r.status_code == 400

    r = client.get(
        "/api/preexport/checks",
        params={"platform": "ozon", "ids": ",".join(str(i) for i in range(501))},
        headers=user_headers,
    )
    assert r.status_code == 400

    # Пустая выборка своих ID (несуществующие) → 404
    r = _checks(client, user_headers, [999999999])
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Справочник cert-rules (кэш 24 ч внутри сервиса)
# ---------------------------------------------------------------------------


def test_cert_rules_endpoint(client: TestClient, user_headers: dict):
    r = client.get(
        "/api/preexport/cert-rules", params={"tnved": "9503002100"}, headers=user_headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["covered"] is True
    assert body["matched"][0]["doc_type"] == "certificate"
    assert body["snapshot_date"], "дата снапшота обязательна"
    assert body["sources"], "источники обязательны"

    # Непокрытый код — честный covered=false
    r = client.get(
        "/api/preexport/cert-rules", params={"tnved": "0101210000"}, headers=user_headers
    )
    assert r.status_code == 200
    assert r.json()["covered"] is False
    assert r.json()["matched"] == []


# ---------------------------------------------------------------------------
# События воронки
# ---------------------------------------------------------------------------


def test_funnel_events_emitted(client: TestClient, user_headers: dict):
    from database.models import ProductEvent

    uid = _uid(user_headers)
    pid = _mk_product(uid, barcode=VALID_EAN13, tnved="9503002100")

    _checks(client, user_headers, [pid])
    client.patch(
        f"/api/products/{pid}/certs",
        json={"docs": [{"doc_type": "certificate", "status": "have"}]},
        headers=user_headers,
    )

    with SessionLocal() as db:
        names = [
            e.event
            for e in db.query(ProductEvent)
            .filter(ProductEvent.user_id == uid)
            .order_by(ProductEvent.id.desc())
            .limit(20)
        ]
    assert "preexport_check_run" in names
    assert "cert_status_set" in names


# ---------------------------------------------------------------------------
# Публичное превью: warning-и preexport видны анониму (строитель доверия)
# ---------------------------------------------------------------------------


def test_public_preview_shows_preexport_warnings(client: TestClient, monkeypatch):
    """Анонимное превью: barcode-warning всплывает в issues-чипах
    (без cert_docs — статусов нет, чеклист без CERT_MISSING)."""
    from services import public_preview

    fake_store = {}

    class _FakeRedis:
        def set(self, key, value, ex=None, keepttl=False):
            fake_store[key] = value

        def get(self, key):
            return fake_store.get(key)

        def register_script(self, script):
            def _run(keys, args):
                return 1

            return _run

    monkeypatch.setattr(public_preview, "redis_client", _FakeRedis())

    bad_ean = "400638133393" + str((int(VALID_EAN13[-1]) + 1) % 10)
    issues = public_preview.aggregate_issues(
        [
            {
                "id": None,
                "name": "Кукла",
                "barcode": bad_ean,
                "okpd_code": "9503002100",
                "photos": ["https://x.io/1.jpg"],
                "price": 100,
                "description": "Описание",
                "category": "Игрушки",
                "mapped_category": "Игрушки",
            }
        ],
        "ozon",
    )
    codes = [i["code"] for i in issues]
    assert "BARCODE_CHECKSUM" in codes
    # Сертификатные статусы анониму не известны — CERT_MISSING быть не должно
    assert "CERT_MISSING" not in codes
