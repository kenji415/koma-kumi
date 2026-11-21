from datetime import date

from ortools.sat.python import cp_model

from koma.model import Lesson, Mode, Placement, Slot, StudentLimits
from koma.solve import (
    _ONLINE_PAIR_GAP,
    _gaps_within_limits,
    _limit_lesson_gaps,
    _pair_gap_limit,
)


def test_pair_gap_limit_face_vs_online():
    assert _pair_gap_limit(Mode.FACE, Mode.FACE, 1) == 1
    assert _pair_gap_limit(Mode.FACE, Mode.ONLINE, 1) == _ONLINE_PAIR_GAP
    assert _pair_gap_limit(Mode.ONLINE, Mode.ONLINE, 1) == _ONLINE_PAIR_GAP
    assert _pair_gap_limit(Mode.FACE, Mode.ONLINE, 6) == 6


def test_gaps_within_limits_allows_wide_online_hole():
    face = Lesson("f", "生徒A", "講師F", "国語", Mode.FACE, "四谷本部校", False)
    online = Lesson("o", "生徒A", "講師O", "算数", Mode.ONLINE, "四谷本部校", False)
    # 1限対面と7限OL → あいだ5コマ空き。対面上限1でもOLペアは可
    assert _gaps_within_limits([(face, 1), (online, 7)], max_gap=1) is True
    # 対面同士で3コマ空きは不可
    face2 = Lesson("f2", "生徒A", "講師G", "理科", Mode.FACE, "四谷本部校", False)
    assert _gaps_within_limits([(face, 1), (face2, 5)], max_gap=1) is False


def test_limit_lesson_gaps_mode_aware_adds_constraints_without_error():
    day = date(2026, 7, 21)
    model = cp_model.CpModel()
    face = Lesson("f", "生徒A", "講師F", "国語", Mode.FACE, "四谷本部校", False)
    online = Lesson("o", "生徒A", "講師O", "算数", Mode.ONLINE, "四谷本部校", False)
    items = [
        (model.new_bool_var("f"), face, Slot(day, 1)),
        (model.new_bool_var("o"), online, Slot(day, 7)),
        (
            model.new_bool_var("f2"),
            Lesson("f2", "生徒A", "講師G", "理科", Mode.FACE, "四谷本部校", False),
            Slot(day, 5),
        ),
    ]
    _limit_lesson_gaps(model, items, [], {day}, max_gap=1, mode_aware=True)
    # 制約が乗ることだけ確認（OR-Tools native solve は環境依存のため呼ばない）
    assert model.Proto().constraints