"""R44 (F2 ревью): zip-бомбы и неограниченная материализация XLSX в парсерах.

Замер на инцидент-фикстуре (до фикса): архив 4.46 МБ (проходит публичный
лимит 5 МБ) с несжатым sheet1.xml 622 МБ → ExcelBook.parse давал пик RSS
1.65 ГБ при mem_limit бэкенда 1536m — один анонимный запрос укладывал прод
(OOM-kill). Причина: load_workbook без read_only + лимит строк проверялся
ПОСЛЕ полной материализации листа.

Фикс: (а) пре-чек несжатого объёма по zip-централу до openpyxl;
(б) read_only=True; (в) ранний стоп на max_rows+1 строк.

Бомба-фикстура: запись ~600 МБ нулей в zip СТРИМОМ (по 8 МБ) — на диске
~600 КБ, в RSS не оседает; сборка занимает секунды.
"""

import io
import zipfile

import pytest
from openpyxl import Workbook

from parsers.tables import (
    MAX_XLSX_UNCOMPRESSED_MB,
    MAX_TABLE_ROWS,
    ExcelBook,
    _assert_xlsx_size_safe,
    open_safe_workbook,
    read_csv_table,
    read_excel_table,
)


def _xlsx_bytes(rows: int, cols: int = 2, pad_trailing_empty: int = 0) -> bytes:
    """Мини-книга: rows строк по cols колонок (+ пустые строки в хвосте)."""
    wb = Workbook()
    ws = wb.active
    for i in range(rows):
        ws.append([f"c{i}"] + [f"v{i}"] * (cols - 1))
    for _ in range(pad_trailing_empty):
        ws.append([None] * cols)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def zip_bomb() -> bytes:
    """Архив ~600 КБ, заявленный несжатый объём ~600 МБ (записи-нули).

    Пишем стримом (chunks по 8 МБ), чтобы не держать 600 МБ в RSS теста.
    """
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        with zf.open("xl/worksheets/sheet1.xml", "w") as f:
            chunk = b"0" * (8 * 1024 * 1024)
            for _ in range(75):  # ~600 МБ заявленного XML
                f.write(chunk)
    return bomb.getvalue()


class TestZipBombPreCheck:
    def test_bomb_rejected_before_openpyxl(self, zip_bomb):
        """Бомба отсекается по zip-централу, не доходя до парсера XML."""
        assert len(zip_bomb) < 5 * 1024 * 1024  # прошла бы лимит аплоада 5 МБ
        with pytest.raises(ValueError, match="несжатого объёма"):
            _assert_xlsx_size_safe(zip_bomb)

    def test_excel_book_rejects_bomb(self, zip_bomb):
        with pytest.raises(ValueError, match="бомбу|несжатого объёма"):
            ExcelBook(zip_bomb)

    def test_open_safe_workbook_rejects_bomb(self, zip_bomb):
        with pytest.raises(ValueError):
            open_safe_workbook(zip_bomb)

    def test_normal_file_passes_pre_check(self):
        _assert_xlsx_size_safe(_xlsx_bytes(10))  # не падает

    def test_not_a_zip_rejected_with_value_error(self):
        with pytest.raises(ValueError, match="корректным XLSX"):
            _assert_xlsx_size_safe(b"not a zip at all")

    def test_default_cap_is_512mb(self):
        assert MAX_XLSX_UNCOMPRESSED_MB == 512


class TestEarlyStop:
    def test_over_limit_raises_without_full_read(self):
        """Лимит срабатывает на max_rows+1 строке — хвост не читается.

        Генерировать книгу в 50 500 строк ради дефолтного лимита дорого
        (как и test_tables_row_limit.py проверяем малым max_rows: путь кода
        тот же — ранний стоп в цикле стрима).
        """
        with ExcelBook(_xlsx_bytes(3000)) as book:
            with pytest.raises(ValueError, match="превышен лимит 500"):
                book.parse(max_rows=500)

    def test_warmup_nrows_still_rejects_giants(self):
        """R30 (С-2): «прогревочный» вызов с nrows не пропускает гигантов."""
        with ExcelBook(_xlsx_bytes(8)) as book:
            with pytest.raises(ValueError, match="превышен лимит 3"):
                book.parse(max_rows=3, nrows=30, header=None)

    def test_read_excel_table_param(self):
        with pytest.raises(ValueError, match="превышен лимит 4"):
            read_excel_table(_xlsx_bytes(5), max_rows=4)

    def test_at_limit_ok(self):
        table = read_excel_table(_xlsx_bytes(5), max_rows=5, header=0)
        assert len(table) == 4

    def test_default_is_50k(self):
        assert MAX_TABLE_ROWS == 50_000


class TestReadOnlySemantics:
    """read_only + стрим: поведение читателей не должно измениться."""

    def test_trailing_empty_rows_trimmed(self):
        """Пустые строки в хвосте отбрасываются (как pandas read_excel)."""
        data = _xlsx_bytes(5, pad_trailing_empty=3)
        table = read_excel_table(data, header=0)
        assert len(table) == 4  # 5 строк - шапка; пустой хвост не в счёт

    def test_inner_empty_rows_kept(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["h1", "h2"])
        ws.append(["a", "b"])
        ws.append([None, None])  # пустая строка ВНУТРИ — остаётся
        ws.append(["c", "d"])
        buf = io.BytesIO()
        wb.save(buf)
        table = read_excel_table(buf.getvalue(), header=0)
        assert len(table) == 3
        rows = [r.values for _, r in table.iterrows()]
        assert rows[1] == [None, None]

    def test_repeated_parse_of_same_sheet(self):
        """ExcelBook.parse зовут повторно (поиск шапки + парсинг) — работает."""
        with ExcelBook(_xlsx_bytes(6)) as book:
            first = book.parse(header=0)
            second = book.parse(header=0)
        assert first.columns == second.columns
        assert len(first) == len(second) == 5

    def test_sheet_names_listed(self):
        with ExcelBook(_xlsx_bytes(3)) as book:
            assert book.sheet_names == ["Sheet"]

    def test_context_manager_closes(self):
        book = ExcelBook(_xlsx_bytes(3))
        book.close()  # явное закрытие read-only книги не падает


class TestCsvEarlyStop:
    def test_over_limit_raises(self):
        content = "\n".join(["a,b"] + [f"{i},{i}" for i in range(10)]).encode()
        with pytest.raises(ValueError, match="превышен лимит 5"):
            read_csv_table(content, max_rows=5)

    def test_at_limit_ok(self):
        content = "\n".join(["a,b"] + [f"{i},{i}" for i in range(4)]).encode()
        table = read_csv_table(content, max_rows=5)
        assert len(table) == 4

    def test_none_disables_limit(self):
        content = "\n".join(["a,b"] + [f"{i},{i}" for i in range(30)]).encode()
        table = read_csv_table(content, max_rows=None)
        assert len(table) == 30
