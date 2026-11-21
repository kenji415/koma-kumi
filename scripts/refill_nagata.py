"""永田 理の未配置だけを、今の時間割を固定して置き直す。"""

import os
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, request_lines, write_calendar
from koma.campuses import decide_online_campus
from koma.load_survey import load_survey
from koma.model import FaceStatus, Lesson, Mode, Placement, Slot, SolveResult
from koma.report import _blocked_slots, _full_time_teachers, contracts_for_teacher, write_timetable
from koma.solve import expand_lessons, feasible_slots, group_holds
from koma.spread import build_spread_profiles
from koma.staff_calendar import course_days
from scripts.build_timetable import _slide_starts, place_batch

TARGET = "永田 理"


def as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def main() -> None:
    survey = load_survey(os.path.join(os.environ["TEMP"], "koma_experiment.xlsx"))
    book = load_workbook("out/時間割.xlsx", read_only=True, data_only=True)
    rows = list(book.active.iter_rows(values_only=True))
    book.close()
    teacher = next(item for item in _full_time_teachers(survey) if item.name == TARGET)
    contracts = [
        contract
        for contract in contracts_for_teacher(survey, TARGET)
        if (contract.mode == Mode.FACE and contract.face_status == FaceStatus.FIXED) or contract.mode == Mode.ONLINE
    ]
    own = expand_lessons(contracts, online_campus=decide_online_campus(teacher))
    holidays: dict[str, list[date]] = defaultdict(list)
    part: list[Placement] = []
    staff: list[Placement] = []
    kept_slots: dict[tuple[str, str, Mode], list[Slot]] = defaultdict(list)
    for index, row in enumerate(rows[1:], start=1):
        if not row or row[0] in (None, ""):
            continue
        kind = str(row[0])
        name = str(row[1])
        if kind == "公休":
            holidays[name].append(as_date(row[2]))
            continue
        if kind not in ("非常勤個別", "常勤個別"):
            continue
        mode = Mode.FACE if row[7] == "対面" else Mode.ONLINE
        slot = Slot(as_date(row[2]), int(row[4]))
        if kind == "常勤個別" and name == TARGET:
            kept_slots[(str(row[5] or ""), str(row[6] or ""), mode)].append(slot)
            continue
        lesson = Lesson(
            id=f"row{index}",
            student=str(row[5] or ""),
            teacher=name,
            subject=str(row[6] or ""),
            mode=mode,
            campus=str(row[8] or ""),
        )
        (part if kind == "非常勤個別" else staff).append(Placement(lesson, slot))
    buckets: dict[tuple[str, str, Mode], list[Lesson]] = defaultdict(list)
    for lesson in own:
        buckets[(lesson.student, lesson.subject, lesson.mode)].append(lesson)
    placed: list[Placement] = []
    missing: list[Lesson] = []
    for key, lessons in buckets.items():
        slots = kept_slots.get(key, [])
        for lesson, slot in zip(lessons, slots):
            placed.append(Placement(lesson, slot))
        missing.extend(lessons[len(slots) :])
    print(f"kept {len(placed)} missing {len(missing)} target {len(own)}")
    if not missing:
        return
    days = course_days(survey.course.start, survey.course.end)
    horizon = [Slot(day, period) for day in days for period in range(1, 9)]
    off = set(holidays.get(TARGET, []))
    work = [slot for slot in horizon if slot.day not in off]
    blocked = _blocked_slots(survey)
    students = {student.name: student for student in survey.students}
    available = {slot: 1 for slot in horizon}
    candidates = {}
    for lesson in missing:
        student = students.get(lesson.student)
        if student is None:
            candidates[lesson.id] = []
            continue
        candidates[lesson.id] = list(
            feasible_slots(lesson, student, available, work, blocked.get(TARGET))
        )
    holds = group_holds(survey.group_sessions)
    fixed = [*holds, *part, *staff, *placed]
    taken = {(item.lesson.student, item.slot) for item in fixed if item.lesson.student}
    teacher_busy = {item.slot for item in placed}
    teacher_busy.update(item.slot for item in holds if item.lesson.teacher == TARGET)
    limits = {student.name: student.limits for student in survey.students}
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    added = place_batch(
        missing,
        candidates,
        taken,
        teacher_busy,
        limits,
        fixed,
        spread,
        survey.course.online_desk_limits,
    )
    print(f"added {len(added)}")
    staff.extend(placed)
    staff.extend(added)
    part_result = SolveResult(part, [], "FEASIBLE", len(part))
    part_result, staff = _slide_starts(survey, part_result, staff, holidays, days)
    timetable = Path("out") / "時間割.xlsx"
    write_timetable(timetable, survey, part_result, holidays, staff)
    from koma.calendar_html import group_kind_map

    write_calendar(
        timetable,
        timetable.with_name("カレンダー.html"),
        closed_marks(survey),
        request_lines(survey.students),
        group_kinds=group_kind_map(survey),
    )
    print(f"nagata {len(placed) + len(added)}/{len(own)}")


if __name__ == "__main__":
    main()
