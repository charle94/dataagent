"""Build a Windows 10 x64 offline wheelhouse bundle for intranet deployment."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "dist" / "dataagent-win10-offline"


def main() -> None:
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    wheels = DIST_DIR / "wheels"
    wheels.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--dest",
        str(wheels),
        "--platform",
        "win_amd64",
        "--python-version",
        "311",
        "--only-binary=:all:",
        "duckdb>=1.1.0",
        "sqlglot>=25.0.0",
        "pyyaml>=6.0",
        "httpx>=0.23",
        "pydantic>=2.0",
        "click>=8.1",
        "rich>=13.0",
        "pyarrow>=15.0",
    ]
    print("Downloading Windows 10 x64 wheels...")
    subprocess.run(cmd, check=True)

    # Copy project source & skills
    for item in ("src", "skills", "examples", "pyproject.toml", "README.md"):
        src = ROOT / item
        dst = DIST_DIR / item
        if src.is_dir():
            shutil.copytree(src, dst)
        elif src.is_file():
            shutil.copy2(src, dst)

    install_bat = DIST_DIR / "install-offline.bat"
    install_bat.write_text(
        "@echo off\r\n"
        "python -m venv .venv\r\n"
        "call .venv\\Scripts\\activate.bat\r\n"
        "pip install --no-index --find-links=wheels -e .\r\n"
        "echo Done! Run: dataagent --help\r\n",
        encoding="utf-8",
    )
    print(f"Offline bundle ready at: {DIST_DIR}")


if __name__ == "__main__":
    main()
