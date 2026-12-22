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
    # R60/N2: канонические пути /api/templates/*; алиасы проверяет
    # отдельный тест ниже
    return client.post(
        "/api/templates/personal/upload",
        data={"category_name": name, "platform": platform},
        files={"file": ("tpl.xlsx", content or _fresh_tpl(), "application/vnd.ms-excel")},
        headers=headers,
    )


def _upload_admin(client, headers, *, name, platform="yandex", content=None):
    return client.post(
        "/api/templates/official/upload",
        data={"category_name": name, "platform": platform},
        files={"file": ("tpl.xlsx", content or _fresh_tpl(), "application/vnd.ms-excel")},
        headers=headers,
    )


def _replace_personal(client, headers, platform, category, content, *, confirm=True):
    """PUT /api/templates/personal/{platform}/{category} (R60/N3)."""
    return client.put(
        f"/api/templates/personal/{platform}/{category}",
        data={"confirm_replace": "true" if confirm else "false"},
        files={"file": ("tpl.xlsx", content, "application/vnd.ms-excel")},
        headers=headers,
    )


def _replace_admin(client, headers, platform, category, content, *, confirm=True):
    """PUT /api/templates/official/{platform}/{category} (R60/N3)."""
    return client.put(
        f"/api/templates/official/{platform}/{category}",
        data={"confirm_replace": "true" if confirm else "false"},
        files={"file": ("tpl.xlsx", content, "application/vnd.ms-excel")},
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

    r = _upload_personal(client, user_headers, name="одежда  /  ФУТБОЛКИ", content=_fresh_tpl("B"))
    assert r.status_code == 409
    assert "другим наполнением" in r.text


def test_admin_lane_dedup_does_not_see_personal(
    client: TestClient, user_headers: dict, admin_headers: dict
):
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


def test_status_shows_personal_over_global(
    client: TestClient, user_headers: dict, admin_headers: dict
):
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


def test_personal_quota_count_cap_and_freeing(client: TestClient, user_headers: dict, monkeypatch):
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


def test_admin_lane_not_limited_by_personal_quota(
    client: TestClient, user_headers: dict, admin_headers: dict, monkeypatch
):
    """Админская полоса общих эталонов личным капом не ограничена."""
    from core.config import settings

    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES", 0)

    r = _upload_personal(client, user_headers, name="Одежда / Футболки", content=_fresh_tpl("AQ"))
    assert r.status_code == 400, r.text

    r = _upload_admin(
        client, admin_headers, name="R59 Админ вне личной квоты", content=_fresh_tpl("ADMQ")
    )
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# R60 (N2): канонические пути + legacy-алиасы с Deprecation/Sunset
# ---------------------------------------------------------------------------


def test_legacy_aliases_serve_with_sunset_headers(client: TestClient, user_headers: dict):
    """Старые пути /api/export/{ozon-template,my-templates}/* работают
    (те же хендлеры) и отвечают заголовками Deprecation/Sunset; канон
    /api/templates/* — без них. Заголовки стоят и на прямых Response
    (download), и на ошибках — это middleware, не per-route dependency."""
    from routers.export.templates import ALIAS_SUNSET_HTTP_DATE

    tpl = _fresh_tpl("ALIAS")
    assert (
        _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl).status_code
        == 200
    )

    # алиас: листинг
    r = client.get("/api/export/my-templates/list", headers=user_headers)
    assert r.status_code == 200
    assert r.headers.get("Deprecation") == "true"
    assert r.headers.get("Sunset") == ALIAS_SUNSET_HTTP_DATE
    assert "Одежда / Футболки" in [t["category_name"] for t in r.json()["templates"]]

    # алиас: скачивание (прямой Response) — заголовки всё равно есть
    r = client.get(
        "/api/export/my-templates/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.status_code == 200
    assert r.content == tpl
    assert r.headers.get("Deprecation") == "true"
    assert r.headers.get("Sunset") == ALIAS_SUNSET_HTTP_DATE

    # алиас: ошибка (404 — платформа без шаблонов) тоже с заголовками —
    # клиент увидит деприкацию и на ошибке
    r = client.get(
        "/api/export/my-templates/download",
        params={"category_name": "Нет такой", "platform": "ozon"},
        headers=user_headers,
    )
    assert r.status_code == 404
    assert r.headers.get("Deprecation") == "true"

    # канон: те же данные, БЕЗ заголовков деприкации
    r = client.get("/api/templates/personal/list", headers=user_headers)
    assert r.status_code == 200
    assert r.headers.get("Deprecation") is None
    assert r.headers.get("Sunset") is None
    r = client.get(
        "/api/templates/official/list", params={"platform": "yandex"}, headers=user_headers
    )
    assert r.status_code == 200
    assert r.headers.get("Deprecation") is None


# ---------------------------------------------------------------------------
# R60 (N3): явный replace (PUT) с confirm_replace
# ---------------------------------------------------------------------------


def test_replace_personal_changes_hash_and_recalc_quota(
    client: TestClient, user_headers: dict, monkeypatch
):
    """PUT заменяет контент: content_hash меняется, скачивание отдаёт новые
    байты, старый файл удаляется; квота пересчитана — замещаемая запись не
    считается (replace проходит при капе, под который «в лоб» не влезает)."""
    from core.config import settings
    from services.template_filler import content_fingerprint

    tpl_small = _fresh_tpl("RPL-SMALL")
    tpl_big = make_template_xlsx(
        ["Артикул", "Наименование товара", "Описание товара"],
        ["EXAMPLE-BIG", "Б" * 20000, "З" * 20000],
    )
    assert len(tpl_big) > len(tpl_small)  # предусловие: замена «тяжелеет»

    # кап, под который сумма старого+нового НЕ влезает, а новый — влезает
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES", 1)
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES_BYTES", len(tpl_big) + 1024)

    assert (
        _upload_personal(
            client, user_headers, name="Одежда / Футболки", content=tpl_small
        ).status_code
        == 200
    )

    r = _replace_personal(client, user_headers, "yandex", "Одежда / Футболки", tpl_big)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["replaced"] is True
    assert body["size"] == len(tpl_big)

    # hash и байты — новые; старый файл удалён (ровно один .xlsx на диске)
    r = client.get("/api/templates/personal/list", headers=user_headers)
    meta = r.json()["templates"][0]
    assert meta["content_hash"] == content_fingerprint(tpl_big)
    r = client.get(
        "/api/templates/personal/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.content == tpl_big
    uid = _uid(user_headers)
    xlsx_files = list((USERS_DIR / str(uid)).glob("*.xlsx"))
    assert len(xlsx_files) == 1

    # count-квота не выросла: новый шаблон под тем же капом по-прежнему 400
    r = _upload_personal(
        client, user_headers, name="Обувь / Кроссовки", content=_fresh_tpl("RPL-X")
    )
    assert r.status_code == 400, r.text


def test_replace_personal_409_without_confirm_and_404_missing(
    client: TestClient, user_headers: dict
):
    """Без confirm_replace — прежний 409 «на имя» (шаблон не тронут);
    несуществующий — 404 (PUT не создаёт)."""

    tpl = _fresh_tpl("NC")
    assert (
        _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl).status_code
        == 200
    )

    r = _replace_personal(
        client,
        user_headers,
        "yandex",
        "Одежда / Футболки",
        _fresh_tpl("NC2"),
        confirm=False,
    )
    assert r.status_code == 409, r.text
    assert "confirm_replace" in r.text

    # контент не изменился — 409 не трогает файлы
    r = client.get(
        "/api/templates/personal/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.content == tpl

    # заменять нечего
    r = _replace_personal(client, user_headers, "yandex", "Нет такого", _fresh_tpl("NC3"))
    assert r.status_code == 404, r.text


def test_replace_personal_content_dup_against_other_entry_409(
    client: TestClient, user_headers: dict
):
    """Дубль наполнения против ДРУГОЙ своей записи — 409 (как при загрузке);
    тот же файл под СВОИМ именем менять можно (себя из дедупа исключили)."""
    tpl_a = _fresh_tpl("DUP-A")
    tpl_c = _fresh_tpl("DUP-C")
    assert (
        _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl_a).status_code
        == 200
    )
    assert (
        _upload_personal(client, user_headers, name="Обувь / Кроссовки", content=tpl_c).status_code
        == 200
    )

    # контент C под именем A — дубль против другой записи
    r = _replace_personal(client, user_headers, "yandex", "Одежда / Футболки", tpl_c)
    assert r.status_code == 409, r.text
    assert "совпадает" in r.text

    # тот же контент A под именем A — не дубль (своя запись исключена)
    r = _replace_personal(client, user_headers, "yandex", "Одежда / Футболки", tpl_a)
    assert r.status_code == 200, r.text


def test_replace_personal_ownership(client: TestClient, user_headers: dict):
    """Чужой (platform, category) для другого пользователя не существует:
    PUT от второго пользователя — 404, файлы и метаданные первого целы."""
    tpl = _fresh_tpl("OWN")
    assert (
        _upload_personal(client, user_headers, name="Одежда / Футболки", content=tpl).status_code
        == 200
    )

    other = _register_second_user(client)
    r = _replace_personal(client, other, "yandex", "Одежда / Футболки", _fresh_tpl("OWN2"))
    assert r.status_code == 404, r.text

    r = client.get("/api/templates/personal/list", headers=other)
    assert r.json()["templates"] == []

    r = client.get(
        "/api/templates/personal/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.content == tpl


def test_replace_official_admin_flow(client: TestClient, user_headers: dict, admin_headers: dict):
    """Админ-PUT: замена эталона меняет hash и байты; без confirm — 409;
    не-админ — 403; несуществующий — 404."""
    from services.template_filler import content_fingerprint

    tpl = _fresh_tpl("ADM1")
    tpl2 = _fresh_tpl("ADM2")
    assert (
        _upload_admin(client, admin_headers, name="Одежда / Футболки", content=tpl).status_code
        == 200
    )

    # не-админ не может заменить общий эталон
    r = _replace_personal_official_guard(client, user_headers, "yandex", "Одежда / Футболки", tpl2)
    assert r.status_code == 403, r.text

    # без флага — 409
    r = _replace_admin(client, admin_headers, "yandex", "Одежда / Футболки", tpl2, confirm=False)
    assert r.status_code == 409, r.text

    # несуществующий — 404
    r = _replace_admin(client, admin_headers, "yandex", "Нет такого", tpl2)
    assert r.status_code == 404, r.text

    # замена: hash/байты новые
    r = _replace_admin(client, admin_headers, "yandex", "Одежда / Футболки", tpl2)
    assert r.status_code == 200, r.text
    assert r.json()["replaced"] is True

    r = client.get(
        "/api/templates/official/download",
        params={"category_name": "Одежда / Футболки", "platform": "yandex"},
        headers=user_headers,
    )
    assert r.content == tpl2
    meta = template_filler_meta("yandex", "Одежда / Футболки")
    assert meta["content_hash"] == content_fingerprint(tpl2)


def _replace_personal_official_guard(client, headers, platform, category, content):
    """PUT в АДМИНСКИЙ канон от обычного пользователя (должен быть 403)."""
    return client.put(
        f"/api/templates/official/{platform}/{category}",
        data={"confirm_replace": "true"},
        files={"file": ("tpl.xlsx", content, "application/vnd.ms-excel")},
        headers=headers,
    )


def template_filler_meta(platform: str, category: str) -> dict:
    from services.template_filler import get_official_template_exact

    meta = get_official_template_exact(category, platform=platform)
    assert meta is not None
    return meta
