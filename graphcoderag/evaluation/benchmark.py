"""
Does the new search (meaning, words and past changes) find more than search with the graph?
148 real questions, each searched in the version its bug was found in.

    python -m graphcoderag.evaluation.benchmark                      practice: 84 questions
    python -m graphcoderag.evaluation.benchmark --repos click,pytest
    python -m graphcoderag.evaluation.benchmark --exam       the final test: the 64 questions held back
    python -m graphcoderag.evaluation.benchmark --download       Loc-Bench: 118 of the 148 questions

A stopped run continues where it was. On a graphics card, practice takes about 1 hour and the exam about 2.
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
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List

from graphcoderag.config import DATA_DIR, PROJECT_ROOT, REPOS_DIR, SFR_EMBEDDING_MODEL
from graphcoderag.evaluation.git_versions import git, write_version
from graphcoderag.evaluation.metrics import all_found, sign_test
from graphcoderag.evaluation.questions import (
    EXAM, HELD_BACK, LOCBENCH, LOCBENCH_REPOS, PRACTICE, Question, load_questions)
from graphcoderag.evaluation.swebench_runner_v2 import (
    ensure_ast_ingested, ensure_baseline_ingested, retrieve_all_pipelines)
from graphcoderag.ingestion.history import read_history
from graphcoderag.retrieval.mix_retriever import MixRetriever

FOLDER = DATA_DIR / "benchmark"
METHODS = {"A": "plain text", "B_vec": "code only", "B_hybrid": "with graph",
           "no_past": "no history", "mix": "new mix"}
TOP = 10  # pieces of code
LIMIT = 0.05
MAY_FAIL = 0.05  # of the questions
SURE, APART = 0.70, 0.15  # the label stays if "sure" is right this often, and this much more often than "not sure"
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
        sys.exit(f"{out} holds results of other code or another model. Choose another file with --out. "
                 "After a change to the search, the exam may not be taken again.")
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
                        commits = read_history(repos[repo], question.commit or "HEAD")
                        columns = (ensure_baseline_ingested(key, str(code)),
                                   ensure_ast_ingested(key, str(code), commits))
                        loaded = question.commit
                    missing = [f for f in question.files if not (Path(code) / f).is_file()]
                    if missing:
                        raise RuntimeError(f"Not in this version: {', '.join(missing)}")
                    with no_fallbacks():
                        found = {method: answer["results"] for method, answer in
                                 retrieve_all_pipelines(question.text, *columns, top_k=TOP).items()}
                        with MixRetriever(columns[1]) as search:
                            found["no_past"] = search.retrieve(question.text, TOP, use_past=False).results
                            found["mix"], sure = search.retrieve(question.text, TOP)
                            past = search.clues.has_past
                    empty = [METHODS[method] for method in METHODS if not found[method]]
                    if empty:  # a damaged index is only logged
                        raise RuntimeError(f"Search found nothing: {', '.join(empty)}")
                    row.update(
                        commit=question.commit,
                        wanted={"files": question.files, "functions": question.functions},
                        found={m: [[r.file_path.replace("\\", "/"), r.name] for r in found[m]] for m in METHODS},
                        sure=sure, past=past)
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


def _label(rows: List[dict]) -> tuple:
    """How often the first result was in a changed file when it was called sure and not sure. Whether that is enough."""
    right = {sure: [_hits(row, "mix", 1, every=False) for row in rows if row["sure"] is sure] for sure in (True, False)}
    shares = {sure: sum(hits) / len(hits) if hits else 0 for sure, hits in right.items()}
    text = '  "sure" was right {} of {} times ({:.0%}), "not sure" {} of {} ({:.0%}).'.format(
        *(value for sure, hits in right.items() for value in (sum(hits), len(hits), shares[sure])))
    # Rounded: 0.85 - 0.70 is a little less than 0.15 for a computer
    return text, all(right.values()) and shares[True] >= SURE and round(shares[True] - shares[False], 9) >= APART


def report(rows: List[dict], total: int = EXAM, practice: bool = False) -> str:
    """The main question first, then everything else for information."""
    ran = [row for row in rows if "error" not in row]
    failed = [row["id"] for row in rows if "error" in row]
    # Search with the graph can find fewer pieces. More places are no better search, so both get the same number.
    places = [min(TOP, len(row["found"]["B_hybrid"])) for row in ran]
    pairs = [(_hits(row, "B_hybrid", n), _hits(row, "mix", n)) for row, n in zip(ran, places)]
    short = sum(n < TOP for n in places)
    better, worse = pairs.count((False, True)), pairs.count((True, False))
    p = sign_test(better, worse)

    label, label_stays = _label(ran)
    lines = ["Practice: these questions were used to build the search, so this proves nothing."] if practice else []
    lines.append("Does the new mix find all changed files in the top 10 more often than search with the graph?")
    if len(rows) < total:
        lines.append(f"  No answer yet: {len(rows)} of {total} questions have been run.")
    elif len(failed) > MAY_FAIL * total:
        lines.append(f"  No answer yet: {len(failed)} of {total} questions could not be run.")
    else:
        split = f"({better} better, {worse} worse, p = {p:.3f})"
        side = "better" if better > worse else "worse"
        lines.append(f"  A clear difference: {side} with the new mix {split}" if p < LIMIT
                     else f"  There is no clear difference {split}")
        lines.append(f"  Both right: {pairs.count((True, True))}. Both wrong: {pairs.count((False, False))}.")
        lines.append(f"  Search with the graph found fewer than {TOP} pieces for {short} question{'s' * (short != 1)}. "
                     "There, only as many pieces of the new mix count.")
        if not practice:
            label += f" The label {'stays' if label_stays else 'goes'}."
    if failed:
        lines.append(f"  {len(failed)} could not be run: {', '.join(failed)}")
    if not ran:
        return "\n".join(lines)
    lines.append(label)
    without = Counter(row["repo"] for row in ran if not row["past"])
    if without:
        lines.append("  Searched without past changes: " + ", ".join(f"{repo} ({n})" for repo, n in without.items()))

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
        lines.append(line("All changed functions, top 10", with_functions,
                          [method for method in METHODS if method != "A"], top=10, kind="functions"))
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
    parser.add_argument("--exam", action="store_true", help="The one final test, on the four projects held back")
    parser.add_argument("--out", type=Path, help="Results file. practice.jsonl or exam.jsonl if not given")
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
    held_back = {repo.split("/")[-1] for repo in HELD_BACK}
    if chosen and (args.exam or held_back & {name.split("/")[-1] for name in chosen}):
        sys.exit(f"{', '.join(sorted(held_back))} are held back for the final test. It searches all of them at once, "
                 "and only them: --exam without --repos.")
    out = args.out or FOLDER / ("exam.jsonl" if args.exam else "practice.jsonl")
    questions = [q for q in load_questions() if (q.repo in HELD_BACK) == args.exam
                 and (not chosen or q.repo.split("/")[-1] in chosen)]
    absent = sorted({q.repo for q in questions if not _repo_folder(q.repo).exists()})
    if absent:
        print(f"Not on this computer, skipped: {', '.join(absent)}")
    questions = [q for q in questions if q.repo not in absent]
    with socket.socket() as lock:  # let go by the system when this program ends, however it ends
        try:
            lock.bind(("127.0.0.1", LOCK_PORT))
        except OSError:
            sys.exit("A benchmark is already running. Two at once would search each other's versions.")
        run(questions, {q.repo: _repo_folder(q.repo) for q in questions}, out)
    if out.exists():
        rows = [row for row in read_rows(out) if (row["repo"] in HELD_BACK) == args.exam]
        text = report(rows, EXAM if args.exam else PRACTICE, practice=not args.exam)
        print(f"\n{text}\n\nSaved in {out}")


if __name__ == "__main__":
    main()
