from koma.current_teachers import (
    apply_current_teachers,
    outside_nominations,
    parse_current_teachers,
    teacher_issues,
)
from koma.model import CampusDuty, Contract, FaceStatus, Mode, Role, Student, Teacher


def _teacher(name: str, *campuses: str) -> Teacher:
    family = name.split()[0]
    duties = {campus: CampusDuty(campus, True) for campus in campuses}
    return Teacher(name=name, family_name=family, role=Role.PART_TIME, duties=duties)


def test_parse_current_teachers_reads_subject_blocks():
    parsed = parse_current_teachers(
        "算数:千葉　誠 対面 四谷校　国語:太田　陽光 対面 麻布十番校　理科:吉野　真治 対面 麻布十番校"
    )
    assert list(parsed) == ["算数", "国語", "理科"]
    assert parsed["算数"][0].teacher_name == "千葉 誠"
    assert parsed["算数"][0].mode == Mode.FACE
    assert parsed["算数"][0].campus == "四谷校"
    assert parsed["国語"][0].teacher_name == "太田 陽光"
    assert parsed["国語"][0].campus == "麻布十番校"


def test_apply_current_teachers_binds_face_and_same_teacher_for_online():
    chiba = _teacher("千葉 誠", "四谷校")
    student = Student(
        name="受験 1",
        source_id=1,
        campuses=("四谷校",),
        availability={},
        contracts=[
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="千葉先生",
                mode=Mode.FACE,
                count=2,
                teacher=None,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
            ),
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="千葉先生",
                mode=Mode.ONLINE,
                count=1,
                teacher=None,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
            ),
        ],
    )
    warnings: list[str] = []
    apply_current_teachers(
        student,
        parse_current_teachers("算数:千葉　誠 対面 四谷校"),
        [chiba],
        warnings,
        row=2,
    )
    assert warnings == []
    face = next(contract for contract in student.contracts if contract.mode == Mode.FACE)
    online = next(contract for contract in student.contracts if contract.mode == Mode.ONLINE)
    assert face.teacher is chiba
    assert face.campus == "四谷校"
    assert face.face_status == FaceStatus.FIXED
    assert online.teacher is chiba
    assert teacher_issues([student]) == []


def test_outside_nomination_flags_different_teacher():
    chiba = _teacher("千葉 誠", "四谷校")
    ota = _teacher("太田 陽光", "麻布十番校")
    usual = parse_current_teachers("算数:千葉　誠 対面 四谷校")["算数"]
    hit = outside_nominations(
        student_name="受験 1",
        subject="算数",
        survey_teacher_raw="太田先生",
        usual=usual,
        teachers=[chiba, ota],
    )
    assert hit is not None
    assert hit.survey_teacher == "太田 陽光"
    assert hit.usual_teachers == ("千葉 誠",)
    same = outside_nominations(
        student_name="受験 1",
        subject="算数",
        survey_teacher_raw="千葉",
        usual=usual,
        teachers=[chiba, ota],
    )
    assert same is None
