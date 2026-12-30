"""Tests for search by meaning, words and past changes. Fast and offline."""
import pytest

from graphcoderag.ingestion.pipeline import parse_repository
from graphcoderag.storage.clue_store import CluesNotLoaded, ClueStore, clear_clues, split_words, write_clues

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
