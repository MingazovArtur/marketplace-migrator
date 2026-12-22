"""Гигиена репозитория (R60, N4 review 21.12).

celerybeat-schedule — runtime-артефакт celery beat (shelve-БД расписания):
beat пишет его в cwd при каждом запуске. Файл случайно попал в трекинг
(коммит 0067, git add -A) и thereafter менялся при каждом локальном
прогоне стека — мусорные диффы, риск закоммитить локальное расписание.
Гейт: файл не трекается; в песочнице без .git (docker-образ) тест
пропускается — в CI (actions/checkout) .git есть и гейт работает.
"""

import subprocess
from pathlib import Path

import pytest

# backend/tests/test_repo_hygiene.py → корень репозитория
REPO_ROOT = Path(__file__).resolve().parents[2]

BEAT_ARTIFACTS = (
    "backend/celerybeat-schedule",
    "backend/celerybeat-schedule.bak",
    "backend/celerybeat-schedule.dat",
    "backend/celerybeat-schedule.dir",
)


@pytest.mark.skipif(
    not (REPO_ROOT / ".git").exists(),
    reason="не git-репозиторий (docker-образ без .git) — гейт живёт в CI",
)
def test_celerybeat_schedule_not_tracked():
    """N4: артефакт beat не в git-трекинге (и не «забудется» при git add -A:
    строка в .gitignore — отдельный инвариат ниже)."""
    res = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "--", "backend/celerybeat-schedule*"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"git ls-files упал: {res.stderr}"
    tracked = [line for line in res.stdout.splitlines() if line.strip()]
    assert tracked == [], (
        f"runtime-артефакт celery beat в трекинге: {tracked}. "
        "Выполните: git rm --cached backend/celerybeat-schedule "
        "(файл остаётся на диске как игнорируемый)."
    )


@pytest.mark.skipif(
    not (REPO_ROOT / ".git").exists(),
    reason="не git-репозиторий (docker-образ без .git) — гейт живёт в CI",
)
def test_beat_artifacts_are_gitignored():
    """Строка .gitignore реально работает: check-ignore подтверждает все
    варианты shelve-артефактов beat (расширения .bak/.dat/.dir)."""
    for rel in BEAT_ARTIFACTS:
        res = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", rel],
            capture_output=True,
            timeout=30,
        )
        assert (
            res.returncode == 0
        ), f"{rel} не покрыт .gitignore — beat может снова попасть в git add -A"
