"""本体の時間割とカレンダーを out/backup_日時/ へコピーする。"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path("out")
FILES = ("時間割.xlsx", "カレンダー.html", "locks.json")


def main() -> int:
    missing = [name for name in FILES[:2] if not (ROOT / name).is_file()]
    if missing:
        print("見つかりません: " + ", ".join(missing), flush=True)
        return 1
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = ROOT / f"backup_{stamp}"
    dest.mkdir(parents=False)
    for name in FILES:
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, dest / name)
            print(dest / name, flush=True)
    print(f"saved -> {dest}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
