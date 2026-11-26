"""🔑ロックした講師・コマは固定し、ロックされていない講師だけ組み直す。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, read_timetable, request_lines, write_calendar
from koma.campuses import resolve_ambiguous_face_campuses
from koma.google_sheet import pull_survey_xlsx, survey_path
from koma.load_survey import load_survey
from koma.locks import load_locks, locks_path
from koma.model import Mode, Placement, Role, Slot, SolveResult
from koma.ng_pairs import employee_names
from koma.plans import timetable_for_plan
from koma.report import _blocked_slots, write_timetable
from koma.solve import (
    employee_gap_settings,
    expand_lessons,
    fair_lesson_order_key,
    feasible_slots,
    group_holds,
    lesson_choice_key,
    placeable_contracts_for_teacher,
    refill_by_pulling_into_teacher_holes,
    refill_unplaced_lessons,
    refill_with_local_swaps,
    slots_open_for,
    student_placement_counts,
)
from koma.spread import build_spread_profiles
from koma.staff_calendar import course_days
from koma.timetable_state import locked_and_rebuild_teachers, load_holidays
from scripts.build_timetable import YOSHINO, YOSHINO_CAMPUS_PACK_SCALE, _slide_starts, place_batch

_FULL_TIME = {Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER}


def main() -> None:
    parser = argparse.ArgumentParser(description="未ロック講師だけ再組（ロック分は固定）")
    parser.add_argument("--plan", default="", help="案名。空なら out/ 本体")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", default="out", help="出力ルート")
    args = parser.parse_args()

    out_root = Path(args.out)
    timetable = timetable_for_plan(out_root, args.plan)
    if timetable is None:
        raise SystemExit("時間割.xlsx がありません")
    lock_file = locks_path(out_root, args.plan)
    locks = load_locks(lock_file)
    print(
        f"locks teachers={len(locks['teachers'])} students={len(locks['students'])} "
        f"lessons={len(locks['lessons'])} subjects={len(locks['subjects'])} ({lock_file})",
        flush=True,
    )

    survey_file = survey_path()
    try:
        pull_survey_xlsx(survey_file)
        print(f"survey pulled {survey_file}", flush=True)
    except Exception as error:
        print(f"survey pull skipped: {error}", flush=True)
    survey = load_survey(survey_file)
    resolve_notes = resolve_ambiguous_face_campuses(survey)
    survey.warnings.extend(resolve_notes)

    entries = read_timetable(timetable)
    holidays = load_holidays(entries)
    fixed_staff, fixed_part, rebuild_names = locked_and_rebuild_teachers(survey, entries, locks)
    print(f"fixed staff {len(fixed_staff)} part {len(fixed_part)} rebuild {len(rebuild_names)}", flush=True)

    days = course_days(survey.course.start, survey.course.end)
    horizon = [Slot(day, period) for day in days for period in range(1, 9)]
    students = {student.name: student for student in survey.students}
    teachers = {teacher.name: teacher for teacher in survey.teachers}
    blocked = _blocked_slots(survey)
    holds = group_holds(survey.group_sessions)
    limits = {student.name: student.limits for student in survey.students}
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    ng = survey.ng.to_payload() if getattr(survey, "ng", None) else {}
    desks = survey.course.online_desk_limits
    employees = sorted(employee_names(survey.teachers))
    teacher_meta = {
        teacher.name: {
            "role": teacher.role.value,
            "noUnlockCampuses": [
                campus for campus, duty in teacher.duties.items() if not duty.can_unlock
            ],
            "unlockCampuses": [
                campus for campus, duty in teacher.duties.items() if duty.can_unlock
            ],
        }
        for teacher in survey.teachers
    }
    student_genders = {
        student.name: student.gender for student in survey.students if student.gender
    }

    staff = list(fixed_staff)
    part = list(fixed_part)
    fixed: list[Placement] = [*holds, *staff, *part]
    taken = {(item.lesson.student, item.slot) for item in fixed if item.lesson.student}
    # 講師ごとの busy
    teacher_busy: dict[str, set[Slot]] = {}
    for item in fixed:
        teacher_busy.setdefault(item.lesson.teacher, set()).add(item.slot)

    demands = []
    for name in rebuild_names:
        demand = sum(
            contract.count for contract in placeable_contracts_for_teacher(survey, name)
        )
        demands.append(demand)
    # 需要の多い順（常勤を先に）
    ordered = sorted(
        rebuild_names,
        key=lambda name: (
            0 if teachers[name].role in _FULL_TIME else 1,
            -sum(c.count for c in placeable_contracts_for_teacher(survey, name)),
            name,
        ),
    )

    for name in ordered:
        teacher = teachers[name]
        lessons = expand_lessons(
            placeable_contracts_for_teacher(survey, name),
            allow_online_campus_choice=True,
        )
        placed_keys = {
            lesson_choice_key(item.lesson.id)
            for item in fixed
            if item.lesson.teacher == name and not item.lesson.group
        }
        missing = [
            lesson
            for lesson in lessons
            if lesson_choice_key(lesson.id) not in placed_keys
        ]
        # 同一キーは1つ
        unique: list = []
        seen: set[str] = set()
        for lesson in missing:
            key = lesson_choice_key(lesson.id)
            if key in seen:
                continue
            seen.add(key)
            unique.append(lesson)
        if not unique:
            print(f"skip {name} (already covered)", flush=True)
            continue
        off = set(holidays.get(name, []))
        work = [slot for slot in horizon if slot.day not in off]
        available = {slot: 1 for slot in work}
        if teacher.role == Role.PART_TIME and teacher.availability is not None:
            available = dict(teacher.availability)
        candidates = {}
        for lesson in unique:
            student = students.get(lesson.student)
            if student is None:
                candidates[lesson.id] = []
                continue
            if teacher.role == Role.PART_TIME:
                candidates[lesson.id] = slots_open_for(
                    lesson,
                    student,
                    teacher,
                    off,
                    horizon,
                    blocked.get(name),
                )
            else:
                candidates[lesson.id] = list(
                    feasible_slots(lesson, student, available, work, blocked.get(name))
                )
        placed_counts = student_placement_counts(fixed)
        unique.sort(key=lambda item: fair_lesson_order_key(item, placed_counts, candidates))
        demand = sum(c.count for c in placeable_contracts_for_teacher(survey, name))
        if teacher.role in _FULL_TIME:
            all_demands = [
                sum(c.count for c in placeable_contracts_for_teacher(survey, other))
                for other in ordered
                if teachers[other].role in _FULL_TIME
            ] or [demand]
            gap_free, gap_weight = employee_gap_settings(demand, all_demands, slots=len(days) * 8)
        else:
            gap_free, gap_weight = 8, 0
        pack = YOSHINO_CAMPUS_PACK_SCALE if name == YOSHINO else 1.0
        print(f"rebuild {name} missing {len(unique)}", flush=True)
        # place_batch は fixed を破壊的に伸ばすのでコピーを渡す
        fixed_for_batch = list(fixed)
        busy = set(teacher_busy.get(name, ()))
        added = place_batch(
            unique,
            candidates,
            taken,
            busy,
            limits,
            fixed_for_batch,
            spread,
            desks,
            gap_free,
            gap_weight,
            args.seed,
            ng=ng,
            employees=employees,
            teacher_meta=teacher_meta,
            student_genders=student_genders,
            campus_pack_scale=pack,
        )
        # place_batch が fixed に足した分を本線へ
        new_items = fixed_for_batch[len(fixed) :]
        fixed.extend(new_items)
        taken.update((item.lesson.student, item.slot) for item in new_items if item.lesson.student)
        teacher_busy.setdefault(name, set()).update(item.slot for item in new_items)
        if teacher.role in _FULL_TIME:
            staff.extend(new_items)
        else:
            part.extend(new_items)
        print(f"placed {name} +{len(new_items)}", flush=True)

    print("refill after rebuild", flush=True)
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

    part_result = SolveResult(part, [], "FEASIBLE", len(part))
    busy_teachers = {name for name, offs in holidays.items() if offs}
    part_result, staff = _slide_starts(survey, part_result, staff, holidays, days, busy_teachers)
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
    print(f"done {timetable}", flush=True)
    print(f"calendar {calendar}", flush=True)


if __name__ == "__main__":
    main()
