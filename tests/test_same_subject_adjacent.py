from datetime import date

from koma.model import Lesson, Mode, Slot, StudentLimits
from koma.solve import same_subject_pairs, solve


def test_prefers_alternating_subjects_over_same_adjacent():
    day = date(2026, 12, 24)
    lessons = [
        Lesson("m1", "生徒A", "講師算", "算数", Mode.FACE, "四谷本部校", False),
        Lesson("m2", "生徒A", "講師算", "算数", Mode.FACE, "四谷本部校", False),
        Lesson("k1", "生徒A", "講師国", "国語", Mode.FACE, "四谷本部校", False),
        Lesson("k2", "生徒A", "講師国", "国語", Mode.FACE, "四谷本部校", False),
    ]
    slots = [Slot(day, period) for period in (1, 2, 3, 4)]
    result = solve(
        lessons,
        {lesson.id: slots for lesson in lessons},
        limits={
            "生徒A": StudentLimits(
                max_per_day=4,
                daily_hard=True,
                max_gap=0,
                allow_mixed_mode_day=True,
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 4
    pairs = same_subject_pairs(result.placements)
    assert pairs.get("生徒A", 0) == 0
