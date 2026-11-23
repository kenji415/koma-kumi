from datetime import date
from pathlib import Path

from openpyxl import Workbook

from koma.model import CampusDuty, Role, Slot, Survey, Teacher, Course
from koma.teacher_duty import (
    apply_duty_to_survey,
    duty_payload_for,
    find_latest_survey_row,
    slot_header,
    update_local_duty,
)


def test_slot_header():
    assert slot_header(date(2025, 12, 24), 3) == "d_1224_3"


def test_update_local_duty_uses_latest_row(tmp_path: Path):
    path = tmp_path / "survey.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "非常勤アンケート"
    sheet.append(["id", "teacher_name", "d_1224_1", "d_1224_2"])
    sheet.append([1, "山田　太郎", 0, 1])
    sheet.append([5, "山田 太郎", 0, 0])
    book.create_sheet("概要")
    book.save(path)

    book = __import__("openpyxl").load_workbook(path)
    sheet = book["非常勤アンケート"]
    assert find_latest_survey_row(sheet, "山田 太郎") == (3, 5)
    book.close()

    assert update_local_duty(path, "山田 太郎", date(2025, 12, 24), 1, 1) == ""
    book = __import__("openpyxl").load_workbook(path, data_only=True)
    sheet = book["非常勤アンケート"]
    assert sheet.cell(3, 3).value == 1
    assert sheet.cell(2, 3).value == 0
    book.close()


def test_apply_duty_to_survey_part_time_only():
    course = Course(name="冬", start=date(2025, 12, 24), end=date(2026, 1, 5), employee_holiday_count=0)
    part = Teacher(
        name="広瀬 亜依",
        family_name="広瀬",
        role=Role.PART_TIME,
        duties={"四谷校": CampusDuty("四谷校", True)},
        availability={Slot(date(2025, 12, 24), 1): 0},
    )
    staff = Teacher(
        name="春野 陽子",
        family_name="春野",
        role=Role.MANAGER,
        duties={"四谷校": CampusDuty("四谷校", True)},
    )
    survey = Survey(course=course, teachers=[part, staff], students=[], group_sessions=())
    assert apply_duty_to_survey(survey, "広瀬 亜依", date(2025, 12, 24), 1, 1) == ""
    assert part.availability[Slot(date(2025, 12, 24), 1)] == 1
    assert apply_duty_to_survey(survey, "春野 陽子", date(2025, 12, 24), 1, 0) == "勤務on/offは非常勤のみです"
    payload = duty_payload_for(survey, "広瀬 亜依")
    assert payload["codes"]["2025-12-24|1"] == 1
    assert "2025-12-24|1" not in payload["closed"]
