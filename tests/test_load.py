from datetime import date

from openpyxl import Workbook, load_workbook

from koma.campuses import campus_columns_from_headers, decide_face_campus
from koma.load_survey import _load_online_desks, _match_teacher, load_survey
from koma.model import CampusDuty, FaceStatus, Role, Slot, Teacher


def _workbook(path):
    book = Workbook()
    course = book.active
    course.title = "概要"
    course["B1"] = "講習名"
    course["C1"] = "開始"
    course["D1"] = "終了"
    course["E1"] = "社員公休回数"
    course["B2"] = "夏期講習"
    course["C2"] = date(2026, 7, 21)
    course["D2"] = date(2026, 8, 31)
    course["E2"] = 6

    roster = book.create_sheet("講師属性")
    roster.append(["講師名", "属性", "四谷本部校", "東京校", "横浜校"])
    roster.append(["太田　陽光", "社員", None, 1, None])
    roster.append(["吉野　真治", "校長", 1, None, None])
    roster.append(["宮下　善紀", "非常勤", 2, None, None])
    roster.append(["広瀬　亜依", "非常勤", None, None, 1])
    roster.append(["森　鉄之助", "非常勤", None, None, None])

    teachers = book.create_sheet("非常勤アンケート")
    teacher_header = ["id", "hash", "teacher_name", "email", "四谷本部校", "東京校", "横浜校", "message", "created", "modified", "d_0721_1", "d_0721_2"]
    teachers.append(teacher_header)
    teachers.append([1, "h", "宮下", None, 1, 0, 0, None, None, None, 1, 0])
    teachers.append([2, "h", "森", None, 1, 0, 0, None, None, None, 1, 1])
    teachers.append([3, "h", "広瀬", None, 0, 0, 1, None, None, None, 1, 1])

    students = book.create_sheet("生徒アンケート")
    student_header = [
        "id", "hash", "student_name",
        "四谷本部校", "東京校", "横浜校",
        "sansu_p", "sansu_ol", "sansu_teacher",
        "kokugo_p", "kokugo_ol", "kokugo_teacher",
        "rika_p", "rika_ol", "rika_teacher",
        "shakai_p", "shakai_ol", "shakai_teacher",
        "eigo_p", "eigo_ol", "eigo_teacher",
        "message", "created", "modified",
        "d_0721_1", "d_0721_2",
    ]
    students.append(student_header)
    students.append([
        1, "h", "東京の生徒",
        1, 1, 0,
        2, 1, "太田",
        0, 0, None,
        0, 0, None,
        0, 0, None,
        0, 0, None,
        "", None, None,
        1, 2,
    ])
    students.append([
        2, "h", "四谷の生徒",
        1, 0, 0,
        0, 0, None,
        1, 0, "宮下",
        0, 0, None,
        0, 0, None,
        0, 0, None,
        "", None, None,
        1, 1,
    ])
    students.append([
        3, "h", "森の生徒",
        1, 0, 0,
        0, 0, None,
        4, 0, "森",
        0, 0, None,
        0, 0, None,
        0, 0, None,
        "", None, None,
        1, 1,
    ])
    book.save(path)


def test_face_campus_follows_teacher_assignment(tmp_path):
    path = tmp_path / "survey.xlsx"
    _workbook(path)
    survey = load_survey(path)
    tokyo = next(student for student in survey.students if student.name == "東京の生徒")
    math = [contract for contract in tokyo.contracts if contract.subject == "算数"]
    face = next(contract for contract in math if contract.mode.value == "face")
    online = next(contract for contract in math if contract.mode.value == "online")
    assert face.count == 2
    assert face.campus == "東京校"
    assert face.face_status == FaceStatus.FIXED
    assert face.teacher_name == "太田 陽光"
    assert face.teacher.role == Role.EMPLOYEE
    assert face.teacher.duties["東京校"].can_unlock is True
    assert online.count == 1

    yotsuya = next(student for student in survey.students if student.name == "四谷の生徒")
    kokugo = yotsuya.contracts[0]
    assert kokugo.campus == "四谷本部校"
    assert kokugo.teacher.duties["四谷本部校"].can_unlock is False
    assert kokugo.teacher.availability is not None

    mori = next(student for student in survey.students if student.name == "森の生徒")
    assert mori.contracts[0].face_status == FaceStatus.CAMPUS_UNSET
    assert mori.contracts[0].campus is None
    mori_teacher = next(teacher for teacher in survey.teachers if teacher.family_name == "森")
    assert mori_teacher.survey_campuses == ("四谷本部校",)
    assert mori_teacher.duties == {}


def test_principal_stays_principal(tmp_path):
    path = tmp_path / "survey.xlsx"
    _workbook(path)
    survey = load_survey(path)
    principal = next(teacher for teacher in survey.teachers if teacher.family_name == "吉野")
    assert principal.role == Role.PRINCIPAL
    assert principal.duties["四谷本部校"].can_unlock is True


def test_two_campuses_stay_ambiguous():
    teacher = Teacher(
        name="吉岡　英慈",
        family_name="吉岡",
        role=Role.EMPLOYEE,
        duties={
            "四谷本部校": CampusDuty("四谷本部校", True),
            "横浜校": CampusDuty("横浜校", True),
        },
    )
    status, campus, candidates = decide_face_campus(("四谷本部校", "横浜校"), teacher)
    assert status == FaceStatus.AMBIGUOUS
    assert campus is None
    assert candidates == ("四谷本部校", "横浜校")


def test_group_schedule_matches_title_and_keeps_exact_characters(tmp_path):
    path = tmp_path / "survey.xlsx"
    _workbook(path)
    book = load_workbook(path)
    sheet = book.create_sheet("集団・少人数日程")
    sheet["B1"] = "講師"
    sheet["C1"] = "タイトル"
    sheet["D1"] = "種別"
    sheet["E1"] = "日付"
    sheet["F1"] = "限"
    sheet["B2"] = "宮下　善紀"
    sheet["C2"] = "算数応用➀"
    sheet["D2"] = "集団"
    sheet["E2"] = date(2026, 7, 21)
    sheet["F2"] = 1
    sheet["B3"] = "宮下　善紀"
    sheet["C3"] = "国語基礎➀"
    sheet["D3"] = "少人数"
    sheet["E3"] = date(2026, 7, 21)
    sheet["F3"] = 1
    sheet["B4"] = "宮下　善紀"
    sheet["C4"] = "算数応用②"
    sheet["D4"] = "集団"
    sheet["E4"] = "8/93"
    sheet["F4"] = 2
    enrolled = book.create_sheet("集団・少人数受講者")
    enrolled["A1"] = "生徒名"
    enrolled["B1"] = "タイトル"
    enrolled["A2"] = "四谷の生徒"
    enrolled["B2"] = "算数応用➀, 国語基礎➀"
    enrolled["A3"] = "四谷の生徒"
    enrolled["B3"] = "算数応用①"
    book.save(path)
    survey = load_survey(path)
    assert len(survey.group_sessions) == 2
    math = next(session for session in survey.group_sessions if session.title == "算数応用➀")
    assert math.teacher_name == "宮下 善紀"
    assert math.kind == "集団"
    assert math.subject == "算数"
    assert math.slot == Slot(date(2026, 7, 21), 1)
    assert math.students == ("四谷の生徒",)
    kokugo = next(session for session in survey.group_sessions if session.title == "国語基礎➀")
    assert kokugo.students == ("四谷の生徒",)
    assert any("8/93" in warning for warning in survey.warnings)
    # ① と ➀ は同じタイトルとして突合する
    assert not any("算数応用①" in warning and "日程にない" in warning for warning in survey.warnings)
    assert any("重なっています" in warning for warning in survey.warnings)


def test_normalize_group_title_unifies_circled_digits():
    from koma.load_survey import normalize_group_title

    assert normalize_group_title("6年国語　記述①") == normalize_group_title("6年国語 記述➀")
    assert normalize_group_title("5年国語④") == normalize_group_title("5年国語➃")


def test_later_survey_row_replaces_the_same_student(tmp_path):
    path = tmp_path / "survey.xlsx"
    _workbook(path)
    book = load_workbook(path)
    sheet = book["生徒アンケート"]
    sheet.append([
        4, "person-a", "再送信の生徒",
        1, 0, 0,
        2, 0, "宮下",
        0, 0, None,
        0, 0, None,
        0, 0, None,
        0, 0, None,
        "", None, None,
        1, 1,
    ])
    sheet.append([
        5, "person-a", "再送信の生徒",
        1, 0, 0,
        9, 0, "宮下",
        0, 0, None,
        0, 0, None,
        0, 0, None,
        0, 0, None,
        "日程を更新", None, None,
        0, 1,
    ])
    book.save(path)
    survey = load_survey(path)
    matched = [student for student in survey.students if student.name == "再送信の生徒"]
    assert len(matched) == 1
    student = matched[0]
    assert student.source_id == 5
    assert student.contracts[0].count == 9
    assert student.availability[Slot(date(2026, 7, 21), 1)] == 0
    assert any("最終行 id5" in warning for warning in survey.warnings)


def test_survey_name_uses_roster_full_name():
    ota = Teacher(name="太田 陽光", family_name="太田", role=Role.EMPLOYEE, duties={})
    miyauchi = Teacher(name="宮内 善紀", family_name="宮内", role=Role.PART_TIME, duties={})
    okazaki = Teacher(name="岡崎 一", family_name="岡崎", role=Role.PART_TIME, duties={})
    teachers = [ota, miyauchi, okazaki]
    matched, ambiguous = _match_teacher("太田先生", teachers)
    assert ambiguous is False
    assert matched is ota
    matched, ambiguous = _match_teacher("宮内講師", teachers)
    assert matched is miyauchi
    matched, ambiguous = _match_teacher("岡﨑", teachers)
    assert matched is okazaki
    kaida = Teacher(name="海田 真凛", family_name="海田", role=Role.EMPLOYEE, duties={})
    matched, ambiguous = _match_teacher("海田　真凜", [kaida])
    assert ambiguous is False
    assert matched is kaida
    matched, ambiguous = _match_teacher("松浦、山崎先生、東先生", teachers)
    assert matched is None
    assert ambiguous is True


def test_online_desk_limits_follow_the_header():
    book = Workbook()
    sheet = book.active
    sheet["B4"] = "校舎OL卓数"
    sheet["B5"] = "四谷本部校"
    sheet["C5"] = "京都駅前校"
    sheet["B6"] = 10
    sheet["C6"] = 2
    assert _load_online_desks(sheet) == {"四谷本部校": 10, "京都駅前校": 2}
    assert _load_online_desks(Workbook().active) == {}


def test_plcode_headers_map_to_campus_names():
    headers = {
        "plcode_1": 5,
        "plcode_2": 6,
        "plcode_8": 11,
        "plcode_14": 12,
        "plcode_15": 13,
        "plcode_16": 14,
    }
    assert campus_columns_from_headers(headers) == [
        ("代々木校", 5),
        ("自由が丘校", 6),
        ("御茶ノ水校", 11),
        ("四谷本部校", 12),
        ("京都駅前校", 13),
        ("麻布十番校", 14),
    ]
