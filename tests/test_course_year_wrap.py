from datetime import date

from openpyxl import Workbook

from koma.load_survey import _parse_must_day, _slot_from_header, load_survey


def test_slot_header_wraps_january_into_next_year():
    start = date(2026, 12, 24)
    assert _slot_from_header("d_1224_1", start).day == date(2026, 12, 24)
    assert _slot_from_header("d_0105_2", start).day == date(2027, 1, 5)


def test_must_day_wraps_before_course_start():
    start = date(2026, 12, 24)
    assert _parse_must_day("1/4", 2026, not_before=start) == date(2027, 1, 4)
    assert _parse_must_day("12/29", 2026, not_before=start) == date(2026, 12, 29)


def test_winter_survey_reads_january_availability(tmp_path):
    path = tmp_path / "winter.xlsx"
    book = Workbook()
    course = book.active
    course.title = "概要"
    course["B1"] = "講習名"
    course["C1"] = "開始"
    course["D1"] = "終了"
    course["E1"] = "社員公休回数"
    course["B2"] = "冬期講習"
    course["C2"] = date(2026, 12, 24)
    course["D2"] = date(2027, 1, 5)
    course["E2"] = 2

    roster = book.create_sheet("講師属性")
    roster.append(["講師名", "属性", "四谷本部校"])
    roster.append(["太田　陽光", "社員", 1])

    teachers = book.create_sheet("非常勤アンケート")
    teachers.append(["id", "hash", "teacher_name", "email", "message", "created", "modified"])

    students = book.create_sheet("生徒アンケート")
    students.append(
        [
            "id",
            "hash",
            "student_name",
            "四谷本部校",
            "sansu_p",
            "sansu_ol",
            "sansu_teacher",
            "kokugo_p",
            "kokugo_ol",
            "kokugo_teacher",
            "rika_p",
            "rika_ol",
            "rika_teacher",
            "shakai_p",
            "shakai_ol",
            "shakai_teacher",
            "eigo_p",
            "eigo_ol",
            "eigo_teacher",
            "message",
            "created",
            "modified",
            "d_1224_1",
            "d_0105_1",
        ]
    )
    students.append(
        [
            1,
            "h",
            "冬の生徒",
            1,
            1,
            0,
            "太田",
            0,
            0,
            None,
            0,
            0,
            None,
            0,
            0,
            None,
            0,
            0,
            None,
            "",
            None,
            None,
            1,
            1,
        ]
    )
    book.save(path)

    survey = load_survey(path)
    assert survey.course.name == "冬期講習"
    student = survey.students[0]
    days = {slot.day for slot in student.availability}
    assert date(2026, 12, 24) in days
    assert date(2027, 1, 5) in days
    assert date(2026, 1, 5) not in days
