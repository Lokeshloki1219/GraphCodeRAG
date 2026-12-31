"""Tests for the command line tools. Fast and offline."""
import os
import runpy
import sqlite3
from pathlib import Path

import pytest

import run_ingestion
import run_query
from graphcoderag.generation.generator import LLMGenerator
from graphcoderag.retrieval.mix_retriever import LABELS, MixRetriever
from graphcoderag.storage import faiss_store
from graphcoderag.storage.clue_store import InUse, CluesNotLoaded, clear_clues, write_clues
from graphcoderag.storage.faiss_store import FaissVectorStore, cli_collection, cli_repos, pick_cli_repo
from graphcoderag.storage.graph_store import GraphNotLoaded, GraphStore

pytestmark = pytest.mark.usefixtures("sandbox")

SOURCE = "def help():\n    pass\n\ndef run():\n    help()\n"


def _repo(folder, source=SOURCE):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "app.py").write_text(source, encoding="utf-8")
    return str(folder)


def _graph(repo):
    return GraphStore(FaissVectorStore(cli_collection(repo)).index_dir)


def _names(repo):
    return {m["name"] for m in FaissVectorStore(cli_collection(repo)).metadata.values()}


def test_loading_a_repo_stores_its_index_and_graph(tmp_path):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    assert _names(repo) == {"help", "run"}
    with _graph(repo) as graph:
        assert [r["name"] for r in graph.callers([graph.find("help")[0]["chunk_id"]])] == ["run"]


def test_loading_again_says_what_was_kept(tmp_path, capsys):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    assert "Embedded 2 pieces, kept 0" in capsys.readouterr().out
    run_ingestion.run_ingestion(repo)
    assert "Embedded 0 pieces, kept 2" in capsys.readouterr().out


def test_loading_shows_what_was_linked(tmp_path, capsys):
    source = "import os\n\nclass A(dict):\n    def m(self):\n        run()\n\ndef run():\n    os.getcwd()\n    nope()\n"
    run_ingestion.run_ingestion(_repo(tmp_path / "app", source))
    shown = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    assert "Links 1 calls 1 imports 1 inheritance 1 contains" in shown
    assert "0 instantiates 0 decorates 0 references" in shown
    assert "Calls 1 linked 1 outside the repo 1 not resolved" in shown
    assert f"--repo {cli_collection(tmp_path / 'app')}" in " ".join(shown)


def test_two_repos_with_the_same_folder_name_both_stay(tmp_path):
    for parent in ("x", "y"):
        run_ingestion.run_ingestion(_repo(tmp_path / parent / "app"))
    assert len(cli_repos()) == 2
    for name in ("app", ""):
        with pytest.raises(ValueError) as error:
            pick_cli_repo(name)
        assert "--repo" in str(error.value)
        for parent in ("x", "y"):  # the folder says which is which
            folder = tmp_path / parent / "app"
            assert f"{cli_collection(folder)}   {folder}" in str(error.value)
    assert pick_cli_repo(cli_repos()[0]) == cli_repos()[0]


def test_the_only_repo_needs_no_name(tmp_path):
    with pytest.raises(ValueError, match="No repository is loaded"):
        pick_cli_repo()
    run_ingestion.run_ingestion(_repo(tmp_path / "app"))
    assert pick_cli_repo() == pick_cli_repo("app") == cli_repos()[0]
    with pytest.raises(ValueError, match="other"):
        pick_cli_repo("other")


def test_a_folder_name_with_other_letters_works(tmp_path):
    repo = _repo(tmp_path / "my répo #1")
    run_ingestion.run_ingestion(repo)
    assert _names(repo) == {"help", "run"}
    assert pick_cli_repo("my répo #1") == cli_collection(repo)


def test_skip_graph_leaves_no_older_graph(tmp_path):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    run_ingestion.run_ingestion(repo, skip_graph=True)
    with pytest.raises(GraphNotLoaded):
        _graph(repo)


def test_skip_vector_replaces_only_the_graph(tmp_path):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    _repo(tmp_path / "app", "def fresh():\n    pass\n")
    run_ingestion.run_ingestion(repo, skip_vector=True)
    assert _names(repo) == {"help", "run"}
    with _graph(repo) as graph:
        assert graph.find("fresh") and not graph.find("run")


def test_a_failed_index_leaves_no_older_graph(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)

    def broken(*_):
        raise RuntimeError("no memory")
    monkeypatch.setattr(faiss_store.FaissVectorStore, "replace", broken)
    with pytest.raises(SystemExit) as stopped:
        run_ingestion.run_ingestion(repo)
    assert stopped.value.code == 1
    with pytest.raises(GraphNotLoaded):
        _graph(repo)


def test_an_empty_folder_does_not_erase_the_previous_load(tmp_path):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    (tmp_path / "app" / "app.py").unlink()
    assert run_ingestion.run_ingestion(repo).chunks == []
    assert _names(repo) == {"help", "run"}
    with _graph(repo) as graph:
        assert graph.find("run")


def test_a_load_that_stops_halfway_must_be_done_again(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    monkeypatch.setattr(GraphStore, "replace", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        run_ingestion.run_ingestion(repo)
    with pytest.raises(CluesNotLoaded):
        MixRetriever(cli_collection(repo))


def test_skip_vector_keeps_the_word_index(tmp_path):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    file = FaissVectorStore(cli_collection(repo)).index_dir / "clues.sqlite"
    before = file.read_bytes()
    _repo(tmp_path / "app", "def fresh():\n    pass\n")
    run_ingestion.run_ingestion(repo, skip_vector=True)
    assert file.read_bytes() == before


def test_a_first_load_with_skip_vector_says_that_questions_need_more(tmp_path, capsys):
    repo = _repo(tmp_path / "app")
    for number in (1, 0):
        run_ingestion.run_ingestion(repo, skip_vector=True)
        assert capsys.readouterr().out.count("Load again without --skip-vector") == number
        run_ingestion.run_ingestion(repo)
        capsys.readouterr()


# ── Questions ──

def test_a_question_to_an_older_load_says_what_to_do(tmp_path, capsys):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    clear_clues(FaissVectorStore(cli_collection(repo)).index_dir)
    run_query.run_query("help", cli_collection(repo))
    assert "Load it again." in capsys.readouterr().out


@pytest.mark.parametrize("vector_only", [False, True])
def test_a_question_to_a_damaged_index_says_what_to_do(tmp_path, capsys, vector_only):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    FaissVectorStore(cli_collection(repo)).index_path.write_bytes(b"cut off")
    capsys.readouterr()
    run_query.run_query("help", cli_collection(repo), vector_only=vector_only)
    shown = " ".join(capsys.readouterr().out.split())
    assert "Load it again." in shown and "Found" not in shown


def test_a_damaged_word_index_does_not_end_the_session(tmp_path, monkeypatch, capsys):
    """Some damage only shows when a word is looked up."""
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    db = sqlite3.connect(FaissVectorStore(cli_collection(repo)).index_dir / "clues.sqlite")
    db.execute("DELETE FROM code_data WHERE id > 10")
    db.commit()
    db.close()
    MixRetriever(cli_collection(repo)).close()  # not noticed when it is opened
    typed = iter(["help", "/quit"])
    monkeypatch.setattr(run_query.console, "input", lambda _: next(typed))
    capsys.readouterr()
    run_query.run_interactive(cli_collection(repo))
    shown = capsys.readouterr().out
    assert "Load it again." in shown and "Goodbye!" in shown


@pytest.mark.parametrize("vector_only", [False, True])
def test_a_repo_can_be_loaded_while_an_answer_is_written(tmp_path, monkeypatch, vector_only):
    repo, loads = _repo(tmp_path / "app"), []
    run_ingestion.run_ingestion(repo)
    monkeypatch.setattr(LLMGenerator, "test_connection", lambda self: loads.append(run_ingestion.run_ingestion(repo)))
    run_query.run_query("help", cli_collection(repo), vector_only=vector_only)
    assert len(loads) == 1


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to delete a file that is open")
def test_loading_during_a_search_stops_with_a_reason_and_changes_nothing(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    _repo(tmp_path / "app", "def fresh():\n    pass\n")
    with MixRetriever(cli_collection(repo)) as search:
        monkeypatch.setattr("sys.argv", ["run_ingestion.py", "--repo-path", repo])
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(run_ingestion.__file__, run_name="__main__")
        with pytest.raises(InUse):  # when the new file is put in its place
            write_clues(search.store.index_dir, [])
    assert stopped.value.code == 1 and "Try again" in capsys.readouterr().out
    with MixRetriever(cli_collection(repo)) as search, _graph(repo) as graph:
        assert search.retrieve("help").results and graph.find("run")


@pytest.mark.parametrize("step", ["old vectors", "vectors", "words"])
def test_only_one_load_of_a_repo_at_a_time(tmp_path, monkeypatch, step):
    """Two would write the same files."""
    repo, second = _repo(tmp_path / "app"), []
    run_ingestion.run_ingestion(repo)
    place, name = {"old vectors": (faiss_store.faiss, "read_index"), "vectors": (FaissVectorStore, "replace"),
                   "words": (run_ingestion, "past_changes")}[step]
    original = getattr(place, name)

    def meanwhile(*args):
        if not second:
            second.append("started")
            with pytest.raises(InUse, match="being loaded right now"):
                run_ingestion.run_ingestion(repo)
            run_ingestion.run_ingestion(_repo(tmp_path / "another"))  # is not in the way
        return original(*args)
    monkeypatch.setattr(place, name, meanwhile)
    run_ingestion.run_ingestion(repo)
    assert second
    run_ingestion.run_ingestion(repo)  # the first one is done


def test_the_command_line_shows_ten_results_and_the_label(tmp_path, monkeypatch, capsys):
    for i in range(12):
        _repo(tmp_path / "app" / f"m{i}", f"def f{i}():\n    pass\n")
    run_ingestion.run_ingestion(str(tmp_path / "app"))
    monkeypatch.setattr(LLMGenerator, "test_connection", lambda self: False)
    for vector_only, found in ((False, 10), (True, 12)):
        capsys.readouterr()
        run_query.run_query("f1", pick_cli_repo(), vector_only=vector_only)
        text = " ".join(capsys.readouterr().out.split())
        assert f"Found {found} chunks" in text
        assert any(label in text for label in LABELS.values()) is not vector_only


def test_square_brackets_are_shown_and_break_nothing(tmp_path, monkeypatch, capsys):
    """rich reads [x] as a style and fails at [/x]."""
    repo = _repo(tmp_path / "my [old] app", 'def help(x="[/x]"):\n    pass\n')
    run_ingestion.run_ingestion(repo)
    shown = "".join(capsys.readouterr().out.split())
    assert "my[old]app" in shown and 'defhelp(x="[/x]"):' in shown and "[function]help" in shown
    monkeypatch.setattr(LLMGenerator, "test_connection", lambda self: 1 / 0)
    monkeypatch.setattr(run_query, "_display_context", lambda _: None)
    run_query.run_query('File "[/usr/x.py]" fails in list[int]', pick_cli_repo())
    assert 'File "[/usr/x.py]" fails in list[int]' in " ".join(capsys.readouterr().out.split())


def test_errors_and_file_names_with_square_brackets_are_shown(tmp_path, monkeypatch, capsys):
    _repo(tmp_path / "app" / "a[b]")
    run_ingestion.run_ingestion(str(tmp_path / "app"))

    def broken(self):
        raise RuntimeError("bad [/value]")
    monkeypatch.setattr(LLMGenerator, "test_connection", broken)
    capsys.readouterr()
    run_query.run_query("help", pick_cli_repo())
    shown = capsys.readouterr().out
    assert "bad [/value]" in shown and "a[b]" in shown
    monkeypatch.setattr(faiss_store.FaissVectorStore, "replace", lambda *_: broken(None))
    with pytest.raises(SystemExit):
        run_ingestion.run_ingestion(str(tmp_path / "app"))
    assert "bad [/value]" in capsys.readouterr().out


# ── Who calls this, and what does a change affect ──

TOOLS = {
    "tools.py": "def echo():\n    pass\n\nclass Box:\n    def open(self):\n        self.shut()\n\n"
                "    def shut(self):\n        pass\n",
    "pkg/app.py": "from tools import echo, Box\n\ndef start():\n    x = 1\n    echo()\n    echo()\n\n"
                  "class Lid(Box):\n    def close(self):\n        self.shut()\n\n"
                  "def main():\n    start()\n\ndef quit(x):\n    x.nope()\n",
    "other.py": "def start():\n    pass\n",
    "stubs.py": "from typing import overload\n\n@overload\ndef pick(a: int): ...\n@overload\n"
                "def pick(a: str): ...\ndef pick(a):\n    pass\n\ndef use():\n    pick(1)\n",
}


@pytest.fixture
def loaded(tmp_path, capsys):
    """Ask one of the two questions about TOOLS; gives the exit code and the lines shown."""
    folder = tmp_path / "tools"
    for name, source in TOOLS.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(source, encoding="utf-8")
    run_ingestion.run_ingestion(str(folder))
    capsys.readouterr()

    def ask(question, name):
        code = question(name)
        return code, [" ".join(line.split()) for line in capsys.readouterr().out.splitlines() if line.strip()]
    return ask


NOTE = ["1 calls in this repository could not be resolved, so this list may be incomplete."]


def test_callers_name_the_function_file_and_line(loaded):
    code, shown = loaded(run_query.show_callers, "echo")
    assert code == 0
    assert shown[:3] == ["echo tools.py:1", "called by", "start pkg/app.py:5"]
    assert shown[-1:] == NOTE
    assert not any("main" in line for line in shown)


def test_callers_of_nothing(loaded):
    code, shown = loaded(run_query.show_callers, "main")
    assert code == 0 and "No callers found." in shown and shown[-1:] == NOTE


def test_callers_of_a_class_point_to_impact(loaded):
    _, shown = loaded(run_query.show_callers, "Box")
    assert "Callers of its methods are not included. Use --impact." in shown


def test_callers_say_how_it_is_used(tmp_path, capsys):
    run_ingestion.run_ingestion(_repo(tmp_path / "app", (
        "class Box:\n    pass\n\ndef make() -> Box:\n    return Box()\n\ndef show(box: Box):\n    pass\n\n"
        "@Box\ndef odd():\n    pass\n")))
    capsys.readouterr()
    assert run_query.show_callers("Box") == 0
    shown = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    # make() also names Box as its return type: listed once, under the closest use
    assert shown[:7] == ["Box app.py:1", "created by", "make app.py:5", "used as a decorator by", "odd app.py:10",
                         "referenced by", "show app.py:7"]


def test_impact_follows_callers_of_callers(loaded):
    code, shown = loaded(run_query.show_impact, "echo")
    # 1 step: start, and the file that imports echo. 2 steps: main
    assert (code, shown) == (0, ["echo tools.py:1", "1 step 2 places in 1 file", "2 steps 1 place in 1 file", *NOTE])


def test_impact_of_a_class_counts_callers_of_its_methods(loaded):
    code, shown = loaded(run_query.show_impact, "Box")
    # Lid inherits it, Lid.close calls Box.shut, and the file imports it
    assert (code, shown) == (0, ["Box tools.py:4", "1 step 3 places in 1 file", *NOTE])


def test_impact_of_something_unused(loaded):
    _, shown = loaded(run_query.show_impact, "main")
    assert shown == ["main pkg/app.py:12", "Nothing found that depends on it.", *NOTE]


def test_a_name_in_two_files_must_be_chosen(loaded):
    code, shown = loaded(run_query.show_callers, "start")
    assert code == 1
    assert {"other.py:start", "pkg/app.py:start"} <= set(shown)
    code, shown = loaded(run_query.show_callers, "app.py:start")
    assert code == 0 and "main pkg/app.py:13" in shown


def test_overloads_are_one_definition(loaded):
    code, shown = loaded(run_query.show_callers, "pick")
    assert code == 0 and shown[0] == "pick stubs.py:7" and "use stubs.py:11" in shown


def test_an_unknown_name(loaded):
    for question in (run_query.show_callers, run_query.show_impact):
        assert loaded(question, "nothing[/x]") == (
            1, ['No function or class named "nothing[/x]" in this repository.'])


def test_a_graph_answer_can_be_used_without_printing(tmp_path, capsys):
    run_ingestion.run_ingestion(_repo(tmp_path / "app"))
    folder = Path(faiss_store.FAISS_INDEX_DIR) / pick_cli_repo()
    capsys.readouterr()
    text = run_query.graph_answer(folder, "help", run_query.callers_lines)
    assert "run   app.py:5" in text and capsys.readouterr().out == ""
    with pytest.raises(ValueError, match='named "nope"'):
        run_query.graph_answer(folder, "nope", run_query.callers_lines)


def test_questions_need_a_loaded_graph(tmp_path, capsys):
    assert run_query.show_callers("echo") == 1
    assert "No repository is loaded" in capsys.readouterr().out
    run_ingestion.run_ingestion(_repo(tmp_path / "app"), skip_graph=True)
    capsys.readouterr()
    assert run_query.show_impact("run") == 1
    assert "Load it again" in capsys.readouterr().out


def test_a_question_needs_at_least_one_result(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["run_query.py", "--query", "x", "--top-k", "0"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(run_query.__file__, run_name="__main__")
    assert stopped.value.code == 2 and "at least 1" in capsys.readouterr().err
