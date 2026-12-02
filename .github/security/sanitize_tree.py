#!/usr/bin/env python3
"""Create a disposable copy of the repository for the Gate 0/A security job.

The protected migration is excluded by exact relative path while the source
tree is walked. The source file is never opened, read, hashed, or copied: the
ignore callback only compares path names. The destination is then verified for
absence before pytest is allowed to discover migrations.

Run only inside the isolated GitHub Actions job (or against a synthetic fixture
during local validation). This script never provisions, migrates, or connects
to a database.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path, PurePosixPath

PROTECTED_REL = PurePosixPath("database/migrations/0016_search_trigram_indexes.sql")

# Generated/local-only trees. Excluding them keeps the copy small and prevents
# a checked-in virtualenv from shadowing the job's interpreter.
EXCLUDED_DIR_NAMES = {
    ".git",
    ".idea",
    ".mypy_cache",
    ".next",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "venv",
}
EXCLUDED_FILE_SUFFIXES = (".pyc", ".pyo")

MIGRATION_GLOB = "[0-9][0-9][0-9][0-9]_*.sql"


def _make_ignore(source_root: Path, stats: dict[str, int]):
    """Return a copytree ignore callback that skips the protected path by name."""

    def _ignore(directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        current = Path(directory)
        try:
            rel_dir = PurePosixPath(current.relative_to(source_root).as_posix())
        except ValueError:  # pragma: no cover - copytree always passes children
            rel_dir = PurePosixPath("")

        for name in names:
            if name in EXCLUDED_DIR_NAMES:
                ignored.add(name)
                continue
            if name == ".env" or name.startswith(".env."):
                ignored.add(name)
                continue
            if name.endswith(EXCLUDED_FILE_SUFFIXES):
                ignored.add(name)
                continue
            if rel_dir / name == PROTECTED_REL:
                ignored.add(name)
                stats["protected_excluded_during_walk"] += 1

        return ignored

    return _ignore


def sanitize(source: Path, destination: Path, proof_path: Path) -> dict[str, object]:
    source = source.resolve()
    destination = destination.resolve()

    if not source.is_dir():
        raise SystemExit(f"source directory does not exist: {source}")
    if destination == source or source in destination.parents:
        raise SystemExit(f"destination must be outside the source tree: {destination}")
    if destination.exists() or os.path.lexists(destination):
        raise SystemExit(f"destination already exists; refusing to reuse it: {destination}")

    stats = {"protected_excluded_during_walk": 0}
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        source,
        destination,
        symlinks=True,
        ignore=_make_ignore(source, stats),
    )

    protected_destination = destination / PROTECTED_REL
    if os.path.lexists(protected_destination):
        raise SystemExit("protected migration exists in destination; refusing to continue")

    migrations = destination / "database" / "migrations"
    if not migrations.is_dir():
        raise SystemExit("sanitized migration directory is missing")

    numbered = sorted(p.name for p in migrations.glob(MIGRATION_GLOB))
    if PROTECTED_REL.name in numbered:
        raise SystemExit("protected migration is visible to migration discovery")
    if not numbered:
        raise SystemExit("sanitized migration directory has no numbered migrations")

    if os.path.lexists(destination / ".git"):
        raise SystemExit("sanitized copy unexpectedly contains Git metadata")

    if stats["protected_excluded_during_walk"] < 1:
        raise SystemExit("protected migration was not encountered and excluded during the walk")

    proof: dict[str, object] = {
        "scheme": "exact-relative-path-exclude-before-symlink-copy",
        "protected_relative_path": PROTECTED_REL.as_posix(),
        "excluded_during_source_walk": True,
        "protected_excluded_during_walk_count": stats["protected_excluded_during_walk"],
        "destination_protected_path_present": os.path.lexists(protected_destination),
        "destination_git_metadata_present": os.path.lexists(destination / ".git"),
        "destination_migration_directory_present": True,
        "destination_numbered_migration_count": len(numbered),
        "migration_discovery_glob": MIGRATION_GLOB,
        "protected_name_visible_to_discovery": PROTECTED_REL.name in numbered,
        "source_content_opened_for_proof": False,
    }

    proof_path.parent.mkdir(parents=True, exist_ok=True)
    proof_path.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(proof, indent=2))
    return proof


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="repository root to copy")
    parser.add_argument("destination", type=Path, help="disposable destination outside the source")
    parser.add_argument(
        "--proof",
        type=Path,
        default=None,
        help="proof JSON path (default: $RUNNER_TEMP/protected-path-proof.json)",
    )
    args = parser.parse_args(argv)

    default_proof = Path(os.environ.get("RUNNER_TEMP", args.destination.parent))
    proof_path = args.proof or default_proof / "protected-path-proof.json"
    sanitize(args.source, args.destination, proof_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
