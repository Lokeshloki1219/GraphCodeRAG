"""
Query Entry Point -- Ask questions about an ingested codebase.

This is the main interface for using GraphCodeRAG:
1. Takes a natural language question
2. Finds relevant code by its meaning, its words and past changes
3. Sends context + question to LLM
4. Displays the answer with source citations

Usage:
    python run_query.py --query "How does Click handle command line arguments?"
    python run_query.py --interactive
    python run_query.py --query "..." --vector-only  (baseline comparison)
    python run_query.py --query "..." --repo click   (when several repos are loaded)
    python run_query.py --callers echo               (who calls it? also utils.py:echo)
    python run_query.py --impact Context.invoke      (what does a change to it affect?)
"""
import argparse
import sys
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

console = Console()

VECTOR_ONLY, MIX = "Vector-Only (Baseline)", "Meaning + words + past changes"


def run_query(
    query: str,
    collection: str,
    vector_only: bool = False,
    show_context: bool = False,
    template: str = "qa",
    top_k: int = None,
):
    """
    Run a single query against the ingested codebase.

    Args:
        query: Natural language question.
        collection: Index folder of the repo, from pick_cli_repo.
        vector_only: If True, use vector-only retrieval (baseline).
        show_context: If True, display the retrieved context chunks.
        template: Prompt template type: "qa", "explain", or "debug".
        top_k: Number of final results to use as context: 10, or 15 with vector_only.
    """
    if top_k is None:
        top_k = 15 if vector_only else 10
    console.print(f"\n[bold cyan]Query:[/bold cyan] {escape(query)}")
    console.print(f"[dim]Mode: {VECTOR_ONLY if vector_only else MIX} | Template: {template} | Top-K: {top_k}[/dim]\n")

    # Step 1: Retrieve
    console.print("[bold]Step 1:[/bold] Retrieving relevant code...")
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever
    from graphcoderag.retrieval.mix_retriever import LABELS, MixRetriever
    from graphcoderag.storage.clue_store import CluesNotLoaded

    sure = None
    try:
        # Closed before the answer is written: Windows cannot load the repository again while its files are open
        with closing(HybridRetriever(collection_name=collection) if vector_only
                     else MixRetriever(collection)) as retriever:
            if (retriever.vector_retriever.store if vector_only else retriever.store).damaged:
                console.print("[red]The search index of this repository is incomplete. Load it again.[/red]")
                return
            if vector_only:
                results = retriever.retrieve_vector_only(query, top_k=top_k)
            else:
                results, sure = retriever.retrieve(query, top_k=top_k)
    except CluesNotLoaded as e:
        console.print(f"[red]{e}[/red]")
        return

    if not results:
        console.print("[red]No relevant code found. Make sure you've run ingestion first.[/red]")
        return

    # Count sources
    sources = {}
    for r in results:
        sources[r.source] = sources.get(r.source, 0) + 1
    source_str = ", ".join(f"{k}: {v}" for k, v in sorted(sources.items()))
    console.print(f"  Found [cyan]{len(results)}[/cyan] chunks ({source_str})")
    if sure is not None:
        console.print(f"  {LABELS[sure]}")
    console.print()

    # Show context if requested
    if show_context:
        _display_context(results)

    # Step 2: Generate
    console.print("[bold]Step 2:[/bold] Generating answer with LLM...")
    from graphcoderag.generation.generator import LLMGenerator

    try:
        generator = LLMGenerator()
        if not generator.test_connection():
            backend = "Ollama (run `ollama serve`)" if generator.use_local else "Anthropic API"
            console.print(f"[red]Cannot connect to LLM backend: {backend}[/red]")
            console.print("[yellow]Showing retrieved context only:[/yellow]\n")
            _display_context(results)
            return

        console.print(f"  Using: [cyan]{generator.model}[/cyan] ({'local' if generator.use_local else 'cloud'})")
        answer = generator.generate(
            query=query,
            context_chunks=results,
            template=template,
            max_context_chunks=min(top_k, 10),  # Don't overwhelm the LLM
        )

        # Display answer
        console.print()
        console.print(Panel(
            Markdown(answer),
            title="[bold green]GraphCodeRAG Answer[/bold green]",
            border_style="green",
            padding=(1, 2),
        ))

        # Show source files referenced
        files = sorted(set(r.file_path for r in results if r.file_path))
        console.print(f"\n[dim]Source files: {escape(', '.join(files[:10]))}[/dim]")

    except Exception as e:
        console.print(f"[red]Generation error: {escape(str(e))}[/red]")
        console.print("[yellow]Showing retrieved context instead:[/yellow]\n")
        _display_context(results)


def run_interactive(collection: str):
    """Run an interactive REPL for asking questions."""
    console.print(Panel(
        "[bold]GraphCodeRAG Interactive Mode[/bold]\n\n"
        "Ask questions about the ingested codebase.\n"
        "Commands:\n"
        "  [cyan]/context[/cyan]  - Toggle showing retrieved context\n"
        "  [cyan]/vector[/cyan]   - Switch to vector-only mode\n"
        "  [cyan]/hybrid[/cyan]   - Search by meaning, words and past changes (default)\n"
        "  [cyan]/explain[/cyan]  - Use explain template\n"
        "  [cyan]/debug[/cyan]    - Use debug template\n"
        "  [cyan]/qa[/cyan]       - Use Q&A template (default)\n"
        "  [cyan]/quit[/cyan]     - Exit",
        title="[bold green]GraphCodeRAG[/bold green]",
        border_style="green",
    ))

    vector_only = False
    show_context = False
    template = "qa"

    while True:
        try:
            query = console.input("\n[bold cyan]> [/bold cyan]").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Goodbye![/dim]")
            break

        if not query:
            continue

        # Handle commands
        if query.startswith("/"):
            cmd = query.lower()
            if cmd == "/quit" or cmd == "/exit":
                console.print("[dim]Goodbye![/dim]")
                break
            elif cmd == "/context":
                show_context = not show_context
                console.print(f"  Context display: {'ON' if show_context else 'OFF'}")
            elif cmd == "/vector":
                vector_only = True
                console.print(f"  Mode: {VECTOR_ONLY}")
            elif cmd == "/hybrid":
                vector_only = False
                console.print(f"  Mode: {MIX}")
            elif cmd in ("/explain", "/debug", "/qa"):
                template = cmd[1:]
                console.print(f"  Template: {template}")
            else:
                console.print(f"  [yellow]Unknown command: {escape(cmd)}[/yellow]")
            continue

        # Run the query
        run_query(
            query=query,
            collection=collection,
            vector_only=vector_only,
            show_context=show_context,
            template=template,
        )


def _display_context(results: list):
    """Display retrieved context chunks in a table."""
    table = Table(title="Retrieved Context")
    table.add_column("#", style="dim", width=3)
    table.add_column("Name", style="cyan")
    table.add_column("File", style="green")
    table.add_column("Lines", style="dim")
    table.add_column("Type", style="yellow")
    table.add_column("Source", style="magenta")
    table.add_column("Score", justify="right", style="bold")

    for i, r in enumerate(results, 1):
        name = getattr(r, 'display_name', None) or getattr(r, 'name', '?')
        table.add_row(
            str(i),
            escape(name[:30]),
            escape(getattr(r, 'file_path', '?')),
            f"{getattr(r, 'start_line', 0)}-{getattr(r, 'end_line', 0)}",
            getattr(r, 'chunk_type', '?'),
            getattr(r, 'source', '?'),
            f"{getattr(r, 'score', 0.0):.4f}",
        )

    console.print(table)
    console.print()


USE_TITLES = {"CALLS": "called by", "INSTANTIATES": "created by", "DECORATES": "used as a decorator by",
              "REFERENCES": "referenced by"}


def show_callers(target: str, repo: str = "") -> int:
    """Print what uses a function or class, and how. Returns the exit code."""
    def lines(graph, definition):
        yield from callers_lines(graph, definition)
        if definition[-1]["chunk_type"] == "class":
            yield "  Callers of its methods are not included. Use --impact."
    return _ask_graph(target, repo, lines)


def show_impact(target: str, repo: str = "") -> int:
    """Print how much of the repo a change to a function or class can reach. Returns the exit code."""
    return _ask_graph(target, repo, impact_lines)


def callers_lines(graph, definition):
    """What uses a function or class, and how."""
    found = graph.callers([d["chunk_id"] for d in definition])
    width = max((len(c["name"]) for c in found), default=0)
    if not found:
        yield "  No callers found."
    listed = set()  # each place once, under its closest use
    for kind, title in USE_TITLES.items():
        places = [c for c in found if c["kind"] == kind and c["chunk_id"] not in listed]
        listed.update(c["chunk_id"] for c in places)
        if places:
            yield f"  {title}"
        for c in places:
            yield f"    {c['name']:<{width}}   {_place(c)}:{c['line']}"


def impact_lines(graph, definition):
    """How many places a change to a function or class can reach, by steps away."""
    files = defaultdict(list)  # steps away -> file of each place
    for place in graph.impact([d["chunk_id"] for d in definition]):
        files[place["distance"]].append(place["file_path"])
    for steps, found in files.items():
        places = _count(len(found), "place")
        yield f"  {_count(steps, 'step'):<8}{places:>12} in {_count(len(set(found)), 'file')}"
    if not files:
        yield "  Nothing found that depends on it."


def _place(node: dict) -> str:
    return node["file_path"].replace("\\", "/")


def _count(number: int, word: str) -> str:
    return f"{number:,} {word}{'' if number == 1 else 's'}"


def _ask_graph(target: str, repo: str, lines) -> int:
    """Print an answer of the code graph, or what went wrong. Returns the exit code."""
    from graphcoderag.storage import faiss_store
    from graphcoderag.storage.graph_store import GraphNotLoaded
    try:
        print(graph_answer(Path(faiss_store.FAISS_INDEX_DIR) / faiss_store.pick_cli_repo(repo), target, lines))
    except (ValueError, GraphNotLoaded) as e:
        print(e)
        return 1
    return 0


def graph_answer(folder, target: str, lines) -> str:
    """The one definition that `target` names, and what `lines` says about it. ValueError tells the user what to do."""
    from graphcoderag.storage.graph_store import GraphStore

    file, _, name = target.rpartition(":")
    with GraphStore(folder) as graph:
        definitions = defaultdict(list)  # overloads share a file and a name
        for node in graph.find(name, file):
            definitions[_place(node), node["name"]].append(node)
        if not definitions:
            raise ValueError(f'No function or class named "{target}" in this repository.')
        if len(definitions) > 1:
            raise ValueError("\n".join([f'Several definitions match "{target}". Choose one:',
                                        *(f"  {path}:{full_name}" for path, full_name in definitions)]))
        (definition,) = definitions.values()
        last = definition[-1]
        unresolved = graph.get_graph_stats()["counts"].get("unresolved", 0)
        return "\n".join([
            f"{last['name']}   {_place(last)}:{last['start_line']}", *lines(graph, definition),
            f"\n{unresolved:,} calls in this repository could not be resolved, so this list may be incomplete."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="GraphCodeRAG Query Interface")
    parser.add_argument("--query", "-q", type=str, help="Question to ask about the codebase")
    parser.add_argument("--interactive", "-i", action="store_true", help="Start interactive REPL")
    parser.add_argument("--vector-only", action="store_true", help="Use vector-only retrieval (baseline)")
    parser.add_argument("--show-context", "-c", action="store_true", help="Display retrieved context")
    parser.add_argument("--template", "-t", choices=["qa", "explain", "debug"], default="qa",
                        help="Prompt template type")
    parser.add_argument("--top-k", type=int, help="Number of context chunks (default: 10, or 15 with --vector-only)")
    parser.add_argument("--repo", default="", help="Folder name of the loaded repository")
    parser.add_argument("--callers", metavar="NAME", help="Show what uses a function or class")
    parser.add_argument("--impact", metavar="NAME", help="Show how much a change to it can affect")
    args = parser.parse_args()
    if args.top_k is not None and args.top_k < 1:
        parser.error("--top-k must be at least 1")

    if args.callers:
        sys.exit(show_callers(args.callers, args.repo))
    if args.impact:
        sys.exit(show_impact(args.impact, args.repo))

    from graphcoderag.storage.faiss_store import pick_cli_repo
    try:
        collection = pick_cli_repo(args.repo)
    except ValueError as e:
        console.print(str(e), style="red", markup=False)
        sys.exit(1)

    if args.interactive:
        run_interactive(collection)
    elif args.query:
        run_query(
            query=args.query,
            collection=collection,
            vector_only=args.vector_only,
            show_context=args.show_context,
            template=args.template,
            top_k=args.top_k,
        )
    else:
        console.print("[red]Error: Provide --query, --interactive, --callers or --impact[/red]")
        sys.exit(1)
