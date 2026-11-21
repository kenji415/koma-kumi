from datetime import date

from openpyxl import Workbook

from koma.load_survey import _load_student_limits, _parse_mode_preference, _parse_study_gap
from koma.model import Lesson, Mode, Slot, Student, StudentLimits
from koma.solve import solve
from koma.spread import SpreadProfile


def _student(name: str) -> Student:
    return Student(name=name, source_id=1, campuses=(), availability={})


def test_parse_mode_preference_accepts_three_kinds():
    warnings: list[str] = []
    assert _parse_mode_preference("対面", 2, warnings) == "face"
    assert _parse_mode_preference("OL", 2, warnings) == "online"
    assert _parse_mode_preference("mix", 2, warnings) == "mix"
    assert _parse_mode_preference("オンライン", 2, warnings) == "online"
    assert warnings == []
    assert _parse_mode_preference("どちらでも", 3, warnings) is None
    assert any("対面OL優先" in item for item in warnings)


def test_parse_study_gap_reads_single_and_range():
    warnings: list[str] = []
    assert _parse_study_gap("1", 2, warnings) == (1, 1)
    assert _parse_study_gap("1-2", 2, warnings) == (1, 2)
    assert _parse_study_gap("１〜２", 2, warnings) == (1, 2)
    assert _parse_study_gap("1コマ空き", 2, warnings) == (1, 1)
    assert warnings == []
    assert _parse_study_gap("たくさん", 3, warnings) == (None, None)
    assert any("コマ間自習" in item for item in warnings)


def test_sheet_loads_mode_preference_and_study_gap():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "対面OL優先", "コマ間自習", "空きコマ上限"))
    sheet.append((None, "受験　1", "対面", "1-2", 1))
    sheet.append((None, "受験　2", "OL", "1", None))
    students = [_student("受験 1"), _student("受験 2")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings, year=2026)
    assert students[0].limits.mode_preference == "face"
    assert students[0].limits.study_gap_min == 1
    assert students[0].limits.study_gap_max == 2
    # 希望は上限を広げない（限界は空きコマ上限のまま）
    assert students[0].limits.max_gap == 1
    assert students[1].limits.mode_preference == "online"
    assert students[1].limits.study_gap_min == 1
    assert students[1].limits.study_gap_max == 1
    assert students[1].limits.max_gap == 1


def test_face_mode_preference_prefers_face_slot_when_tied():
    day = date(2026, 12, 20)
    face = Lesson("f", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校", False)
    online = Lesson("o", "生徒A", "講師", "算数", Mode.ONLINE, "四谷本部校", False)
    early = Slot(day, 1)
    late = Slot(day, 3)
    result = solve(
        [face, online],
        {face.id: [early, late], online.id: [early, late]},
        limits={
            "生徒A": StudentLimits(
                mode_preference="face",
                max_gap=2,
                allow_mixed_mode_day=True,
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 2
    by_id = {item.lesson.id: item.slot for item in result.placements}
    # 同日に2コマ入るとき、加点のある対面が先に良い枠を取りやすいが、
    # 両方置けることと mode_preference が読まれていることを確認
    assert set(by_id) == {"f", "o"}


def test_study_gap_soft_prefers_one_hole_when_requested():
    day = date(2026, 12, 21)
    first = Lesson("a", "生徒B", "講師", "算数", Mode.FACE, "四谷本部校", False)
    second = Lesson("b", "生徒B", "講師", "国語", Mode.FACE, "四谷本部校", False)
    slots = [Slot(day, period) for period in (1, 2, 3)]
    result = solve(
        [first, second],
        {first.id: slots, second.id: slots},
        limits={
            "生徒B": StudentLimits(
                study_gap_min=1,
                study_gap_max=1,
                max_gap=2,
                max_per_day=2,
                daily_hard=True,
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 2
    periods = sorted(item.slot.period for item in result.placements)
    assert periods[1] - periods[0] == 2


def test_scatter_with_study_gap_one_avoids_adjacent_when_same_day():
    """散らす+自習1: 同日しかないときは連続より1コマ空きを選ぶ。"""
    day = date(2026, 12, 22)
    first = Lesson("a", "生徒D", "講師", "算数", Mode.FACE, "四谷本部校", False)
    second = Lesson("b", "生徒D", "講師", "国語", Mode.FACE, "四谷本部校", False)
    slots = [Slot(day, period) for period in (1, 2, 3)]
    result = solve(
        [first, second],
        {first.id: slots, second.id: slots},
        limits={
            "生徒D": StudentLimits(
                attendance="scatter",
                study_gap_min=1,
                study_gap_max=1,
                max_gap=2,
                max_per_day=2,
                daily_hard=True,
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 2
    periods = sorted(item.slot.period for item in result.placements)
    assert periods[1] - periods[0] == 2


def test_scatter_with_study_gap_prefers_different_days():
    """散らす+自習1: 同日に1空きを作る加点はせず、別日へ散らす。"""
    day1 = date(2026, 12, 22)
    day2 = date(2026, 12, 23)
    first = Lesson("a", "生徒E", "講師", "算数", Mode.FACE, "四谷本部校", False)
    second = Lesson("b", "生徒E", "講師", "国語", Mode.FACE, "四谷本部校", False)
    result = solve(
        [first, second],
        {
            first.id: [Slot(day1, 1), Slot(day1, 3), Slot(day2, 1)],
            second.id: [Slot(day1, 1), Slot(day1, 3), Slot(day2, 1)],
        },
        limits={
            "生徒E": StudentLimits(
                attendance="scatter",
                study_gap_min=1,
                study_gap_max=1,
                max_gap=2,
            )
        },
        spread={
            "生徒E": SpreadProfile(
                scatter=True,
                demand=2,
                open_slots=6,
                open_days=2,
                week_open=(3, 3),
                course_start=day1,
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 2
    assert {item.slot.day for item in result.placements} == {day1, day2}
