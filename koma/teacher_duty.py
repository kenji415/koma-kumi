"""非常勤アンケートの出勤希望（d_MMDD_P）を更新する。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from koma.google_sheet import credentials_path, sheet_id
from koma.load_survey import normalize_name
from koma.model import Role, Slot, Survey, Teacher

SHEET_NAME = "非常勤アンケート"


def slot_header(day: date, period: int) -> str:
    """アンケート列名 d_MMDD_P。"""
    return f"d_{day.month:02d}{day.day:02d}_{period}"


def _header_map(sheet) -> dict[str, int]:
    headers: dict[str, int] = {}
    for col in range(1, sheet.max_column + 1):
        raw = sheet.cell(1, col).value
        if raw is None or str(raw).strip() == "":
            continue
        headers[str(raw).strip()] = col
    return headers


def _match_teacher_name(raw: object, teacher: str) -> bool:
    if raw is None:
        return False
    left = normalize_name(str(raw))
    right = normalize_name(teacher)
    if not left or not right:
        return False
    return left == right or left.replace(" ", "") == right.replace(" ", "")


def find_latest_survey_row(sheet, teacher: str) -> tuple[int, int] | None:
    """講師名が一致する行のうち id が最大の行。(row, source_id)。無ければ None。"""
    headers = _header_map(sheet)
    name_col = headers.get("teacher_name")
    if name_col is None:
        return None
    id_col = headers.get("id")
    best: tuple[int, int] | None = None
    for row in range(2, sheet.max_row + 1):
        raw_name = sheet.cell(row, name_col).value
        if not _match_teacher_name(raw_name, teacher):
            continue
        raw_id = sheet.cell(row, id_col).value if id_col else None
        try:
            source_id = int(raw_id) if raw_id is not None else row
        except (TypeError, ValueError):
            source_id = row
        if best is None or source_id > best[1]:
            best = (row, source_id)
    return best


def update_local_duty(
    path: Path,
    teacher: str,
    day: date,
    period: int,
    code: int,
) -> str:
    """ローカルxlsxの最新行を更新。失敗理由または空文字。"""
    if code not in (0, 1):
        return "出勤コードは0か1です"
    book = load_workbook(path)
    if SHEET_NAME not in book.sheetnames:
        return f"{SHEET_NAME}がありません"
    sheet = book[SHEET_NAME]
    headers = _header_map(sheet)
    header = slot_header(day, period)
    col = headers.get(header)
    if col is None:
        return f"列 {header} がアンケートにありません"
    found = find_latest_survey_row(sheet, teacher)
    if found is None:
        return "非常勤アンケートにこの講師の行がありません"
    row, _source_id = found
    sheet.cell(row, col).value = int(code)
    book.save(path)
    return ""


def duty_teacher_or_reason(survey: Survey, teacher: str) -> tuple[Teacher | None, str]:
    matched = _find_teacher(survey, teacher)
    if matched is None:
        return None, "講師が見つかりません"
    if matched.role != Role.PART_TIME:
        return None, "勤務on/offは非常勤のみです"
    return matched, ""


def apply_duty_to_survey(survey: Survey, teacher: str, day: date, period: int, code: int) -> str:
    """メモリ上の講師出勤を更新。"""
    matched, reason = duty_teacher_or_reason(survey, teacher)
    if reason:
        return reason
    assert matched is not None
    if matched.availability is None:
        matched.availability = {}
    matched.availability[Slot(day, period)] = int(code)
    return ""


def duty_payload_for(survey: Survey, teacher: str) -> dict:
    """画面へ返す codes / closed の当該講師ぶん。"""
    matched = _find_teacher(survey, teacher)
    codes: dict[str, int] = {}
    closed: list[str] = []
    if matched is not None and matched.availability:
        for slot, value in matched.availability.items():
            key = f"{slot.day.isoformat()}|{slot.period}"
            codes[key] = int(value)
            if int(value) == 0:
                closed.append(key)
    return {
        "teacher": matched.name if matched else teacher,
        "codes": codes,
        "closed": closed,
    }


def _find_teacher(survey: Survey, teacher: str) -> Teacher | None:
    want = normalize_name(teacher).replace(" ", "")
    for item in survey.teachers:
        if normalize_name(item.name).replace(" ", "") == want:
            return item
    return None


def push_duty_to_google(teacher: str, day: date, period: int, code: int) -> str:
    """Googleの非常勤アンケート最新行を更新。"""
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
        name_idx = headers.index("teacher_name")
    except ValueError:
        return "teacher_name列がありません"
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
        if not _match_teacher_name(row[name_idx], teacher):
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
        return "Googleの非常勤アンケートにこの講師がいません"
    worksheet.update_cell(best_row, slot_idx + 1, int(code))
    return "Googleシートにも反映しました"
