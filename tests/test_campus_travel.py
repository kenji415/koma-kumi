from datetime import date

from koma.model import CampusDuty, Lesson, Mode, Placement, Role, Slot, StudentLimits, Teacher
from koma.solve import align_online_campus_with_face_day, scatter_leftover_subjects, solve
from koma.spread import SpreadProfile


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


def test_slide_teacher_blocks_does_not_create_student_campus_travel_clash():
    """講師ブロックの後ろずらしで、生徒の別校舎対面が連コマになってはいけない。"""
    from koma.solve import slide_teacher_blocks

    day = date(2026, 12, 31)
    yoshioka = Lesson(
        id="石綿|吉岡|算数|face|0",
        student="石綿 寛輝",
        teacher="吉岡 英慈",
        subject="算数",
        mode=Mode.FACE,
        campus="四谷校",
    )
    katsuyama = Lesson(
        id="石綿|勝山|理科|face|0",
        student="石綿 寛輝",
        teacher="勝山 利信",
        subject="理科",
        mode=Mode.FACE,
        campus="代々木校",
    )
    placements = [
        Placement(yoshioka, Slot(day, 2)),
        Placement(katsuyama, Slot(day, 4)),
    ]
    candidates = {
        yoshioka.id: [Slot(day, period) for period in range(2, 9)],
        katsuyama.id: [Slot(day, 4)],
    }
    moved = slide_teacher_blocks(placements, candidates)
    by_period = {item.slot.period: item.lesson.campus for item in moved}
    periods = sorted(by_period)
    for left, right in zip(periods, periods[1:]):
        if right - left == 1:
            assert by_period[left] == by_period[right]


def test_prefers_packing_same_campus_on_one_day():
    """同じ校舎なら日を分けず、1日に寄せる（校舎デー）。"""
    day = date(2026, 12, 25)
    day2 = date(2026, 12, 26)
    a = _face("吉野 真治", "生徒A", "御茶ノ水校", 0)
    b = _face("吉野 真治", "生徒B", "御茶ノ水校", 1)
    c = _face("吉野 真治", "生徒C", "御茶ノ水校", 2)
    result = solve(
        [a, b, c],
        {
            a.id: [Slot(day, 2), Slot(day2, 2)],
            b.id: [Slot(day, 4), Slot(day2, 4)],
            c.id: [Slot(day, 6), Slot(day2, 6)],
        },
        time_limit_seconds=8,
        seed=1,
    )
    assert result.status_name in {"OPTIMAL", "FEASIBLE"}
    assert result.placed_count == 3
    days = {item.slot.day for item in result.placements}
    assert len(days) == 1


def test_high_campus_pack_scale_packs_same_campus_day():
    """campus_pack_scale を上げても同校舎は1日に寄せる（吉野寄せ経路）。"""
    day = date(2026, 12, 25)
    day2 = date(2026, 12, 26)
    a = _face("吉野 真治", "生徒A", "御茶ノ水校", 0)
    b = _face("吉野 真治", "生徒B", "御茶ノ水校", 1)
    c = _face("吉野 真治", "生徒C", "御茶ノ水校", 2)
    result = solve(
        [a, b, c],
        {
            a.id: [Slot(day, 2), Slot(day2, 2)],
            b.id: [Slot(day, 4), Slot(day2, 4)],
            c.id: [Slot(day, 6), Slot(day2, 6)],
        },
        time_limit_seconds=8,
        seed=1,
        campus_pack_scale=4.0,
    )
    assert result.status_name in {"OPTIMAL", "FEASIBLE"}
    assert result.placed_count == 3
    assert len({item.slot.day for item in result.placements}) == 1


def test_high_campus_pack_scale_splits_different_campuses_by_day():
    """scale が大きいと、移動日より校舎ごとの日分けを優先する。"""
    day = date(2026, 12, 25)
    day2 = date(2026, 12, 26)
    ocha = _face("吉野 真治", "生徒A", "御茶ノ水校", 0)
    yotsuya = _face("吉野 真治", "生徒B", "四谷校", 1)
    result = solve(
        [ocha, yotsuya],
        {
            ocha.id: [Slot(day, 2), Slot(day2, 2)],
            yotsuya.id: [Slot(day, 4), Slot(day2, 4)],
        },
        time_limit_seconds=8,
        seed=1,
        campus_pack_scale=4.0,
    )
    assert result.placed_count == 2
    assert result.placements[0].slot.day != result.placements[1].slot.day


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


def test_scatter_does_not_put_teacher_beside_other_campus():
    """余り散らしで、講師の別校舎対面が隣コマに寄らない。"""
    day = date(2026, 12, 25)
    day2 = date(2026, 12, 26)
    # 生徒A: 同日に算数2コマ（余り）+ 別日に国語。散らすと算数1つを day の4限へ寄せたくなる。
    a_math0 = _face("吉野 真治", "生徒A", "御茶ノ水校", 0)
    a_math1 = _face("吉野 真治", "生徒A", "御茶ノ水校", 1)
    a_kokugo = _face("別講師", "生徒A", "御茶ノ水校", 2)
    # 吉野は day の3限が四谷。4限に御茶ノ水が来ると隣コマ移動になる。
    yoshino_yotsuya = _face("吉野 真治", "生徒B", "四谷校", 3)
    placed = [
        Placement(a_math0, Slot(day2, 1)),
        Placement(a_math1, Slot(day2, 2)),
        Placement(a_kokugo, Slot(day, 1)),
        Placement(yoshino_yotsuya, Slot(day, 3)),
    ]
    candidates = {
        a_math0.id: [Slot(day2, 1), Slot(day, 4)],
        a_math1.id: [Slot(day2, 2), Slot(day, 4)],
        a_kokugo.id: [Slot(day, 1)],
        yoshino_yotsuya.id: [Slot(day, 3)],
    }
    cluster = SpreadProfile(
        scatter=False,
        demand=3,
        open_slots=20,
        open_days=10,
        week_open=(20,),
        course_start=day,
        pack=False,
    )
    scattered = scatter_leftover_subjects(
        placed,
        candidates,
        spread={"生徒A": cluster},
        limits={"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)},
    )
    by_period = {
        item.slot.period: item
        for item in scattered
        if item.lesson.teacher == "吉野 真治" and item.slot.day == day
    }
    if 3 in by_period and 4 in by_period:
        assert by_period[3].lesson.campus == by_period[4].lesson.campus
    # 余り散らし自体は動いてよいが、吉野の隣コマ異校舎は禁止
    for item in scattered:
        if item.lesson.teacher != "吉野 真治" or item.slot.day != day:
            continue
        for other in scattered:
            if other is item or other.lesson.teacher != "吉野 真治" or other.slot.day != day:
                continue
            if abs(other.slot.period - item.slot.period) != 1:
                continue
            assert item.lesson.campus == other.lesson.campus
