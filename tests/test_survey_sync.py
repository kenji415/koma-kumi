from pathlib import Path
from unittest.mock import patch

import pytest

from koma.survey_sync import export_url, pull_survey, sheet_id, survey_path


def test_export_url_uses_sheet_id():
    assert sheet_id() in export_url()
    assert export_url().endswith("/export?format=xlsx")


def test_pull_survey_writes_xlsx(tmp_path, monkeypatch):
    dest = tmp_path / "koma_experiment.xlsx"
    monkeypatch.setenv("TEMP", str(tmp_path))
    payload = b"PK" + b"0" * 1200

    class FakeResponse:
        def read(self):
            return payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with patch("koma.survey_sync.urllib.request.urlopen", return_value=FakeResponse()):
        path = pull_survey(destination=dest)
    assert path == dest
    assert path.read_bytes() == payload
    assert survey_path() == Path(tmp_path) / "koma_experiment.xlsx"


def test_pull_survey_rejects_html_error_page(tmp_path):
    dest = tmp_path / "koma_experiment.xlsx"

    class FakeResponse:
        def read(self):
            return b"<html>login</html>"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with patch("koma.survey_sync.urllib.request.urlopen", return_value=FakeResponse()):
        with pytest.raises(RuntimeError, match="xlsxが取れません"):
            pull_survey(destination=dest)
