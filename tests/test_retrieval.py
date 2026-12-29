"""
Phase 3 Test: Verify all retrievers work end-to-end on the Click repo.
Tests vector-only, graph-only, and hybrid retrieval with comparison.
"""
import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from rich.console import Console
from rich.table import Table

console = Console()
INDEX = "swebench_click_faiss"  # made by the evaluation, see ensure_ast_ingested


def test_vector_retriever():
    """Test 3.1: Vector retriever returns ranked results."""
    console.print("\n[bold cyan]== Test 3.1: Vector Retriever ==[/bold cyan]")
    from graphcoderag.retrieval.vector_retriever import VectorRetriever
    from graphcoderag.storage.faiss_store import FaissVectorStore

    retriever = VectorRetriever(FaissVectorStore(INDEX))
    query = "How does Click handle command line arguments?"
    results = retriever.retrieve(query, top_k=5)

    assert len(results) > 0, "Vector retriever should return results"
    assert results[0].score >= results[-1].score, "Results should be sorted by score"
    assert all(r.source == "vector" for r in results), "All should be 'vector' source"

    table = Table(title=f"Vector Results: '{query}'")
    table.add_column("Rank", style="dim")
    table.add_column("Name", style="cyan")
    table.add_column("File", style="green")
    table.add_column("Type", style="yellow")
    table.add_column("Score", style="bold", justify="right")

    for i, r in enumerate(results, 1):
        table.add_row(str(i), r.name, r.file_path, r.chunk_type, f"{r.score:.4f}")

    console.print(table)
    console.print(f"  [green]PASS[/green] - {len(results)} results returned\n")
    return results


def test_graph_retriever_by_chunk_id(vector_results):
    """Test 3.2b: Graph retriever expands from chunk_ids."""
    console.print("[bold cyan]== Test 3.2b: Graph Expansion from Vector Seeds ==[/bold cyan]")
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever

    hybrid = HybridRetriever(collection_name=INDEX)
    retriever = hybrid.graph_retriever
    seed_ids = [r.chunk_id for r in vector_results[:3]]
    results = retriever.expand_from_chunk_ids(seed_ids, hops=2)

    console.print(f"  Seeds: {[r.name for r in vector_results[:3]]}")
    console.print(f"  Graph expansion found: {len(results)} additional chunks")

    if results:
        for r in results[:5]:
            console.print(f"    -> {r.name} ({r.file_path}) [dist={r.distance}]")

    console.print(f"  [green]PASS[/green]\n")
    hybrid.close()
    return results


def test_hybrid_retriever():
    """Test 3.3: Hybrid retriever merges vector + graph."""
    console.print("[bold cyan]== Test 3.3: Hybrid Retriever ==[/bold cyan]")
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever

    retriever = HybridRetriever(collection_name=INDEX)

    query = "How does Click handle command line arguments?"
    results = retriever.retrieve(query, final_top_k=15)

    assert len(results) > 0, "Hybrid retriever should return results"

    # Count sources
    vector_only = sum(1 for r in results if r.source == "vector")
    graph_only = sum(1 for r in results if r.source == "graph")
    hybrid = sum(1 for r in results if r.source == "hybrid")

    table = Table(title=f"Hybrid Results: '{query}'")
    table.add_column("Rank", style="dim")
    table.add_column("Name", style="cyan")
    table.add_column("File", style="green")
    table.add_column("Type", style="yellow")
    table.add_column("Source", style="magenta")
    table.add_column("Score", style="bold", justify="right")

    for i, r in enumerate(results, 1):
        table.add_row(
            str(i), r.name, r.file_path, r.chunk_type,
            r.source, f"{r.score:.4f}"
        )

    console.print(table)

    console.print(f"\n  Sources: vector-only={vector_only}, graph-only={graph_only}, both={hybrid}")
    console.print(f"  [green]PASS[/green] - {len(results)} hybrid results\n")

    retriever.close()
    return results


def test_hybrid_vs_vector_comparison():
    """Test 3.4: Compare hybrid vs vector-only retrieval."""
    console.print("\n[bold cyan]== Test 3.4: Hybrid vs Vector-Only Comparison ==[/bold cyan]")
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever

    retriever = HybridRetriever(collection_name=INDEX)

    queries = [
        "How does Click handle command line arguments?",
        "What is the Context class used for?",
        "How does Click implement option parsing?",
    ]

    for query in queries:
        vector_results = retriever.retrieve_vector_only(query, top_k=15)
        hybrid_results = retriever.retrieve(query, final_top_k=15)

        vector_files = set(r.file_path for r in vector_results)
        hybrid_files = set(r.file_path for r in hybrid_results)
        new_files = hybrid_files - vector_files

        console.print(f"\n  Query: '{query}'")
        console.print(f"    Vector: {len(vector_results)} results from {len(vector_files)} files")
        console.print(f"    Hybrid: {len(hybrid_results)} results from {len(hybrid_files)} files")
        if new_files:
            console.print(f"    [green]+{len(new_files)} new files from graph:[/green] {new_files}")
        else:
            console.print(f"    [yellow]No additional files from graph[/yellow]")

    console.print(f"\n  [green]PASS[/green] - Comparison complete\n")
    retriever.close()


# =========================================================================
# Run all tests
# =========================================================================
if __name__ == "__main__":
    console.print(f"\n[bold green]{'=' * 55}[/bold green]")
    console.print("[bold green]  Phase 3: Retrieval Layer Tests[/bold green]")
    console.print(f"[bold green]{'=' * 55}[/bold green]")

    try:
        vector_results = test_vector_retriever()
        test_graph_retriever_by_chunk_id(vector_results)
        test_hybrid_retriever()
        test_hybrid_vs_vector_comparison()

        console.print("[bold green]ALL PHASE 3 TESTS PASSED![/bold green]\n")
    except Exception as e:
        console.print(f"[bold red]TEST FAILED: {e}[/bold red]")
        import traceback
        traceback.print_exc()
        sys.exit(1)
