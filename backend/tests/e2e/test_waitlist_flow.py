"""E2E листа ожидания паков (Дельта 11.3, находка M2 ревью 08.12).

Проверяются контракты ТЗ 11.3: consent-подписка через выделенный
POST /api/public/waitlist (валидация email, обязательный consent,
дубль → 200 идемпотентно), rate-limit 5/сутки/IP (считает КАЖДУЮ попытку),
funnel-props без PII (только {utm_campaign, email_hash}), легаси-скраб
beacon /api/public/event для pack_waitlist, fail-closed 503 при
недоступном Redis, purge по запросу и по retention.

Redis подменяется фейком с TTL-семантикой из test_public_preview_flow
(счётчик pubprev:rl:waitlist:day:*). БД — общий SQLite-файл e2e-conftest.
"""

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from core.time import utcnow
from database.models import ProductEvent, WaitlistSignup
from database.session import SessionLocal
from services import funnel
from services import waitlist as waitlist_service
from tests.e2e.test_public_preview_flow import DeadRedis, FakeRedis


def _err_code(r) -> str:
    return (r.json().get("error") or {}).get("code", "")


def _email() -> str:
    """Уникальный адрес на тест (общий SQLite-файл между модулями)."""
    return f"wl-{uuid.uuid4().hex[:10]}@e2e.io"


def _signup(client: TestClient, email: str, *, consent: bool | None = True, campaign=None):
    body = {"email": email}
    if consent is not None:
        body["consent"] = consent
    if campaign is not None:
        body["utm_campaign"] = campaign
    return client.post("/api/public/waitlist", json=body)


@pytest.fixture(autouse=True)
def waitlist_redis(monkeypatch):
    """Свой фейк на каждый тест: суточный счётчик 5/IP не течёт между тестами.

    Ручной лимит waitlist живёт в services/waitlist.py и ходит в его
    redis_client — патчим именно его (slowapi-лимитер в e2e и так выключен).
    """
    fake = FakeRedis()
    monkeypatch.setattr(waitlist_service, "redis_client", fake)
    return fake


# ---------------------------------------------------------------------------
# Happy path и идемпотентность
# ---------------------------------------------------------------------------


def test_signup_creates_row_and_returns_201(client):
    email = _email()
    r = _signup(client, email, campaign="pricing")
    assert r.status_code == 201
    assert r.json() == {"success": True}

    with SessionLocal() as db:
        row = db.query(WaitlistSignup).filter(WaitlistSignup.email == email).one()
        assert row.consent_at is not None  # момент согласия зафиксирован
        assert row.utm == {"utm_campaign": "pricing"}


def test_duplicate_email_is_200_idempotent_row_untouched(client):
    email = _email()
    assert _signup(client, email).status_code == 201
    # дубль: другой регистр и пробелы — тот же нормализованный адрес
    r = _signup(client, f"  {email.upper()}  ", campaign="other-campaign")
    assert r.status_code == 200
    assert r.json() == {"success": True}

    with SessionLocal() as db:
        rows = db.query(WaitlistSignup).filter(WaitlistSignup.email == email).all()
        assert len(rows) == 1
        # строка НЕ перезаписана: utm от дубля не затёрл исходную метку
        assert rows[0].utm == {}


# ---------------------------------------------------------------------------
# Валидация и согласие
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["not-an-email", "a@b", "user@@example.com", "user@example.", ""])
def test_invalid_email_is_400_invalid_email(client, bad):
    r = _signup(client, bad)
    assert r.status_code == 400
    assert _err_code(r) == "INVALID_EMAIL"


def test_no_consent_is_400_consent_required(client):
    # отсутствие ключа = нет согласия (consent: bool = False), не 422
    r = _signup(client, _email(), consent=None)
    assert r.status_code == 400
    assert _err_code(r) == "CONSENT_REQUIRED"

    r = _signup(client, _email(), consent=False)
    assert r.status_code == 400
    assert _err_code(r) == "CONSENT_REQUIRED"


# ---------------------------------------------------------------------------
# Rate limit: 5/сутки/IP, считается каждая попытка
# ---------------------------------------------------------------------------


def test_sixth_attempt_per_ip_is_429_rate_limited(client):
    for _ in range(5):
        assert _signup(client, _email()).status_code == 201
    r = _signup(client, _email())
    assert r.status_code == 429
    assert _err_code(r) == "RATE_LIMITED"
    assert int(r.headers["retry-after"]) > 0


def test_rate_limit_counts_invalid_attempts_too(client):
    # 5 невалидных попыток (мусорные адреса) сжигают суточную квоту IP —
    # аноним не должен бесплатно перебирать/вписывать чужие адреса
    for _ in range(5):
        r = _signup(client, "garbage")
        assert r.status_code == 400
    r = _signup(client, _email())
    assert r.status_code == 429
    assert _err_code(r) == "RATE_LIMITED"


# ---------------------------------------------------------------------------
# Funnel: props без PII
# ---------------------------------------------------------------------------


def test_funnel_props_contain_hash_but_no_email(client):
    email = _email()
    with SessionLocal() as db:
        before = db.query(ProductEvent).filter(ProductEvent.event == "pack_waitlist").count()

    assert _signup(client, email, campaign="pricing").status_code == 201

    with SessionLocal() as db:
        events = (
            db.query(ProductEvent)
            .filter(ProductEvent.event == "pack_waitlist")
            .order_by(ProductEvent.id.desc())
            .all()
        )
        assert events, "событие pack_waitlist не записано"
        props = events[0].props or {}
        # только псевдонимы: utm_campaign + email_hash (без кампании — только hash)
        assert set(props.keys()) == {"utm_campaign", "email_hash"}
        assert props["email_hash"] == funnel.hash_email(email)
        assert props["email_hash"] != email
        assert len(props["email_hash"]) == 16
        # сырой адрес не встречается нигде в сериализованных props
        assert email not in str(props)

    # дубль НЕ эмитит повторно: метрика = уникальные консент-подписки
    assert _signup(client, email).status_code == 200
    with SessionLocal() as db:
        after = db.query(ProductEvent).filter(ProductEvent.event == "pack_waitlist").count()
    assert after == before + 1


def test_legacy_beacon_scrubs_email_from_props(client):
    """Легаси-полоса: старый артефакт (immutable-кэш ≤ 30 дней) ещё шлёт
    email в /api/public/event — роутер выбрасывает всё, кроме utm_campaign."""
    r = client.post(
        "/api/public/event",
        json={
            "event": "pack_waitlist",
            "props": {"email": "victim@example.com", "utm_campaign": "pricing", "junk": "x"},
        },
    )
    assert r.status_code == 200

    with SessionLocal() as db:
        events = (
            db.query(ProductEvent)
            .filter(ProductEvent.event == "pack_waitlist")
            .order_by(ProductEvent.id.desc())
            .all()
        )
        assert events
        assert events[0].props == {"utm_campaign": "pricing"}
        assert "victim@example.com" not in str(events[0].props)


# ---------------------------------------------------------------------------
# Инфраструктура: Redis down → fail-closed 503
# ---------------------------------------------------------------------------


def test_redis_down_is_503_store_unavailable(client, monkeypatch):
    monkeypatch.setattr(waitlist_service, "redis_client", DeadRedis())
    r = _signup(client, _email())
    assert r.status_code == 503
    assert _err_code(r) == "PUBLIC_STORE_UNAVAILABLE"


# ---------------------------------------------------------------------------
# Retention / purge (152-ФЗ)
# ---------------------------------------------------------------------------


def test_purge_by_email_and_retention(client):
    email = _email()
    assert _signup(client, email).status_code == 201

    # по запросу пользователя: удаляет ровно его строку
    assert waitlist_service.purge_by_email(email.upper()) == 1
    with SessionLocal() as db:
        assert db.query(WaitlistSignup).filter(WaitlistSignup.email == email).count() == 0
    assert waitlist_service.purge_by_email(email) == 0  # повтор — уже пусто

    # retention: подписка старше 12 месяцев снимается плановой чисткой
    with SessionLocal() as db:
        db.add(
            WaitlistSignup(
                email=f"old-{uuid.uuid4().hex[:8]}@e2e.io",
                consent_at=utcnow() - timedelta(days=400),
                created_at=utcnow() - timedelta(days=400),
            )
        )
        db.commit()
    deleted = waitlist_service.purge_stale(12)
    assert deleted >= 1
    with SessionLocal() as db:
        assert (
            db.query(WaitlistSignup)
            .filter(WaitlistSignup.created_at < utcnow() - timedelta(days=360))
            .count()
            == 0
        )
