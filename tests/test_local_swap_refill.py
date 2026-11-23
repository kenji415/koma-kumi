from datetime import date

from koma.model import (
    CampusDuty,
    Contract,
    Course,
    FaceStatus,
    Mode,
    Placement,
    Role,
    Slot,
    Student,
    Survey,
    Teacher,
)
from koma.solve import (
    classify_unplaced_lessons,
    expand_lessons,
    refill_unplaced_lessons,
    refill_with_local_swaps,
)


def _teacher(name: str) -> Teacher:
    return Teacher(
        name=name,
        family_name=name.split()[0],
        role=Role.EMPLOYEE,
        duties={"四谷本部校": CampusDuty("四谷本部校", can_unlock=True)},
    )


def _student(
    name: str,
    teacher: Teacher,
    *,
    count: int,
    open_periods: set[int],
    day: date,
) -> Student:
    availability = {Slot(day, period): 1 for period in open_periods}
    return Student(
        name=name,
        source_id=1,
        campuses=("四谷本部校",),
        availability=availability,
        contracts=[
            Contract(
                student_name=name,
                subject="算数",
                teacher_name=teacher.name,
                mode=Mode.FACE,
                count=count,
                teacher=teacher,
                face_status=FaceStatus.FIXED,
                campus="四谷本部校",
            )
        ],
    )


def test_classify_clash_vs_never():
    day = date(2026, 12, 25)
    teacher = _teacher("吉野 真治")
    flexible = _student("既存 太郎", teacher, count=1, open_periods={1, 2, 3}, day=day)
    tight = _student("未配置 花子", teacher, count=1, open_periods={1}, day=day)
    none = _student("不一致 次郎", teacher, count=1, open_periods={8}, day=day)
    # 次郎の契約はあるが open_slots を空で渡して不一致扱いにする
    lessons = expand_lessons([*flexible.contracts, *tight.contracts, *none.contracts])
    by_student = {lesson.student: lesson for lesson in lessons}
    placed = [Placement(by_student["既存 太郎"], Slot(day, 1))]
    open_slots = {
        by_student["既存 太郎"].id: [Slot(day, 1), Slot(day, 2), Slot(day, 3)],
        by_student["未配置 花子"].id: [Slot(day, 1)],
        by_student["不一致 次郎"].id: [],
    }
    clash, never = classify_unplaced_lessons(
        [by_student["未配置 花子"], by_student["不一致 次郎"]],
        open_slots=open_slots,
        placements=placed,
    )
    assert [lesson.student for lesson in clash] == ["未配置 花子"]
    assert [lesson.student for lesson in never] == ["不一致 次郎"]


def test_local_swap_moves_blocker_to_free_slot():
    """講師の1限が埋まっていて、別生徒は1限しか空いていない → 退避して埋める。"""
    day = date(2026, 12, 25)
    teacher = _teacher("海田 真凛")
    flexible = _student("既存 太郎", teacher, count=1, open_periods={1, 2, 3, 4}, day=day)
    tight = _student("未配置 花子", teacher, count=1, open_periods={1}, day=day)
    survey = Survey(
        course=Course("冬期", day, day, 0),
        students=[flexible, tight],
        teachers=[teacher],
    )
    flexible_lesson = expand_lessons(flexible.contracts)[0]
    tight_lesson = expand_lessons(tight.contracts)[0]
    staff = [Placement(flexible_lesson, Slot(day, 1))]

    # 通常の再埋めでは講師が塞がっているので増えない
    after_refill, _part, filled = refill_unplaced_lessons(
        survey,
        staff_placements=list(staff),
        part_placements=[],
        holidays={teacher.name: []},
        days=[day],
        seed=1,
        time_limit_seconds=5,
    )
    assert filled == 0
    assert len(after_refill) == 1

    staff, part, swapped = refill_with_local_swaps(
        survey,
        staff_placements=after_refill,
        part_placements=[],
        holidays={teacher.name: []},
        days=[day],
        seed=1,
        time_limit_seconds=5,
    )
    assert swapped == 1
    assert part == []
    assert len(staff) == 2
    by_student = {item.lesson.student: item.slot.period for item in staff}
    assert by_student["未配置 花子"] == 1
    assert by_student["既存 太郎"] in {2, 3, 4}
    assert tight_lesson.student in by_student
