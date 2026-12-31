"""Tests for search by meaning, words and past changes. Fast and offline."""
import re
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from graphcoderag.ingestion.pipeline import parse_repository
from graphcoderag.retrieval.mix_retriever import MixRetriever
from graphcoderag.storage import faiss_store
from graphcoderag.storage.clue_store import CluesNotLoaded, ClueStore, clear_clues, split_words, write_clues
from graphcoderag.storage.faiss_store import FaissVectorStore

pytestmark = pytest.mark.usefixtures("sandbox")


def _chunks(tmp_path, files):
    """The pieces of a repo with these files."""
    for name, text in files.items():
        (tmp_path / "repo" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "repo" / name).write_text(text, encoding="utf-8")
    return parse_repository(str(tmp_path / "repo")).chunks

CODE = {"a.py": "def get_user():\n    pass\n", "pkg/b.py": "def parse():\n    pass\n"}
OTHER = [("unrelated", ["c.py"])] * 20


def _clues(tmp_path, commits=()):
    chunks = _chunks(tmp_path, CODE)
    write_clues(tmp_path, chunks, commits)
    return ClueStore(tmp_path), {c.chunk_id: c.name for c in chunks}


def test_names_are_split_into_words():
    assert split_words("getUserName") == ["getusername", "get", "user", "name"]
    assert split_words("get_user_name") == ["get_user_name", "get", "user", "name"]
    assert split_words("x HTTPServer2 __init__") == ["httpserver2", "http", "server", "__init__"]


@pytest.mark.parametrize("question", [
    "getUser", '"user" AND (NOT* x:y) OR -- ^{user}', "user " + " ".join(f"word{i}" for i in range(20000))],
    ids=["plain", "signs", "long"])
def test_any_question_can_be_asked(tmp_path, question):
    clues, names = _clues(tmp_path)
    assert [names[i] for i in clues.code(question)] == ["get_user"]


def test_common_words_and_other_alphabets_match_nothing(tmp_path):
    clues, _ = _clues(tmp_path)
    assert clues.code("what is this for") == clues.code("как это работает") == clues.code("") == {}


def test_names_of_files_and_classes_count_and_common_words_do_not(tmp_path):
    chunks = _chunks(tmp_path, {"billing.py": "class Invoice:\n    def total(self):\n        return 'what is this'\n"})
    write_clues(tmp_path, chunks)
    with ClueStore(tmp_path) as clues:
        for question in ("billing", "invoice"):
            assert "total" in {c.name.split(".")[-1] for c in chunks if c.chunk_id in clues.code(question)}
        assert clues.code("what is this") == {}


def test_a_commit_shares_its_points_among_its_files(tmp_path):
    alone, shared = ("fix parser", ["a.py"]), ("fix parser", ["pkg/b.py", "tests/test_b.py"])
    clues, _ = _clues(tmp_path, [alone, shared, *OTHER])
    points = clues.past("parser")
    assert set(points) == {"a.py", "pkg/b.py"}  # tests are not loaded, so they get nothing
    assert points["a.py"] == pytest.approx(2 * points["pkg/b.py"])


def test_big_commits_do_not_count(tmp_path):
    for others, found in ((9, {"a.py"}), (10, set())):
        commit = ("fix parser", ["a.py"] + [f"x{i}.py" for i in range(others)])
        clues, _ = _clues(tmp_path, [commit, *OTHER])
        assert set(clues.past("parser")) == found
        clues.close()


def test_only_the_50_best_commits_count(tmp_path):
    best = [("fix parser", ["a.py"])] * 50  # of equal ones, the newest
    clues, _ = _clues(tmp_path, best + [("fix parser", ["pkg/b.py"])])
    assert set(clues.past("parser")) == {"a.py"}
    clues.close()
    vague = [("parser and many other words that say little about it", ["a.py"])] * 50
    clues, _ = _clues(tmp_path, vague + [("fix parser", ["pkg/b.py"])])  # better, though older
    assert "pkg/b.py" in clues.past("parser")


def test_few_commits_are_left_out(tmp_path):
    for number, has_past in ((20, False), (21, True)):
        clues, _ = _clues(tmp_path, [("fix parser", ["a.py"])] * number)
        assert clues.has_past is has_past and bool(clues.past("parser")) is has_past
        clues.close()


def test_a_missing_or_damaged_file_says_load_again(tmp_path):
    _clues(tmp_path)[0].close()
    (tmp_path / "clues.sqlite").write_bytes(b"cut off" * 1000)
    with pytest.raises(CluesNotLoaded, match="Load it again."):
        ClueStore(tmp_path)
    clear_clues(tmp_path)
    clear_clues(tmp_path)  # nothing there is fine
    with pytest.raises(CluesNotLoaded, match="Load it again."):
        ClueStore(tmp_path)


def test_an_unfinished_file_says_load_again_and_is_let_go(tmp_path):
    for missing in ("everything", "load", "piece", "changed", "code", "past"):
        if missing == "everything":
            (tmp_path / "clues.sqlite").write_bytes(b"")
        else:
            write_clues(tmp_path, _chunks(tmp_path, CODE))
            db = sqlite3.connect(tmp_path / "clues.sqlite")
            db.execute(f"DROP TABLE {missing}")
            db.close()
        with pytest.raises(CluesNotLoaded, match="Load it again.") as kept:  # keeps the failed store alive
            ClueStore(tmp_path)
        clear_clues(tmp_path)  # Windows cannot delete a file that is open
        del kept


# ── The mix ──

@pytest.fixture
def load_mix(tmp_path, monkeypatch):
    """Loads files and opens their search. The last "like 0.N" in a text is its similarity to every question."""
    def embed(texts, **_):
        rows = np.zeros((len(texts), 768), dtype=np.float32)
        for row, text in zip(rows, texts):
            row[0] = float((["0"] + re.findall(r"like ([01]\.\d+)", text))[-1])
            row[1] = np.sqrt(1 - row[0] ** 2)
        return rows
    monkeypatch.setattr(faiss_store, "embed_texts", embed)
    monkeypatch.setattr(faiss_store, "embed_query", lambda _: embed(["like 1.0"]))
    opened = []

    def load(files, commits=()):
        for search in opened:
            search.close()  # Windows cannot replace a file that is open
        chunks, store = _chunks(tmp_path, files), FaissVectorStore("mix")
        store.replace(chunks)
        write_clues(store.index_dir, chunks, commits)
        opened.append(MixRetriever("mix"))
        return opened[-1]
    yield load
    for search in opened:
        search.close()


def _function(name, like, more=""):
    return f'def {name}():\n    "like {like}"\n{more}    pass\n\n'


def _found(answer):
    return [Path(r.file_path).as_posix() for r in answer.results]


TEN = {f"m{i}.py": _function(f"f{i}", round(.5 - i / 100, 2)) for i in range(10)}


def test_five_best_then_one_from_each_new_file(load_mix):
    crowd = "".join(_function(f"c{i}", round(.99 - i / 100, 2)) for i in range(9))
    mix = load_mix({"a.py": crowd, **TEN})
    assert _found(mix.retrieve("zzz")) == ["a.py"] * 5 + [f"m{i}.py" for i in range(5)]
    assert _found(mix.retrieve("zzz", top_k=3)) == ["a.py", "a.py", "m0.py"]


def test_the_best_remaining_pieces_fill_up(load_mix):
    crowd = "".join(_function(f"c{i}", round(.99 - i / 100, 2)) for i in range(12))
    answer = load_mix({"a.py": crowd, "b.py": _function("other", .5)}).retrieve("zzz")
    assert [r.name for r in answer.results] == [f"c{i}" for i in range(5)] + ["other"] + [f"c{i}" for i in range(5, 9)]


def test_the_clues_have_equal_weight(load_mix):
    files = {**TEN, "m3.py": _function("wanted", .99)}
    mix = load_mix(files, [("fix wanted", ["m3.py"])] + OTHER)
    best = mix.retrieve("wanted").results[0]
    assert best.name == "wanted" and best.score == pytest.approx(3 / 61)
    assert mix.retrieve("wanted", use_past=False).results[0].score == pytest.approx(2 / 61)


def test_past_changes_count_in_subfolders(load_mix):
    """Windows writes the path of a piece with another slash than git does."""
    mix = load_mix({**TEN, "pkg/deep/m.py": _function("last", .1)}, [("invoices", ["pkg/deep/m.py"])] + OTHER)
    assert _found(mix.retrieve("invoices"))[0] == "pkg/deep/m.py"


def test_a_backslash_in_a_name_stays_where_it_is_no_separator(load_mix, monkeypatch):
    """On Linux pkg\\m.py can be the name of one file."""
    monkeypatch.setattr("os.sep", "/")
    mix = load_mix({**TEN, "pkg\\m.py": _function("last", .1)}, [("invoices", ["pkg\\m.py"])] + OTHER)
    assert mix.retrieve("invoices").results[0].name == "last"


def test_a_large_function_is_found_once_by_its_best_part(load_mix):
    large = _function("large", .1, "    x = 1\n" * 200 + '    y = "like 0.99"\n')
    names = [r.name for r in load_mix({"big.py": large, **TEN}).retrieve("zzz").results]
    assert names[0] == "large" and len(set(names)) == 10 and not any("Part" in n for n in names)


def test_equal_scores_are_ordered_by_file_and_line(load_mix):
    load_mix({f"{n}.py": _function("one", .5) + _function("two", .5) for n in "cab"}).close()
    for _ in range(2):  # a new start each time
        with MixRetriever("mix") as mix:
            results = mix.retrieve("zzz").results
        assert [(r.file_path, r.name) for r in results] == [(f"{f}.py", n) for f in "abc" for n in ("one", "two")]


def test_sure_when_all_clues_agree_on_the_first_file(load_mix):
    files = {**TEN, "m0.py": _function("wanted", .99)}
    agree, differ = [("fix wanted", ["m0.py"])], [("fix wanted", [f"m{i}.py"]) for i in (1, 2, 3)]
    two_clues = load_mix(files)
    assert two_clues.retrieve("wanted").sure is True
    assert two_clues.retrieve("what is it").sure is False  # no words to compare
    assert load_mix(files, agree + OTHER).retrieve("wanted").sure is True
    behind = [("fix wanted", ["m0.py", "m9.py"])]  # half the points each: the last of these files
    assert load_mix(files, differ[:2] + behind + OTHER).retrieve("wanted").sure is True  # third is enough
    mix = load_mix(files, differ + behind + OTHER)  # fourth is not
    assert mix.retrieve("wanted").sure is False and mix.retrieve("wanted", use_past=False).sure is True


def test_no_label_in_a_small_project(load_mix):
    assert load_mix(dict(list(TEN.items())[:9])).retrieve("f1").sure is None


def test_an_index_from_before_the_upgrade_must_be_loaded_again(load_mix):
    load_mix(TEN).close()
    clear_clues(FaissVectorStore("mix").index_dir)
    with pytest.raises(CluesNotLoaded, match="Load it again."):
        MixRetriever("mix")


@pytest.mark.parametrize("change", [
    {"m10.py": _function("added", .5)}, {"m0.py": _function("other", .5)}, {"m0.py": _function("f0", .4)}],
    ids=["added", "renamed", "same name and lines"])
def test_words_and_vectors_of_different_loads_must_be_loaded_again(load_mix, tmp_path, change):
    load_mix(TEN).close()
    write_clues(FaissVectorStore("mix").index_dir, _chunks(tmp_path, change))
    with pytest.raises(CluesNotLoaded, match="Load it again."):
        MixRetriever("mix")
