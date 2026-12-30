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
from pathlib import Path
from typing import Annotated, List

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from graphcoderag.ingestion.file_scanner import scan_repository
from graphcoderag.storage.faiss_store import cli_collection
from run_ingestion import run_ingestion
from run_query import _count

logger = logging.getLogger(__name__)

FOLDERS: List[str] = []  # named on the command line
_one_at_a_time = threading.Lock()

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
            raise ToolError(str(error)) from error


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
            f"Loaded {folder} as {cli_collection(str(folder))}",
            f"{_count(read, 'file')}, {_count(len(repo.chunks), 'piece')}, {_count(len(repo.links), 'link')}",
            *failed])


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
