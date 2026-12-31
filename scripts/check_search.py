"""
Compare search with the results saved on 2026-12-29 (15 questions per repo).

    python scripts/check_search.py click
    python scripts/check_search.py pytest --exact

Exits 1 if hybrid file recall at 10 fell. With --exact also if any chunk or score changed.
Works on a copy of data/baseline_2026-12-29/faiss and never embeds a repository.
"""
import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SAVED = {"click": "click_rerun_20261229_055903.json", "pytest": "pytest_rerun_20261229_060216.json"}
PIPELINES = ("A", "B_vec", "B_hybrid")


def check(key: str, exact: bool, faiss_dir: str) -> int:
    from graphcoderag import config
    config.FAISS_INDEX_DIR = faiss_dir  # before faiss_store imports it
    from graphcoderag.evaluation import swebench_runner_v2 as runner

    def same_chunks_only(col, chunks):
        if set(runner._store(col).metadata) != {c.chunk_id for c in chunks}:
            sys.exit(f"{col}: the saved index does not hold the current chunks")
    runner._sync_store = same_chunks_only

    saved = json.loads((ROOT / "evaluation_results" / SAVED[key]).read_text(encoding="utf-8"))
    cases = saved["repos"][key]["retrieval"]["per_case"]
    files = {c["instance_id"]: c["relevant_files"] for c in runner.load_test_cases()[key]}
    baseline, ast = runner.ensure_baseline_ingested(key), runner.ensure_ast_ingested(key)

    recall = {p: [] for p in PIPELINES}
    better, worse, changed = [], [], 0
    for case in cases:
        name = case["instance_id"]
        found = runner.retrieve_all_pipelines(case["question"], baseline, ast)
        for p in PIPELINES:
            now = runner.compute_file_recall_at_k(found[p]["files"], set(files[name]), 10)
            before = case["metrics"]["K=10"][p]["file_recall"]
            recall[p].append((before, now))
            if p == "B_hybrid" and now != before:
                (better if now > before else worse).append(name)
            if exact:
                old = {(round(r["score"], 4), r["chunk"]) for r in case["results"][p]}
                new = {(round(float(r.score), 4), r.chunk_id) for r in found[p]["results"]}
                if old != new:
                    changed += 1
                    print(f"  {name} {p}: gone {sorted(old - new)} new {sorted(new - old)}")

    average = {p: [sum(side) / len(cases) for side in zip(*recall[p])] for p in PIPELINES}
    for p in PIPELINES:
        print(f"{key} {p:<9} file recall@10  saved {average[p][0]:.3f}  now {average[p][1]:.3f}")
    print(f"{key} hybrid better: {better}  worse: {worse}")
    if exact:
        print(f"{key} result lists that differ: {changed} of {len(cases) * len(PIPELINES)}")
    return int(average["B_hybrid"][1] < average["B_hybrid"][0] or changed > 0)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("repo", choices=SAVED)
    args.add_argument("--exact", action="store_true")
    args = args.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        shutil.copytree(ROOT / "data" / "baseline_2026-12-29" / "faiss", tmp, dirs_exist_ok=True)
        sys.exit(check(args.repo, args.exact, tmp))
