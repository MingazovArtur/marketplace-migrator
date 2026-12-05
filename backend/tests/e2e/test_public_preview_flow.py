"""E2E публичного превью-контура (Коммит 2) — обязательный набор ТЗ п.9.

Проверяются: лимиты загрузок (5/день + антибурст), форматы файлов
(.exe/текст-как-xlsx/6 МБ/51 строка), magic-bytes, сессии (410), claim
(401/идемпотентность/атомарность — ревью M1: параллельные потоки),
per-user лимит claim (ревью M2), CSV cp1251, unknown-шаблон с маппингом
колонок, отсутствие Set-Cookie, баны на публичных роутах, недоступность
Redis (503 только на публичном контуре), beacon-события (whitelist/
размер), правила цен PRICE_RULES для WB-цели, запрещённые фото-хостинги.

Redis подменяется фейком с TTL-семантикой (сессии и счётчики контура
живут в pubprev:*). БД — общий SQLite-файл e2e-conftest.
"""

import io
import json
import threading
import time
from pathlib import Path

import pytest
import redis as redis_lib
from fastapi.testclient import TestClient

import main as main_module
import services.public_preview as pp
from database.session import SessionLocal
from tests.e2e.conftest import login_headers, register_user

SAMPLES = Path(__file__).resolve().parent.parent.parent / "static" / "samples"


# ---------------------------------------------------------------------------
# Фейк Redis с TTL: счётчики лимитов и сессии pubprev:*
# ---------------------------------------------------------------------------


class FakeRedis:
    """Минимальный redis-клиент: set(ex/keepttl)/get/exists/ttl/
    register_script (счётчики INCR+EXPIRE и claim-CAS — ревью M1).

    TTL настоящий (time.time()) — проверяются и истечение сессий (410),
    и суточные счётчики загрузок. Все операции под lock: тест
    параллельного claim гоняет два потока через один фейк.

    R43: метода setex НЕТ намеренно — весь production-код перешёл на
    set(ex=...); обращение к deprecated-API уронит тест (сторож).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float | None, str]] = {}

    def _entry(self, key):
        entry = self._store.get(key)
        if entry is None:
            return None
        exp, val = entry
        if exp is not None and exp <= time.time():
            self._store.pop(key, None)
            return None
        return entry

    def set(self, key, value, ex=None, keepttl=False):
        with self._lock:
            entry = self._entry(key)
            # KEEPTTL: исходное время жизни сохраняется (claim-записи не
            # продлевают сессию — инвариант ревью M1)
            exp = entry[0] if keepttl and entry is not None else (time.time() + ex if ex else None)
            self._store[key] = (exp, value)

    def get(self, key):
        with self._lock:
            entry = self._entry(key)
            return entry[1] if entry is not None else None

    def exists(self, *keys):
        with self._lock:
            return sum(1 for k in keys if self._entry(k) is not None)

    def ttl(self, key):
        with self._lock:
            entry = self._entry(key)
            if entry is None:
                return -2
            exp, _ = entry
            return int(exp - time.time()) if exp is not None else -1

    def delete(self, *keys):
        with self._lock:
            for k in keys:
                self._store.pop(k, None)

    def register_script(self, src):
        # Два Lua-скрипта контура: «cjson» в исходнике — это claim-CAS
        # (compare-and-set по pubprev:{token}), иначе — INCR+EXPIRE.
        if "cjson" in src:

            def _cas(keys, args, _client=None):
                key, user_id = keys[0], int(args[0])
                with self._lock:
                    entry = self._entry(key)
                    if entry is None:
                        return [0, ""]
                    payload = json.loads(entry[1])
                    if payload.get("claimed"):
                        return [0, entry[1]]
                    payload["claimed"] = True
                    payload["claim_user_id"] = user_id
                    encoded = json.dumps(payload, ensure_ascii=False)
                    self._store[key] = (entry[0], encoded)  # KEEPTTL
                    return [1, encoded]

            return _cas

        def _incr(keys, args, _client=None):
            # _atomic_incr_with_ttl: INCR + EXPIRE при первом инкременте
            key, ttl = keys[0], int(args[0])
            with self._lock:
                entry = self._entry(key)
                current = int(entry[1]) if entry is not None else 0
                exp = entry[0] if entry is not None and entry[0] is not None else (time.time() + ttl)
                self._store[key] = (exp, str(current + 1))
                return current + 1

        return _incr

    # --- helpers для тестов ---
    def seed(self, key, value, ttl):
        with self._lock:
            self._store[key] = (time.time() + ttl, str(value))

    def expire_now(self, key):
        with self._lock:
            if key in self._store:
                self._store[key] = (time.time() - 1, self._store[key][1])


class DeadRedis:
    """Redis «недоступен»: любая операция — ConnectionError (тест 503)."""

    def __getattr__(self, name):  # noqa: N805 — любой вызов падает
        def _raise(*_a, **_kw):
            raise redis_lib.ConnectionError("connection refused (fake)")

        return _raise


@pytest.fixture
def fake_redis(monkeypatch):
    """Подменяет клиент Redis в сервисе превью (сессии + счётчики)."""
    fake = FakeRedis()
    monkeypatch.setattr(pp, "redis_client", fake)
    return fake


# ---------------------------------------------------------------------------
# Хелперы
# ---------------------------------------------------------------------------


def _upload(client: TestClient, filename: str, content: bytes, target: str = "ozon"):
    return client.post(
        "/api/public/preview",
        files={"file": (filename, content, "application/octet-stream")},
        data={"target": target},
    )


def _upload_sample(client: TestClient, platform: str = "ozon", target: str = "ozon"):
    return _upload(client, f"{platform}.xlsx", (SAMPLES / f"{platform}.xlsx").read_bytes(), target)


def _make_xlsx(headers: list[str], rows: list[list]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Товары"
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


OZON_HEADERS = ["Ozon Product ID", "Артикул", "Название товара", "Цена", "Категория", "Бренд"]


def _err_code(r) -> str:
    return (r.json().get("error") or {}).get("code", "")


# ---------------------------------------------------------------------------
# Конфиг, sample, кэш-заголовки
# ---------------------------------------------------------------------------


def test_config_limits_platforms_and_gate(client):
    r = client.get("/api/public/config")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True
    assert body["limits"]["max_rows"] == 50
    assert body["free_sku"] == 10
    assert any(p["id"] == "ozon" for p in body["platforms"])
    assert {p["sku"] for p in body["packs_teaser"]} == {100, 500, 2000}


def test_sample_download_is_cached_xlsx(client):
    r = client.get("/api/public/sample", params={"platform": "ozon"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=604800"
    assert r.content.startswith(b"PK\x03\x04")  # настоящий XLSX (ZIP)
    assert client.get("/api/public/sample", params={"platform": "nope"}).status_code == 404


def test_public_responses_have_no_store_and_no_cookies(client, fake_redis):
    assert "set-cookie" not in client.get("/api/public/config").headers
    r = _upload_sample(client)
    assert r.status_code == 201
    assert r.headers["cache-control"] == "no-store"
    assert "set-cookie" not in r.headers
    token = r.json()["token"]
    r = client.get(f"/api/public/preview/{token}")
    assert r.status_code == 200
    assert "set-cookie" not in r.headers


# ---------------------------------------------------------------------------
# Лимиты и форматы (обязательные сценарии ТЗ)
# ---------------------------------------------------------------------------


def test_sixth_upload_per_day_is_429(client, fake_redis):
    # 5 загрузок уже потрачено — шестая отклоняется с Retry-After
    fake_redis.seed("pubprev:rl:day:testclient", 5, 86400)
    r = _upload_sample(client)
    assert r.status_code == 429
    assert _err_code(r) == "RATE_LIMITED"
    assert int(r.headers["retry-after"]) > 0


def test_burst_second_upload_within_10s_is_429(client, fake_redis):
    assert _upload_sample(client).status_code == 201
    r = _upload_sample(client)  # вторая подряд — антибурст 1/10с
    assert r.status_code == 429
    assert _err_code(r) == "RATE_LIMITED"
    assert r.headers["retry-after"] == "10"


def test_oversized_file_is_413(client, fake_redis):
    big = b"PK\x03\x04" + b"0" * (6 * 1024 * 1024)
    r = _upload(client, "big.xlsx", big)
    assert r.status_code == 413
    assert _err_code(r) == "FILE_TOO_LARGE"


def test_exe_is_400(client, fake_redis):
    r = _upload(client, "virus.exe", b"MZ\x90\x00\x03\x00")
    assert r.status_code == 400
    assert _err_code(r) == "UNSUPPORTED_FORMAT"


def test_text_with_xlsx_extension_is_400_magic_bytes(client, fake_redis):
    r = _upload(client, "fake.xlsx", "просто текст, не ZIP".encode())
    assert r.status_code == 400
    assert _err_code(r) == "UNSUPPORTED_FORMAT"


def test_51_rows_is_400_too_many_rows(client, fake_redis):
    rows = [[f"oz-{i}", f"SKU-{i}", f"Товар {i}", 100 + i, "Дом", "Бренд"] for i in range(51)]
    r = _upload(client, "many.xlsx", _make_xlsx(OZON_HEADERS, rows))
    assert r.status_code == 400
    assert _err_code(r) == "TOO_MANY_ROWS"


def test_csv_cp1251_is_parsed(client, fake_redis):
    # CSV с разделителем-запятой (формат read_csv_table) в кодировке
    # windows-1251; маркер «Баркод» надёжно детектит wildberries
    csv_text = (
        "Наименование,Цена,Баркод\n"
        "Платье летнее женское,2500,WB-12345678\n"
        "Рюкзак городской 20 л,3400,WB-22345678\n"
    )
    r = _upload(client, "cp1251.csv", csv_text.encode("windows-1251"))
    assert r.status_code == 201, r.text
    payload = r.json()["payload"]
    summary = payload["summary"]
    assert summary["rows_parsed"] == 2
    assert summary["rows_total"] == 2
    assert payload["source_platform"] == "wildberries"
    assert payload["preview_rows"][0]["before"]["price"] == 2500.0


# ---------------------------------------------------------------------------
# Пайплайн: превью, target, правила цен, фото-хостинги
# ---------------------------------------------------------------------------


def test_full_flow_upload_get_target_rules(client, fake_redis):
    r = _upload_sample(client, "ozon", target="ozon")
    assert r.status_code == 201
    body = r.json()
    token, payload = body["token"], body["payload"]

    assert payload["token"] == token
    assert payload["source_platform"] == "ozon"
    assert payload["target_platform"] == "ozon"
    s = payload["summary"]
    assert s["rows_parsed"] == 8 and s["rows_total"] == 8
    assert s["rows_skipped"] == 0
    assert 0 <= s["fill_pct"] <= 100
    assert len(payload["preview_rows"]) == 3  # ТЗ: ровно 3 строки
    assert payload["rules_applied"] == []  # ozon: множитель 1.0 — правил нет
    assert payload["gate"]["free_sku"] == 10
    assert payload["unknown_template"] is None

    # GET по token — payload повторно
    r2 = client.get(f"/api/public/preview/{token}")
    assert r2.status_code == 200
    assert r2.json()["payload"]["summary"] == s

    # Смена цели на WB: появляются правила PRICE_RULES (×1.15)
    r3 = client.post(f"/api/public/preview/{token}/target", json={"target": "wildberries"})
    assert r3.status_code == 200
    rules = r3.json()["payload"]["rules_applied"]
    assert rules and rules[0]["code"] == "PRICE_WB_X115"
    assert rules[0]["value"] == 1.15 and rules[0]["editable"] is False


def test_forbidden_photo_hosts_is_issue_not_crash(client, fake_redis):
    rows = [["oz-1", "F-1", "Футболка с фото на Я.Диске", 990, "Одежда", "Brand"]]
    r = _upload(
        client,
        "hosts.xlsx",
        _make_xlsx(
            OZON_HEADERS + ["Ссылка на главное фото"],
            [row + ["https://disk.yandex.ru/i/abc123"] for row in rows],
        ),
    )
    assert r.status_code == 201, r.text
    codes = {i["code"] for i in r.json()["payload"]["issues"]}
    assert "PHOTO_HOST_FORBIDDEN" in codes


# ---------------------------------------------------------------------------
# Unknown-шаблон и маппинг колонок
# ---------------------------------------------------------------------------


def test_unknown_template_returns_201_with_headers(client, fake_redis):
    content = _make_xlsx(
        ["Товар", "Сколько стоит", "Идентификатор", "Раздел"],
        [["Стул офисный", "4990", "CH-01", "Мебель"]],
    )
    r = _upload(client, "custom.xlsx", content)
    assert r.status_code == 201
    unknown = r.json()["payload"]["unknown_template"]
    assert unknown is not None
    assert unknown["headers"] == ["Товар", "Сколько стоит", "Идентификатор", "Раздел"]
    assert "required_target_fields" in unknown
    assert r.json()["payload"]["summary"]["rows_parsed"] == 0


def test_unknown_columns_mapping_then_claim(client, fake_redis, user_headers):
    content = _make_xlsx(
        ["Товар", "Сколько стоит", "Идентификатор", "Раздел"],
        [
            ["Стул офисный", "4990", "CH-01", "Мебель"],
            ["Стол письменный", "7990", "TB-02", "Мебель"],
        ],
    )
    token = _upload(client, "custom.xlsx", content).json()["token"]

    r = client.post(
        f"/api/public/preview/{token}/columns",
        json={
            "column_map": {
                "name": "Товар",
                "price": "Сколько стоит",
                "sku": "Идентификатор",
                "category": "Раздел",
            }
        },
    )
    assert r.status_code == 200
    payload = r.json()["payload"]
    assert payload["summary"]["rows_parsed"] == 2
    assert payload["unknown_template"] is None  # шаблон распознан
    assert payload["preview_rows"][0]["before"]["name"] == "Стул офисный"

    claim = client.post(f"/api/public/preview/{token}/claim", headers=user_headers)
    assert claim.status_code == 200
    assert claim.json()["products_created"] == 2


# ---------------------------------------------------------------------------
# Claim: авторизация, идемпотентность, персист
# ---------------------------------------------------------------------------


def test_claim_requires_auth(client, fake_redis):
    token = _upload_sample(client).json()["token"]
    r = client.post(f"/api/public/preview/{token}/claim")
    assert r.status_code == 401


def test_claim_is_idempotent_and_persists_products(client, fake_redis, user_headers):
    token = _upload_sample(client, "ozon").json()["token"]

    first = client.post(f"/api/public/preview/{token}/claim", headers=user_headers)
    assert first.status_code == 200
    result = first.json()
    assert result["products_created"] == 8
    assert result["products_updated"] == 0

    # Повторный claim — прежний результат, без второй записи
    second = client.post(f"/api/public/preview/{token}/claim", headers=user_headers)
    assert second.status_code == 200
    assert second.json() == result

    auth = user_headers["Authorization"]
    user_id = int(
        client.get("/api/products", headers=user_headers).json()["products"][0]["user_id"]
    )
    with SessionLocal() as db:
        from database.models import Product

        products = db.query(Product).filter(Product.user_id == user_id).all()
        assert len(products) == 8  # не 16 — идемпотентность честная
        assert all("public_demo" in p.source for p in products)
    assert auth  # noqa: B018 — заголовок использован выше


def test_parallel_claim_is_atomic_single_persist_and_single_event(
    client, fake_redis, user_headers, monkeypatch
):
    """Ревью M1/3.1: два ПАРАЛЛЕЛЬНЫХ claim одной сессии.

    Раньше «get → проверка claimed → set» не было атомарным: оба запроса
    видели claimed=False и оба писали товары. Теперь: один побеждает
    (Lua CAS) и переносит, второй ждёт claim_result и получает ТОТ ЖЕ
    ответ; public_claim_ok — ровно один (второй пишет public_claim_repeat).
    """
    import routers.public._claim as claim_router

    token = _upload_sample(client, "ozon").json()["token"]

    # Замедляем персист: гарантированное окно, в котором второй запрос
    # успевает проиграть CAS и уйти в ожидание claim_result
    real_claim = claim_router.claim_products

    def slow_claim(session, user_id):
        time.sleep(0.3)
        return real_claim(session, user_id)

    monkeypatch.setattr(claim_router, "claim_products", slow_claim)

    barrier = threading.Barrier(2)
    results: dict[str, tuple[int, dict]] = {}

    def _claim(tag: str):
        # Отдельный TestClient на поток: у каждого запроса свой портал,
        # общий client между потоками не гоняем
        c = TestClient(main_module.app)
        barrier.wait()
        r = c.post(f"/api/public/preview/{token}/claim", headers=user_headers)
        results[tag] = (r.status_code, r.json())

    threads = [threading.Thread(target=_claim, args=(t,)) for t in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert {s for s, _ in results.values()} == {200}, results
    assert results["a"][1] == results["b"][1]  # байт-в-байт тот же ответ
    assert results["a"][1]["products_created"] == 8

    user_id = int(
        client.get("/api/products", headers=user_headers).json()["products"][0]["user_id"]
    )
    with SessionLocal() as db:
        from database.models import Product, ProductEvent

        # Товары записаны ОДИН раз (upsert спасал данные, но не метрики)
        products = db.query(Product).filter(Product.user_id == user_id).all()
        assert len(products) == 8

        ok = (
            db.query(ProductEvent)
            .filter(
                ProductEvent.event == "public_claim_ok",
                ProductEvent.session_token == token,
            )
            .count()
        )
        repeat = (
            db.query(ProductEvent)
            .filter(
                ProductEvent.event == "public_claim_repeat",
                ProductEvent.session_token == token,
            )
            .count()
        )
        assert ok == 1, "public_claim_ok должен быть ровно один"
        assert repeat == 1, "проигравший пишет public_claim_repeat"


def test_claim_rate_limit_is_per_user_not_per_ip(client, fake_redis, user_headers):
    """Ревью M2/3.2: 11-й claim за минуту одним пользователем → 429;

    соседний пользователь с ТОГО ЖЕ IP (testclient) квоту не делит —
    лимит ТЗ считался по пользователю, а не по IP (офис за NAT).
    """
    token = _upload_sample(client, "ozon").json()["token"]

    for _ in range(10):
        r = client.post(f"/api/public/preview/{token}/claim", headers=user_headers)
        assert r.status_code == 200

    eleventh = client.post(f"/api/public/preview/{token}/claim", headers=user_headers)
    assert eleventh.status_code == 429
    assert _err_code(eleventh) == "RATE_LIMITED"
    assert int(eleventh.headers["retry-after"]) > 0

    # Другой аккаунт с того же IP: первая попытка, своя квота — не задет
    assert register_user(client, "claim-neighbour").status_code == 201
    neighbour = login_headers(client, "claim-neighbour")
    r = client.post(f"/api/public/preview/{token}/claim", headers=neighbour)
    assert r.status_code == 200
    # Повтор забирает сохранённый claim_result — тот же ответ
    assert r.json()["products_created"] == 8


def test_expired_token_is_410(client, fake_redis, user_headers):
    token = _upload_sample(client).json()["token"]
    fake_redis.expire_now(f"pubprev:{token}")
    r = client.get(f"/api/public/preview/{token}")
    assert r.status_code == 410
    assert _err_code(r) == "SESSION_EXPIRED"
    # claim по истёкшей сессии — тоже 410 (не 409/500): авторизация валидна,
    # сессии больше нет
    r = client.post(f"/api/public/preview/{token}/claim", headers=user_headers)
    assert r.status_code == 410


# ---------------------------------------------------------------------------
# Beacon-события и воронка
# ---------------------------------------------------------------------------


def test_public_event_whitelist_and_props_limit(client, fake_redis):
    r = client.post("/api/public/event", json={"event": "preview_view", "props": {"a": 1}})
    assert r.status_code == 200

    r = client.post("/api/public/event", json={"event": "not_in_whitelist", "props": {}})
    assert r.status_code == 400

    r = client.post(
        "/api/public/event", json={"event": "gate_click", "props": {"blob": "x" * 3072}}
    )
    assert r.status_code == 400


def test_admin_funnel_summary(client, fake_redis, admin_headers):
    _upload_sample(client)
    client.post("/api/public/event", json={"event": "preview_view", "props": {}})
    r = client.get("/api/admin/funnel", params={"days": 14}, headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["totals"].get("public_upload", 0) >= 1
    assert body["totals"].get("public_parse_ok", 0) >= 1
    assert body["totals"].get("preview_view", 0) >= 1
    assert "upload_to_preview" in body["conversion"]
    # не-админ не видит воронку
    user = register_user(client, "funnel-user")
    assert user.status_code == 201
    headers = login_headers(client, "funnel-user")
    assert client.get("/api/admin/funnel", headers=headers).status_code == 403


# ---------------------------------------------------------------------------
# Инфраструктура: баны и недоступность Redis
# ---------------------------------------------------------------------------


def test_banned_ip_is_banned_on_public_routes(client, fake_redis, monkeypatch):
    monkeypatch.setattr(main_module, "is_banned", lambda identifier: "ip:testclient" in identifier)
    r = client.get("/api/public/config")
    assert r.status_code == 403
    # health не банится (skip-list в ban_check_middleware)
    assert client.get("/api/health").status_code == 200


def test_redis_down_503_only_public_routes(client, monkeypatch):
    monkeypatch.setattr(pp, "redis_client", DeadRedis())

    r = _upload_sample(client)
    assert r.status_code == 503
    assert _err_code(r) == "PUBLIC_STORE_UNAVAILABLE"

    # Авторизованный контур жив: логин не зависит от Redis превью
    register_user(client, "redis-down-user")
    r = client.post(
        "/api/auth/login",
        json={"username": "redis-down-user", "password": "pass-123456"},
    )
    assert r.status_code == 200
