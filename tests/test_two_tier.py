from graphcoderag.ingestion.ast_parser import ASTNode
from graphcoderag.ingestion.code_chunker import CodeChunker, CodeChunk
from graphcoderag.storage.faiss_store import FaissVectorStore
from graphcoderag.retrieval.vector_retriever import VectorRetriever, RetrievalResult
from graphcoderag.retrieval.hybrid_retriever import HybridRetriever

def test_chunker_splitting():
    """Test that a >1500 char AST node is split correctly into children."""
    chunker = CodeChunker()
    # Create a dummy large AST node
    large_source = "x = 1\n" * 300  # 1800 characters
    node = ASTNode(
        node_type="function",
        name="large_func",
        source_code=large_source,
        start_line=1,
        end_line=300,
        docstring="Docstring",
        signature="def large_func():",
        parent_class="MyClass"
    )
    
    chunks = chunker.chunk_file("test.py", [node], large_source)
    
    # Expect 1 module chunk, 1 parent chunk, and 2 child chunks (1800 chars -> splits at 1500, overlap)
    # Total chunks = 1 (module) + 1 (parent) + 2 (children) = 4
    assert len(chunks) == 4
    
    parent = [c for c in chunks if c.name == "large_func" and not c.is_child][0]
    children = [c for c in chunks if getattr(c, "is_child", False)]
    
    assert len(children) == 2
    for child in children:
        assert child.parent_id == parent.chunk_id
        # Option A: Check header injection
        assert "# File: test.py" in child.source_code
        assert "# Class: MyClass" in child.source_code

def test_faiss_selective_embedding():
    """Test that FaissVectorStore only embeds children but stores parents in metadata."""
    store = FaissVectorStore(collection_name="test_faiss_two_tier")
    store.clear()
    
    parent = CodeChunk(
        chunk_id="parent_1",
        file_path="test.py",
        chunk_type="function",
        name="func",
        source_code="x = 1\n" * 300, # Large source
        start_line=1, end_line=300,
        docstring="", signature="", parent_class="",
        is_child=False
    )
    
    child = CodeChunk(
        chunk_id="child_1",
        file_path="test.py",
        chunk_type="function",
        name="func (Part 1)",
        source_code="x = 1\n" * 100, # Small source
        start_line=1, end_line=100,
        docstring="", signature="", parent_class="",
        parent_id="parent_1",
        is_child=True
    )
    
    store.add_chunks([parent, child], batch_size=2)
    
    # Only 1 embedding should exist (the child)
    assert store.count() == 1
    
    # Both should be in metadata
    assert "parent_1" in store.metadata
    assert "child_1" in store.metadata
    
    # Parent's full source code should be retrievable
    meta = store.get_chunk_metadata("parent_1")
    assert meta["source_code"] == parent.source_code
    store.clear()

def test_vector_retriever_parent_resolution_and_scoring():
    """Test that retrieving children resolves to a single aggregated parent."""
    store = FaissVectorStore(collection_name="test_faiss_two_tier2")
    store.clear()
    
    parent = CodeChunk(
        chunk_id="parent_1",
        file_path="test.py",
        chunk_type="function",
        name="func",
        source_code="x = 1\n" * 300, 
        start_line=1, end_line=300,
        docstring="", signature="", parent_class="",
        is_child=False
    )
    
    # Two identical children to simulate multiple hits
    c1 = CodeChunk(
        chunk_id="child_1", file_path="test.py", chunk_type="function",
        name="func P1", source_code="def test1(): pass", start_line=1, end_line=10,
        docstring="", signature="", parent_class="", parent_id="parent_1", is_child=True
    )
    c2 = CodeChunk(
        chunk_id="child_2", file_path="test.py", chunk_type="function",
        name="func P2", source_code="def test1(): pass", start_line=10, end_line=20,
        docstring="", signature="", parent_class="", parent_id="parent_1", is_child=True
    )
    
    store.add_chunks([parent, c1, c2])
    
    retriever = VectorRetriever(vector_store=store)
    # Query for the child's exact text so it hits both
    results = retriever.retrieve("def test1(): pass", top_k=5)
    
    # Deduplication: should only return 1 result (the parent)
    assert len(results) == 1
    assert results[0].chunk_id == "parent_1"
    
    # Score aggregation: Base score + bonus (1 matching child = +0.05)
    # Since both children have identical text to query, base similarity is high (e.g. 0.99)
    # 0.99 + 0.05 = 1.04, capped at 1.0
    assert results[0].score <= 1.0
    store.clear()

def test_enrich_graph_results_latent_bug():
    """Test that Graph-only results successfully pull their source code from FAISS dict."""
    store = FaissVectorStore(collection_name="test_faiss_latent")
    store.clear()
    
    parent = CodeChunk(
        chunk_id="graph_node_1",
        file_path="test.py",
        chunk_type="function",
        name="graph_func",
        source_code="graph_source_content",
        start_line=1, end_line=10,
        docstring="", signature="", parent_class="",
        is_child=False
    )
    store.add_chunks([parent])
    
    hybrid = HybridRetriever(vector_store=store)
    
    # Mock a graph result that has NO source code (how graph returns it)
    merged = {
        "graph_node_1": RetrievalResult(
            chunk_id="graph_node_1",
            name="graph_func",
            file_path="test.py",
            chunk_type="function",
            start_line=0, end_line=0,
            source_code="", # Empty!
            docstring="", score=0.9, source="graph"
        )
    }
    
    hybrid._enrich_graph_results(merged)
    
    # The source code should have been successfully populated from the FAISS dict refactor
    assert merged["graph_node_1"].source_code == "graph_source_content"
    store.clear()

if __name__ == "__main__":
    print("Running Two-Tier Unit Tests...")
    test_chunker_splitting()
    print("test_chunker_splitting PASSED")
    test_faiss_selective_embedding()
    print("test_faiss_selective_embedding PASSED")
    test_vector_retriever_parent_resolution_and_scoring()
    print("test_vector_retriever_parent_resolution_and_scoring PASSED")
    test_enrich_graph_results_latent_bug()
    print("test_enrich_graph_results_latent_bug PASSED")
    print("All tests passed successfully!")
