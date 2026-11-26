from datetime import date

from openpyxl import Workbook

from koma.adjust import (
    apply_add,
    apply_change,
    apply_delete,
    apply_move,
    apply_swap,
    move_problem,
    swap_problem,
)
from koma.model import Course, Role, Slot, Student, Survey, Teacher


def _lesson(**extra):
    row = {
        "kind": "常勤個別",
        "teacher": "講師A",
        "date": "2026-07-21",
        "period": 1,
        "student": "生徒A",
        "subject": "算数",
        "mode": "対面",
        "campus": "四谷本部校",
    }
    row.update(extra)
    return row


def _codes():
    return {"生徒A": {"2026-07-21|1": 1, "2026-07-21|2": 0, "2026-07-21|3": 2, "2026-07-21|4": 1}}


def test_closed_slot_and_online_only_slot_block_a_face_lesson():
    lesson = _lesson()
    closed = move_problem([lesson], lesson, date(2026, 7, 21), 2, student_codes=_codes(), teacher_codes={}, desks={})
    online_only = move_problem([lesson], lesson, date(2026, 7, 21), 3, student_codes=_codes(), teacher_codes={}, desks={})
    assert closed == "その時限は✕です"
    assert online_only == "その時限はオンラインのみです"


def test_teacher_clash_campus_gap_and_desk_cap():
    lesson = _lesson(mode="オンライン")
    other = _lesson(teacher="講師B", student="生徒B", period=4, mode="オンライン")
    busy = move_problem(
        [lesson, _lesson(student="生徒B", period=4)],
        lesson,
        date(2026, 7, 21),
        4,
        student_codes=_codes(),
        teacher_codes={},
        desks={},
    )
    assert busy == "講師の別の授業と重なります"
    neighbor = _lesson(period=3, campus="自由が丘校", subject="国語")
    travel = move_problem(
        [lesson, neighbor],
        lesson,
        date(2026, 7, 21),
        4,
        student_codes=_codes(),
        teacher_codes={},
        desks={"四谷本部校": 1},
    )
    assert travel == "隣のコマと校舎が違うので、移動の1コマがありません"
    spaced = move_problem(
        [lesson, _lesson(period=2, campus="自由が丘校", subject="国語")],
        lesson,
        date(2026, 7, 21),
        4,
        student_codes=_codes(),
        teacher_codes={},
        desks={"四谷本部校": 1},
    )
    assert spaced == ""
    full = move_problem(
        [lesson, other],
        lesson,
        date(2026, 7, 21),
        4,
        student_codes=_codes(),
        teacher_codes={},
        desks={"四谷本部校": 1},
    )
    assert full == "OL卓が埋まっています"


def test_online_add_ignores_student_face_campus_travel():
    """OL実施校は講師卓なので、生徒の隣の対面が別校舎でも移動不足にしない。"""
    online = _lesson(
        mode="オンライン",
        campus="横浜校",
        period=1,
        teacher="講師B",
        student="生徒A",
    )
    face = _lesson(
        period=4,
        campus="麻布十番校",
        subject="算数",
        teacher="講師C",
        student="生徒A",
    )
    codes = {"生徒A": {f"2026-07-21|{period}": 1 for period in range(1, 9)}}
    assert (
        move_problem(
            [online, face],
            online,
            date(2026, 7, 21),
            5,
            student_codes=codes,
            teacher_codes={},
            desks={"横浜校": 2},
        )
        == ""
    )


def test_desk_cap_counts_student_staying_with_adjacent_face():
    """対面の隣でOLを受ける生徒も卓を使うので、講師1人分の上限では置けない。"""
    online = _lesson(mode="オンライン", period=1)
    face = _lesson(student="生徒A", period=3, mode="対面", subject="国語", teacher="講師B")
    other = _lesson(teacher="講師C", student="生徒B", period=4, mode="オンライン")
    # other の講師卓1 + 移動OLの講師卓1 + 生徒卓1 > 上限1
    blocked = move_problem(
        [online, face, other],
        online,
        date(2026, 7, 21),
        4,
        student_codes={
            "生徒A": {"2026-07-21|1": 1, "2026-07-21|3": 1, "2026-07-21|4": 1},
            "生徒B": {"2026-07-21|4": 1},
        },
        teacher_codes={},
        desks={"四谷本部校": 1},
    )
    assert blocked == "OL卓が埋まっています"
    # 上限2なら講師1+生徒1でちょうど入る
    ok = move_problem(
        [online, face],
        online,
        date(2026, 7, 21),
        4,
        student_codes={"生徒A": {"2026-07-21|1": 1, "2026-07-21|3": 1, "2026-07-21|4": 1}},
        teacher_codes={},
        desks={"四谷本部校": 2},
    )
    assert ok == ""


def test_desk_cap_blocks_adding_a_new_online_lesson():
    """新規追加（entries にまだ無いコマ）でも卓上限を超えたら不可。"""
    from koma.adjust import _slot_problem

    held = _lesson(mode="オンライン", teacher="講師A", student="生徒A", period=4)
    newbie = _lesson(mode="オンライン", teacher="講師B", student="生徒B", period=4)
    blocked = _slot_problem(
        [held],
        newbie,
        date(2026, 7, 21),
        4,
        student_codes={
            "生徒A": {"2026-07-21|4": 1},
            "生徒B": {"2026-07-21|4": 1},
        },
        teacher_codes={},
        desks={"四谷本部校": 1},
    )
    assert blocked == "OL卓が埋まっています"


def test_apply_move_rewrites_the_slot_without_checking_daily_caps(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 1, "生徒A", "算数", "対面", "四谷本部校"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 2, "生徒A", "算数", "対面", "四谷本部校"))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    calendar = tmp_path / "カレンダー.html"
    calendar.write_text(
        '<script id="schedule" type="application/json">'
        '{"entries":[{"kind":"常勤個別","teacher":"講師A","student":"生徒A","subject":"算数","mode":"対面","campus":"四谷本部校","date":"2026-07-21","period":2}]}'
        "</script>",
        encoding="utf-8",
    )
    survey = Survey(
        course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6),
        students=[Student("生徒A", 1, (), {})],
        teachers=[Teacher("講師A", "講師", Role.EMPLOYEE, {})],
    )
    survey.students[0].availability = {Slot(date(2026, 7, 21), period): 1 for period in range(1, 9)}
    spec = {
        "kind": "常勤個別",
        "teacher": "講師A",
        "student": "生徒A",
        "subject": "算数",
        "mode": "対面",
        "from": {"date": "2026-07-21", "period": 2},
        "to": {"date": "2026-07-21", "period": 4},
    }
    assert apply_move(path, survey, spec) == ""
    from openpyxl import load_workbook
    import json
    import re

    saved = load_workbook(path).active
    periods = [saved.cell(row, 5).value for row in (2, 3)]
    assert sorted(int(period) for period in periods) == [1, 4]
    payload = json.loads(re.search(r"<script[^>]*id=\"schedule\"[^>]*>(.*?)</script>", calendar.read_text(encoding="utf-8"), re.S).group(1))
    moved = [row for row in payload["entries"] if row["student"] == "生徒A" and row["period"] == 4]
    assert moved


def test_apply_move_holiday_changes_day(tmp_path):
    """公休は授業のない別日へ日付だけ移せる。"""
    from openpyxl import load_workbook

    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("公休", "講師A", date(2026, 7, 21), "火", None, None, None, None, None))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 22), "水", 1, "生徒A", "算数", "対面", "四谷校"))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    calendar = tmp_path / "カレンダー.html"
    calendar.write_text(
        '<script id="schedule" type="application/json">{"entries":[]}</script>',
        encoding="utf-8",
    )
    survey = Survey(
        course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6),
        students=[Student("生徒A", 1, (), {})],
        teachers=[Teacher("講師A", "講師", Role.EMPLOYEE, {})],
    )
    blocked = {
        "kind": "公休",
        "teacher": "講師A",
        "from": {"date": "2026-07-21", "period": 0},
        "to": {"date": "2026-07-22", "period": 0},
    }
    assert "授業" in apply_move(path, survey, blocked)
    ok = {
        "kind": "公休",
        "teacher": "講師A",
        "from": {"date": "2026-07-21", "period": 0},
        "to": {"date": "2026-07-23", "period": 0},
    }
    assert apply_move(path, survey, ok) == ""
    saved = load_workbook(path).active
    assert saved.cell(2, 1).value == "公休"
    moved = saved.cell(2, 3).value
    assert (moved.date() if hasattr(moved, "date") else moved) == date(2026, 7, 23)


def test_apply_move_online_can_remap_campus_next_to_other_campus(tmp_path):
    """OL移動は隣コマの校舎へ寄せて保存できる（御茶ノ水OL→横浜隣など）。"""
    from openpyxl import load_workbook

    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 2, "生徒B", "国語", "オンライン", "横浜校"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 5, "生徒A", "算数", "オンライン", "御茶ノ水校"))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    calendar = tmp_path / "カレンダー.html"
    calendar.write_text(
        '<script id="schedule" type="application/json">{"entries":[]}</script>',
        encoding="utf-8",
    )
    survey = Survey(
        course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6),
        students=[Student("生徒A", 1, (), {}), Student("生徒B", 2, (), {})],
        teachers=[Teacher("講師A", "講師", Role.EMPLOYEE, {})],
    )
    for student in survey.students:
        student.availability = {Slot(date(2026, 7, 21), period): 1 for period in range(1, 9)}
    spec = {
        "kind": "常勤個別",
        "teacher": "講師A",
        "student": "生徒A",
        "subject": "算数",
        "mode": "オンライン",
        "campus": "横浜校",
        "from": {"date": "2026-07-21", "period": 5},
        "to": {"date": "2026-07-21", "period": 3},
    }
    assert apply_move(path, survey, spec) == ""
    saved = load_workbook(path).active
    rows = {
        (saved.cell(row, 6).value, int(saved.cell(row, 5).value)): saved.cell(row, 9).value
        for row in range(2, saved.max_row + 1)
    }
    assert rows[("生徒A", 3)] == "横浜校"
    assert rows[("生徒B", 2)] == "横浜校"


def _survey():
    survey = Survey(
        course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6),
        students=[Student("生徒A", 1, (), {}), Student("生徒B", 2, (), {})],
        teachers=[Teacher("講師A", "講師", Role.EMPLOYEE, {})],
    )
    for student in survey.students:
        student.availability = {Slot(date(2026, 7, 21), period): 1 for period in range(1, 9)}
    return survey


def _spec(student, period, subject="算数"):
    return {
        "kind": "常勤個別",
        "teacher": "講師A",
        "student": student,
        "subject": subject,
        "mode": "対面",
        "from": {"date": "2026-07-21", "period": period},
    }


def test_swap_exchanges_slots_and_blocks_a_closed_destination(tmp_path):
    left = _lesson()
    right = _lesson(student="生徒B", period=4, subject="国語")
    codes = {"生徒A": {"2026-07-21|1": 1, "2026-07-21|4": 1}, "生徒B": {"2026-07-21|1": 1, "2026-07-21|4": 1}}
    assert swap_problem([left, right], left, right, student_codes=codes, teacher_codes={}, desks={}) == ""
    blocked = dict(codes)
    blocked["生徒A"] = {"2026-07-21|1": 1, "2026-07-21|4": 0}
    assert "✕" in swap_problem([left, right], left, right, student_codes=blocked, teacher_codes={}, desks={})
    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 1, "生徒A", "算数", "対面", "四谷本部校"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 4, "生徒B", "国語", "対面", "四谷本部校"))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    assert apply_swap(path, _survey(), {"left": _spec("生徒A", 1), "right": _spec("生徒B", 4, "国語")}) == ""
    from openpyxl import load_workbook

    saved = load_workbook(path).active
    placed = {(saved.cell(row, 6).value, int(saved.cell(row, 5).value)) for row in (2, 3)}
    assert placed == {("生徒A", 4), ("生徒B", 1)}


def test_apply_add_appends_a_lesson_row(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 1, "生徒A", "算数", "対面", "四谷本部校"))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    survey = _survey()
    clash = {
        "kind": "常勤個別",
        "teacher": "講師A",
        "student": "生徒B",
        "subject": "国語",
        "mode": "対面",
        "campus": "四谷本部校",
        "date": "2026-07-21",
        "period": 1,
    }
    assert "重なります" in apply_add(path, survey, clash)
    ok = {
        "kind": "常勤個別",
        "teacher": "講師A",
        "student": "生徒B",
        "subject": "国語",
        "mode": "対面",
        "campus": "四谷本部校",
        "date": "2026-07-21",
        "period": 3,
    }
    assert apply_add(path, survey, ok) == ""
    from openpyxl import load_workbook

    saved = load_workbook(path).active
    assert saved.max_row == 3
    assert saved.cell(3, 6).value == "生徒B"
    assert int(saved.cell(3, 5).value) == 3


def test_apply_change_rewrites_subject_mode_and_campus(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 1, "生徒A", "算数", "対面", "四谷本部校"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 2, "生徒A", "国語", "対面", "四谷本部校"))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    survey = _survey()
    survey.course.online_desk_limits = {"四谷本部校": 1}
    blocked = {
        "kind": "常勤個別",
        "teacher": "講師A",
        "student": "生徒A",
        "subject": "算数",
        "mode": "対面",
        "from": {"date": "2026-07-21", "period": 1},
        "set": {"subject": "算数", "mode": "対面", "campus": "自由が丘校"},
    }
    assert "校舎" in apply_change(path, survey, blocked)
    ok = {
        "kind": "常勤個別",
        "teacher": "講師A",
        "student": "生徒A",
        "subject": "算数",
        "mode": "対面",
        "from": {"date": "2026-07-21", "period": 1},
        "set": {"subject": "英語", "mode": "オンライン", "campus": "四谷本部校"},
    }
    assert apply_change(path, survey, ok) == ""
    from openpyxl import load_workbook

    saved = load_workbook(path).active
    assert saved.cell(2, 7).value == "英語"
    assert saved.cell(2, 8).value == "オンライン"
    assert saved.cell(2, 9).value == "四谷校"


def test_delete_removes_one_individual_lesson(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "講師A", date(2026, 7, 21), "火", 1, "生徒A", "算数", "対面", "四谷本部校"))
    sheet.append(("集団", "講師A", date(2026, 7, 22), "水", 2, "生徒A", "算数", "オンライン", "四谷本部校"))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    group = _spec("生徒A", 2)
    group["kind"] = "集団"
    group["mode"] = "オンライン"
    group["from"] = {"date": "2026-07-22", "period": 2}
    assert apply_delete(path, group) == "このコマは削除できません"
    assert apply_delete(path, _spec("生徒A", 1)) == ""
    from openpyxl import load_workbook

    saved = load_workbook(path).active
    assert saved.max_row == 2
    assert saved.cell(2, 1).value == "集団"
