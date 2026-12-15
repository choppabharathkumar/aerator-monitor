"""
Build a flat copy of Aerator Monitor inside `wokwi_flat/` for Wokwi Web.

Wokwi Web rejects "/" in file names, so this script copies the required root
files plus all modules from `core/` and `device/` (excluding `__init__.py`,
tests, docs, README.md, and PLAN.md) into `wokwi_flat/` at the top level and
rewrites `core.*` / `device.*` imports to flat imports.

Usage:
    py build_wokwi_flat.py
"""

from pathlib import Path
import re
import shutil

ROOT_DIR = Path(__file__).resolve().parent
OUT_DIR = ROOT_DIR / "wokwi_flat"

ROOT_FILES = [
    "diagram.json",
    "boot.py",
    "main.py",
    "config.py",
    "secrets_example.py",
]
PACKAGE_DIRS = ["core", "device"]

_RE_FROM_PKG_MOD = re.compile(
    r"^(\s*)from\s+(?:core|device)\.([A-Za-z_][A-Za-z0-9_]*)\s+import\b"
)
_RE_FROM_PKG = re.compile(
    r"^(\s*)from\s+(?:core|device)\s+import\b"
)
_RE_IMPORT_PKG_MOD = re.compile(
    r"^(\s*)import\s+(?:core|device)\.([A-Za-z_][A-Za-z0-9_]*)(.*)$"
)


def rewrite_imports(source: str) -> str:
    """Rewrite package-qualified `core.*` and `device.*` imports to flat imports."""
    bare_aliases = []
    out_lines = []

    for line in source.splitlines(keepends=True):
        m_from_mod = _RE_FROM_PKG_MOD.match(line)
        if m_from_mod:
            line = _RE_FROM_PKG_MOD.sub(r"\1from \2 import", line, count=1)
            out_lines.append(line)
            continue

        m_from_pkg = _RE_FROM_PKG.match(line)
        if m_from_pkg:
            line = _RE_FROM_PKG.sub(r"\1import", line, count=1)
            out_lines.append(line)
            continue

        m_imp = _RE_IMPORT_PKG_MOD.match(line)
        if m_imp:
            indent, mod_name, tail = m_imp.group(1), m_imp.group(2), m_imp.group(3)
            if " as " not in tail:
                bare_aliases.append(mod_name)
            line_ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            line = "{}import {}{}{}".format(indent, mod_name, tail.rstrip("\r\n"), line_ending)
            out_lines.append(line)
            continue

        for mod_name in bare_aliases:
            line = line.replace("core.{}.".format(mod_name), "{}.".format(mod_name))
            line = line.replace("device.{}.".format(mod_name), "{}.".format(mod_name))
        out_lines.append(line)

    return "".join(out_lines)


def collect_sources() -> list[Path]:
    """Collect root and package source files and fail immediately on name clashes."""
    sources: list[Path] = []
    seen: dict[str, Path] = {}

    for rel_name in ROOT_FILES:
        path = ROOT_DIR / rel_name
        if not path.is_file():
            raise FileNotFoundError("Missing required file: {}".format(path))
        seen[path.name] = path
        sources.append(path)

    for pkg in PACKAGE_DIRS:
        pkg_dir = ROOT_DIR / pkg
        if not pkg_dir.is_dir():
            raise FileNotFoundError("Missing package folder: {}".format(pkg_dir))
        for path in sorted(pkg_dir.iterdir()):
            if not path.is_file():
                continue
            if path.name == "__init__.py" or path.suffix != ".py":
                continue
            if path.name in seen:
                raise RuntimeError(
                    "Filename clash after flattening '{}': {} vs {}".format(
                        path.name, seen[path.name], path
                    )
                )
            seen[path.name] = path
            sources.append(path)

    return sources


def build_flat() -> list[Path]:
    """Generate `wokwi_flat/` cleanly from the project sources."""
    sources = collect_sources()

    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    for src in sources:
        dst = OUT_DIR / src.name
        if src.suffix == ".py":
            text = src.read_text(encoding="utf-8")
            dst.write_text(rewrite_imports(text), encoding="utf-8")
        else:
            shutil.copy2(src, dst)
        written.append(dst)

    return written


def main() -> int:
    written = build_flat()
    print("Generated {} flat files in {} (no filename clashes):".format(len(written), OUT_DIR))
    for path in written:
        print(" - {}".format(path.name))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
