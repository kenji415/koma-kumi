import os

from openpyxl import load_workbook

from koma.load_survey import load_survey, normalize_name

path = os.path.join(os.environ["TEMP"], "koma_group.xlsx")
book = load_workbook(path, data_only=True)
schedule = list(book["集団・少人数日程"].iter_rows(values_only=True))
enrolled = list(book["集団・少人数受講者"].iter_rows(values_only=True))
book.close()

header = ["" if cell is None else str(cell).strip() for cell in schedule[0]]
index = {name: pos for pos, name in enumerate(header) if name}
lines = ["sched " + " | ".join(name for name in header if name)]
titles = {}
for row in schedule[1:]:
    if row is None or all(cell is None or cell == "" for cell in row):
        continue
    title = str(row[index["タイトル"]]).strip()
    teacher = normalize_name(str(row[index["講師"]]))
    kind = str(row[index["種別"]]).strip()
    day = row[index["日付"]]
    period = int(row[index["限"]])
    codes = " ".join(f"U+{ord(ch):04X}" for ch in title)
    lines.append(f"{title} | {teacher} | {kind} | {day} | {period} | {codes}")
    titles[title] = teacher

survey = load_survey(path)
known = {teacher.name for teacher in survey.teachers}
students = {student.name: student for student in survey.students}
eheader = ["" if cell is None else str(cell).strip() for cell in enrolled[0]]
eindex = {name: pos for pos, name in enumerate(eheader) if name}
for row in enrolled[1:]:
    if row is None or row[eindex["生徒名"]] is None:
        continue
    name = normalize_name(str(row[eindex["生徒名"]]))
    parts = [part.strip() for part in str(row[eindex["タイトル"]]).replace("、", ",").split(",") if part.strip()]
    missing = [part for part in parts if part not in titles]
    student_state = "生徒あり" if name in students else "生徒なし"
    lines.append(f"{name} {student_state} missing={missing}")
    if name in students:
        limits = students[name].limits
        lines.append(
            f"  limits day={limits.max_per_day} streak={limits.max_consecutive} "
            f"move={limits.allow_campus_move} mixed={limits.allow_mixed_mode_day} ng={sorted(limits.no_self_consecutive)}"
        )
    for part in parts:
        if part in titles:
            teacher = titles[part]
            roster = "名簿あり" if teacher in known else "名簿なし"
            lines.append(f"  {part} -> {teacher} {roster}")

lines.append(f"current parser sessions {len(survey.group_sessions)}")
for session in survey.group_sessions:
    lines.append(f"parsed {session.teacher_name} {session.subject} {session.slot}")
for warning in survey.warnings:
    if "集団" in warning:
        lines.append("warn " + warning)

out = os.path.join(os.environ["TEMP"], "koma_group2.txt")
open(out, "w", encoding="utf-8").write("\n".join(lines))
print("wrote", len(lines))
