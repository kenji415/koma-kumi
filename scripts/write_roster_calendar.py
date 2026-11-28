"""コマを組まず、生徒・講師だけ読んだ準備用カレンダーを out に書く。

注意: 既存の組済み時間割があるときは拒否する（空上書き事故防止）。
アンケート更新だけなら:
  python scripts/pull_survey.py
  python scripts/write_calendar.py
どうしても空から作り直すときだけ --force を付ける。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from openpyxl import load_workbook

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, request_lines, write_calendar
from koma.google_sheet import pull_survey_xlsx, survey_path
from koma.load_survey import load_survey
from koma.report import write_empty_timetable


def timetable_data_rows(path: Path) -> int:
    if not path.is_file():
        return 0
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = book.active
        # header + data
        return max(0, int(sheet.max_row or 1) - 1)
    finally:
        book.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force",
        action="store_true",
        help="既存のコマがあっても空の時間割で上書きする（危険）",
    )
    args = parser.parse_args()

    root = Path("out")
    root.mkdir(exist_ok=True)
    path = pull_survey_xlsx(survey_path())
    print(f"survey -> {path}", flush=True)
    survey = load_survey(path)
    print(
        f"course={survey.course.name} {survey.course.start}..{survey.course.end} "
        f"students={len(survey.students)} teachers={len(survey.teachers)} "
        f"survey_pending={sum(1 for s in survey.students if s.source_id is None)}",
        flush=True,
    )

    timetable = root / "時間割.xlsx"
    calendar = root / "カレンダー.html"
    rows = timetable_data_rows(timetable)
    if rows > 0 and not args.force:
        print(
            f"中止: {timetable} にすでに {rows} コマあります。"
            " 空で上書きすると消えます。"
            " アンケート更新だけなら scripts/pull_survey.py のあと"
            " scripts/write_calendar.py を使ってください。"
            " どうしても空にするときだけ --force を付けます。",
            flush=True,
        )
        return 1

    if rows > 0 and args.force:
        print(f"警告: --force により既存 {rows} コマを空で上書きします", flush=True)

    write_empty_timetable(timetable)
    write_calendar(
        timetable,
        calendar,
        closed_marks(survey),
        request_lines(survey.students),
        slot_facts(survey),
        group_kinds=group_kind_map(survey),
    )
    print(timetable, flush=True)
    print(calendar, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
