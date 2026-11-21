from datetime import date

from openpyxl import Workbook

from koma.load_survey import _load_student_limits, _parse_steady_period
from koma.model import Lesson, Mode, Slot, Student, StudentLimits
from koma.solve import solve


def _student(name: str) -> Student:
    return Student(name=name, source_id=1, campuses=(), availability={})


def test_parse_steady_period_reads_ranges():
    warnings: list[str] = []
    assert _parse_steady_period("1-8", 2, warnings) == (1, 8)
    assert _parse_steady_period("2-5", 2, warnings) == (2, 5)
    assert _parse_steady_period("２〜５限", 2, warnings) == (2, 5)
    assert _parse_steady_period("3", 2, warnings) == (3, 3)
    assert warnings == []
    assert _parse_steady_period("午前", 3, warnings) == (None, None)
    assert any("時間帯一定" in item for item in warnings)


def test_sheet_loads_steady_period():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "時間帯一定"))
    sheet.append((None, "受験　1", "2-5"))
    students = [_student("受験 1")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings, year=2026)
    assert students[0].limits.steady_period_min == 2
    assert students[0].limits.steady_period_max == 5


def test_steady_period_prefers_aligned_slots():
    days = [date(2026, 12, 20), date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)]
    lessons = [
        Lesson(f"L{index}", "生徒C", "講師", "算数", Mode.FACE, "四谷本部校", False)
        for index in range(4)
    ]
    # 各コマとも 1〜8 限どれでも可
    candidates = {
        lesson.id: [Slot(day, period) for day in days for period in range(1, 9)]
        for lesson in lessons
    }
    result = solve(
        lessons,
        candidates,
        limits={
            "生徒C": StudentLimits(
                steady_period_min=1,
                steady_period_max=8,
                max_per_day=1,
                daily_hard=True,
                max_gap=6,
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 4
    periods = [item.slot.period for item in result.placements]
    # ばらけるより同じ時限に寄る
    assert max(periods) - min(periods) <= 2
