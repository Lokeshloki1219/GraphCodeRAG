"""Tests for parsing a repository and linking its code. Fast and offline."""
from dataclasses import replace

import pytest

from graphcoderag.ingestion.ast_parser import CodeParser
from graphcoderag.ingestion.code_chunker import CodeChunker
from graphcoderag.ingestion.dependency_extractor import extract_references
from graphcoderag.ingestion.languages import LANGUAGES
from graphcoderag.ingestion.link_resolver import resolve_links
from graphcoderag.ingestion.pipeline import parse_repository

CORE = "def run():\n    pass\n\nclass Base:\n    def save(self):\n        pass\n"
GO = "\ndef go():\n    "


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


def test_loading_a_folder_links_across_files(tmp_path):
    repo = _repo(tmp_path, {"pkg/__init__.py": "", "pkg/core.py": CORE,
                            "pkg/a.py": "from .core import run" + GO + "run()\n    nope()\n"})
    assert ("pkg/a.py:go", "CALLS", "pkg/core.py:run") in _named(repo)
    assert repo.counts == {"linked": 1, "outside": 0, "unresolved": 1}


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
                 ("a.py:went", "DECORATES", "a.py:deco"), id="decorator"),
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
    pytest.param({"a.py": "def deco(f):\n    pass\n\n@deco\ndef went():\n    pass\n"},
                 ("a.py:went", "DECORATES", "a.py:deco"), id="decorator without brackets"),
    pytest.param({"a.py": "class A:\n    def __init__(self):\n        pass\n\nclass B(A):\n    pass\n" + GO + "B()\n"},
                 ("a.py:go", "CALLS", "a.py:A.__init__"), id="creating an object calls its constructor"),
    pytest.param({"a.py": "class A:\n    @classmethod\n    def make(cls):\n        def inner():\n"
                          "            cls.load()\n    def load(self):\n        pass\n"},
                 ("a.py:A.make", "CALLS", "a.py:A.load"), id="cls in an inner function"),
    pytest.param({"a.py": "class A:\n    def go(  # note\n        self\n    ):\n        \"\"\"Good for self.\"\"\"\n"
                          "        self.load()\n    def load(self):\n        pass\n"},
                 ("a.py:A.go", "CALLS", "a.py:A.load"), id="comment before self"),
    pytest.param({"a.py": "class A:\n    if X:\n        def go(self):\n            self.load()\n"
                          "    def load(self):\n        pass\n"},
                 ("a.py:A", "CALLS", "a.py:A.load"), id="method in an if"),
    pytest.param({"ns/pkg/__init__.py": "", "ns/pkg/core.py": CORE, "b.py": "from ns.pkg.core import run" + GO + "run()\n"},
                 ("b.py:go", "CALLS", "ns/pkg/core.py:run"), id="package in a folder without __init__.py"),
    pytest.param({"src/one.py": CORE, "tests/__init__.py": "", "tests/a.py": "from one import run" + GO + "run()\n"},
                 ("tests/a.py:go", "CALLS", "src/one.py:run"), id="single file in src"),
])
def test_links_that_must_be_found(files, link):
    assert link in linked(files)


def _uses(source, core=CORE):
    """What a.py refers to in core.py and in itself, as (from, to)."""
    found = linked({"core.py": core, "a.py": "from core import *\n" + source})
    return {(src.removeprefix("a.py:"), dst.split(":")[1]) for src, kind, dst in found if kind == "REFERENCES"}


@pytest.mark.parametrize("source, used", [
    ("def go(x: Base): pass", "Base"),
    ("def go() -> list[Base]: pass", "Base"),
    ("def go(x: Annotated['Base', Query(description='does not run')]): pass", "Base"),
    ("def go(x: t.Literal['run'] | 'Base'): pass", "Base"),
    ("def go(x: 'Base', y: 'Base | None' = None): pass", "Base"),
    ("def go(x):\n    return isinstance(x, (int, Base))", "Base"),
    ("def go():\n    try:\n        pass\n    except Base as e:\n        pass", "Base"),
    ("def go(xs):\n    return sorted(xs, key=run)", "run"),
    ("def go():\n    x = run\n    return x", "run"),
    ("def go():\n    return Base.LIMIT", "Base"),
    ("def go():\n    Base.save(1)", "Base"),
    ("def go():\n    return Base.save", "Base.save"),
    ("def go():\n    return [x for x in run]", "run"),
])
def test_a_name_used_without_a_call_is_a_reference(source, used):
    assert _uses(source + "\n") == {("go", used)}


@pytest.mark.parametrize("source", [
    "def go(run):\n    return run",
    "def go(*run, x=1):\n    return run",
    "def go(run: int = 1):\n    def inner():\n        return run",
    "def go(x):\n    run = x\n    return run",
    "def go(x):\n    a, (run, *b) = x\n    return run",
    "def go(x):\n    for run in x:\n        print(run)",
    "def go(x):\n    with x as run:\n        print(run)",
    "def go(x):\n    if (run := x):\n        print(run)",
    "def go(x):\n    return [run for run in x]",
    "go = lambda run: run",
    "xs = [run for run in ys]",
    "def go(x):\n    x(run=1)",
    "def go(x):\n    return x.run, x().run",
    "def go(x: Literal['run']): pass",
    "def go(x: Optional['Literal[\"run\"]']): pass",
    "def go(x: Annotated[str, Query(description='does not run Base or anything')]): pass",
    "def go(x: t.Annotated[str, 'run it', Doc('run it')]): pass",
    "x: Annotated[str, Doc('run it')] = ''",
    "def go(x):\n    return 'run'",
    "def go():\n    run()",
    "class Kid(Base): pass",
    "class A:\n    def go(self):\n        return self",
])
def test_a_local_name_or_another_use_is_not_a_reference(source):
    assert _uses(source + "\n") == set()


def test_a_property_is_a_reference():
    assert _uses("class A:\n    @property\n    def size(self):\n        pass\n"
                 "    def go(self):\n        return self.size\n") == {("A.go", "A.size")}


def test_creating_and_decorating_have_their_own_kinds():
    found = linked({"a.py": "class A:\n    def __init__(self):\n        pass\n\ndef deco(f):\n    pass\n\n"
                            "@deco\ndef go():\n    A()\n"})
    assert found == {("a.py:A", "CONTAINS", "a.py:A.__init__"), ("a.py:go", "DECORATES", "a.py:deco"),
                     ("a.py:go", "INSTANTIATES", "a.py:A"), ("a.py:go", "CALLS", "a.py:A.__init__")}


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


X_Y = {"x.py": "def run():\n    pass\n", "y.py": "def run():\n    pass\n"}


def _calls(files):
    return {(src, dst) for src, kind, dst in linked(files) if kind == "CALLS"}


def test_an_import_counts_only_in_its_function():
    assert _calls({**X_Y, "a.py": "def a():\n    from x import run\n    run()\n\n"
                                  "def b():\n    from y import run\n    run()\n"}) == {
        ("a.py:a", "x.py:run"), ("a.py:b", "y.py:run")}
    assert _calls({**X_Y, "a.py": "def run():\n    pass\n\ndef a():\n    from x import run\n    run()\n\n"
                                  "def b():\n    run()\n"}) == {("a.py:a", "x.py:run"), ("a.py:b", "a.py:run")}


@pytest.mark.parametrize("method", [
    "def go(self):\n        from os import path as cls\n        cls()\n",
    "def go(self, cls):\n        cls()\n",
    "@classmethod\n    def go(cls):\n        cls = other()\n        cls()\n",
    "def go(self):\n        cls()\n",
])
def test_cls_is_the_class_only_as_the_methods_own_argument(method):
    assert _calls({"a.py": "class A:\n    " + method}) == set()


def test_a_class_in_an_if_does_not_lend_its_base_to_the_class_around_it():
    found = linked({"a.py": CORE + "\nclass A:\n    def go(self):\n        if self:\n"
                                   "            class T(Base):\n                pass\n        self.save()\n"})
    assert found == {("a.py:Base", "CONTAINS", "a.py:Base.save"), ("a.py:A", "CONTAINS", "a.py:A.go")}


def test_an_outside_package_is_not_a_repo_file_with_the_same_name():
    assert _calls({"src/pkg/__init__.py": "", "src/pkg/a.py": "import redis" + GO + "redis.run()\n",
                   "examples/redis.py": CORE}) == set()
    inside = "sdk/integrations/django/"
    assert _calls({"sdk/__init__.py": "", "sdk/integrations/__init__.py": "", inside + "__init__.py": "",
                   inside + "views.py": CORE, inside + "a.py": "from django.views import run" + GO + "run()\n"}) == set()


def test_many_files_that_star_import_each_other_finish():
    import time
    names = [f"m{i}" for i in range(8)]
    started = time.perf_counter()
    linked({f"{n}.py": "".join(f"from .{o} import *\n" for o in names if o != n) + "print()\n" for n in names})
    assert time.perf_counter() - started < 1


def test_an_untyped_variable_makes_no_link():
    _, links, counts = _resolve({"a.py": "class A:\n    def save(self):\n        pass\n\n"
                                         "def go(x):\n    x.save()\n"})
    assert [kind for *_, kind, _ in links] == ["CONTAINS"]
    assert counts == {"linked": 0, "outside": 0, "unresolved": 1}


def test_calling_the_result_of_a_call_counts_as_unresolved():
    _, _, counts = _resolve({"a.py": "def f():\n    pass\n" + GO + "f()()\n"})
    assert counts == {"linked": 1, "outside": 0, "unresolved": 1}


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
