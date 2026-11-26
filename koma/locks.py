"""カレンダーの🔑ロック。out/locks.json と HTML で共有する。"""

from __future__ import annotations

import json
from pathlib import Path

_SUBJECTS = ("算数", "国語", "理科", "社会", "英語")


def empty_locks() -> dict:
    return {"teachers": [], "students": [], "lessons": [], "subjects": []}


def normalize_locks(raw: dict | None) -> dict:
    data = raw or {}
    return {
        "teachers": sorted({str(name) for name in data.get("teachers") or [] if name}),
        "students": sorted({str(name) for name in data.get("students") or [] if name}),
        "lessons": sorted({str(key) for key in data.get("lessons") or [] if key}),
        "subjects": sorted({str(key) for key in data.get("subjects") or [] if key}),
    }


def locks_path(root: Path, plan: str = "") -> Path:
    root = root.resolve()
    if plan:
        return root / plan / "locks.json"
    return root / "locks.json"


def load_locks(path: Path) -> dict:
    if not path.is_file():
        return empty_locks()
    try:
        return normalize_locks(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, TypeError):
        return empty_locks()


def save_locks(path: Path, locks: dict) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = normalize_locks(locks)
    path.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cleaned


def base_subject(text: str) -> str:
    raw = str(text or "")
    for subject in _SUBJECTS:
        if raw.startswith(subject):
            return subject
    return ""


def lesson_lock_key(entry: dict) -> str:
    return "|".join(
        [
            str(entry.get("kind") or ""),
            str(entry.get("teacher") or ""),
            str(entry.get("student") or ""),
            str(entry.get("subject") or ""),
            str(entry.get("mode") or ""),
            str(entry.get("date") or ""),
            str(entry.get("period") or ""),
        ]
    )


def subject_lock_key(mode: str, name: str, subject: str) -> str:
    base = base_subject(subject) or subject
    return f"{mode}|{name}|{base}"


def entry_is_locked(entry: dict, locks: dict) -> bool:
    """HTML の lessonLocked と同じ判定。"""
    cleaned = normalize_locks(locks)
    teachers = set(cleaned["teachers"])
    students = set(cleaned["students"])
    lessons = set(cleaned["lessons"])
    subjects = set(cleaned["subjects"])
    teacher = entry.get("teacher") or ""
    student = entry.get("student") or ""
    subject = entry.get("subject") or ""
    if teacher in teachers or student in students:
        return True
    if lesson_lock_key(entry) in lessons:
        return True
    base = base_subject(subject) or subject
    if not base:
        return False
    if teacher and subject_lock_key("teacher", teacher, base) in subjects:
        return True
    if student and subject_lock_key("student", student, base) in subjects:
        return True
    return False
