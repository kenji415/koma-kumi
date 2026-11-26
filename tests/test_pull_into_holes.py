from datetime import date, timedelta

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
    StudentLimits,
    Survey,
    Teacher,
)
from koma.solve import (
    classify_unplaced_lessons,
    expand_lessons,
    refill_by_pulling_into_teacher_holes,
    slots_open_for,
)


def _teacher(name: str) -> Teacher:
    return Teacher(
        name=name,
        family_name=name.split()[0],
        role=Role.EMPLOYEE,
        duties={"四谷本部校": CampusDuty("四谷本部校", can_unlock=True)},
    )


def test_pull_into_hole_when_same_day_free_but_daily_cap_blocks():
    """同日に講師空きはあるが1日上限で入れられず、別日は既存が塞いでいる状態。

    通常 refill は上限緩和で同日に入れてしまうことがあり、local swap も
    「空きあり」扱いでスキップしうる。寄せパスだけが別日を空けて入れる。
    """
    day1 = date(2026, 12, 25)
    day2 = day1 + timedelta(days=1)
    teacher = _teacher("久米 光太郎")
    blocker = Student(
        name="既存 太郎",
        source_id=1,
        campuses=("四谷本部校",),
        availability={
            Slot(day1, 2): 1,
            Slot(day2, 1): 1,
        },
        contracts=[
            Contract(
                student_name="既存 太郎",
                subject="算数",
                teacher_name=teacher.name,
                mode=Mode.FACE,
                count=1,
                teacher=teacher,
                face_status=FaceStatus.FIXED,
                campus="四谷本部校",
            )
        ],
    )
    short = Student(
        name="未配置 花子",
        source_id=2,
        campuses=("四谷本部校",),
        availability={
            Slot(day1, 1): 1,
            Slot(day1, 2): 1,
            Slot(day1, 3): 1,
            Slot(day2, 1): 1,
        },
        limits=StudentLimits(max_per_day=1, daily_hard=True),
        contracts=[
            Contract(
                student_name="未配置 花子",
                subject="国語",
                teacher_name=teacher.name,
                mode=Mode.FACE,
                count=1,
                teacher=teacher,
                face_status=FaceStatus.FIXED,
                campus="四谷本部校",
            ),
            Contract(
                student_name="未配置 花子",
                subject="算数",
                teacher_name=teacher.name,
                mode=Mode.FACE,
                count=1,
                teacher=teacher,
                face_status=FaceStatus.FIXED,
                campus="四谷本部校",
            ),
        ],
    )
    survey = Survey(
        course=Course("冬期", day1, day2, 0),
        students=[blocker, short],
        teachers=[teacher],
    )
    blocker_lesson = expand_lessons(blocker.contracts)[0]
    short_lessons = expand_lessons(short.contracts)
    by_subject = {lesson.subject: lesson for lesson in short_lessons}
    math = by_subject["算数"]
    staff = [
        Placement(blocker_lesson, Slot(day2, 1)),
        Placement(by_subject["国語"], Slot(day1, 1)),
    ]
    days = [day1, day2]
    horizon = [Slot(day, period) for day in days for period in range(1, 9)]
    open_slots = {
        math.id: slots_open_for(math, short, teacher, set(), horizon, None),
    }
    clash, never = classify_unplaced_lessons(
        [math],
        open_slots=open_slots,
        placements=staff,
    )
    # 同日に講師空きがあるので衝突扱いではなく、local swap 対象外
    assert clash == []
    assert never == []

    staff_out, part_out, pulled = refill_by_pulling_into_teacher_holes(
        survey,
        staff_placements=staff,
        part_placements=[],
        holidays={teacher.name: []},
        days=days,
        seed=1,
        time_limit_seconds=5,
    )
    assert part_out == []
    assert pulled == 1
    by_student: dict[str, list[tuple[str, Slot]]] = {}
    for item in staff_out:
        by_student.setdefault(item.lesson.student, []).append((item.lesson.subject, item.slot))
    assert ("算数", Slot(day2, 1)) in by_student["未配置 花子"]
    assert ("国語", Slot(day1, 1)) in by_student["未配置 花子"]
    assert any(slot == Slot(day1, 2) for _subject, slot in by_student["既存 太郎"])
