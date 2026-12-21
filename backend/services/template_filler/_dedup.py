"""Дедупликация загружаемых шаблонов (R58): по наполнению и по названию.

Правила (запрос владельца + аудит R56 — индекс эталонов засорялся
почти-дубликатами: «Одежда»/«одежда »/тот же файл под другим именем):

  1. ПО НАПОЛНЕНИЮ: fingerprint книги — SHA-256 канонических ЗНАЧЕНИЙ
     ячеек (без форматов, без стилей, без демо-строк не суть — значения
     есть значения). Одинаковое наполнение = один и тот же шаблон,
     как бы он ни назывался и из какого кабинета ни был скачан.
  2. ПО НАЗВАНИЮ: одно имя (casefold + пробелы) в рамках одной площадки
     и одного scope (общие эталоны / личные шаблоны одного пользователя)
     может носить только ОДИН файл.

Загрузка дубликата → 409 от роутера с указанием, ЧТО совпало и под каким
именем файл уже лежит. Обновление эталона = удалить + загрузить (два
осознанных клика вместо молчаливой перезаписи чужим файлом).

Скоуп проверки: одна площадка. Один и тот же файл под другой площадкой —
легально (экспорт-лейны разные), одинаковое имя на разных площадках —
легально (категории площадок не пересекаются).
"""

import hashlib

from services.xlsx_safe import open_safe_workbook


def name_key(category_name: str) -> str:
    """Ключ названия для дедупа: casefold, без крайних и двойных пробелов.

    «Одежда / Футболки», «одежда / футболки» и «  Одежда / Футболки  » —
    одно и то же название.
    """
    return " ".join((category_name or "").casefold().split())


def content_fingerprint(data: bytes) -> str:
    """SHA-256 канонического наполнения XLSX (значения ячеек всех листов).

    Читаем книгу через open_safe_workbook (zip-бомбы отсеиваются ДО
    канонизации — fingerprint нельзя использовать для DoS). Формат ячеек
    (шрифты/заливки/число форматирование) в отпечаток НЕ входит: «по
    наполнению» — это содержимое, а не оформление.
    """
    wb = open_safe_workbook(data, read_only=True)
    try:
        h = hashlib.sha256()
        for ws in wb.worksheets:
            h.update(f"S:{ws.title}\n".encode())
            for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                for col_idx, value in enumerate(row, start=1):
                    if value is None or value == "":
                        continue
                    h.update(f"C:{row_idx}:{col_idx}:{type(value).__name__}:{value!r}\n".encode())
        return h.hexdigest()
    finally:
        wb.close()


def find_duplicate(
    entries: list[dict],
    platform: str,
    category_name: str,
    fingerprint: str,
    *,
    reader,
) -> dict | None:
    """Найти дубликат среди entries (метаданные одного scope, одной площадки).

    reader(meta) -> bytes | None — как прочитать файл шаблона: нужен для
    ленивого снятия fingerprint с записей, загруженных ДО R58 (в индексе
    нет content_hash). None = файл недоступен — пропускаем (дедуп по
    наполнению для этой записи невозможен, по названию — работает).

    Возвращает:
      {"reason": "content", "existing_name": str} — наполнение совпало
          (именно под existing_name уже лежит этот файл);
      {"reason": "name", "existing_name": str} — имя занято другим файлом;
      None — дубликата нет, грузить можно.
    """
    pl = (platform or "ozon").lower().strip()
    same_platform = [m for m in entries if (m.get("platform") or "ozon").lower().strip() == pl]

    # 1) По наполнению (доминирует: тот же файл под любым именем — дубликат)
    for m in same_platform:
        fp = m.get("content_hash") or _lazy_fingerprint(m, reader)
        if fp == fingerprint:
            return {"reason": "content", "existing_name": m["category_name"]}

    # 2) По названию (дошли сюда — наполнение другое, но имя занято)
    nk = name_key(category_name)
    for m in same_platform:
        if name_key(m.get("category_name") or "") == nk:
            return {"reason": "name", "existing_name": m["category_name"]}

    return None


def _lazy_fingerprint(meta: dict, reader) -> str | None:
    """Fingerprint записи без content_hash: прочитать файл и посчитать.

    Ошибки чтения глотаем — дедуп по наполнению для недоступного файла
    невозможен, но не должен ронять загрузку (проверка по имени работает).
    """
    try:
        data = reader(meta)
        if not data:
            return None
        return content_fingerprint(data)
    except Exception:  # noqa: BLE001 — диагностическая операция, не блок
        return None
