from datetime import date

from koma.model import Lesson, Mode, Slot, StudentLimits
from koma.solve import ABSOLUTE_MAX_PER_DAY, solve


def test_relax_still_caps_daily_at_four():
    day = date(2026, 12, 24)
    lessons = [
        Lesson(f"L{index}", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校", False)
        for index in range(6)
    ]
    slots = [Slot(day, period) for period in range(1, 9)]
    result = solve(
        lessons,
        {lesson.id: slots for lesson in lessons},
        limits={
            "生徒A": StudentLimits(
                max_per_day=2,
                daily_hard=False,
                max_gap=6,
            )
        },
        relax=True,
        gap_weight=0,
    )
    assert result.placed_count == ABSOLUTE_MAX_PER_DAY
    assert ABSOLUTE_MAX_PER_DAY == 4


def test_hard_daily_over_four_is_honored():
    day = date(2026, 12, 24)
    lessons = [
        Lesson(f"L{index}", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校", False)
        for index in range(6)
    ]
    slots = [Slot(day, period) for period in range(1, 9)]
    result = solve(
        lessons,
        {lesson.id: slots for lesson in lessons},
        limits={
            "生徒A": StudentLimits(
                max_per_day=6,
                daily_hard=True,
                max_gap=6,
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 6
