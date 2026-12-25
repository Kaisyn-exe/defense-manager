"""Windows x64 PyInstaller 离线目录包统一入口（答辩助手 ROUND-10 补修版）。"""

from __future__ import annotations

import os
from pathlib import Path
import sys


def _bootstrap() -> int:
    os.environ["DEFENSE_MANAGER_PACKAGED"] = "1"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if getattr(sys, "frozen", False):
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)).resolve()
    else:
        bundle_root = Path(__file__).resolve().parents[2]
    os.environ.setdefault("DEFENSE_MANAGER_BUNDLE_ROOT", str(bundle_root))
    os.environ.setdefault("DEFENSE_MANAGER_RESOURCE_DIR", str(bundle_root / "resources"))

    from desktop_app_11_header.__main__ import main

    return main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(_bootstrap())
