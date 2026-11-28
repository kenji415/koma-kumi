import json
from datetime import date

from openpyxl import Workbook

from koma.calendar_html import (
    compact_group_titles,
    render_calendar,
    request_lines,
    student_group_requests,
    write_calendar,
)
from koma.model import Contract, FaceStatus, GroupSession, Mode, Slot, Student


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
    assert "講習カレンダー" in page
    assert "前の週" not in page
    assert "repeat(8, minmax(0, 1fr))" in page
    assert "edit-locks" in page
    assert "2026-07-21|1" in page
    assert "2026-07-22|3" in page
    assert ".cell.closed" in page
    assert "add-blocked" in page
    assert 'id="request"' in page
    assert "設定済み" in page
    assert "placedLines" in page
    assert "requestStudent" in page
    assert "count-short" in page
    assert "count-over" in page
    assert "teacherCountLabel" in page
    assert "teacherRequestCount" in page
    assert "teacherMaxCount" in page
    assert "teacherGroupCount" in page
    assert "teacherPlacedCount" in page
    assert "EMPLOYEE_HOLIDAY_COUNT" in page
    assert "GROUP_REQUESTS" in page
    assert "employeeHolidayCount" in page
    assert "compareTeacherList" in page
    assert "sortTeacherNames" in page
    assert "teacherRosterRank" in page
    assert "teacherPrimaryCampus" in page
    assert "campusListRank" in page
    assert "校舎ごと → その中で社員（校長・管理含む）→非常勤" in page
    assert "clearFocus" in page
    assert "showTeacher(name)" in page
    assert "resolveTeacherName" in page
    assert "teacherRoleRank" in page
    assert "sharesCampusWith" in page
    assert "ログイン本人は一覧へ出して先頭にする" in page
    assert 'id="print"' in page
    assert "size: A4 landscape" in page
    assert ".card.sansu" in page
    assert ".card.kokugo" in page
    assert ".card.group.sansu" in page
    assert "isGroupLesson" in page
    assert "groupShortLabel" in page
    assert "collapseCellItems" in page
    assert ".ol {" in page
    assert "showStudent" in page
    assert "showTeacher" in page
    assert "moveProblem" in page
    assert "deskProblem" in page
    assert "olDeskCounts" in page
    assert "draggable" in page
    assert "compactName" in page
    assert "lastTeacher" in page
    assert "keepEditAfterViewChange" in page
    assert 'id="edit-toggle"' in page
    assert 'id="lock-lesson"' in page
    assert 'id="lock-subject"' in page
    assert 'id="lock-all"' in page
    assert "refreshLocksFromServer" in page
    assert "applyLockBags" in page
    assert "loadLocksFallback" in page
    assert "講師allは teachers のみ、生徒allは students のみ。相手側のロックは消さない" in page
    assert 'id="login-gate"' in page
    assert "canEdit" in page
    assert "canViewAll" in page
    assert "canSaveAttrs" in page
    assert "sessionFromAccount" in page
    assert "スタッフ（属性のみ）" in page
    assert "lessonLocked" in page
    assert "lessonLockKey" in page
    assert "subjectLockKey" in page
    assert "koma-manual-locks" in page
    assert "commitSwap" in page
    assert "can-move" in page
    assert "can-swap" in page
    assert "can-fill" in page
    assert "slot-pick" in page
    assert "canFillSlot" in page
    assert "講師画面でも can-swap 表示どおりに swap する" in page
    assert "commitMoveHoliday" in page
    assert "holidayMoveProblem" in page
    assert "公休は左の日付（赤い枠）をクリックして移してください" in page
    assert "空きコマを選んでいます" in page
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
    assert 'id="move-note"' in page
    assert "設定済み" in page
    assert "count-short" in page
    assert "short-lessons" in page
    assert "studentHasShortLessons" in page
    assert "studentShortCount" in page
    assert "requestModeNeeds" in page
    assert "対面希望をOLで埋めた分などは合計で足りれば不足にしない" in page
    assert "short-count" in page
    assert 'id="add-panel"' in page
    assert 'id="edit-add"' in page
    assert 'id="edit-copy"' in page
    assert "commitCopy" in page
    assert "confirmReplaceMove" in page
    assert "confirmReplaceAdd" in page
    assert "confirmReplaceCopy" in page
    assert "offerDisplaceOrReplace" in page
    assert "can-displace" in page
    assert "commitDisplace" in page
    assert "削除して移動しますか？" in page
    assert "削除して新規追加しますか？" in page
    assert "削除してコピーしますか？" in page
    assert "コピー中。緑枠は講師出勤可かつ生徒の空き希望" in page
    assert "teacherWorksAt(state.name, day, period)" in page
    assert 'state.tool === "copy"' in page
    assert "を削除しますか？" in page
    assert "can-delete" in page
    assert "canDeleteTarget" in page
    assert "addDraftLesson" in page
    assert "isStudentScheduleOpen" in page
    assert "student-open" in page
    assert "studentsWhoCanUseSlot" in page
    assert 'id="slot-candidates"' in page
    assert "bindEmptySlotHint" in page
    assert "commitSlotSuggestAdd" in page
    assert "commitSlotSuggestMove" in page
    assert "lessonsWhoCanMoveToSlot" in page
    assert "移動できる生徒（青・クリックで移動）" in page
    assert "draftFromSlotSuggest" in page
    assert "slot-hint-on" in page
    assert "閉じは濃い灰、空きは白" in page
    assert "ol-only" in page
    assert "オンラインのみ可" in page
    assert "studentSlotCode === 2" in page
    assert "非編集: ハイライトせず、生徒名/講師名クリックで即ページ切替" in page
    assert "講師ページのフォーカス生徒はカード強調だけ" in page
    assert "studentPhysicallyUnfinishable" in page
    assert "studentPhysicallyUnfinishableAny" in page
    assert "physically-short" in page
    assert "isPartTimeTeacher(teacher)" in page
    assert "非常勤で希望が合致せず組み切れない不足・注記は緑" in page
    assert "(空き合致せず)" in page
    assert "no-overlap-miss" in page
    assert ".person.attr-pending .name { color: #c62828;" not in page
    assert ".person.physically-short .short-count" in page
    assert ".person .short-count { color: #c62828;" in page
    assert "非常勤と希望日時が合致せず組み切れません" in page
    assert "slot-cand-impossible" in page
    assert "canAddFromSlotSuggest" in page
    assert "緑＝非常勤で空きが足りず組み切れない生徒" in page
    assert "allStudentNames" in page
    assert "person-campuses" in page
    assert "syncPersonNav" in page
    assert 'id="teacher-wait-caps"' in page
    assert "syncTeacherWaitCaps" in page
    assert "maxGapBetween" in page
    assert "maxWaitTotal" in page
    assert "申し込み校舎" in page
    assert "assignedTeachers" in page
    assert "teacherMeta" in page
    assert "visibleStudents" in page
    assert "visibleTeachers" in page
    assert "campusColleagueTeachers" in page
    assert "campusStudents" in page
    assert "unlockCampusesOf" in page
    assert "needsStaffUnlock" in page
    assert "unlockProblem" in page
    assert "hasStaffPresenceAt" in page
    assert "unlock-missing" in page
    assert "鍵なし非常勤のため、同校舎に鍵あけ可能な講師の在籍が必要です" in page
    assert "expandEmployeePresence" in page
    assert "employeePresenceAt" in page
    assert "clearSelectionHighlights" in page
    assert "編集ONにしなくても、編集権限があれば鍵マークを常時表示" in page
    assert "canSeeAllTeachers" in page
    assert "canSeeAllStudents" in page
    assert "管理職・スタッフは全員。校長・社員は鍵あけ校舎の範囲のみ" in page
    assert "勤務校舎" in page
    assert "outsideTeacherStudents" in page
    assert "outsideNominations" in page
    assert "outside-teacher" in page
    assert "teacher-outside" in page
    assert "teacher-no-overlap" in page
    assert "teacher-link" in page
    assert "bindRequestTeacherOpen" in page
    assert "appendRequestTeacherName" in page
    assert "isOutsideRequestTeacher" in page
    assert "showTeacher(resolved, student" in page or 'showTeacher(resolved, student || "")' in page
    assert "studentHasTightAvailability" in page
    assert "tight-avail" in page
    assert "(空き少)" in page
    assert "studentHasNoClosedMark" in page
    assert "avail-miss" in page
    assert "(空き入力もれ？)" in page
    assert "studentHasNoRequestCount" in page
    assert "request-miss" in page
    assert "(コマ入力もれ？)" in page
    assert "studentSurveyPending" in page
    assert "survey-miss" in page
    assert "(アンケート未提出)" in page
    assert "studentAllowsShift" in page
    assert "allowShift" in page
    assert "short-count-soft" in page
    assert "studentsFromAssignedTeachers" in page
    assert "studentsForPickedTeachers" in page
    assert "teacher-pick" in page
    assert "canPickTeachers" in page
    assert "peopleShortTeachers" in page
    assert "集団・少人数だけの受講は担当一覧に出さない" in page
    assert "集団・少人数は個別申し込みの消化に数えない" in page
    assert "homeCampus" in page
    assert "campusForAdd" in page
    assert "campusForSlotAdd" in page
    assert "rankCampusesForSlot" in page
    assert "faceCampusFor" in page
    assert "複数校舎OKなら置ける校舎を順に試し" in page
    assert "FACE_CAMPUSES" in page
    assert "travelClashReason" in page
    assert "cellHasLessonCard" in page
    assert "card:not(.travel)" in page
    assert "pointer-events: none" in page
    assert "resolveMoveCampus" in page
    assert "moveProblemFlexible" in page
    assert "onlineMoveCampusOptions" in page
    assert "OLは新規追加と同様、隣校舎寄せ" in page
    assert "defaultAddTeacher" in page
    assert "pickedTeachersForStudent" in page
    assert "clearPickedTeachers" in page
    assert 'id="clear-teacher-pick"' in page
    assert "setPickedTeacher" in page
    assert "1人だけ" in page
    assert 'id="edit-duty"' in page
    assert "commitDutyToggle" in page
    assert "勤務on/off" in page
    assert "/duty" in page
    assert "/codes" in page
    assert "refreshCodesFromServer" in page
    assert 'id="edit-attend"' in page
    assert "commitAttendCycle" in page
    assert "通塾on/off" in page
    assert "/attend" in page
    assert "mergeAttendSlot" in page
    assert "mergeDutySlot" in page
    assert "連打時は古い応答で新しい変更を潰さない" in page
    assert "nextAttendCode" in page
    assert "syncAddCampusFromFields" in page
    assert "ADD_DRAFT_KEY" in page
    assert "studentCampuses" in page
    assert "/add" in page
    assert "roster" in page
    assert 'id="attr-panel"' in page
    assert 'id="attr-open"' in page
    assert 'id="attr-caps"' in page
    assert "syncAttrCaps" in page
    assert "countDelta" in page
    assert "ngSubjectsLabel" in page
    assert "連NG " in page
    assert 'id="attr-notes"' in page
    assert "注意事項" in page
    assert 'id="attr-alone-ng"' in page
    assert 'id="attr-alone-ng-wrap" hidden' in page
    assert "二人きり対面NG" in page
    assert "aloneNgTeachers" in page
    assert "UI非表示中は既存値を維持" in page
    assert "fillAloneNgTeachers" in page
    assert "studentGenders" in page
    assert "genderNeedsChaperone" in page
    assert "非常勤の男講師と女生徒の対面" in page
    assert 'id="attr-message"' in page
    assert "syncAttrMessage" in page
    assert "attrStudent !== target" in page
    assert "closeAttrPanel()" in page
    assert "confirmLeaveAttrIfNeeded" in page
    assert "保存していませんがよいですか？" in page
    assert "保存中なので待ってください" in page
    assert 'personClass += " attr-pending"' not in page
    assert 'id="timetable-copy"' in page
    assert "時間割コピー" in page
    assert "teacherTimetableSheetRows" in page
    assert "!isGroupLesson(row)" in page
    assert "sheetPersonName" in page
    assert "sheetLessonMode" in page
    assert "sheetLessonCampus" in page
    assert "copyTeacherTimetableSheet" in page
    assert 'return "OL"' in page
    assert "studentAttrsFor" in page
    assert "attrsComplete" in page
    assert "survey-pending" in page
    assert "surveyPendingStudents" in page
    assert "surveyPendingTeachers" in page
    assert "teacher-survey-pending" in page
    assert "studentMessages" in page
    assert "teacherMessages" in page
    assert 'id="student-message"' in page
    assert 'id="teacher-message"' in page
    assert "syncStudentMessage" in page
    assert "syncTeacherMessage" in page
    assert "formatSurveyMessage" in page
    assert "PAYLOAD.courseStart" in page
    assert "ほどほど" in page
    assert "期限の強さ" in page
    assert "attr-strength-wrap" in page
    assert "syncAttrStrengthVisibility" in page
    assert "希望" in page
    assert "必須" in page
    assert "/attrs" in page
    assert "refreshStudentAttrs" in page
    assert "setAttrStatus" in page
    assert "is-ok" in page
    assert "未記入（→なし）" in page
    assert "campusMove: \"\"" in page
    assert "studentAttrs" in page
    assert "saveAttrs" in page
    assert "studentGroupRequests" in page
    assert "STUDENT_GROUP_REQUESTS" in page
    assert "集団・少人数申し込み" in page


def test_student_group_requests_compacts_titles_by_kind():
    day = date(2026, 12, 24)
    sessions = [
        GroupSession("講師A", "6年社会応用➀", "集団", Slot(day, 1), students=("生徒A", "生徒B")),
        GroupSession("講師A", "6年社会応用②", "集団", Slot(day, 2), students=("生徒A",)),
        GroupSession("講師B", "6年算数基礎②", "集団", Slot(day, 3), students=("生徒A",)),
        GroupSession("講師B", "6年算数基礎④", "集団", Slot(day, 4), students=("生徒A",)),
        GroupSession("講師C", "国語少人数①", "少人数", Slot(day, 2), students=("生徒A",)),
        GroupSession("講師D", "社会少①", "少", Slot(day, 3), students=("生徒B",)),
    ]
    assert student_group_requests(sessions) == {
        "生徒A": {
            "集団": ["6年社会応用➀②", "6年算数基礎②④"],
            "少人数": ["国語少人数①"],
        },
        "生徒B": {
            "集団": ["6年社会応用➀"],
            "少人数": ["社会少①"],
        },
    }


def test_compact_group_titles_joins_circled_digits():
    assert compact_group_titles(
        ["6年社会応用➀", "6年社会応用②", "6年算数基礎④", "6年算数基礎②"]
    ) == ["6年社会応用➀②", "6年算数基礎②④"]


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
