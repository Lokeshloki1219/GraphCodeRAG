"""Tests for old versions, questions, the benchmark and the self-test. Fast and offline."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import run_ingestion
import run_selftest
from graphcoderag.evaluation import benchmark, swebench_runner_v2
from graphcoderag.evaluation.git_versions import git, write_version
from graphcoderag.evaluation.metrics import all_found, sign_test
from graphcoderag.evaluation.questions import HELD_BACK, Question, clean_texts, load_questions
from graphcoderag.ingestion.history import past_changes, read_history
from graphcoderag.retrieval.mix_retriever import Answer, MixRetriever
from graphcoderag.storage import embedding, faiss_store
from graphcoderag.storage.clue_store import ClueStore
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


def test_the_users_hooks_do_not_run(history, tmp_path):
    repo, commits = history
    hook = repo / ".git" / "hooks" / "post-index-change"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{(tmp_path / 'hook ran').as_posix()}'\n", newline="\n")
    hook.chmod(0o755)
    write_version(repo, commits[0], tmp_path / "v")
    assert not (tmp_path / "hook ran").exists()


def test_a_partial_copy_gets_its_files(history, tmp_path):
    repo, commits = history
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(tmp_path, "clone", "-q", "--filter=blob:none", "--no-checkout", repo.as_uri(), "partial")
    code = write_version(tmp_path / "partial", commits[0], tmp_path / "v")
    assert "def one" in (code / "app.py").read_text() and (code / "old.py").exists()


# ── Past changes ──

def test_past_changes_come_newest_first_with_their_python_files(history):
    repo, (first, second, _) = history
    before = _state(repo)
    assert read_history(repo) == [("third", ["old.py"]), ("second", ["app.py"]), ("first", ["app.py", "old.py"])]
    assert read_history(repo, second) == [("second", ["app.py"]), ("first", ["app.py", "old.py"])]  # nothing later
    assert _state(repo) == before


def test_past_changes_of_a_subfolder(tmp_path):
    repo = _new_repo(tmp_path / "repo")
    _commit(repo, "inside", {"src/pkg/a.py": "a = 1\n", "b.py": "b = 1\n"})
    _commit(repo, "outside", {"b.py": "b = 2\n"})
    assert read_history(repo / "src") == [("inside", ["pkg/a.py"])]


def test_past_changes_in_any_alphabet_are_read_and_cut(tmp_path):
    repo = _new_repo(tmp_path / "repo")
    _commit(repo, "Исправить ошибку 🐛 " + "x" * 2000, {"é.py": "a = 1\n"})
    ((message, files),) = read_history(repo)
    assert message.startswith("Исправить ошибку 🐛") and len(message) == 1000 and files == ["é.py"]


def test_merges_are_not_past_changes_but_what_they_join_is(package):
    git(package, "checkout", "-q", "-b", "side")
    _commit(package, "On the side", {"pkg/one.py": "a = 1\n"})
    git(package, "checkout", "-q", "main")
    git(package, "-c", "user.name=Dev", "-c", "user.email=dev@example.com",
        "merge", "-q", "--no-ff", "-m", "Join", "side")
    assert sorted(message for message, _ in read_history(package)) == ["On the side", "start"]


def test_a_change_that_a_merge_dropped_is_still_a_past_change(package):
    git(package, "checkout", "-q", "-b", "side")
    _commit(package, "On the side", {"pkg/one.py": "a = 1\n"})
    git(package, "checkout", "-q", "main")
    git(package, "-c", "user.name=Dev", "-c", "user.email=dev@example.com",
        "merge", "-q", "-s", "ours", "-m", "Join", "side")
    assert "On the side" in [message for message, _ in read_history(package)]


def test_a_renamed_file_counts_under_both_names(history):
    repo, _ = history
    text = (repo / "app.py").read_text()
    _commit(repo, "rename", {"app.py": None, "new.py": text})
    assert read_history(repo)[0] == ("rename", ["app.py", "new.py"])


@pytest.fixture
def program_starts(history, tmp_path, monkeypatch):
    """Lets the settings of the history repo name a program, and tells whether git started it."""
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)  # conftest.py switches one of these settings off
    repo, _ = history
    program = tmp_path / "program.sh"
    program.write_text(f"#!/bin/sh\ntouch '{(tmp_path / 'it ran').as_posix()}'\n", newline="\n")
    program.chmod(0o755)
    signed = git(repo, "cat-file", "commit", "HEAD").replace(
        "\n\n", "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----\n\n", 1)
    (tmp_path / "commit").write_text(signed, newline="\n")
    git(repo, "reset", "-q", "--soft", git(repo, "hash-object", "-t", "commit", "-w", tmp_path / "commit").strip())
    git(repo, "config", "gpg.program", program.as_posix())
    git(repo, "config", "log.showSignature", "true")
    git(repo, "config", "core.fsmonitor", f"'{program.as_posix()}'")  # run by a shell

    def ran():
        there = (tmp_path / "it ran").exists()
        (tmp_path / "it ran").unlink(missing_ok=True)
        return there
    for command in ("log", "ls-files"):  # without care, the program starts
        subprocess.run(["git", "-C", str(repo), command], check=True, capture_output=True)
        assert ran()
    return ran


def test_a_repo_cannot_start_its_own_program(history, program_starts):
    repo, _ = history
    assert read_history(repo)[0] == ("third", ["old.py"]) and not program_starts()
    run_selftest.pick_changes(repo)
    assert not program_starts()


@pytest.mark.skipif(os.name != "nt", reason="only Windows looks for programs in the current folder")
def test_a_git_program_inside_a_repo_is_not_started(tmp_path):
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe", tmp_path / "git.exe")
    env = {name: value for name, value in os.environ.items() if name.lower() != "nodefaultcurrentdirectoryinexepath"}
    code = "import graphcoderag, subprocess; subprocess.run(['git', '--version'], check=True)"
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True,
                          env={**env, "PYTHONPATH": str(Path(run_selftest.__file__).parent)})
    assert done.stdout.startswith("git version"), done.stdout + done.stderr


@pytest.mark.parametrize("name, place", [("GIT_DIR", ".git"), ("GIT_COMMON_DIR", ".git"),
                                         ("GIT_OBJECT_DIRECTORY", ".git/objects")])
def test_a_git_hook_does_not_lead_to_another_repo(history, tmp_path, monkeypatch, name, place):
    """Git tells its hooks which repo they belong to. A load started there reads another one."""
    other = _new_repo(tmp_path / "other")
    _commit(other, "other", {"b.py": "b = 1\n"})
    monkeypatch.setenv(name, str(other / place))
    assert read_history(history[0])[0][0] == "third"


def test_reading_past_changes_downloads_nothing(history, tmp_path):
    repo, _ = history
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(tmp_path, "clone", "-q", "--filter=tree:0", "--no-checkout", repo.as_uri(), "partial")
    with pytest.raises(subprocess.CalledProcessError):  # the lists of files are missing
        read_history(tmp_path / "partial")


@pytest.mark.parametrize("name, value", [("remote.origin.promisor", "true"), ("remote.origin.promisor", "yes"),
                                         ("remote.origin.promisor", "1"), ("extensions.partialClone", "origin")])
def test_an_older_git_downloads_nothing_either(history, tmp_path, monkeypatch, name, value):
    """Git before 2.45 has no way to forbid it. It does not know the option and ignores the variable."""
    repo, _ = history
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(tmp_path, "clone", "-q", "--filter=tree:0", "--no-checkout", repo.as_uri(), "partial")
    git(tmp_path / "partial", "config", "--unset", "remote.origin.promisor")
    git(tmp_path / "partial", "config", name, value)  # every way to say that files were left out
    original = subprocess.run

    def older(command, env, **options):
        if "--no-lazy-fetch" in command:
            return subprocess.CompletedProcess(command, 129, b"", b"unknown option: --no-lazy-fetch")
        return original(command, env={k: v for k, v in env.items() if k != "GIT_NO_LAZY_FETCH"}, **options)
    monkeypatch.setattr(subprocess, "run", older)
    before = git(tmp_path / "partial", "count-objects", "-v")
    commits, note = past_changes(tmp_path / "partial")
    assert commits == [] and "no-lazy-fetch" in note
    assert git(tmp_path / "partial", "count-objects", "-v") == before
    assert read_history(repo)[0][0] == "third"  # a full copy keeps its past changes


def test_odd_messages_and_file_names_are_read_as_they_are(tmp_path):
    """Windows cannot store such names, but the history of a repo from Linux can hold them."""
    def write(*args, text):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=Dev", "-c", "user.email=dev@example.com",
                               *args], input=text.encode(), capture_output=True, check=True).stdout.decode().strip()
    git(tmp_path, "init", "-q")
    names = ["a.py", "carriage\rreturn.py", 'odd"name.py', "two\nlines.py"]
    message = "fix parser\n\na.py\na.py\n\x01remainder\x03"
    parent, expected = [], []
    for text in (message, "", "lines\r\nof\rall kinds"):
        blob = write("hash-object", "-w", "--stdin", text=f"x = {text!r}\n")
        tree = write("mktree", "-z", text="".join(f"100644 blob {blob}\t{name}\0" for name in names))
        commit = write("commit-tree", tree, *parent, text=text)
        parent = ["-p", commit]
        expected.insert(0, (text.replace("\r\n", "\n").replace("\r", "\n"), names))
    assert read_history(tmp_path, commit) == expected


def test_no_past_changes_without_a_git_repo(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        read_history(tmp_path)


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


@pytest.fixture
def linked(tmp_path, monkeypatch):
    """A question whose answer, far.py, is linked to the best result but is not much like the question."""
    repo = _new_repo(tmp_path / "linked")
    near = "def near{0}():\n    pass\n"
    commit = _commit(repo, "one", {
        "start.py": "from far import helper\n\ndef start():\n    helper()\n", "far.py": "def helper():\n    pass\n",
        **{f"near{n}.py": near.format(n) for n in range(25)}})

    def embed(texts, **_):
        rows = np.zeros((len(texts), 768), dtype=np.float32)
        for row, text in zip(rows, texts):
            # like the question: start most, then the 25 others, far.py a little less
            row[0] = 1.0 if "def start" in text or "secret" in text else .88 if "helper" in text else .9
            row[1] = np.sqrt(1 - row[0] ** 2)
        return rows
    monkeypatch.setattr(faiss_store, "embed_texts", embed)
    for module in (embedding, faiss_store):
        monkeypatch.setattr(module, "embed_query", lambda question: embed([question]))

    def ask():
        benchmark.run([Question("q", "linked", commit, 0, "secret", ["far.py"])], {"linked": repo},
                      tmp_path / "r.jsonl")
        return benchmark.read_rows(tmp_path / "r.jsonl")[0]
    return ask


def test_only_the_graph_method_uses_the_graph(linked):
    found = linked()["found"]
    assert "far.py" in {path for path, _ in found["B_hybrid"]}
    assert "far.py" not in {path for path, _ in found["B_vec"]}


def test_a_hidden_error_in_the_graph_part_is_not_a_result(linked, monkeypatch):
    def fail(*_, **__):
        raise RuntimeError("index broken")
    monkeypatch.setattr(FaissVectorStore, "get_embedding_by_id", fail)
    assert "index broken" in linked().get("error", "")


def test_a_hidden_error_in_the_name_filter_is_not_a_result(project, tmp_path, monkeypatch):
    def fail(*_, **__):
        raise RuntimeError("index broken")
    monkeypatch.setattr(FaissVectorStore, "get_ids_by_filter", fail)
    question = _question(1, project[1][0])
    question.text = "one in app.py"  # names a file, so that the filtered search runs too
    row = _run(project, tmp_path / "r.jsonl", question)["q1"]
    assert "index broken" in row.get("error", "")


def test_a_broken_graphics_card_stops_the_run(project, tmp_path, monkeypatch):
    def fail(*_, **__):
        raise RuntimeError("CUDA error: out of memory")
    monkeypatch.setattr(benchmark, "retrieve_all_pipelines", fail)
    out = tmp_path / "r.jsonl"
    with pytest.raises(SystemExit, match="same command again"):
        _run(project, out, _question(1, project[1][0]), _question(2, project[1][1]))
    assert [row["id"] for row in benchmark.read_rows(out)] == ["q1"]


def test_a_failed_version_leaves_nothing_for_the_next(project, tmp_path, monkeypatch):
    first, last = project[1]
    real = benchmark.write_version

    def half_done(repo, commit, folder):
        code = real(repo, commit, folder)
        if commit == first:
            (code / "left.py").write_text(LINKED.format("left"))
            raise RuntimeError("stopped halfway")
        return code
    monkeypatch.setattr(benchmark, "write_version", half_done)
    rows = _run(project, tmp_path / "r.jsonl", _question(1, first), _question(2, last))
    assert "error" in rows["q1"]
    assert {path for path, _ in rows["q2"]["found"]["A"]} == {"app.py"}


def test_only_changes_before_the_question_are_used(project, tmp_path, monkeypatch):
    first, last = project[1]
    given, load = [], benchmark.ensure_ast_ingested

    def watched(key, path, commits):
        given.append([message for message, _ in commits])
        return load(key, path, commits)
    monkeypatch.setattr(benchmark, "ensure_ast_ingested", watched)
    rows = _run(project, tmp_path / "r.jsonl", _question(1, first), _question(2, last))
    assert given == [["one"], ["two", "one"]]
    assert rows["q1"]["past"] is False and "sure" in rows["q1"] and rows["q1"]["found"]["mix"]


def test_a_failed_history_is_not_a_result(project, tmp_path, monkeypatch):
    def fail(*_):
        raise RuntimeError("git broken")
    monkeypatch.setattr(benchmark, "read_history", fail)
    assert "git broken" in _run(project, tmp_path / "r.jsonl", _question(1, project[1][0]))["q1"].get("error", "")


def test_a_search_that_finds_nothing_is_not_a_result(project, tmp_path, monkeypatch):
    # A damaged index is only logged, and every method finds nothing in it
    monkeypatch.setattr(faiss_store.FaissVectorStore, "search", lambda *_, **__: [])
    assert "found nothing" in _run(project, tmp_path / "r.jsonl", _question(1, project[1][0]))["q1"].get("error", "")


def test_two_runs_at_once_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "run", lambda *_: pytest.fail("ran beside another"))
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        monkeypatch.setattr(benchmark, "LOCK_PORT", other.getsockname()[1])
        with pytest.raises(SystemExit, match="already running"):
            benchmark.main(["--cpu", "--out", str(tmp_path / "r.jsonl")])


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
    assert "exam may not be taken again" in str(stopped.value)


def test_no_question_text_in_the_results(project, tmp_path):
    _run(project, tmp_path / "r.jsonl", _question(1, project[1][0]), _question(2, "0" * 40))
    assert "secret" not in (tmp_path / "r.jsonl").read_text()


def test_without_a_graphics_card_it_stops(monkeypatch, tmp_path):
    import torch
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(benchmark, "LOCK_PORT", 0)  # any free one: a real run may be going on
    ran = []
    monkeypatch.setattr(benchmark, "run", lambda *args: ran.append(args))
    with pytest.raises(SystemExit) as stopped:
        benchmark.main(["--out", str(tmp_path / "r.jsonl")])
    assert "venv/Scripts/python.exe" in str(stopped.value) and "--cpu" in str(stopped.value) and not ran
    benchmark.main(["--cpu", "--out", str(tmp_path / "r.jsonl")])
    assert ran


def _rows(only_mix, only_graph, both, failed=0):
    right, wrong = [["a.py", "f"]], [["b.py", "g"]]
    kinds = [(wrong, right)] * only_mix + [(right, wrong)] * only_graph + [(right, right)] * both
    rows = [{"id": f"q{i}", "repo": "project", "commit": "", "wanted": {"files": ["a.py"], "functions": ["a.py:f"]},
             "found": {**dict.fromkeys(benchmark.METHODS, wrong), "B_hybrid": graph, "mix": mix},
             "sure": True, "past": True} for i, (graph, mix) in enumerate(kinds)]
    return rows + [{"id": f"broken{i}", "repo": "project", "error": "git"} for i in range(failed)]


def test_the_answer_comes_only_from_a_complete_run():
    text = benchmark.report(_rows(6, 0, 10), total=16)
    assert "clear difference: better with the new mix (6 better, 0 worse, p = 0.031)" in text
    assert "no clear difference (4 better, 0 worse, p = 0.125)" in benchmark.report(_rows(4, 0, 10), total=14)
    assert "clear difference: worse with the new mix" in benchmark.report(_rows(0, 6, 10), total=16)
    text = benchmark.report(_rows(6, 0, 10), total=148)
    assert "No answer yet: 16 of 148 questions" in text and "clear difference" not in text


def test_failed_questions_are_named_in_the_report():
    text = benchmark.report(_rows(6, 0, 13, failed=1), total=20)
    assert "clear difference: better" in text and "1 could not be run: broken0" in text


def test_no_answer_when_many_questions_failed():
    text = benchmark.report(_rows(6, 0, 34, failed=108), total=148)
    assert "No answer yet: 108 of 148 questions could not be run" in text and "clear difference" not in text


def test_both_methods_get_the_same_number_of_pieces():
    row = _rows(0, 0, 1)[0]
    row["found"]["B_hybrid"] = [["b.py", "g"]] * 8
    row["found"]["mix"] = [["b.py", "g"]] * 8 + [["a.py", "f"]]
    text = benchmark.report([row], total=1)
    assert "(0 better, 0 worse" in text and "1 question" in text and "fewer than 10 pieces" in text
    row["found"]["mix"].insert(0, ["a.py", "f"])
    assert "(1 better, 0 worse" in benchmark.report([row], total=1)


def test_only_the_first_ten_pieces_count():
    row = _rows(0, 0, 1)[0]
    row["found"]["mix"] = [["b.py", "g"]] * 10 + [["a.py", "f"]]
    assert "(0 better, 1 worse" in benchmark.report([row], total=1)


def test_the_limits_that_were_set_before_the_exam():
    assert "no clear difference (16 better, 6 worse, p = 0.052)" in benchmark.report(_rows(16, 6, 0), total=22)
    assert "No answer yet" in benchmark.report(_rows(6, 0, 12, failed=2), total=20)
    # "sure" and "not sure" right, out of 20 each: too seldom right, too close together, just enough
    for right, answer in (((13, 0), "goes"), ((16, 14), "goes"), ((14, 11), "stays")):
        rows = _rows(0, 0, 40)
        for i, row in enumerate(rows):
            row["sure"] = i < 20
            if i % 20 >= right[i // 20]:
                row["found"]["mix"] = [["b.py", "g"]]
        assert f"The label {answer}." in benchmark.report(rows, total=40)


def test_past_changes_are_left_out_where_it_says_so(project, tmp_path, monkeypatch):
    def retrieve(self, question, top_k, use_past=True):
        return Answer([SimpleNamespace(file_path=f"with past: {use_past}", name="")], None)
    monkeypatch.setattr(MixRetriever, "retrieve", retrieve)
    found = _run(project, tmp_path / "r.jsonl", _question(1, project[1][0]))["q1"]["found"]
    assert found["no_past"] == [["with past: False", ""]] and found["mix"] == [["with past: True", ""]]


def test_the_label_is_judged_in_the_exam_only():
    rows, late = _rows(6, 0, 10), [["b.py", "g"], ["a.py", "f"]]  # found, but not in first place
    for row in rows[:4]:
        row["sure"], row["found"]["mix"] = False, late
    text = benchmark.report(rows, total=16)
    assert '"sure" was right 12 of 12 times (100%), "not sure" 0 of 4 (0%). The label stays.' in text
    for row in rows[4:9]:
        row["found"]["mix"] = late
    text = benchmark.report(rows, total=16)
    assert '"sure" was right 7 of 12 times (58%)' in text and "The label goes." in text
    text = benchmark.report(rows, total=16, practice=True)
    assert text.startswith("Practice") and "7 of 12" in text and "The label" not in text


def test_a_label_that_is_always_the_same_goes():
    assert "The label goes." in benchmark.report(_rows(6, 0, 10), total=16)


def test_projects_without_past_changes_are_named():
    rows = _rows(6, 0, 10)
    rows[0]["past"] = False
    assert "Searched without past changes: project (1)" in benchmark.report(rows, total=16)


@pytest.fixture
def chosen(monkeypatch, tmp_path):
    """The projects a command would search, without searching them."""
    monkeypatch.setattr(benchmark, "LOCK_PORT", 0)
    monkeypatch.setattr(benchmark, "_repo_folder", lambda repo: tmp_path)
    monkeypatch.setattr(benchmark, "load_questions", lambda: [
        Question(repo, repo, "", 0, "", []) for repo in ["click", "python/mypy", *HELD_BACK]])
    ran = []
    monkeypatch.setattr(benchmark, "run", lambda questions, *_: ran.append({q.repo for q in questions}))

    def command(*options):
        benchmark.main(["--cpu", "--out", str(tmp_path / "r.jsonl"), *options])
        return ran[-1]
    return command


def test_held_back_projects_are_only_searched_in_the_exam(chosen):
    assert chosen() == {"click", "python/mypy"} and chosen("--repos", "mypy") == {"python/mypy"}
    assert chosen("--exam") == set(HELD_BACK)
    for options in (["--repos", "keras"], ["--repos", "click,keras"], ["--exam", "--repos", "keras"]):
        with pytest.raises(SystemExit, match="held back"):
            chosen(*options)


def test_practice_results_never_count_in_the_exam(chosen, tmp_path, capsys):
    rows = _rows(6, 0, 10)
    (tmp_path / "r.jsonl").write_text("\n".join(["{}", *map(json.dumps, rows)]), encoding="utf-8")
    chosen("--exam")
    assert "No answer yet: 0 of 64" in capsys.readouterr().out
    chosen()
    assert "16 of 84" in capsys.readouterr().out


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


def _note(path):
    return " ".join(run_ingestion.run_ingestion(str(path)).past_note.split())


def test_loading_uses_past_changes_and_touches_nothing(package):
    path, index_dir = _loaded(package, 25)
    before = _state(package)
    assert _note(path) == "" and _state(package) == before
    with ClueStore(index_dir) as clues:
        assert clues.has_past and set(clues.past("comma")) == {"pkg/structures.py"}


def test_loading_says_why_past_changes_are_missing(package, tmp_path, monkeypatch, capsys):
    assert "only 1 past change is known, and more than 20 are needed" in _note(package)
    git(tmp_path, "clone", "-q", "--depth", "1", package.as_uri(), "shallow")
    capsys.readouterr()
    command = f'git -C "{(tmp_path / "shallow").resolve()}" fetch --unshallow'
    assert command in _note(tmp_path / "shallow")
    assert command in capsys.readouterr().out  # in one line, so that it can be copied
    # On its own, and inside a git repo that does not know it
    for folder, reason in ((tmp_path / "plain", "no git history"), (package / "new", "only 0 past changes are known")):
        folder.mkdir()
        (folder / "app.py").write_text(LINKED.format("go"))
        assert reason in _note(folder)

    def missing(*_, **__):
        raise FileNotFoundError("git")
    monkeypatch.setattr("graphcoderag.ingestion.history.git", missing)
    assert "git was not found" in _note(package)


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
        return Answer([SimpleNamespace(file_path=f) for f in files], None)
    monkeypatch.setattr(MixRetriever, "retrieve", found)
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
        return Answer([], None)
    monkeypatch.setattr(MixRetriever, "retrieve", stop)
    with pytest.raises(KeyboardInterrupt):
        run_selftest.main([])
    assert _all_bytes(package, index_dir) == before


def test_the_selftest_never_gives_away_the_change(package, monkeypatch, capsys):
    _loaded(package, 25)
    given, asked, load, retrieve = [], [], swebench_runner_v2.ensure_ast_ingested, MixRetriever.retrieve

    def watched(key, path, commits):
        given.append([message for message, _ in commits])
        return load(key, path, commits)

    def ask(self, title, **kwargs):
        asked.append((title, self.clues.has_past))
        return retrieve(self, title, **kwargs)
    monkeypatch.setattr(swebench_runner_v2, "ensure_ast_ingested", watched)
    monkeypatch.setattr(MixRetriever, "retrieve", ask)
    assert run_selftest.main([]) == 0
    assert len(given) == len(asked) == 25 and any(has_past for _, has_past in asked)
    for before, (title, _) in zip(given, asked):
        number = int(re.search(r"\d+", title)[0])  # only the changes before it, newest first
        assert before == [f"Handle comma number {n} in names" for n in reversed(range(number))] + ["start"]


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


def test_a_partial_copy_is_announced_before_git_downloads(package, tmp_path, monkeypatch, capsys):
    _loaded(package, 12)
    git(package, "config", "remote.origin.promisor", "true")
    capsys.readouterr()
    shown = []
    monkeypatch.setattr(run_selftest, "pick_changes", lambda *_: shown.append(capsys.readouterr().out) or [])
    run_selftest.main([])
    assert "partial copy" in shown[0]


def test_without_git_there_is_a_message(package, monkeypatch, capsys):
    _loaded(package, 1)

    def missing(*_, **__):
        raise FileNotFoundError("git")
    monkeypatch.setattr(run_selftest, "git", missing)
    assert run_selftest.main([]) == 1
    assert "git" in capsys.readouterr().out.splitlines()[-1]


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
