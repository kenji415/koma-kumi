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
from koma.solve import expand_lessons, refill_unplaced_lessons


def _teacher(name: str) -> Teacher:
    return Teacher(
        name=name,
        family_name=name.split()[0],
        role=Role.EMPLOYEE,
        duties={"四谷本部校": CampusDuty("四谷本部校", can_unlock=True)},
    )


def _student(name: str, teacher: Teacher, count: int, days: list[date]) -> Student:
    availability = {Slot(day, period): 1 for day in days for period in range(1, 9)}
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


def test_refill_places_leftover_into_open_slot():
    day = date(2026, 12, 25)
    teacher = _teacher("吉岡 英慈")
    student = _student("枝廣 栄舞", teacher, count=2, days=[day])
    survey = Survey(
        course=Course("冬期", day, day, 0),
        students=[student],
        teachers=[teacher],
    )
    lessons = expand_lessons(student.contracts)
    assert len(lessons) == 2
    # 1コマだけ先に置いて、もう1コマは未配置のまま再埋めへ
    staff = [Placement(lessons[0], Slot(day, 2))]
    staff, part, filled = refill_unplaced_lessons(
        survey,
        staff_placements=staff,
        part_placements=[],
        holidays={teacher.name: []},
        days=[day],
        seed=1,
        time_limit_seconds=5,
    )
    assert filled == 1
    assert len(staff) == 2
    assert part == []
    periods = sorted(item.slot.period for item in staff)
    assert periods[0] != periods[1]
