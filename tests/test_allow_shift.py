from datetime import date

from openpyxl import Workbook

from koma.load_survey import _load_student_limits
from koma.model import Lesson, Mode, Slot, Student, StudentLimits
from koma.student_attrs import attrs_payload, normalize_attr_input


def test_load_allow_shift_from_sheet():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "前後倒し"))
    sheet.append((None, "受験　1", "あり"))
    sheet.append((None, "受験　2", "なし"))
    sheet.append((None, "受験　3", None))
    students = [
        Student("受験 1", 1, (), {}),
        Student("受験 2", 2, (), {}),
        Student("受験 3", 3, (), {}),
    ]
    _load_student_limits(sheet, students, [])
    assert students[0].limits.allow_shift is True
    assert students[1].limits.allow_shift is False
    assert students[2].limits.allow_shift is False


def test_normalize_attr_input_writes_shift_column():
    values = normalize_attr_input(
        {
            "maxConsecutive": "",
            "maxPerDay": "",
            "campusMove": "なし",
            "mixedMode": "なし",
            "ngSubjects": [],
            "deadline": "",
            "deadlineStrength": "",
            "maxGap": "1",
            "attendance": "ほどほど",
            "allowShift": "あり",
            "complete": True,
        }
    )
    assert values["前後倒し"] == "あり"


def test_attrs_payload_exposes_allow_shift():
    from koma.model import Course, Survey

    student = Student(
        "受験 1",
        1,
        (),
        {},
        limits=StudentLimits(allow_shift=True),
        attr_form={"allowShift": "あり"},
    )
    payload = attrs_payload(
        Survey(course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6), students=[student], teachers=[])
    )
    assert payload["受験 1"]["allowShift"] == "あり"


def test_attrs_payload_keeps_unset_fields_blank():
    from koma.model import Course, Survey

    student = Student(
        "受験 1",
        1,
        (),
        {},
        limits=StudentLimits(max_consecutive=2, max_gap=1, allow_campus_move=False),
        attr_form={},
    )
    payload = attrs_payload(
        Survey(course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6), students=[student], teachers=[])
    )
    assert payload["受験 1"]["maxConsecutive"] == ""
    assert payload["受験 1"]["campusMove"] == ""
    assert payload["受験 1"]["maxGap"] == ""
    assert payload["受験 1"]["allowShift"] == ""
    assert payload["受験 1"]["attendance"] == "ほどほど"


def test_placement_soft_terms_use_slack_weight_for_shift_students():
    """前後倒しありは階段重み（通常100・余り40）の項が付く。"""
    from ortools.sat.python import cp_model

    from koma.solve import _PLACE_BASE, _SHIFT_SLACK_WEIGHT, _placement_soft_terms

    day = date(2026, 7, 21)
    model = cp_model.CpModel()
    lessons = [
        Lesson(f"f{i}", "倒し生", "講師A", "算数", Mode.FACE, "四谷本部校", False)
        for i in range(4)
    ]
    chosen = {}
    for lesson in lessons:
        chosen[(lesson.id, Slot(day, 1))] = model.new_bool_var(lesson.id)
    lesson_by_id = {lesson.id: lesson for lesson in lessons}
    terms = _placement_soft_terms(
        model,
        chosen,
        lesson_by_id,
        {"倒し生": StudentLimits(allow_shift=True)},
        {},
    )
    assert terms
    assert _PLACE_BASE - _SHIFT_SLACK_WEIGHT == 60
    # 通常生は変数×100
    normal = Lesson("n0", "通常生", "講師B", "算数", Mode.FACE, "四谷本部校", False)
    chosen2 = {(normal.id, Slot(day, 1)): model.new_bool_var("n")}
    terms2 = _placement_soft_terms(
        model,
        chosen2,
        {normal.id: normal},
        {"通常生": StudentLimits(allow_shift=False)},
        {},
    )
    assert len(terms2) == 1
