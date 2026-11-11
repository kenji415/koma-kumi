import json
from datetime import date

from openpyxl import Workbook

from koma.calendar_html import render_calendar, request_lines, write_calendar
from koma.model import Contract, FaceStatus, Mode, Student


def test_calendar_embeds_lesson_and_escapes_markup(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    sheet.append(("常勤個別", "海田 真凛", date(2026, 7, 21), "火", 1, "</script><b>", "算数", "対面", "四谷本部"))
    sheet.append(("公休", "海田 真凛", date(2026, 7, 27), "月", None, None, None, None, None))
    path = tmp_path / "時間割.xlsx"
    book.save(path)
    html_path = tmp_path / "カレンダー.html"
    write_calendar(path, html_path)
    text = html_path.read_text(encoding="utf-8")
    assert "海田 真凛" in text
    assert "2026-07-21" in text
    assert "四谷本部" in text
    payload = text.split('<script id="schedule" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert "</" not in payload
    data = json.loads(payload)
    assert data["entries"][0]["student"] == "</script><b>"
    assert data["entries"][1]["period"] is None
    assert data["closed"] == {"students": {}, "teachers": {}}
    assert data["requests"] == {}
    page = render_calendar(
        [],
        {"students": {"生徒A": ["2026-07-21|1"]}, "teachers": {"宮下 善紀": ["2026-07-22|3"]}},
    )
    assert "夏期講習カレンダー" in page
    assert "前の週" not in page
    assert "repeat(8, minmax(0, 1fr))" in page
    assert "✕・出勤不可" in page
    assert "2026-07-21|1" in page
    assert "2026-07-22|3" in page
    assert ".cell.closed" in page
    assert 'id="request"' in page
    assert "設定済み" in page
    assert "placedLines" in page
    assert "requestStudent" in page
    assert "count-short" in page
    assert "count-over" in page
    assert 'id="print"' in page
    assert "size: A4 landscape" in page
    assert ".card.sansu" in page
    assert ".card.kokugo" in page
    assert ".card.group.sansu" in page
    assert "isGroupLesson" in page
    assert "collapseCellItems" in page
    assert ".ol {" in page
    assert "showStudent" in page
    assert "showTeacher" in page
    assert "moveProblem" in page
    assert "draggable" in page
    assert 'id="edit-toggle"' in page
    assert 'id="lock-lesson"' in page
    assert 'id="lock-subject"' in page
    assert 'id="lock-all"' in page
    assert 'id="login-gate"' in page
    assert "canEdit" in page
    assert "lessonLocked" in page
    assert "lessonLockKey" in page
    assert "subjectLockKey" in page
    assert "koma-manual-locks" in page
    assert "commitSwap" in page
    assert "can-move" in page
    assert "can-swap" in page
    assert "openOwnTimetable" in page
    assert "assignedStudents" in page
    assert "isViewerOnly" in page
    assert "canOpenTeacherPage" in page
    assert "他の講師の全体ページは見れません" in page
    assert 'id="edit-props"' in page
    assert 'id="edit-subject"' in page
    assert "commitChange" in page
    assert "/change" in page
    assert 'id="save-as"' in page
    assert "/save-as" in page
    assert "移動するときは編集を押してください" in page
    assert "設定済み" in page
    assert "count-short" in page
    assert 'id="add-panel"' in page
    assert 'id="edit-add"' in page
    assert "addDraftLesson" in page
    assert "/add" in page
    assert "roster" in page
    assert 'id="attr-panel"' in page
    assert 'id="attr-open"' in page
    assert "attr-pending" in page
    assert "ほどほど" in page
    assert "期限の強さ" in page
    assert "希望" in page
    assert "必須" in page
    assert "/attrs" in page
    assert "studentAttrs" in page
    assert "saveAttrs" in page


def test_request_lines_keep_subject_order_and_both_modes():
    student = Student(name="生徒A", source_id=1, campuses=(), availability={})
    student.contracts = [
        Contract("生徒A", "国語", "B講師", Mode.FACE, 2, None, FaceStatus.FIXED, None),
        Contract("生徒A", "算数", "A講師", Mode.ONLINE, 5, None, FaceStatus.FIXED, None),
        Contract("生徒A", "算数", "A講師", Mode.FACE, 5, None, FaceStatus.FIXED, None),
    ]
    assert request_lines([student]) == {
        "生徒A": [
            {"subject": "算数", "teacher": "A講師", "face": 5, "online": 5},
            {"subject": "国語", "teacher": "B講師", "face": 2, "online": 0},
        ]
    }
