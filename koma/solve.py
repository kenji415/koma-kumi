"""必須制約のうち、データが揃っている範囲だけを CP-SAT で解く。"""

from __future__ import annotations

from collections import Counter
from datetime import date

from ortools.sat.python import cp_model

from koma.campuses import (
    decide_online_campus,
    needs_staff_unlock,
    online_work_campuses,
    preferred_online_campus,
)
from koma.load_survey import normalize_name
from koma.spread import CLUSTER_PER_DAY, SpreadProfile, apportion, build_spread_profiles
from koma.model import (
    Contract,
    FaceStatus,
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
from koma.desks import ol_desk_ok_for_placements, placements_as_rows
from koma.ng_pairs import (
    NgRules,
    employee_names,
    employee_presence,
    expanded_presence,
    requires_chaperone,
    unlock_capable_names,
)

_OL_CAMPUS_SEP = "|@"


def lesson_choice_key(lesson_id: str) -> str:
    """OL校舎候補の並列レッスンを同じコマとして扱うキー。"""
    if _OL_CAMPUS_SEP in lesson_id:
        return lesson_id.split(_OL_CAMPUS_SEP, 1)[0]
    return lesson_id


def expand_lessons(
    contracts: list[Contract],
    *,
    online_campus: str | None = None,
    student_campuses: dict[str, tuple[str, ...]] | None = None,
    allow_online_campus_choice: bool = True,
) -> list[Lesson]:
    lessons: list[Lesson] = []
    campuses_of = student_campuses or {}
    face_by_teacher: dict[str, list[str]] = {}
    for contract in contracts:
        if contract.mode != Mode.FACE or not contract.campus or contract.teacher is None:
            continue
        face_by_teacher.setdefault(contract.teacher.name, []).append(contract.campus)
    for contract in contracts:
        teacher_name = contract.teacher.name if contract.teacher is not None else contract.teacher_name
        if contract.mode == Mode.FACE:
            if contract.campus is None:
                continue
            campuses = [contract.campus]
        else:
            if online_campus:
                campuses = [online_campus]
            elif allow_online_campus_choice and contract.teacher is not None:
                work = online_work_campuses(contract.teacher)
                if not work:
                    continue
                preferred = preferred_online_campus(
                    contract.teacher, face_by_teacher.get(teacher_name, ())
                )
                # 希望校舎を先頭に（同点なら探索順で寄せやすい）
                campuses = sorted(work, key=lambda name: (0 if name == preferred else 1, name))
            else:
                campus = decide_online_campus(
                    contract.teacher,
                    campuses_of.get(contract.student_name, ()),
                )
                if campus is None:
                    continue
                campuses = [campus]
        for index in range(contract.count):
            base = f"{contract.student_name}|{teacher_name}|{contract.subject}|{contract.mode.value}|{index}"
            for campus in campuses:
                lesson_id = base if len(campuses) == 1 else f"{base}{_OL_CAMPUS_SEP}{campus}"
                lessons.append(
                    Lesson(
                        id=lesson_id,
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


# 1日上限が未記入／緩和で外れたときのシステム目安
ABSOLUTE_MAX_PER_DAY = 4
# 生徒の同一科目は1日あたりこのコマ数まで（対面・OL合計、緩和でも外さない）
SAME_SUBJECT_MAX_PER_DAY = 2


def _cap_holds(value: int | None, hard: bool, relax: bool) -> int | None:
    """空欄由来の上限は、入りきらなかった再配置では外す。記入済みはそのまま。"""
    if value is None:
        return None
    if hard or not relax:
        return value
    return None


def _daily_cap(rule: StudentLimits, relax: bool) -> int:
    """記入の1日上限を優先。未記入や緩和で外れたときだけ目安4。"""
    soft = _cap_holds(rule.max_per_day, rule.daily_hard, relax)
    if soft is None:
        return ABSOLUTE_MAX_PER_DAY
    return soft


# 対面同士は空きコマ上限（未記入→1）。対面↔OL / OL同士は最低この幅まで許容。
_ONLINE_PAIR_GAP = 5


def _widest_gap(periods: set[int]) -> int:
    """その日の授業を時刻順に見たとき、隣り合う授業のあいだでいちばん広い空き。"""
    ordered = sorted(periods)
    if len(ordered) < 2:
        return 0
    return max(right - left - 1 for left, right in zip(ordered, ordered[1:]))


def _pair_gap_limit(left_mode: Mode, right_mode: Mode, max_gap: int) -> int:
    """隣り合う2コマのあいだに許す空きコマ数。"""
    if left_mode == Mode.FACE and right_mode == Mode.FACE:
        return max_gap
    return max(max_gap, _ONLINE_PAIR_GAP)


def _gaps_within_limits(items: list[tuple[Lesson, int]], max_gap: int) -> bool:
    """形態を踏まえた空き上限をすべて守っているか。"""
    ordered = sorted(items, key=lambda item: item[1])
    for (left, start), (right, end) in zip(ordered, ordered[1:]):
        hole = end - start - 1
        if hole > _pair_gap_limit(left.mode, right.mode, max_gap):
            return False
    return True


def _limit_lesson_gaps(
    model: cp_model.CpModel,
    items: list[tuple[cp_model.IntVar, Lesson, Slot]],
    held: list[Placement],
    days: set[date],
    max_gap: int,
    *,
    mode_aware: bool = False,
) -> None:
    """授業と授業の間の空きが上限を超える並びを禁じる。すでに固定で超えている日は崩さない。

    mode_aware のとき、対面同士は max_gap、OLを含む隣同士は max(max_gap, 5)。
    """
    online_gap = max(max_gap, _ONLINE_PAIR_GAP) if mode_aware else max_gap
    for day in days:
        if not mode_aware:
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
            continue

        face_fixed = {
            item.slot.period
            for item in held
            if item.slot.day == day and item.lesson.mode == Mode.FACE
        }
        online_fixed = {
            item.slot.period
            for item in held
            if item.slot.day == day and item.lesson.mode == Mode.ONLINE
        }
        any_fixed = face_fixed | online_fixed
        face_by: dict[int, list] = {}
        online_by: dict[int, list] = {}
        any_by: dict[int, list] = {}
        for variable, lesson, slot in items:
            if slot.day != day:
                continue
            any_by.setdefault(slot.period, []).append(variable)
            if lesson.mode == Mode.FACE:
                face_by.setdefault(slot.period, []).append(variable)
            else:
                online_by.setdefault(slot.period, []).append(variable)
        for start in range(1, 8):
            for end in range(start + 2, 9):
                hole = end - start - 1
                middle = range(start + 1, end)
                middle_parts = tuple(
                    -_occupied(period, any_fixed, any_by) for period in middle
                )
                pairs: list[tuple[set[int], dict[int, list], set[int], dict[int, list], int]] = []
                if hole > max_gap:
                    pairs.append((face_fixed, face_by, face_fixed, face_by, max_gap))
                if hole > online_gap:
                    pairs.extend(
                        (
                            (face_fixed, face_by, online_fixed, online_by, online_gap),
                            (online_fixed, online_by, face_fixed, face_by, online_gap),
                            (online_fixed, online_by, online_fixed, online_by, online_gap),
                        )
                    )
                for start_fixed, start_by, end_fixed, end_by, _limit in pairs:
                    if (
                        start in start_fixed
                        and end in end_fixed
                        and not any(
                            period in any_fixed or any_by.get(period) for period in middle
                        )
                    ):
                        continue
                    parts = [
                        _occupied(start, start_fixed, start_by),
                        _occupied(end, end_fixed, end_by),
                        *middle_parts,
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
    grouped: dict[str, list[tuple[cp_model.IntVar, Lesson, Slot]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        grouped.setdefault(lesson.student, []).append((variable, lesson, slot))
    fixed_by_student: dict[str, list[Placement]] = {}
    for placement in fixed:
        fixed_by_student.setdefault(placement.lesson.student, []).append(placement)
    extra = 0
    for name in set(grouped) | set(fixed_by_student):
        items = grouped.get(name, [])
        held = fixed_by_student.get(name, [])
        days = {slot.day for _, _, slot in items} | {item.slot.day for item in held}
        # 同一科目は1日2コマまで（limits未設定・relaxでも外さない）
        subjects = {
            lesson.subject
            for _, lesson, _ in items
            if lesson.subject and not lesson.group
        } | {
            item.lesson.subject
            for item in held
            if item.lesson.subject and not item.lesson.group
        }
        for day in days:
            for subject in subjects:
                if not subject:
                    continue
                variables = [
                    variable
                    for variable, lesson, slot in items
                    if slot.day == day and lesson.subject == subject and not lesson.group
                ]
                already = sum(
                    1
                    for item in held
                    if item.slot.day == day
                    and item.lesson.subject == subject
                    and not item.lesson.group
                )
                _forbid_or_limit(model, variables, already, SAME_SUBJECT_MAX_PER_DAY)
        rule = limits.get(name) if limits else None
        if rule is None:
            continue
        daily_cap = _daily_cap(rule, relax)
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
        _limit_lesson_gaps(model, items, held, days, rule.max_gap, mode_aware=True)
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


def _study_gap_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    limits: dict[str, StudentLimits],
    fixed: list[Placement],
) -> list:
    """コマ間自習（希望）。

    下限が1以上なら、同日の連続（空き0）を減点する＝「続くなら空けて」。
    散らす以外では、希望レンジの空きにも加点する。
    散らすでは加点しない（同日に引き寄せない）。限界は空きコマ上限。
    """
    terms = []
    extra = 0
    by_student: dict[str, dict[date, dict[int, list]]] = {}
    for (lesson_id, slot), variable in chosen.items():
        student = lesson_by_id[lesson_id].student
        by_student.setdefault(student, {}).setdefault(slot.day, {}).setdefault(slot.period, []).append(
            variable
        )
    fixed_by: dict[str, dict[date, set[int]]] = {}
    for item in fixed:
        fixed_by.setdefault(item.lesson.student, {}).setdefault(item.slot.day, set()).add(
            item.slot.period
        )
    for name, rule in limits.items():
        if rule.study_gap_min is None or rule.study_gap_max is None:
            continue
        lo = rule.study_gap_min
        hi = min(rule.study_gap_max, rule.max_gap)
        scatter = rule.attendance == "scatter"
        reward_preferred = not scatter and lo <= hi
        days = set(by_student.get(name, ())) | set(fixed_by.get(name, ()))
        for day in days:
            by_period = by_student.get(name, {}).get(day, {})
            held = fixed_by.get(name, {}).get(day, set())
            if lo >= 1:
                for period in range(1, 8):
                    left = _occupied(period, held, by_period)
                    right = _occupied(period + 1, held, by_period)
                    if isinstance(left, int) and isinstance(right, int):
                        if left >= 1 and right >= 1:
                            terms.append(-_STUDY_ADJACENT_PENALTY)
                        continue
                    extra += 1
                    left_on = model.new_bool_var(f"adjL{extra}")
                    extra += 1
                    right_on = model.new_bool_var(f"adjR{extra}")
                    extra += 1
                    flag = model.new_bool_var(f"adj{extra}")
                    # 左右が埋まっているときだけ減点（⇔）
                    if isinstance(left, int):
                        model.add(left_on == (1 if left >= 1 else 0))
                    else:
                        model.add(left_on <= left)
                        model.add(left <= 8 * left_on)
                    if isinstance(right, int):
                        model.add(right_on == (1 if right >= 1 else 0))
                    else:
                        model.add(right_on <= right)
                        model.add(right <= 8 * right_on)
                    model.add_bool_and([left_on, right_on]).only_enforce_if(flag)
                    model.add_bool_or([left_on.Not(), right_on.Not(), flag])
                    terms.append(flag * -_STUDY_ADJACENT_PENALTY)
            if not reward_preferred:
                continue
            for start in range(1, 8):
                for end in range(start + 1, 9):
                    gap = end - start - 1
                    if gap < lo or gap > hi:
                        continue
                    middle = range(start + 1, end)
                    if any(period in held for period in middle):
                        continue
                    parts_start = _occupied(start, held, by_period)
                    parts_end = _occupied(end, held, by_period)
                    middle_parts = [_occupied(period, held, by_period) for period in middle]
                    constants = (parts_start, parts_end, *middle_parts)
                    if all(isinstance(part, int) for part in constants):
                        if parts_start == 1 and parts_end == 1 and all(part == 0 for part in middle_parts):
                            terms.append(_STUDY_GAP_BONUS)
                        continue
                    extra += 1
                    flag = model.new_bool_var(f"study{extra}")
                    model.add(parts_start >= 1).only_enforce_if(flag)
                    model.add(parts_end >= 1).only_enforce_if(flag)
                    for part in middle_parts:
                        model.add(part == 0).only_enforce_if(flag)
                    terms.append(flag * _STUDY_GAP_BONUS)
    return terms


def _steady_period_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    limits: dict[str, StudentLimits],
    fixed: list[Placement],
) -> list:
    """時間帯一定。指定レンジ内で同じ時限に寄せ、ばらつきを弱く減らす。"""
    terms = []
    extra = 0
    by_student: dict[str, dict[int, list]] = {}
    for (lesson_id, slot), variable in chosen.items():
        student = lesson_by_id[lesson_id].student
        by_student.setdefault(student, {}).setdefault(slot.period, []).append(variable)
    fixed_by: dict[str, dict[int, int]] = {}
    for item in fixed:
        student = item.lesson.student
        if not student:
            continue
        period = item.slot.period
        fixed_by.setdefault(student, {})
        fixed_by[student][period] = fixed_by[student].get(period, 0) + 1
    for name, rule in limits.items():
        if rule.steady_period_min is None or rule.steady_period_max is None:
            continue
        lo = rule.steady_period_min
        hi = rule.steady_period_max
        counts = []
        flags = []
        for period in range(lo, hi + 1):
            held = fixed_by.get(name, {}).get(period, 0)
            variables = by_student.get(name, {}).get(period, [])
            upper = held + len(variables)
            if upper <= 0:
                continue
            extra += 1
            count = model.new_int_var(held, upper, f"stc{extra}")
            if variables:
                model.add(count == held + sum(variables))
            else:
                model.add(count == held)
            counts.append(count)
            extra += 1
            flag = model.new_bool_var(f"stf{extra}")
            model.add(count >= 1).only_enforce_if(flag)
            model.add(count == 0).only_enforce_if(flag.Not())
            flags.append((period, flag))
        if not counts:
            continue
        peak_upper = sum(fixed_by.get(name, {}).values()) + sum(
            len(variables) for period, variables in by_student.get(name, {}).items() if lo <= period <= hi
        )
        extra += 1
        peak = model.new_int_var(0, max(peak_upper, 1), f"stp{extra}")
        model.add_max_equality(peak, counts)
        terms.append(peak * _STEADY_CLUSTER_BONUS)
        if len(flags) >= 2:
            periods = [period for period, _flag in flags]
            extra += 1
            earliest = model.new_int_var(min(periods), max(periods), f"ste{extra}")
            extra += 1
            latest = model.new_int_var(min(periods), max(periods), f"stl{extra}")
            active = []
            for period, flag in flags:
                model.add(earliest <= period).only_enforce_if(flag)
                model.add(latest >= period).only_enforce_if(flag)
                active.append(flag)
            extra += 1
            used = model.new_bool_var(f"stu{extra}")
            model.add_max_equality(used, active)
            extra += 1
            span = model.new_int_var(0, max(periods) - min(periods), f"sts{extra}")
            model.add(span == 0).only_enforce_if(used.Not())
            model.add(span >= latest - earliest).only_enforce_if(used)
            terms.append(span * -_STEADY_SPAN_PENALTY)
    return terms


def _mode_mix_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    limits: dict[str, StudentLimits],
    fixed: list[Placement],
) -> list:
    """mix: 対面の日とOLの日をそれぞれ使う並びを弱く寄せる。"""
    terms = []
    extra = 0
    for name, rule in limits.items():
        if rule.mode_preference != "mix":
            continue
        by_day: dict[date, dict[str, list]] = {}
        for (lesson_id, slot), variable in chosen.items():
            lesson = lesson_by_id[lesson_id]
            if lesson.student != name:
                continue
            key = "face" if lesson.mode == Mode.FACE else "online"
            by_day.setdefault(slot.day, {}).setdefault(key, []).append(variable)
        fixed_days: dict[date, set[str]] = {}
        for item in fixed:
            if item.lesson.student != name:
                continue
            key = "face" if item.lesson.mode == Mode.FACE else "online"
            fixed_days.setdefault(item.slot.day, set()).add(key)
        days = set(by_day) | set(fixed_days)
        if not days:
            continue
        for day in days:
            for key in ("face", "online"):
                held = key in fixed_days.get(day, ())
                variables = by_day.get(day, {}).get(key, [])
                if held:
                    terms.append(_MIX_DAY_BONUS)
                    continue
                if not variables:
                    continue
                extra += 1
                flag = model.new_bool_var(f"mix{extra}")
                model.add(flag <= sum(variables))
                terms.append(flag * _MIX_DAY_BONUS)
    return terms


_DEADLINE_BONUS = 14
_WINDOW_SOFT_BONUS = 10
_MUST_SOFT_BONUS = 10
_MODE_PREFER_BONUS = 4
_STUDY_GAP_BONUS = 6
_STUDY_ADJACENT_PENALTY = 6
_SAME_SUBJECT_ADJ_PENALTY = 12
# 対面とOLの連続（校舎残りのOL）を弱く避ける。空き少ない家庭は減点しない。
_FACE_ONLINE_ADJ_PENALTY = 10
# 校舎移動はロスなので大きく減点（ハードで隣コマ禁止・1日1回まで）
# 1コマ追加(+100)より「その日に移動しない」を優先する
_CAMPUS_MOVE_PENALTY = 300
# 同日に対面があるのに別校舎でOLする並びをさらに減点
_OL_FACE_MISMATCH_PENALTY = 300
# 同じ講師（生徒）・同じ日・同じ校舎にコマが重なるほど加点（校舎デーを厚くする）
# 3コマ同一校舎デーならペア3つ分。移動1回(300)より「寄せて埋める」を効かせる
_CAMPUS_DAY_PACK_BONUS = 45
_PREFERRED_CONSEC_BONUS = 15
_MIX_DAY_BONUS = 3
_STEADY_IN_RANGE_BONUS = 1
_STEADY_CLUSTER_BONUS = 2
# 要望科目に1コマも入らないのを避ける。追加1コマ(~100)より科目カバーを優先する。
_SUBJECT_COVER_BONUS = 5000
# 生徒に1コマも入らないのをさらに強く避ける（他生徒を満杯にするより先に配る）
_STUDENT_COVER_BONUS = 20000
# 前後倒しあり: 通常コマは100、末尾最大3コマは低重み（競合時に譲る）
_PLACE_BASE = 100
_SHIFT_SLACK = 3
_SHIFT_SLACK_WEIGHT = 40


def _slot_preference_bonus(
    lesson: Lesson,
    slot: Slot,
    rule: StudentLimits | None,
    teacher_of: dict[str, Teacher],
) -> int:
    """配置ベース点以外の希望加点。"""
    bonus = 0
    if (
        rule is not None
        and rule.deadline is not None
        and not rule.deadline_required
        and slot.day <= rule.deadline
    ):
        bonus += _DEADLINE_BONUS
    if rule is not None:
        if rule.preferred_weekdays and slot.day.weekday() in rule.preferred_weekdays:
            bonus += _PREFER_DAY_BONUS
        if rule.preferred_periods and slot.period in rule.preferred_periods:
            bonus += _PREFER_PERIOD_BONUS
        if rule.mode_preference == "face" and lesson.mode == Mode.FACE:
            bonus += _MODE_PREFER_BONUS
        elif rule.mode_preference == "online" and lesson.mode == Mode.ONLINE:
            bonus += _MODE_PREFER_BONUS
        if (
            rule.steady_period_min is not None
            and rule.steady_period_max is not None
            and rule.steady_period_min <= slot.period <= rule.steady_period_max
        ):
            bonus += _STEADY_IN_RANGE_BONUS
    teacher = teacher_of.get(lesson.teacher)
    if (
        teacher is not None
        and teacher.preferred_periods
        and slot.period in teacher.preferred_periods
    ):
        bonus += _PREFER_PERIOD_BONUS
    return bonus


def _placement_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    rule_of: dict[str, StudentLimits],
    teacher_of: dict[str, Teacher],
) -> list:
    """配置そのものの得点。前後倒しありは配置数のうち最大3コマを低重みにする。

    特定の教科・コマを「末尾」に固定しない（どの3コマが余ってもよい）。
    科目ゼロ回避は _subject_cover_soft_terms 側。
    """
    terms = []
    shift_vars: dict[str, list] = {}
    shift_lesson_count: dict[str, set[str]] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        rule = rule_of.get(lesson.student)
        bonus = _slot_preference_bonus(lesson, slot, rule, teacher_of)
        if rule is not None and rule.allow_shift:
            shift_vars.setdefault(lesson.student, []).append(variable)
            shift_lesson_count.setdefault(lesson.student, set()).add(lesson_id)
            if bonus:
                terms.append(variable * bonus)
        else:
            terms.append(variable * (_PLACE_BASE + bonus))
    extra = 0
    for student, variables in shift_vars.items():
        n = len(shift_lesson_count.get(student, ()))
        full_cap = max(0, n - _SHIFT_SLACK)
        placed = sum(variables)
        if full_cap <= 0:
            # 希望が3コマ以下ならすべて低重み
            terms.append(placed * _SHIFT_SLACK_WEIGHT)
            continue
        full = model.new_int_var(0, full_cap, f"shiftfull{extra}")
        extra += 1
        model.add(full <= placed)
        # full 本は _PLACE_BASE、それ以上は _SHIFT_SLACK_WEIGHT
        # = full * (_PLACE_BASE - _SHIFT_SLACK_WEIGHT) + placed * _SHIFT_SLACK_WEIGHT
        terms.append(full * (_PLACE_BASE - _SHIFT_SLACK_WEIGHT))
        terms.append(placed * _SHIFT_SLACK_WEIGHT)
    return terms


def _subject_cover_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
) -> list:
    """生徒×科目で、少なくとも1コマ入ることを強く優先する。"""
    already = {
        (item.lesson.student, item.lesson.subject)
        for item in fixed
        if item.lesson.student and item.lesson.subject and not item.lesson.group
    }
    by_subject: dict[tuple[str, str], list[cp_model.IntVar]] = {}
    for (lesson_id, _slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.group or not lesson.student or not lesson.subject:
            continue
        by_subject.setdefault((lesson.student, lesson.subject), []).append(variable)
    terms = []
    extra = 0
    for key, variables in by_subject.items():
        if key in already:
            continue
        covered = model.new_bool_var(f"subjcover{extra}")
        extra += 1
        total = sum(variables)
        model.add(total >= 1).only_enforce_if(covered)
        model.add(total == 0).only_enforce_if(covered.Not())
        terms.append(covered * _SUBJECT_COVER_BONUS)
    return terms


def _student_cover_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
) -> list:
    """生徒に1コマも入らないのを避ける。他生徒を満杯にするより先に配る。"""
    already = {
        item.lesson.student
        for item in fixed
        if item.lesson.student and not item.lesson.group
    }
    by_student: dict[str, list[cp_model.IntVar]] = {}
    for (lesson_id, _slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.group or not lesson.student:
            continue
        by_student.setdefault(lesson.student, []).append(variable)
    terms = []
    extra = 0
    for student, variables in by_student.items():
        if student in already:
            continue
        covered = model.new_bool_var(f"stucover{extra}")
        extra += 1
        total = sum(variables)
        model.add(total >= 1).only_enforce_if(covered)
        model.add(total == 0).only_enforce_if(covered.Not())
        terms.append(covered * _STUDENT_COVER_BONUS)
    return terms


def student_placement_counts(placements: list[Placement]) -> Counter:
    """個別コマの生徒別配置数。"""
    counts: Counter[str] = Counter()
    for item in placements:
        if item.lesson.group or not item.lesson.student:
            continue
        counts[item.lesson.student] += 1
    return counts


def fair_lesson_order_key(
    lesson: Lesson,
    placed_counts: Counter[str],
    candidates: dict[str, list[Slot]],
) -> tuple:
    """未配置・少配置の生徒を先に、対面を先に、候補が少ない順。"""
    return (
        placed_counts.get(lesson.student, 0),
        0 if lesson.mode == Mode.FACE else 1,
        len(candidates.get(lesson.id, [])),
        lesson.id,
    )


def _same_subject_adjacent_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
) -> list:
    """同じ科目が隣の時限に並ぶ並びを弱く減点し、違う科目のペアを優先する。"""
    terms = []
    extra = 0
    by: dict[tuple[str, date, int, str], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if not lesson.student or lesson.group:
            continue
        by.setdefault((lesson.student, slot.day, slot.period, lesson.subject), []).append(variable)
    held: dict[tuple[str, date, int, str], int] = {}
    for item in fixed:
        lesson = item.lesson
        if not lesson.student or lesson.group:
            continue
        key = (lesson.student, item.slot.day, item.slot.period, lesson.subject)
        held[key] = held.get(key, 0) + 1
    students_days: set[tuple[str, date]] = set()
    subjects_at: dict[tuple[str, date], set[str]] = {}
    for student, day, _period, subject in (*by, *held):
        students_days.add((student, day))
        subjects_at.setdefault((student, day), set()).add(subject)
    for student, day in students_days:
        for subject in subjects_at.get((student, day), ()):
            for period in range(1, 8):
                left_key = (student, day, period, subject)
                right_key = (student, day, period + 1, subject)
                left_held = held.get(left_key, 0)
                right_held = held.get(right_key, 0)
                left_vars = by.get(left_key, [])
                right_vars = by.get(right_key, [])
                if left_held + len(left_vars) <= 0 or right_held + len(right_vars) <= 0:
                    continue
                left = left_held + (sum(left_vars) if left_vars else 0)
                right = right_held + (sum(right_vars) if right_vars else 0)
                if not left_vars and not right_vars:
                    if left_held >= 1 and right_held >= 1:
                        terms.append(-_SAME_SUBJECT_ADJ_PENALTY)
                    continue
                extra += 1
                left_on = model.new_bool_var(f"ssL{extra}")
                extra += 1
                right_on = model.new_bool_var(f"ssR{extra}")
                extra += 1
                flag = model.new_bool_var(f"ss{extra}")
                if left_vars:
                    model.add(left_on <= left)
                    model.add(left <= (left_held + len(left_vars)) * left_on)
                else:
                    model.add(left_on == (1 if left_held >= 1 else 0))
                if right_vars:
                    model.add(right_on <= right)
                    model.add(right <= (right_held + len(right_vars)) * right_on)
                else:
                    model.add(right_on == (1 if right_held >= 1 else 0))
                model.add_bool_and([left_on, right_on]).only_enforce_if(flag)
                model.add_bool_or([left_on.Not(), right_on.Not(), flag])
                terms.append(flag * -_SAME_SUBJECT_ADJ_PENALTY)
    return terms


def _face_online_adjacent_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    spread: dict[str, SpreadProfile],
) -> list:
    """対面とオンラインが隣り合う並びを弱く減点する。

    校舎でのOL受講（対面の直前／直後のOL）を基本は避ける。
    希望が多く空枠が少ない（非 scatter）家庭は減点しない。
    """
    terms = []
    extra = 0
    by: dict[tuple[str, date, int, Mode], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if not lesson.student or lesson.group:
            continue
        by.setdefault((lesson.student, slot.day, slot.period, lesson.mode), []).append(
            variable
        )
    held: dict[tuple[str, date, int, Mode], int] = {}
    for item in fixed:
        lesson = item.lesson
        if not lesson.student or lesson.group:
            continue
        key = (lesson.student, item.slot.day, item.slot.period, lesson.mode)
        held[key] = held.get(key, 0) + 1
    students_days: set[tuple[str, date]] = set()
    for student, day, _period, _mode in (*by, *held):
        profile = spread.get(student)
        # 空きが少ない／固める家庭はやむなし
        if profile is not None and not profile.scatter:
            continue
        students_days.add((student, day))
    for student, day in students_days:
        for period in range(1, 8):
            for left_mode, right_mode in (
                (Mode.FACE, Mode.ONLINE),
                (Mode.ONLINE, Mode.FACE),
            ):
                left_key = (student, day, period, left_mode)
                right_key = (student, day, period + 1, right_mode)
                left_held = held.get(left_key, 0)
                right_held = held.get(right_key, 0)
                left_vars = by.get(left_key, [])
                right_vars = by.get(right_key, [])
                if left_held + len(left_vars) <= 0 or right_held + len(right_vars) <= 0:
                    continue
                left = left_held + (sum(left_vars) if left_vars else 0)
                right = right_held + (sum(right_vars) if right_vars else 0)
                if not left_vars and not right_vars:
                    if left_held >= 1 and right_held >= 1:
                        terms.append(-_FACE_ONLINE_ADJ_PENALTY)
                    continue
                extra += 1
                left_on = model.new_bool_var(f"foL{extra}")
                extra += 1
                right_on = model.new_bool_var(f"foR{extra}")
                extra += 1
                flag = model.new_bool_var(f"fo{extra}")
                if left_vars:
                    model.add(left_on <= left)
                    model.add(left <= (left_held + len(left_vars)) * left_on)
                else:
                    model.add(left_on == (1 if left_held >= 1 else 0))
                if right_vars:
                    model.add(right_on <= right)
                    model.add(right <= (right_held + len(right_vars)) * right_on)
                else:
                    model.add(right_on == (1 if right_held >= 1 else 0))
                model.add_bool_and([left_on, right_on]).only_enforce_if(flag)
                model.add_bool_or([left_on.Not(), right_on.Not(), flag])
                terms.append(flag * -_FACE_ONLINE_ADJ_PENALTY)
    return terms


def _preferred_consecutive_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    rule_of: dict[str, StudentLimits],
    fixed: list[Placement],
) -> list:
    """連続希望科目: 指定科目どうしが隣に並ぶ並びを弱く加点する。校舎指定があればその校舎のみ。"""
    terms = []
    extra = 0
    by: dict[tuple[str, date, int, str, str], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if not lesson.student or lesson.group or not lesson.campus:
            continue
        by.setdefault(
            (lesson.student, slot.day, slot.period, lesson.subject, lesson.campus), []
        ).append(variable)
    held: dict[tuple[str, date, int, str, str], int] = {}
    for item in fixed:
        lesson = item.lesson
        if not lesson.student or lesson.group or not lesson.campus:
            continue
        key = (lesson.student, item.slot.day, item.slot.period, lesson.subject, lesson.campus)
        held[key] = held.get(key, 0) + 1
    days_by_student: dict[str, set[date]] = {}
    campuses_by_student: dict[str, set[str]] = {}
    for student, day, _period, _subject, campus in (*by, *held):
        days_by_student.setdefault(student, set()).add(day)
        campuses_by_student.setdefault(student, set()).add(campus)
    for student, rule in rule_of.items():
        for group in rule.preferred_consecutive:
            if len(group.subjects) < 2:
                continue
            campuses = (group.campus,) if group.campus else tuple(sorted(campuses_by_student.get(student, ())))
            for campus in campuses:
                if not campus:
                    continue
                for day in days_by_student.get(student, ()):
                    for period in range(1, 8):
                        for left_subject in group.subjects:
                            for right_subject in group.subjects:
                                if left_subject == right_subject:
                                    continue
                                left_key = (student, day, period, left_subject, campus)
                                right_key = (
                                    student,
                                    day,
                                    period + 1,
                                    right_subject,
                                    campus,
                                )
                                left_held = held.get(left_key, 0)
                                right_held = held.get(right_key, 0)
                                left_vars = by.get(left_key, [])
                                right_vars = by.get(right_key, [])
                                if left_held + len(left_vars) <= 0 or right_held + len(right_vars) <= 0:
                                    continue
                                left = left_held + (sum(left_vars) if left_vars else 0)
                                right = right_held + (sum(right_vars) if right_vars else 0)
                                if not left_vars and not right_vars:
                                    if left_held >= 1 and right_held >= 1:
                                        terms.append(_PREFERRED_CONSEC_BONUS)
                                    continue
                                extra += 1
                                left_on = model.new_bool_var(f"pcL{extra}")
                                extra += 1
                                right_on = model.new_bool_var(f"pcR{extra}")
                                extra += 1
                                flag = model.new_bool_var(f"pc{extra}")
                                if left_vars:
                                    model.add(left_on <= left)
                                    model.add(left <= (left_held + len(left_vars)) * left_on)
                                else:
                                    model.add(left_on == (1 if left_held >= 1 else 0))
                                if right_vars:
                                    model.add(right_on <= right)
                                    model.add(right <= (right_held + len(right_vars)) * right_on)
                                else:
                                    model.add(right_on == (1 if right_held >= 1 else 0))
                                model.add_bool_and([left_on, right_on]).only_enforce_if(flag)
                                model.add_bool_or([left_on.Not(), right_on.Not(), flag])
                                terms.append(flag * _PREFERRED_CONSEC_BONUS)
    return terms


_STEADY_SPAN_PENALTY = 1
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
    if not subjects_only:
        trial = list(current)
        trial[first] = Placement(left.lesson, new_left)
        trial[second] = Placement(right.lesson, new_right)
        if not _adjacent_campus_ok(trial, first, new_left):
            return False
        if not _adjacent_campus_ok(trial, second, new_right):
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
    if not _adjacent_campus_ok(current, index, slot):
        return False
    return _desk_move_ok(current, index, slot, desks)


def _caps_ok(
    before: list[tuple[Lesson, int]],
    after: list[tuple[Lesson, int]],
    rule: StudentLimits | None,
) -> bool:
    before_by_subject: dict[str, int] = {}
    after_by_subject: dict[str, int] = {}
    for lesson, _period in before:
        if lesson.subject and not lesson.group:
            before_by_subject[lesson.subject] = before_by_subject.get(lesson.subject, 0) + 1
    for lesson, _period in after:
        if lesson.subject and not lesson.group:
            after_by_subject[lesson.subject] = after_by_subject.get(lesson.subject, 0) + 1
    for subject, count in after_by_subject.items():
        if count > SAME_SUBJECT_MAX_PER_DAY and count > before_by_subject.get(subject, 0):
            return False
    if rule is None:
        return True
    before_periods = {period for _lesson, period in before}
    after_periods = {period for _lesson, period in after}
    day_cap = rule.max_per_day if rule.max_per_day is not None else ABSOLUTE_MAX_PER_DAY
    if len(after_periods) > day_cap and len(after_periods) > len(before_periods):
        return False
    if rule.max_consecutive is not None:
        new_run = _longest_run(after_periods)
        old_run = _longest_run(before_periods)
        if new_run > rule.max_consecutive and new_run > old_run:
            return False
    if _gaps_within_limits(after, rule.max_gap):
        return True
    if not _gaps_within_limits(before, rule.max_gap):
        # もともと破っている日は、これ以上広げない
        return _widest_gap(after_periods) <= _widest_gap(before_periods)
    return False


def _desk_move_ok(current: list[Placement], index: int, slot: Slot, desks: dict[str, int]) -> bool:
    if not desks:
        return True
    proposed = list(current)
    proposed[index] = Placement(current[index].lesson, slot)
    # 移動先とその前後（対面連続の生徒卓が動く）を見る
    periods = {slot.period, slot.period - 1, slot.period + 1, current[index].slot.period}
    for period in periods:
        if period < 1 or period > 8:
            continue
        if not ol_desk_ok_for_placements(proposed, desks, day=slot.day, period=period):
            return False
    return True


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
    proposed = list(current)
    proposed[first] = Placement(current[first].lesson, new_left)
    proposed[second] = Placement(current[second].lesson, new_right)
    days = {new_left.day, new_right.day, current[first].slot.day, current[second].slot.day}
    periods = {
        new_left.period,
        new_right.period,
        current[first].slot.period,
        current[second].slot.period,
    }
    for day in days:
        for period in periods:
            if period < 1 or period > 8:
                continue
            if not ol_desk_ok_for_placements(proposed, desks, day=day, period=period):
                return False
    return True


def _apply_online_campus_mutex(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
) -> None:
    """同じOLコマの校舎候補はどれか1つだけ置く。"""
    groups: dict[str, list] = {}
    for (lesson_id, _slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.mode != Mode.ONLINE:
            continue
        key = lesson_choice_key(lesson_id)
        if key == lesson_id:
            continue
        groups.setdefault(key, []).append(variable)
    for variables in groups.values():
        if len(variables) > 1:
            model.add(sum(variables) <= 1)


def _apply_unlock_presence(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    teachers: dict[str, Teacher],
) -> None:
    """鍵なし講師の対面／OLは、同校舎に鍵担当の在籍がある時限だけ。

    社員は固定分を最低6コマ幅（コマなし出勤日は3〜8）で見る。
    鍵あけ可の非常勤は固定のコマ〜コマ。同じ求解内の社員対面は同時限のみ。
    """
    employees = employee_names(teachers)
    need_vars: dict[tuple[str, Slot], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.mode not in {Mode.FACE, Mode.ONLINE}:
            continue
        teacher = teachers.get(lesson.teacher)
        if not needs_staff_unlock(teacher, lesson.campus):
            continue
        need_vars.setdefault((lesson.campus, slot), []).append(variable)

    if not need_vars:
        return

    fixed_employee_periods: dict[tuple[str, str, date], set[int]] = {}
    fixed_employee_ol: set[tuple[str, str, Slot]] = set()
    fixed_unlock_pt_periods: dict[tuple[str, str, date], set[int]] = {}
    employee_days_with_any: dict[str, set[date]] = {}
    for item in fixed:
        name = item.lesson.teacher
        if name in employees:
            employee_days_with_any.setdefault(name, set()).add(item.slot.day)
            if item.lesson.mode == Mode.FACE:
                fixed_employee_periods.setdefault(
                    (name, item.lesson.campus, item.slot.day), set()
                ).add(item.slot.period)
            elif item.lesson.mode == Mode.ONLINE:
                fixed_employee_ol.add((item.lesson.campus, item.slot, name))
            continue
        if item.lesson.mode != Mode.FACE:
            continue
        if name in unlock_capable_names(teachers, item.lesson.campus):
            fixed_unlock_pt_periods.setdefault(
                (name, item.lesson.campus, item.slot.day), set()
            ).add(item.slot.period)

    face_vars: dict[tuple[str, str, Slot], list] = {}
    ol_vars: dict[tuple[str, str, Slot], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.teacher not in employees:
            continue
        if lesson.mode == Mode.FACE:
            face_vars.setdefault((lesson.campus, lesson.teacher, slot), []).append(variable)
        elif lesson.mode == Mode.ONLINE:
            ol_vars.setdefault((lesson.campus, lesson.teacher, slot), []).append(variable)

    for (campus, slot), variables in need_vars.items():
        chaperones: list = []
        covered = False
        for employee in employees:
            periods = fixed_employee_periods.get((employee, campus, slot.day), set())
            any_that_day = slot.day in employee_days_with_any.get(employee, ())
            # この校舎にコマあり → 最低6コマ幅。その日コマなし → 出勤日扱いで3〜8
            if periods:
                present = employee_presence(periods, work_day=False)
            elif not any_that_day:
                present = employee_presence(set(), work_day=True)
            else:
                present = set()
            if slot.period in present:
                covered = True
                break
            if (campus, slot, employee) in fixed_employee_ol:
                covered = True
                break
        if not covered:
            for (pt_name, pt_campus, pt_day), periods in fixed_unlock_pt_periods.items():
                if pt_campus != campus or pt_day != slot.day:
                    continue
                if slot.period in expanded_presence(periods):
                    covered = True
                    break
        if covered:
            continue
        for employee in employees:
            for (other_campus, other_teacher, other_slot), other_vars in face_vars.items():
                if other_teacher != employee or other_campus != campus:
                    continue
                if other_slot.day != slot.day:
                    continue
                if other_slot.period == slot.period:
                    chaperones.extend(other_vars)
            for (other_campus, other_teacher, other_slot), other_vars in ol_vars.items():
                if other_teacher != employee or other_campus != campus:
                    continue
                if other_slot == slot:
                    chaperones.extend(other_vars)
        if not chaperones:
            for variable in variables:
                model.add(variable == 0)
            continue
        for variable in variables:
            model.add(sum(chaperones) >= 1).only_enforce_if(variable)


def _apply_ng_rules(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    rules: NgRules,
    teachers: dict[str, Teacher],
    students: dict[str, Student] | None = None,
) -> None:
    """対面の顔合わせNGと、二人きり対面NG／性別付き添い（同時限の他対面／在籍社員）。"""
    student_of = students or {}
    has_gender_alone = any(
        requires_chaperone(
            rules,
            lesson.teacher,
            lesson.student,
            teachers=teachers,
            students=student_of,
        )
        for lesson in lesson_by_id.values()
        if lesson.mode == Mode.FACE
    )
    if not rules.alone_pairs and not rules.meet_pairs and not has_gender_alone:
        return
    employees = employee_names(teachers)
    face_vars: dict[tuple[str, str, Slot], list] = {}
    alone_vars: dict[tuple[str, str, Slot], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.mode != Mode.FACE:
            continue
        face_vars.setdefault((lesson.campus, lesson.teacher, slot), []).append(variable)
        if requires_chaperone(
            rules,
            lesson.teacher,
            lesson.student,
            teachers=teachers,
            students=student_of,
        ):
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
            present = employee_presence(
                fixed_employee_periods.get((employee, campus, slot.day), set()),
                work_day=False,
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


def _campus_presence_rows(
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
) -> dict[tuple[str, date], dict[int, list[tuple[cp_model.IntVar | None, str]]]]:
    """講師は校舎付きコマ、生徒は対面の校舎付きコマだけを日別・時限別に集める。"""
    rows: dict[tuple[str, date], dict[int, list[tuple[cp_model.IntVar | None, str]]]] = {}

    def add(person: str, day: date, period: int, campus: str, variable: cp_model.IntVar | None) -> None:
        if not person or not campus:
            return
        rows.setdefault((person, day), {}).setdefault(period, []).append((variable, campus))

    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if not lesson.campus:
            continue
        add(lesson.teacher, slot.day, slot.period, lesson.campus, variable)
        if lesson.mode == Mode.FACE and lesson.student:
            add(lesson.student, slot.day, slot.period, lesson.campus, variable)
    for item in fixed:
        lesson = item.lesson
        if not lesson.campus:
            continue
        add(lesson.teacher, item.slot.day, item.slot.period, lesson.campus, None)
        if lesson.mode == Mode.FACE and lesson.student:
            add(lesson.student, item.slot.day, item.slot.period, lesson.campus, None)
    return rows


def _forbid_adjacent_campus_pairs(
    model: cp_model.CpModel,
    by_period: dict[int, list[tuple[cp_model.IntVar | None, str]]],
) -> None:
    """隣り合う時限で校舎が違う組み合わせを同時に置かない。"""
    for period in range(1, 8):
        left = by_period.get(period, [])
        right = by_period.get(period + 1, [])
        for left_var, left_campus in left:
            for right_var, right_campus in right:
                if left_campus == right_campus:
                    continue
                if left_var is None and right_var is None:
                    continue
                if left_var is None:
                    model.add(right_var == 0)
                elif right_var is None:
                    model.add(left_var == 0)
                else:
                    model.add(left_var + right_var <= 1)


def _limit_day_campus_blocks(
    model: cp_model.CpModel,
    by_period: dict[int, list[tuple[cp_model.IntVar | None, str]]],
    *,
    name_prefix: str,
) -> cp_model.IntVar | None:
    """1日の校舎は最大2つ、しかも時間順に一方向だけ（往復＝2回移動を禁止）。

    使った校舎が2つなら移動1回としてブールを返す。
    """
    at: dict[tuple[int, str], list[cp_model.IntVar | None]] = {}
    campuses: set[str] = set()
    for period, items in by_period.items():
        for variable, campus in items:
            at.setdefault((period, campus), []).append(variable)
            campuses.add(campus)
    if len(campuses) <= 1:
        return None

    counter = 0

    def any_of(entries: list[cp_model.IntVar | None], label: str) -> cp_model.IntVar:
        nonlocal counter
        variables = [item for item in entries if item is not None]
        fixed_on = any(item is None for item in entries)
        if fixed_on and not variables:
            counter += 1
            flag = model.new_bool_var(f"{name_prefix}{label}{counter}")
            model.add(flag == 1)
            return flag
        if not fixed_on and len(variables) == 1:
            return variables[0]
        counter += 1
        flag = model.new_bool_var(f"{name_prefix}{label}{counter}")
        if variables:
            model.add_max_equality(flag, variables)
        if fixed_on:
            model.add(flag == 1)
        return flag

    used: dict[str, cp_model.IntVar] = {}
    first: dict[str, cp_model.IntVar] = {}
    last: dict[str, cp_model.IntVar] = {}
    occ: dict[str, dict[int, cp_model.IntVar]] = {}
    for campus in campuses:
        periods = sorted({period for period, name in at if name == campus})
        counter += 1
        used_flag = model.new_bool_var(f"{name_prefix}u{counter}")
        used[campus] = used_flag
        period_flags: dict[int, cp_model.IntVar] = {}
        for period in periods:
            flag = any_of(at[(period, campus)], "p")
            period_flags[period] = flag
            model.add_implication(flag, used_flag)
        occ[campus] = period_flags
        if period_flags:
            model.add(sum(period_flags.values()) >= used_flag)
        counter += 1
        first_var = model.new_int_var(1, 8, f"{name_prefix}f{counter}")
        counter += 1
        last_var = model.new_int_var(1, 8, f"{name_prefix}l{counter}")
        first[campus] = first_var
        last[campus] = last_var
        model.add(first_var <= last_var)
        # 未使用のときは範囲をダミーに固定
        model.add(first_var == 1).only_enforce_if(used_flag.Not())
        model.add(last_var == 1).only_enforce_if(used_flag.Not())
        # 使用中は first/last を実際の最小・最大時限へ固定（往復判定のため）
        first_choices = []
        last_choices = []
        for period, flag in period_flags.items():
            model.add(first_var <= period).only_enforce_if(flag)
            model.add(last_var >= period).only_enforce_if(flag)
            counter += 1
            is_first = model.new_bool_var(f"{name_prefix}if{counter}")
            counter += 1
            is_last = model.new_bool_var(f"{name_prefix}il{counter}")
            first_choices.append(is_first)
            last_choices.append(is_last)
            model.add(first_var == period).only_enforce_if(is_first)
            model.add(first_var != period).only_enforce_if(is_first.Not())
            model.add(last_var == period).only_enforce_if(is_last)
            model.add(last_var != period).only_enforce_if(is_last.Not())
            model.add_implication(is_first, flag)
            model.add_implication(is_last, flag)
        model.add(sum(first_choices) == used_flag)
        model.add(sum(last_choices) == used_flag)

    model.add(sum(used.values()) <= 2)

    campus_list = sorted(campuses)
    for index, left in enumerate(campus_list):
        for right in campus_list[index + 1 :]:
            counter += 1
            both = model.new_bool_var(f"{name_prefix}both{counter}")
            model.add_bool_and([used[left], used[right]]).only_enforce_if(both)
            model.add_bool_or([used[left].Not(), used[right].Not()]).only_enforce_if(both.Not())
            counter += 1
            left_then_right = model.new_bool_var(f"{name_prefix}lr{counter}")
            counter += 1
            right_then_left = model.new_bool_var(f"{name_prefix}rl{counter}")
            model.add(last[left] < first[right]).only_enforce_if(left_then_right)
            model.add(last[left] >= first[right]).only_enforce_if(left_then_right.Not())
            model.add(last[right] < first[left]).only_enforce_if(right_then_left)
            model.add(last[right] >= first[left]).only_enforce_if(right_then_left.Not())
            model.add_bool_or([left_then_right, right_then_left, both.Not()])

    counter += 1
    moved = model.new_bool_var(f"{name_prefix}moved{counter}")
    model.add(sum(used.values()) == 2).only_enforce_if(moved)
    model.add(sum(used.values()) <= 1).only_enforce_if(moved.Not())
    return moved


def _apply_campus_travel(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    *,
    campus_pack_scale: float = 1.0,
) -> list:
    """校舎移動は隣コマ禁止、1日1回まで。移動を強く減点し、同校舎デーを厚くする。"""
    scale = max(1.0, float(campus_pack_scale))
    move_penalty = int(round(_CAMPUS_MOVE_PENALTY * scale))
    pack_bonus = int(round(_CAMPUS_DAY_PACK_BONUS * scale))
    mismatch_penalty = int(round(_OL_FACE_MISMATCH_PENALTY * scale))
    rows = _campus_presence_rows(chosen, lesson_by_id, fixed)
    soft: list = []
    index = 0
    for _key, by_period in rows.items():
        _forbid_adjacent_campus_pairs(model, by_period)
        index += 1
        moved = _limit_day_campus_blocks(
            model,
            by_period,
            name_prefix=f"mv{index}_",
        )
        if moved is not None:
            soft.append(moved * -move_penalty)
    soft.extend(
        _ol_face_mismatch_soft_terms(
            model, chosen, lesson_by_id, fixed, mismatch_penalty=mismatch_penalty
        )
    )
    soft.extend(_campus_day_pack_soft_terms(model, rows, pack_bonus=pack_bonus))
    return soft


def _campus_day_pack_soft_terms(
    model: cp_model.CpModel,
    rows: dict[tuple[str, date], dict[int, list[tuple[cp_model.IntVar | None, str]]]],
    *,
    pack_bonus: int = _CAMPUS_DAY_PACK_BONUS,
) -> list:
    """同じ人・同じ日・同じ校舎のコマ同士が同時に入るほど加点する。"""
    buckets: dict[tuple[str, date, str], list[cp_model.IntVar | None]] = {}
    for (person, day), by_period in rows.items():
        for items in by_period.values():
            for variable, campus in items:
                if not campus:
                    continue
                buckets.setdefault((person, day, campus), []).append(variable)

    terms: list = []
    extra = 0
    for entries in buckets.values():
        if len(entries) < 2:
            continue
        for left_i, left in enumerate(entries):
            for right in entries[left_i + 1 :]:
                if left is None and right is None:
                    continue
                extra += 1
                if left is None and right is not None:
                    terms.append(right * pack_bonus)
                    continue
                if right is None and left is not None:
                    terms.append(left * pack_bonus)
                    continue
                both = model.new_bool_var(f"cpack{extra}")
                model.add_bool_and([left, right]).only_enforce_if(both)
                model.add_bool_or([left.Not(), right.Not()]).only_enforce_if(both.Not())
                terms.append(both * pack_bonus)
    return terms


def _ol_face_mismatch_soft_terms(
    model: cp_model.CpModel,
    chosen: dict[tuple[str, Slot], cp_model.IntVar],
    lesson_by_id: dict[str, Lesson],
    fixed: list[Placement],
    *,
    mismatch_penalty: int = _OL_FACE_MISMATCH_PENALTY,
) -> list:
    """同日の対面校舎と違う実施校でOLする組み合わせを減点する。"""
    face: dict[tuple[str, date, str], list] = {}
    online: dict[tuple[str, date, str], list] = {}

    def add(bucket, teacher: str, day: date, campus: str, variable) -> None:
        if not teacher or not campus:
            return
        bucket.setdefault((teacher, day, campus), []).append(variable)

    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.group or not lesson.campus:
            continue
        if lesson.mode == Mode.FACE:
            add(face, lesson.teacher, slot.day, lesson.campus, variable)
        elif lesson.mode == Mode.ONLINE:
            add(online, lesson.teacher, slot.day, lesson.campus, variable)
    for item in fixed:
        lesson = item.lesson
        if lesson.group or not lesson.campus:
            continue
        if lesson.mode == Mode.FACE:
            add(face, lesson.teacher, item.slot.day, lesson.campus, None)
        elif lesson.mode == Mode.ONLINE:
            add(online, lesson.teacher, item.slot.day, lesson.campus, None)

    face_by_day: dict[tuple[str, date], dict[str, list]] = {}
    online_by_day: dict[tuple[str, date], dict[str, list]] = {}
    for key, entries in face.items():
        teacher, day, campus = key
        face_by_day.setdefault((teacher, day), {})[campus] = entries
    for key, entries in online.items():
        teacher, day, campus = key
        online_by_day.setdefault((teacher, day), {})[campus] = entries

    terms: list = []
    extra = 0
    for key, face_map in face_by_day.items():
        ol_map = online_by_day.get(key)
        if not ol_map:
            continue
        for face_campus, face_entries in face_map.items():
            for ol_campus, ol_entries in ol_map.items():
                if ol_campus == face_campus:
                    continue
                for face_var in face_entries:
                    for ol_var in ol_entries:
                        if face_var is None and ol_var is None:
                            continue
                        extra += 1
                        both = model.new_bool_var(f"olfm{extra}")
                        if face_var is None and ol_var is not None:
                            model.add(both == ol_var)
                        elif ol_var is None and face_var is not None:
                            model.add(both == face_var)
                        else:
                            model.add_bool_and([face_var, ol_var]).only_enforce_if(both)
                            model.add_bool_or([face_var.Not(), ol_var.Not()]).only_enforce_if(both.Not())
                        terms.append(both * -mismatch_penalty)
    return terms


def align_online_campus_with_face_day(
    placements: list[Placement],
    *,
    teachers: dict[str, Teacher] | None = None,
    online_desks: dict[str, int] | None = None,
) -> list[Placement]:
    """同じ講師・同じ日の対面実施校にOL実施校を寄せる。"""
    current = list(placements)
    teacher_of = teachers or {}
    desks = online_desks or {}
    by_day: dict[tuple[str, date], list[int]] = {}
    for index, item in enumerate(current):
        if item.lesson.group or not item.slot.period:
            continue
        by_day.setdefault((item.lesson.teacher, item.slot.day), []).append(index)

    for (teacher_name, _day), indexes in by_day.items():
        face_campuses = [
            current[index].lesson.campus
            for index in indexes
            if current[index].lesson.mode == Mode.FACE and current[index].lesson.campus
        ]
        if not face_campuses:
            continue
        target = Counter(face_campuses).most_common(1)[0][0]
        teacher = teacher_of.get(teacher_name)
        if teacher is not None and target not in teacher.work_campuses:
            continue
        for index in indexes:
            item = current[index]
            lesson = item.lesson
            if lesson.mode != Mode.ONLINE or lesson.campus == target:
                continue
            moved = Lesson(
                id=lesson.id,
                student=lesson.student,
                teacher=lesson.teacher,
                subject=lesson.subject,
                mode=lesson.mode,
                campus=target,
                group=lesson.group,
            )
            trial = list(current)
            trial[index] = Placement(moved, item.slot)
            if not _adjacent_campus_ok(trial, index, item.slot):
                continue
            if desks and not ol_desk_ok_for_placements(trial, desks, day=item.slot.day, period=item.slot.period):
                continue
            current[index] = trial[index]
    return current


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
    """同じ校舎・同じ時限のOL卓上限。

    オンライン講師1人につき1卓。加えて、対面と連続して校舎でOLを受ける生徒も1卓使う。
    """
    if not desks:
        return
    fixed_rows = placements_as_rows(fixed)
    # 講師卓: オンライン授業（校舎付き）
    teacher_vars: dict[tuple[str, Slot], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if lesson.mode != Mode.ONLINE or lesson.campus not in desks:
            continue
        teacher_vars.setdefault((lesson.campus, slot), []).append(variable)
    # 生徒卓: その時限にOLがあり、前後の対面がその校舎
    online_by_student_slot: dict[tuple[str, Slot], list] = {}
    face_by_student_slot: dict[tuple[str, Slot, str], list] = {}
    for (lesson_id, slot), variable in chosen.items():
        lesson = lesson_by_id[lesson_id]
        if not lesson.student:
            continue
        if lesson.mode == Mode.ONLINE:
            online_by_student_slot.setdefault((lesson.student, slot), []).append(variable)
        elif lesson.mode == Mode.FACE and lesson.campus in desks:
            face_by_student_slot.setdefault(
                (lesson.student, slot, lesson.campus), []
            ).append(variable)

    slots = {
        slot for (_campus, slot) in teacher_vars
    } | {
        item.slot
        for item in fixed
        if item.lesson.mode == Mode.ONLINE and item.lesson.campus in desks
    } | {
        slot for (_student, slot) in online_by_student_slot
    } | {
        # 対面の隣にOLが来るケース用（固定OLは上で拾う）
        Slot(slot.day, neighbor)
        for (_student, slot, _campus) in face_by_student_slot
        for neighbor in (slot.period - 1, slot.period + 1)
        if 1 <= neighbor <= 8
    }
    campuses = set(desks)
    extra = 0
    from koma.desks import ol_desk_parts

    for campus in campuses:
        limit = desks[campus]
        for slot in slots:
            fixed_teachers, fixed_students = ol_desk_parts(
                fixed_rows, day=slot.day, period=slot.period
            )
            already = len(fixed_teachers.get(campus, ())) + len(fixed_students.get(campus, ()))
            terms = list(teacher_vars.get((campus, slot), ()))

            def _face_vars_for(student_name: str, at=slot, camp=campus) -> list:
                found = []
                for neighbor in (at.period - 1, at.period + 1):
                    if neighbor < 1 or neighbor > 8:
                        continue
                    found.extend(
                        face_by_student_slot.get(
                            (student_name, Slot(at.day, neighbor), camp), ()
                        )
                    )
                return found

            def _fixed_face_adj(student_name: str, at=slot, camp=campus) -> bool:
                return any(
                    item.lesson.student == student_name
                    and item.lesson.mode == Mode.FACE
                    and item.lesson.campus == camp
                    and item.slot.day == at.day
                    and abs(item.slot.period - at.period) == 1
                    for item in fixed
                )

            # 生徒ごとの「この校舎でOL卓を使う」ブール
            seen_students: set[str] = set()
            for (student, online_slot), online_vars in online_by_student_slot.items():
                if online_slot != slot or student in seen_students:
                    continue
                seen_students.add(student)
                face_vars = _face_vars_for(student)
                fixed_face_adj = _fixed_face_adj(student)
                if not face_vars and not fixed_face_adj:
                    continue
                if student in fixed_students.get(campus, ()):
                    # 固定側で already に入っている（可変OLを重ねない）
                    continue
                extra += 1
                desk_used = model.new_bool_var(f"desk{extra}")
                extra += 1
                has_online = model.new_bool_var(f"desk{extra}")
                model.add(sum(online_vars) >= 1).only_enforce_if(has_online)
                model.add(sum(online_vars) == 0).only_enforce_if(has_online.Not())
                if fixed_face_adj:
                    model.add(desk_used == has_online)
                else:
                    extra += 1
                    has_face = model.new_bool_var(f"desk{extra}")
                    model.add(sum(face_vars) >= 1).only_enforce_if(has_face)
                    model.add(sum(face_vars) == 0).only_enforce_if(has_face.Not())
                    model.add_bool_and([has_online, has_face]).only_enforce_if(desk_used)
                    model.add_bool_or([has_online.Not(), has_face.Not()]).only_enforce_if(
                        desk_used.Not()
                    )
                terms.append(desk_used)
            # 固定OL（集団など）+ 可変の隣接対面
            for item in fixed:
                student = item.lesson.student
                if (
                    not student
                    or student in seen_students
                    or item.lesson.mode != Mode.ONLINE
                    or item.slot != slot
                ):
                    continue
                if student in fixed_students.get(campus, ()):
                    continue
                face_vars = _face_vars_for(student)
                if not face_vars:
                    continue
                seen_students.add(student)
                extra += 1
                desk_used = model.new_bool_var(f"desk{extra}")
                extra += 1
                has_face = model.new_bool_var(f"desk{extra}")
                model.add(sum(face_vars) >= 1).only_enforce_if(has_face)
                model.add(sum(face_vars) == 0).only_enforce_if(has_face.Not())
                model.add(desk_used == has_face)
                terms.append(desk_used)
            _forbid_or_limit(model, terms, already, limit)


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
    students: dict[str, Student] | None = None,
    ng: NgRules | None = None,
    relax: bool = False,
    gap_free_holes: int = 1,
    gap_weight: int = _GAP_PENALTY,
    campus_pack_scale: float = 1.0,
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
    student_of = students or {}
    ng_rules = ng or NgRules()
    _apply_student_limits(model, chosen, lesson_by_id, rule_of, fixed_list, relax=relax)
    _apply_must_placements(model, chosen, lesson_by_id, rule_of, fixed_list)
    _apply_teacher_between_gaps(model, chosen, lesson_by_id, teacher_of, fixed_list)
    _apply_ng_rules(
        model, chosen, lesson_by_id, fixed_list, ng_rules, teacher_of, student_of
    )
    _apply_unlock_presence(model, chosen, lesson_by_id, fixed_list, teacher_of)
    _apply_online_campus_mutex(model, chosen, lesson_by_id)
    _apply_online_desks(model, chosen, lesson_by_id, fixed_list, online_desks or {})
    campus_move_soft = _apply_campus_travel(
        model,
        chosen,
        lesson_by_id,
        fixed_list,
        campus_pack_scale=campus_pack_scale,
    )
    if not relax:
        _enforce_scatter(model, chosen, lesson_by_id, spread or {}, fixed_list)

    if chosen:
        objective = []
        objective.extend(campus_move_soft)
        objective.extend(
            _placement_soft_terms(model, chosen, lesson_by_id, rule_of, teacher_of)
        )
        objective.extend(_apply_spread(model, chosen, lesson_by_id, spread or {}, fixed_list))
        objective.extend(
            _student_cover_soft_terms(model, chosen, lesson_by_id, fixed_list)
        )
        objective.extend(
            _subject_cover_soft_terms(model, chosen, lesson_by_id, fixed_list)
        )
        objective.extend(
            _window_soft_terms(model, chosen, lesson_by_id, rule_of, fixed_list)
        )
        objective.extend(
            _must_soft_terms(model, chosen, lesson_by_id, rule_of, fixed_list)
        )
        objective.extend(
            _study_gap_soft_terms(model, chosen, lesson_by_id, rule_of, fixed_list)
        )
        objective.extend(
            _mode_mix_soft_terms(model, chosen, lesson_by_id, rule_of, fixed_list)
        )
        objective.extend(
            _steady_period_soft_terms(model, chosen, lesson_by_id, rule_of, fixed_list)
        )
        objective.extend(
            _same_subject_adjacent_soft_terms(model, chosen, lesson_by_id, fixed_list)
        )
        objective.extend(
            _face_online_adjacent_soft_terms(
                model, chosen, lesson_by_id, fixed_list, spread or {}
            )
        )
        objective.extend(
            _preferred_consecutive_soft_terms(
                model, chosen, lesson_by_id, rule_of, fixed_list
            )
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
    placed_keys = {lesson_choice_key(lesson_id) for lesson_id in placed_ids}

    def _unplaced_lessons() -> list[Lesson]:
        seen: set[str] = set()
        found: list[Lesson] = []
        for lesson in lessons:
            key = lesson_choice_key(lesson.id)
            if key in placed_keys or key in seen:
                continue
            seen.add(key)
            found.append(lesson)
        return found

    unplaced = _unplaced_lessons()
    if not relax and unplaced:
        retry = [lesson for lesson in unplaced if _can_relax(lesson.student, rule_of, spread or {})]
        # 未配置キーの全校舎候補を再試行
        retry_keys = {lesson_choice_key(lesson.id) for lesson in retry}
        retry = [lesson for lesson in lessons if lesson_choice_key(lesson.id) in retry_keys]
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
                students=students,
                ng=ng,
                relax=True,
                gap_free_holes=gap_free_holes,
                gap_weight=gap_weight,
                campus_pack_scale=campus_pack_scale,
            )
            placements = sorted(
                [*placements, *second.placements],
                key=lambda item: (item.slot.day, item.slot.period, item.lesson.student),
            )
            placed_ids.update(item.lesson.id for item in second.placements)
            placed_keys = {lesson_choice_key(lesson_id) for lesson_id in placed_ids}
            unplaced = _unplaced_lessons()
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


def _face_adjacent_campus_clash(items: list[tuple[Lesson, int]]) -> bool:
    """対面の隣コマが別校舎なら真（移動1コマ不足）。"""
    face = [
        (period, lesson.campus)
        for lesson, period in items
        if lesson.mode == Mode.FACE and not lesson.group and lesson.campus
    ]
    face.sort()
    for index in range(len(face) - 1):
        left_period, left_campus = face[index]
        right_period, right_campus = face[index + 1]
        if right_period - left_period == 1 and left_campus != right_campus:
            return True
    return False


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
    # 講師ブロックずらしで、別講師の別校舎対面と連コマになってはいけない
    if _face_adjacent_campus_clash(new) and not _face_adjacent_campus_clash(old):
        return False
    if rule is not None:
        if not _gaps_within_limits(new, rule.max_gap):
            if _gaps_within_limits(old, rule.max_gap):
                return False
            old_gap = _widest_gap({period for _lesson, period in old})
            new_gap = _widest_gap({period for _lesson, period in new})
            if new_gap > old_gap:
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
        day_items = [(current[index].lesson, current[index].slot.period) for index in indexes]
        if _gaps_within_limits(day_items, rule.max_gap):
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
    if not _adjacent_campus_ok(current, index, slot):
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
        if not _adjacent_campus_ok(current, index, slot):
            return False
        return _desk_move_ok(current, index, slot, desks)
    first, second = list(overrides)
    trial = list(current)
    trial[first] = Placement(current[first].lesson, overrides[first])
    trial[second] = Placement(current[second].lesson, overrides[second])
    if not _adjacent_campus_ok(trial, first, overrides[first]):
        return False
    if not _adjacent_campus_ok(trial, second, overrides[second]):
        return False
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
        if field == "student" and lesson.mode != Mode.FACE:
            continue
        points: list[tuple[int, str]] = [(slot.period, lesson.campus)]
        for other_index, item in enumerate(current):
            if other_index == index or item.slot.day != slot.day:
                continue
            other = item.lesson
            other_person = other.student if field == "student" else other.teacher
            if other_person != person or not other.campus:
                continue
            if field == "student" and other.mode != Mode.FACE:
                continue
            if other.campus != lesson.campus and abs(item.slot.period - slot.period) == 1:
                return False
            points.append((item.slot.period, other.campus))
        points.sort()
        sequence: list[str] = []
        for _period, campus in points:
            if not sequence or sequence[-1] != campus:
                sequence.append(campus)
        if len(sequence) - 1 >= 2:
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
    next_rows = list(current)
    for index, slot in proposed.items():
        next_rows[index] = Placement(current[index].lesson, slot)
    days = {slot.day for slot in proposed.values()} | {current[i].slot.day for i in proposed}
    periods = {slot.period for slot in proposed.values()} | {current[i].slot.period for i in proposed}
    for day in days:
        for period in periods:
            if period < 1 or period > 8:
                continue
            if not ol_desk_ok_for_placements(next_rows, desks, day=day, period=period):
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


def placeable_contracts_for_teacher(survey: Survey, teacher_name: str) -> list[Contract]:
    """組版対象の契約だけ（対面は校舎確定済み、OLは講師が紐づいていれば可）。"""
    return [
        contract
        for contract in contracts_for_teacher(survey, teacher_name)
        if (contract.mode == Mode.FACE and contract.face_status == FaceStatus.FIXED)
        or contract.mode == Mode.ONLINE
    ]


def _blocked_group_slots(survey: Survey) -> dict[str, set[Slot]]:
    blocked: dict[str, set[Slot]] = {}
    for session in survey.group_sessions:
        if session.teacher is None:
            continue
        blocked.setdefault(session.teacher.name, set()).add(session.slot)
    return blocked


def _limits_for_refill(limits: dict[str, StudentLimits]) -> dict[str, StudentLimits]:
    """不足埋め用。記入上限は残しつつ、ハード扱いと間コマ0を少し緩める。"""
    from dataclasses import replace

    adjusted: dict[str, StudentLimits] = {}
    for name, rule in limits.items():
        adjusted[name] = replace(
            rule,
            daily_hard=False,
            consecutive_hard=False,
            max_gap=max(rule.max_gap, 1),
        )
    return adjusted


def refill_unplaced_lessons(
    survey: Survey,
    *,
    staff_placements: list[Placement],
    part_placements: list[Placement],
    holidays: dict[str, list[date]] | None = None,
    days: list[date] | None = None,
    seed: int = 1,
    time_limit_seconds: float = 15,
    chunk_size: int = 24,
) -> tuple[list[Placement], list[Placement], int]:
    """配置後に残った個別を、全体の空きへ再埋めする。

    コマ増減のマイナス保留分があれば、ここで契約へ戻してから埋める。
    戻り値は (常勤配置, 非常勤配置, 今回新たに埋めた数)。
    """
    from koma.count_deltas import apply_refill_count_boosts

    apply_refill_count_boosts(survey)
    holiday_days = {name: set(offs) for name, offs in (holidays or {}).items()}
    course_days_list = days or sorted(
        {
            slot.day
            for student in survey.students
            for slot in student.availability
        }
    )
    horizon = [Slot(day, period) for day in course_days_list for period in range(1, 9)]
    students = {student.name: student for student in survey.students}
    teachers = {teacher.name: teacher for teacher in survey.teachers}
    blocked = _blocked_group_slots(survey)
    holds = group_holds(survey.group_sessions)
    staff = list(staff_placements)
    part = list(part_placements)
    fixed: list[Placement] = [*holds, *staff, *part]
    placed_keys = {lesson_choice_key(item.lesson.id) for item in fixed if not item.lesson.group}
    base_limits = {student.name: student.limits for student in survey.students}
    fill_limits = _limits_for_refill(base_limits)
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    ng = getattr(survey, "ng", None)
    desks = survey.course.online_desk_limits

    full_time_roles = {Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER}
    staff_names = {name for name, teacher in teachers.items() if teacher.role in full_time_roles}
    part_names = {
        name
        for name, teacher in teachers.items()
        if teacher.role == Role.PART_TIME and teacher.duties and teacher.availability is not None
    }

    expected_by_teacher: dict[str, list[Lesson]] = {}
    for name in (*staff_names, *part_names):
        lessons = expand_lessons(
            placeable_contracts_for_teacher(survey, name),
            allow_online_campus_choice=True,
        )
        if lessons:
            expected_by_teacher[name] = lessons

    def missing_for(teacher_name: str) -> list[Lesson]:
        own = expected_by_teacher.get(teacher_name, [])
        missing_keys = {
            lesson_choice_key(lesson.id)
            for lesson in own
            if lesson_choice_key(lesson.id) not in placed_keys
        }
        if not missing_keys:
            return []
        return [lesson for lesson in own if lesson_choice_key(lesson.id) in missing_keys]

    def candidates_for(lessons: list[Lesson]) -> dict[str, list[Slot]]:
        found: dict[str, list[Slot]] = {}
        for lesson in lessons:
            teacher = teachers.get(lesson.teacher)
            student = students.get(lesson.student)
            found[lesson.id] = slots_open_for(
                lesson,
                student,
                teacher,
                holiday_days.get(lesson.teacher, set()),
                horizon,
                blocked.get(lesson.teacher),
            )
        return found

    def accept(items: list[Placement], teacher_name: str) -> int:
        nonlocal newly
        if not items:
            return 0
        fixed.extend(items)
        added = 0
        for item in items:
            placed_keys.add(lesson_choice_key(item.lesson.id))
            newly += 1
            added += 1
            if teacher_name in staff_names:
                staff.append(item)
            else:
                part.append(item)
        return added

    newly = 0

    def run_pass(*, relax: bool, size: int, use_fill_limits: bool) -> None:
        limits = fill_limits if use_fill_limits else base_limits
        order = sorted(
            expected_by_teacher,
            key=lambda name: (
                -len({lesson_choice_key(lesson.id) for lesson in missing_for(name)}),
                name,
            ),
        )
        for teacher_name in order:
            leftovers = missing_for(teacher_name)
            if not leftovers:
                continue
            unique: list[Lesson] = []
            seen: set[str] = set()
            cand = candidates_for(leftovers)
            placed_counts = student_placement_counts(fixed)
            for lesson in sorted(
                leftovers,
                key=lambda item: fair_lesson_order_key(item, placed_counts, cand),
            ):
                key = lesson_choice_key(lesson.id)
                if key in seen:
                    continue
                seen.add(key)
                unique.append(lesson)
            teacher = teachers[teacher_name]
            free_holes = 8
            if teacher.role == Role.PART_TIME and teacher.max_wait_total is not None:
                free_holes = max(teacher.max_wait_total, 1)
            for start in range(0, len(unique), size):
                base = unique[start : start + size]
                keys = {lesson_choice_key(lesson.id) for lesson in base}
                chunk = [lesson for lesson in leftovers if lesson_choice_key(lesson.id) in keys]
                result = solve(
                    chunk,
                    candidates_for(chunk),
                    time_limit_seconds=time_limit_seconds,
                    seed=seed,
                    limits=limits,
                    fixed=fixed,
                    spread=spread,
                    online_desks=desks,
                    teachers=teachers,
                    students=students,
                    ng=ng,
                    relax=relax,
                    gap_free_holes=free_holes,
                    gap_weight=0,
                )
                accept(result.placements, teacher_name)

    # 通常制約 → 緩和（散らし外し・上限ソフト）→ 1コマずつ
    run_pass(relax=False, size=chunk_size, use_fill_limits=False)
    run_pass(relax=True, size=chunk_size, use_fill_limits=True)
    run_pass(relax=True, size=1, use_fill_limits=True)
    return staff, part, newly


def classify_unplaced_lessons(
    missing: list[Lesson],
    *,
    open_slots: dict[str, list[Slot]],
    placements: list[Placement],
) -> tuple[list[Lesson], list[Lesson]]:
    """未配置を (衝突型, 日時不一致型) に分ける。

    衝突型: 希望スロットはあるが、同講師／同生徒の既配置と重なる。
    日時不一致型: 希望スロット自体が無い。
    """
    busy_teacher = {(item.lesson.teacher, item.slot) for item in placements if item.slot}
    busy_student = {
        (item.lesson.student, item.slot)
        for item in placements
        if item.slot and item.lesson.student
    }
    clash: list[Lesson] = []
    never: list[Lesson] = []
    for lesson in missing:
        slots = open_slots.get(lesson.id, [])
        if not slots:
            never.append(lesson)
            continue
        free = [
            slot
            for slot in slots
            if (lesson.teacher, slot) not in busy_teacher
            and (lesson.student, slot) not in busy_student
        ]
        if free:
            # 空きマスがあるなら通常 refill 向き。入れ替え対象にはしない。
            continue
        clash.append(lesson)
    return clash, never


def _blockers_on_slot(
    slot: Slot,
    lesson: Lesson,
    by_teacher_slot: dict[tuple[str, Slot], list[Placement]],
    by_student_slot: dict[tuple[str, Slot], list[Placement]],
) -> list[Placement]:
    found: list[Placement] = []
    seen: set[int] = set()
    for item in (
        *by_teacher_slot.get((lesson.teacher, slot), ()),
        *by_student_slot.get((lesson.student, slot), ()),
    ):
        if item.lesson.group:
            continue
        marker = id(item)
        if marker in seen:
            continue
        seen.add(marker)
        # 自分自身の別ID並列は対象外（未配置なので通常は無い）
        if lesson_choice_key(item.lesson.id) == lesson_choice_key(lesson.id):
            continue
        found.append(item)
    return found


def refill_with_local_swaps(
    survey: Survey,
    *,
    staff_placements: list[Placement],
    part_placements: list[Placement],
    holidays: dict[str, list[date]] | None = None,
    days: list[date] | None = None,
    seed: int = 1,
    time_limit_seconds: float = 8,
    max_blockers: int = 2,
    max_attempts: int = 400,
) -> tuple[list[Placement], list[Placement], int]:
    """衝突で入れない未配置を、邪魔コマ1〜2個を退避して局所入れ替えで埋める。

    戻り値は (常勤配置, 非常勤配置, 今回新たに埋めた未配置数)。
    """
    holiday_days = {name: set(offs) for name, offs in (holidays or {}).items()}
    course_days_list = days or sorted(
        {slot.day for student in survey.students for slot in student.availability}
    )
    horizon = [Slot(day, period) for day in course_days_list for period in range(1, 9)]
    students = {student.name: student for student in survey.students}
    teachers = {teacher.name: teacher for teacher in survey.teachers}
    blocked = _blocked_group_slots(survey)
    holds = group_holds(survey.group_sessions)
    staff = list(staff_placements)
    part = list(part_placements)
    movable = [*staff, *part]
    fixed_all: list[Placement] = [*holds, *movable]
    placed_keys = {lesson_choice_key(item.lesson.id) for item in fixed_all if not item.lesson.group}
    base_limits = {student.name: student.limits for student in survey.students}
    fill_limits = _limits_for_refill(base_limits)
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    ng = getattr(survey, "ng", None)
    desks = survey.course.online_desk_limits

    full_time_roles = {Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER}
    staff_names = {name for name, teacher in teachers.items() if teacher.role in full_time_roles}
    part_names = {
        name
        for name, teacher in teachers.items()
        if teacher.role == Role.PART_TIME and teacher.duties and teacher.availability is not None
    }

    expected_by_teacher: dict[str, list[Lesson]] = {}
    for name in (*staff_names, *part_names):
        lessons = expand_lessons(
            placeable_contracts_for_teacher(survey, name),
            allow_online_campus_choice=True,
        )
        if lessons:
            expected_by_teacher[name] = lessons

    def missing_lessons() -> list[Lesson]:
        found: list[Lesson] = []
        seen: set[str] = set()
        for name in sorted(
            expected_by_teacher,
            key=lambda teacher_name: (
                -len(
                    {
                        lesson_choice_key(lesson.id)
                        for lesson in expected_by_teacher[teacher_name]
                        if lesson_choice_key(lesson.id) not in placed_keys
                    }
                ),
                teacher_name,
            ),
        ):
            for lesson in expected_by_teacher[name]:
                key = lesson_choice_key(lesson.id)
                if key in placed_keys or key in seen:
                    continue
                seen.add(key)
                found.append(lesson)
        return found

    def open_for(lesson: Lesson) -> list[Slot]:
        return slots_open_for(
            lesson,
            students.get(lesson.student),
            teachers.get(lesson.teacher),
            holiday_days.get(lesson.teacher, set()),
            horizon,
            blocked.get(lesson.teacher),
        )

    def candidates_for(lessons: list[Lesson]) -> dict[str, list[Slot]]:
        return {lesson.id: open_for(lesson) for lesson in lessons}

    def index_movable() -> tuple[
        dict[tuple[str, Slot], list[Placement]],
        dict[tuple[str, Slot], list[Placement]],
    ]:
        by_teacher: dict[tuple[str, Slot], list[Placement]] = {}
        by_student: dict[tuple[str, Slot], list[Placement]] = {}
        for item in movable:
            if item.lesson.group or not item.slot:
                continue
            by_teacher.setdefault((item.lesson.teacher, item.slot), []).append(item)
            if item.lesson.student:
                by_student.setdefault((item.lesson.student, item.slot), []).append(item)
        return by_teacher, by_student

    def accept_chunk(items: list[Placement], displaced: list[Placement]) -> None:
        nonlocal movable, staff, part, fixed_all
        remove_ids = {id(item) for item in displaced}
        movable = [item for item in movable if id(item) not in remove_ids]
        staff = [item for item in staff if id(item) not in remove_ids]
        part = [item for item in part if id(item) not in remove_ids]
        for item in displaced:
            placed_keys.discard(lesson_choice_key(item.lesson.id))
        for item in items:
            key = lesson_choice_key(item.lesson.id)
            placed_keys.add(key)
            movable.append(item)
            if item.lesson.teacher in staff_names:
                staff.append(item)
            else:
                part.append(item)
        fixed_all = [*holds, *movable]

    newly = 0
    attempts = 0
    # 同じ未配置を何度も試さない
    tried: set[str] = set()

    while attempts < max_attempts:
        missing = missing_lessons()
        if not missing:
            break
        open_map = {lesson.id: open_for(lesson) for lesson in missing}
        clash, _never = classify_unplaced_lessons(
            missing, open_slots=open_map, placements=movable
        )
        clash = [lesson for lesson in clash if lesson_choice_key(lesson.id) not in tried]
        if not clash:
            break
        by_teacher_slot, by_student_slot = index_movable()
        progressed = False
        for lesson in clash:
            key = lesson_choice_key(lesson.id)
            tried.add(key)
            slots = open_map.get(lesson.id, [])
            # 邪魔が少ないスロットから試す
            ranked_slots = sorted(
                slots,
                key=lambda slot: (
                    len(_blockers_on_slot(slot, lesson, by_teacher_slot, by_student_slot)),
                    slot.day.toordinal(),
                    slot.period,
                ),
            )
            for slot in ranked_slots:
                if attempts >= max_attempts:
                    break
                blockers = _blockers_on_slot(slot, lesson, by_teacher_slot, by_student_slot)
                if not blockers or len(blockers) > max_blockers:
                    continue
                attempts += 1
                displaced = blockers
                displaced_keys = {lesson_choice_key(item.lesson.id) for item in displaced}
                remaining_fixed = [
                    item
                    for item in fixed_all
                    if lesson_choice_key(item.lesson.id) not in displaced_keys
                ]
                chunk_lessons = [lesson, *[item.lesson for item in displaced]]
                # OL並列IDが混ざる場合は同じキーで一意化
                unique: list[Lesson] = []
                seen_chunk: set[str] = set()
                for item in chunk_lessons:
                    chunk_key = lesson_choice_key(item.id)
                    if chunk_key in seen_chunk:
                        continue
                    seen_chunk.add(chunk_key)
                    unique.append(item)
                # expand OL campus variants for chunk
                expanded: list[Lesson] = []
                cand: dict[str, list[Slot]] = {}
                for item in unique:
                    variants = [
                        other
                        for other in expected_by_teacher.get(item.teacher, [])
                        if lesson_choice_key(other.id) == lesson_choice_key(item.id)
                    ] or [item]
                    for variant in variants:
                        expanded.append(variant)
                        cand[variant.id] = open_for(variant)
                result = solve(
                    expanded,
                    cand,
                    time_limit_seconds=time_limit_seconds,
                    seed=seed + attempts,
                    limits=fill_limits,
                    fixed=remaining_fixed,
                    spread=spread,
                    online_desks=desks,
                    teachers=teachers,
                    students=students,
                    ng=ng,
                    relax=True,
                    gap_free_holes=8,
                    gap_weight=0,
                )
                placed_now = {lesson_choice_key(item.lesson.id) for item in result.placements}
                if key not in placed_now:
                    continue
                if not displaced_keys.issubset(placed_now):
                    continue
                # 退避分も含め、キーごとに1件だけ残す
                kept: list[Placement] = []
                seen_place: set[str] = set()
                for item in result.placements:
                    place_key = lesson_choice_key(item.lesson.id)
                    if place_key not in seen_chunk or place_key in seen_place:
                        continue
                    seen_place.add(place_key)
                    kept.append(item)
                if key not in seen_place or not displaced_keys.issubset(seen_place):
                    continue
                accept_chunk(kept, displaced)
                newly += 1
                progressed = True
                break
            if progressed:
                break
        if not progressed:
            break

    return staff, part, newly


def refill_by_pulling_into_teacher_holes(
    survey: Survey,
    *,
    staff_placements: list[Placement],
    part_placements: list[Placement],
    holidays: dict[str, list[date]] | None = None,
    days: list[date] | None = None,
    seed: int = 1,
    time_limit_seconds: float = 6,
    max_attempts: int = 300,
) -> tuple[list[Placement], list[Placement], int]:
    """講師の空きへ既存コマを寄せ、空いた枠に未配置を入れる。

    refill で「別日に空きはあるが1日上限などで入れられない」残りや、
    local swap が衝突扱いしないケース向けの追加パス。
    """
    holiday_days = {name: set(offs) for name, offs in (holidays or {}).items()}
    course_days_list = days or sorted(
        {slot.day for student in survey.students for slot in student.availability}
    )
    horizon = [Slot(day, period) for day in course_days_list for period in range(1, 9)]
    students = {student.name: student for student in survey.students}
    teachers = {teacher.name: teacher for teacher in survey.teachers}
    blocked = _blocked_group_slots(survey)
    holds = group_holds(survey.group_sessions)
    staff = list(staff_placements)
    part = list(part_placements)
    movable = [*staff, *part]
    fixed_all: list[Placement] = [*holds, *movable]
    placed_keys = {lesson_choice_key(item.lesson.id) for item in fixed_all if not item.lesson.group}
    base_limits = {student.name: student.limits for student in survey.students}
    # 1日上限などは緩めると「寄せて空ける」意味が薄れるのでベース制約のまま
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    ng = getattr(survey, "ng", None)
    desks = survey.course.online_desk_limits

    full_time_roles = {Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER}
    staff_names = {name for name, teacher in teachers.items() if teacher.role in full_time_roles}
    part_names = {
        name
        for name, teacher in teachers.items()
        if teacher.role == Role.PART_TIME and teacher.duties and teacher.availability is not None
    }

    expected_by_teacher: dict[str, list[Lesson]] = {}
    for name in (*staff_names, *part_names):
        lessons = expand_lessons(
            placeable_contracts_for_teacher(survey, name),
            allow_online_campus_choice=True,
        )
        if lessons:
            expected_by_teacher[name] = lessons

    def missing_lessons() -> list[Lesson]:
        found: list[Lesson] = []
        seen: set[str] = set()
        for name in sorted(
            expected_by_teacher,
            key=lambda teacher_name: (
                -len(
                    {
                        lesson_choice_key(lesson.id)
                        for lesson in expected_by_teacher[teacher_name]
                        if lesson_choice_key(lesson.id) not in placed_keys
                    }
                ),
                teacher_name,
            ),
        ):
            for lesson in expected_by_teacher[name]:
                key = lesson_choice_key(lesson.id)
                if key in placed_keys or key in seen:
                    continue
                seen.add(key)
                found.append(lesson)
        return found

    def open_for(lesson: Lesson) -> list[Slot]:
        return slots_open_for(
            lesson,
            students.get(lesson.student),
            teachers.get(lesson.teacher),
            holiday_days.get(lesson.teacher, set()),
            horizon,
            blocked.get(lesson.teacher),
        )

    def accept_chunk(items: list[Placement], displaced: list[Placement]) -> None:
        nonlocal movable, staff, part, fixed_all
        remove_ids = {id(item) for item in displaced}
        movable = [item for item in movable if id(item) not in remove_ids]
        staff = [item for item in staff if id(item) not in remove_ids]
        part = [item for item in part if id(item) not in remove_ids]
        for item in displaced:
            placed_keys.discard(lesson_choice_key(item.lesson.id))
        for item in items:
            key = lesson_choice_key(item.lesson.id)
            placed_keys.add(key)
            movable.append(item)
            if item.lesson.teacher in staff_names:
                staff.append(item)
            else:
                part.append(item)
        fixed_all = [*holds, *movable]

    newly = 0
    attempts = 0
    tried: set[str] = set()

    while attempts < max_attempts:
        missing = missing_lessons()
        if not missing:
            break
        progressed = False
        for lesson in missing:
            key = lesson_choice_key(lesson.id)
            if key in tried:
                continue
            own = [
                item
                for item in movable
                if item.lesson.teacher == lesson.teacher
                and not item.lesson.group
                and item.slot
            ]
            if not own:
                tried.add(key)
                continue
            open_u = set(open_for(lesson))
            # 未配置が欲しがるマスを空けられる既存から先に試す
            ranked = sorted(
                own,
                key=lambda item: (
                    0 if item.slot in open_u else 1,
                    item.slot.day.toordinal(),
                    item.slot.period,
                ),
            )
            busy_teacher = {(item.lesson.teacher, item.slot) for item in movable}
            holes = [
                slot
                for slot in open_u
                if (lesson.teacher, slot) not in busy_teacher
            ]
            # 穴が無くても「既存をどかして未配置を入れる」は試す
            for blocker in ranked:
                if attempts >= max_attempts:
                    break
                attempts += 1
                displaced = [blocker]
                displaced_key = lesson_choice_key(blocker.lesson.id)
                remaining_fixed = [
                    item
                    for item in fixed_all
                    if lesson_choice_key(item.lesson.id) != displaced_key
                ]
                chunk_lessons = [lesson, blocker.lesson]
                unique: list[Lesson] = []
                seen_chunk: set[str] = set()
                for item in chunk_lessons:
                    chunk_key = lesson_choice_key(item.id)
                    if chunk_key in seen_chunk:
                        continue
                    seen_chunk.add(chunk_key)
                    unique.append(item)
                expanded: list[Lesson] = []
                cand: dict[str, list[Slot]] = {}
                for item in unique:
                    variants = [
                        other
                        for other in expected_by_teacher.get(item.teacher, [])
                        if lesson_choice_key(other.id) == lesson_choice_key(item.id)
                    ] or [item]
                    for variant in variants:
                        expanded.append(variant)
                        # 退避側は元スロット＋講師の空きを優先候補に
                        slots = list(open_for(variant))
                        if lesson_choice_key(variant.id) == displaced_key and holes:
                            prefer = set(holes) | {blocker.slot}
                            slots = sorted(
                                slots,
                                key=lambda slot: (0 if slot in prefer else 1, slot.day, slot.period),
                            )
                        cand[variant.id] = slots
                result = solve(
                    expanded,
                    cand,
                    time_limit_seconds=time_limit_seconds,
                    seed=seed + attempts,
                    limits=base_limits,
                    fixed=remaining_fixed,
                    spread=spread,
                    online_desks=desks,
                    teachers=teachers,
                    students=students,
                    ng=ng,
                    relax=False,
                    gap_free_holes=8,
                    gap_weight=0,
                )
                placed_now = {lesson_choice_key(item.lesson.id) for item in result.placements}
                if key not in placed_now or displaced_key not in placed_now:
                    continue
                kept: list[Placement] = []
                seen_place: set[str] = set()
                for item in result.placements:
                    place_key = lesson_choice_key(item.lesson.id)
                    if place_key not in seen_chunk or place_key in seen_place:
                        continue
                    seen_place.add(place_key)
                    kept.append(item)
                if key not in seen_place or displaced_key not in seen_place:
                    continue
                accept_chunk(kept, displaced)
                newly += 1
                progressed = True
                break
            tried.add(key)
            if progressed:
                break
        if not progressed:
            break

    return staff, part, newly


def online_campus_for(survey: Survey, teacher_name: str) -> str | None:
    teacher = next(teacher for teacher in survey.teachers if teacher.name == teacher_name)
    return decide_online_campus(teacher)
