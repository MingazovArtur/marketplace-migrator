"""R43: импорт core.config не трогает файловую систему.

Регрессия прода 05.12: one-shot сервис migrate падал на старте —
``settings.photos_dir.mkdir()`` выполнялся на уровне МОДУЛЯ core/config.py,
а на Linux-сервере bind-mount ./backend:/app принадлежит root (checkout
делался root'ом) при non-root контейнере ``app`` (R29) →

    PermissionError: [Errno 13] Permission denied: '/app/photos'
    (core/config.py, строка 233 — при import из alembic/env.py)

Миграции не накатывались, backend ждал service_completed_successfully и
весь стек не поднимался. Локально на Docker Desktop (Windows/macOS) права
bind-mount не энфорсятся — баг воспроизводился только на сервере.

Контракт после R43:
  1. импорт конфига (alembic env.py, celery, любые библиотечные импорты)
     — БЕЗ побочных эффектов на ФС: работает даже когда BASE_DIR
     недоступен для записи (или не существует);
  2. каталоги данных создаёт ensure_data_dirs() — её вызывает стартующий
     процесс приложения (main.py, fail-fast с инструкцией);
  3. права на bind-mount ./backend готовит стартовый сервис volumes_fix
     (docker-compose.yml, R43) — photos/data создаются владельцем app.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.config import ensure_data_dirs, settings

BACKEND_DIR = Path(__file__).resolve().parent.parent


def test_ensure_data_dirs_creates_dirs(tmp_path, monkeypatch):
    """ensure_data_dirs() создаёт photos/media/data под BASE_DIR (одним вызовом)."""
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path, raising=False)
    for name in ("photos", "media", "data"):
        assert not (tmp_path / name).exists(), f"{name} не должен существовать до вызова"

    ensure_data_dirs()

    for name in ("photos", "media", "data"):
        assert (tmp_path / name).is_dir(), f"ensure_data_dirs не создала {name}"


def test_ensure_data_dirs_fails_fast_without_write_access(tmp_path, monkeypatch):
    """Недоступный для записи BASE_DIR → OSError (main.py превратит её в
    понятный RuntimeError с инструкцией, а не в сырые 500 на запросах)."""
    base = tmp_path / "readonly-backend"
    base.mkdir()
    base.chmod(0o555)
    try:
        # Проверяем, что ОС реально энфорсит права (на Windows chmod — no-op;
        # там тест честно скипается вместо ложного зелёного/красного)
        try:
            (base / "_probe").mkdir()
            pytest.skip("права «только чтение» не энфорсируются этой ОС/ФС")
        except OSError:
            pass

        monkeypatch.setattr(settings, "BASE_DIR", base, raising=False)
        with pytest.raises(OSError):
            ensure_data_dirs()
    finally:
        base.chmod(0o755)  # вернуть права, чтобы cleanup tmp_path не падал


def test_config_import_has_no_fs_side_effects(tmp_path):
    """ГЛАВНЫЙ регресс-тест: импорт core.config (ровно то, что делает
    alembic/env.py в сервисе migrate) не создаёт каталогов и не падает,
    даже если BASE_DIR не существует.

    На старом коде этот же импорт выполнял mkdir при загрузке модуля:
    каталоги появлялись (а при недоступном BASE_DIR — PermissionError,
    как в проде 05.12).
    """
    base = tmp_path / "backend"  # не существует и не будет создан
    env = {
        **os.environ,
        "BASE_DIR": str(base),
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'unit.db').as_posix()}",
        "SECRET_KEY": "regression-test-secret-key-0123456789abcdef",
        "ENVIRONMENT": "development",
    }
    code = (
        "import sys, pathlib\n"
        f"sys.path.insert(0, {str(BACKEND_DIR)!r})\n"
        "from core.config import DATABASE_URL, ensure_data_dirs\n"
        "assert isinstance(DATABASE_URL, str) and DATABASE_URL\n"
        f"base = pathlib.Path({str(base)!r})\n"
        "leaked = [d.name for d in (base / 'photos', base / 'media', base / 'data') if d.exists()]\n"
        "assert not leaked, f'импорт конфига создал каталоги: {leaked}'\n"
        "print('OK')\n"
    )
    # cwd вне репозитория: pydantic-settings не должен подхватить .env проекта
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
        timeout=60,
    )
    assert result.returncode == 0, (
        f"импорт core.config упал или создал каталоги:\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "OK" in result.stdout
    # и на диске ничего не появилось
    assert not base.exists(), "импорт конфига не должен создавать BASE_DIR"
