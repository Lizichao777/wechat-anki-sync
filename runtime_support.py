"""Shared runtime bootstrap helpers for CLI scripts."""

from __future__ import annotations

import sys
from pathlib import Path


def add_optional_vendor_path(base_dir: Path) -> None:
    for vendor_path in (base_dir / "vendor_py", base_dir.parent / "vendor_py"):
        if vendor_path.exists():
            sys.path.insert(0, str(vendor_path))
            break


def configure_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def bootstrap_runtime(base_dir: Path, *, include_vendor_path: bool = True) -> Path:
    if include_vendor_path:
        add_optional_vendor_path(base_dir)
    configure_stdio()
    return base_dir
