"""必須制約のうち、データが揃っている範囲だけを CP-SAT で解く。"""

from __future__ import annotations

from datetime import date

from ortools.sat.python import cp_model

from koma.campuses import decide_online_campus
from koma.load_survey import normalize_name
from koma.spread import CLUSTER_PER_DAY, SpreadProfile, apportion
from koma.model import (
    Contract,
    GroupSession,
    Lesson,
    Mode,
    MustPlacement,
    Placement,
    Role,
    Slot,
    SolveResult,
    Student,
    StudentLimits,
    Survey,
    Teacher,
    WindowRequest,
)
from koma.ng_pairs import NgRules, employee_names, expanded_presence, is_alone_pair


def expand_lessons(contracts: list[Contract], *, online_campus: str | None = None) -> list[Lesson]:
    lessons: list[Lesson] = []
    for contract in contracts:
        if contract.mode == Mode.FACE:
            if contract.campus is None:
                continue
            campus = contract.campus
        else:
            if online_campus is None:
                continue
            campus = online_campus
        for index in range(contract.count):
            teacher_name = contract.teacher.name if contract.teacher is not None else contract.teacher_name
            lessons.append(
                Lesson(
                    id=f"{contract.student_name}|{teacher_name}|{contract.subject}|{contract.mode.value}|{index}",
                    student=contract.student_name,
                    teacher=teacher_name,
                    subject=contract.subject,
                    mode=contract.mode,
                    campus=campus,
                )
            )
    return lessons


def feasible_slots(
    lesson: Lesson,
    student: Student,
    teacher_availability: dict[Slot, int],
    horizon: list[Slot],
    blocked: set[Slot] | None = None,
) -> list[Slot]:
    occupied = blocked or set()
    slots: list[Slot] = []
    for slot in horizon:
        if slot in occupied:
            continue
        student_code = student.availability.get(slot)
        teacher_code = teacher_availability.get(slot)
        if teacher_code != 1:
            continue
        if lesson.mode == Mode.FACE and student_code == 1:
            slots.append(slot)
        elif lesson.mode == Mode.ONLINE and student_code in (1, 2):
            slots.append(slot)
    return slots


def exclude_busy(
    slots: list[Slot],
    student: str,
    taken: set[tuple[str, Slot]],
    teacher_busy: set[Slot],
) -> list[Slot]:
    """すでに生徒か講師が埋まっている時限を候補から外す。"""
    return [slot for slot in slots if (student, slot) not in taken and slot not in teacher_busy]


def group_holds(sessions: list[GroupSession]) -> list[Placement]:
    """受講者の集団・少人数を、すでに埋まったオンラインコマとして返す。"""
    holds: list[Placement] = []
    for session in sessions:
        campus = decide_online_campus(session.teacher) or ""
        for student in session.students:
            holds.append(
                Placement(
                    Lesson(
                        id=f"group|{student}|{session.title}|{session.slot.day.isoformat()}|{session.slot.period}",
                        student=student,
                        teacher=session.teacher_name,
                        subject=session.subject,
                        mode=Mode.ONLINE,
                        campus=campus,
                        group=True,
                    ),
                    session.slot,
                )
            )
        holds.append(
            Placement(
                Lesson(
                    id=f"group-duty|{session.teacher_name}|{session.slot.day.isoformat()}|{session.slot.period}",
                    student="",
                    teacher=session.teacher_name,
                    subject=session.subject,
                    mode=Mode.ONLINE,
                    campus=campus,
                    group=True,
                ),
                session.slot,
            )
        )
    return holds


def _forbid_or_limit(model: cp_model.CpModel, variables: list, already: int, limit: int) -> None:
    if not variables:
        return
    if already >= limit:
        for variable in variables:
            model.add(variable == 0)
        return
    model.add(sum(variables) + already <= limit)


def _cap_holds(value: int | None, hard: bool, relax: bool) -> int | None:
    """空欄由来の上限は、入りきらなかった再配置では外す。記入済みはそのまま。"""
    if value is None:
        return None
    if hard or not relax:
        return value
    return None


def _widest_gap(periods: set[int]) -> int:
    """その日の授業を時刻順に見たとき、隣り合う授業のあいだでいちばん広い空き。"""
    ordered = sorted(periods)
    if len(ordered) < 2:
        return 0
    return max(right - left - 1 for left, right in zip(ordered, ordered[1:]))


def _limit_lesson_gaps(
    model: cp_model.CpModel,
    items: list[tuple[cp_model.IntVar, Lesson, Slot]],
    held: list[Placement],
    days: set[date],
    max_gap: int,
) -> None:
    """授業と授業の間の空きが上限を超える並びを禁じる。すでに固定で超えている日は崩さない。"""
    for day in days:
        fixed = {item.slot.period for item in held if item.slot.day == day}
        by_period: dict[int, list] = {}
        for variable, _lesson, slot in items:
            if slot.day == day:
                by_period.setdefault(slot.period, []).append(variable)
        for start in range(1, 8):
            for end in range(start + 2, 9):
                if end - start - 1 <= max_gap:
                    continue
                middle = range(start + 1, end)
                if start in fixed and end in fixed and not any(
                    period in fixed or by_period.get(period) for period in middle
                ):
                    continue
                parts = [
                    _occupied(start, fixed, by_period),
                    _occupied(end, fixed, by_period),
                    *(-_occupied(period, fixed, by_period) for period in middle),
                ]
                if all(isinstance(part, int) for part in parts):
                    continue
                model.add(sum(parts) <= 1)


def _occupied(period: int, fixed: set[int], by_period: dict[int, list]):
    if period in fixed:
        return 1
    variables = by_period.get(period, [])
    if not variables:
        return 0
    return sum(variables)


def _apply_student_limits(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    limits: dict[str, StudentLimits],
    fixed: list[Placement],
    *,
    relax: bool = False,
) -> None:
    if not limits:
        return
    grouped: dict[str, list[tuple[cp_model.IntVar, Lesson, Slot]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        grouped.setdefault(lesson.student, []).append((variable, lesson, slot))
    fixed_by_student: dict[str, list[Placement]] = {}
    for placement in fixed:
        fixed_by_student.setdefault(placement.lesson.student, []).append(placement)
    extra = 0
    for name in set(grouped) | set(fixed_by_student):
        rule = limits.get(name)
        if rule is None:
            continue
        items = grouped.get(name, [])
        held = fixed_by_student.get(name, [])
        days = {slot.day for _, _, slot in items} | {item.slot.day for item in held}
        daily_cap = _cap_holds(rule.max_per_day, rule.daily_hard, relax)
        if daily_cap is not None:
            for day in days:
                variables = [variable for variable, _, slot in items if slot.day == day]
                already = len({item.slot.period for item in held if item.slot.day == day})
                _forbid_or_limit(model, variables, already, daily_cap)
        consecutive_cap = _cap_holds(rule.max_consecutive, rule.consecutive_hard, relax)
        if consecutive_cap is not None:
            width = consecutive_cap + 1
            for day in days:
                for start in range(1, 10 - width):
                    end = start + width - 1
                    variables = [
                        variable
                        for variable, _, slot in items
                        if slot.day == day and start <= slot.period <= end
                    ]
                    already = len(
                        {
                            item.slot.period
                            for item in held
                            if item.slot.day == day and start <= item.slot.period <= end
                        }
                    )
                    _forbid_or_limit(model, variables, already, consecutive_cap)
        _limit_lesson_gaps(model, items, held, days, rule.max_gap)
        for subject in rule.no_self_consecutive:
            for day in days:
                for period in range(1, 8):
                    variables = [
                        variable
                        for variable, lesson, slot in items
                        if slot.day == day and lesson.subject == subject and slot.period in (period, period + 1)
                    ]
                    already = len(
                        {
                            item.slot.period
                            for item in held
                            if item.slot.day == day
                            and item.lesson.subject == subject
                            and item.slot.period in (period, period + 1)
                        }
                    )
                    _forbid_or_limit(model, variables, already, 1)
        if not rule.allow_campus_move:
            for day in days:
                face = [
                    (variable, lesson)
                    for variable, lesson, slot in items
                    if slot.day == day and lesson.mode == Mode.FACE
                ]
                fixed_campuses = {
                    item.lesson.campus
                    for item in held
                    if item.slot.day == day and item.lesson.mode == Mode.FACE
                }
                campuses = {lesson.campus for _, lesson in face} | fixed_campuses
                if len(campuses) <= 1:
                    continue
                used = {}
                for campus in campuses:
                    extra += 1
                    used[campus] = model.new_bool_var(f"u{extra}")
                for variable, lesson in face:
                    model.add_implication(variable, used[lesson.campus])
                for campus in fixed_campuses:
                    model.add(used[campus] == 1)
                model.add(sum(used.values()) <= 1)
        if not rule.allow_mixed_mode_day:
            for day in days:
                face_vars = [
                    variable
                    for variable, lesson, slot in items
                    if slot.day == day and lesson.mode == Mode.FACE
                ]
                online_vars = [
                    variable
                    for variable, lesson, slot in items
                    if slot.day == day and lesson.mode == Mode.ONLINE
                ]
                fixed_face = any(item.slot.day == day and item.lesson.mode == Mode.FACE for item in held)
                fixed_online = any(
                    item.slot.day == day and item.lesson.mode == Mode.ONLINE and not item.lesson.group
                    for item in held
                )
                if not (face_vars or fixed_face) or not (online_vars or fixed_online):
                    continue
                extra += 1
                has_face = model.new_bool_var(f"u{extra}")
                extra += 1
                has_online = model.new_bool_var(f"u{extra}")
                for variable in face_vars:
                    model.add_implication(variable, has_face)
                for variable in online_vars:
                    model.add_implication(variable, has_online)
                if fixed_face:
                    model.add(has_face == 1)
                if fixed_online:
                    model.add(has_online == 1)
                model.add(has_face + has_online <= 1)
        for item in held:
            if not item.lesson.group:
                continue
            for neighbor in (item.slot.period - 1, item.slot.period + 1):
                if neighbor < 1 or neighbor > 8:
                    continue
                for variable, lesson, slot in items:
                    if slot.day == item.slot.day and slot.period == neighbor and lesson.mode == Mode.FACE:
                        model.add(variable == 0)


def _apply_must_placements(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    limits: dict[str, StudentLimits],
    fixed: list[Placement],
) -> None:
    """必ず入れる日程は、書いてある要素に合う授業をその日時へ必ず置く。"""
    if not limits:
        return
    grouped: dict[str, list[tuple[cp_model.IntVar, Lesson, Slot]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        grouped.setdefault(lesson.student, []).append((variable, lesson, slot))
    fixed_by_student: dict[str, list[Placement]] = {}
    for placement in fixed:
        if placement.lesson.student:
            fixed_by_student.setdefault(placement.lesson.student, []).append(placement)
    for name, rule in limits.items():
        if not rule.must_placements:
            continue
        items = grouped.get(name, [])
        held = fixed_by_student.get(name, [])
        for must in rule.must_placements:
            if not must.required:
                continue
            if any(_placement_matches_must(item, must) for item in held):
                continue
            variables = [
                variable
                for variable, lesson, slot in items
                if _lesson_matches_must(lesson, must) and _slot_matches_must(slot, must)
            ]
            if variables:
                model.add(sum(variables) >= 1)
    _apply_required_windows(model, grouped, fixed_by_student, limits)


def _apply_required_windows(
    model: cp_model.CpModel,
    grouped: dict[str, list[tuple[cp_model.IntVar, Lesson, Slot]]],
    fixed_by_student: dict[str, list[Placement]],
    limits: dict[str, StudentLimits],
) -> None:
    for name, rule in limits.items():
        windows = [item for item in rule.window_requests if item.required]
        if not windows:
            continue
        items = grouped.get(name, [])
        held = fixed_by_student.get(name, [])
        for window in windows:
            already = sum(1 for item in held if _placement_matches_window(item, window))
            if already >= window.count:
                continue
            variables = [
                variable
                for variable, lesson, slot in items
                if _lesson_matches_window(lesson, window) and _slot_matches_window(slot, window)
            ]
            need = window.count - already
            if variables:
                model.add(sum(variables) >= need)


def _window_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    limits: dict[str, StudentLimits],
    fixed: list[Placement],
) -> list:
    """出来れば入れる期間。上限コマまで入った分だけ加点する。"""
    terms = []
    grouped: dict[str, list[tuple[cp_model.IntVar, Lesson, Slot]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        grouped.setdefault(lesson.student, []).append((variable, lesson, slot))
    fixed_by_student: dict[str, list[Placement]] = {}
    for placement in fixed:
        if placement.lesson.student:
            fixed_by_student.setdefault(placement.lesson.student, []).append(placement)
    extra = 0
    for name, rule in limits.items():
        windows = [item for item in rule.window_requests if not item.required]
        if not windows:
            continue
        items = grouped.get(name, [])
        held = fixed_by_student.get(name, [])
        for window in windows:
            already = sum(1 for item in held if _placement_matches_window(item, window))
            remain = max(0, window.count - already)
            if remain <= 0:
                continue
            variables = [
                variable
                for variable, lesson, slot in items
                if _lesson_matches_window(lesson, window) and _slot_matches_window(slot, window)
            ]
            if not variables:
                continue
            extra += 1
            scored = model.new_int_var(0, remain, f"win{extra}")
            model.add(scored <= sum(variables))
            terms.append(scored * _WINDOW_SOFT_BONUS)
    return terms


def _must_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    limits: dict[str, StudentLimits],
    fixed: list[Placement],
) -> list:
    """出来れば入れる日程。条件に合うコマが1つでも入れば加点する。"""
    terms = []
    grouped: dict[str, list[tuple[cp_model.IntVar, Lesson, Slot]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        grouped.setdefault(lesson.student, []).append((variable, lesson, slot))
    fixed_by_student: dict[str, list[Placement]] = {}
    for placement in fixed:
        if placement.lesson.student:
            fixed_by_student.setdefault(placement.lesson.student, []).append(placement)
    extra = 0
    for name, rule in limits.items():
        softs = [item for item in rule.must_placements if not item.required]
        if not softs:
            continue
        items = grouped.get(name, [])
        held = fixed_by_student.get(name, [])
        for must in softs:
            if any(_placement_matches_must(item, must) for item in held):
                continue
            variables = [
                variable
                for variable, lesson, slot in items
                if _lesson_matches_must(lesson, must) and _slot_matches_must(slot, must)
            ]
            if not variables:
                continue
            extra += 1
            scored = model.new_int_var(0, 1, f"mustsoft{extra}")
            model.add(scored <= sum(variables))
            terms.append(scored * _MUST_SOFT_BONUS)
    return terms


def _placement_matches_window(item: Placement, window: WindowRequest) -> bool:
    return _lesson_matches_window(item.lesson, window) and _slot_matches_window(item.slot, window)


def _lesson_matches_window(lesson: Lesson, window: WindowRequest) -> bool:
    if window.subject and lesson.subject != window.subject:
        return False
    if window.teacher and normalize_name(lesson.teacher) != normalize_name(window.teacher):
        return False
    if window.mode is not None and lesson.mode != window.mode:
        return False
    if window.campus and lesson.campus != window.campus:
        return False
    return True


def _slot_matches_window(slot: Slot, window: WindowRequest) -> bool:
    return window.start <= slot.day <= window.end


def _placement_matches_must(item: Placement, must: MustPlacement) -> bool:
    return _lesson_matches_must(item.lesson, must) and _slot_matches_must(item.slot, must)


def _lesson_matches_must(lesson: Lesson, must: MustPlacement) -> bool:
    if must.subject and lesson.subject != must.subject:
        return False
    if must.teacher and normalize_name(lesson.teacher) != normalize_name(must.teacher):
        return False
    if must.mode is not None and lesson.mode != must.mode:
        return False
    if must.campus and lesson.campus != must.campus:
        return False
    return True


def _slot_matches_must(slot: Slot, must: MustPlacement) -> bool:
    if slot.day != must.day:
        return False
    if must.period is not None and slot.period != must.period:
        return False
    return True


_DEADLINE_BONUS = 14
_WINDOW_SOFT_BONUS = 10
_MUST_SOFT_BONUS = 10
_WEEK_PENALTY = 6
_STACK_PENALTY = 40
_NEW_DAY_PENALTY = 2
_PACK_NEW_DAY_PENALTY = 10
_GAP_PENALTY = 2
_EMPLOYEE_FREE_HOLES = 4
_BUSY_GAP_PENALTY = 6
_TIGHT_GAP_PENALTY = 15
_PREFER_DAY_BONUS = 3
_PREFER_PERIOD_BONUS = 3


def employee_gap_settings(demand: int, demands: list[int], *, slots: int = 288) -> tuple[int, int]:
    """充足が半分を超える社員は空き1コマから詰める。それ以外は空き5コマと6コマだけを見る。"""
    if demand <= 0 or not demands:
        return _EMPLOYEE_FREE_HOLES, 0
    if slots > 0 and demand * 2 > slots:
        return 0, _TIGHT_GAP_PENALTY
    if demand >= sum(demands) / len(demands):
        return _EMPLOYEE_FREE_HOLES, _BUSY_GAP_PENALTY
    return _EMPLOYEE_FREE_HOLES, 0


def _week_index(day: date, start: date, size: int) -> int | None:
    index = (day - start).days // 7
    if index < 0 or index >= size:
        return None
    return index


def _apply_spread(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    spread: dict[str, SpreadProfile],
    fixed: list[Placement],
) -> list:
    """週の空枠割合へ分け、少ない希望は日を散らし、多い希望は同じ日へ寄せる。"""
    if not spread:
        return []
    grouped: dict[str, list[tuple[cp_model.IntVar, Slot, str]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        grouped.setdefault(lesson.student, []).append((variable, slot, lesson_id))
    fixed_by_student: dict[str, list[Placement]] = {}
    for placement in fixed:
        fixed_by_student.setdefault(placement.lesson.student, []).append(placement)
    terms = []
    extra = 0
    for name, items in grouped.items():
        profile = spread.get(name)
        if profile is None:
            continue
        held = fixed_by_student.get(name, [])
        held_slots = {(item.slot.day, item.slot.period) for item in held}
        week_count = len(profile.week_open)
        already_week = [0] * week_count
        for day, _period in held_slots:
            index = _week_index(day, profile.course_start, week_count)
            if index is not None:
                already_week[index] += 1
        targets = apportion(profile.demand, list(profile.week_open))
        remaining = [max(0, targets[index] - already_week[index]) for index in range(week_count)]
        lesson_count = len({lesson_id for _variable, _slot, lesson_id in items})
        uppers = apportion(lesson_count, remaining)
        by_week: dict[int, list[cp_model.IntVar]] = {}
        by_day: dict[date, list[cp_model.IntVar]] = {}
        for variable, slot, _lesson_id in items:
            by_day.setdefault(slot.day, []).append(variable)
            index = _week_index(slot.day, profile.course_start, week_count)
            if index is not None:
                by_week.setdefault(index, []).append(variable)
        for index, variables in by_week.items():
            extra += 1
            excess = model.new_int_var(0, len(variables), f"s{extra}")
            model.add(sum(variables) - uppers[index] <= excess)
            terms.append(excess * -_WEEK_PENALTY)
        if profile.pack:
            soft_per_day = profile.pack_per_day or 8
        else:
            soft_per_day = 1 if profile.scatter else CLUSTER_PER_DAY
        day_penalty = _PACK_NEW_DAY_PENALTY if profile.pack else _NEW_DAY_PENALTY
        for day, variables in by_day.items():
            already = sum(1 for held_day, _period in held_slots if held_day == day)
            extra += 1
            excess = model.new_int_var(0, len(variables) + already, f"s{extra}")
            model.add(sum(variables) + already - soft_per_day <= excess)
            terms.append(excess * -_STACK_PENALTY)
            if profile.scatter or already:
                continue
            extra += 1
            used = model.new_bool_var(f"s{extra}")
            model.add(sum(variables) >= used)
            model.add(sum(variables) <= len(variables) * used)
            terms.append(used * -day_penalty)
    return terms


def mix_adjacent_subjects(
    placements: list[Placement],
    candidates: dict[str, list[Slot]],
    *,
    online_desks: dict[str, int] | None = None,
    limits: dict[str, StudentLimits] | None = None,
    subjects_only: bool = False,
) -> list[Placement]:
    """同じ生徒の通っている時限で科目の位置を入れ替え、同じ科目の隣を減らす。

    通う日・時限とコマ数は変えない。別の科目どうしは、その連続した時限に並ぶ。
    subjects_only のときは講師や校舎を見ず、科目の割り当てだけを入れ替える。
    """
    current = list(placements)
    allowed = {lesson_id: set(slots) for lesson_id, slots in candidates.items()}
    rules = limits or {}
    desks = online_desks or {}
    for _round in range(500):
        if not _mix_once(current, allowed, rules, desks, subjects_only):
            break
    if not subjects_only:
        for _round in range(500):
            if not _scatter_once(current, allowed, rules, desks):
                break
    return current


def same_subject_pairs(placements: list[Placement]) -> dict[str, int]:
    """生徒ごとに、同じ科目が隣の時限に入っている組の数。"""
    by_student_day: dict[tuple[str, date], list[tuple[Lesson, int]]] = {}
    for item in placements:
        if item.lesson.student and item.lesson.subject:
            by_student_day.setdefault((item.lesson.student, item.slot.day), []).append(
                (item.lesson, item.slot.period)
            )
    totals: dict[str, int] = {}
    for (student, _day), items in by_student_day.items():
        totals[student] = totals.get(student, 0) + _adjacent_subjects(items)
    return totals


def _mix_once(
    current: list[Placement],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
    subjects_only: bool,
) -> bool:
    by_student: dict[str, list[int]] = {}
    by_day: dict[tuple[str, date], list[int]] = {}
    busy: dict[tuple[str, Slot], int] = {}
    for index, item in enumerate(current):
        busy[(item.lesson.teacher, item.slot)] = index
        if not item.lesson.student:
            continue
        by_student.setdefault(item.lesson.student, []).append(index)
        by_day.setdefault((item.lesson.student, item.slot.day), []).append(index)
    for indexes in by_student.values():
        movable = [index for index in indexes if not current[index].lesson.group]
        for left in range(len(movable)):
            for right in range(left + 1, len(movable)):
                if _swap_subjects(
                    current,
                    movable[left],
                    movable[right],
                    by_day,
                    busy,
                    allowed,
                    rules,
                    desks,
                    subjects_only,
                ):
                    return True
    return False


def _swap_subjects(
    current: list[Placement],
    first: int,
    second: int,
    by_day: dict[tuple[str, date], list[int]],
    busy: dict[tuple[str, Slot], int],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
    subjects_only: bool,
) -> bool:
    left = current[first]
    right = current[second]
    if left.lesson.subject == right.lesson.subject or left.lesson.student != right.lesson.student:
        return False
    new_left = right.slot
    new_right = left.slot
    if not subjects_only:
        if new_left not in allowed.get(left.lesson.id, ()) or new_right not in allowed.get(right.lesson.id, ()):
            return False
        if not _teacher_slot_free(busy, left.lesson.teacher, new_left, first, second):
            return False
        if not _teacher_slot_free(busy, right.lesson.teacher, new_right, first, second):
            return False
    overrides = {first: new_left, second: new_right}
    seen: list[date] = []
    for day in (left.slot.day, right.slot.day):
        if day not in seen:
            seen.append(day)
    involved: list[int] = []
    for day in seen:
        involved.extend(by_day[(left.lesson.student, day)])
    before_by_day = {day: [] for day in seen}
    after_by_day = {day: [] for day in seen}
    for index in involved:
        lesson = current[index].lesson
        before_slot = current[index].slot
        after_slot = overrides.get(index, before_slot)
        before_by_day[before_slot.day].append((lesson, before_slot.period))
        after_by_day[after_slot.day].append((lesson, after_slot.period))
    before_days = [before_by_day[day] for day in seen]
    after_days = [after_by_day[day] for day in seen]
    if sum(_adjacent_subjects(items) for items in after_days) >= sum(_adjacent_subjects(items) for items in before_days):
        return False
    if not subjects_only and not _swap_rules_ok(before_days, after_days, rules.get(left.lesson.student)):
        return False
    if not subjects_only and not _desk_swap_ok(current, first, second, new_left, new_right, desks):
        return False
    current[first] = Placement(left.lesson, new_left)
    current[second] = Placement(right.lesson, new_right)
    return True


def _scatter_once(
    current: list[Placement],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
) -> bool:
    """同じ科目の隣を、すでに通う日の空き時限へ1コマ動かして減らす。"""
    by_day: dict[tuple[str, date], list[int]] = {}
    student_at: dict[tuple[str, Slot], int] = {}
    busy: dict[tuple[str, Slot], int] = {}
    for index, item in enumerate(current):
        busy[(item.lesson.teacher, item.slot)] = index
        if not item.lesson.student:
            continue
        student_at[(item.lesson.student, item.slot)] = index
        by_day.setdefault((item.lesson.student, item.slot.day), []).append(index)
    attended_days: dict[str, set[date]] = {}
    for student, day in by_day:
        attended_days.setdefault(student, set()).add(day)
    for (student, _day), indexes in list(by_day.items()):
        rule = rules.get(student)
        for index in indexes:
            if current[index].lesson.group or not _sits_beside_same_subject(current, index, indexes):
                continue
            lesson = current[index].lesson
            fallback: Slot | None = None
            openings = sorted(allowed.get(lesson.id, ()), key=lambda item: (item.day, item.period))
            for slot in openings:
                if slot.day not in attended_days.get(student, ()):
                    continue
                if (student, slot) in student_at:
                    continue
                if not _teacher_slot_free(busy, lesson.teacher, slot, index, index):
                    continue
                if not _move_improves(current, index, slot, by_day, rule, desks):
                    continue
                if _beside_other_subject(current, index, slot, by_day):
                    current[index] = Placement(lesson, slot)
                    return True
                if fallback is None:
                    fallback = slot
            if fallback is not None:
                current[index] = Placement(lesson, fallback)
                return True
    return False


def _beside_other_subject(
    current: list[Placement],
    index: int,
    slot: Slot,
    by_day: dict[tuple[str, date], list[int]],
) -> bool:
    subject = current[index].lesson.subject
    for other in by_day.get((current[index].lesson.student, slot.day), []):
        if other == index:
            continue
        item = current[other]
        if abs(item.slot.period - slot.period) == 1 and item.lesson.subject != subject:
            return True
    return False


def _sits_beside_same_subject(current: list[Placement], index: int, day_indexes: list[int]) -> bool:
    subject = current[index].lesson.subject
    period = current[index].slot.period
    for other in day_indexes:
        item = current[other]
        if other != index and item.lesson.subject == subject and abs(item.slot.period - period) == 1:
            return True
    return False


def _move_improves(
    current: list[Placement],
    index: int,
    slot: Slot,
    by_day: dict[tuple[str, date], list[int]],
    rule: StudentLimits | None,
    desks: dict[str, int],
) -> bool:
    lesson = current[index].lesson
    old = current[index].slot
    if old == slot:
        return False
    days: list[date] = []
    for day in (old.day, slot.day):
        if day not in days:
            days.append(day)
    involved: list[int] = []
    for day in days:
        involved.extend(by_day.get((lesson.student, day), []))
    before_by_day = {day: [] for day in days}
    after_by_day = {day: [] for day in days}
    for item_index in involved:
        item = current[item_index]
        before_slot = item.slot
        after_slot = slot if item_index == index else before_slot
        before_by_day[before_slot.day].append((item.lesson, before_slot.period))
        after_by_day[after_slot.day].append((item.lesson, after_slot.period))
    before_days = [before_by_day[day] for day in days]
    after_days = [after_by_day[day] for day in days]
    if sum(_adjacent_subjects(items) for items in after_days) >= sum(_adjacent_subjects(items) for items in before_days):
        return False
    if not _swap_rules_ok(before_days, after_days, rule):
        return False
    for before, after in zip(before_days, after_days):
        if not _caps_ok(before, after, rule):
            return False
    return _desk_move_ok(current, index, slot, desks)


def _caps_ok(
    before: list[tuple[Lesson, int]],
    after: list[tuple[Lesson, int]],
    rule: StudentLimits | None,
) -> bool:
    if rule is None:
        return True
    before_periods = {period for _lesson, period in before}
    after_periods = {period for _lesson, period in after}
    if rule.max_per_day is not None and len(after_periods) > rule.max_per_day and len(after_periods) > len(before_periods):
        return False
    if rule.max_consecutive is not None:
        new_run = _longest_run(after_periods)
        old_run = _longest_run(before_periods)
        if new_run > rule.max_consecutive and new_run > old_run:
            return False
    new_gap = _widest_gap(after_periods)
    old_gap = _widest_gap(before_periods)
    return new_gap <= rule.max_gap or new_gap <= old_gap


def _desk_move_ok(current: list[Placement], index: int, slot: Slot, desks: dict[str, int]) -> bool:
    if not desks:
        return True
    lesson = current[index].lesson
    if lesson.mode != Mode.ONLINE or lesson.campus not in desks:
        return True
    names = {lesson.teacher}
    for other_index, item in enumerate(current):
        if other_index == index:
            continue
        other = item.lesson
        if other.mode == Mode.ONLINE and other.campus == lesson.campus and item.slot == slot:
            names.add(other.teacher)
    return len(names) <= desks[lesson.campus]


def _teacher_slot_free(
    busy: dict[tuple[str, Slot], int],
    teacher: str,
    slot: Slot,
    first: int,
    second: int,
) -> bool:
    occupant = busy.get((teacher, slot))
    return occupant is None or occupant in (first, second)


def _swap_rules_ok(
    before_days: list[list[tuple[Lesson, int]]],
    after_days: list[list[tuple[Lesson, int]]],
    rule: StudentLimits | None,
) -> bool:
    for before, after in zip(before_days, after_days):
        if not _face_group_still_ok(before, after):
            return False
        if rule is None:
            continue
        for subject in rule.no_self_consecutive:
            before_periods = {period for lesson, period in before if lesson.subject == subject}
            after_periods = {period for lesson, period in after if lesson.subject == subject}
            if _adjacent_count(after_periods) > _adjacent_count(before_periods):
                return False
        if not rule.allow_mixed_mode_day and _mixed_modes(after) and not _mixed_modes(before):
            return False
        if not rule.allow_campus_move and _face_campuses(after) > max(1, _face_campuses(before)):
            return False
    return True


def _mixed_modes(items: list[tuple[Lesson, int]]) -> bool:
    face = any(lesson.mode == Mode.FACE and not lesson.group for lesson, _period in items)
    online = any(lesson.mode == Mode.ONLINE and not lesson.group for lesson, _period in items)
    return face and online


def _face_campuses(items: list[tuple[Lesson, int]]) -> int:
    return len(
        {
            lesson.campus
            for lesson, _period in items
            if lesson.mode == Mode.FACE and not lesson.group and lesson.campus
        }
    )


def _adjacent_subjects(items: list[tuple[Lesson, int]]) -> int:
    by_subject: dict[str, set[int]] = {}
    for lesson, period in items:
        if lesson.subject:
            by_subject.setdefault(lesson.subject, set()).add(period)
    return sum(_adjacent_count(periods) for periods in by_subject.values())


def _face_group_still_ok(before: list[tuple[Lesson, int]], after: list[tuple[Lesson, int]]) -> bool:
    def touches(items: list[tuple[Lesson, int]]) -> int:
        face = {period for lesson, period in items if lesson.mode == Mode.FACE and not lesson.group}
        groups = {period for lesson, period in items if lesson.group}
        return _face_beside_group(face, groups)

    return touches(after) <= touches(before)


def _teacher_can_take(current: list[Placement], teacher: str, slot: Slot, leaving: set[int]) -> bool:
    for index, item in enumerate(current):
        if index in leaving:
            continue
        if item.lesson.teacher == teacher and item.slot == slot:
            return False
    return True


def _desk_swap_ok(
    current: list[Placement],
    first: int,
    second: int,
    new_left: Slot,
    new_right: Slot,
    desks: dict[str, int],
) -> bool:
    if not desks:
        return True
    moved = {first: new_left, second: new_right}
    touched = {current[first].slot, current[second].slot, new_left, new_right}
    held: dict[tuple[str, Slot], set[str]] = {}
    for index, item in enumerate(current):
        lesson = item.lesson
        if lesson.mode != Mode.ONLINE or lesson.campus not in desks:
            continue
        slot = moved.get(index, item.slot)
        if slot not in touched:
            continue
        held.setdefault((lesson.campus, slot), set()).add(lesson.teacher)
    return all(len(names) <= desks[campus] for (campus, _slot), names in held.items())


def _apply_ng_rules(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    rules: NgRules,
    teachers: dict[str, Teacher],
) -> None:
    """対面の顔合わせNGと、二人きり対面NG（同時限の他対面／在籍社員）。"""
    if not rules.alone_pairs and not rules.meet_pairs:
        return
    employees = employee_names(teachers)
    face_vars: dict[tuple[str, str, Slot], list] = {}
    alone_vars: dict[tuple[str, str, Slot], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.mode != Mode.FACE:
            continue
        face_vars.setdefault((lesson.campus, lesson.teacher, slot), []).append(variable)
        if is_alone_pair(rules, lesson.teacher, lesson.student):
            alone_vars.setdefault((lesson.campus, lesson.teacher, slot), []).append(variable)
    fixed_face: dict[tuple[str, str, Slot], set[str]] = {}
    fixed_employee_periods: dict[tuple[str, str, date], set[int]] = {}
    for item in fixed:
        if item.lesson.mode != Mode.FACE:
            continue
        key = (item.lesson.campus, item.slot)
        fixed_face.setdefault((item.lesson.campus, item.lesson.teacher, item.slot), set()).add(
            item.lesson.teacher
        )
        if item.lesson.teacher in employees:
            fixed_employee_periods.setdefault(
                (item.lesson.teacher, item.lesson.campus, item.slot.day), set()
            ).add(item.slot.period)

    # 顔合わせNG: 同じ校舎・時限の対面を同時に置かない
    meet_groups: dict[tuple[str, Slot, frozenset[str]], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.mode != Mode.FACE or not lesson.student:
            continue
        for pair in rules.meet_pairs:
            if lesson.student not in pair:
                continue
            meet_groups.setdefault((lesson.campus, slot, pair), []).append(variable)
    for (campus, slot, pair), variables in meet_groups.items():
        already = 0
        for item in fixed:
            if item.lesson.mode != Mode.FACE:
                continue
            if item.lesson.campus != campus or item.slot != slot:
                continue
            if item.lesson.student in pair:
                already += 1
        if already >= 2:
            for variable in variables:
                model.add(variable == 0)
            continue
        if already == 1:
            model.add(sum(variables) == 0)
        elif len(variables) > 1:
            model.add(sum(variables) <= 1)

    # 二人きり対面NG: 置いたら同校舎同時限に他の対面か在籍社員が要る
    for (campus, teacher, slot), variables in alone_vars.items():
        chaperones = []
        for (other_campus, other_teacher, other_slot), other_vars in face_vars.items():
            if other_campus != campus or other_slot != slot or other_teacher == teacher:
                continue
            chaperones.extend(other_vars)
        for item in fixed:
            if item.lesson.mode != Mode.FACE:
                continue
            if item.lesson.campus != campus or item.slot != slot:
                continue
            if item.lesson.teacher != teacher:
                chaperones.append(1)
                break
        for employee in employees:
            if employee == teacher:
                continue
            present = expanded_presence(
                fixed_employee_periods.get((employee, campus, slot.day), set())
            )
            if slot.period in present:
                chaperones.append(1)
                break
        # 同じ求解内の社員対面も在籍に数える（空きを含む幅は固定分のみ）
        for (other_campus, other_teacher, other_slot), other_vars in face_vars.items():
            if other_teacher not in employees or other_teacher == teacher:
                continue
            if other_campus != campus or other_slot.day != slot.day:
                continue
            if other_slot.period == slot.period:
                chaperones.extend(other_vars)
        if not chaperones:
            # 後段の常勤配置で付き添える余地を残す
            continue
        for variable in variables:
            model.add(sum(chaperones) >= 1).only_enforce_if(variable)


def _apply_teacher_between_gaps(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    teachers: dict[str, Teacher],
    fixed: list[Placement],
) -> None:
    """非常勤の待機可能間コマ。授業と授業のあいだの空き上限を超える並びを禁じる。"""
    if not teachers:
        return
    grouped: dict[str, list[tuple[cp_model.IntVar, Lesson, Slot]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        teacher = teachers.get(lesson.teacher)
        if teacher is None or teacher.max_gap_between is None:
            continue
        grouped.setdefault(lesson.teacher, []).append((variable, lesson, slot))
    fixed_by_teacher: dict[str, list[Placement]] = {}
    for placement in fixed:
        teacher = teachers.get(placement.lesson.teacher)
        if teacher is None or teacher.max_gap_between is None:
            continue
        fixed_by_teacher.setdefault(placement.lesson.teacher, []).append(placement)
    for name in set(grouped) | set(fixed_by_teacher):
        teacher = teachers[name]
        assert teacher.max_gap_between is not None
        items = grouped.get(name, [])
        held = fixed_by_teacher.get(name, [])
        days = {slot.day for _, _, slot in items} | {item.slot.day for item in held}
        _limit_lesson_gaps(model, items, held, days, teacher.max_gap_between)


def _apply_teacher_gaps(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    *,
    free_holes: int = 1,
    weight: int = _GAP_PENALTY,
) -> list:
    """同じ講師の日で、free_holes を超える空きだけを減らす。weight が 0 なら見ない。"""
    if weight <= 0:
        return []
    by_day: dict[tuple[str, date], dict[int, list]] = {}
    for (lesson_id, slot), variable in chosen.items():
        teacher = lesson_by_id[lesson_id].teacher
        by_day.setdefault((teacher, slot.day), {}).setdefault(slot.period, []).append(variable)
    if not by_day:
        return []
    teachers = {teacher for teacher, _day in by_day}
    fixed_periods: dict[tuple[str, date], set[int]] = {}
    for item in fixed:
        if item.lesson.teacher not in teachers:
            continue
        fixed_periods.setdefault((item.lesson.teacher, item.slot.day), set()).add(item.slot.period)
    terms = []
    extra = 0
    for key in set(by_day) | set(fixed_periods):
        period_vars = by_day.get(key, {})
        held = fixed_periods.get(key, set())
        possible = set(period_vars) | held
        if len(possible) <= 1:
            continue
        earliest_period = min(possible)
        latest_period = max(possible)
        extra += 1
        earliest = model.new_int_var(earliest_period, latest_period, f"g{extra}")
        extra += 1
        latest = model.new_int_var(earliest_period, latest_period, f"g{extra}")
        flags = []
        for period in held:
            model.add(earliest <= period)
            model.add(latest >= period)
        for period, variables in period_vars.items():
            extra += 1
            flag = model.new_bool_var(f"g{extra}")
            model.add_max_equality(flag, variables)
            flags.append(flag)
            model.add(earliest <= period).only_enforce_if(flag)
            model.add(latest >= period).only_enforce_if(flag)
        extra += 1
        holes = model.new_int_var(0, latest_period - earliest_period, f"g{extra}")
        occupied = len(held) + sum(flags)
        if held:
            model.add(holes >= latest - earliest + 1 - occupied)
        else:
            extra += 1
            active = model.new_bool_var(f"g{extra}")
            model.add_max_equality(active, flags)
            model.add(holes == 0).only_enforce_if(active.Not())
            model.add(holes >= latest - earliest + 1 - occupied).only_enforce_if(active)
        extra += 1
        charged = model.new_int_var(0, latest_period - earliest_period, f"g{extra}")
        model.add(charged >= holes - free_holes)
        terms.append(charged * -weight)
    return terms


def _apply_online_desks(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    desks: dict[str, int],
) -> None:
    """同じ校舎・同じ時限のオンラインは、概要の最大OL卓数まで。"""
    if not desks:
        return
    held: dict[tuple[str, Slot], set[str]] = {}
    for item in fixed:
        if item.lesson.mode != Mode.ONLINE or item.lesson.campus not in desks:
            continue
        held.setdefault((item.lesson.campus, item.slot), set()).add(item.lesson.teacher)
    grouped: dict[tuple[str, Slot], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.mode != Mode.ONLINE or lesson.campus not in desks:
            continue
        grouped.setdefault((lesson.campus, slot), []).append(variable)
    for key, variables in grouped.items():
        _forbid_or_limit(model, variables, len(held.get(key, ())), desks[key[0]])


def _enforce_scatter(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    spread: dict[str, SpreadProfile],
    fixed: list[Placement],
) -> None:
    """希望が少なく空枠に余裕がある生徒は、最初の配置では1日1コマにする。"""
    if not spread:
        return
    grouped: dict[str, list[tuple[cp_model.IntVar, Slot]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        profile = spread.get(lesson_by_id[lesson_id].student)
        if profile is None or not profile.scatter:
            continue
        grouped.setdefault(lesson_by_id[lesson_id].student, []).append((variable, slot))
    held_days: dict[str, dict[date, set[int]]] = {}
    for placement in fixed:
        profile = spread.get(placement.lesson.student)
        if profile is None or not profile.scatter:
            continue
        held_days.setdefault(placement.lesson.student, {}).setdefault(placement.slot.day, set()).add(
            placement.slot.period
        )
    for name in set(grouped) | set(held_days):
        items = grouped.get(name, [])
        occupied = held_days.get(name, {})
        days = {slot.day for _, slot in items} | set(occupied)
        for day in days:
            variables = [variable for variable, slot in items if slot.day == day]
            _forbid_or_limit(model, variables, len(occupied.get(day, ())), 1)


def _can_relax(student: str, limits: dict[str, StudentLimits], spread: dict[str, SpreadProfile]) -> bool:
    profile = spread.get(student)
    if profile is not None and profile.scatter:
        return True
    rule = limits.get(student)
    if rule is None:
        return False
    if rule.max_per_day is not None and not rule.daily_hard:
        return True
    return rule.max_consecutive is not None and not rule.consecutive_hard


def solve(
    lessons: list[Lesson],
    candidates: dict[str, list[Slot]],
    *,
    time_limit_seconds: float = 10,
    seed: int = 1,
    limits: dict[str, StudentLimits] | None = None,
    fixed: list[Placement] | None = None,
    spread: dict[str, SpreadProfile] | None = None,
    online_desks: dict[str, int] | None = None,
    teachers: dict[str, Teacher] | None = None,
    ng: NgRules | None = None,
    relax: bool = False,
    gap_free_holes: int = 1,
    gap_weight: int = _GAP_PENALTY,
) -> SolveResult:
    model = cp_model.CpModel()
    chosen: dict[tuple[str, Slot], cp_model.IntVar] = {}
    var_index = 0
    rule_of = limits or {}
    fixed_list = fixed or []
    occupied_students = {(item.lesson.student, item.slot) for item in fixed_list}
    occupied_teachers = {(item.lesson.teacher, item.slot) for item in fixed_list}
    for lesson in lessons:
        variables = []
        slots = list(candidates.get(lesson.id, []))
        rule = rule_of.get(lesson.student)
        if rule is not None and rule.deadline is not None and rule.deadline_required:
            slots = [slot for slot in slots if slot.day <= rule.deadline]
        for slot in slots:
            if (lesson.student, slot) in occupied_students or (lesson.teacher, slot) in occupied_teachers:
                continue
            variable = model.new_bool_var(f"v{var_index}")
            var_index += 1
            chosen[lesson.id, slot] = variable
            variables.append(variable)
        if variables:
            model.add(sum(variables) <= 1)

    by_student: dict[tuple[str, Slot], list[cp_model.IntVar]] = {}
    by_teacher: dict[tuple[str, Slot], list[cp_model.IntVar]] = {}
    lesson_by_id = {lesson.id: lesson for lesson in lessons}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        by_student.setdefault((lesson.student, slot), []).append(variable)
        by_teacher.setdefault((lesson.teacher, slot), []).append(variable)
    for group in (*by_student.values(), *by_teacher.values()):
        if len(group) > 1:
            model.add(sum(group) <= 1)

    teacher_of = teachers or {}
    ng_rules = ng or NgRules()
    _apply_student_limits(model, chosen, lesson_by_id, rule_of, fixed_list, relax=relax)
    _apply_must_placements(model, chosen, lesson_by_id, rule_of, fixed_list)
    _apply_teacher_between_gaps(model, chosen, lesson_by_id, teacher_of, fixed_list)
    _apply_ng_rules(model, chosen, lesson_by_id, fixed_list, ng_rules, teacher_of)
    _apply_online_desks(model, chosen, lesson_by_id, fixed_list, online_desks or {})
    if not relax:
        _enforce_scatter(model, chosen, lesson_by_id, spread or {}, fixed_list)

    if chosen:
        objective = []
        for (lesson_id, slot), variable in chosen.items():
            weight = 100
            lesson = lesson_by_id[lesson_id]
            rule = rule_of.get(lesson.student)
            if (
                rule is not None
                and rule.deadline is not None
                and not rule.deadline_required
                and slot.day <= rule.deadline
            ):
                weight += _DEADLINE_BONUS
            if rule is not None:
                if rule.preferred_weekdays and slot.day.weekday() in rule.preferred_weekdays:
                    weight += _PREFER_DAY_BONUS
                if rule.preferred_periods and slot.period in rule.preferred_periods:
                    weight += _PREFER_PERIOD_BONUS
            teacher = teacher_of.get(lesson.teacher)
            if (
                teacher is not None
                and teacher.preferred_periods
                and slot.period in teacher.preferred_periods
            ):
                weight += _PREFER_PERIOD_BONUS
            objective.append(variable * weight)
        objective.extend(_apply_spread(model, chosen, lesson_by_id, spread or {}, fixed_list))
        objective.extend(
            _window_soft_terms(model, chosen, lesson_by_id, rule_of, fixed_list)
        )
        objective.extend(
            _must_soft_terms(model, chosen, lesson_by_id, rule_of, fixed_list)
        )
        objective.extend(
            _apply_teacher_gaps(
                model,
                chosen,
                lesson_by_id,
                fixed_list,
                free_holes=gap_free_holes,
                weight=gap_weight,
            )
        )
        model.maximize(sum(objective))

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

    placements: list[Placement] = []
    placed_ids: set[str] = set()
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for (lesson_id, slot), variable in chosen.items():
            if solver.value(variable) == 1:
                placements.append(Placement(lesson_by_id[lesson_id], slot))
                placed_ids.add(lesson_id)
    placements.sort(key=lambda item: (item.slot.day, item.slot.period, item.lesson.student))
    unplaced = [lesson for lesson in lessons if lesson.id not in placed_ids]
    if not relax and unplaced:
        retry = [lesson for lesson in unplaced if _can_relax(lesson.student, rule_of, spread or {})]
        if retry:
            second = solve(
                retry,
                candidates,
                time_limit_seconds=min(5.0, time_limit_seconds),
                seed=seed,
                limits=limits,
                fixed=[*fixed_list, *placements],
                spread=spread,
                online_desks=online_desks,
                teachers=teachers,
                ng=ng,
                relax=True,
                gap_free_holes=gap_free_holes,
                gap_weight=gap_weight,
            )
            placements = sorted(
                [*placements, *second.placements],
                key=lambda item: (item.slot.day, item.slot.period, item.lesson.student),
            )
            placed_ids.update(item.lesson.id for item in second.placements)
            unplaced = [lesson for lesson in lessons if lesson.id not in placed_ids]
            if second.placed_count:
                status_name = second.status_name
    return SolveResult(
        placements=placements,
        unplaced=unplaced,
        status_name=status_name,
        placed_count=len(placements),
    )


def _longest_run(periods: set[int]) -> int:
    best = 0
    current = 0
    for period in range(1, 9):
        if period in periods:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def _adjacent_count(periods: set[int]) -> int:
    return sum(1 for period in periods if period + 1 in periods)


def _face_beside_group(face: set[int], groups: set[int]) -> int:
    return sum(1 for period in face if period - 1 in groups or period + 1 in groups)


def _day_shape_ok(
    old: list[tuple[Lesson, int]],
    new: list[tuple[Lesson, int]],
    rule: StudentLimits | None,
) -> bool:
    old_run = _longest_run({period for _, period in old})
    new_run = _longest_run({period for _, period in new})
    cap = rule.max_consecutive if rule is not None else None
    if new_run > old_run and (cap is None or new_run > cap):
        return False
    if rule is not None:
        old_gap = _widest_gap({period for _lesson, period in old})
        new_gap = _widest_gap({period for _lesson, period in new})
        if new_gap > rule.max_gap and new_gap > old_gap:
            return False
    subjects = {lesson.subject for lesson, _period in old} | {lesson.subject for lesson, _period in new}
    for subject in subjects:
        if not subject:
            continue
        before = {period for lesson, period in old if lesson.subject == subject}
        after = {period for lesson, period in new if lesson.subject == subject}
        if _adjacent_count(after) > _adjacent_count(before):
            return False
    old_face = {period for lesson, period in old if lesson.mode == Mode.FACE and not lesson.group}
    new_face = {period for lesson, period in new if lesson.mode == Mode.FACE and not lesson.group}
    old_group = {period for lesson, period in old if lesson.group}
    new_group = {period for lesson, period in new if lesson.group}
    return _face_beside_group(new_face, new_group) <= _face_beside_group(old_face, old_group)


def close_excess_gaps(
    placements: list[Placement],
    candidates: dict[str, list[Slot]],
    *,
    online_desks: dict[str, int] | None = None,
    limits: dict[str, StudentLimits] | None = None,
) -> list[Placement]:
    """同じ日の授業を寄せ、空きコマ上限を超える間を減らす。授業は落とさない。"""
    current = list(placements)
    allowed = {lesson_id: set(slots) for lesson_id, slots in candidates.items()}
    rules = limits or {}
    desks = online_desks or {}
    for _round in range(500):
        if not _close_once(current, allowed, rules, desks):
            break
    return current


def _close_once(
    current: list[Placement],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
) -> bool:
    by_day: dict[tuple[str, date], list[int]] = {}
    student_at: dict[tuple[str, Slot], int] = {}
    busy: dict[tuple[str, Slot], int] = {}
    for index, item in enumerate(current):
        busy[(item.lesson.teacher, item.slot)] = index
        if not item.lesson.student:
            continue
        student_at[(item.lesson.student, item.slot)] = index
        by_day.setdefault((item.lesson.student, item.slot.day), []).append(index)
    for (student, day), indexes in list(by_day.items()):
        rule = rules.get(student)
        if rule is None:
            continue
        periods = {current[index].slot.period for index in indexes}
        if _widest_gap(periods) <= rule.max_gap:
            continue
        for index in indexes:
            if current[index].lesson.group:
                continue
            lesson = current[index].lesson
            openings = sorted(
                (slot for slot in allowed.get(lesson.id, ()) if slot.day == day),
                key=lambda item: item.period,
            )
            for slot in openings:
                if slot == current[index].slot or (student, slot) in student_at:
                    continue
                if not _teacher_slot_free(busy, lesson.teacher, slot, index, index):
                    continue
                if not _gap_shrinks(current, index, slot, by_day, rule, desks):
                    continue
                current[index] = Placement(lesson, slot)
                return True
    return False


def _gap_shrinks(
    current: list[Placement],
    index: int,
    slot: Slot,
    by_day: dict[tuple[str, date], list[int]],
    rule: StudentLimits,
    desks: dict[str, int],
) -> bool:
    lesson = current[index].lesson
    indexes = by_day[(lesson.student, current[index].slot.day)]
    before = [(current[item].lesson, current[item].slot.period) for item in indexes]
    after = [
        (current[item].lesson, slot.period if item == index else current[item].slot.period) for item in indexes
    ]
    before_periods = {period for _item, period in before}
    after_periods = {period for _item, period in after}
    if _widest_gap(after_periods) >= _widest_gap(before_periods):
        return False
    if not _swap_rules_ok([before], [after], rule):
        return False
    if not _caps_ok(before, after, rule):
        return False
    return _desk_move_ok(current, index, slot, desks)


def scatter_leftover_subjects(
    placements: list[Placement],
    candidates: dict[str, list[Slot]],
    *,
    spread: dict[str, SpreadProfile] | None = None,
    online_desks: dict[str, int] | None = None,
    limits: dict[str, StudentLimits] | None = None,
) -> list[Placement]:
    """散らさない生徒の余りを、別科目のペア、別の日、同じ日の順で置く。授業は落とさない。"""
    current = list(placements)
    if not spread:
        return current
    allowed = {lesson_id: set(slots) for lesson_id, slots in candidates.items()}
    rules = limits or {}
    desks = online_desks or {}
    for _round in range(500):
        if not _scatter_leftover_once(current, allowed, rules, desks, spread):
            break
    return current


def _subject_surplus(items: list[tuple[Lesson, int]]) -> int:
    counts: dict[str, int] = {}
    for lesson, _period in items:
        if lesson.subject:
            counts[lesson.subject] = counts.get(lesson.subject, 0) + 1
    return sum(count - 1 for count in counts.values())


def _scatter_leftover_once(
    current: list[Placement],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
    spread: dict[str, SpreadProfile],
) -> bool:
    by_day: dict[tuple[str, date], list[int]] = {}
    student_at: dict[tuple[str, Slot], int] = {}
    busy: dict[tuple[str, Slot], int] = {}
    for index, item in enumerate(current):
        busy[(item.lesson.teacher, item.slot)] = index
        if not item.lesson.student:
            continue
        student_at[(item.lesson.student, item.slot)] = index
        by_day.setdefault((item.lesson.student, item.slot.day), []).append(index)
    if _swap_surplus_once(current, by_day, busy, allowed, rules, desks, spread):
        return True
    return _move_surplus_once(current, by_day, student_at, busy, allowed, rules, desks, spread)


def _keeps_cluster(spread: dict[str, SpreadProfile], student: str) -> bool:
    profile = spread.get(student)
    return profile is not None and not profile.scatter and not profile.pack


def _swap_surplus_once(
    current: list[Placement],
    by_day: dict[tuple[str, date], list[int]],
    busy: dict[tuple[str, Slot], int],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
    spread: dict[str, SpreadProfile],
) -> bool:
    grouped: dict[str, list[int]] = {}
    for (student, _day), indexes in by_day.items():
        if _keeps_cluster(spread, student):
            grouped.setdefault(student, []).extend(indexes)
    for indexes in grouped.values():
        surplus = [
            index
            for index in indexes
            if not current[index].lesson.group and _lesson_is_surplus(current, by_day, index)
        ]
        for origin in surplus:
            for other in indexes:
                if other == origin or current[other].lesson.group:
                    continue
                if current[origin].slot.day == current[other].slot.day:
                    continue
                if current[origin].lesson.subject == current[other].lesson.subject:
                    continue
                if _commit_surplus_swap(current, origin, other, by_day, busy, allowed, rules, desks):
                    return True
    return False


def _lesson_is_surplus(
    current: list[Placement],
    by_day: dict[tuple[str, date], list[int]],
    index: int,
) -> bool:
    lesson = current[index].lesson
    day_items = [
        (current[item].lesson, current[item].slot.period)
        for item in by_day[(lesson.student, current[index].slot.day)]
    ]
    count = sum(1 for item, _period in day_items if item.subject == lesson.subject)
    return count >= 2


def _commit_surplus_swap(
    current: list[Placement],
    first: int,
    second: int,
    by_day: dict[tuple[str, date], list[int]],
    busy: dict[tuple[str, Slot], int],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
) -> bool:
    left = current[first]
    right = current[second]
    new_left = right.slot
    new_right = left.slot
    if new_left not in allowed.get(left.lesson.id, ()) or new_right not in allowed.get(right.lesson.id, ()):
        return False
    if not _teacher_slot_free(busy, left.lesson.teacher, new_left, first, second):
        return False
    if not _teacher_slot_free(busy, right.lesson.teacher, new_right, first, second):
        return False
    if not _surplus_decreases(current, {first: new_left, second: new_right}, by_day, rules, desks):
        return False
    current[first] = Placement(left.lesson, new_left)
    current[second] = Placement(right.lesson, new_right)
    return True


def _move_surplus_once(
    current: list[Placement],
    by_day: dict[tuple[str, date], list[int]],
    student_at: dict[tuple[str, Slot], int],
    busy: dict[tuple[str, Slot], int],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
    spread: dict[str, SpreadProfile],
) -> bool:
    grouped: dict[str, list[int]] = {}
    for (student, _day), indexes in by_day.items():
        if _keeps_cluster(spread, student):
            grouped.setdefault(student, []).extend(indexes)
    best: tuple[tuple[int, int, int, int], int, Slot] | None = None
    for indexes in grouped.values():
        surplus = [
            index
            for index in indexes
            if not current[index].lesson.group and _lesson_is_surplus(current, by_day, index)
        ]
        for index in surplus:
            choice = _best_surplus_day(current, index, by_day, student_at, busy, allowed, rules, desks)
            if choice is None:
                continue
            rank, slot = choice
            if best is None or rank < best[0]:
                best = (rank, index, slot)
    if best is None:
        return False
    _rank, index, slot = best
    current[index] = Placement(current[index].lesson, slot)
    return True


def _best_surplus_day(
    current: list[Placement],
    index: int,
    by_day: dict[tuple[str, date], list[int]],
    student_at: dict[tuple[str, Slot], int],
    busy: dict[tuple[str, Slot], int],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
) -> tuple[tuple[int, int, int, int], Slot] | None:
    lesson = current[index].lesson
    best: tuple[tuple[int, int, int, int], Slot] | None = None
    for slot in allowed.get(lesson.id, ()):
        if slot.day == current[index].slot.day or (lesson.student, slot) in student_at:
            continue
        if not _teacher_slot_free(busy, lesson.teacher, slot, index, index):
            continue
        dest = by_day.get((lesson.student, slot.day), [])
        dest_items = [(current[item].lesson, current[item].slot.period) for item in dest]
        if any(item.subject == lesson.subject for item, _period in dest_items):
            continue
        if not _surplus_decreases(current, {index: slot}, by_day, rules, desks):
            continue
        beside = any(
            abs(period - slot.period) == 1 and item.subject != lesson.subject for item, period in dest_items
        )
        rank = (0 if dest_items else 1, 0 if beside else 1, slot.day.toordinal(), slot.period)
        if best is None or rank < best[0]:
            best = (rank, slot)
    return best


def _surplus_decreases(
    current: list[Placement],
    overrides: dict[int, Slot],
    by_day: dict[tuple[str, date], list[int]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
) -> bool:
    sample = current[next(iter(overrides))]
    student = sample.lesson.student
    days: list[date] = []
    for index, slot in overrides.items():
        for day in (current[index].slot.day, slot.day):
            if day not in days:
                days.append(day)
    involved: list[int] = []
    for day in days:
        involved.extend(by_day.get((student, day), []))
    before_by_day = {day: [] for day in days}
    after_by_day = {day: [] for day in days}
    for index in involved:
        lesson = current[index].lesson
        before_slot = current[index].slot
        after_slot = overrides.get(index, before_slot)
        before_by_day[before_slot.day].append((lesson, before_slot.period))
        after_by_day[after_slot.day].append((lesson, after_slot.period))
    for index, slot in overrides.items():
        if index not in involved:
            after_by_day[slot.day].append((current[index].lesson, slot.period))
    before_days = [before_by_day[day] for day in days]
    after_days = [after_by_day[day] for day in days]
    if sum(_subject_surplus(items) for items in after_days) >= sum(_subject_surplus(items) for items in before_days):
        return False
    rule = rules.get(student)
    for before, after in zip(before_days, after_days):
        if before and not _day_shape_ok(before, after, rule):
            return False
        if not _caps_ok(before, after, rule):
            return False
    if not _swap_rules_ok(before_days, after_days, rule):
        return False
    if len(overrides) == 1:
        index, slot = next(iter(overrides.items()))
        return _desk_move_ok(current, index, slot, desks)
    first, second = list(overrides)
    return _desk_swap_ok(current, first, second, overrides[first], overrides[second], desks)


def slots_open_for(
    lesson: Lesson,
    student: Student | None,
    teacher: Teacher | None,
    holidays: set[date],
    horizon: list[Slot],
    blocked: set[Slot] | None,
) -> list[Slot]:
    """配置済みコマをずらしてよい時限。非常勤は出勤希望、常勤は公休と集団以外。"""
    if student is None or teacher is None:
        return []
    if teacher.role == Role.PART_TIME:
        availability = teacher.availability or {}
    else:
        availability = {slot: 1 for slot in horizon if slot.day not in holidays}
    return feasible_slots(lesson, student, availability, horizon, blocked)


def _student_wait(periods: set[int]) -> tuple[int, int]:
    """いちばん長い待機と、その日の待機の合計。"""
    if len(periods) < 2:
        return (0, 0)
    ordered = sorted(periods)
    gaps = [right - left - 1 for left, right in zip(ordered, ordered[1:])]
    return (max(gaps), sum(gaps))


def _presence(periods: set[int]) -> int:
    if not periods:
        return 0
    return max(periods) - min(periods) + 1


def _long_excess(periods: set[int]) -> int:
    """7コマ以上の日が、6コマの待機からどれだけはみ出しているか。"""
    return max(0, _presence(periods) - 6) + max(0, len(periods) - 6)


def pull_teacher_holes(
    placements: list[Placement],
    candidates: dict[str, list[Slot]],
    *,
    busy_teachers: set[str] | None = None,
    online_desks: dict[str, int] | None = None,
    limits: dict[str, StudentLimits] | None = None,
) -> list[Placement]:
    """7コマ以上の日を減らす。広い空きには他の日から移し、6コマ以内の1コマ空きは潰さない。授業は落とさない。"""
    current = list(placements)
    if not current:
        return current
    allowed = {lesson_id: set(slots) for lesson_id, slots in candidates.items()}
    desks = online_desks or {}
    rules = limits or {}
    busy = busy_teachers or set()
    sinks: set[tuple[str, date]] = set()
    for _round in range(max(1, len(current)) * 2):
        choice = _best_hole_pull(current, allowed, rules, desks, busy, sinks)
        if choice is None:
            break
        index, slot = choice
        current[index] = Placement(current[index].lesson, slot)
    return current


def _best_hole_pull(
    current: list[Placement],
    allowed: dict[str, set[Slot]],
    rules: dict[str, StudentLimits],
    desks: dict[str, int],
    busy: set[str],
    sinks: set[tuple[str, date]],
) -> tuple[int, Slot] | None:
    by_teacher: dict[tuple[str, date], list[int]] = {}
    by_student: dict[tuple[str, date], list[int]] = {}
    for index, item in enumerate(current):
        by_teacher.setdefault((item.lesson.teacher, item.slot.day), []).append(index)
        if item.lesson.student:
            by_student.setdefault((item.lesson.student, item.slot.day), []).append(index)
    periods_of = {
        key: {current[index].slot.period for index in indexes}
        for key, indexes in by_teacher.items()
    }
    for key, periods in periods_of.items():
        if _presence(periods) <= 6 and _widest_gap(periods) >= 2:
            sinks.add(key)
    excess_of = {teacher: 0 for teacher, _day in periods_of}
    for (teacher, _day), periods in periods_of.items():
        excess_of[teacher] += _long_excess(periods)
    best: tuple[tuple, int, Slot] | None = None
    for (teacher, day), indexes in by_teacher.items():
        if excess_of[teacher] == 0:
            continue
        source_periods = periods_of[(teacher, day)]
        if _long_excess(source_periods) == 0:
            continue
        for index in indexes:
            if current[index].lesson.group:
                continue
            lesson = current[index].lesson
            openings = _pull_openings(
                teacher, day, source_periods, periods_of, sinks,
            )
            for slot in openings:
                if slot not in allowed.get(lesson.id, ()):
                    continue
                if not _pull_slot_free(current, index, slot, by_student):
                    continue
                if not _student_days_ok(current, index, slot, by_student, rules, teacher in busy):
                    continue
                if not _desk_move_ok(current, index, slot, desks):
                    continue
                after_source, after_dest = _periods_after_move(source_periods, periods_of, day, slot, index, current)
                removed = _long_excess(source_periods)
                added = _long_excess(after_source)
                if slot.day != day:
                    removed += _long_excess(periods_of[(teacher, slot.day)])
                    added += _long_excess(after_dest)
                if added >= removed:
                    continue
                total_after = excess_of[teacher] - removed + added
                wait_wide, wait_total = _moved_wait(current, index, slot, by_student)
                end_after = max(after_source) if after_source else 0
                tail = (slot.day.toordinal(), slot.period)
                if teacher in busy:
                    rank = (0, total_after, -end_after, wait_wide, wait_total, *tail)
                else:
                    rank = (1, wait_wide, wait_total, total_after, -end_after, *tail)
                if best is None or rank < best[0]:
                    best = (rank, index, slot)
    if best is None:
        return None
    _rank, index, slot = best
    return index, slot


def _pull_openings(
    teacher: str,
    day: date,
    source_periods: set[int],
    periods_of: dict[tuple[str, date], set[int]],
    sinks: set[tuple[str, date]],
) -> list[Slot]:
    """同じ日の端を穴へ戻す枠と、空きが2コマ以上続く日の穴。"""
    openings: list[Slot] = []
    if _long_excess(source_periods) > 0 and len(source_periods) >= 2:
        earliest, latest = min(source_periods), max(source_periods)
        for period in range(earliest + 1, latest):
            if period not in source_periods:
                openings.append(Slot(day, period))
    for (other_teacher, other_day), periods in periods_of.items():
        if other_teacher != teacher or other_day == day or (other_teacher, other_day) not in sinks:
            continue
        if len(periods) < 2:
            continue
        earliest, latest = min(periods), max(periods)
        for period in range(earliest + 1, latest):
            if period not in periods:
                openings.append(Slot(other_day, period))
    return openings


def _periods_after_move(
    source_periods: set[int],
    periods_of: dict[tuple[str, date], set[int]],
    day: date,
    slot: Slot,
    index: int,
    current: list[Placement],
) -> tuple[set[int], set[int]]:
    source = set(source_periods)
    source.remove(current[index].slot.period)
    if slot.day == day:
        source.add(slot.period)
        return source, source
    dest = set(periods_of[(current[index].lesson.teacher, slot.day)])
    dest.add(slot.period)
    return source, dest


def _pull_slot_free(
    current: list[Placement],
    index: int,
    slot: Slot,
    by_student: dict[tuple[str, date], list[int]],
) -> bool:
    lesson = current[index].lesson
    if lesson.student and any(
        current[other].slot == slot
        for other in by_student.get((lesson.student, slot.day), [])
        if other != index
    ):
        return False
    if not _teacher_can_take(current, lesson.teacher, slot, {index}):
        return False
    return _adjacent_campus_ok(current, index, slot)


def _student_days_ok(
    current: list[Placement],
    index: int,
    slot: Slot,
    by_student: dict[tuple[str, date], list[int]],
    rules: dict[str, StudentLimits],
    busy: bool,
) -> bool:
    lesson = current[index].lesson
    if not lesson.student:
        return True
    rule = rules.get(lesson.student)
    days = [current[index].slot.day]
    if slot.day not in days:
        days.append(slot.day)
    for day in days:
        indexes = list(by_student.get((lesson.student, day), []))
        before = [(current[item].lesson, current[item].slot.period) for item in indexes]
        after = []
        for item in indexes:
            if item == index:
                continue
            after.append((current[item].lesson, current[item].slot.period))
        if slot.day == day:
            after.append((lesson, slot.period))
        if not _pull_family_ok(before, after, rule, busy):
            return False
    return True


def _moved_wait(
    current: list[Placement],
    index: int,
    slot: Slot,
    by_student: dict[tuple[str, date], list[int]],
) -> tuple[int, int]:
    lesson = current[index].lesson
    if not lesson.student:
        return (0, 0)
    widest = 0
    total = 0
    days = [current[index].slot.day]
    if slot.day not in days:
        days.append(slot.day)
    for day in days:
        periods = {
            current[item].slot.period
            for item in by_student.get((lesson.student, day), [])
            if item != index
        }
        if slot.day == day:
            periods.add(slot.period)
        gap, amount = _student_wait(periods)
        widest = max(widest, gap)
        total += amount
    return (widest, total)


def _pull_family_ok(
    before: list[tuple[Lesson, int]],
    after: list[tuple[Lesson, int]],
    rule: StudentLimits | None,
    busy: bool,
) -> bool:
    """同じ科目を新たに隣へ付けない。待機を増やしてよいのは、コマの多い講師で上限以内のときだけ。"""
    if not _swap_rules_ok([before], [after], rule):
        return False
    if not _caps_ok(before, after, rule):
        return False
    if not busy or rule is None:
        if _adjacent_subjects(after) > _adjacent_subjects(before):
            return False
    before_periods = {period for _lesson, period in before}
    after_periods = {period for _lesson, period in after}
    if busy and rule is not None:
        return True
    return _student_wait(after_periods) <= _student_wait(before_periods)


def _adjacent_campus_ok(current: list[Placement], index: int, slot: Slot) -> bool:
    lesson = current[index].lesson
    if not lesson.campus:
        return True
    for field in ("student", "teacher"):
        person = lesson.student if field == "student" else lesson.teacher
        if not person:
            continue
        for other_index, item in enumerate(current):
            if other_index == index or item.slot.day != slot.day:
                continue
            other = item.lesson
            other_person = other.student if field == "student" else other.teacher
            if other_person != person or not other.campus or other.campus == lesson.campus:
                continue
            if abs(item.slot.period - slot.period) == 1:
                return False
    return True


def slide_teacher_blocks(
    placements: list[Placement],
    candidates: dict[str, list[Slot]],
    *,
    online_desks: dict[str, int] | None = None,
    limits: dict[str, StudentLimits] | None = None,
    only_teachers: set[str] | None = None,
) -> list[Placement]:
    """講師の固まりを、終わる時刻が8限に寄るように後ろへずらす。授業は落とさない。"""
    current = list(placements)
    if not current:
        return current
    allowed = {lesson_id: set(slots) for lesson_id, slots in candidates.items()}
    desks = online_desks or {}
    rules = limits or {}
    student_at: dict[tuple[str, Slot], int] = {}
    individual_at: dict[tuple[str, Slot], int] = {}
    group_at: set[tuple[str, Slot]] = set()
    desk_at: dict[tuple[str, Slot], set[str]] = {}
    by_student_day: dict[tuple[str, date], list[int]] = {}
    for index, item in enumerate(current):
        if item.lesson.student:
            student_at[(item.lesson.student, item.slot)] = index
            by_student_day.setdefault((item.lesson.student, item.slot.day), []).append(index)
        if item.lesson.group:
            group_at.add((item.lesson.teacher, item.slot))
        else:
            individual_at[(item.lesson.teacher, item.slot)] = index
        if item.lesson.mode == Mode.ONLINE and item.lesson.campus in desks:
            desk_at.setdefault((item.lesson.campus, item.slot), set()).add(item.lesson.teacher)
    for _pass in range(3):
        moved_any = False
        grouped: dict[tuple[str, date], list[int]] = {}
        for index, item in enumerate(current):
            grouped.setdefault((item.lesson.teacher, item.slot.day), []).append(index)
        for key in sorted(grouped):
            if only_teachers is not None and key[0] not in only_teachers:
                continue
            if _shift_one_day(
                current,
                grouped[key],
                allowed,
                desks,
                rules,
                student_at,
                individual_at,
                group_at,
                desk_at,
                by_student_day,
            ):
                moved_any = True
        if not moved_any:
            break
    return current


def _shift_one_day(
    current: list[Placement],
    indices: list[int],
    allowed: dict[str, set[Slot]],
    desks: dict[str, int],
    rules: dict[str, StudentLimits],
    student_at: dict[tuple[str, Slot], int],
    individual_at: dict[tuple[str, Slot], int],
    group_at: set[tuple[str, Slot]],
    desk_at: dict[tuple[str, Slot], set[str]],
    by_student_day: dict[tuple[str, date], list[int]],
) -> bool:
    movable = [index for index in indices if not current[index].lesson.group]
    if not movable:
        return False
    periods = [current[index].slot.period for index in movable]
    end = max(periods)
    if end >= 8:
        return False
    day = current[indices[0]].slot.day
    for delta in range(8 - end, 0, -1):
        proposed: dict[int, Slot] = {}
        fits = True
        seen: set[tuple[str, Slot]] = set()
        for index in movable:
            period = current[index].slot.period + delta
            if period > 8:
                fits = False
                break
            slot = Slot(day, period)
            lesson = current[index].lesson
            if slot not in allowed.get(lesson.id, ()):
                fits = False
                break
            if lesson.student and (lesson.student, slot) in seen:
                fits = False
                break
            if lesson.student:
                seen.add((lesson.student, slot))
            other_student = student_at.get((lesson.student, slot)) if lesson.student else None
            if other_student is not None and other_student not in proposed and other_student not in movable:
                fits = False
                break
            other_teacher = individual_at.get((lesson.teacher, slot))
            if other_teacher is not None and other_teacher not in movable:
                fits = False
                break
            if (lesson.teacher, slot) in group_at:
                fits = False
                break
            proposed[index] = slot
        if not fits or not proposed:
            continue
        if not _students_allow(current, proposed, by_student_day, rules):
            continue
        if not _desks_allow(current, proposed, desks, desk_at):
            continue
        _commit_shift(current, proposed, student_at, individual_at, desk_at, desks)
        return True
    return False


def _students_allow(
    current: list[Placement],
    proposed: dict[int, Slot],
    by_student_day: dict[tuple[str, date], list[int]],
    rules: dict[str, StudentLimits],
) -> bool:
    seen: set[str] = set()
    for index in proposed:
        name = current[index].lesson.student
        if not name or name in seen:
            continue
        seen.add(name)
        day = current[index].slot.day
        indexes = by_student_day.get((name, day), [])
        old = [(current[item].lesson, current[item].slot.period) for item in indexes]
        new = [
            (current[item].lesson, proposed[item].period if item in proposed else current[item].slot.period)
            for item in indexes
        ]
        if not _day_shape_ok(old, new, rules.get(name)):
            return False
    return True


def _desks_allow(
    current: list[Placement],
    proposed: dict[int, Slot],
    desks: dict[str, int],
    desk_at: dict[tuple[str, Slot], set[str]],
) -> bool:
    if not desks:
        return True
    for index, slot in proposed.items():
        lesson = current[index].lesson
        if lesson.mode != Mode.ONLINE or lesson.campus not in desks:
            continue
        names = set(desk_at.get((lesson.campus, slot), ()))
        for other_index, destination in proposed.items():
            other = current[other_index].lesson
            if (
                other.mode == Mode.ONLINE
                and other.campus == lesson.campus
                and current[other_index].slot == slot
            ):
                names.discard(other.teacher)
        names.add(lesson.teacher)
        if len(names) > desks[lesson.campus]:
            return False
    return True


def _commit_shift(
    current: list[Placement],
    proposed: dict[int, Slot],
    student_at: dict[tuple[str, Slot], int],
    individual_at: dict[tuple[str, Slot], int],
    desk_at: dict[tuple[str, Slot], set[str]],
    desks: dict[str, int],
) -> None:
    for index, slot in proposed.items():
        item = current[index]
        if item.lesson.student:
            student_at.pop((item.lesson.student, item.slot), None)
        individual_at.pop((item.lesson.teacher, item.slot), None)
        if item.lesson.mode == Mode.ONLINE and item.lesson.campus in desks:
            still_there = False
            for other_index, other in enumerate(current):
                if other_index == index:
                    continue
                where = proposed.get(other_index, other.slot)
                if (
                    other.lesson.teacher == item.lesson.teacher
                    and other.lesson.mode == Mode.ONLINE
                    and other.lesson.campus == item.lesson.campus
                    and where == item.slot
                ):
                    still_there = True
                    break
            if not still_there:
                held = desk_at.get((item.lesson.campus, item.slot))
                if held is not None:
                    held.discard(item.lesson.teacher)
        current[index] = Placement(item.lesson, slot)
    for index, slot in proposed.items():
        item = current[index]
        if item.lesson.student:
            student_at[(item.lesson.student, slot)] = index
        individual_at[(item.lesson.teacher, slot)] = index
        if item.lesson.mode == Mode.ONLINE and item.lesson.campus in desks:
            desk_at.setdefault((item.lesson.campus, slot), set()).add(item.lesson.teacher)


def horizon_between(start: date, end: date, slots: list[Slot]) -> list[Slot]:
    return [slot for slot in slots if start <= slot.day <= end]


def collect_known_slots(survey: Survey) -> list[Slot]:
    found: set[Slot] = set()
    for student in survey.students:
        found.update(student.availability)
    for teacher in survey.teachers:
        if teacher.availability is not None:
            found.update(teacher.availability)
    return sorted(found, key=lambda slot: (slot.day, slot.period))


def contracts_for_teacher(survey: Survey, teacher_name: str) -> list[Contract]:
    return [
        contract
        for student in survey.students
        for contract in student.contracts
        if contract.teacher is not None and contract.teacher.name == teacher_name
    ]


def online_campus_for(survey: Survey, teacher_name: str) -> str | None:
    teacher = next(teacher for teacher in survey.teachers if teacher.name == teacher_name)
    return decide_online_campus(teacher)
