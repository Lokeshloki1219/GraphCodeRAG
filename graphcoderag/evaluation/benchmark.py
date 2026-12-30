"""
Does the code graph help search? 148 real questions, each searched in the version its bug was found in.

    python -m graphcoderag.evaluation.benchmark                      all questions that are here
    python -m graphcoderag.evaluation.benchmark --repos click,pytest

A stopped run continues where it was. The full run takes more than an hour on a graphics card.
"""
import argparse
import hashlib
import json
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from graphcoderag.config import DATA_DIR, PROJECT_ROOT, REPOS_DIR, SFR_EMBEDDING_MODEL
from graphcoderag.evaluation.git_versions import write_version
from graphcoderag.evaluation.metrics import all_found, sign_test
from graphcoderag.evaluation.questions import LOCBENCH_REPOS, TOTAL, Question, load_questions
from graphcoderag.evaluation.swebench_runner_v2 import (
    ensure_ast_ingested, ensure_baseline_ingested, retrieve_all_pipelines)

FOLDER = DATA_DIR / "benchmark"
METHODS = {"A": "plain text", "B_vec": "code only", "B_hybrid": "with graph"}
TOP = 10  # pieces of code
LIMIT = 0.05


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
            loaded = None
            for number, question in enumerate(waiting, 1):
                started = time.time()
                row = {"id": question.id, "repo": repo}
                try:
                    if question.commit != loaded:
                        loaded = None
                        code = write_version(repos[repo], question.commit, folder) if question.commit else repos[repo]
                        columns = ensure_baseline_ingested(key, str(code)), ensure_ast_ingested(key, str(code))
                        loaded = question.commit
                    missing = [f for f in question.files if not (Path(code) / f).is_file()]
                    if missing:
                        raise RuntimeError(f"Not in this version: {', '.join(missing)}")
                    found = retrieve_all_pipelines(question.text, *columns, top_k=TOP)
                    row.update(
                        commit=question.commit,
                        wanted={"files": question.files, "functions": question.functions},
                        found={m: [[r.file_path.replace("\\", "/"), r.name] for r in found[m]["results"]]
                               for m in METHODS})
                except Exception as error:
                    row["error"] = f"{type(error).__name__}: {error} {getattr(error, 'stderr', '') or ''}".strip()
                    print(f"  FAILED {row['error']}", flush=True)
                with open(out, "a", encoding="utf-8") as file:
                    file.write(json.dumps(row) + "\n")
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
    pairs = [(_hits(row, "B_vec", TOP), _hits(row, "B_hybrid", TOP)) for row in ran]
    better, worse = pairs.count((False, True)), pairs.count((True, False))
    p = sign_test(better, worse)

    lines = ["Does search with the graph find all changed files in the top 10 more often than code only?"]
    if len(rows) < total:
        lines.append(f"  No answer yet: {len(rows)} of {total} questions have been run.")
    else:
        split = f"({better} better, {worse} worse, p = {p:.3f})"
        side = "better" if better > worse else "worse"
        lines.append(f"  A clear difference: {side} with the graph {split}" if p < LIMIT
                     else f"  There is no clear difference {split}")
        lines.append(f"  Both right: {pairs.count((True, True))}. Both wrong: {pairs.count((False, False))}.")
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


def main(argv: List[str] = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repos", default="", help="Only these, such as click,pytest,sqlglot")
    parser.add_argument("--out", type=Path, default=FOLDER / "results.jsonl", help="Results file")
    parser.add_argument("--cpu", action="store_true", help="Run without a graphics card (many hours)")
    args = parser.parse_args(argv)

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
    run(questions, {q.repo: _repo_folder(q.repo) for q in questions}, args.out)
    if args.out.exists():
        print("\n" + report(read_rows(args.out)) + f"\n\nSaved in {args.out}")


if __name__ == "__main__":
    main()
