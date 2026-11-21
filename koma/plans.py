"""out 直下の案フォルダ。時間割.xlsx があるものだけを案として扱う。"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from koma.adjust import slot_facts
from koma.calendar_html import closed_marks, group_kind_map, request_lines, write_calendar
from koma.model import Survey

_TIMETABLE = "時間割.xlsx"
_CALENDAR = "カレンダー.html"
_SAFE_NAME = re.compile(r"^[^\\/:*?\"<>|\s]+$")
_AN_NUMBER = re.compile(r"^案(\d+)$")


def is_plan_name(name: str) -> bool:
    """案フォルダ名として使ってよいか。_始まりや親参照は不可。"""
    if not name or name in {".", ".."}:
        return False
    if name.startswith("_") or name.startswith("."):
        return False
    if "/" in name or "\\" in name or "\0" in name:
        return False
    if Path(name).name != name:
        return False
    return bool(_SAFE_NAME.match(name))


def _plan_key(name: str) -> tuple:
    matched = _AN_NUMBER.match(name)
    if matched:
        return (0, int(matched.group(1)))
    return (1, name)


def list_plans(root: Path) -> list[str]:
    """時間割.xlsx がある直下フォルダ名。"""
    root = root.resolve()
    names: list[str] = []
    if not root.is_dir():
        return names
    for child in root.iterdir():
        if not child.is_dir() or not is_plan_name(child.name):
            continue
        if (child / _TIMETABLE).is_file():
            names.append(child.name)
    return sorted(names, key=_plan_key)


def plan_folder(root: Path, name: str) -> Path | None:
    """root 直下の安全な案フォルダ。だめなら None。"""
    if not is_plan_name(name):
        return None
    root = root.resolve()
    folder = (root / name).resolve()
    if folder.parent != root:
        return None
    return folder


def timetable_for_plan(root: Path, plan: str) -> Path | None:
    """空の plan は本体の時間割。名前付きは案フォルダ内。なければ None。"""
    root = root.resolve()
    if not plan:
        path = root / _TIMETABLE
        return path if path.is_file() else None
    folder = plan_folder(root, plan)
    if folder is None:
        return None
    path = folder / _TIMETABLE
    return path if path.is_file() else None


def next_plan_name(root: Path) -> str:
    taken = set(list_plans(root))
    index = 1
    while f"案{index}" in taken:
        index += 1
    return f"案{index}"


def save_plan_as(root: Path, survey: Survey, source_plan: str, new_name: str | None = None) -> str:
    """いまの案を新フォルダへコピーし、カレンダーHTMLも新案名で書き出す。"""
    root = root.resolve()
    name = (new_name or "").strip() or next_plan_name(root)
    if not is_plan_name(name):
        raise ValueError("案の名前が使えません")
    destination = plan_folder(root, name)
    if destination is None:
        raise ValueError("案の名前が使えません")
    if destination.exists():
        raise ValueError("その案はもうあります")

    source = timetable_for_plan(root, source_plan or "")
    if source is None:
        raise ValueError("コピー元の時間割がありません")

    destination.mkdir(parents=False)
    try:
        shutil.copy2(source, destination / _TIMETABLE)
        write_calendar(
            destination / _TIMETABLE,
            destination / _CALENDAR,
            closed_marks(survey),
            request_lines(survey.students),
            slot_facts(survey),
            plan=name,
            group_kinds=group_kind_map(survey),
        )
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return name


def calendar_url(plan: str) -> str:
    if not plan:
        return f"/{_CALENDAR}"
    return f"/{plan}/{_CALENDAR}"
