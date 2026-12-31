"""What the web page needs from the server. Offline: no model, no download."""
import pytest
from fastapi.testclient import TestClient

from graphcoderag.app import api
from graphcoderag.storage.graph_store import GraphStore


@pytest.fixture
def loaded(sandbox, tmp_path):
    repo = tmp_path / "shop"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "cart.py").write_text("def total():\n    return 1\n", encoding="utf-8")
    (repo / "pkg" / "till.py").write_text(
        "from pkg.cart import total\n\nclass Till:\n    def pay(self):\n        return total()\n", encoding="utf-8")
    wm = api._get_wm()
    assert api._ingest_and_create_workspace(wm, str(repo)) is None
    return wm


def test_the_map_shows_files_then_what_is_inside_one(loaded):
    repo = api.get_map()
    assert {n["id"] for n in repo["nodes"]} == {"pkg/cart.py", "pkg/till.py"}
    assert {"source": "pkg/till.py", "target": "pkg/cart.py", "kind": "CALLS", "n": 1} in repo["links"]
    inside = api.get_map("pkg/till.py")
    assert {"Till", "Till.pay"} <= {n.get("name") for n in inside["nodes"]}


def test_the_map_is_cut_to_the_most_linked_and_says_so(loaded, monkeypatch):
    monkeypatch.setattr(api, "MAP_NODES", 1)
    assert (len(api.get_map()["nodes"]), api.get_map()["total"], api.get_map()["links"]) == (1, 2, [])


def test_a_repo_without_a_graph_still_shows_its_files(loaded):
    with GraphStore(api._store(loaded.get_active()).index_dir, create=True) as graph:
        graph.clear()
    old = api.get_map()
    assert old["graph"] is False and old["links"] == []
    assert {n["id"] for n in old["nodes"]} == {"pkg/cart.py", "pkg/till.py"}
    with pytest.raises(api.HTTPException):
        api.get_map("pkg/till.py")


def test_a_known_bug_report_names_the_fixed_files_whatever_its_line_endings(loaded, monkeypatch):
    monkeypatch.setattr(api, "_swebench_items", lambda: [
        {"problem_statement": "Wrong total\r\n\r\nIt is always 1", "relevant_files": ["pkg/cart.py"]}])
    monkeypatch.setattr(api, "_run_query", lambda *a, **k: {"role": "assistant", "content": "x", "trace": {}})
    ask = lambda text: api.chat(api.ChatRequest(message=text))["response"]
    assert ask("Wrong total\n\nIt is always 1")["fixed_files"] == ["pkg/cart.py"]
    assert "fixed_files" not in ask("Something else")


def test_the_results_page_shows_the_numbers_of_the_readme():
    results = api.get_evaluation()
    search, newer = results["search"], results["newer"]
    assert [search[k] for k in ("questions", "plain", "code", "graph")] == [148, 79, 100, 103]
    assert (search["better"], search["worse"], round(search["p"], 3)) == (7, 4, 0.549)
    assert len(search["projects"]) == 10
    for method in ("questions", "plain", "graph"):
        assert sum(p[method] for p in search["projects"]) == search[method]
    assert [newer[k] for k in ("questions", "graph", "new")] == [64, 44, 52]
    assert (newer["better"], newer["worse"], round(newer["p"], 3)) == (10, 2, 0.039)


def test_the_results_page_works_without_result_files(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RESULTS_DIR", tmp_path)
    assert api.get_evaluation() == {"search": None, "newer": None}


def test_browsers_ask_for_newer_page_files():
    """An old style file with a new map script paints the whole map black."""
    page = TestClient(api.app)
    for path in ("/", "/static/styles/graph.css"):
        assert page.get(path).headers["cache-control"] == "no-cache"
