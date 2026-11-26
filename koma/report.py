"""読み込み結果の確認と、校舎が確定した非常勤の全期間配置。"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, request_lines, write_calendar
from koma.campuses import decide_online_campus, resolve_ambiguous_face_campuses
from koma.load_survey import load_survey
from openpyxl import Workbook

from koma.model import FaceStatus, Mode, Placement, Role, Slot, SolveResult, Student, Survey, Teacher
from koma.staff_calendar import course_days, max_work_streak, solve_staff_calendar
from koma.solve import (
    collect_known_slots,
    contracts_for_teacher,
    expand_lessons,
    fair_lesson_order_key,
    feasible_slots,
    group_holds,
    horizon_between,
    lesson_choice_key,
    solve,
    student_placement_counts,
)
from koma.spread import build_spread_profiles

FACE_LABEL = {
    FaceStatus.FIXED: "1校舎に確定",
    FaceStatus.AMBIGUOUS: "複数校舎が残り未確定",
    FaceStatus.NO_OVERLAP: "生徒と講師の校舎が交差しない",
    FaceStatus.CAMPUS_UNSET: "講師の出向校舎が未入力",
    FaceStatus.TEACHER_UNKNOWN: "名簿の講師に一致しない",
    FaceStatus.TEACHER_AMBIGUOUS: "同姓が複数いて一致しない",
}


def build_report(survey: Survey):
    lines: list[str] = []
    course = survey.course
    lines.append(f"講習: {course.name} {course.start.isoformat()} から {course.end.isoformat()}")
    lines.append(f"社員公休回数: {course.employee_holiday_count}（常勤だけ。非常勤には置かない）")
    lines.append("")
    lines.append("講師名簿")
    role_counts = Counter(teacher.role.value for teacher in survey.teachers)
    lines.append("  " + "、".join(f"{role} {count}人" for role, count in role_counts.items()))
    for teacher in survey.teachers:
        duty = "、".join(
            f"{campus}({'鍵' if duty.can_unlock else '鍵なし'})"
            for campus, duty in teacher.duties.items()
        ) or "未入力"
        availability = "出勤希望あり" if teacher.availability is not None else "出勤希望なし"
        lines.append(f"  {teacher.role.value} {teacher.name}: {duty} / {availability}")
    lines.append("")
    lines.append("読み込み時の注意")
    if survey.warnings:
        lines.extend(f"  {warning}" for warning in survey.warnings)
    else:
        lines.append("  なし")
    lines.append("")
    face_contracts = [contract for student in survey.students for contract in student.contracts if contract.mode == Mode.FACE]
    lines.append(f"対面契約 {len(face_contracts)} 件の校舎")
    status_counts = Counter(contract.face_status for contract in face_contracts)
    for status, count in status_counts.most_common():
        lines.append(f"  {FACE_LABEL[status]}: {count}")
    unknown_names = Counter(
        contract.teacher_name
        for contract in face_contracts
        if contract.face_status == FaceStatus.TEACHER_UNKNOWN
    )
    if unknown_names:
        lines.append("  名簿にいない講師名:")
        for name, count in unknown_names.most_common(20):
            lines.append(f"    {name or '（空欄）'}: 対面契約 {count}")
    ambiguous_names = Counter(
        contract.teacher_name
        for contract in face_contracts
        if contract.face_status == FaceStatus.TEACHER_AMBIGUOUS
    )
    if ambiguous_names:
        lines.append("  一人に決められない講師名:")
        for name, count in ambiguous_names.most_common(20):
            lines.append(f"    {name}: 対面契約 {count}")
    unset_names = Counter(
        contract.teacher.name
        for contract in face_contracts
        if contract.face_status == FaceStatus.CAMPUS_UNSET and contract.teacher is not None
    )
    if unset_names:
        lines.append("  出向校舎が空欄の講師:")
        for name, count in unset_names.most_common(20):
            lines.append(f"    {name}: 対面契約 {count}")
    lines.append("")
    lines.append("集団・少人数（すべてオンライン。この時間の講師に個別は置かない）")
    lines.append("  受講コマは連続上限・1日上限・連コマNGに数える。対面の個別と隣り合うときは間を1限空ける。")
    lines.append(
        "  校舎移動は隣コマ禁止（間に1限必要）。1日の移動は最大1回。往復や3校舎またぎは不可。"
        "移動は大きく減点し、同じ日・同じ校舎にコマが重なるほど加点して校舎デーを厚くする。"
        "同日の対面校と違う校でのOLも減点する。"
    )
    if survey.group_sessions:
        for session in sorted(survey.group_sessions, key=lambda item: (item.slot.day, item.slot.period, item.teacher_name)):
            who = "、".join(session.students) or "受講者なし"
            lines.append(
                f"  {session.teacher_name} {session.title}（{session.kind}） "
                f"{session.slot.day.month}/{session.slot.day.day} {session.slot.period}限 {who}"
            )
    else:
        lines.append("  読めた予定はありません")
    resolve_notes = resolve_ambiguous_face_campuses(survey)
    survey.warnings.extend(resolve_notes)
    lines.append("")
    lines.append("常勤の公休と個別（先に置く）")
    staff_lines, holidays, staff_placements = _staff_section(survey, None)
    lines.extend(staff_lines)
    lines.append("")
    lines.append("確定校舎の非常勤を全期間で配置（常勤在籍のあと）")
    part_lines, part_result = _solve_section(survey, fixed_extra=list(staff_placements or []))
    lines.extend(part_lines)
    if resolve_notes:
        lines.append("")
        lines.append("対面校舎の自動確定")
        lines.extend(f"  {note}" for note in resolve_notes)
    lines.append("")
    lines.append("時間割ファイル: out/時間割.xlsx")
    text = "\n".join(lines) + "\n"
    return text, part_result, holidays, staff_placements


def _eligible_teachers(survey: Survey) -> list[Teacher]:
    return [
        teacher
        for teacher in survey.teachers
        if teacher.role == Role.PART_TIME and teacher.duties and teacher.availability is not None
    ]


def _blocked_slots(survey: Survey) -> dict[str, set[Slot]]:
    blocked: dict[str, set[Slot]] = {}
    for session in survey.group_sessions:
        if session.teacher is None:
            continue
        blocked.setdefault(session.teacher.name, set()).add(session.slot)
    return blocked


def _solve_section(
    survey: Survey,
    seed: int = 1,
    *,
    fixed_extra: list[Placement] | None = None,
) -> tuple[list[str], SolveResult | None]:
    teachers = _eligible_teachers(survey)
    if not teachers:
        return ["  担当校舎と出勤希望が揃った非常勤がいないため、求解していません。"], None
    slots = collect_known_slots(survey)
    horizon = horizon_between(survey.course.start, survey.course.end, slots)
    if not horizon:
        return ["  日時列がありません。"], None
    students = {student.name: student for student in survey.students}
    blocked = _blocked_slots(survey)
    # 常勤も含め、鍵制約・付き添いで参照できるようにする
    by_teacher = {teacher.name: teacher for teacher in survey.teachers}
    lessons = []
    for teacher in teachers:
        contracts = [
            contract
            for contract in contracts_for_teacher(survey, teacher.name)
            if (contract.mode == Mode.FACE and contract.face_status == FaceStatus.FIXED) or contract.mode == Mode.ONLINE
        ]
        lessons.extend(expand_lessons(contracts, allow_online_campus_choice=True))
    candidates: dict[str, list[Slot]] = {}
    for lesson in lessons:
        teacher = by_teacher[lesson.teacher]
        assert teacher.availability is not None
        candidates[lesson.id] = feasible_slots(
            lesson,
            students[lesson.student],
            teacher.availability,
            horizon,
            blocked.get(lesson.teacher),
        )
    limits = {student.name: student.limits for student in survey.students}
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    fixed: list[Placement] = list(group_holds(survey.group_sessions))
    if fixed_extra:
        fixed.extend(fixed_extra)
    placements: list[Placement] = []
    grouped: dict[str, list] = {}
    for lesson in lessons:
        grouped.setdefault(lesson.teacher, []).append(lesson)
    for teacher_name, own in sorted(grouped.items(), key=lambda item: len(item[1]), reverse=True):
        teacher = by_teacher[teacher_name]
        free_holes = 1 if teacher.max_wait_total is None else teacher.max_wait_total
        # 校舎候補の並列レッスンは同じチャンクに入れる
        unique: list = []
        seen_keys: set[str] = set()
        for lesson in own:
            key = lesson_choice_key(lesson.id)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            unique.append(lesson)
        remaining = list(unique)
        while remaining:
            counts = student_placement_counts(fixed)
            remaining.sort(key=lambda lesson: fair_lesson_order_key(lesson, counts, candidates))
            keys: list[str] = []
            seen: set[str] = set()
            for lesson in remaining:
                key = lesson_choice_key(lesson.id)
                if key in seen:
                    continue
                seen.add(key)
                keys.append(key)
                if len(keys) >= 36:
                    break
            keyset = set(keys)
            remaining = [lesson for lesson in remaining if lesson_choice_key(lesson.id) not in keyset]
            chunk = [lesson for lesson in own if lesson_choice_key(lesson.id) in keyset]
            placed = solve(
                chunk,
                {lesson.id: candidates[lesson.id] for lesson in chunk},
                time_limit_seconds=12,
                seed=seed,
                limits=limits,
                fixed=fixed,
                spread=spread,
                online_desks=survey.course.online_desk_limits,
                teachers=by_teacher,
                students={item.name: item for item in survey.students},
                ng=getattr(survey, "ng", None),
                gap_free_holes=free_holes,
            )
            placements.extend(placed.placements)
            fixed.extend(placed.placements)
    placed_keys = {lesson_choice_key(item.lesson.id) for item in placements}
    unplaced = []
    seen_unplaced: set[str] = set()
    for lesson in lessons:
        key = lesson_choice_key(lesson.id)
        if key in placed_keys or key in seen_unplaced:
            continue
        seen_unplaced.add(key)
        unplaced.append(lesson)
    result = SolveResult(
        placements=sorted(placements, key=lambda item: (item.slot.day, item.slot.period, item.lesson.student)),
        unplaced=unplaced,
        status_name="FEASIBLE",
        placed_count=len(placements),
    )
    placed_on_block = [
        placement
        for placement in result.placements
        if placement.slot in blocked.get(placement.lesson.teacher, set())
    ]
    lines = [
        f"  期間: {survey.course.start.isoformat()} から {survey.course.end.isoformat()} の {len(horizon)} コマ枠",
        f"  対象講師: {len(teachers)}人。社員・校長と、校舎または出勤希望が未入力の非常勤は入れていません。",
        f"  配置対象コマ: {len(lessons)}",
        f"  結果: {result.status_name} 配置 {result.placed_count} 未配置 {len(result.unplaced)}",
        "  対面は生徒と講師の校舎交差で決める。交差が複数なら空き・鍵・社員出向を見て1校舎に確定してから組む。",
        "  オンラインは生徒の校舎制限を見ない。講師の出向校舎のどれかで実施し、対面で使う校舎があればそこを優先する。",
        "  鍵なし（出向のみ）の非常勤は、同校舎に鍵あけ可能な講師が在籍している時限だけ対面・OLを置く。社員は授業の幅を最低6コマに広げ、コマが無い出勤日は3〜8限在籍。鍵あけ可の非常勤はコマからコマまで。",
        "  生徒属性の空欄はデフォルト行で埋め、各生徒の行に書いた値を優先します。",
        "  集団・少人数の受講は生徒の埋まりです。対面の個別とは1限空け、オンラインの個別とは空けません。",
        *[
            f"  {warning}"
            for warning in survey.warnings
            if warning.startswith("集団・少人数") or warning.startswith("生徒属性: デフォルト")
        ],
        f"  散らす生徒: {sum(profile.scatter for profile in spread.values())}人。"
        f"ほどほど: {sum(not profile.scatter and not profile.pack for profile in spread.values())}人。"
        f"固める: {sum(profile.pack for profile in spread.values())}人。",
        "  通塾頻度が空欄かほどほどなら、希望が期間の半分以下で通える日が足り、希望÷空枠が0.7以下の生徒は1日1コマにします。散らすと書いた生徒は同じです。固めると書いた生徒は、1日上限まで同じ日にまとめ、上限を超える分は別の日へ置きます。ほどほどの生徒は、別の科目と組めるところを先に使い、同じ科目が余ったら別の日へ1コマずつ散らします。散らせない分だけ同じ日に残します。",
        "  連続上限か1日上限が空欄の生徒は、まず2コマまでで置き、入りきらない分だけ増やします。数字がある生徒はその数を超えません。未記入のときの1日の目安は4コマで、4より大きい記入があればその数で組みます。",
        "  同一科目は1日あたり最大2コマまで（対面とOLを合計）。3コマ以上同じ科目を同じ日に置きません。",
        "  配置後の再埋めでは、講師の空きへ既存コマを寄せて空いた枠に未配置を入れ、寄せ・入れ替えのあともう一度空きへ直埋めと局所入れ替えを試します。",
        "  既存コマを固定した再埋めだけなら scripts/refill_only.py。🔑で確定した講師を残し未ロック講師だけ組み直すなら scripts/rebuild_unlocked.py（locks.json 連携）。",
        "  空きコマ上限は対面同士の限界です。空欄なら対面のあいだは1コマまで。0は空きなし、最大は6です。対面とOL、またはOL同士のあいだは、上限と5の大きい方まで空けてよいとします。",
        "  コマ間自習は希望です。1 や 0-1・1-2 のように書きます。上限を超える希望は効きません。",
        "  通塾が散らすでコマ間自習が1なら、日を散らしつつ、同じ日に続くときは1コマ空ける希望です（同日に引き寄せません）。",
        "  対面OL優先は 対面 / OL / mix。どちらでもよいが寄せたいときの弱い希望です。mixは対面の日とOLの日を適度に使います。",
        "  時間帯一定は 1-8 や 2-5 のように書く。その範囲で、できれば同じ時限に揃える弱い希望です（ばらけるより 2,2,3,2 のような並びを優先）。",
        "  どちらも空枠の多い週へ分け、期限日は希望ならその日までに寄せ、必須なら守ります。",
        "  希望曜日と希望時間帯は、入るならそこを優先します。講師の空きを埋める必要があれば、そちらを優先します。",
        "  非常勤の希望時間帯・待機可能間コマ・合計待機コマは講師属性から読み、希望時間帯は弱く寄せ、間コマは上限、合計待機は目安の空き数として使います。",
        "  NG組合せの二人きり対面NGは、同校舎同時限に他の対面講師か在籍社員がいれば可。顔合わせNGは同一校舎同時限の対面を禁じる。オンラインは見ない。",
        "  講師属性が非常勤かつ男で、生徒属性が女の対面も同じ付き添いが必要（NG組合せに名前がなくても適用。社員・校長・管理は対象外）。",
        "  必ず入れる日程は必須、出来れば入れる日程は弱い希望です。日付だけでよく、時限・科目・講師・対面かOL・校舎は決まっているものだけ書きます。複数は読点かカンマでつなぎます。",
        "  日程に 12/29 2コマ と書いたときは、その日に2コマ入れる希望として読みます（期間と同じ扱い）。",
        "  必ず入れる期間／出来れば入れる期間は、12/25-12/31 3コマ 算数 のように期間とコマ数を書きます。同一期間に複数条件も可。必須は必ず、出来ればは弱く寄せます。",
        "  現状の担当講師は、算数:千葉　誠 対面 四谷校　国語:太田　陽光 対面 麻布十番校 のように書く。同じ科目を2人で持つときは 算数:A講師 対面 四谷校　B講師 対面 お茶の水校 のように続ける。組む講師は基本この列（と複数担当）。普段やっていない科目でアンケートにだけ講師が書いてあるときは、その講師を自動許可し、同じ生徒の他科目でその講師が使う校舎があればそこに寄せる。科目に1人ならOL希望も同じ講師で組む。",
        "  コマ増減は 国語＋2,算数-1 や 各＋1 のように書く。プラスは希望に足す。マイナスは本組の希望から先に外し、再埋めで空きがあれば足し戻す。",
        "  同一科目複数担当割り当ては、コマ数の按分用。算数:吉岡3,江田6 や 国語:吉野 OL 2 森 対面 3 のように書く。合計が希望と違うときは比率で分け、片方の講師だけ書いてあるときは記入分を優先し残りをアンケートの講師へ回す。対面/OLを書いたときはそのコマを優先し、余りをアンケートの講師へ分ける。",
        "  講師は、充足が半分を超える社員だけ空き1コマから詰める。7コマの日の隙間は、生徒を週へ散らす点より重くする。それより少ない社員は空き5コマと6コマだけを見る。授業を1つ落とすよりは間が空いても置く。",
        "  置き終わったあと、7コマ以上の日を減らします。6コマ以内で空きが1コマだけの日は潰しません。空きが2コマ以上続く日には、7コマ以上の日から授業を移して埋めます。",
        "  コマが半分以下の講師は、同じ科目が新たに隣り合わず、家庭の待機が増えないときだけ動かします。半分を超える社員は、家庭の空き上限の中で、長い日が減る方を優先します。",
        "  講師の固まりは、終わる時刻が8限に寄るように後ろへずらします。半分を超える社員は、長い日を減らしたあともう一度ずらします。その限が空いていない生徒は動かしません。",
        "  オンラインは校舎ごとの最大OL卓数を超えないように置きます。卓はオンライン講師1人で1つ、加えて対面の直前／直後に校舎でOLを受ける生徒も1卓使います。",
        "  組順は常勤を先に置き、その在籍を前提に鍵なし非常勤を組む。",
        "  対面とオンラインの連続（校舎でのOL受講）は基本的に避けます。希望コマが多く空枠が少ない家庭（散らさない判定）は、やむを得ず連続してもよいとします。",
        "  前後倒しがありの生徒は、講習期間の前後に少し逃がせる前提で、競合時は最大3コマまで不足を許容し優先度を下げます（大量の未配置は避けます）。",
        "  期限科目の列はないので、期限は全科目にかけています。ほどほど以外は、同じ科目が隣になるのを今の時限の中で減らし、通う日は増やしません。ほどほどの余りは別の日へ散らし、散らせない分だけ同じ日に残します。連コマNGに書いた科目は禁止です。",
        "  同じ科目の連コマは弱く避け、できれば違う科目を隣に並べます。",
        "  連続希望科目は 国語 四谷校,算数 四谷校 のように書く。校舎を省略して 算数,国語 でも可。連コマになるとき、書いた科目どうしが隣に並ぶ弱い希望です（校舎指定時はその校舎）。",
        f"  集団日程と重なった個別: {len(placed_on_block)}",
        "",
        "  講師ごと",
    ]
    placed_by_teacher = Counter(placement.lesson.teacher for placement in result.placements)
    demand_by_teacher = Counter(lesson.teacher for lesson in lessons)
    for teacher in teachers:
        demand = demand_by_teacher[teacher.name]
        if demand == 0:
            continue
        lines.append(f"    {teacher.name}: 対象 {demand} 配置 {placed_by_teacher[teacher.name]}")
    no_slot = Counter()
    contested = Counter()
    for lesson in result.unplaced:
        key = (lesson.student, lesson.teacher, lesson.subject, "対面" if lesson.mode == Mode.FACE else "オンライン")
        if candidates[lesson.id]:
            contested[key] += 1
        else:
            no_slot[key] += 1
    lines.append("")
    lines.append("  希望日時が一度も一致しない未配置")
    if no_slot:
        for key, count in no_slot.most_common(20):
            lines.append(f"    {key[0]} / {key[1]} / {key[2]} {key[3]}: {count}")
        if len(no_slot) > 20:
            lines.append(f"    ほか {len(no_slot) - 20} 件")
    else:
        lines.append("    なし")
    lines.append("  空いている時間はあるが、同時刻の他授業と重なって未配置")
    if contested:
        for key, count in contested.most_common(15):
            lines.append(f"    {key[0]} / {key[1]} / {key[2]} {key[3]}: {count}")
        if len(contested) > 15:
            lines.append(f"    ほか {len(contested) - 15} 件")
    else:
        lines.append("    なし")
    busiest = Counter((placement.lesson.student, placement.slot.day) for placement in result.placements)
    lines.append("  1日の配置が多い生徒")
    for (student_name, day), count in busiest.most_common(5):
        lines.append(f"    {student_name} {day.month}/{day.day}: {count}コマ")
    return lines, result


def _full_time_teachers(survey: Survey) -> list[Teacher]:
    return [
        teacher
        for teacher in survey.teachers
        if teacher.role in (Role.EMPLOYEE, Role.PRINCIPAL, Role.MANAGER)
    ]


def _staff_section(survey: Survey, part_result: SolveResult | None) -> list[str]:
    teachers = _full_time_teachers(survey)
    if not teachers:
        return ["  常勤がいないため、公休は組んでいません。"], {}, []
    days = course_days(survey.course.start, survey.course.end)
    horizon = [
        Slot(day, period)
        for day in days
        for period in range(1, 9)
    ]
    students = {student.name: student for student in survey.students}
    blocked = _blocked_slots(survey)
    group_days = {
        teacher.name: {slot.day for slot in blocked.get(teacher.name, set())}
        for teacher in teachers
    }
    holds = group_holds(survey.group_sessions)
    taken = {(item.lesson.student, item.slot) for item in holds}
    fixed = list(holds)
    if part_result is not None:
        taken.update((placement.lesson.student, placement.slot) for placement in part_result.placements)
        fixed.extend(part_result.placements)
    limits = {student.name: student.limits for student in survey.students}
    spread = build_spread_profiles(survey.students, survey.course.start, survey.course.end)
    lessons_by_teacher: dict[str, list] = {}
    for teacher in teachers:
        contracts = [
            contract
            for contract in contracts_for_teacher(survey, teacher.name)
            if (contract.mode == Mode.FACE and contract.face_status == FaceStatus.FIXED) or contract.mode == Mode.ONLINE
        ]
        lessons_by_teacher[teacher.name] = expand_lessons(
            contracts, allow_online_campus_choice=True
        )
    lessons = [lesson for chunk in lessons_by_teacher.values() for lesson in chunk]
    open_availability = {slot: 1 for slot in horizon}
    names = [teacher.name for teacher in teachers]
    holiday_result = solve_staff_calendar(
        days,
        names,
        survey.course.employee_holiday_count,
        group_days,
        time_limit_seconds=10,
        regular_weekdays={teacher.name: set(teacher.regular_holidays) for teacher in teachers},
        designated_holidays={teacher.name: set(teacher.designated_holidays) for teacher in teachers},
    )
    lines = [
        "  社員・校長・管理を常勤とする。非常勤には公休も7連勤制限も置いていない。",
        f"  期間: {days[0].isoformat()} から {days[-1].isoformat()} の {len(days)} 日。",
        "  講師属性の通常公休は期間外の休みで、期間直前直後の曜日も連勤に数える。指定公休は期間内で固定する。",
        f"  公休: 1人ちょうど {survey.course.employee_holiday_count} 日。集団・少人数の日は公休にしない。",
        "  対面校舎は交差の確定／自動確定後の校舎。OLは出向校舎から選ぶ。",
        f"  公休の結果: {holiday_result.status_name}",
    ]
    if holiday_result.status_name not in ("OPTIMAL", "FEASIBLE"):
        lines.append("  公休6日と7連勤禁止を同時に満たす解はありません。")
        return lines, {}, []
    lines.append("")
    lines.append("  公休")
    holiday_sets: dict[str, set] = {}
    for teacher in teachers:
        holidays = holiday_result.holidays.get(teacher.name, [])
        holiday_sets[teacher.name] = set(holidays)
        streak = max_work_streak(
            days,
            holiday_sets[teacher.name],
            regular_weekdays=set(teacher.regular_holidays),
            pad=6 if teacher.regular_holidays else 0,
        )
        shown = "、".join(f"{day.month}/{day.day}" for day in holidays)
        lines.append(f"    {teacher.name}: {shown}（最大連勤 {streak}）")
    placed_by_teacher: Counter[str] = Counter()
    staff_placements: list = []
    demand_by_teacher = Counter(lesson.teacher for lesson in lessons)
    for teacher in sorted(teachers, key=lambda item: demand_by_teacher[item.name], reverse=True):
        own = lessons_by_teacher[teacher.name]
        if not own:
            continue
        work_horizon = [slot for slot in horizon if slot.day not in holiday_sets[teacher.name]]
        own_candidates = {}
        for lesson in own:
            student = students.get(lesson.student)
            if student is None:
                own_candidates[lesson.id] = []
                continue
            own_candidates[lesson.id] = [
                slot
                for slot in feasible_slots(
                    lesson,
                    student,
                    open_availability,
                    work_horizon,
                    blocked.get(teacher.name),
                )
                if (lesson.student, slot) not in taken
            ]
        placed = solve(
            own,
            own_candidates,
            time_limit_seconds=12,
            limits=limits,
            fixed=fixed,
            spread=spread,
            online_desks=survey.course.online_desk_limits,
            teachers={item.name: item for item in survey.teachers},
            students={item.name: item for item in survey.students},
            ng=getattr(survey, "ng", None),
        )
        placed_by_teacher[teacher.name] = placed.placed_count
        staff_placements.extend(placed.placements)
        fixed.extend(placed.placements)
        taken.update((item.lesson.student, item.slot) for item in placed.placements)
    lines.append("")
    lines.append("  個別（公休を先に固定してから配置）")
    for teacher in teachers:
        demand = demand_by_teacher[teacher.name]
        if demand == 0:
            continue
        lines.append(f"    {teacher.name}: 対象 {demand} 配置 {placed_by_teacher[teacher.name]}")
    lines.append(f"  個別合計: {sum(placed_by_teacher.values())} / {len(lessons)}")
    return lines, holiday_result.holidays, staff_placements


def students_by_name(survey: Survey) -> dict[str, Student]:
    return {student.name: student for student in survey.students}


_WEEKDAYS = "月火水木金土日"


def _write_rows(sheet, rows: list[tuple]) -> None:
    sheet.append(("区分", "講師", "日付", "曜日", "時限", "生徒", "科目", "形態", "校舎"))
    for row in rows:
        sheet.append(row)


def _placement_row(kind: str, placement: Placement) -> tuple:
    lesson = placement.lesson
    day = placement.slot.day
    mode = "対面" if lesson.mode == Mode.FACE else "オンライン"
    return (
        kind,
        lesson.teacher,
        day.isoformat(),
        _WEEKDAYS[day.weekday()],
        placement.slot.period,
        lesson.student,
        lesson.subject,
        mode,
        lesson.campus,
    )


def write_empty_timetable(path: Path) -> None:
    """コマを組む前の空の時間割ブック。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    sheet = book.active
    sheet.title = "時間割"
    _write_rows(sheet, [])
    sheet.auto_filter.ref = sheet.dimensions
    sheet.freeze_panes = "A2"
    for column in ("A", "B", "C", "F", "G"):
        sheet.column_dimensions[column].width = 18
    book.save(path)


def write_timetable(
    path: Path,
    survey: Survey,
    part_result: SolveResult | None,
    holidays: dict[str, list],
    staff_placements: list[Placement],
) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "時間割"
    rows: list[tuple] = []
    if part_result is not None:
        rows.extend(_placement_row("非常勤個別", item) for item in part_result.placements)
    rows.extend(_placement_row("常勤個別", item) for item in staff_placements)
    for session in survey.group_sessions:
        day = session.slot.day
        people = session.students or ("",)
        campus = decide_online_campus(session.teacher) or ""
        for student_name in people:
            rows.append(
                (
                    session.kind or "集団",
                    session.teacher_name,
                    day.isoformat(),
                    _WEEKDAYS[day.weekday()],
                    session.slot.period,
                    student_name,
                    session.title,
                    "オンライン",
                    campus,
                )
            )
    for teacher, days_off in holidays.items():
        for day in days_off:
            rows.append(("公休", teacher, day.isoformat(), _WEEKDAYS[day.weekday()], "", "", "", "", ""))
    rows.sort(key=lambda row: (row[1], row[2], row[4] if row[4] != "" else 0, row[0]))
    _write_rows(sheet, rows)
    sheet.auto_filter.ref = sheet.dimensions
    sheet.freeze_panes = "A2"
    for column in ("A", "B", "C", "F", "G"):
        sheet.column_dimensions[column].width = 18
    book.save(path)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--xlsx", required=True)
    parser.add_argument("--out", default="out/report.txt")
    parser.add_argument("--timetable", default="out/時間割.xlsx")
    args = parser.parse_args()
    survey = load_survey(args.xlsx)
    report, part_result, holidays, staff_placements = build_report(survey)
    destination = Path(args.out)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(report, encoding="utf-8")
    timetable = Path(args.timetable)
    write_timetable(timetable, survey, part_result, holidays, staff_placements)
    calendar = timetable.with_name("カレンダー.html")
    write_calendar(
        timetable,
        calendar,
        closed_marks(survey),
        request_lines(survey.students),
        slot_facts(survey),
        group_kinds=group_kind_map(survey),
    )
    print(destination)
    print(timetable)
    print(calendar)


if __name__ == "__main__":
    main()
