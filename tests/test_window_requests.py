from datetime import date

from openpyxl import Workbook

from koma.load_survey import _load_student_limits, _window_requests
from koma.model import Lesson, Mode, Slot, Student, StudentLimits, WindowRequest
from koma.solve import solve


def _student(name: str) -> Student:
    return Student(name=name, source_id=1, campuses=(), availability={})


def test_window_parser_reads_multiple_specs_and_year_wrap():
    warnings: list[str] = []
    hard = _window_requests(
        "12/25-12/31 3コマ 算数,12/31-1/3 1コマ 対面 代々木校 国語 2コマ算数 OL",
        2,
        warnings,
        year=2026,
        required=True,
    )
    assert warnings == []
    assert len(hard) == 3
    assert hard[0] == WindowRequest(
        start=date(2026, 12, 25),
        end=date(2026, 12, 31),
        count=3,
        required=True,
        subject="算数",
    )
    assert hard[1] == WindowRequest(
        start=date(2026, 12, 31),
        end=date(2027, 1, 3),
        count=1,
        required=True,
        subject="国語",
        mode=Mode.FACE,
        campus="代々木校",
    )
    assert hard[2] == WindowRequest(
        start=date(2026, 12, 31),
        end=date(2027, 1, 3),
        count=2,
        required=True,
        subject="算数",
        mode=Mode.ONLINE,
    )


def test_window_attrs_order_can_vary():
    warnings: list[str] = []
    items = _window_requests(
        "12/25-12/28 2コマ 代々木校 OL 算数",
        2,
        warnings,
        year=2026,
        required=False,
    )
    assert warnings == []
    assert items[0].subject == "算数"
    assert items[0].mode == Mode.ONLINE
    assert items[0].campus == "代々木校"
    assert items[0].required is False


def test_sheet_loads_must_and_soft_windows():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "必ず入れる期間", "出来れば入れる期間"))
    sheet.append((None, "受験　1", "12/25-12/31 2コマ 算数", "1/2-1/5 1コマ 国語"))
    students = [_student("受験 1")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings, year=2026)
    windows = students[0].limits.window_requests
    assert len(windows) == 2
    assert windows[0].required is True and windows[0].subject == "算数"
    assert windows[1].required is False and windows[1].subject == "国語"


def test_required_window_forces_lessons_inside_range():
    early = Slot(date(2026, 12, 20), 1)
    late1 = Slot(date(2026, 12, 27), 1)
    late2 = Slot(date(2026, 12, 27), 2)
    lessons = [
        Lesson(f"id{index}", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校", False)
        for index in range(2)
    ]
    result = solve(
        lessons,
        {
            lessons[0].id: [early, late1],
            lessons[1].id: [early, late2],
        },
        limits={
            "生徒A": StudentLimits(
                window_requests=(
                    WindowRequest(
                        start=date(2026, 12, 25),
                        end=date(2026, 12, 31),
                        count=2,
                        required=True,
                        subject="算数",
                    ),
                )
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 2
    assert {item.slot.day for item in result.placements} == {date(2026, 12, 27)}
