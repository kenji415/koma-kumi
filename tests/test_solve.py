from datetime import date, timedelta

from koma.model import (
    Contract,
    FaceStatus,
    GroupSession,
    Lesson,
    Mode,
    MustPlacement,
    Placement,
    Role,
    Slot,
    Student,
    StudentLimits,
    Teacher,
)
from koma.solve import (
    close_excess_gaps,
    employee_gap_settings,
    exclude_busy,
    feasible_slots,
    group_holds,
    mix_adjacent_subjects,
    same_subject_pairs,
    pull_teacher_holes,
    scatter_leftover_subjects,
    slide_teacher_blocks,
    solve,
)
from koma.spread import SpreadProfile, build_spread_profiles


def _lesson(mode: Mode, index: int = 0, student: str = "生徒A") -> Lesson:
    return Lesson(
        id=f"{student}|算数|{mode.value}|{index}",
        student=student,
        teacher="宮下　善紀",
        subject="算数",
        mode=mode,
        campus="四谷本部校",
    )


def _student(codes: dict[Slot, int], name: str = "生徒A") -> Student:
    return Student(name=name, source_id=1, campuses=("四谷本部校",), availability=codes)


def test_one_teacher_cannot_take_two_lessons_at_once():
    slot = Slot(date(2026, 7, 21), 1)
    first = _lesson(Mode.FACE, 0, "生徒A")
    second = _lesson(Mode.FACE, 0, "生徒B")
    students = {
        "生徒A": _student({slot: 1}, "生徒A"),
        "生徒B": _student({slot: 1}, "生徒B"),
    }
    teacher = {slot: 1}
    candidates = {
        lesson.id: feasible_slots(lesson, students[lesson.student], teacher, [slot])
        for lesson in (first, second)
    }
    result = solve([first, second], candidates)
    assert result.status_name == "OPTIMAL"
    assert result.placed_count == 1
    assert len(result.unplaced) == 1


def test_same_subject_at_most_two_per_day():
    """同一科目は1日2コマまで。3枠あっても2まで。"""
    day = date(2026, 7, 21)
    slots = [Slot(day, 1), Slot(day, 2), Slot(day, 3)]
    lessons = [
        Lesson(f"A|算数|{index}", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校")
        for index in range(3)
    ]
    candidates = {lesson.id: slots for lesson in lessons}
    result = solve(lessons, candidates, gap_weight=0)
    assert result.placed_count == 2
    assert all(item.lesson.subject == "算数" for item in result.placements)
    assert {item.slot.period for item in result.placements} <= {1, 2, 3}


def test_subject_cover_prefers_one_each_student_over_two_for_one():
    day = date(2026, 7, 21)
    slots = [Slot(day, 1), Slot(day, 2)]
    a0 = Lesson("A|算数|0", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校")
    a1 = Lesson("A|算数|1", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校")
    b0 = Lesson("B|国語|0", "生徒B", "講師", "国語", Mode.FACE, "四谷本部校")
    candidates = {lesson.id: slots for lesson in (a0, a1, b0)}
    result = solve([a0, a1, b0], candidates, gap_weight=0)
    placed = {(item.lesson.student, item.lesson.subject) for item in result.placements}
    assert result.placed_count == 2
    assert placed == {("生徒A", "算数"), ("生徒B", "国語")}


def test_subject_cover_prefers_two_subjects_for_same_student():
    day = date(2026, 7, 21)
    slots = [Slot(day, 1), Slot(day, 2)]
    sansu0 = Lesson("A|算数|0", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校")
    sansu1 = Lesson("A|算数|1", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校")
    kokugo = Lesson("A|国語|0", "生徒A", "講師", "国語", Mode.FACE, "四谷本部校")
    result = solve(
        [sansu0, sansu1, kokugo],
        {lesson.id: slots for lesson in (sansu0, sansu1, kokugo)},
        gap_weight=0,
    )
    subjects = {item.lesson.subject for item in result.placements}
    assert result.placed_count == 2
    assert subjects == {"算数", "国語"}


def test_student_cover_prefers_one_each_over_filling_one_student():
    """枠が足りないとき、片方満杯より両生徒に1コマずつ。"""
    day = date(2026, 7, 21)
    slots = [Slot(day, 1), Slot(day, 2)]
    rich = [
        Lesson(f"A|算数|{index}", "生徒A", "講師", "算数", Mode.FACE, "四谷本部校")
        for index in range(4)
    ]
    poor = Lesson("B|国語|0", "生徒B", "講師", "国語", Mode.FACE, "四谷本部校")
    lessons = [*rich, poor]
    result = solve(lessons, {lesson.id: slots for lesson in lessons}, gap_weight=0)
    students = {item.lesson.student for item in result.placements}
    assert result.placed_count == 2
    assert students == {"生徒A", "生徒B"}


def test_online_only_slot_rejects_face_and_accepts_online():
    face_slot = Slot(date(2026, 7, 21), 1)
    online_slot = Slot(date(2026, 7, 21), 2)
    availability = {face_slot: 1, online_slot: 2}
    teacher = {face_slot: 1, online_slot: 1}
    face = _lesson(Mode.FACE, 0)
    online = _lesson(Mode.ONLINE, 0)
    student = _student(availability)
    horizon = [face_slot, online_slot]
    candidates = {
        face.id: feasible_slots(face, student, teacher, horizon),
        online.id: feasible_slots(online, student, teacher, horizon),
    }
    assert candidates[face.id] == [face_slot]
    assert candidates[online.id] == [face_slot, online_slot]
    result = solve([face, online], candidates)
    placed = {item.lesson.mode: item.slot for item in result.placements}
    assert placed[Mode.FACE] == face_slot
    assert placed[Mode.ONLINE] == online_slot


def test_group_slot_is_not_available_for_individual():
    blocked = Slot(date(2026, 7, 21), 1)
    open_slot = Slot(date(2026, 7, 21), 2)
    lesson = _lesson(Mode.FACE)
    student = _student({blocked: 1, open_slot: 1})
    teacher = {blocked: 1, open_slot: 1}
    candidates = feasible_slots(lesson, student, teacher, [blocked, open_slot], {blocked})
    assert candidates == [open_slot]


def test_teacher_unavailable_slot_is_not_used():
    slot = Slot(date(2026, 7, 21), 1)
    lesson = _lesson(Mode.FACE)
    student = _student({slot: 1})
    candidates = {lesson.id: feasible_slots(lesson, student, {slot: 0}, [slot])}
    result = solve([lesson], candidates)
    assert result.placed_count == 0
    assert result.unplaced == [lesson]


def _pair(subject: str, mode: Mode, campus: str, index: int) -> Lesson:
    return Lesson(
        id=f"生徒A|{subject}|{mode.value}|{campus}|{index}",
        student="生徒A",
        teacher="講師",
        subject=subject,
        mode=mode,
        campus=campus,
    )


def test_daily_cap_keeps_one_lesson():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    result = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 4)]},
        limits={"生徒A": StudentLimits(max_per_day=1)},
    )
    assert result.placed_count == 1


def test_consecutive_cap_leaves_a_gap():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    result = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 2), Slot(day, 4)]},
        limits={"生徒A": StudentLimits(max_consecutive=1, max_gap=6)},
    )
    assert result.status_name == "OPTIMAL"
    assert {item.slot.period for item in result.placements} == {1, 4}


def test_one_empty_period_is_allowed_and_two_are_not():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    allowed = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 3)]},
        limits={"生徒A": StudentLimits()},
    )
    assert {item.slot.period for item in allowed.placements} == {1, 3}
    blocked = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 4)]},
        limits={"生徒A": StudentLimits()},
    )
    assert blocked.placed_count == 1


def test_zero_gap_means_lessons_must_touch():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    touching = solve(
        [first, second],
        {first.id: [Slot(day, 1), Slot(day, 2)], second.id: [Slot(day, 2), Slot(day, 3)]},
        limits={"生徒A": StudentLimits(max_gap=0)},
    )
    assert {item.slot.period for item in touching.placements} == {1, 2} or {item.slot.period for item in touching.placements} == {2, 3}
    apart = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 3)]},
        limits={"生徒A": StudentLimits(max_gap=0)},
    )
    assert apart.placed_count == 1


def test_close_excess_gaps_pulls_a_lesson_into_the_hole():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    closed = close_excess_gaps(
        [Placement(first, Slot(day, 1)), Placement(second, Slot(day, 4))],
        {first.id: [Slot(day, 1), Slot(day, 2)], second.id: [Slot(day, 3), Slot(day, 4)]},
        limits={"生徒A": StudentLimits()},
    )
    assert _widest_student_gap(closed) == 1


def _widest_student_gap(placements) -> int:
    periods = {item.slot.period for item in placements}
    ordered = sorted(periods)
    return max(right - left - 1 for left, right in zip(ordered, ordered[1:]))


def test_same_subject_cannot_be_consecutive_when_listed():
    day = date(2026, 7, 21)
    first = _pair("国語", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    blocked = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 2)]},
        limits={"生徒A": StudentLimits(no_self_consecutive=frozenset({"国語"}))},
    )
    assert blocked.placed_count == 1
    other = _pair("算数", Mode.FACE, "四谷本部校", 2)
    allowed = solve(
        [first, other],
        {first.id: [Slot(day, 1)], other.id: [Slot(day, 2)]},
        limits={"生徒A": StudentLimits(no_self_consecutive=frozenset({"国語"}))},
    )
    assert allowed.placed_count == 2


def test_different_subject_sits_between_the_same_subject():
    day = date(2026, 7, 21)
    math_early = _pair("算数", Mode.FACE, "四谷本部校", 0)
    math_late = _pair("算数", Mode.FACE, "四谷本部校", 1)
    kokugo = _pair("国語", Mode.FACE, "四谷本部校", 2)
    slots = [Slot(day, period) for period in (1, 2, 3)]
    mixed = mix_adjacent_subjects(
        [
            Placement(math_early, Slot(day, 1)),
            Placement(math_late, Slot(day, 2)),
            Placement(kokugo, Slot(day, 3)),
        ],
        {math_early.id: slots, math_late.id: list(slots), kokugo.id: list(slots)},
    )
    by_period = {item.slot.period: item.lesson.subject for item in mixed}
    assert by_period == {1: "算数", 2: "国語", 3: "算数"}


def test_same_subject_days_trade_lessons_without_adding_a_day():
    first_day = date(2026, 7, 21)
    second_day = date(2026, 7, 22)
    math = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in (0, 1)]
    kokugo = [_pair("国語", Mode.FACE, "四谷本部校", index) for index in (2, 3)]
    slots = [Slot(first_day, 1), Slot(first_day, 2), Slot(second_day, 1), Slot(second_day, 2)]
    lessons = [*math, *kokugo]
    placed = [Placement(lesson, slot) for lesson, slot in zip(lessons, slots)]
    mixed = mix_adjacent_subjects(placed, {lesson.id: list(slots) for lesson in lessons})
    assert same_subject_pairs(mixed) == {"生徒A": 0}
    assert {item.slot for item in mixed} == set(slots)


def test_same_subject_pair_moves_next_to_the_other_subject():
    first_day = date(2026, 7, 21)
    second_day = date(2026, 7, 22)
    math = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in (0, 1)]
    kokugo = _pair("国語", Mode.FACE, "四谷本部校", 2)
    home = [Slot(first_day, 1), Slot(first_day, 2)]
    beside = Slot(second_day, 2)
    placed = [
        Placement(math[0], home[0]),
        Placement(math[1], home[1]),
        Placement(kokugo, Slot(second_day, 1)),
    ]
    mixed = mix_adjacent_subjects(
        placed,
        {
            math[0].id: [*home, beside],
            math[1].id: [*home, beside],
            kokugo.id: [Slot(second_day, 1)],
        },
    )
    assert same_subject_pairs(mixed) == {"生徒A": 0}
    second = sorted(item.lesson.subject for item in mixed if item.slot.day == second_day)
    assert second == ["国語", "算数"]


def test_scatter_stops_at_the_consecutive_cap():
    first_day = date(2026, 7, 21)
    second_day = date(2026, 7, 22)
    math = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in (0, 1)]
    kokugo = [_pair("国語", Mode.FACE, "四谷本部校", index) for index in (2, 3)]
    home = [Slot(first_day, 1), Slot(first_day, 2)]
    away = [Slot(second_day, 1), Slot(second_day, 2)]
    stretch = Slot(second_day, 3)
    lessons = [*math, *kokugo]
    placed = [Placement(lesson, slot) for lesson, slot in zip(lessons, [*home, *away])]
    mixed = mix_adjacent_subjects(
        placed,
        {
            math[0].id: [*home, stretch],
            math[1].id: [*home, stretch],
            kokugo[0].id: away,
            kokugo[1].id: away,
        },
        limits={"生徒A": StudentLimits(max_consecutive=2)},
    )
    assert same_subject_pairs(mixed)["生徒A"] == 2


def test_same_subject_stays_paired_when_the_other_day_is_closed():
    first_day = date(2026, 7, 21)
    second_day = date(2026, 7, 22)
    math = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in (0, 1)]
    kokugo = [_pair("国語", Mode.FACE, "四谷本部校", index) for index in (2, 3)]
    home = [Slot(first_day, 1), Slot(first_day, 2)]
    away = [Slot(second_day, 1), Slot(second_day, 2)]
    lessons = [*math, *kokugo]
    placed = [Placement(lesson, slot) for lesson, slot in zip(lessons, [*home, *away])]
    mixed = mix_adjacent_subjects(
        placed,
        {**{lesson.id: list(home) for lesson in math}, **{lesson.id: list(away) for lesson in kokugo}},
    )
    assert same_subject_pairs(mixed)["生徒A"] == 2


def test_leftover_same_subject_stays_beside_its_pair():
    day = date(2026, 7, 21)
    lessons = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in range(3)]
    lessons.append(_pair("国語", Mode.FACE, "四谷本部校", 3))
    slots = [Slot(day, period) for period in range(1, 5)]
    placed = [Placement(lesson, slot) for lesson, slot in zip(lessons, slots)]
    mixed = mix_adjacent_subjects(placed, {lesson.id: list(slots) for lesson in lessons})
    assert same_subject_pairs(mixed) == {"生徒A": 1}
    assert same_subject_pairs(mix_adjacent_subjects(placed, {}, subjects_only=True)) == {"生徒A": 1}


def test_subject_swap_keeps_face_and_online_on_separate_days():
    first_day = date(2026, 7, 21)
    second_day = date(2026, 7, 22)
    math = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in (0, 1)]
    kokugo = [_pair("国語", Mode.ONLINE, "四谷本部校", index) for index in (2, 3)]
    slots = [Slot(first_day, 1), Slot(first_day, 2), Slot(second_day, 1), Slot(second_day, 2)]
    lessons = [*math, *kokugo]
    placed = [Placement(lesson, slot) for lesson, slot in zip(lessons, slots)]
    mixed = mix_adjacent_subjects(
        placed,
        {lesson.id: list(slots) for lesson in lessons},
        limits={"生徒A": StudentLimits()},
    )
    assert same_subject_pairs(mixed)["生徒A"] == 2


def test_subject_swap_keeps_one_campus_on_a_day():
    first_day = date(2026, 7, 21)
    second_day = date(2026, 7, 22)
    math = [_pair("算数", Mode.FACE, "東京校", index) for index in (0, 1)]
    kokugo = [_pair("国語", Mode.FACE, "四谷本部校", index) for index in (2, 3)]
    slots = [Slot(first_day, 1), Slot(first_day, 2), Slot(second_day, 1), Slot(second_day, 2)]
    lessons = [*math, *kokugo]
    placed = [Placement(lesson, slot) for lesson, slot in zip(lessons, slots)]
    mixed = mix_adjacent_subjects(
        placed,
        {lesson.id: list(slots) for lesson in lessons},
        limits={"生徒A": StudentLimits()},
    )
    assert same_subject_pairs(mixed)["生徒A"] == 2


def test_same_subject_stays_consecutive_when_that_is_the_only_opening():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("算数", Mode.FACE, "四谷本部校", 1)
    result = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 2)]},
    )
    assert result.placed_count == 2


def _cluster(day: date, *, scatter: bool = False, pack: bool = False) -> SpreadProfile:
    return SpreadProfile(
        scatter=scatter,
        demand=4,
        open_slots=20,
        open_days=10,
        week_open=(20,),
        course_start=day,
        pack=pack,
        pack_per_day=2 if pack else 0,
    )


def _owned(subject: str, index: int, teacher: str) -> Lesson:
    return Lesson(
        id=f"生徒A|{subject}|{teacher}|{index}",
        student="生徒A",
        teacher=teacher,
        subject=subject,
        mode=Mode.FACE,
        campus="四谷本部校",
    )


def test_leftover_same_subject_moves_beside_the_other_subject():
    first = date(2026, 7, 21)
    second = date(2026, 7, 22)
    third = date(2026, 7, 23)
    math = [_owned("算数", index, "吉岡") for index in (0, 1)]
    kokugo = _owned("国語", 2, "吉野")
    placed = [
        Placement(math[0], Slot(first, 1)),
        Placement(math[1], Slot(first, 2)),
        Placement(kokugo, Slot(second, 1)),
    ]
    scattered = scatter_leftover_subjects(
        placed,
        {
            math[0].id: [Slot(first, 1), Slot(second, 2), Slot(third, 1)],
            math[1].id: [Slot(first, 2), Slot(second, 2), Slot(third, 1)],
            kokugo.id: [Slot(second, 1)],
        },
        spread={"生徒A": _cluster(first)},
        limits={"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)},
    )
    by_day: dict[date, list[str]] = {}
    for item in scattered:
        by_day.setdefault(item.slot.day, []).append(item.lesson.subject)
    assert sorted(by_day[second]) == ["国語", "算数"]
    assert third not in by_day
    assert by_day[first] == ["算数"]


def test_leftover_same_subject_opens_a_new_day():
    first = date(2026, 7, 21)
    second = date(2026, 7, 22)
    math = [_owned("算数", index, "吉岡") for index in (0, 1)]
    placed = [Placement(math[0], Slot(first, 1)), Placement(math[1], Slot(first, 3))]
    scattered = scatter_leftover_subjects(
        placed,
        {math[0].id: [Slot(first, 1), Slot(second, 1)], math[1].id: [Slot(first, 3), Slot(second, 1)]},
        spread={"生徒A": _cluster(first)},
        limits={"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)},
    )
    assert {item.slot.day for item in scattered} == {first, second}
    assert same_subject_pairs(scattered).get("生徒A", 0) == 0


def test_leftover_same_subject_stays_together_when_no_day_is_open():
    day = date(2026, 7, 21)
    math = [_owned("算数", index, "吉岡") for index in (0, 1)]
    placed = [Placement(math[0], Slot(day, 1)), Placement(math[1], Slot(day, 2))]
    scattered = scatter_leftover_subjects(
        placed,
        {lesson.id: [item.slot] for lesson, item in zip(math, placed)},
        spread={"生徒A": _cluster(day)},
        limits={"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)},
    )
    assert [item.slot for item in scattered] == [item.slot for item in placed]


def test_scatter_and_pack_students_keep_a_same_subject_day():
    first = date(2026, 7, 21)
    second = date(2026, 7, 22)
    math = [_owned("算数", index, "吉岡") for index in (0, 1)]
    placed = [Placement(math[0], Slot(first, 1)), Placement(math[1], Slot(first, 2))]
    candidates = {math[0].id: [Slot(first, 1), Slot(second, 1)], math[1].id: [Slot(first, 2), Slot(second, 1)]}
    limits = {"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)}
    for profile in (_cluster(first, scatter=True), _cluster(first, pack=True)):
        scattered = scatter_leftover_subjects(
            placed,
            candidates,
            spread={"生徒A": profile},
            limits=limits,
        )
        assert {item.slot.day for item in scattered} == {first}


def test_full_same_subject_days_trade_into_mixed_pairs():
    first = date(2026, 7, 21)
    second = date(2026, 7, 22)
    math = [_owned("算数", index, "吉岡") for index in (0, 1)]
    kokugo = [_owned("国語", index, "吉野") for index in (2, 3)]
    placed = [
        Placement(math[0], Slot(first, 1)),
        Placement(math[1], Slot(first, 3)),
        Placement(kokugo[0], Slot(second, 1)),
        Placement(kokugo[1], Slot(second, 3)),
    ]
    slots = {
        math[0].id: [Slot(first, 1), Slot(second, 1)],
        math[1].id: [Slot(first, 3), Slot(second, 3)],
        kokugo[0].id: [Slot(second, 1), Slot(first, 1)],
        kokugo[1].id: [Slot(second, 3), Slot(first, 3)],
    }
    scattered = scatter_leftover_subjects(
        placed,
        slots,
        spread={"生徒A": _cluster(first)},
        limits={"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)},
    )
    for day in (first, second):
        subjects = sorted(item.lesson.subject for item in scattered if item.slot.day == day)
        assert subjects == ["国語", "算数"]


def test_blank_rules_keep_one_campus_and_one_mode_per_day():
    day = date(2026, 7, 21)
    tokyo = _pair("算数", Mode.FACE, "東京校", 0)
    yotsuya = _pair("国語", Mode.FACE, "四谷本部校", 1)
    online = _pair("社会", Mode.ONLINE, "四谷本部校", 2)
    limits = {"生徒A": StudentLimits()}
    campus = solve(
        [tokyo, yotsuya],
        {tokyo.id: [Slot(day, 1)], yotsuya.id: [Slot(day, 2)]},
        limits=limits,
    )
    assert campus.placed_count == 1
    mixed = solve(
        [tokyo, online],
        {tokyo.id: [Slot(day, 1)], online.id: [Slot(day, 3)]},
        limits=limits,
    )
    assert mixed.placed_count == 1


def test_required_deadline_drops_later_slots():
    early = Slot(date(2026, 8, 1), 1)
    late = Slot(date(2026, 8, 20), 1)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    result = solve(
        [lesson],
        {lesson.id: [early, late]},
        limits={"生徒A": StudentLimits(deadline=date(2026, 8, 10), deadline_required=True)},
    )
    assert result.placements[0].slot == early


def test_soft_deadline_prefers_the_earlier_slot():
    early = Slot(date(2026, 8, 1), 1)
    late = Slot(date(2026, 8, 20), 1)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    result = solve(
        [lesson],
        {lesson.id: [early, late]},
        limits={"生徒A": StudentLimits(deadline=date(2026, 8, 10), deadline_required=False)},
    )
    assert result.placements[0].slot == early


def test_must_placement_forces_the_named_day_and_period():
    must_slot = Slot(date(2026, 7, 29), 2)
    other = Slot(date(2026, 7, 30), 1)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    result = solve(
        [lesson],
        {lesson.id: [other, must_slot]},
        limits={
            "生徒A": StudentLimits(
                must_placements=(MustPlacement(day=date(2026, 7, 29), period=2, subject="算数"),)
            )
        },
    )
    assert result.placements[0].slot == must_slot


def test_soft_must_placement_prefers_the_named_day():
    soft_day = Slot(date(2026, 1, 4), 2)
    other = Slot(date(2026, 1, 5), 2)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    result = solve(
        [lesson],
        {lesson.id: [other, soft_day]},
        limits={
            "生徒A": StudentLimits(
                must_placements=(MustPlacement(day=date(2026, 1, 4), required=False),)
            )
        },
        gap_weight=0,
    )
    assert result.placements[0].slot == soft_day


def test_must_placement_keeps_unrelated_lessons_free():
    day = date(2026, 7, 29)
    math = _pair("算数", Mode.FACE, "四谷本部校", 0)
    kokugo = _pair("国語", Mode.FACE, "四谷本部校", 1)
    result = solve(
        [math, kokugo],
        {
            math.id: [Slot(day, 2), Slot(day, 5)],
            kokugo.id: [Slot(day, 2), Slot(day, 5)],
        },
        limits={
            "生徒A": StudentLimits(
                max_per_day=2,
                max_gap=6,
                must_placements=(MustPlacement(day=day, period=2, subject="算数"),)
            )
        },
    )
    by_subject = {item.lesson.subject: item.slot.period for item in result.placements}
    assert by_subject["算数"] == 2
    assert by_subject["国語"] == 5


def test_preferred_weekday_and_period_are_chosen_when_open():
    saturday = Slot(date(2026, 7, 25), 2)
    friday = Slot(date(2026, 7, 24), 5)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    result = solve(
        [lesson],
        {lesson.id: [friday, saturday]},
        limits={"生徒A": StudentLimits(preferred_weekdays=frozenset({5}), preferred_periods=frozenset({2}))},
    )
    assert result.placements[0].slot == saturday


def test_part_time_preferred_period_is_a_soft_pull():
    day = date(2026, 7, 21)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    teacher = Teacher(
        "講師",
        "講師",
        Role.PART_TIME,
        {},
        preferred_periods=frozenset({3}),
    )
    result = solve(
        [lesson],
        {lesson.id: [Slot(day, 1), Slot(day, 3)]},
        teachers={"講師": teacher},
        gap_weight=0,
    )
    assert result.placements[0].slot.period == 3


def test_part_time_max_gap_between_blocks_a_wide_hole():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    teacher = Teacher("講師", "講師", Role.PART_TIME, {}, max_gap_between=0)
    result = solve(
        [first, second],
        {
            first.id: [Slot(day, 1)],
            second.id: [Slot(day, 2), Slot(day, 4)],
        },
        teachers={"講師": teacher},
        gap_weight=0,
    )
    assert {(item.lesson.subject, item.slot.period) for item in result.placements} == {
        ("算数", 1),
        ("国語", 2),
    }


def test_teacher_gap_beats_a_preferred_period():
    day = date(2026, 7, 21)
    first = _named("生徒A", 0)
    second = _named("生徒B", 1)
    free = _named("生徒C", 2)
    held = [
        Placement(first, Slot(day, 1)),
        Placement(second, Slot(day, 2)),
        Placement(_named("生徒D", 3), Slot(day, 3)),
        Placement(_named("生徒E", 5), Slot(day, 5)),
        Placement(_named("生徒F", 6), Slot(day, 6)),
        Placement(_named("生徒G", 7), Slot(day, 7)),
    ]
    result = solve(
        [free],
        {free.id: [Slot(day, 4), Slot(day, 8)]},
        fixed=held,
        limits={"生徒C": StudentLimits(preferred_periods=frozenset({8}))},
        gap_free_holes=0,
        gap_weight=15,
    )
    assert result.placements[0].slot.period == 4


def _group_hold(period: int, subject: str = "算数", title: str = "算数応用") -> Placement:
    day = date(2026, 7, 21)
    return group_holds(
        [
            GroupSession(
                teacher_name="講師",
                title=title,
                kind="集団",
                slot=Slot(day, period),
                subject=subject,
                students=("生徒A",),
            )
        ]
    )[0]


def test_group_koma_blocks_same_slot_and_face_neighbor():
    day = date(2026, 7, 21)
    hold = _group_hold(3)
    face = _pair("国語", Mode.FACE, "四谷本部校", 0)
    online = _pair("国語", Mode.ONLINE, "四谷本部校", 1)
    limits = {"生徒A": StudentLimits()}
    blocked_face = solve(
        [face],
        {face.id: [Slot(day, 2), Slot(day, 3), Slot(day, 5)]},
        limits=limits,
        fixed=[hold],
    )
    assert blocked_face.placed_count == 1
    assert blocked_face.placements[0].slot.period == 5
    beside = solve(
        [online],
        {online.id: [Slot(day, 2)]},
        limits=limits,
        fixed=[hold],
    )
    assert beside.placed_count == 1
    assert beside.placements[0].slot.period == 2


def test_group_koma_counts_toward_consecutive_and_daily_caps():
    day = date(2026, 7, 21)
    hold = _group_hold(2)
    lesson = _pair("国語", Mode.ONLINE, "四谷本部校", 0)
    streak = solve(
        [lesson],
        {lesson.id: [Slot(day, 1), Slot(day, 3), Slot(day, 5)]},
        limits={"生徒A": StudentLimits(max_consecutive=1, max_gap=6)},
        fixed=[hold],
    )
    assert streak.placements[0].slot.period == 5
    daily = solve(
        [lesson],
        {lesson.id: [Slot(day, 5)]},
        limits={"生徒A": StudentLimits(max_per_day=1)},
        fixed=[hold],
    )
    assert daily.placed_count == 0


def test_group_koma_counts_for_same_subject_and_not_for_mixed_day():
    day = date(2026, 7, 21)
    hold = _group_hold(3, "算数", "算数応用")
    same = _pair("算数", Mode.ONLINE, "四谷本部校", 0)
    other = _pair("国語", Mode.FACE, "四谷本部校", 1)
    ng = solve(
        [same],
        {same.id: [Slot(day, 2), Slot(day, 5)]},
        limits={"生徒A": StudentLimits(no_self_consecutive=frozenset({"算数"}))},
        fixed=[hold],
    )
    assert ng.placements[0].slot.period == 5
    mixed = solve(
        [other],
        {other.id: [Slot(day, 5)]},
        limits={"生徒A": StudentLimits()},
        fixed=[hold],
    )
    assert mixed.placed_count == 1


def test_exclude_busy_keeps_teacher_from_the_same_slot():
    slot = Slot(date(2026, 7, 21), 1)
    other = Slot(date(2026, 7, 21), 2)
    kept = exclude_busy([slot, other], "生徒B", set(), {slot})
    assert kept == [other]
    taken = {("生徒B", other)}
    assert exclude_busy([slot, other], "生徒B", taken, set()) == [slot]


def _two_days():
    first_day = date(2026, 7, 21)
    second_day = first_day + timedelta(days=1)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    candidates = {
        first.id: [Slot(first_day, 1), Slot(second_day, 1)],
        second.id: [Slot(first_day, 3), Slot(second_day, 3)],
    }
    return first, second, candidates, first_day


def test_small_request_uses_separate_days():
    first, second, candidates, first_day = _two_days()
    profile = SpreadProfile(
        scatter=True,
        demand=2,
        open_slots=20,
        open_days=10,
        week_open=(20,),
        course_start=first_day,
    )
    result = solve(
        [first, second],
        candidates,
        limits={"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)},
        spread={"生徒A": profile},
    )
    assert result.placed_count == 2
    assert result.placements[0].slot.day != result.placements[1].slot.day


def test_large_request_shares_a_day():
    first, second, candidates, first_day = _two_days()
    profile = SpreadProfile(
        scatter=False,
        demand=20,
        open_slots=40,
        open_days=20,
        week_open=(40,),
        course_start=first_day,
    )
    result = solve(
        [first, second],
        candidates,
        limits={"生徒A": StudentLimits(max_per_day=2, max_consecutive=2)},
        spread={"生徒A": profile},
    )
    assert result.placed_count == 2
    assert result.placements[0].slot.day == result.placements[1].slot.day


def test_pack_fills_one_day_up_to_the_daily_cap():
    first_day = date(2026, 7, 21)
    second_day = first_day + timedelta(days=1)
    lessons = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in range(3)]
    candidates = {
        lesson.id: [Slot(first_day, period), Slot(second_day, period)]
        for period, lesson in enumerate(lessons, start=1)
    }
    limits = {"生徒A": StudentLimits(max_per_day=3, max_consecutive=3, max_gap=1)}
    packed = SpreadProfile(
        scatter=False,
        demand=3,
        open_slots=12,
        open_days=2,
        week_open=(12,),
        course_start=first_day,
        pack=True,
        pack_per_day=3,
    )
    together = solve(lessons, candidates, limits=limits, spread={"生徒A": packed})
    assert together.placed_count == 3
    assert len({item.slot.day for item in together.placements}) == 1
    spread = SpreadProfile(
        scatter=False,
        demand=3,
        open_slots=12,
        open_days=2,
        week_open=(12,),
        course_start=first_day,
    )
    apart = solve(lessons, candidates, limits=limits, spread={"生徒A": spread})
    assert apart.placed_count == 3
    assert len({item.slot.day for item in apart.placements}) == 2


def test_open_weeks_pull_a_lesson_out_of_july():
    start = date(2026, 7, 21)
    early = Slot(start, 1)
    late = Slot(date(2026, 8, 18), 1)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    profile = SpreadProfile(
        scatter=True,
        demand=1,
        open_slots=30,
        open_days=10,
        week_open=(1, 1, 1, 1, 20, 6),
        course_start=start,
    )
    result = solve([lesson], {lesson.id: [early, late]}, spread={"生徒A": profile})
    assert result.placements[0].slot == late


def test_soft_deadline_beats_the_later_open_week():
    start = date(2026, 7, 21)
    early = Slot(start, 1)
    late = Slot(date(2026, 8, 18), 1)
    lesson = _pair("算数", Mode.FACE, "四谷本部校", 0)
    profile = SpreadProfile(
        scatter=True,
        demand=1,
        open_slots=30,
        open_days=10,
        week_open=(1, 1, 1, 1, 20, 6),
        course_start=start,
    )
    result = solve(
        [lesson],
        {lesson.id: [early, late]},
        limits={"生徒A": StudentLimits(deadline=date(2026, 7, 31), deadline_required=False)},
        spread={"生徒A": profile},
    )
    assert result.placements[0].slot == early


def test_blank_cap_places_the_lesson_that_does_not_fit_in_two():
    day = date(2026, 7, 21)
    lessons = [_pair("算数", Mode.FACE, "四谷本部校", index) for index in range(3)]
    candidates = {lesson.id: [Slot(day, index + 1)] for index, lesson in enumerate(lessons)}
    opened = solve(
        lessons,
        candidates,
        limits={"生徒A": StudentLimits(max_consecutive=2, max_per_day=2, consecutive_hard=False, daily_hard=False)},
    )
    assert opened.placed_count == 3
    closed = solve(
        lessons,
        candidates,
        limits={"生徒A": StudentLimits(max_consecutive=2, max_per_day=2)},
    )
    assert closed.placed_count == 2


def test_scatter_student_pairs_only_on_the_only_open_day():
    day = date(2026, 7, 21)
    first = _pair("算数", Mode.FACE, "四谷本部校", 0)
    second = _pair("国語", Mode.FACE, "四谷本部校", 1)
    profile = SpreadProfile(
        scatter=True,
        demand=2,
        open_slots=2,
        open_days=1,
        week_open=(2,),
        course_start=day,
    )
    result = solve(
        [first, second],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, 3)]},
        limits={"生徒A": StudentLimits(max_consecutive=2, max_per_day=2, consecutive_hard=False, daily_hard=False)},
        spread={"生徒A": profile},
    )
    assert result.placed_count == 2
    assert {item.slot.period for item in result.placements} == {1, 3}


def _named(student: str, index: int) -> Lesson:
    return Lesson(
        id=f"{student}|算数|{index}",
        student=student,
        teacher="宮下 善紀",
        subject="算数",
        mode=Mode.FACE,
        campus="四谷本部校",
    )


def test_teacher_packs_lessons_instead_of_spanning_the_day():
    day = date(2026, 7, 21)
    first = _named("生徒A", 0)
    second = _named("生徒B", 1)
    result = solve(
        [first, second],
        {first.id: [Slot(day, 1), Slot(day, 8)], second.id: [Slot(day, 2), Slot(day, 8)]},
    )
    assert result.placed_count == 2
    assert sorted(item.slot.period for item in result.placements) == [1, 2]


def test_teacher_gap_does_not_drop_a_lesson():
    day = date(2026, 7, 21)
    first = _named("生徒A", 0)
    second = _named("生徒B", 1)
    result = solve([first, second], {first.id: [Slot(day, 1)], second.id: [Slot(day, 8)]})
    assert result.placed_count == 2


def test_employee_avoids_a_five_koma_gap_and_keeps_a_four():
    day = date(2026, 7, 21)
    held = Placement(_named("生徒A", 0), Slot(day, 1))
    lesson = _named("生徒B", 1)
    result = solve(
        [lesson],
        {lesson.id: [Slot(day, 6), Slot(day, 7)]},
        fixed=[held],
        gap_free_holes=4,
        gap_weight=6,
    )
    assert result.placements[0].slot == Slot(day, 6)


def test_seven_koma_day_fills_the_hole_before_spreading_the_student():
    day = date(2026, 7, 21)
    held = [
        Placement(_named("生徒A", index), Slot(day, period))
        for index, period in enumerate((1, 2, 3, 5, 6, 7))
    ]
    lesson = _named("生徒G", 6)
    result = solve(
        [lesson],
        {lesson.id: [Slot(day, 4), Slot(day, 8)]},
        fixed=held,
        gap_free_holes=0,
        gap_weight=15,
    )
    assert result.placements[0].slot == Slot(day, 4)


def test_busy_employees_pack_every_hole_once_half_the_slots_are_full():
    demands = [236, 204, 162, 115, 92, 71, 48, 42, 32, 27, 26, 16, 13, 8, 5]
    assert employee_gap_settings(162, demands) == (0, 15)
    assert employee_gap_settings(92, demands) == (4, 6)
    assert employee_gap_settings(71, demands) == (4, 0)


def test_deadline_still_beats_a_long_teacher_day():
    early = date(2026, 7, 21)
    late = date(2026, 8, 20)
    lesson = _named("生徒A", 0)
    held = Placement(_named("生徒B", 1), Slot(early, 1))
    result = solve(
        [lesson],
        {lesson.id: [Slot(early, 8), Slot(late, 1)]},
        limits={"生徒A": StudentLimits(deadline=date(2026, 7, 31), deadline_required=False)},
        fixed=[held],
    )
    assert result.placements[0].slot == Slot(early, 8)


def test_online_desk_cap_keeps_two_of_three():
    slot = Slot(date(2026, 7, 21), 1)
    lessons = [
        Lesson(
            id=f"s{index}",
            student=f"生徒{index}",
            teacher=teacher,
            subject="算数",
            mode=Mode.ONLINE,
            campus="四谷本部校",
        )
        for index, teacher in enumerate(("講師A", "講師B", "講師C"))
    ]
    result = solve(
        lessons,
        {lesson.id: [slot] for lesson in lessons},
        online_desks={"四谷本部校": 2},
    )
    assert result.placed_count == 2


def test_online_desk_cap_counts_a_fixed_lesson():
    slot = Slot(date(2026, 7, 21), 1)
    other = Slot(date(2026, 7, 22), 1)
    held = Placement(
        Lesson("fixed", "生徒X", "講師A", "算数", Mode.ONLINE, "四谷本部校"),
        slot,
    )
    lesson = Lesson("new", "生徒Y", "講師B", "算数", Mode.ONLINE, "四谷本部校")
    result = solve(
        [lesson],
        {lesson.id: [slot, other]},
        fixed=[held],
        online_desks={"四谷本部校": 1},
    )
    assert result.placements[0].slot == other


def test_online_desk_cap_counts_student_with_adjacent_face():
    """固定の対面隣でOLを置くと生徒卓が立つので、上限1では講師OLを置けない。"""
    day = date(2026, 7, 21)
    online_slot = Slot(day, 2)
    other_day = Slot(date(2026, 7, 22), 2)
    face = Placement(
        Lesson("face", "生徒A", "講師F", "国語", Mode.FACE, "四谷本部校"),
        Slot(day, 1),
    )
    online = Lesson("ol", "生徒A", "講師A", "算数", Mode.ONLINE, "四谷本部校")
    extra = Lesson("ol2", "生徒B", "講師B", "算数", Mode.ONLINE, "四谷本部校")
    # 上限1: 生徒AのOLは生徒卓+講師卓で2必要なので other_day へ、または不置
    result = solve(
        [online, extra],
        {
            online.id: [online_slot, other_day],
            extra.id: [online_slot],
        },
        fixed=[face],
        online_desks={"四谷本部校": 1},
    )
    by_id = {item.lesson.id: item.slot for item in result.placements}
    # 同じ枠に両方は置けない。生徒Aは隣対面があるので online_slot に置くと卓2必要
    assert by_id.get("ol2") == online_slot
    assert by_id.get("ol") == other_day


def test_teacher_block_slides_to_end_at_period_eight():
    day = date(2026, 7, 21)
    first = _named("生徒A", 0)
    second = _named("生徒B", 1)
    slots = [Slot(day, period) for period in range(1, 9)]
    limits = {
        "生徒A": StudentLimits(max_per_day=2, max_consecutive=2),
        "生徒B": StudentLimits(max_per_day=2, max_consecutive=2),
    }
    moved = slide_teacher_blocks(
        [Placement(first, Slot(day, 1)), Placement(second, Slot(day, 2))],
        {first.id: slots, second.id: list(slots)},
        limits=limits,
    )
    assert sorted(item.slot.period for item in moved) == [7, 8]


def test_block_stays_when_one_student_can_only_take_period_one():
    day = date(2026, 7, 21)
    first = _named("生徒A", 0)
    second = _named("生徒B", 1)
    moved = slide_teacher_blocks(
        [Placement(first, Slot(day, 1)), Placement(second, Slot(day, 2))],
        {first.id: [Slot(day, 1)], second.id: [Slot(day, period) for period in range(1, 9)]},
    )
    assert sorted(item.slot.period for item in moved) == [1, 2]


def test_period_one_stays_when_it_is_the_only_open_slot():
    day = date(2026, 7, 21)
    lesson = _named("生徒A", 0)
    result = solve([lesson], {lesson.id: [Slot(day, 1)]})
    assert result.placements[0].slot.period == 1


def _day_block(day, periods, hole_for):
    """穴以外は今の時限だけ。hole_for の生徒だけ別の時限も候補に入れる。"""
    placed = []
    candidates = {}
    for period in periods:
        lesson = _named(f"生徒{period}", period)
        placed.append(Placement(lesson, Slot(day, period)))
        extra = hole_for.get(period, [])
        candidates[lesson.id] = [Slot(day, period), *[Slot(day, item) for item in extra]]
    return placed, candidates


def test_few_teacher_pulls_the_end_into_a_hole_when_waiting_stays():
    day = date(2026, 7, 21)
    placed, candidates = _day_block(day, [1, 2, 3, 4, 6, 7, 8], {8: [5]})
    moved = pull_teacher_holes(placed, candidates, busy_teachers=set())
    assert len(moved) == len(placed)
    assert sorted(item.slot.period for item in moved) == [1, 2, 3, 4, 5, 6, 7]


def test_pull_keeps_period_eight_when_the_first_lesson_can_fill_the_hole():
    day = date(2026, 7, 21)
    placed, candidates = _day_block(day, [1, 2, 3, 4, 6, 7, 8], {1: [5], 8: [5]})
    moved = pull_teacher_holes(placed, candidates, busy_teachers={"宮下 善紀"})
    assert sorted(item.slot.period for item in moved) == [2, 3, 4, 5, 6, 7, 8]


def test_few_teacher_will_not_lengthen_a_family_wait():
    day = date(2026, 7, 21)
    placed, candidates = _day_block(day, [1, 2, 3, 5, 6, 7, 8], {8: [4]})
    other = Lesson("端|国語|0", "生徒8", "別の講師", "国語", Mode.FACE, "四谷本部校")
    placed.append(Placement(other, Slot(day, 7)))
    candidates[other.id] = [Slot(day, 7)]
    limits = {"生徒8": StudentLimits(max_gap=2, max_per_day=2, max_consecutive=2)}
    moved = pull_teacher_holes(placed, candidates, busy_teachers=set(), limits=limits)
    assert next(item.slot.period for item in moved if item.lesson.student == "生徒8" and item.lesson.teacher == "宮下 善紀") == 8


def test_busy_teacher_may_lengthen_a_wait_inside_the_family_cap():
    day = date(2026, 7, 21)
    placed, candidates = _day_block(day, [1, 2, 3, 5, 6, 7, 8], {8: [4]})
    other = Lesson("端|国語|0", "生徒8", "別の講師", "国語", Mode.FACE, "四谷本部校")
    placed.append(Placement(other, Slot(day, 7)))
    candidates[other.id] = [Slot(day, 7)]
    limits = {"生徒8": StudentLimits(max_gap=2, max_per_day=2, max_consecutive=2)}
    moved = pull_teacher_holes(placed, candidates, busy_teachers={"宮下 善紀"}, limits=limits)
    assert next(item.slot.period for item in moved if item.lesson.student == "生徒8" and item.lesson.teacher == "宮下 善紀") == 4


def test_pull_does_not_place_the_same_subject_next_to_itself():
    day = date(2026, 7, 21)
    first = _named("生徒A", 0)
    second = _named("生徒A", 1)
    placed = [Placement(first, Slot(day, 6)), Placement(second, Slot(day, 8))]
    candidates = {first.id: [Slot(day, 6)], second.id: [Slot(day, 7), Slot(day, 8)]}
    limits = {"生徒A": StudentLimits(max_gap=1, max_per_day=2, max_consecutive=2)}
    for busy in (set(), {"宮下 善紀"}):
        moved = pull_teacher_holes(placed, candidates, busy_teachers=busy, limits=limits)
        assert sorted(item.slot.period for item in moved) == [6, 8]


def test_pull_leaves_a_hole_the_student_cannot_take():
    day = date(2026, 7, 21)
    placed, candidates = _day_block(day, [1, 2, 3, 4, 6, 7, 8], {})
    moved = pull_teacher_holes(placed, candidates, busy_teachers={"宮下 善紀"})
    assert sorted(item.slot.period for item in moved) == [1, 2, 3, 4, 6, 7, 8]


def test_single_hole_inside_a_six_period_stay_is_left_alone():
    day = date(2026, 7, 21)
    placed, candidates = _day_block(day, [1, 2, 3, 5, 6], {1: [4], 6: [4]})
    moved = pull_teacher_holes(placed, candidates, busy_teachers={"宮下 善紀"})
    assert sorted(item.slot.period for item in moved) == [1, 2, 3, 5, 6]


def test_wide_gap_day_absorbs_lessons_from_a_seven_koma_day():
    light = date(2026, 7, 21)
    heavy = date(2026, 7, 22)
    placed = []
    candidates = {}
    for period in (2, 6):
        lesson = _named(f"軽い{period}", period)
        placed.append(Placement(lesson, Slot(light, period)))
        candidates[lesson.id] = [Slot(light, period)]
    for period in range(1, 9):
        lesson = _named(f"重い{period}", period)
        placed.append(Placement(lesson, Slot(heavy, period)))
        slots = [Slot(heavy, period)]
        if period >= 7:
            slots.extend(Slot(light, hole) for hole in (3, 4, 5))
        candidates[lesson.id] = slots
    moved = pull_teacher_holes(placed, candidates, busy_teachers=set())
    assert sum(1 for item in moved if item.slot.day == heavy) <= 6
    assert sum(1 for item in moved if item.slot.day == light) >= 4


def test_one_hole_day_does_not_take_a_lesson_from_a_long_day():
    light = date(2026, 7, 21)
    heavy = date(2026, 7, 22)
    placed = []
    candidates = {}
    for period in (1, 2, 3, 5, 6):
        lesson = _named(f"軽い{period}", period)
        placed.append(Placement(lesson, Slot(light, period)))
        candidates[lesson.id] = [Slot(light, period)]
    for period in range(1, 8):
        lesson = _named(f"重い{period}", period)
        placed.append(Placement(lesson, Slot(heavy, period)))
        slots = [Slot(heavy, period)]
        if period == 7:
            slots.append(Slot(light, 4))
        candidates[lesson.id] = slots
    moved = pull_teacher_holes(placed, candidates, busy_teachers={"宮下 善紀"})
    assert sum(1 for item in moved if item.slot.day == heavy) == 7


def test_few_teacher_will_not_add_waiting_to_fill_a_wide_gap():
    light = date(2026, 7, 21)
    heavy = date(2026, 7, 22)
    placed = []
    candidates = {}
    for period in (2, 6):
        lesson = _named(f"軽い{period}", period)
        placed.append(Placement(lesson, Slot(light, period)))
        candidates[lesson.id] = [Slot(light, period)]
    early = Lesson("待ち|国語|0", "重い7", "別の講師", "国語", Mode.FACE, "四谷本部校")
    placed.append(Placement(early, Slot(light, 1)))
    candidates[early.id] = [Slot(light, 1)]
    for period in range(1, 8):
        lesson = _named(f"重い{period}", period)
        placed.append(Placement(lesson, Slot(heavy, period)))
        slots = [Slot(heavy, period)]
        if period == 7:
            slots.extend(Slot(light, hole) for hole in (3, 4, 5))
        candidates[lesson.id] = slots
    limits = {"重い7": StudentLimits(max_gap=1, max_per_day=2)}
    moved = pull_teacher_holes(placed, candidates, busy_teachers=set(), limits=limits)
    assert all(item.slot.day == heavy for item in moved if item.lesson.student == "重い7" and item.lesson.teacher == "宮下 善紀")


def test_busy_teacher_fills_a_wide_gap_inside_the_family_cap():
    light = date(2026, 7, 21)
    heavy = date(2026, 7, 22)
    placed = []
    candidates = {}
    for period in (2, 6):
        lesson = _named(f"軽い{period}", period)
        placed.append(Placement(lesson, Slot(light, period)))
        candidates[lesson.id] = [Slot(light, period)]
    early = Lesson("待ち|国語|0", "重い7", "別の講師", "国語", Mode.FACE, "四谷本部校")
    placed.append(Placement(early, Slot(light, 1)))
    candidates[early.id] = [Slot(light, 1)]
    for period in range(1, 8):
        lesson = _named(f"重い{period}", period)
        placed.append(Placement(lesson, Slot(heavy, period)))
        slots = [Slot(heavy, period)]
        if period == 7:
            slots.append(Slot(light, 3))
        candidates[lesson.id] = slots
    limits = {"重い7": StudentLimits(max_gap=1, max_per_day=2)}
    moved = pull_teacher_holes(placed, candidates, busy_teachers={"宮下 善紀"}, limits=limits)
    assert any(item.slot == Slot(light, 3) and item.lesson.student == "重い7" for item in moved)


def test_pull_ranks_a_busy_teacher_and_a_quiet_teacher_together():
    busy_day = date(2026, 7, 21)
    quiet_day = date(2026, 7, 22)
    placed = []
    candidates = {}
    for teacher, day, label in (("海田 真凛", busy_day, "多"), ("清水 栄太", quiet_day, "少")):
        for period in (1, 2, 3, 4, 6, 7, 8):
            lesson = Lesson(
                f"{label}|{period}",
                f"{label}{period}",
                teacher,
                "算数",
                Mode.FACE,
                "四谷本部校",
            )
            placed.append(Placement(lesson, Slot(day, period)))
            slots = [Slot(day, period)]
            if period == 8:
                slots.append(Slot(day, 5))
            candidates[lesson.id] = slots
    moved = pull_teacher_holes(placed, candidates, busy_teachers={"海田 真凛"})
    for day in (busy_day, quiet_day):
        assert sorted(item.slot.period for item in moved if item.slot.day == day) == [1, 2, 3, 4, 5, 6, 7]


def test_busy_teacher_may_join_the_same_subject_to_shorten_a_long_day():
    day = date(2026, 7, 21)
    placed = []
    candidates = {}
    for period in (1, 2, 3, 4, 5):
        lesson = _named(f"他{period}", period)
        placed.append(Placement(lesson, Slot(day, period)))
        candidates[lesson.id] = [Slot(day, period)]
    first = _named("生徒A", 6)
    second = _named("生徒A", 8)
    placed.extend([Placement(first, Slot(day, 6)), Placement(second, Slot(day, 8))])
    candidates[first.id] = [Slot(day, 6)]
    candidates[second.id] = [Slot(day, 7), Slot(day, 8)]
    limits = {"生徒A": StudentLimits(max_gap=1, max_per_day=2, max_consecutive=2)}
    few = pull_teacher_holes(placed, candidates, busy_teachers=set(), limits=limits)
    busy = pull_teacher_holes(placed, candidates, busy_teachers={"宮下 善紀"}, limits=limits)
    assert sorted(item.slot.period for item in few) == [1, 2, 3, 4, 5, 6, 8]
    assert sorted(item.slot.period for item in busy) == [1, 2, 3, 4, 5, 6, 7]


def test_low_fill_rate_under_half_the_course_scatters():
    start = date(2026, 7, 21)
    end = date(2026, 8, 31)
    availability = {
        Slot(start + timedelta(days=offset), period): 1
        for offset in range(32)
        for period in range(1, 5)
    }
    student = Student(
        name="藤田 考",
        source_id=1,
        campuses=(),
        availability=availability,
        contracts=[
            Contract(
                student_name="藤田 考",
                subject="算数",
                teacher_name="海田",
                mode=Mode.FACE,
                count=14,
                teacher=None,
                face_status=FaceStatus.FIXED,
                campus="四谷本部校",
            )
        ],
    )
    profile = build_spread_profiles([student], start, end)["藤田 考"]
    assert profile.scatter is True
    assert profile.pack is False
    assert profile.demand == 14
    student.limits = StudentLimits(attendance="pack", max_per_day=3)
    packed = build_spread_profiles([student], start, end)["藤田 考"]
    assert packed.scatter is False
    assert packed.pack is True
    assert packed.pack_per_day == 3
    student.limits = StudentLimits(attendance="scatter", max_per_day=3)
    forced = build_spread_profiles([student], start, end)["藤田 考"]
    assert forced.scatter is True
    assert forced.pack is False
