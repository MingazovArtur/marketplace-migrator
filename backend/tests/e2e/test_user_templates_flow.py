"""E2E R58: личные шаблоны пользователей («самим загружать шаблоны»).

Сценарии:
  - загрузка/листинг/скачивание/удаление в собственном scope;
  - изоляция: чужие личные шаблоны не видны и не удаляемы (ownership по
    построению: каталог users/{user_id}/);
  - дедуп: тот же файл → 409 «по наполнению», то же имя с другим файлом →
    409 «по названию»;
  - резолюция выгрузки: личный шаблон приоритетнее общего эталона
    (has_official_template/template_path/fill_official_template с user_id),
    включая реальное заполнение книги товарами владельца;
  - формат ключа личного индекса синхронен с админским (дедуп и резолюция
    оперируют одними ключами).

Детерминизм: личное хранилище чистится перед/после каждого теста;
админская полоса (TEMPLATES_PATH) живёт между тестами сессии, поэтому
каждый тест генерирует СВОЙ уникальный контент шаблона (_fresh_tpl) —
дедуп по наполнению между тестами не срабатывает.
"""

import io
import os
import shutil
import uuid
from pathlib import Path

import pytest
from conftest import make_template_xlsx
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from services.template_filler import (
    fill_official_template,
    has_official_template,
    template_path,
)

USERS_DIR = Path(os.environ["USER_TEMPLATES_DIR"])


def _fresh_tpl(marker: str | None = None) -> bytes:
    """Шаблон с уникальной строкой-примером: уникален и как файл, и по
    наполнению (fingerprint) — дедуп соседних тестов не срабатывает."""
    m = marker or uuid.uuid4().hex[:8]
    return make_template_xlsx(
        ["Артикул", "Наименование товара", "Описание товара"],
        [f"EXAMPLE-{m}", f"Пример из шаблона {m}", f"Удалить {m}"],
    )


# Админские ключи, которые создаёт этот модуль. TEMPLATES_PATH живёт между
# прогонами сессии (и между invocation’ами pytest): без чистки прерванный
# прогон оставал бы записи, и дедуп по наполнению/наванию ронял бы повтор.
_ADMIN_KEYS = (
    ("yandex", "Одежда / Футболки"),
    ("yandex", "Одежда / Футболки (общий)"),
    ("yandex", "Универсальный (все категории)"),
    ("yandex", "R58 Общий (не универсальный)"),
    ("yandex", "R59 Админ вне личной квоты"),
)


def _drop_admin_leftovers() -> None:
    from services.template_filler import delete_official_template

    for pl, name in _ADMIN_KEYS:
        delete_official_template(name, platform=pl)  # отсутствующий → False, безопасно


@pytest.fixture(autouse=True)
def _clean_stores():
    """Детерминизм: личное хранилище и админские записи модуля чисты."""
    shutil.rmtree(USERS_DIR, ignore_errors=True)
    _drop_admin_leftovers()
    yield
    shutil.rmtree(USERS_DIR, ignore_errors=True)
    _drop_admin_leftovers()


def _uid(headers: dict) -> int:
    from jose import jwt

    from core.config import settings

    token = headers["Authorization"].removeprefix("Bearer ")
    return int(jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])["sub"])


def _register_second_user(client: TestClient) -> dict:
    """Второй пользователь через хелперы conftest (register + login)."""
    username = f"e2e-seller2-{uuid.uuid4().hex[:8]}"
    from conftest import login_headers, register_user

    r = register_user(client, username)
    assert r.status_code == 201, r.text
    return login_headers(client, username)


def _upload_personal(client, headers, *, name, platform="yandex", content=None):
    return client.post(
        "/api/export/my-templates/upload",
        data={"category_name": name, "platform": platform},
        files={"file": ("tpl.xlsx", content or _fresh_tpl(), "application/vnd.ms-excel")},
        headers=headers,
    )


def _upload_admin(client, headers, *, name, platform="yandex", content=None):
    return client.post(
        "/api/export/ozon-template/upload",
        data={"category_name": name, "platform": platform},
        files={"file": ("tpl.xlsx", content or _fresh_tpl(), "application/vnd.ms-excel")},
        headers=headers,
    )


# ---------------------------------------------------------------------------
# Scope и жизненный цикл
# ---------------------------------------------------------------------------


def test_personal_upload_list_download_delete(client: TestClient, user_headers: dict):
    tpl = _fresh_tpl("LIFE")
    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["platform"] == "yandex"
    assert body["category"] == "Одежда / Футболки"
    assert body["columns"] == 3

    # Листинг: только мои
    r = client.get("/api/export/my-templates/list", headers=user_headers)
    assert r.status_code == 200
    names = [t["category_name"] for t in r.json()["templates"]]
    assert "Одежда / Футболки" in names

    # Скачивание отдаёт байты оригинала
    r = client.get(
        "/api/export/my-templates/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.status_code == 200
    assert r.content == tpl

    # Удаление — только своё
    r = client.delete(
        "/api/export/my-templates",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.status_code == 200
    r = client.get("/api/export/my-templates/list", headers=user_headers)
    assert r.json()["templates"] == []


def test_personal_scope_isolation(client: TestClient, user_headers: dict):
    """Второй пользователь не видит, не качает и не удаляет чужие личные шаблоны."""
    r = _upload_personal(client, user_headers, name="Одежда / Футболки")
    assert r.status_code == 200, r.text

    other = _register_second_user(client)

    r = client.get("/api/export/my-templates/list", headers=other)
    assert r.json()["templates"] == []

    r = client.get(
        "/api/export/my-templates/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=other,
    )
    assert r.status_code == 404

    r = client.delete(
        "/api/export/my-templates",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=other,
    )
    assert r.status_code == 404

    # У владельца файл жив
    r = client.get(
        "/api/export/my-templates/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Дедупликация (по наполнению и по названию)
# ---------------------------------------------------------------------------


def test_personal_dedup_same_content_409(client: TestClient, user_headers: dict):
    """Тот же файл под любым названием — 409 «по наполнению»."""
    tpl = _fresh_tpl("DUP")
    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl)
    assert r.status_code == 200, r.text

    r = _upload_personal(client, user_headers, name="Совсем другая категория", content=tpl)
    assert r.status_code == 409
    # конверт ошибок приложения: текст в envelope (r.text), не в detail
    assert "совпадает" in r.text
    assert "Одежда / Футболки" in r.text


def test_personal_dedup_same_name_other_content_409(client: TestClient, user_headers: dict):
    """Другой файл под тем же названием — 409 «по названию»."""
    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=_fresh_tpl("A"))
    assert r.status_code == 200, r.text

    r = _upload_personal(
        client, user_headers, name="одежда  /  ФУТБОЛКИ", content=_fresh_tpl("B")
    )
    assert r.status_code == 409
    assert "другим наполнением" in r.text


def test_admin_lane_dedup_does_not_see_personal(client: TestClient, user_headers: dict,
                                                admin_headers: dict):
    """Дедуп админской полосы не пересекается с личной: пользователь грузит
    файл, админ грузит тот же файл как эталон — не дубликат (разные scope)."""
    tpl = _fresh_tpl("CROSS")
    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl)
    assert r.status_code == 200, r.text

    r = _upload_admin(client, admin_headers, name="Одежда / Футболки (общий)", content=tpl)
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# Резолюция выгрузки: личный приоритетнее общего эталона
# ---------------------------------------------------------------------------


def test_status_shows_personal_over_global(client: TestClient, user_headers: dict,
                                            admin_headers: dict):
    # Общий эталон Яндекса от админа (uuid-наполнение — уникально между прогонами)
    r = _upload_admin(client, admin_headers, name="Универсальный (все категории)")
    assert r.status_code == 200, r.text

    # Личный шаблон пользователя
    r = _upload_personal(client, user_headers, name="Одежда / Футболки")
    assert r.status_code == 200, r.text

    r = client.get(
        "/api/export/my-templates/status",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "personal"
    assert body["personal"]["category_name"] == "Одежда / Футболки"
    assert body["global"]["category_name"] == "Универсальный (все категории)"

    # Удалили личный — источник сменился на общий эталон
    r = client.delete(
        "/api/export/my-templates",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.status_code == 200
    r = client.get(
        "/api/export/my-templates/status",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.json()["source"] == "global"


def test_resolution_personal_template_wins_and_fills(
    client: TestClient, user_headers: dict, admin_headers: dict
):
    uid = _uid(user_headers)
    # Общий эталон: маркер генерируется заранее, чтобы assertions знали текст
    admin_marker = uuid.uuid4().hex[:8]
    r = _upload_admin(
        client, admin_headers, name="R58 Общий (не универсальный)", content=_fresh_tpl(admin_marker)
    )
    assert r.status_code == 200, r.text

    # Личный универсальный (другое наполнение)
    r = _upload_personal(client, user_headers, name="Универсальный (все категории)")
    assert r.status_code == 200, r.text

    # Резолюция: с user_id — личный; без — общий
    p_mine = template_path("Одежда / Футболки", platform="yandex", user_id=uid)
    p_global = template_path("Одежда / Футболки", platform="yandex")
    assert p_mine is not None and p_global is not None
    assert USERS_DIR in p_mine.parents
    assert USERS_DIR not in p_global.parents
    assert has_official_template("Одежда / Футболки", platform="yandex", user_id=uid)

    # Реальное заполнение: товар владельца уходит в ЛИЧНЫЙ каркас,
    # демо-строка общего эталона в выгрузку не попадает
    products = [
        {
            "sku": "PM-1",
            "name": "Персональный маркер владельца",
            "category": "Одежда / Футболки",
            "photos": [],
        }
    ]
    data = fill_official_template(
        "Одежда / Футболки", products, spec=None, platform="yandex", user_id=uid
    )
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active  # имя листа наследуется от шаблона
    texts = [c.value for row in ws.iter_rows() for c in row if c.value]
    assert "Персональный маркер владельца" in texts
    assert f"Пример из шаблона {admin_marker}" not in texts  # каркас — личный, не общий


def test_key_format_synced_with_admin_store():
    """Формат ключа индексов одинаков: дедуп/резолюция оперируют одними ключами."""
    from services.template_filler import _storage, _user_store

    for cat in ("Одежда / Футболки", "Универсальный (все категории)", ""):
        assert _user_store._key("yandex", cat) == _storage._make_key("yandex", cat)
        assert _user_store._key("Ozon", cat) == _storage._make_key("ozon", cat)


def test_uzum_and_unknown_platform_rejected(client: TestClient, user_headers: dict):
    """Uzum — встроенный .xlsm, своя загрузка не нужна; неизвестная площадка — 400."""
    r = _upload_personal(client, user_headers, name="Что-то", platform="uzum")
    assert r.status_code == 400
    assert "Uzum" in r.text

    r = _upload_personal(client, user_headers, name="Что-то", platform="not-a-platform")
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# R59 (M1): квота личных шаблонов
# ---------------------------------------------------------------------------


def test_personal_quota_count_cap_and_freeing(client: TestClient, user_headers: dict,
                                               monkeypatch):
    """Кап по количеству: 400 TEMPLATE_QUOTA_EXCEEDED с деталями; удаление
    освобождает квоту."""
    from core.config import settings

    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES", 1)
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES_BYTES", 100 * 1024 * 1024)

    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=_fresh_tpl("Q1"))
    assert r.status_code == 200, r.text

    r = _upload_personal(client, user_headers, name="Обувь / Кроссовки", content=_fresh_tpl("Q2"))
    assert r.status_code == 400, r.text
    body = r.json()
    assert body["error"]["code"] == "TEMPLATE_QUOTA_EXCEEDED"
    assert body["error"]["details"]["count"] == 1
    assert body["error"]["details"]["limit"]["count"] == 1
    assert "Удалите старый шаблон" in body["error"]["message"]

    # Удаление освобождает квоту — та же загрузка проходит
    r = client.delete(
        "/api/export/my-templates",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.status_code == 200
    r = _upload_personal(client, user_headers, name="Обувь / Кроссовки", content=_fresh_tpl("Q2"))
    assert r.status_code == 200, r.text


def test_personal_quota_bytes_cap(client: TestClient, user_headers: dict, monkeypatch):
    """Кап по суммарному объёму: второй файл сверх лимита — 400 с деталями."""
    from core.config import settings

    tpl = _fresh_tpl("BYTES")
    # Лимит: первый файл проходит, второй — нет
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES", 50)
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES_BYTES", len(tpl) + 1024)

    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl)
    assert r.status_code == 200, r.text

    r = _upload_personal(client, user_headers, name="Обувь / Кроссовки", content=_fresh_tpl("B2"))
    assert r.status_code == 400, r.text
    details = r.json()["error"]["details"]
    assert details["bytes"] > 0
    assert details["limit"]["bytes"] == len(tpl) + 1024


def test_admin_lane_not_limited_by_personal_quota(client: TestClient, user_headers: dict,
                                                  admin_headers: dict, monkeypatch):
    """Админская полоса общих эталонов личным капом не ограничена."""
    from core.config import settings

    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES", 0)

    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=_fresh_tpl("AQ"))
    assert r.status_code == 400, r.text

    r = _upload_admin(
        client, admin_headers, name="R59 Админ вне личной квоты", content=_fresh_tpl("ADMQ")
    )
    assert r.status_code == 200, r.text
