from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path


def main() -> None:
    if getattr(sys, "frozen", False):
        resource_root = Path(sys.executable).resolve().parent
        os.environ.setdefault("MEDIACRAWLER_RUNTIME_MODE", "packaged")
        os.environ.setdefault("MEDIACRAWLER_DATA_ROOT", str(resource_root / "data"))
        os.environ.setdefault("MEDIACRAWLER_ENGINE_ROOT", str(resource_root / "engine"))
        os.environ.setdefault("MEDIACRAWLER_CRAWLER_EXECUTABLE", sys.executable)

    if len(sys.argv) > 1 and sys.argv[1] == "crawler":
        engine_root = Path(os.environ["MEDIACRAWLER_ENGINE_ROOT"]).resolve()
        sys.path.insert(0, str(engine_root))
        sys.argv = ["main.py", *sys.argv[2:]]
        from main import main as run_crawler

        asyncio.run(run_crawler())
        return

    from backend.api import main as run_backend

    run_backend()


if __name__ == "__main__":
    main()
