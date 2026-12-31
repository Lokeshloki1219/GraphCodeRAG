"""
Ingestion Pipeline Entry Point -- Scans a repo, parses files, creates chunks,
links them, stores a vector index, a code graph, and the words of the code and of past changes.

Usage:
    python run_ingestion.py --repo-path data/repos/my_repo
    python run_ingestion.py --repo-url https://github.com/user/repo
    python run_ingestion.py --repo-url https://github.com/user/repo --skip-graph
"""
import argparse
import contextlib
import sqlite3
import sys
import subprocess
from pathlib import Path
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from graphcoderag.config import REPOS_DIR
from graphcoderag.ingestion.file_scanner import clone_dir
from graphcoderag.ingestion.history import past_changes
from graphcoderag.ingestion.pipeline import ParsedRepo, parse_repository
from graphcoderag.storage import faiss_store
from graphcoderag.storage.clue_store import InUse, clear_clues, write_clues
from graphcoderag.storage.faiss_store import FaissVectorStore, cli_collection
from graphcoderag.storage.graph_store import GraphStore

console = Console()


def clone_repo(repo_url: str) -> Path:
    """Clone a GitHub repository's default branch into data/repos/."""
    target = clone_dir(repo_url)
    if target.exists():
        console.print(f"[yellow]Repository already exists at {escape(str(target))}, skipping clone.[/yellow]")
        return target
    console.print(f"[blue]Cloning {escape(repo_url)} into {escape(str(target))}...[/blue]")
    REPOS_DIR.mkdir(parents=True, exist_ok=True)
    # The whole history, for the past changes, but without the old contents of the files
    subprocess.run(["git", "clone", "--filter=blob:none", "--single-branch", repo_url, str(target)], check=True)
    return target


@contextlib.contextmanager
def _only_load(folder: Path):
    """Keep other programs from loading into the same folder. The system lets go when this one ends, however it ends."""
    lock = sqlite3.connect(folder / "load.lock", timeout=0, isolation_level=None)
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            raise InUse("This repository is being loaded right now. Try again when that is done.") from error
        yield
    finally:
        lock.close()


def run_ingestion(
    repo_path: str,
    skip_graph: bool = False,
    skip_vector: bool = False,
) -> ParsedRepo:
    """Parse a repository and store its index and graph in a folder of its own. Returns what was parsed."""
    console.print(f"\n[bold green]{'=' * 55}[/bold green]")
    console.print(f"[bold green]  GraphCodeRAG Ingestion Pipeline[/bold green]")
    console.print(f"[bold green]{'=' * 55}[/bold green]\n")
    console.print(f"[dim]Repository: {escape(repo_path)}[/dim]\n")

    console.print("[bold]Step 1/4:[/bold] Parsing Python files with Tree-sitter...")
    repo = parse_repository(repo_path)
    all_chunks = repo.chunks
    for path, error in repo.failed:
        console.print(f"  [red]Error parsing {escape(f'{path}: {error}')}[/red]")
    if not all_chunks:
        console.print("[red]No Python code found! Check the repo path.[/red]")
        return repo
    console.print(f"  [cyan]{len(repo.files)}[/cyan] files, [cyan]{len(all_chunks)}[/cyan] chunks, "
                  f"[cyan]{len(repo.links)}[/cyan] links ({len(repo.failed)} parse errors)\n")

    collection = cli_collection(repo_path)
    folder = Path(faiss_store.FAISS_INDEX_DIR) / collection
    folder.mkdir(parents=True, exist_ok=True)
    with _only_load(folder), GraphStore(folder, create=True) as graph:
        vector_store = FaissVectorStore(collection)  # reads the older vectors, so not before the lock
        (folder / "source.txt").write_text(str(Path(repo_path).resolve()), encoding="utf-8")
        # First, so that a failed load never leaves an older graph or word index behind
        if not skip_vector:
            clear_clues(folder)
        graph.clear()

        console.print("[bold]Step 2/4:[/bold] Storing in vector store...")
        if skip_vector:
            console.print("  [yellow]Skipped (--skip-vector flag)[/yellow]\n")
            if not vector_store.count():
                console.print("  Questions need it. Load again without --skip-vector to ask some.\n")
        else:
            try:
                console.print(f"  Embedding what changed in {len(all_chunks)} chunks...")
                new, kept = vector_store.replace(all_chunks)
            except Exception as e:
                console.print(f"  [red]Vector store error: {escape(str(e))}[/red]")
                sys.exit(1)
            console.print(f"  [green]Done![/green] Embedded {new:,} pieces, kept {kept:,}\n")

        console.print("[bold]Step 3/4:[/bold] Storing the code graph...")
        if skip_graph:
            console.print("  [yellow]Skipped (--skip-graph flag)[/yellow]\n")
        else:
            graph.replace(all_chunks, repo.links, repo.counts)
            console.print("  [green]Done![/green]\n")
        stats = graph.get_graph_stats()

        console.print("[bold]Step 4/4:[/bold] Storing words and past changes...")
        if skip_vector:  # they belong to the vectors
            console.print("  [yellow]Skipped (--skip-vector flag)[/yellow]\n")
        else:
            commits, repo.past_note = past_changes(repo_path)
            write_clues(folder, all_chunks, commits)
            console.print("  [green]Done![/green]")
            console.print(repo.past_note, markup=False, soft_wrap=True)  # it can hold a command to copy

    # === Summary ===
    func_chunks = [c for c in all_chunks if c.chunk_type == "function"]
    class_chunks = [c for c in all_chunks if c.chunk_type == "class"]
    module_chunks = [c for c in all_chunks if c.chunk_type == "module"]

    console.print(f"[bold green]{'=' * 55}[/bold green]")
    console.print(f"[bold green]  Ingestion Complete[/bold green]")
    console.print(f"[bold green]{'=' * 55}[/bold green]")

    summary_table = Table(title="Chunk Summary")
    summary_table.add_column("Type", style="cyan")
    summary_table.add_column("Count", style="green", justify="right")
    summary_table.add_row("Functions", str(len(func_chunks)))
    summary_table.add_row("Classes", str(len(class_chunks)))
    summary_table.add_row("Modules", str(len(module_chunks)))
    summary_table.add_row("[bold]Total[/bold]", f"[bold]{len(all_chunks)}[/bold]")
    console.print(summary_table)

    if not skip_graph:
        counts = stats["counts"]
        console.print(f"\nLinks  {stats['edges_CALLS']:>7,} calls   {stats['edges_IMPORTS']:,} imports   "
                      f"{stats['edges_INHERITS']:,} inheritance   {stats['edges_CONTAINS']:,} contains")
        console.print(f"       {stats['edges_INSTANTIATES']:>7,} instantiates   {stats['edges_DECORATES']:,} decorates   "
                      f"{stats['edges_REFERENCES']:,} references")
        console.print(f"Calls  {counts['linked']:>7,} linked   {counts['outside']:,} outside the repo   "
                      f"{counts['unresolved']:,} not resolved")

    print(f"\nAsk about it with: python run_query.py --repo {collection} --query \"...\"")

    # Show sample chunks
    if all_chunks:
        console.print("\n[bold]Sample chunks:[/bold]")
        for chunk in all_chunks[:5]:
            lines = chunk.source_code.split("\n")
            preview = lines[0][:80] if lines else ""
            console.print(
                f"  \\[{chunk.chunk_type}] [cyan]{escape(chunk.display_name)}[/cyan] "
                f"({escape(chunk.file_path)}:{chunk.start_line}-{chunk.end_line}) "
                f"-- {escape(preview)}..."
            )

    return repo


if __name__ == "__main__":
    arg_parser = argparse.ArgumentParser(description="GraphCodeRAG Ingestion Pipeline")
    arg_parser.add_argument("--repo-path", type=str, help="Local path to the repository")
    arg_parser.add_argument("--repo-url", type=str, help="GitHub URL to clone and ingest")
    arg_parser.add_argument("--skip-graph", action="store_true", help="Do not store the code graph")
    arg_parser.add_argument("--skip-vector", action="store_true", help="Keep the search index as it is")
    args = arg_parser.parse_args()

    if args.repo_url:
        repo_path = str(clone_repo(args.repo_url))
    elif args.repo_path:
        repo_path = args.repo_path
    else:
        console.print("[red]Error: Provide --repo-path or --repo-url[/red]")
        sys.exit(1)

    try:
        run_ingestion(repo_path, skip_graph=args.skip_graph, skip_vector=args.skip_vector)
    except InUse as e:
        console.print(f"[red]{e}[/red]")
        sys.exit(1)
