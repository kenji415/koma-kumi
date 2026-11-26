from koma.locks import (
    empty_locks,
    entry_is_locked,
    lesson_lock_key,
    normalize_locks,
    subject_lock_key,
)


def test_entry_locked_by_teacher_all():
    locks = normalize_locks({"teachers": ["勝山 利信"]})
    entry = {
        "kind": "常勤個別",
        "teacher": "勝山 利信",
        "student": "奥田 康太",
        "subject": "算数",
        "mode": "オンライン",
        "date": "2026-12-30",
        "period": 8,
    }
    assert entry_is_locked(entry, locks)
    assert not entry_is_locked({**entry, "teacher": "別講師"}, locks)


def test_entry_locked_by_lesson_key():
    entry = {
        "kind": "常勤個別",
        "teacher": "勝山 利信",
        "student": "奥田 康太",
        "subject": "算数",
        "mode": "オンライン",
        "date": "2026-12-30",
        "period": 8,
    }
    locks = normalize_locks({"lessons": [lesson_lock_key(entry)]})
    assert entry_is_locked(entry, locks)


def test_entry_locked_by_subject():
    locks = normalize_locks({"subjects": [subject_lock_key("teacher", "勝山 利信", "算数")]})
    entry = {
        "kind": "常勤個別",
        "teacher": "勝山 利信",
        "student": "奥田 康太",
        "subject": "算数",
        "mode": "オンライン",
        "date": "2026-12-30",
        "period": 8,
    }
    assert entry_is_locked(entry, locks)
    assert empty_locks()["teachers"] == []
