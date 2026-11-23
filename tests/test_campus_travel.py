from datetime import date

from koma.model import CampusDuty, Lesson, Mode, Placement, Role, Slot, Teacher
from koma.solve import align_online_campus_with_face_day, solve


def _face(teacher: str, student: str, campus: str, index: int) -> Lesson:
    return Lesson(
        id=f"{student}|{teacher}|算数|face|{index}",
        student=student,
        teacher=teacher,
        subject="算数",
        mode=Mode.FACE,
        campus=campus,
    )


def test_teacher_cannot_take_adjacent_face_at_different_campuses():
    day = date(2026, 12, 25)
    left = _face("吉野 真治", "生徒A", "四谷本部校", 0)
    right = _face("吉野 真治", "生徒B", "御茶ノ水校", 1)
    result = solve(
        [left, right],
        {
            left.id: [Slot(day, 5)],
            right.id: [Slot(day, 6)],
        },
        time_limit_seconds=5,
        seed=1,
    )
    assert result.status_name in {"OPTIMAL", "FEASIBLE"}
    assert result.placed_count <= 1


def test_teacher_can_move_once_with_a_gap():
    day = date(2026, 12, 25)
    left = _face("吉野 真治", "生徒A", "四谷本部校", 0)
    right = _face("吉野 真治", "生徒B", "御茶ノ水校", 1)
    result = solve(
        [left, right],
        {
            left.id: [Slot(day, 4)],
            right.id: [Slot(day, 6)],
        },
        time_limit_seconds=5,
        seed=1,
    )
    assert result.status_name in {"OPTIMAL", "FEASIBLE"}
    assert result.placed_count == 2


def test_teacher_cannot_return_to_first_campus_same_day():
    day = date(2026, 12, 30)
    first = _face("吉野 真治", "生徒A", "四谷本部校", 0)
    middle = _face("吉野 真治", "生徒B", "御茶ノ水校", 1)
    back = _face("吉野 真治", "生徒C", "四谷本部校", 2)
    result = solve(
        [first, middle, back],
        {
            first.id: [Slot(day, 4)],
            middle.id: [Slot(day, 6)],
            back.id: [Slot(day, 8)],
        },
        time_limit_seconds=5,
        seed=1,
    )
    assert result.status_name in {"OPTIMAL", "FEASIBLE"}
    assert result.placed_count <= 2


def test_fixed_adjacent_different_campus_blocks_new_lesson():
    day = date(2026, 12, 25)
    held = Placement(
        _face("吉野 真治", "生徒A", "四谷本部校", 0),
        Slot(day, 5),
    )
    newbie = _face("吉野 真治", "生徒B", "御茶ノ水校", 1)
    result = solve(
        [newbie],
        {newbie.id: [Slot(day, 6)]},
        fixed=[held],
        time_limit_seconds=5,
        seed=1,
    )
    assert result.placed_count == 0


def test_face_then_online_at_other_campus_needs_a_gap():
    """対面の直後に別校舎OLは移動不可。OLを挟んでも隣コマなら禁止。"""
    day = date(2026, 12, 29)
    face = _face("吉野 真治", "生徒A", "四谷本部校", 0)
    online = Lesson(
        id="生徒B|吉野 真治|算数|online|1",
        student="生徒B",
        teacher="吉野 真治",
        subject="算数",
        mode=Mode.ONLINE,
        campus="御茶ノ水校",
    )
    blocked = solve(
        [face, online],
        {face.id: [Slot(day, 5)], online.id: [Slot(day, 6)]},
        time_limit_seconds=5,
        seed=1,
    )
    assert blocked.placed_count <= 1
    ok = solve(
        [face, online],
        {face.id: [Slot(day, 4)], online.id: [Slot(day, 6)]},
        time_limit_seconds=5,
        seed=1,
    )
    assert ok.placed_count == 2


def test_align_online_campus_matches_same_day_face():
    day = date(2026, 12, 29)
    face = Placement(_face("吉野 真治", "生徒A", "四谷本部校", 0), Slot(day, 4))
    online = Placement(
        Lesson(
            id="生徒B|吉野 真治|算数|online|1",
            student="生徒B",
            teacher="吉野 真治",
            subject="算数",
            mode=Mode.ONLINE,
            campus="御茶ノ水校",
        ),
        Slot(day, 2),
    )
    teacher = Teacher(
        "吉野 真治",
        "吉野",
        Role.EMPLOYEE,
        {
            "四谷本部校": CampusDuty("四谷本部校", can_unlock=True),
            "御茶ノ水校": CampusDuty("御茶ノ水校", can_unlock=True),
        },
    )
    aligned = align_online_campus_with_face_day(
        [online, face],
        teachers={teacher.name: teacher},
    )
    assert aligned[0].lesson.campus == "四谷本部校"
    assert aligned[1].lesson.campus == "四谷本部校"
