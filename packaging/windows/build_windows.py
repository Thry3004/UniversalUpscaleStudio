"""Windows build helper: runs PyInstaller and optionally Inno Setup (ISCC.exe)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from argparse import ArgumentParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SPEC_PATH = Path(__file__).resolve().parent / "app_win.spec"
ISS_PATH = Path(__file__).resolve().parent / "installer.iss"


def find_iscc() -> str | None:
    """Locate Inno Setup compiler (`ISCC.exe`) in PATH or standard installation paths."""
    in_path = shutil.which("ISCC.exe") or shutil.which("iscc")
    if in_path:
        return in_path
    for candidate in (
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--require-installer", action="store_true")
    args = parser.parse_args()
    iscc = find_iscc()
    if args.require_installer and not iscc:
        print("ISCC.exe não encontrado.", file=sys.stderr)
        return 1

    print("[1/2] Running PyInstaller (--onedir --windowed)...")
    pyinstaller_cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        str(SPEC_PATH),
    ]
    res = subprocess.run(pyinstaller_cmd, cwd=ROOT, check=False)
    if res.returncode != 0:
        return res.returncode

    if not iscc:
        print("[2/2] ISCC.exe not found; skipping Inno Setup installer compilation.")
        print(f"      Portable dist folder ready at: {ROOT / 'dist' / 'UniversalUpscaleStudio'}")
        return 0

    print(f"[2/2] Running Inno Setup ({iscc})...")
    iss_res = subprocess.run([iscc, str(ISS_PATH)], cwd=ROOT, check=False)
    return iss_res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
