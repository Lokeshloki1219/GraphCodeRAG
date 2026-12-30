"""Tests for old versions, questions, the benchmark and the self-test. Fast and offline."""
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import run_ingestion
import run_selftest
from graphcoderag.evaluation import benchmark
from graphcoderag.evaluation.git_versions import git, write_version
from graphcoderag.evaluation.metrics import all_found, sign_test
from graphcoderag.evaluation.questions import Question, clean_texts, load_questions
from graphcoderag.retrieval.hybrid_retriever import HybridRetriever
from graphcoderag.storage.faiss_store import FaissVectorStore, cli_collection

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


# ── Self-test ──

BODY = "\ndef helper():\n    pass\n\ndef {0}():\n    helper()\n    a_{0} = 1\n    b_{0} = 2\n    return a_{0} + b_{0}\n"


@pytest.fixture(scope="module")
def package_template(tmp_path_factory):
    repo = _new_repo(tmp_path_factory.mktemp("template") / "package")
    names = ["structures", "runner", "one", "two", "three", "four", "config/argparsing"]
    _commit(repo, "start", {**{f"pkg/{n}.py": BODY.format("start") for n in names},
                            "tests/helper.py": "x = 1\n", "scripts/x.py": "x = 1\n"})
    return repo


@pytest.fixture
def package(package_template, tmp_path):
    shutil.copytree(package_template, tmp_path / "package")
    git(tmp_path / "package", "reset", "-q", "--hard")
    return tmp_path / "package"


def _add_changes(repo, changes):
    """Commit (title, files, author, text) in one git process: a process each takes seconds on Windows."""
    lines = []
    for number, (title, files, author, text) in enumerate(changes):
        lines.append(f"commit refs/heads/main\ncommitter {author} <dev@example.com> {1700000000 + number} +0000\n"
                     f"data {len(title)}\n{title}\n" + "from refs/heads/main^0\n" * (number == 0))
        lines += [f"M 100644 inline {file}\ndata {len(text)}\n{text}\n" for file in files]
    subprocess.run(["git", "-C", str(repo), "fast-import", "--quiet"], input="".join(lines).encode(), check=True)
    git(repo, "reset", "-q", "--hard")


def _change(repo, title, files=("pkg/structures.py",), author="Dev", text=None):
    _add_changes(repo, [(title, files, author, text or BODY.format("changed"))])
    return git(repo, "rev-parse", "HEAD").strip()


def test_changes_that_are_no_good_questions(package):
    structures, good = ["pkg/structures.py"], "Accept a missing value in names"
    changes = [(title, structures, "Dev") for title in (
        "Upgrade ruff in all of the jobs", "Drop an accidental typo here", "Bump version to 2 for everyone",
        "Revert the change of last week", "[pre-commit.ci] update all hooks now",
        "docs: explain the cache much better", "Fix crash now", good)]
    changes += [
        ("Written by a program for you", structures, "helper[bot]"),
        ("Touches six files at the same time",
         [f"pkg/{n}.py" for n in ("structures", "runner", "one", "two", "three", "four")], "Dev"),
        ("Only adds something new to it", ["pkg/brand_new.py"], "Dev"),
        ("Only checks something new in it", ["tests/helper.py"], "Dev"),
        ("Only helps people who work here", ["scripts/x.py"], "Dev"),
        ("config: handle an empty value here", ["pkg/config/argparsing.py"], "Dev"),
        ("Make runner stop on first error", ["pkg/runner.py"], "Dev"),
    ]
    _add_changes(package, [(*change, BODY.format(f"v{n}")) for n, change in enumerate(changes)])
    assert [change.title for change in run_selftest.pick_changes(package)] == [good]


def test_a_tiny_change_is_no_question(package):
    _change(package, "Handle trailing comma in argument names", text=BODY.format("start") + "x = 1\n")
    assert run_selftest.pick_changes(package) == []


@pytest.mark.parametrize("title", [
    "Handle trailing comma in argument names",
    "Let pkg start without a home folder",    # pkg holds the code, so it names nothing
    "Circular imports are found much earlier",  # not "ci"
])
def test_a_change_becomes_a_question(package, title):
    commit = _change(package, title, ["pkg/structures.py", "tests/helper.py"])
    assert run_selftest.pick_changes(package) == [run_selftest.Change(commit, title, ["pkg/structures.py"])]


def test_the_newest_changes_are_taken_and_merges_are_not(package):
    for number in range(3):
        _change(package, f"Handle comma number {number} in names", text=BODY.format(f"v{number}"))
    git(package, "checkout", "-q", "-b", "side", "HEAD~1")
    _change(package, "Accept a missing value in names", ["pkg/one.py"])
    git(package, "checkout", "-q", "main")
    git(package, "-c", "user.name=Dev", "-c", "user.email=dev@example.com",
        "merge", "-q", "--no-ff", "-m", "Join two lines of work here", "side")
    titles = [c.title for c in run_selftest.pick_changes(package, limit=3)]
    assert len(titles) == 3 and "Handle comma number 0 in names" not in titles
    assert not any(t.startswith("Join") for t in titles)


def _loaded(package, changes, folder=""):
    _add_changes(package, [(f"Handle comma number {n} in names", ["pkg/structures.py"], "Dev", BODY.format(f"v{n}"))
                           for n in range(changes)])
    path = package / folder
    run_ingestion.run_ingestion(str(path))
    return path, FaissVectorStore(cli_collection(str(path))).index_dir


def _all_bytes(repo, index_dir):
    return (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"), (repo / ".git" / "index").read_bytes(),
            {p.name: p.read_bytes() for p in index_dir.iterdir()}, sorted(p.name for p in index_dir.parent.iterdir()))


def test_the_selftest_reports_and_changes_nothing(package, capsys):
    _, index_dir = _loaded(package, 12)
    (package / "pkg" / "runner.py").write_text("mine = 1\n")
    before = _all_bytes(package, index_dir)
    capsys.readouterr()
    assert run_selftest.main([]) == 0
    text = capsys.readouterr().out
    assert "Testing search on 12 past changes of package" in text
    assert len(re.findall(r"(?:top 10|place) +\d+ of 12", text)) == 3 and "up to 28 points" in text
    assert _all_bytes(package, index_dir) == before


def test_what_the_selftest_counts(package, monkeypatch, capsys):
    _loaded(package, 12)

    def found(self, title, **_):
        number = int(re.search(r"\d+", title)[0])
        files = ["pkg\\structures.py"] * (number < 4) + ["pkg\\one.py"] + ["pkg\\structures.py"] * (number < 9)
        return [SimpleNamespace(file_path=f) for f in files]
    monkeypatch.setattr(HybridRetriever, "retrieve", found)
    assert run_selftest.main([]) == 0
    counts = re.findall(r"(?:top 10|place) +(\d+) of 12", capsys.readouterr().out)
    assert counts == ["9", "9", "4"]


def test_stopping_halfway_changes_nothing(package, monkeypatch):
    _, index_dir = _loaded(package, 12)
    before, asked = _all_bytes(package, index_dir), []

    def stop(self, title, **_):
        asked.append(title)
        if len(asked) == 3:
            raise KeyboardInterrupt
        return []
    monkeypatch.setattr(HybridRetriever, "retrieve", stop)
    with pytest.raises(KeyboardInterrupt):
        run_selftest.main([])
    assert _all_bytes(package, index_dir) == before


def test_a_change_that_cannot_be_searched_is_counted(package, monkeypatch, capsys):
    _loaded(package, 12)
    real = run_selftest.write_version

    def fail_once(repo, commit, folder, failed=[]):
        if not failed:
            failed.append(commit)
            raise RuntimeError("network down")
        return real(repo, commit, folder)
    monkeypatch.setattr(run_selftest, "write_version", fail_once)
    assert run_selftest.main([]) == 0
    text = capsys.readouterr().out
    assert "1 change could not be searched" in text and "network down" in text and "of 11" in text


def test_a_repo_without_history_gets_the_command(package, tmp_path, capsys):
    _change(package, "Handle trailing comma in argument names")
    git(tmp_path, "clone", "-q", "--depth", "1", package.as_uri(), "shallow")
    run_ingestion.run_ingestion(str(tmp_path / "shallow"))
    assert run_selftest.main([]) == 1
    assert f'git -C "{(tmp_path / "shallow").resolve()}" fetch --unshallow' in capsys.readouterr().out


def test_too_few_changes(package, capsys):
    _loaded(package, 9)
    assert run_selftest.main([]) == 1
    text = capsys.readouterr().out
    assert "Only 9 " in text and "10 are needed" in text


def test_a_folder_inside_a_git_repo(package, capsys):
    _change(package, "Accept a missing value in names", ["scripts/x.py"])
    path, _ = _loaded(package, 10, folder="pkg")
    changes = run_selftest.pick_changes(path)
    assert len(changes) == 10 and changes[0].files == ["structures.py"]
    capsys.readouterr()
    assert run_selftest.main([]) == 0
    text = capsys.readouterr().out
    assert "Testing search on 10 past changes of pkg" in text and "could not" not in text


def test_not_a_git_repo(tmp_path, capsys):
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "app.py").write_text(LINKED.format("go"))
    run_ingestion.run_ingestion(str(tmp_path / "plain"))
    assert run_selftest.main([]) == 1
    assert "no git history" in capsys.readouterr().out


def test_a_loaded_folder_that_is_gone(package, capsys):
    path, _ = _loaded(package, 1)
    path.rename(path.with_name("moved"))
    assert run_selftest.main([]) == 1
    assert "Load it again" in capsys.readouterr().out
