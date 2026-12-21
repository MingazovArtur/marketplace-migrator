"""R59 (M1 ревью 21.12): квота личных шаблонов.

Проверяются: кап по количеству, кап по суммарному объёму, освобождение
квоты после удаления, «мёртвая» запись индекса (файл стёрт) не съедает
квоту. Поведение на эндпоинтах (конверт 400 TEMPLATE_QUOTA_EXCEEDED,
админ-полоса не ограничена личным капом) — в e2e/test_user_templates_flow.py.
"""

import io

import pytest
from openpyxl import Workbook

from core.config import settings
from core.exceptions import AppException
from services.template_filler import _user_store


def _tpl_bytes(marker: str) -> bytes:
    """Валидный шаблон с одним листом «Список товаров»."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Список товаров"
    ws.append(["Артикул", "Наименование товара"])
    ws.append([f"EXAMPLE-{marker}", f"Пример {marker}"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _personal_store(tmp_path, monkeypatch):
    """Личное хранилище — во временный каталог; лимиты — детерминированные."""
    monkeypatch.setenv("USER_TEMPLATES_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES", 3)
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES_BYTES", 1024 * 1024)
    yield tmp_path / "users"


def _save(user_id: int, name: str, marker: str) -> dict:
    return _user_store.save_user_template(user_id, name, _tpl_bytes(marker), platform="ozon")


def test_count_cap_blocks_upload_over_limit():
    _save(7, "Шаблон 1", "a")
    _save(7, "Шаблон 2", "b")
    _save(7, "Шаблон 3", "c")

    with pytest.raises(AppException) as ei:
        _save(7, "Шаблон 4", "d")

    exc = ei.value
    assert exc.status_code == 400
    assert exc.error_code == "TEMPLATE_QUOTA_EXCEEDED"
    assert exc.details["count"] == 3
    assert exc.details["limit"] == {"count": 3, "bytes": 1024 * 1024}
    assert "по количеству" in exc.message
    # Файл сверх лимита не записан
    assert len(_user_store.list_user_templates(7)) == 3


def test_bytes_cap_blocks_upload_over_total_size(monkeypatch):
    first = _tpl_bytes("big")
    # Лимит: один файл проходит, два — нет
    monkeypatch.setattr(settings, "MAX_USER_TEMPLATES_BYTES", len(first) + 10)

    _user_store.save_user_template(7, "Шаблон 1", first, platform="ozon")

    with pytest.raises(AppException) as ei:
        _user_store.save_user_template(7, "Шаблон 2", _tpl_bytes("big2"), platform="ozon")

    exc = ei.value
    assert exc.error_code == "TEMPLATE_QUOTA_EXCEEDED"
    assert exc.details["bytes"] == len(first)
    assert exc.details["incoming_bytes"] == len(_tpl_bytes("big2"))
    assert "по объёму" in exc.message


def test_delete_frees_quota():
    _save(7, "Шаблон 1", "a")
    _save(7, "Шаблон 2", "b")
    _save(7, "Шаблон 3", "c")

    with pytest.raises(AppException):
        _save(7, "Шаблон 4", "d")

    assert _user_store.delete_user_template(7, "Шаблон 2", platform="ozon") is True
    # Квота освобождена: та же загрузка теперь проходит
    meta = _save(7, "Шаблон 4", "d")
    assert meta["category_name"] == "Шаблон 4"
    assert len(_user_store.list_user_templates(7)) == 3


def test_dead_index_entry_does_not_eat_quota():
    """Запись без файла (стёрт вручную) не считается — как в листинге."""
    _save(7, "Шаблон 1", "a")
    _save(7, "Шаблон 2", "b")
    _save(7, "Шаблон 3", "c")

    # Стираем файл одной записи, оставляя её в index.json
    dead = _user_store.user_template_path(7, "Шаблон 2", platform="ozon")
    assert dead is not None and dead.exists()
    dead.unlink()

    usage = _user_store.template_usage(7)
    assert usage["count"] == 2
    assert usage["bytes"] == sum(
        (_user_store._dir_for(7) / m["file"]).stat().st_size
        for m in _user_store.list_user_templates(7)
    )
    # Квота свободна: новая загрузка проходит
    _save(7, "Шаблон 4", "d")
    assert len(_user_store.list_user_templates(7)) == 3


def test_quota_is_per_user():
    """Лимит персональный: шаблоны другого пользователя не считаются."""
    _save(7, "Шаблон 1", "a")
    _save(7, "Шаблон 2", "b")
    _save(7, "Шаблон 3", "c")

    with pytest.raises(AppException):
        _save(7, "Шаблон 4", "d")

    # Другой пользователь начинает с чистого листа
    meta = _save(8, "Шаблон 1", "a")
    assert meta["category_name"] == "Шаблон 1"
