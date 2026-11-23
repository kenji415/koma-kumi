"""生徒／非常勤アンケートの plcode_* 見出しを校舎名へ直す。

ローカルxlsxと Google シートの両方を更新する。
旧 plcode 見出しの読込対応は koma.campuses.PLCODE_TO_CAMPUS に残す。
"""

from __future__ import annotations

import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from koma.campuses import PLCODE_TO_CAMPUS, rename_plcode_header_row
from koma.google_sheet import credentials_path, pull_survey_xlsx, sheet_id

SHEETS = ("生徒アンケート", "非常勤アンケート")


def rename_local_xlsx(path: Path) -> dict[str, list[tuple[str, str]]]:
    book = load_workbook(path)
    changed: dict[str, list[tuple[str, str]]] = {}
    for name in SHEETS:
        if name not in book.sheetnames:
            continue
        sheet = book[name]
        headers = [sheet.cell(1, col).value for col in range(1, sheet.max_column + 1)]
        new_headers, renames = rename_plcode_header_row(headers)
        if not renames:
            continue
        for col, value in enumerate(new_headers, start=1):
            sheet.cell(1, col).value = value
        changed[name] = renames
    if changed:
        book.save(path)
    return changed


def rename_google_sheets() -> dict[str, list[tuple[str, str]]]:
    creds = credentials_path()
    if creds is None:
        raise SystemExit("credentials.json がありません")
    import gspread
    from google.oauth2.service_account import Credentials

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    credentials = Credentials.from_service_account_file(str(creds), scopes=scopes)
    client = gspread.authorize(credentials)
    book = client.open_by_key(sheet_id())
    changed: dict[str, list[tuple[str, str]]] = {}
    for name in SHEETS:
        try:
            worksheet = book.worksheet(name)
        except gspread.WorksheetNotFound:
            continue
        headers = worksheet.row_values(1)
        new_headers, renames = rename_plcode_header_row(headers)
        if not renames:
            continue
        # 行長を揃えて1行目だけ書き戻す
        worksheet.update(values=[new_headers], range_name="A1", value_input_option="RAW")
        changed[name] = renames
    return changed


def main() -> None:
    local = pull_survey_xlsx()
    print("local before:", local)
    local_changed = rename_local_xlsx(local)
    google_changed = rename_google_sheets()
    for label, changed in (("local", local_changed), ("google", google_changed)):
        if not changed:
            print(f"{label}: no plcode headers")
            continue
        for sheet, renames in changed.items():
            print(f"{label} {sheet}:")
            for old, new in renames:
                print(f"  {old} -> {new}")
    book = load_workbook(local, read_only=True, data_only=True)
    for name in SHEETS:
        if name not in book.sheetnames:
            continue
        row = next(book[name].iter_rows(min_row=1, max_row=1, values_only=True))
        left = [c for c in row if c and str(c).startswith("plcode_")]
        if left:
            print(f"WARN {name} still has {left}")
        else:
            camps = [c for c in row if c and str(c).endswith("校")]
            print(f"ok {name} campuses={camps}")


if __name__ == "__main__":
    main()
