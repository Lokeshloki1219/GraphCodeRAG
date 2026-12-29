"""
File Scanner — Recursively finds all code files in a repository.

Responsibilities:
- Walk directory tree and keep the files of a supported language (see languages.py)
- Filter out excluded dirs (__pycache__, .git, venv, etc.)
- Filter out excluded files (setup.py, conftest.py)
- Optionally include/exclude test files
- Return list of FileInfo objects with path and size metadata

Usage:
    from graphcoderag.ingestion.file_scanner import scan_repository
    files = scan_repository("/path/to/repo")
    # Returns: [FileInfo(abs_path=..., rel_path=..., size_bytes=...), ...]
"""
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import List
from urllib.parse import quote
from graphcoderag.config import EXCLUDED_DIRS, EXCLUDED_FILES, INCLUDE_TEST_FILES, REPOS_DIR
from graphcoderag.ingestion.languages import language_of


@dataclass
class FileInfo:
    """Metadata about a discovered code file."""
    abs_path: str          # Absolute path to the file
    rel_path: str          # Path relative to the repo root
    size_bytes: int        # File size in bytes


def clone_dir(repo_url: str, branch: str = "") -> Path:
    """Folder for a clone. Owner and branch are in the name so two repos never share one."""
    parts = repo_url.rstrip("/").removesuffix(".git").split("/")[-2:]
    return REPOS_DIR / "__".join(quote(p, safe="") for p in [*parts, branch or "default"])


def scan_repository(repo_path: str) -> List[FileInfo]:
    """
    Recursively scan a repository for code files.

    Args:
        repo_path: Absolute path to the repository root directory.

    Returns:
        List of FileInfo objects for each discovered code file.

    Raises:
        FileNotFoundError: If repo_path does not exist.
        ValueError: If repo_path is not a directory.
    """
    repo = Path(repo_path)
    if not repo.exists():
        raise FileNotFoundError(f"Repository path does not exist: {repo_path}")
    if not repo.is_dir():
        raise ValueError(f"Repository path is not a directory: {repo_path}")

    files: List[FileInfo] = []

    for path in repo.rglob("*"):
        language = language_of(path.name)
        if not language or not path.is_file():
            continue

        # Skip excluded directories (inside the repo only, not in the path above it)
        if any(part in EXCLUDED_DIRS or part.endswith(".egg-info")
               for part in path.relative_to(repo).parts):
            continue

        # Skip excluded files
        if path.name in EXCLUDED_FILES:
            continue

        # Optionally skip test files
        if not INCLUDE_TEST_FILES and any(fnmatchcase(path.name, p) for p in language.test_files):
            continue

        files.append(FileInfo(
            abs_path=str(path.resolve()),
            rel_path=str(path.relative_to(repo)),
            size_bytes=path.stat().st_size,
        ))

    # Sort by relative path for deterministic ordering
    files.sort(key=lambda f: f.rel_path)
    return files
