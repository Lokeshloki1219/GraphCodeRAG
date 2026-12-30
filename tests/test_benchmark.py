"""Tests for old versions, questions, the benchmark and the self-test. Fast and offline."""
import json
import subprocess
from pathlib import Path

import pytest

from graphcoderag.evaluation.git_versions import git, write_version
from graphcoderag.evaluation.metrics import all_found, sign_test
from graphcoderag.evaluation.questions import clean_texts, load_questions

pytestmark = pytest.mark.usefixtures("sandbox")


# ── Old versions of a repo ──

def _commit(repo, title, files, author="Dev"):
    """Commit these files. None deletes a file. Returns the commit."""
    for name, text in files.items():
        path = Path(repo) / name
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", f"user.name={author}", "-c", "user.email=dev@example.com", "commit", "-q", "-m", title)
    return git(repo, "rev-parse", "HEAD").strip()


def _new_repo(folder):
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    return folder


@pytest.fixture
def history(tmp_path):
    """A repo with three commits: (folder, [first, second, third])."""
    repo = _new_repo(tmp_path / "history")
    return repo, [
        _commit(repo, "first", {"app.py": "def one():\n    pass\n", "old.py": "def gone():\n    pass\n",
                                ".gitattributes": "old.py export-ignore\n"}),
        _commit(repo, "second", {"app.py": "def two():\n    pass\n"}),
        _commit(repo, "third", {"old.py": None}),
    ]


def _state(repo):
    return (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"),
            git(repo, "symbolic-ref", "HEAD"), (Path(repo) / ".git" / "index").read_bytes(),
            {p.name: p.read_bytes() for p in Path(repo).glob("*.py")})


def test_an_old_version_is_complete(history, tmp_path):
    repo, commits = history
    code = write_version(repo, commits[0], tmp_path / "v")
    assert "def one" in (code / "app.py").read_text() and (code / "old.py").exists()


def test_the_same_folder_can_take_the_next_version(history, tmp_path):
    repo, commits = history
    write_version(repo, commits[0], tmp_path / "v")
    code = write_version(repo, commits[2], tmp_path / "v")
    assert "def two" in (code / "app.py").read_text() and not (code / "old.py").exists()


def test_the_users_repo_is_untouched(history, tmp_path):
    repo, commits = history
    (repo / "app.py").write_text("def mine():\n    pass\n")
    (repo / "staged.py").write_text("x = 1\n")
    git(repo, "add", "staged.py")
    (repo / "new.py").write_text("y = 1\n")
    before = _state(repo)
    write_version(repo, commits[0], tmp_path / "v")
    with pytest.raises(subprocess.CalledProcessError):
        write_version(repo, "0" * 40, tmp_path / "v")
    assert _state(repo) == before


def test_a_sparse_checkout_still_gives_all_files(history, tmp_path):
    repo, commits = history
    git(repo, "sparse-checkout", "set", "--no-cone", "nothing")
    assert not (repo / "app.py").exists()
    assert (write_version(repo, commits[0], tmp_path / "v") / "app.py").exists()


def test_a_partial_copy_gets_its_files(history, tmp_path):
    repo, commits = history
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(tmp_path, "clone", "-q", "--filter=blob:none", "--no-checkout", repo.as_uri(), "partial")
    code = write_version(tmp_path / "partial", commits[0], tmp_path / "v")
    assert "def one" in (code / "app.py").read_text() and (code / "old.py").exists()


# ── Questions and what counts as right ──

def test_form_text_is_removed_and_the_title_stays():
    form = ("\n\n### Checklist\n- [x] I searched\nDO NOT REMOVE OR SKIP THE ISSUE TEMPLATE\n"
            "<!-- hidden\nnote -->\n")
    texts = clean_texts([f"Title {i}{form}Real report {i}" for i in range(3)])
    assert texts == [f"Title {i} Real report {i}" for i in range(3)]


def test_a_line_in_two_questions_stays_and_text_ends_at_500():
    assert clean_texts(["A\nsame", "B\nsame"]) == ["A same", "B same"]
    assert len(clean_texts(["T\n" + "word " * 300])[0]) == 500


def test_a_line_repeated_inside_one_question_stays():
    assert clean_texts(["A\nx\nx\nx"]) == ["A x x x"]


def test_the_same_title_three_times_stays():
    assert clean_texts(["Crash", "Crash", "Crash"]) == ["Crash"] * 3


def test_locbench_rows_become_questions(tmp_path):
    row = {"repo": "dask/dask", "instance_id": "dask__dask-1", "base_commit": "abc", "created_at": 5,
           "problem_statement": "Title\r\n\r\nReport",
           "edit_functions": ["dask/a.py:A.run", "dask/a.py:help", "dask/b.py:go"]}
    file = tmp_path / "locbench.json"
    file.write_text(json.dumps([row, {**row, "repo": "other/project"}]))
    question, = [q for q in load_questions(file) if q.repo == "dask/dask"]
    assert (question.id, question.commit, question.text) == ("dask__dask-1", "abc", "Title Report")
    assert question.files == ["dask/a.py", "dask/b.py"] and len(question.functions) == 3


def test_right_means_every_changed_file():
    assert all_found(["b.py", "x\\a.py"], ["x/a.py", "b.py"])
    assert not all_found(["b.py"], ["x/a.py", "b.py"])
    assert not all_found(["b.py"], [])


@pytest.mark.parametrize("better, worse, p", [
    (4, 0, .125), (6, 0, .03125), (15, 5, .0414), (5, 15, .0414), (3, 3, 1), (0, 0, 1)])
def test_sign_test(better, worse, p):
    assert sign_test(better, worse) == pytest.approx(p, abs=1e-4)
