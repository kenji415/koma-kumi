"""コマを組まず、生徒・講師だけ読んだ準備用カレンダーを out に書く。"""

from pathlib import Path

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, request_lines, write_calendar
from koma.google_sheet import pull_survey_xlsx, survey_path
from koma.load_survey import load_survey
from koma.report import write_empty_timetable

root = Path("out")
root.mkdir(exist_ok=True)
path = pull_survey_xlsx(survey_path())
print(f"survey -> {path}", flush=True)
survey = load_survey(path)
print(
    f"course={survey.course.name} {survey.course.start}..{survey.course.end} "
    f"students={len(survey.students)} teachers={len(survey.teachers)} "
    f"survey_pending={sum(1 for s in survey.students if s.source_id is None)}",
    flush=True,
)

timetable = root / "時間割.xlsx"
calendar = root / "カレンダー.html"
write_empty_timetable(timetable)
write_calendar(
    timetable,
    calendar,
    closed_marks(survey),
    request_lines(survey.students),
    slot_facts(survey),
    group_kinds=group_kind_map(survey),
)
print(timetable, flush=True)
print(calendar, flush=True)
