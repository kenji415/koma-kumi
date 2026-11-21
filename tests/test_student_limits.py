from datetime import date

from openpyxl import Workbook

from koma.load_survey import _day_schedule, _load_student_limits, _parse_must_entry, _must_placements
from koma.model import Mode, MustPlacement, Student, WindowRequest


def _student(name: str) -> Student:
    return Student(name=name, source_id=1, campuses=(), availability={})


def test_blank_cells_mean_no_for_flags_and_unlimited_counts():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "連続上限", "1日上限", "校舎移動", "対面OL同日受講", "連コマNG科目", "期限日", "期限の強さ"))
    sheet.append((None, "受験　1", 2, 3, "あり", None, "国語", date(2026, 8, 27), "希望"))
    sheet.append((None, "受験　2", None, None, None, None, None, date(2026, 8, 30), "必須"))
    students = [_student("受験 1"), _student("受験 2")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings)
    first = students[0].limits
    assert first.max_consecutive == 2
    assert first.max_per_day == 3
    assert first.allow_campus_move is True
    assert first.allow_mixed_mode_day is False
    assert first.no_self_consecutive == frozenset({"国語"})
    assert first.deadline == date(2026, 8, 27)
    assert first.deadline_required is False
    second = students[1].limits
    assert second.max_per_day is None
    assert second.allow_campus_move is False
    assert second.allow_mixed_mode_day is False
    assert second.no_self_consecutive == frozenset()
    assert second.deadline_required is True
    assert second.max_gap == 1
    assert warnings == []


def test_default_row_fills_blank_limits_and_keeps_explicit_cells():
    from koma.model import Course, Survey
    from koma.student_attrs import attrs_payload

    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "連続上限", "1日上限", "校舎移動", "対面OL同日受講", "連コマNG科目", "期限日", "期限の強さ"))
    sheet.append((None, "デフォルト", 2, 2, "なし", "なし", None, None, None))
    sheet.append((None, "受験　1", None, 4, "あり", None, "国語", date(2026, 8, 27), "希望"))
    students = [_student("受験 1"), _student("受験 9")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings)
    named = students[0].limits
    assert named.max_consecutive == 2
    assert named.max_per_day == 4
    assert named.allow_campus_move is True
    assert named.allow_mixed_mode_day is False
    assert named.no_self_consecutive == frozenset({"国語"})
    assert named.deadline == date(2026, 8, 27)
    assert named.deadline_required is False
    assert named.consecutive_hard is False
    assert named.daily_hard is True
    other = students[1].limits
    assert other.max_consecutive == 2
    assert other.max_per_day == 2
    assert other.consecutive_hard is False
    assert other.daily_hard is False
    assert other.allow_campus_move is False
    assert other.deadline is None
    assert other.max_gap == 1
    assert not any("アンケートにありません" in warning for warning in warnings)
    assert any(warning.startswith("生徒属性: デフォルト行は連続上限2") for warning in warnings)
    # デフォルト継承の2はフォームには出さない（シート空欄のまま）
    payload = attrs_payload(
        Survey(
            course=Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6),
            students=students,
            teachers=[],
        )
    )
    assert payload["受験 1"]["maxConsecutive"] == ""
    assert payload["受験 1"]["maxPerDay"] == "4"
    assert payload["受験 1"]["campusMove"] == "あり"
    assert payload["受験 1"]["maxGap"] == ""
    assert payload["受験 9"]["maxConsecutive"] == ""
    assert payload["受験 9"]["campusMove"] == ""
    assert payload["受験 9"]["attendance"] == "ほどほど"


def test_later_attribute_row_keeps_blank_cells_from_the_upper_row():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "連続上限", "1日上限", "校舎移動", "対面OL同日受講", "連コマNG科目", "期限日", "期限の強さ"))
    sheet.append((None, "デフォルト", 2, 2, "なし", "なし", None, None, None))
    sheet.append((None, "受験　1", None, 4, "あり", None, "国語", date(2026, 8, 27), "希望"))
    sheet.append((None, "受験　1", 1, None, None, None, None, None, None))
    students = [_student("受験 1")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings)
    limits = students[0].limits
    assert limits.max_consecutive == 1
    assert limits.consecutive_hard is True
    assert limits.max_per_day == 4
    assert limits.daily_hard is True
    assert limits.allow_campus_move is True
    assert limits.no_self_consecutive == frozenset({"国語"})
    assert limits.deadline == date(2026, 8, 27)
    assert any("下の行を優先" in warning for warning in warnings)


def test_gap_blank_is_one_zero_forbids_a_hole_and_six_is_the_max():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "空きコマ上限"))
    sheet.append((None, "デフォルト", None))
    sheet.append((None, "受験　1", 0))
    sheet.append((None, "受験　2", None))
    sheet.append((None, "受験　3", 8))
    students = [_student("受験 1"), _student("受験 2"), _student("受験 3"), _student("受験 4")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings)
    assert students[0].limits.max_gap == 0
    assert students[1].limits.max_gap == 1
    assert students[2].limits.max_gap == 6
    assert students[3].limits.max_gap == 1


def test_must_placements_parse_only_the_filled_fields():
    warnings: list[str] = []
    first = _parse_must_entry("7/29 2限 算数", 2, warnings, 2026)
    assert first == MustPlacement(day=date(2026, 7, 29), period=2, subject="算数")
    second = _parse_must_entry("7/29　2限　算数　吉岡　英慈　対面　四谷本部校", 2, warnings, 2026)
    assert second == MustPlacement(
        day=date(2026, 7, 29),
        period=2,
        subject="算数",
        teacher="吉岡 英慈",
        mode=Mode.FACE,
        campus="四谷本部校",
    )
    third = _parse_must_entry("7/29 2限 算数 吉岡 英慈 OL", 2, warnings, 2026)
    assert third == MustPlacement(
        day=date(2026, 7, 29),
        period=2,
        subject="算数",
        teacher="吉岡 英慈",
        mode=Mode.ONLINE,
    )
    fourth = _parse_must_entry("7/29  算数 対面 四谷本部校", 2, warnings, 2026)
    assert fourth == MustPlacement(
        day=date(2026, 7, 29),
        subject="算数",
        mode=Mode.FACE,
        campus="四谷本部校",
    )
    fifth = _parse_must_entry("8/31 5限", 2, warnings, 2026)
    assert fifth == MustPlacement(day=date(2026, 8, 31), period=5)
    assert warnings == []
    many = _must_placements("7/29 2限 算数,8/31 5限", 3, [], year=2026)
    assert many == (
        MustPlacement(day=date(2026, 7, 29), period=2, subject="算数"),
        MustPlacement(day=date(2026, 8, 31), period=5),
    )


def test_day_schedule_reads_count_as_single_day_window():
    warnings: list[str] = []
    musts, windows = _day_schedule(
        "12/29 2コマ,12/29 2コマ 算数,1/4,12/30 2限",
        2,
        warnings,
        year=2026,
        required=False,
    )
    assert warnings == []
    assert musts == (
        MustPlacement(day=date(2026, 1, 4), required=False),
        MustPlacement(day=date(2026, 12, 30), period=2, required=False),
    )
    assert windows == (
        WindowRequest(
            start=date(2026, 12, 29),
            end=date(2026, 12, 29),
            count=2,
            required=False,
        ),
        WindowRequest(
            start=date(2026, 12, 29),
            end=date(2026, 12, 29),
            count=2,
            required=False,
            subject="算数",
        ),
    )


def test_soft_must_day_count_loads_as_window_request():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "出来れば入れる日程"))
    sheet.append((None, "受験　1", "12/29 2コマ"))
    students = [_student("受験 1")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings, year=2026)
    assert students[0].limits.must_placements == ()
    assert students[0].limits.window_requests == (
        WindowRequest(
            start=date(2026, 12, 29),
            end=date(2026, 12, 29),
            count=2,
            required=False,
        ),
    )


def test_login_sheet_marks_editors_and_passwords():
    from koma.load_survey import _load_logins

    book = Workbook()
    sheet = book.active
    sheet.title = "ログイン"
    sheet.append((None, None, None, None))
    sheet.append(("海田　真凛", "編集", "umida", "matsuura"))
    sheet.append(("清水　栄太", None, "shimizu", None))
    warnings: list[str] = []
    from koma.load_survey import ensure_staff_login

    accounts = ensure_staff_login(_load_logins(sheet, warnings))
    assert [
        (item.name, item.username, item.can_edit, item.password) for item in accounts
    ] == [
        ("海田 真凛", "umida", True, "matsuura"),
        ("清水 栄太", "shimizu", True, "shimizu"),
        ("スタッフ", "staff", False, "staff"),
    ]
    named = [item for item in accounts if item.username != "staff"]
    assert all(item.can_view_all and item.can_save_attrs and item.can_edit for item in named)
    staff = next(item for item in accounts if item.username == "staff")
    assert staff.can_view_all is True
    assert staff.can_save_attrs is True
    assert staff.can_edit is False


def test_roster_loads_manager_role():
    from koma.load_survey import _load_roster
    from koma.model import Role

    book = Workbook()
    sheet = book.active
    sheet.title = "講師属性"
    sheet.append(("講師名", "属性", "四谷本部校"))
    sheet.append(("吉岡　英慈", "管理", 1))
    warnings: list[str] = []
    teachers, _campuses = _load_roster(sheet, warnings)
    assert len(teachers) == 1
    assert teachers[0].name == "吉岡 英慈"
    assert teachers[0].role == Role.MANAGER
    assert warnings == []


def test_teacher_holiday_sheet_loads_regular_weekdays_and_designated_days():
    from koma.load_survey import _load_teacher_holidays
    from koma.model import Course, Role, Teacher

    book = Workbook()
    sheet = book.active
    sheet.title = "講師公休"
    sheet.append((None, "通常公休", "指定公休"))
    sheet.append(("海田　真凛", "木", None))
    sheet.append(("吉野　真治", "火", date(2026, 7, 25)))
    sheet.append(("清水　栄太", "土,日", "7/29,8/1"))
    teachers = [
        Teacher("海田 真凛", "海田", Role.EMPLOYEE, {}),
        Teacher("吉野 真治", "吉野", Role.EMPLOYEE, {}),
        Teacher("清水 栄太", "清水", Role.EMPLOYEE, {}),
    ]
    course = Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6)
    warnings: list[str] = []
    _load_teacher_holidays(sheet, teachers, course, warnings)
    assert teachers[0].regular_holidays == frozenset({3})
    assert teachers[0].designated_holidays == frozenset()
    assert teachers[1].regular_holidays == frozenset({1})
    assert teachers[1].designated_holidays == frozenset({date(2026, 7, 25)})
    assert teachers[2].regular_holidays == frozenset({5, 6})
    assert teachers[2].designated_holidays == frozenset({date(2026, 7, 29), date(2026, 8, 1)})


def test_roster_sheet_loads_holidays_and_part_time_wait_columns():
    from koma.load_survey import _load_teacher_roster_attrs
    from koma.model import Course, Role, Teacher

    book = Workbook()
    sheet = book.active
    sheet.title = "講師属性"
    sheet.append(
        (
            "講師名",
            "属性",
            "四谷本部校",
            "通常公休",
            "指定公休",
            "希望時間帯",
            "待機可能間コマ",
            "合計待機コマ",
        )
    )
    sheet.append(("海田　真凛", "社員", 1, "木", None, "1限,2限", 2, 3))
    sheet.append(("宮下　善紀", "非常勤", 1, "水", None, "2限,3限", 1, 2))
    sheet.append(("清水　栄太", "非常勤", 1, None, None, None, None, 0))
    teachers = [
        Teacher("海田 真凛", "海田", Role.EMPLOYEE, {}),
        Teacher("宮下 善紀", "宮下", Role.PART_TIME, {}),
        Teacher("清水 栄太", "清水", Role.PART_TIME, {}),
    ]
    course = Course("夏期", date(2026, 7, 21), date(2026, 8, 31), 6)
    warnings: list[str] = []
    assert _load_teacher_roster_attrs(sheet, teachers, course, warnings) is True
    assert teachers[0].regular_holidays == frozenset({3})
    assert teachers[0].preferred_periods == frozenset()
    assert teachers[0].max_gap_between is None
    assert teachers[1].regular_holidays == frozenset()
    assert teachers[1].preferred_periods == frozenset({2, 3})
    assert teachers[1].max_gap_between == 1
    assert teachers[1].max_wait_total == 2
    assert teachers[2].max_wait_total == 0
    assert any("非常勤なので公休列を使いません" in warning for warning in warnings)
    assert any("社員・校長なので希望時間帯と待機列を使いません" in warning for warning in warnings)


def test_must_placements_column_loads_onto_the_student():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "必ず入れる日程", "出来れば入れる日程"))
    sheet.append((None, "デフォルト", "なし", "なし"))
    sheet.append((None, "受験　1", "7/29 2限 算数,8/31 5限", "1/4"))
    sheet.append((None, "受験　2", None, None))
    students = [_student("受験 1"), _student("受験 2")]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings, year=2026)
    assert students[0].limits.must_placements == (
        MustPlacement(day=date(2026, 7, 29), period=2, subject="算数", required=True),
        MustPlacement(day=date(2026, 8, 31), period=5, required=True),
        MustPlacement(day=date(2026, 1, 4), required=False),
    )
    assert students[1].limits.must_placements == ()


def test_preferred_weekday_and_period_are_optional_soft_targets():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "希望曜日", "希望時間帯"))
    sheet.append((None, "デフォルト", "なし", "なし"))
    sheet.append((None, "受験　1", "土,日", "1限,2限,3限"))
    sheet.append((None, "受験　2", None, None))
    sheet.append((None, "受験　3", "なし", "午前"))
    sheet.append((None, "受験　4", "月曜日", "8"))
    students = [_student(f"受験 {index}") for index in range(1, 5)]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings)
    assert students[0].limits.preferred_weekdays == frozenset({5, 6})
    assert students[0].limits.preferred_periods == frozenset({1, 2, 3})
    assert students[1].limits.preferred_weekdays == frozenset()
    assert students[1].limits.preferred_periods == frozenset()
    assert students[2].limits.preferred_weekdays == frozenset()
    assert students[2].limits.preferred_periods == frozenset()
    assert students[3].limits.preferred_weekdays == frozenset({0})
    assert students[3].limits.preferred_periods == frozenset({8})
    assert any("希望時間帯「午前」" in warning for warning in warnings)


def test_attendance_blank_is_automatic_and_the_two_words_override_it():
    book = Workbook()
    sheet = book.active
    sheet.append((None, "生徒名", "通塾頻度", "1日上限"))
    sheet.append((None, "デフォルト", None, 3))
    sheet.append((None, "受験　1", "散らす", None))
    sheet.append((None, "受験　2", "固める", 4))
    sheet.append((None, "受験　3", "ほどほど", None))
    sheet.append((None, "受験　4", "まとめ", None))
    students = [_student(f"受験 {index}") for index in range(1, 6)]
    warnings: list[str] = []
    _load_student_limits(sheet, students, warnings)
    assert students[0].limits.attendance == "scatter"
    assert students[1].limits.attendance == "pack"
    assert students[1].limits.max_per_day == 4
    assert students[2].limits.attendance == "auto"
    assert students[3].limits.attendance == "auto"
    assert students[4].limits.attendance == "auto"
    assert any("通塾頻度「まとめ」" in warning for warning in warnings)
