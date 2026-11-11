from openpyxl import Workbook

from koma.load_survey import (
    TeacherShare,
    _load_student_limits,
    _parse_multi_teacher_assignments,
    allocate_teacher_shares,
)
from koma.model import CampusDuty, Contract, FaceStatus, Mode, Role, Student, Teacher


def _teacher(name: str) -> Teacher:
    return Teacher(
        name=name,
        family_name=name.split()[0],
        role=Role.PART_TIME,
        duties={"四谷本部校": CampusDuty("四谷本部校", True)},
    )


def _student_with_contracts(
    name: str,
    *,
    subject: str,
    teacher_name: str,
    face: int = 0,
    online: int = 0,
    teacher: Teacher | None = None,
) -> Student:
    student = Student(name=name, source_id=1, campuses=("四谷本部校",), availability={})
    matched = teacher
    for count, mode in ((face, Mode.FACE), (online, Mode.ONLINE)):
        if count <= 0:
            continue
        status = FaceStatus.FIXED if mode == Mode.FACE and matched is not None else FaceStatus.TEACHER_UNKNOWN
        campus = "四谷本部校" if mode == Mode.FACE and matched is not None else None
        student.contracts.append(
            Contract(
                student_name=name,
                subject=subject,
                teacher_name=teacher_name,
                mode=mode,
                count=count,
                teacher=matched,
                face_status=status,
                campus=campus,
                campus_candidates=("四谷本部校",) if campus else (),
            )
        )
    return student


def test_parser_reads_ratio_and_mode_orders():
    warnings: list[str] = []
    parsed = _parse_multi_teacher_assignments(
        "算数:吉岡3,江田6　国語:吉野 OL 2 森 対面 3",
        2,
        warnings,
    )
    assert warnings == []
    assert parsed["算数"] == [
        TeacherShare("吉岡", 3),
        TeacherShare("江田", 6),
    ]
    assert parsed["国語"] == [
        TeacherShare("吉野", 2, Mode.ONLINE),
        TeacherShare("森", 3, Mode.FACE),
    ]


def test_parser_allows_glued_tokens_and_spaces():
    warnings: list[str] = []
    parsed = _parse_multi_teacher_assignments(
        "算数:吉岡OL1,吉岡 対面 2",
        2,
        warnings,
    )
    assert warnings == []
    assert parsed["算数"] == [
        TeacherShare("吉岡", 1, Mode.ONLINE),
        TeacherShare("吉岡", 2, Mode.FACE),
    ]


def test_ratio_when_written_total_differs_from_survey():
    allocated = allocate_teacher_shares(
        face_total=8,
        online_total=4,
        survey_teachers=["江田"],
        shares=[TeacherShare("吉岡", 3), TeacherShare("江田", 6)],
    )
    assert allocated[("吉岡", Mode.FACE)] + allocated[("江田", Mode.FACE)] == 8
    assert allocated[("吉岡", Mode.ONLINE)] + allocated[("江田", Mode.ONLINE)] == 4
    assert (
        allocated.get(("吉岡", Mode.FACE), 0) + allocated.get(("吉岡", Mode.ONLINE), 0) == 4
    )
    assert (
        allocated.get(("江田", Mode.FACE), 0) + allocated.get(("江田", Mode.ONLINE), 0) == 8
    )


def test_partial_written_teacher_keeps_count_and_gives_remainder():
    allocated = allocate_teacher_shares(
        face_total=9,
        online_total=0,
        survey_teachers=["江田"],
        shares=[TeacherShare("吉岡", 3)],
    )
    assert allocated == {("吉岡", Mode.FACE): 3, ("江田", Mode.FACE): 6}


def test_moded_partial_keeps_written_and_splits_remainder_by_mode():
    allocated = allocate_teacher_shares(
        face_total=5,
        online_total=3,
        survey_teachers=["江田"],
        shares=[
            TeacherShare("吉岡", 1, Mode.ONLINE),
            TeacherShare("吉岡", 2, Mode.FACE),
        ],
    )
    assert allocated == {
        ("吉岡", Mode.FACE): 2,
        ("吉岡", Mode.ONLINE): 1,
        ("江田", Mode.FACE): 3,
        ("江田", Mode.ONLINE): 2,
    }


def test_sheet_rewrites_contracts_from_multi_teacher_column():
    yoshioka = _teacher("吉岡")
    eda = _teacher("江田")
    student = _student_with_contracts(
        "受験 1",
        subject="算数",
        teacher_name="江田",
        face=5,
        online=3,
        teacher=eda,
    )
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "同一科目複数担当割り当て"))
    sheet.append((None, "受験　1", "算数:吉岡OL1,吉岡 対面 2"))
    warnings: list[str] = []
    _load_student_limits(sheet, [student], warnings, teachers=[yoshioka, eda])
    by_key = {
        (contract.teacher_name, contract.mode, contract.subject): contract.count
        for contract in student.contracts
    }
    assert by_key[("吉岡", Mode.FACE, "算数")] == 2
    assert by_key[("吉岡", Mode.ONLINE, "算数")] == 1
    assert by_key[("江田", Mode.FACE, "算数")] == 3
    assert by_key[("江田", Mode.ONLINE, "算数")] == 2
    assert warnings == []
