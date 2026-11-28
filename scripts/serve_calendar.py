"""カレンダーを配り、ドラッグした移動を時間割へ書く。"""

import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from datetime import date

from koma.adjust import (
    apply_add,
    apply_change,
    apply_delete,
    apply_move,
    apply_student_attend,
    apply_swap,
    apply_teacher_duty,
    codes_payload,
    editor_may_change,
    patch_calendar_availability,
    push_student_attend_google,
    push_teacher_duty_google,
)
from koma.google_sheet import credentials_path, pull_survey_xlsx
from koma.load_survey import load_survey
from koma.locks import load_locks, locks_path, normalize_locks, save_locks
from koma.plans import calendar_url, list_plans, save_plan_as, timetable_for_plan
from koma.ng_pairs import NgRules
from koma.student_attrs import (
    apply_saved_attrs_to_survey,
    attrs_payload,
    push_attrs_and_ng_to_google,
    save_student_attrs,
    survey_path,
    teacher_may_edit_attrs,
)

root = Path("out").resolve()
survey_file = survey_path()
try:
    pull_survey_xlsx(survey_file)
    print(f"survey pulled -> {survey_file}", flush=True)
except Exception as error:
    print(f"survey pull skipped: {error}", flush=True)
print(f"google credentials: {'yes' if credentials_path() else 'no'}", flush=True)
survey = load_survey(survey_file)
file_lock = threading.Lock()


def reload_survey() -> None:
    global survey
    survey = load_survey(survey_file)


def _push_attrs_google_bg(student_name: str, values: dict, alone_teachers: list) -> None:
    """属性保存の応答を待たせず Google へ反映する。"""
    try:
        note = push_attrs_and_ng_to_google(student_name, values, alone_teachers)
        print(f"attrs google: {student_name}: {note}", flush=True)
    except Exception as error:
        print(f"attrs google failed: {student_name}: {error}", flush=True)


def _push_duty_google_bg(teacher: str, day_text: str, period: int, code: int) -> None:
    try:
        day = date.fromisoformat(day_text)
        note = push_teacher_duty_google(teacher, day, period, code)
        print(f"duty google: {teacher} {day_text} {period}: {note}", flush=True)
    except Exception as error:
        print(f"duty google failed: {teacher}: {error}", flush=True)


def _push_attend_google_bg(student: str, day_text: str, period: int, code: int) -> None:
    try:
        day = date.fromisoformat(day_text)
        note = push_student_attend_google(student, day, period, code)
        print(f"attend google: {student} {day_text} {period}: {note}", flush=True)
    except Exception as error:
        print(f"attend google failed: {student}: {error}", flush=True)


def timetable_for(spec: dict) -> Path | None:
    return timetable_for_plan(root, spec.get("plan") or "")


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        # 削除・移動後に古いカレンダーHTMLがブラウザキャッシュから復活しないようにする
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/plans":
            body = json.dumps({"plans": list_plans(root)}, ensure_ascii=False).encode("utf-8")
            self._json(200, body)
            return
        if path == "/attrs":
            # pull_survey 後にサーバーを再起動しなくても属性が古いまま残らないようにする
            reload_survey()
            body = json.dumps({"studentAttrs": attrs_payload(survey)}, ensure_ascii=False).encode("utf-8")
            self._json(200, body)
            return
        if path == "/codes":
            # write_calendar 後も /codes が起動時アンケートのまま画面を上書きしないようにする
            reload_survey()
            body = json.dumps(codes_payload(survey), ensure_ascii=False).encode("utf-8")
            self._json(200, body)
            return
        if path == "/locks":
            from urllib.parse import parse_qs, urlparse

            query = parse_qs(urlparse(self.path).query)
            plan = (query.get("plan") or [""])[0]
            body = json.dumps(load_locks(locks_path(root, plan)), ensure_ascii=False).encode("utf-8")
            self._json(200, body)
            return
        super().do_GET()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path not in {
            "/move",
            "/swap",
            "/delete",
            "/change",
            "/add",
            "/save-as",
            "/attrs",
            "/duty",
            "/attend",
            "/locks",
        }:
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        spec = json.loads(self.rfile.read(length).decode("utf-8"))
        payload: dict = {"reason": ""}
        try:
            with file_lock:
                if path == "/locks":
                    plan = str(spec.get("plan") or "")
                    saved = save_locks(locks_path(root, plan), normalize_locks(spec))
                    payload["locks"] = saved
                elif path == "/attrs":
                    reason = teacher_may_edit_attrs(survey, spec.get("editor"), spec.get("student") or "")
                    if reason:
                        payload["reason"] = reason
                    else:
                        try:
                            raw_attrs = spec.get("attrs") or {}
                            student_name = spec.get("student") or ""
                            result = save_student_attrs(
                                survey_file,
                                student_name,
                                raw_attrs,
                                complete=bool(spec.get("complete")),
                                sync_google=False,
                            )
                            apply_saved_attrs_to_survey(
                                survey,
                                student_name,
                                raw_attrs,
                                result.get("values") or {},
                                result.get("aloneTeachers") or [],
                            )
                            payload["studentAttrs"] = attrs_payload(survey)
                            if getattr(survey, "ng", None) is not None:
                                payload["ng"] = survey.ng.to_payload()
                            payload["google"] = result.get("google") or ""
                            threading.Thread(
                                target=_push_attrs_google_bg,
                                args=(
                                    student_name,
                                    result.get("values") or {},
                                    result.get("aloneTeachers") or [],
                                ),
                                daemon=True,
                            ).start()
                        except ValueError as error:
                            payload["reason"] = str(error)
                elif path == "/duty":
                    reason = editor_may_change(survey, spec.get("editor"))
                    if reason:
                        payload["reason"] = reason
                    else:
                        target = timetable_for(spec) if spec.get("deleteLessons") else None
                        if spec.get("deleteLessons") and target is None:
                            payload["reason"] = "その案の時間割がありません"
                        else:
                            reason, duty = apply_teacher_duty(target, survey, survey_file, spec)
                            payload["reason"] = reason
                            if not reason:
                                payload["duty"] = duty
                                try:
                                    patch_calendar_availability(root, survey)
                                except Exception as error:
                                    print(f"duty calendar patch failed: {error}", flush=True)
                                threading.Thread(
                                    target=_push_duty_google_bg,
                                    args=(
                                        str(duty.get("teacher") or spec.get("teacher") or ""),
                                        str(duty.get("day") or ""),
                                        int(duty.get("period") or 0),
                                        int(duty.get("code") or 0),
                                    ),
                                    daemon=True,
                                ).start()
                elif path == "/attend":
                    reason = editor_may_change(survey, spec.get("editor"))
                    if reason:
                        payload["reason"] = reason
                    else:
                        reason, attend = apply_student_attend(survey, survey_file, spec)
                        payload["reason"] = reason
                        if not reason:
                            payload["attend"] = attend
                            try:
                                patch_calendar_availability(root, survey)
                            except Exception as error:
                                print(f"attend calendar patch failed: {error}", flush=True)
                            threading.Thread(
                                target=_push_attend_google_bg,
                                args=(
                                    str(attend.get("student") or spec.get("student") or ""),
                                    str(attend.get("day") or ""),
                                    int(attend.get("period") or 0),
                                    int(attend.get("code") or 0),
                                ),
                                daemon=True,
                            ).start()
                else:
                    reason = editor_may_change(survey, spec.get("editor"))
                    if reason:
                        payload["reason"] = reason
                    elif path == "/save-as":
                        try:
                            name = save_plan_as(root, survey, spec.get("plan") or "", spec.get("name"))
                            payload["name"] = name
                            payload["path"] = calendar_url(name)
                        except ValueError as error:
                            payload["reason"] = str(error)
                    else:
                        target = timetable_for(spec)
                        if target is None:
                            reason = "その案の時間割がありません"
                        elif path == "/swap":
                            reason = apply_swap(target, survey, spec)
                        elif path == "/delete":
                            reason = apply_delete(target, spec)
                        elif path == "/change":
                            reason = apply_change(target, survey, spec)
                        elif path == "/add":
                            reason = apply_add(target, survey, spec)
                        else:
                            reason = apply_move(target, survey, spec)
                        payload["reason"] = reason
        except Exception as error:
            print(error, flush=True)
            payload["reason"] = "保存できませんでした"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._json(400 if payload.get("reason") else 200, body)

    def _json(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    os.chdir(root)
    host = "0.0.0.0"
    port = 8901
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"http://127.0.0.1:{port}/カレンダー.html", flush=True)
    try:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            lan = sock.getsockname()[0]
        print(f"同じネットワーク向け: http://{lan}:{port}/カレンダー.html", flush=True)
        plans = list_plans(root)
        if plans:
            print(f"案の例: http://{lan}:{port}/{plans[-1]}/カレンダー.html", flush=True)
    except OSError:
        print(f"同じネットワーク向け: http://このPCのIP:{port}/カレンダー.html", flush=True)
    server.serve_forever()
