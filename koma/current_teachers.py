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
        found[subject] = _parse_assign_body(subject, body, normalize_name)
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
            campus = tokens[index]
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


def apply_current_teachers(
    student: Student,
    by_subject: dict[str, list[CurrentTeacherAssign]],
    teachers: list[Teacher],
    warnings: list[str],
    *,
    row: int,
) -> None:
    """S列を正として講師を結び直す。科目に1人なら対面校舎も使い、OLも同講師。"""
    from koma.load_survey import _match_teacher, _teacher_lookup_name

    for subject, assigns in by_subject.items():
        contracts = [contract for contract in student.contracts if contract.subject == subject]
        if not contracts or not assigns:
            continue
        resolved: list[tuple[CurrentTeacherAssign, Teacher | None, bool]] = []
        for assign in assigns:
            teacher, ambiguous = _match_teacher(assign.teacher_name, teachers)
            if ambiguous:
                warnings.append(
                    f"生徒属性 {row}行: 現状の担当「{assign.teacher_name}」は名簿の一人に決められません"
                )
                continue
            if teacher is None:
                warnings.append(
                    f"生徒属性 {row}行: 現状の担当「{assign.teacher_name}」は講師属性にありません"
                )
            resolved.append((assign, teacher, ambiguous))
        if not resolved:
            continue
        names = list(
            dict.fromkeys(
                (teacher.name if teacher is not None else _teacher_lookup_name(assign.teacher_name))
                for assign, teacher, _ambiguous in resolved
            )
        )
        if len(names) != 1:
            # 複数担当は同一科目複数担当割り当て側。ここでは上書きしない。
            continue
        assign, teacher, ambiguous = resolved[0]
        teacher_name = teacher.name if teacher is not None else _teacher_lookup_name(assign.teacher_name)
        status, campus, candidates = decide_face_campus(
            student.campuses,
            teacher,
            teacher_ambiguous=ambiguous,
        )
        if teacher is None and not ambiguous:
            status = FaceStatus.TEACHER_UNKNOWN
        preferred = next((item.campus for item in assigns if item.campus), None)
        if (
            preferred
            and teacher is not None
            and preferred in teacher.duties
            and (not student.campuses or preferred in student.campuses)
        ):
            campus = preferred
            status = FaceStatus.FIXED
            candidates = (preferred,)
        new_contracts: list[Contract] = []
        for contract in student.contracts:
            if contract.subject != subject:
                new_contracts.append(contract)
                continue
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


@dataclass(frozen=True)
class OutsideNomination:
    """アンケートが、現状の担当以外の講師を指名している。"""

    student: str
    subject: str
    survey_teacher: str
    usual_teachers: tuple[str, ...]


def outside_nominations(
    *,
    student_name: str,
    subject: str,
    survey_teacher_raw: str,
    usual: list[CurrentTeacherAssign],
    teachers: list[Teacher],
) -> OutsideNomination | None:
    """現状の担当が分かっている科目で、家庭の指名が担当外なら返す。"""
    from koma.load_survey import _match_teacher, _teacher_lookup_name, normalize_name

    raw = normalize_name(survey_teacher_raw or "")
    if not raw or not usual:
        return None
    survey_teacher, survey_ambiguous = _match_teacher(raw, teachers)
    survey_key = (
        survey_teacher.name
        if survey_teacher is not None
        else _teacher_lookup_name(raw)
    )
    if not survey_key:
        return None
    usual_labels: list[str] = []
    usual_keys: set[str] = set()
    for assign in usual:
        matched, ambiguous = _match_teacher(assign.teacher_name, teachers)
        if ambiguous:
            continue
        label = matched.name if matched is not None else _teacher_lookup_name(assign.teacher_name)
        if not label:
            continue
        usual_labels.append(label)
        usual_keys.add(label.replace(" ", ""))
        usual_keys.add(_teacher_lookup_name(label).replace(" ", ""))
        if matched is not None:
            usual_keys.add(matched.family_name.replace(" ", ""))
    if not usual_keys:
        return None
    compact = survey_key.replace(" ", "")
    family = compact
    if survey_teacher is not None:
        family = survey_teacher.family_name.replace(" ", "")
    else:
        family = _teacher_lookup_name(compact)
    if compact in usual_keys or family in usual_keys:
        return None
    if survey_ambiguous:
        # 複数名などは担当外扱いの確認対象にする
        pass
    return OutsideNomination(
        student=student_name,
        subject=subject,
        survey_teacher=survey_teacher.name if survey_teacher is not None else raw,
        usual_teachers=tuple(dict.fromkeys(usual_labels)),
    )
