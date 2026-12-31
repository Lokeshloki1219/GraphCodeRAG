"""Tests for the SQLite graph file. Fast and offline."""
import sqlite3
from types import SimpleNamespace

import pytest

from graphcoderag.storage.graph_store import GraphNotLoaded, GraphStore

COUNTS = {"linked": 2, "outside": 1, "unresolved": 3}


def _node(chunk_id, chunk_type="function", file_path="m.py", name=None, is_child=False):
    return SimpleNamespace(
        chunk_id=chunk_id, display_name=name or chunk_id, file_path=file_path, chunk_type=chunk_type,
        parent_class="", start_line=1, end_line=2, docstring="", is_child=is_child)


CHUNKS = [
    _node("A", "class"), _node("A.save"), _node("go"), _node("top"), _node("other"),
    _node("module m", "module", name="module_level"),
    _node("module n", "module", "n.py", name="module_level"),
    _node("part of go", is_child=True),
]
LINKS = [
    ("A", "A.save", "CONTAINS", 2), ("go", "A.save", "CALLS", 7), ("top", "go", "CALLS", 9),
    ("module m", "outside:os:os", "IMPORTS", 1), ("module n", "outside:os:os", "IMPORTS", 1),
]


def _load(folder, chunks=CHUNKS, links=LINKS):
    with GraphStore(folder, create=True) as store:
        store.replace(chunks, links, COUNTS)


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "my répo #1"
    _load(path)
    return path


@pytest.fixture
def small(folder):
    with GraphStore(folder) as store:
        yield store


def names(rows):
    return {r["name"] for r in rows}


def test_neighbours_carry_their_distance(small):
    rows = small.get_neighbors_by_chunk_ids_batch(["A.save"], hops=2, edge_types=["CALLS"])
    assert [(r["chunk_id"], r["distance"]) for r in rows] == [("go", 1), ("top", 2)]


def test_neighbours_follow_every_kind_unless_told_otherwise(small):
    assert names(small.get_neighbors_by_chunk_ids_batch(["A.save"], hops=1)) == {"A", "go"}
    assert small.get_neighbors_by_chunk_ids_batch([]) == []


def test_two_files_importing_the_same_package_are_two_steps_apart(small):
    rows = small.get_neighbors_by_chunk_ids_batch(["module m"], hops=2, edge_types=["IMPORTS"])
    assert [(r["chunk_id"], r["distance"]) for r in rows] == [("module n", 2)]


def test_callers_and_impact(small):
    assert [(r["name"], r["line"]) for r in small.callers(["A.save"])] == [("go", 7)]
    assert small.callers(["A"]) == []
    assert [(r["name"], r["distance"]) for r in small.impact(["A"])] == [("go", 1), ("top", 2)]
    assert names(small.impact(["A"], depth=1)) == {"go"}


def test_every_kind_of_use_counts_for_callers_and_impact(tmp_path):
    kinds = ("CALLS", "INSTANTIATES", "DECORATES", "REFERENCES")
    _load(tmp_path, [_node("A", "class"), *(_node(k) for k in kinds)],
          [(k, "A", k, line) for line, k in enumerate(kinds, 1)] + [("CALLS", "A", "REFERENCES", 9)])
    with GraphStore(tmp_path) as store:
        assert {(r["name"], r["kind"], r["line"]) for r in store.callers(["A"])} == {
            (k, k, line) for line, k in enumerate(kinds, 1)} | {("CALLS", "REFERENCES", 9)}
        assert names(store.impact(["A"])) == set(kinds)


def test_find_accepts_a_full_or_a_last_name(small):
    assert names(small.find("A.save")) == names(small.find("save")) == {"A.save"}
    assert names(small.find("save", file="m.py")) == {"A.save"}
    assert small.find("save", file="other.py") == []
    assert small.find("module_level") == []


def test_find_matches_whole_path_parts_with_either_slash(tmp_path):
    _load(tmp_path, [_node("a", file_path="src\\pkg\\utils.py", name="echo"),
                     _node("b", file_path="src\\pkg\\my_utils.py", name="echo")], [])
    with GraphStore(tmp_path) as store:
        assert [r["chunk_id"] for r in store.find("echo", file="utils.py")] == ["a"]
        assert [r["chunk_id"] for r in store.find("echo", file="pkg/utils.py")] == ["a"]


def test_stats_keep_their_names(small):
    assert small.get_graph_stats() == {
        "nodes_Function": 4, "nodes_Class": 1, "nodes_Module": 2, "nodes_ExternalModule": 1,
        "edges_CALLS": 2, "edges_IMPORTS": 2, "edges_CONTAINS": 1, "edges_INHERITS": 0,
        "edges_INSTANTIATES": 0, "edges_DECORATES": 0, "edges_REFERENCES": 0,
        "total_nodes": 8, "total_edges": 5, "counts": COUNTS}


def test_a_failed_replace_leaves_no_half_written_graph(folder):
    def broken():
        yield LINKS[0]
        raise ValueError("stop")
    with GraphStore(folder, create=True) as store:
        store.clear()
        with pytest.raises(ValueError):
            store.replace(CHUNKS, broken(), COUNTS)
    with pytest.raises(GraphNotLoaded):
        GraphStore(folder)


def test_a_missing_cleared_or_older_graph_asks_to_load_again(tmp_path):
    with pytest.raises(GraphNotLoaded, match="Load it again"):
        GraphStore(tmp_path / "none")
    assert not (tmp_path / "none").exists()

    _load(tmp_path / "cleared")
    with GraphStore(tmp_path / "cleared", create=True) as store:
        store.clear()
    with pytest.raises(GraphNotLoaded, match="Load it again"):
        GraphStore(tmp_path / "cleared")

    (tmp_path / "older").mkdir()
    db = sqlite3.connect(tmp_path / "older" / "graph.sqlite")
    db.executescript("CREATE TABLE node (old TEXT); PRAGMA user_version = 99")
    db.close()
    with pytest.raises(GraphNotLoaded, match="Load it again"):
        GraphStore(tmp_path / "older")
    _load(tmp_path / "older")
    with GraphStore(tmp_path / "older") as store:
        assert store.find("go")


def test_a_damaged_graph_asks_to_load_again_and_loading_repairs_it(folder):
    file = folder / "graph.sqlite"
    whole = file.read_bytes()
    for damaged in (b"garbage" * 1000, whole[:4096] + b"\xff" * (len(whole) - 4096)):
        file.write_bytes(damaged)
        with pytest.raises(GraphNotLoaded, match="Load it again"):
            with GraphStore(folder) as store:
                store.find("go")
        _load(folder)
        with GraphStore(folder) as store:
            assert store.find("go")


def test_damaged_counts_ask_to_load_again(folder):
    file = folder / "graph.sqlite"
    db = sqlite3.connect(file)
    (page,), (size,) = (db.execute(sql).fetchone() for sql in (
        "SELECT rootpage FROM sqlite_master WHERE name = 'info'", "PRAGMA page_size"))
    db.close()
    whole = file.read_bytes()
    file.write_bytes(whole[:(page - 1) * size] + bytes(size) + whole[page * size:])
    with GraphStore(folder) as store:
        assert store.find("go")
        with pytest.raises(GraphNotLoaded, match="Load it again"):
            store.get_graph_stats()


def test_two_repos_do_not_share_a_graph(tmp_path):
    _load(tmp_path / "one")
    with pytest.raises(GraphNotLoaded):
        GraphStore(tmp_path / "two")


def test_reading_while_the_repo_is_loaded_again(folder, small):
    with GraphStore(folder, create=True) as writer:
        writer.clear()
        assert small.find("go") == []
        writer.replace([_node("fresh")], [], COUNTS)
    assert names(small.find("fresh")) == {"fresh"}


def test_the_map_joins_links_by_file_and_opens_one_file(tmp_path):
    chunks = [_node("a", file_path="pkg\\a.py"), _node("b", file_path="pkg\\a.py"), _node("c", file_path="pkg\\c.py")]
    links = [("a", "b", "CALLS", 1), ("a", "c", "CALLS", 2), ("b", "c", "CALLS", 3), ("a", "outside:os:os", "IMPORTS", 1)]
    _load(tmp_path, chunks, links)
    with GraphStore(tmp_path) as store:
        files, between = store.file_map()
        assert {f["id"]: f["pieces"] for f in files} == {"pkg/a.py": 2, "pkg/c.py": 1}
        assert between == [{"source": "pkg/a.py", "target": "pkg/c.py", "kind": "CALLS", "n": 2}]

        nodes, inside = store.inside_file("pkg/a.py")
        assert {n["id"]: n["type"] for n in nodes} == {"a": "function", "b": "function", "pkg/c.py": "file"}
        assert {(link["source"], link["target"]) for link in inside} == {("a", "b"), ("a", "pkg/c.py"), ("b", "pkg/c.py")}
