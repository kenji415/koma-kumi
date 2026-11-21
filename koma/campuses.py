"""校舎の決め方。

対面は、その契約の講師が出向できる校舎と、生徒がチェックした校舎の交差で決める。
交差が1校舎なら、その契約の対面コマはすべてその校舎に置く。
鍵あけ可否（1 と 2）は出向の可否には影響しない。1 は鍵あけ可、2 は出向のみ。
"""

from __future__ import annotations

from koma.model import FaceStatus, Teacher

# 生徒／非常勤アンケートの plcode_* 見出し → 校舎名
PLCODE_TO_CAMPUS = {
    "plcode_1": "代々木校",
    "plcode_2": "自由が丘校",
    "plcode_3": "吉祥寺校",
    "plcode_4": "横浜校",
    "plcode_5": "東京校",
    "plcode_6": "成城学園校",
    "plcode_8": "御茶ノ水校",
    "plcode_14": "四谷本部校",
    "plcode_15": "京都駅前校",
    "plcode_16": "麻布十番校",
}


def campus_columns_from_headers(headers: dict[str, int]) -> list[tuple[str, int]]:
    """見出しから (校舎名, 列番号) を列順で返す。plcode_* も校舎名へ直す。"""
    found: list[tuple[str, int]] = []
    seen: set[str] = set()
    for raw_name, column in sorted(headers.items(), key=lambda item: item[1]):
        key = str(raw_name).strip()
        campus = PLCODE_TO_CAMPUS.get(key)
        if campus is None and key.endswith("校"):
            campus = key
        if campus is None or campus in seen:
            continue
        seen.add(campus)
        found.append((campus, column))
    return found


def decide_face_campus(
    student_campuses: tuple[str, ...] | list[str],
    teacher: Teacher | None,
    *,
    teacher_ambiguous: bool = False,
) -> tuple[FaceStatus, str | None, tuple[str, ...]]:
    if teacher_ambiguous:
        return FaceStatus.TEACHER_AMBIGUOUS, None, ()
    if teacher is None:
        return FaceStatus.TEACHER_UNKNOWN, None, ()
    if not teacher.duties:
        return FaceStatus.CAMPUS_UNSET, None, ()
    student_set = set(student_campuses)
    candidates = tuple(campus for campus in teacher.work_campuses if campus in student_set)
    if len(candidates) == 1:
        return FaceStatus.FIXED, candidates[0], candidates
    if len(candidates) == 0:
        return FaceStatus.NO_OVERLAP, None, candidates
    return FaceStatus.AMBIGUOUS, None, candidates


def decide_online_campus(
    teacher: Teacher | None,
    student_campuses: tuple[str, ...] | list[str] | None = None,
) -> str | None:
    """オンラインでも講師は校舎にいる。

    出向が1校舎ならそこ。複数なら生徒校舎との交差を優先し、
    決まらなければ四谷本部校、それも無ければ先頭の出向校舎。
    """
    if teacher is None or not teacher.duties:
        return None
    campuses = list(teacher.work_campuses)
    if len(campuses) == 1:
        return campuses[0]
    student_set = set(student_campuses or ())
    overlap = [campus for campus in campuses if campus in student_set]
    if len(overlap) == 1:
        return overlap[0]
    if len(overlap) > 1:
        if "四谷本部校" in overlap:
            return "四谷本部校"
        return overlap[0]
    if "四谷本部校" in campuses:
        return "四谷本部校"
    return campuses[0]
