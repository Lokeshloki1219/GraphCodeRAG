"""Pipeline -- turns a folder into files, chunks and links. Stores nothing."""
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from graphcoderag.ingestion.ast_parser import CodeParser
from graphcoderag.ingestion.code_chunker import CodeChunk, CodeChunker
from graphcoderag.ingestion.dependency_extractor import extract_references
from graphcoderag.ingestion.file_scanner import FileInfo, scan_repository
from graphcoderag.ingestion.languages import language_of
from graphcoderag.ingestion.link_resolver import resolve_links
from graphcoderag.storage.graph_store import Link


@dataclass
class ParsedRepo:
    files: List[FileInfo]
    chunks: List[CodeChunk] = field(default_factory=list)
    links: List[Link] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    failed: List[Tuple[str, str]] = field(default_factory=list)  # rel_path, error text
    past_note: str = ""  # why search will not use past changes, set by run_ingestion


def parse_repository(repo_path: str) -> ParsedRepo:
    """Parse every file, then link across all of them. A failing file is skipped and listed."""
    repo = ParsedRepo(scan_repository(repo_path))
    parser, chunker = CodeParser(), CodeChunker()
    references = []
    for file in repo.files:
        try:
            language = language_of(file.rel_path).name
            tree, source = parser.parse_file(file.abs_path, language)
            nodes = parser.extract_functions_and_classes(tree, source, language)
            chunks = chunker.chunk_file(file.rel_path, nodes, source, language)
            found = extract_references(tree, source, file.rel_path)
        except Exception as e:
            repo.failed.append((file.rel_path, str(e)))
            continue
        repo.chunks += chunks
        references += found
    repo.links, repo.counts = resolve_links(
        [f.rel_path for f in repo.files], repo.chunks, references)
    return repo
