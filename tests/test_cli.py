"""Tests for the command line tools. Fast and offline."""
import pytest

import run_ingestion
from graphcoderag.storage import faiss_store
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


def test_loading_shows_what_was_linked(tmp_path, capsys):
    source = "import os\n\nclass A(dict):\n    def m(self):\n        run()\n\ndef run():\n    os.getcwd()\n    nope()\n"
    run_ingestion.run_ingestion(_repo(tmp_path / "app", source))
    shown = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    assert "Links 1 calls 1 imports 1 inheritance 1 contains" in shown
    assert "Calls 1 linked 1 outside the repo 1 not resolved" in shown


def test_two_repos_with_the_same_folder_name_both_stay(tmp_path):
    for parent in ("x", "y"):
        run_ingestion.run_ingestion(_repo(tmp_path / parent / "app"))
    assert len(cli_repos()) == 2
    for name in ("app", ""):
        with pytest.raises(ValueError) as error:
            pick_cli_repo(name)
        assert all(repo in str(error.value) for repo in cli_repos()) and "--repo" in str(error.value)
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
    monkeypatch.setattr(faiss_store.FaissVectorStore, "add_chunks", broken)
    with pytest.raises(SystemExit) as stopped:
        run_ingestion.run_ingestion(repo)
    assert stopped.value.code == 1
    with pytest.raises(GraphNotLoaded):
        _graph(repo)


def test_an_empty_folder_does_not_erase_the_previous_load(tmp_path):
    repo = _repo(tmp_path / "app")
    run_ingestion.run_ingestion(repo)
    (tmp_path / "app" / "app.py").unlink()
    assert run_ingestion.run_ingestion(repo) == []
    assert _names(repo) == {"help", "run"}
    with _graph(repo) as graph:
        assert graph.find("run")
