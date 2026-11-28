from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pytest

from koma.google_sheet import pull_survey_xlsx


def _minimal_xlsx(path: Path) -> bytes:
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>',
        )
        archive.writestr("xl/workbook.xml", "<workbook/>")
    return path.read_bytes()


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_pull_survey_xlsx_writes_atomically(tmp_path: Path) -> None:
    sample = tmp_path / "sample.xlsx"
    payload = _minimal_xlsx(sample)
    dest = tmp_path / "koma_experiment.xlsx"
    with patch("koma.google_sheet.urlopen", return_value=_FakeResponse(payload)):
        path = pull_survey_xlsx(dest)
    assert path == dest
    assert path.read_bytes() == payload
    assert not list(tmp_path.glob("*.part"))


def test_pull_survey_xlsx_rejects_html(tmp_path: Path) -> None:
    dest = tmp_path / "koma_experiment.xlsx"
    with patch("koma.google_sheet.urlopen", return_value=_FakeResponse(b"<html>login</html>")):
        with pytest.raises(RuntimeError, match="xlsxが取れません"):
            pull_survey_xlsx(dest)
    assert not dest.exists()
