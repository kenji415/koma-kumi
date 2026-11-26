"""非常勤配置と常勤公休を先に保存し、常勤の個別は小分けの別プロセスで追記する。"""

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, request_lines, write_calendar
from koma.campuses import resolve_ambiguous_face_campuses
from koma.google_sheet import pull_survey_xlsx
from koma.load_survey import load_survey
from koma.model import FaceStatus, Lesson, Mode, Placement, Slot
from koma.report import (
    _blocked_slots,
    _full_time_teachers,
    _solve_section,
    contracts_for_teacher,
    write_timetable,
)
from koma.solve import (
    align_online_campus_with_face_day,
    employee_gap_settings,
    exclude_busy,
    expand_lessons,
    fair_lesson_order_key,
    feasible_slots,
    group_holds,
    lesson_choice_key,
    mix_adjacent_subjects,
    close_excess_gaps,
    pull_teacher_holes,
    refill_unplaced_lessons,
    refill_with_local_swaps,
    refill_by_pulling_into_teacher_holes,
    scatter_leftover_subjects,
    slide_teacher_blocks,
    slots_open_for,
    student_placement_counts,
)
from koma.spread import build_spread_profiles
from koma.staff_calendar import course_days, max_work_streak, solve_staff_calendar

CHUNK = 36
YOSHINO = "吉野 真治"
YOSHINO_CHUNK = 72
YOSHINO_CAMPUS_PACK_SCALE = 4.0
out_dir = Path("out")
out_dir.mkdir(exist_ok=True)
timetable = out_dir / "時間割.xlsx"
summary = out_dir / "report.txt"
log_path = out_dir / "build.log"
job_path = out_dir / "chunk_job.json"
result_path = out_dir / "chunk_result.json"


def log(message: str) -> None:
    print(message, flush=True)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(message + "\n")


def lesson_payload(lesson: Lesson) -> dict:
    return {
        "id": lesson.id,
        "student": lesson.student,
        "teacher": lesson.teacher,
        "subject": lesson.subject,
        "mode": lesson.mode.value,
        "campus": lesson.campus,
        "group": lesson.group,
    }


def _placement_payload(item: Placement) -> dict:
    payload = lesson_payload(item.lesson)
    payload["day"] = item.slot.day.isoformat()
    payload["period"] = item.slot.period
    return payload


def run_chunk(
    lessons: list[Lesson],
    candidates: dict[str, list[Slot]],
    limits: dict,
    fixed: list[Placement],
    spread: dict,
    online_desks: dict[str, int],
    gap_free_holes: int,
    gap_weight: int,
    seed: int,
    ng: dict | None = None,
    employees: list[str] | None = None,
    teacher_meta: dict | None = None,
    student_genders: dict | None = None,
    campus_pack_scale: float = 1.0,
) -> tuple[str, list[Placement]] | None:
    if not lessons:
        return "", []
    if all(not candidates.get(lesson.id) for lesson in lessons):
        return "EMPTY", []
    job = {
        "lessons": [lesson_payload(lesson) for lesson in lessons],
        "candidates": {
            lesson.id: [[slot.day.isoformat(), slot.period] for slot in candidates.get(lesson.id, [])]
            for lesson in lessons
        },
        "time_limit": 12,
        "limits": {name: rule.to_dict() for name, rule in limits.items()},
        "fixed": [_placement_payload(item) for item in fixed],
        "spread": {name: profile.to_dict() for name, profile in spread.items()},
        "online_desks": online_desks,
        "gap_free_holes": gap_free_holes,
        "gap_weight": gap_weight,
        "seed": seed,
        "ng": ng or {},
        "employees": employees or [],
        "teacher_meta": teacher_meta or {},
        "student_genders": student_genders or {},
        "campus_pack_scale": campus_pack_scale,
    }
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    if result_path.exists():
        result_path.unlink()
    try:
        proc = subprocess.run(
            [sys.executable, "scripts/solve_chunk.py", str(job_path), str(result_path)],
            cwd=Path(".").resolve(),
            env={**os.environ, "PYTHONPATH": "."},
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log(f"  timeout {len(lessons)}")
        return None
    if proc.returncode != 0 or not result_path.exists():
        log(f"  crash code={proc.returncode} size={len(lessons)}")
        return None
    data = json.loads(result_path.read_text(encoding="utf-8"))
    placements = [
        Placement(
            Lesson(
                id=item["id"],
                student=item["student"],
                teacher=item["teacher"],
                subject=item["subject"],
                mode=Mode(item["mode"]),
                campus=item["campus"],
                group=bool(item.get("group")),
            ),
            Slot(date.fromisoformat(item["day"]), item["period"]),
        )
        for item in data["placements"]
    ]
    log(f"  chunk {len(lessons)} {data['status']} {len(placements)}")
    return data["status"], placements


def place_batch(
    lessons: list[Lesson],
    candidates: dict[str, list[Slot]],
    taken: set[tuple[str, Slot]],
    teacher_busy: set[Slot],
    limits: dict,
    fixed: list[Placement],
    spread: dict,
    online_desks: dict[str, int],
    gap_free_holes: int,
    gap_weight: int,
    seed: int,
    ng: dict | None = None,
    employees: list[str] | None = None,
    teacher_meta: dict | None = None,
    student_genders: dict | None = None,
    campus_pack_scale: float = 1.0,
) -> list[Placement]:
    placed: list[Placement] = []
    queue = [lessons]
    while queue:
        current = queue.pop()
        filtered = {
            lesson.id: exclude_busy(candidates.get(lesson.id, []), lesson.student, taken, teacher_busy)
            for lesson in current
        }
        result = run_chunk(
            current,
            filtered,
            limits,
            fixed,
            spread,
            online_desks,
            gap_free_holes,
            gap_weight,
            seed,
            ng=ng,
            employees=employees,
            teacher_meta=teacher_meta,
            student_genders=student_genders,
            campus_pack_scale=campus_pack_scale,
        )
        if result is None or (result[0] == "UNKNOWN" and len(current) > 1):
            if len(current) == 1:
                log(f"  skip {current[0].id}")
                continue
            mid = len(current) // 2
            queue.append(current[mid:])
            queue.append(current[:mid])
            continue
        _, items = result
        placed.extend(items)
        taken.update((item.lesson.student, item.slot) for item in items)
        teacher_busy.update(item.slot for item in items)
        fixed.extend(items)
    return placed


def write_summary(part_lines, holiday_result, teachers, holidays, group_days, days, counts) -> None:
    lines = list(part_lines)
    lines.append("")
    lines.append(f"常勤公休: {holiday_result.status_name}")
    lines.append(
        "社員・校長・管理を常勤とする。非常勤に公休はない。"
        "講師属性の通常公休の曜日は期間直前直後も連勤に数える。指定公休は期間内で固定し、規定日数より多いときはその分だけ公休を増やす。"
    )
    for teacher in teachers:
        offs = holidays.get(teacher.name, [])
        streak = max_work_streak(
            days,
            set(offs),
            regular_weekdays=set(teacher.regular_holidays),
            pad=6 if teacher.regular_holidays else 0,
        )
        shown = "、".join(f"{day.month}/{day.day}" for day in offs)
        clash = set(offs) & group_days.get(teacher.name, set())
        regular = "・".join("月火水木金土日"[day] for day in sorted(teacher.regular_holidays)) or "なし"
        fixed = "、".join(f"{day.month}/{day.day}" for day in sorted(teacher.designated_holidays)) or "なし"
        lines.append(
            f"  {teacher.name}: {shown} 最大連勤{streak} 集団と重なる公休{len(clash)} 通常公休{regular} 指定公休{fixed}"
        )
    lines.append("常勤個別（公休を先に固定。デフォルト行、連続・1日上限、週への散らし。7コマ以上の日を減らし、空きが2コマ以上続く日へ移す。6コマ以内の1コマ空きは潰さない。交差が1つの対面だけ）")
    for name, demand, placed_count in counts:
        if demand:
            lines.append(f"  {name}: 対象 {demand} 配置 {placed_count}")
    lines.append(f"常勤個別合計: {sum(item[2] for item in counts)} / {sum(item[1] for item in counts)}")
    lines.append(f"時間割ファイル: {timetable}")
    summary.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _slide_starts(survey, part_result, staff_placements, holidays, days, busy_teachers):
    """全講師が置き終わったあと、家庭の希望を優先して端を穴へ戻し、コマの多い社員は8限終わりへ再調整する。"""
    holds = group_holds(survey.group_sessions)
    individuals = []
    if part_result is not None:
        individuals.extend(part_result.placements)
    individuals.extend(staff_placements)
    horizon = [Slot(day, period) for day in days for period in range(1, 9)]
    students = {student.name: student for student in survey.students}
    teachers = {teacher.name: teacher for teacher in survey.teachers}
    blocked = _blocked_slots(survey)
    holiday_days = {name: set(offs) for name, offs in holidays.items()}
    candidates = {}
    for item in individuals:
        teacher = teachers.get(item.lesson.teacher)
        candidates[item.lesson.id] = slots_open_for(
            item.lesson,
            students.get(item.lesson.student),
            teacher,
            holiday_days.get(item.lesson.teacher, set()),
            horizon,
            blocked.get(item.lesson.teacher) if teacher is not None else None,
        )
    limits = {student.name: student.limits for student in survey.students}
    slid = slide_teacher_blocks(
        [*holds, *individuals],
        candidates,
        online_desks=survey.course.online_desk_limits,
        limits=limits,
    )
    mixed = mix_adjacent_subjects(
        slid,
        candidates,
        online_desks=survey.course.online_desk_limits,
        limits=limits,
    )
    closed = close_excess_gaps(
        mixed,
        candidates,
        online_desks=survey.course.online_desk_limits,
        limits=limits,
    )
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    scattered = scatter_leftover_subjects(
        closed,
        candidates,
        spread=spread,
        online_desks=survey.course.online_desk_limits,
        limits=limits,
    )
    pulled = pull_teacher_holes(
        scattered,
        candidates,
        busy_teachers=busy_teachers,
        online_desks=survey.course.online_desk_limits,
        limits=limits,
    )
    settled = slide_teacher_blocks(
        pulled,
        candidates,
        online_desks=survey.course.online_desk_limits,
        limits=limits,
        only_teachers=busy_teachers,
    )
    remixed = mix_adjacent_subjects(
        settled,
        candidates,
        online_desks=survey.course.online_desk_limits,
        limits=limits,
    )
    aligned = align_online_campus_with_face_day(
        remixed,
        teachers=teachers,
        online_desks=survey.course.online_desk_limits,
    )
    moved = aligned[len(holds) :]
    part_count = len(part_result.placements) if part_result is not None else 0
    if part_result is not None:
        part_result.placements = moved[:part_count]
    return part_result, moved[part_count:]


def main(seed: int = 1, destination: Path | None = None, plan: str = "", fresh_log: bool = True) -> None:
    global timetable, summary
    if destination is not None:
        destination.mkdir(parents=True, exist_ok=True)
        timetable = destination / "時間割.xlsx"
        summary = destination / "report.txt"
    if fresh_log:
        log_path.write_text("", encoding="utf-8")
    log(f"seed {seed} {plan or '現行'}")
    survey_file = Path(os.environ["TEMP"]) / "koma_experiment.xlsx"
    try:
        pull_survey_xlsx(survey_file)
        log(f"survey pulled {survey_file}")
    except Exception as error:
        log(f"survey pull skipped: {error}")
    survey = load_survey(survey_file)
    resolve_notes = resolve_ambiguous_face_campuses(survey)
    survey.warnings.extend(resolve_notes)
    for note in resolve_notes:
        log(note)

    teachers = _full_time_teachers(survey)
    days = course_days(survey.course.start, survey.course.end)
    blocked = _blocked_slots(survey)
    group_days = {teacher.name: {slot.day for slot in blocked.get(teacher.name, ())} for teacher in teachers}
    log("holidays")
    holiday_result = solve_staff_calendar(
        days,
        [teacher.name for teacher in teachers],
        survey.course.employee_holiday_count,
        group_days,
        time_limit_seconds=15,
        seed=seed,
        regular_weekdays={teacher.name: set(teacher.regular_holidays) for teacher in teachers},
        designated_holidays={teacher.name: set(teacher.designated_holidays) for teacher in teachers},
    )
    log(holiday_result.status_name)
    if holiday_result.status_name in ("OPTIMAL", "FEASIBLE"):
        holidays = holiday_result.holidays
    else:
        # 解けないときも指定公休だけは残し、常勤個別は組む
        log(f"holidays {holiday_result.status_name}: keep designated leave days only")
        course = set(days)
        holidays = {}
        for teacher in teachers:
            blocked = group_days.get(teacher.name, set()) & course
            holidays[teacher.name] = sorted(
                day
                for day in teacher.designated_holidays
                if day in course and day not in blocked
            )

    students = {student.name: student for student in survey.students}
    horizon = [Slot(day, period) for day in days for period in range(1, 9)]
    available = {slot: 1 for slot in horizon}
    holds = group_holds(survey.group_sessions)
    taken: set[tuple[str, Slot]] = {(item.lesson.student, item.slot) for item in holds}
    fixed_placements: list[Placement] = list(holds)
    limits = {student.name: student.limits for student in survey.students}
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    ng_payload = getattr(survey.ng, "to_payload", lambda: {})()
    employee_list = [
        teacher.name
        for teacher in survey.teachers
        if teacher.role.value in {"社員", "校長", "管理"}
    ]
    teacher_meta = {
        teacher.name: {
            "role": teacher.role.value,
            "gender": teacher.gender or "",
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
        student.name: student.gender
        for student in survey.students
        if student.gender
    }
    staff_placements: list[Placement] = []
    counts: list[tuple[str, int, int]] = []
    busy_teachers: set[str] = set()
    slot_count = max(len(days) - survey.course.employee_holiday_count, 1) * 8
    order = []
    for teacher in teachers:
        contracts = [
            contract
            for contract in contracts_for_teacher(survey, teacher.name)
            if (contract.mode == Mode.FACE and contract.face_status == FaceStatus.FIXED) or contract.mode == Mode.ONLINE
        ]
        own = expand_lessons(contracts, allow_online_campus_choice=True)
        order.append((len(own), teacher, own))
    demands = [count for count, _teacher, _own in order]
    log("staff-first")
    write_timetable(timetable, survey, None, holidays, [])
    for demand, teacher, own in sorted(order, key=lambda item: item[0], reverse=True):
        free_holes, gap_weight = employee_gap_settings(demand, demands, slots=slot_count)
        if own and free_holes == 0 and gap_weight > 0:
            busy_teachers.add(teacher.name)
        if not own:
            counts.append((teacher.name, demand, 0))
            continue
        off = set(holidays.get(teacher.name, []))
        work = [slot for slot in horizon if slot.day not in off]
        candidates: dict[str, list[Slot]] = {}
        for lesson in own:
            student = students.get(lesson.student)
            if student is None:
                candidates[lesson.id] = []
                continue
            candidates[lesson.id] = list(
                feasible_slots(lesson, student, available, work, blocked.get(teacher.name))
            )
        chunk_size = YOSHINO_CHUNK if teacher.name == YOSHINO else CHUNK
        campus_pack_scale = YOSHINO_CAMPUS_PACK_SCALE if teacher.name == YOSHINO else 1.0
        if teacher.name == YOSHINO:
            log(f"solve {teacher.name} {demand} chunk={chunk_size} campus_pack_scale={campus_pack_scale}")
        else:
            log(f"solve {teacher.name} {demand}")
        placed_here: list[Placement] = []
        teacher_busy: set[Slot] = set()
        remaining = list(own)
        # 0コマの生徒を先に拾い、チャンクごとに再ソートする
        while remaining:
            placed_counts = student_placement_counts([*fixed_placements, *placed_here])
            remaining.sort(
                key=lambda lesson: fair_lesson_order_key(lesson, placed_counts, candidates)
            )
            keys: list[str] = []
            seen_keys: set[str] = set()
            for lesson in remaining:
                key = lesson_choice_key(lesson.id)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                keys.append(key)
                if len(keys) >= chunk_size:
                    break
            keyset = set(keys)
            batch = [lesson for lesson in remaining if lesson_choice_key(lesson.id) in keyset]
            remaining = [lesson for lesson in remaining if lesson_choice_key(lesson.id) not in keyset]
            placed_here.extend(
                place_batch(
                    batch,
                    candidates,
                    taken,
                    teacher_busy,
                    limits,
                    fixed_placements,
                    spread,
                    survey.course.online_desk_limits,
                    free_holes,
                    gap_weight,
                    seed,
                    ng=ng_payload,
                    employees=employee_list,
                    teacher_meta=teacher_meta,
                    student_genders=student_genders,
                    campus_pack_scale=campus_pack_scale,
                )
            )
            write_timetable(timetable, survey, None, holidays, staff_placements + placed_here)
        staff_placements.extend(placed_here)
        counts.append((teacher.name, demand, len(placed_here)))
        log(f"placed {teacher.name} {len(placed_here)}/{demand}")

    log("part-time")
    part_lines, part_result = _solve_section(
        survey, seed, fixed_extra=list(holds) + list(staff_placements)
    )
    latest = [f"  {warning}" for warning in survey.warnings if "最終行" in warning]
    if latest:
        part_lines = ["同じ人の再送信は最終行だけを使う", *latest, ""] + part_lines
    if resolve_notes:
        part_lines = part_lines + ["", "対面校舎の自動確定", *[f"  {note}" for note in resolve_notes]]
    log(part_lines[3] if len(part_lines) > 3 else "part-time done")
    write_summary(part_lines, holiday_result, teachers, holidays, group_days, days, counts)
    write_timetable(timetable, survey, part_result, holidays, staff_placements)
    log(f"saved base {timetable}")

    part_list = list(part_result.placements) if part_result is not None else []
    before_staff = len(staff_placements)
    before_part = len(part_list)
    boost_notes = [
        f"{student.name}:{subject}+{count}"
        for student in survey.students
        for subject, count in student.refill_count_boosts.items()
        if count > 0
    ]
    if boost_notes:
        log(
            "refill count-delta reserves "
            f"{len(boost_notes)} ({', '.join(boost_notes[:12])}"
            f"{'...' if len(boost_notes) > 12 else ''})"
        )
    log("refill unplaced")
    staff_placements, part_list, filled = refill_unplaced_lessons(
        survey,
        staff_placements=staff_placements,
        part_placements=part_list,
        holidays=holidays,
        days=days,
        seed=seed,
    )
    if part_result is not None:
        part_result.placements = part_list
        part_result.placed_count = len(part_list)
    log(
        f"refill +{filled} "
        f"staff {before_staff}->{len(staff_placements)} "
        f"part {before_part}->{len(part_list)}"
    )
    log("refill local swaps")
    before_staff_swap = len(staff_placements)
    before_part_swap = len(part_list)
    staff_placements, part_list, swapped = refill_with_local_swaps(
        survey,
        staff_placements=staff_placements,
        part_placements=part_list,
        holidays=holidays,
        days=days,
        seed=seed,
    )
    if part_result is not None:
        part_result.placements = part_list
        part_result.placed_count = len(part_list)
    log(
        f"swap +{swapped} "
        f"staff {before_staff_swap}->{len(staff_placements)} "
        f"part {before_part_swap}->{len(part_list)}"
    )
    log("refill pull into teacher holes")
    before_staff_pull = len(staff_placements)
    before_part_pull = len(part_list)
    staff_placements, part_list, pulled = refill_by_pulling_into_teacher_holes(
        survey,
        staff_placements=staff_placements,
        part_placements=part_list,
        holidays=holidays,
        days=days,
        seed=seed,
    )
    if part_result is not None:
        part_result.placements = part_list
        part_result.placed_count = len(part_list)
    log(
        f"pull +{pulled} "
        f"staff {before_staff_pull}->{len(staff_placements)} "
        f"part {before_part_pull}->{len(part_list)}"
    )
    # 寄せ・入れ替えで空いたマスを、もう一度直埋め→局所入れ替えで埋める
    log("refill after rearrange")
    before_staff_again = len(staff_placements)
    before_part_again = len(part_list)
    staff_placements, part_list, filled_again = refill_unplaced_lessons(
        survey,
        staff_placements=staff_placements,
        part_placements=part_list,
        holidays=holidays,
        days=days,
        seed=seed + 1,
    )
    if part_result is not None:
        part_result.placements = part_list
        part_result.placed_count = len(part_list)
    log(
        f"refill2 +{filled_again} "
        f"staff {before_staff_again}->{len(staff_placements)} "
        f"part {before_part_again}->{len(part_list)}"
    )
    log("swap after rearrange")
    before_staff_swap2 = len(staff_placements)
    before_part_swap2 = len(part_list)
    staff_placements, part_list, swapped_again = refill_with_local_swaps(
        survey,
        staff_placements=staff_placements,
        part_placements=part_list,
        holidays=holidays,
        days=days,
        seed=seed + 1,
    )
    if part_result is not None:
        part_result.placements = part_list
        part_result.placed_count = len(part_list)
    log(
        f"swap2 +{swapped_again} "
        f"staff {before_staff_swap2}->{len(staff_placements)} "
        f"part {before_part_swap2}->{len(part_list)}"
    )
    # 再埋め後の講師別件数で summary を更新
    by_teacher: dict[str, int] = {}
    for item in staff_placements:
        by_teacher[item.lesson.teacher] = by_teacher.get(item.lesson.teacher, 0) + 1
    refreshed = []
    for name, demand, _old in counts:
        refreshed.append((name, demand, by_teacher.get(name, 0)))
    counts = refreshed
    write_summary(part_lines, holiday_result, teachers, holidays, group_days, days, counts)
    write_timetable(timetable, survey, part_result, holidays, staff_placements)

    part_result, staff_placements = _slide_starts(
        survey, part_result, staff_placements, holidays, days, busy_teachers
    )
    write_timetable(timetable, survey, part_result, holidays, staff_placements)
    calendar = (destination or out_dir) / "カレンダー.html"
    write_calendar(
        timetable,
        calendar,
        closed_marks(survey),
        request_lines(survey.students),
        slot_facts(survey),
        plan=plan,
        group_kinds=group_kind_map(survey),
    )
    log(f"done {timetable}")
    log(f"calendar {calendar}")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--plans":
        count = int(sys.argv[2])
        for index in range(1, count + 1):
            name = f"案{index}"
            main(seed=index, destination=out_dir / name, plan=name, fresh_log=index == 1)
    elif len(sys.argv) >= 3 and sys.argv[1] == "--plan":
        index = int(sys.argv[2])
        name = f"案{index}"
        main(seed=index, destination=out_dir / name, plan=name, fresh_log=True)
    else:
        main()
