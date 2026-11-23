"""生徒属性「現状の担当講師」を読み、契約の講師・校舎を補う。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from koma.campuses import decide_face_campus
from koma.model import Contract, FaceStatus, Mode, Student, Teacher

_SUBJECT_NAMES = ("算数", "国語", "理科", "社会", "英語")
_SUBJECT_SPLIT = re.compile(rf"({'|'.join(_SUBJECT_NAMES)})\s*[:：]")
_MODE_TOKEN = {
    "対面": Mode.FACE,
    "OL": Mode.ONLINE,
    "ＯＬ": Mode.ONLINE,
    "オンライン": Mode.ONLINE,
    "ｵﾝﾗｲﾝ": Mode.ONLINE,
}


@dataclass(frozen=True)
class CurrentTeacherAssign:
    subject: str
    teacher_name: str
    mode: Mode | None = None
    campus: str | None = None


@dataclass(frozen=True)
class TeacherIssue:
    student: str
    subject: str
    detail: str


def parse_current_teachers(value) -> dict[str, list[CurrentTeacherAssign]]:
    """算数:千葉　誠 対面 四谷校　国語:太田　陽光 対面 麻布十番校 → 科目ごとの担当。"""
    from koma.load_survey import normalize_name

    text = str(value or "").strip()
    if not text:
        return {}
    matches = list(_SUBJECT_SPLIT.finditer(text))
    if not matches:
        return {}
    found: dict[str, list[CurrentTeacherAssign]] = {}
    for index, match in enumerate(matches):
        subject = match.group(1)
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[start:end].strip(" \t\u3000,，、")
        if not body:
            continue
        # 算数:… 算数:… のように同一科目が複数回あってもマージする
        found.setdefault(subject, []).extend(_parse_assign_body(subject, body, normalize_name))
    return found


def _parse_assign_body(subject: str, body: str, normalize_name) -> list[CurrentTeacherAssign]:
    text = body.replace("，", ",").replace("、", ",")
    for token in sorted(_MODE_TOKEN, key=len, reverse=True):
        text = text.replace(token, f" {token} ")
    text = text.replace(",", " ")
    tokens = [part for part in re.split(r"[\s\u3000]+", text) if part]
    items: list[CurrentTeacherAssign] = []
    index = 0
    while index < len(tokens):
        if tokens[index] in _SUBJECT_NAMES:
            break
        name_parts: list[str] = []
        while (
            index < len(tokens)
            and tokens[index] not in _MODE_TOKEN
            and not tokens[index].endswith("校")
            and tokens[index] not in _SUBJECT_NAMES
        ):
            name_parts.append(tokens[index])
            index += 1
        if not name_parts:
            index += 1
            continue
        mode = None
        if index < len(tokens) and tokens[index] in _MODE_TOKEN:
            mode = _MODE_TOKEN[tokens[index]]
            index += 1
        campus = None
        if index < len(tokens) and tokens[index].endswith("校"):
            from koma.campuses import normalize_campus

            campus = normalize_campus(tokens[index]) or None
            index += 1
        teacher_name = normalize_name(" ".join(name_parts))
        if not teacher_name or teacher_name in {"講師", "先生"}:
            continue
        items.append(
            CurrentTeacherAssign(
                subject=subject,
                teacher_name=teacher_name,
                mode=mode,
                campus=campus,
            )
        )
    return items


def _bind_face_campus(
    student: Student,
    assign: CurrentTeacherAssign,
    teacher: Teacher | None,
    *,
    ambiguous: bool,
) -> tuple[FaceStatus, str | None, tuple[str, ...]]:
    from koma.campuses import duty_campus, normalize_campus

    status, campus, candidates = decide_face_campus(
        student.campuses,
        teacher,
        teacher_ambiguous=ambiguous,
    )
    if teacher is None and not ambiguous:
        status = FaceStatus.TEACHER_UNKNOWN
    preferred = duty_campus(teacher, assign.campus)
    if preferred:
        student_set = {normalize_campus(item) for item in student.campuses if item}
        if not student_set or preferred in student_set:
            return FaceStatus.FIXED, preferred, (preferred,)
    return status, campus, candidates


def _resolve_assign_row(
    assign: CurrentTeacherAssign,
    teachers: list[Teacher],
    warnings: list[str],
    *,
    row: int,
) -> tuple[CurrentTeacherAssign, Teacher | None, bool] | None:
    from koma.load_survey import _match_teacher

    teacher, ambiguous = _match_teacher(assign.teacher_name, teachers)
    if ambiguous:
        warnings.append(
            f"生徒属性 {row}行: 現状の担当「{assign.teacher_name}」は名簿の一人に決められません"
        )
        return None
    if teacher is None:
        warnings.append(
            f"生徒属性 {row}行: 現状の担当「{assign.teacher_name}」は講師属性にありません"
        )
    return assign, teacher, ambiguous


def _match_resolved_assign(
    contract: Contract,
    resolved: list[tuple[CurrentTeacherAssign, Teacher | None, bool]],
) -> tuple[CurrentTeacherAssign, Teacher | None, bool] | None:
    from koma.load_survey import _teacher_lookup_name

    label = contract.teacher.name if contract.teacher is not None else contract.teacher_name
    mode_hits: list[tuple[CurrentTeacherAssign, Teacher | None, bool]] = []
    name_hits: list[tuple[CurrentTeacherAssign, Teacher | None, bool]] = []
    for assign, teacher, ambiguous in resolved:
        name = teacher.name if teacher is not None else _teacher_lookup_name(assign.teacher_name)
        if not teacher_name_allowed(label, (name,)):
            continue
        name_hits.append((assign, teacher, ambiguous))
        if assign.mode is None or assign.mode == contract.mode:
            mode_hits.append((assign, teacher, ambiguous))
    if mode_hits:
        return mode_hits[0]
    if name_hits:
        return name_hits[0]
    return None


def apply_current_teachers(
    student: Student,
    by_subject: dict[str, list[CurrentTeacherAssign]],
    teachers: list[Teacher],
    warnings: list[str],
    *,
    row: int,
) -> None:
    """現状の担当講師を正として講師・対面校舎を結ぶ。

    1人ならその科目の希望をその講師へ寄せる。
    2人以上（算数:A講師 対面 四谷校　B講師 対面 お茶の水校）なら、
    アンケート側の講師名に合う担当へ校舎を結び、コマ数の按分は複数担当列で書く。
    """
    from koma.load_survey import _teacher_lookup_name

    for subject, assigns in by_subject.items():
        contracts = [contract for contract in student.contracts if contract.subject == subject]
        if not contracts or not assigns:
            continue
        resolved: list[tuple[CurrentTeacherAssign, Teacher | None, bool]] = []
        for assign in assigns:
            row_hit = _resolve_assign_row(assign, teachers, warnings, row=row)
            if row_hit is not None:
                resolved.append(row_hit)
        if not resolved:
            continue
        names = list(
            dict.fromkeys(
                (teacher.name if teacher is not None else _teacher_lookup_name(assign.teacher_name))
                for assign, teacher, _ambiguous in resolved
            )
        )
        new_contracts: list[Contract] = []
        if len(names) == 1:
            assign, teacher, ambiguous = resolved[0]
            teacher_name = (
                teacher.name if teacher is not None else _teacher_lookup_name(assign.teacher_name)
            )
            status, campus, candidates = _bind_face_campus(
                student, assign, teacher, ambiguous=ambiguous
            )
            for contract in student.contracts:
                if contract.subject != subject:
                    new_contracts.append(contract)
                    continue
                # 科目担当が1人で OL と書いてあれば、アンケートが対面でもOLに寄せる
                mode = assign.mode if assign.mode == Mode.ONLINE else contract.mode
                new_contracts.append(
                    Contract(
                        student_name=contract.student_name,
                        subject=contract.subject,
                        teacher_name=teacher_name,
                        mode=mode,
                        count=contract.count,
                        teacher=teacher,
                        face_status=status if mode == Mode.FACE else contract.face_status,
                        campus=campus if mode == Mode.FACE else contract.campus,
                        campus_candidates=candidates if mode == Mode.FACE else contract.campus_candidates,
                    )
                )
        else:
            for contract in student.contracts:
                if contract.subject != subject:
                    new_contracts.append(contract)
                    continue
                matched = _match_resolved_assign(contract, resolved)
                if matched is None:
                    new_contracts.append(contract)
                    continue
                assign, teacher, ambiguous = matched
                teacher_name = (
                    teacher.name if teacher is not None else _teacher_lookup_name(assign.teacher_name)
                )
                status, campus, candidates = _bind_face_campus(
                    student, assign, teacher, ambiguous=ambiguous
                )
                new_contracts.append(
                    Contract(
                        student_name=contract.student_name,
                        subject=contract.subject,
                        teacher_name=teacher_name,
                        mode=contract.mode,
                        count=contract.count,
                        teacher=teacher,
                        face_status=status if contract.mode == Mode.FACE else contract.face_status,
                        campus=campus if contract.mode == Mode.FACE else contract.campus,
                        campus_candidates=candidates
                        if contract.mode == Mode.FACE
                        else contract.campus_candidates,
                    )
                )
        student.contracts = new_contracts


def teacher_issues(students: list[Student]) -> list[TeacherIssue]:
    """組む前に直したい担当まわり。"""
    issues: list[TeacherIssue] = []
    for student in students:
        by_subject: dict[str, list[Contract]] = {}
        for contract in student.contracts:
            by_subject.setdefault(contract.subject, []).append(contract)
        for subject, contracts in by_subject.items():
            teachers = {
                (contract.teacher.name if contract.teacher is not None else contract.teacher_name)
                for contract in contracts
            }
            teachers.discard("")
            face = [contract for contract in contracts if contract.mode == Mode.FACE]
            if any(contract.teacher is None for contract in contracts):
                raw = " / ".join(sorted(teachers)) or "（空欄）"
                issues.append(
                    TeacherIssue(
                        student.name,
                        subject,
                        f"講師が名簿に結び付かない（{raw}）。現状の担当講師を正式名で埋めるか直す",
                    )
                )
                continue
            if len(teachers) > 1:
                bad_face = [
                    contract
                    for contract in face
                    if contract.face_status
                    in {
                        FaceStatus.TEACHER_AMBIGUOUS,
                        FaceStatus.TEACHER_UNKNOWN,
                        FaceStatus.CAMPUS_UNSET,
                        FaceStatus.NO_OVERLAP,
                        FaceStatus.AMBIGUOUS,
                    }
                ]
                if bad_face:
                    issues.append(
                        TeacherIssue(
                            student.name,
                            subject,
                            "複数担当だが対面校舎が未確定。同一科目複数担当割り当てか現状の担当講師を確認",
                        )
                    )
                continue
            for contract in face:
                if contract.face_status == FaceStatus.TEACHER_AMBIGUOUS:
                    issues.append(
                        TeacherIssue(student.name, subject, "講師名が同姓などで一人に決められない")
                    )
                elif contract.face_status == FaceStatus.TEACHER_UNKNOWN:
                    issues.append(TeacherIssue(student.name, subject, "講師が名簿にいない"))
                elif contract.face_status == FaceStatus.CAMPUS_UNSET:
                    issues.append(TeacherIssue(student.name, subject, "講師の出向校舎が未入力"))
                elif contract.face_status == FaceStatus.NO_OVERLAP:
                    issues.append(
                        TeacherIssue(student.name, subject, "生徒と講師の校舎が交差しない")
                    )
                elif contract.face_status == FaceStatus.AMBIGUOUS:
                    issues.append(
                        TeacherIssue(
                            student.name,
                            subject,
                            "対面校舎が複数残る。現状の担当講師に校舎を書くと確定できる",
                        )
                    )
                elif contract.campus is None:
                    issues.append(
                        TeacherIssue(student.name, subject, "対面校舎が決まっていない")
                    )
    return issues


def missing_current_teacher_subjects(
    student: Student,
    by_subject: dict[str, list[CurrentTeacherAssign]],
) -> list[str]:
    """希望があるのに現状の担当講師に科目が無いもの。"""
    hoped = {contract.subject for contract in student.contracts}
    return sorted(hoped - set(by_subject))


def resolve_assigned_teacher_names(
    by_subject: dict[str, list[CurrentTeacherAssign]],
    teachers: list[Teacher],
) -> dict[str, tuple[str, ...]]:
    """科目ごとの承認済み講師名。"""
    from koma.load_survey import _match_teacher, _teacher_lookup_name

    found: dict[str, tuple[str, ...]] = {}
    for subject, assigns in by_subject.items():
        names: list[str] = []
        for assign in assigns:
            matched, ambiguous = _match_teacher(assign.teacher_name, teachers)
            if ambiguous:
                continue
            label = matched.name if matched is not None else _teacher_lookup_name(assign.teacher_name)
            if label and label not in names:
                names.append(label)
        if names:
            found[subject] = tuple(names)
    return found


def mark_outside_teacher_requests(
    student: Student,
    by_subject: dict[str, list[CurrentTeacherAssign]],
    teachers: list[Teacher],
) -> None:
    """現状の担当がある科目で、契約の講師が担当外なら青字用の明細を残す。"""
    seen = {
        (item.get("subject"), item.get("surveyTeacher"))
        for item in student.outside_nominations
    }
    for subject, assigns in by_subject.items():
        if not assigns:
            continue
        raws = {
            (contract.teacher.name if contract.teacher is not None else contract.teacher_name)
            for contract in student.contracts
            if contract.subject == subject
        }
        raws.discard("")
        for raw in raws:
            for hit in outside_nominations(
                student_name=student.name,
                subject=subject,
                survey_teacher_raw=raw,
                usual=assigns,
                teachers=teachers,
            ):
                key = (hit.subject, hit.survey_teacher)
                if key in seen:
                    continue
                seen.add(key)
                student.outside_teacher_request = True
                student.outside_nominations.append(
                    {
                        "subject": hit.subject,
                        "surveyTeacher": hit.survey_teacher,
                        "usualTeachers": list(hit.usual_teachers),
                    }
                )


def teacher_name_allowed(teacher_name: str, allowed: tuple[str, ...]) -> bool:
    from koma.load_survey import normalize_name

    compact = normalize_name(teacher_name or "").replace(" ", "")
    if not compact:
        return False
    for name in allowed:
        label = normalize_name(name or "").replace(" ", "")
        if not label:
            continue
        if compact == label or compact.startswith(label) or label.startswith(compact):
            return True
    return False


def _face_campus_used_by_teacher(
    student: Student,
    teacher_name: str,
    *,
    extra: list[Contract] | None = None,
) -> str | None:
    """同じ生徒の他科目で、その講師がすでに確定している対面校舎。"""
    for contract in (*(extra or ()), *student.contracts):
        if contract.mode != Mode.FACE or contract.face_status != FaceStatus.FIXED:
            continue
        if not contract.campus:
            continue
        label = contract.teacher.name if contract.teacher is not None else contract.teacher_name
        if teacher_name_allowed(label, (teacher_name,)) or teacher_name_allowed(
            teacher_name, (label,)
        ):
            return contract.campus
    return None


def auto_approve_survey_teachers(student: Student, teachers: list[Teacher]) -> list[str]:
    """現状の担当に無い科目でも、アンケート講師が決まっていれば自動許可する。

    対面校舎は、同じ講師の他科目確定校舎 → 生徒×講師の交差、の順。
    戻り値は自動許可した「科目」。
    """
    from koma.campuses import decide_face_campus, duty_campus, normalize_campus
    from koma.load_survey import _match_teacher

    approved = {
        subject: list(names) for subject, names in (student.assigned_teachers or {}).items() if names
    }
    added: list[str] = []
    rebuilt: list[Contract] = []
    for contract in student.contracts:
        if approved.get(contract.subject):
            rebuilt.append(contract)
            continue
        raw = contract.teacher.name if contract.teacher is not None else contract.teacher_name
        matched = contract.teacher
        ambiguous = False
        if matched is None:
            matched, ambiguous = _match_teacher(raw, teachers)
        if matched is None or ambiguous:
            rebuilt.append(contract)
            continue
        names = approved.setdefault(contract.subject, [])
        if matched.name not in names:
            names.append(matched.name)
            if contract.subject not in added:
                added.append(contract.subject)
        if contract.mode != Mode.FACE:
            rebuilt.append(
                Contract(
                    student_name=contract.student_name,
                    subject=contract.subject,
                    teacher_name=matched.name,
                    mode=contract.mode,
                    count=contract.count,
                    teacher=matched,
                    face_status=contract.face_status,
                    campus=contract.campus,
                    campus_candidates=contract.campus_candidates,
                )
            )
            continue
        hint = _face_campus_used_by_teacher(student, matched.name, extra=rebuilt)
        preferred = duty_campus(matched, hint) if hint else None
        if preferred:
            student_set = {normalize_campus(item) for item in student.campuses if item}
            if not student_set or preferred in student_set:
                rebuilt.append(
                    Contract(
                        student_name=contract.student_name,
                        subject=contract.subject,
                        teacher_name=matched.name,
                        mode=contract.mode,
                        count=contract.count,
                        teacher=matched,
                        face_status=FaceStatus.FIXED,
                        campus=preferred,
                        campus_candidates=(preferred,),
                    )
                )
                continue
        status, campus, candidates = decide_face_campus(student.campuses, matched)
        if status == FaceStatus.AMBIGUOUS and hint:
            want = normalize_campus(hint)
            if want in candidates:
                status, campus, candidates = FaceStatus.FIXED, want, (want,)
        rebuilt.append(
            Contract(
                student_name=contract.student_name,
                subject=contract.subject,
                teacher_name=matched.name,
                mode=contract.mode,
                count=contract.count,
                teacher=matched,
                face_status=status,
                campus=campus,
                campus_candidates=candidates,
            )
        )

    student.contracts = rebuilt
    student.assigned_teachers = {subject: tuple(names) for subject, names in approved.items()}
    if not added:
        return added

    # 同じバッチで後から確定した校舎を、先に処理した自動許可科目へ寄せ直す
    rebuilt = []
    for contract in student.contracts:
        if contract.mode != Mode.FACE or contract.face_status == FaceStatus.FIXED:
            rebuilt.append(contract)
            continue
        if contract.subject not in added or contract.teacher is None:
            rebuilt.append(contract)
            continue
        hint = _face_campus_used_by_teacher(student, contract.teacher.name, extra=rebuilt)
        preferred = duty_campus(contract.teacher, hint) if hint else None
        if not preferred:
            rebuilt.append(contract)
            continue
        student_set = {normalize_campus(item) for item in student.campuses if item}
        if student_set and preferred not in student_set:
            rebuilt.append(contract)
            continue
        rebuilt.append(
            Contract(
                student_name=contract.student_name,
                subject=contract.subject,
                teacher_name=contract.teacher.name,
                mode=contract.mode,
                count=contract.count,
                teacher=contract.teacher,
                face_status=FaceStatus.FIXED,
                campus=preferred,
                campus_candidates=(preferred,),
            )
        )
    student.contracts = rebuilt
    return added


def gate_contracts_to_assigned_teachers(student: Student) -> None:
    """担当講師に無い科目・講師の契約は組まない（希望数の表示用には残す）。"""
    approved = student.assigned_teachers or {}
    if not student.contracts:
        return
    rebuilt: list[Contract] = []
    for contract in student.contracts:
        allowed = approved.get(contract.subject) or ()
        teacher_label = (
            contract.teacher.name if contract.teacher is not None else contract.teacher_name
        )
        if allowed and teacher_name_allowed(teacher_label, allowed):
            rebuilt.append(contract)
            continue
        rebuilt.append(
            Contract(
                student_name=contract.student_name,
                subject=contract.subject,
                teacher_name=teacher_label or contract.teacher_name,
                mode=contract.mode,
                count=contract.count,
                teacher=None,
                face_status=FaceStatus.TEACHER_UNKNOWN,
                campus=None,
                campus_candidates=(),
            )
        )
    student.contracts = rebuilt


@dataclass(frozen=True)
class OutsideNomination:
    """アンケートが、現状の担当以外の講師を指名している。"""

    student: str
    subject: str
    survey_teacher: str
    usual_teachers: tuple[str, ...]


def split_survey_teacher_names(raw: str, teachers: list[Teacher]) -> list[str]:
    """アンケート講師欄を1人ずつに分ける。高田,吉岡 / 高田、吉岡 / 高田　吉岡 に対応。"""
    from koma.load_survey import _match_teacher, _teacher_lookup_name, normalize_name

    text = normalize_name(raw or "")
    if not text:
        return []
    chunks = [part.strip() for part in re.split(r"[,，、]+", text) if part.strip()]
    if not chunks:
        return []

    def resolve_one(part: str) -> str | None:
        matched, ambiguous = _match_teacher(part, teachers)
        if ambiguous:
            return _teacher_lookup_name(part) or part
        if matched is not None:
            return matched.name
        label = _teacher_lookup_name(part)
        return label or part

    if len(chunks) > 1:
        return [name for name in (resolve_one(part) for part in chunks) if name]

    single = chunks[0]
    matched, ambiguous = _match_teacher(single, teachers)
    if matched is not None and not ambiguous:
        return [matched.name]
    # 「高田　吉岡」のように姓だけを空白区切りで並べた場合
    space_parts = [part for part in re.split(r"\s+", single) if part]
    if len(space_parts) >= 2:
        resolved: list[str] = []
        for part in space_parts:
            hit, amb = _match_teacher(part, teachers)
            if hit is None or amb:
                resolved = []
                break
            resolved.append(hit.name)
        if len(resolved) == len(space_parts):
            return resolved
    return [resolve_one(single) or single]


def outside_nominations(
    *,
    student_name: str,
    subject: str,
    survey_teacher_raw: str,
    usual: list[CurrentTeacherAssign],
    teachers: list[Teacher],
) -> list[OutsideNomination]:
    """現状の担当がある科目で、家庭の指名のうち担当外だけを返す。

    アンケートが「高田,吉岡」で担当に両名いれば空。片方だけ担当外ならその人だけ。
    """
    from koma.load_survey import _match_teacher, _teacher_lookup_name

    if not (survey_teacher_raw or "").strip() or not usual:
        return []
    usual_labels: list[str] = []
    usual_allowed: list[str] = []
    for assign in usual:
        matched, ambiguous = _match_teacher(assign.teacher_name, teachers)
        if ambiguous:
            continue
        label = matched.name if matched is not None else _teacher_lookup_name(assign.teacher_name)
        if not label:
            continue
        usual_labels.append(label)
        usual_allowed.append(label)
        if matched is not None:
            usual_allowed.append(matched.family_name)
    usual_tuple = tuple(dict.fromkeys(usual_labels))
    allowed = tuple(dict.fromkeys(usual_allowed))
    if not allowed:
        return []
    found: list[OutsideNomination] = []
    for survey_key in split_survey_teacher_names(survey_teacher_raw, teachers):
        if teacher_name_allowed(survey_key, allowed):
            continue
        found.append(
            OutsideNomination(
                student=student_name,
                subject=subject,
                survey_teacher=survey_key,
                usual_teachers=usual_tuple,
            )
        )
    return found
