"""カレンダー上の手動移動。上限は見ず、授業が成り立たなくなるものだけ止める。"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from koma.calendar_html import closed_marks, read_timetable, student_group_requests
from koma.campuses import normalize_campus
from koma.desks import ol_desk_problem
from koma.model import Mode, Role, Student, Survey, Teacher
from koma.ng_pairs import NgRules, alone_problem, employee_names, meet_problem, unlock_problem
from koma.student_attrs import attrs_payload

_WEEKDAYS = "月火水木金土日"
_MOVABLE = {"非常勤個別", "常勤個別"}


def codes_payload(survey: Survey) -> dict:
    """画面の CODES / CLOSED をサーバー側の最新アンケートから返す。"""
    facts = slot_facts(survey)
    return {
        "codes": {
            "students": facts.get("students") or {},
            "teachers": facts.get("teachers") or {},
        },
        "closed": closed_marks(survey),
    }


def _patch_schedule_json(path: Path, update) -> bool:
    """カレンダーHTMLの #schedule JSON を update(data) で書き換える。"""
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    match = re.search(
        r'(<script[^>]*id="schedule"[^>]*>)(.*?)(</script>)',
        text,
        re.S,
    )
    if match is None:
        return False
    try:
        data = json.loads(match.group(2))
    except json.JSONDecodeError:
        return False
    update(data)
    encoded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    path.write_text(
        text[: match.start(2)] + encoded + text[match.end(2) :],
        encoding="utf-8",
    )
    return True


def patch_calendar_availability(root: Path, survey: Survey) -> int:
    """カレンダーHTMLに埋め込まれた出勤・通塾コードを最新のアンケートに合わせる。"""
    payload = codes_payload(survey)
    codes = payload["codes"]
    closed = payload["closed"]
    updated = 0
    for path in root.rglob("カレンダー.html"):
        if _patch_schedule_json(
            path,
            lambda data: data.update({"codes": codes, "closed": closed}),
        ):
            updated += 1
    return updated


def sync_calendar_from_timetable(timetable: Path) -> bool:
    """時間割xlsxの内容を隣のカレンダー.htmlのentriesへ反映する。"""
    calendar = timetable.with_name("カレンダー.html")
    entries = read_timetable(timetable)

    def update(data: dict) -> None:
        data["entries"] = entries

    return _patch_schedule_json(calendar, update)


def slot_facts(survey: Survey) -> dict:
    """アンケートの時限コードと、校舎ごとのOL卓数。"""
    students = {
        student.name: {_slot_key(slot): code for slot, code in student.availability.items()}
        for student in survey.students
        if student.availability
    }
    teachers = {
        teacher.name: {_slot_key(slot): code for slot, code in teacher.availability.items()}
        for teacher in survey.teachers
        if teacher.role == Role.PART_TIME and teacher.availability
    }
    campuses = {
        *survey.course.online_desk_limits,
        *(campus for teacher in survey.teachers for campus in teacher.duties),
        *(campus for student in survey.students for campus in student.campuses),
    }
    teacher_kinds = {
        teacher.name: "非常勤個別" if teacher.role == Role.PART_TIME else "常勤個別"
        for teacher in survey.teachers
    }
    group_requests: dict[str, int] = {}
    for session in survey.group_sessions:
        name = session.teacher.name if session.teacher is not None else session.teacher_name
        if name:
            group_requests[name] = group_requests.get(name, 0) + 1
    # 現状の担当などで確定した対面校舎（生徒 → 科目|講師 / 講師 → 校舎）
    face_campuses: dict[str, dict[str, str]] = {}
    for student in survey.students:
        by_key: dict[str, str] = {}
        for contract in student.contracts:
            if contract.mode != Mode.FACE or not contract.campus or contract.count <= 0:
                continue
            teacher = contract.teacher.name if contract.teacher is not None else contract.teacher_name
            if not teacher:
                continue
            by_key[f"{contract.subject}|{teacher}"] = contract.campus
            by_key.setdefault(teacher, contract.campus)
        if by_key:
            face_campuses[student.name] = by_key
    return {
        "courseName": survey.course.name,
        "students": students,
        "teachers": teachers,
        "desks": dict(survey.course.online_desk_limits),
        "campuses": sorted(campuses),
        "roster": {
            # 講師は講師属性シートの行順を保つ（五十音ソートしない）
            "teachers": list(
                dict.fromkeys(teacher.name for teacher in survey.teachers if teacher.name)
            ),
            "students": sorted(student.name for student in survey.students),
            "teacherKinds": teacher_kinds,
            "studentCampuses": {
                student.name: list(student.campuses) for student in survey.students if student.campuses
            },
        },
        "assignedTeachers": {
            student.name: {
                subject: list(names) for subject, names in student.assigned_teachers.items() if names
            }
            for student in survey.students
            if student.assigned_teachers
        },
        "faceCampuses": face_campuses,
        "teacherMeta": {
            teacher.name: {
                "role": teacher.role.value,
                "campuses": list(teacher.work_campuses),
                "unlockCampuses": [
                    campus for campus, duty in teacher.duties.items() if duty.can_unlock
                ],
                "gender": teacher.gender or "",
                "maxGapBetween": teacher.max_gap_between,
                "maxWaitTotal": teacher.max_wait_total,
            }
            for teacher in survey.teachers
        },
        "studentGenders": {
            student.name: student.gender
            for student in survey.students
            if student.gender
        },
        "outsideTeacherStudents": sorted(
            student.name for student in survey.students if student.outside_teacher_request
        ),
        "outsideNominations": {
            student.name: list(student.outside_nominations)
            for student in survey.students
            if student.outside_nominations
        },
        "surveyPendingStudents": sorted(
            student.name for student in survey.students if student.source_id is None
        ),
        "surveyPendingTeachers": sorted(
            teacher.name
            for teacher in survey.teachers
            if teacher.role == Role.PART_TIME and teacher.availability is None
        ),
        "studentMessages": {
            student.name: student.message
            for student in survey.students
            if (student.message or "").strip()
        },
        "teacherMessages": {
            teacher.name: teacher.message
            for teacher in survey.teachers
            if (teacher.message or "").strip()
        },
        "courseStart": survey.course.start.isoformat(),
        "courseEnd": survey.course.end.isoformat(),
        "employeeHolidayCount": int(survey.course.employee_holiday_count),
        "groupRequests": group_requests,
        "studentGroupRequests": student_group_requests(survey.group_sessions),
        "logins": [
            {
                "name": account.name,
                "username": account.username,
                "canEdit": account.can_edit,
                "canViewAll": bool(account.can_view_all or account.can_edit),
                "canSaveAttrs": bool(account.can_save_attrs or account.can_edit),
                "password": account.password,
            }
            for account in survey.logins
        ],
        "studentAttrs": attrs_payload(survey),
        "ng": (survey.ng or NgRules()).to_payload()
        if getattr(survey, "ng", None) is not None
        else NgRules().to_payload(),
        "employees": sorted(employee_names(survey.teachers)),
    }


def editor_may_change(survey: Survey, editor: dict | None) -> str:
    """編集保存してよい相手なら空文字。だめなら理由。"""
    if not survey.logins:
        return ""
    if not editor:
        return "ログインしてください"
    username = str(editor.get("username") or editor.get("name") or "").strip()
    password = str(editor.get("password") or "")
    for account in survey.logins:
        if account.username == username and account.password == password:
            if account.can_edit:
                return ""
            return "編集権限がありません"
    return "ログイン情報が違います"


def move_problem(
    entries: list[dict],
    lesson: dict,
    day: date,
    period: int,
    *,
    student_codes: dict[str, dict[str, int]],
    teacher_codes: dict[str, dict[str, int]],
    desks: dict[str, int],
    ng: dict | None = None,
    employees: list[str] | None = None,
    teachers: dict[str, Teacher] | None = None,
    students: dict[str, Student] | None = None,
) -> str:
    """動かせない理由。空なら動かしてよい。コマ数や連続、空きの上限は見ない。"""
    if lesson.get("kind") not in _MOVABLE:
        return "このコマは動かせません"
    if lesson.get("date") == day.isoformat() and lesson.get("period") == period:
        return ""
    return _slot_problem(
        entries,
        lesson,
        day,
        period,
        student_codes=student_codes,
        teacher_codes=teacher_codes,
        desks=desks,
        ng=ng,
        employees=employees,
        teachers=teachers,
        students=students,
    )


def swap_problem(
    entries: list[dict],
    left: dict,
    right: dict,
    *,
    student_codes: dict[str, dict[str, int]],
    teacher_codes: dict[str, dict[str, int]],
    desks: dict[str, int],
    ng: dict | None = None,
    employees: list[str] | None = None,
    teachers: dict[str, Teacher] | None = None,
    students: dict[str, Student] | None = None,
) -> str:
    """2コマを入れ替えてよいか。相手が空ける時限は、入れ替え後の位置で見る。"""
    if left is right:
        return ""
    if left.get("kind") not in _MOVABLE or right.get("kind") not in _MOVABLE:
        return "このコマは動かせません"
    picture: list[dict] = []
    moved_left = dict(left)
    moved_right = dict(right)
    moved_left["date"] = right.get("date")
    moved_left["period"] = right.get("period")
    moved_right["date"] = left.get("date")
    moved_right["period"] = left.get("period")
    for row in entries:
        if row is left:
            picture.append(moved_left)
        elif row is right:
            picture.append(moved_right)
        else:
            picture.append(row)
    first = _slot_problem(
        picture,
        moved_left,
        date.fromisoformat(str(moved_left["date"])),
        int(moved_left["period"]),
        student_codes=student_codes,
        teacher_codes=teacher_codes,
        desks=desks,
        ng=ng,
        employees=employees,
        teachers=teachers,
        students=students,
    )
    if first:
        return _named(left, first)
    second = _slot_problem(
        picture,
        moved_right,
        date.fromisoformat(str(moved_right["date"])),
        int(moved_right["period"]),
        student_codes=student_codes,
        teacher_codes=teacher_codes,
        desks=desks,
        ng=ng,
        employees=employees,
        teachers=teachers,
        students=students,
    )
    if second:
        return _named(right, second)
    return ""


def _people_maps(survey: Survey) -> tuple[dict[str, Teacher], dict[str, Student]]:
    return (
        {teacher.name: teacher for teacher in survey.teachers},
        {student.name: student for student in survey.students},
    )


def holiday_move_problem(entries: list[dict], holiday: dict, day: date) -> str:
    """公休を別日へ移せない理由。空なら移してよい。"""
    if holiday.get("kind") != "公休":
        return "公休ではありません"
    teacher = holiday.get("teacher") or ""
    if not teacher:
        return "講師がありません"
    iso = day.isoformat()
    if holiday.get("date") == iso:
        return ""
    for row in entries:
        if row is holiday:
            continue
        if row.get("kind") == "公休" and row.get("teacher") == teacher and row.get("date") == iso:
            return "その日はすでに公休です"
        if (
            row.get("teacher") == teacher
            and row.get("date") == iso
            and row.get("kind") != "公休"
            and row.get("period")
        ):
            return "その日に授業があるので公休にできません"
    return ""


def apply_move(path: Path, survey: Survey, spec: dict) -> str:
    """時間割の1コマを別の時限へ書き換える。問題があれば理由を返し、ファイルは変えない。

    オンラインは HTML 側で隣コマの校舎へ寄せることがあるので、spec の campus を採用する。
    公休は日付だけ移す。
    """
    entries = read_timetable(path)
    lesson = _find_entry(entries, spec)
    if lesson is None:
        return "その授業が見つかりません"
    destination = date.fromisoformat(spec["to"]["date"])
    if lesson.get("kind") == "公休":
        reason = holiday_move_problem(entries, lesson, destination)
        if reason:
            return reason
        _rewrite_slot(path, spec, destination, period=None)
        sync_calendar_from_timetable(path)
        return ""
    facts = slot_facts(survey)
    teachers, students = _people_maps(survey)
    period = int(spec["to"]["period"])
    old_campus = lesson.get("campus") or ""
    new_campus = old_campus
    if lesson.get("mode") == "オンライン" and "campus" in spec:
        new_campus = normalize_campus(str(spec.get("campus") or "").strip())
        lesson["campus"] = new_campus
    reason = move_problem(
        entries,
        lesson,
        destination,
        period,
        student_codes=facts["students"],
        teacher_codes=facts["teachers"],
        desks=facts["desks"],
        ng=facts.get("ng"),
        employees=facts.get("employees"),
        teachers=teachers,
        students=students,
    )
    if reason:
        lesson["campus"] = old_campus
        return reason
    campus_arg = new_campus if new_campus != old_campus else None
    _rewrite_slot(path, spec, destination, period, campus=campus_arg)
    sync_calendar_from_timetable(path)
    return ""


def apply_swap(path: Path, survey: Survey, spec: dict) -> str:
    """2コマの日付と時限を入れ替える。問題があればどちらも変えない。"""
    entries = read_timetable(path)
    left = _find_entry(entries, spec["left"])
    right = _find_entry(entries, spec["right"])
    if left is None or right is None:
        return "その授業が見つかりません"
    facts = slot_facts(survey)
    teachers, students = _people_maps(survey)
    reason = swap_problem(
        entries,
        left,
        right,
        student_codes=facts["students"],
        teacher_codes=facts["teachers"],
        desks=facts["desks"],
        ng=facts.get("ng"),
        employees=facts.get("employees"),
        teachers=teachers,
        students=students,
    )
    if reason:
        return reason
    left_day = date.fromisoformat(left["date"])
    left_period = int(left["period"])
    _rewrite_many(
        path,
        [
            (spec["left"], date.fromisoformat(right["date"]), int(right["period"])),
            (spec["right"], left_day, left_period),
        ],
    )
    sync_calendar_from_timetable(path)
    return ""


def apply_delete(path: Path, spec: dict) -> str:
    """個別授業または公休の1行を消す。集団は消さない。"""
    entries = read_timetable(path)
    lesson = _find_entry(entries, spec)
    if lesson is None:
        return "その行が見つかりません"
    kind = lesson.get("kind") or ""
    if kind == "公休":
        _delete_row(path, spec)
        sync_calendar_from_timetable(path)
        return ""
    if kind not in _MOVABLE:
        return "このコマは削除できません"
    _delete_row(path, spec)
    sync_calendar_from_timetable(path)
    return ""


def apply_teacher_duty(path: Path | None, survey: Survey, survey_file: Path, spec: dict) -> tuple[str, dict]:
    """講師の出勤希望を切り替え。必要ならその枠の個別授業を消してからアンケート最新行を更新。"""
    from koma.teacher_duty import (
        apply_duty_to_survey,
        duty_payload_for,
        duty_teacher_or_reason,
        update_local_duty,
    )

    teacher = str(spec.get("teacher") or "").strip()
    try:
        day = date.fromisoformat(str(spec.get("date") or ""))
        period = int(spec.get("period"))
        code = int(spec.get("code"))
    except (TypeError, ValueError):
        return "日付・時限・出勤コードが不正です", {}
    if not teacher:
        return "講師名がありません", {}
    if code not in (0, 1):
        return "出勤コードは0か1です", {}

    _matched, reason = duty_teacher_or_reason(survey, teacher)
    if reason:
        return reason, {}

    reason = update_local_duty(survey_file, teacher, day, period, code)
    if reason:
        return reason, {}

    apply_duty_to_survey(survey, teacher, day, period, code)

    if spec.get("deleteLessons") and path is not None:
        reason = _delete_teacher_slot(path, teacher, day, period)
        if reason:
            return reason, {}
        sync_calendar_from_timetable(path)

    payload = duty_payload_for(survey, teacher)
    payload["day"] = day.isoformat()
    payload["period"] = period
    payload["code"] = code
    return "", payload


def push_teacher_duty_google(teacher: str, day: date, period: int, code: int) -> str:
    from koma.teacher_duty import push_duty_to_google

    return push_duty_to_google(teacher, day, period, code)


def apply_student_attend(survey: Survey, survey_file: Path, spec: dict) -> tuple[str, dict]:
    """生徒の通塾希望を切り替え。アンケート最新行を更新。"""
    from koma.student_attend import (
        apply_attend_to_survey,
        attend_payload_for,
        student_or_reason,
        update_local_attend,
    )

    student = str(spec.get("student") or "").strip()
    try:
        day = date.fromisoformat(str(spec.get("date") or ""))
        period = int(spec.get("period"))
        code = int(spec.get("code"))
    except (TypeError, ValueError):
        return "日付・時限・通塾コードが不正です", {}
    if not student:
        return "生徒名がありません", {}
    if code not in (0, 1, 2):
        return "通塾コードは0・1・2です", {}

    _matched, reason = student_or_reason(survey, student)
    if reason:
        return reason, {}

    reason = update_local_attend(survey_file, student, day, period, code)
    if reason:
        return reason, {}

    apply_attend_to_survey(survey, student, day, period, code)
    payload = attend_payload_for(survey, student)
    payload["day"] = day.isoformat()
    payload["period"] = period
    payload["code"] = code
    return "", payload


def push_student_attend_google(student: str, day: date, period: int, code: int) -> str:
    from koma.student_attend import push_attend_to_google

    return push_attend_to_google(student, day, period, code)


def _delete_teacher_slot(path: Path, teacher: str, day: date, period: int) -> str:
    """その講師・日時の個別授業をすべて消す。"""
    entries = read_timetable(path)
    day_text = day.isoformat()
    targets = [
        row
        for row in entries
        if row.get("kind") in _MOVABLE
        and str(row.get("teacher") or "") == teacher
        and str(row.get("date") or "") == day_text
        and int(row.get("period") or 0) == period
    ]
    for lesson in targets:
        spec = {
            "kind": lesson.get("kind"),
            "teacher": lesson.get("teacher"),
            "student": lesson.get("student"),
            "subject": lesson.get("subject"),
            "mode": lesson.get("mode"),
            "from": {"date": lesson.get("date"), "period": lesson.get("period")},
        }
        _delete_row(path, spec)
    return ""


def apply_add(path: Path, survey: Survey, spec: dict) -> str:
    """空き時限に個別授業を1行追加する。"""
    try:
        day = date.fromisoformat(str(spec.get("date") or ""))
        period = int(spec.get("period"))
    except (TypeError, ValueError):
        return "日付か時限が不正です"
    teacher = str(spec.get("teacher") or "").strip()
    student = str(spec.get("student") or "").strip()
    subject = str(spec.get("subject") or "").strip()
    mode = str(spec.get("mode") or "").strip()
    campus = normalize_campus(str(spec.get("campus") or "").strip())
    kind = str(spec.get("kind") or "").strip()
    if not teacher or not student or not subject:
        return "講師・生徒・科目を入れてください"
    if mode not in {"対面", "オンライン"}:
        return "形態は対面かオンラインです"
    if kind not in _MOVABLE:
        by_name = {
            teacher_row.name: "非常勤個別" if teacher_row.role == Role.PART_TIME else "常勤個別"
            for teacher_row in survey.teachers
        }
        kind = by_name.get(teacher, "常勤個別")
    lesson = {
        "kind": kind,
        "teacher": teacher,
        "student": student,
        "subject": subject,
        "mode": mode,
        "campus": campus,
        "date": day.isoformat(),
        "period": period,
    }
    entries = read_timetable(path)
    facts = slot_facts(survey)
    teachers, students = _people_maps(survey)
    reason = _slot_problem(
        entries,
        lesson,
        day,
        period,
        student_codes=facts["students"],
        teacher_codes=facts["teachers"],
        desks=facts["desks"],
        ng=facts.get("ng"),
        employees=facts.get("employees"),
        teachers=teachers,
        students=students,
    )
    if reason:
        return reason
    _append_row(path, lesson, day, period)
    sync_calendar_from_timetable(path)
    return ""


def apply_change(path: Path, survey: Survey, spec: dict) -> str:
    """同じ時限のまま、科目・形態・校舎を書き換える。"""
    entries = read_timetable(path)
    lesson = _find_entry(entries, spec)
    if lesson is None:
        return "その授業が見つかりません"
    if lesson.get("kind") not in _MOVABLE:
        return "このコマは変更できません"
    wanted = spec.get("set") or {}
    subject = str(wanted.get("subject") if "subject" in wanted else lesson.get("subject") or "").strip()
    mode = str(wanted.get("mode") if "mode" in wanted else lesson.get("mode") or "").strip()
    campus = normalize_campus(
        str(wanted.get("campus") if "campus" in wanted else lesson.get("campus") or "").strip()
    )
    if not subject:
        return "科目が空です"
    if mode not in {"対面", "オンライン"}:
        return "形態は対面かオンラインです"
    if subject == lesson.get("subject") and mode == lesson.get("mode") and campus == (lesson.get("campus") or ""):
        return ""
    backup = (lesson.get("subject") or "", lesson.get("mode") or "", lesson.get("campus") or "")
    lesson["subject"] = subject
    lesson["mode"] = mode
    lesson["campus"] = campus
    facts = slot_facts(survey)
    teachers, students = _people_maps(survey)
    day = date.fromisoformat(lesson["date"])
    period = int(lesson["period"])
    reason = _slot_problem(
        entries,
        lesson,
        day,
        period,
        student_codes=facts["students"],
        teacher_codes=facts["teachers"],
        desks=facts["desks"],
        ng=facts.get("ng"),
        employees=facts.get("employees"),
        teachers=teachers,
        students=students,
    )
    if reason:
        lesson["subject"], lesson["mode"], lesson["campus"] = backup
        return reason
    _rewrite_props(path, spec, subject=subject, mode=mode, campus=campus)
    sync_calendar_from_timetable(path)
    return ""


def _slot_problem(
    entries: list[dict],
    lesson: dict,
    day: date,
    period: int,
    *,
    student_codes: dict[str, dict[str, int]],
    teacher_codes: dict[str, dict[str, int]],
    desks: dict[str, int],
    ng: dict | None = None,
    employees: list[str] | None = None,
    teachers: dict[str, Teacher] | None = None,
    students: dict[str, Student] | None = None,
) -> str:
    if lesson.get("kind") not in _MOVABLE:
        return "このコマは動かせません"
    student = lesson.get("student") or ""
    teacher = lesson.get("teacher") or ""
    student_code = _code(student_codes, student, day, period)
    if student and student_code == 0:
        return "その時限は✕です"
    if lesson.get("mode") == "対面" and student_code == 2:
        return "その時限はオンラインのみです"
    if _code(teacher_codes, teacher, day, period) == 0:
        return "講師はその時限に出勤できません"
    if any(row.get("kind") == "公休" and row.get("teacher") == teacher and row.get("date") == day.isoformat() for row in entries):
        return "講師の公休です"
    for row in entries:
        if row is lesson or not row.get("period"):
            continue
        if row.get("date") != day.isoformat() or int(row.get("period")) != period:
            continue
        if row.get("teacher") == teacher:
            return "講師の別の授業と重なります"
        if student and row.get("student") == student:
            return "生徒の別の授業と重なります"
    campus = lesson.get("campus") or ""
    if _travel_clash(entries, lesson, "student", student, day, period, campus):
        return "隣のコマと校舎が違うので、移動の1コマがありません"
    if _travel_clash(entries, lesson, "teacher", teacher, day, period, campus):
        return "隣のコマと校舎が違うので、移動の1コマがありません"
    if _campus_moves_exceeded(entries, lesson, "student", student, day, period, campus):
        return "同じ日の校舎移動は1回までです"
    if _campus_moves_exceeded(entries, lesson, "teacher", teacher, day, period, campus):
        return "同じ日の校舎移動は1回までです"
    # オンライン講師卓 + 対面と連続して校舎でOLを受ける生徒卓
    picture: list[dict] = []
    found = False
    for row in entries:
        if row is lesson:
            moved = dict(lesson)
            moved["date"] = day.isoformat()
            moved["period"] = period
            picture.append(moved)
            found = True
        else:
            picture.append(row)
    # 新規追加は entries にまだ無いので、置き先のコマを足して卓を数える
    if not found:
        moved = dict(lesson)
        moved["date"] = day.isoformat()
        moved["period"] = period
        picture.append(moved)
    desk_reason = ol_desk_problem(
        picture,
        desks,
        day=day,
        periods=[p for p in (period - 1, period, period + 1) if 1 <= p <= 8],
    )
    if desk_reason:
        return desk_reason
    rules = NgRules.from_payload(ng)
    meet = meet_problem(entries, lesson, day, period, rules)
    if meet:
        return meet
    alone = alone_problem(
        entries,
        lesson,
        day,
        period,
        rules,
        set(employees or ()),
        teachers=teachers,
        students=students,
    )
    if alone:
        return alone
    unlock = unlock_problem(
        entries,
        lesson,
        day,
        period,
        set(employees or ()),
        teachers=teachers,
    )
    if unlock:
        return unlock
    return ""


def _named(lesson: dict, reason: str) -> str:
    student = lesson.get("student") or ""
    if not student:
        return reason
    return student + ": " + reason


def _slot_key(slot) -> str:
    return f"{slot.day.isoformat()}|{slot.period}"


def _code(table: dict[str, dict[str, int]], name: str, day: date, period: int):
    return table.get(name, {}).get(f"{day.isoformat()}|{period}")


def _travel_clash(
    entries: list[dict],
    lesson: dict,
    field: str,
    person: str,
    day: date,
    period: int,
    campus: str,
) -> bool:
    if not person or not campus:
        return False
    # OLの校舎は講師卓。生徒は通っていないので対面移動判定を掛けない（HTMLと同じ）。
    if field == "student" and lesson.get("mode") != "対面":
        return False
    iso = day.isoformat()
    for row in entries:
        if row is lesson or row.get("kind") == "公休" or not row.get("period"):
            continue
        if field == "student" and row.get("mode") != "対面":
            continue
        if row.get(field) != person or row.get("date") != iso:
            continue
        other = row.get("campus") or ""
        if not other or other == campus:
            continue
        if abs(int(row["period"]) - period) == 1:
            return True
    return False


def _campus_moves_exceeded(
    entries: list[dict],
    lesson: dict,
    field: str,
    person: str,
    day: date,
    period: int,
    campus: str,
) -> bool:
    """同じ人の1日の校舎遷移が2回以上になる配置なら真。"""
    if not person or not campus:
        return False
    if field == "student" and lesson.get("mode") != "対面":
        return False
    iso = day.isoformat()
    points: list[tuple[int, str]] = [(period, campus)]
    for row in entries:
        if row is lesson or row.get("kind") == "公休" or not row.get("period"):
            continue
        if field == "student" and row.get("mode") != "対面":
            continue
        if row.get(field) != person or row.get("date") != iso:
            continue
        other = row.get("campus") or ""
        if not other:
            continue
        points.append((int(row["period"]), other))
    points.sort()
    sequence: list[str] = []
    for _period, name in points:
        if not sequence or sequence[-1] != name:
            sequence.append(name)
    return max(0, len(sequence) - 1) >= 2


def _online_teachers(entries: list[dict], lesson: dict, day: date, period: int, campus: str) -> set[str]:
    names: set[str] = set()
    iso = day.isoformat()
    for row in entries:
        if row is lesson or row.get("mode") != "オンライン" or row.get("campus") != campus:
            continue
        if row.get("date") == iso and row.get("period") == period and row.get("teacher"):
            names.add(row["teacher"])
    return names


def _find_entry(entries: list[dict], spec: dict) -> dict | None:
    source = spec["from"]
    kind = spec.get("kind")
    if kind == "公休":
        for row in entries:
            if row.get("kind") != "公休":
                continue
            if row.get("teacher") != spec.get("teacher"):
                continue
            if row.get("date") == source["date"]:
                return row
        return None
    for row in entries:
        if row.get("kind") != kind:
            continue
        if row.get("teacher") != spec.get("teacher") or row.get("student") != spec.get("student"):
            continue
        if row.get("subject") != spec.get("subject") or row.get("mode") != spec.get("mode"):
            continue
        if row.get("date") == source["date"] and int(row.get("period") or 0) == int(source["period"]):
            return row
    return None


def _rewrite_slot(
    path: Path,
    spec: dict,
    day: date,
    period: int | None,
    *,
    campus: str | None = None,
) -> None:
    _rewrite_many(path, [(spec, day, period, campus)])


def _rewrite_many(path: Path, changes: list[tuple]) -> None:
    book = load_workbook(path)
    sheet = book.active
    header = [str(cell.value).strip() if cell.value is not None else "" for cell in sheet[1]]
    index = {name: pos + 1 for pos, name in enumerate(header)}
    for change in changes:
        if len(change) == 4:
            spec, day, period, campus = change
        else:
            spec, day, period = change
            campus = None
        source = spec["from"]
        for row in range(2, sheet.max_row + 1):
            if not _row_matches(sheet, index, row, spec, source):
                continue
            sheet.cell(row, index["日付"]).value = day
            sheet.cell(row, index["曜日"]).value = _WEEKDAYS[day.weekday()]
            if period is not None:
                sheet.cell(row, index["時限"]).value = period
            if campus is not None and "校舎" in index:
                sheet.cell(row, index["校舎"]).value = campus
            break
    book.save(path)
    book.close()


def _rewrite_props(path: Path, spec: dict, *, subject: str, mode: str, campus: str) -> None:
    book = load_workbook(path)
    sheet = book.active
    header = [str(cell.value).strip() if cell.value is not None else "" for cell in sheet[1]]
    index = {name: pos + 1 for pos, name in enumerate(header)}
    source = spec["from"]
    for row in range(2, sheet.max_row + 1):
        if not _row_matches(sheet, index, row, spec, source):
            continue
        sheet.cell(row, index["科目"]).value = subject
        sheet.cell(row, index["形態"]).value = mode
        sheet.cell(row, index["校舎"]).value = campus
        break
    book.save(path)
    book.close()


def _delete_row(path: Path, spec: dict) -> None:
    book = load_workbook(path)
    sheet = book.active
    header = [str(cell.value).strip() if cell.value is not None else "" for cell in sheet[1]]
    index = {name: pos + 1 for pos, name in enumerate(header)}
    source = spec["from"]
    for row in range(2, sheet.max_row + 1):
        if not _row_matches(sheet, index, row, spec, source):
            continue
        sheet.delete_rows(row)
        book.save(path)
        book.close()
        return
    book.close()


def _append_row(path: Path, lesson: dict, day: date, period: int) -> None:
    book = load_workbook(path)
    sheet = book.active
    header = [str(cell.value).strip() if cell.value is not None else "" for cell in sheet[1]]
    index = {name: pos + 1 for pos, name in enumerate(header)}
    row = sheet.max_row + 1
    values = {
        "区分": lesson.get("kind") or "",
        "講師": lesson.get("teacher") or "",
        "日付": day,
        "曜日": _WEEKDAYS[day.weekday()],
        "時限": period,
        "生徒": lesson.get("student") or "",
        "科目": lesson.get("subject") or "",
        "形態": lesson.get("mode") or "",
        "校舎": lesson.get("campus") or "",
    }
    for name, value in values.items():
        if name in index:
            sheet.cell(row, index[name]).value = value
    book.save(path)
    book.close()


def _row_matches(sheet, index: dict[str, int], row: int, spec: dict, source: dict) -> bool:
    if _text(sheet.cell(row, index["区分"]).value) != spec.get("kind"):
        return False
    if _text(sheet.cell(row, index["講師"]).value) != spec.get("teacher"):
        return False
    current = sheet.cell(row, index["日付"]).value
    if isinstance(current, datetime):
        current_day = current.date()
    elif isinstance(current, date):
        current_day = current
    elif isinstance(current, str) and current.strip():
        current_day = date.fromisoformat(current.strip()[:10])
    else:
        return False
    if current_day != date.fromisoformat(str(source["date"])[:10]):
        return False
    if spec.get("kind") == "公休":
        return True
    if _text(sheet.cell(row, index["生徒"]).value) != (spec.get("student") or ""):
        return False
    if _text(sheet.cell(row, index["科目"]).value) != (spec.get("subject") or ""):
        return False
    if _text(sheet.cell(row, index["形態"]).value) != (spec.get("mode") or ""):
        return False
    current_period = sheet.cell(row, index["時限"]).value
    try:
        period = int(current_period)
    except (TypeError, ValueError):
        return False
    return period == int(source["period"])


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()
