"""今の時間割をすべて固定し、未配置だけ再埋めする。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, request_lines, write_calendar
from koma.campuses import resolve_ambiguous_face_campuses
from koma.google_sheet import pull_survey_xlsx, survey_path
from koma.load_survey import load_survey
from koma.locks import locks_path
from koma.model import SolveResult
from koma.plans import timetable_for_plan
from koma.report import write_timetable
from koma.solve import (
    refill_by_pulling_into_teacher_holes,
    refill_unplaced_lessons,
    refill_with_local_swaps,
)
from koma.staff_calendar import course_days
from koma.timetable_state import load_timetable_state
from scripts.build_timetable import _slide_starts


def main() -> None:
    parser = argparse.ArgumentParser(description="既存コマ固定で未配置だけ再埋め")
    parser.add_argument("--plan", default="", help="案名。空なら out/ 本体")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", default="out", help="出力ルート")
    args = parser.parse_args()

    out_root = Path(args.out)
    timetable = timetable_for_plan(out_root, args.plan)
    if timetable is None:
        raise SystemExit("時間割.xlsx がありません")

    survey_file = survey_path()
    try:
        pull_survey_xlsx(survey_file)
        print(f"survey pulled {survey_file}", flush=True)
    except Exception as error:
        print(f"survey pull skipped: {error}", flush=True)
    survey = load_survey(survey_file)
    resolve_notes = resolve_ambiguous_face_campuses(survey)
    survey.warnings.extend(resolve_notes)

    holidays, staff, part = load_timetable_state(timetable, survey)
    days = course_days(survey.course.start, survey.course.end)
    print(f"fixed staff {len(staff)} part {len(part)}", flush=True)

    staff, part, filled = refill_unplaced_lessons(
        survey,
        staff_placements=staff,
        part_placements=part,
        holidays=holidays,
        days=days,
        seed=args.seed,
    )
    print(f"refill +{filled}", flush=True)
    staff, part, swapped = refill_with_local_swaps(
        survey,
        staff_placements=staff,
        part_placements=part,
        holidays=holidays,
        days=days,
        seed=args.seed,
    )
    print(f"swap +{swapped}", flush=True)
    staff, part, pulled = refill_by_pulling_into_teacher_holes(
        survey,
        staff_placements=staff,
        part_placements=part,
        holidays=holidays,
        days=days,
        seed=args.seed,
    )
    print(f"pull +{pulled}", flush=True)
    staff, part, filled2 = refill_unplaced_lessons(
        survey,
        staff_placements=staff,
        part_placements=part,
        holidays=holidays,
        days=days,
        seed=args.seed + 1,
    )
    print(f"refill2 +{filled2}", flush=True)
    staff, part, swapped2 = refill_with_local_swaps(
        survey,
        staff_placements=staff,
        part_placements=part,
        holidays=holidays,
        days=days,
        seed=args.seed + 1,
    )
    print(f"swap2 +{swapped2}", flush=True)

    part_result = SolveResult(part, [], "FEASIBLE", len(part))
    busy = {name for name, offs in holidays.items() if offs}
    part_result, staff = _slide_starts(survey, part_result, staff, holidays, days, busy)
    write_timetable(timetable, survey, part_result, holidays, staff)
    calendar = timetable.with_name("カレンダー.html")
    write_calendar(
        timetable,
        calendar,
        closed_marks(survey),
        request_lines(survey.students),
        slot_facts(survey),
        plan=args.plan,
        group_kinds=group_kind_map(survey),
    )
    # locks.json が無ければ空で用意
    lock_file = locks_path(out_root, args.plan)
    if not lock_file.exists():
        from koma.locks import empty_locks, save_locks

        save_locks(lock_file, empty_locks())
    print(f"done {timetable}", flush=True)
    print(f"calendar {calendar}", flush=True)


if __name__ == "__main__":
    main()
