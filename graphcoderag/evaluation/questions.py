"""The benchmark's questions: Click (written by hand), pytest bugs (SWE-bench Lite) and Loc-Bench."""
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from graphcoderag.config import DATA_DIR

CLICK = DATA_DIR / "swebench" / "test_cases.json"
SWEBENCH = DATA_DIR / "swebench" / "swebench_lite_selected.json"
LOCBENCH = DATA_DIR / "benchmark" / "locbench.json"
# Every Loc-Bench project with at least 8 questions and less than 150 MB on GitHub: 118 questions
LOCBENCH_REPOS = [
    "tobymao/sqlglot", "yt-dlp/yt-dlp", "dask/dask", "huggingface/diffusers",
    "modin-project/modin", "python/mypy", "keras-team/keras", "UKPLab/sentence-transformers",
]
# Not used to build the new search. An earlier comparison of the older searches used them
HELD_BACK = ["yt-dlp/yt-dlp", "huggingface/diffusers", "modin-project/modin", "keras-team/keras"]
EXAM, PRACTICE = 64, 84  # questions of these projects, and of all others
MAX_CHARS = 500


@dataclass
class Question:
    id: str
    repo: str          # "click", "pytest" or a GitHub name
    commit: str        # The version just before the fix. "" is the code as it is on this computer
    created: int       # Only for the order within a repo
    text: str
    files: List[str]   # What the fix changed
    functions: List[str] = field(default_factory=list)  # "path.py:Class.method", empty when unknown


def clean_texts(texts: List[str]) -> List[str]:
    """Remove what comes from a project's issue form. Pass all questions of one project."""
    split = [re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines() for text in texts]
    used_by = Counter(line for lines in split for line in {line.strip() for line in lines})

    def is_form(line: str) -> bool:
        return (used_by[line] >= 3 or line.startswith("#")
                or bool(re.match(r"([-*]\s*)?\[[ xX]\]", line)))

    return [
        " ".join(" ".join(lines[:1] + [line for line in lines[1:] if not is_form(line.strip())]).split())[:MAX_CHARS]
        for lines in split
    ]


def load_questions(locbench: Path = LOCBENCH) -> List[Question]:
    """All questions whose files are on this computer."""
    questions = []
    if CLICK.exists():
        questions += [
            Question(f"click_custom_{i}", "click", "", 0, case["question"], case["relevant_files"])
            for i, case in enumerate(json.loads(CLICK.read_text(encoding="utf-8")))]
    if SWEBENCH.exists():
        cases = json.loads(SWEBENCH.read_text(encoding="utf-8"))["instances"].get("pytest-dev/pytest", [])
        questions += [
            Question(case["instance_id"], "pytest", case["base_commit"],
                     int(case["instance_id"].rsplit("-", 1)[1]),  # the pull request number: older is lower
                     text, case["relevant_files"])
            for case, text in zip(cases, clean_texts([c["problem_statement"] for c in cases]))]
    if locbench.exists():
        rows = json.loads(locbench.read_text(encoding="utf-8"))
        for repo in LOCBENCH_REPOS:
            cases = [row for row in rows if row["repo"] == repo]
            questions += [
                Question(case["instance_id"], repo, case["base_commit"], int(case["created_at"]), text,
                         sorted({name.split(":")[0] for name in case["edit_functions"]}), case["edit_functions"])
                for case, text in zip(cases, clean_texts([c["problem_statement"] for c in cases]))]
    return questions
