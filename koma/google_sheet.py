"""Googleシート連携。認証ファイルと取り込み先パスをまとめる。"""

from __future__ import annotations

import os
import tempfile
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

DEFAULT_SHEET_ID = "1y4b_dzQ9M26Or4urpH5lH7ahKkWuQfCITSK78uotF6M"
_ROOT = Path(__file__).resolve().parents[1]
_CREDENTIAL_NAMES = ("credentials.json", "google_credentials.json")


def survey_path() -> Path:
    return Path(os.environ["TEMP"]) / "koma_experiment.xlsx"


def credentials_path() -> Path | None:
    env = os.environ.get("KOMA_GOOGLE_CREDENTIALS", "").strip()
    if env and Path(env).is_file():
        return Path(env)
    for name in _CREDENTIAL_NAMES:
        path = _ROOT / name
        if path.is_file():
            return path
    return None


def sheet_id() -> str:
    return os.environ.get("KOMA_SHEET_ID", DEFAULT_SHEET_ID).strip() or DEFAULT_SHEET_ID


def export_url() -> str:
    return f"https://docs.google.com/spreadsheets/d/{sheet_id()}/export?format=xlsx"


def _validate_xlsx(path: Path) -> None:
    data = path.read_bytes()
    if len(data) < 100 or not data.startswith(b"PK"):
        raise RuntimeError("xlsxが取れません（中身がExcelではありません）")
    head = data[:200].lower()
    if b"<html" in head or b"<!doctype" in head:
        raise RuntimeError("xlsxが取れません（HTMLが返りました）")
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if not names:
                raise RuntimeError("xlsxが壊れています（中身が空）")
            for name in names:
                archive.read(name)
    except zipfile.BadZipFile as error:
        raise RuntimeError(f"xlsxが壊れています: {error}") from error
    except UnicodeDecodeError as error:
        raise RuntimeError(f"xlsxが壊れています: {error}") from error


def pull_survey_xlsx(destination: Path | None = None) -> Path:
    """公開エクスポートURLからアンケートxlsxを取り込む。

    一時ファイルへ落として検証してから置き換える（同時取り込みでの破損を防ぐ）。
    """
    target = Path(destination or survey_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    request = Request(export_url(), headers={"User-Agent": "koma-kumi/1.0"})
    with urlopen(request, timeout=180) as response:
        payload = response.read()
    fd, tmp_name = tempfile.mkstemp(
        prefix="koma_experiment_",
        suffix=".xlsx.part",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        _validate_xlsx(tmp_path)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target
