"""時間割xlsx ↔ Placement。既存コマ固定の再埋め／部分再組用。"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from pathlib import Path

from koma.calendar_html import read_timetable
from koma.locks import entry_is_locked
from koma.model import Lesson, Mode, Placement, Role, Slot, Survey
from koma.solve import expand_lessons, lesson_choice_key, placeable_contracts_for_teacher

_FULL_TIME = {Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER}
_INDIVIDUAL = {"常勤個別", "非常勤個別"}


def load_holidays(entries: list[dict]) -> dict[str, list[date]]:
    holidays: dict[str, list[date]] = defaultdict(list)
    for row in entries:
        if row.get("kind") != "公休":
            continue
        teacher = row.get("teacher") or ""
        day = row.get("date") or ""
        if not teacher or not day:
            continue
        holidays[teacher].append(date.fromisoformat(str(day)[:10]))
    return {name: sorted(set(days)) for name, days in holidays.items()}


def individual_entries(entries: list[dict]) -> list[dict]:
    found = []
    for row in entries:
        if row.get("kind") not in _INDIVIDUAL:
            continue
        if not row.get("period") or not row.get("teacher") or not row.get("student"):
            continue
        found.append(row)
    return found


def _mode_of(text: str) -> Mode:
    return Mode.FACE if text == "対面" else Mode.ONLINE


def _bucket_key(student: str, subject: str, mode: Mode) -> tuple[str, str, Mode]:
    return (student, subject, mode)


def placements_from_rows(
    survey: Survey,
    rows: list[dict],
) -> tuple[list[Placement], list[Placement]]:
    """個別行を expand_lessons の ID に紐づけて (常勤, 非常勤) を返す。"""
    teachers = {teacher.name: teacher for teacher in survey.teachers}
    by_teacher_rows: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_teacher_rows[row["teacher"]].append(row)

    staff: list[Placement] = []
    part: list[Placement] = []
    for teacher_name, teacher_rows in by_teacher_rows.items():
        teacher = teachers.get(teacher_name)
        lessons = expand_lessons(
            placeable_contracts_for_teacher(survey, teacher_name),
            allow_online_campus_choice=True,
        )
        buckets: dict[tuple[str, str, Mode], list[Lesson]] = defaultdict(list)
        for lesson in lessons:
            buckets[_bucket_key(lesson.student, lesson.subject, lesson.mode)].append(lesson)
        row_buckets: dict[tuple[str, str, Mode], list[dict]] = defaultdict(list)
        for row in teacher_rows:
            mode = _mode_of(str(row.get("mode") or ""))
            row_buckets[_bucket_key(row["student"], row["subject"], mode)].append(row)
        assigned: list[Placement] = []
        for key, lesson_list in buckets.items():
            matched_rows = list(row_buckets.get(key, []))
            remaining = list(lesson_list)
            unused_rows = list(matched_rows)
            for row in list(unused_rows):
                campus = row.get("campus") or ""
                pick = next((lesson for lesson in remaining if (lesson.campus or "") == campus), None)
                if pick is None and remaining:
                    pick = remaining[0]
                if pick is None:
                    continue
                remaining.remove(pick)
                unused_rows.remove(row)
                slot = Slot(date.fromisoformat(str(row["date"])[:10]), int(row["period"]))
                assigned.append(Placement(pick, slot))
            for index, row in enumerate(unused_rows):
                mode = _mode_of(str(row.get("mode") or ""))
                synthetic = Lesson(
                    id=(
                        f"kept|{teacher_name}|{row['student']}|{row['subject']}|"
                        f"{mode.value}|{index}"
                    ),
                    student=row["student"],
                    teacher=teacher_name,
                    subject=row["subject"],
                    mode=mode,
                    campus=row.get("campus") or "",
                )
                slot = Slot(date.fromisoformat(str(row["date"])[:10]), int(row["period"]))
                assigned.append(Placement(synthetic, slot))
        # 契約に無い余剰バケット
        for key, matched_rows in row_buckets.items():
            if key in buckets:
                continue
            for index, row in enumerate(matched_rows):
                mode = _mode_of(str(row.get("mode") or ""))
                synthetic = Lesson(
                    id=f"extra|{teacher_name}|{key[0]}|{key[1]}|{mode.value}|{index}",
                    student=row["student"],
                    teacher=teacher_name,
                    subject=row["subject"],
                    mode=mode,
                    campus=row.get("campus") or "",
                )
                slot = Slot(date.fromisoformat(str(row["date"])[:10]), int(row["period"]))
                assigned.append(Placement(synthetic, slot))
        role = teacher.role if teacher is not None else Role.PART_TIME
        if role in _FULL_TIME:
            staff.extend(assigned)
        else:
            part.extend(assigned)
    return staff, part


def load_timetable_state(
    path: Path,
    survey: Survey,
) -> tuple[dict[str, list[date]], list[Placement], list[Placement]]:
    entries = read_timetable(path)
    holidays = load_holidays(entries)
    staff, part = placements_from_rows(survey, individual_entries(entries))
    return holidays, staff, part


def locked_and_rebuild_teachers(
    survey: Survey,
    entries: list[dict],
    locks: dict,
) -> tuple[list[Placement], list[Placement], list[str]]:
    """ロック行を固定し、オールロックされていない講師を再組対象にする。

    戻り値: (固定常勤, 固定非常勤, 再組講師名のリスト)
    """
    locked_teacher_names = set(locks.get("teachers") or [])
    locked_rows = [row for row in individual_entries(entries) if entry_is_locked(row, locks)]
    staff, part = placements_from_rows(survey, locked_rows)
    rebuild: list[str] = []
    for teacher in survey.teachers:
        if teacher.name in locked_teacher_names:
            continue
        if not placeable_contracts_for_teacher(survey, teacher.name):
            continue
        rebuild.append(teacher.name)
    # 需要の多い順は呼び出し側で並べ替え可能。ここでは名前順の安定性だけ
    rebuild.sort()
    return staff, part, rebuild
