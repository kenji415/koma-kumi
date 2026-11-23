"""生徒アンケートの通塾希望（d_MMDD_P）を更新する。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from koma.google_sheet import credentials_path, sheet_id
from koma.load_survey import normalize_name
from koma.model import Slot, Student, Survey
from koma.teacher_duty import slot_header

SHEET_NAME = "生徒アンケート"


def _header_map(sheet) -> dict[str, int]:
    headers: dict[str, int] = {}
    for col in range(1, sheet.max_column + 1):
        raw = sheet.cell(1, col).value
        if raw is None or str(raw).strip() == "":
            continue
        headers[str(raw).strip()] = col
    return headers


def _match_student_name(raw: object, student: str) -> bool:
    if raw is None:
        return False
    left = normalize_name(str(raw))
    right = normalize_name(student)
    if not left or not right:
        return False
    return left == right or left.replace(" ", "") == right.replace(" ", "")


def find_latest_student_row(sheet, student: str) -> tuple[int, int] | None:
    """生徒名が一致する行のうち id が最大の行。(row, source_id)。"""
    headers = _header_map(sheet)
    name_col = headers.get("student_name")
    if name_col is None:
        return None
    id_col = headers.get("id")
    best: tuple[int, int] | None = None
    for row in range(2, sheet.max_row + 1):
        raw_name = sheet.cell(row, name_col).value
        if not _match_student_name(raw_name, student):
            continue
        raw_id = sheet.cell(row, id_col).value if id_col else None
        try:
            source_id = int(raw_id) if raw_id is not None else row
        except (TypeError, ValueError):
            source_id = row
        if best is None or source_id > best[1]:
            best = (row, source_id)
    return best


def student_or_reason(survey: Survey, student: str) -> tuple[Student | None, str]:
    want = normalize_name(student).replace(" ", "")
    for item in survey.students:
        if normalize_name(item.name).replace(" ", "") == want:
            return item, ""
    return None, "生徒が見つかりません"


def update_local_attend(
    path: Path,
    student: str,
    day: date,
    period: int,
    code: int,
) -> str:
    """ローカルxlsxの最新行を更新。"""
    if code not in (0, 1, 2):
        return "通塾コードは0・1・2です"
    book = load_workbook(path)
    if SHEET_NAME not in book.sheetnames:
        return f"{SHEET_NAME}がありません"
    sheet = book[SHEET_NAME]
    headers = _header_map(sheet)
    header = slot_header(day, period)
    col = headers.get(header)
    if col is None:
        return f"列 {header} がアンケートにありません"
    found = find_latest_student_row(sheet, student)
    if found is None:
        return "生徒アンケートにこの生徒の行がありません"
    row, _source_id = found
    sheet.cell(row, col).value = int(code)
    book.save(path)
    return ""


def apply_attend_to_survey(survey: Survey, student: str, day: date, period: int, code: int) -> str:
    matched, reason = student_or_reason(survey, student)
    if reason:
        return reason
    assert matched is not None
    matched.availability[Slot(day, period)] = int(code)
    return ""


def attend_payload_for(survey: Survey, student: str) -> dict:
    matched, _reason = student_or_reason(survey, student)
    codes: dict[str, int] = {}
    closed: list[str] = []
    if matched is not None and matched.availability:
        for slot, value in matched.availability.items():
            key = f"{slot.day.isoformat()}|{slot.period}"
            codes[key] = int(value)
            if int(value) == 0:
                closed.append(key)
    return {
        "student": matched.name if matched else student,
        "codes": codes,
        "closed": closed,
    }


def push_attend_to_google(student: str, day: date, period: int, code: int) -> str:
    cred = credentials_path()
    if cred is None:
        return "ローカルへ保存しました（Google認証がないのでシート本体は未更新）"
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
        return f"Googleに{SHEET_NAME}がありません"
    values = worksheet.get_all_values()
    if not values:
        return "Googleのアンケートが空です"
    headers = [str(cell).strip() for cell in values[0]]
    try:
        name_idx = headers.index("student_name")
    except ValueError:
        return "student_name列がありません"
    header = slot_header(day, period)
    try:
        slot_idx = headers.index(header)
    except ValueError:
        return f"列 {header} がGoogleアンケートにありません"
    id_idx = headers.index("id") if "id" in headers else None
    best_row: int | None = None
    best_id = -1
    for offset, row in enumerate(values[1:], start=2):
        if name_idx >= len(row):
            continue
        if not _match_student_name(row[name_idx], student):
            continue
        source_id = offset
        if id_idx is not None and id_idx < len(row) and str(row[id_idx]).strip():
            try:
                source_id = int(float(str(row[id_idx]).strip()))
            except ValueError:
                source_id = offset
        if best_row is None or source_id > best_id:
            best_row = offset
            best_id = source_id
    if best_row is None:
        return "Googleの生徒アンケートにこの生徒がいません"
    worksheet.update_cell(best_row, slot_idx + 1, int(code))
    return "Googleシートにも反映しました"
