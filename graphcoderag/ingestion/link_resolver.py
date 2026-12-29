"""Link Resolver -- turns references between names into links between chunk ids."""
from collections import defaultdict
from typing import List

from graphcoderag.ingestion.dependency_extractor import DependencyEdge
from graphcoderag.storage.graph_store import Link


def link_by_name(chunks, edges: List[DependencyEdge]) -> List[Link]:
    """The rules of the first version: calls inside one file, the rest by name in any file."""
    in_file, anywhere, module = defaultdict(list), defaultdict(list), {}
    for c in chunks:
        if c.is_child:
            continue
        in_file[c.file_path, c.display_name].append(c)
        anywhere[c.display_name].append(c)
        if c.chunk_type == "module":
            module[c.file_path] = c

    links = {}
    unlinked_bases = []

    def add(sources, targets, edge):
        for a in sources:
            for b in targets:
                if a is not b:
                    links.setdefault((a.chunk_id, b.chunk_id, edge.edge_type), edge.line_number)

    def add_outside(sources, edge):
        for a in sources:
            links.setdefault((a.chunk_id, f"outside:{edge.target_module}:{edge.target_name}",
                              edge.edge_type), edge.line_number)

    for e in edges:
        sources = in_file[e.source_file, e.source_name]
        if e.edge_type == "CALLS":
            add(sources, in_file[e.source_file, e.target_name], e)
        elif e.edge_type == "CONTAINS":
            add([a for a in sources if a.chunk_type == "class"],
                [b for b in in_file[e.source_file, e.target_name] if b.chunk_type == "function"], e)
        elif e.edge_type == "IMPORTS":
            sources = [module[e.source_file]] if e.source_file in module else []
            if anywhere[e.target_name]:
                add(sources, anywhere[e.target_name], e)
            else:
                add_outside(sources, e)
        elif e.edge_type == "INHERITS":
            add(sources, anywhere[e.target_name], e)
            unlinked_bases.append((sources, e))

    # A class keeps its outside bases only when none of its bases is in the repo
    linked = {src for src, _, kind in links if kind == "INHERITS"}
    for sources, e in unlinked_bases:
        add_outside([a for a in sources if a.chunk_id not in linked], e)
    return [(src, dst, kind, line) for (src, dst, kind), line in links.items()]
