"""Тесты services/email_service.py — жизненный цикл токенов и письма.

Ранее сервис покрывался только косвенно (постмортем-тест на историю токенов,
уведомления миграций). Здесь закрываются: verify-JWT (тип/срок), хэш-хранение
reset-токенов, одноразовость и истечение, отзыв предыдущих, рендер шаблонов,
честный False при ненастроенном SMTP.

БД — реальный sqlite из conftest (DATABASE_URL → /tmp/mm-unit-tests.db):
таблицы создаются main.ensure_data_dirs… нет, их создаёт alembic-совместимый
Base.metadata.create_all ниже (юнит-контур без миграций).
"""

from datetime import UTC, datetime, timedelta

import pytest

import services.email_service as email_service
from core.config import settings
from database.models import Base, PasswordResetToken, User
from database.session import SessionLocal, engine


@pytest.fixture(scope="module", autouse=True)
def _tables():
    """Схема для PasswordResetToken/User в юнит-sqlite (миграции — вне юнит-контура)."""
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def user_row() -> User:
    db = SessionLocal()
    try:
        u = User(
            username="email-test-user",
            email="email-test@unit.io",
            hashed_password="x",
            is_active=True,
        )
        db.add(u)
        db.commit()
        db.refresh(u)
        return u
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _cleanup_tokens(user_row):
    yield
    db = SessionLocal()
    try:
        db.query(PasswordResetToken).filter(
            PasswordResetToken.user_id == user_row.id
        ).delete()
        db.query(User).filter(User.id == user_row.id).delete()
        db.commit()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Verify-JWT
# ---------------------------------------------------------------------------


def test_generate_verify_token_payload(user_row):
    from core.auth import decode_token

    token = email_service.generate_verify_token(user_row)
    payload = decode_token(token)
    assert payload["type"] == "verify"  # нельзя использовать как access
    assert payload["sub"] == str(user_row.id)
    assert payload["email"] == user_row.email


def test_verify_token_lives_24h(user_row):
    from core.auth import decode_token

    payload = decode_token(email_service.generate_verify_token(user_row))
    exp = datetime.fromtimestamp(payload["exp"], tz=UTC)
    delta = exp - datetime.now(UTC)
    assert timedelta(hours=23) < delta <= timedelta(hours=25)


# ---------------------------------------------------------------------------
# Reset-токены: хэш в БД, одноразовость, отзыв предыдущих
# ---------------------------------------------------------------------------


def test_reset_token_stored_as_hash_not_raw(user_row):
    raw, token_hash = email_service.generate_reset_token(user_row)
    assert raw != token_hash
    assert len(token_hash) == 64  # sha256 hex

    db = SessionLocal()
    try:
        row = (
            db.query(PasswordResetToken)
            .filter(PasswordResetToken.token_hash == token_hash)
            .one()
        )
        assert row.user_id == user_row.id
        assert row.used_at is None
        # sqlite возвращает naive-datetime — сравниваем в том же представлении
        assert row.expires_at > datetime.now(UTC).replace(tzinfo=None)
    finally:
        db.close()


def test_validate_reset_token_single_use(user_row):
    raw, _ = email_service.generate_reset_token(user_row)

    found = email_service.validate_reset_token(raw)
    assert found is not None and found.id == user_row.id

    # второй раз тот же токен — отклонён (одноразовость)
    assert email_service.validate_reset_token(raw) is None


def test_validate_reset_token_wrong_value(user_row):
    email_service.generate_reset_token(user_row)
    assert email_service.validate_reset_token("not-a-real-token") is None


def test_generate_reset_token_revokes_previous(user_row):
    raw1, _ = email_service.generate_reset_token(user_row)
    raw2, _ = email_service.generate_reset_token(user_row)

    # первый токен отозван вторым запросом
    assert email_service.validate_reset_token(raw1) is None
    # второй — жив
    assert email_service.validate_reset_token(raw2) is not None


def test_expired_reset_token_rejected(user_row):
    raw, token_hash = email_service.generate_reset_token(user_row)

    db = SessionLocal()
    try:
        db.query(PasswordResetToken).filter(
            PasswordResetToken.token_hash == token_hash
        ).update({PasswordResetToken.expires_at: datetime.now(UTC) - timedelta(minutes=1)})
        db.commit()
    finally:
        db.close()

    assert email_service.validate_reset_token(raw) is None


# ---------------------------------------------------------------------------
# Рендер шаблонов и отправка
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_password_reset_email_without_smtp_returns_false(user_row, monkeypatch):
    """SMTP не настроен (юнит-окружение) — письмо не «отправлено», но и не упало."""
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    ok = await email_service.send_password_reset_email(user_row)
    assert ok is False


@pytest.mark.asyncio
async def test_send_verification_email_renders_link(user_row, monkeypatch):
    """Письмо подтверждения: рендер шаблона с токеном (отправка выключена)."""
    rendered = {}

    async def fake_send(to_email, subject, html_body):
        rendered.update(to=to_email, subject=subject, html=html_body)
        return True

    monkeypatch.setattr(email_service, "_send_email", fake_send)
    monkeypatch.setattr(
        email_service, "generate_verify_token", lambda u: "verify-token-123"
    )

    ok = await email_service.send_verification_email(user_row)
    assert ok is True
    assert rendered["to"] == user_row.email
    assert "verify-token-123" in rendered["html"]  # токен попал в ссылку
    assert "подтверд" in rendered["subject"].lower()


def test_render_all_templates_with_minimal_context():
    """Все четыре шаблона рендерятся без ошибок с минимальным контекстом."""
    cases = {
        "verify_email.html": {"username": "u", "verify_url": "https://x/v?token=1"},
        "reset_password.html": {"username": "u", "reset_url": "https://x/r?token=1"},
        "welcome.html": {"username": "u"},
        "batch_done.html": {
            "username": "u",
            "total": 3,
            "success": 2,
            "errors": 1,
            "duration_min": 5,
            "app_url": "https://x",
        },
    }
    for name, ctx in cases.items():
        html = email_service._render(name, ctx)
        assert html.strip(), f"{name}: пустой рендер"
        assert "u" in html  # контекст применился
