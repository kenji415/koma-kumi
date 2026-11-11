from datetime import date
from pathlib import Path

from openpyxl import Workbook, load_workbook

from koma.load_survey import _load_student_limits
from koma.model import Contract, Course, FaceStatus, LoginAccount, Mode, Student, Survey
from koma.student_attrs import (
    attrs_payload,
    normalize_attr_input,
    save_student_attrs,
    teacher_may_edit_attrs,
    upsert_student_attrs,
)


def _course() -> Course:
    return Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6)


def _student(name: str, teacher: str) -> Student:
    item = Student(name=name, source_id=1, campuses=(), availability={})
    item.contracts = [
        Contract(name, "算数", teacher, Mode.FACE, 2, None, FaceStatus.FIXED, None)
    ]
    return item


def test_normalize_maps_kyokuryoku_to_hope_and_defaults_gap():
    values = normalize_attr_input(
        {
            "maxConsecutive": "",
            "maxPerDay": "3",
            "campusMove": "あり",
            "mixedMode": "なし",
            "ngSubjects": ["国語", "算数"],
            "deadline": "2026-08-27",
            "deadlineStrength": "極力",
            "maxGap": "",
            "attendance": "",
            "complete": True,
        }
    )
    assert values["連続上限"] is None
    assert values["1日上限"] == 3
    assert values["期限の強さ"] == "希望"
    assert values["空きコマ上限"] == 1
    assert values["通塾頻度"] == "ほどほど"
    assert values["連コマNG科目"] == "国語、算数"
    assert values["入力完了"] == "済"


def test_upsert_and_reload_marks_complete_and_required(tmp_path):
    path = tmp_path / "survey.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "生徒属性"
    sheet.append(
        (
            None,
            "生徒名",
            "連続上限",
            "1日上限",
            "校舎移動",
            "対面OL同日受講",
            "連コマNG科目",
            "期限日",
            "期限の強さ",
            "空きコマ上限",
            "通塾頻度",
            "入力完了",
        )
    )
    sheet.append((None, "デフォルト", 2, 2, "なし", "なし", None, None, None, 1, "ほどほど", None))
    sheet.append((None, "受験　1", None, None, "あり", None, "国語", date(2026, 8, 27), "極力", None, None, None))
    book.save(path)

    result = save_student_attrs(
        path,
        "受験　1",
        {
            "maxConsecutive": "2",
            "maxPerDay": "3",
            "campusMove": "あり",
            "mixedMode": "あり",
            "ngSubjects": ["国語"],
            "deadline": "2026-08-28",
            "deadlineStrength": "必須",
            "maxGap": "0",
            "attendance": "固める",
        },
        complete=True,
    )
    assert result["values"]["期限の強さ"] == "必須"
    assert "ローカル" in result["google"] or "Google" in result["google"]

    students = [_student("受験 1", "担当花子")]
    warnings: list[str] = []
    book2 = load_workbook(path, data_only=True)
    _load_student_limits(book2["生徒属性"], students, warnings)
    student = students[0]
    assert student.attrs_complete is True
    assert student.deadline_strength == "必須"
    assert student.limits.deadline_required is True
    assert student.limits.max_gap == 0
    assert student.limits.attendance == "pack"
    payload = attrs_payload(Survey(course=_course(), students=students, teachers=[]))
    assert payload["受験 1"]["complete"] is True
    assert payload["受験 1"]["deadlineStrength"] == "必須"


def test_teacher_may_edit_assigned_student_only():
    survey = Survey(
        course=_course(),
        students=[_student("受験 1", "担当花子"), _student("受験 2", "編集太郎")],
        teachers=[],
        logins=[
            LoginAccount(name="編集太郎", username="edit", can_edit=True, password="secret"),
            LoginAccount(name="担当花子", username="view", can_edit=False, password="view"),
        ],
    )
    editor = {"username": "edit", "password": "secret"}
    viewer = {"username": "view", "password": "view"}
    assert teacher_may_edit_attrs(survey, editor, "受験 1") == ""
    assert teacher_may_edit_attrs(survey, viewer, "受験 1") == ""
    assert teacher_may_edit_attrs(survey, viewer, "受験 2") == "担当外の生徒の属性は編集できません"


def test_upsert_creates_missing_complete_column(tmp_path):
    path = tmp_path / "attrs.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "生徒属性"
    sheet.append((None, "生徒名", "連続上限", "期限の強さ"))
    book.save(path)
    upsert_student_attrs(path, "受験　3", {"連続上限": 2, "期限の強さ": "希望", "入力完了": "済"})
    sheet = load_workbook(path)["生徒属性"]
    headers = {str(sheet.cell(1, col).value): col for col in range(1, (sheet.max_column or 1) + 1) if sheet.cell(1, col).value}
    assert "入力完了" in headers
    assert sheet.cell(2, headers["生徒名"]).value == "受験 3"
    assert sheet.cell(2, headers["入力完了"]).value == "済"
