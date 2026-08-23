from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    if getattr(sys, "frozen", False):
        resource_root = Path(sys.executable).resolve().parent
        os.environ.setdefault("MEDIACRAWLER_DATA_ROOT", str(resource_root / "data"))
        os.environ.setdefault("MEDIACRAWLER_ENGINE_ROOT", str(resource_root / "engine"))

    from backend.api import main as run_backend

    run_backend()


if __name__ == "__main__":
    main()
