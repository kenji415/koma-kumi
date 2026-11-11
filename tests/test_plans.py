from datetime import date
from pathlib import Path

from openpyxl import Workbook

from koma.model import Course, Role, Student, Survey, Teacher
from koma.plans import (
    calendar_url,
    is_plan_name,
    list_plans,
    next_plan_name,
    save_plan_as,
    timetable_for_plan,
)


def _survey():
    return Survey(
        course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6),
        students=[Student("生徒A", 1, ("四谷本部校",), {})],
        teachers=[Teacher("講師A", "講師", Role.EMPLOYEE, {})],
    )


def _write_timetable(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 1, "生徒A", "算数", "対面", "四谷本部校"))
    book.save(path)


def test_plan_name_rejects_traversal_and_underscore():
    assert is_plan_name("案5")
    assert not is_plan_name("_tmp")
    assert not is_plan_name("../案")
    assert not is_plan_name("a/b")
    assert not is_plan_name("")


def test_list_and_resolve_plans_need_timetable(tmp_path):
    root = tmp_path / "out"
    root.mkdir()
    _write_timetable(root / "時間割.xlsx")
    _write_timetable(root / "案1" / "時間割.xlsx")
    (root / "空フォルダ").mkdir()
    (root / "_hidden").mkdir()
    _write_timetable(root / "_hidden" / "時間割.xlsx")
    assert list_plans(root) == ["案1"]
    assert timetable_for_plan(root, "") == root / "時間割.xlsx"
    assert timetable_for_plan(root, "案1") == root / "案1" / "時間割.xlsx"
    assert timetable_for_plan(root, "案9") is None
    assert timetable_for_plan(root, "_hidden") is None


def test_save_plan_as_copies_and_numbers(tmp_path):
    root = tmp_path / "out"
    root.mkdir()
    _write_timetable(root / "時間割.xlsx")
    _write_timetable(root / "案1" / "時間割.xlsx")
    (root / "案1" / "カレンダー.html").write_text("<html></html>", encoding="utf-8")
    assert next_plan_name(root) == "案2"
    name = save_plan_as(root, _survey(), "案1")
    assert name == "案2"
    assert (root / "案2" / "時間割.xlsx").is_file()
    html = (root / "案2" / "カレンダー.html").read_text(encoding="utf-8")
    assert '"plan": "案2"' in html or '"plan":"案2"' in html
    assert calendar_url(name) == "/案2/カレンダー.html"
