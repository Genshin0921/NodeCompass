"""User-facing brand; storage and credential identifiers are unchanged."""

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import sys
import tomllib

APP_NAME = "节点罗盘"
APP_ENGLISH_NAME = "NodeCompass"


def application_version() -> str | None:
    if getattr(sys, "frozen", False):
        from pywintypes import error
        from win32api import GetFileVersionInfo

        try:
            info = GetFileVersionInfo(sys.executable, "\\")
        except error:
            return None
        major, minor = divmod(info["ProductVersionMS"], 1 << 16)
        patch, revision = divmod(info["ProductVersionLS"], 1 << 16)
        base = f"{major}.{minor}.{patch}"
        return f"{base}.{revision}" if revision else base

    project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if project.is_file():
        with project.open("rb") as file:
            return tomllib.load(file)["project"]["version"]
    try:
        return version("proxy-manager")
    except PackageNotFoundError:
        return None
