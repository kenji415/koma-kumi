from datetime import date

from koma.desks import ol_desk_counts, ol_desk_parts, ol_desk_problem


def _row(**extra):
    row = {
        "student": "生徒A",
        "teacher": "講師A",
        "mode": "オンライン",
        "campus": "四谷本部校",
        "date": "2026-07-21",
        "period": 2,
    }
    row.update(extra)
    return row


def test_ol_desk_counts_teacher_only():
    rows = [
        _row(teacher="講師A"),
        _row(teacher="講師B", student="生徒B"),
    ]
    assert ol_desk_counts(rows, day=date(2026, 7, 21), period=2) == {"四谷本部校": 2}


def test_ol_desk_counts_student_staying_for_adjacent_face():
    rows = [
        _row(mode="オンライン", period=2, teacher="講師A", student="生徒A"),
        _row(mode="対面", period=3, teacher="講師B", student="生徒A"),
    ]
    teachers, students = ol_desk_parts(rows, day=date(2026, 7, 21), period=2)
    assert teachers["四谷本部校"] == {"講師A"}
    assert students["四谷本部校"] == {"生徒A"}
    assert ol_desk_counts(rows, day=date(2026, 7, 21), period=2) == {"四谷本部校": 2}


def test_ol_desk_ignores_online_without_adjacent_face():
    rows = [_row(mode="オンライン", period=2)]
    assert ol_desk_counts(rows, day=date(2026, 7, 21), period=2) == {"四谷本部校": 1}
    teachers, students = ol_desk_parts(rows, day=date(2026, 7, 21), period=2)
    assert students == {}


def test_ol_desk_problem_when_student_desk_fills_cap():
    rows = [
        _row(mode="オンライン", period=2, teacher="講師A", student="生徒A"),
        _row(mode="対面", period=1, teacher="講師B", student="生徒A"),
        _row(mode="オンライン", period=2, teacher="講師C", student="生徒B", campus="四谷本部校"),
    ]
    assert (
        ol_desk_problem(rows, {"四谷本部校": 2}, day=date(2026, 7, 21), periods=[2])
        == "OL卓が埋まっています"
    )
    assert ol_desk_problem(rows, {"四谷本部校": 3}, day=date(2026, 7, 21), periods=[2]) == ""
