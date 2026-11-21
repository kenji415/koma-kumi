from koma.count_deltas import CountDelta, apply_count_deltas, parse_count_deltas
from koma.model import Contract, FaceStatus, Mode, Student


def _student_with_math_kokugo() -> Student:
    return Student(
        name="受験 1",
        source_id=1,
        campuses=("四谷校",),
        availability={},
        contracts=[
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="千葉 誠",
                mode=Mode.FACE,
                count=3,
                teacher=None,
                face_status=FaceStatus.FIXED,
                campus="四谷校",
            ),
            Contract(
                student_name="受験 1",
                subject="算数",
                teacher_name="千葉 誠",
                mode=Mode.ONLINE,
                count=1,
                teacher=None,
                face_status=FaceStatus.FIXED,
                campus=None,
            ),
            Contract(
                student_name="受験 1",
                subject="国語",
                teacher_name="太田 陽光",
                mode=Mode.FACE,
                count=2,
                teacher=None,
                face_status=FaceStatus.FIXED,
                campus="四谷校",
            ),
        ],
    )


def test_parse_count_deltas_reads_plus_minus_and_each():
    warnings: list[str] = []
    items = parse_count_deltas("国語＋2,算数-1,各＋1", 2, warnings)
    assert warnings == []
    assert items == (
        CountDelta("国語", 2),
        CountDelta("算数", -1),
        CountDelta(None, 1),
    )


def test_apply_adds_only_and_keeps_minus_as_note():
    student = _student_with_math_kokugo()
    warnings: list[str] = []
    apply_count_deltas(
        student,
        (
            CountDelta("国語", 2),
            CountDelta("算数", -1),
            CountDelta(None, 1),
        ),
        warnings,
        row=2,
    )
    by_key = {(c.subject, c.mode): c.count for c in student.contracts}
    # 算数: 元4に各+1 → 5（マイナスは反映しない）
    assert by_key[("算数", Mode.FACE)] + by_key[("算数", Mode.ONLINE)] == 5
    # 国語: 元2 +2 +各1 → 5
    assert by_key[("国語", Mode.FACE)] == 5
    assert any("減らさず" in warning for warning in warnings)
