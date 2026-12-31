"""
MCP Server -- Lets AI coding tools load a Python repository, search it and ask its code graph.

The AI tool starts this program itself. Setup for Claude Code:
    claude mcp add --scope user graphcoderag -- path/to/venv/python path/to/run_mcp.py

Only folders inside the project that is open in Claude Code can be loaded,
or inside the folders named here:
    python run_mcp.py path/to/projects path/to/more
"""
import argparse
import contextlib
import logging
import os
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Annotated, List

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from graphcoderag.ingestion.file_scanner import scan_repository
from graphcoderag.retrieval.mix_retriever import LABELS, MixRetriever
from graphcoderag.storage import faiss_store
from run_ingestion import run_ingestion
from run_query import _count, _place, callers_lines, graph_answer, impact_lines

logger = logging.getLogger(__name__)

FOLDERS: List[str] = []  # named on the command line
_one_at_a_time = threading.Lock()

MAX_CODE = 1500   # characters of each search result
MAX_PLACES = 100  # in a list of callers, of what a change affects, or of definitions to choose from
# The command line's advice, in the words of these tools
ADVICE = {"Run run_ingestion.py first.": "Load one with load_repository.",
          "Load it again.": "Load it again with load_repository.",
          "Choose one with --repo:": "Choose one with repo:"}

mcp = MCPServer("graphcoderag", instructions=(
    "Answers questions about Python repositories from a saved index and code graph: where code for a question is, "
    "what uses a function or class, and what a change to it affects. A repository is loaded once with "
    "load_repository. Answers describe the code as it was then; loading it again takes in later changes. "
    "Test files are not loaded."))


@contextlib.contextmanager
def _working():
    """One call at a time, nothing printed into the protocol, and errors the AI can read."""
    with _one_at_a_time, contextlib.redirect_stdout(sys.stderr):
        try:
            yield
        except (Exception, SystemExit) as error:
            if isinstance(error, SystemExit):  # run_ingestion printed the reason and gave up
                error = error.__context__ or error
            logger.warning("A tool failed", exc_info=error)
            text = str(error)
            for old, new in ADVICE.items():
                text = text.replace(old, new)
            lines = text.splitlines()  # a heading, then for example every definition with that name
            if len(lines) > MAX_PLACES + 1:
                lines[MAX_PLACES + 1:] = [f"  ... and {len(lines) - MAX_PLACES - 1:,} more"]
            raise ToolError("\n".join(lines)) from error


def _allowed_folder(path: str) -> Path:
    """The real path of a folder that may be loaded."""
    folders = FOLDERS or [f for f in [os.environ.get("CLAUDE_PROJECT_DIR")] if f]
    if not folders:
        raise ValueError("No folder may be loaded. Name one at the end of the setup command of this server.")
    roots = [form for f in folders for form in (Path(os.path.abspath(f)), Path(f).resolve())]

    def inside(place) -> bool:
        return any(Path(place).is_relative_to(root) for root in roots)
    # As written first: following a network path would already contact that computer
    if not inside(os.path.abspath(path)) or not inside(Path(path).resolve()):
        raise ValueError(f"{path} may not be loaded. Allowed are folders inside: {', '.join(folders)}")
    folder = Path(path).resolve()
    if not folder.is_dir():
        raise ValueError(f"The folder {folder} does not exist.")
    for file in scan_repository(str(folder)):
        if not inside(file.abs_path):
            raise ValueError(f"{folder} may not be loaded: {file.rel_path} is a link to a file outside.")
    return folder


def _package_warning(folder) -> List[str]:
    if not (Path(folder) / "__init__.py").is_file():
        return []
    return ["This folder is a Python package itself, so imports between its files may not be followed and uses can "
            "be missing. Load the folder above it, unless this is the whole repository."]


@mcp.tool(structured_output=False, annotations=ToolAnnotations(
    title="Load a Python repository", read_only_hint=False, destructive_hint=False, idempotent_hint=True,
    open_world_hint=False))
def load_repository(
    path: Annotated[str, Field(description="Full path of the repository's folder on this computer")],
) -> str:
    """Load a Python repository from a folder, so that the other tools can answer questions about it.

    Needed once per repository, and again after its code changed: that only processes what changed. The first
    load can take minutes for a large repository. Writes an index beside this server, nothing in the repository.
    Returns the repository's name for the other tools.
    """
    with _working():
        folder = _allowed_folder(path)
        repo = run_ingestion(str(folder))
        failed = [f"  {file}: {error}" for file, error in repo.failed]
        if failed:
            failed.insert(0, f"{_count(len(failed), 'file')} could not be read and will be missing from all answers:")
        if not repo.chunks:
            raise ValueError("\n".join([f"No Python code could be loaded from {folder}. Test files are skipped.",
                                        *failed]))
        read = len(repo.files) - len(repo.failed)
        return "\n".join([
            f"Loaded {folder} as {faiss_store.cli_collection(str(folder))}",
            f"{_count(read, 'file')}, {_count(len(repo.chunks), 'piece')}, {_count(len(repo.links), 'link')}",
            *failed, *_package_warning(folder), *([repo.past_note] if repo.past_note else [])])


Repo = Annotated[str, Field(description=(
    "Name of the loaded repository. Leave it out when only one is loaded; with several, the error lists them."))]
Name = Annotated[str, Field(min_length=1, description=(
    "Function or class: echo, Context.invoke for a method, or utils.py:echo when several files define it "
    "(with its path inside the repository, not the full path)"))]
READS = {"read_only_hint": True, "open_world_hint": False}


def _about(collection: str, file: str) -> str:
    """The start of every answer. *file* is the one it comes from, written at the end of a load."""
    written = (Path(faiss_store.FAISS_INDEX_DIR) / collection / file).stat().st_mtime
    source = faiss_store._source(collection)
    first = f"Repository: {collection}   {source}   loaded {datetime.fromtimestamp(written):%Y-%m-%d %H:%M}"
    return "\n".join([first, *(_package_warning(source) if source else [])])


@mcp.tool(structured_output=False, annotations=ToolAnnotations(title="Search code", **READS))
def search_code(
    question: Annotated[str, Field(min_length=1, description="What the code should do, in plain words")],
    repo: Repo = "",
) -> str:
    """Find the code in a loaded repository that fits a question, best match first.

    Useful when the words used in the code are not known. Returns the 10 best functions, classes and modules with
    their file, lines and code; long code is cut. Says whether the first result can be trusted, except in projects
    with fewer than 10 files; the others are not judged. The first search after the start takes some seconds longer.
    To find the uses of a known function or class, use find_callers.
    """
    with _working():
        collection = faiss_store.pick_cli_repo(repo)
        with MixRetriever(collection) as search:
            if search.store.damaged or not search.store.metadata:
                raise ValueError(f"The search index of {collection} is missing or incomplete. Load it again.")
            results, sure = search.retrieve(question)
        answer = [_about(collection, "metadata.json"), *([] if sure is None else [LABELS[sure]])]
        for number, r in enumerate(results, 1):
            answer.append(f"\n{number}. {r.name}   {_place(vars(r))}:{r.start_line}-{r.end_line}   ({r.chunk_type})\n"
                          f"{r.source_code[:MAX_CODE]}")
            if len(r.source_code) > MAX_CODE:
                answer.append(f"... {len(r.source_code) - MAX_CODE:,} more characters, up to line {r.end_line}")
        return "\n".join(answer)


def _ask_graph(name: str, repo: str, lines) -> str:
    def shortened(graph, definition):
        found = list(lines(graph, definition))
        places = [i for i, line in enumerate(found) if line.startswith("    ")]
        if len(places) > MAX_PLACES:
            more = f"    ... and {len(places) - MAX_PLACES:,} more places"
            found[places[MAX_PLACES]:places[-1] + 1] = [more]
        return found
    with _working():
        collection = faiss_store.pick_cli_repo(repo)
        answer = graph_answer(Path(faiss_store.FAISS_INDEX_DIR) / collection, name, shortened)
        return (f"{_about(collection, 'graph.sqlite')}\n{answer}\n"
                "Test files are not loaded, so uses in tests are not listed.")


@mcp.tool(structured_output=False, annotations=ToolAnnotations(title="Find what uses a function", **READS))
def find_callers(name: Name, repo: Repo = "") -> str:
    """List every known place that uses a function or class directly, with file and line.

    Says how it is used: called, created, used as a decorator, or referred to (type hints, callbacks). Follows
    imports and base classes, so it does not mix up equal names. Says how many calls could not be resolved.
    For uses of those uses, use find_impact.
    """
    def lines(graph, definition):
        yield from callers_lines(graph, definition)
        if definition[-1]["chunk_type"] == "class":
            yield "  Callers of its methods are not included. Use find_impact."
    return _ask_graph(name, repo, lines)


@mcp.tool(structured_output=False, annotations=ToolAnnotations(title="Find what a change affects", **READS))
def find_impact(name: Name, repo: Repo = "") -> str:
    """List what a change to a function or class can affect: its users, their users, and so on up to 3 steps.

    Counts the places for each step, then names them, nearest first, with the file and line where each is
    defined. For a class, uses of its methods count too. For only the direct uses, use find_callers.
    """
    def lines(graph, definition):
        yield from impact_lines(graph, definition)
        places = graph.impact([d["chunk_id"] for d in definition])
        for p in places:
            yield f"    {_count(p['distance'], 'step'):<8}{p['name']}   {_place(p)}:{p['start_line']}"
        if places:
            yield "  Places more than 3 steps away are not included."
    return _ask_graph(name, repo, lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folders", nargs="*", help="Only repositories inside these folders can be loaded")
    FOLDERS[:] = parser.parse_args().folders
    for folder in FOLDERS:
        if not Path(folder).is_dir():
            parser.error(f"not a folder: {folder}")
    mcp.run()


if __name__ == "__main__":
    main()
