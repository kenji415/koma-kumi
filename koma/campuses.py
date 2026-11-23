"""校舎の決め方。

対面は、その契約の講師が出向できる校舎と、生徒がチェックした校舎の交差で決める。
交差が1校舎ならその校舎。複数なら組版前にスロット数で1校舎へ確定する。
鍵あけ可否（1 と 2）は出向の可否には影響しない。1 は鍵あけ可、2 は出向のみ。
鍵なし校舎での実施は、社員／校長／管理の在籍が別制約で必要。
オンラインは生徒校舎を見ず、講師の出向校舎のどれかで実施する。
"""

from __future__ import annotations

from collections import Counter

from koma.model import FaceStatus, Mode, Role, Slot, Survey, Teacher

# 旧アンケートの plcode_* 見出し → 校舎名（現行は校舎名見出し。互換用）
PLCODE_TO_CAMPUS = {
    "plcode_1": "代々木校",
    "plcode_2": "自由が丘校",
    "plcode_3": "吉祥寺校",
    "plcode_4": "横浜校",
    "plcode_5": "東京校",
    "plcode_6": "成城学園校",
    "plcode_8": "御茶ノ水校",  # 旧フォーム
    "plcode_17": "御茶ノ水校",  # 現行フォーム（plcode_8 の後継）
    "plcode_14": "四谷校",
    "plcode_15": "京都駅前校",
    "plcode_16": "麻布十番校",
}

# 表記ゆれ → 正式名（四谷は「四谷校」に統一）
_CAMPUS_ALIASES = {
    "四谷本部校": "四谷校",
    "四谷校": "四谷校",
}


def normalize_campus(name: str | None) -> str:
    """校舎名の表記ゆれを揃える。空なら空文字。"""
    text = str(name or "").strip()
    if not text:
        return ""
    return _CAMPUS_ALIASES.get(text, text)


def rename_plcode_header_row(headers: list) -> tuple[list, list[tuple[str, str]]]:
    """1行目の plcode_* を校舎名へ置換。返り値は (新見出し, 変更一覧)。

    同じ校舎名が既にある／先に付いた場合は二重列を避けるため、
    後続の plcode は置換せず警告用に変更一覧へ出さない（値はその列のまま残る）。
    """
    used: set[str] = set()
    for raw in headers:
        key = str(raw or "").strip()
        if key.endswith("校"):
            campus = normalize_campus(key)
            if campus:
                used.add(campus)
    new_headers: list = []
    renames: list[tuple[str, str]] = []
    for raw in headers:
        key = str(raw or "").strip()
        campus = PLCODE_TO_CAMPUS.get(key)
        if campus and campus not in used:
            used.add(campus)
            new_headers.append(campus)
            renames.append((key, campus))
            continue
        new_headers.append(raw)
    return new_headers, renames


def campus_columns_from_headers(headers: dict[str, int]) -> list[tuple[str, int]]:
    """見出しから (校舎名, 列番号) を列順で返す。校舎名見出しを優先し、旧 plcode_* も読む。"""
    found: list[tuple[str, int]] = []
    seen: set[str] = set()
    for raw_name, column in sorted(headers.items(), key=lambda item: item[1]):
        key = str(raw_name).strip()
        campus = PLCODE_TO_CAMPUS.get(key)
        if campus is None and key.endswith("校"):
            campus = key
        campus = normalize_campus(campus)
        if not campus or campus in seen:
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
    student_set = {normalize_campus(campus) for campus in student_campuses if campus}
    teacher_campuses = tuple(
        dict.fromkeys(normalize_campus(campus) for campus in teacher.work_campuses if campus)
    )
    candidates = tuple(campus for campus in teacher_campuses if campus in student_set)
    if len(candidates) == 1:
        return FaceStatus.FIXED, candidates[0], candidates
    if len(candidates) == 0:
        return FaceStatus.NO_OVERLAP, None, candidates
    return FaceStatus.AMBIGUOUS, None, candidates


def decide_online_campus(
    teacher: Teacher | None,
    student_campuses: tuple[str, ...] | list[str] | None = None,
) -> str | None:
    """オンライン実施校舎の既定値（単一に落とすとき用）。

    出向が1校舎ならそこ。複数なら対面ヒントや生徒校舎との交差、
    なければ四谷校、それも無ければ先頭の出向校舎。
    組版では複数候補を並列に出す方が望ましい。
    """
    campuses = [normalize_campus(campus) for campus in online_work_campuses(teacher)]
    campuses = [campus for campus in dict.fromkeys(campuses) if campus]
    if not campuses:
        return None
    if len(campuses) == 1:
        return campuses[0]
    student_set = {normalize_campus(campus) for campus in (student_campuses or ()) if campus}
    overlap = [campus for campus in campuses if campus in student_set]
    if len(overlap) == 1:
        return overlap[0]
    if len(overlap) > 1:
        if "四谷校" in overlap:
            return "四谷校"
        return overlap[0]
    if "四谷校" in campuses:
        return "四谷校"
    return campuses[0]


def online_work_campuses(teacher: Teacher | None) -> list[str]:
    """オンラインを置ける講師側の校舎一覧。"""
    if teacher is None or not teacher.duties:
        return []
    return list(
        dict.fromkeys(normalize_campus(campus) for campus in teacher.work_campuses if campus)
    )


def preferred_online_campus(
    teacher: Teacher | None,
    face_campuses: list[str] | tuple[str, ...] = (),
) -> str | None:
    """対面で使う校舎が分かっていれば、そこをOL実施校の先頭候補にする。"""
    campuses = online_work_campuses(teacher)
    if not campuses:
        return None
    if len(campuses) == 1:
        return campuses[0]
    normalized_faces = [normalize_campus(campus) for campus in face_campuses]
    counts = Counter(campus for campus in normalized_faces if campus in campuses)
    if counts:
        return counts.most_common(1)[0][0]
    return decide_online_campus(teacher)


def duty_campus(teacher: Teacher | None, campus: str | None) -> str | None:
    """指定校舎に対応する出向キー（正規化名）。無ければ None。"""
    want = normalize_campus(campus)
    if not want or teacher is None:
        return None
    for name in teacher.duties:
        if normalize_campus(name) == want:
            return want
    return None


def needs_staff_unlock(teacher: Teacher | None, campus: str) -> bool:
    """その校舎で鍵なし出向なら、社員在籍が必要。"""
    if teacher is None or not campus:
        return False
    want = normalize_campus(campus)
    duty = None
    for name, item in teacher.duties.items():
        if normalize_campus(name) == want:
            duty = item
            break
    if duty is None:
        return False
    return not duty.can_unlock


def staff_duty_campuses(survey: Survey) -> set[str]:
    """社員・校長・管理が出向できる校舎。"""
    found: set[str] = set()
    for teacher in survey.teachers:
        if teacher.role not in {Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER}:
            continue
        found.update(normalize_campus(campus) for campus in teacher.work_campuses if campus)
    return found


def _overlap_slot_count(
    student_availability: dict[Slot, int],
    teacher: Teacher,
    *,
    face: bool,
) -> int:
    """生徒と講師の空きが重なる時限数（対面は生徒code=1、OLは1か2）。"""
    if teacher.availability is None:
        # 常勤は全日空きとみなす概算
        teacher_slots = None
    else:
        teacher_slots = {slot for slot, code in teacher.availability.items() if code == 1}
    total = 0
    for slot, code in student_availability.items():
        if face and code != 1:
            continue
        if not face and code not in (1, 2):
            continue
        if teacher_slots is not None and slot not in teacher_slots:
            continue
        total += 1
    return total


def resolve_ambiguous_face_campuses(survey: Survey) -> list[str]:
    """交差が複数の対面契約を、組める見込みと鍵／社員都合で1校舎へ FIXED する。"""
    from dataclasses import replace

    warnings: list[str] = []
    staff_campuses = staff_duty_campuses(survey)
    # すでに FIXED の対面校舎（同一講師の寄せ）
    teacher_fixed: Counter[tuple[str, str]] = Counter()
    for student in survey.students:
        for contract in student.contracts:
            if (
                contract.mode == Mode.FACE
                and contract.face_status == FaceStatus.FIXED
                and contract.campus
                and contract.teacher is not None
            ):
                teacher_fixed[(contract.teacher.name, contract.campus)] += contract.count

    for student in survey.students:
        for index, contract in enumerate(student.contracts):
            if contract.mode != Mode.FACE:
                continue
            if contract.face_status != FaceStatus.AMBIGUOUS:
                continue
            candidates = tuple(contract.campus_candidates or ())
            if len(candidates) < 2 or contract.teacher is None:
                continue
            teacher = contract.teacher
            overlap = _overlap_slot_count(student.availability, teacher, face=True)
            scored: list[tuple[int, int, int, int, int, str]] = []
            for campus in candidates:
                unlock_bonus = 1 if teacher.duties.get(campus) and teacher.duties[campus].can_unlock else 0
                staff_bonus = 1 if campus in staff_campuses else 0
                cluster = teacher_fixed[(teacher.name, campus)]
                # 両方OKなら四谷寄せ（拠点を厚くして移動を減らす）
                hub_bonus = 1 if campus == "四谷校" else 0
                # 空きは候補共通。四谷 → 鍵 → 社員出向 → 同一講師の既存校舎
                scored.append((overlap, hub_bonus, unlock_bonus, staff_bonus, cluster, campus))
            scored.sort(
                key=lambda item: (-item[0], -item[1], -item[2], -item[3], -item[4], item[5])
            )
            chosen = scored[0][5]
            student.contracts[index] = replace(
                contract,
                face_status=FaceStatus.FIXED,
                campus=chosen,
                campus_candidates=candidates,
            )
            teacher_fixed[(teacher.name, chosen)] += contract.count
            warnings.append(
                f"生徒属性: {student.name} の{contract.subject}対面は候補"
                f"{'・'.join(candidates)}のうち {chosen} に確定（四谷寄せ・空き・鍵・社員出向を優先）"
            )
    return warnings
