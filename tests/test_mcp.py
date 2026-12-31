"""Tests for the MCP server, through the SDK's own client. Fast and offline."""
import re
import time
from datetime import datetime
from pathlib import Path

import anyio
import pytest
from mcp import Client

import run_mcp
from graphcoderag.ingestion import pipeline
from graphcoderag.ingestion.file_scanner import FileInfo
from graphcoderag.retrieval.mix_retriever import LABELS, MixRetriever
from graphcoderag.storage import faiss_store
from graphcoderag.storage.faiss_store import cli_collection, cli_repos

SOURCE = "def help():\n    pass\n\ndef run():\n    help()\n"


@pytest.fixture(autouse=True)
def code(sandbox, tmp_path, monkeypatch):
    """The one folder that may be loaded."""
    folder = tmp_path / "code"
    folder.mkdir()
    monkeypatch.setattr(run_mcp, "FOLDERS", [str(folder)])
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return folder


def _with_client(use):
    async def main():
        async with Client(run_mcp.mcp) as client:
            return await use(client)
    return anyio.run(main)


def call(tool, **arguments):
    """Whether the tool failed, and its text."""
    async def ask(client):
        result = await client.call_tool(tool, arguments)
        return result.is_error, result.content[0].text
    return _with_client(ask)


def _repo(folder, files=None):
    for name, source in (files or {"app.py": SOURCE}).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(source, encoding="utf-8")
    return str(folder)


# ── Loading ──

def test_loading_says_what_was_stored(code, capfd):
    repo = _repo(code / "app")
    failed, text = call("load_repository", path=repo)
    assert not failed
    assert cli_collection(repo) in text and "1 file, 2 pieces, 1 link" in text and "could not be read" not in text
    assert cli_repos() == [cli_collection(repo)]
    assert capfd.readouterr().out == ""  # standard output belongs to the protocol


def test_a_file_that_cannot_be_read_is_named(code, monkeypatch):
    read = pipeline.CodeParser.parse_file

    def parse_file(self, path, language):
        if path.endswith("bad.py"):
            raise ValueError("broken file")
        return read(self, path, language)
    monkeypatch.setattr(pipeline.CodeParser, "parse_file", parse_file)
    failed, text = call("load_repository", path=_repo(code / "app", {"app.py": SOURCE, "bad.py": SOURCE}))
    assert not failed
    assert "1 file, 2 pieces" in text and "bad.py: broken file" in text


def test_only_allowed_folders_are_loaded(code, tmp_path, monkeypatch):
    outside = _repo(tmp_path / "private")
    _repo(code)
    for path in (outside, f"{code}/../private", str(tmp_path)):
        failed, text = call("load_repository", path=path)
        assert failed and "may not be loaded" in text and str(code) in text
    # Named folders replace the open project
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", outside)
    assert call("load_repository", path=outside)[0]
    monkeypatch.setattr(run_mcp, "FOLDERS", [])
    assert call("load_repository", path=str(code))[0]
    assert cli_repos() == []
    assert not call("load_repository", path=outside)[0]


def test_nothing_is_loaded_when_no_folder_is_allowed(code, monkeypatch):
    monkeypatch.setattr(run_mcp, "FOLDERS", [])
    failed, text = call("load_repository", path=_repo(code / "app"))
    assert failed and "No folder may be loaded" in text and cli_repos() == []


def test_a_network_path_is_refused_before_it_is_opened(monkeypatch):
    opened, resolve = [], Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: opened.append(str(self)) or resolve(self, *a, **k))
    for path in (r"\\evil\share", "//evil/share"):
        assert call("load_repository", path=path)[0]
    assert not [path for path in opened if "evil" in path]


def test_a_link_to_a_file_outside_is_refused(code, tmp_path, monkeypatch):
    secret = tmp_path / "secret.py"
    secret.write_text(SOURCE, encoding="utf-8")
    monkeypatch.setattr(run_mcp, "scan_repository", lambda _: [FileInfo(str(secret), "link.py", 1)])
    failed, text = call("load_repository", path=_repo(code / "app"))
    assert failed and "link.py" in text and cli_repos() == []


def test_a_failed_load_gives_the_reason(code, monkeypatch):
    repo = _repo(code / "app")
    with monkeypatch.context() as broken:
        def replace(*_):
            raise RuntimeError("no memory")
        broken.setattr(faiss_store.FaissVectorStore, "replace", replace)
        failed, text = call("load_repository", path=repo)
        assert failed and "no memory" in text
    assert not call("load_repository", path=repo)[0]


def test_a_folder_without_python_code(code):
    (code / "empty").mkdir()
    failed, text = call("load_repository", path=str(code / "empty"))
    assert failed and "No Python code" in text and cli_repos() == []


def test_a_missing_folder(code):
    failed, text = call("load_repository", path=str(code / "nothing"))
    assert failed and "does not exist" in text


def test_loading_a_package_instead_of_its_repo_is_pointed_out(code):
    """Its files import each other from the folder above, so those links cannot be found."""
    repo = _repo(code / "repo", {"app/__init__.py": "", "app/a.py": SOURCE, "app/b.py": "from app.a import help\nhelp()\n"})
    inner = str(Path(repo) / "app")
    for tool, question in (("load_repository", {"path": inner}), ("find_callers", {"name": "help"}),
                           ("find_impact", {"name": "help"}), ("search_code", {"question": "help"})):
        failed, text = call(tool, **question)
        assert not failed and "Load the folder above it" in text
    assert "Load the folder above it" not in call("load_repository", path=repo)[1]


def test_copies_made_by_claude_code_are_not_loaded(code):
    repo = _repo(code / "app", {"app.py": SOURCE, ".claude/worktrees/copy/app.py": SOURCE})
    assert "1 file, 2 pieces" in call("load_repository", path=repo)[1]


# ── Questions ──

TOOLS = {
    "tools.py": "def echo():\n    pass\n\nclass Box:\n    def shut(self):\n        pass\n",
    "pkg/app.py": "from tools import echo, Box\n\ndef start():\n    echo()\n\ndef main():\n    start()\n\n"
                  "def close(box: Box):\n    box.nope()\n",
    "other.py": "def start():\n    pass\n",
}


@pytest.fixture
def loaded(code):
    """The folder of the only loaded repository."""
    repo = _repo(code / "tools", TOOLS)
    assert not call("load_repository", path=repo)[0]
    return Path(repo)


def _lines(text):
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def test_every_answer_names_the_repo_and_when_it_was_loaded(loaded):
    for tool, question in (("search_code", {"question": "echo"}), ("find_callers", {"name": "echo"}),
                           ("find_impact", {"name": "echo"})):
        failed, text = call(tool, **question)
        first = _lines(text)[0]
        assert not failed and first.startswith(f"Repository: {cli_collection(loaded)} {loaded} loaded ")
        when = datetime.strptime(first[-16:], "%Y-%m-%d %H:%M")
        assert abs((datetime.now() - when).total_seconds()) < 300


def test_search_gives_the_usual_results_in_their_order(loaded):
    with MixRetriever(cli_collection(loaded)) as search:
        expected = [f"{r.name} {Path(r.file_path).as_posix()}:{r.start_line}-{r.end_line}"
                    for r in search.retrieve("how is a box closed?").results]
    failed, text = call("search_code", question="how is a box closed?")
    found = [re.fullmatch(r"\d+\. (.+) \(\w+\)", line) for line in _lines(text)]
    assert not failed and expected and [m[1] for m in found if m] == expected
    assert "def echo():\n    pass" in text


def test_search_says_whether_its_first_result_can_be_trusted(loaded, code):
    lines = _lines(call("search_code", question="echo")[1])
    assert not set(lines) & set(LABELS.values())  # 3 files: too few for a label
    call("load_repository", path=_repo(code / "many", {f"m{i}.py": f"def f{i}():\n    pass\n" for i in range(12)}))
    failed, text = call("search_code", question="f1", repo="many")
    assert not failed and _lines(text)[1] in LABELS.values()


def test_a_repo_loaded_by_an_older_version_must_be_loaded_again(loaded):
    (_folder(loaded) / "clues.sqlite").unlink()
    failed, text = call("search_code", question="echo")
    assert failed and "Load it again with load_repository." in text
    assert not call("find_callers", name="echo")[0]


def test_a_repo_with_only_long_code_outside_of_functions_is_searched(code):
    """Such code has words but no vectors."""
    repo = _repo(code / "settings", {"settings.py": "".join(f"OPTION_{n} = {n}\n" for n in range(200))})
    call("load_repository", path=str(repo))
    failed, text = call("search_code", question="OPTION_7")
    assert not failed and "settings.py" in text
    (_folder(repo) / "metadata.json").unlink()
    assert call("search_code", question="OPTION_7", repo=cli_collection(repo))[0]


def test_loading_says_when_past_changes_are_missing(code):
    failed, text = call("load_repository", path=_repo(code / "app"))
    assert not failed and "Search will not use past changes" in text


def test_long_code_is_cut_and_says_so(code):
    source = "def long():\n" + "    x = 'é'\n" * 500 + "    return 'the end'\n"
    call("load_repository", path=_repo(code / "app", {"app.py": source}))
    failed, text = call("search_code", question="long")
    assert not failed and "the end" not in text
    left = int(re.search(r"\.\.\. ([\d,]+) more characters, up to line 502", text)[1].replace(",", ""))
    shown = text[text.index("def long"):text.index("\n...")]
    assert len(shown) == run_mcp.MAX_CODE and len(shown) + left == len(source.rstrip())


NOTES = ["1 calls in this repository could not be resolved, so this list may be incomplete.",
         "Test files are not loaded, so uses in tests are not listed."]


def test_callers(loaded):
    failed, text = call("find_callers", name="echo")
    assert not failed
    assert _lines(text)[1:] == ["echo tools.py:1", "called by", "start pkg/app.py:4", *NOTES]


def test_callers_of_a_class_point_to_impact(loaded):
    _, text = call("find_callers", name="Box")
    assert "close pkg/app.py:9" in _lines(text)
    assert "Callers of its methods are not included. Use find_impact." in _lines(text)


def test_impact_names_the_places(loaded):
    failed, text = call("find_impact", name="echo")
    lines = _lines(text)
    assert not failed
    assert lines[1:4] == ["echo tools.py:1", "1 step 2 places in 1 file", "2 steps 1 place in 1 file"]
    assert "1 step start pkg/app.py:3" in lines and lines.index("2 steps main pkg/app.py:6") == 6
    assert lines[7:] == ["Places more than 3 steps away are not included.", *NOTES]


def test_impact_of_something_unused(loaded):
    _, text = call("find_impact", name="main")
    assert _lines(text)[2:] == ["Nothing found that depends on it.", *NOTES]


def test_many_places_are_cut_and_counted(code):
    source = "def echo():\n    pass\n" + "".join(f"\ndef user{i}():\n    echo()\n" for i in range(120))
    call("load_repository", path=_repo(code / "app", {"app.py": source}))
    for tool in ("find_callers", "find_impact"):
        failed, text = call(tool, name="echo")
        assert not failed and len(re.findall(r"user\d+ ", text)) == run_mcp.MAX_PLACES
        assert "... and 20 more places" in text and _lines(text)[-1] == NOTES[-1]


def test_several_repos_must_be_chosen(loaded, code):
    call("load_repository", path=_repo(code / "app"))
    for tool, question in (("search_code", {"question": "run"}), ("find_callers", {"name": "help"}),
                           ("find_impact", {"name": "help"})):
        failed, text = call(tool, **question)
        assert failed and str(loaded) in text and str(code / "app") in text and "--repo" not in text
        failed, text = call(tool, **question, repo="app")
        assert not failed and cli_collection(code / "app") in text


def test_no_repo_is_loaded():
    for tool, question in (("search_code", {"question": "run"}), ("find_callers", {"name": "help"}),
                           ("find_impact", {"name": "help"})):
        failed, text = call(tool, **question)
        assert failed and "load_repository" in text and "run_ingestion" not in text


def test_unknown_and_unclear_names(loaded):
    for tool in ("find_callers", "find_impact"):
        failed, text = call(tool, name="nothing")
        assert failed and 'named "nothing"' in text
        failed, text = call(tool, name="start")
        assert failed and {"other.py:start", "pkg/app.py:start"} <= set(_lines(text))
    assert "main pkg/app.py:7" in _lines(call("find_callers", name="app.py:start")[1])


def test_a_long_list_of_definitions_is_cut_and_counted(code):
    source = "\n".join(f"class C{i}:\n    def go(self):\n        pass\n" for i in range(120))
    call("load_repository", path=_repo(code / "app", {"app.py": source}))
    failed, text = call("find_callers", name="go")
    assert failed and "Several definitions" in text
    assert text.count("app.py:C") == run_mcp.MAX_PLACES and _lines(text)[-1] == "... and 20 more"


def _folder(repo):
    return Path(faiss_store.FAISS_INDEX_DIR) / cli_collection(repo)


def test_a_repo_without_a_graph(loaded):
    (_folder(loaded) / "graph.sqlite").unlink()
    assert not call("search_code", question="echo")[0]
    for tool in ("find_callers", "find_impact"):
        failed, text = call(tool, name="echo")
        assert failed and "no graph" in text and "load_repository" in text


def test_a_damaged_index_is_not_called_empty(loaded):
    (_folder(loaded) / "index.faiss").write_bytes(b"cut off")
    failed, text = call("search_code", question="echo")
    assert failed and "load_repository" in text
    assert not call("find_callers", name="echo")[0]


def test_two_calls_at_once(loaded, monkeypatch):
    embed, busy, most = faiss_store.embed_query, [], []

    def slow(query):
        busy.append(query)
        most.append(len(busy))
        time.sleep(0.05)
        busy.pop()
        return embed(query)
    alone = {q: call("search_code", question=q) for q in ("echo", "box")}
    monkeypatch.setattr(faiss_store, "embed_query", slow)

    async def both(client):
        answers = {}

        async def ask(question):
            result = await client.call_tool("search_code", {"question": question})
            answers[question] = (result.is_error, result.content[0].text)
        async with anyio.create_task_group() as group:
            for question in alone:
                group.start_soon(ask, question)
        return answers
    assert _with_client(both) == alone and max(most) == 1


# ── What the AI is told ──

def test_the_tools_say_what_they_do():
    async def tools(client):
        return (await client.list_tools()).tools
    found = {tool.name: tool for tool in _with_client(tools)}
    assert set(found) == {"load_repository", "search_code", "find_callers", "find_impact"}
    assert {name for name, tool in found.items() if not tool.annotations.read_only_hint} == {"load_repository"}
    for tool in found.values():
        assert tool.description and tool.annotations.title
        assert all(value.get("description") for value in tool.input_schema["properties"].values())
