"""カレンダーを配り、ドラッグした移動を時間割へ書く。"""

import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from koma.adjust import apply_add, apply_change, apply_delete, apply_move, apply_swap, editor_may_change
from koma.google_sheet import credentials_path, pull_survey_xlsx
from koma.load_survey import load_survey
from koma.plans import calendar_url, list_plans, save_plan_as, timetable_for_plan
from koma.ng_pairs import NgRules
from koma.student_attrs import (
    apply_saved_attrs_to_survey,
    attrs_payload,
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


def timetable_for(spec: dict) -> Path | None:
    return timetable_for_plan(root, spec.get("plan") or "")


class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/plans":
            body = json.dumps({"plans": list_plans(root)}, ensure_ascii=False).encode("utf-8")
            self._json(200, body)
            return
        if path == "/attrs":
            body = json.dumps({"studentAttrs": attrs_payload(survey)}, ensure_ascii=False).encode("utf-8")
            self._json(200, body)
            return
        super().do_GET()

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path not in {"/move", "/swap", "/delete", "/change", "/add", "/save-as", "/attrs"}:
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        spec = json.loads(self.rfile.read(length).decode("utf-8"))
        payload: dict = {"reason": ""}
        try:
            with file_lock:
                if path == "/attrs":
                    reason = teacher_may_edit_attrs(survey, spec.get("editor"), spec.get("student") or "")
                    if reason:
                        payload["reason"] = reason
                    else:
                        try:
                            raw_attrs = spec.get("attrs") or {}
                            result = save_student_attrs(
                                survey_file,
                                spec.get("student") or "",
                                raw_attrs,
                                complete=bool(spec.get("complete")),
                            )
                            apply_saved_attrs_to_survey(
                                survey,
                                spec.get("student") or "",
                                raw_attrs,
                                result.get("values") or {},
                                result.get("aloneTeachers") or [],
                            )
                            payload["studentAttrs"] = attrs_payload(survey)
                            if getattr(survey, "ng", None) is not None:
                                payload["ng"] = survey.ng.to_payload()
                            payload["google"] = result.get("google") or ""
                        except ValueError as error:
                            payload["reason"] = str(error)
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
