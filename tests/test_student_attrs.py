from datetime import date
from pathlib import Path

from openpyxl import Workbook, load_workbook

from koma.load_survey import _attrs_complete_value, _load_student_limits
from koma.model import (
    CampusDuty,
    Contract,
    Course,
    FaceStatus,
    LoginAccount,
    Mode,
    Role,
    Student,
    Survey,
    Teacher,
)
from koma.adjust import editor_may_change
from koma.load_survey import STAFF_LOGIN, ensure_staff_login
from koma.load_survey import _attrs_complete_value
from koma.student_attrs import (
    ALONE_NG_LABEL,
    attrs_payload,
    normalize_attr_input,
    save_student_attrs,
    students_visible_to_teacher,
    sync_alone_ng_sheet,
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
            "notes": "  途中帰宅あり  ",
            "complete": True,
        }
    )
    assert values["連続上限"] is None
    assert values["1日上限"] == 3
    assert values["期限の強さ"] == "希望"
    assert values["空きコマ上限"] is None
    assert values["通塾頻度"] == "ほどほど"
    assert values["前後倒し"] is None
    assert values["校舎移動"] == "あり"
    assert values["対面OL同日受講"] == "なし"
    assert values["連コマNG科目"] == "国語、算数"
    assert values["入力完了"] == "済"
    assert values["注意事項"] == "途中帰宅あり"
    assert values["二人きり対面NG"] is None


def test_attrs_complete_value_accepts_common_marks():
    assert _attrs_complete_value("済") is True
    assert _attrs_complete_value("済み") is True
    assert _attrs_complete_value(True) is True
    assert _attrs_complete_value(1) is True
    assert _attrs_complete_value(1.0) is True
    assert _attrs_complete_value("TRUE") is True
    assert _attrs_complete_value("") is False
    assert _attrs_complete_value(False) is False
    assert _attrs_complete_value(0) is False


def test_normalize_alone_ng_teachers_join():
    values = normalize_attr_input(
        {
            "maxConsecutive": "",
            "maxPerDay": "",
            "campusMove": "なし",
            "mixedMode": "なし",
            "ngSubjects": [],
            "aloneNgTeachers": ["海田 真凛", "太田　陽光", "海田 真凛"],
            "deadline": "",
            "deadlineStrength": "",
            "maxGap": "1",
            "attendance": "ほどほど",
            "complete": False,
        }
    )
    assert values["二人きり対面NG"] == "海田 真凛、太田 陽光"


def test_normalize_allows_daily_over_four():
    values = normalize_attr_input(
        {
            "maxConsecutive": "",
            "maxPerDay": "6",
            "campusMove": "なし",
            "mixedMode": "なし",
            "ngSubjects": [],
            "deadline": "",
            "deadlineStrength": "",
            "maxGap": "1",
            "attendance": "ほどほど",
            "complete": False,
        }
    )
    assert values["1日上限"] == 6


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
            "注意事項",
        )
    )
    sheet.append((None, "デフォルト", 2, 2, "なし", "なし", None, None, None, 1, "ほどほど", None, None))
    sheet.append((None, "受験　1", None, None, "あり", None, "国語", date(2026, 8, 27), "極力", None, None, None, "旧メモ"))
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
            "notes": "アレルギーあり",
        },
        complete=True,
    )
    assert result["values"]["期限の強さ"] == "必須"
    assert result["values"]["注意事項"] == "アレルギーあり"
    assert "ローカル" in result["google"] or "Google" in result["google"]

    students = [_student("受験 1", "担当花子")]
    warnings: list[str] = []
    book2 = load_workbook(path, data_only=True)
    _load_student_limits(book2["生徒属性"], students, warnings)
    student = students[0]
    assert student.attrs_complete is True
    assert student.deadline_strength == "必須"
    assert student.attr_notes == "アレルギーあり"
    assert student.limits.deadline_required is True
    assert student.limits.max_gap == 0
    assert student.limits.attendance == "pack"
    payload = attrs_payload(Survey(course=_course(), students=students, teachers=[]))
    assert payload["受験 1"]["complete"] is True
    assert payload["受験 1"]["deadlineStrength"] == "必須"
    assert payload["受験 1"]["notes"] == "アレルギーあり"


def test_save_attrs_syncs_alone_ng_sheet(tmp_path):
    path = tmp_path / "survey.xlsx"
    book = Workbook()
    attrs = book.active
    attrs.title = "生徒属性"
    attrs.append((None, "生徒名", "二人きり対面NG"))
    attrs.append((None, "受験 1", None))
    ng = book.create_sheet("NG組合せ")
    ng.append((None, "講師名", "生徒名", "区分", None, "生徒A", "生徒B"))
    ng.append((None, "旧講師", "受験 1", ALONE_NG_LABEL, None, None, None))
    ng.append((None, None, None, None, None, "生徒X", "生徒Y"))
    book.save(path)

    save_student_attrs(
        path,
        "受験 1",
        {
            "maxConsecutive": "",
            "maxPerDay": "",
            "campusMove": "なし",
            "mixedMode": "なし",
            "ngSubjects": [],
            "aloneNgTeachers": ["海田 真凛", "太田 陽光"],
            "deadline": "",
            "deadlineStrength": "",
            "maxGap": "1",
            "attendance": "ほどほど",
        },
        complete=True,
    )
    book2 = load_workbook(path)
    attrs_sheet = book2["生徒属性"]
    alone_col = next(
        col
        for col in range(1, (attrs_sheet.max_column or 1) + 1)
        if attrs_sheet.cell(1, col).value == "二人きり対面NG"
    )
    assert attrs_sheet.cell(2, alone_col).value == "海田 真凛、太田 陽光"
    ng_sheet = book2["NG組合せ"]
    pairs = []
    for row in range(2, (ng_sheet.max_row or 1) + 1):
        teacher = ng_sheet.cell(row, 2).value
        student = ng_sheet.cell(row, 3).value
        label = ng_sheet.cell(row, 4).value
        if teacher and student:
            pairs.append((teacher, student, label))
    assert ("海田 真凛", "受験 1", ALONE_NG_LABEL) in pairs
    assert ("太田 陽光", "受験 1", ALONE_NG_LABEL) in pairs
    assert ("旧講師", "受験 1", ALONE_NG_LABEL) not in pairs
    assert ng_sheet.cell(3, 6).value == "生徒X"
    assert ng_sheet.cell(3, 7).value == "生徒Y"

    sync_alone_ng_sheet(path, "受験 1", [])
    book3 = load_workbook(path)
    ng3 = book3["NG組合せ"]
    alone_left = [
        (ng3.cell(row, 2).value, ng3.cell(row, 3).value, ng3.cell(row, 4).value)
        for row in range(2, (ng3.max_row or 1) + 1)
        if ng3.cell(row, 4).value == ALONE_NG_LABEL and ng3.cell(row, 2).value
    ]
    assert alone_left == []
    assert ng3.cell(3, 6).value == "生徒X"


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


def test_teacher_may_edit_from_assigned_teachers_without_contract():
    student = Student(name="受験 3", source_id=None, campuses=(), availability={})
    student.assigned_teachers = {"算数": ("担当花子",)}
    survey = Survey(
        course=_course(),
        students=[student],
        teachers=[],
        logins=[LoginAccount(name="担当花子", username="view", can_edit=False, password="view")],
    )
    viewer = {"username": "view", "password": "view"}
    assert teacher_may_edit_attrs(survey, viewer, "受験 3") == ""


def test_staff_login_can_save_attrs_but_not_lessons():
    survey = Survey(
        course=_course(),
        students=[_student("受験 1", "担当花子")],
        teachers=[],
        logins=ensure_staff_login(
            [LoginAccount(name="編集太郎", username="edit", can_edit=True, password="secret")]
        ),
    )
    staff = {"username": "staff", "password": "staff"}
    assert any(item.username == "staff" for item in survey.logins)
    assert STAFF_LOGIN.can_view_all is True
    assert STAFF_LOGIN.can_save_attrs is True
    assert STAFF_LOGIN.can_edit is False
    assert teacher_may_edit_attrs(survey, staff, "受験 1") == ""
    assert editor_may_change(survey, staff) == "編集権限がありません"


def test_principal_sees_campus_colleague_students():
    principal = Teacher(
        name="校長一郎",
        family_name="校長",
        role=Role.PRINCIPAL,
        duties={"四谷本部校": CampusDuty("四谷本部校", True)},
    )
    colleague = Teacher(
        name="担当花子",
        family_name="担当",
        role=Role.PART_TIME,
        duties={"四谷本部校": CampusDuty("四谷本部校", False)},
    )
    outsider = Teacher(
        name="別校舎太郎",
        family_name="別校舎",
        role=Role.PART_TIME,
        duties={"横浜校": CampusDuty("横浜校", False)},
    )
    survey = Survey(
        course=_course(),
        students=[
            _student("受験 A", "担当花子"),
            _student("受験 B", "別校舎太郎"),
            _student("受験 C", "校長一郎"),
        ],
        teachers=[principal, colleague, outsider],
        logins=[
            LoginAccount(name="校長一郎", username="principal", can_edit=False, password="p"),
        ],
    )
    visible = students_visible_to_teacher(survey, "校長一郎")
    assert visible == {"受験 A", "受験 C"}
    editor = {"username": "principal", "password": "p"}
    assert teacher_may_edit_attrs(survey, editor, "受験 A") == ""
    assert teacher_may_edit_attrs(survey, editor, "受験 C") == ""
    assert teacher_may_edit_attrs(survey, editor, "受験 B") == "担当外の生徒の属性は編集できません"


def test_upsert_keeps_name_spacing_and_other_columns(tmp_path):
    path = tmp_path / "attrs.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "生徒属性"
    sheet.append((None, "生徒名", "連続上限", "1日上限", "現状の担当講師", "入力完了"))
    sheet.append((None, "受験　1", 2, 2, "算数:千葉　誠 対面 四谷校", None))
    book.save(path)

    upsert_student_attrs(
        path,
        "受験 1",
        {
            "連続上限": 3,
            "1日上限": 4,
            "校舎移動": "なし",
            "対面OL同日受講": "なし",
            "連コマNG科目": "",
            "期限日": None,
            "期限の強さ": None,
            "空きコマ上限": 1,
            "通塾頻度": "ほどほど",
            "入力完了": "済",
        },
    )
    sheet = load_workbook(path)["生徒属性"]
    headers = {
        str(sheet.cell(1, col).value): col
        for col in range(1, (sheet.max_column or 1) + 1)
        if sheet.cell(1, col).value
    }
    assert sheet.cell(2, headers["生徒名"]).value == "受験　1"
    assert sheet.cell(2, headers["現状の担当講師"]).value == "算数:千葉　誠 対面 四谷校"
    assert sheet.cell(2, headers["連続上限"]).value == 3
    assert sheet.cell(2, headers["入力完了"]).value == "済"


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
    assert sheet.cell(2, headers["生徒名"]).value == "受験　3"
    assert sheet.cell(2, headers["入力完了"]).value == "済"
