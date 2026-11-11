"""Googleシート連携。認証ファイルと取り込み先パスをまとめる。"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.request import urlretrieve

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


def pull_survey_xlsx(destination: Path | None = None) -> Path:
    """公開エクスポートURLからアンケートxlsxを取り込む。"""
    target = destination or survey_path()
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id()}/export?format=xlsx"
    urlretrieve(url, target)
    return target
