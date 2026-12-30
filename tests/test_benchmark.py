"""Tests for old versions, questions, the benchmark and the self-test. Fast and offline."""
import json
import subprocess
from pathlib import Path

import pytest

from graphcoderag.evaluation import benchmark
from graphcoderag.evaluation.git_versions import git, write_version
from graphcoderag.evaluation.metrics import all_found, sign_test
from graphcoderag.evaluation.questions import Question, clean_texts, load_questions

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


# ── The benchmark ──

LINKED = "def helper():\n    pass\n\ndef {}():\n    helper()\n"


@pytest.fixture
def project(tmp_path):
    """Two versions with links: gone.py exists only in the first."""
    repo = _new_repo(tmp_path / "project")
    return repo, [
        _commit(repo, "one", {"app.py": LINKED.format("one"), "gone.py": LINKED.format("gone")}),
        _commit(repo, "two", {"app.py": LINKED.format("two"), "gone.py": None}),
    ]


def _question(number, commit, files=("app.py",)):
    return Question(f"q{number}", "project", commit, number, f"secret question {number}", list(files))


def _run(project, out, *questions):
    benchmark.run(list(questions), {"project": project[0]}, out)
    return {row["id"]: row for row in benchmark.read_rows(out)}


def test_each_question_is_searched_in_its_own_version(project, tmp_path):
    first, last = project[1]
    # Newest first: the run sorts by date
    rows = _run(project, tmp_path / "r.jsonl", _question(2, last), _question(1, first, ["gone.py"]))
    for method in ("A", "B_vec", "B_hybrid"):
        assert {path for path, _ in rows["q1"]["found"][method]} == {"app.py", "gone.py"}
        assert {path for path, _ in rows["q2"]["found"][method]} == {"app.py"}
    names = {name for _, name in rows["q2"]["found"]["B_hybrid"]}
    assert "two" in names and "one" not in names


def test_a_question_on_the_code_as_it_is(project, tmp_path):
    (project[0] / "app.py").write_text(LINKED.format("mine"))
    row = _run(project, tmp_path / "r.jsonl", _question(1, ""))["q1"]
    assert "mine" in {name for _, name in row["found"]["B_vec"]}


def test_a_stopped_run_continues(project, tmp_path):
    out, (first, last) = tmp_path / "r.jsonl", project[1]
    _run(project, out, _question(1, first))
    before = out.read_text()
    with open(out, "a") as f:
        f.write('{"id": "q2", "rep')  # stopped while writing
    assert set(_run(project, out, _question(1, first), _question(2, last))) == {"q1", "q2"}
    assert out.read_text().startswith(before)
    assert len(benchmark.read_rows(out)) == 2


def test_a_failed_question_is_listed_and_tried_again(project, tmp_path):
    out, (first, last) = tmp_path / "r.jsonl", project[1]
    rows = _run(project, out, _question(1, "0" * 40), _question(2, last))
    assert "error" in rows["q1"] and "found" in rows["q2"]
    rows = _run(project, out, _question(1, first), _question(2, last))
    assert "error" not in rows["q1"] and len(rows) == 2


def test_an_answer_outside_the_version_is_an_error(project, tmp_path):
    row = _run(project, tmp_path / "r.jsonl", _question(1, project[1][1], ["gone.py"]))["q1"]
    assert "gone.py" in row["error"]


def test_results_of_other_code_are_not_mixed(project, tmp_path, monkeypatch):
    out = tmp_path / "r.jsonl"
    _run(project, out, _question(1, project[1][0]))
    monkeypatch.setattr(benchmark, "_code_id", lambda: "changed")
    with pytest.raises(SystemExit) as stopped:
        _run(project, out, _question(2, project[1][1]))
    assert str(out) in str(stopped.value) and "--out" in str(stopped.value)


def test_no_question_text_in_the_results(project, tmp_path):
    _run(project, tmp_path / "r.jsonl", _question(1, project[1][0]), _question(2, "0" * 40))
    assert "secret" not in (tmp_path / "r.jsonl").read_text()


def test_without_a_graphics_card_it_stops(monkeypatch, tmp_path):
    import torch
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    ran = []
    monkeypatch.setattr(benchmark, "run", lambda *args: ran.append(args))
    with pytest.raises(SystemExit) as stopped:
        benchmark.main(["--out", str(tmp_path / "r.jsonl")])
    assert "venv/Scripts/python.exe" in str(stopped.value) and "--cpu" in str(stopped.value) and not ran
    benchmark.main(["--cpu", "--out", str(tmp_path / "r.jsonl")])
    assert ran


def _rows(only_graph, only_code, both, failed=0):
    right, wrong = [["a.py", "f"]], [["b.py", "g"]]
    kinds = [(wrong, right)] * only_graph + [(right, wrong)] * only_code + [(right, right)] * both
    rows = [{"id": f"q{i}", "repo": "project", "commit": "", "wanted": {"files": ["a.py"], "functions": ["a.py:f"]},
             "found": {"A": wrong, "B_vec": code, "B_hybrid": graph}} for i, (code, graph) in enumerate(kinds)]
    return rows + [{"id": f"broken{i}", "repo": "project", "error": "git"} for i in range(failed)]


def test_the_answer_comes_only_from_a_complete_run():
    text = benchmark.report(_rows(6, 0, 10), total=16)
    assert "clear difference: better with the graph (6 better, 0 worse, p = 0.031)" in text
    assert "no clear difference (4 better, 0 worse, p = 0.125)" in benchmark.report(_rows(4, 0, 10), total=14)
    assert "clear difference: worse with the graph" in benchmark.report(_rows(0, 6, 10), total=16)
    text = benchmark.report(_rows(6, 0, 10), total=148)
    assert "No answer yet: 16 of 148 questions" in text and "clear difference" not in text


def test_failed_questions_are_named_in_the_report():
    text = benchmark.report(_rows(6, 0, 10, failed=1), total=17)
    assert "clear difference: better" in text and "1 could not be run: broken0" in text


def test_only_the_first_ten_pieces_count():
    row = _rows(0, 0, 1)[0]
    row["found"]["B_hybrid"] = [["b.py", "g"]] * 10 + [["a.py", "f"]]
    assert "(0 better, 1 worse" in benchmark.report([row], total=1)


# ── Downloading Loc-Bench ──

def test_an_interrupted_clone_is_not_used(project, tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "FOLDER", tmp_path / "benchmark")
    monkeypatch.setattr(benchmark, "GITHUB", tmp_path.as_uri() + "/")
    monkeypatch.setattr(benchmark, "LOCBENCH_REPOS", ["project"])
    leftover = tmp_path / "benchmark" / "repos" / "project.tmp"
    leftover.mkdir(parents=True)
    (leftover / "half").write_text("x")
    folder = benchmark.clone("project")
    assert folder.name == "project" and not leftover.exists() and not (folder / "half").exists()
    assert (write_version(folder, project[1][0], tmp_path / "v") / "gone.py").exists()

    monkeypatch.setattr(benchmark, "git", lambda *_, **__: pytest.fail("cloned twice"))
    assert benchmark.clone("project") == folder


def test_a_version_outside_the_clone_is_fetched(project, tmp_path):
    repo, _ = project
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(tmp_path, "clone", "-q", repo.as_uri(), "copy")
    later = _commit(repo, "later", {"later.py": LINKED.format("later")})
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    benchmark.fetch_missing(tmp_path / "copy", [later])
    assert (write_version(tmp_path / "copy", later, tmp_path / "v") / "later.py").exists()


def test_download_says_what_and_how_much_first(monkeypatch, capsys, tmp_path):
    shown = []
    monkeypatch.setattr(benchmark, "LOCBENCH", tmp_path / "locbench.json")
    monkeypatch.setattr(benchmark, "_locbench_rows", lambda: shown.append(capsys.readouterr().out) or [])
    with pytest.raises(SystemExit, match="118"):  # not the questions the benchmark was made for
        benchmark.main(["--download"])
    for word in ("GitHub", "Hugging Face", "620 MB", "benchmark"):
        assert word in shown[0]
    assert not (tmp_path / "locbench.json").exists()
