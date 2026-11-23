"""常勤の公休。非常勤には公休も7連勤制限も置かない。

講習期間内の公休は規定日数ちょうど。指定公休はその中で固定する。
通常公休の曜日は期間外の休みで、期間直前直後も連勤に数える。
集団・少人数がある日は公休にしない。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from ortools.sat.python import cp_model

from koma.model import Lesson, Placement, Slot


@dataclass
class StaffCalendarResult:
    status_name: str
    holidays: dict[str, list[date]] = field(default_factory=dict)
    placements: list[Placement] = field(default_factory=list)
    unplaced: list[Lesson] = field(default_factory=list)

    @property
    def placed_count(self) -> int:
        return len(self.placements)


def course_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    day = start
    while day <= end:
        days.append(day)
        day += timedelta(days=1)
    return days


def edge_days(days: list[date], pad: int) -> list[date]:
    """期間の直前と直後。連勤判定だけに使う。"""
    if not days or pad <= 0:
        return []
    before = [days[0] - timedelta(days=offset) for offset in range(pad, 0, -1)]
    after = [days[-1] + timedelta(days=offset) for offset in range(1, pad + 1)]
    return [*before, *after]


def max_work_streak(
    days: list[date],
    holidays: set[date],
    *,
    regular_weekdays: set[int] | None = None,
    pad: int = 0,
) -> int:
    best = 0
    current = 0
    if pad <= 0:
        horizon = list(days)
    else:
        edges = edge_days(days, pad)
        horizon = edges[:pad] + list(days) + edges[pad:]
    weekdays = regular_weekdays or set()
    course = set(days)
    for day in horizon:
        if day in course:
            off = day in holidays
        else:
            off = day.weekday() in weekdays
        if off:
            current = 0
        else:
            current += 1
            best = max(best, current)
    return best


def solve_staff_calendar(
    days: list[date],
    teachers: list[str],
    holiday_count: int,
    group_days: dict[str, set[date]] | None = None,
    lessons: list[Lesson] | None = None,
    candidates: dict[str, list[Slot]] | None = None,
    max_consecutive: int = 6,
    time_limit_seconds: float = 60,
    seed: int = 1,
    regular_weekdays: dict[str, set[int]] | None = None,
    designated_holidays: dict[str, set[date]] | None = None,
) -> StaffCalendarResult:
    """公休を必ず守りながら、渡された個別コマの配置数を最大にする。"""
    group_days = group_days or {}
    lessons = lessons or []
    candidates = candidates or {}
    regular_weekdays = regular_weekdays or {}
    designated_holidays = designated_holidays or {}
    model = cp_model.CpModel()
    off: dict[tuple[str, date], cp_model.IntVar] = {}
    window = max_consecutive + 1
    pad = max_consecutive
    course = set(days)
    for teacher_index, teacher in enumerate(teachers):
        for day in days:
            off[teacher, day] = model.new_bool_var(f"off_{teacher_index}_{day.toordinal()}")
        blocked = group_days.get(teacher, set()) & course
        free_days = [day for day in days if day not in blocked]
        forced = [
            day
            for day in designated_holidays.get(teacher, set())
            if day in course and day not in blocked
        ]
        # 規定日数と指定公休の多い方。集団で空きが足りないときは置ける日数までに落とす
        needed = min(max(holiday_count, len(forced)), len(free_days))
        model.add(sum(off[teacher, day] for day in days) == needed)
        for day in blocked:
            if (teacher, day) in off:
                model.add(off[teacher, day] == 0)
        for day in forced:
            if (teacher, day) in off:
                model.add(off[teacher, day] == 1)
        weekdays = regular_weekdays.get(teacher, set())
        if weekdays:
            edges = edge_days(days, pad)
            horizon = edges[:pad] + list(days) + edges[pad:]
        else:
            horizon = list(days)
        if window <= len(horizon):
            for index in range(len(horizon) - window + 1):
                slice_days = horizon[index : index + window]
                course_slice = [day for day in slice_days if day in course]
                # 集団で窓内の講習日が全部埋まっているときは、公休を置けず満たせないので見ない
                if course_slice and all(day in blocked for day in course_slice):
                    continue
                terms = []
                for day in slice_days:
                    if day in course:
                        terms.append(off[teacher, day])
                    else:
                        terms.append(1 if day.weekday() in weekdays else 0)
                model.add(sum(terms) >= 1)

    chosen: dict[tuple[str, Slot], cp_model.IntVar] = {}
    lesson_by_id = {lesson.id: lesson for lesson in lessons}
    var_index = 0
    for lesson in lessons:
        variables = []
        for slot in candidates.get(lesson.id, []):
            if (lesson.teacher, slot.day) not in off:
                continue
            variable = model.new_bool_var(f"ls_{var_index}")
            var_index += 1
            chosen[lesson.id, slot] = variable
            variables.append(variable)
        if variables:
            model.add(sum(variables) <= 1)

    by_student: dict[tuple[str, Slot], list[cp_model.IntVar]] = {}
    by_teacher_slot: dict[tuple[str, Slot], list[cp_model.IntVar]] = {}
    by_teacher_day: dict[tuple[str, date], list[cp_model.IntVar]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        by_student.setdefault((lesson.student, slot), []).append(variable)
        by_teacher_slot.setdefault((lesson.teacher, slot), []).append(variable)
        by_teacher_day.setdefault((lesson.teacher, slot.day), []).append(variable)
    for group in (*by_student.values(), *by_teacher_slot.values()):
        if len(group) > 1:
            model.add(sum(group) <= 1)
    for (teacher, day), variables in by_teacher_day.items():
        model.add(sum(variables) <= len(variables) * (1 - off[teacher, day]))

    if chosen:
        model.maximize(sum(chosen.values()))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 1
    status = solver.solve(model)
    status_name = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.MODEL_INVALID: "MODEL_INVALID",
        cp_model.UNKNOWN: "UNKNOWN",
    }.get(status, str(status))
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return StaffCalendarResult(status_name=status_name)

    holidays = {
        teacher: [day for day in days if solver.value(off[teacher, day]) == 1]
        for teacher in teachers
    }
    placements: list[Placement] = []
    placed_ids: set[str] = set()
    for (lesson_id, slot), variable in chosen.items():
        if solver.value(variable) == 1:
            placements.append(Placement(lesson_by_id[lesson_id], slot))
            placed_ids.add(lesson_id)
    placements.sort(key=lambda item: (item.slot.day, item.slot.period, item.lesson.teacher, item.lesson.student))
    unplaced = [lesson for lesson in lessons if lesson.id not in placed_ids]
    return StaffCalendarResult(status_name, holidays, placements, unplaced)
