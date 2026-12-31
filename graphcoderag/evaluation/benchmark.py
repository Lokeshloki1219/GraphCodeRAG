"""
Does the code graph help search? 148 real questions, each searched in the version its bug was found in.

    python -m graphcoderag.evaluation.benchmark                      all questions that are here
    python -m graphcoderag.evaluation.benchmark --repos click,pytest
    python -m graphcoderag.evaluation.benchmark --download       Loc-Bench: 118 of the 148 questions

A stopped run continues where it was. The full run takes more than an hour on a graphics card.
Do not change anything in data/ between a stop and the next start.
"""
import argparse
import contextlib
import hashlib
import json
import logging
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from graphcoderag.config import DATA_DIR, PROJECT_ROOT, REPOS_DIR, SFR_EMBEDDING_MODEL
from graphcoderag.evaluation.git_versions import git, write_version
from graphcoderag.evaluation.metrics import all_found, sign_test
from graphcoderag.evaluation.questions import LOCBENCH, LOCBENCH_REPOS, TOTAL, Question, load_questions
from graphcoderag.evaluation.swebench_runner_v2 import (
    ensure_ast_ingested, ensure_baseline_ingested, retrieve_all_pipelines)

FOLDER = DATA_DIR / "benchmark"
METHODS = {"A": "plain text", "B_vec": "code only", "B_hybrid": "with graph"}
TOP = 10  # pieces of code
LIMIT = 0.05
MAY_FAIL = 0.05  # of the questions
LOCK_PORT = 48148
GITHUB = "https://github.com/"
ROWS = ("https://datasets-server.huggingface.co/rows?dataset=czlll/Loc-Bench_V1"
        "&config=default&split=test&length=100&offset=")


def _code_id() -> str:
    """Changes whenever GraphCodeRAG's own code changes."""
    digest = hashlib.sha256()
    for file in sorted((PROJECT_ROOT / "graphcoderag").rglob("*.py")):
        digest.update(file.read_text(encoding="utf-8").encode())
    return digest.hexdigest()[:16]


def read_rows(out: Path) -> List[dict]:
    """The latest result of every question. A line that was cut off by a stop is ignored."""
    rows = {}
    for line in out.read_text(encoding="utf-8").splitlines()[1:]:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        rows[row["id"]] = row
    return list(rows.values())


def _start(out: Path) -> set:
    """Create the results file, or check that it can be continued. Returns the questions that are done."""
    head = json.dumps({"code": _code_id(), "model": SFR_EMBEDDING_MODEL})
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(head + "\n", encoding="utf-8")
    text = out.read_text(encoding="utf-8")
    if text.split("\n")[0] != head:
        sys.exit(f"{out} holds results of other code or another model. Choose another file with --out.")
    if not text.endswith("\n"):
        with open(out, "a", encoding="utf-8") as file:
            file.write("\n")
    return {row["id"] for row in read_rows(out) if "error" not in row}


class _Refuse(logging.Handler):
    def emit(self, record):
        raise RuntimeError(record.getMessage())


@contextlib.contextmanager
def no_fallbacks():
    """Search goes on without the graph or its name filter after an error, and only logs it. Here it must fail."""
    refuse, log = _Refuse(logging.WARNING), logging.getLogger("graphcoderag.retrieval")
    log.addHandler(refuse)
    try:
        yield
    finally:
        log.removeHandler(refuse)


def run(questions: List[Question], repos: Dict[str, Path], out: Path) -> None:
    """Search every question that has no result yet, and save each result at once."""
    done = _start(out)
    by_repo = defaultdict(list)
    for question in sorted(questions, key=lambda q: q.created):
        if question.id not in done:
            by_repo[question.repo].append(question)

    for repo, waiting in by_repo.items():
        key = "bench_" + repo.split("/")[-1]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            loaded, tries = None, 0
            for number, question in enumerate(waiting, 1):
                started = time.time()
                row = {"id": question.id, "repo": repo}
                try:
                    if question.commit != loaded:
                        loaded = None
                        code = write_version(
                            repos[repo], question.commit, Path(folder) / str(tries)) if question.commit else repos[repo]
                        columns = ensure_baseline_ingested(key, str(code)), ensure_ast_ingested(key, str(code))
                        loaded = question.commit
                    missing = [f for f in question.files if not (Path(code) / f).is_file()]
                    if missing:
                        raise RuntimeError(f"Not in this version: {', '.join(missing)}")
                    with no_fallbacks():
                        found = retrieve_all_pipelines(question.text, *columns, top_k=TOP)
                    row.update(
                        commit=question.commit,
                        wanted={"files": question.files, "functions": question.functions},
                        found={m: [[r.file_path.replace("\\", "/"), r.name] for r in found[m]["results"]]
                               for m in METHODS})
                except Exception as error:
                    row["error"] = f"{type(error).__name__}: {error} {getattr(error, 'stderr', '') or ''}".strip()
                    loaded, tries = None, tries + 1  # a new folder: files of a half-written version could stay
                with open(out, "a", encoding="utf-8") as file:
                    file.write(json.dumps(row) + "\n")
                if "error" in row:
                    print(f"  FAILED {ascii(row['error'])}", flush=True)
                    if "CUDA" in row["error"]:  # every later question would fail too
                        sys.exit("The graphics card failed, most likely because its memory is full. Close other "
                                 "programs that use it, then run the same command again to continue.")
                print(f"[{repo} {number}/{len(waiting)}] {question.id}  {time.time() - started:.0f} s", flush=True)


def _hits(row: dict, method: str, top: int, kind: str = "files", every: bool = True) -> bool:
    found = row["found"][method][:top]
    names = [path if kind == "files" else f"{path}:{name}" for path, name in found]
    wanted = row["wanted"][kind]
    return all_found(names, wanted) if every else any(all_found(names, [w]) for w in wanted)


def report(rows: List[dict], total: int = TOTAL) -> str:
    """The main question first, then everything else for information."""
    ran = [row for row in rows if "error" not in row]
    failed = [row["id"] for row in rows if "error" in row]
    # The graph may add pieces to a short list. More places are no better search, so both get the same number.
    places = [min(TOP, len(row["found"]["B_vec"])) for row in ran]
    pairs = [(_hits(row, "B_vec", n), _hits(row, "B_hybrid", n)) for row, n in zip(ran, places)]
    short = sum(n < TOP for n in places)
    better, worse = pairs.count((False, True)), pairs.count((True, False))
    p = sign_test(better, worse)

    lines = ["Does search with the graph find all changed files in the top 10 more often than code only?"]
    if len(rows) < total:
        lines.append(f"  No answer yet: {len(rows)} of {total} questions have been run.")
    elif len(failed) > MAY_FAIL * total:
        lines.append(f"  No answer yet: {len(failed)} of {total} questions could not be run.")
    else:
        split = f"({better} better, {worse} worse, p = {p:.3f})"
        side = "better" if better > worse else "worse"
        lines.append(f"  A clear difference: {side} with the graph {split}" if p < LIMIT
                     else f"  There is no clear difference {split}")
        lines.append(f"  Both right: {pairs.count((True, True))}. Both wrong: {pairs.count((False, False))}.")
        lines.append(f"  Code only found fewer than {TOP} pieces for {short} question{'s' * (short != 1)}. "
                     "There, only as many pieces of the graph's list count.")
    if failed:
        lines.append(f"  {len(failed)} could not be run: {', '.join(failed)}")
    if not ran:
        return "\n".join(lines)

    def line(label: str, among: List[dict], methods=METHODS, **options) -> str:
        cells = [f"{sum(_hits(r, m, **options) for r in among):>5} ({sum(_hits(r, m, **options) for r in among) / len(among):>4.0%})"
                 if m in methods else f"{'-':>12}" for m in METHODS]
        return f"  {label:<44}{len(among):>5}" + "".join(f"{cell:>14}" for cell in cells)

    lines += ["", "For information only:",
              f"  {'':<44}{'of':>5}" + "".join(f"{name:>14}" for name in METHODS.values())]
    for top in (1, 5, 10):
        lines.append(line(f"All changed files, top {top}", ran, top=top))
    for top in (1, 5, 10):
        lines.append(line(f"At least one changed file, top {top}", ran, top=top, every=False))
    with_functions = [row for row in ran if row["wanted"]["functions"]]
    if with_functions:
        lines.append(line("All changed functions, top 10", with_functions, ("B_vec", "B_hybrid"),
                          top=10, kind="functions"))
    for repo in dict.fromkeys(row["repo"] for row in ran):
        lines.append(line(f"{repo}: all changed files, top 10", [r for r in ran if r["repo"] == repo], top=10))
    return "\n".join(lines)


def _repo_folder(repo: str) -> Path:
    return FOLDER / "repos" / repo.replace("/", "__") if repo in LOCBENCH_REPOS else REPOS_DIR / repo


def _locbench_rows() -> List[dict]:
    rows, total = [], 1
    while len(rows) < total:
        with urllib.request.urlopen(ROWS + str(len(rows)), timeout=60) as answer:
            page = json.load(answer)
        total = page["num_rows_total"]
        if not page["rows"]:
            break
        rows += [row["row"] for row in page["rows"]]
    return rows


def clone(repo: str) -> Path:
    """The history of a GitHub repo, without the files: git fetches those per version. Kept once it is there."""
    target = _repo_folder(repo)
    if not target.exists():
        # Renamed at the end, so that a stopped download is never taken for a complete one
        unfinished = target.with_name(target.name + ".tmp")
        if unfinished.exists():
            # git marks its files read-only, which stops rmtree on Windows
            shutil.rmtree(unfinished, onerror=lambda remove, path, _: (Path(path).chmod(0o700), remove(path)))
        unfinished.parent.mkdir(parents=True, exist_ok=True)
        git(unfinished.parent, "clone", "-q", "--filter=blob:none", "--no-checkout", GITHUB + repo, unfinished.name)
        unfinished.rename(target)
    return target


def fetch_missing(folder: Path, commits: List[str]) -> None:
    """Get versions that are on no branch any more."""
    have = set(git(folder, "rev-list", "--all").split())
    for commit in commits:
        if commit not in have:
            git(folder, "fetch", "-q", "origin", commit)


def download() -> None:
    """Loc-Bench's questions and the history of its projects."""
    print("Downloading the questions from Hugging Face (3 MB) and the history of "
          f"{len(LOCBENCH_REPOS)} projects from GitHub (at most 620 MB) into {FOLDER}", flush=True)
    if not LOCBENCH.exists():
        rows = _locbench_rows()
        chosen = sum(row["repo"] in LOCBENCH_REPOS for row in rows)
        if chosen != 118:
            sys.exit(f"Loc-Bench has changed: {chosen} questions fit instead of 118. Nothing was saved.")
        LOCBENCH.parent.mkdir(parents=True, exist_ok=True)
        LOCBENCH.write_text(json.dumps(rows), encoding="utf-8")
    questions = load_questions()
    for repo in LOCBENCH_REPOS:
        print(f"  {repo}", flush=True)
        try:
            fetch_missing(clone(repo), [q.commit for q in questions if q.repo == repo])
        except subprocess.CalledProcessError as error:
            sys.exit(f"git could not download {repo}: {error.stderr}")


def main(argv: List[str] = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repos", default="", help="Only these, such as click,pytest,sqlglot")
    parser.add_argument("--out", type=Path, default=FOLDER / "results.jsonl", help="Results file")
    parser.add_argument("--cpu", action="store_true", help="Run without a graphics card (many hours)")
    parser.add_argument("--download", action="store_true", help="Get Loc-Bench first: at most 620 MB")
    args = parser.parse_args(argv)
    if args.download:
        return download()

    import torch
    if not args.cpu and not torch.cuda.is_available():
        sys.exit("No graphics card can be used. Start this with the project's own Python "
                 "(venv/Scripts/python.exe), or add --cpu to run for many hours without one.")

    chosen = [name for name in args.repos.split(",") if name]
    questions = [q for q in load_questions() if not chosen or q.repo.split("/")[-1] in chosen]
    absent = sorted({q.repo for q in questions if not _repo_folder(q.repo).exists()})
    if absent:
        print(f"Not on this computer, skipped: {', '.join(absent)}")
    questions = [q for q in questions if q.repo not in absent]
    with socket.socket() as lock:  # let go by the system when this program ends, however it ends
        try:
            lock.bind(("127.0.0.1", LOCK_PORT))
        except OSError:
            sys.exit("A benchmark is already running. Two at once would search each other's versions.")
        run(questions, {q.repo: _repo_folder(q.repo) for q in questions}, args.out)
    if args.out.exists():
        print("\n" + report(read_rows(args.out)) + f"\n\nSaved in {args.out}")


if __name__ == "__main__":
    main()
