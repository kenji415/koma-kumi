from koma.model import Role, Teacher
from koma.report import _full_time_teachers
from koma.model import Course, Survey
from datetime import date


def test_full_time_teachers_include_manager():
    survey = Survey(
        course=Course("講習", date(2026, 12, 24), date(2027, 1, 5), 2),
        students=[],
        teachers=[
            Teacher("吉岡 英慈", "吉岡", Role.MANAGER, {}),
            Teacher("久米 光太郎", "久米", Role.PRINCIPAL, {}),
            Teacher("宮下 善紀", "宮下", Role.PART_TIME, {}),
        ],
    )
    names = [teacher.name for teacher in _full_time_teachers(survey)]
    assert names == ["吉岡 英慈", "久米 光太郎"]
