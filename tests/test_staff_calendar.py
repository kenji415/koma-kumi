from datetime import date, timedelta

from koma.model import Lesson, Mode, Slot
from koma.staff_calendar import course_days, max_work_streak, solve_staff_calendar


def _days(start: date, count: int) -> list[date]:
    return [start + timedelta(days=offset) for offset in range(count)]


def _lesson(teacher: str, index: int, student: str = "生徒") -> Lesson:
    return Lesson(
        id=f"{student}|{teacher}|算数|face|{index}",
        student=student,
        teacher=teacher,
        subject="算数",
        mode=Mode.FACE,
        campus="四谷本部校",
    )


def test_six_day_streak_is_feasible_and_a_seventh_day_is_not():
    days = _days(date(2026, 7, 21), 14)
    result = solve_staff_calendar(days, ["常勤A"], holiday_count=2, max_consecutive=6)
    assert result.status_name == "OPTIMAL"
    holidays = set(result.holidays["常勤A"])
    assert len(holidays) == 2
    assert max_work_streak(days, holidays) <= 6


def test_no_holiday_in_seven_days_is_infeasible():
    days = _days(date(2026, 7, 21), 7)
    result = solve_staff_calendar(days, ["常勤A"], holiday_count=0, max_consecutive=6)
    assert result.status_name == "INFEASIBLE"


def test_group_day_cannot_be_a_holiday():
    days = _days(date(2026, 7, 21), 8)
    group = days[0]
    result = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=1,
        group_days={"常勤A": {group}},
        max_consecutive=6,
    )
    assert result.status_name == "OPTIMAL"
    assert group not in result.holidays["常勤A"]


def test_individual_lesson_is_not_placed_on_a_holiday():
    days = _days(date(2026, 7, 21), 3)
    lesson = _lesson("常勤A", 0)
    candidates = {
        lesson.id: [Slot(day, 1) for day in days]
    }
    result = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=1,
        lessons=[lesson],
        candidates=candidates,
        max_consecutive=2,
    )
    assert result.placed_count == 1
    placed_day = result.placements[0].slot.day
    assert placed_day not in result.holidays["常勤A"]


def test_course_days_include_both_ends():
    days = course_days(date(2026, 7, 21), date(2026, 7, 23))
    assert days == [date(2026, 7, 21), date(2026, 7, 22), date(2026, 7, 23)]


def test_regular_weekday_before_the_course_breaks_a_seven_day_streak():
    days = _days(date(2026, 7, 21), 6)
    ignored = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=0,
        max_consecutive=6,
        regular_weekdays={"常勤A": set()},
    )
    assert ignored.status_name == "OPTIMAL"
    blocked = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=0,
        max_consecutive=6,
        regular_weekdays={"常勤A": {1}},
    )
    assert blocked.status_name == "INFEASIBLE"
    opened = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=0,
        max_consecutive=6,
        regular_weekdays={"常勤A": {0}},
    )
    assert opened.status_name == "OPTIMAL"
    assert opened.holidays["常勤A"] == []


def test_designated_holiday_is_forced_inside_the_course():
    days = _days(date(2026, 7, 21), 14)
    target = days[3]
    result = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=2,
        max_consecutive=6,
        designated_holidays={"常勤A": {target}},
    )
    assert result.status_name == "OPTIMAL"
    assert target in result.holidays["常勤A"]
    assert max_work_streak(days, set(result.holidays["常勤A"])) <= 6


def test_designated_holiday_yields_to_a_group_day():
    days = _days(date(2026, 7, 21), 14)
    target = days[0]
    result = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=2,
        max_consecutive=6,
        group_days={"常勤A": {target}},
        designated_holidays={"常勤A": {target}},
    )
    assert result.status_name == "OPTIMAL"
    assert target not in result.holidays["常勤A"]


def test_designated_holidays_can_exceed_the_default_count():
    days = _days(date(2026, 7, 21), 14)
    forced = {days[1], days[3], days[5], days[8]}
    result = solve_staff_calendar(
        days,
        ["常勤A"],
        holiday_count=2,
        max_consecutive=6,
        designated_holidays={"常勤A": forced},
    )
    assert result.status_name == "OPTIMAL"
    assert set(result.holidays["常勤A"]) == forced
