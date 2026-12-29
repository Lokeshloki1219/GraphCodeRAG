"""Tests for parsing a repository and linking its code. Fast and offline."""
from graphcoderag.ingestion.code_chunker import CodeChunker
from graphcoderag.ingestion.pipeline import parse_repository


def _repo(folder, files):
    for name, source in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return parse_repository(str(folder))


def _named(repo):
    """Links as ("file:name", kind, "file:name" or the outside target)."""
    names = {c.chunk_id: f"{c.file_path}:{c.display_name}".replace("\\", "/") for c in repo.chunks}
    return {(names[src], kind, names.get(dst, dst)) for src, dst, kind, _ in repo.links}


def test_links_by_name(tmp_path):
    repo = _repo(tmp_path, {
        "a.py": "import os\nfrom b import helper, Base\n\n"
                "class Kid(Base, dict):\n    def go(self):\n        helper()\n        near()\n\n"
                "class Odd(dict):\n    pass\n\n"
                "def near():\n    near()\n",
        "b.py": "def helper():\n    pass\n\nclass Base:\n    pass\n",
    })
    assert _named(repo) == {
        ("a.py:module_level", "IMPORTS", "outside:os:os"),
        ("a.py:module_level", "IMPORTS", "b.py:helper"),
        ("a.py:module_level", "IMPORTS", "b.py:Base"),
        ("a.py:Kid", "CONTAINS", "a.py:Kid.go"),
        ("a.py:Kid.go", "CALLS", "a.py:near"),     # helper is in another file: no link
        ("a.py:Kid", "INHERITS", "b.py:Base"),     # dict is left out, one base is in the repo
        ("a.py:Odd", "INHERITS", "outside::dict"),
    }


def test_one_unreadable_file_does_not_stop_the_load(tmp_path, monkeypatch):
    real = CodeChunker.chunk_file

    def chunk_file(self, path, *rest):
        if path == "bad.py":
            raise ValueError("broken")
        return real(self, path, *rest)
    monkeypatch.setattr(CodeChunker, "chunk_file", chunk_file)
    repo = _repo(tmp_path, {"bad.py": "x = 1\n", "good.py": "def fine():\n    pass\n"})
    assert [f.rel_path for f in repo.files] == ["bad.py", "good.py"]
    assert {c.name for c in repo.chunks} == {"fine"}
    assert repo.failed == [("bad.py", "broken")]
