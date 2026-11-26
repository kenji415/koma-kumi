"""生徒属性の画面入力と、スプレッドシート（ローカルxlsx／Google）への書き戻し。"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from koma.google_sheet import credentials_path, sheet_id, survey_path  # noqa: F401
from koma.load_survey import normalize_name
from koma.model import Role, Student, Survey, Teacher

ATTR_COLUMNS = (
    "生徒名",
    "連続上限",
    "1日上限",
    "校舎移動",
    "対面OL同日受講",
    "連コマNG科目",
    "期限日",
    "期限の強さ",
    "空きコマ上限",
    "通塾頻度",
    "前後倒し",
    "入力完了",
    "注意事項",
    "二人きり対面NG",
)

SHEET_NAME = "生徒属性"
NG_SHEET_NAME = "NG組合せ"
ALONE_NG_LABEL = "二人きり対面NG"


def attrs_payload(survey: Survey) -> dict[str, dict]:
    """カレンダーへ埋める属性フォーム用データ。"""
    payload: dict[str, dict] = {}
    for student in survey.students:
        limits = student.limits
        alone = list(student.alone_ng_teachers)
        if not alone and getattr(survey, "ng", None) is not None:
            alone = sorted(
                teacher
                for teacher, name in survey.ng.alone_pairs
                if name == student.name
            )
        form = student.attr_form or {}
        payload[student.name] = {
            # フォームはシート未入力を空欄のまま出す（内部 limits のデフォルトは求解側）
            "maxConsecutive": form.get("maxConsecutive", ""),
            "maxPerDay": form.get("maxPerDay", ""),
            "campusMove": form.get("campusMove", ""),
            "mixedMode": form.get("mixedMode", ""),
            "ngSubjects": sorted(limits.no_self_consecutive),
            "deadline": limits.deadline.isoformat() if limits.deadline else "",
            "deadlineStrength": student.deadline_strength
            or ("必須" if limits.deadline_required else ("希望" if limits.deadline else "")),
            "maxGap": form.get("maxGap", ""),
            # 通塾頻度だけ未入力でもほどほどを出しておく
            "attendance": form.get("attendance") or _attendance_label(limits.attendance),
            "allowShift": form.get("allowShift", ""),
            "countDelta": form.get("countDelta", ""),
            "notes": student.attr_notes or "",
            "aloneNgTeachers": alone,
            "complete": bool(student.attrs_complete),
        }
    return payload


def _attendance_label(value: str) -> str:
    if value == "pack":
        return "固める"
    if value == "scatter":
        return "散らす"
    return "ほどほど"


def _parse_teacher_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = value
    else:
        items = re.split(r"[、,，]+", str(value))
    found: list[str] = []
    seen: set[str] = set()
    for item in items:
        name = normalize_name(str(item))
        if not name or name in seen:
            continue
        seen.add(name)
        found.append(name)
    return found


def normalize_attr_input(raw: dict) -> dict[str, object]:
    """画面の値をシート向けに整える。"""
    ng = raw.get("ngSubjects") or []
    if isinstance(ng, str):
        ng = [part for part in ng.replace("、", ",").split(",") if part.strip()]
    deadline = str(raw.get("deadline") or "").strip()
    strength = str(raw.get("deadlineStrength") or "").strip()
    if strength == "極力":
        strength = "希望"
    if strength not in {"", "希望", "必須"}:
        raise ValueError("期限の強さは希望か必須です")
    attendance = str(raw.get("attendance") or "").strip() or "ほどほど"
    if attendance not in {"固める", "散らす", "ほどほど"}:
        raise ValueError("通塾頻度は固める・散らす・ほどほどです")
    campus = str(raw.get("campusMove") or "").strip()
    mixed = str(raw.get("mixedMode") or "").strip()
    shift = str(raw.get("allowShift") or "").strip()
    if campus not in {"", "あり", "なし"} or mixed not in {"", "あり", "なし"}:
        raise ValueError("校舎移動と対面OL同日はあり／なしです")
    if shift not in {"", "あり", "なし"}:
        raise ValueError("前後倒しはあり／なしです")

    def optional_int(key: str, *, allow_blank: bool = True):
        text = str(raw.get(key) or "").strip()
        if text in {"", "制限なし"}:
            if allow_blank:
                return None
            raise ValueError(f"{key} を選んでください")
        try:
            return int(text)
        except ValueError as error:
            raise ValueError(f"{key} は数字です") from error

    gap = optional_int("maxGap")
    if gap is not None and (gap < 0 or gap > 6):
        raise ValueError("空きコマ上限は0〜6です")

    daily = optional_int("maxPerDay")
    if daily is not None and (daily < 1 or daily > 8):
        raise ValueError("1日上限は1〜8です")

    complete = bool(raw.get("complete"))
    notes = str(raw.get("notes") or "").strip()
    alone_teachers = _parse_teacher_list(raw.get("aloneNgTeachers"))
    return {
        "連続上限": optional_int("maxConsecutive"),
        "1日上限": daily,
        "校舎移動": campus or None,
        "対面OL同日受講": mixed or None,
        "連コマNG科目": "、".join(str(item).strip() for item in ng if str(item).strip()),
        "期限日": deadline or None,
        "期限の強さ": strength or None,
        "空きコマ上限": gap,
        "通塾頻度": attendance,
        "前後倒し": shift or None,
        "入力完了": "済" if complete else "",
        "注意事項": notes or None,
        "二人きり対面NG": "、".join(alone_teachers) or None,
    }


def _compact_person_name(value: str | None) -> str:
    return normalize_name(value or "").replace(" ", "")


def _names_match(left: str | None, right: str | None) -> bool:
    a = _compact_person_name(left)
    b = _compact_person_name(right)
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def teacher_by_name(survey: Survey, teacher_name: str) -> Teacher | None:
    want = _compact_person_name(teacher_name)
    if not want:
        return None
    for teacher in survey.teachers:
        if _names_match(teacher.name, teacher_name):
            return teacher
    return None


def students_for_teacher(survey: Survey, teacher_name: str) -> set[str]:
    names: set[str] = set()
    want = _compact_person_name(teacher_name)
    if not want:
        return names
    for student in survey.students:
        for assigned in (student.assigned_teachers or {}).values():
            if any(_names_match(name, teacher_name) for name in assigned):
                names.add(student.name)
                break
        else:
            for contract in student.contracts:
                teacher = contract.teacher.name if contract.teacher is not None else contract.teacher_name
                if _names_match(teacher, teacher_name):
                    names.add(student.name)
                    break
    return names


def campus_colleague_students(survey: Survey, teacher: Teacher) -> set[str]:
    """同じ校舎に勤務する他講師の担当生徒。"""
    campuses = set(teacher.work_campuses)
    if not campuses:
        return set()
    names: set[str] = set()
    for other in survey.teachers:
        if _names_match(other.name, teacher.name):
            continue
        if campuses.isdisjoint(other.work_campuses):
            continue
        names |= students_for_teacher(survey, other.name)
    return names


def students_visible_to_teacher(survey: Survey, teacher_name: str) -> set[str]:
    """閲覧・属性編集できる生徒。校長は同校舎の他講師担当も含む。"""
    names = students_for_teacher(survey, teacher_name)
    teacher = teacher_by_name(survey, teacher_name)
    if teacher is not None and teacher.role == Role.PRINCIPAL:
        names |= campus_colleague_students(survey, teacher)
    return names


def teacher_may_edit_attrs(survey: Survey, editor: dict | None, student_name: str) -> str:
    """属性を保存してよいなら空文字。"""
    if not survey.logins:
        return ""
    if not editor:
        return "ログインしてください"
    username = str(editor.get("username") or editor.get("name") or "").strip()
    password = str(editor.get("password") or "")
    account = next(
        (
            item
            for item in survey.logins
            if item.username == username and item.password == password
        ),
        None,
    )
    if account is None:
        return "ログイン情報が違います"
    name = normalize_name(student_name)
    if account.can_edit or account.can_save_attrs:
        return ""
    if name in students_visible_to_teacher(survey, account.name):
        return ""
    return "担当外の生徒の属性は編集できません"


def upsert_student_attrs(path: Path, student_name: str, values: dict[str, object]) -> None:
    """生徒属性シートの行を更新または追加する。"""
    book = load_workbook(path)
    if SHEET_NAME not in book.sheetnames:
        sheet = book.create_sheet(SHEET_NAME)
        sheet.append([None, *ATTR_COLUMNS])
    else:
        sheet = book[SHEET_NAME]
    headers = _ensure_headers(sheet)
    wanted = normalize_name(student_name)
    target_row = None
    name_col = headers["生徒名"]
    for row in range(2, (sheet.max_row or 1) + 1):
        raw = sheet.cell(row, name_col).value
        if raw is None or str(raw).strip() == "":
            continue
        if normalize_name(str(raw)) == wanted and normalize_name(str(raw)) != "デフォルト":
            target_row = row
            break
    if target_row is None:
        target_row = (sheet.max_row or 1) + 1
        # 新規行だけ名前を書く。既存行の表記（全角スペースなど）は触らない
        sheet.cell(target_row, name_col).value = str(student_name).strip() or wanted
    for key, value in values.items():
        if key == "生徒名":
            continue
        column = headers.get(key)
        if column is None:
            continue
        sheet.cell(target_row, column).value = _sheet_value(value)
    book.save(path)
    book.close()


def sync_alone_ng_sheet(path: Path, student_name: str, teachers: list[str]) -> None:
    """NG組合せの B/C/D を、属性で選んだ二人きり対面NGに合わせる。"""
    book = load_workbook(path)
    if NG_SHEET_NAME not in book.sheetnames:
        sheet = book.create_sheet(NG_SHEET_NAME)
        sheet.cell(1, 2).value = "講師名"
        sheet.cell(1, 3).value = "生徒名"
        sheet.cell(1, 4).value = "区分"
        sheet.cell(1, 6).value = "生徒A"
        sheet.cell(1, 7).value = "生徒B"
    else:
        sheet = book[NG_SHEET_NAME]
    wanted = normalize_name(student_name)
    selected = _parse_teacher_list(teachers)
    # 管理下行（当該生徒かつ D=二人きり対面NG）を空ける
    for row in range(2, (sheet.max_row or 1) + 1):
        student_cell = sheet.cell(row, 3).value
        label_cell = sheet.cell(row, 4).value
        if normalize_name(str(student_cell or "")) != wanted:
            continue
        if str(label_cell or "").strip() != ALONE_NG_LABEL:
            continue
        sheet.cell(row, 2).value = None
        sheet.cell(row, 3).value = None
        sheet.cell(row, 4).value = None
    for teacher in selected:
        target = None
        for row in range(2, (sheet.max_row or 1) + 1):
            if (
                sheet.cell(row, 2).value in (None, "")
                and sheet.cell(row, 3).value in (None, "")
                and sheet.cell(row, 4).value in (None, "")
            ):
                # F/G に顔合わせがある行は潰さない
                if sheet.cell(row, 6).value not in (None, "") or sheet.cell(row, 7).value not in (None, ""):
                    continue
                target = row
                break
        if target is None:
            target = (sheet.max_row or 1) + 1
        sheet.cell(target, 2).value = teacher
        sheet.cell(target, 3).value = wanted
        sheet.cell(target, 4).value = ALONE_NG_LABEL
    book.save(path)
    book.close()


def _sheet_value(value):
    if value is None or value == "":
        return None
    if isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-":
        try:
            return date.fromisoformat(value)
        except ValueError:
            return value
    return value


def _ensure_headers(sheet) -> dict[str, int]:
    headers: dict[str, int] = {}
    max_col = max(sheet.max_column or 1, 2)
    for col in range(1, max_col + 1):
        raw = sheet.cell(1, col).value
        if raw is None or str(raw).strip() == "":
            continue
        headers[str(raw).strip()] = col
    if "生徒名" not in headers:
        headers["生徒名"] = 2
        sheet.cell(1, 2).value = "生徒名"
    next_col = max(headers.values()) + 1
    for name in ATTR_COLUMNS:
        if name == "生徒名":
            continue
        if name not in headers:
            sheet.cell(1, next_col).value = name
            headers[name] = next_col
            next_col += 1
    return headers


def save_student_attrs(
    survey_file: Path,
    student_name: str,
    raw: dict,
    *,
    complete: bool,
    sync_google: bool = True,
) -> dict:
    """ローカルxlsxへ書き、可能ならGoogleシートにも反映する。

    sync_google=False ならローカルだけ書き、呼び出し側で背面反映できる。
    Google反映の失敗では全体を落とさない（画面上はローカル保存済みとして扱う）。
    """
    values = normalize_attr_input({**raw, "complete": complete})
    upsert_student_attrs(survey_file, student_name, values)
    alone_teachers = _parse_teacher_list(values.get("二人きり対面NG"))
    sync_alone_ng_sheet(survey_file, student_name, alone_teachers)
    if not sync_google:
        return {
            "values": values,
            "google": "ローカルへ保存しました（Googleシートへ反映中）",
            "aloneTeachers": alone_teachers,
        }
    try:
        google_note = push_attrs_and_ng_to_google(student_name, values, alone_teachers)
    except Exception as error:
        google_note = f"ローカルへ保存しました（Google反映に失敗: {error}）"
    return {"values": values, "google": google_note, "aloneTeachers": alone_teachers}


def apply_saved_attrs_to_survey(
    survey: Survey,
    student_name: str,
    raw: dict,
    values: dict[str, object],
    alone_teachers: list[str],
) -> None:
    """保存直後の画面用に、メモリ上の生徒属性だけ更新する（全xlsx再読込を避ける）。"""
    from dataclasses import replace

    from koma.ng_pairs import NgRules

    student = student_from_survey(survey, student_name)
    if student is None:
        return
    kept_delta = str((student.attr_form or {}).get("countDelta") or "").strip()
    student.attr_form = {
        "maxConsecutive": str(raw.get("maxConsecutive") or "").strip(),
        "maxPerDay": str(raw.get("maxPerDay") or "").strip(),
        "campusMove": str(raw.get("campusMove") or "").strip(),
        "mixedMode": str(raw.get("mixedMode") or "").strip(),
        "maxGap": str(raw.get("maxGap") or "").strip(),
        "attendance": str(raw.get("attendance") or "").strip() or "ほどほど",
        "allowShift": str(raw.get("allowShift") or "").strip(),
        "countDelta": kept_delta,
    }
    student.attrs_complete = str(values.get("入力完了") or "") == "済"
    student.attr_notes = str(values.get("注意事項") or "").strip()
    student.deadline_strength = str(values.get("期限の強さ") or "").strip()
    student.alone_ng_teachers = tuple(alone_teachers)

    ng_text = str(values.get("連コマNG科目") or "")
    ng_subjects = frozenset(part for part in ng_text.replace("、", ",").split(",") if part.strip())
    deadline_raw = values.get("期限日")
    deadline = None
    if isinstance(deadline_raw, date):
        deadline = deadline_raw
    elif deadline_raw:
        try:
            deadline = date.fromisoformat(str(deadline_raw))
        except ValueError:
            deadline = student.limits.deadline
    attendance_label = str(values.get("通塾頻度") or "ほどほど")
    attendance = {"固める": "pack", "散らす": "scatter"}.get(attendance_label, "auto")
    gap = values.get("空きコマ上限")
    campus = values.get("校舎移動")
    mixed = values.get("対面OL同日受講")
    shift = values.get("前後倒し")
    consecutive = values.get("連続上限")
    daily = values.get("1日上限")
    student.limits = replace(
        student.limits,
        max_consecutive=int(consecutive) if consecutive is not None else student.limits.max_consecutive,
        max_per_day=int(daily) if daily is not None else student.limits.max_per_day,
        allow_campus_move=(campus == "あり") if campus is not None else student.limits.allow_campus_move,
        allow_mixed_mode_day=(mixed == "あり") if mixed is not None else student.limits.allow_mixed_mode_day,
        no_self_consecutive=ng_subjects,
        deadline=deadline,
        deadline_required=str(values.get("期限の強さ") or "") == "必須",
        consecutive_hard=True if consecutive is not None else student.limits.consecutive_hard,
        daily_hard=True if daily is not None else student.limits.daily_hard,
        max_gap=int(gap) if gap is not None else student.limits.max_gap,
        attendance=attendance,
        allow_shift=(shift == "あり") if shift is not None else student.limits.allow_shift,
    )
    if getattr(survey, "ng", None) is not None:
        kept = {(teacher, name) for teacher, name in survey.ng.alone_pairs if name != student.name}
        kept |= {(teacher, student.name) for teacher in alone_teachers}
        survey.ng = NgRules(alone_pairs=frozenset(kept), meet_pairs=survey.ng.meet_pairs)


def _open_google_book():
    """gspreadのブックを1回だけ開く。失敗時は理由文字列を返す。"""
    cred = credentials_path()
    if cred is None:
        return None, "ローカルのアンケートxlsxへ保存しました（Google認証がないのでシート本体は未更新）"
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        return None, "ローカルへ保存しました（gspread未インストールのためGoogle未更新）"
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    credentials = Credentials.from_service_account_file(str(cred), scopes=scopes)
    client = gspread.authorize(credentials)
    return client.open_by_key(sheet_id()), ""


def _cell_text(value) -> str:
    cell = _sheet_value(value)
    if cell is None:
        return ""
    if isinstance(cell, date):
        return cell.isoformat()
    return str(cell)


def push_attrs_and_ng_to_google(
    student_name: str,
    values: dict[str, object],
    alone_teachers: list[str],
) -> str:
    """属性とNG組合せを同じ接続でまとめて更新する。"""
    book, error = _open_google_book()
    if book is None:
        return error
    import gspread

    _push_attrs_on_book(book, gspread, student_name, values)
    ng_note = _push_alone_ng_on_book(book, gspread, student_name, alone_teachers)
    if ng_note:
        return "Googleシート（属性・NG組合せ）にも反映しました"
    return "Googleシートにも反映しました"


def push_attrs_to_google(student_name: str, values: dict[str, object]) -> str:
    """互換用。単独で属性だけ推す。"""
    return push_attrs_and_ng_to_google(student_name, values, [])


def _push_attrs_on_book(book, gspread, student_name: str, values: dict[str, object]) -> None:
    try:
        worksheet = book.worksheet(SHEET_NAME)
    except gspread.WorksheetNotFound:
        worksheet = book.add_worksheet(title=SHEET_NAME, rows=200, cols=20)
        worksheet.append_row(list(ATTR_COLUMNS))
    header = worksheet.row_values(1)
    if not header:
        worksheet.append_row(list(ATTR_COLUMNS))
        header = list(ATTR_COLUMNS)
    missing = [name for name in ATTR_COLUMNS if name not in header]
    if missing:
        start = len(header) + 1
        worksheet.update(
            values=[missing],
            range_name=f"{_col_letter(start)}1:{_col_letter(start + len(missing) - 1)}1",
            value_input_option="USER_ENTERED",
        )
        header.extend(missing)
    if "生徒名" not in header:
        raise RuntimeError("生徒属性シートに生徒名列がありません")
    name_idx = header.index("生徒名")
    names = worksheet.col_values(name_idx + 1)
    wanted = normalize_name(student_name)
    row_index = None
    for index, raw_name in enumerate(names[1:], start=2):
        if normalize_name(raw_name) == wanted:
            row_index = index
            break
    if row_index is None:
        line = [""] * len(header)
        line[name_idx] = str(student_name).strip() or wanted
        for key, value in values.items():
            if key == "生徒名" or key not in header:
                continue
            line[header.index(key)] = _cell_text(value)
        worksheet.append_row(line, value_input_option="USER_ENTERED")
        return
    cells = []
    for key, value in values.items():
        if key == "生徒名" or key not in header:
            continue
        col = header.index(key) + 1
        cells.append(gspread.Cell(row_index, col, _cell_text(value)))
    if cells:
        worksheet.update_cells(cells, value_input_option="USER_ENTERED")


def _push_alone_ng_on_book(book, gspread, student_name: str, teachers: list[str]) -> str:
    try:
        worksheet = book.worksheet(NG_SHEET_NAME)
    except gspread.WorksheetNotFound:
        worksheet = book.add_worksheet(title=NG_SHEET_NAME, rows=200, cols=10)
        worksheet.update(
            values=[["", "講師名", "生徒名", "区分", "", "生徒A", "生徒B"]],
            range_name="A1:G1",
        )
    records = worksheet.get_all_values()
    if not records:
        worksheet.update(
            values=[["", "講師名", "生徒名", "区分", "", "生徒A", "生徒B"]],
            range_name="A1:G1",
        )
        records = [["", "講師名", "生徒名", "区分", "", "生徒A", "生徒B"]]
    wanted = normalize_name(student_name)
    selected = _parse_teacher_list(teachers)
    managed_rows: list[int] = []
    for index, row in enumerate(records[1:], start=2):
        student_cell = row[2] if len(row) > 2 else ""
        label_cell = row[3] if len(row) > 3 else ""
        if normalize_name(student_cell) != wanted:
            continue
        if str(label_cell).strip() != ALONE_NG_LABEL:
            continue
        managed_rows.append(index)
    free_rows = list(managed_rows)
    for index, row in enumerate(records[1:], start=2):
        if index in managed_rows:
            continue
        b = row[1] if len(row) > 1 else ""
        c = row[2] if len(row) > 2 else ""
        d = row[3] if len(row) > 3 else ""
        f = row[5] if len(row) > 5 else ""
        g = row[6] if len(row) > 6 else ""
        if not str(b).strip() and not str(c).strip() and not str(d).strip() and not str(f).strip() and not str(g).strip():
            free_rows.append(index)
    free_rows = sorted(set(free_rows))
    next_row = len(records) + 1
    cells = []
    for row_index in managed_rows:
        cells.extend(
            [
                gspread.Cell(row_index, 2, ""),
                gspread.Cell(row_index, 3, ""),
                gspread.Cell(row_index, 4, ""),
            ]
        )
    for teacher in selected:
        if free_rows:
            row_index = free_rows.pop(0)
        else:
            row_index = next_row
            next_row += 1
        cells.extend(
            [
                gspread.Cell(row_index, 2, teacher),
                gspread.Cell(row_index, 3, wanted),
                gspread.Cell(row_index, 4, ALONE_NG_LABEL),
            ]
        )
    if cells:
        worksheet.update_cells(cells, value_input_option="USER_ENTERED")
    return "NG組合せも更新しました" if selected or managed_rows else ""


def push_alone_ng_to_google(student_name: str, teachers: list[str]) -> str:
    """互換用。"""
    book, error = _open_google_book()
    if book is None:
        return ""
    import gspread

    return _push_alone_ng_on_book(book, gspread, student_name, teachers)


def _col_letter(index: int) -> str:
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def student_from_survey(survey: Survey, name: str) -> Student | None:
    wanted = normalize_name(name)
    for student in survey.students:
        if student.name == wanted:
            return student
    return None
