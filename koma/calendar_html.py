"""時間割ブックを、ブラウザで開く週カレンダーにする。"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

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
            teacher = _text(_at(row, index["講師"]))
            day = _date(_at(row, index["日付"]))
            if not teacher or day is None:
                continue
            entries.append(
                {
                    "kind": _text(_at(row, index["区分"])),
                    "teacher": teacher,
                    "date": day.isoformat(),
                    "period": _period(_at(row, index["時限"])),
                    "student": _text(_at(row, index["生徒"])),
                    "subject": _text(_at(row, index["科目"])),
                    "mode": _text(_at(row, index["形態"])),
                    "campus": _text(_at(row, index["校舎"])),
                }
            )
        return entries
    finally:
        book.close()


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


def _subject_rank(subject: str) -> tuple[int, str]:
    if subject in _SUBJECT_ORDER:
        return (_SUBJECT_ORDER.index(subject), subject)
    return (len(_SUBJECT_ORDER), subject)


def write_calendar(
    timetable: Path,
    destination: Path,
    closed: dict | None = None,
    requests: dict | None = None,
    facts: dict | None = None,
    plan: str = "",
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    merged = dict(facts or {})
    if plan:
        merged["plan"] = plan
    destination.write_text(
        render_calendar(read_timetable(timetable), closed, requests, merged),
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
        "studentAttrs": extra.get("studentAttrs") or {},
        "ng": extra.get("ng") or {"alone": [], "meet": []},
        "employees": extra.get("employees") or [],
        "plan": extra.get("plan", ""),
        "logins": extra.get("logins", []),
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
<title>夏期講習カレンダー</title>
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
  .person .nameblock { display: flex; flex-direction: column; min-width: 0; }
  .person .subjects { font-size: 11px; color: var(--muted); }
  .person .count { color: var(--muted); font-variant-numeric: tabular-nums; }
  .person.on .count, .person.on .subjects { color: #d7e4de; }
  .person.attr-pending .name { color: #b0aaa0; font-weight: 600; }
  .person.on.attr-pending .name { color: #d9d2c6; }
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
  .stats { color: var(--muted); }
  .request {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 2px 12px;
    margin: 0 0 6px;
    padding: 2px 8px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #fff;
    font-size: 11px;
    line-height: 1.35;
  }
  .request-title { color: var(--muted); }
  .request-sep { color: var(--line); }
  .request .count-short { color: #c62828; font-weight: 700; }
  .request .count-over { color: #1565c0; font-weight: 700; }
  .card, .who, .meta, .subject { overflow-wrap: anywhere; }
  .sheet {
    overflow-x: clip;
    overflow-y: auto;
    flex: 1;
    min-height: 0;
    border: 1px solid var(--line);
    background: var(--panel);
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
  .cell.closed { background: #e4e4e4; }
  .cell { min-height: 36px; }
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
  .who.drag { cursor: grab; }
  .cell.drop-ok { box-shadow: inset 0 0 0 2px var(--accent); }
  .cell.drop-no { cursor: not-allowed; }
  #move-note { font-size: 12px; color: var(--muted); }
  .meta { font-size: 10px; line-height: 1.25; color: var(--muted); }
  .ol { color: var(--ol); font-weight: 700; }
  .legend { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-top: 8px; font-size: 12px; color: var(--muted); }
  .legend span { white-space: nowrap; }
  .edit-tools { margin-left: auto; display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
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
  .card.picked { outline: 2px solid var(--accent); outline-offset: 1px; }
  .cell.can-move { box-shadow: inset 0 0 0 2px #f0a8b8; cursor: pointer; }
  .card.can-swap { outline: 2px solid #f0a8b8; outline-offset: -1px; }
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
  .attr-grid .guide { font-size: 10px; font-weight: 400; color: var(--muted); line-height: 1.35; }
  .attr-grid select, .attr-grid input {
    font: inherit;
    font-weight: 400;
    padding: 5px 6px;
    border: 1px solid var(--line);
    border-radius: 4px;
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
  .swatch { display: inline-block; width: 10px; height: 10px; margin-right: 4px; vertical-align: -1px; border: 1px solid var(--line); }
  .swatch.sansu { background: var(--sansu); }
  .swatch.kokugo { background: var(--kokugo); }
  .swatch.rika { background: var(--rika); }
  .swatch.shakai { background: var(--shakai); }
  .swatch.off { background: var(--off-ink); }
  .swatch.closed { background: #bdbdbd; }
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
    .stats { display: block; margin: 0 0 6px; color: var(--ink); font-size: 16px; font-weight: 700; }
    .sheet { overflow: visible; max-height: none; border: none; }
    .head, .date { position: static; }
    .grid.focusing .card:not(.on) { opacity: 1; outline: none; }
    .cell.can-move { box-shadow: none; }
    .card.can-swap { outline: none; }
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
      <h1>夏期講習カレンダー</h1>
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
    <p class="list-label" id="list-label">名前をクリックすると切り替わります</p>
    <div id="people"></div>
  </aside>
  <main>
    <div class="legend">
      <span><i class="swatch sansu"></i>算数</span>
      <span><i class="swatch kokugo"></i>国語</span>
      <span><i class="swatch rika"></i>理科</span>
      <span><i class="swatch shakai"></i>社会</span>
      <span><span class="ol">OL</span></span>
      <span><i class="swatch off"></i>公休</span>
      <span><i class="swatch closed"></i>✕・出勤不可</span>
      <div class="edit-tools" id="edit-tools">
        <button type="button" id="edit-toggle">編集</button>
        <button type="button" id="edit-move" hidden>移動</button>
        <button type="button" id="edit-delete" hidden>削除</button>
        <button type="button" id="edit-add" hidden>新規</button>
        <span class="edit-props" id="edit-props" hidden>
          <select id="edit-subject" title="科目" aria-label="科目"></select>
          <select id="edit-mode" title="形態" aria-label="形態"></select>
          <select id="edit-campus" title="校舎" aria-label="校舎"></select>
        </span>
        <button type="button" id="lock-lesson" class="lock-btn lock-lesson" hidden title="選択中のコマだけロック">🔑コマ</button>
        <button type="button" id="lock-subject" class="lock-btn lock-subject" hidden title="選択中の科目をロック">🔑科目</button>
        <button type="button" id="lock-all" class="lock-btn lock-all" hidden title="表示中の講師・生徒をすべてロック">🔑all</button>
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
      <button type="button" id="print">印刷</button>
      <button type="button" id="attr-open" hidden>属性を編集</button>
      <button type="button" id="clear-focus" hidden>強調を解除</button>
      <span class="stats" id="stats"></span>
      <span id="move-note"></span>
    </div>
    <form class="attr-panel" id="attr-panel" hidden>
      <h2 id="attr-title">生徒属性</h2>
      <div class="attr-grid">
        <label>連続上限
          <span class="guide">一日の中で連続して受けられるコマの上限（2限・3限・4限など）。空欄なら最大2コマ連続までとします。</span>
          <select id="attr-consecutive"></select>
        </label>
        <label>1日上限
          <span class="guide">1日のなかで受講できる最大コマ数です（空きコマや自習を含めない）。特に記入がなければ2コマまでとします。</span>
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
        <label>期限日
          <span class="guide">テスト日程があり、試験日までに受講を終えたいケースで入力します。</span>
          <input id="attr-deadline" type="date">
        </label>
        <label>期限の強さ
          <span class="guide">ご家庭からの要望が強くない場合は「希望」を選んでください。強い場合は「必須」。</span>
          <select id="attr-strength"></select>
        </label>
        <label>空きコマ上限
          <span class="guide">自習や休憩で空いても問題のないコマ数です。未入力なら1コマ空きまで可。空き不可なら0。</span>
          <select id="attr-gap"></select>
        </label>
        <label>通塾頻度
          <span class="guide">分散したいなら散らす、まとめたいなら固める。特に要望がなければほどほど。</span>
          <select id="attr-attendance"></select>
        </label>
      </div>
      <div class="attr-actions">
        <button type="button" id="attr-save">保存</button>
        <button type="button" id="attr-complete">入力完了</button>
        <button type="button" id="attr-cancel">閉じる</button>
        <span class="login-error" id="attr-error"></span>
      </div>
    </form>
    <div class="request" id="request" hidden></div>
    <div class="sheet" id="board"></div>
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
let STUDENT_ATTRS = PAYLOAD.studentAttrs || {};
const NG = PAYLOAD.ng || { alone: [], meet: [] };
const EMPLOYEES = new Set(PAYLOAD.employees || []);
const PLAN = PAYLOAD.plan || "";
const LOGINS = PAYLOAD.logins || [];
const MODES = ["対面", "オンライン"];
const ATTR_YES_NO = ["なし", "あり"];
const ATTR_STRENGTH = ["", "希望", "必須"];
const ATTR_ATTENDANCE = ["ほどほど", "固める", "散らす"];
let attrStudent = "";
const MANUAL_KEY = PLAN ? "koma-manual-moves:" + PLAN : "koma-manual-moves";
const DELETE_KEY = PLAN ? "koma-manual-deletes:" + PLAN : "koma-manual-deletes";
const LOCK_KEY = PLAN ? "koma-manual-locks:" + PLAN : "koma-manual-locks";
const SESSION_KEY = PLAN ? "koma-login:" + PLAN : "koma-login";
if (PLAN) {
  document.title = "夏期講習カレンダー " + PLAN;
  document.querySelector("h1").textContent = "夏期講習カレンダー " + PLAN;
}
let session = null;
function findAccount(username, password) {
  return LOGINS.find((item) => item.username === username && item.password === password) || null;
}
function loadSession() {
  if (!LOGINS.length) {
    session = { name: "", username: "", password: "", canEdit: true };
    return;
  }
  try {
    const raw = JSON.parse(sessionStorage.getItem(SESSION_KEY) || "null");
    if (!raw || !raw.username) {
      session = null;
      return;
    }
    const account = findAccount(raw.username, raw.password);
    session = account
      ? {
          name: account.name,
          username: account.username,
          password: account.password,
          canEdit: Boolean(account.canEdit),
        }
      : null;
  } catch (error) {
    session = null;
  }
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
    return;
  }
  if (!session) {
    gate.hidden = false;
    bar.hidden = true;
    tools.hidden = true;
    planActions.hidden = true;
    state.edit = false;
    state.pick = null;
    state.focus = "";
    document.getElementById("edit-move").hidden = true;
    document.getElementById("edit-delete").hidden = true;
    document.getElementById("edit-add").hidden = true;
    document.getElementById("edit-toggle").className = "";
    document.getElementById("add-panel").hidden = true;
    return;
  }
  gate.hidden = true;
  bar.hidden = false;
  document.getElementById("session-name").textContent = session.name;
  document.getElementById("session-role").textContent = session.canEdit ? "編集可" : "閲覧のみ";
  tools.hidden = !session.canEdit;
  planActions.hidden = !session.canEdit;
  if (!session.canEdit) {
    state.edit = false;
    state.pick = null;
    document.getElementById("edit-move").hidden = true;
    document.getElementById("edit-delete").hidden = true;
    document.getElementById("edit-add").hidden = true;
    document.getElementById("edit-toggle").className = "";
    document.getElementById("add-panel").hidden = true;
  }
}
loadSession();
function loadLocks() {
  try {
    const raw = JSON.parse(localStorage.getItem(LOCK_KEY) || "{}");
    return {
      teachers: new Set(Array.isArray(raw.teachers) ? raw.teachers : []),
      students: new Set(Array.isArray(raw.students) ? raw.students : []),
      lessons: new Set(Array.isArray(raw.lessons) ? raw.lessons : []),
      subjects: new Set(Array.isArray(raw.subjects) ? raw.subjects : []),
    };
  } catch (error) {
    return { teachers: new Set(), students: new Set(), lessons: new Set(), subjects: new Set() };
  }
}
function saveLocks() {
  localStorage.setItem(LOCK_KEY, JSON.stringify({
    teachers: [...locks.teachers].sort((a, b) => a.localeCompare(b, "ja")),
    students: [...locks.students].sort((a, b) => a.localeCompare(b, "ja")),
    lessons: [...locks.lessons].sort(),
    subjects: [...locks.subjects].sort(),
  }));
}
const locks = loadLocks();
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
  const show = Boolean(state.edit && canEdit());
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

const dates = DATA.map((row) => row.date).sort();
const courseStart = dates[0];
const courseEnd = dates[dates.length - 1];
const SUBJECTS = ["算数", "国語", "理科", "社会", "英語"];
const state = { mode: "teacher", query: "", name: "", focus: "", edit: false, tool: "move", pick: null };

function baseSubject(text) {
  return SUBJECTS.find((subject) => text.startsWith(subject)) || "";
}
function isGroupLesson(row) {
  const kind = row.kind || "";
  return kind === "集団・少人数" || kind.includes("集団") || kind.includes("少人数");
}
function subjectLine(row) {
  const raw = row.subject || "";
  if (isGroupLesson(row)) return raw || row.kind || "集団・少人数";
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
  for (const row of lessonRows(name)) {
    const base = baseSubject(row.subject || "") || row.subject;
    if (base && !found.includes(base)) found.push(base);
  }
  return found;
}

function source() {
  return state.mode === "teacher" ? teacherEntries : studentEntries;
}
function compareName(a, b) {
  return a.localeCompare(b, "ja", { numeric: true });
}
function assignedStudents(teacher) {
  const found = new Set();
  if (!teacher) return found;
  for (const row of DATA) {
    if (row.teacher === teacher && row.student) found.add(row.student);
  }
  for (const [student, lines] of Object.entries(REQUESTS)) {
    if ((lines || []).some((line) => line.teacher === teacher)) found.add(student);
  }
  return found;
}
function isViewerOnly() {
  return Boolean(session && session.name && !session.canEdit);
}
function canOpenTeacherPage(name) {
  if (!name) return false;
  if (!isViewerOnly()) return true;
  return name === session.name;
}
function canOpenStudentPage(name) {
  if (!name) return false;
  if (!isViewerOnly()) return true;
  return assignedStudents(session.name).has(name);
}
function names() {
  if (isViewerOnly()) {
    if (state.mode === "teacher") {
      return teacherEntries.has(session.name) ? [session.name] : [];
    }
    return [...assignedStudents(session.name)].sort(compareName);
  }
  const all = [...source().keys()];
  if (!session || !session.name) {
    return all.sort(compareName);
  }
  if (state.mode === "teacher") {
    return all.sort((a, b) => {
      if (a === session.name) return -1;
      if (b === session.name) return 1;
      return compareName(a, b);
    });
  }
  const mine = assignedStudents(session.name);
  return all.sort((a, b) => {
    const aMine = mine.has(a) ? 0 : 1;
    const bMine = mine.has(b) ? 0 : 1;
    if (aMine !== bMine) return aMine - bMine;
    return compareName(a, b);
  });
}
function pickDefault() {
  const list = names();
  if (session && session.name) {
    if (state.mode === "teacher" && teacherEntries.has(session.name)) {
      state.name = session.name;
      return;
    }
    if (state.mode === "student") {
      const mine = assignedStudents(session.name);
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
    const count = source().get(name).filter((row) => row.period).length;
    if (count > bestCount) {
      best = name;
      bestCount = count;
    }
  }
  state.name = best;
}
function openOwnTimetable() {
  if (!session || !session.name || !teacherEntries.has(session.name)) {
    pickDefault();
    return;
  }
  state.mode = "teacher";
  state.name = session.name;
  state.query = "";
  state.focus = "";
  state.pick = null;
  document.getElementById("q").value = "";
  document.getElementById("mode-teacher").className = "on";
  document.getElementById("mode-student").className = "";
  document.getElementById("prev-person").textContent = "前の講師";
  document.getElementById("next-person").textContent = "次の講師";
  document.getElementById("list-label").textContent = "講師の名前をクリックすると切り替わります";
}
openOwnTimetable();

function lessonRows(name) {
  return (source().get(name) || []).filter((row) => row.period);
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
  const query = state.query.trim();
  for (const name of names()) {
    if (query && !name.includes(query)) continue;
    const button = document.createElement("button");
    button.type = "button";
    let personClass = "person" + (name === state.name ? " on" : "");
    if (state.mode === "student" && !attrsComplete(name)) personClass += " attr-pending";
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
    block.append(title);
    const subjects = subjectsOf(name);
    if (subjects.length) {
      const line = document.createElement("span");
      line.className = "subjects";
      line.textContent = subjects.join("・");
      block.append(line);
    }
    const count = document.createElement("span");
    count.className = "count";
    count.textContent = String(lessonRows(name).length);
    button.append(block, count);
    button.addEventListener("click", () => {
      state.name = name;
      renderPeople();
      renderBoard();
    });
    box.append(button);
  }
  box.scrollTop = scroll;
  const selected = box.querySelector(".person.on");
  if (selected) selected.scrollIntoView({ block: "nearest" });
  const picker = document.getElementById("who");
  picker.replaceChildren();
  for (const name of names()) {
    const option = document.createElement("option");
    option.value = name;
    const subjects = subjectsOf(name);
    const detail = subjects.length ? subjects.join("・") + "・" : "";
    option.textContent = name + "（" + detail + lessonRows(name).length + "）";
    picker.append(option);
  }
  picker.value = state.name;
}

function stepPerson(delta) {
  const list = names();
  const index = list.indexOf(state.name);
  const next = list[index + delta];
  if (!next) return;
  state.name = next;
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

function showStudent(name) {
  if (!canOpenStudentPage(name)) {
    document.getElementById("move-note").textContent = "担当外の生徒ページは見れません";
    return;
  }
  state.mode = "student";
  state.name = name;
  state.focus = "";
  state.pick = null;
  state.query = "";
  document.getElementById("q").value = "";
  document.getElementById("mode-teacher").className = "";
  document.getElementById("mode-student").className = "on";
  document.getElementById("prev-person").textContent = "前の生徒";
  document.getElementById("next-person").textContent = "次の生徒";
  document.getElementById("list-label").textContent = "生徒の名前をクリックすると切り替わります";
  renderPeople();
  renderBoard();
}

function showTeacher(name) {
  if (!canOpenTeacherPage(name)) {
    document.getElementById("move-note").textContent = "他の講師の全体ページは見れません";
    return;
  }
  state.mode = "teacher";
  state.name = name;
  state.focus = "";
  state.pick = null;
  state.query = "";
  document.getElementById("q").value = "";
  document.getElementById("mode-teacher").className = "on";
  document.getElementById("mode-student").className = "";
  document.getElementById("prev-person").textContent = "前の講師";
  document.getElementById("next-person").textContent = "次の講師";
  document.getElementById("list-label").textContent = "講師の名前をクリックすると切り替わります";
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
  if (travelClash(lesson, "student", lesson.student, day, period) || travelClash(lesson, "teacher", lesson.teacher, day, period)) {
    return "隣のコマと校舎が違うので、移動の1コマがありません";
  }
  if (lesson.mode === "オンライン" && Object.prototype.hasOwnProperty.call(DESKS, lesson.campus)) {
    const names = new Set();
    for (const row of DATA) {
      if (row === lesson || row.mode !== "オンライン" || row.campus !== lesson.campus) continue;
      if (row.date === day && row.period === period && row.teacher) names.add(row.teacher);
    }
    names.add(lesson.teacher);
    if (names.size > DESKS[lesson.campus]) return "OL卓が埋まっています";
  }
  if (lesson.mode === "対面") {
    const meet = meetNgProblem(lesson, day, period);
    if (meet) return meet;
    const alone = aloneNgProblem(lesson, day, period);
    if (alone) return alone;
  }
  return "";
}

function isMeetNg(left, right) {
  if (!left || !right || left === right) return false;
  return (NG.meet || []).some((pair) => pair.includes(left) && pair.includes(right));
}
function isAloneNg(teacher, student) {
  return (NG.alone || []).some((pair) => pair[0] === teacher && pair[1] === student);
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
  if (!isAloneNg(lesson.teacher, lesson.student) || !lesson.campus) return "";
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
    let lo = 9;
    let hi = 0;
    for (const value of periods) {
      if (value < lo) lo = value;
      if (value > hi) hi = value;
    }
    if (period >= lo && period <= hi) return "";
  }
  return "二人きり対面NGのため、同校舎同時限に他の対面講師か在籍社員が必要です";
}

function placementProblem(lesson) {
  return moveProblem(lesson, lesson.date, lesson.period, true);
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
  if (!person || !lesson.campus) return false;
  for (const row of DATA) {
    if (row === lesson || row.kind === "公休" || !row.period) continue;
    if (row[field] !== person || row.date !== day || !row.campus || row.campus === lesson.campus) continue;
    if (Math.abs(row.period - period) === 1) return true;
  }
  return false;
}

function rebuildMaps() {
  teacherEntries.clear();
  studentEntries.clear();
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
    body: JSON.stringify(lessonSpec(lesson, lesson.date, lesson.period)),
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
  const problem = moveProblem(lesson, day, period);
  if (problem) {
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
  rebuildMaps();
  renderBoard();
  saveSwap(left, leftFrom, right, rightFrom);
}

function commitDelete(lesson) {
  const note = document.getElementById("move-note");
  if (!canEdit()) {
    note.textContent = "編集権限がありません";
    return;
  }
  if (lesson.kind !== "非常勤個別" && lesson.kind !== "常勤個別") {
    note.textContent = "このコマは削除できません";
    return;
  }
  const locked = lockReason(lesson);
  if (locked) {
    note.textContent = locked;
    return;
  }
  const key = lessonLockKey(lesson);
  if (key && locks.lessons.has(key)) {
    locks.lessons.delete(key);
    saveLocks();
  }
  const index = DATA.indexOf(lesson);
  if (index >= 0) DATA.splice(index, 1);
  state.pick = null;
  rebuildMaps();
  renderPeople();
  renderBoard();
  saveDelete(lesson);
}

function bindDrop(cell, day, period) {
  cell.addEventListener("dragover", (event) => {
    if (!canEdit() || !state.edit || state.tool !== "move" || !dragging || cell.querySelector(".card")) return;
    event.preventDefault();
    const problem = moveProblem(dragging, day, period);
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
    if (!canEdit() || !state.edit || state.tool !== "move" || !lesson || cell.querySelector(".card")) return;
    const problem = moveProblem(lesson, day, period);
    const note = document.getElementById("move-note");
    if (problem) {
      note.textContent = problem;
      return;
    }
    const fromDate = lesson.date;
    const fromPeriod = lesson.period;
    const beforeKey = lessonLockKey(lesson);
    lesson.date = day;
    lesson.period = period;
    retargetLessonLock(beforeKey, lesson);
    rebuildMaps();
    renderBoard();
    note.textContent = "";
    saveMove(lesson, fromDate, fromPeriod);
  });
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
    if (canSwapWith(item)) card.classList.add("can-swap");
    if (lessonLocked(item)) card.classList.add("locked");
    if (!group) {
      const who = state.mode === "teacher" ? item.student : item.teacher;
      if (who) {
        const line = document.createElement("div");
        line.className = "who";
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
      meta.append(document.createTextNode(item.campus));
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
        if (state.edit && canEdit()) {
          if (state.tool === "add") {
            document.getElementById("move-note").textContent = "新規は赤枠の空きコマをクリックしてください";
            return;
          }
          if (state.tool === "delete") {
            commitDelete(item);
            return;
          }
          if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") {
            document.getElementById("move-note").textContent = "このコマは動かせません";
            return;
          }
          if (lessonLocked(item)) {
            document.getElementById("move-note").textContent = lockReason(item);
            return;
          }
          if (state.pick && lessonLocked(state.pick)) {
            document.getElementById("move-note").textContent = lockReason(state.pick);
            return;
          }
          if (!state.pick || state.pick === item) {
            state.pick = state.pick === item ? null : item;
            renderBoard();
            return;
          }
          commitSwap(state.pick, item);
          return;
        }
        if (group) {
          if (state.mode === "student") {
            if (state.focus === item.teacher) showTeacher(item.teacher);
            else {
              state.focus = item.teacher || "";
              renderBoard();
            }
            return;
          }
          return;
        }
        if (state.focus === focusName) {
          if (state.mode === "teacher") showStudent(focusName);
          else showTeacher(focusName);
          return;
        }
        if (state.focus) {
          state.focus = "";
          renderBoard();
          return;
        }
        state.focus = focusName;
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
  const markedStudent = state.mode === "student" ? state.name : (state.pick ? state.pick.student : state.focus);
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
      dateCell.append(tag);
    }
    grid.append(dateCell);
    for (let period = 1; period <= 8; period += 1) {
      const cell = document.createElement("div");
      const slotKey = day + "|" + period;
      const closed = studentMarks.has(slotKey) || teacherMarks.has(slotKey);
      const items = byCell.get(slotKey) || [];
      const draft = state.tool === "add" ? addDraftLesson() : null;
      const canPlaceMove =
        state.edit && state.tool === "move" && state.pick && !items.length && !moveProblem(state.pick, day, period);
      const canPlaceAdd =
        state.edit &&
        state.tool === "add" &&
        draft &&
        !items.length &&
        !off &&
        !placementProblem(draftLessonAt(draft, day, period));
      cell.className =
        "cell" +
        (off ? " off" : "") +
        (closed ? " closed" : "") +
        (canPlaceMove || canPlaceAdd ? " can-move" : "");
      fillCell(cell, items);
      bindDrop(cell, day, period);
      cell.addEventListener("click", (event) => {
        if (!canEdit() || !state.edit || cell.querySelector(".card")) return;
        if (state.tool === "move" && state.pick) {
          event.stopPropagation();
          commitMove(state.pick, day, period);
          return;
        }
        if (state.tool === "add") {
          event.stopPropagation();
          commitAdd(day, period);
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
  const lessons = lessonRows(state.name);
  const offs = (source().get(state.name) || []).filter((row) => row.kind === "公休").length;
  const bits = [state.name, "授業 " + lessons.length];
  const shownSubjects = subjectsOf(state.name);
  if (shownSubjects.length) bits.push(shownSubjects.join("・"));
  if (state.mode === "teacher") bits.push("公休 " + offs + "日");
  if (state.focus) bits.push(state.focus + " を強調");
  document.getElementById("stats").textContent = bits.filter(Boolean).join("　");
  const note = document.getElementById("move-note");
  if (state.edit && canEdit()) note.textContent = editNote();
  else if (state.focus && !canEdit()) note.textContent = "閲覧のみです。移動はできません";
  else if (state.focus) note.textContent = "移動するときは編集を押してください";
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
}

function attrsComplete(name) {
  const row = STUDENT_ATTRS[name];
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
  if (session.canEdit) return true;
  return assignedStudents(session.name).has(name);
}
function syncAttrOpen() {
  const button = document.getElementById("attr-open");
  const target = attrTargetStudent();
  const show = Boolean(target && canEditAttrs(target));
  button.hidden = !show;
  button.textContent = target ? target + " の属性を編集" : "属性を編集";
  if (!show && !document.getElementById("attr-panel").hidden && attrStudent !== target) {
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
function openAttrPanel(name) {
  if (!canEditAttrs(name)) return;
  attrStudent = name;
  ensureAttrNg();
  const data = STUDENT_ATTRS[name] || {
    maxConsecutive: "",
    maxPerDay: "",
    campusMove: "なし",
    mixedMode: "なし",
    ngSubjects: [],
    deadline: "",
    deadlineStrength: "",
    maxGap: "1",
    attendance: "ほどほど",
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
  fillSelect(document.getElementById("attr-campus"), ATTR_YES_NO, data.campusMove || "なし");
  fillSelect(document.getElementById("attr-mixed"), ATTR_YES_NO, data.mixedMode || "なし");
  const ng = new Set(data.ngSubjects || []);
  for (const input of document.querySelectorAll("#attr-ng input")) {
    input.checked = ng.has(input.value);
  }
  document.getElementById("attr-deadline").value = data.deadline || "";
  fillBlankSelect(
    document.getElementById("attr-strength"),
    ATTR_STRENGTH,
    data.deadlineStrength || "",
    "（未設定）"
  );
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
  document.getElementById("attr-error").textContent = "";
  document.getElementById("attr-panel").hidden = false;
}
function closeAttrPanel() {
  attrStudent = "";
  document.getElementById("attr-panel").hidden = true;
  document.getElementById("attr-error").textContent = "";
}
function collectAttrForm() {
  const ng = [];
  for (const input of document.querySelectorAll("#attr-ng input:checked")) ng.push(input.value);
  return {
    maxConsecutive: document.getElementById("attr-consecutive").value,
    maxPerDay: document.getElementById("attr-daily").value,
    campusMove: document.getElementById("attr-campus").value,
    mixedMode: document.getElementById("attr-mixed").value,
    ngSubjects: ng,
    deadline: document.getElementById("attr-deadline").value,
    deadlineStrength: document.getElementById("attr-strength").value,
    maxGap: document.getElementById("attr-gap").value,
    attendance: document.getElementById("attr-attendance").value,
  };
}
function saveAttrs(complete) {
  const error = document.getElementById("attr-error");
  if (!attrStudent) {
    error.textContent = "生徒が選ばれていません";
    return;
  }
  if (!canEditAttrs(attrStudent)) {
    error.textContent = "この生徒の属性は編集できません";
    return;
  }
  error.textContent = complete ? "入力完了を保存しています…" : "保存しています…";
  fetch("/attrs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      student: attrStudent,
      attrs: collectAttrForm(),
      complete: Boolean(complete),
      editor: editorAuth(),
    }),
  })
    .then((response) => response.json().then((data) => ({ ok: response.ok, data })))
    .then(({ ok, data }) => {
      if (!ok || data.reason) {
        error.textContent = data.reason || "保存できませんでした";
        return;
      }
      if (data.studentAttrs) STUDENT_ATTRS = data.studentAttrs;
      error.textContent = data.google || (complete ? "入力完了として保存しました" : "保存しました");
      renderPeople();
      syncAttrOpen();
    })
    .catch(() => {
      error.textContent = "保存できませんでした。サーバーを確認してください";
    });
}

function canSwapWith(item) {
  if (!state.edit || state.tool !== "move" || !state.pick || state.pick === item) return false;
  if (item.kind !== "非常勤個別" && item.kind !== "常勤個別") return false;
  return !swapProblem(state.pick, item);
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
  if (state.tool === "delete") return "削除する授業の" + nameWord + "をクリックしてください";
  if (state.tool === "add") {
    if (!addDraftLesson()) return "新規の講師・生徒・科目などを入れてください。置けるマスが赤枠になります";
    return "赤枠の空きコマをクリックすると、そこに追加します";
  }
  if (!state.pick) return "移動する授業の" + nameWord + "をクリックしてください";
  const who = state.pick.student || state.pick.teacher;
  const subject = state.pick.subject || "授業";
  return who + " の " + subject + " を選んでいます。右のリストで科目・形態・校舎を変えられます";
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
  fillSelect(document.getElementById("add-subject"), SUBJECTS, SUBJECTS[0]);
  fillSelect(document.getElementById("add-mode"), MODES, "対面");
  const campuses = campusChoices(CAMPUSES[0] || "");
  if (!campuses.includes("")) campuses.unshift("");
  fillSelect(document.getElementById("add-campus"), campuses, CAMPUSES[0] || "");
  const teacherInput = document.getElementById("add-teacher");
  const studentInput = document.getElementById("add-student");
  teacherInput.value = state.mode === "teacher" ? state.name || "" : state.focus || "";
  studentInput.value = state.mode === "student" ? state.name || "" : state.focus || "";
  document.getElementById("add-error").textContent = "";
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
    ? "赤枠の空きコマをクリックすると追加します"
    : "内容を入れると、置けるマスが赤枠になります";
}
function setEditTool(tool) {
  state.tool = tool;
  state.pick = null;
  document.getElementById("edit-move").className = tool === "move" ? "on" : "";
  document.getElementById("edit-delete").className = tool === "delete" ? "on" : "";
  document.getElementById("edit-add").className = tool === "add" ? "on" : "";
  if (tool === "add") prepareAddPanel();
  syncAddPanel();
  renderBoard();
}
function saveAdd(lesson) {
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
    if (generation === saveGeneration) note.textContent = "コマを追加しました";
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
function requestLineKey(line) {
  return (line.subject || "") + "|" + (line.teacher || "");
}
function appendModeCount(parent, label, actual, wanted) {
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
  if (have < need) num.className = "count-short";
  else if (have > need) num.className = "count-over";
  parent.append(num);
}
function appendRequestBits(box, line, wanted) {
  const row = document.createElement("span");
  row.append(document.createTextNode(line.subject || ""));
  if (line.teacher) row.append(document.createTextNode("　" + line.teacher.split(/\\s+/)[0]));
  appendModeCount(row, "対面", line.face, wanted ? wanted.face : null);
  appendModeCount(row, "OL", line.online, wanted ? wanted.online : null);
  box.append(row);
}
function renderRequest() {
  const box = document.getElementById("request");
  const student = requestStudent();
  const lines = student ? (REQUESTS[student] || []) : [];
  const placed = student ? placedLines(student) : [];
  box.replaceChildren();
  if (!student || (!lines.length && !placed.length)) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const title = document.createElement("span");
  title.className = "request-title";
  title.textContent = student + " の申し込み";
  box.append(title);
  for (const line of lines) appendRequestBits(box, line, null);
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
  if (keys.length) {
    const sep = document.createElement("span");
    sep.className = "request-sep";
    sep.textContent = "｜";
    box.append(sep);
    const done = document.createElement("span");
    done.className = "request-title";
    done.textContent = "設定済み";
    box.append(done);
    for (const key of keys) {
      const want = wantedMap.get(key);
      const base = want || placedMap.get(key);
      const got = placedMap.get(key) || {
        subject: base.subject,
        teacher: base.teacher,
        face: 0,
        online: 0,
      };
      appendRequestBits(box, got, want || { face: 0, online: 0 });
    }
  }
}

document.getElementById("mode-teacher").addEventListener("click", () => setMode("teacher"));
document.getElementById("mode-student").addEventListener("click", () => setMode("student"));
function setMode(mode) {
  state.mode = mode;
  state.query = "";
  state.focus = "";
  state.pick = null;
  document.getElementById("q").value = "";
  document.getElementById("mode-teacher").className = mode === "teacher" ? "on" : "";
  document.getElementById("mode-student").className = mode === "student" ? "on" : "";
  const personWord = mode === "teacher" ? "講師" : "生徒";
  document.getElementById("prev-person").textContent = "前の" + personWord;
  document.getElementById("next-person").textContent = "次の" + personWord;
  document.getElementById("list-label").textContent = personWord + "の名前をクリックすると切り替わります";
  pickDefault();
  renderPeople();
  renderBoard();
}
document.getElementById("who").addEventListener("change", (event) => {
  state.name = event.target.value;
  renderPeople();
  renderBoard();
});
document.getElementById("prev-person").addEventListener("click", () => stepPerson(-1));
document.getElementById("next-person").addEventListener("click", () => stepPerson(1));
document.getElementById("clear-focus").addEventListener("click", () => {
  state.focus = "";
  renderBoard();
});
document.body.addEventListener("click", () => {
  if (state.edit) {
    if (!state.pick) return;
    state.pick = null;
    renderBoard();
    return;
  }
  if (!state.focus) return;
  state.focus = "";
  renderBoard();
});
document.getElementById("edit-tools") && document.querySelector(".edit-tools").addEventListener("click", (event) => {
  event.stopPropagation();
});
document.getElementById("edit-toggle").addEventListener("click", () => {
  if (!canEdit()) return;
  state.edit = !state.edit;
  state.focus = "";
  state.pick = null;
  state.tool = "move";
  const move = document.getElementById("edit-move");
  const remove = document.getElementById("edit-delete");
  const add = document.getElementById("edit-add");
  move.hidden = !state.edit;
  remove.hidden = !state.edit;
  add.hidden = !state.edit;
  document.getElementById("edit-toggle").className = state.edit ? "on" : "";
  move.className = state.edit ? "on" : "";
  remove.className = "";
  add.className = "";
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
  session = {
    name: account.name,
    username: account.username,
    password: account.password,
    canEdit: Boolean(account.canEdit),
  };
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
document.getElementById("edit-delete").addEventListener("click", () => {
  if (!canEdit()) return;
  setEditTool("delete");
});
document.getElementById("edit-add").addEventListener("click", () => {
  if (!canEdit()) return;
  setEditTool("add");
});
document.getElementById("edit-subject").addEventListener("change", onEditPropChange);
document.getElementById("edit-mode").addEventListener("change", onEditPropChange);
document.getElementById("edit-campus").addEventListener("change", onEditPropChange);
document.getElementById("add-panel").addEventListener("click", (event) => event.stopPropagation());
["add-teacher", "add-student", "add-subject", "add-mode", "add-campus"].forEach((id) => {
  document.getElementById(id).addEventListener("input", () => {
    if (state.tool !== "add") return;
    document.getElementById("add-error").textContent = "";
    renderBoard();
  });
  document.getElementById(id).addEventListener("change", () => {
    if (state.tool !== "add") return;
    document.getElementById("add-error").textContent = "";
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
  if (!canEdit() || !state.edit) return;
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
  if (!canEdit() || !state.edit) return;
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
  if (!canEdit() || !state.edit || !state.name) return;
  const bag = state.mode === "teacher" ? locks.teachers : locks.students;
  if (bag.has(state.name)) bag.delete(state.name);
  else bag.add(state.name);
  saveLocks();
  if (state.pick && lessonLocked(state.pick)) state.pick = null;
  renderPeople();
  renderBoard();
});
document.getElementById("print").addEventListener("click", () => window.print());
document.getElementById("attr-open").addEventListener("click", (event) => {
  event.stopPropagation();
  const target = attrTargetStudent();
  if (!target) return;
  openAttrPanel(target);
});
document.getElementById("attr-panel").addEventListener("click", (event) => event.stopPropagation());
document.getElementById("attr-save").addEventListener("click", (event) => {
  event.preventDefault();
  event.stopPropagation();
  saveAttrs(false);
});
document.getElementById("attr-complete").addEventListener("click", (event) => {
  event.preventDefault();
  event.stopPropagation();
  saveAttrs(true);
});
document.getElementById("attr-cancel").addEventListener("click", (event) => {
  event.preventDefault();
  event.stopPropagation();
  closeAttrPanel();
});
document.getElementById("q").addEventListener("input", (event) => {
  state.query = event.target.value;
  renderPeople();
});
syncLoginUi();
if (courseStart) {
  renderPeople();
  renderBoard();
} else {
  document.getElementById("range").textContent = "表示できる授業がありません";
}
</script>
</body>
</html>
"""
