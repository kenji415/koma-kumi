from datetime import date
from pathlib import Path

from openpyxl import Workbook, load_workbook

from koma.model import Course, Slot, Student, Survey
from koma.student_attend import (
    apply_attend_to_survey,
    attend_payload_for,
    find_latest_student_row,
    update_local_attend,
)


def test_update_local_attend_uses_latest_row(tmp_path: Path):
    path = tmp_path / "survey.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "生徒アンケート"
    sheet.append(["id", "student_name", "d_1224_1", "d_1224_2"])
    sheet.append([1, "山田　太郎", 1, 1])
    sheet.append([9, "山田 太郎", 0, 2])
    book.create_sheet("概要")
    book.save(path)

    book = load_workbook(path)
    sheet = book["生徒アンケート"]
    assert find_latest_student_row(sheet, "山田 太郎") == (3, 9)
    book.close()

    assert update_local_attend(path, "山田 太郎", date(2025, 12, 24), 1, 2) == ""
    book = load_workbook(path, data_only=True)
    sheet = book["生徒アンケート"]
    assert sheet.cell(3, 3).value == 2
    assert sheet.cell(2, 3).value == 1
    book.close()


def test_apply_attend_to_survey():
    course = Course(name="冬", start=date(2025, 12, 24), end=date(2026, 1, 5), employee_holiday_count=0)
    student = Student(
        name="船木 柊",
        source_id=1,
        campuses=("四谷校",),
        availability={Slot(date(2025, 12, 24), 1): 1},
    )
    survey = Survey(course=course, students=[student], teachers=[])
    assert apply_attend_to_survey(survey, "船木 柊", date(2025, 12, 24), 1, 2) == ""
    assert student.availability[Slot(date(2025, 12, 24), 1)] == 2
    payload = attend_payload_for(survey, "船木 柊")
    assert payload["codes"]["2025-12-24|1"] == 2
    assert "2025-12-24|1" not in payload["closed"]
