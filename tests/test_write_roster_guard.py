import importlib.util
from pathlib import Path

from openpyxl import Workbook


def _load_roster():
    path = Path(__file__).resolve().parents[1] / "scripts" / "write_roster_calendar.py"
    spec = importlib.util.spec_from_file_location("write_roster_calendar", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _nonempty(path: Path) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "時間割"
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", "2026-12-24", "木", 1, "生徒A", "算数", "対面", "四谷校"))
    book.save(path)


def test_timetable_data_rows_counts(tmp_path: Path) -> None:
    roster = _load_roster()
    empty = tmp_path / "empty.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "時間割"
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    book.save(empty)
    assert roster.timetable_data_rows(empty) == 0

    filled = tmp_path / "filled.xlsx"
    _nonempty(filled)
    assert roster.timetable_data_rows(filled) == 1
    assert roster.timetable_data_rows(tmp_path / "missing.xlsx") == 0
