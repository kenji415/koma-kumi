from datetime import date

from ortools.sat.python import cp_model

from koma.model import Lesson, Mode, Placement, Slot
from koma.solve import _face_online_adjacent_soft_terms
from koma.spread import SpreadProfile


def _profile(*, scatter: bool, demand: int = 2, open_slots: int = 20) -> SpreadProfile:
    return SpreadProfile(
        scatter=scatter,
        demand=demand,
        open_slots=open_slots,
        open_days=10 if scatter else 2,
        week_open=(open_slots,),
        course_start=date(2026, 7, 21),
        pack=False,
    )


def _adjacent_face_online_chosen(model: cp_model.CpModel):
    day = date(2026, 7, 21)
    face = Lesson("f", "生徒A", "講師F", "国語", Mode.FACE, "四谷本部校", False)
    online = Lesson("o", "生徒A", "講師O", "算数", Mode.ONLINE, "四谷本部校", False)
    face_var = model.new_bool_var("face")
    online_var = model.new_bool_var("online")
    chosen = {
        (face.id, Slot(day, 1)): face_var,
        (online.id, Slot(day, 2)): online_var,
    }
    lesson_by_id = {face.id: face, online.id: online}
    return chosen, lesson_by_id, face_var, online_var


def test_soft_terms_penalize_adjacent_when_student_has_room():
    model = cp_model.CpModel()
    chosen, lesson_by_id, _face_var, _online_var = _adjacent_face_online_chosen(model)
    terms = _face_online_adjacent_soft_terms(
        model, chosen, lesson_by_id, [], spread={}
    )
    assert terms  # 減点項が付く


def test_soft_terms_skip_tight_non_scatter_students():
    model = cp_model.CpModel()
    chosen, lesson_by_id, _face_var, _online_var = _adjacent_face_online_chosen(model)
    terms = _face_online_adjacent_soft_terms(
        model,
        chosen,
        lesson_by_id,
        [],
        spread={"生徒A": _profile(scatter=False, demand=8, open_slots=4)},
    )
    assert terms == []


def test_soft_terms_apply_for_scatter_students():
    model = cp_model.CpModel()
    chosen, lesson_by_id, _face_var, _online_var = _adjacent_face_online_chosen(model)
    terms = _face_online_adjacent_soft_terms(
        model,
        chosen,
        lesson_by_id,
        [],
        spread={"生徒A": _profile(scatter=True)},
    )
    assert terms


def test_fixed_adjacent_face_online_is_constant_penalty_when_roomy():
    day = date(2026, 7, 21)
    face = Placement(
        Lesson("f", "生徒A", "講師F", "国語", Mode.FACE, "四谷本部校", False),
        Slot(day, 1),
    )
    online = Placement(
        Lesson("o", "生徒A", "講師O", "算数", Mode.ONLINE, "四谷本部校", False),
        Slot(day, 2),
    )
    model = cp_model.CpModel()
    terms = _face_online_adjacent_soft_terms(
        model, {}, {}, [face, online], spread={}
    )
    assert terms == [-10]
