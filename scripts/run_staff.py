import os
from collections import Counter

from koma.campuses import decide_online_campus
from koma.load_survey import load_survey
from koma.model import FaceStatus, Mode, Role, Slot
from koma.report import _blocked_slots, contracts_for_teacher
from koma.solve import expand_lessons, feasible_slots, solve
from koma.staff_calendar import course_days, max_work_streak, solve_staff_calendar

path = os.path.join(os.environ["TEMP"], "koma_experiment.xlsx")
out_path = os.path.join("out", "staff.txt")
os.makedirs("out", exist_ok=True)
survey = load_survey(path)
days = course_days(survey.course.start, survey.course.end)
teachers = [
    teacher
    for teacher in survey.teachers
    if teacher.role in (Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER)
]
blocked = _blocked_slots(survey)
group_days = {teacher.name: {slot.day for slot in blocked.get(teacher.name, ())} for teacher in teachers}
names = [teacher.name for teacher in teachers]
holiday = solve_staff_calendar(days, names, survey.course.employee_holiday_count, group_days, time_limit_seconds=10)
lines = [
    f"公休の結果: {holiday.status_name}",
    f"常勤 {len(teachers)}人 期間 {len(days)}日 公休 {survey.course.employee_holiday_count}日",
    "集団・少人数",
]
for session in sorted(survey.group_sessions, key=lambda item: (item.slot.day, item.slot.period, item.teacher_name)):
    lines.append(f"  {session.teacher_name} {session.title} {session.slot}")
lines.append("公休")
holiday_sets = {}
for teacher in teachers:
    offs = holiday.holidays.get(teacher.name, [])
    holiday_sets[teacher.name] = set(offs)
    streak = max_work_streak(days, holiday_sets[teacher.name])
    clash = sorted(holiday_sets[teacher.name] & group_days.get(teacher.name, set()))
    shown = "、".join(f"{day.month}/{day.day}" for day in offs)
    lines.append(f"  {teacher.name}: {shown} 最大連勤{streak} 集団と重なる公休{len(clash)}")
open(out_path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
print("holidays written", holiday.status_name, flush=True)

students = {student.name: student for student in survey.students}
horizon = [Slot(day, period) for day in days for period in range(1, 9)]
open_availability = {slot: 1 for slot in horizon}
placed_by_teacher = Counter()
demand_by_teacher = Counter()
taken: set[tuple[str, Slot]] = set()
for teacher in teachers:
    contracts = [
        contract
        for contract in contracts_for_teacher(survey, teacher.name)
        if (contract.mode == Mode.FACE and contract.face_status == FaceStatus.FIXED) or contract.mode == Mode.ONLINE
    ]
    own = expand_lessons(contracts, online_campus=decide_online_campus(teacher))
    demand_by_teacher[teacher.name] = len(own)
    if not own:
        continue
    work_horizon = [slot for slot in horizon if slot.day not in holiday_sets[teacher.name]]
    candidates = {}
    for lesson in own:
        student = students.get(lesson.student)
        if student is None:
            candidates[lesson.id] = []
            continue
        candidates[lesson.id] = [
            slot
            for slot in feasible_slots(
                lesson,
                student,
                open_availability,
                work_horizon,
                blocked.get(teacher.name),
            )
            if (lesson.student, slot) not in taken
        ]
    print("solve", teacher.name, len(own), flush=True)
    placed = solve(own, candidates, time_limit_seconds=8)
    placed_by_teacher[teacher.name] = placed.placed_count
    taken.update((item.lesson.student, item.slot) for item in placed.placements)
    print(" placed", placed.status_name, placed.placed_count, flush=True)

lines.append("個別")
for teacher in teachers:
    demand = demand_by_teacher[teacher.name]
    if demand == 0:
        continue
    lines.append(f"  {teacher.name}: 対象 {demand} 配置 {placed_by_teacher[teacher.name]}")
lines.append(f"個別合計: {sum(placed_by_teacher.values())} / {sum(demand_by_teacher.values())}")
open(out_path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
print("done", flush=True)
