"""
Comprehensive test suite for GraphCodeRAG Phase 1 & 2.
Tests all modules: config, file_scanner, ast_parser, code_chunker, dependency_extractor and link_resolver.
"""
import sys
import os

import pytest

# Ensure the project root is in sys.path so graphcoderag can be imported
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from tests.test_links import linked

# =========================================================================
# TEST 1: Config imports
# =========================================================================
def test_config():
    from graphcoderag.config import (
        PROJECT_ROOT, DATA_DIR, REPOS_DIR,
        VECTOR_TOP_K, GRAPH_HOP_DEPTH, FINAL_TOP_K,
        EXCLUDED_DIRS, EXCLUDED_FILES,
    )
    assert PROJECT_ROOT.exists(), f"PROJECT_ROOT {PROJECT_ROOT} does not exist"
    assert isinstance(EXCLUDED_DIRS, set), "EXCLUDED_DIRS should be a set"
    assert VECTOR_TOP_K > 0, "VECTOR_TOP_K should be positive"
    assert GRAPH_HOP_DEPTH > 0, "GRAPH_HOP_DEPTH should be positive"
    assert FINAL_TOP_K > 0, "FINAL_TOP_K should be positive"


# =========================================================================
# TEST 2: File Scanner
# =========================================================================
def test_file_scanner_on_self():
    from graphcoderag.ingestion.file_scanner import scan_repository, FileInfo
    files = scan_repository("graphcoderag")
    assert len(files) > 0, "Should find at least 1 Python file"
    assert all(isinstance(f, FileInfo) for f in files), "All results should be FileInfo"
    assert all(f.rel_path.endswith(".py") for f in files), "All files should be .py"



def test_file_scanner_nonexistent():
    from graphcoderag.ingestion.file_scanner import scan_repository
    try:
        scan_repository("nonexistent_path_12345")
        assert False, "Should have raised FileNotFoundError"
    except FileNotFoundError:
        pass  # Expected



needs_click = pytest.mark.skipif(not os.path.isdir("data/repos/click"), reason="Click is not cloned")


@needs_click
def test_file_scanner_on_click():
    from graphcoderag.ingestion.file_scanner import scan_repository
    files = scan_repository("data/repos/click")
    assert files
    # Check sorting
    rel_paths = [f.rel_path for f in files]
    assert rel_paths == sorted(rel_paths), "Files should be sorted by rel_path"



# =========================================================================
# TEST 3: AST Parser
# =========================================================================
def test_ast_parser_basic():
    from graphcoderag.ingestion.ast_parser import CodeParser, ASTNode
    parser = CodeParser()

    source = '''
def hello(name: str) -> str:
    """Greet someone."""
    return f"Hello, {name}"

class Animal:
    """An animal class."""
    def __init__(self, species: str):
        self.species = species

    def speak(self):
        pass
'''
    tree = parser.parse_source(source)
    nodes = parser.extract_functions_and_classes(tree, source)

    # Should find: hello (function), Animal (class), __init__ (method), speak (method)
    names = [n.name for n in nodes]
    assert "hello" in names, f"Should find 'hello' function, got {names}"
    assert "Animal" in names, f"Should find 'Animal' class, got {names}"
    assert "__init__" in names, f"Should find '__init__' method, got {names}"
    assert "speak" in names, f"Should find 'speak' method, got {names}"

    # Check that methods have parent_class set
    init_node = [n for n in nodes if n.name == "__init__"][0]
    assert init_node.parent_class == "Animal", f"Expected parent_class='Animal', got '{init_node.parent_class}'"

    # Check docstring extraction
    hello_node = [n for n in nodes if n.name == "hello"][0]
    assert hello_node.docstring is not None, "hello should have a docstring"
    assert "Greet" in hello_node.docstring, f"Docstring should contain 'Greet', got '{hello_node.docstring}'"

    # Check signature extraction
    assert hello_node.signature is not None, "hello should have a signature"
    assert "def hello" in hello_node.signature, f"Signature should contain 'def hello', got '{hello_node.signature}'"



def test_ast_parser_decorators():
    from graphcoderag.ingestion.ast_parser import CodeParser
    parser = CodeParser()

    source = '''
@staticmethod
def my_static():
    pass

@property
def name(self):
    return self._name
'''
    tree = parser.parse_source(source)
    nodes = parser.extract_functions_and_classes(tree, source)
    names = [n.name for n in nodes]
    assert "my_static" in names, f"Should find decorated 'my_static', got {names}"
    assert "name" in names, f"Should find decorated 'name', got {names}"

    static_node = [n for n in nodes if n.name == "my_static"][0]
    assert len(static_node.decorators) > 0, "my_static should have decorators"
    assert any("staticmethod" in d for d in static_node.decorators), f"Decorators: {static_node.decorators}"



def test_ast_parser_empty_file():
    from graphcoderag.ingestion.ast_parser import CodeParser
    parser = CodeParser()
    tree = parser.parse_source("")
    nodes = parser.extract_functions_and_classes(tree, "")
    assert nodes == [], f"Empty source should produce no nodes, got {len(nodes)}"



def test_ast_parser_broken_syntax():
    from graphcoderag.ingestion.ast_parser import CodeParser
    parser = CodeParser()
    # Tree-sitter should handle broken syntax gracefully
    source = "def broken(:\n    pass\n\ndef valid():\n    return 42\n"
    tree = parser.parse_source(source)
    nodes = parser.extract_functions_and_classes(tree, source)
    # Should still find at least the valid function
    names = [n.name for n in nodes]
    assert "valid" in names, f"Should find 'valid' even with broken syntax, got {names}"



# =========================================================================
# TEST 4: Code Chunker
# =========================================================================
def test_code_chunker():
    from graphcoderag.ingestion.ast_parser import CodeParser, ASTNode
    from graphcoderag.ingestion.code_chunker import CodeChunker, CodeChunk
    parser = CodeParser()
    chunker = CodeChunker()

    source = '''import os
import sys

X = 42

def foo():
    """Do foo."""
    return 1

class Bar:
    def method(self):
        pass
'''
    tree = parser.parse_source(source)
    ast_nodes = parser.extract_functions_and_classes(tree, source)
    chunks = chunker.chunk_file("test_file.py", ast_nodes, source)

    chunk_names = [c.name for c in chunks]
    chunk_types = [c.chunk_type for c in chunks]

    # Should have module_level, foo, Bar
    assert "module_level" in chunk_names, f"Should have module_level chunk, got {chunk_names}"
    assert "foo" in chunk_names, f"Should have foo chunk, got {chunk_names}"
    assert "Bar" in chunk_names, f"Should have Bar chunk, got {chunk_names}"

    assert "method" in chunk_names, f"Methods should be chunks of their own, got {chunk_names}"

    # Check chunk IDs are unique
    ids = [c.chunk_id for c in chunks]
    assert len(ids) == len(set(ids)), f"Chunk IDs should be unique, got duplicates"

    # Check to_embedding_text includes metadata
    foo_chunk = [c for c in chunks if c.name == "foo"][0]
    embed_text = foo_chunk.to_embedding_text()
    assert "# File: test_file.py" in embed_text, "Embedding text should include file path"
    assert "# Function: foo" in embed_text, "Embedding text should include function name"



def test_code_chunker_display_name():
    from graphcoderag.ingestion.code_chunker import CodeChunk
    chunk = CodeChunk(
        chunk_id="test", file_path="f.py", chunk_type="function",
        name="my_method", source_code="pass", start_line=1, end_line=1,
        docstring=None, signature=None, parent_class="MyClass",
    )
    assert chunk.display_name == "MyClass.my_method", f"Expected 'MyClass.my_method', got '{chunk.display_name}'"

    chunk2 = CodeChunk(
        chunk_id="test2", file_path="f.py", chunk_type="function",
        name="standalone", source_code="pass", start_line=1, end_line=1,
        docstring=None, signature=None, parent_class=None,
    )
    assert chunk2.display_name == "standalone", f"Expected 'standalone', got '{chunk2.display_name}'"



# =========================================================================
# TEST 5: References and links
# =========================================================================
def test_references_imports():
    from graphcoderag.ingestion.dependency_extractor import extract_references
    from graphcoderag.ingestion.ast_parser import CodeParser

    source = '''import os
import sys as system
from pathlib import Path
from typing import List, Dict
from . import utils
from ..config import VALUE as V
from .all import *
'''
    found = extract_references(CodeParser().parse_source(source), source, "test.py")
    assert {r.kind for r in found} == {"import"}
    assert [(r.line, r.module, r.name, r.alias) for r in found] == [
        (1, "os", "", ""), (2, "sys", "", "system"), (3, "pathlib", "Path", ""),
        (4, "typing", "List", ""), (4, "typing", "Dict", ""), (5, ".", "utils", ""),
        (6, "..config", "VALUE", "V"), (7, ".all", "*", "")]


def test_links_between_calls():
    found = linked({"test.py": '''
def alpha():
    beta()
    gamma(1, 2)

def beta():
    pass

def gamma(a, b):
    return alpha()
'''})
    assert found == {("test.py:alpha", "CALLS", "test.py:beta"),
                     ("test.py:alpha", "CALLS", "test.py:gamma"),
                     ("test.py:gamma", "CALLS", "test.py:alpha")}


def test_links_to_methods():
    found = linked({"test.py": '''
class MyClass:
    def method_a(self):
        pass

    def method_b(self):
        pass
'''})
    assert found == {("test.py:MyClass", "CONTAINS", "test.py:MyClass.method_a"),
                     ("test.py:MyClass", "CONTAINS", "test.py:MyClass.method_b")}


def test_links_to_base_classes():
    found = linked({"test.py": '''
class Base:
    pass

class Child(Base):
    pass

class Multi(Base, dict):
    pass
'''})
    assert found == {("test.py:Child", "INHERITS", "test.py:Base"),
                     ("test.py:Multi", "INHERITS", "test.py:Base"),
                     ("test.py:Multi", "INHERITS", "outside::dict")}


@needs_click
def test_full_pipeline_click():
    """Parse and link all of Click without errors."""
    from graphcoderag.ingestion.pipeline import parse_repository
    repo = parse_repository("data/repos/click")
    assert repo.failed == []
    assert {c.chunk_type for c in repo.chunks} == {"function", "class", "module"}
    assert {kind for _, _, kind, _ in repo.links} == {
        "IMPORTS", "CALLS", "CONTAINS", "INHERITS", "INSTANTIATES", "DECORATES", "REFERENCES"}
    assert repo.counts["linked"] > 500

    # Every link starts at a chunk, and ends at one unless it leaves the repo
    ids = {c.chunk_id for c in repo.chunks if not c.is_child}
    for src, dst, kind, _ in repo.links:
        assert src in ids
        assert dst in ids or dst.startswith("outside:") and kind in ("IMPORTS", "INHERITS")
