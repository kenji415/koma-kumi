"""NG組合せ。対面の二人きり禁止と、生徒同士の顔合わせ禁止。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from koma.model import Mode, Placement, Role, Student, Teacher

EMPLOYEE_PRESENCE_SPAN = 6

GENDER_ALONE_MESSAGE = (
    "非常勤の男講師と女生徒の対面は、同校舎同時限に他の対面講師か在籍社員が必要です"
)
EXPLICIT_ALONE_MESSAGE = "二人きり対面NGのため、同校舎同時限に他の対面講師か在籍社員が必要です"


@dataclass(frozen=True)
class NgRules:
    alone_pairs: frozenset[tuple[str, str]] = frozenset()
    meet_pairs: frozenset[frozenset[str]] = frozenset()

    def to_payload(self) -> dict:
        return {
            "alone": [[teacher, student] for teacher, student in sorted(self.alone_pairs)],
            "meet": [sorted(pair) for pair in sorted(self.meet_pairs, key=lambda item: sorted(item))],
        }

    @classmethod
    def from_payload(cls, raw: dict | None) -> NgRules:
        if not raw:
            return cls()
        alone = frozenset((str(a), str(b)) for a, b in (raw.get("alone") or []) if a and b)
        meet = frozenset(frozenset(str(name) for name in pair if name) for pair in (raw.get("meet") or []))
        meet = frozenset(pair for pair in meet if len(pair) == 2)
        return cls(alone_pairs=alone, meet_pairs=meet)


def is_alone_pair(rules: NgRules, teacher: str, student: str) -> bool:
    return (teacher, student) in rules.alone_pairs


def gender_needs_chaperone(teacher: Teacher | None, student: Student | None) -> bool:
    """非常勤の男講師 × 女生徒の対面は付き添い必須。社員・校長・管理は対象外。"""
    if teacher is None or student is None:
        return False
    if teacher.role != Role.PART_TIME:
        return False
    if teacher.gender != "男":
        return False
    if student.gender != "女":
        return False
    return True


def requires_chaperone(
    rules: NgRules,
    teacher_name: str,
    student_name: str,
    *,
    teachers: dict[str, Teacher] | None = None,
    students: dict[str, Student] | None = None,
) -> str:
    """付き添い必須なら理由文、不要なら空文字。"""
    if is_alone_pair(rules, teacher_name, student_name):
        return EXPLICIT_ALONE_MESSAGE
    teacher = (teachers or {}).get(teacher_name)
    student = (students or {}).get(student_name)
    if gender_needs_chaperone(teacher, student):
        return GENDER_ALONE_MESSAGE
    return ""


def is_meet_pair(rules: NgRules, left: str, right: str) -> bool:
    if not left or not right or left == right:
        return False
    return frozenset({left, right}) in rules.meet_pairs


def expanded_presence(periods: set[int]) -> set[int]:
    """対面コマがある校舎での在籍時限。空きコマも含め、先頭〜末尾を在籍とみなす。"""
    if not periods:
        return set()
    start = min(periods)
    end = max(periods)
    return set(range(start, end + 1))


def face_teacher_periods(
    entries: list[dict],
    *,
    day: date,
    campus: str,
    skip=None,
) -> dict[str, set[int]]:
    """その日・校舎の対面授業を講師ごとにまとめる。"""
    found: dict[str, set[int]] = {}
    iso = day.isoformat()
    for row in entries:
        if skip is not None and row is skip:
            continue
        if (row.get("mode") or "") != "対面":
            continue
        if (row.get("campus") or "") != campus:
            continue
        if row.get("date") != iso or not row.get("period"):
            continue
        teacher = row.get("teacher") or ""
        if not teacher:
            continue
        found.setdefault(teacher, set()).add(int(row["period"]))
    return found


def employee_names(teachers: list[Teacher] | dict[str, Teacher]) -> set[str]:
    if isinstance(teachers, dict):
        items = teachers.values()
    else:
        items = teachers
    return {
        teacher.name
        for teacher in items
        if teacher.role in {Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER}
    }


def has_chaperone(
    entries: list[dict],
    *,
    teacher: str,
    campus: str,
    day: date,
    period: int,
    employees: set[str],
    skip=None,
) -> bool:
    """同一校舎・同時限に、本人以外の対面講師がいる／社員が在籍していれば真。"""
    if not campus:
        return False
    by_teacher = face_teacher_periods(entries, day=day, campus=campus, skip=skip)
    for name, periods in by_teacher.items():
        if name == teacher:
            continue
        if period in periods:
            return True
    for name in employees:
        if name == teacher:
            continue
        present = expanded_presence(by_teacher.get(name, set()))
        if period in present:
            return True
    return False


UNLOCK_MESSAGE = "鍵なし非常勤のため、同校舎に社員の在籍が必要です"


def has_staff_presence(
    entries: list[dict],
    *,
    campus: str,
    day: date,
    period: int,
    employees: set[str],
    skip=None,
) -> bool:
    """同校舎に社員／校長／管理が在籍（対面の幅 or 同時限OL）していれば真。"""
    if not campus or not employees:
        return False
    by_teacher = face_teacher_periods(entries, day=day, campus=campus, skip=skip)
    for name in employees:
        present = expanded_presence(by_teacher.get(name, set()))
        if period in present:
            return True
    iso = day.isoformat()
    for row in entries:
        if skip is not None and row is skip:
            continue
        if (row.get("mode") or "") != "オンライン":
            continue
        if (row.get("campus") or "") != campus:
            continue
        if row.get("date") != iso or int(row.get("period") or 0) != period:
            continue
        if (row.get("teacher") or "") in employees:
            return True
    return False


def unlock_problem(
    entries: list[dict],
    lesson: dict,
    day: date,
    period: int,
    employees: set[str],
    *,
    teachers: dict[str, Teacher] | None = None,
) -> str:
    """鍵なし講師の対面／OLで、社員在籍が無ければ理由文。"""
    from koma.campuses import needs_staff_unlock

    mode = lesson.get("mode") or ""
    if mode not in {"対面", "オンライン"}:
        return ""
    teacher_name = lesson.get("teacher") or ""
    campus = lesson.get("campus") or ""
    teacher = (teachers or {}).get(teacher_name)
    if not needs_staff_unlock(teacher, campus):
        return ""
    picture = []
    for row in entries:
        if row is lesson:
            moved = dict(lesson)
            moved["date"] = day.isoformat()
            moved["period"] = period
            picture.append(moved)
        else:
            picture.append(row)
    if has_staff_presence(
        picture,
        campus=campus,
        day=day,
        period=period,
        employees=employees,
        skip=None,
    ):
        return ""
    return UNLOCK_MESSAGE


def alone_problem(
    entries: list[dict],
    lesson: dict,
    day: date,
    period: int,
    rules: NgRules,
    employees: set[str],
    *,
    teachers: dict[str, Teacher] | None = None,
    students: dict[str, Student] | None = None,
) -> str:
    if (lesson.get("mode") or "") != "対面":
        return ""
    teacher = lesson.get("teacher") or ""
    student = lesson.get("student") or ""
    campus = lesson.get("campus") or ""
    reason = requires_chaperone(
        rules,
        teacher,
        student,
        teachers=teachers,
        students=students,
    )
    if not reason:
        return ""
    picture = []
    for row in entries:
        if row is lesson:
            moved = dict(lesson)
            moved["date"] = day.isoformat()
            moved["period"] = period
            picture.append(moved)
        else:
            picture.append(row)
    if has_chaperone(
        picture,
        teacher=teacher,
        campus=campus,
        day=day,
        period=period,
        employees=employees,
        skip=None,
    ):
        return ""
    return reason


def meet_problem(
    entries: list[dict],
    lesson: dict,
    day: date,
    period: int,
    rules: NgRules,
) -> str:
    if (lesson.get("mode") or "") != "対面":
        return ""
    student = lesson.get("student") or ""
    campus = lesson.get("campus") or ""
    if not student or not campus or not rules.meet_pairs:
        return ""
    iso = day.isoformat()
    for row in entries:
        if row is lesson or (row.get("mode") or "") != "対面":
            continue
        if row.get("date") != iso or int(row.get("period") or 0) != period:
            continue
        if (row.get("campus") or "") != campus:
            continue
        other = row.get("student") or ""
        if is_meet_pair(rules, student, other):
            return f"顔合わせNGのため {other} と同じ校舎・時限の対面は不可です"
    return ""


def placement_face_teachers(
    placements: list[Placement],
    *,
    day: date,
    campus: str,
    period: int | None = None,
) -> dict[str, set[int]]:
    found: dict[str, set[int]] = {}
    for item in placements:
        if item.lesson.mode != Mode.FACE:
            continue
        if item.lesson.campus != campus or item.slot.day != day:
            continue
        if period is not None and item.slot.period != period:
            continue
        found.setdefault(item.lesson.teacher, set()).add(item.slot.period)
    return found
