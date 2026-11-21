"""組んである時間割からカレンダーHTMLを書き出す。"""

import os
from pathlib import Path

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, request_lines, write_calendar
from koma.load_survey import load_survey
from koma.plans import list_plans

root = Path("out")
survey = load_survey(os.path.join(os.environ["TEMP"], "koma_experiment.xlsx"))
facts = slot_facts(survey)
closed = closed_marks(survey)
requests = request_lines(survey.students)

targets = [("", root / "時間割.xlsx", root / "カレンダー.html")]
for name in list_plans(root):
    folder = root / name
    targets.append((name, folder / "時間割.xlsx", folder / "カレンダー.html"))

kinds = group_kind_map(survey)
for plan, source, destination in targets:
    if not source.is_file():
        continue
    write_calendar(
        source,
        destination,
        closed,
        requests,
        facts,
        plan=plan,
        group_kinds=kinds,
    )
    print(destination)
