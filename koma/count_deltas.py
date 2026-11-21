"""生徒属性「コマ増減」。増やす方向を優先し、マイナスは希望コマを減らさない。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from koma.model import Contract, Mode, Student
from koma.spread import apportion

_SUBJECT_ALIAS = {
    "算数": "算数",
    "算": "算数",
    "国語": "国語",
    "国": "国語",
    "理科": "理科",
    "理": "理科",
    "社会": "社会",
    "社": "社会",
    "英語": "英語",
    "英": "英語",
    "各": None,
    "全部": None,
    "全教科": None,
}
_DELTA_PART = re.compile(
    r"^(?P<subject>算数|国語|理科|社会|英語|算|国|理|社|英|各|全部|全教科)\s*(?P<sign>[+＋\-－])\s*(?P<count>\d+)$"
)


@dataclass(frozen=True)
class CountDelta:
    """subject が None なら各教科。delta は符号付き。"""

    subject: str | None
    delta: int


def parse_count_deltas(value, row: int, warnings: list[str]) -> tuple[CountDelta, ...]:
    """国語＋2,算数-1 / 各＋1 を読む。"""
    text = str(value or "").strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if not text:
        return ()
    text = text.replace("，", ",").replace("、", ",")
    items: list[CountDelta] = []
    for raw in text.split(","):
        part = re.sub(r"[\s\u3000]+", "", raw.strip())
        if not part:
            continue
        match = _DELTA_PART.fullmatch(part)
        if not match:
            warnings.append(f"生徒属性 {row}行: コマ増減「{raw}」が読めません（例: 国語＋2,各＋1）")
            continue
        subject = _SUBJECT_ALIAS[match.group("subject")]
        sign = match.group("sign")
        count = int(match.group("count"))
        if count <= 0:
            continue
        delta = count if sign in {"+", "＋"} else -count
        items.append(CountDelta(subject=subject, delta=delta))
    return tuple(items)


def apply_count_deltas(
    student: Student,
    deltas: tuple[CountDelta, ...],
    warnings: list[str],
    *,
    row: int,
) -> None:
    """プラスだけ希望コマに足す。マイナスは減らさず、意思表示として警告に残す。"""
    if not deltas:
        return
    by_subject = _subject_totals(student.contracts)
    adds: dict[str, int] = {}
    for item in deltas:
        if item.delta > 0:
            targets = list(by_subject) if item.subject is None else [item.subject]
            for subject in targets:
                if subject not in by_subject:
                    if item.subject is not None:
                        warnings.append(
                            f"生徒属性 {row}行: コマ増減で{subject}を増やせません（アンケートに希望がありません）"
                        )
                    continue
                adds[subject] = adds.get(subject, 0) + item.delta
            continue
        # マイナス: 極力減らさないので契約数は触らない
        label = "各教科" if item.subject is None else item.subject
        warnings.append(
            f"生徒属性 {row}行: コマ増減「{label}{item.delta}」は減らしてもよい意向として読みますが、"
            "希望コマは減らさず組む側で極力維持します"
        )
    for subject, add in adds.items():
        _add_lessons(student, subject, add)


def _subject_totals(contracts: list[Contract]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for contract in contracts:
        totals[contract.subject] = totals.get(contract.subject, 0) + contract.count
    return totals


def _add_lessons(student: Student, subject: str, add: int) -> None:
    """既存の対面/OL比を保ってコマを足す。片方しか無いときはそちらへ。"""
    if add <= 0:
        return
    face = [c for c in student.contracts if c.subject == subject and c.mode == Mode.FACE]
    online = [c for c in student.contracts if c.subject == subject and c.mode == Mode.ONLINE]
    face_total = sum(c.count for c in face)
    online_total = sum(c.count for c in online)
    if face_total <= 0 and online_total <= 0:
        return
    if face_total > 0 and online_total > 0:
        parts = apportion(add, [face_total, online_total])
        face_add, online_add = parts[0], parts[1]
    elif face_total > 0:
        face_add, online_add = add, 0
    else:
        face_add, online_add = 0, add
    new_contracts: list[Contract] = []
    for contract in student.contracts:
        if contract.subject != subject:
            new_contracts.append(contract)
            continue
        bump = 0
        if contract.mode == Mode.FACE and face and contract is face[0]:
            bump = face_add
        elif contract.mode == Mode.ONLINE and online and contract is online[0]:
            bump = online_add
        if bump:
            new_contracts.append(
                Contract(
                    student_name=contract.student_name,
                    subject=contract.subject,
                    teacher_name=contract.teacher_name,
                    mode=contract.mode,
                    count=contract.count + bump,
                    teacher=contract.teacher,
                    face_status=contract.face_status,
                    campus=contract.campus,
                    campus_candidates=contract.campus_candidates,
                )
            )
        else:
            new_contracts.append(contract)
    # 足し先が複数契約に割れている場合、先頭以外は bump=0 のまま残る
    student.contracts = new_contracts
