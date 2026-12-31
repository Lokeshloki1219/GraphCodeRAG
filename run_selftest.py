"""
Self-test -- How well does search work on your own repository?

Each past change is a question: its title is asked in the code as it was just before the change,
and the files it changed are the answer. Your files, branch and loaded index are not touched.

Usage:
    python run_selftest.py                  (the only loaded repo)
    python run_selftest.py --repo pytest    (when several repos are loaded)
"""
import argparse
import contextlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List, Set

from graphcoderag.evaluation.git_versions import git, write_version
from graphcoderag.evaluation.metrics import all_found
from graphcoderag.ingestion.file_scanner import is_code_file
from graphcoderag.storage.faiss_store import FaissVectorStore, _source, pick_cli_repo

QUESTIONS, FEWEST, TOP = 30, 10, 10
NEWEST = 3000  # shortcut: older changes are never looked at, raise it when a big repo has too few
NOT_CODE = {"tests", "test", "testing", "docs", "doc", "scripts"}
HOUSEKEEPING = re.compile(
    r"^(build\(|\[(docs?|pre-commit|automated)|(chore|ci|style|docs?|bump|upgrade|release|prepare|merge|revert)\b)"
    r"|\b(typos?|lint|linter|ruff|mypy|pylint|formatting|reformat|whitespace|spelling|docstrings?|changelog"
    r"|comments?|annotations?)\b", re.IGNORECASE)


@dataclass
class Change:
    commit: str
    title: str
    files: List[str]


def _is_code(path: str) -> bool:
    return is_code_file(path) and not NOT_CODE & set(PurePosixPath(path).parts)


def _names(path: str, main_folders: Set[PurePosixPath]) -> Set[str]:
    """Words that give the file away: its own name and the folders it is in."""
    path = PurePosixPath(path)
    words = {path.stem} | {folder.name for folder in path.parents if folder not in main_folders}
    return {word.lower().strip("_") for word in words - {"__init__"}} - {""}


def pick_changes(repo: Path, limit: int = QUESTIONS) -> List[Change]:
    """The newest changes that make a fair question. Paths are relative to *repo*."""
    code = [path for path in git(repo, "-c", "core.quotepath=false", "ls-files").splitlines() if _is_code(path)]
    inside = Counter(folder for path in code for folder in PurePosixPath(path).parents)
    main_folders = {folder for folder, files in inside.items() if files > len(code) / 2}

    log = git(repo, "-c", "core.quotepath=false", "log", f"-{NEWEST}", "--no-merges", "--no-renames", "--relative",
              "--name-status", "--format=%x01%H%x02%an%x02%s", "--", ".")
    changes = []
    for entry in log.split("\x01")[1:]:
        head, *lines = entry.strip().split("\n")
        commit, author, title = head.split("\x02", 2)
        files = [path for status, _, path in (line.partition("\t") for line in lines)
                 if status == "M" and _is_code(path)]
        words = {word.lower().strip("_") for word in re.findall(r"\w+", title)}
        if ("[bot]" in author or HOUSEKEEPING.search(title) or not 1 <= len(files) <= 5
                or len(re.findall(r"[^\W\d]\w*", title)) < 4
                or any(_names(path, main_folders) & words for path in files)):
            continue
        # Last, because it can make git download files
        sizes = git(repo, "diff", "--numstat", "--no-renames", f"{commit}~1", commit, "--", *files).splitlines()
        if sum(int(n) for size in sizes for n in size.split("\t")[:2] if n.isdigit()) < 5:
            continue
        changes.append(Change(commit, title, files))
        if len(changes) == limit:
            break
    return changes


def _ask(changes: List[Change], repo: Path, loaded: Path) -> tuple:
    """Search every change in its own version. Returns the files found per change, and the errors."""
    from graphcoderag.evaluation.benchmark import no_fallbacks
    from graphcoderag.evaluation.swebench_runner_v2 import ensure_ast_ingested
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever

    prefix = git(repo, "rev-parse", "--show-prefix").strip()
    key = f"selftest_{loaded.name}"
    copy = loaded.parent / f"swebench_{key}_faiss"  # where ensure_ast_ingested stores it
    found, errors = [], []
    shutil.rmtree(copy, ignore_errors=True)  # left behind when an earlier test was killed
    try:
        shutil.copytree(loaded, copy)  # its vectors are used again
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            tries = 0
            for number, change in enumerate(changes, 1):
                print(f"\r  {number} of {len(changes)} ", end="", flush=True)
                try:
                    code = write_version(repo, f"{change.commit}~1", Path(folder) / str(tries)) / prefix
                    with contextlib.redirect_stdout(io.StringIO()):
                        collection = ensure_ast_ingested(key, str(code))
                    search = HybridRetriever(collection_name=collection)
                    try:
                        with no_fallbacks():
                            results = search.retrieve(change.title, final_top_k=TOP)
                    finally:
                        search.close()
                    found.append((change, [r.file_path for r in results]))
                except Exception as error:
                    errors.append(getattr(error, "stderr", None) or str(error))
                    tries += 1  # a new folder: files of a half-written version could stay
    finally:
        shutil.rmtree(copy, ignore_errors=True)
        print("\r" + " " * 20 + "\r", end="")
    return found, errors


def main(argv: List[str] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default="", help="Which loaded repo, when there are several")
    args = parser.parse_args(argv)
    try:
        loaded = pick_cli_repo(args.repo)
    except ValueError as error:
        print(error)
        return 1
    repo = Path(_source(loaded))
    if not _source(loaded) or not repo.is_dir():
        print(f"The folder of {loaded} is gone: {repo}. Load it again with run_ingestion.py.")
        return 1
    try:
        shallow = git(repo, "rev-parse", "--is-shallow-repository").strip() == "true"
        if ".promisor=true" in git(repo, "config", "--list"):
            print("This is a partial copy: git may download older files into its .git folder. Nothing else changes.")
        changes = pick_changes(repo)
    except subprocess.CalledProcessError as error:
        print(f"{repo} has no git history that can be used: {error.stderr.strip()}")
        return 1
    except FileNotFoundError:
        print("The self-test needs git, and git was not found on this computer.")
        return 1
    if len(changes) < FEWEST:
        print(f"Only {len(changes)} past changes can be used as questions, {FEWEST} are needed.")
        if shallow:
            print("This copy was downloaded without its history. This command gets it:\n"
                  f'  git -C "{repo}" fetch --unshallow')
        return 1

    print(f"Testing search on {len(changes)} past changes of {repo.name}\n"
          "  The title of each change is the question. The files it changed are the answer.")
    found, errors = _ask(changes, repo, FaissVectorStore(loaded).index_dir)
    if errors:
        print(f"\n  {len(errors)} change{'s' * (len(errors) > 1)} could not be searched, for example: "
              f"{errors[0].strip()}")
    if not found:
        return 1

    total = len(found)
    some = sum(any(all_found(files, [f]) for f in change.files) for change, files in found)
    every = sum(all_found(files, change.files) for change, files in found)
    first = sum(any(all_found(files[:1], [f]) for f in change.files) for change, files in found)
    print(f"""
  At least one changed file in the top {TOP}     {some} of {total}
  All changed files in the top {TOP}             {every} of {total}
  A changed file in first place               {first} of {total}

With {total} questions, each result can be off by up to {round(98 / total ** .5)} points in either direction.
Titles are short and written by developers, so real questions can score differently.""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
