"""時間割ブックを、ブラウザで開く週カレンダーにする。"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from koma.campuses import normalize_campus
from koma.load_survey import normalize_name
from koma.model import Mode, Role, Student, Survey

_COLUMNS = ("区分", "講師", "日付", "時限", "生徒", "科目", "形態", "校舎")


def read_timetable(path: Path) -> list[dict]:
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = book.active
        rows = sheet.iter_rows(values_only=True)
        header = [_text(cell) for cell in next(rows)]
        index = {name: pos for pos, name in enumerate(header)}
        missing = [name for name in _COLUMNS if name not in index]
        if missing:
            raise ValueError("時間割に列がありません: " + "、".join(missing))
        entries = []
        for row in rows:
            if row is None or all(cell is None or cell == "" for cell in row):
                continue
            teacher = normalize_name(_text(_at(row, index["講師"])))
            day = _date(_at(row, index["日付"]))
            if not teacher or day is None:
                continue
            entries.append(
                {
                    "kind": _text(_at(row, index["区分"])),
                    "teacher": teacher,
                    "date": day.isoformat(),
                    "period": _period(_at(row, index["時限"])),
                    "student": normalize_name(_text(_at(row, index["生徒"]))),
                    "subject": _text(_at(row, index["科目"])),
                    "mode": _text(_at(row, index["形態"])),
                    "campus": normalize_campus(_text(_at(row, index["校舎"]))),
                }
            )
        return entries
    finally:
        book.close()


def _compact_person(name: str) -> str:
    return normalize_name(name or "").replace(" ", "")


def align_entry_names(entries: list[dict], facts: dict | None) -> None:
    """時間割の氏名をアンケート側の表記へ寄せる（空白有無の食い違いを解消）。"""
    extra = facts or {}
    roster = extra.get("roster") or {}
    canon: dict[str, str] = {}
    for group in (
        roster.get("students") or (),
        roster.get("teachers") or (),
        (extra.get("studentAttrs") or {}).keys(),
        (extra.get("assignedTeachers") or {}).keys(),
        (extra.get("students") or {}).keys(),
    ):
        for name in group:
            key = _compact_person(str(name))
            if key and key not in canon:
                canon[key] = normalize_name(str(name))
    for entry in entries:
        for field in ("student", "teacher"):
            raw = entry.get(field) or ""
            if not raw:
                continue
            matched = canon.get(_compact_person(raw))
            if matched:
                entry[field] = matched


def closed_marks(survey: Survey) -> dict[str, dict[str, list[str]]]:
    """生徒の✕と、非常勤の出勤不可。キーは日付|時限。"""
    students: dict[str, list[str]] = {}
    for student in survey.students:
        marks = [_slot_key(slot) for slot, code in student.availability.items() if code == 0]
        if marks:
            students[student.name] = marks
    teachers: dict[str, list[str]] = {}
    for teacher in survey.teachers:
        if teacher.role != Role.PART_TIME or not teacher.availability:
            continue
        marks = [_slot_key(slot) for slot, code in teacher.availability.items() if code == 0]
        if marks:
            teachers[teacher.name] = marks
    return {"students": students, "teachers": teachers}


def _slot_key(slot) -> str:
    return f"{slot.day.isoformat()}|{slot.period}"


_SUBJECT_ORDER = ("算数", "国語", "理科", "社会", "英語")


def request_lines(students: list[Student]) -> dict[str, list[dict]]:
    """生徒ごとの申し込み。科目・講師で対面とOLを1行にまとめる。"""
    totals: dict[tuple[str, str, str], list[int]] = {}
    for student in students:
        for contract in student.contracts:
            if contract.count <= 0:
                continue
            teacher = contract.teacher.name if contract.teacher is not None else contract.teacher_name
            counts = totals.setdefault((student.name, contract.subject, teacher), [0, 0])
            if contract.mode == Mode.FACE:
                counts[0] += contract.count
            else:
                counts[1] += contract.count
    by_student: dict[str, list[dict]] = {}
    ordered = sorted(totals, key=lambda item: (_subject_rank(item[1]), item[2], item[0]))
    for student, subject, teacher in ordered:
        face, online = totals[student, subject, teacher]
        by_student.setdefault(student, []).append(
            {"subject": subject, "teacher": teacher, "face": face, "online": online}
        )
    return by_student


def student_group_requests(sessions) -> dict[str, dict[str, list[str]]]:
    """生徒ごとの集団・少人数申し込み（種別→まとめたタイトル一覧）。"""
    by_student: dict[str, dict[str, list[str]]] = {}
    for session in sessions or ():
        bucket = _group_kind_bucket(getattr(session, "kind", "") or "")
        title = str(getattr(session, "title", "") or "").strip()
        if not title:
            continue
        for student in getattr(session, "students", ()) or ():
            name = str(student or "").strip()
            if not name:
                continue
            titles = by_student.setdefault(name, {"集団": [], "少人数": []})
            titles[bucket].append(title)
    return {
        name: {
            "集団": compact_group_titles(titles["集団"]),
            "少人数": compact_group_titles(titles["少人数"]),
        }
        for name, titles in by_student.items()
    }


def compact_group_titles(titles: list[str]) -> list[str]:
    """同じ見出しの丸数字をまとめる。例: 6年社会応用➀② / 6年算数基礎②④。"""
    from koma.load_survey import _CIRCLED_DIGITS

    bases: dict[str, list[str]] = {}
    order: list[str] = []
    plain: list[str] = []
    for raw in titles or ():
        text = str(raw or "").strip()
        if not text:
            continue
        base, digit = _group_title_parts(text, _CIRCLED_DIGITS)
        if not digit:
            if text not in plain:
                plain.append(text)
            continue
        if base not in bases:
            bases[base] = []
            order.append(base)
        if digit not in bases[base]:
            bases[base].append(digit)
    out = [
        base
        + "".join(
            sorted(bases[base], key=lambda d: int(_CIRCLED_DIGITS[ord(d)]))
        )
        for base in order
    ]
    out.extend(plain)
    return out


def _group_title_parts(title: str, circled: dict) -> tuple[str, str]:
    text = str(title or "").strip()
    if text and ord(text[-1]) in circled:
        return text[:-1].rstrip(), text[-1]
    return text, ""


def _group_kind_bucket(kind: str) -> str:
    text = str(kind or "").strip()
    if "少人数" in text and "集団" not in text:
        return "少人数"
    if text.startswith("少") and "集団" not in text:
        return "少人数"
    return "集団"


def _subject_rank(subject: str) -> tuple[int, str]:
    if subject in _SUBJECT_ORDER:
        return (_SUBJECT_ORDER.index(subject), subject)
    return (len(_SUBJECT_ORDER), subject)


def group_kind_map(survey: Survey) -> dict[str, str]:
    """集団・少人数のタイトルから種別（集団/少人数）への対応。"""
    return {session.title: session.kind for session in survey.group_sessions}


def write_calendar(
    timetable: Path,
    destination: Path,
    closed: dict | None = None,
    requests: dict | None = None,
    facts: dict | None = None,
    plan: str = "",
    group_kinds: dict[str, str] | None = None,
) -> None:
    from koma.locks import load_locks

    destination.parent.mkdir(parents=True, exist_ok=True)
    merged = dict(facts or {})
    if plan:
        merged["plan"] = plan
    if "locks" not in merged:
        merged["locks"] = load_locks(destination.parent / "locks.json")
    entries = read_timetable(timetable)
    align_entry_names(entries, merged)
    if group_kinds:
        for entry in entries:
            title = entry.get("subject") or ""
            kind = group_kinds.get(title)
            if kind:
                entry["kind"] = kind
    destination.write_text(
        render_calendar(entries, closed, requests, merged),
        encoding="utf-8",
    )


def render_calendar(
    entries: list[dict],
    closed: dict | None = None,
    requests: dict | None = None,
    facts: dict | None = None,
) -> str:
    extra = facts or {}
    payload = {
        "entries": entries,
        "closed": closed or {"students": {}, "teachers": {}},
        "requests": requests or {},
        "codes": {"students": extra.get("students", {}), "teachers": extra.get("teachers", {})},
        "desks": extra.get("desks", {}),
        "campuses": extra.get("campuses", []),
        "roster": extra.get("roster")
        or {"teachers": [], "students": [], "teacherKinds": {}},
        "assignedTeachers": extra.get("assignedTeachers") or {},
        "faceCampuses": extra.get("faceCampuses") or {},
        "teacherMeta": extra.get("teacherMeta") or {},
        "outsideTeacherStudents": extra.get("outsideTeacherStudents") or [],
        "outsideNominations": extra.get("outsideNominations") or {},
        "surveyPendingStudents": extra.get("surveyPendingStudents") or [],
        "surveyPendingTeachers": extra.get("surveyPendingTeachers") or [],
        "studentMessages": extra.get("studentMessages") or {},
        "teacherMessages": extra.get("teacherMessages") or {},
        "studentAttrs": extra.get("studentAttrs") or {},
        "ng": extra.get("ng") or {"alone": [], "meet": []},
        "employees": extra.get("employees") or [],
        "employeeHolidayCount": int(extra.get("employeeHolidayCount") or 0),
        "groupRequests": extra.get("groupRequests") or {},
        "studentGroupRequests": extra.get("studentGroupRequests") or {},
        "studentGenders": extra.get("studentGenders") or {},
        "plan": extra.get("plan", ""),
        "locks": extra.get("locks")
        or {"teachers": [], "students": [], "lessons": [], "subjects": []},
        "logins": extra.get("logins", []),
        "courseName": extra.get("courseName") or "講習",
        "courseStart": extra.get("courseStart") or "",
        "courseEnd": extra.get("courseEnd") or "",
    }
    text = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    return _PAGE.replace("__DATA__", text)


def _at(row: tuple, pos: int):
    if pos >= len(row):
        return None
    return row[pos]


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        return date.fromisoformat(value.strip()[:10])
    return None


def _period(value) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


_PAGE = """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>講習カレンダー</title>
<style>
  :root {
    color-scheme: light;
    --ink: #1c1b19;
    --muted: #6d675f;
    --line: #e3dfd6;
    --paper: #f7f6f3;
    --panel: #fff;
    --accent: #1f3d32;
    --sansu: #d6e6f8;
    --kokugo: #f6d6d4;
    --rika: #f8efc0;
    --shakai: #d7efd4;
    --other: #f4f1ea;
    --ol: #234e86;
    --off: #f3e6e1;
    --off-ink: #8a3d2f;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    color: var(--ink);
    background: var(--paper);
    font: 12px/1.3 "Yu Gothic UI", "Hiragino Sans", "Meiryo", sans-serif;
  }
  button, input { font: inherit; color: inherit; }
  button { cursor: pointer; }
  .app {
    display: grid;
    grid-template-columns: 220px minmax(0, 1fr);
    width: 100%;
    min-height: 100vh;
  }
  aside {
    background: var(--panel);
    border-right: 1px solid var(--line);
    padding: 16px;
    position: sticky;
    top: 0;
    height: 100vh;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  h1 { font-size: 18px; line-height: 1.3; margin: 0; }
  .range { margin: 0; color: var(--muted); font-size: 12px; }
  .modes { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; }
  .modes button, .toolbar button, .edit-tools button, .chip {
    border: 1px solid var(--line);
    background: var(--panel);
    border-radius: 4px;
    padding: 6px 10px;
  }
  .modes button.on, .toolbar button.on, .edit-tools button.on, .chip.on, .person.on {
    background: var(--accent);
    border-color: var(--accent);
    color: #fff;
  }
  #q {
    width: 100%;
    border: 1px solid var(--line);
    border-radius: 4px;
    padding: 8px 10px;
    background: var(--paper);
  }
  #people { overflow: auto; display: flex; flex-direction: column; gap: 2px; }
  .list-label { margin: 0; font-size: 12px; color: var(--muted); }
  .list-label-row {
    display: flex;
    align-items: flex-start;
    gap: 8px;
  }
  .list-label-row .list-label { flex: 1; min-width: 0; }
  #clear-teacher-pick {
    flex: 0 0 auto;
    margin: 0;
    padding: 2px 8px;
    font-size: 11px;
    border: 1px solid #c9c4ba;
    background: #fff;
    color: var(--ink);
    border-radius: 4px;
    cursor: pointer;
    white-space: nowrap;
  }
  #clear-teacher-pick:hover { background: #f3f1ec; }
  #clear-teacher-pick[hidden] { display: none; }
  .person {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    text-align: left;
    border: 1px solid var(--line);
    background: var(--panel);
    border-radius: 4px;
    padding: 6px 8px;
  }
  .person:hover { background: #f3f1ec; }
  .person-row {
    display: flex;
    align-items: center;
    gap: 4px;
  }
  .person-row .person { flex: 1; min-width: 0; }
  .teacher-pick {
    flex: 0 0 auto;
    width: 14px;
    height: 14px;
    margin: 0;
    cursor: pointer;
  }
  .person .nameblock { display: flex; flex-direction: column; min-width: 0; }
  .person .subjects { font-size: 11px; color: var(--muted); }
  .person .counts { display: inline-flex; align-items: baseline; gap: 4px; font-variant-numeric: tabular-nums; }
  .person .count { color: var(--muted); font-size: 12px; white-space: nowrap; }
  .person .short-count { color: #c62828; font-weight: 700; }
  .person .short-count-soft { color: var(--muted); font-weight: 600; }
  .person.on .count, .person.on .subjects { color: #d7e4de; }
  .person.on .short-count { color: #ffcdd2; }
  .person.on .short-count-soft { color: #d7e4de; }
  .person.survey-pending .name { color: #9e9e9e; font-weight: 600; }
  .person.on.survey-pending .name { color: #cfcfcf; }
  .person.teacher-survey-pending .name { color: #9e9e9e; font-weight: 600; }
  .person.on.teacher-survey-pending .name { color: #cfcfcf; }
  .person.outside-teacher .name { color: #1565c0; font-weight: 700; }
  .person.on.outside-teacher .name { color: #90caf9; }
  /* 非常勤で希望が合致せず組み切れない不足・注記は緑 */
  .person .no-overlap-miss {
    color: #2e7d32;
    font-size: 10px;
    font-weight: 700;
    margin-left: 3px;
  }
  .person.on .no-overlap-miss { color: #c8e6c9; }
  .person.physically-short .short-count,
  .person.physically-short .short-count-soft { color: #2e7d32; font-weight: 700; }
  .person.on.physically-short .short-count,
  .person.on.physically-short .short-count-soft { color: #c8e6c9; }
  .person .tight-avail {
    color: #1565c0;
    font-size: 10px;
    font-weight: 600;
    margin-left: 3px;
  }
  .person.on .tight-avail { color: #90caf9; }
  .person .avail-miss,
  .person .request-miss,
  .person .survey-miss {
    color: #ef6c00;
    font-size: 10px;
    font-weight: 600;
    margin-left: 3px;
  }
  .person .survey-miss { color: #757575; }
  .person.on .avail-miss,
  .person.on .request-miss { color: #ffcc80; }
  .person.on .survey-miss { color: #bdbdbd; }
  .request .teacher-outside { color: #1565c0; font-weight: 700; }
  .request .teacher-no-overlap { color: #2e7d32; font-weight: 700; }
  .request .teacher-link {
    cursor: pointer;
    text-decoration: underline;
    text-underline-offset: 2px;
  }
  .request .teacher-link:hover { filter: brightness(0.85); }
  main {
    padding: 10px 12px;
    min-width: 0;
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 12px 0; }
  .who-pick { display: flex; align-items: center; gap: 8px; font-weight: 700; }
  .person-campuses { font-size: 13px; color: var(--muted); font-weight: 700; }
  .teacher-wait-caps {
    font-size: 11px;
    color: var(--muted);
    line-height: 1.25;
    white-space: nowrap;
  }
  .teacher-wait-caps[hidden] { display: none !important; }
  .attr-caps {
    font-size: 11px;
    color: var(--muted);
    line-height: 1.25;
    white-space: nowrap;
  }
  .attr-caps[hidden] { display: none !important; }
  .who-pick select {
    font: inherit;
    font-weight: 400;
    width: min(280px, 42vw);
    max-width: 100%;
    padding: 4px 6px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
  }
  .request {
    display: grid;
    grid-template-columns: max-content repeat(var(--request-cols, 1), minmax(8em, max-content));
    column-gap: 12px;
    row-gap: 2px;
    align-items: baseline;
    margin: 0 0 6px;
    padding: 4px 8px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
    font-size: 11px;
    line-height: 1.35;
  }
  .request-row { display: contents; }
  .request-title { color: var(--muted); white-space: nowrap; }
  .request-cell { white-space: nowrap; }
  .request .count-short { color: #c62828; font-weight: 700; }
  .request .count-over { color: #1565c0; font-weight: 700; }
  .request-group-line {
    grid-column: 1 / -1;
    margin-top: 4px;
    color: var(--muted);
    font-size: 13px;
    line-height: 1.4;
    white-space: normal;
  }
  .card, .who, .meta, .subject { overflow-wrap: anywhere; }
  .sheet {
    overflow-x: clip;
    overflow-y: auto;
    flex: 1;
    min-height: 0;
    border: 1px solid var(--line);
    background: var(--panel);
  }
  .student-message, .teacher-message {
    margin-top: 8px;
    padding: 4px 2px 2px;
    font-size: 11px;
    line-height: 1.35;
    color: var(--muted);
    white-space: normal;
  }
  .grid {
    display: grid;
    grid-template-columns: 52px repeat(8, minmax(0, 1fr));
    width: 100%;
  }
  .head, .date, .cell {
    border-right: 1px solid var(--line);
    border-bottom: 1px solid var(--line);
    min-width: 0;
    padding: 3px 2px;
  }
  .head, .date { background: #fbfaf8; }
  .head {
    position: sticky;
    top: 0;
    z-index: 2;
    min-height: 26px;
    text-align: center;
    font-weight: 700;
    font-size: 12px;
  }
  .head.corner { left: 0; z-index: 3; }
  .date {
    position: sticky;
    left: 0;
    z-index: 1;
    min-height: 36px;
  }
  .date .day { display: block; font-size: 12px; font-weight: 700; }
  .date .wd, .date .tag { display: block; font-size: 10px; color: var(--muted); }
  .date.off, .cell.off { background: var(--off); }
  .date.off .tag { color: var(--off-ink); font-weight: 700; }
  /* 閉じは濃い灰、空きは白。紙色だと閉じと区別がつかない */
  .cell.closed { background: #cfcfcf; }
  /* 生徒 code=2（OLのみ可）の空き。白地のまま右上に印 */
  .cell.ol-only { position: relative; }
  .cell.ol-only::before {
    content: "▴";
    position: absolute;
    top: 0;
    right: 1px;
    z-index: 1;
    font-size: 9px;
    line-height: 1;
    color: #5a6570;
    pointer-events: none;
  }
  .cell.add-blocked {
    position: relative;
    background: #d8d6d2;
  }
  .cell.add-blocked::after {
    content: "";
    position: absolute;
    inset: 0;
    background: rgba(70, 68, 64, 0.28);
    pointer-events: none;
    z-index: 2;
  }
  .cell.student-open {
    position: relative;
    background: #dff3ec;
    box-shadow: inset 0 0 0 2px #3d8f78;
  }
  .cell.student-open.add-blocked {
    background: #dff3ec;
    box-shadow: inset 0 0 0 2px #3d8f78;
  }
  .cell.student-open.add-blocked::after { display: none; }
  .cell.can-move.student-open {
    box-shadow: inset 0 0 0 2px #f0a8b8;
  }
  .cell { min-height: 36px; background: #ffffff; }
  .card { position: relative; border-radius: 3px; padding: 2px 3px; margin-bottom: 2px; cursor: pointer; }
  .card:last-child { margin-bottom: 0; }
  .grid.focusing .card:not(.on) { opacity: 0.16; }
  .grid.focusing .card.on { outline: 2px solid var(--accent); outline-offset: 1px; }
  .card.sansu { background: var(--sansu); }
  .card.kokugo { background: var(--kokugo); }
  .card.rika { background: var(--rika); }
  .card.shakai { background: var(--shakai); }
  .card.other { background: var(--other); }
  .card.group.sansu { background: color-mix(in srgb, var(--sansu) 58%, #8a9098 42%); }
  .card.group.kokugo { background: color-mix(in srgb, var(--kokugo) 58%, #8a9098 42%); }
  .card.group.rika { background: color-mix(in srgb, var(--rika) 58%, #8a9098 42%); }
  .card.group.shakai { background: color-mix(in srgb, var(--shakai) 58%, #8a9098 42%); }
  .card.group.other { background: color-mix(in srgb, var(--other) 58%, #8a9098 42%); }
  .subject { font-weight: 700; font-size: 11px; line-height: 1.25; }
  .who { font-size: 11px; font-weight: 700; line-height: 1.25; }
  .who.short-lessons { color: #c62828; }
  .who.drag { cursor: grab; }
  .cell.drop-ok { box-shadow: inset 0 0 0 2px var(--accent); }
  .cell.drop-no { cursor: not-allowed; }
  #move-note { font-size: 12px; color: var(--muted); }
  #slot-candidates {
    display: block;
    flex: 1 1 100%;
    margin-top: 2px;
    font-size: 12px;
    line-height: 1.35;
    color: var(--ink);
  }
  #slot-candidates[hidden] { display: none; }
  #slot-candidates .slot-label { color: var(--muted); font-weight: 600; }
  #slot-candidates .slot-short { color: #c62828; font-weight: 700; }
  #slot-candidates button.slot-cand {
    appearance: none;
    border: 0;
    background: transparent;
    padding: 0;
    margin: 0;
    font: inherit;
    color: inherit;
    cursor: pointer;
    text-decoration: underline;
    text-underline-offset: 2px;
  }
  #slot-candidates button.slot-cand.short {
    color: #c62828;
    font-weight: 700;
  }
  #slot-candidates button.slot-cand.impossible,
  #slot-candidates .slot-cand-impossible {
    color: #2e7d32;
    font-weight: 700;
  }
  #slot-candidates button.slot-cand.move {
    color: #1565c0;
  }
  #slot-candidates button.slot-cand:hover { opacity: 0.75; }
  .cell.slot-hint-on { box-shadow: inset 0 0 0 2px var(--accent); }
  .meta { font-size: 10px; line-height: 1.25; color: var(--muted); }
  .ol { color: var(--ol); font-weight: 700; }
  .card.travel {
    background: color-mix(in srgb, #8a9098 22%, #f3f1ec);
    color: #5c5852;
    cursor: inherit;
    pointer-events: none;
    text-align: center;
    font-weight: 700;
    font-size: 11px;
  }
  .legend { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-top: 8px; font-size: 12px; color: var(--muted); }
  .edit-tools { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; width: 100%; }
  .edit-locks { margin-left: auto; display: inline-flex; flex-wrap: wrap; gap: 4px; align-items: center; }
  .edit-props {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 4px;
    align-items: center;
  }
  .edit-props[hidden] { display: none !important; }
  .edit-props select {
    font: inherit;
    font-size: 12px;
    border: 1px solid var(--line);
    background: #fff;
    color: var(--ink);
    padding: 4px 6px;
    min-height: 2em;
  }
  .lock-btn { font-weight: 700; }
  .lock-btn.lock-lesson { color: var(--ink); }
  .lock-btn.lock-subject { color: #1565c0; }
  .lock-btn.lock-all { color: #c62828; }
  .lock-btn.on.lock-lesson { background: #e8e6e1; }
  .lock-btn.on.lock-subject { background: #e3f2fd; }
  .lock-btn.on.lock-all { background: #ffebee; }
  .person .lock-mark { color: #8a6d3b; font-size: 12px; }
  .person.on .lock-mark { color: #f5e6b8; }
  .card.locked { opacity: 0.92; }
  .card.locked::after {
    content: "🔒";
    position: absolute;
    right: 4px;
    top: 2px;
    font-size: 10px;
  }
  .card.unlock-missing::before {
    content: "";
    position: absolute;
    inset: 0;
    background: rgba(198, 40, 40, 0.18);
    pointer-events: none;
    border-radius: inherit;
  }
  .card.picked { outline: 2px solid var(--accent); outline-offset: 1px; }
  .date .tag.picked { outline: 2px solid var(--accent); outline-offset: 1px; }
  .date .tag.can-pick { cursor: pointer; text-decoration: underline; text-underline-offset: 2px; }
  .cell.can-move, .cell.slot-pick, .date.can-move { box-shadow: inset 0 0 0 2px #f0a8b8; cursor: pointer; }
  .cell.can-displace { box-shadow: inset 0 0 0 2px #1565c0; cursor: pointer; }
  .card.can-swap, .card.can-fill, .card.can-delete, .date .tag.can-delete { outline: 2px solid #f0a8b8; outline-offset: -1px; }
  .card.displacing { outline: 2px solid #1565c0; outline-offset: -1px; }
  .add-panel {
    display: flex;
    flex-wrap: wrap;
    align-items: end;
    gap: 8px 10px;
    margin: 8px 0 0;
    padding: 8px 10px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
  }
  .add-panel[hidden] { display: none !important; }
  .add-panel label {
    display: grid;
    gap: 2px;
    font-size: 11px;
    color: var(--muted);
  }
  .add-panel input, .add-panel select {
    font: inherit;
    font-size: 12px;
    padding: 4px 6px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
    color: var(--ink);
    min-width: 7.5em;
  }
  .add-panel .add-hint { margin: 0; font-size: 12px; color: var(--muted); flex: 1 1 180px; }
  .add-panel .login-error { min-height: 0; margin: 0; flex: 1 1 100%; }
  .attr-panel {
    display: grid;
    gap: 8px;
    margin: 8px 0 0;
    padding: 10px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
  }
  .attr-panel[hidden] { display: none !important; }
  .attr-panel h2 { margin: 0; font-size: 14px; }
  .attr-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
    gap: 8px 12px;
  }
  .attr-grid label { display: grid; gap: 3px; font-size: 12px; font-weight: 700; }
  .attr-grid label[hidden] { display: none !important; }
  .attr-grid .guide { font-size: 10px; font-weight: 400; color: var(--muted); line-height: 1.35; }
  .attr-grid select, .attr-grid input, .attr-grid textarea {
    font: inherit;
    font-weight: 400;
    padding: 5px 6px;
    border: 1px solid var(--line);
    border-radius: 4px;
  }
  .attr-grid textarea {
    min-height: 4.5em;
    resize: vertical;
    line-height: 1.35;
  }
  .attr-grid .attr-notes {
    grid-column: span 2;
  }
  .attr-ng {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 10px;
    font-weight: 400;
  }
  .attr-ng label { display: inline-flex; align-items: center; gap: 4px; font-weight: 400; }
  .attr-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .attr-actions .login-error { margin: 0; }
  .attr-actions .login-error.is-ok { color: #1a5fb4; }
  .attr-actions .login-error.is-busy { color: var(--muted); }
  .attr-message {
    margin: 2px 0 0;
    font-size: 11px;
    line-height: 1.35;
    color: var(--muted);
    white-space: normal;
  }
  .attr-message strong {
    font-weight: 700;
    color: var(--ink);
    margin-right: 0.4em;
  }
  .swatch { display: inline-block; width: 10px; height: 10px; margin-right: 4px; vertical-align: -1px; border: 1px solid var(--line); }
  .swatch.sansu { background: var(--sansu); }
  .swatch.kokugo { background: var(--kokugo); }
  .swatch.rika { background: var(--rika); }
  .swatch.shakai { background: var(--shakai); }
  .swatch.off { background: var(--off-ink); }
  .swatch.closed { background: #cfcfcf; }
  @media (max-width: 800px) {
    .app { grid-template-columns: 1fr; }
    aside { position: static; height: auto; max-height: 280px; }
    main { height: auto; overflow: visible; }
    .sheet { max-height: 70vh; }
  }
  @media print {
    @page { size: A4 landscape; margin: 8mm; }
    * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    body { background: #fff; }
    .app { display: block; min-height: 0; }
    aside, .who-pick, #prev-person, #next-person, #clear-focus, #print, #move-note, .edit-tools { display: none !important; }
    main { height: auto; overflow: visible; padding: 0; display: block; }
    .legend { margin: 0 0 6px; }
    .sheet { overflow: visible; max-height: none; border: none; }
    .head, .date { position: static; }
    .grid.focusing .card:not(.on) { opacity: 1; outline: none; }
    .cell.can-move, .cell.slot-pick, .cell.can-displace, .cell.student-open, .date.can-move { box-shadow: none; }
    .card.can-swap, .card.can-fill, .card.can-delete, .card.displacing { outline: none; }
  }
  .login-gate {
    position: fixed;
    inset: 0;
    z-index: 40;
    display: flex;
    align-items: center;
    justify-content: center;
    background: rgba(40, 36, 30, 0.45);
  }
  .login-gate[hidden] { display: none; }
  .login-card {
    width: min(360px, 92vw);
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 20px 18px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.18);
  }
  .login-card h2 { margin: 0; font-size: 18px; }
  .login-card label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
  .login-card select, .login-card input {
    font: inherit;
    padding: 8px 10px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
  }
  .login-card .login-actions { display: flex; gap: 8px; }
  .login-card .login-hint { margin: 0; font-size: 12px; color: var(--muted); }
  .login-card .login-error { min-height: 1.2em; color: #a33; font-size: 13px; margin: 0; }
  .session-bar {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 12px;
    color: var(--muted);
  }
  .session-bar strong { color: var(--ink); font-weight: 700; }
  .plan-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
  }
  .plan-actions button {
    font: inherit;
    font-size: 12px;
    border: 1px solid var(--line);
    background: #fff;
    color: var(--ink);
    padding: 4px 8px;
    cursor: pointer;
  }
  .plan-actions button:disabled {
    opacity: 0.45;
    cursor: default;
  }
  @media print {
    .login-gate, .add-panel, .session-bar, .plan-actions { display: none !important; }
  }
</style>
</head>
<body>
<div class="login-gate" id="login-gate" hidden>
  <form class="login-card" id="login-form">
    <h2>ログイン</h2>
    <label>ユーザー名
      <input id="login-username" type="text" autocomplete="username" required>
    </label>
    <label>パスワード
      <input id="login-password" type="password" autocomplete="current-password" required>
    </label>
    <p class="login-hint">閲覧のみの人は、パスワードにユーザー名と同じ文字を入れてください。</p>
    <p class="login-error" id="login-error"></p>
    <div class="login-actions">
      <button type="submit" id="login-submit">ログイン</button>
    </div>
  </form>
</div>
<div class="app">
  <aside>
    <div>
      <h1>講習カレンダー</h1>
      <p class="range" id="range"></p>
      <div class="session-bar" id="session-bar" hidden>
        <span><strong id="session-name"></strong>（<span id="session-role"></span>）</span>
        <button type="button" id="logout">ログアウト</button>
      </div>
      <div class="plan-actions" id="plan-actions" hidden>
        <button type="button" id="save-as">別名で保存</button>
      </div>
    </div>
    <div class="modes">
      <button type="button" id="mode-teacher" class="on">講師</button>
      <button type="button" id="mode-student">生徒</button>
    </div>
    <input id="q" type="search" placeholder="名前で探す" autocomplete="off">
    <div class="list-label-row">
      <p class="list-label" id="list-label">名前をクリックすると切り替わります</p>
      <button type="button" id="clear-teacher-pick" hidden>チェックを外す</button>
    </div>
    <div id="people"></div>
  </aside>
  <main>
    <div class="legend">
      <div class="edit-tools" id="edit-tools">
        <button type="button" id="edit-toggle">編集</button>
        <button type="button" id="timetable-copy" hidden>時間割コピー</button>
        <button type="button" id="edit-move" hidden>移動</button>
        <button type="button" id="edit-copy" hidden>コピー</button>
        <button type="button" id="edit-delete" hidden>削除</button>
        <button type="button" id="edit-add" hidden>新規</button>
        <button type="button" id="edit-duty" hidden>勤務on/off</button>
        <button type="button" id="edit-attend" hidden>通塾on/off</button>
        <span class="edit-props" id="edit-props" hidden>
          <select id="edit-subject" title="科目" aria-label="科目"></select>
          <select id="edit-mode" title="形態" aria-label="形態"></select>
          <select id="edit-campus" title="校舎" aria-label="校舎"></select>
        </span>
        <span class="edit-locks">
          <button type="button" id="lock-lesson" class="lock-btn lock-lesson" hidden title="選択中のコマだけロック">🔑コマ</button>
          <button type="button" id="lock-subject" class="lock-btn lock-subject" hidden title="選択中の科目をロック">🔑科目</button>
          <button type="button" id="lock-all" class="lock-btn lock-all" hidden title="表示中の講師・生徒をすべてロック">🔑all</button>
        </span>
      </div>
    </div>
    <form class="add-panel" id="add-panel" hidden>
      <label>講師
        <input id="add-teacher" list="add-teacher-list" autocomplete="off">
      </label>
      <datalist id="add-teacher-list"></datalist>
      <label>生徒
        <input id="add-student" list="add-student-list" autocomplete="off">
      </label>
      <datalist id="add-student-list"></datalist>
      <label>科目
        <select id="add-subject"></select>
      </label>
      <label>形態
        <select id="add-mode"></select>
      </label>
      <label>校舎
        <select id="add-campus"></select>
      </label>
      <p class="add-hint" id="add-hint">内容を入れると、置けるマスが赤枠になります</p>
      <p class="login-error" id="add-error"></p>
    </form>
    <div class="toolbar">
      <label class="who-pick">表示
        <select id="who"></select>
      </label>
      <button type="button" id="prev-person">前の講師</button>
      <button type="button" id="next-person">次の講師</button>
      <span class="person-campuses" id="person-campuses" hidden></span>
      <button type="button" id="print">印刷</button>
      <span class="teacher-wait-caps" id="teacher-wait-caps" hidden></span>
      <button type="button" id="attr-open" hidden>属性を編集</button>
      <span class="attr-caps" id="attr-caps" hidden></span>
      <button type="button" id="clear-focus" hidden>強調を解除</button>
      <span id="move-note"></span>
      <div id="slot-candidates" hidden></div>
    </div>
    <form class="attr-panel" id="attr-panel" hidden>
      <h2 id="attr-title">生徒属性</h2>
      <div class="attr-grid">
        <label>連続上限
          <span class="guide">一日の中で連続して受けられるコマの上限（2限・3限・4限など）。空欄なら最大2コマ連続までとします。</span>
          <select id="attr-consecutive"></select>
        </label>
        <label>1日上限
          <span class="guide">1日のなかで受講できる最大コマ数です（空きコマや自習を含めない）。</span>
          <select id="attr-daily"></select>
        </label>
        <label>校舎移動
          <span class="guide">校舎を移動しての受講が可能かどうか（例: 2限代々木校→3限移動→4限四谷校）。</span>
          <select id="attr-campus"></select>
        </label>
        <label>対面OL同日受講
          <span class="guide">対面とOLの同日受講が可能かどうか（例: 四谷対面2限→OL3限、代々木対面4限→帰宅→OL6限）。</span>
          <select id="attr-mixed"></select>
        </label>
        <label>連コマNG科目
          <span class="guide">2コマ続けるのが厳しい科目があれば選んでください（複数可）。</span>
          <div class="attr-ng" id="attr-ng"></div>
        </label>
        <label id="attr-alone-ng-wrap" hidden>二人きり対面NG
          <span class="guide">申し込みのある講師から選びます。選んだ講師との対面が二人きりにならないようにします。</span>
          <div class="attr-ng" id="attr-alone-ng"></div>
          <span class="guide" id="attr-alone-ng-empty" hidden>申し込み講師がありません</span>
        </label>
        <label>期限日
          <span class="guide">テスト日程があり、試験日までに受講を終えたいケースで入力します。</span>
          <input id="attr-deadline" type="date">
        </label>
        <label id="attr-strength-wrap" hidden>期限の強さ
          <span class="guide">ご家庭からの要望が強くない場合は「希望」、強い場合は「必須」。</span>
          <select id="attr-strength"></select>
        </label>
        <label>空きコマ上限
          <span class="guide">対面同士のあいだの空きの限界です。未入力なら最大1コマ。空き不可なら0。対面↔OL・OL同士は最大5コマ（またはこの上限の大きい方）まで可。希望の幅はコマ間自習へ。</span>
          <select id="attr-gap"></select>
        </label>
        <label>通塾頻度
          <span class="guide">分散したいなら散らす、まとめたいなら固める。特に要望がなければほどほど。</span>
          <select id="attr-attendance"></select>
        </label>
        <label class="attr-notes">注意事項
          <span class="guide">スタッフ向けの申し送り。生徒属性シートの「注意事項」列に保存されます。</span>
          <textarea id="attr-notes" rows="3"></textarea>
        </label>
      </div>
      <div class="attr-actions">
        <button type="button" id="attr-save">保存（入力完了）</button>
        <button type="button" id="attr-cancel">閉じる</button>
        <span class="login-error" id="attr-error"></span>
      </div>
      <p class="attr-message" id="attr-message" hidden><strong>message</strong><span id="attr-message-text"></span></p>
    </form>
    <div class="request" id="request" hidden></div>
    <div class="sheet" id="board"></div>
    <div class="student-message" id="student-message" hidden></div>
    <div class="teacher-message" id="teacher-message" hidden></div>
  </main>
</div>
<script id="schedule" type="application/json">__DATA__</script>
<script>
const PAYLOAD = JSON.parse(document.getElementById("schedule").textContent);
const DATA = PAYLOAD.entries;
const CLOSED = PAYLOAD.closed || { students: {}, teachers: {} };
const REQUESTS = PAYLOAD.requests || {};
const CODES = PAYLOAD.codes || { students: {}, teachers: {} };
const DESKS = PAYLOAD.desks || {};
const CAMPUSES = PAYLOAD.campuses || [];
const ROSTER = PAYLOAD.roster || { teachers: [], students: [], teacherKinds: {} };
const ASSIGNED_TEACHERS = PAYLOAD.assignedTeachers || {};
const FACE_CAMPUSES = PAYLOAD.faceCampuses || {};
const TEACHER_META = PAYLOAD.teacherMeta || {};
const OUTSIDE_TEACHER_STUDENTS = new Set(PAYLOAD.outsideTeacherStudents || []);
const OUTSIDE_NOMINATIONS = PAYLOAD.outsideNominations || {};
const SURVEY_PENDING_STUDENTS = new Set(PAYLOAD.surveyPendingStudents || []);
const SURVEY_PENDING_TEACHERS = new Set(PAYLOAD.surveyPendingTeachers || []);
const STUDENT_MESSAGES = PAYLOAD.studentMessages || {};
const TEACHER_MESSAGES = PAYLOAD.teacherMessages || {};
let STUDENT_ATTRS = PAYLOAD.studentAttrs || {};
let NG = PAYLOAD.ng || { alone: [], meet: [] };
const EMPLOYEES = new Set(PAYLOAD.employees || []);
const STUDENT_GENDERS = PAYLOAD.studentGenders || {};
const EMPLOYEE_HOLIDAY_COUNT = Number(PAYLOAD.employeeHolidayCount || 0);
const GROUP_REQUESTS = PAYLOAD.groupRequests || {};
const STUDENT_GROUP_REQUESTS = PAYLOAD.studentGroupRequests || {};
const GENDER_ALONE_MESSAGE =
  "非常勤の男講師と女生徒の対面は、同校舎同時限に他の対面講師か在籍社員が必要です";
const EXPLICIT_ALONE_MESSAGE =
  "二人きり対面NGのため、同校舎同時限に他の対面講師か在籍社員が必要です";
const PLAN = PAYLOAD.plan || "";
const LOGINS = PAYLOAD.logins || [];
const MODES = ["対面", "オンライン"];
const ATTR_YES_NO = ["なし", "あり"];
const ATTR_STRENGTH = ["", "希望", "必須"];
const ATTR_ATTENDANCE = ["ほどほど", "固める", "散らす"];
let attrStudent = "";
let attrBaseline = "";
let attrSaving = false;
const MANUAL_KEY = PLAN ? "koma-manual-moves:" + PLAN : "koma-manual-moves";
const DELETE_KEY = PLAN ? "koma-manual-deletes:" + PLAN : "koma-manual-deletes";
const LOCK_KEY = PLAN ? "koma-manual-locks:" + PLAN : "koma-manual-locks";
const SESSION_KEY = PLAN ? "koma-login:" + PLAN : "koma-login";
const ADD_DRAFT_KEY = PLAN ? "koma-add-draft:" + PLAN : "koma-add-draft";
{
  const COURSE = (PAYLOAD.courseName || "講習") + "カレンダー";
  document.title = PLAN ? (COURSE + " " + PLAN) : COURSE;
  document.querySelector("h1").textContent = document.title;
}
let session = null;
function findAccount(username, password) {
  return LOGINS.find((item) => item.username === username && item.password === password) || null;
}
function loadSession() {
  if (!LOGINS.length) {
    session = {
      name: "",
      username: "",
      password: "",
      canEdit: true,
      canViewAll: true,
      canSaveAttrs: true,
    };
    return;
  }
  try {
    const raw = JSON.parse(sessionStorage.getItem(SESSION_KEY) || "null");
    if (!raw || !raw.username) {
      session = null;
      return;
    }
    const account = findAccount(raw.username, raw.password);
    session = account ? sessionFromAccount(account) : null;
  } catch (error) {
    session = null;
  }
}
function sessionFromAccount(account) {
  return {
    name: account.name,
    username: account.username,
    password: account.password,
    canEdit: Boolean(account.canEdit),
    canViewAll: Boolean(account.canViewAll || account.canEdit),
    canSaveAttrs: Boolean(account.canSaveAttrs || account.canEdit),
  };
}
function saveSession() {
  if (!session || !LOGINS.length) {
    sessionStorage.removeItem(SESSION_KEY);
    return;
  }
  sessionStorage.setItem(
    SESSION_KEY,
    JSON.stringify({ username: session.username, password: session.password })
  );
}
function canEdit() {
  return Boolean(session && session.canEdit);
}
function editorAuth() {
  if (!LOGINS.length) return null;
  if (!session) return null;
  return { username: session.username, password: session.password };
}
function syncLoginUi() {
  const gate = document.getElementById("login-gate");
  const bar = document.getElementById("session-bar");
  const tools = document.getElementById("edit-tools");
  const planActions = document.getElementById("plan-actions");
  if (!LOGINS.length) {
    gate.hidden = true;
    bar.hidden = true;
    tools.hidden = false;
    planActions.hidden = false;
    syncLockButtons();
    return;
  }
  if (!session) {
    gate.hidden = false;
    bar.hidden = true;
    tools.hidden = true;
    planActions.hidden = true;
    state.edit = false;
    state.pick = null;
    state.slot = null;
    state.focus = "";
    document.getElementById("edit-move").hidden = true;
    document.getElementById("edit-copy").hidden = true;
    document.getElementById("edit-delete").hidden = true;
    document.getElementById("edit-add").hidden = true;
    document.getElementById("edit-duty").hidden = true;
    document.getElementById("edit-attend").hidden = true;
    document.getElementById("edit-toggle").className = "";
    document.getElementById("add-panel").hidden = true;
    syncLockButtons();
    return;
  }
  gate.hidden = true;
  bar.hidden = false;
  document.getElementById("session-name").textContent = session.name;
  document.getElementById("session-role").textContent = session.canEdit
    ? "編集可"
    : session.canViewAll
      ? "スタッフ（属性のみ）"
      : "閲覧のみ";
  tools.hidden = !session.canEdit;
  planActions.hidden = !session.canEdit;
  if (!session.canEdit) {
    state.edit = false;
    state.pick = null;
    state.slot = null;
    document.getElementById("edit-move").hidden = true;
    document.getElementById("edit-copy").hidden = true;
    document.getElementById("edit-delete").hidden = true;
    document.getElementById("edit-add").hidden = true;
    document.getElementById("edit-duty").hidden = true;
    document.getElementById("edit-attend").hidden = true;
    document.getElementById("edit-toggle").className = "";
    document.getElementById("add-panel").hidden = true;
  }
  syncDutyToolVisibility();
  syncAttendToolVisibility();
  syncTimetableCopyVisibility();
  syncLockButtons();
}
function syncDutyToolVisibility() {
  const duty = document.getElementById("edit-duty");
  if (!duty) return;
  const show = Boolean(state.edit && canEdit() && state.mode === "teacher");
  duty.hidden = !show;
  if (!show && state.tool === "duty") {
    state.tool = "";
    duty.className = "";
  }
}
function syncAttendToolVisibility() {
  const attend = document.getElementById("edit-attend");
  if (!attend) return;
  const show = Boolean(state.edit && canEdit() && state.mode === "student");
  attend.hidden = !show;
  if (!show && state.tool === "attend") {
    state.tool = "";
    attend.className = "";
  }
}
loadSession();
function emptyLockBags() {
  return { teachers: new Set(), students: new Set(), lessons: new Set(), subjects: new Set() };
}
function bagsFromLockPayload(raw) {
  const data = raw || {};
  return {
    teachers: new Set(Array.isArray(data.teachers) ? data.teachers.filter(Boolean) : []),
    students: new Set(Array.isArray(data.students) ? data.students.filter(Boolean) : []),
    lessons: new Set(Array.isArray(data.lessons) ? data.lessons.filter(Boolean) : []),
    subjects: new Set(Array.isArray(data.subjects) ? data.subjects.filter(Boolean) : []),
  };
}
function loadLocksFallback() {
  // 埋め込みHTMLは古いことがあるのでフォールバックのみ。正本は locks.json（GET /locks）
  try {
    const local = bagsFromLockPayload(JSON.parse(localStorage.getItem(LOCK_KEY) || "{}"));
    if (
      local.teachers.size ||
      local.students.size ||
      local.lessons.size ||
      local.subjects.size
    ) {
      return local;
    }
  } catch (error) {
    /* ignore */
  }
  return bagsFromLockPayload(PAYLOAD.locks || {});
}
function lockPayload() {
  return {
    teachers: [...locks.teachers].sort((a, b) => a.localeCompare(b, "ja")),
    students: [...locks.students].sort((a, b) => a.localeCompare(b, "ja")),
    lessons: [...locks.lessons].sort(),
    subjects: [...locks.subjects].sort(),
    plan: PLAN || "",
  };
}
function applyLockBags(raw) {
  const next = bagsFromLockPayload(raw);
  locks.teachers.clear();
  locks.students.clear();
  locks.lessons.clear();
  locks.subjects.clear();
  for (const name of next.teachers) locks.teachers.add(name);
  for (const name of next.students) locks.students.add(name);
  for (const key of next.lessons) locks.lessons.add(key);
  for (const key of next.subjects) locks.subjects.add(key);
  localStorage.setItem(LOCK_KEY, JSON.stringify(lockPayload()));
}
let lockSaveGeneration = 0;
function saveLocks() {
  const generation = ++lockSaveGeneration;
  const payload = lockPayload();
  localStorage.setItem(LOCK_KEY, JSON.stringify(payload));
  fetch("/locks", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })
    .then((response) => (response.ok ? response.json() : null))
    .then((body) => {
      if (generation !== lockSaveGeneration) return;
      if (body && body.locks) applyLockBags(body.locks);
      syncLockButtons();
      renderPeople();
      renderBoard();
    })
    .catch(() => {});
}
function refreshLocksFromServer() {
  // locks.json を正本として読み、講師解除などで生徒ロックが消えないよう揃える
  const query = PLAN ? "?plan=" + encodeURIComponent(PLAN) : "";
  return fetch("/locks" + query)
    .then((response) => (response.ok ? response.json() : Promise.reject()))
    .then((body) => {
      applyLockBags(body);
      syncLockButtons();
      renderPeople();
      renderBoard();
    })
    .catch(() => {});
}
const locks = loadLocksFallback();
function lessonLockKey(lesson) {
  if (!lesson) return "";
  return [
    lesson.kind || "",
    lesson.teacher || "",
    lesson.student || "",
    lesson.subject || "",
    lesson.mode || "",
    lesson.date || "",
    String(lesson.period || ""),
  ].join("|");
}
function subjectLockKey(mode, name, subject) {
  return mode + "|" + (name || "") + "|" + (baseSubject(subject || "") || subject || "");
}
function personLocked(mode, name) {
  if (!name) return false;
  return mode === "teacher" ? locks.teachers.has(name) : locks.students.has(name);
}
function subjectLockedFor(lesson) {
  if (!lesson) return false;
  const subject = baseSubject(lesson.subject || "") || lesson.subject || "";
  if (!subject) return false;
  if (lesson.teacher && locks.subjects.has(subjectLockKey("teacher", lesson.teacher, subject))) return true;
  if (lesson.student && locks.subjects.has(subjectLockKey("student", lesson.student, subject))) return true;
  return false;
}
function lessonLocked(lesson) {
  if (!lesson) return false;
  if (locks.teachers.has(lesson.teacher) || locks.students.has(lesson.student)) return true;
  if (locks.lessons.has(lessonLockKey(lesson))) return true;
  return subjectLockedFor(lesson);
}
function lockReason(lesson) {
  if (!lesson) return "";
  if (locks.teachers.has(lesson.teacher)) return lesson.teacher + " はロック中です";
  if (locks.students.has(lesson.student)) return lesson.student + " はロック中です";
  if (locks.lessons.has(lessonLockKey(lesson))) return "このコマはロック中です";
  if (subjectLockedFor(lesson)) {
    const subject = baseSubject(lesson.subject || "") || lesson.subject || "科目";
    return subject + " はロック中です";
  }
  return "";
}
function retargetLessonLock(beforeKey, afterLesson) {
  if (!beforeKey || !locks.lessons.has(beforeKey)) return;
  locks.lessons.delete(beforeKey);
  const next = lessonLockKey(afterLesson);
  if (next) locks.lessons.add(next);
  saveLocks();
}
function syncLockButtons() {
  const lessonBtn = document.getElementById("lock-lesson");
  const subjectBtn = document.getElementById("lock-subject");
  const allBtn = document.getElementById("lock-all");
  if (!lessonBtn || !subjectBtn || !allBtn) return;
  // 編集ONにしなくても、編集権限があれば鍵マークを常時表示
  const show = Boolean(canEdit());
  lessonBtn.hidden = !show;
  subjectBtn.hidden = !show;
  allBtn.hidden = !show;
  const pick = state.pick;
  const lessonOn = Boolean(pick && locks.lessons.has(lessonLockKey(pick)));
  lessonBtn.className = "lock-btn lock-lesson" + (lessonOn ? " on" : "");
  lessonBtn.textContent = (lessonOn ? "🔒" : "🔑") + "コマ";
  lessonBtn.title = lessonOn ? "選択中のコマのロックを外す" : "選択中のコマだけロック";
  const subject = pick ? baseSubject(pick.subject || "") || pick.subject || "" : "";
  const subjectKey = subject ? subjectLockKey(state.mode, state.name, subject) : "";
  const subjectOn = Boolean(subjectKey && locks.subjects.has(subjectKey));
  subjectBtn.className = "lock-btn lock-subject" + (subjectOn ? " on" : "");
  subjectBtn.textContent = (subjectOn ? "🔒" : "🔑") + "科目";
  subjectBtn.title = subjectOn
    ? "表示中の人のこの科目ロックを外す"
    : "表示中の人の選択科目をロック";
  const allOn = personLocked(state.mode, state.name);
  const word = state.mode === "teacher" ? "講師" : "生徒";
  allBtn.className = "lock-btn lock-all" + (allOn ? " on" : "");
  allBtn.textContent = (allOn ? "🔒" : "🔑") + "all";
  allBtn.title = allOn
    ? "この" + word + "のオールロックを外す"
    : "この" + word + "をすべてロック";
}
function replayManual() {
  let moves = [];
  try { moves = JSON.parse(localStorage.getItem(MANUAL_KEY) || "[]"); } catch (error) { moves = []; }
  const keep = [];
  for (const move of moves) {
    const row = DATA.find((item) => item.kind === move.kind && item.teacher === move.teacher && item.student === move.student && item.subject === move.subject && item.mode === move.mode && item.date === move.fromDate && item.period === move.fromPeriod);
    if (!row) continue;
    row.date = move.toDate;
    row.period = move.toPeriod;
    keep.push(move);
  }
  localStorage.setItem(MANUAL_KEY, JSON.stringify(keep));
}
replayManual();
function replayDeletes() {
  let specs = [];
  try { specs = JSON.parse(localStorage.getItem(DELETE_KEY) || "[]"); } catch (error) { specs = []; }
  const keep = [];
  for (const spec of specs) {
    const index = DATA.findIndex((item) => item.kind === spec.kind && item.teacher === spec.teacher && item.student === spec.student && item.subject === spec.subject && item.mode === spec.mode && item.date === spec.date && item.period === spec.period);
    if (index < 0) continue;
    DATA.splice(index, 1);
    keep.push(spec);
  }
  localStorage.setItem(DELETE_KEY, JSON.stringify(keep));
}
replayDeletes();
const WEEKDAYS = "月火水木金土日";
const teacherEntries = new Map();
const studentEntries = new Map();

function add(map, key, row) {
  if (!key) return;
  if (!map.has(key)) map.set(key, []);
  map.get(key).push(row);
}
for (const row of DATA) {
  add(teacherEntries, row.teacher, row);
  add(studentEntries, row.student, row);
}

function parse(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}
function isoOf(dt) {
  const m = String(dt.getMonth() + 1).padStart(2, "0");
  const d = String(dt.getDate()).padStart(2, "0");
  return dt.getFullYear() + "-" + m + "-" + d;
}
function addDays(iso, n) {
  const dt = parse(iso);
  dt.setDate(dt.getDate() + n);
  return isoOf(dt);
}
function label(iso) {
  const dt = parse(iso);
  return (dt.getMonth() + 1) + "/" + dt.getDate();
}
function eachDay() {
  const days = [];
  if (!courseStart) return days;
  for (let day = courseStart; day <= courseEnd; day = addDays(day, 1)) days.push(day);
  return days;
}

const dates = DATA.map((row) => row.date).filter(Boolean).sort();
const courseStart = dates[0] || PAYLOAD.courseStart || "";
const courseEnd = dates[dates.length - 1] || PAYLOAD.courseEnd || courseStart;
const SUBJECTS = ["算数", "国語", "理科", "社会", "英語"];
const TEACHER_PICK_KEY = PLAN ? "koma-teacher-pick:" + PLAN : "koma-teacher-pick";
function loadPickedTeachers() {
  try {
    const raw = JSON.parse(localStorage.getItem(TEACHER_PICK_KEY) || "[]");
    const list = Array.isArray(raw) ? raw.filter(Boolean) : [];
    // 複数チェックは不可。保存済みがあっても先頭1人だけ残す
    return new Set(list.slice(0, 1));
  } catch (error) {
    return new Set();
  }
}
function savePickedTeachers() {
  localStorage.setItem(TEACHER_PICK_KEY, JSON.stringify([...state.pickedTeachers].sort(compareName)));
}
function pickedTeacherName() {
  return [...state.pickedTeachers][0] || "";
}
function setPickedTeacher(name) {
  state.pickedTeachers.clear();
  if (name) state.pickedTeachers.add(name);
  savePickedTeachers();
}
function clearPickedTeachers() {
  if (!state.pickedTeachers.size) return;
  setPickedTeacher("");
  renderPeople();
  renderBoard();
}
function syncClearTeacherPickButton() {
  const button = document.getElementById("clear-teacher-pick");
  if (!button) return;
  const show = canPickTeachers() && state.pickedTeachers.size > 0;
  button.hidden = !show;
  const who = pickedTeacherName();
  button.title = who ? who + " のチェックを外す" : "チェックを外す";
}
function canPickTeachers() {
  return Boolean(canEdit());
}
const state = {
  mode: "teacher",
  query: "",
  name: "",
  focus: "",
  edit: false,
  tool: "",
  pick: null,
  slot: null,
  displace: null,
  lastTeacher: "",
  lastStudent: "",
  pickedTeachers: loadPickedTeachers(),
};
function rememberCurrentPerson() {
  if (state.mode === "teacher" && state.name) state.lastTeacher = state.name;
  if (state.mode === "student" && state.name) state.lastStudent = state.name;
}
function restorePerson(mode) {
  if (mode === "teacher") {
    if (state.lastTeacher && canOpenTeacherPage(state.lastTeacher) && teacherEntries.has(state.lastTeacher)) {
      state.name = state.lastTeacher;
      return;
    }
  } else if (state.lastStudent && canOpenStudentPage(state.lastStudent)) {
    const list = names();
    if (list.includes(state.lastStudent)) {
      state.name = state.lastStudent;
      return;
    }
  }
  pickDefault();
}
function keepEditAfterViewChange() {
  state.pick = null;
  state.slot = null;
  state.displace = null;
  state.query = "";
  document.getElementById("q").value = "";
  document.getElementById("mode-teacher").className = state.mode === "teacher" ? "on" : "";
  document.getElementById("mode-student").className = state.mode === "student" ? "on" : "";
  const personWord = state.mode === "teacher" ? "講師" : "生徒";
  document.getElementById("prev-person").textContent = "前の" + personWord;
  document.getElementById("next-person").textContent = "次の" + personWord;
  document.getElementById("list-label").textContent = personListLabel();
  syncClearTeacherPickButton();
  syncDutyToolVisibility();
  syncAttendToolVisibility();
  syncTimetableCopyVisibility();
  syncPersonNav();
  if (state.tool === "add") prepareAddPanel();
  syncAddPanel();
  syncEditProps();
  syncLockButtons();
}
function syncTimetableCopyVisibility() {
  const button = document.getElementById("timetable-copy");
  if (!button) return;
  button.hidden = !(state.mode === "teacher" && state.name);
}
function syncPersonNav() {
  const studentMode = state.mode === "student";
  document.getElementById("prev-person").hidden = studentMode;
  document.getElementById("next-person").hidden = studentMode;
  const box = document.getElementById("person-campuses");
  box.hidden = false;
  if (studentMode) {
    const campuses = studentCampusesOf(state.name);
    box.textContent = campuses.length
      ? "申し込み校舎: " + campuses.join("・")
      : "申し込み校舎: （なし）";
    syncTeacherWaitCaps();
    return;
  }
  const campuses = teacherCampusesOf(state.name);
  box.textContent = campuses.length
    ? "勤務校舎: " + campuses.join("・")
    : "勤務校舎: （なし）";
  syncTeacherWaitCaps();
}
function syncTeacherWaitCaps() {
  const box = document.getElementById("teacher-wait-caps");
  if (!box) return;
  if (state.mode !== "teacher" || !state.name) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  const meta = teacherMetaFor(state.name) || {};
  const gap = meta.maxGapBetween;
  const total = meta.maxWaitTotal;
  const bits = [];
  if (gap === 0 || gap) bits.push("待機可能間コマ " + gap);
  if (total === 0 || total) bits.push("合計待機コマ " + total);
  if (!bits.length) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  box.hidden = false;
  box.textContent = bits.join(" · ");
  box.title = state.name + " の待機可能間コマ・合計待機コマ";
}
function studentCampusesOf(name) {
  const table = ROSTER.studentCampuses || {};
  if (!name) return [];
  if (table[name] && table[name].length) return table[name];
  const compact = compactName(name);
  for (const [key, list] of Object.entries(table)) {
    if (compactName(key) === compact && list && list.length) return list;
  }
  return [];
}

function baseSubject(text) {
  return SUBJECTS.find((subject) => text.startsWith(subject)) || "";
}
function isGroupLesson(row) {
  const kind = row.kind || "";
  return kind === "集団・少人数" || kind.includes("集団") || kind.includes("少人数");
}
function groupKindMark(kind) {
  const text = kind || "";
  if (text === "少人数" || text.startsWith("少")) return "少";
  if (text === "集団" || text.startsWith("集")) return "集";
  if (text.includes("少人数") && !text.includes("集団")) return "少";
  if (text.includes("集団") && !text.includes("少人数")) return "集";
  return "";
}
function groupShortLabel(row) {
  return groupKindMark(row.kind);
}
function subjectLine(row) {
  const raw = row.subject || "";
  if (isGroupLesson(row)) {
    const mark = groupShortLabel(row);
    const rest = raw.replace(/^\\d+\\s*年/, "");
    if (mark && rest) return mark + " · " + rest;
    return mark || raw || row.kind || "集団";
  }
  const base = baseSubject(raw);
  if (!raw) return row.kind || "";
  if (base && raw !== base) return base + " · " + raw;
  return raw;
}
function groupSessionKey(row) {
  return [row.date || "", row.period || "", row.teacher || "", row.subject || "", row.kind || "", row.mode || ""].join("|");
}
function collapseCellItems(items) {
  const out = [];
  const seen = new Set();
  for (const item of items) {
    if (isGroupLesson(item)) {
      const key = groupSessionKey(item);
      if (seen.has(key)) continue;
      seen.add(key);
    }
    out.push(item);
  }
  return out;
}
function groupIncludesStudent(item, student) {
  if (!student || !isGroupLesson(item)) return false;
  return DATA.some(
    (row) =>
      isGroupLesson(row) &&
      groupSessionKey(row) === groupSessionKey(item) &&
      row.student === student
  );
}
function subjectsOf(name) {
  const found = [];
  const groupCounts = { 集: 0, 少: 0 };
  const seenGroup = new Set();
  for (const row of lessonRows(name)) {
    if (isGroupLesson(row)) {
      const key = groupSessionKey(row);
      if (seenGroup.has(key)) continue;
      seenGroup.add(key);
      const mark = groupKindMark(row.kind);
      if (mark === "集" || mark === "少") groupCounts[mark] += 1;
      continue;
    }
    const base = baseSubject(row.subject || "") || row.subject;
    if (base && !found.includes(base)) found.push(base);
  }
  if (groupCounts["集"]) found.unshift("集" + groupCounts["集"]);
  if (groupCounts["少"]) {
    const at = found.findIndex((label) => label.startsWith("集"));
    found.splice(at < 0 ? 0 : at + 1, 0, "少" + groupCounts["少"]);
  }
  if (!found.length) {
    for (const line of REQUESTS[name] || []) {
      const base = baseSubject(line.subject || "") || line.subject;
      if (base && !found.includes(base)) found.push(base);
    }
  }
  return found;
}

function source() {
  return state.mode === "teacher" ? teacherEntries : studentEntries;
}
function compactName(text) {
  return String(text || "").replace(/[\\s\\u3000]+/g, "");
}
function compareName(a, b) {
  return a.localeCompare(b, "ja", { numeric: true });
}
function teacherRoleRank(name) {
  const meta = teacherMetaFor(name);
  const role = meta && meta.role ? meta.role : "";
  if (role === "校長") return 0;
  if (role === "社員") return 1;
  if (role === "管理") return 2;
  if (role === "非常勤") return 3;
  return 4;
}
function campusListRank(campus) {
  if (!campus) return 10000;
  const idx = CAMPUSES.indexOf(campus);
  if (idx >= 0) return idx;
  return 9000;
}
function teacherPrimaryCampus(name) {
  /** 複数校舎持ちは CAMPUSES 順で最先の校舎に寄せて並べる。 */
  const campuses = teacherCampusesOf(name);
  if (!campuses.length) return "";
  let best = campuses[0];
  let bestRank = campusListRank(best);
  for (let i = 1; i < campuses.length; i += 1) {
    const campus = campuses[i];
    const rank = campusListRank(campus);
    if (rank < bestRank) {
      best = campus;
      bestRank = rank;
    }
  }
  return best;
}
function sharesCampusWith(left, right) {
  const campuses = new Set(teacherCampusesOf(left));
  if (!campuses.size) return false;
  return teacherCampusesOf(right).some((campus) => campuses.has(campus));
}
function resolveTeacherName(name) {
  if (!name) return "";
  const all = allTeacherNames();
  if (all.includes(name)) return name;
  const matched = all.find((item) => teacherNameMatches(item, name));
  return matched || name;
}
function teacherRosterRank(name) {
  const list = ROSTER.teachers || [];
  const exact = list.indexOf(name);
  if (exact >= 0) return exact;
  const fuzzy = list.findIndex((item) => teacherNameMatches(item, name));
  return fuzzy >= 0 ? fuzzy : 100000 + compactName(name).charCodeAt(0);
}
function compareTeacherList(a, b, selfName) {
  // 校舎ごと → その中で社員（校長・管理含む）→非常勤 → 名前。
  const campusCmp = campusListRank(teacherPrimaryCampus(a)) - campusListRank(teacherPrimaryCampus(b));
  if (campusCmp) return campusCmp;
  const roleCmp = teacherRoleRank(a) - teacherRoleRank(b);
  if (roleCmp) return roleCmp;
  const nameCmp = compareName(a, b);
  if (nameCmp) return nameCmp;
  return teacherRosterRank(a) - teacherRosterRank(b);
}
function sortTeacherNames(list, selfName) {
  const self = resolveTeacherName(selfName);
  const unique = [...new Set(list)];
  // 時間割や講師属性にいなくても、ログイン本人は一覧へ出して先頭にする
  if (self && !unique.some((name) => name === self || teacherNameMatches(name, self))) {
    unique.push(self);
  }
  const selfKey =
    unique.find((name) => name === self || teacherNameMatches(name, self)) || self;
  const others = unique.filter((name) => name !== selfKey);
  others.sort((a, b) => compareTeacherList(a, b, selfKey));
  if (selfKey) return [selfKey, ...others];
  return others;
}
function teacherNameMatches(left, right) {
  const a = compactName(left);
  const b = compactName(right);
  if (!a || !b) return false;
  return a === b || a.startsWith(b) || b.startsWith(a);
}
function splitTeacherNames(text) {
  const raw = String(text || "").trim();
  if (!raw) return [];
  const parts = raw.split(/[,，、]+/).map((part) => part.trim()).filter(Boolean);
  if (parts.length > 1) return parts;
  return [raw];
}
function studentsFromAssignedTeachers(teacher) {
  const found = new Set();
  if (!teacher) return found;
  for (const [student, bySubject] of Object.entries(ASSIGNED_TEACHERS)) {
    for (const names of Object.values(bySubject || {})) {
      if ((names || []).some((name) => teacherNameMatches(name, teacher))) {
        found.add(student);
        break;
      }
    }
  }
  return found;
}
function assignedStudents(teacher) {
  const found = studentsFromAssignedTeachers(teacher);
  if (!teacher) return found;
  for (const row of DATA) {
    // 集団・少人数だけの受講は担当一覧に出さない
    if (row.teacher === teacher && row.student && !isGroupLesson(row)) found.add(row.student);
  }
  for (const [student, lines] of Object.entries(REQUESTS)) {
    if ((lines || []).some((line) => teacherNameMatches(line.teacher, teacher))) found.add(student);
  }
  return found;
}
function studentsForPickedTeachers() {
  if (!canPickTeachers() || !state.pickedTeachers.size) return null;
  const found = new Set();
  for (const teacher of state.pickedTeachers) {
    for (const student of assignedStudents(teacher)) found.add(student);
  }
  return found;
}
function teacherMetaFor(name) {
  if (!name) return null;
  if (TEACHER_META[name]) return TEACHER_META[name];
  for (const [key, meta] of Object.entries(TEACHER_META)) {
    if (teacherNameMatches(key, name)) return meta;
  }
  return null;
}
function teacherCampusesOf(name) {
  const meta = teacherMetaFor(name);
  return meta && meta.campuses ? meta.campuses.slice() : [];
}
function unlockCampusesOf(name) {
  /** 在籍校舎。講師属性の鍵あけ（1）がある校舎。 */
  const meta = teacherMetaFor(name);
  if (!meta) return [];
  if (Array.isArray(meta.unlockCampuses)) return meta.unlockCampuses.slice();
  return teacherCampusesOf(name);
}
function sessionRole() {
  if (!session || !session.name) return "";
  const meta = teacherMetaFor(session.name);
  return meta && meta.role ? meta.role : "";
}
function canSeeAllPeople() {
  /** 管理職・スタッフは全員。校長・社員は鍵あけ校舎の範囲のみ。 */
  if (!session) return true;
  if (session.username === "staff") return true;
  const role = sessionRole();
  if (role === "管理") return true;
  if (role === "校長" || role === "社員") return false;
  return Boolean(session.canViewAll || session.canEdit);
}
function canSeeAllTeachers() {
  return canSeeAllPeople();
}
function canSeeAllStudents() {
  return canSeeAllPeople();
}
function campusColleagueTeachers(viewer) {
  /** 校長・社員向け。自身の鍵あけ校舎で勤務（授業）する講師。 */
  const found = new Set();
  const meta = teacherMetaFor(viewer);
  if (!meta) return found;
  const role = meta.role || "";
  if (role !== "校長" && role !== "社員") return found;
  const campuses = new Set(unlockCampusesOf(viewer));
  if (!campuses.size) return found;
  for (const [name, info] of Object.entries(TEACHER_META)) {
    if (teacherNameMatches(name, viewer)) continue;
    const other = info.campuses || [];
    if (!other.some((campus) => campuses.has(campus))) continue;
    found.add(name);
  }
  return found;
}
function campusStudents(viewer) {
  /** 校長・社員向け。自身の鍵あけ校舎に申し込みがある生徒。 */
  const found = new Set();
  const meta = teacherMetaFor(viewer);
  if (!meta) return found;
  const role = meta.role || "";
  if (role !== "校長" && role !== "社員") return found;
  const campuses = new Set(unlockCampusesOf(viewer));
  if (!campuses.size) return found;
  const table = ROSTER.studentCampuses || {};
  for (const [name, list] of Object.entries(table)) {
    if ((list || []).some((campus) => campuses.has(campus))) found.add(name);
  }
  return found;
}
function visibleStudents(teacher) {
  /** 担当生徒。校長・社員は鍵あけ校舎の申し込み生徒＋同校舎講師の担当も含む。 */
  const found = assignedStudents(teacher);
  const meta = teacherMetaFor(teacher);
  if (!meta) return found;
  const role = meta.role || "";
  if (role !== "校長" && role !== "社員") return found;
  for (const name of campusStudents(teacher)) found.add(name);
  for (const colleague of campusColleagueTeachers(teacher)) {
    for (const student of assignedStudents(colleague)) found.add(student);
  }
  return found;
}
function visibleTeachers(teacher) {
  const found = new Set();
  if (!teacher) return found;
  for (const name of allTeacherNames()) {
    if (teacherNameMatches(name, teacher)) found.add(name);
  }
  if (!found.size) found.add(teacher);
  for (const name of campusColleagueTeachers(teacher)) found.add(name);
  return found;
}
function isViewerOnly() {
  return Boolean(session && session.name && !session.canEdit && !session.canViewAll);
}
function isPrincipalSession() {
  return sessionRole() === "校長";
}
function canOpenTeacherPage(name) {
  if (!name) return false;
  if (!session) return true;
  if (teacherNameMatches(name, session.name)) return true;
  if (canSeeAllTeachers()) return true;
  return visibleTeachers(session.name).has(name);
}
function canOpenStudentPage(name) {
  if (!name) return false;
  if (!session) return true;
  if (canSeeAllStudents()) return true;
  return visibleStudents(session.name).has(name);
}
function allStudentNames() {
  const found = new Set(studentEntries.keys());
  for (const name of Object.keys(REQUESTS)) {
    if (name) found.add(name);
  }
  for (const name of ROSTER.students || []) {
    if (name) found.add(name);
  }
  for (const name of Object.keys(ASSIGNED_TEACHERS)) {
    if (name) found.add(name);
  }
  for (const name of OUTSIDE_TEACHER_STUDENTS) {
    if (name) found.add(name);
  }
  return [...found];
}
function allTeacherNames() {
  const found = [];
  const seen = new Set();
  const add = (name) => {
    if (!name || seen.has(name)) return;
    seen.add(name);
    found.push(name);
  };
  // 講師属性の並びを先に入れる
  for (const name of ROSTER.teachers || []) add(name);
  for (const name of teacherEntries.keys()) add(name);
  for (const account of LOGINS) {
    if (!account || !account.name) continue;
    if (account.username === "staff") continue;
    add(account.name);
  }
  return found;
}
function names() {
  if (isViewerOnly()) {
    if (state.mode === "teacher") {
      return sortTeacherNames([...visibleTeachers(session.name)], session.name);
    }
    return [...visibleStudents(session.name)].sort(compareName);
  }
  const all = state.mode === "student" ? allStudentNames() : allTeacherNames();
  if (state.mode === "teacher") {
    const selfName = session && session.name ? session.name : "";
    const list = canSeeAllTeachers() ? all : [...visibleTeachers(selfName)];
    return sortTeacherNames(list, selfName);
  }
  const picked = studentsForPickedTeachers();
  const selfName = session && session.name ? session.name : "";
  let list;
  if (!canSeeAllStudents()) {
    list = [...visibleStudents(selfName)];
    if (picked) list = list.filter((name) => picked.has(name));
    list.sort(compareName);
  } else if (picked) {
    list = [...picked].sort(compareName);
  } else if (!selfName) {
    list = all.sort(compareName);
  } else {
    const mine = visibleStudents(selfName);
    list = all.sort((a, b) => {
      const aMine = mine.has(a) ? 0 : 1;
      const bMine = mine.has(b) ? 0 : 1;
      if (aMine !== bMine) return aMine - bMine;
      return compareName(a, b);
    });
  }
  // カード遷移などで開いた生徒は、講師フィルタ外でも一覧に残す（差し替え防止）
  if (state.name && !list.includes(state.name) && all.includes(state.name)) {
    list = [state.name, ...list];
  }
  return list;
}
function isKnownTeacher(name) {
  if (!name) return false;
  if (teacherEntries.has(name)) return true;
  if ((ROSTER.teachers || []).some((item) => teacherNameMatches(item, name))) return true;
  return LOGINS.some(
    (account) =>
      account &&
      account.username !== "staff" &&
      teacherNameMatches(account.name, name)
  );
}
function pickDefault() {
  const list = names();
  if (session && session.name) {
    if (state.mode === "teacher" && isKnownTeacher(session.name)) {
      state.name = resolveTeacherName(session.name);
      return;
    }
    if (state.mode === "student") {
      const mine = visibleStudents(session.name);
      const first = list.find((name) => mine.has(name));
      if (first) {
        state.name = first;
        return;
      }
    }
  }
  let best = list[0] || "";
  let bestCount = -1;
  for (const name of list) {
    const count = (source().get(name) || []).filter((row) => row.period).length;
    if (count > bestCount) {
      best = name;
      bestCount = count;
    }
  }
  state.name = best;
}
function openOwnTimetable() {
  if (!session || !session.name || !isKnownTeacher(session.name)) {
    pickDefault();
    return;
  }
  state.mode = "teacher";
  state.name = session.name;
  state.lastTeacher = session.name;
  state.query = "";
  state.focus = "";
  state.pick = null;
  state.slot = null;
  state.displace = null;
  document.getElementById("q").value = "";
  document.getElementById("mode-teacher").className = "on";
  document.getElementById("mode-student").className = "";
  document.getElementById("prev-person").textContent = "前の講師";
  document.getElementById("next-person").textContent = "次の講師";
  document.getElementById("list-label").textContent = personListLabel();
  syncClearTeacherPickButton();
}
openOwnTimetable();

function lessonRows(name) {
  return (source().get(name) || []).filter((row) => row.period);
}
function teacherGroupCount(name) {
  return Number(GROUP_REQUESTS[name] || 0);
}
function teacherIndividualPlacedCount(name) {
  return lessonRows(name).filter((row) => !isGroupLesson(row)).length;
}
function teacherPlacedCount(name) {
  // 集団・少人数は時間割へ仕込む前でもアンケート分を組めた数に入れる
  return teacherIndividualPlacedCount(name) + teacherGroupCount(name);
}
function teacherRequestCount(name) {
  let total = teacherGroupCount(name);
  for (const lines of Object.values(REQUESTS)) {
    for (const line of lines) {
      if (line.teacher !== name) continue;
      total += (line.face || 0) + (line.online || 0);
    }
  }
  return total;
}
function teacherCourseDayCount() {
  const start = PAYLOAD.courseStart || courseStart;
  const end = PAYLOAD.courseEnd || courseEnd;
  if (!start || !end) return eachDay().length;
  let days = 0;
  for (let day = start; day <= end; day = addDays(day, 1)) days += 1;
  return days;
}
function teacherMaxCount(name) {
  if (EMPLOYEES.has(name)) {
    const holidays = new Set(
      DATA.filter((row) => row.kind === "公休" && row.teacher === name).map((row) => row.date)
    );
    // 公休日が未配置でも、規定の公休日数ぶんは最大から引く
    const off = Math.max(holidays.size, EMPLOYEE_HOLIDAY_COUNT);
    return Math.max(0, teacherCourseDayCount() - off) * 8;
  }
  const codes = (CODES.teachers || {})[name] || {};
  let open = 0;
  for (const code of Object.values(codes)) {
    if (code !== 0) open += 1;
  }
  return open;
}
function teacherCountLabel(name) {
  return teacherPlacedCount(name) + "(" + teacherRequestCount(name) + "/" + teacherMaxCount(name) + ")";
}
function personCountLabel(name) {
  if (state.mode === "teacher") return teacherCountLabel(name);
  return String(lessonRows(name).length);
}
function studentRequestCount(name) {
  let total = 0;
  for (const line of REQUESTS[name] || []) {
    total += Number(line.face || 0) + Number(line.online || 0);
  }
  return total;
}
function studentOpenAvailability(name) {
  const codes = (CODES.students || {})[name] || {};
  let slots = 0;
  const days = new Set();
  for (const [key, code] of Object.entries(codes)) {
    if (Number(code) === 0) continue;
    slots += 1;
    const day = String(key).split("|")[0];
    if (day) days.add(day);
  }
  return { slots, days: days.size, hasCodes: Object.keys(codes).length > 0 };
}
function studentHasTightAvailability(name) {
  // 申し込みに対し空きが少ない／開いている日やコマが極端に少ない
  const open = studentOpenAvailability(name);
  if (!open.hasCodes) return false;
  if (open.slots <= 8) return true;
  if (open.days <= 3) return true;
  const wanted = studentRequestCount(name);
  if (wanted > 0 && open.slots <= wanted * 1.5) return true;
  return false;
}
function studentSurveyPending(name) {
  if (!name) return false;
  if (SURVEY_PENDING_STUDENTS.has(name)) return true;
  const want = compactName(name);
  if (!want) return false;
  for (const pending of SURVEY_PENDING_STUDENTS) {
    if (compactName(pending) === want) return true;
  }
  return false;
}
function studentHasNoClosedMark(name) {
  // ✕が一つも無い → 空き入力もれの可能性（アンケート未は別表示）
  if (studentSurveyPending(name)) return false;
  const codes = (CODES.students || {})[name] || {};
  const values = Object.values(codes);
  if (!values.length) return false;
  return values.every((code) => Number(code) !== 0);
}
function studentHasNoRequestCount(name) {
  // 申し込みコマが0 → コマ入力もれの可能性（アンケート未提出は別表示）
  if (studentSurveyPending(name)) return false;
  return studentRequestCount(name) <= 0;
}
function studentAllowsShift(name) {
  const row = studentAttrsFor(name);
  return Boolean(row && row.allowShift === "あり");
}
function studentShortIsUrgent(name, shortBy) {
  // 前後倒しありは最大3コマ不足まで赤字にしない
  if (shortBy <= 0) return false;
  if (studentAllowsShift(name) && shortBy <= 3) return false;
  return true;
}

function personListLabel() {
  if (state.mode === "teacher") {
    if (canPickTeachers()) {
      const who = pickedTeacherName();
      if (who) return "チェック中: " + who + "（1人だけ。生徒タブで担当を絞る）";
      return "講師名の左をチェック（1人だけ）。生徒タブで担当一覧を絞れます";
    }
    return "講師の名前をクリックすると切り替わります";
  }
  const who = pickedTeacherName();
  if (canPickTeachers() && who) {
    return "チェック中の講師の担当生徒: " + who;
  }
  return "生徒の名前をクリックすると切り替わります";
}
function ensureVisiblePerson() {
  const list = names();
  if (!list.length) {
    state.name = "";
    return;
  }
  if (!list.includes(state.name)) pickDefault();
}
function renderPeople() {
  ensureVisiblePerson();
  const box = document.getElementById("people");
  const scroll = box.scrollTop;
  box.replaceChildren();
  document.getElementById("list-label").textContent = personListLabel();
  syncClearTeacherPickButton();
  const query = compactName(state.query);
  for (const name of names()) {
    if (query && !compactName(name).includes(query)) continue;
    const button = document.createElement("button");
    button.type = "button";
    let personClass = "person" + (name === state.name ? " on" : "");
    const shortBy = state.mode === "student" ? studentShortCount(name) : 0;
    const physicallyShort =
      state.mode === "student" && studentPhysicallyUnfinishableAny(name);
    if (state.mode === "student" && SURVEY_PENDING_STUDENTS.has(name)) personClass += " survey-pending";
    if (state.mode === "teacher" && SURVEY_PENDING_TEACHERS.has(name)) personClass += " teacher-survey-pending";
    if (physicallyShort) personClass += " physically-short";
    else if (state.mode === "student" && studentShortIsUrgent(name, shortBy)) personClass += " short-lessons";
    if (state.mode === "student" && OUTSIDE_TEACHER_STUDENTS.has(name)) personClass += " outside-teacher";
    button.className = personClass;
    const block = document.createElement("span");
    block.className = "nameblock";
    const title = document.createElement("span");
    title.className = "name";
    title.textContent = name;
    if (personLocked(state.mode, name)) {
      const mark = document.createElement("span");
      mark.className = "lock-mark";
      mark.textContent = " 🔒";
      title.append(mark);
    }
    if (state.mode === "student" && studentHasTightAvailability(name)) {
      const tight = document.createElement("span");
      tight.className = "tight-avail";
      tight.textContent = "(空き少)";
      title.append(tight);
    }
    if (physicallyShort) {
      const miss = document.createElement("span");
      miss.className = "no-overlap-miss";
      miss.textContent = "(空き合致せず)";
      miss.title = "非常勤と希望日時が合致せず組み切れません";
      title.append(miss);
    }
    if (state.mode === "student" && studentSurveyPending(name)) {
      const miss = document.createElement("span");
      miss.className = "survey-miss";
      miss.textContent = "(アンケート未提出)";
      title.append(miss);
    }
    if (state.mode === "student" && studentHasNoClosedMark(name)) {
      const miss = document.createElement("span");
      miss.className = "avail-miss";
      miss.textContent = "(空き入力もれ？)";
      title.append(miss);
    }
    if (state.mode === "student" && studentHasNoRequestCount(name)) {
      const miss = document.createElement("span");
      miss.className = "request-miss";
      miss.textContent = "(コマ入力もれ？)";
      title.append(miss);
    }
    block.append(title);
    if (state.mode === "teacher") {
      const campuses = teacherCampusesOf(name);
      if (campuses.length) {
        const line = document.createElement("span");
        line.className = "subjects";
        line.textContent = campuses.join("・");
        block.append(line);
      }
    }
    const subjects = subjectsOf(name);
    if (subjects.length) {
      const line = document.createElement("span");
      line.className = "subjects";
      line.textContent = subjects.join("・");
      block.append(line);
    }
    const counts = document.createElement("span");
    counts.className = "counts";
    if (shortBy > 0) {
      const short = document.createElement("span");
      short.className =
        physicallyShort || studentShortIsUrgent(name, shortBy) ? "short-count" : "short-count-soft";
      short.textContent = "-" + shortBy;
      if (physicallyShort) short.title = "非常勤と希望日時が合致せず組み切れません";
      counts.append(short);
    }
    const count = document.createElement("span");
    count.className = "count";
    count.textContent = personCountLabel(name);
    counts.append(count);
    button.append(block, counts);
    button.addEventListener("click", () => {
      if (!confirmLeaveAttrIfNeeded(state.mode, name, state.focus)) return;
      state.name = name;
      rememberCurrentPerson();
      state.pick = null;
      state.slot = null;
      state.displace = null;
      if (state.tool === "add") prepareAddPanel();
      syncTimetableCopyVisibility();
      renderPeople();
      renderBoard();
    });
    if (state.mode === "teacher" && canPickTeachers()) {
      const row = document.createElement("div");
      row.className = "person-row";
      const check = document.createElement("input");
      check.type = "checkbox";
      check.className = "teacher-pick";
      check.title = "チェックでこの講師の予定へ移動。生徒タブでは担当だけ表示（1人まで）";
      check.checked = state.pickedTeachers.has(name);
      check.addEventListener("click", (event) => event.stopPropagation());
      check.addEventListener("change", (event) => {
        event.stopPropagation();
        if (check.checked) {
          setPickedTeacher(name);
          showTeacher(name);
          return;
        }
        setPickedTeacher("");
        renderPeople();
        renderBoard();
      });
      row.append(check, button);
      box.append(row);
    } else {
      box.append(button);
    }
  }
  box.scrollTop = scroll;
  const selected = box.querySelector(".person.on");
  if (selected) selected.scrollIntoView({ block: "nearest" });
  const picker = document.getElementById("who");
  picker.replaceChildren();
  for (const name of names()) {
    const option = document.createElement("option");
    option.value = name;
    const bits = [];
    if (state.mode === "teacher") {
      const campuses = teacherCampusesOf(name);
      if (campuses.length) bits.push(campuses.join("・"));
    }
    const subjects = subjectsOf(name);
    if (subjects.length) bits.push(subjects.join("・"));
    bits.push(personCountLabel(name));
    option.textContent = name + "（" + bits.join("・") + "）";
    picker.append(option);
  }
  picker.value = state.name;
}

function stepPerson(delta) {
  const list = names();
  const index = list.indexOf(state.name);
  const next = list[index + delta];
  if (!next) return;
  if (!confirmLeaveAttrIfNeeded(state.mode, next, state.focus)) return;
  state.name = next;
  rememberCurrentPerson();
  state.pick = null;
  state.slot = null;
  state.displace = null;
  if (state.tool === "add") prepareAddPanel();
  syncTimetableCopyVisibility();
  renderPeople();
  renderBoard();
}

function cardClass(row) {
  const base = baseSubject(row.subject || "");
  if (base === "算数") return "sansu";
  if (base === "国語") return "kokugo";
  if (base === "理科") return "rika";
  if (base === "社会") return "shakai";
  return "other";
}

function showStudent(name, options) {
  if (!canOpenStudentPage(name)) {
    document.getElementById("move-note").textContent = "担当外の生徒ページは見れません";
    return;
  }
  const fromTeacher = state.mode === "teacher" ? state.name : state.lastTeacher;
  if (!confirmLeaveAttrIfNeeded("student", name, fromTeacher || "")) return;
  rememberCurrentPerson();
  state.mode = "student";
  state.name = name;
  state.lastStudent = name;
  // 強調クリックからの遷移ではハイライトを外す。それ以外は直前の講師を残す。
  state.focus = options && options.clearFocus ? "" : fromTeacher || "";
  keepEditAfterViewChange();
  renderPeople();
  renderBoard();
}

function showTeacher(name, focusStudent) {
  const resolved = resolveTeacherName(name);
  if (!canOpenTeacherPage(resolved)) {
    document.getElementById("move-note").textContent = "他の講師の全体ページは見れません";
    return;
  }
  if (!confirmLeaveAttrIfNeeded("teacher", resolved, focusStudent || "")) return;
  rememberCurrentPerson();
  state.mode = "teacher";
  state.name = resolved;
  state.lastTeacher = resolved;
  state.focus = focusStudent || "";
  keepEditAfterViewChange();
  renderPeople();
  renderBoard();
}

let dragging = null;
let dragMoved = false;
let saveGeneration = 0;

function codeAt(table, name, day, period) {
  const rows = (table || {})[name] || {};
  const key = day + "|" + period;
  return Object.prototype.hasOwnProperty.call(rows, key) ? rows[key] : null;
}

function olDeskCounts(rows, day, period) {
  const teachersByCampus = {};
  const onlineStudents = new Set();
  const faceCampuses = {};
  for (const row of rows) {
    if ((row.date || "") !== day || !row.period) continue;
    const slot = Number(row.period);
    const mode = row.mode || "";
    const campus = (row.campus || "").trim();
    const teacher = (row.teacher || "").trim();
    const student = (row.student || "").trim();
    if (mode === "オンライン" && slot === period) {
      if (campus && teacher) {
        if (!teachersByCampus[campus]) teachersByCampus[campus] = new Set();
        teachersByCampus[campus].add(teacher);
      }
      if (student) onlineStudents.add(student);
    } else if (mode === "対面" && campus && student && Math.abs(slot - period) === 1) {
      if (!faceCampuses[student]) faceCampuses[student] = new Set();
      faceCampuses[student].add(campus);
    }
  }
  const counts = {};
  for (const campus of Object.keys(teachersByCampus)) {
    counts[campus] = teachersByCampus[campus].size;
  }
  for (const student of onlineStudents) {
    for (const campus of faceCampuses[student] || []) {
      counts[campus] = (counts[campus] || 0) + 1;
    }
  }
  return counts;
}

function deskProblem(picture, day, period) {
  if (!DESKS || !Object.keys(DESKS).length) return "";
  const periods = [period - 1, period, period + 1].filter((p) => p >= 1 && p <= 8);
  for (const p of periods) {
    const counts = olDeskCounts(picture, day, p);
    for (const campus of Object.keys(counts)) {
      if (Object.prototype.hasOwnProperty.call(DESKS, campus) && counts[campus] > DESKS[campus]) {
        return "OL卓が埋まっています";
      }
    }
  }
  return "";
}

function moveProblem(lesson, day, period, placing) {
  if (lesson.kind !== "非常勤個別" && lesson.kind !== "常勤個別") return "このコマは動かせません";
  const locked = lockReason(lesson);
  if (locked) return locked;
  if (!placing && lesson.date === day && lesson.period === period) return "";
  const studentCode = codeAt(CODES.students, lesson.student, day, period);
  if (lesson.student && studentCode === 0) return "その時限は✕です";
  if (lesson.mode === "対面" && studentCode === 2) return "その時限はオンラインのみです";
  if (codeAt(CODES.teachers, lesson.teacher, day, period) === 0) return "講師はその時限に出勤できません";
  if (DATA.some((row) => row.kind === "公休" && row.teacher === lesson.teacher && row.date === day)) return "講師の公休です";
  for (const row of DATA) {
    if (row === lesson || !row.period) continue;
    if (row.date !== day || row.period !== period) continue;
    if (row.teacher === lesson.teacher) return "講師の別の授業と重なります";
    if (lesson.student && row.student === lesson.student) return "生徒の別の授業と重なります";
  }
  {
    const travel = travelClashReason(lesson, day, period);
    if (travel) return travel;
  }
  if (campusMovesExceeded(lesson, "student", lesson.student, day, period) || campusMovesExceeded(lesson, "teacher", lesson.teacher, day, period)) {
    return "同じ日の校舎移動は1回までです";
  }
  {
    const picture = [];
    let found = false;
    for (const row of DATA) {
      if (row === lesson) {
        picture.push(Object.assign({}, lesson, { date: day, period: period }));
        found = true;
      } else {
        picture.push(row);
      }
    }
    // 新規追加は DATA にまだ無いので、置き先のコマを足して卓を数える
    if (!found) picture.push(Object.assign({}, lesson, { date: day, period: period }));
    const deskReason = deskProblem(picture, day, period);
    if (deskReason) return deskReason;
  }
  if (lesson.mode === "対面") {
    const meet = meetNgProblem(lesson, day, period);
    if (meet) return meet;
    const alone = aloneNgProblem(lesson, day, period);
    if (alone) return alone;
  }
  {
    const unlock = unlockProblem(lesson, day, period);
    if (unlock) return unlock;
  }
  return "";
}

function needsStaffUnlock(teacher, campus) {
  /** その校舎に勤務はあるが鍵なし（出向のみ）なら鍵担当の在籍が必要。 */
  if (!teacher || !campus) return false;
  const work = teacherCampusesOf(teacher);
  if (!work.includes(campus)) return false;
  return !unlockCampusesOf(teacher).includes(campus);
}

function isTeacherWorkDay(picture, teacher, day) {
  return !picture.some((row) => row.kind === "公休" && row.teacher === teacher && row.date === day);
}

function expandEmployeePresence(periods) {
  /** 社員: コマ幅を最低6コマまで広げる（先に後ろ、次に前）。 */
  if (!periods || !periods.size) return new Set();
  let lo = 9;
  let hi = 0;
  for (const value of periods) {
    if (value < lo) lo = value;
    if (value > hi) hi = value;
  }
  while (hi - lo + 1 < 6) {
    if (hi < 8) hi += 1;
    else if (lo > 1) lo -= 1;
    else break;
  }
  while (hi - lo + 1 < 6 && lo > 1) lo -= 1;
  const found = new Set();
  for (let p = lo; p <= hi; p += 1) found.add(p);
  return found;
}

function employeePresenceAt(periods, workDay) {
  if (periods && periods.size) return expandEmployeePresence(periods);
  if (workDay) return new Set([3, 4, 5, 6, 7, 8]);
  return new Set();
}

function expandPartTimeUnlockPresence(periods) {
  /** 鍵あけ可の非常勤: コマからコマまで。 */
  if (!periods || !periods.size) return new Set();
  let lo = 9;
  let hi = 0;
  for (const value of periods) {
    if (value < lo) lo = value;
    if (value > hi) hi = value;
  }
  const found = new Set();
  for (let p = lo; p <= hi; p += 1) found.add(p);
  return found;
}

function teacherHasUnlockAt(teacher, campus) {
  return unlockCampusesOf(teacher).includes(campus);
}

function hasStaffPresenceAt(picture, campus, day, period) {
  /**
   * 社員: 対面コマを最低6コマ幅。その日コマなし出勤日は3〜8。同時限OLも可。
   * 鍵あけ可の非常勤: 対面コマの先頭〜末尾。
   */
  if (!campus) return false;
  const facePeriods = {};
  const employeeDays = new Set();
  for (const row of picture) {
    if (row.kind === "公休" || !row.period || row.date !== day) continue;
    if (EMPLOYEES.has(row.teacher)) employeeDays.add(row.teacher);
    if (row.mode !== "対面" || row.campus !== campus) continue;
    if (!row.teacher) continue;
    if (!facePeriods[row.teacher]) facePeriods[row.teacher] = new Set();
    facePeriods[row.teacher].add(row.period);
  }
  for (const name of EMPLOYEES) {
    const periods = facePeriods[name];
    const workDay = isTeacherWorkDay(picture, name, day) && !employeeDays.has(name);
    const present = employeePresenceAt(periods, workDay);
    if (present.has(period)) return true;
  }
  for (const [name, periods] of Object.entries(facePeriods)) {
    if (EMPLOYEES.has(name)) continue;
    if (!teacherHasUnlockAt(name, campus)) continue;
    if (expandPartTimeUnlockPresence(periods).has(period)) return true;
  }
  for (const row of picture) {
    if (row.mode !== "オンライン" || row.campus !== campus || row.date !== day || row.period !== period) {
      continue;
    }
    if (EMPLOYEES.has(row.teacher)) return true;
  }
  return false;
}

function unlockProblem(lesson, day, period) {
  if (lesson.mode !== "対面" && lesson.mode !== "オンライン") return "";
  const campus = lesson.campus || "";
  if (!needsStaffUnlock(lesson.teacher, campus)) return "";
  const picture = [];
  let found = false;
  for (const row of DATA) {
    if (row === lesson) {
      picture.push(Object.assign({}, lesson, { date: day, period: period }));
      found = true;
    } else {
      picture.push(row);
    }
  }
  if (!found) picture.push(Object.assign({}, lesson, { date: day, period: period }));
  if (hasStaffPresenceAt(picture, campus, day, period)) return "";
  return "鍵なし非常勤のため、同校舎に鍵あけ可能な講師の在籍が必要です";
}

function isMeetNg(left, right) {
  if (!left || !right || left === right) return false;
  return (NG.meet || []).some((pair) => pair.includes(left) && pair.includes(right));
}
function isAloneNg(teacher, student) {
  return (NG.alone || []).some((pair) => pair[0] === teacher && pair[1] === student);
}
function genderNeedsChaperone(teacher, student) {
  const meta = teacherMetaFor(teacher) || {};
  if ((meta.role || "") !== "非常勤") return false;
  if ((meta.gender || "") !== "男") return false;
  if ((STUDENT_GENDERS[student] || "") !== "女") return false;
  return true;
}
function aloneReason(teacher, student) {
  if (isAloneNg(teacher, student)) return EXPLICIT_ALONE_MESSAGE;
  if (genderNeedsChaperone(teacher, student)) return GENDER_ALONE_MESSAGE;
  return "";
}
function meetNgProblem(lesson, day, period) {
  if (!lesson.student || !lesson.campus) return "";
  for (const row of DATA) {
    if (row === lesson || row.mode !== "対面" || !row.period) continue;
    if (row.date !== day || row.period !== period || row.campus !== lesson.campus) continue;
    if (isMeetNg(lesson.student, row.student)) {
      return "顔合わせNGのため " + row.student + " と同じ校舎・時限の対面は不可です";
    }
  }
  return "";
}
function aloneNgProblem(lesson, day, period) {
  const reason = aloneReason(lesson.teacher, lesson.student);
  if (!reason || !lesson.campus) return "";
  const facePeriods = {};
  for (const row of DATA) {
    const use = row === lesson
      ? { teacher: lesson.teacher, mode: "対面", campus: lesson.campus, date: day, period }
      : row;
    if (use.mode !== "対面" || use.campus !== lesson.campus || use.date !== day || !use.period) continue;
    if (!facePeriods[use.teacher]) facePeriods[use.teacher] = new Set();
    facePeriods[use.teacher].add(use.period);
  }
  for (const [name, periods] of Object.entries(facePeriods)) {
    if (name === lesson.teacher) continue;
    if (periods.has(period)) return "";
  }
  for (const name of EMPLOYEES) {
    if (name === lesson.teacher) continue;
    const periods = facePeriods[name];
    if (!periods || !periods.size) continue;
    if (expandEmployeePresence(periods).has(period)) return "";
  }
  return reason;
}

function placementProblem(lesson) {
  return moveProblem(lesson, lesson.date, lesson.period, true);
}

function studentHasLessonAt(student, day, period) {
  if (!student) return false;
  return DATA.some((row) => row.student === student && row.date === day && row.period === period && row.period);
}

function studentCanAttendSlot(student, day, period, mode) {
  if (!student) return false;
  const code = codeAt(CODES.students, student, day, period);
  if (code === null || code === undefined) return false;
  if (code === 0) return false;
  if (mode === "対面" && code === 2) return false;
  if (mode === "オンライン") return code === 1 || code === 2;
  return code !== 0;
}

function isStudentScheduleOpen(student, day, period, mode) {
  return studentCanAttendSlot(student, day, period, mode) && !studentHasLessonAt(student, day, period);
}

let slotHintPinned = null;

function isPartTimeTeacher(name) {
  const meta = teacherMetaFor(name);
  return Boolean(meta && meta.role === "非常勤");
}

function teacherWorksAt(teacher, day, period) {
  if (!teacher || !day || !period) return false;
  const code = codeAt(CODES.teachers, teacher, day, period);
  if (isPartTimeTeacher(teacher)) return code === 1;
  if (code === 0) return false;
  return true;
}

function teacherStudentRequestWant(student, teacher) {
  let face = 0;
  let online = 0;
  for (const line of REQUESTS[student] || []) {
    if (!teacherNameMatches(line.teacher, teacher)) continue;
    face += line.face || 0;
    online += line.online || 0;
  }
  return { face, online, total: face + online };
}

function countTeacherStudentOpenSlots(student, teacher) {
  /** 講師と生徒の希望が重なる時限数（他コマの占有は見ない）。 */
  const want = teacherStudentRequestWant(student, teacher);
  if (!want.total) return 0;
  let n = 0;
  for (const day of eachDay()) {
    for (let period = 1; period <= 8; period += 1) {
      if (!teacherWorksAt(teacher, day, period)) continue;
      const face = studentCanAttendSlot(student, day, period, "対面");
      const online = studentCanAttendSlot(student, day, period, "オンライン");
      if (want.face && !want.online) {
        if (face) n += 1;
      } else if (want.online && !want.face) {
        if (online) n += 1;
      } else if (face || online) {
        n += 1;
      }
    }
  }
  return n;
}

const physicalUnfinishCache = new Map();
function studentPhysicallyUnfinishable(student, teacher) {
  /** 非常勤のみ。申し込みコマ数より共通空きが少なく、物理的に組み切れない。 */
  const key = student + "|" + teacher;
  if (physicalUnfinishCache.has(key)) return physicalUnfinishCache.get(key);
  let result = false;
  if (isPartTimeTeacher(teacher)) {
    const want = teacherStudentRequestWant(student, teacher).total;
    result = want > 0 && countTeacherStudentOpenSlots(student, teacher) < want;
  }
  physicalUnfinishCache.set(key, result);
  return result;
}

function studentPhysicallyUnfinishableAny(student) {
  /** 生徒一覧用。非常勤で組み切れない担当があるときだけ緑。 */
  if (!student) return false;
  const filter = peopleShortTeachers();
  if (filter.length) {
    return filter.some((teacher) => studentPhysicallyUnfinishable(student, teacher));
  }
  const seen = new Set();
  for (const line of REQUESTS[student] || []) {
    const teacher = String(line.teacher || "").trim();
    if (!teacher || seen.has(teacher)) continue;
    seen.add(teacher);
    if (studentPhysicallyUnfinishable(student, teacher)) return true;
  }
  return false;
}

function relatedStudentsForTeacher(teacher) {
  const names = new Set();
  for (const [student, lines] of Object.entries(REQUESTS)) {
    if ((lines || []).some((line) => teacherNameMatches(line.teacher, teacher))) names.add(student);
  }
  for (const row of DATA) {
    if (row.teacher === teacher && row.student && !isGroupLesson(row)) names.add(row.student);
  }
  for (const student of assignedStudents(teacher)) names.add(student);
  return names;
}

function canAddFromSlotSuggest() {
  return Boolean(state.edit && canEdit());
}

function canMoveFromSlotSuggest() {
  return Boolean(state.edit && canEdit());
}

function studentsWhoCanUseSlot(day, period) {
  /** 講師画面の空枠ヒント。閲覧でも候補を緑表示。追加クリックは編集時のみ。 */
  if (state.mode !== "teacher" || !state.name || !day || !period) return [];
  const teacher = state.name;
  const list = [];
  for (const student of relatedStudentsForTeacher(teacher)) {
    const draft = draftFromSlotSuggest(student, day, period);
    if (!draft) continue;
    if (placementProblem(draft)) continue;
    const short = studentShortCount(student, [teacher]);
    list.push({
      name: student,
      short,
      subject: draft.subject,
      mode: draft.mode,
      campus: draft.campus || "",
      draft,
      impossible: studentPhysicallyUnfinishable(student, teacher),
      placeable: true,
    });
  }
  // この枠には置けないが、物理的に組み切れない担当生徒も緑で出す
  const shown = new Set(list.map((item) => item.name));
  for (const student of relatedStudentsForTeacher(teacher)) {
    if (shown.has(student)) continue;
    if (!studentPhysicallyUnfinishable(student, teacher)) continue;
    const short = studentShortCount(student, [teacher]);
    if (short <= 0) continue;
    list.push({
      name: student,
      short,
      subject: "",
      mode: "",
      campus: "",
      draft: null,
      impossible: true,
      placeable: false,
    });
  }
  list.sort((a, b) => {
    const aImp = a.impossible ? 0 : 1;
    const bImp = b.impossible ? 0 : 1;
    if (aImp !== bImp) return aImp - bImp;
    const aPlace = a.placeable ? 0 : 1;
    const bPlace = b.placeable ? 0 : 1;
    if (aPlace !== bPlace) return aPlace - bPlace;
    const aNeed = a.short > 0 ? 0 : 1;
    const bNeed = b.short > 0 ? 0 : 1;
    if (aNeed !== bNeed) return aNeed - bNeed;
    if (b.short !== a.short) return b.short - a.short;
    return compareName(a.name, b.name);
  });
  return list;
}

function slotMoveFromLabel(lesson) {
  if (!lesson || !lesson.date || !lesson.period) return "";
  return lesson.date.slice(5).replace("-", "/") + " " + lesson.period + "限";
}

function lessonsWhoCanMoveToSlot(day, period) {
  /** この空枠へ移動できる、いまの講師の個別コマ。 */
  if (state.mode !== "teacher" || !state.name || !day || !period) return [];
  const teacher = state.name;
  const list = [];
  for (const row of DATA) {
    if (row.teacher !== teacher) continue;
    if (row.kind !== "非常勤個別" && row.kind !== "常勤個別") continue;
    if (!row.student || !row.period) continue;
    if (row.date === day && row.period === period) continue;
    if (lessonLocked(row)) continue;
    const campus = resolveMoveCampus(row, day, period);
    if (campus === null) continue;
    list.push({
      name: row.student,
      short: studentShortCount(row.student, [teacher]),
      subject: row.subject || "",
      mode: row.mode || "",
      campus: campus || row.campus || "",
      lesson: row,
      fromLabel: slotMoveFromLabel(row),
      placeable: true,
      movable: true,
      impossible: false,
    });
  }
  list.sort((a, b) => {
    const aSame = a.lesson && a.lesson.date === day ? 0 : 1;
    const bSame = b.lesson && b.lesson.date === day ? 0 : 1;
    if (aSame !== bSame) return aSame - bSame;
    const aNeed = a.short > 0 ? 0 : 1;
    const bNeed = b.short > 0 ? 0 : 1;
    if (aNeed !== bNeed) return aNeed - bNeed;
    if (b.short !== a.short) return b.short - a.short;
    const aPeriod = a.lesson ? a.lesson.period : 99;
    const bPeriod = b.lesson ? b.lesson.period : 99;
    if (aPeriod !== bPeriod) return aPeriod - bPeriod;
    return compareName(a.name, b.name);
  });
  return list;
}

function clearSlotCandidates() {
  const box = document.getElementById("slot-candidates");
  if (!box) return;
  box.hidden = true;
  box.replaceChildren();
}

function assignedSubjectsForTeacher(student, teacher) {
  const found = [];
  const bySubject = ASSIGNED_TEACHERS[student] || {};
  for (const subject of SUBJECTS) {
    const names = bySubject[subject] || [];
    if (names.some((name) => teacherNameMatches(name, teacher))) found.push(subject);
  }
  for (const subject of Object.keys(bySubject)) {
    if (found.includes(subject)) continue;
    const names = bySubject[subject] || [];
    if (names.some((name) => teacherNameMatches(name, teacher))) found.push(subject);
  }
  return found;
}

function faceCampusFor(student, teacher, subject) {
  const table = FACE_CAMPUSES[student] || {};
  if (subject) {
    const keyed = table[subject + "|" + teacher];
    if (keyed) return keyed;
    for (const [key, campus] of Object.entries(table)) {
      if (!key.includes("|")) continue;
      const [subj, name] = key.split("|");
      if (subj === subject && teacherNameMatches(name, teacher) && campus) return campus;
    }
  }
  if (table[teacher]) return table[teacher];
  for (const [key, campus] of Object.entries(table)) {
    if (key.includes("|")) {
      const name = key.split("|")[1];
      if (teacherNameMatches(name, teacher) && campus) return campus;
    } else if (teacherNameMatches(key, teacher) && campus) {
      return campus;
    }
  }
  return "";
}

function draftFromSlotSuggest(student, day, period) {
  const teacher = state.name;
  if (!teacher || !student || !day || !period) return null;
  const faceOk = isStudentScheduleOpen(student, day, period, "対面");
  const onlineOk = isStudentScheduleOpen(student, day, period, "オンライン");
  if (!faceOk && !onlineOk) return null;
  const lines = REQUESTS[student] || [];
  const placedMap = new Map(placedLines(student).map((line) => [requestLineKey(line), line]));
  const picks = [];
  for (const want of lines) {
    if (!teacherNameMatches(want.teacher, teacher)) continue;
    const got = placedMap.get(requestLineKey(want)) || { face: 0, online: 0 };
    const subject = want.subject || SUBJECTS[0];
    const needs = requestModeNeeds(want, got);
    if (faceOk && needs.faceNeed > 0) picks.push({ subject, mode: "対面", need: needs.faceNeed });
    if (onlineOk && needs.onlineNeed > 0) picks.push({ subject, mode: "オンライン", need: needs.onlineNeed });
  }
  if (!picks.length) {
    const matched = lines.find((line) => teacherNameMatches(line.teacher, teacher));
    const assigned = assignedSubjectsForTeacher(student, teacher);
    const subject = (matched && matched.subject) || assigned[0] || SUBJECTS[0];
    if (faceOk) picks.push({ subject, mode: "対面", need: 0 });
    if (onlineOk) picks.push({ subject, mode: "オンライン", need: 0 });
  }
  picks.sort((a, b) => {
    if (b.need !== a.need) return b.need - a.need;
    if (a.mode === b.mode) return 0;
    return a.mode === "対面" ? -1 : 1;
  });
  // 複数校舎OKなら置ける校舎を順に試し、1つでも通ればそれを採用
  for (const pick of picks) {
    const base = {
      kind: kindForTeacher(teacher),
      teacher,
      student,
      subject: pick.subject,
      mode: pick.mode,
      date: day,
      period,
    };
    if (pick.mode === "オンライン") {
      const lesson = Object.assign({}, base, { campus: "" });
      if (!placementProblem(lesson)) return lesson;
      continue;
    }
    const campuses = rankCampusesForSlot(teacher, student, pick.subject, day, period);
    for (const campus of campuses) {
      const lesson = Object.assign({}, base, { campus });
      if (!placementProblem(lesson)) return lesson;
    }
  }
  return null;
}

function commitSlotSuggestAdd(student, day, period) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit) {
    note.textContent = "編集モードで追加してください";
    return;
  }
  if (state.mode !== "teacher" || !state.name) {
    note.textContent = "講師ページで追加してください";
    return;
  }
  const lesson = draftFromSlotSuggest(student, day, period);
  if (!lesson) {
    note.textContent = "この枠には追加できません";
    return;
  }
  if (personLocked("teacher", lesson.teacher) || personLocked("student", lesson.student)) {
    note.textContent = "ロック中の講師か生徒には追加できません";
    return;
  }
  const problem = placementProblem(lesson);
  if (problem) {
    note.textContent = problem;
    return;
  }
  DATA.push(lesson);
  slotHintPinned = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  const where = [lesson.subject, lesson.mode, lesson.campus].filter(Boolean).join("·");
  note.textContent = lesson.student + " を追加しました（" + where + "）";
  saveAdd(lesson);
}

function commitSlotSuggestMove(lesson, day, period) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit) {
    note.textContent = "編集モードで移動してください";
    return;
  }
  if (state.mode !== "teacher" || !state.name) {
    note.textContent = "講師ページで移動してください";
    return;
  }
  if (!lesson) {
    note.textContent = "移動するコマがありません";
    return;
  }
  const campus = resolveMoveCampus(lesson, day, period);
  if (campus === null) {
    note.textContent = moveProblem(lesson, day, period) || "そこには置けません";
    return;
  }
  if (personLocked("teacher", lesson.teacher) || personLocked("student", lesson.student)) {
    note.textContent = "ロック中の講師か生徒は移動できません";
    return;
  }
  const fromDate = lesson.date;
  const fromPeriod = lesson.period;
  const beforeKey = lessonLockKey(lesson);
  lesson.campus = campus;
  lesson.date = day;
  lesson.period = period;
  retargetLessonLock(beforeKey, lesson);
  slotHintPinned = null;
  state.pick = null;
  state.slot = null;
  state.displace = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  note.textContent =
    lesson.student + " を移動しました（" + fromPeriod + "限→" + period + "限）";
  saveMove(lesson, fromDate, fromPeriod);
}

function appendSlotCandidateButtons(box, list, options) {
  const allowClick = Boolean(options && options.allowClick);
  const partTimeView = Boolean(options && options.partTimeView);
  const kind = (options && options.kind) || "add";
  const day = options && options.day;
  const period = options && options.period;
  list.forEach((item, index) => {
    if (index) box.append(document.createTextNode("、"));
    const detail = [item.subject, item.mode, item.campus].filter(Boolean).join("·");
    const fromBit = item.fromLabel ? "←" + item.fromLabel : "";
    const text =
      item.name +
      (item.short > 0 ? "(-" + item.short + ")" : "") +
      (detail ? "·" + detail : "") +
      fromBit;
    const highlight = partTimeView && (item.short > 0 || item.impossible);
    if (!item.placeable || !allowClick) {
      const span = document.createElement("span");
      span.className = highlight ? "slot-cand-impossible" : "slot-label";
      span.textContent = text;
      span.title = item.impossible
        ? "希望と出勤の重なりが足りず、物理的に組み切れません"
        : item.placeable
          ? kind === "move"
            ? "この枠へ移動できます（移動は編集ONで）"
            : "この枠に入れられます（追加は編集ONで）"
          : text;
      box.append(span);
      return;
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className =
      "slot-cand" + (highlight ? " impossible" : "") + (kind === "move" ? " move" : "");
    button.textContent = text;
    button.title =
      kind === "move"
        ? "クリックで移動: " + (item.fromLabel || "") + " → この枠 · " + detail
        : item.impossible
          ? "空きが足りず組み切れない生徒 · クリックでこの枠には追加可: " + detail
          : "クリックで追加: " + detail;
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (kind === "move") commitSlotSuggestMove(item.lesson, day, period);
      else commitSlotSuggestAdd(item.name, day, period);
    });
    box.append(button);
  });
}

function renderSlotCandidates(day, period) {
  const box = document.getElementById("slot-candidates");
  if (!box) return;
  if (state.mode !== "teacher" || !day || !period) {
    clearSlotCandidates();
    return;
  }
  const list = studentsWhoCanUseSlot(day, period);
  const movers = lessonsWhoCanMoveToSlot(day, period);
  const label = day.slice(5).replace("-", "/") + " " + period + "限";
  const allowAdd = canAddFromSlotSuggest();
  const allowMove = canMoveFromSlotSuggest();
  box.replaceChildren();
  const title = document.createElement("span");
  title.className = "slot-label";
  const placeable = list.filter((item) => item.placeable);
  const impossible = list.filter((item) => item.impossible);
  const partTimeView = isPartTimeTeacher(state.name);
  if (placeable.length && allowAdd) {
    title.textContent = partTimeView
      ? label + " に入れられる生徒（緑＝非常勤で不足・組み切れ / クリックで追加）: "
      : label + " に入れられる生徒（クリックで追加）: ";
  } else if (placeable.length) {
    title.textContent = partTimeView
      ? label + " に入れられる生徒（緑＝非常勤で不足・組み切れ）: "
      : label + " に入れられる生徒: ";
  } else if (impossible.length) {
    title.textContent = label + " · 緑＝非常勤で空きが足りず組み切れない生徒: ";
  } else if (movers.length) {
    title.textContent = label + " に新規で入れられる生徒はいません";
  } else {
    title.textContent = label + " に入れられる生徒はいません";
  }
  box.append(title);
  if (list.length) {
    appendSlotCandidateButtons(box, list, {
      allowClick: allowAdd,
      partTimeView,
      kind: "add",
      day,
      period,
    });
  }
  if (movers.length) {
    if (list.length) box.append(document.createElement("br"));
    const moveTitle = document.createElement("span");
    moveTitle.className = "slot-label";
    moveTitle.textContent = allowMove
      ? "移動できる生徒（青・クリックで移動）: "
      : "移動できる生徒: ";
    box.append(moveTitle);
    appendSlotCandidateButtons(box, movers, {
      allowClick: allowMove,
      partTimeView: false,
      kind: "move",
      day,
      period,
    });
  }
  box.hidden = false;
}

function showSlotCandidates(day, period) {
  slotHintPinned = { day, period };
  renderSlotCandidates(day, period);
}

function refreshPinnedSlotCandidates() {
  if (state.mode !== "teacher") {
    slotHintPinned = null;
    clearSlotCandidates();
    return;
  }
  if (!slotHintPinned) {
    clearSlotCandidates();
    return;
  }
  renderSlotCandidates(slotHintPinned.day, slotHintPinned.period);
}

function clearSelectionHighlights(options) {
  /** 選択・移動候補・空き候補・強調を外す。focus:false なら人物強調は残す。 */
  const keepFocus = Boolean(options && options.focus === false);
  let changed = false;
  if (state.pick || state.slot || state.displace) {
    state.pick = null;
    state.slot = null;
    state.displace = null;
    changed = true;
  }
  if (slotHintPinned) {
    slotHintPinned = null;
    clearSlotCandidates();
    changed = true;
  }
  if (!keepFocus && state.focus) {
    state.focus = "";
    changed = true;
  }
  if (changed) {
    syncEditProps();
    syncLockButtons();
    renderBoard();
  }
  return changed;
}

function bindEmptySlotHint(cell, day, period, empty) {
  if (!empty) return;
  cell.addEventListener("click", (event) => {
    if (state.mode !== "teacher") return;
    // 移動・コピー・追加・退避先クリックは cell 側の配置処理へ回す
    if (
      state.edit &&
      (state.displace ||
        state.tool === "move" ||
        state.tool === "copy" ||
        state.tool === "add" ||
        state.tool === "delete" ||
        state.tool === "duty" ||
        state.tool === "attend")
    ) {
      return;
    }
    event.stopPropagation();
    // ハイライト外（空きマス）クリックで解除
    if (state.pick || state.slot || state.displace || state.focus || slotHintPinned) {
      clearSelectionHighlights();
      return;
    }
    showSlotCandidates(day, period);
    renderBoard();
  });
}

function swapProblem(left, right) {
  const leftDate = left.date;
  const leftPeriod = left.period;
  const rightDate = right.date;
  const rightPeriod = right.period;
  left.date = rightDate;
  left.period = rightPeriod;
  right.date = leftDate;
  right.period = leftPeriod;
  let problem = "";
  try {
    const first = placementProblem(left);
    const second = placementProblem(right);
    if (first) problem = (left.student ? left.student + ": " : "") + first;
    else if (second) problem = (right.student ? right.student + ": " : "") + second;
  } finally {
    left.date = leftDate;
    left.period = leftPeriod;
    right.date = rightDate;
    right.period = rightPeriod;
  }
  return problem;
}

function travelClash(lesson, field, person, day, period) {
  return Boolean(travelClashHit(lesson, field, person, day, period));
}

function travelClashHit(lesson, field, person, day, period) {
  if (!person || !lesson.campus) return null;
  if (field === "student" && lesson.mode !== "対面") return null;
  for (const row of DATA) {
    if (row === lesson || row.kind === "公休" || !row.period) continue;
    if (field === "student" && row.mode !== "対面") continue;
    if (row[field] !== person || row.date !== day || !row.campus || row.campus === lesson.campus) continue;
    if (Math.abs(row.period - period) === 1) {
      return { field, period: row.period, campus: row.campus, who: row[field] };
    }
  }
  return null;
}

function withLessonCampus(lesson, campus, fn) {
  const prev = lesson.campus;
  lesson.campus = campus;
  try {
    return fn();
  } finally {
    lesson.campus = prev;
  }
}

function neighborCampusesForMove(lesson, day, period) {
  /** 置き先の隣コマにある講師の実施校舎。OL移動ではここへ寄せる。 */
  const found = [];
  if (!lesson || !lesson.teacher) return found;
  for (const row of DATA) {
    if (row === lesson || row.kind === "公休" || !row.period || !row.campus) continue;
    if (row.teacher !== lesson.teacher || row.date !== day) continue;
    if (Math.abs(row.period - period) !== 1) continue;
    if (!found.includes(row.campus)) found.push(row.campus);
  }
  return found;
}

function onlineMoveCampusOptions(lesson, day, period) {
  /** OLは新規追加と同様、隣校舎寄せ→現状→希望校舎→校舎なしの順で試す。 */
  const options = [];
  const push = (campus) => {
    if (options.includes(campus)) return;
    options.push(campus);
  };
  for (const campus of neighborCampusesForMove(lesson, day, period)) push(campus);
  push(lesson.campus || "");
  for (const campus of rankCampusesForSlot(lesson.teacher, lesson.student, lesson.subject, day, period)) {
    push(campus);
  }
  push("");
  return options;
}

function resolveMoveCampus(lesson, day, period) {
  /** 置ける校舎。OLは校舎を付け替えて探る。置けなければ null。 */
  if (!lesson) return null;
  if (lesson.mode !== "オンライン") {
    return moveProblem(lesson, day, period) ? null : lesson.campus || "";
  }
  for (const campus of onlineMoveCampusOptions(lesson, day, period)) {
    if (!withLessonCampus(lesson, campus, () => moveProblem(lesson, day, period))) return campus;
  }
  return null;
}

function moveProblemFlexible(lesson, day, period) {
  /** 移動候補判定。OLは別校舎へ寄せられれば不足にしない。 */
  if (resolveMoveCampus(lesson, day, period) !== null) return "";
  return moveProblem(lesson, day, period);
}

function travelClashReason(lesson, day, period) {
  const teacherHit = travelClashHit(lesson, "teacher", lesson.teacher, day, period);
  const studentHit = travelClashHit(lesson, "student", lesson.student, day, period);
  const hit = teacherHit || studentHit;
  if (!hit) return "";
  const who = hit.field === "teacher" ? "講師" : "生徒";
  return (
    who +
    "の隣の" +
    hit.period +
    "限が" +
    hit.campus +
    "のため、" +
    (lesson.campus || "") +
    "では置けません（移動の1コマが必要）"
  );
}

function campusMovesExceeded(lesson, field, person, day, period) {
  if (!person || !lesson.campus) return false;
  if (field === "student" && lesson.mode !== "対面") return false;
  const points = [{ period, campus: lesson.campus }];
  for (const row of DATA) {
    if (row === lesson || row.kind === "公休" || !row.period) continue;
    if (field === "student" && row.mode !== "対面") continue;
    if (row[field] !== person || row.date !== day || !row.campus) continue;
    points.push({ period: row.period, campus: row.campus });
  }
  points.sort((a, b) => a.period - b.period);
  const sequence = [];
  for (const point of points) {
    if (!sequence.length || sequence[sequence.length - 1] !== point.campus) sequence.push(point.campus);
  }
  return sequence.length - 1 >= 2;
}

function rebuildMaps() {
  teacherEntries.clear();
  studentEntries.clear();
  physicalUnfinishCache.clear();
  for (const row of DATA) {
    add(teacherEntries, row.teacher, row);
    add(studentEntries, row.student, row);
  }
}

function rememberMove(lesson, fromDate, fromPeriod) {
  const moves = JSON.parse(localStorage.getItem(MANUAL_KEY) || "[]");
  moves.push({
    kind: lesson.kind,
    teacher: lesson.teacher,
    student: lesson.student,
    subject: lesson.subject,
    mode: lesson.mode,
    fromDate: fromDate,
    fromPeriod: fromPeriod,
    toDate: lesson.date,
    toPeriod: lesson.period,
  });
  localStorage.setItem(MANUAL_KEY, JSON.stringify(moves));
}

function forgetMove(lesson, fromDate, fromPeriod) {
  const moves = JSON.parse(localStorage.getItem(MANUAL_KEY) || "[]");
  const kept = moves.filter((move) => !(move.teacher === lesson.teacher && move.student === lesson.student && move.subject === lesson.subject && move.mode === lesson.mode && move.fromDate === fromDate && move.fromPeriod === fromPeriod && move.toDate === lesson.date && move.toPeriod === lesson.period));
  localStorage.setItem(MANUAL_KEY, JSON.stringify(kept));
}

function lessonSpec(lesson, fromDate, fromPeriod, toDate, toPeriod) {
  const spec = {
    kind: lesson.kind,
    teacher: lesson.teacher,
    student: lesson.student,
    subject: lesson.subject,
    mode: lesson.mode,
    campus: lesson.campus,
    from: { date: fromDate, period: fromPeriod },
  };
  if (toDate) spec.to = { date: toDate, period: toPeriod };
  if (PLAN) spec.plan = PLAN;
  const editor = editorAuth();
  if (editor) spec.editor = editor;
  return spec;
}

function saveMove(lesson, fromDate, fromPeriod) {
  const generation = ++saveGeneration;
  rememberMove(lesson, fromDate, fromPeriod);
  const note = document.getElementById("move-note");
  fetch("/move", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(lessonSpec(lesson, fromDate, fromPeriod, lesson.date, lesson.period)),
  }).then((response) => {
    if (!response.ok) return response.json().then((body) => Promise.reject(new Error(body.reason || "保存できませんでした")));
    forgetMove(lesson, fromDate, fromPeriod);
    if (generation === saveGeneration) note.textContent = "移動を保存しました";
  }).catch((error) => {
    if (error instanceof TypeError) {
      note.textContent = "画面上では移動しました。保存サーバーが止まっているので、再読み込みすると戻ります。";
      return;
    }
    if (generation !== saveGeneration) return;
    forgetMove(lesson, fromDate, fromPeriod);
    lesson.date = fromDate;
    lesson.period = fromPeriod;
    rebuildMaps();
    renderBoard();
    note.textContent = error.message || String(error);
  });
}

function saveSwap(left, leftFrom, right, rightFrom) {
  const generation = ++saveGeneration;
  rememberMove(left, leftFrom.date, leftFrom.period);
  rememberMove(right, rightFrom.date, rightFrom.period);
  const note = document.getElementById("move-note");
  fetch("/swap", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      left: lessonSpec(left, leftFrom.date, leftFrom.period, left.date, left.period),
      right: lessonSpec(right, rightFrom.date, rightFrom.period, right.date, right.period),
      editor: editorAuth(),
      plan: PLAN || undefined,
    }),
  }).then((response) => {
    if (!response.ok) return response.json().then((body) => Promise.reject(new Error(body.reason || "保存できませんでした")));
    forgetMove(left, leftFrom.date, leftFrom.period);
    forgetMove(right, rightFrom.date, rightFrom.period);
    if (generation === saveGeneration) note.textContent = "入れ替えを保存しました";
  }).catch((error) => {
    if (error instanceof TypeError) {
      note.textContent = "画面上では入れ替えました。保存サーバーが止まっているので、再読み込みすると戻ります。";
      return;
    }
    if (generation !== saveGeneration) return;
    forgetMove(left, leftFrom.date, leftFrom.period);
    forgetMove(right, rightFrom.date, rightFrom.period);
    left.date = leftFrom.date;
    left.period = leftFrom.period;
    right.date = rightFrom.date;
    right.period = rightFrom.period;
    rebuildMaps();
    renderBoard();
    note.textContent = error.message || String(error);
  });
}

function rememberDelete(lesson) {
  const rows = JSON.parse(localStorage.getItem(DELETE_KEY) || "[]");
  rows.push({
    kind: lesson.kind,
    teacher: lesson.teacher,
    student: lesson.student,
    subject: lesson.subject,
    mode: lesson.mode,
    date: lesson.date,
    period: lesson.period,
  });
  localStorage.setItem(DELETE_KEY, JSON.stringify(rows));
}

function forgetDelete(lesson) {
  const rows = JSON.parse(localStorage.getItem(DELETE_KEY) || "[]");
  const kept = rows.filter((spec) => !(spec.kind === lesson.kind && spec.teacher === lesson.teacher && spec.student === lesson.student && spec.subject === lesson.subject && spec.mode === lesson.mode && spec.date === lesson.date && spec.period === lesson.period));
  localStorage.setItem(DELETE_KEY, JSON.stringify(kept));
}

function saveDelete(lesson) {
  const generation = ++saveGeneration;
  rememberDelete(lesson);
  const note = document.getElementById("move-note");
  fetch("/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(lessonSpec(lesson, lesson.date, lesson.period || 0)),
  }).then((response) => {
    if (!response.ok) return response.json().then((body) => Promise.reject(new Error(body.reason || "保存できませんでした")));
    forgetDelete(lesson);
    if (generation === saveGeneration) note.textContent = "削除を保存しました";
  }).catch((error) => {
    if (error instanceof TypeError) {
      note.textContent = "画面上では削除しました。保存サーバーが止まっているので、再読み込みすると戻ります。";
      return;
    }
    if (generation !== saveGeneration) return;
    forgetDelete(lesson);
    DATA.push(lesson);
    rebuildMaps();
    renderPeople();
    renderBoard();
    note.textContent = error.message || String(error);
  });
}

function findHoliday(teacher, day) {
  return DATA.find((row) => row.kind === "公休" && row.teacher === teacher && row.date === day) || null;
}

function holidayMoveProblem(holiday, day) {
  /** 公休を別日へ移せない理由。空なら移してよい。 */
  if (!holiday || holiday.kind !== "公休") return "公休ではありません";
  if (!holiday.teacher) return "講師がありません";
  if (holiday.date === day) return "";
  for (const row of DATA) {
    if (row === holiday) continue;
    if (row.kind === "公休" && row.teacher === holiday.teacher && row.date === day) {
      return "その日はすでに公休です";
    }
    if (row.teacher === holiday.teacher && row.date === day && row.kind !== "公休" && row.period) {
      return "その日に授業があるので公休にできません";
    }
  }
  return "";
}

function commitDeleteHoliday(teacher, day) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit || state.tool !== "delete") {
    note.textContent = "削除するときは編集→削除を押してください";
    return;
  }
  if (!window.confirm(teacher + " の " + label(day) + " 公休を削除しますか？")) return;
  const holiday = findHoliday(teacher, day);
  if (!holiday) {
    note.textContent = "公休が見つかりません";
    return;
  }
  const index = DATA.indexOf(holiday);
  if (index < 0) {
    note.textContent = "公休が見つかりません";
    return;
  }
  DATA.splice(index, 1);
  rebuildMaps();
  renderPeople();
  renderBoard();
  saveDelete({
    kind: "公休",
    teacher,
    student: "",
    subject: "",
    mode: "",
    campus: "",
    date: day,
    period: 0,
  });
}

function commitMoveHoliday(holiday, day) {
  const note = document.getElementById("move-note");
  if (!canEdit()) {
    note.textContent = "編集権限がありません";
    return;
  }
  if (!state.edit || state.tool !== "move") {
    note.textContent = "移動するときは編集を押してください";
    return;
  }
  const problem = holidayMoveProblem(holiday, day);
  if (problem) {
    note.textContent = problem;
    return;
  }
  const fromDate = holiday.date;
  holiday.date = day;
  holiday.period = holiday.period || 0;
  state.pick = null;
  state.slot = null;
  state.displace = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  note.textContent = holiday.teacher + " の公休を " + label(day) + " へ移動しました";
  saveMove(holiday, fromDate, 0);
}

function commitMove(lesson, day, period) {
  const note = document.getElementById("move-note");
  if (!canEdit()) {
    note.textContent = "編集権限がありません";
    return;
  }
  if (!state.edit || state.tool !== "move") {
    note.textContent = "移動するときは編集を押してください";
    return;
  }
  const campus = resolveMoveCampus(lesson, day, period);
  if (campus === null) {
    note.textContent = moveProblem(lesson, day, period) || "そこには置けません";
    return;
  }
  const fromDate = lesson.date;
  const fromPeriod = lesson.period;
  const beforeKey = lessonLockKey(lesson);
  lesson.campus = campus;
  lesson.date = day;
  lesson.period = period;
  retargetLessonLock(beforeKey, lesson);
  state.pick = null;
  state.slot = null;
  state.displace = null;
  rebuildMaps();
  renderBoard();
  saveMove(lesson, fromDate, fromPeriod);
}

function commitSwap(left, right) {
  const note = document.getElementById("move-note");
  if (!canEdit()) {
    note.textContent = "編集権限がありません";
    return;
  }
  if (!state.edit || state.tool !== "move") {
    note.textContent = "移動するときは編集を押してください";
    return;
  }
  const problem = swapProblem(left, right);
  if (problem) {
    note.textContent = problem;
    return;
  }
  const leftFrom = { date: left.date, period: left.period };
  const rightFrom = { date: right.date, period: right.period };
  const leftKey = lessonLockKey(left);
  const rightKey = lessonLockKey(right);
  left.date = rightFrom.date;
  left.period = rightFrom.period;
  right.date = leftFrom.date;
  right.period = leftFrom.period;
  retargetLessonLock(leftKey, left);
  retargetLessonLock(rightKey, right);
  state.pick = null;
  state.slot = null;
  rebuildMaps();
  renderBoard();
  saveSwap(left, leftFrom, right, rightFrom);
}

function lessonLabel(lesson) {
  const who = lesson.student || lesson.teacher || "";
  const subject = subjectLine(lesson) || lesson.subject || "授業";
  return who ? who + " の " + subject : subject;
}
function removeLessonLocal(lesson) {
  if (lesson.kind !== "非常勤個別" && lesson.kind !== "常勤個別") return "このコマは削除できません";
  const locked = lockReason(lesson);
  if (locked) return locked;
  const key = lessonLockKey(lesson);
  if (key && locks.lessons.has(key)) {
    locks.lessons.delete(key);
    saveLocks();
  }
  const index = DATA.indexOf(lesson);
  if (index >= 0) DATA.splice(index, 1);
  return "";
}
function displaceOptionCount(lesson) {
  if (!lesson) return 0;
  const rows = source().get(state.name) || [];
  const holidays = new Set(rows.filter((row) => row.kind === "公休").map((row) => row.date));
  let count = 0;
  for (const day of eachDay()) {
    if (holidays.has(day)) continue;
    for (let period = 1; period <= 8; period += 1) {
      if (lesson.date === day && lesson.period === period) continue;
      if (resolveMoveCampus(lesson, day, period) !== null) count += 1;
    }
  }
  return count;
}
function canDisplaceTo(day, period) {
  if (!state.edit || !state.displace) return false;
  if (state.displace.date === day && state.displace.period === period) return false;
  return resolveMoveCampus(state.displace, day, period) !== null;
}
function commitDisplace(day, period) {
  const note = document.getElementById("move-note");
  const lesson = state.displace;
  if (!canEdit() || !state.edit || !lesson) return;
  const campus = resolveMoveCampus(lesson, day, period);
  if (campus === null) {
    note.textContent = moveProblem(lesson, day, period) || "そこには退避できません";
    return;
  }
  const fromDate = lesson.date;
  const fromPeriod = lesson.period;
  const beforeKey = lessonLockKey(lesson);
  lesson.campus = campus;
  lesson.date = day;
  lesson.period = period;
  retargetLessonLock(beforeKey, lesson);
  state.displace = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  saveMove(lesson, fromDate, fromPeriod);
  const action =
    state.tool === "add" ? "追加" : state.tool === "copy" ? "コピー" : "移動";
  note.textContent = "空いた赤枠をクリックすると" + action + "します";
}
function offerDisplaceOrReplace(target) {
  const note = document.getElementById("move-note");
  if (target.kind !== "非常勤個別" && target.kind !== "常勤個別") {
    note.textContent = "このコマは退避できません";
    return;
  }
  const locked = lockReason(target);
  if (locked) {
    note.textContent = locked;
    return;
  }
  if (state.displace === target) {
    state.displace = null;
    renderBoard();
    return;
  }
  if (displaceOptionCount(target) > 0) {
    state.displace = target;
    state.slot = null;
    renderBoard();
    return;
  }
  if (state.tool === "add") confirmReplaceAdd(target);
  else if (state.tool === "copy" && state.pick) confirmReplaceCopy(state.pick, target);
  else if (state.tool === "move" && state.pick) confirmReplaceMove(state.pick, target);
}
function confirmReplaceMove(lesson, target) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit || state.tool !== "move") {
    note.textContent = "移動するときは編集を押してください";
    return;
  }
  if (!lesson || !target || lesson === target) return;
  if (target.kind !== "非常勤個別" && target.kind !== "常勤個別") {
    note.textContent = "このコマは削除できません";
    return;
  }
  const locked = lockReason(target);
  if (locked) {
    note.textContent = locked;
    return;
  }
  if (!window.confirm(lessonLabel(target) + " を削除して移動しますか？")) return;
  const day = target.date;
  const period = target.period;
  const removed = removeLessonLocal(target);
  if (removed) {
    note.textContent = removed;
    return;
  }
  const problem = moveProblem(lesson, day, period);
  if (problem) {
    DATA.push(target);
    rebuildMaps();
    renderBoard();
    note.textContent = problem;
    return;
  }
  const fromDate = lesson.date;
  const fromPeriod = lesson.period;
  const beforeKey = lessonLockKey(lesson);
  lesson.date = day;
  lesson.period = period;
  retargetLessonLock(beforeKey, lesson);
  state.pick = null;
  state.slot = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  saveDelete(target);
  saveMove(lesson, fromDate, fromPeriod);
}
function confirmReplaceCopy(lesson, target) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit || state.tool !== "copy") {
    note.textContent = "コピーモードで追加してください";
    return;
  }
  if (!lesson || !target || lesson === target) return;
  if (target.kind !== "非常勤個別" && target.kind !== "常勤個別") {
    note.textContent = "このコマは削除できません";
    return;
  }
  const locked = lockReason(target);
  if (locked) {
    note.textContent = locked;
    return;
  }
  if (personLocked("teacher", lesson.teacher) || personLocked("student", lesson.student)) {
    note.textContent = "ロック中の講師か生徒にはコピーできません";
    return;
  }
  if (!window.confirm(lessonLabel(target) + " を削除してコピーしますか？")) return;
  const day = target.date;
  const period = target.period;
  const removed = removeLessonLocal(target);
  if (removed) {
    note.textContent = removed;
    return;
  }
  const draft = draftLessonAt(lesson, day, period);
  const problem = placementProblem(draft);
  if (problem) {
    DATA.push(target);
    rebuildMaps();
    renderBoard();
    note.textContent = problem;
    return;
  }
  DATA.push(draft);
  state.pick = lesson;
  state.slot = null;
  state.displace = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  saveDelete(target);
  saveAdd(draft, "コピーを追加しました");
}
function confirmReplaceAdd(target) {
  const note = document.getElementById("move-note");
  const error = document.getElementById("add-error");
  if (!canEdit() || !state.edit || state.tool !== "add") {
    error.textContent = "新規モードで追加してください";
    return;
  }
  const draft = addDraftLesson();
  if (!draft) {
    error.textContent = "講師・生徒・科目を入れてください";
    return;
  }
  if (target.kind !== "非常勤個別" && target.kind !== "常勤個別") {
    note.textContent = "このコマは削除できません";
    return;
  }
  const locked = lockReason(target);
  if (locked) {
    note.textContent = locked;
    return;
  }
  if (personLocked("teacher", draft.teacher) || personLocked("student", draft.student)) {
    error.textContent = "ロック中の講師か生徒には追加できません";
    return;
  }
  if (!window.confirm(lessonLabel(target) + " を削除して新規追加しますか？")) return;
  const day = target.date;
  const period = target.period;
  const removed = removeLessonLocal(target);
  if (removed) {
    note.textContent = removed;
    return;
  }
  const lesson = draftLessonAt(draft, day, period);
  const problem = placementProblem(lesson);
  if (problem) {
    DATA.push(target);
    rebuildMaps();
    renderBoard();
    error.textContent = problem;
    note.textContent = problem;
    return;
  }
  DATA.push(lesson);
  error.textContent = "";
  if (state.mode === "teacher") state.name = lesson.teacher;
  else state.name = lesson.student;
  rebuildMaps();
  renderPeople();
  renderBoard();
  note.textContent = "";
  saveDelete(target);
  saveAdd(lesson);
}
function commitDelete(lesson) {
  const note = document.getElementById("move-note");
  if (!canEdit()) {
    note.textContent = "編集権限がありません";
    return;
  }
  if (!state.edit || state.tool !== "delete") {
    note.textContent = "削除するときは削除を押してください";
    return;
  }
  if (!window.confirm(lessonLabel(lesson) + " を削除しますか？")) return;
  const removed = removeLessonLocal(lesson);
  if (removed) {
    note.textContent = removed;
    return;
  }
  state.pick = null;
  state.slot = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  saveDelete(lesson);
}
function canDeleteTarget(item) {
  if (!state.edit || state.tool !== "delete" || state.pick !== item) return false;
  if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") return false;
  return !lessonLocked(item);
}

function bindDrop(cell, day, period) {
  cell.addEventListener("dragover", (event) => {
    if (!canEdit() || !state.edit || state.tool !== "move" || !dragging || cellHasLessonCard(cell)) return;
    event.preventDefault();
    const problem = moveProblemFlexible(dragging, day, period);
    cell.classList.toggle("drop-ok", !problem);
    cell.classList.toggle("drop-no", Boolean(problem));
    event.dataTransfer.dropEffect = problem ? "none" : "move";
  });
  cell.addEventListener("dragleave", () => {
    cell.classList.remove("drop-ok", "drop-no");
  });
  cell.addEventListener("drop", (event) => {
    event.preventDefault();
    event.stopPropagation();
    cell.classList.remove("drop-ok", "drop-no");
    const lesson = dragging;
    dragging = null;
    if (!canEdit() || !state.edit || state.tool !== "move" || !lesson || cellHasLessonCard(cell)) return;
    const campus = resolveMoveCampus(lesson, day, period);
    const note = document.getElementById("move-note");
    if (campus === null) {
      note.textContent = moveProblem(lesson, day, period) || "そこには置けません";
      return;
    }
    const fromDate = lesson.date;
    const fromPeriod = lesson.period;
    const beforeKey = lessonLockKey(lesson);
    lesson.campus = campus;
    lesson.date = day;
    lesson.period = period;
    retargetLessonLock(beforeKey, lesson);
    state.pick = null;
    state.slot = null;
    rebuildMaps();
    renderBoard();
    note.textContent = "";
    saveMove(lesson, fromDate, fromPeriod);
  });
}

function travelGapPeriods(person, day, asTeacher) {
  /** 別校舎の授業のあいだの空き時限（移動に使うマス）。 */
  if (!person) return new Set();
  const rows = [];
  for (const row of DATA) {
    if (row.kind === "公休" || !row.period || !row.campus || row.date !== day) continue;
    if (asTeacher) {
      if (row.teacher !== person) continue;
    } else {
      if (row.student !== person || row.mode !== "対面") continue;
    }
    rows.push(row);
  }
  rows.sort((a, b) => a.period - b.period);
  const gaps = new Set();
  for (let i = 0; i < rows.length - 1; i += 1) {
    const left = rows[i];
    const right = rows[i + 1];
    if (left.campus === right.campus) continue;
    for (let period = left.period + 1; period < right.period; period += 1) {
      gaps.add(period);
    }
  }
  return gaps;
}

function fillTravelMarker(cell) {
  const card = document.createElement("div");
  card.className = "card travel";
  card.textContent = "移動";
  cell.append(card);
}

function cellHasLessonCard(cell) {
  /** 「移動」印は空きマスの目印なので、授業カードとしては数えない。 */
  return Boolean(cell && cell.querySelector(".card:not(.travel)"));
}

function fillCell(cell, items) {
  for (const item of collapseCellItems(items)) {
    const group = isGroupLesson(item);
    const card = document.createElement("div");
    card.className = "card " + cardClass(item) + (group ? " group" : "");
    const focusName = state.mode === "teacher" ? item.student : item.teacher;
    const focused =
      state.focus &&
      (focusName === state.focus ||
        (state.mode === "teacher" && group && groupIncludesStudent(item, state.focus)));
    if (focused) card.classList.add("on");
    if (state.pick === item) card.classList.add("picked");
    if (state.displace === item) card.classList.add("displacing");
    if (canSwapWith(item)) card.classList.add("can-swap");
    if (canFillSlot(item)) card.classList.add("can-fill");
    if (canDeleteTarget(item)) card.classList.add("can-delete");
    if (lessonLocked(item)) card.classList.add("locked");
    const unlockNote = unlockProblem(item, item.date, item.period);
    if (unlockNote) {
      card.classList.add("unlock-missing");
      card.title = unlockNote;
    }
    if (!group) {
      const who = state.mode === "teacher" ? item.student : item.teacher;
      if (who) {
        const line = document.createElement("div");
        line.className =
          "who" +
          (state.mode === "teacher" && studentHasShortLessons(who, state.name) ? " short-lessons" : "");
        line.textContent = who;
        const movable =
          canEdit() &&
          state.edit &&
          state.tool === "move" &&
          !lessonLocked(item) &&
          (item.kind === "非常勤個別" || item.kind === "常勤個別");
        if (movable) {
          line.draggable = true;
          line.classList.add("drag");
          line.addEventListener("dragstart", (event) => {
            dragMoved = true;
            dragging = item;
            state.pick = item;
            state.slot = null;
            event.stopPropagation();
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("text/plain", who);
          });
          line.addEventListener("dragend", () => {
            dragging = null;
          });
        }
        card.append(line);
      }
    }
    const subject = document.createElement("div");
    subject.className = "subject";
    subject.textContent = subjectLine(item);
    card.append(subject);
    const meta = document.createElement("div");
    meta.className = "meta";
    if (item.mode === "オンライン") {
      const ol = document.createElement("span");
      ol.className = "ol";
      ol.textContent = "OL";
      meta.append(ol);
    } else if (item.mode) {
      meta.append(document.createTextNode(item.mode));
    }
    if (item.campus) {
      if (meta.childNodes.length) meta.append(document.createTextNode(" · "));
      // 校舎は講師が実際にいる実施校舎（OLも卓のある校舎）
      meta.append(document.createTextNode("実施 " + item.campus));
    }
    if (meta.childNodes.length) card.append(meta);
    const clickable = group || focusName;
    if (clickable) {
      card.addEventListener("click", (event) => {
        event.stopPropagation();
        if (dragMoved) {
          dragMoved = false;
          return;
        }
        const focusHit = Boolean(focusName && state.focus && focusName === state.focus);
        // 編集ツール中のみ移動・削除などを処理。強調ハイライト中のコマは遷移を優先
        if (state.edit && canEdit() && !(focusHit && !state.tool)) {
          if (state.tool === "duty") {
            const slotItems = DATA.filter(
              (row) =>
                row &&
                row.date === item.date &&
                row.period === item.period &&
                row.teacher === state.name
            );
            commitDutyToggle(item.date, item.period, slotItems);
            return;
          }
          if (state.tool === "attend") {
            commitAttendCycle(item.date, item.period);
            return;
          }
          if (!state.tool) {
            if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") {
              document.getElementById("move-note").textContent = "このコマは変更できません";
              return;
            }
            // ロック中でも選択可（鍵の付け外し用）。移動などは各ツール側で止める
            state.pick = state.pick === item ? null : item;
            state.slot = null;
            state.displace = null;
            renderBoard();
            return;
          }
          if (state.tool === "add") {
            if (
              state.mode === "teacher" &&
              addDraftLesson() &&
              (item.kind === "非常勤個別" || item.kind === "常勤個別")
            ) {
              offerDisplaceOrReplace(item);
              return;
            }
            document.getElementById("move-note").textContent = "新規は赤枠の空きコマをクリックしてください";
            return;
          }
          if (state.tool === "delete") {
            if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") {
              document.getElementById("move-note").textContent = "このコマは削除できません";
              return;
            }
            if (lessonLocked(item)) {
              document.getElementById("move-note").textContent = lockReason(item);
              return;
            }
            if (state.pick !== item) {
              state.pick = item;
              state.slot = null;
              renderBoard();
              return;
            }
            commitDelete(item);
            return;
          }
          if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") {
            document.getElementById("move-note").textContent = "このコマはコピー・移動できません";
            return;
          }
          if (state.tool === "copy") {
            if (!state.pick || state.pick === item) {
              state.pick = state.pick === item ? null : item;
              state.slot = null;
              state.displace = null;
              renderBoard();
              return;
            }
            if (state.mode === "teacher") {
              offerDisplaceOrReplace(item);
              return;
            }
            document.getElementById("move-note").textContent =
              "生徒画面では空きコマへコピーしてください";
            return;
          }
          if (lessonLocked(item)) {
            document.getElementById("move-note").textContent = lockReason(item);
            return;
          }
          if (state.pick && state.pick.kind === "公休") {
            document.getElementById("move-note").textContent =
              "公休の移動中です。赤い日付へ移すか、公休をもう一度クリックで解除してください";
            return;
          }
          if (state.slot) {
            const problem = moveProblemFlexible(item, state.slot.date, state.slot.period);
            if (problem) {
              document.getElementById("move-note").textContent = problem;
              return;
            }
            commitMove(item, state.slot.date, state.slot.period);
            return;
          }
          if (state.pick && lessonLocked(state.pick)) {
            document.getElementById("move-note").textContent = lockReason(state.pick);
            return;
          }
          if (!state.pick || state.pick === item) {
            state.pick = state.pick === item ? null : item;
            state.slot = null;
            state.displace = null;
            renderBoard();
            return;
          }
          // 赤枠の相手コマは入れ替え。講師画面でも can-swap 表示どおりに swap する。
          if (canSwapWith(item)) {
            commitSwap(state.pick, item);
            return;
          }
          if (state.mode === "teacher") {
            offerDisplaceOrReplace(item);
            return;
          }
          document.getElementById("move-note").textContent =
            swapProblem(state.pick, item) || "入れ替えできません";
          return;
        }
        // 非編集: ハイライトせず、生徒名/講師名クリックで即ページ切替
        if (!(state.edit && canEdit())) {
          if (group) {
            if (state.mode === "student" && item.teacher) showTeacher(item.teacher);
            return;
          }
          if (!focusName) return;
          if (state.mode === "teacher") showStudent(focusName, { clearFocus: true });
          else showTeacher(focusName);
          return;
        }
        // 編集ON時のみ強調ハイライト（2回目で遷移）
        if (state.focus && !focusHit && !group) {
          if (!confirmLeaveAttrIfNeeded(state.mode, state.name, "")) return;
          clearSelectionHighlights();
          return;
        }
        if (group) {
          if (state.mode === "student") {
            if (state.focus === item.teacher) showTeacher(item.teacher);
            else {
              if (!confirmLeaveAttrIfNeeded(state.mode, state.name, item.teacher || "")) return;
              state.focus = item.teacher || "";
              state.pick = null;
              state.slot = null;
              state.displace = null;
              renderBoard();
            }
            return;
          }
          return;
        }
        // ハイライト中のコマ → 生徒/講師ページへ
        if (state.focus === focusName) {
          if (state.mode === "teacher") showStudent(focusName, { clearFocus: true });
          else showTeacher(focusName);
          return;
        }
        if (!confirmLeaveAttrIfNeeded(state.mode, state.name, focusName)) return;
        state.focus = focusName;
        state.pick = null;
        state.slot = null;
        state.displace = null;
        renderBoard();
      });
    }
    cell.append(card);
  }
}

function renderBoard() {
  if (!courseStart) return;
  const grid = document.createElement("div");
  grid.className = "grid" + (state.focus ? " focusing" : "");
  const corner = document.createElement("div");
  corner.className = "head corner";
  grid.append(corner);
  for (let period = 1; period <= 8; period += 1) {
    const head = document.createElement("div");
    head.className = "head";
    head.textContent = period + "限";
    grid.append(head);
  }
  const rows = source().get(state.name) || [];
  const holidays = new Set(rows.filter((row) => row.kind === "公休").map((row) => row.date));
  const byCell = new Map();
  for (const row of rows) {
    if (!row.period) continue;
    const key = row.date + "|" + row.period;
    if (!byCell.has(key)) byCell.set(key, []);
    byCell.get(key).push(row);
  }
  const addDraft = state.tool === "add" ? addDraftLesson() : null;
  const addStudentName = state.tool === "add"
    ? (document.getElementById("add-student").value.trim() || (addDraft && addDraft.student) || "")
    : "";
  const openStudentName =
    state.tool === "add"
      ? addStudentName
      : (state.tool === "copy" || state.tool === "move") && state.pick
        ? state.pick.student || ""
        : "";
  const openStudentMode =
    state.tool === "add"
      ? (addDraft ? addDraft.mode : "")
      : state.pick
        ? state.pick.mode || ""
        : "";
  // 講師ページのフォーカス生徒はカード強調だけ。✕灰色に混ぜると出勤可が全部閉じに見える
  const markedStudent = state.mode === "student"
    ? state.name
    : (state.pick ? state.pick.student : (addStudentName || ""));
  const markedTeacher = state.mode === "teacher" ? state.name : (state.pick ? state.pick.teacher : state.focus);
  const studentMarks = new Set(markedStudent ? (CLOSED.students[markedStudent] || []) : []);
  const teacherMarks = new Set(markedTeacher ? (CLOSED.teachers[markedTeacher] || []) : []);
  for (const day of eachDay()) {
    const off = holidays.has(day);
    const dateCell = document.createElement("div");
    dateCell.className = "date" + (off ? " off" : "");
    const num = document.createElement("span");
    num.className = "day";
    num.textContent = label(day);
    const wd = document.createElement("span");
    wd.className = "wd";
    wd.textContent = WEEKDAYS[(parse(day).getDay() + 6) % 7];
    dateCell.append(num, wd);
    if (off) {
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = "公休";
      const holidayRow = state.mode === "teacher" && state.name ? findHoliday(state.name, day) : null;
      if (canEdit() && state.edit && state.tool === "delete" && holidayRow) {
        tag.classList.add("can-delete");
        tag.title = "クリックで公休を削除";
        tag.addEventListener("click", (event) => {
          event.stopPropagation();
          commitDeleteHoliday(state.name, day);
        });
      } else if (canEdit() && state.edit && state.tool === "move" && holidayRow) {
        tag.classList.add("can-pick");
        if (state.pick === holidayRow) tag.classList.add("picked");
        tag.title = state.pick === holidayRow
          ? "選択中。赤い日付をクリックして公休を移す"
          : "クリックで公休を選択（別日へ移動）";
        tag.addEventListener("click", (event) => {
          event.stopPropagation();
          state.pick = state.pick === holidayRow ? null : holidayRow;
          state.slot = null;
          state.displace = null;
          renderBoard();
        });
      }
      dateCell.append(tag);
    }
    const pickingHoliday = Boolean(state.pick && state.pick.kind === "公休");
    const canPlaceHoliday =
      state.edit &&
      state.tool === "move" &&
      pickingHoliday &&
      state.mode === "teacher" &&
      !holidayMoveProblem(state.pick, day);
    if (canPlaceHoliday) {
      dateCell.classList.add("can-move");
      dateCell.title = "クリックで公休をここに移動";
      dateCell.addEventListener("click", (event) => {
        event.stopPropagation();
        if (state.pick && state.pick.kind === "公休") commitMoveHoliday(state.pick, day);
      });
    }
    grid.append(dateCell);
    for (let period = 1; period <= 8; period += 1) {
      const cell = document.createElement("div");
      const slotKey = day + "|" + period;
      const closed = studentMarks.has(slotKey) || teacherMarks.has(slotKey);
      const items = byCell.get(slotKey) || [];
      // 生徒の空きで OLのみ(code=2) は白のまま右上▴で区別
      const studentSlotCode = markedStudent
        ? codeAt(CODES.students, markedStudent, day, period)
        : null;
      const olOnlyOpen =
        !off &&
        !closed &&
        !items.length &&
        studentSlotCode === 2;
      const draft = addDraft;
      const canDisplace =
        state.edit && state.displace && !items.length && !off && canDisplaceTo(day, period);
      const canPlaceMove =
        state.edit &&
        !state.displace &&
        state.tool === "move" &&
        state.pick &&
        state.pick.kind !== "公休" &&
        !items.length &&
        !moveProblemFlexible(state.pick, day, period);
      const canPlaceCopy =
        state.edit &&
        !state.displace &&
        state.tool === "copy" &&
        state.pick &&
        !items.length &&
        !off &&
        !placementProblem(draftLessonAt(state.pick, day, period));
      const slotPicked =
        state.edit &&
        state.tool === "move" &&
        state.slot &&
        state.slot.date === day &&
        state.slot.period === period &&
        !items.length;
      const slotHintOn =
        state.mode === "teacher" &&
        slotHintPinned &&
        slotHintPinned.day === day &&
        slotHintPinned.period === period &&
        !items.length &&
        !off;
      const canPlaceAdd =
        state.edit &&
        !state.displace &&
        state.tool === "add" &&
        draft &&
        !items.length &&
        !off &&
        !placementProblem(draftLessonAt(draft, day, period));
      // 講師が出勤不可の枠は候補に出さない（生徒空きでも緑にしない）
      const studentOpen =
        state.edit &&
        !state.displace &&
        state.mode === "teacher" &&
        (state.tool === "add" || state.tool === "copy" || state.tool === "move") &&
        Boolean(openStudentName) &&
        !off &&
        teacherWorksAt(state.name, day, period) &&
        isStudentScheduleOpen(openStudentName, day, period, openStudentMode);
      const addBlocked =
        state.edit &&
        !state.displace &&
        state.mode === "teacher" &&
        state.tool === "add" &&
        draft &&
        !items.length &&
        !canPlaceAdd &&
        !studentOpen &&
        Boolean(placementProblem(draftLessonAt(draft, day, period)));
      cell.className =
        "cell" +
        (off ? " off" : "") +
        (closed ? " closed" : "") +
        (olOnlyOpen ? " ol-only" : "") +
        (addBlocked ? " add-blocked" : "") +
        (studentOpen ? " student-open" : "") +
        (canPlaceMove || canPlaceAdd || canPlaceCopy ? " can-move" : "") +
        (canDisplace ? " can-displace" : "") +
        (slotPicked ? " slot-pick" : "") +
        (slotHintOn ? " slot-hint-on" : "");
      if (olOnlyOpen) cell.title = "オンラインのみ可";
      if (!items.length && !off) {
        const travelGaps =
          state.mode === "teacher"
            ? travelGapPeriods(state.name, day, true)
            : travelGapPeriods(state.name, day, false);
        if (travelGaps.has(period)) fillTravelMarker(cell);
      }
      fillCell(cell, items);
      bindDrop(cell, day, period);
      bindEmptySlotHint(cell, day, period, !items.length && !off);
      cell.addEventListener("click", (event) => {
        if (!canEdit() || !state.edit) return;
        if (state.tool === "duty") {
          if (off) return;
          event.stopPropagation();
          commitDutyToggle(day, period, items);
          return;
        }
        if (state.tool === "attend") {
          if (off) return;
          event.stopPropagation();
          commitAttendCycle(day, period);
          return;
        }
        if (cellHasLessonCard(cell)) return;
        if (state.displace) {
          event.stopPropagation();
          if (canDisplaceTo(day, period)) commitDisplace(day, period);
          else clearSelectionHighlights({ focus: false });
          return;
        }
        if (state.tool === "move" && state.pick) {
          event.stopPropagation();
          if (state.pick.kind === "公休") {
            document.getElementById("move-note").textContent =
              "公休は左の日付（赤い枠）をクリックして移してください";
            return;
          }
          if (!moveProblemFlexible(state.pick, day, period)) commitMove(state.pick, day, period);
          else clearSelectionHighlights({ focus: false });
          return;
        }
        if (state.tool === "move" && !state.pick) {
          event.stopPropagation();
          if (state.slot && state.slot.date === day && state.slot.period === period) state.slot = null;
          else state.slot = { date: day, period };
          renderBoard();
          return;
        }
        if (state.tool === "copy" && state.pick) {
          event.stopPropagation();
          const draft = draftLessonAt(state.pick, day, period);
          if (!placementProblem(draft)) commitCopy(day, period);
          else clearSelectionHighlights({ focus: false });
          return;
        }
        if (state.tool === "add") {
          event.stopPropagation();
          const draft = addDraftLesson();
          if (draft && !placementProblem(draftLessonAt(draft, day, period))) commitAdd(day, period);
          else clearSelectionHighlights({ focus: false });
          return;
        }
        if (state.pick || state.slot) {
          event.stopPropagation();
          clearSelectionHighlights({ focus: false });
        }
      });
      grid.append(cell);
    }
  }
  const board = document.getElementById("board");
  const scrollTop = board.scrollTop;
  const scrollLeft = board.scrollLeft;
  board.replaceChildren(grid);
  board.scrollTop = scrollTop;
  board.scrollLeft = scrollLeft;
  const list = names();
  const personIndex = list.indexOf(state.name);
  document.getElementById("prev-person").disabled = personIndex <= 0;
  document.getElementById("next-person").disabled = personIndex < 0 || personIndex >= list.length - 1;
  syncPersonNav();
  const note = document.getElementById("move-note");
  if (state.edit && canEdit()) note.textContent = editNote();
  else if (personLocked(state.mode, state.name)) note.textContent = state.name + " はロック中です。コマは動かせません";
  else note.textContent = "";
  const clear = document.getElementById("clear-focus");
  clear.hidden = !state.focus;
  clear.textContent = state.focus ? state.focus + " の強調を解除" : "強調を解除";
  const start = parse(courseStart);
  const end = parse(courseEnd);
  document.getElementById("range").textContent =
    start.getFullYear() + "年" + (start.getMonth() + 1) + "月" + start.getDate() + "日 – " +
    (end.getMonth() + 1) + "月" + end.getDate() + "日";
  syncLockButtons();
  syncEditProps();
  syncAddPanel();
  syncAttrOpen();
  renderRequest();
  syncStudentMessage();
  syncTeacherMessage();
  refreshPinnedSlotCandidates();
}

function studentAttrsFor(name) {
  if (!name) return null;
  if (STUDENT_ATTRS[name]) return STUDENT_ATTRS[name];
  // 時間割と属性で空白（全角／半角）が違うときも同じ生徒とみなす
  const want = compactName(name);
  if (!want) return null;
  for (const [key, row] of Object.entries(STUDENT_ATTRS)) {
    if (compactName(key) === want) return row;
  }
  return null;
}
function attrsComplete(name) {
  const row = studentAttrsFor(name);
  return Boolean(row && row.complete);
}
function attrTargetStudent() {
  if (state.mode === "student" && state.name) return state.name;
  if (state.mode === "teacher" && state.focus) return state.focus;
  return "";
}
function canEditAttrs(name) {
  if (!name || !session) return false;
  if (!LOGINS.length) return true;
  if (session.canEdit || session.canSaveAttrs) return true;
  return visibleStudents(session.name).has(name);
}
function attrPanelOpen() {
  return Boolean(attrStudent) && !document.getElementById("attr-panel").hidden;
}
function attrFormDirty() {
  if (!attrPanelOpen() || !attrBaseline) return false;
  return JSON.stringify(collectAttrForm()) !== attrBaseline;
}
function proposedAttrTarget(mode, name, focus) {
  if (mode === "student" && name) return name;
  if (mode === "teacher" && focus) return focus;
  return "";
}
function confirmLeaveAttrIfNeeded(mode, name, focus) {
  if (!attrPanelOpen()) return true;
  const next = proposedAttrTarget(mode, name, focus);
  if (attrStudent === next) return true;
  if (attrSaving) {
    window.alert("保存中なので待ってください");
    return false;
  }
  if (attrFormDirty() && !window.confirm("保存していませんがよいですか？")) return false;
  closeAttrPanel();
  return true;
}
function attrCapLabel(value) {
  const text = value === 0 || value ? String(value) : "";
  return text || "未記入";
}
function ngSubjectShort(subject) {
  const base = baseSubject(subject) || String(subject || "").trim();
  if (!base) return "";
  return base.charAt(0);
}
function ngSubjectsLabel(subjects) {
  const list = Array.isArray(subjects) ? subjects.filter(Boolean) : [];
  if (!list.length) return "";
  const order = new Map(SUBJECTS.map((name, index) => [name, index]));
  const sorted = [...list].sort((left, right) => {
    const a = baseSubject(left) || left;
    const b = baseSubject(right) || right;
    return (order.has(a) ? order.get(a) : 99) - (order.has(b) ? order.get(b) : 99);
  });
  const shorts = sorted.map(ngSubjectShort).filter(Boolean);
  return shorts.length ? "連NG " + shorts.join("") : "";
}
function syncAttrCaps() {
  const box = document.getElementById("attr-caps");
  if (!box) return;
  const target = attrTargetStudent();
  if (!target) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  const data = studentAttrsFor(target) || {};
  const attendance = ATTR_ATTENDANCE.includes(data.attendance)
    ? data.attendance
    : data.attendance
      ? String(data.attendance)
      : "ほどほど";
  const shift = String(data.allowShift || "").trim();
  const delta = String(data.countDelta || "").replace(/\s+/g, "");
  const shiftDelta = shift || delta ? shift + delta : "";
  const ngLabel = ngSubjectsLabel(data.ngSubjects || []);
  box.hidden = false;
  box.textContent =
    "連続上限 " +
    attrCapLabel(data.maxConsecutive) +
    " · 1日上限 " +
    attrCapLabel(data.maxPerDay) +
    " · " +
    attendance +
    (shiftDelta ? " · " + shiftDelta : "") +
    (ngLabel ? " · " + ngLabel : "");
  box.title = target + " の連続上限・1日上限・通塾頻度・前後倒し・コマ増減・連コマNG";
}
function syncAttrOpen() {
  const button = document.getElementById("attr-open");
  const target = attrTargetStudent();
  const show = Boolean(target && canEditAttrs(target));
  button.hidden = !show;
  button.textContent = target ? target + " の属性を編集" : "属性を編集";
  syncAttrCaps();
  // 別の生徒へ移ったら属性編集は閉じる（前の生徒のフォームが残らないように）
  if (!document.getElementById("attr-panel").hidden && attrStudent !== target) {
    closeAttrPanel();
  }
}
function fillBlankSelect(select, values, current, blankLabel) {
  select.replaceChildren();
  for (const value of values) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value === "" ? blankLabel : value;
    select.append(option);
  }
  select.value = values.includes(current) ? current : "";
}
function ensureAttrNg() {
  const box = document.getElementById("attr-ng");
  if (box.childElementCount) return;
  for (const subject of SUBJECTS) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = subject;
    label.append(input, document.createTextNode(subject));
    box.append(label);
  }
}
function requestTeachersOf(student) {
  const found = [];
  const seen = new Set();
  for (const line of REQUESTS[student] || []) {
    const teacher = String(line.teacher || "").trim();
    if (!teacher || seen.has(teacher)) continue;
    seen.add(teacher);
    found.push(teacher);
  }
  return found;
}
function fillAloneNgTeachers(student, selected) {
  const box = document.getElementById("attr-alone-ng");
  const empty = document.getElementById("attr-alone-ng-empty");
  box.replaceChildren();
  const teachers = requestTeachersOf(student);
  const checked = new Set(selected || []);
  empty.hidden = teachers.length > 0;
  for (const teacher of teachers) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = teacher;
    input.checked = checked.has(teacher);
    label.append(input, document.createTextNode(teacher));
    box.append(label);
  }
}
function openAttrPanel(name) {
  if (!canEditAttrs(name)) return;
  attrStudent = name;
  ensureAttrNg();
  const data = studentAttrsFor(name) || {
    maxConsecutive: "",
    maxPerDay: "",
    campusMove: "",
    mixedMode: "",
    ngSubjects: [],
    aloneNgTeachers: [],
    deadline: "",
    deadlineStrength: "",
    maxGap: "",
    attendance: "ほどほど",
    allowShift: "",
    complete: false,
  };
  document.getElementById("attr-title").textContent = name + " の属性";
  fillBlankSelect(
    document.getElementById("attr-consecutive"),
    ["", "1", "2", "3", "4", "5", "6", "7", "8"],
    String(data.maxConsecutive || ""),
    "未記入（→2）"
  );
  fillBlankSelect(
    document.getElementById("attr-daily"),
    ["", "1", "2", "3", "4", "5", "6", "7", "8"],
    String(data.maxPerDay || ""),
    "未記入（→2）"
  );
  fillBlankSelect(
    document.getElementById("attr-campus"),
    ["", ...ATTR_YES_NO],
    data.campusMove || "",
    "未記入（→なし）"
  );
  fillBlankSelect(
    document.getElementById("attr-mixed"),
    ["", ...ATTR_YES_NO],
    data.mixedMode || "",
    "未記入（→なし）"
  );
  const ng = new Set(data.ngSubjects || []);
  for (const input of document.querySelectorAll("#attr-ng input")) {
    input.checked = ng.has(input.value);
  }
  fillAloneNgTeachers(name, data.aloneNgTeachers || []);
  document.getElementById("attr-deadline").value = data.deadline || "";
  fillBlankSelect(
    document.getElementById("attr-strength"),
    ATTR_STRENGTH,
    data.deadline ? (data.deadlineStrength || "") : "",
    "（未設定）"
  );
  syncAttrStrengthVisibility();
  fillBlankSelect(
    document.getElementById("attr-gap"),
    ["", "0", "1", "2", "3", "4", "5", "6"],
    String(data.maxGap ?? ""),
    "未記入（→1）"
  );
  fillSelect(
    document.getElementById("attr-attendance"),
    ATTR_ATTENDANCE,
    ATTR_ATTENDANCE.includes(data.attendance) ? data.attendance : "ほどほど"
  );
  document.getElementById("attr-notes").value = data.notes || "";
  setAttrStatus("", "");
  syncAttrMessage(name);
  document.getElementById("attr-panel").hidden = false;
  attrBaseline = JSON.stringify(collectAttrForm());
  attrSaving = false;
}
function syncAttrStrengthVisibility() {
  const deadline = document.getElementById("attr-deadline").value;
  const wrap = document.getElementById("attr-strength-wrap");
  const show = Boolean(deadline);
  wrap.hidden = !show;
  if (!show) document.getElementById("attr-strength").value = "";
}
function closeAttrPanel() {
  attrStudent = "";
  attrBaseline = "";
  attrSaving = false;
  document.getElementById("attr-panel").hidden = true;
  setAttrStatus("", "");
  syncAttrMessage("");
}
function syncAttrMessage(name) {
  const box = document.getElementById("attr-message");
  const body = document.getElementById("attr-message-text");
  const text = formatSurveyMessage(surveyMessageOf(name));
  if (!text) {
    box.hidden = true;
    body.textContent = "";
    return;
  }
  box.hidden = false;
  body.textContent = text;
}
function collectAttrForm() {
  const ng = [];
  for (const input of document.querySelectorAll("#attr-ng input:checked")) ng.push(input.value);
  const aloneWrap = document.getElementById("attr-alone-ng-wrap");
  const aloneHidden = !aloneWrap || aloneWrap.hidden;
  const alone = [];
  if (aloneHidden) {
    // UI非表示中は既存値を維持（空配列で消さない）
    for (const name of (studentAttrsFor(attrStudent) || {}).aloneNgTeachers || []) {
      if (name) alone.push(name);
    }
  } else {
    for (const input of document.querySelectorAll("#attr-alone-ng input:checked")) alone.push(input.value);
  }
  return {
    maxConsecutive: document.getElementById("attr-consecutive").value,
    maxPerDay: document.getElementById("attr-daily").value,
    campusMove: document.getElementById("attr-campus").value,
    mixedMode: document.getElementById("attr-mixed").value,
    ngSubjects: ng,
    aloneNgTeachers: alone,
    deadline: document.getElementById("attr-deadline").value,
    deadlineStrength: document.getElementById("attr-deadline").value
      ? document.getElementById("attr-strength").value
      : "",
    maxGap: document.getElementById("attr-gap").value,
    attendance: document.getElementById("attr-attendance").value,
    // HTMLでは編集しない。シート既存値を維持する
    allowShift: (studentAttrsFor(attrStudent) || {}).allowShift || "",
    notes: document.getElementById("attr-notes").value,
  };
}
function setAttrStatus(text, kind) {
  const error = document.getElementById("attr-error");
  error.textContent = text || "";
  error.classList.toggle("is-ok", kind === "ok");
  error.classList.toggle("is-busy", kind === "busy");
}
function saveAttrs() {
  if (!attrStudent) {
    setAttrStatus("生徒が選ばれていません", "error");
    return;
  }
  if (!canEditAttrs(attrStudent)) {
    setAttrStatus("この生徒の属性は編集できません", "error");
    return;
  }
  if (attrSaving) {
    window.alert("保存中なので待ってください");
    return;
  }
  attrSaving = true;
  setAttrStatus("入力完了として保存しています…", "busy");
  fetch("/attrs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      student: attrStudent,
      attrs: collectAttrForm(),
      complete: true,
      editor: editorAuth(),
    }),
  })
    .then((response) => response.json().then((data) => ({ ok: response.ok, data })))
    .then(({ ok, data }) => {
      if (!ok || data.reason) {
        attrSaving = false;
        setAttrStatus(data.reason || "保存できませんでした", "error");
        return;
      }
      if (data.studentAttrs) STUDENT_ATTRS = data.studentAttrs;
      if (data.ng) NG = data.ng;
      attrBaseline = JSON.stringify(collectAttrForm());
      attrSaving = false;
      const note = data.google || "入力完了として保存しました";
      setAttrStatus(
        note,
        /Googleシート.*反映|ローカルへ保存/.test(note) ? "ok" : ""
      );
      renderPeople();
      syncAttrOpen();
    })
    .catch(() => {
      attrSaving = false;
      setAttrStatus("保存できませんでした。サーバーを確認してください", "error");
    });
}

function canSwapWith(item) {
  if (!state.edit || state.tool !== "move" || !state.pick || state.pick === item) return false;
  if (state.pick.kind === "公休") return false;
  if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") return false;
  return !swapProblem(state.pick, item);
}

function canFillSlot(item) {
  if (!state.edit || state.tool !== "move" || !state.slot) return false;
  if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") return false;
  if (lessonLocked(item)) return false;
  if (item.date === state.slot.date && item.period === state.slot.period) return false;
  return !moveProblemFlexible(item, state.slot.date, state.slot.period);
}

function subjectChoices(current) {
  const list = [...SUBJECTS];
  if (current && !list.includes(current)) list.unshift(current);
  return list;
}
function campusChoices(current) {
  const list = [...CAMPUSES];
  if (current && !list.includes(current)) list.unshift(current);
  return list;
}
function fillSelect(select, values, current) {
  select.replaceChildren();
  for (const value of values) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    select.append(option);
  }
  if (current) select.value = current;
}
function syncEditProps() {
  const box = document.getElementById("edit-props");
  const show = Boolean(
    state.edit &&
      canEdit() &&
      !state.tool &&
      state.pick &&
      (state.pick.kind === "非常勤個別" || state.pick.kind === "常勤個別")
  );
  box.hidden = !show;
  if (!show) return;
  const lesson = state.pick;
  fillSelect(document.getElementById("edit-subject"), subjectChoices(lesson.subject || ""), lesson.subject || "");
  fillSelect(document.getElementById("edit-mode"), MODES, lesson.mode || "対面");
  fillSelect(document.getElementById("edit-campus"), campusChoices(lesson.campus || ""), lesson.campus || "");
}
function changeProblem(lesson, subject, mode, campus) {
  const backup = { subject: lesson.subject, mode: lesson.mode, campus: lesson.campus };
  lesson.subject = subject;
  lesson.mode = mode;
  lesson.campus = campus;
  try {
    return placementProblem(lesson);
  } finally {
    lesson.subject = backup.subject;
    lesson.mode = backup.mode;
    lesson.campus = backup.campus;
  }
}
function saveChange(lesson, before) {
  const generation = ++saveGeneration;
  const note = document.getElementById("move-note");
  const spec = lessonSpec(
    {
      kind: lesson.kind,
      teacher: lesson.teacher,
      student: lesson.student,
      subject: before.subject,
      mode: before.mode,
      campus: before.campus,
      date: lesson.date,
      period: lesson.period,
    },
    lesson.date,
    lesson.period
  );
  spec.set = { subject: lesson.subject, mode: lesson.mode, campus: lesson.campus || "" };
  fetch("/change", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(spec),
  }).then((response) => {
    if (!response.ok) return response.json().then((body) => Promise.reject(new Error(body.reason || "保存できませんでした")));
    if (generation === saveGeneration) note.textContent = "科目・形態・校舎を保存しました";
  }).catch((error) => {
    if (error instanceof TypeError) {
      note.textContent = "画面上では変えました。保存サーバーが止まっているので、再読み込みすると戻ります。";
      return;
    }
    if (generation !== saveGeneration) return;
    lesson.subject = before.subject;
    lesson.mode = before.mode;
    lesson.campus = before.campus;
    rebuildMaps();
    renderBoard();
    note.textContent = error.message || String(error);
  });
}
function commitChange(lesson, next) {
  const note = document.getElementById("move-note");
  if (!canEdit()) {
    note.textContent = "編集権限がありません";
    syncEditProps();
    return;
  }
  if (lesson.kind !== "非常勤個別" && lesson.kind !== "常勤個別") {
    note.textContent = "このコマは変更できません";
    syncEditProps();
    return;
  }
  const locked = lockReason(lesson);
  if (locked) {
    note.textContent = locked;
    syncEditProps();
    return;
  }
  if (
    next.subject === lesson.subject &&
    next.mode === lesson.mode &&
    (next.campus || "") === (lesson.campus || "")
  ) {
    return;
  }
  const problem = changeProblem(lesson, next.subject, next.mode, next.campus);
  if (problem) {
    note.textContent = problem;
    syncEditProps();
    return;
  }
  const before = { subject: lesson.subject, mode: lesson.mode, campus: lesson.campus };
  const beforeKey = lessonLockKey(lesson);
  lesson.subject = next.subject;
  lesson.mode = next.mode;
  lesson.campus = next.campus;
  retargetLessonLock(beforeKey, lesson);
  rebuildMaps();
  renderBoard();
  saveChange(lesson, before);
}
function onEditPropChange() {
  if (!state.pick) return;
  commitChange(state.pick, {
    subject: document.getElementById("edit-subject").value,
    mode: document.getElementById("edit-mode").value,
    campus: document.getElementById("edit-campus").value,
  });
}

function editNote() {
  const nameWord = state.mode === "teacher" ? "生徒名" : "講師名";
  if (state.displace) {
    return lessonLabel(state.displace) + " の退避先（青枠）をクリックしてください。退避後、空いた赤枠へ置けます";
  }
  if (!state.tool) {
    if (!state.pick) return "";
    const who = state.pick.student || state.pick.teacher;
    const subject = state.pick.subject || "授業";
    return who + " の " + subject + "。右のリストで科目・形態・校舎を変えられます";
  }
  if (state.tool === "duty") {
    return "灰色＝勤務不可→クリックで出勤可。白い空枠→勤務不可。授業がある枠は確認のうえ削除して勤務不可にします";
  }
  if (state.tool === "attend") {
    return "クリックで通塾を切替: 空き（対面可）→ OLのみ（▴）→ 灰色（不可）→ 空き…。生徒アンケート最新行を更新します";
  }
  if (state.tool === "delete") {
    if (!state.pick) return "";
    return "赤枠の授業をもう一度クリックすると、確認のうえ削除します";
  }
  if (state.tool === "add") {
    if (!addDraftLesson()) return "新規の講師・生徒・科目などを入れてください。置けるマスが赤枠になります";
    if (state.mode === "teacher") {
      return "緑枠は講師出勤可かつ生徒の空き希望（未配置）。その上の授業をクリックしてどかすか、赤枠の空きへ追加できます";
    }
    return "赤枠の空きコマをクリックすると、そこに追加します";
  }
  if (state.tool === "copy") {
    if (!state.pick) return "";
    const who = state.pick.student || state.pick.teacher;
    const subject = state.pick.subject || "授業";
    if (state.mode === "teacher") {
      return (
        who +
        " の " +
        subject +
        " をコピー中。緑枠は講師出勤可かつ生徒の空き希望。その上の授業をクリックしてどかすか、赤枠の空きへコピーできます"
      );
    }
    return who + " の " + subject + " をコピー中。赤枠の空きコマをクリックすると同じ設定で追加します";
  }
  if (state.slot) {
    const label = state.slot.date.slice(5).replace("-", "/") + " " + state.slot.period + "限";
    return label + " の空きコマを選んでいます。赤枠の" + nameWord + "をクリックすると、そこに移動します";
  }
  if (!state.pick) return "";
  if (state.pick.kind === "公休") {
    return (state.pick.teacher || "講師") + " の公休。赤い日付をクリックすると、その日へ移動します";
  }
  const who = state.pick.student || state.pick.teacher;
  const subject = state.pick.subject || "授業";
  if (state.mode === "teacher") {
    return who + " の " + subject + "。赤枠へ移動、または他の生徒のコマで入れ替えできます";
  }
  return who + " の " + subject + "。赤枠の空きコマをクリックすると移動します";
}
function teacherNameList() {
  const names = new Set(ROSTER.teachers || []);
  for (const name of teacherEntries.keys()) {
    if (name) names.add(name);
  }
  return [...names].sort(compareName);
}
function studentNameList() {
  const names = new Set(ROSTER.students || []);
  for (const name of studentEntries.keys()) {
    if (name) names.add(name);
  }
  for (const name of Object.keys(REQUESTS)) {
    if (name) names.add(name);
  }
  return [...names].sort(compareName);
}
function fillDatalist(listId, values) {
  const box = document.getElementById(listId);
  box.replaceChildren();
  for (const value of values) {
    const option = document.createElement("option");
    option.value = value;
    box.append(option);
  }
}
function kindForTeacher(teacher) {
  const kinds = ROSTER.teacherKinds || {};
  return kinds[teacher] || "常勤個別";
}
function homeCampus(studentName) {
  const table = ROSTER.studentCampuses || {};
  const direct = table[studentName];
  if (direct && direct.length) return direct[0];
  const compact = compactName(studentName);
  if (!compact) return "";
  for (const [name, list] of Object.entries(table)) {
    if (compactName(name) === compact && list && list.length) return list[0];
  }
  return "";
}
function pickedTeachersForStudent(student) {
  /** チェック中の講師のうち、この生徒の担当を優先。 */
  if (!canPickTeachers() || !state.pickedTeachers.size) return [];
  const picked = [...state.pickedTeachers];
  if (!student) return picked.sort(compareName);
  const assigned = picked.filter((teacher) => assignedStudents(teacher).has(student));
  const pool = assigned.length ? assigned : picked;
  return pool.sort((a, b) => {
    const aShort = studentShortCount(student, [a]);
    const bShort = studentShortCount(student, [b]);
    if (bShort !== aShort) return bShort - aShort;
    return compareName(a, b);
  });
}
function defaultAddTeacher(student) {
  if (state.mode === "teacher" && state.name) return state.name;
  const fromPicked = pickedTeachersForStudent(student);
  if (fromPicked.length) return fromPicked[0];
  return "";
}
function campusCandidatesForAdd(teacher, student, subject) {
  /** 生徒希望∩講師勤務を全部。現状の担当校舎は先頭寄り。 */
  const teacherCampuses = teacherCampusesOf(teacher);
  const studentCampuses = studentCampusesOf(student);
  const ordered = [];
  const seen = new Set();
  const push = (campus) => {
    if (!campus || seen.has(campus)) return;
    if (teacherCampuses.length && !teacherCampuses.includes(campus)) return;
    seen.add(campus);
    ordered.push(campus);
  };
  push(faceCampusFor(student, teacher, subject || ""));
  for (const campus of studentCampuses) push(campus);
  // 生徒希望が空のときだけ講師勤務校を候補にする
  if (!studentCampuses.length) {
    for (const campus of teacherCampuses) push(campus);
  }
  if (!ordered.length) {
    const home = homeCampus(student);
    if (home) ordered.push(home);
    for (const campus of teacherCampuses) push(campus);
  }
  return ordered;
}
function campusForAdd(teacher, student, subject) {
  const list = campusCandidatesForAdd(teacher, student, subject);
  return list[0] || "";
}
function rankCampusesForSlot(teacher, student, subject, day, period) {
  /** 隣コマと同じ校舎を先に、続けて生徒OKの全校舎。 */
  const candidates = campusCandidatesForAdd(teacher, student, subject);
  if (!candidates.length) return [];
  const neighborCampuses = [];
  for (const row of DATA) {
    if (row.kind === "公休" || !row.period || row.date !== day || !row.campus) continue;
    if (row.teacher !== teacher) continue;
    if (Math.abs(row.period - period) !== 1) continue;
    if (!neighborCampuses.includes(row.campus)) neighborCampuses.push(row.campus);
  }
  const ranked = [];
  for (const campus of neighborCampuses) {
    if (candidates.includes(campus)) ranked.push(campus);
  }
  for (const campus of candidates) {
    if (!ranked.includes(campus)) ranked.push(campus);
  }
  return ranked;
}
function campusForSlotAdd(teacher, student, subject, day, period) {
  const ranked = rankCampusesForSlot(teacher, student, subject, day, period);
  for (const campus of ranked) {
    const probe = {
      kind: kindForTeacher(teacher),
      teacher,
      student,
      subject: subject || SUBJECTS[0],
      mode: "対面",
      campus,
      date: day,
      period,
    };
    if (!placementProblem(probe)) return campus;
  }
  return ranked[0] || "";
}
function readAddDraft() {
  try {
    return JSON.parse(localStorage.getItem(ADD_DRAFT_KEY) || "null");
  } catch (error) {
    return null;
  }
}
function writeAddDraft() {
  const payload = {
    teacher: document.getElementById("add-teacher").value.trim(),
    student: document.getElementById("add-student").value.trim(),
    subject: document.getElementById("add-subject").value.trim(),
    mode: document.getElementById("add-mode").value,
    campus: document.getElementById("add-campus").value,
  };
  localStorage.setItem(ADD_DRAFT_KEY, JSON.stringify(payload));
}
function fillAddCampus(preferred) {
  const choice = preferred || CAMPUSES[0] || "";
  const campuses = campusChoices(choice);
  if (!campuses.includes("")) campuses.unshift("");
  fillSelect(document.getElementById("add-campus"), campuses, choice);
}
function syncAddCampusFromFields() {
  const teacher = document.getElementById("add-teacher").value.trim();
  const student = document.getElementById("add-student").value.trim();
  const subject = document.getElementById("add-subject").value.trim();
  const campus = campusForAdd(teacher, student, subject);
  if (!campus) return;
  fillAddCampus(campus);
}
function addDraftLesson() {
  const teacher = document.getElementById("add-teacher").value.trim();
  const student = document.getElementById("add-student").value.trim();
  const subject = document.getElementById("add-subject").value.trim();
  const mode = document.getElementById("add-mode").value;
  const campus = document.getElementById("add-campus").value;
  if (!teacher || !student || !subject || !mode) return null;
  return {
    kind: kindForTeacher(teacher),
    teacher,
    student,
    subject,
    mode,
    campus,
    date: "",
    period: 0,
  };
}
function draftLessonAt(draft, day, period) {
  return {
    kind: draft.kind,
    teacher: draft.teacher,
    student: draft.student,
    subject: draft.subject,
    mode: draft.mode,
    campus: draft.campus,
    date: day,
    period,
  };
}
function prepareAddPanel() {
  fillDatalist("add-teacher-list", teacherNameList());
  fillDatalist("add-student-list", studentNameList());
  const saved = readAddDraft() || {};
  const teacherInput = document.getElementById("add-teacher");
  const studentInput = document.getElementById("add-student");
  studentInput.value =
    state.mode === "student" ? state.name || "" : saved.student || state.focus || "";
  const student = studentInput.value.trim();
  const preferredTeacher = defaultAddTeacher(student);
  teacherInput.value =
    preferredTeacher || saved.teacher || state.focus || "";
  const subject = saved.subject && SUBJECTS.includes(saved.subject) ? saved.subject : SUBJECTS[0];
  const mode = saved.mode && MODES.includes(saved.mode) ? saved.mode : "対面";
  fillSelect(document.getElementById("add-subject"), SUBJECTS, subject);
  fillSelect(document.getElementById("add-mode"), MODES, mode);
  const teacher = teacherInput.value.trim();
  const campus =
    campusForAdd(teacher, student, subject) || saved.campus || CAMPUSES[0] || "";
  fillAddCampus(campus);
  document.getElementById("add-error").textContent = "";
  writeAddDraft();
}
function syncAddPanel() {
  const panel = document.getElementById("add-panel");
  const show = Boolean(state.edit && canEdit() && state.tool === "add");
  panel.hidden = !show;
  if (!show) {
    document.getElementById("add-error").textContent = "";
    return;
  }
  document.getElementById("add-hint").textContent = addDraftLesson()
    ? (state.mode === "teacher"
      ? "緑枠＝生徒の空き希望。赤枠＝今すぐ追加できるマス"
      : "赤枠の空きコマをクリックすると追加します")
    : "内容を入れると、置けるマスが赤枠になります";
}
function setEditTool(tool) {
  state.tool = state.tool === tool ? "" : tool;
  state.slot = null;
  state.displace = null;
  if (state.tool === "add" || state.tool === "duty" || state.tool === "attend") state.pick = null;
  document.getElementById("edit-move").className = state.tool === "move" ? "on" : "";
  document.getElementById("edit-copy").className = state.tool === "copy" ? "on" : "";
  document.getElementById("edit-delete").className = state.tool === "delete" ? "on" : "";
  document.getElementById("edit-add").className = state.tool === "add" ? "on" : "";
  document.getElementById("edit-duty").className = state.tool === "duty" ? "on" : "";
  document.getElementById("edit-attend").className = state.tool === "attend" ? "on" : "";
  if (state.tool === "add") prepareAddPanel();
  syncAddPanel();
  renderBoard();
}
function applyCodesPayload(payload) {
  if (!payload || !payload.codes) return;
  CODES.students = payload.codes.students || {};
  CODES.teachers = payload.codes.teachers || {};
  if (payload.closed) {
    CLOSED.students = payload.closed.students || {};
    CLOSED.teachers = payload.closed.teachers || {};
  }
}
function refreshCodesFromServer() {
  return fetch("/codes")
    .then((response) => (response.ok ? response.json() : Promise.reject()))
    .then((body) => {
      applyCodesPayload(body);
      rebuildMaps();
      renderPeople();
      renderBoard();
    })
    .catch(() => {});
}
function applyDutyPayload(duty) {
  if (!duty || !duty.teacher) return;
  const name = duty.teacher;
  if (!CODES.teachers) CODES.teachers = {};
  CODES.teachers[name] = duty.codes || {};
  if (!CLOSED.teachers) CLOSED.teachers = {};
  CLOSED.teachers[name] = Array.isArray(duty.closed) ? duty.closed.slice() : [];
}
function mergeDutySlot(teacher, day, period, code, duty) {
  /** サーバ応答を反映しつつ、連打中の他枠の画面値は潰さない。 */
  const key = day + "|" + period;
  if (!CODES.teachers) CODES.teachers = {};
  if (!CODES.teachers[teacher]) CODES.teachers[teacher] = {};
  if (duty && duty.codes) {
    for (const [slot, value] of Object.entries(duty.codes)) {
      if (slot === key) continue;
      if (CODES.teachers[teacher][slot] === undefined) CODES.teachers[teacher][slot] = value;
    }
  }
  CODES.teachers[teacher][key] = code;
  const closed = new Set(CLOSED.teachers[teacher] || []);
  if (code === 0) closed.add(key);
  else closed.delete(key);
  if (duty && Array.isArray(duty.closed)) {
    for (const slot of duty.closed) {
      if (slot !== key) closed.add(slot);
    }
  }
  CLOSED.teachers[teacher] = [...closed];
}
function saveTeacherDuty(day, period, code, deleteLessons, removedLessons) {
  const generation = ++saveGeneration;
  const note = document.getElementById("move-note");
  const teacher = state.name;
  const spec = {
    teacher,
    date: day,
    period,
    code,
    deleteLessons: Boolean(deleteLessons),
  };
  if (PLAN) spec.plan = PLAN;
  const editor = editorAuth();
  if (editor) spec.editor = editor;
  fetch("/duty", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(spec),
  })
    .then((response) => response.json().then((body) => ({ ok: response.ok, body })))
    .then(({ ok, body }) => {
      if (!ok) return Promise.reject(new Error((body && body.reason) || "保存できませんでした"));
      // 連打時は古い応答で新しい変更を潰さない
      if (generation !== saveGeneration) return;
      if (body && body.duty) {
        mergeDutySlot(teacher, day, period, code, body.duty);
      }
      note.textContent =
        code === 1 ? "出勤可能にしました（アンケート最新行を更新）" : "勤務不可にしました（アンケート最新行を更新）";
    })
    .catch((error) => {
      if (error instanceof TypeError) {
        if (generation === saveGeneration) {
          note.textContent = "画面上では変更しました。保存サーバーが止まっているので、再読み込みすると戻ります。";
        }
        return;
      }
      if (generation !== saveGeneration) return;
      // 失敗したらこの枠だけ巻き戻す（他枠の連打分は残す）
      if (Array.isArray(removedLessons) && removedLessons.length) {
        for (const lesson of removedLessons) DATA.push(lesson);
      }
      const key = day + "|" + period;
      if (!CODES.teachers[teacher]) CODES.teachers[teacher] = {};
      CODES.teachers[teacher][key] = code === 1 ? 0 : 1;
      const closed = new Set(CLOSED.teachers[teacher] || []);
      if (code === 1) closed.add(key);
      else closed.delete(key);
      CLOSED.teachers[teacher] = [...closed];
      rebuildMaps();
      renderPeople();
      renderBoard();
      note.textContent = error.message || String(error);
    });
}
function commitDutyToggle(day, period, items) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit || state.tool !== "duty") {
    note.textContent = "勤務on/offを選んでください";
    return;
  }
  if (state.mode !== "teacher" || !state.name) {
    note.textContent = "講師ページで使います";
    return;
  }
  if (!isPartTimeTeacher(state.name)) {
    note.textContent = "勤務on/offは非常勤のみです";
    return;
  }
  const teacher = state.name;
  const movable = (items || []).filter(
    (row) => row && (row.kind === "非常勤個別" || row.kind === "常勤個別")
  );
  let code;
  let deleteLessons = false;
  let removed = [];
  if (movable.length) {
    if (!window.confirm("授業を削除しますか？ 削除してこの枠を勤務不可（灰色）にします。")) return;
    deleteLessons = true;
    code = 0;
    removed = movable.slice();
    for (const lesson of removed) {
      const index = DATA.indexOf(lesson);
      if (index >= 0) DATA.splice(index, 1);
    }
  } else if (teacherWorksAt(teacher, day, period)) {
    code = 0;
  } else {
    code = 1;
  }
  const key = day + "|" + period;
  if (!CODES.teachers[teacher]) CODES.teachers[teacher] = {};
  CODES.teachers[teacher][key] = code;
  const closed = new Set(CLOSED.teachers[teacher] || []);
  if (code === 0) closed.add(key);
  else closed.delete(key);
  CLOSED.teachers[teacher] = [...closed];
  rebuildMaps();
  renderBoard();
  saveTeacherDuty(day, period, code, deleteLessons, removed);
}
function nextAttendCode(current) {
  // 空き(1) → OLのみ(2) → 灰色(0) → 空き(1)
  if (current === 2) return 0;
  if (current === 0) return 1;
  return 2;
}
function applyAttendPayload(attend) {
  if (!attend || !attend.student) return;
  const name = attend.student;
  if (!CODES.students) CODES.students = {};
  CODES.students[name] = attend.codes || {};
  if (!CLOSED.students) CLOSED.students = {};
  CLOSED.students[name] = Array.isArray(attend.closed) ? attend.closed.slice() : [];
}
function mergeAttendSlot(student, day, period, code, attend) {
  /** サーバ応答を反映しつつ、連打中の他枠の画面値は潰さない。 */
  const key = day + "|" + period;
  if (!CODES.students) CODES.students = {};
  if (!CODES.students[student]) CODES.students[student] = {};
  if (attend && attend.codes) {
    for (const [slot, value] of Object.entries(attend.codes)) {
      if (slot === key) continue;
      if (CODES.students[student][slot] === undefined) CODES.students[student][slot] = value;
    }
  }
  CODES.students[student][key] = code;
  const closed = new Set(CLOSED.students[student] || []);
  if (code === 0) closed.add(key);
  else closed.delete(key);
  if (attend && Array.isArray(attend.closed)) {
    for (const slot of attend.closed) {
      if (slot !== key) closed.add(slot);
    }
  }
  CLOSED.students[student] = [...closed];
}
function saveStudentAttend(day, period, code, previousCode) {
  const generation = ++saveGeneration;
  const note = document.getElementById("move-note");
  const student = state.name;
  const spec = { student, date: day, period, code };
  const editor = editorAuth();
  if (editor) spec.editor = editor;
  fetch("/attend", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(spec),
  })
    .then((response) => response.json().then((body) => ({ ok: response.ok, body })))
    .then(({ ok, body }) => {
      if (!ok) return Promise.reject(new Error((body && body.reason) || "保存できませんでした"));
      // 連打時は古い応答で新しい変更を潰さない
      if (generation !== saveGeneration) return;
      if (body && body.attend) {
        mergeAttendSlot(student, day, period, code, body.attend);
      }
      const label = code === 1 ? "対面可の空き" : code === 2 ? "OLのみ可" : "通塾不可";
      note.textContent = label + "にしました（アンケート最新行を更新）";
    })
    .catch((error) => {
      if (error instanceof TypeError) {
        if (generation === saveGeneration) {
          note.textContent = "画面上では変更しました。保存サーバーが止まっているので、再読み込みすると戻ります。";
        }
        return;
      }
      if (generation !== saveGeneration) return;
      const key = day + "|" + period;
      if (!CODES.students[student]) CODES.students[student] = {};
      CODES.students[student][key] = previousCode;
      const closed = new Set(CLOSED.students[student] || []);
      if (previousCode === 0) closed.add(key);
      else closed.delete(key);
      CLOSED.students[student] = [...closed];
      renderBoard();
      note.textContent = error.message || String(error);
    });
}
function commitAttendCycle(day, period) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit || state.tool !== "attend") {
    note.textContent = "通塾on/offを選んでください";
    return;
  }
  if (state.mode !== "student" || !state.name) {
    note.textContent = "生徒ページで使います";
    return;
  }
  const student = state.name;
  const key = day + "|" + period;
  const previous = codeAt(CODES.students, student, day, period);
  const prevCode = previous === null || previous === undefined ? 1 : previous;
  const code = nextAttendCode(prevCode);
  if (!CODES.students[student]) CODES.students[student] = {};
  CODES.students[student][key] = code;
  const closed = new Set(CLOSED.students[student] || []);
  if (code === 0) closed.add(key);
  else closed.delete(key);
  CLOSED.students[student] = [...closed];
  renderBoard();
  saveStudentAttend(day, period, code, prevCode);
}
function saveAdd(lesson, doneMessage) {
  const generation = ++saveGeneration;
  const note = document.getElementById("move-note");
  const spec = {
    kind: lesson.kind,
    teacher: lesson.teacher,
    student: lesson.student,
    subject: lesson.subject,
    mode: lesson.mode,
    campus: lesson.campus || "",
    date: lesson.date,
    period: lesson.period,
  };
  if (PLAN) spec.plan = PLAN;
  const editor = editorAuth();
  if (editor) spec.editor = editor;
  fetch("/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(spec),
  }).then((response) => {
    if (!response.ok) return response.json().then((body) => Promise.reject(new Error(body.reason || "保存できませんでした")));
    if (generation === saveGeneration) note.textContent = doneMessage || "コマを追加しました";
  }).catch((error) => {
    if (error instanceof TypeError) {
      note.textContent = "画面上では追加しました。保存サーバーが止まっているので、再読み込みすると戻ります。";
      return;
    }
    if (generation !== saveGeneration) return;
    const index = DATA.indexOf(lesson);
    if (index >= 0) DATA.splice(index, 1);
    rebuildMaps();
    renderPeople();
    renderBoard();
    note.textContent = error.message || String(error);
  });
}
function commitCopy(day, period) {
  const note = document.getElementById("move-note");
  if (!canEdit() || !state.edit || state.tool !== "copy") {
    note.textContent = "コピーモードで追加してください";
    return;
  }
  if (!state.pick) {
    note.textContent = "先にコピー元の授業をクリックしてください";
    return;
  }
  if (state.pick.kind !== "非常勤個別" && state.pick.kind !== "常勤個別") {
    note.textContent = "このコマはコピーできません";
    return;
  }
  if (personLocked("teacher", state.pick.teacher) || personLocked("student", state.pick.student)) {
    note.textContent = "ロック中の講師か生徒にはコピーできません";
    return;
  }
  const lesson = draftLessonAt(state.pick, day, period);
  const problem = placementProblem(lesson);
  if (problem) {
    note.textContent = problem;
    return;
  }
  DATA.push(lesson);
  rebuildMaps();
  renderPeople();
  renderBoard();
  note.textContent = "";
  saveAdd(lesson, "コピーを追加しました");
}
function commitAdd(day, period) {
  const note = document.getElementById("move-note");
  const error = document.getElementById("add-error");
  if (!canEdit() || !state.edit || state.tool !== "add") {
    error.textContent = "新規モードで追加してください";
    return;
  }
  const draft = addDraftLesson();
  if (!draft) {
    error.textContent = "講師・生徒・科目を入れてください";
    return;
  }
  if (personLocked("teacher", draft.teacher) || personLocked("student", draft.student)) {
    error.textContent = "ロック中の講師か生徒には追加できません";
    return;
  }
  const lesson = draftLessonAt(draft, day, period);
  const problem = placementProblem(lesson);
  if (problem) {
    error.textContent = problem;
    note.textContent = problem;
    return;
  }
  DATA.push(lesson);
  error.textContent = "";
  if (state.mode === "teacher") state.name = lesson.teacher;
  else state.name = lesson.student;
  rebuildMaps();
  renderPeople();
  renderBoard();
  note.textContent = "";
  saveAdd(lesson);
}

function requestStudent() {
  if (state.mode === "student") return state.name || "";
  if (state.focus) return state.focus;
  if (state.pick && state.pick.student) return state.pick.student;
  return "";
}
function placedLines(student) {
  const totals = new Map();
  for (const row of DATA) {
    if (!student || row.student !== student || !row.period) continue;
    if (row.kind === "公休") continue;
    // 集団・少人数は個別申し込みの消化に数えない
    if (isGroupLesson(row)) continue;
    const subject = baseSubject(row.subject || "") || row.subject || "";
    const teacher = row.teacher || "";
    const key = subject + "|" + teacher;
    let counts = totals.get(key);
    if (!counts) {
      counts = { subject, teacher, face: 0, online: 0 };
      totals.set(key, counts);
    }
    if (row.mode === "オンライン") counts.online += 1;
    else counts.face += 1;
  }
  return [...totals.values()].sort((a, b) => {
    const subjectRank = (SUBJECTS.indexOf(a.subject) + 1 || 99) - (SUBJECTS.indexOf(b.subject) + 1 || 99);
    if (subjectRank) return subjectRank;
    return compareName(a.teacher, b.teacher);
  });
}
function peopleShortTeachers() {
  /** 不足コマを数える対象講師。空配列なら全講師合計。 */
  if (state.mode === "teacher" && state.name) return [state.name];
  if (canPickTeachers() && state.pickedTeachers.size) return [...state.pickedTeachers];
  // 編集可の全体一覧は合計不足を出す（ログイン講師だけに絞らない）
  if (!isViewerOnly()) return [];
  if (session && session.name && teacherEntries.has(session.name)) return [session.name];
  return [];
}
function peopleShortTeacher() {
  const list = peopleShortTeachers();
  return list.length === 1 ? list[0] : "";
}
function requestModeNeeds(want, got) {
  /** 対面希望をOLで埋めた分などは合計で足りれば不足にしない。 */
  const wantFace = Number(want && want.face) || 0;
  const wantOl = Number(want && want.online) || 0;
  const gotFace = Number(got && got.face) || 0;
  const gotOl = Number(got && got.online) || 0;
  const wantTotal = wantFace + wantOl;
  const gotTotal = gotFace + gotOl;
  const totalNeed = Math.max(0, wantTotal - gotTotal);
  let faceNeed = Math.min(Math.max(0, wantFace - gotFace), totalNeed);
  let onlineNeed = Math.min(Math.max(0, wantOl - gotOl), totalNeed);
  if (faceNeed + onlineNeed > totalNeed) {
    onlineNeed = Math.max(0, totalNeed - faceNeed);
  }
  return { faceNeed, onlineNeed, totalNeed, wantTotal, gotTotal, wantFace, wantOl, gotFace, gotOl };
}
function studentShortCount(student, teacher) {
  const lines = REQUESTS[student] || [];
  if (!lines.length) return 0;
  const placedMap = new Map(placedLines(student).map((line) => [requestLineKey(line), line]));
  const filter = Array.isArray(teacher)
    ? teacher
    : teacher
      ? [teacher]
      : peopleShortTeachers();
  let short = 0;
  for (const want of lines) {
    if (filter.length && !filter.some((name) => teacherNameMatches(want.teacher, name))) continue;
    const got = placedMap.get(requestLineKey(want)) || { face: 0, online: 0 };
    short += requestModeNeeds(want, got).totalNeed;
  }
  return short;
}
function studentHasShortLessons(student, teacher) {
  return studentShortCount(student, teacher) > 0;
}
function requestLineKey(line) {
  return (line.subject || "") + "|" + (line.teacher || "");
}
function appendModeCount(parent, label, actual, wanted, options) {
  const have = actual || 0;
  if (wanted == null) {
    if (!have) return;
    parent.append(document.createTextNode("　" + label + have + "コマ"));
    return;
  }
  const need = wanted || 0;
  if (!have && !need) return;
  parent.append(document.createTextNode("　"));
  const num = document.createElement("span");
  num.textContent = label + have + "コマ";
  const totalOk = Boolean(options && options.totalOk);
  if (have < need && !totalOk) num.className = "count-short";
  else if (have > need) num.className = "count-over";
  parent.append(num);
}
function assignedTeachersFor(student, subject) {
  const bySubject = ASSIGNED_TEACHERS[student] || {};
  return bySubject[subject] || [];
}
function isOutsideRequestTeacher(student, subject, teacher) {
  if (!student || !teacher) return false;
  const assigned = assignedTeachersFor(student, subject);
  if (!assigned.length) return true;
  const parts = splitTeacherNames(teacher);
  // 全員が担当内なら青にしない（高田,吉岡 など）
  return parts.some((part) => !assigned.some((name) => teacherNameMatches(name, part)));
}
function teacherShortName(teacher) {
  return String(teacher || "").trim().split(/\\s+/)[0] || "";
}
function bindRequestTeacherOpen(span, teacher, student, baseTitle) {
  const resolved = resolveTeacherName(teacher);
  if (!resolved || !isKnownTeacher(resolved)) return;
  span.classList.add("teacher-link");
  const openLabel = resolved + " のページを開く";
  span.title = baseTitle ? baseTitle + " · " + openLabel : openLabel;
  span.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    showTeacher(resolved, student || "");
  });
}
function appendRequestTeacherName(cell, student, subject, teacher) {
  const parts = splitTeacherNames(teacher);
  if (!parts.length) return;
  const assigned = assignedTeachersFor(student, subject);
  for (const part of parts) {
    const short = teacherShortName(part);
    if (!short) continue;
    const span = document.createElement("span");
    span.textContent = "　" + short;
    const noOverlap = Boolean(student && studentPhysicallyUnfinishable(student, part));
    const outside =
      !assigned.length || !assigned.some((name) => teacherNameMatches(name, part));
    let baseTitle = "";
    if (noOverlap) {
      span.className = "teacher-no-overlap";
      baseTitle = "非常勤と希望日時が合致せず組み切れません";
    } else if (outside) {
      span.className = "teacher-outside";
    }
    bindRequestTeacherOpen(span, part, student, baseTitle);
    cell.append(span);
  }
}
function appendOutsideSurveyTeachers(cell, student, subject, shownTeacher) {
  const items = OUTSIDE_NOMINATIONS[student] || [];
  const seen = new Set();
  if (shownTeacher) seen.add(compactName(shownTeacher));
  for (const item of items) {
    if ((item.subject || "") !== (subject || "")) continue;
    const surveyTeacher = item.surveyTeacher || "";
    const key = compactName(surveyTeacher);
    if (!key || seen.has(key)) continue;
    if (shownTeacher && teacherNameMatches(surveyTeacher, shownTeacher)) continue;
    seen.add(key);
    const span = document.createElement("span");
    span.className = "teacher-outside";
    span.textContent = "　" + teacherShortName(surveyTeacher);
    bindRequestTeacherOpen(span, surveyTeacher, student, "");
    cell.append(span);
  }
}
function appendRequestBits(box, line, wanted, student) {
  const cell = document.createElement("span");
  cell.className = "request-cell";
  cell.append(document.createTextNode(line.subject || ""));
  appendRequestTeacherName(cell, student || "", line.subject || "", line.teacher || "");
  if (wanted == null) {
    appendOutsideSurveyTeachers(cell, student || "", line.subject || "", line.teacher || "");
  }
  const totalOk = wanted
    ? requestModeNeeds(wanted, line).totalNeed <= 0
    : false;
  appendModeCount(cell, "対面", line.face, wanted ? wanted.face : null, { totalOk });
  appendModeCount(cell, "OL", line.online, wanted ? wanted.online : null, { totalOk });
  box.append(cell);
}
function messageFromBag(bag, name) {
  if (!name || !bag) return "";
  if (bag[name]) return bag[name];
  const compact = compactName(name);
  for (const [key, text] of Object.entries(bag)) {
    if (compactName(key) === compact) return text;
  }
  return "";
}
function surveyMessageOf(name) {
  return messageFromBag(STUDENT_MESSAGES, name);
}
function teacherSurveyMessageOf(name) {
  return messageFromBag(TEACHER_MESSAGES, name);
}
function formatSurveyMessage(text) {
  return String(text || "")
    .replace(/\\r\\n|\\r|\\n/g, " ")
    .replace(/[ \\t\\u3000]+/g, " ")
    .trim();
}
function syncStudentMessage() {
  const box = document.getElementById("student-message");
  if (state.mode !== "student" || !state.name) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  const text = formatSurveyMessage(surveyMessageOf(state.name));
  if (!text) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  box.hidden = false;
  box.textContent = text;
}
function syncTeacherMessage() {
  const box = document.getElementById("teacher-message");
  if (!box) return;
  if (state.mode !== "teacher" || !state.name) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  const text = formatSurveyMessage(teacherSurveyMessageOf(state.name));
  if (!text) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  box.hidden = false;
  box.textContent = text;
}
function studentGroupRequestTitles(student) {
  const raw = STUDENT_GROUP_REQUESTS[student] || {};
  const asList = (value) => (Array.isArray(value) ? value.filter(Boolean) : []);
  return {
    group: asList(raw["集団"] || raw.group),
    small: asList(raw["少人数"] || raw.small),
  };
}
function renderRequest() {
  const box = document.getElementById("request");
  const student = requestStudent();
  const lines = student ? (REQUESTS[student] || []) : [];
  const placed = student ? placedLines(student) : [];
  const groupTitles = student ? studentGroupRequestTitles(student) : { group: [], small: [] };
  const groupTotal = groupTitles.group.length + groupTitles.small.length;
  box.replaceChildren();
  box.style.removeProperty("--request-cols");
  if (!student || (!lines.length && !placed.length && !groupTotal)) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const wantedMap = new Map(lines.map((line) => [requestLineKey(line), line]));
  const placedMap = new Map(placed.map((line) => [requestLineKey(line), line]));
  const keys = [...new Set([...wantedMap.keys(), ...placedMap.keys()])].sort((a, b) => {
    const left = wantedMap.get(a) || placedMap.get(a);
    const right = wantedMap.get(b) || placedMap.get(b);
    const subjectRank =
      (SUBJECTS.indexOf(left.subject) + 1 || 99) - (SUBJECTS.indexOf(right.subject) + 1 || 99);
    if (subjectRank) return subjectRank;
    return compareName(left.teacher || "", right.teacher || "");
  });
  box.style.setProperty("--request-cols", String(Math.max(keys.length, 1)));
  const wantedRow = document.createElement("div");
  wantedRow.className = "request-row";
  const title = document.createElement("span");
  title.className = "request-title";
  title.textContent = student + " の申し込み";
  wantedRow.append(title);
  const doneRow = document.createElement("div");
  doneRow.className = "request-row";
  const done = document.createElement("span");
  done.className = "request-title";
  done.textContent = "設定済み";
  doneRow.append(done);
  for (const key of keys) {
    const want = wantedMap.get(key);
    const base = want || placedMap.get(key);
    const blank = { subject: base.subject, teacher: base.teacher, face: 0, online: 0 };
    const got = placedMap.get(key) || blank;
    appendRequestBits(wantedRow, want || blank, null, student);
    appendRequestBits(doneRow, got, want || blank, student);
  }
  box.append(wantedRow, doneRow);
  if (groupTotal) {
    const groupLine = document.createElement("div");
    groupLine.className = "request-group-line";
    const bits = [];
    if (groupTitles.group.length) bits.push("集団　" + groupTitles.group.join("　"));
    if (groupTitles.small.length) bits.push("少人数　" + groupTitles.small.join("　"));
    groupLine.textContent = "集団・少人数申し込み　" + bits.join("　");
    box.append(groupLine);
  }
}

document.getElementById("mode-teacher").addEventListener("click", () => setMode("teacher"));
document.getElementById("mode-student").addEventListener("click", () => setMode("student"));
document.getElementById("clear-teacher-pick").addEventListener("click", () => {
  clearPickedTeachers();
});
function setMode(mode) {
  const nextName =
    mode === "teacher"
      ? state.lastTeacher || state.name
      : state.lastStudent || state.name;
  if (!confirmLeaveAttrIfNeeded(mode, nextName, "")) return;
  rememberCurrentPerson();
  state.mode = mode;
  state.focus = "";
  restorePerson(mode);
  keepEditAfterViewChange();
  renderPeople();
  renderBoard();
}
document.getElementById("who").addEventListener("change", (event) => {
  const next = event.target.value;
  if (!confirmLeaveAttrIfNeeded(state.mode, next, state.focus)) {
    event.target.value = state.name;
    return;
  }
  state.name = next;
  rememberCurrentPerson();
  state.pick = null;
  state.slot = null;
  state.displace = null;
  if (state.tool === "add") prepareAddPanel();
  syncTimetableCopyVisibility();
  renderPeople();
  renderBoard();
});
document.getElementById("prev-person").addEventListener("click", () => stepPerson(-1));
document.getElementById("next-person").addEventListener("click", () => stepPerson(1));
document.getElementById("clear-focus").addEventListener("click", () => {
  if (!confirmLeaveAttrIfNeeded(state.mode, state.name, "")) return;
  state.focus = "";
  renderBoard();
});
document.body.addEventListener("click", () => {
  clearSelectionHighlights();
});
document.getElementById("board").addEventListener("click", (event) => {
  // マスやカード以外（余白）をクリックしたらハイライト解除
  if (event.target === event.currentTarget || event.target.classList.contains("grid")) {
    clearSelectionHighlights();
  }
});
document.getElementById("edit-tools") && document.querySelector(".edit-tools").addEventListener("click", (event) => {
  event.stopPropagation();
});
document.getElementById("edit-toggle").addEventListener("click", () => {
  if (!canEdit()) return;
  state.edit = !state.edit;
  state.focus = "";
  state.pick = null;
  state.slot = null;
  state.displace = null;
  state.tool = "";
  const move = document.getElementById("edit-move");
  const copy = document.getElementById("edit-copy");
  const remove = document.getElementById("edit-delete");
  const add = document.getElementById("edit-add");
  const duty = document.getElementById("edit-duty");
  const attend = document.getElementById("edit-attend");
  move.hidden = !state.edit;
  copy.hidden = !state.edit;
  remove.hidden = !state.edit;
  add.hidden = !state.edit;
  document.getElementById("edit-toggle").className = state.edit ? "on" : "";
  move.className = "";
  copy.className = "";
  remove.className = "";
  add.className = "";
  duty.className = "";
  attend.className = "";
  syncDutyToolVisibility();
  syncAttendToolVisibility();
  if (!state.edit) document.getElementById("add-panel").hidden = true;
  renderBoard();
});
document.getElementById("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const username = document.getElementById("login-username").value.trim();
  const password = document.getElementById("login-password").value;
  const error = document.getElementById("login-error");
  const account = findAccount(username, password);
  if (!account) {
    error.textContent = "ユーザー名かパスワードが違います";
    return;
  }
  session = sessionFromAccount(account);
  saveSession();
  error.textContent = "";
  document.getElementById("login-password").value = "";
  syncLoginUi();
  openOwnTimetable();
  renderPeople();
  renderBoard();
});
document.getElementById("logout").addEventListener("click", () => {
  session = null;
  saveSession();
  syncLoginUi();
  pickDefault();
  renderPeople();
  renderBoard();
});
document.getElementById("edit-move").addEventListener("click", () => {
  if (!canEdit()) return;
  setEditTool("move");
});
document.getElementById("edit-copy").addEventListener("click", () => {
  if (!canEdit()) return;
  setEditTool("copy");
});
document.getElementById("edit-delete").addEventListener("click", () => {
  if (!canEdit()) return;
  setEditTool("delete");
});
document.getElementById("edit-add").addEventListener("click", () => {
  if (!canEdit()) return;
  setEditTool("add");
});
document.getElementById("edit-duty").addEventListener("click", () => {
  if (!canEdit() || state.mode !== "teacher") return;
  setEditTool("duty");
});
document.getElementById("edit-attend").addEventListener("click", () => {
  if (!canEdit() || state.mode !== "student") return;
  setEditTool("attend");
});
document.getElementById("edit-subject").addEventListener("change", onEditPropChange);
document.getElementById("edit-mode").addEventListener("change", onEditPropChange);
document.getElementById("edit-campus").addEventListener("change", onEditPropChange);
document.getElementById("add-panel").addEventListener("click", (event) => event.stopPropagation());
["add-teacher", "add-student", "add-subject", "add-mode", "add-campus"].forEach((id) => {
  document.getElementById(id).addEventListener("input", () => {
    if (state.tool !== "add") return;
    document.getElementById("add-error").textContent = "";
    if (id === "add-student" || id === "add-teacher") syncAddCampusFromFields();
    writeAddDraft();
    renderBoard();
  });
  document.getElementById(id).addEventListener("change", () => {
    if (state.tool !== "add") return;
    document.getElementById("add-error").textContent = "";
    if (id === "add-student" || id === "add-teacher") syncAddCampusFromFields();
    writeAddDraft();
    renderBoard();
  });
});
document.getElementById("save-as").addEventListener("click", () => {
  const note = document.getElementById("move-note");
  const button = document.getElementById("save-as");
  if (!canEdit()) {
    note.textContent = "編集権限がありません";
    return;
  }
  const suggested = "";
  const named = window.prompt("新しい案の名前（空なら次の案番号）", suggested);
  if (named === null) return;
  button.disabled = true;
  note.textContent = "別名で保存しています…";
  const body = { plan: PLAN || "", name: named.trim(), editor: editorAuth() };
  fetch("/save-as", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  })
    .then((response) => response.json().then((data) => ({ ok: response.ok, data })))
    .then(({ ok, data }) => {
      if (!ok || data.reason) {
        note.textContent = data.reason || "別名で保存できませんでした";
        button.disabled = false;
        return;
      }
      note.textContent = data.name + " を作りました。移動します";
      window.location.href = data.path;
    })
    .catch(() => {
      note.textContent = "別名で保存できませんでした。サーバーを確認してください";
      button.disabled = false;
    });
});
document.getElementById("lock-lesson").addEventListener("click", (event) => {
  event.stopPropagation();
  const note = document.getElementById("move-note");
  if (!canEdit()) return;
  if (!state.pick || (state.pick.kind !== "非常勤個別" && state.pick.kind !== "常勤個別")) {
    note.textContent = "ロックするコマを先に選んでください";
    return;
  }
  const key = lessonLockKey(state.pick);
  if (locks.lessons.has(key)) locks.lessons.delete(key);
  else locks.lessons.add(key);
  saveLocks();
  renderPeople();
  renderBoard();
});
document.getElementById("lock-subject").addEventListener("click", (event) => {
  event.stopPropagation();
  const note = document.getElementById("move-note");
  if (!canEdit()) return;
  if (!state.pick || !state.name) {
    note.textContent = "ロックする科目のコマを先に選んでください";
    return;
  }
  const subject = baseSubject(state.pick.subject || "") || state.pick.subject || "";
  if (!subject) {
    note.textContent = "このコマには科目がありません";
    return;
  }
  const key = subjectLockKey(state.mode, state.name, subject);
  if (locks.subjects.has(key)) locks.subjects.delete(key);
  else locks.subjects.add(key);
  saveLocks();
  renderPeople();
  renderBoard();
});
document.getElementById("lock-all").addEventListener("click", (event) => {
  event.stopPropagation();
  if (!canEdit() || !state.name) return;
  // 講師allは teachers のみ、生徒allは students のみ。相手側のロックは消さない
  const bag = state.mode === "teacher" ? locks.teachers : locks.students;
  if (bag.has(state.name)) bag.delete(state.name);
  else bag.add(state.name);
  saveLocks();
  if (state.pick && lessonLocked(state.pick)) state.pick = null;
  renderPeople();
  renderBoard();
});
document.getElementById("print").addEventListener("click", () => window.print());
function sheetPersonName(name) {
  return String(name || "").replace(/ /g, "　");
}
function sheetLessonMode(mode) {
  const text = String(mode || "");
  if (text === "オンライン" || text === "OL" || text === "オンラインのみ") return "OL";
  return text || "対面";
}
function sheetLessonCampus(campus) {
  const text = String(campus || "").trim();
  if (!text) return "";
  if (text === "四谷" || text === "四谷本部校") return "四谷校";
  if (text.endsWith("校")) return text;
  return text + "校";
}
function sheetLessonDate(iso) {
  return String(iso || "").replace(/-/g, "/");
}
function teacherTimetableSheetRows(teacherName) {
  const rows = (teacherEntries.get(teacherName) || [])
    .filter((row) => row && row.student && row.subject && row.period && !isGroupLesson(row) && row.kind !== "公休")
    .slice()
    .sort((a, b) => {
      if (a.date !== b.date) return String(a.date).localeCompare(String(b.date));
      return Number(a.period) - Number(b.period);
    });
  return rows.map((row) =>
    [
      sheetPersonName(row.student),
      "",
      sheetLessonDate(row.date),
      "",
      String(row.period),
      "P",
      sheetPersonName(row.teacher || teacherName),
      row.subject || "",
      sheetLessonMode(row.mode),
      sheetLessonCampus(row.campus),
      "",
      "",
    ].join("\\t")
  );
}
function copyTeacherTimetableSheet() {
  if (state.mode !== "teacher" || !state.name) {
    window.alert("講師を選んでから押してください");
    return;
  }
  const lines = teacherTimetableSheetRows(state.name);
  if (!lines.length) {
    window.alert("この講師のコマがありません");
    return;
  }
  const text = lines.join("\\n");
  const done = () => window.alert(lines.length + "件をコピーしました。スプレッドシートに貼り付けてください");
  const fail = () => window.alert("コピーできませんでした。ブラウザの権限を確認してください");
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(fail);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.left = "-9999px";
  document.body.appendChild(area);
  area.select();
  try {
    if (document.execCommand("copy")) done();
    else fail();
  } catch (error) {
    fail();
  }
  document.body.removeChild(area);
}
document.getElementById("timetable-copy").addEventListener("click", (event) => {
  event.stopPropagation();
  copyTeacherTimetableSheet();
});
syncTimetableCopyVisibility();
function refreshStudentAttrs() {
  return fetch("/attrs")
    .then((response) => (response.ok ? response.json() : null))
    .then((data) => {
      if (!data || !data.studentAttrs) return;
      STUDENT_ATTRS = data.studentAttrs;
      if (attrPanelOpen()) syncAttrOpen();
      renderPeople();
    })
    .catch(() => {});
}
refreshStudentAttrs();
document.getElementById("attr-open").addEventListener("click", (event) => {
  event.stopPropagation();
  const target = attrTargetStudent();
  if (!target) return;
  if (attrPanelOpen() && attrStudent === target) {
    if (attrSaving) {
      window.alert("保存中なので待ってください");
      return;
    }
    if (attrFormDirty() && !window.confirm("保存していませんがよいですか？")) return;
    closeAttrPanel();
    return;
  }
  openAttrPanel(target);
});
document.getElementById("attr-panel").addEventListener("click", (event) => event.stopPropagation());
document.getElementById("attr-save").addEventListener("click", (event) => {
  event.preventDefault();
  event.stopPropagation();
  saveAttrs();
});
document.getElementById("attr-cancel").addEventListener("click", (event) => {
  event.preventDefault();
  event.stopPropagation();
  closeAttrPanel();
});
document.getElementById("attr-deadline").addEventListener("input", () => {
  syncAttrStrengthVisibility();
});
document.getElementById("q").addEventListener("input", (event) => {
  state.query = event.target.value;
  renderPeople();
});
syncLoginUi();
if (courseStart) {
  renderPeople();
  renderBoard();
  refreshCodesFromServer();
  refreshLocksFromServer();
} else {
  document.getElementById("range").textContent = "表示できる授業がありません";
}
</script>
</body>
</html>
"""
