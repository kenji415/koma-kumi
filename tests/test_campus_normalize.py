from koma.campuses import (
    PLCODE_TO_CAMPUS,
    campus_columns_from_headers,
    duty_campus,
    normalize_campus,
    rename_plcode_header_row,
)
from koma.current_teachers import apply_current_teachers, parse_current_teachers
from koma.model import CampusDuty, Contract, FaceStatus, Mode, Role, Student, Teacher


def test_normalize_yotsuya_alias():
    assert normalize_campus("四谷本部校") == "四谷校"
    assert normalize_campus("四谷校") == "四谷校"
    assert PLCODE_TO_CAMPUS["plcode_14"] == "四谷校"


def test_plcode_17_is_ochanomizu():
    assert PLCODE_TO_CAMPUS["plcode_17"] == "御茶ノ水校"
    assert PLCODE_TO_CAMPUS["plcode_8"] == "御茶ノ水校"
    assert PLCODE_TO_CAMPUS["plcode_5"] == "東京校"


def test_rename_plcode_header_row():
    headers = ["id", "plcode_1", "plcode_14", "plcode_17", "message"]
    new_headers, renames = rename_plcode_header_row(headers)
    assert new_headers == ["id", "代々木校", "四谷校", "御茶ノ水校", "message"]
    assert renames == [
        ("plcode_1", "代々木校"),
        ("plcode_14", "四谷校"),
        ("plcode_17", "御茶ノ水校"),
    ]


def test_campus_name_headers_read_without_plcode():
    headers = {"代々木校": 5, "四谷校": 6, "御茶ノ水校": 7}
    assert campus_columns_from_headers(headers) == [
        ("代々木校", 5),
        ("四谷校", 6),
        ("御茶ノ水校", 7),
    ]


def test_assigned_yotsuya_short_name_binds_to_yoshioka():
    yoshioka = Teacher(
        name="吉岡 英慈",
        family_name="吉岡",
        role=Role.MANAGER,
        duties={"四谷校": CampusDuty("四谷校", can_unlock=True)},
    )
    student = Student(
        name="石綿 寛輝",
        source_id=1,
        campuses=(),
        availability={},
        contracts=[
            Contract(
                student_name="石綿 寛輝",
                subject="算数",
                teacher_name="吉岡",
                mode=Mode.FACE,
                count=3,
                teacher=None,
                face_status=FaceStatus.NO_OVERLAP,
                campus=None,
            )
        ],
    )
    warnings: list[str] = []
    apply_current_teachers(
        student,
        parse_current_teachers("算数:吉岡　英慈 対面 四谷本部校"),
        [yoshioka],
        warnings,
        row=2,
    )
    assert warnings == []
    assert student.contracts[0].face_status == FaceStatus.FIXED
    assert student.contracts[0].campus == "四谷校"
    assert duty_campus(yoshioka, "四谷本部校") == "四谷校"
