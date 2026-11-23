from koma.campuses import decide_online_campus, preferred_online_campus
from koma.model import CampusDuty, Role, Teacher


def test_online_campus_single_duty():
    teacher = Teacher(
        "久米 光太郎",
        "久米",
        Role.EMPLOYEE,
        {"吉祥寺校": CampusDuty("吉祥寺校", True)},
    )
    assert decide_online_campus(teacher) == "吉祥寺校"


def test_online_campus_multi_duty_prefers_yotsuya_or_overlap():
    teacher = Teacher(
        "吉岡 英慈",
        "吉岡",
        Role.EMPLOYEE,
        {
            "四谷校": CampusDuty("四谷校", True),
            "横浜校": CampusDuty("横浜校", True),
        },
    )
    assert decide_online_campus(teacher) == "四谷校"
    assert decide_online_campus(teacher, ("横浜校",)) == "横浜校"


def test_preferred_online_campus_follows_face_hint():
    teacher = Teacher(
        "吉岡 英慈",
        "吉岡",
        Role.EMPLOYEE,
        {
            "四谷校": CampusDuty("四谷校", True),
            "横浜校": CampusDuty("横浜校", True),
        },
    )
    assert preferred_online_campus(teacher, ("横浜校", "横浜校", "四谷校")) == "横浜校"
