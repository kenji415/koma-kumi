"""1かたまりのコマだけを解き、結果をJSONで返す。親プロセスが落ちないようにする。"""

import json
import sys
from datetime import date
from pathlib import Path

from koma.model import CampusDuty, Lesson, Mode, Placement, Role, Slot, Student, StudentLimits, Teacher
from koma.ng_pairs import NgRules
from koma.solve import solve
from koma.spread import SpreadProfile


def _role(raw: str) -> Role:
    text = str(raw or "").strip()
    for item in Role:
        if item.value == text:
            return item
    return Role.PART_TIME


def _duties_from_meta(meta: dict | None) -> dict[str, CampusDuty]:
    duties: dict[str, CampusDuty] = {}
    raw = meta or {}
    for campus in raw.get("unlockCampuses") or []:
        if campus:
            duties[str(campus)] = CampusDuty(str(campus), can_unlock=True)
    for campus in raw.get("noUnlockCampuses") or []:
        if campus:
            duties[str(campus)] = CampusDuty(str(campus), can_unlock=False)
    return duties


def main() -> None:
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    lessons = [
        Lesson(
            id=item["id"],
            student=item["student"],
            teacher=item["teacher"],
            subject=item["subject"],
            mode=Mode(item["mode"]),
            campus=item["campus"],
            group=bool(item.get("group")),
        )
        for item in job["lessons"]
    ]
    candidates = {
        lesson_id: [Slot(date.fromisoformat(day), period) for day, period in slots]
        for lesson_id, slots in job["candidates"].items()
    }
    limits = {name: StudentLimits.from_dict(item) for name, item in job.get("limits", {}).items()}
    fixed = [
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
        for item in job.get("fixed", [])
    ]
    spread = {name: SpreadProfile.from_dict(item) for name, item in job.get("spread", {}).items()}
    teachers: dict[str, Teacher] = {}
    for name in job.get("employees") or []:
        teachers[name] = Teacher(name=name, family_name=name, role=Role.EMPLOYEE, duties={})
    for name, meta in (job.get("teacher_meta") or {}).items():
        teachers[name] = Teacher(
            name=name,
            family_name=name,
            role=_role((meta or {}).get("role")),
            duties=_duties_from_meta(meta),
            gender=str((meta or {}).get("gender") or ""),
        )
    students = {
        name: Student(
            name=name,
            source_id=None,
            campuses=(),
            availability={},
            gender=str(gender or ""),
        )
        for name, gender in (job.get("student_genders") or {}).items()
    }
    result = solve(
        lessons,
        candidates,
        time_limit_seconds=job["time_limit"],
        limits=limits,
        fixed=fixed,
        spread=spread,
        online_desks=job.get("online_desks") or {},
        teachers=teachers,
        students=students,
        ng=NgRules.from_payload(job.get("ng")),
        gap_free_holes=job.get("gap_free_holes", 1),
        gap_weight=job.get("gap_weight", 2),
        seed=job.get("seed", 1),
        campus_pack_scale=float(job.get("campus_pack_scale") or 1.0),
    )
    payload = {
        "status": result.status_name,
        "placements": [
            {
                "id": item.lesson.id,
                "student": item.lesson.student,
                "teacher": item.lesson.teacher,
                "subject": item.lesson.subject,
                "mode": item.lesson.mode.value,
                "campus": item.lesson.campus,
                "day": item.slot.day.isoformat(),
                "period": item.slot.period,
            }
            for item in result.placements
        ],
    }
    Path(sys.argv[2]).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
