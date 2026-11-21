from datetime import date

from koma.load_survey import _parse_preferred_consecutive
from koma.model import Lesson, Mode, PreferredConsecutive, Slot, StudentLimits
from koma.solve import solve


def test_parse_preferred_consecutive_groups_by_campus():
    warnings: list[str] = []
    groups = _parse_preferred_consecutive(
        "国語　四谷本部校,算数 四谷本部校、理科 代々木校,社会 代々木校",
        3,
        warnings,
    )
    assert groups == (
        PreferredConsecutive("代々木校", frozenset({"理科", "社会"})),
        PreferredConsecutive("四谷本部校", frozenset({"国語", "算数"})),
    )
    assert warnings == []


def test_parse_preferred_consecutive_warns_unknown_and_singleton():
    warnings: list[str] = []
    groups = _parse_preferred_consecutive("音楽 四谷本部校,国語 四谷本部校", 5, warnings)
    assert groups == ()
    assert any("科目名として読んでいません" in item for item in warnings)
    assert any("科目が1つだけ" in item for item in warnings)


def test_parse_preferred_consecutive_without_campus():
    warnings: list[str] = []
    groups = _parse_preferred_consecutive("算数,国語", 4, warnings)
    assert groups == (PreferredConsecutive("", frozenset({"算数", "国語"})),)
    assert warnings == []


def test_solve_prefers_named_subject_pair_at_campus():
    day = date(2026, 12, 24)
    lessons = [
        Lesson("m1", "生徒A", "講師算", "算数", Mode.FACE, "四谷本部校", False),
        Lesson("k1", "生徒A", "講師国", "国語", Mode.FACE, "四谷本部校", False),
    ]
    slots = [Slot(day, period) for period in (1, 2)]
    result = solve(
        lessons,
        {lesson.id: slots for lesson in lessons},
        limits={
            "生徒A": StudentLimits(
                max_per_day=2,
                daily_hard=True,
                max_gap=0,
                allow_mixed_mode_day=True,
                preferred_consecutive=(
                    PreferredConsecutive("四谷本部校", frozenset({"算数", "国語"})),
                ),
            )
        },
        gap_weight=0,
    )
    assert result.placed_count == 2
    by_period = {item.slot.period: item.lesson.subject for item in result.placements}
    assert set(by_period) == {1, 2}
    assert by_period[1] != by_period[2]
    assert {by_period[1], by_period[2]} == {"算数", "国語"}
