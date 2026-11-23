from koma.current_teachers import (
    apply_current_teachers,
    auto_approve_survey_teachers,
    gate_contracts_to_assigned_teachers,
    mark_outside_teacher_requests,
    outside_nominations,
    parse_current_teachers,
    resolve_assigned_teacher_names,
    split_survey_teacher_names,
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


def test_parse_current_teachers_reads_two_teachers_in_one_subject():
    parsed = parse_current_teachers(
        "算数:千葉　誠 対面 四谷校　太田　陽光 対面 お茶の水校　国語:吉野　真治 対面 麻布十番校"
    )
    assert [item.teacher_name for item in parsed["算数"]] == ["千葉 誠", "太田 陽光"]
    assert parsed["算数"][0].campus == "四谷校"
    assert parsed["算数"][1].campus == "お茶の水校"
    assert parsed["国語"][0].teacher_name == "吉野 真治"


def test_apply_current_teachers_binds_each_of_two_teachers():
    chiba = _teacher("千葉 誠", "四谷校")
    ota = _teacher("太田 陽光", "お茶の水校")
    student = Student(
        name="受験 1",
        source_id=1,
        campuses=("四谷校", "お茶の水校"),
        availability={},
        contracts=[
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="千葉",
                mode=Mode.FACE,
                count=2,
                teacher=None,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
            ),
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="太田",
                mode=Mode.FACE,
                count=1,
                teacher=None,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
            ),
        ],
    )
    warnings: list[str] = []
    parsed = parse_current_teachers("算数:千葉　誠 対面 四谷校　太田　陽光 対面 お茶の水校")
    apply_current_teachers(student, parsed, [chiba, ota], warnings, row=2)
    assert warnings == []
    by_teacher = {contract.teacher_name: contract for contract in student.contracts}
    assert by_teacher["千葉 誠"].campus == "四谷校"
    assert by_teacher["太田 陽光"].campus == "お茶の水校"
    assert set(resolve_assigned_teacher_names(parsed, [chiba, ota])["算数"]) == {
        "千葉 誠",
        "太田 陽光",
    }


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


def test_apply_current_teachers_converts_face_to_online_when_assign_says_ol():
    """現状の担当が OL なら、アンケート対面コマも同じ講師のOLにする。"""
    yoshioka = _teacher("吉岡 英慈", "四谷校")
    student = Student(
        name="枝廣 栄舞",
        source_id=1,
        campuses=(),
        availability={},
        contracts=[
            Contract(
                student_name="枝廣 栄舞",
                subject="算数",
                teacher_name="吉岡",
                mode=Mode.FACE,
                count=2,
                teacher=None,
                face_status=FaceStatus.NO_OVERLAP,
                campus=None,
            ),
        ],
    )
    warnings: list[str] = []
    apply_current_teachers(
        student,
        parse_current_teachers("算数:吉岡　英慈 OL 四谷校"),
        [yoshioka],
        warnings,
        row=2,
    )
    assert warnings == []
    assert len(student.contracts) == 1
    assert student.contracts[0].mode == Mode.ONLINE
    assert student.contracts[0].count == 2
    assert student.contracts[0].teacher is yoshioka


def test_outside_nomination_flags_different_teacher():
    chiba = _teacher("千葉 誠", "四谷校")
    ota = _teacher("太田 陽光", "麻布十番校")
    usual = parse_current_teachers("算数:千葉　誠 対面 四谷校")["算数"]
    hits = outside_nominations(
        student_name="受験 1",
        subject="算数",
        survey_teacher_raw="太田先生",
        usual=usual,
        teachers=[chiba, ota],
    )
    assert len(hits) == 1
    assert hits[0].survey_teacher == "太田 陽光"
    assert hits[0].usual_teachers == ("千葉 誠",)
    same = outside_nominations(
        student_name="受験 1",
        subject="算数",
        survey_teacher_raw="千葉",
        usual=usual,
        teachers=[chiba, ota],
    )
    assert same == []


def test_repeated_subject_blocks_merge_and_multi_survey_ok():
    yoshioka = _teacher("吉岡 英慈", "四谷校")
    takada = _teacher("高田 いさむ", "代々木校")
    parsed = parse_current_teachers(
        "算数:吉岡　英慈 対面 四谷校 算数:高田　いさむ 対面 代々木校 国語:長門　明 対面 代々木校"
    )
    assert [item.teacher_name for item in parsed["算数"]] == ["吉岡 英慈", "高田 いさむ"]
    usual = parsed["算数"]
    teachers = [yoshioka, takada]
    assert split_survey_teacher_names("高田,吉岡", teachers) == ["高田 いさむ", "吉岡 英慈"]
    assert split_survey_teacher_names("高田、吉岡", teachers) == ["高田 いさむ", "吉岡 英慈"]
    assert split_survey_teacher_names("高田　吉岡", teachers) == ["高田 いさむ", "吉岡 英慈"]
    assert (
        outside_nominations(
            student_name="受験 1",
            subject="算数",
            survey_teacher_raw="高田,吉岡",
            usual=usual,
            teachers=teachers,
        )
        == []
    )
    student = Student(
        name="受験 1",
        source_id=1,
        campuses=("四谷校", "代々木校"),
        availability={},
        contracts=[
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="高田,吉岡",
                mode=Mode.FACE,
                count=2,
                teacher=None,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
            )
        ],
    )
    mark_outside_teacher_requests(student, parsed, teachers)
    assert student.outside_teacher_request is False
    assert student.outside_nominations == []


def test_gate_drops_survey_only_teacher_until_assigned():
    chiba = _teacher("千葉 誠", "四谷校")
    ota = _teacher("太田 陽光", "麻布十番校")
    student = Student(
        name="受験 1",
        source_id=1,
        campuses=("四谷校",),
        availability={},
        contracts=[
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="太田 陽光",
                mode=Mode.FACE,
                count=2,
                teacher=ota,
                face_status=FaceStatus.FIXED,
                campus="麻布十番校",
            )
        ],
    )
    parsed = parse_current_teachers("算数:千葉　誠 対面 四谷校")
    mark_outside_teacher_requests(student, parsed, [chiba, ota])
    assert student.outside_teacher_request is True
    assert student.outside_nominations[0]["surveyTeacher"] == "太田 陽光"
    assert student.outside_nominations[0]["subject"] == "算数"
    apply_current_teachers(student, parsed, [chiba, ota], [], row=2)
    student.assigned_teachers = resolve_assigned_teacher_names(parsed, [chiba, ota])
    gate_contracts_to_assigned_teachers(student)
    assert student.contracts[0].teacher is chiba
    assert student.assigned_teachers["算数"] == ("千葉 誠",)

    only_survey = Student(
        name="受験 2",
        source_id=2,
        campuses=("麻布十番校",),
        availability={},
        contracts=[
            Contract(
                student_name="受験 2",
                subject="国語",
                teacher_name="太田 陽光",
                mode=Mode.FACE,
                count=1,
                teacher=ota,
                face_status=FaceStatus.FIXED,
                campus="麻布十番校",
            )
        ],
    )
    only_survey.assigned_teachers = {}
    # 講師名が無い／結び付かない契約だけ組まない
    blank = Student(
        name="受験 3",
        source_id=3,
        campuses=("麻布十番校",),
        availability={},
        contracts=[
            Contract(
                student_name="受験 3",
                subject="国語",
                teacher_name="",
                mode=Mode.FACE,
                count=1,
                teacher=None,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
            )
        ],
    )
    blank.assigned_teachers = {}
    gate_contracts_to_assigned_teachers(blank)
    assert blank.contracts[0].teacher is None
    assert blank.contracts[0].count == 1

    # アンケートだけの科目は自動許可し、他科目と同講師の校舎へ寄せる
    yoshino = _teacher("吉野 真治", "四谷校", "御茶ノ水校")
    iwamoto = Student(
        name="岩本 勁人",
        source_id=4,
        campuses=("東京校", "御茶ノ水校"),
        availability={},
        assigned_teachers={"算数": ("吉野 真治",), "社会": ("吉野 真治",)},
        contracts=[
            Contract(
                student_name="岩本 勁人",
                subject="算数",
                teacher_name="吉野 真治",
                mode=Mode.FACE,
                count=4,
                teacher=yoshino,
                face_status=FaceStatus.FIXED,
                campus="御茶ノ水校",
            ),
            Contract(
                student_name="岩本 勁人",
                subject="国語",
                teacher_name="吉野 真治",
                mode=Mode.FACE,
                count=3,
                teacher=yoshino,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
            ),
            Contract(
                student_name="岩本 勁人",
                subject="社会",
                teacher_name="吉野 真治",
                mode=Mode.FACE,
                count=2,
                teacher=yoshino,
                face_status=FaceStatus.FIXED,
                campus="御茶ノ水校",
            ),
        ],
    )
    assert auto_approve_survey_teachers(iwamoto, [yoshino]) == ["国語"]
    gate_contracts_to_assigned_teachers(iwamoto)
    kokugo = next(c for c in iwamoto.contracts if c.subject == "国語")
    assert kokugo.teacher is yoshino
    assert kokugo.face_status == FaceStatus.FIXED
    assert kokugo.campus == "御茶ノ水校"
    assert iwamoto.assigned_teachers["国語"] == ("吉野 真治",)

    only_survey.assigned_teachers = {}
    assert auto_approve_survey_teachers(only_survey, [ota]) == ["国語"]
    gate_contracts_to_assigned_teachers(only_survey)
    assert only_survey.contracts[0].teacher is ota
    assert only_survey.contracts[0].campus == "麻布十番校"
