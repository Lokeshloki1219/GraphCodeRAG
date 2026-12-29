"""Tests for parsing a repository and linking its code. Fast and offline."""
from dataclasses import replace

import pytest

from graphcoderag.ingestion.ast_parser import CodeParser
from graphcoderag.ingestion.code_chunker import CodeChunker
from graphcoderag.ingestion.dependency_extractor import extract_references
from graphcoderag.ingestion.languages import LANGUAGES
from graphcoderag.ingestion.link_resolver import resolve_links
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


def test_scanner_uses_the_language_table(tmp_path):
    repo = _repo(tmp_path, {name: "x = 1\n" for name in ("a.py", "a.js", "test_a.py", "a_test.py")})
    assert [f.rel_path for f in repo.files] == ["a.py"]


def test_chunks_know_their_language(tmp_path, monkeypatch):
    monkeypatch.setitem(LANGUAGES, "other", replace(
        LANGUAGES["python"], name="other", extensions=(".other",), test_files=()))
    source = "x = 1\ndef f():\n" + "    pass\n" * 300
    repo = _repo(tmp_path, {"a.py": source, "b.other": source})
    assert {(c.file_path, c.language, c.is_child) for c in repo.chunks} == {
        (path, name, part) for path, name in (("a.py", "python"), ("b.other", "other"))
        for part in (True, False)}
    assert all("other" not in c.to_embedding_text().replace("b.other", "") for c in repo.chunks)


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


# ── Exact links ──

CORE = "def run():\n    pass\n\nclass Base:\n    def save(self):\n        pass\n"
GO = "\ndef go():\n    "


def _resolve(files):
    parser, chunker, chunks, references = CodeParser(), CodeChunker(), [], []
    for file, source in files.items():
        tree = parser.parse_source(source)
        chunks += chunker.chunk_file(file, parser.extract_functions_and_classes(tree, source), source)
        references += extract_references(tree, source, file)
    links, counts = resolve_links(list(files), chunks, references)
    return chunks, links, counts


def linked(files):
    chunks, links, _ = _resolve(files)
    names = {c.chunk_id: f"{c.file_path}:{c.display_name}" for c in chunks}
    return {(names[src], kind, names.get(dst, dst)) for src, dst, kind, _ in links}


def _pkg(**files):
    """pkg/ with core.py. Names: init is pkg/__init__.py, b is b.py beside pkg/, others are in pkg/."""
    paths = {"init": "pkg/__init__.py", "b": "b.py"}
    return {"pkg/__init__.py": "", "pkg/core.py": CORE,
            **{paths.get(name, f"pkg/{name}.py"): source for name, source in files.items()}}


RUN = "pkg/core.py:run"
KID = "from .core import Base\n\nclass Kid(Base):\n    def "

@pytest.mark.parametrize("files, link", [
    pytest.param(_pkg(a="from pkg.core import run" + GO + "run()\n"),
                 ("pkg/a.py:go", "CALLS", RUN), id="imported name"),
    pytest.param(_pkg(a="from .core import run as r" + GO + "r()\n"),
                 ("pkg/a.py:go", "CALLS", RUN), id="alias"),
    pytest.param(_pkg(a="from . import core" + GO + "core.run()\n"),
                 ("pkg/a.py:go", "CALLS", RUN), id="module attribute"),
    pytest.param(_pkg(b="import pkg.core" + GO + "pkg.core.run()\n"),
                 ("b.py:go", "CALLS", RUN), id="dotted import"),
    pytest.param(_pkg(b="import pkg.core as c" + GO + "c.run()\n"),
                 ("b.py:go", "CALLS", RUN), id="dotted import with alias"),
    pytest.param(_pkg(init="from .core import run\n", b="import pkg" + GO + "pkg.run()\n"),
                 ("b.py:go", "CALLS", RUN), id="re-export"),
    pytest.param(_pkg(init="from .core import *\n", b="from pkg import run" + GO + "run()\n"),
                 ("b.py:go", "CALLS", RUN), id="star re-export"),
    pytest.param(_pkg(b=GO + "from pkg.core import run\n    run()\n"),
                 ("b.py:go", "CALLS", RUN), id="import in a function"),
    pytest.param(_pkg(a=KID + "go(self):\n        self.save()\n"),
                 ("pkg/a.py:Kid.go", "CALLS", "pkg/core.py:Base.save"), id="inherited method"),
    pytest.param(_pkg(a=KID + "save(self):\n        super().save()\n"),
                 ("pkg/a.py:Kid.save", "CALLS", "pkg/core.py:Base.save"), id="super"),
    pytest.param(_pkg(a="from pkg import core\n\nclass Kid(core.Base):\n    pass\n"),
                 ("pkg/a.py:Kid", "INHERITS", "pkg/core.py:Base"), id="base through a module"),
    pytest.param(_pkg(a="from .core import Base\n\nclass Kid(Base[int], metaclass=M):\n    pass\n"),
                 ("pkg/a.py:Kid", "INHERITS", "pkg/core.py:Base"), id="generic base"),
    pytest.param({"a.py": "def deco():\n    pass\n\n@deco()\ndef went():\n    pass\n"},
                 ("a.py:went", "CALLS", "a.py:deco"), id="decorator"),
    pytest.param({"a.py": "def run():\n    pass\n\nrun()\n"},
                 ("a.py:module_level", "CALLS", "a.py:run"), id="file level"),
    pytest.param(_pkg(conf="X = 1\n", a="from .conf import X\n"),
                 ("pkg/a.py:module_level", "IMPORTS", "pkg/conf.py:module_level"), id="constant"),
    pytest.param({"a.py": "import os\n"},
                 ("a.py:module_level", "IMPORTS", "outside:os:os"), id="outside"),
    pytest.param({"a.py": "class A(dict):\n    pass\n"},
                 ("a.py:A", "INHERITS", "outside::dict"), id="outside base"),
    pytest.param({"a.py": "class A:\n    def m(self):\n        pass\n"},
                 ("a.py:A", "CONTAINS", "a.py:A.m"), id="method"),
    pytest.param({"x/util.py": CORE, "y/util.py": CORE, "x/a.py": "from util import run" + GO + "run()\n"},
                 ("x/a.py:go", "CALLS", "x/util.py:run"), id="nearest file"),
    pytest.param({"src/pkg/core.py": CORE, "b.py": "from pkg.core import run" + GO + "run()\n"},
                 ("b.py:go", "CALLS", "src/pkg/core.py:run"), id="end of a path"),
    pytest.param({"a.py": "def good():\n    pass\n\ndef bad(:\n" + GO + "good()\n"},
                 ("a.py:go", "CALLS", "a.py:good"), id="broken syntax"),
])
def test_links_that_must_be_found(files, link):
    assert link in linked(files)


def test_windows_paths_are_understood():
    files = _pkg(a="from .core import run" + GO + "run()\n")
    found = linked({name.replace("/", "\\"): source for name, source in files.items()})
    assert ("pkg\\a.py:go", "CALLS", "pkg\\core.py:run") in found


def _call_lines(source):
    """Start lines of everything go() calls."""
    chunks, links, _ = _resolve({"a.py": source})
    by_id = {c.chunk_id: c for c in chunks}
    return [by_id[dst].start_line for src, dst, kind, _ in links
            if kind == "CALLS" and by_id[src].name == "go"]


def test_overload_stubs_are_never_a_target():
    stub = "@overload\ndef f(x): ...\n"
    assert _call_lines(stub + stub + "def f(x):\n    pass\n" + GO + "f(1)\n") == [5]


def test_an_inner_function_wins_only_inside_its_function():
    inner = "def f():\n    pass\n\ndef {}():\n    def f():\n        pass\n    {}\n"
    assert _call_lines(inner.format("go", "f()")) == [5]
    assert _call_lines(inner.format("other", "f()") + GO + "f()\n") == [1]


def test_an_inner_function_is_not_a_method():
    found = linked({"a.py": "class A:\n    def m(self):\n        def inner():\n            pass\n"
                            "        self.inner()\n"})
    assert found == {("a.py:A", "CONTAINS", "a.py:A.m")}


def test_a_standard_module_is_not_the_repo_file_of_the_same_name():
    found = linked({"pkg/__init__.py": "", "pkg/warnings.py": "def warn():\n    pass\n",
                    "pkg/a.py": "import warnings" + GO + "warnings.warn()\n"})
    assert found == {("pkg/a.py:module_level", "IMPORTS", "outside:warnings:warnings")}


def test_two_equally_near_files_make_no_link():
    chunks, links, counts = _resolve({
        "x/util.py": "def run():\n    pass\n", "y/util.py": "def run():\n    pass\n",
        "a.py": "from util import run" + GO + "run()\n"})
    assert links == []
    assert counts == {"linked": 0, "outside": 0, "unresolved": 1}


def test_an_untyped_variable_makes_no_link():
    _, links, counts = _resolve({"a.py": "class A:\n    def save(self):\n        pass\n\n"
                                         "def go(x):\n    x.save()\n"})
    assert [kind for *_, kind, _ in links] == ["CONTAINS"]
    assert counts == {"linked": 0, "outside": 0, "unresolved": 1}


def test_calls_are_counted_once_per_function_and_name():
    _, links, counts = _resolve({"a.py": "import os\ndef f():\n    pass\n" + GO
                                         + "f()\n    f()\n    os.getcwd()\n    print()\n    nope()\n"})
    assert counts == {"linked": 1, "outside": 2, "unresolved": 1}
    assert [line for *_, kind, line in links if kind == "CALLS"] == [6]


@pytest.mark.parametrize("a, b", [
    ("from .b import B, thing\nclass A(B):\n    def go(self):\n        self.nope()\n        thing()\n",
     "from .a import A, thing\nclass B(A):\n    pass\n"),
    ("from .b import *\nclass A(A.B):\n    def go(self):\n        self.nope()\n", "from .a import *\nnope()\n"),
])
def test_imports_and_base_classes_in_a_circle_finish(a, b):
    assert not [link for link in linked({"pkg/__init__.py": "", "pkg/a.py": a, "pkg/b.py": b})
                if link[1] == "CALLS"]
