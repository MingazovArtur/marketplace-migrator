"""
Мини-таблицы поверх openpyxl/csv — замена pandas в парсерах импорта.

pandas + numpy тянули ~120 МБ в прод-образ, а парсерам нужно немного:
прочитать лист/CSV в прямоугольную таблицу, найти шапку, пройтись по
строкам. Здесь ровно эта функциональность, с сохранением поведения
pandas, на которое опираются парсеры:

  - пропущенные значения -> None (аналог NaN);
  - полностью пустые строки в хвосте xlsx отбрасываются, внутри — остаются;
  - рваные ряды дополняются до прямоугольника;
  - дубликаты имён колонок получают суффиксы ".1", ".2" (как pandas);
  - пустые поля CSV -> None; полностью пустые строки CSV пропускаются
    (аналог skip_blank_lines=True);
  - header=N: строка N — шапка, строки выше отбрасываются.

Отличие от pandas (осознанное улучшение): BOM в начале CSV-файла
(«CSV UTF-8» из Excel) больше не ломает поиск колонок — BOM срезается.
"""

import csv
import io
import zipfile

# R30 (С-2 ревью): потолок строк импортируемых таблиц. XLSX в пределах лимита
# роута (15 МБ) раскладывается openpyxl в сотни тысяч строк, которые парсер
# затем обходил целиком. 50 000 — с запасом над реальными прайсами;
# превышение — внятная ошибка вместо многосекундной раскладки в RAM.
MAX_TABLE_ROWS = 50_000

# R44 (F2 ревью): потолок НЕСЖАТОГО объёма XLSX. XLSX — это zip: архив в 5 МБ
# (лимит публичного демо) при степени сжатия DEFLATE ~1000:1 разворачивается
# в гигабайты XML, которые openpyxl раскладывал в память ДО проверки лимита
# строк (замер на тестовой бомбе 4.5 МБ → 622 МБ XML → пик RSS 1.65 ГБ при
# mem_limit бэкенда 1536m — один анонимный запрос укладывал прод).
#
# Легитимный потолок: 50 000 строк × ~100 колонок × ~50 байт XML ≈ 250 МБ +
# справочники — 512 МБ отсекает бомбы, не задевая реальные файлы.
# Проверка — по ЗАЯВЛЕННЫМ размерам записей zip-централа (file_size), без
# распаковки содержимого: бомба отсеивается до передачи байтов в openpyxl.
MAX_XLSX_UNCOMPRESSED_MB = 512


def _mangle_columns(columns: list) -> list:
    """Дедупликация имён колонок с суффиксами, как в pandas: a, a.1, a.2."""
    seen: dict = {}
    result = []
    for col in columns:
        name = col if col is not None else "Unnamed"
        if name in seen:
            seen[name] += 1
            result.append(f"{name}.{seen[name]}")
        else:
            seen[name] = 0
            result.append(name)
    return result


class Row:
    """Строка таблицы: доступ по имени колонки и по позициям (values)."""

    __slots__ = ("values", "_columns")

    def __init__(self, values: list, columns: list):
        self.values = values
        self._columns = columns

    def get(self, name, default=None):
        """Значение по имени колонки (первое совпадение при дублях)."""
        try:
            return self.values[self._columns.index(name)]
        except ValueError:
            return default

    def to_dict(self) -> dict:
        # strict=False — прежнее поведение: если Row собран с непрямоугольными
        # данными, тихое усечение по короткой стороне (не исключение)
        return dict(zip(self._columns, self.values, strict=False))


class Table:
    """Прямоугольная таблица: columns + строки (значения или None).

    Как у pandas: у строк есть исходные индексы — dropna_all и срезы iloc
    их сохраняют (парсеры используют их для номеров строк/IMP-N).
    """

    def __init__(self, columns=None, rows=None):
        self.columns = list(columns) if columns else []
        self._rows = [list(r) for r in rows] if rows else []
        self._indices = list(range(len(self._rows)))

    # --- базовые свойства ---------------------------------------------------
    @property
    def empty(self) -> bool:
        return len(self._rows) == 0 or len(self.columns) == 0

    def __len__(self) -> int:
        return len(self._rows)

    def __bool__(self) -> bool:
        # как у pandas: истинность таблицы неопределена — всегда True
        return True

    def copy(self) -> "Table":
        t = Table(self.columns, self._rows)
        t._indices = list(self._indices)
        return t

    # --- итерация ------------------------------------------------------------
    def iterrows(self):
        """(исходный индекс строки, Row) — индексы сохраняются после dropna_all/срезов."""
        for i, values in enumerate(self._rows):
            yield self._indices[i], Row(values, self.columns)

    @property
    def iloc(self):
        return _ILoc(self)

    def dropna_all(self) -> "Table":
        """Аналог df.dropna(how='all'): выкидывает строки целиком из None,
        сохраняя исходные индексы оставшихся (как pandas)."""
        # strict=True — инвариант класса: _indices всегда длины _rows
        # (конструктор и copy/dropna_all/iloc держат их согласованно)
        kept = [
            (idx, r)
            for idx, r in zip(self._indices, self._rows, strict=True)
            if any(v is not None for v in r)
        ]
        t = Table(self.columns, [r for _, r in kept])
        t._indices = [idx for idx, _ in kept]
        return t


class _ILoc:
    def __init__(self, table: Table):
        self._t = table

    def __getitem__(self, key):
        if isinstance(key, slice):
            t = Table(self._t.columns, self._t._rows[key])
            t._indices = self._t._indices[key]
            return t
        return Row(self._t._rows[key], self._t.columns)


# ---------------------------------------------------------------------------
# Чтение CSV
# ---------------------------------------------------------------------------


def read_csv_table(content: bytes, max_rows: int | None = MAX_TABLE_ROWS) -> Table:
    """CSV -> Table. Кодировки: utf-8(-sig) -> windows-1251 -> utf-8/replace."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = content.decode("windows-1251")
        except UnicodeDecodeError:
            text = content.decode("utf-8", errors="replace")

    rows = []
    for record in csv.reader(io.StringIO(text)):
        if not record:  # полностью пустая строка — как skip_blank_lines
            continue
        rows.append([f if f != "" else None for f in record])
        # R44 (F2) + R30 (С-2): потолок проверяется НА МЕСТЕ — до построения
        # прямоугольника и шапки, и без копения всего файла в списке.
        if max_rows is not None and len(rows) > max_rows:
            raise ValueError(
                f"В файле больше {max_rows} строк — превышен лимит {max_rows}. "
                "Разделите файл на части"
            )

    if not rows:
        raise ValueError("Файл пуст")

    width = max(len(r) for r in rows)
    rows = [r + [None] * (width - len(r)) for r in rows]
    columns = _mangle_columns(
        [str(c) if c is not None else f"Unnamed: {i}" for i, c in enumerate(rows[0])]
    )
    return Table(columns, rows[1:])


# ---------------------------------------------------------------------------
# Чтение XLSX
# ---------------------------------------------------------------------------


def _assert_xlsx_size_safe(content: bytes) -> None:
    """R44 (F2): пре-чек контейнера XLSX (zip) до openpyxl.

    XLSX — zip: 5 МБ архива при DEFLATE ~1000:1 разворачивается в гигабайты
    XML. Читаем только zip-централ (file_size заявлен в заголовке записи,
    распаковка не нужна) — бомба отсеивается до openpyxl.

    R58: контейнерная проверка (суммарный объём + число записей + ratio)
    делегирована services/xlsx_safe.assert_safe_zip — единая реализация
    для импорт- и шаблон-лейнов. Лимит объёма здесь конфиг-зависимый
    (XLSX_UNCOMPRESSED_MAX_BYTES, Коммит 10; модульная константа — дефолт
    для запусков без Settings).
    """
    try:
        from core.config import settings as _settings

        limit = int(_settings.XLSX_UNCOMPRESSED_MAX_BYTES)
    except Exception:  # pragma: no cover — конфиг недоступен (изоляция парсера)
        limit = MAX_XLSX_UNCOMPRESSED_MB * 1024 * 1024

    from services.xlsx_safe import UnsafeZipError, assert_safe_zip

    try:
        assert_safe_zip(content, total_limit=limit)
    except UnsafeZipError as e:
        raise ValueError(f"Файл похож на архив-бомбу: {e}") from e
    except zipfile.BadZipFile as e:
        raise ValueError(f"Файл не является корректным XLSX (zip): {e}") from e


def open_safe_workbook(content: bytes):
    """Безопасное открытие пользовательского XLSX: бомба-чек + read_only.

    R44 (F2): все парсеры пользовательских файлов открывают книги только
    через эту точку:
      - пре-чек несжатого объёма (см. _assert_xlsx_size_safe);
      - read_only=True — lxml парсит лист потоком, ячейки не материализуются
        в объектную модель книги целиком (эксперимент R44: бомба 5.4 МБ →
        пик RSS +16 МБ вместо +1.5 ГБ);
      - data_only=True — значения формул вместо самих формул (как раньше).
    Read-only лист можно итерировать повторно (каждый iter_rows открывает
    парсер заново) — сценарий ExcelBook «прогрев шапки + основной парсинг»
    работает без переоткрытия книги.
    """
    _assert_xlsx_size_safe(content)
    # R58: реализация вынесена в services/xlsx_safe (единая точка лейнов);
    # здесь — семантика импорта: read_only + data_only.
    from services.xlsx_safe import open_safe_workbook as _open_safe

    return _open_safe(content, read_only=True, data_only=True)


class ExcelBook:
    """Аналог pd.ExcelFile: список листов + parse() с выбором шапки.

    R44 (F2): книга открывается в read_only (см. open_safe_workbook), а
    parse() читает лист ПОТОКОМ с ранним стопом на max_rows+1 строк —
    лимит проверяется до материализации, хвостовых пустых строк не копим.
    """

    def __init__(self, content: bytes):
        self._wb = open_safe_workbook(content)
        self.sheet_names = list(self._wb.sheetnames)

    def close(self) -> None:
        """Read-only книга держит файловый дескриптор — закрываем явным образом."""
        self._wb.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def parse(
        self,
        sheet_name=None,
        header: int | None = 0,
        nrows: int | None = None,
        max_rows: int | None = MAX_TABLE_ROWS,
    ) -> Table:
        ws = self._wb[sheet_name] if sheet_name is not None else self._wb[self.sheet_names[0]]

        # Потоковое чтение с сохранением семантики pandas read_excel:
        # полностью пустые строки В ХВОСТЕ отбрасываются, внутри — остаются.
        # pending_empty копит хвостовые пустые строки и «возвращается» в
        # список, если после них пришла непустая.
        rows: list = []
        pending_empty: list = []
        exceeded = False
        for r in ws.iter_rows(values_only=True):
            vals = list(r)
            if all(v is None for v in vals):
                pending_empty.append(vals)
                continue
            rows.extend(pending_empty)
            pending_empty = []
            rows.append(vals)
            if max_rows is not None and len(rows) > max_rows:
                exceeded = True
                break

        # R30 (С-2): потолок по ИСХОДНОМУ листу (до nrows-обрезки) — иначе
        # «прогревочный» вызов с nrows=30 (поиск шапки) пропускал бы гигантов.
        # R44 (F2): при раннем стопе полный размер листа неизвестен —
        # честно пишем «больше лимита».
        if exceeded:
            raise ValueError(
                f"На листе больше {max_rows} строк — превышен лимит {max_rows}. "
                "Разделите файл на части"
            )
        if nrows is not None:
            rows = rows[:nrows]
        if not rows:
            raise ValueError("Лист пуст")

        # прямоугольник
        width = max(len(r) for r in rows)
        rows = [r + [None] * (width - len(r)) for r in rows]

        if header is None:
            return Table(list(range(width)), rows)

        if header >= len(rows):
            raise ValueError("Строка шапки за пределами листа")

        columns = _mangle_columns(
            [c if c is not None else f"Unnamed: {i}" for i, c in enumerate(rows[header])]
        )
        return Table(columns, rows[header + 1 :])


def read_excel_table(
    content: bytes,
    sheet_name=None,
    header: int | None = 0,
    max_rows: int | None = MAX_TABLE_ROWS,
) -> Table:
    """XLSX -> Table одним вызовом (первый лист по умолчанию)."""
    with ExcelBook(content) as book:
        return book.parse(sheet_name=sheet_name, header=header, max_rows=max_rows)
