from datetime import date

from koma.campuses import needs_staff_unlock, resolve_ambiguous_face_campuses
from koma.model import (
    CampusDuty,
    Contract,
    Course,
    FaceStatus,
    Mode,
    Role,
    Slot,
    Student,
    Survey,
    Teacher,
)
from koma.ng_pairs import (
    UNLOCK_MESSAGE,
    employee_presence,
    expand_employee_presence,
    expanded_presence,
    unlock_problem,
)
from koma.solve import expand_lessons, lesson_choice_key


def _course() -> Course:
    return Course("夏期", date(2026, 7, 21), date(2026, 7, 22), 0)


def test_needs_staff_unlock_only_when_duty_forbids_key():
    teacher = Teacher(
        "非常勤A",
        "非常勤",
        Role.PART_TIME,
        {
            "横浜校": CampusDuty("横浜校", False),
            "四谷本部校": CampusDuty("四谷本部校", True),
        },
    )
    assert needs_staff_unlock(teacher, "横浜校") is True
    assert needs_staff_unlock(teacher, "四谷本部校") is False
    assert needs_staff_unlock(teacher, "代々木校") is False


def test_employee_presence_expands_to_six():
    assert expand_employee_presence({1}) == {1, 2, 3, 4, 5, 6}
    assert expand_employee_presence({7, 8}) == {3, 4, 5, 6, 7, 8}
    assert employee_presence(set(), work_day=True) == {3, 4, 5, 6, 7, 8}
    assert employee_presence(set(), work_day=False) == set()
    assert expanded_presence({2, 5}) == {2, 3, 4, 5}


def test_resolve_ambiguous_picks_unlockable_or_staff_campus():
    staff = Teacher(
        "社員B",
        "社員",
        Role.EMPLOYEE,
        {"横浜校": CampusDuty("横浜校", True)},
    )
    pt = Teacher(
        "非常勤A",
        "非常勤",
        Role.PART_TIME,
        {
            "代々木校": CampusDuty("代々木校", False),
            "横浜校": CampusDuty("横浜校", False),
        },
        availability={Slot(date(2026, 7, 21), 1): 1},
    )
    student = Student(
        "受験1",
        1,
        ("代々木校", "横浜校"),
        {Slot(date(2026, 7, 21), 1): 1},
        contracts=[
            Contract(
                "受験1",
                "算数",
                "非常勤A",
                Mode.FACE,
                2,
                pt,
                FaceStatus.AMBIGUOUS,
                None,
                ("代々木校", "横浜校"),
            )
        ],
    )
    survey = Survey(course=_course(), students=[student], teachers=[staff, pt])
    notes = resolve_ambiguous_face_campuses(survey)
    assert student.contracts[0].face_status == FaceStatus.FIXED
    assert student.contracts[0].campus == "横浜校"
    assert any("横浜校" in note for note in notes)


def test_resolve_ambiguous_prefers_yotsuya_when_both_ok():
    teacher = Teacher(
        "吉野 真治",
        "吉野",
        Role.EMPLOYEE,
        {
            "四谷校": CampusDuty("四谷校", True),
            "御茶ノ水校": CampusDuty("御茶ノ水校", True),
        },
        availability={Slot(date(2026, 7, 21), 1): 1},
    )
    student = Student(
        "受験1",
        1,
        ("四谷校", "御茶ノ水校"),
        {Slot(date(2026, 7, 21), 1): 1},
        contracts=[
            Contract(
                "受験1",
                "社会",
                "吉野 真治",
                Mode.FACE,
                2,
                teacher,
                FaceStatus.AMBIGUOUS,
                None,
                ("四谷校", "御茶ノ水校"),
            )
        ],
    )
    survey = Survey(course=_course(), students=[student], teachers=[teacher])
    resolve_ambiguous_face_campuses(survey)
    assert student.contracts[0].campus == "四谷校"


def test_expand_online_offers_all_work_campuses_without_student_filter():
    teacher = Teacher(
        "吉岡",
        "吉岡",
        Role.EMPLOYEE,
        {
            "四谷本部校": CampusDuty("四谷本部校", True),
            "横浜校": CampusDuty("横浜校", True),
        },
    )
    contract = Contract(
        "受験1",
        "算数",
        "吉岡",
        Mode.ONLINE,
        1,
        teacher,
        FaceStatus.FIXED,
        None,
    )
    lessons = expand_lessons([contract], allow_online_campus_choice=True)
    campuses = {lesson.campus for lesson in lessons}
    assert campuses == {"四谷校", "横浜校"}
    assert len({lesson_choice_key(lesson.id) for lesson in lessons}) == 1


def test_unlock_problem_blocks_keyless_without_staff():
    pt = Teacher(
        "非常勤A",
        "非常勤",
        Role.PART_TIME,
        {"横浜校": CampusDuty("横浜校", False)},
    )
    lesson = {
        "teacher": "非常勤A",
        "student": "受験1",
        "mode": "対面",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 2,
    }
    day = date(2026, 7, 21)
    assert (
        unlock_problem([lesson], lesson, day, 2, {"社員B"}, teachers={"非常勤A": pt})
        == UNLOCK_MESSAGE
    )
    staff_face = {
        "teacher": "社員B",
        "student": "別生徒",
        "mode": "対面",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 2,
    }
    assert (
        unlock_problem(
            [lesson, staff_face],
            lesson,
            day,
            2,
            {"社員B"},
            teachers={"非常勤A": pt},
        )
        == ""
    )


def test_unlock_problem_employee_single_lesson_covers_six():
    """社員が1限だけでも最低6コマ在籍 → 3限OK、7限は不可。"""
    pt = Teacher(
        "非常勤A",
        "非常勤",
        Role.PART_TIME,
        {"横浜校": CampusDuty("横浜校", False)},
    )
    lesson = {
        "teacher": "非常勤A",
        "student": "受験1",
        "mode": "オンライン",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 3,
    }
    staff_face = {
        "teacher": "社員B",
        "student": "別生徒",
        "mode": "対面",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 1,
    }
    day = date(2026, 7, 21)
    teachers = {"非常勤A": pt}
    assert (
        unlock_problem([lesson, staff_face], lesson, day, 3, {"社員B"}, teachers=teachers)
        == ""
    )
    lesson7 = dict(lesson)
    lesson7["period"] = 7
    assert (
        unlock_problem([lesson7, staff_face], lesson7, day, 7, {"社員B"}, teachers=teachers)
        == UNLOCK_MESSAGE
    )


def test_unlock_problem_employee_work_day_default_three_to_eight():
    """社員にコマが無くても出勤日なら3〜8在籍。"""
    pt = Teacher(
        "非常勤A",
        "非常勤",
        Role.PART_TIME,
        {"横浜校": CampusDuty("横浜校", False)},
    )
    lesson = {
        "teacher": "非常勤A",
        "student": "受験1",
        "mode": "対面",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 5,
    }
    day = date(2026, 7, 21)
    teachers = {"非常勤A": pt}
    assert unlock_problem([lesson], lesson, day, 5, {"社員B"}, teachers=teachers) == ""
    # 公休なら不可
    holiday = {"kind": "公休", "teacher": "社員B", "date": "2026-07-21"}
    assert (
        unlock_problem([lesson, holiday], lesson, day, 5, {"社員B"}, teachers=teachers)
        == UNLOCK_MESSAGE
    )


def test_unlock_problem_allows_unlock_part_time_span():
    """鍵あけ可の非常勤はコマ〜コマのあいだだけ在籍。"""
    keyless = Teacher(
        "非常勤A",
        "非常勤",
        Role.PART_TIME,
        {"横浜校": CampusDuty("横浜校", False)},
    )
    unlock_pt = Teacher(
        "鍵ありB",
        "鍵あり",
        Role.PART_TIME,
        {"横浜校": CampusDuty("横浜校", True)},
    )
    lesson = {
        "teacher": "非常勤A",
        "student": "受験1",
        "mode": "対面",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 3,
    }
    left = {
        "teacher": "鍵ありB",
        "student": "別1",
        "mode": "対面",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 2,
    }
    right = {
        "teacher": "鍵ありB",
        "student": "別2",
        "mode": "対面",
        "campus": "横浜校",
        "date": "2026-07-21",
        "period": 5,
    }
    day = date(2026, 7, 21)
    teachers = {"非常勤A": keyless, "鍵ありB": unlock_pt}
    assert (
        unlock_problem([lesson, left, right], lesson, day, 3, set(), teachers=teachers)
        == ""
    )
    # 幅の外は不可
    outside = dict(lesson)
    outside["period"] = 6
    assert (
        unlock_problem([outside, left, right], outside, day, 6, set(), teachers=teachers)
        == UNLOCK_MESSAGE
    )
