from datetime import date

from openpyxl import Workbook

from koma.load_survey import _load_ng_pairs, normalize_gender
from koma.model import Lesson, Mode, Placement, Role, Slot, Student, Teacher
from koma.ng_pairs import (
    GENDER_ALONE_MESSAGE,
    NgRules,
    alone_problem,
    expanded_presence,
    gender_needs_chaperone,
    has_chaperone,
    meet_problem,
)
from koma.solve import solve


def test_load_ng_pairs_reads_alone_and_meet_columns():
    book = Workbook()
    sheet = book.active
    sheet.title = "NG組合せ"
    sheet.append((None, "講師", "生徒", "項目", None, "生徒", "生徒", "項目"))
    sheet.append((None, "合田　結衣子", "加藤　悠乃", "二人きり対面NG", None, "三角　皓人", "江崎　華怜", "顔合わせNG"))
    teachers = [Teacher("合田 結衣子", "合田", Role.PART_TIME, {})]
    students = [
        Student("加藤 悠乃", 1, (), {}),
        Student("三角 皓人", 2, (), {}),
        Student("江崎 華怜", 3, (), {}),
    ]
    warnings: list[str] = []
    rules = _load_ng_pairs(sheet, teachers, students, warnings)
    assert ("合田 結衣子", "加藤 悠乃") in rules.alone_pairs
    assert frozenset({"三角 皓人", "江崎 華怜"}) in rules.meet_pairs


def test_meet_pair_blocks_same_campus_period_face():
    day = date(2026, 7, 21)
    left = Lesson("a", "三角 皓人", "講師A", "算数", Mode.FACE, "四谷本部校")
    right = Lesson("b", "江崎 華怜", "講師B", "国語", Mode.FACE, "四谷本部校")
    result = solve(
        [left, right],
        {left.id: [Slot(day, 2)], right.id: [Slot(day, 2)]},
        ng=NgRules(meet_pairs=frozenset({frozenset({"三角 皓人", "江崎 華怜"})})),
        gap_weight=0,
    )
    assert result.placed_count == 1


def test_alone_pair_needs_another_face_teacher():
    day = date(2026, 7, 21)
    alone = Lesson("a", "加藤 悠乃", "合田 結衣子", "算数", Mode.FACE, "四谷本部校")
    other = Lesson("b", "別生徒", "他講師", "国語", Mode.FACE, "四谷本部校")
    rules = NgRules(alone_pairs=frozenset({("合田 結衣子", "加藤 悠乃")}))
    alone_entry = {
        "kind": "非常勤個別",
        "teacher": "合田 結衣子",
        "student": "加藤 悠乃",
        "mode": "対面",
        "campus": "四谷本部校",
        "date": day.isoformat(),
        "period": 2,
    }
    assert alone_problem([alone_entry], alone_entry, day, 2, rules, set()) != ""
    ok = solve(
        [alone],
        {alone.id: [Slot(day, 2)]},
        fixed=[Placement(other, Slot(day, 2))],
        ng=rules,
        gap_weight=0,
    )
    assert ok.placed_count == 1


def test_employee_presence_covers_gap_periods():
    assert expanded_presence({2, 5}) == {2, 3, 4, 5}
    entries = [
        {
            "kind": "常勤個別",
            "teacher": "社員A",
            "student": "生徒X",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": "2026-07-21",
            "period": 2,
        },
        {
            "kind": "常勤個別",
            "teacher": "社員A",
            "student": "生徒Y",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": "2026-07-21",
            "period": 5,
        },
        {
            "kind": "非常勤個別",
            "teacher": "合田 結衣子",
            "student": "加藤 悠乃",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": "2026-07-21",
            "period": 3,
        },
    ]
    lesson = entries[2]
    assert (
        alone_problem(
            entries,
            lesson,
            date(2026, 7, 21),
            3,
            NgRules(alone_pairs=frozenset({("合田 結衣子", "加藤 悠乃")})),
            {"社員A"},
        )
        == ""
    )
    assert has_chaperone(
        entries,
        teacher="合田 結衣子",
        campus="四谷本部校",
        day=date(2026, 7, 21),
        period=3,
        employees={"社員A"},
    )


def test_meet_problem_message():
    entries = [
        {
            "kind": "非常勤個別",
            "teacher": "A",
            "student": "三角 皓人",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": "2026-07-21",
            "period": 2,
        },
        {
            "kind": "非常勤個別",
            "teacher": "B",
            "student": "江崎 華怜",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": "2026-07-21",
            "period": 2,
        },
    ]
    reason = meet_problem(
        entries,
        entries[0],
        date(2026, 7, 21),
        2,
        NgRules(meet_pairs=frozenset({frozenset({"三角 皓人", "江崎 華怜"})})),
    )
    assert "顔合わせNG" in reason


def test_normalize_gender():
    assert normalize_gender("男性") == "男"
    assert normalize_gender("女") == "女"
    assert normalize_gender("おとこ") == "男"
    assert normalize_gender("") == ""


def test_gender_needs_chaperone_only_part_time_male_with_female_student():
    male_pt = Teacher("非常勤男", "非常勤", Role.PART_TIME, {}, gender="男")
    female_pt = Teacher("非常勤女", "非常勤", Role.PART_TIME, {}, gender="女")
    male_emp = Teacher("社員男", "社員", Role.EMPLOYEE, {}, gender="男")
    girl = Student("女生徒", 1, (), {}, gender="女")
    boy = Student("男生徒", 2, (), {}, gender="男")
    assert gender_needs_chaperone(male_pt, girl) is True
    assert gender_needs_chaperone(male_pt, boy) is False
    assert gender_needs_chaperone(female_pt, girl) is False
    assert gender_needs_chaperone(male_emp, girl) is False
    assert gender_needs_chaperone(male_pt, Student("未記入", 3, (), {})) is False


def test_gender_alone_problem_blocks_without_chaperone_allows_with_peer():
    day = date(2026, 7, 21)
    teachers = {
        "非常勤男": Teacher("非常勤男", "非常勤", Role.PART_TIME, {}, gender="男"),
        "他非常勤": Teacher("他非常勤", "他", Role.PART_TIME, {}, gender="女"),
    }
    students = {"女生徒": Student("女生徒", 1, (), {}, gender="女")}
    alone = {
        "kind": "非常勤個別",
        "teacher": "非常勤男",
        "student": "女生徒",
        "mode": "対面",
        "campus": "四谷本部校",
        "date": day.isoformat(),
        "period": 2,
    }
    assert (
        alone_problem([alone], alone, day, 2, NgRules(), set(), teachers=teachers, students=students)
        == GENDER_ALONE_MESSAGE
    )
    online = dict(alone)
    online["mode"] = "オンライン"
    assert alone_problem([online], online, day, 2, NgRules(), set(), teachers=teachers, students=students) == ""
    peer = {
        "kind": "非常勤個別",
        "teacher": "他非常勤",
        "student": "別生徒",
        "mode": "対面",
        "campus": "四谷本部校",
        "date": day.isoformat(),
        "period": 2,
    }
    assert (
        alone_problem(
            [alone, peer], alone, day, 2, NgRules(), set(), teachers=teachers, students=students
        )
        == ""
    )


def test_gender_alone_employee_presence_covers_and_staff_male_unrestricted():
    day = date(2026, 7, 21)
    teachers = {
        "非常勤男": Teacher("非常勤男", "非常勤", Role.PART_TIME, {}, gender="男"),
        "社員A": Teacher("社員A", "社員", Role.EMPLOYEE, {}, gender="男"),
    }
    students = {"女生徒": Student("女生徒", 1, (), {}, gender="女")}
    entries = [
        {
            "kind": "常勤個別",
            "teacher": "社員A",
            "student": "別生徒",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": day.isoformat(),
            "period": 2,
        },
        {
            "kind": "常勤個別",
            "teacher": "社員A",
            "student": "別生徒2",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": day.isoformat(),
            "period": 5,
        },
        {
            "kind": "非常勤個別",
            "teacher": "非常勤男",
            "student": "女生徒",
            "mode": "対面",
            "campus": "四谷本部校",
            "date": day.isoformat(),
            "period": 3,
        },
    ]
    assert (
        alone_problem(
            entries,
            entries[2],
            day,
            3,
            NgRules(),
            {"社員A"},
            teachers=teachers,
            students=students,
        )
        == ""
    )
    staff_lesson = Lesson("s", "女生徒", "社員A", "算数", Mode.FACE, "四谷本部校")
    alone_lesson = Lesson("a", "女生徒", "非常勤男", "算数", Mode.FACE, "四谷本部校")
    staff_ok = solve(
        [staff_lesson],
        {staff_lesson.id: [Slot(day, 2)]},
        teachers=teachers,
        students=students,
        gap_weight=0,
    )
    assert staff_ok.placed_count == 1
    peer = Lesson("b", "別生徒", "他非常勤", "国語", Mode.FACE, "四谷本部校")
    teachers["他非常勤"] = Teacher("他非常勤", "他", Role.PART_TIME, {}, gender="女")
    ok = solve(
        [alone_lesson],
        {alone_lesson.id: [Slot(day, 2)]},
        fixed=[Placement(peer, Slot(day, 2))],
        teachers=teachers,
        students=students,
        gap_weight=0,
    )
    assert ok.placed_count == 1
