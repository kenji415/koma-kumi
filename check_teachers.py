# 組む前に、担当講師・対面校舎が決まらない生徒と、担当外の家庭指名を洗い出す。
# 起動: .\.venv311\Scripts\python.exe check_teachers.py
#
# 方針:
#   - 生徒属性「現状の担当講師」を正とする（例: 算数:千葉　誠 対面 四谷校　国語:...）
#   - 科目に1人なら、アンケートの OL 希望も同じ講師で組む前提
#   - アンケートが現状の担当以外を書いている場合は確認リストへ
#   - 問題があれば一覧を出して終了コード 1（確認・直してから build）

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from koma.current_teachers import (
    missing_current_teacher_subjects,
    outside_nominations,
    parse_current_teachers,
    teacher_issues,
)
from koma.google_sheet import pull_survey_xlsx, survey_path
from koma.load_survey import (
    SUBJECTS,
    _as_int,
    _cell,
    _header_map,
    _preference_filled,
    load_survey,
    normalize_name,
)


def say(msg: str) -> None:
    print(msg, flush=True)


def load_current_teacher_map(path: Path) -> dict[str, dict]:
    import openpyxl

    book = openpyxl.load_workbook(path, data_only=True)
    if "生徒属性" not in book.sheetnames:
        return {}
    sheet = book["生徒属性"]
    headers = _header_map(sheet, max_row=1)
    column = headers.get("現状の担当講師") or headers.get("担当講師")
    name_col = headers.get("生徒名")
    if column is None or name_col is None:
        return {}
    found: dict[str, dict] = {}
    for row in range(2, (sheet.max_row or 1) + 1):
        raw_name = _cell(sheet, row, name_col)
        if raw_name is None or str(raw_name).strip() == "":
            continue
        name = normalize_name(str(raw_name))
        if name == "デフォルト":
            continue
        raw = _cell(sheet, row, column)
        if not _preference_filled(raw):
            found[name] = {}
            continue
        found[name] = parse_current_teachers(raw)
    return found


def load_survey_teacher_noms(path: Path) -> dict[str, dict[str, str]]:
    """生徒名 → 科目 → アンケートの *_teacher 生テキスト（希望コマがある科目だけ）。"""
    import openpyxl

    book = openpyxl.load_workbook(path, data_only=True)
    sheet = book["生徒アンケート"]
    headers = _header_map(sheet, max_row=1)
    name_col = headers.get("student_name")
    if name_col is None:
        return {}
    # 同名は下の行（新しい提出）を優先
    found: dict[str, dict[str, str]] = {}
    for row in range(2, (sheet.max_row or 1) + 1):
        raw_name = _cell(sheet, row, name_col)
        if raw_name is None or str(raw_name).strip() == "":
            continue
        name = normalize_name(str(raw_name))
        noms: dict[str, str] = {}
        for subject, key in SUBJECTS:
            face_col = headers.get(f"{key}_p")
            online_col = headers.get(f"{key}_ol")
            face = _as_int(_cell(sheet, row, face_col)) or 0 if face_col else 0
            online = _as_int(_cell(sheet, row, online_col)) or 0 if online_col else 0
            if face <= 0 and online <= 0:
                continue
            teacher_col = headers.get(f"{key}_teacher")
            raw_teacher = _cell(sheet, row, teacher_col) if teacher_col else None
            text = "" if raw_teacher is None else str(raw_teacher).strip()
            if text:
                noms[subject] = text
        found[name] = noms
    return found


def main() -> int:
    path = pull_survey_xlsx(survey_path())
    say(f"読込: {path}")
    survey = load_survey(path)
    current_map = load_current_teacher_map(path)
    survey_noms = load_survey_teacher_noms(path)
    issues = teacher_issues(survey.students)
    missing_rows: list[str] = []
    outside_rows: list[str] = []
    for student in survey.students:
        parsed = current_map.get(student.name)
        if parsed is None:
            if student.contracts:
                missing_rows.append(f"{student.name}: 現状の担当講師が空（希望科目あり）")
            continue
        missing = missing_current_teacher_subjects(student, parsed)
        if missing:
            missing_rows.append(f"{student.name}: 現状の担当に無い科目 → {', '.join(missing)}")
        noms = survey_noms.get(student.name) or {}
        for subject, raw_teacher in noms.items():
            usual = parsed.get(subject) or []
            hit = outside_nominations(
                student_name=student.name,
                subject=subject,
                survey_teacher_raw=raw_teacher,
                usual=usual,
                teachers=survey.teachers,
            )
            if hit is None:
                continue
            usual_text = "、".join(hit.usual_teachers) if hit.usual_teachers else "（なし）"
            outside_rows.append(
                f"{hit.student} / {hit.subject}: アンケート「{hit.survey_teacher}」"
                f" ← 現状の担当は {usual_text}"
            )

    say("")
    say(
        f"生徒 {len(survey.students)}人 / "
        f"担当外指名 {len(outside_rows)}件 / "
        f"担当穴 {len(missing_rows)}件 / "
        f"組不可候補 {len(issues)}件"
    )
    if outside_rows:
        say("")
        say("【担当外の家庭指名（要確認）】")
        say("  現状の担当とアンケートの講師が違う。許可するか、アンケート／属性を直す。")
        for line in outside_rows:
            say(f"  {line}")
    if missing_rows:
        say("")
        say("【現状の担当講師の穴】")
        for line in missing_rows:
            say(f"  {line}")
    if issues:
        say("")
        say("【組むと落ちる／校舎が決まらない】")
        for issue in issues:
            say(f"  {issue.student} / {issue.subject}: {issue.detail}")
    if not issues and not missing_rows and not outside_rows:
        say("")
        say("担当まわりは一通り大丈夫そうです。")
        return 0
    say("")
    say("直す／確認の目安:")
    say("  1. 担当外指名は、家庭の希望を通すか・現状の担当のままにするかを決める")
    say("  2. 通すなら現状の担当講師（と必要なら複数担当割り当て）を更新")
    say("  3. 通さないならアンケート側は無視してよいが、確認済みとしてメモしておくと安心")
    say("  4. 穴・組不可を埋めたら再チェック → 問題ゼロでから build")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
