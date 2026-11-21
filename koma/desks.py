"""校舎OL卓の数え方。

講師がオンラインをする卓に加え、対面の直後／直前にオンライン
（個別・集団・少人数）を受ける生徒が校舎に残る分も卓を使う。
"""

from __future__ import annotations

from datetime import date

from koma.model import Mode, Placement


def ol_desk_parts(
    rows: list[dict],
    *,
    day: date,
    period: int,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """その日時の (校舎→オンライン講師, 校舎→校舎残りのOL生徒)。"""
    iso = day.isoformat()
    teachers_by_campus: dict[str, set[str]] = {}
    online_students: set[str] = set()
    face_campuses: dict[str, set[str]] = {}
    for row in rows:
        if (row.get("date") or "") != iso or not row.get("period"):
            continue
        slot = int(row["period"])
        mode = row.get("mode") or ""
        campus = (row.get("campus") or "").strip()
        teacher = (row.get("teacher") or "").strip()
        student = (row.get("student") or "").strip()
        if mode == "オンライン" and slot == period:
            if campus and teacher:
                teachers_by_campus.setdefault(campus, set()).add(teacher)
            if student:
                online_students.add(student)
        elif mode == "対面" and campus and student and abs(slot - period) == 1:
            face_campuses.setdefault(student, set()).add(campus)
    students_by_campus: dict[str, set[str]] = {}
    for student in online_students:
        for campus in face_campuses.get(student, ()):
            students_by_campus.setdefault(campus, set()).add(student)
    return teachers_by_campus, students_by_campus


def ol_desk_counts(
    rows: list[dict],
    *,
    day: date,
    period: int,
) -> dict[str, int]:
    """その日時の校舎 → 卓使用数（オンライン講師 + 校舎残りのOL生徒）。"""
    teachers, students = ol_desk_parts(rows, day=day, period=period)
    campuses = set(teachers) | set(students)
    return {
        campus: len(teachers.get(campus, ())) + len(students.get(campus, ()))
        for campus in campuses
    }


def placements_as_rows(placements: list[Placement]) -> list[dict]:
    rows: list[dict] = []
    for item in placements:
        rows.append(
            {
                "student": item.lesson.student,
                "teacher": item.lesson.teacher,
                "mode": "対面" if item.lesson.mode == Mode.FACE else "オンライン",
                "campus": item.lesson.campus or "",
                "date": item.slot.day.isoformat(),
                "period": item.slot.period,
                "group": bool(item.lesson.group),
            }
        )
    return rows


def ol_desk_problem(
    rows: list[dict],
    desks: dict[str, int],
    *,
    day: date,
    periods: list[int] | None = None,
) -> str:
    """卓上限を超えていれば理由文。"""
    if not desks:
        return ""
    check = periods if periods is not None else list(range(1, 9))
    for period in check:
        for campus, used in ol_desk_counts(rows, day=day, period=period).items():
            limit = desks.get(campus)
            if limit is not None and used > limit:
                return "OL卓が埋まっています"
    return ""


def ol_desk_ok_for_placements(
    placements: list[Placement],
    desks: dict[str, int],
    *,
    day: date,
    period: int,
) -> bool:
    if not desks:
        return True
    rows = placements_as_rows(placements)
    return not ol_desk_problem(rows, desks, day=day, periods=[period])
