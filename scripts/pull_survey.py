"""Googleシートを %TEMP%\\koma_experiment.xlsx へ取り込む。"""

from pathlib import Path

from koma.google_sheet import credentials_path, pull_survey_xlsx, sheet_id


def main() -> None:
    path = pull_survey_xlsx()
    cred = credentials_path()
    print(path)
    print(f"sheet={sheet_id()}")
    print(f"credentials={'あり' if cred else 'なし'}")
    print(f"bytes={Path(path).stat().st_size}")


if __name__ == "__main__":
    main()
