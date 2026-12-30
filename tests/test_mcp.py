"""Tests for the MCP server, through the SDK's own client. Fast and offline."""
from pathlib import Path

import anyio
import pytest
from mcp import Client

import run_mcp
from graphcoderag.ingestion import pipeline
from graphcoderag.ingestion.file_scanner import FileInfo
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


# ── What the AI is told ──

def test_the_tools_say_what_they_do():
    async def tools(client):
        return (await client.list_tools()).tools
    found = {tool.name: tool for tool in _with_client(tools)}
    assert {name for name, tool in found.items() if not tool.annotations.read_only_hint} == {"load_repository"}
    for tool in found.values():
        assert tool.description and tool.annotations.title
        assert all(value.get("description") for value in tool.input_schema["properties"].values())
