"""実験用スプレッドシートを内部データへ読む。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import openpyxl

from koma.campuses import campus_columns_from_headers, decide_face_campus, normalize_campus
from koma.model import (
    CampusDuty,
    Contract,
    Course,
    FaceStatus,
    GroupSession,
    LoginAccount,
    Mode,
    MustPlacement,
    PreferredConsecutive,
    Role,
    Slot,
    Student,
    StudentLimits,
    Survey,
    Teacher,
    WindowRequest,
)
from koma.ng_pairs import NgRules
from koma.spread import apportion

SUBJECTS = (
    ("算数", "sansu"),
    ("国語", "kokugo"),
    ("理科", "rika"),
    ("社会", "shakai"),
    ("英語", "eigo"),
)
ROLES = {role.value: role for role in Role}
_ROSTER_SHEET_NAMES = ("講師属性", "出向可能校舎")


def _roster_sheet(workbook):
    """講師属性を優先。古いファイルの出向可能校舎も読む。"""
    for name in _ROSTER_SHEET_NAMES:
        if name in workbook.sheetnames:
            return workbook[name]
    raise KeyError("講師属性")


def load_survey(path: str | Path) -> Survey:
    workbook = openpyxl.load_workbook(path, data_only=True)
    warnings: list[str] = []
    course = _load_course(workbook["概要"])
    roster = _roster_sheet(workbook)
    teachers, campus_columns = _load_roster(roster, warnings)
    _attach_part_time_availability(workbook["非常勤アンケート"], teachers, course.start, warnings)
    students = _load_students(workbook["生徒アンケート"], teachers, course.start, warnings)
    if "生徒属性" in workbook.sheetnames:
        _load_student_limits(
            workbook["生徒属性"], students, warnings, year=course.start.year, teachers=teachers,
            course_start=course.start,
        )
    holidays_from_roster = _load_teacher_roster_attrs(roster, teachers, course, warnings)
    if not holidays_from_roster and "講師公休" in workbook.sheetnames:
        _load_teacher_holidays(workbook["講師公休"], teachers, course, warnings)
    elif holidays_from_roster and "講師公休" in workbook.sheetnames:
        warnings.append(
            "講師公休シートは講師属性の通常公休・指定公休を使うため読んでいません"
        )
    logins: list[LoginAccount] = []
    if "ログイン" in workbook.sheetnames:
        logins = ensure_staff_login(_load_logins(workbook["ログイン"], warnings))
    group_sessions: list[GroupSession] = []
    if "集団・少人数日程" in workbook.sheetnames:
        group_sessions = _load_group_sessions(
            workbook["集団・少人数日程"], teachers, course.start, warnings
        )
        if "集団・少人数受講者" in workbook.sheetnames:
            group_sessions = _load_group_enrollment(
                workbook["集団・少人数受講者"], group_sessions, students, warnings
            )
    ng = NgRules()
    if "NG組合せ" in workbook.sheetnames:
        ng = _load_ng_pairs(workbook["NG組合せ"], teachers, students, warnings)
    roster_campuses = set(campus_columns)
    for campus in course.online_desk_limits:
        if campus not in roster_campuses:
            warnings.append(f"校舎OL卓数: {campus} は講師属性にありません")
    for campus in campus_columns:
        if campus not in course.online_desk_limits:
            warnings.append(f"校舎OL卓数: {campus} の上限がありません")
    return Survey(
        course=course,
        students=students,
        teachers=teachers,
        warnings=warnings,
        group_sessions=group_sessions,
        logins=logins,
        ng=ng,
    )


_NAME_VARIANTS = str.maketrans(
    {
        "﨑": "崎",
        "髙": "高",
        "塚": "塚",
        "神": "神",
        "凜": "凛",  # 海田 真凜 / 真凛 など
    }
)


def family_name(full_name: str) -> str:
    parts = re.split(r"[\s\u3000]+", normalize_name(full_name))
    return parts[0]


def normalize_name(value: str) -> str:
    text = str(value).translate(_NAME_VARIANTS)
    return re.sub(r"[\s\u3000]+", " ", text.replace("\u3000", " ")).strip()


_CIRCLED_DIGITS = str.maketrans(
    {
        **{chr(0x2460 + i): str(i + 1) for i in range(20)},  # ①-⑳
        **{chr(0x2474 + i): str(i + 1) for i in range(20)},  # ⑴-⒇
        **{chr(0x2776 + i): str(i + 1) for i in range(10)},  # ❶-❿
        **{chr(0x2780 + i): str(i + 1) for i in range(10)},  # ➀-➉
        **{chr(0x278A + i): str(i + 1) for i in range(10)},  # ➊-➓
        **{chr(0x24F5 + i): str(i + 1) for i in range(10)},  # ⓵-❿
    }
)


def normalize_group_title(value: str) -> str:
    """集団タイトルの空白と丸数字ゆれを揃える。"""
    return normalize_name(value).translate(_CIRCLED_DIGITS)


def _load_course(worksheet) -> Course:
    header_row = None
    headers: dict[str, int] = {}
    for row in worksheet.iter_rows(min_row=1, max_row=5, max_col=worksheet.max_column or 1):
        found = {
            str(cell.value).strip(): cell.column
            for cell in row
            if cell.value is not None and str(cell.value).strip() != ""
        }
        if "講習名" in found and "開始" in found:
            header_row = row[0].row
            headers = found
            break
    if header_row is None:
        raise ValueError("概要シートに講習名と開始の見出しがありません")
    data_row = header_row + 1
    return Course(
        name=str(_cell(worksheet, data_row, headers["講習名"])),
        start=_as_date(_cell(worksheet, data_row, headers["開始"])),
        end=_as_date(_cell(worksheet, data_row, headers["終了"])),
        employee_holiday_count=int(_cell(worksheet, data_row, headers["社員公休回数"])),
        online_desk_limits=_load_online_desks(worksheet),
    )


def _load_online_desks(worksheet) -> dict[str, int]:
    """概要の「校舎OL卓数」。見出しの次の行が校舎名、その次が同時に置けるOL数。"""
    header = None
    for row in worksheet.iter_rows(max_row=worksheet.max_row or 1, max_col=worksheet.max_column or 1):
        for cell in row:
            if cell.value is not None and str(cell.value).strip() == "校舎OL卓数":
                header = cell
                break
        if header is not None:
            break
    if header is None:
        return {}
    limits: dict[str, int] = {}
    for column in range(header.column, (worksheet.max_column or header.column) + 1):
        name = _cell(worksheet, header.row + 1, column)
        raw = _cell(worksheet, header.row + 2, column)
        if name is None or str(name).strip() == "" or raw is None or str(raw).strip() == "":
            continue
        campus = normalize_campus(str(name).strip())
        if not campus:
            continue
        limits[campus] = int(raw)
    return limits


def normalize_gender(raw) -> str:
    """男女表記を 男 / 女 / 空 にそろえる。"""
    text = re.sub(r"[\s\u3000]+", "", str(raw or ""))
    if not text:
        return ""
    if "男" in text or text in {"おとこ", "オトコ"}:
        return "男"
    if "女" in text or text in {"おんな", "オンナ"}:
        return "女"
    return ""


def _load_roster(worksheet, warnings: list[str]) -> tuple[list[Teacher], list[str]]:
    sheet = worksheet.title or "講師属性"
    headers = _header_map(worksheet, max_row=1)
    campus_columns = [name for name in headers if name.endswith("校")]
    gender_col = headers.get("男女")
    teachers: list[Teacher] = []
    seen: dict[str, Teacher] = {}
    for row in range(2, worksheet.max_row + 1):
        raw_name = _cell(worksheet, row, headers["講師名"])
        if raw_name is None or str(raw_name).strip() == "":
            continue
        name = normalize_name(str(raw_name))
        role_raw = str(_cell(worksheet, row, headers["属性"]) or "").strip()
        role = ROLES.get(role_raw)
        if role is None:
            warnings.append(f"{sheet} {row}行: 属性が未知です ({role_raw or '空欄'}): {name}")
            continue
        duties: dict[str, CampusDuty] = {}
        for raw_campus in campus_columns:
            code = _as_int(_cell(worksheet, row, headers[raw_campus]))
            if code is None:
                continue
            campus = normalize_campus(raw_campus)
            if not campus:
                continue
            if code == 1:
                duties[campus] = CampusDuty(campus, can_unlock=True)
            elif code == 2:
                duties[campus] = CampusDuty(campus, can_unlock=False)
            else:
                warnings.append(f"{sheet} {row}行 {campus}: 1 と 2 以外の値です ({code}): {name}")
        gender = normalize_gender(_cell(worksheet, row, gender_col)) if gender_col is not None else ""
        teacher = Teacher(
            name=name,
            family_name=family_name(name),
            role=role,
            duties=duties,
            gender=gender,
        )
        if name in seen:
            warnings.append(f"{sheet}: 講師名が重複しています: {name}")
        seen[name] = teacher
        teachers.append(teacher)
    return teachers, campus_columns


STAFF_LOGIN = LoginAccount(
    name="スタッフ",
    username="staff",
    can_edit=True,
    password="staff",
    can_view_all=True,
    can_save_attrs=True,
)


def ensure_staff_login(logins: list[LoginAccount]) -> list[LoginAccount]:
    """staff / staff のスタッフ枠を必ず用意する（コマ編集・全閲覧・属性保存可）。"""
    others = [account for account in logins if account.username != STAFF_LOGIN.username]
    return [*others, STAFF_LOGIN]


def _load_logins(worksheet, warnings: list[str]) -> list[LoginAccount]:
    """A列講師名、C列ユーザー名、D列パスワード。

    講師名で載せる人は全員、全講師・全生徒の閲覧とコマ編集ができる。
    パスワードが空ならユーザー名と同じにする。B列の編集表記は使わない。
    """
    headers = _header_map(worksheet, max_row=1)
    name_column = headers.get("講師名") or headers.get("氏名") or 1
    username_column = headers.get("ユーザー名") or headers.get("ID") or headers.get("ログイン") or 3
    password_column = headers.get("パスワード") or 4
    start_row = 2
    first_name = _cell(worksheet, 1, name_column)
    if first_name is not None and str(first_name).strip() not in {"", "講師名", "氏名"}:
        start_row = 1
    accounts: list[LoginAccount] = []
    seen: set[str] = set()
    seen_users: set[str] = set()
    for row in range(start_row, (worksheet.max_row or 1) + 1):
        raw_name = _cell(worksheet, row, name_column)
        if raw_name is None or str(raw_name).strip() == "":
            continue
        name = normalize_name(str(raw_name))
        if name in {"講師名", "氏名"}:
            continue
        username_raw = _cell(worksheet, row, username_column)
        username = "" if username_raw is None else str(username_raw).strip()
        if not username:
            warnings.append(f"ログイン {row}行: {name} のユーザー名が空です")
            continue
        if name in seen:
            warnings.append(f"ログイン: {name} が重複しています。下の行を使います")
            accounts = [account for account in accounts if account.name != name]
        if username in seen_users:
            warnings.append(f"ログイン: ユーザー名 {username} が重複しています。下の行を使います")
            accounts = [account for account in accounts if account.username != username]
        seen.add(name)
        seen_users.add(username)
        password_raw = _cell(worksheet, row, password_column)
        password = "" if password_raw is None else str(password_raw).strip()
        if not password:
            password = username
        accounts.append(
            LoginAccount(
                name=name,
                username=username,
                can_edit=True,
                password=password,
                can_view_all=True,
                can_save_attrs=True,
            )
        )
    return accounts


def _load_ng_pairs(worksheet, teachers: list[Teacher], students: list[Student], warnings: list[str]) -> NgRules:
    """NG組合せ。B/C=二人きり対面NG、F/G=顔合わせNG。"""
    teacher_names = {teacher.name for teacher in teachers}
    student_names = {student.name for student in students}
    alone: set[tuple[str, str]] = set()
    meet: set[frozenset[str]] = set()
    for row in range(2, (worksheet.max_row or 1) + 1):
        teacher_raw = _cell(worksheet, row, 2)
        student_raw = _cell(worksheet, row, 3)
        if _filled(teacher_raw) or _filled(student_raw):
            teacher = normalize_name(str(teacher_raw or ""))
            student = normalize_name(str(student_raw or ""))
            if not teacher or not student:
                warnings.append(f"NG組合せ {row}行: 二人きり対面NGの講師か生徒が空です")
            else:
                if teacher not in teacher_names:
                    warnings.append(f"NG組合せ {row}行: 講師「{teacher}」は講師属性にありません")
                if student not in student_names:
                    warnings.append(f"NG組合せ {row}行: 生徒「{student}」は生徒アンケートにありません")
                alone.add((teacher, student))
        left_raw = _cell(worksheet, row, 6)
        right_raw = _cell(worksheet, row, 7)
        if _filled(left_raw) or _filled(right_raw):
            left = normalize_name(str(left_raw or ""))
            right = normalize_name(str(right_raw or ""))
            if not left or not right:
                warnings.append(f"NG組合せ {row}行: 顔合わせNGの生徒が空です")
            elif left == right:
                warnings.append(f"NG組合せ {row}行: 顔合わせNGが同じ生徒です")
            else:
                if left not in student_names:
                    warnings.append(f"NG組合せ {row}行: 生徒「{left}」は生徒アンケートにありません")
                if right not in student_names:
                    warnings.append(f"NG組合せ {row}行: 生徒「{right}」は生徒アンケートにありません")
                meet.add(frozenset({left, right}))
    return NgRules(alone_pairs=frozenset(alone), meet_pairs=frozenset(meet))


def _load_teacher_roster_attrs(
    worksheet, teachers: list[Teacher], course: Course, warnings: list[str]
) -> bool:
    """講師属性（旧出向可能校舎）の公休・非常勤待機列を読む。通常公休か指定公休があれば真。"""
    headers = _header_map(worksheet, max_row=1)
    has_holiday = "通常公休" in headers or "指定公休" in headers
    has_wait = any(name in headers for name in ("希望時間帯", "待機可能間コマ", "合計待機コマ"))
    if not has_holiday and not has_wait:
        return False
    _apply_teacher_extra_columns(
        worksheet,
        teachers,
        course,
        warnings,
        sheet=worksheet.title or "講師属性",
        load_holidays=has_holiday,
        load_wait=has_wait,
    )
    return has_holiday


def _load_teacher_holidays(worksheet, teachers: list[Teacher], course: Course, warnings: list[str]) -> None:
    headers = _header_map(worksheet, max_row=1)
    if "通常公休" not in headers and "指定公休" not in headers:
        warnings.append("講師公休: 通常公休と指定公休の列がありません")
        return
    _apply_teacher_extra_columns(
        worksheet,
        teachers,
        course,
        warnings,
        sheet="講師公休",
        load_holidays=True,
        load_wait=False,
    )


def _apply_teacher_extra_columns(
    worksheet,
    teachers: list[Teacher],
    course: Course,
    warnings: list[str],
    *,
    sheet: str,
    load_holidays: bool,
    load_wait: bool,
) -> None:
    headers = _header_map(worksheet, max_row=1)
    name_column = headers.get("講師名") or headers.get("氏名") or 1
    regular_column = headers.get("通常公休")
    designated_column = headers.get("指定公休")
    period_column = headers.get("希望時間帯")
    between_column = headers.get("待機可能間コマ")
    total_column = headers.get("合計待機コマ")
    by_name = {teacher.name: teacher for teacher in teachers}
    seen: set[str] = set()
    for row in range(2, (worksheet.max_row or 1) + 1):
        raw_name = _cell(worksheet, row, name_column)
        if raw_name is None or str(raw_name).strip() == "":
            continue
        name = normalize_name(str(raw_name))
        teacher = by_name.get(name)
        if teacher is None:
            if sheet not in _ROSTER_SHEET_NAMES:
                warnings.append(f"{sheet} {row}行: {name} は講師属性にありません")
            continue
        if name in seen:
            warnings.append(f"{sheet}: {name} が重複しています。下の行を使います")
        seen.add(name)
        if load_holidays:
            regular_raw = _cell(worksheet, row, regular_column) if regular_column else None
            designated_raw = _cell(worksheet, row, designated_column) if designated_column else None
            if teacher.role == Role.PART_TIME:
                if _filled(regular_raw) or _filled(designated_raw):
                    warnings.append(f"{sheet} {row}行: {name} は非常勤なので公休列を使いません")
            else:
                teacher.regular_holidays = _parse_weekday_set(
                    regular_raw, row, warnings, sheet=sheet, column="通常公休"
                )
                designated = _parse_designated_holidays(
                    designated_raw, row, warnings, course, sheet=sheet
                )
                if len(designated) > course.employee_holiday_count:
                    warnings.append(
                        f"{sheet} {row}行: {name} の指定公休が社員公休回数"
                        f"{course.employee_holiday_count}を超えています"
                    )
                teacher.designated_holidays = designated
        if not load_wait:
            continue
        period_raw = _cell(worksheet, row, period_column) if period_column else None
        between_raw = _cell(worksheet, row, between_column) if between_column else None
        total_raw = _cell(worksheet, row, total_column) if total_column else None
        if teacher.role != Role.PART_TIME:
            if _filled(period_raw) or _filled(between_raw) or _filled(total_raw):
                warnings.append(
                    f"{sheet} {row}行: {name} は社員・校長なので希望時間帯と待機列を使いません"
                )
            continue
        teacher.preferred_periods = _preferred_periods(
            period_raw, row, warnings, sheet=sheet, column="希望時間帯"
        )
        teacher.max_gap_between = _clamp_gap(_optional_int(between_raw)) if _filled(between_raw) else None
        teacher.max_wait_total = _clamp_gap(_optional_int(total_raw)) if _filled(total_raw) else None


def _attach_part_time_availability(
    worksheet, teachers: list[Teacher], course_start: date, warnings: list[str]
) -> None:
    headers = _header_map(worksheet, max_row=1)
    date_headers = [name for name in headers if name.startswith("d_")]
    campus_columns = campus_columns_from_headers(headers)
    message_col = headers.get("message")
    rows_by_name: dict[str, tuple[int, int, dict[Slot, int], tuple[str, ...], str]] = {}
    for row in range(2, worksheet.max_row + 1):
        raw_id = _cell(worksheet, row, headers["id"])
        raw_name = _cell(worksheet, row, headers["teacher_name"])
        if raw_id is None and (raw_name is None or str(raw_name).strip() == ""):
            continue
        if raw_name is None or str(raw_name).strip() == "":
            warnings.append(f"非常勤アンケート {row}行: 講師名が空です")
            continue
        name = normalize_name(str(raw_name))
        source_id = int(raw_id) if raw_id is not None else row
        availability = {
            _slot_from_header(header, course_start): code
            for header in date_headers
            if (code := _as_int(_cell(worksheet, row, headers[header]))) is not None
        }
        campuses = tuple(
            campus
            for campus, column in campus_columns
            if _as_int(_cell(worksheet, row, column)) == 1
        )
        message = ""
        if message_col is not None:
            message = str(_cell(worksheet, row, message_col) or "").strip()
        previous = rows_by_name.get(name)
        if previous is not None:
            warnings.append(f"非常勤アンケート: {name} が複数行あります。id が大きい行を使います")
            if source_id < previous[0]:
                continue
        rows_by_name[name] = (source_id, row, availability, campuses, message)

    for name, (source_id, _row, availability, campuses, message) in rows_by_name.items():
        matched, ambiguous = _match_teacher(name, teachers)
        if ambiguous:
            warnings.append(f"非常勤アンケート: {name} が名簿の複数講師に一致します")
            continue
        if matched is None:
            warnings.append(f"非常勤アンケート: {name} は講師属性にありません")
            continue
        if matched.role != Role.PART_TIME:
            warnings.append(f"非常勤アンケート: {name} は名簿では{matched.role.value}です")
        if matched.availability is not None:
            warnings.append(f"非常勤アンケート: {matched.name} に出勤希望が二重に結び付きます")
            continue
        matched.availability = availability
        matched.survey_campuses = campuses
        matched.source_id = source_id
        matched.message = message


def _load_students(
    worksheet, teachers: list[Teacher], course_start: date, warnings: list[str]
) -> list[Student]:
    headers = _header_map(worksheet, max_row=1)
    date_headers = [name for name in headers if name.startswith("d_")]
    campus_columns = campus_columns_from_headers(headers)
    students: list[Student] = []
    grouped: dict[tuple[str, str], list[Student]] = {}
    for row in range(2, worksheet.max_row + 1):
        raw_id = _cell(worksheet, row, headers["id"])
        raw_name = _cell(worksheet, row, headers["student_name"])
        if raw_id is None and (raw_name is None or str(raw_name).strip() == ""):
            continue
        if raw_name is None or str(raw_name).strip() == "":
            warnings.append(f"生徒アンケート {row}行: 生徒名が空です")
            continue
        name = normalize_name(str(raw_name))
        raw_hash = _cell(worksheet, row, headers["hash"]) if "hash" in headers else None
        respondent = "" if raw_hash is None else str(raw_hash).strip()
        campuses = tuple(
            campus
            for campus, column in campus_columns
            if _as_int(_cell(worksheet, row, column)) == 1
        )
        availability = {
            _slot_from_header(header, course_start): code
            for header in date_headers
            if (code := _as_int(_cell(worksheet, row, headers[header]))) is not None
        }
        student = Student(
            name=name,
            source_id=int(raw_id) if raw_id is not None else None,
            campuses=campuses,
            availability=availability,
            message=str(_cell(worksheet, row, headers["message"]) or ""),
        )
        for subject, key in SUBJECTS:
            face_count = _as_int(_cell(worksheet, row, headers[f"{key}_p"])) or 0
            online_count = _as_int(_cell(worksheet, row, headers[f"{key}_ol"])) or 0
            raw_teacher = _cell(worksheet, row, headers[f"{key}_teacher"])
            if face_count <= 0 and online_count <= 0:
                continue
            teacher_name = "" if raw_teacher is None else normalize_name(str(raw_teacher))
            teacher, ambiguous = _match_teacher(teacher_name, teachers)
            if teacher is not None:
                teacher_name = teacher.name
            elif not ambiguous:
                teacher_name = _teacher_lookup_name(teacher_name)
            status, campus, candidates = decide_face_campus(
                campuses,
                teacher,
                teacher_ambiguous=ambiguous,
            )
            if face_count > 0:
                student.contracts.append(
                    Contract(
                        student_name=name,
                        subject=subject,
                        teacher_name=teacher_name,
                        mode=Mode.FACE,
                        count=face_count,
                        teacher=teacher,
                        face_status=status,
                        campus=campus,
                        campus_candidates=candidates,
                    )
                )
            if online_count > 0:
                student.contracts.append(
                    Contract(
                        student_name=name,
                        subject=subject,
                        teacher_name=teacher_name,
                        mode=Mode.ONLINE,
                        count=online_count,
                        teacher=teacher,
                        face_status=status,
                        campus=campus,
                        campus_candidates=candidates,
                    )
                )
        grouped.setdefault((respondent, name), []).append(student)
    for items in grouped.values():
        latest = items[-1]
        students.append(latest)
        if len(items) == 1:
            continue
        older = "、".join(f"id{item.source_id}" for item in items[:-1])
        warnings.append(
            f"生徒アンケート: {latest.name} は{len(items)}行あるので、最終行 id{latest.source_id} を使い、{older} は古い送信として外します"
        )
    return students


def _teacher_lookup_name(raw_name: str) -> str:
    name = normalize_name(raw_name)
    for suffix in ("先生", "講師"):
        if name.endswith(suffix) and len(name) > len(suffix):
            name = name[: -len(suffix)].strip()
    return name


_KNOWN_SUBJECTS = ("算数", "国語", "理科", "社会", "英語")
_YES = {"あり", "有", "可"}


@dataclass(frozen=True)
class _LimitInput:
    max_consecutive: int | None = None
    has_consecutive: bool = False
    max_per_day: int | None = None
    has_daily: bool = False
    allow_campus_move: bool = False
    has_campus: bool = False
    allow_mixed_mode_day: bool = False
    has_mixed: bool = False
    no_self_consecutive: frozenset[str] = frozenset()
    has_ng: bool = False
    deadline: date | None = None
    has_deadline: bool = False
    deadline_required: bool = False
    has_strength: bool = False
    max_gap: int | None = None
    has_gap: bool = False
    attendance: str = "auto"
    has_attendance: bool = False
    preferred_weekdays: frozenset[int] = frozenset()
    has_weekdays: bool = False
    preferred_periods: frozenset[int] = frozenset()
    has_periods: bool = False
    must_placements: tuple[MustPlacement, ...] = ()
    has_musts: bool = False
    window_requests: tuple[WindowRequest, ...] = ()
    has_windows: bool = False
    mode_preference: str = ""
    has_mode_preference: bool = False
    study_gap_min: int | None = None
    study_gap_max: int | None = None
    has_study_gap: bool = False
    steady_period_min: int | None = None
    steady_period_max: int | None = None
    has_steady_period: bool = False
    preferred_consecutive: tuple[PreferredConsecutive, ...] = ()
    has_preferred_consecutive: bool = False
    allow_shift: bool = False
    has_shift: bool = False


def _load_student_limits(
    worksheet,
    students: list[Student],
    warnings: list[str],
    *,
    year: int | None = None,
    course_start: date | None = None,
    teachers: list[Teacher] | None = None,
) -> None:
    headers = _header_map(worksheet, max_row=1)
    if "生徒名" not in headers:
        warnings.append("生徒属性: 生徒名の列がありません")
        return
    by_name = {student.name: student for student in students}
    by_compact = {student.name.replace(" ", ""): student for student in students}

    def _lookup_student(name: str) -> Student | None:
        return by_name.get(name) or by_compact.get(name.replace(" ", ""))

    seen: set[str] = set()
    default_input: _LimitInput | None = None
    overlays: list[tuple[int, str, _LimitInput]] = []
    multi_teacher: dict[str, tuple[int, dict[str, list[TeacherShare]]]] = {}
    current_teachers: dict[str, tuple[int, dict]] = {}
    count_deltas: dict[str, tuple[int, tuple]] = {}
    split_column = headers.get("同一科目複数担当割り当て")
    current_column = headers.get("現状の担当講師") or headers.get("担当講師")
    delta_column = headers.get("コマ増減")
    for row in range(2, (worksheet.max_row or 1) + 1):
        raw_name = _cell(worksheet, row, headers["生徒名"])
        if raw_name is None or str(raw_name).strip() == "":
            continue
        name = normalize_name(str(raw_name))
        parsed = _read_limit_input(
            worksheet, headers, row, warnings, year=year, course_start=course_start
        )
        if name == "デフォルト":
            if default_input is not None:
                warnings.append("生徒属性: デフォルト行が複数あります。下の行を使います")
            default_input = parsed
            continue
        overlays.append((row, name, parsed))
        if split_column is not None:
            raw_split = _cell(worksheet, row, split_column)
            if _preference_filled(raw_split):
                multi_teacher[name] = (row, _parse_multi_teacher_assignments(raw_split, row, warnings))
        if current_column is not None:
            raw_current = _cell(worksheet, row, current_column)
            if _preference_filled(raw_current):
                from koma.current_teachers import parse_current_teachers

                current_teachers[name] = (row, parse_current_teachers(raw_current))
        if delta_column is not None:
            raw_delta = _cell(worksheet, row, delta_column)
            if _preference_filled(raw_delta):
                from koma.count_deltas import parse_count_deltas

                raw_text = str(raw_delta).strip()
                count_deltas[name] = (
                    row,
                    parse_count_deltas(raw_delta, row, warnings),
                    raw_text,
                )
    base = _materialize_limits(default_input) if default_input is not None else StudentLimits()
    if default_input is not None:
        warnings.append(
            "生徒属性: デフォルト行は"
            f"連続上限{_cap_text(base.max_consecutive)}、1日上限{_cap_text(base.max_per_day)}、"
            f"校舎移動{'あり' if base.allow_campus_move else 'なし'}、"
            f"対面OL同日{'あり' if base.allow_mixed_mode_day else 'なし'}、"
            f"空きコマ上限{base.max_gap}、通塾頻度{_attendance_label(base.attendance)}です"
        )
    for student in students:
        student.limits = base
        student.attrs_complete = False
        student.deadline_strength = ""
        student.attr_notes = ""
        student.alone_ng_teachers = ()
        student.gender = ""
        student.attr_form = {}
    complete_column = headers.get("入力完了")
    strength_column = headers.get("期限の強さ")
    notes_column = headers.get("注意事項")
    alone_ng_column = headers.get("二人きり対面NG")
    gender_column = headers.get("男女")
    for row, name, parsed in overlays:
        student = _lookup_student(name)
        if student is None:
            student = Student(name=name, source_id=None, campuses=(), availability={})
            students.append(student)
            by_name[name] = student
            by_compact[name.replace(" ", "")] = student
            warnings.append(
                f"生徒属性 {row}行: {name} は生徒アンケートにまだないので、属性だけの行として読みました"
            )
        if name in seen:
            warnings.append(f"生徒属性: {name} が重複しています。値が入ったセルは下の行を優先し、空欄は上の行を残します")
        seen.add(name)
        student.limits = _overlay_limits(student.limits, parsed)
        student.attr_form = {**student.attr_form, **_attr_form_patch(parsed)}
        if strength_column is not None:
            label = _deadline_strength_label(_cell(worksheet, row, strength_column))
            if label:
                student.deadline_strength = label
        if notes_column is not None:
            raw_notes = _cell(worksheet, row, notes_column)
            if _filled(raw_notes):
                student.attr_notes = str(raw_notes).strip()
        if alone_ng_column is not None:
            raw_alone = _cell(worksheet, row, alone_ng_column)
            if _filled(raw_alone):
                student.alone_ng_teachers = tuple(
                    normalize_name(part)
                    for part in re.split(r"[、,，]+", str(raw_alone))
                    if str(part).strip()
                )
        if gender_column is not None:
            gender = normalize_gender(_cell(worksheet, row, gender_column))
            if gender:
                student.gender = gender
        if complete_column is not None:
            raw_complete = _cell(worksheet, row, complete_column)
            if _attrs_complete_value(raw_complete):
                student.attrs_complete = True
            elif _filled(raw_complete):
                student.attrs_complete = False
    if teachers is not None:
        from koma.count_deltas import apply_count_deltas
        from koma.current_teachers import (
            apply_current_teachers,
            auto_approve_survey_teachers,
            gate_contracts_to_assigned_teachers,
            mark_outside_teacher_requests,
            resolve_assigned_teacher_names,
        )

        # 担当外フラグは上書き前のアンケート講師で判定
        for name, (_row, by_subject) in current_teachers.items():
            student = _lookup_student(name)
            if student is None:
                continue
            mark_outside_teacher_requests(student, by_subject, teachers)
        # 現状の担当 → 複数担当の内訳 → コマ増減（プラスは即反映、マイナスは本組外し・再埋め保留）
        for name, (row, by_subject) in current_teachers.items():
            student = _lookup_student(name)
            if student is None:
                continue
            apply_current_teachers(student, by_subject, teachers, warnings, row=row)
        for name, (row, by_subject) in multi_teacher.items():
            student = _lookup_student(name)
            if student is None:
                continue
            _apply_multi_teacher_assignments(student, by_subject, teachers, warnings, row=row)
        for name, (row, deltas, raw_text) in count_deltas.items():
            student = _lookup_student(name)
            if student is None:
                continue
            student.attr_form = {**student.attr_form, "countDelta": raw_text}
            apply_count_deltas(student, deltas, warnings, row=row)
        # 按分・増減のあと、現状の担当の校舎／OL指定を契約へ再反映する
        for name, (row, by_subject) in current_teachers.items():
            student = _lookup_student(name)
            if student is None:
                continue
            apply_current_teachers(student, by_subject, teachers, warnings, row=row)
        # 承認済み講師を確定し、担当に無い契約は組まない
        for student in students:
            merged: dict[str, list] = {}
            entry = current_teachers.get(student.name)
            if entry is not None:
                for subject, assigns in entry[1].items():
                    merged.setdefault(subject, []).extend(assigns)
            multi_entry = multi_teacher.get(student.name)
            if multi_entry is not None:
                from koma.current_teachers import CurrentTeacherAssign

                for subject, shares in multi_entry[1].items():
                    for share in shares:
                        merged.setdefault(subject, []).append(
                            CurrentTeacherAssign(subject, share.teacher_name, share.mode)
                        )
            student.assigned_teachers = resolve_assigned_teacher_names(merged, teachers) if merged else {}
            # 現状の担当に無い科目でも、アンケート講師が決まっていれば自動許可
            auto_approve_survey_teachers(student, teachers)
            gate_contracts_to_assigned_teachers(student)


def _cap_text(value: int | None) -> str:
    return "制限なし" if value is None else str(value)


def _filled(value) -> bool:
    return value is not None and str(value).strip() != ""


def _read_limit_input(
    worksheet,
    headers: dict[str, int],
    row: int,
    warnings: list[str],
    *,
    year: int | None = None,
    course_start: date | None = None,
) -> _LimitInput:
    def read(column_name: str):
        column = headers.get(column_name)
        if column is None:
            return None
        return _cell(worksheet, row, column)

    consecutive = read("連続上限")
    daily = read("1日上限")
    campus = read("校舎移動")
    mixed = read("対面OL同日受講")
    ng = read("連コマNG科目")
    deadline = read("期限日")
    strength = read("期限の強さ")
    gap = read("空きコマ上限")
    frequency = read("通塾頻度")
    attendance = _parse_attendance(frequency, row, warnings)
    weekdays = read("希望曜日")
    periods = read("希望時間帯")
    preferred_weekdays = _preferred_weekdays(weekdays, row, warnings)
    preferred_periods = _preferred_periods(periods, row, warnings)
    musts = read("必ず入れる日程")
    soft_musts = read("出来れば入れる日程")
    hard_days = _day_schedule(
        musts, row, warnings, year=year, course_start=course_start, required=True
    )
    soft_days = _day_schedule(
        soft_musts, row, warnings, year=year, course_start=course_start, required=False
    )
    must_placements = hard_days[0] + soft_days[0]
    must_windows = _window_requests(
        read("必ず入れる期間"), row, warnings, year=year, course_start=course_start, required=True
    )
    soft_windows = _window_requests(
        read("出来れば入れる期間"), row, warnings, year=year, course_start=course_start, required=False
    )
    # 日程の「12/29 2コマ」は単日の期間希望として扱う
    window_requests = hard_days[1] + soft_days[1] + must_windows + soft_windows
    mode_preference = _parse_mode_preference(read("対面OL優先"), row, warnings)
    study_min, study_max = _parse_study_gap(read("コマ間自習"), row, warnings)
    steady_min, steady_max = _parse_steady_period(read("時間帯一定"), row, warnings)
    preferred_consecutive_raw = read("連続希望科目")
    preferred_consecutive = _parse_preferred_consecutive(preferred_consecutive_raw, row, warnings)
    shift = read("前後倒し")
    return _LimitInput(
        max_consecutive=_optional_int(consecutive),
        has_consecutive=_filled(consecutive),
        max_per_day=_clamp_daily(_optional_int(daily)),
        has_daily=_filled(daily),
        allow_campus_move=_is_yes(campus),
        has_campus=_filled(campus),
        allow_mixed_mode_day=_is_yes(mixed),
        has_mixed=_filled(mixed),
        no_self_consecutive=_ng_subjects(ng, row, warnings),
        has_ng=_filled(ng),
        deadline=_optional_date(deadline),
        has_deadline=_filled(deadline),
        deadline_required=_is_required(strength),
        has_strength=_filled(strength),
        max_gap=_clamp_gap(_optional_int(gap)),
        has_gap=_filled(gap),
        attendance=attendance or "auto",
        has_attendance=attendance is not None,
        preferred_weekdays=preferred_weekdays,
        has_weekdays=_preference_filled(weekdays),
        preferred_periods=preferred_periods,
        has_periods=_preference_filled(periods),
        must_placements=must_placements,
        has_musts=_preference_filled(musts) or _preference_filled(soft_musts),
        window_requests=window_requests,
        has_windows=bool(window_requests),
        mode_preference=mode_preference or "",
        has_mode_preference=mode_preference is not None,
        study_gap_min=study_min,
        study_gap_max=study_max,
        has_study_gap=study_min is not None,
        steady_period_min=steady_min,
        steady_period_max=steady_max,
        has_steady_period=steady_min is not None,
        preferred_consecutive=preferred_consecutive,
        has_preferred_consecutive=_preference_filled(preferred_consecutive_raw),
        allow_shift=_is_yes(shift),
        has_shift=_filled(shift),
    )


def _attr_form_patch(raw: _LimitInput) -> dict[str, str]:
    """シートに実際に書かれたセルだけ、属性フォーム用の表示値にする。"""
    patch: dict[str, str] = {}
    if raw.has_consecutive:
        patch["maxConsecutive"] = (
            "" if raw.max_consecutive is None else str(raw.max_consecutive)
        )
    if raw.has_daily:
        patch["maxPerDay"] = "" if raw.max_per_day is None else str(raw.max_per_day)
    if raw.has_campus:
        patch["campusMove"] = "あり" if raw.allow_campus_move else "なし"
    if raw.has_mixed:
        patch["mixedMode"] = "あり" if raw.allow_mixed_mode_day else "なし"
    if raw.has_gap:
        patch["maxGap"] = "" if raw.max_gap is None else str(raw.max_gap)
    if raw.has_shift:
        patch["allowShift"] = "あり" if raw.allow_shift else "なし"
    if raw.has_attendance:
        # フォーム用。警告文の「ほどほど（自動）」は出さない
        if raw.attendance == "pack":
            patch["attendance"] = "固める"
        elif raw.attendance == "scatter":
            patch["attendance"] = "散らす"
        else:
            patch["attendance"] = "ほどほど"
    return patch


def _materialize_limits(raw: _LimitInput) -> StudentLimits:
    """デフォルト行の数字は目安。生徒の行に書かれたときだけ超えられない。"""
    return StudentLimits(
        max_consecutive=raw.max_consecutive if raw.has_consecutive else None,
        max_per_day=raw.max_per_day if raw.has_daily else None,
        allow_campus_move=raw.allow_campus_move if raw.has_campus else False,
        allow_mixed_mode_day=raw.allow_mixed_mode_day if raw.has_mixed else False,
        no_self_consecutive=raw.no_self_consecutive if raw.has_ng else frozenset(),
        deadline=raw.deadline if raw.has_deadline else None,
        deadline_required=raw.deadline_required if raw.has_strength else False,
        consecutive_hard=False,
        daily_hard=False,
        max_gap=raw.max_gap if raw.has_gap and raw.max_gap is not None else 1,
        attendance=raw.attendance if raw.has_attendance else "auto",
        preferred_weekdays=raw.preferred_weekdays if raw.has_weekdays else frozenset(),
        preferred_periods=raw.preferred_periods if raw.has_periods else frozenset(),
        must_placements=raw.must_placements if raw.has_musts else (),
        window_requests=raw.window_requests if raw.has_windows else (),
        mode_preference=raw.mode_preference if raw.has_mode_preference else "",
        study_gap_min=raw.study_gap_min if raw.has_study_gap else None,
        study_gap_max=raw.study_gap_max if raw.has_study_gap else None,
        steady_period_min=raw.steady_period_min if raw.has_steady_period else None,
        steady_period_max=raw.steady_period_max if raw.has_steady_period else None,
        preferred_consecutive=raw.preferred_consecutive if raw.has_preferred_consecutive else (),
        allow_shift=raw.allow_shift if raw.has_shift else False,
    )


def _overlay_limits(base: StudentLimits, raw: _LimitInput) -> StudentLimits:
    return StudentLimits(
        max_consecutive=raw.max_consecutive if raw.has_consecutive else base.max_consecutive,
        max_per_day=raw.max_per_day if raw.has_daily else base.max_per_day,
        allow_campus_move=raw.allow_campus_move if raw.has_campus else base.allow_campus_move,
        allow_mixed_mode_day=raw.allow_mixed_mode_day if raw.has_mixed else base.allow_mixed_mode_day,
        no_self_consecutive=raw.no_self_consecutive if raw.has_ng else base.no_self_consecutive,
        deadline=raw.deadline if raw.has_deadline else base.deadline,
        deadline_required=raw.deadline_required if raw.has_strength else base.deadline_required,
        consecutive_hard=raw.has_consecutive or base.consecutive_hard,
        daily_hard=raw.has_daily or base.daily_hard,
        max_gap=raw.max_gap if raw.has_gap and raw.max_gap is not None else base.max_gap,
        attendance=raw.attendance if raw.has_attendance else base.attendance,
        preferred_weekdays=raw.preferred_weekdays if raw.has_weekdays else base.preferred_weekdays,
        preferred_periods=raw.preferred_periods if raw.has_periods else base.preferred_periods,
        must_placements=raw.must_placements if raw.has_musts else base.must_placements,
        window_requests=raw.window_requests if raw.has_windows else base.window_requests,
        mode_preference=raw.mode_preference if raw.has_mode_preference else base.mode_preference,
        study_gap_min=raw.study_gap_min if raw.has_study_gap else base.study_gap_min,
        study_gap_max=raw.study_gap_max if raw.has_study_gap else base.study_gap_max,
        steady_period_min=raw.steady_period_min if raw.has_steady_period else base.steady_period_min,
        steady_period_max=raw.steady_period_max if raw.has_steady_period else base.steady_period_max,
        preferred_consecutive=(
            raw.preferred_consecutive if raw.has_preferred_consecutive else base.preferred_consecutive
        ),
        allow_shift=raw.allow_shift if raw.has_shift else base.allow_shift,
    )


_ATTENDANCE = {"固める": "pack", "散らす": "scatter", "ほどほど": "auto"}


def _attendance_label(value: str) -> str:
    if value == "pack":
        return "固める"
    if value == "scatter":
        return "散らす"
    return "ほどほど（自動）"


def _parse_attendance(value, row: int, warnings: list[str]) -> str | None:
    if not _filled(value):
        return None
    text = str(value).strip()
    if text in _ATTENDANCE:
        return _ATTENDANCE[text]
    warnings.append(f"生徒属性 {row}行: 通塾頻度「{text}」は固める・散らす・ほどほどのどれかです。ほどほどにします")
    return "auto"


_MODE_PREFERENCE = {
    "対面": "face",
    "ol": "online",
    "ｏｌ": "online",
    "オンライン": "online",
    "ｵﾝﾗｲﾝ": "online",
    "mix": "mix",
    "ｍｉｘ": "mix",
    "ミックス": "mix",
    "混ぜる": "mix",
    "混合": "mix",
}


def _parse_mode_preference(value, row: int, warnings: list[str]) -> str | None:
    """対面 / OL / mix。空欄は希望なし。"""
    if not _preference_filled(value):
        return None
    text = str(value).strip().translate(_FULLWIDTH_DIGITS).casefold()
    # casefold で OL→ol。日本語キーはそのまま再正規化
    raw = str(value).strip()
    key = raw.translate(_FULLWIDTH_DIGITS)
    mapped = _MODE_PREFERENCE.get(key) or _MODE_PREFERENCE.get(key.casefold())
    if mapped is None and text in _MODE_PREFERENCE:
        mapped = _MODE_PREFERENCE[text]
    if mapped is None:
        warnings.append(f"生徒属性 {row}行: 対面OL優先「{raw}」は対面・OL・mixのどれかです")
        return None
    return mapped


_STUDY_GAP = re.compile(
    r"^(?P<lo>\d+)\s*(?:[-~〜～－—]\s*(?P<hi>\d+))?$"
)


def _parse_study_gap(value, row: int, warnings: list[str]) -> tuple[int | None, int | None]:
    """1 または 1-2。コマ間自習の希望幅（上限は空きコマ上限側）。"""
    if not _preference_filled(value):
        return None, None
    text = str(value).strip().translate(_FULLWIDTH_DIGITS)
    text = re.sub(r"[\s\u3000]+", "", text)
    text = text.replace("コマ", "").replace("空き", "").replace("空", "")
    matched = _STUDY_GAP.fullmatch(text)
    if matched is None:
        warnings.append(f"生徒属性 {row}行: コマ間自習「{value}」は 1 や 1-2 のように書いてください")
        return None, None
    lo = int(matched.group("lo"))
    hi = int(matched.group("hi")) if matched.group("hi") is not None else lo
    if lo > hi:
        lo, hi = hi, lo
    if lo < 0 or hi > 6:
        warnings.append(f"生徒属性 {row}行: コマ間自習「{value}」は0〜6の範囲で書いてください")
        return None, None
    return lo, hi


_STEADY_PERIOD = re.compile(
    r"^(?P<lo>\d+)\s*限?\s*(?:[-~〜～－—]\s*(?P<hi>\d+)\s*限?)?$"
)


def _parse_steady_period(value, row: int, warnings: list[str]) -> tuple[int | None, int | None]:
    """1-8 / 2-5。できれば時間帯を揃えたい範囲。"""
    if not _preference_filled(value):
        return None, None
    text = str(value).strip().translate(_FULLWIDTH_DIGITS)
    text = re.sub(r"[\s\u3000]+", "", text)
    text = text.replace("時限", "限")
    matched = _STEADY_PERIOD.fullmatch(text)
    if matched is None:
        warnings.append(f"生徒属性 {row}行: 時間帯一定「{value}」は 1-8 や 2-5 のように書いてください")
        return None, None
    lo = int(matched.group("lo"))
    hi = int(matched.group("hi")) if matched.group("hi") is not None else lo
    if lo > hi:
        lo, hi = hi, lo
    if lo < 1 or hi > 8:
        warnings.append(f"生徒属性 {row}行: 時間帯一定「{value}」は1〜8限の範囲で書いてください")
        return None, None
    return lo, hi


_NONE_WORDS = {"なし", "無し", "無", "ない", "なし。"}
_WEEKDAY_TOKEN = {
    "月": 0,
    "月曜": 0,
    "月曜日": 0,
    "火": 1,
    "火曜": 1,
    "火曜日": 1,
    "水": 2,
    "水曜": 2,
    "水曜日": 2,
    "木": 3,
    "木曜": 3,
    "木曜日": 3,
    "金": 4,
    "金曜": 4,
    "金曜日": 4,
    "土": 5,
    "土曜": 5,
    "土曜日": 5,
    "日": 6,
    "日曜": 6,
    "日曜日": 6,
}


def _preference_filled(value) -> bool:
    if not _filled(value):
        return False
    return str(value).strip() not in _NONE_WORDS


def _split_preference(value) -> list[str]:
    text = str(value).strip().replace("，", ",").replace("、", ",").replace("・", ",").replace("/", ",")
    parts = []
    for chunk in text.replace(" ", ",").replace("\u3000", ",").split(","):
        part = chunk.strip()
        if part:
            parts.append(part)
    return parts


def _parse_weekday_set(
    value,
    row: int,
    warnings: list[str],
    *,
    sheet: str,
    column: str,
) -> frozenset[int]:
    if not _preference_filled(value):
        return frozenset()
    found: set[int] = set()
    for part in _split_preference(value):
        key = part
        if key not in _WEEKDAY_TOKEN:
            key = part.rstrip("曜日")
        if key not in _WEEKDAY_TOKEN and part[:1] in _WEEKDAY_TOKEN:
            key = part[:1]
        if key in _WEEKDAY_TOKEN:
            found.add(_WEEKDAY_TOKEN[key])
            continue
        warnings.append(f"{sheet} {row}行: {column}「{part}」は月〜日として読んでいません")
    return frozenset(found)


def _preferred_weekdays(value, row: int, warnings: list[str]) -> frozenset[int]:
    return _parse_weekday_set(value, row, warnings, sheet="生徒属性", column="希望曜日")


def _parse_designated_holidays(
    value,
    row: int,
    warnings: list[str],
    course: Course,
    *,
    sheet: str = "講師公休",
) -> frozenset[date]:
    if value is None or (isinstance(value, str) and str(value).strip() in ("", *_NONE_WORDS)):
        return frozenset()
    if isinstance(value, datetime):
        values = [value.date()]
    elif isinstance(value, date):
        values = [value]
    else:
        values = []
        for part in _split_must_entries(value):
            parsed = _parse_must_day(part, course.start.year, not_before=course.start)
            if parsed is None:
                warnings.append(f"{sheet} {row}行: 指定公休「{part}」の日付が読めません")
                continue
            values.append(parsed)
    found: set[date] = set()
    for day in values:
        if day < course.start or day > course.end:
            warnings.append(
                f"{sheet} {row}行: 指定公休 {day.month}/{day.day} は講習期間外なので使いません"
            )
            continue
        found.add(day)
    return frozenset(found)


def _preferred_periods(
    value,
    row: int,
    warnings: list[str],
    *,
    sheet: str = "生徒属性",
    column: str = "希望時間帯",
) -> frozenset[int]:
    if not _preference_filled(value):
        return frozenset()
    found: set[int] = set()
    for part in _split_preference(value):
        text = part.replace("時限", "限").strip()
        if text.endswith("限"):
            text = text[:-1]
        try:
            period = int(text)
        except ValueError:
            warnings.append(f"{sheet} {row}行: {column}「{part}」は1〜8限として読んでいません")
            continue
        if 1 <= period <= 8:
            found.add(period)
        else:
            warnings.append(f"{sheet} {row}行: {column}「{part}」は1〜8限として読んでいません")
    return frozenset(found)


_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９／－", "0123456789/-")
_MODE_TOKEN = {
    "対面": Mode.FACE,
    "OL": Mode.ONLINE,
    "ＯＬ": Mode.ONLINE,
    "オンライン": Mode.ONLINE,
    "ｵﾝﾗｲﾝ": Mode.ONLINE,
}
_SUBJECT_NAMES = tuple(name for name, _key in SUBJECTS)


@dataclass(frozen=True)
class TeacherShare:
    """同一科目複数担当の内訳1件。mode が無ければ合計コマの重み。"""

    teacher_name: str
    count: int
    mode: Mode | None = None


def _parse_multi_teacher_assignments(
    value, row: int, warnings: list[str]
) -> dict[str, list[TeacherShare]]:
    """算数:吉岡3,江田6　国語:吉野 OL 2 森 対面 3 を科目ごとの内訳へ。"""
    text = str(value).strip().translate(_FULLWIDTH_DIGITS)
    if not text:
        return {}
    sections = _split_multi_teacher_sections(text)
    if not sections:
        warnings.append(f"生徒属性 {row}行: 同一科目複数担当「{value}」から科目が読めません")
        return {}
    found: dict[str, list[TeacherShare]] = {}
    for subject, body in sections:
        shares = _parse_teacher_shares(body, row, warnings, subject=subject)
        if shares:
            found[subject] = shares
    return found


def _split_multi_teacher_sections(text: str) -> list[tuple[str, str]]:
    pattern = re.compile(rf"({'|'.join(_KNOWN_SUBJECTS)})\s*[:：]")
    matches = list(pattern.finditer(text))
    sections: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[start:end].strip(" \t\u3000,，、")
        if body:
            sections.append((match.group(1), body))
    return sections


def _parse_teacher_shares(
    body: str, row: int, warnings: list[str], *, subject: str
) -> list[TeacherShare]:
    text = body.translate(_FULLWIDTH_DIGITS).replace("，", ",").replace("、", ",")
    for token in sorted(_MODE_TOKEN, key=len, reverse=True):
        text = text.replace(token, f" {token} ")
    text = re.sub(r"(\d+)", r" \1 ", text)
    text = text.replace(",", " ")
    tokens = [part for part in re.split(r"[\s\u3000]+", text) if part]
    shares: list[TeacherShare] = []
    index = 0
    while index < len(tokens):
        name_parts: list[str] = []
        while (
            index < len(tokens)
            and tokens[index] not in _MODE_TOKEN
            and not tokens[index].isdigit()
            and tokens[index] not in _KNOWN_SUBJECTS
        ):
            name_parts.append(tokens[index])
            index += 1
        if not name_parts:
            warnings.append(
                f"生徒属性 {row}行: {subject}の複数担当「{body}」の講師名が読めません"
            )
            break
        mode = None
        if index < len(tokens) and tokens[index] in _MODE_TOKEN:
            mode = _MODE_TOKEN[tokens[index]]
            index += 1
        if index >= len(tokens) or not tokens[index].isdigit():
            warnings.append(
                f"生徒属性 {row}行: {subject}の複数担当「{' '.join(name_parts)}」にコマ数がありません"
            )
            break
        count = int(tokens[index])
        index += 1
        if count <= 0:
            continue
        shares.append(
            TeacherShare(
                teacher_name=normalize_name(" ".join(name_parts)),
                count=count,
                mode=mode,
            )
        )
    return shares


def _resolve_teacher_shares(
    shares: list[TeacherShare],
    teachers: list[Teacher],
    warnings: list[str],
    *,
    row: int,
    subject: str,
) -> list[TeacherShare]:
    resolved: list[TeacherShare] = []
    for share in shares:
        teacher, ambiguous = _match_teacher(share.teacher_name, teachers)
        if ambiguous:
            warnings.append(
                f"生徒属性 {row}行: {subject}の複数担当「{share.teacher_name}」は名簿の一人に決められません"
            )
            continue
        if teacher is not None:
            name = teacher.name
        else:
            name = _teacher_lookup_name(share.teacher_name)
            warnings.append(
                f"生徒属性 {row}行: {subject}の複数担当「{share.teacher_name}」は講師属性にありません"
            )
        resolved.append(TeacherShare(teacher_name=name, count=share.count, mode=share.mode))
    return resolved


def allocate_teacher_shares(
    face_total: int,
    online_total: int,
    survey_teachers: list[str],
    shares: list[TeacherShare],
) -> dict[tuple[str, Mode], int]:
    """アンケート希望数を複数担当の内訳へ配分する。(講師, 形態) → コマ数。"""
    if face_total < 0 or online_total < 0 or face_total + online_total <= 0 or not shares:
        return {}
    survey_names = list(dict.fromkeys(name for name in survey_teachers if name))
    written_names = list(dict.fromkeys(share.teacher_name for share in shares))
    partial = any(name not in written_names for name in survey_names)
    has_mode = any(share.mode is not None for share in shares)
    if has_mode:
        return _allocate_moded_shares(
            face_total, online_total, survey_names, shares, partial=partial
        )
    return _allocate_unmoded_shares(
        face_total, online_total, survey_names, shares, partial=partial
    )


def _allocate_unmoded_shares(
    face_total: int,
    online_total: int,
    survey_names: list[str],
    shares: list[TeacherShare],
    *,
    partial: bool,
) -> dict[tuple[str, Mode], int]:
    weights_map: dict[str, int] = {}
    order: list[str] = []
    for share in shares:
        if share.teacher_name not in weights_map:
            order.append(share.teacher_name)
            weights_map[share.teacher_name] = 0
        weights_map[share.teacher_name] += share.count
    survey_total = face_total + online_total
    if partial:
        used = sum(weights_map.values())
        remainder_name = next((name for name in survey_names if name not in weights_map), None)
        if used >= survey_total or remainder_name is None:
            names = order
            totals = apportion(survey_total, [weights_map[name] for name in names])
            teacher_totals = dict(zip(names, totals))
        else:
            teacher_totals = dict(weights_map)
            teacher_totals[remainder_name] = survey_total - used
    else:
        names = order
        weights = [weights_map[name] for name in names]
        if sum(weights) == survey_total:
            teacher_totals = dict(zip(names, weights))
        else:
            teacher_totals = dict(zip(names, apportion(survey_total, weights)))
    names = list(teacher_totals.keys())
    weights = [teacher_totals[name] for name in names]
    face_parts = apportion(face_total, weights)
    online_parts = apportion(online_total, weights)
    result: dict[tuple[str, Mode], int] = {}
    for index, name in enumerate(names):
        if face_parts[index] > 0:
            result[(name, Mode.FACE)] = face_parts[index]
        if online_parts[index] > 0:
            result[(name, Mode.ONLINE)] = online_parts[index]
    return result


def _allocate_moded_shares(
    face_total: int,
    online_total: int,
    survey_names: list[str],
    shares: list[TeacherShare],
    *,
    partial: bool,
) -> dict[tuple[str, Mode], int]:
    face_claims: dict[str, int] = {}
    online_claims: dict[str, int] = {}
    order: list[str] = []
    overall: dict[str, int] = {}
    for share in shares:
        if share.mode is None:
            continue
        if share.teacher_name not in order:
            order.append(share.teacher_name)
        overall[share.teacher_name] = overall.get(share.teacher_name, 0) + share.count
        target = face_claims if share.mode == Mode.FACE else online_claims
        target[share.teacher_name] = target.get(share.teacher_name, 0) + share.count
    remainder_name = next((name for name in survey_names if name not in order), None)
    result: dict[tuple[str, Mode], int] = {}
    for mode, pool, claims in (
        (Mode.FACE, face_total, face_claims),
        (Mode.ONLINE, online_total, online_claims),
    ):
        if pool <= 0:
            continue
        claimed_sum = sum(claims.values())
        if partial and remainder_name is not None:
            if claimed_sum >= pool:
                names = [name for name in order if name in claims]
                parts = apportion(pool, [claims[name] for name in names]) if names else []
                for name, count in zip(names, parts):
                    if count > 0:
                        result[(name, mode)] = count
            else:
                for name, count in claims.items():
                    if count > 0:
                        result[(name, mode)] = count
                left = pool - claimed_sum
                if left > 0:
                    result[(remainder_name, mode)] = result.get((remainder_name, mode), 0) + left
            continue
        if not claims:
            names = order
            weights = [overall[name] for name in names]
            parts = apportion(pool, weights) if names and sum(weights) > 0 else []
            for name, count in zip(names, parts):
                if count > 0:
                    result[(name, mode)] = count
            continue
        names = [name for name in order if name in claims]
        weights = [claims[name] for name in names]
        if claimed_sum == pool:
            for name, count in claims.items():
                if count > 0:
                    result[(name, mode)] = count
        else:
            parts = apportion(pool, weights)
            for name, count in zip(names, parts):
                if count > 0:
                    result[(name, mode)] = count
    return result


def _apply_multi_teacher_assignments(
    student: Student,
    by_subject: dict[str, list[TeacherShare]],
    teachers: list[Teacher],
    warnings: list[str],
    *,
    row: int,
) -> None:
    for subject, shares in by_subject.items():
        resolved = _resolve_teacher_shares(
            shares, teachers, warnings, row=row, subject=subject
        )
        if not resolved:
            continue
        existing = [contract for contract in student.contracts if contract.subject == subject]
        if not existing:
            warnings.append(
                f"生徒属性 {row}行: {subject}の複数担当がありますが、生徒アンケートに希望がありません"
            )
            continue
        if any(share.mode is not None for share in resolved) and any(
            share.mode is None for share in resolved
        ):
            warnings.append(
                f"生徒属性 {row}行: {subject}の複数担当は対面/OLの有無を揃えてください"
            )
            continue
        face_total = sum(contract.count for contract in existing if contract.mode == Mode.FACE)
        online_total = sum(contract.count for contract in existing if contract.mode == Mode.ONLINE)
        survey_teachers = list(
            dict.fromkeys(
                (contract.teacher.name if contract.teacher is not None else contract.teacher_name)
                for contract in existing
            )
        )
        allocated = allocate_teacher_shares(
            face_total, online_total, survey_teachers, resolved
        )
        if not allocated:
            continue
        student.contracts = [contract for contract in student.contracts if contract.subject != subject]
        for (teacher_name, mode), count in allocated.items():
            if count <= 0:
                continue
            teacher, ambiguous = _match_teacher(teacher_name, teachers)
            status, campus, candidates = decide_face_campus(
                student.campuses,
                teacher,
                teacher_ambiguous=ambiguous,
            )
            if teacher is None and not ambiguous:
                status = FaceStatus.TEACHER_UNKNOWN
            student.contracts.append(
                Contract(
                    student_name=student.name,
                    subject=subject,
                    teacher_name=teacher.name if teacher is not None else teacher_name,
                    mode=mode,
                    count=count,
                    teacher=teacher,
                    face_status=status,
                    campus=campus,
                    campus_candidates=candidates,
                )
            )


def _must_placements(
    value,
    row: int,
    warnings: list[str],
    *,
    year: int | None = None,
    course_start: date | None = None,
    required: bool = True,
) -> tuple[MustPlacement, ...]:
    """互換用。〇コマ付きは捨てるので、シート読込は _day_schedule を使う。"""
    return _day_schedule(
        value, row, warnings, year=year, course_start=course_start, required=required
    )[0]


def _day_schedule(
    value,
    row: int,
    warnings: list[str],
    *,
    year: int | None = None,
    course_start: date | None = None,
    required: bool = True,
) -> tuple[tuple[MustPlacement, ...], tuple[WindowRequest, ...]]:
    """日程列。通常は MustPlacement、12/29 2コマ は単日の WindowRequest。"""
    if not _preference_filled(value):
        return (), ()
    base_year = year or (course_start.year if course_start else date.today().year)
    musts: list[MustPlacement] = []
    windows: list[WindowRequest] = []
    for entry in _split_must_entries(value):
        day_windows = _parse_day_count_entry(
            entry, row, warnings, base_year, required=required, course_start=course_start
        )
        if day_windows is not None:
            windows.extend(day_windows)
            continue
        parsed = _parse_must_entry(
            entry, row, warnings, base_year, required=required, course_start=course_start
        )
        if parsed is not None:
            musts.append(parsed)
    return tuple(musts), tuple(windows)


_WINDOW_RANGE = re.compile(
    r"^(?P<start>(?:\d{4}[/-])?\d{1,2}[/-]\d{1,2})\s*[-~〜～－—]\s*"
    r"(?P<end>(?:\d{4}[/-])?\d{1,2}[/-]\d{1,2})\s*(?P<body>.*)$"
)
_WINDOW_COUNT = re.compile(r"(\d+)\s*コマ")
_DAY_COUNT_HEAD = re.compile(
    r"^(?P<day>(?:\d{4}[/-])?\d{1,2}[/-]\d{1,2})\s+(?P<body>.+)$"
)


def _window_requests(
    value,
    row: int,
    warnings: list[str],
    *,
    year: int | None = None,
    course_start: date | None = None,
    required: bool,
) -> tuple[WindowRequest, ...]:
    if not _preference_filled(value):
        return ()
    base_year = year or (course_start.year if course_start else date.today().year)
    items: list[WindowRequest] = []
    for entry in _split_must_entries(value):
        items.extend(
            _parse_window_entry(
                entry, row, warnings, base_year, required=required, course_start=course_start
            )
        )
    return tuple(items)


def _parse_day_count_entry(
    entry: str,
    row: int,
    warnings: list[str],
    year: int,
    *,
    required: bool,
    course_start: date | None = None,
) -> list[WindowRequest] | None:
    """12/29 2コマ / 12/29 2コマ 算数 → その日だけの期間希望。該当しなければ None。"""
    text = re.sub(r"[\s\u3000]+", " ", entry.translate(_FULLWIDTH_DIGITS)).strip()
    matched = _DAY_COUNT_HEAD.match(text)
    if matched is None:
        return None
    body = matched.group("body").strip()
    if _WINDOW_COUNT.search(body) is None:
        return None
    day = _parse_must_day(matched.group("day"), year, not_before=course_start)
    if day is None:
        label = "必ず入れる日程" if required else "出来れば入れる日程"
        warnings.append(f"生徒属性 {row}行: {label}「{entry}」の日付が読めません")
        return []
    counts = list(_WINDOW_COUNT.finditer(body))
    found: list[WindowRequest] = []
    for index, hit in enumerate(counts):
        count = int(hit.group(1))
        if count <= 0:
            label = "必ず入れる日程" if required else "出来れば入れる日程"
            warnings.append(f"生徒属性 {row}行: {label}「{entry}」のコマ数が不正です")
            continue
        # コマ数の前に時限などがあると属性に紛れないよう、各コマ指定の後ろだけ読む
        attr_start = hit.end()
        attr_end = counts[index + 1].start() if index + 1 < len(counts) else len(body)
        prefix = body[: hit.start()].strip()
        if prefix and index == 0:
            # 「2限 2コマ」のように時限とコマが同居したら従来の日程として扱う
            if _parse_must_period(prefix.split()[0]) is not None:
                return None
        subject, teacher, mode, campus = _parse_window_attrs(body[attr_start:attr_end])
        found.append(
            WindowRequest(
                start=day,
                end=day,
                count=count,
                required=required,
                subject=subject,
                teacher=teacher,
                mode=mode,
                campus=campus,
            )
        )
    return found


def _parse_window_entry(
    entry: str,
    row: int,
    warnings: list[str],
    year: int,
    *,
    required: bool,
    course_start: date | None = None,
) -> list[WindowRequest]:
    text = re.sub(r"[\s\u3000]+", " ", entry.translate(_FULLWIDTH_DIGITS)).strip()
    matched = _WINDOW_RANGE.match(text)
    if matched is None:
        warnings.append(f"生徒属性 {row}行: 期間「{entry}」の日付範囲が読めません")
        return []
    start = _parse_must_day(matched.group("start"), year, not_before=course_start)
    end = _parse_must_day(matched.group("end"), year, not_before=course_start)
    if start is None or end is None:
        warnings.append(f"生徒属性 {row}行: 期間「{entry}」の日付が読めません")
        return []
    if end < start:
        try:
            end = date(end.year + 1, end.month, end.day)
        except ValueError:
            warnings.append(f"生徒属性 {row}行: 期間「{entry}」の終了日が不正です")
            return []
    body = matched.group("body").strip()
    counts = list(_WINDOW_COUNT.finditer(body))
    if not counts:
        warnings.append(f"生徒属性 {row}行: 期間「{entry}」にコマ数がありません")
        return []
    found: list[WindowRequest] = []
    for index, hit in enumerate(counts):
        count = int(hit.group(1))
        if count <= 0:
            warnings.append(f"生徒属性 {row}行: 期間「{entry}」のコマ数が不正です")
            continue
        attr_start = hit.end()
        attr_end = counts[index + 1].start() if index + 1 < len(counts) else len(body)
        subject, teacher, mode, campus = _parse_window_attrs(body[attr_start:attr_end])
        found.append(
            WindowRequest(
                start=start,
                end=end,
                count=count,
                required=required,
                subject=subject,
                teacher=teacher,
                mode=mode,
                campus=campus,
            )
        )
    return found


def _parse_window_attrs(text: str) -> tuple[str | None, str | None, Mode | None, str | None]:
    tokens = [part for part in re.split(r"[\s\u3000]+", text.strip()) if part]
    subject = None
    mode = None
    campus = None
    leftover: list[str] = []
    for token in tokens:
        if token in _SUBJECT_NAMES and subject is None:
            subject = token
            continue
        if token in _MODE_TOKEN and mode is None:
            mode = _MODE_TOKEN[token]
            continue
        if token.endswith("校") and campus is None:
            campus = token
            continue
        leftover.append(token)
    teacher = normalize_name(" ".join(leftover)) if leftover else None
    if teacher == "":
        teacher = None
    return subject, teacher, mode, campus


def _split_must_entries(value) -> list[str]:
    text = str(value).strip().translate(_FULLWIDTH_DIGITS)
    text = text.replace("，", ",").replace("、", ",")
    return [part.strip() for part in text.split(",") if part.strip()]


def _parse_must_entry(
    entry: str,
    row: int,
    warnings: list[str],
    year: int,
    *,
    required: bool = True,
    course_start: date | None = None,
) -> MustPlacement | None:
    normalized = re.sub(r"[\s\u3000]+", " ", entry.translate(_FULLWIDTH_DIGITS)).strip()
    tokens = [part for part in normalized.split(" ") if part]
    if not tokens:
        return None
    day = _parse_must_day(tokens[0], year, not_before=course_start)
    if day is None:
        label = "必ず入れる日程" if required else "出来れば入れる日程"
        warnings.append(f"生徒属性 {row}行: {label}「{entry}」の日付が読めません")
        return None
    index = 1
    period = None
    if index < len(tokens):
        maybe_period = _parse_must_period(tokens[index])
        if maybe_period is not None:
            period = maybe_period
            index += 1
    rest = tokens[index:]
    campus = None
    mode = None
    if rest and rest[-1].endswith("校"):
        campus = rest[-1]
        rest = rest[:-1]
    if rest and rest[-1] in _MODE_TOKEN:
        mode = _MODE_TOKEN[rest[-1]]
        rest = rest[:-1]
    subject = None
    if rest and rest[0] in _SUBJECT_NAMES:
        subject = rest[0]
        rest = rest[1:]
    teacher = normalize_name(" ".join(rest)) if rest else None
    if teacher == "":
        teacher = None
    return MustPlacement(
        day=day,
        period=period,
        subject=subject,
        teacher=teacher,
        mode=mode,
        campus=campus,
        required=required,
    )


def _parse_must_day(
    token: str, year: int, *, not_before: date | None = None
) -> date | None:
    text = token.translate(_FULLWIDTH_DIGITS).strip()
    match = re.fullmatch(r"(?:(\d{4})[/-])?(\d{1,2})[/-](\d{1,2})", text)
    if not match:
        return None
    raw_year, month, day = match.groups()
    try:
        parsed = date(int(raw_year) if raw_year else year, int(month), int(day))
    except ValueError:
        return None
    if raw_year is None and not_before is not None and parsed < not_before:
        try:
            parsed = date(parsed.year + 1, parsed.month, parsed.day)
        except ValueError:
            return None
    return parsed


def _parse_must_period(token: str) -> int | None:
    text = token.translate(_FULLWIDTH_DIGITS).replace("時限", "限").strip()
    match = re.fullmatch(r"(\d{1,2})限?", text)
    if not match:
        return None
    period = int(match.group(1))
    if 1 <= period <= 8:
        return period
    return None


def _clamp_gap(value: int | None) -> int | None:
    if value is None:
        return None
    return min(6, max(0, value))


def _clamp_daily(value: int | None) -> int | None:
    """1日上限。記入値はそのまま（1以上）。未記入のときの目安4は solve 側。"""
    if value is None:
        return None
    return max(1, value)


def _optional_int(value) -> int | None:
    if value is None:
        return None
    return _as_int(value)


def _is_yes(value) -> bool:
    return value is not None and str(value).strip() in _YES


def _is_required(value) -> bool:
    """必須だけ強い期限。希望・極力は弱い期限。"""
    return value is not None and str(value).strip() == "必須"


def _deadline_strength_label(value) -> str:
    text = "" if value is None else str(value).strip()
    if text == "必須":
        return "必須"
    if text in {"希望", "極力"}:
        return "希望"
    return text


def _attrs_complete_value(value) -> bool:
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    text = str(value).strip().replace("\u3000", " ")
    if not text:
        return False
    lowered = text.lower()
    return text in {"済", "済み", "完了", "入力完了", "1", "はい", "あり", "〇", "○"} or lowered in {
        "true",
        "yes",
        "ok",
        "done",
    }


def _optional_date(value) -> date | None:
    if value is None or value == "":
        return None
    if str(value).strip() in {"なし", "無し", "無", "ない"}:
        return None
    return _as_date(value)


def _ng_subjects(value, row: int, warnings: list[str]) -> frozenset[str]:
    if value is None or str(value).strip() == "":
        return frozenset()
    found: set[str] = set()
    for part in re.split(r"[、,，/\s\u3000]+", str(value).strip()):
        if not part:
            continue
        if part in _KNOWN_SUBJECTS:
            found.add(part)
            continue
        doubled = next((subject for subject in _KNOWN_SUBJECTS if part == subject * 2), None)
        if doubled is not None:
            found.add(doubled)
            continue
        warnings.append(f"生徒属性 {row}行: 連コマNG科目「{part}」は科目名として読んでいません")
    return frozenset(found)


def _parse_preferred_consecutive(value, row: int, warnings: list[str]) -> tuple[PreferredConsecutive, ...]:
    """連続希望科目。例: 国語 四谷本部校,算数 四谷本部校 / 校舎省略なら 算数,国語。"""
    if value is None or str(value).strip() == "":
        return ()
    by_campus: dict[str, set[str]] = {}
    for raw_part in re.split(r"[、,，]+", str(value).strip()):
        part = raw_part.strip()
        if not part:
            continue
        subject = next((name for name in _KNOWN_SUBJECTS if part.startswith(name)), None)
        if subject is None:
            warnings.append(f"生徒属性 {row}行: 連続希望科目「{part}」は科目名として読んでいません")
            continue
        campus = normalize_campus(normalize_name(part[len(subject) :]).strip())
        if campus and not campus.endswith("校"):
            warnings.append(f"生徒属性 {row}行: 連続希望科目の校舎「{campus}」は校で終わらないので読んでいません")
            continue
        by_campus.setdefault(campus, set()).add(subject)
    groups = [
        PreferredConsecutive(campus=campus, subjects=frozenset(subjects))
        for campus, subjects in sorted(by_campus.items())
        if len(subjects) >= 2
    ]
    for campus, subjects in sorted(by_campus.items()):
        if len(subjects) < 2:
            label = campus or "校舎未指定"
            warnings.append(
                f"生徒属性 {row}行: 連続希望科目の{label}は科目が1つだけなので連コマ希望になりません"
            )
    return tuple(groups)


def _subject_from_title(title: str) -> str:
    for subject, _key in SUBJECTS:
        if title.startswith(subject):
            return subject
    return ""


def _load_group_sessions(
    worksheet, teachers: list[Teacher], course_start: date, warnings: list[str]
) -> list[GroupSession]:
    headers: dict[str, int] = {}
    for cell in worksheet[1]:
        if cell.value is None or str(cell.value).strip() == "":
            continue
        headers[str(cell.value).strip()] = cell.column
    needed = ("講師", "タイトル", "日付", "限")
    if any(name not in headers for name in needed):
        warnings.append("集団・少人数日程: 講師・タイトル・日付・限の見出しがありません")
        return []
    sessions: list[GroupSession] = []
    seen_titles: set[str] = set()
    for row in range(2, (worksheet.max_row or 1) + 1):
        raw_teacher = worksheet.cell(row, headers["講師"]).value
        raw_title = worksheet.cell(row, headers["タイトル"]).value
        if _blank(raw_teacher) and _blank(raw_title):
            continue
        title = "" if raw_title is None else str(raw_title).strip()
        if title == "":
            warnings.append(f"集団・少人数日程 {row}行: タイトルが空です")
            continue
        teacher, ambiguous = _match_teacher("" if raw_teacher is None else str(raw_teacher), teachers)
        teacher_name = teacher.name if teacher is not None else normalize_name(str(raw_teacher or ""))
        if teacher is None or ambiguous:
            warnings.append(f"集団・少人数日程 {row}行: 講師を名簿の一人に決められません ({raw_teacher})")
        kind = "集団"
        if "種別" in headers:
            raw_kind = worksheet.cell(row, headers["種別"]).value
            if not _blank(raw_kind):
                kind = str(raw_kind).strip()
        slot = _group_slot(
            worksheet.cell(row, headers["日付"]).value,
            worksheet.cell(row, headers["限"]).value,
            course_start,
        )
        if slot is None:
            warnings.append(
                f"集団・少人数日程 {row}行: 日付と限として読めません "
                f"({worksheet.cell(row, headers['日付']).value} / {worksheet.cell(row, headers['限']).value})"
            )
            continue
        if title in seen_titles:
            warnings.append(f"集団・少人数日程 {row}行: タイトル「{title}」が重複しています")
            continue
        seen_titles.add(title)
        subject = _subject_from_title(title)
        if subject == "":
            warnings.append(f"集団・少人数日程 {row}行: タイトル「{title}」から科目を読めません")
        sessions.append(GroupSession(teacher_name, title, kind, slot, teacher, subject))
    return sessions


def _load_group_enrollment(worksheet, sessions: list[GroupSession], students: list[Student], warnings: list[str]) -> list[GroupSession]:
    headers = _header_map(worksheet, 1)
    if "生徒名" not in headers or "タイトル" not in headers:
        warnings.append("集団・少人数受講者: 生徒名またはタイトルの見出しがありません")
        return sessions
    by_title: dict[str, GroupSession] = {}
    for session in sessions:
        key = normalize_group_title(session.title)
        if key in by_title:
            warnings.append(
                f"集団・少人数受講者: タイトル「{session.title}」は"
                f"「{by_title[key].title}」と同じ扱いになります"
            )
        by_title[key] = session
    known = {normalize_name(student.name): student.name for student in students}
    enrolled: dict[str, list[str]] = {session.title: [] for session in sessions}
    for row in range(2, (worksheet.max_row or 1) + 1):
        raw_name = worksheet.cell(row, headers["生徒名"]).value
        if _blank(raw_name):
            continue
        key = normalize_name(str(raw_name))
        if key not in known:
            warnings.append(f"集団・少人数受講者 {row}行: 生徒アンケートにいない名前です ({raw_name})")
            student_name = key
        else:
            student_name = known[key]
        raw_titles = worksheet.cell(row, headers["タイトル"]).value
        if _blank(raw_titles):
            continue
        for part in re.split(r"[、,，]", str(raw_titles)):
            title = part.strip()
            if title == "":
                continue
            session = by_title.get(normalize_group_title(title))
            if session is None:
                warnings.append(f"集団・少人数受講者 {row}行: 日程にないタイトルです（{title}）")
                continue
            if student_name not in enrolled[session.title]:
                enrolled[session.title].append(student_name)
    by_student_slot: dict[tuple[str, Slot], list[str]] = {}
    for session in sessions:
        for student_name in enrolled[session.title]:
            by_student_slot.setdefault((student_name, session.slot), []).append(session.title)
    for (student_name, slot), titles in by_student_slot.items():
        if len(titles) < 2:
            continue
        shown = "」と「".join(titles)
        warnings.append(
            f"集団・少人数受講者: {student_name} は {slot.day.isoformat()} {slot.period}限に"
            f"「{shown}」が重なっています。同じ時限は受けられません"
        )
    return [
        GroupSession(
            session.teacher_name,
            session.title,
            session.kind,
            session.slot,
            session.teacher,
            session.subject,
            tuple(enrolled[session.title]),
        )
        for session in sessions
    ]


def _blank(value) -> bool:
    return value is None or str(value).strip() == ""


def _group_slot(raw_date, raw_period, course_start: date) -> Slot | None:
    period = _as_int(raw_period)
    if period is None or not 1 <= period <= 8:
        return None
    day = _flexible_date(raw_date, course_start)
    if day is None:
        return None
    return Slot(day, period)


def _flexible_date(value, course_start: date) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    for fmt in ("%m/%d", "%m-%d"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        day = date(course_start.year, parsed.month, parsed.day)
        if day < course_start:
            day = date(course_start.year + 1, parsed.month, parsed.day)
        return day
    return None


def _match_teacher(raw_name: str, teachers: list[Teacher]) -> tuple[Teacher | None, bool]:
    if not raw_name:
        return None, False
    name = normalize_name(raw_name)
    if any(separator in name for separator in ("、", ",", "，", "/", "／")):
        return None, True
    name = _teacher_lookup_name(name)
    compact = name.replace(" ", "")
    exact = [teacher for teacher in teachers if teacher.name.replace(" ", "") == compact]
    if len(exact) == 1:
        return exact[0], False
    if len(exact) > 1:
        return None, True
    family = [teacher for teacher in teachers if teacher.family_name == name or teacher.family_name == compact]
    if len(family) == 1:
        return family[0], False
    if len(family) > 1:
        return None, True
    return None, False


def _header_map(worksheet, max_row: int) -> dict[str, int]:
    headers: dict[str, int] = {}
    for row in worksheet.iter_rows(min_row=1, max_row=max_row, max_col=worksheet.max_column):
        for cell in row:
            if cell.value is not None and str(cell.value).strip() != "":
                headers[str(cell.value).strip()] = cell.column
    return headers


def _cell(worksheet, row: int, column: int):
    return worksheet.cell(row, column).value


def _as_int(value) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip()
        if text == "" or text.upper() in {"NULL", "NONE", "NA", "N/A", "-"}:
            return None
        return int(float(text))
    return int(value)


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    raise ValueError(f"日付として読めません: {value}")


def _slot_from_header(header: str, course_start: date) -> Slot:
    """d_MMDD_P。開始より前の月日は翌年（冬期の1月など）。"""
    _, mmdd, period = header.split("_")
    month = int(mmdd[:2])
    day = int(mmdd[2:])
    parsed = date(course_start.year, month, day)
    if parsed < course_start:
        parsed = date(course_start.year + 1, month, day)
    return Slot(parsed, int(period))
