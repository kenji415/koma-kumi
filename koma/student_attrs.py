"""生徒属性の画面入力と、スプレッドシート（ローカルxlsx／Google）への書き戻し。"""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from koma.google_sheet import credentials_path, sheet_id, survey_path
from koma.load_survey import normalize_name
from koma.model import Student, Survey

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
    "入力完了",
)

SHEET_NAME = "生徒属性"


def attrs_payload(survey: Survey) -> dict[str, dict]:
    """カレンダーへ埋める属性フォーム用データ。"""
    payload: dict[str, dict] = {}
    for student in survey.students:
        limits = student.limits
        payload[student.name] = {
            "maxConsecutive": "" if limits.max_consecutive is None else str(limits.max_consecutive),
            "maxPerDay": "" if limits.max_per_day is None else str(limits.max_per_day),
            "campusMove": "あり" if limits.allow_campus_move else "なし",
            "mixedMode": "あり" if limits.allow_mixed_mode_day else "なし",
            "ngSubjects": sorted(limits.no_self_consecutive),
            "deadline": limits.deadline.isoformat() if limits.deadline else "",
            "deadlineStrength": student.deadline_strength
            or ("必須" if limits.deadline_required else ("希望" if limits.deadline else "")),
            "maxGap": str(limits.max_gap),
            "attendance": _attendance_label(limits.attendance),
            "complete": bool(student.attrs_complete),
        }
    return payload


def _attendance_label(value: str) -> str:
    if value == "pack":
        return "固める"
    if value == "scatter":
        return "散らす"
    return "ほどほど"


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
    campus = str(raw.get("campusMove") or "").strip() or "なし"
    mixed = str(raw.get("mixedMode") or "").strip() or "なし"
    if campus not in {"あり", "なし"} or mixed not in {"あり", "なし"}:
        raise ValueError("校舎移動と対面OL同日はあり／なしです")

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
    if gap is None:
        gap = 1
    if gap < 0 or gap > 6:
        raise ValueError("空きコマ上限は0〜6です")

    complete = bool(raw.get("complete"))
    return {
        "連続上限": optional_int("maxConsecutive"),
        "1日上限": optional_int("maxPerDay"),
        "校舎移動": campus,
        "対面OL同日受講": mixed,
        "連コマNG科目": "、".join(str(item).strip() for item in ng if str(item).strip()),
        "期限日": deadline or None,
        "期限の強さ": strength or None,
        "空きコマ上限": gap,
        "通塾頻度": attendance,
        "入力完了": "済" if complete else "",
    }


def students_for_teacher(survey: Survey, teacher_name: str) -> set[str]:
    names: set[str] = set()
    for student in survey.students:
        for contract in student.contracts:
            teacher = contract.teacher.name if contract.teacher is not None else contract.teacher_name
            if teacher == teacher_name:
                names.add(student.name)
                break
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
    if account.can_edit:
        return ""
    if name in students_for_teacher(survey, account.name):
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
    name = normalize_name(student_name)
    target_row = None
    name_col = headers["生徒名"]
    for row in range(2, (sheet.max_row or 1) + 1):
        raw = sheet.cell(row, name_col).value
        if raw is None or str(raw).strip() == "":
            continue
        if normalize_name(str(raw)) == name and normalize_name(str(raw)) != "デフォルト":
            target_row = row
    if target_row is None:
        target_row = (sheet.max_row or 1) + 1
        sheet.cell(target_row, name_col).value = name
    for key, value in values.items():
        column = headers.get(key)
        if column is None:
            continue
        sheet.cell(target_row, column).value = _sheet_value(value)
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
) -> dict:
    """ローカルxlsxへ書き、可能ならGoogleシートにも反映する。"""
    values = normalize_attr_input({**raw, "complete": complete})
    upsert_student_attrs(survey_file, student_name, values)
    google_note = push_attrs_to_google(student_name, values)
    return {"values": values, "google": google_note}


def push_attrs_to_google(student_name: str, values: dict[str, object]) -> str:
    """サービスアカウントがあればGoogleシートの生徒属性を更新する。"""
    cred = credentials_path()
    if cred is None:
        return "ローカルのアンケートxlsxへ保存しました（Google認証がないのでシート本体は未更新）"
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        return "ローカルへ保存しました（gspread未インストールのためGoogle未更新）"
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    credentials = Credentials.from_service_account_file(str(cred), scopes=scopes)
    client = gspread.authorize(credentials)
    book = client.open_by_key(sheet_id())
    try:
        worksheet = book.worksheet(SHEET_NAME)
    except gspread.WorksheetNotFound:
        worksheet = book.add_worksheet(title=SHEET_NAME, rows=200, cols=20)
        worksheet.append_row(list(ATTR_COLUMNS))
    records = worksheet.get_all_values()
    if not records:
        worksheet.append_row(list(ATTR_COLUMNS))
        records = [list(ATTR_COLUMNS)]
    header = records[0]
    for name in ATTR_COLUMNS:
        if name not in header:
            header.append(name)
            worksheet.update_cell(1, len(header), name)
    name = normalize_name(student_name)
    row_index = None
    name_idx = header.index("生徒名")
    for index, row in enumerate(records[1:], start=2):
        if len(row) <= name_idx:
            continue
        if normalize_name(row[name_idx]) == name:
            row_index = index
            break
    line = [""] * len(header)
    if "生徒名" in header:
        line[header.index("生徒名")] = name
    for key, value in values.items():
        if key not in header:
            continue
        cell = _sheet_value(value)
        if isinstance(cell, date):
            cell = cell.isoformat()
        line[header.index(key)] = "" if cell is None else cell
    if row_index is None:
        worksheet.append_row(line, value_input_option="USER_ENTERED")
    else:
        # pad existing
        end_col = len(header)
        worksheet.update(
            f"A{row_index}:{_col_letter(end_col)}{row_index}",
            [line],
            value_input_option="USER_ENTERED",
        )
    return "Googleシートにも反映しました"


def _col_letter(index: int) -> str:
    letters = []
    while index:
        index, rem = divmod(index - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def student_from_survey(survey: Survey, name: str) -> Student | None:
    wanted = normalize_name(name)
    for student in survey.students:
        if student.name == wanted:
            return student
    return None
