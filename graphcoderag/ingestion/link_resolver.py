"""Link Resolver -- turns references between names into links between chunk ids."""
import builtins
import re
import sys
from collections import defaultdict
from typing import Dict, List, Optional, Tuple, Union

from graphcoderag.ingestion.code_chunker import CodeChunk
from graphcoderag.ingestion.dependency_extractor import DependencyEdge, Reference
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


# What a name leads to: a function or class, a whole file (its path), or nothing known
Target = Union[CodeChunk, str, None]


def _slashes(path: str) -> str:
    return path.replace("\\", "/")


def _joined(module: str, name: str) -> str:
    return module + name if module.endswith(".") else f"{module}.{name}"


class _Repo:
    """Follows names through functions, files, imports and base classes. Never guesses."""

    def __init__(self, files: List[str], chunks: List[CodeChunk], references: List[Reference]):
        self.files = dict.fromkeys(_slashes(f) for f in files)
        self.modules: Dict[str, CodeChunk] = {}           # file -> its module chunk
        self.chunks = defaultdict(list)                   # file -> functions and classes, by line
        for c in chunks:
            if c.chunk_type == "module":
                self.modules[_slashes(c.file_path)] = c
            elif not c.is_child:
                self.chunks[_slashes(c.file_path)].append(c)

        self.parent: Dict[str, Optional[CodeChunk]] = {}  # chunk id -> chunk directly around it
        self.inside = defaultdict(list)                   # chunk id -> chunks directly in it
        self.top = defaultdict(dict)                      # file -> name -> its last definition
        for file, found in self.chunks.items():
            found.sort(key=lambda c: c.start_line)
            around: List[CodeChunk] = []
            for c in found:
                while around and around[-1].end_line < c.start_line:
                    around.pop()
                self.parent[c.chunk_id] = around[-1] if around else None
                if around:
                    self.inside[around[-1].chunk_id].append(c)
                else:
                    self.top[file][c.name] = c
                around.append(c)

        self.by_module = defaultdict(list)                # "pkg.core" -> files
        for file in self.files:
            parts = file.rsplit(".", 1)[0].split("/")
            start = len(parts) - 1
            while start and "/".join(parts[:start]) + "/__init__.py" in self.files:
                start -= 1
            self.by_module[".".join(parts[start:]).removesuffix(".__init__")].append(file)

        self.imports = defaultdict(dict)                  # file -> local name -> (module, name)
        self.stars = defaultdict(list)                    # file -> modules imported with *
        self.base_names = defaultdict(list)               # class chunk id -> (name, line)
        self._bases: Dict[str, List[CodeChunk]] = {}
        for r in references:
            file = _slashes(r.file)
            if r.kind == "inherit":
                cls = self.class_at(file, r.line)
                if cls:
                    self.base_names[cls.chunk_id].append((r.name, r.line))
            elif r.kind == "import" and r.name == "*":
                self.stars[file].append(r.module)
            elif r.kind == "import":
                module = r.module if r.name or r.alias else r.module.split(".")[0]
                self.imports[file][r.alias or r.name or module] = (module, r.name)

    # ── Lines to chunks ──

    def around(self, file: str, line: int) -> List[CodeChunk]:
        """Functions and classes around a line, the innermost first."""
        return [c for c in reversed(self.chunks[file]) if c.start_line <= line <= c.end_line]

    def class_at(self, file: str, line: int) -> Optional[CodeChunk]:
        return next((c for c in self.around(file, line) if c.chunk_type == "class"), None)

    def source_at(self, file: str, line: int) -> Optional[CodeChunk]:
        """Where a call on this line starts: the outermost function, a class, or the module."""
        around = self.around(file, line)
        functions = [c for c in around if c.chunk_type == "function"]
        return functions[-1] if functions else around[0] if around else self.modules.get(file)

    # ── Modules to files ──

    def module_files(self, module: str, file: str) -> List[str]:
        """Files `module` can mean in `file`: none if it is outside, several if equally near."""
        if module.startswith("."):
            name = module.lstrip(".")
            folder = file.split("/")[:-(len(module) - len(name))]
            return self._file_or_package("/".join(folder + name.split(".") if name else folder))
        if module.split(".")[0] in sys.stdlib_module_names:
            return []
        found = self.by_module.get(module, [])
        if not found and "." in module:
            path = "/" + module.replace(".", "/")
            found = [f for f in self.files if f"/{f}".endswith((path + ".py", path + "/__init__.py"))]

        def shared_folders(other: str) -> int:
            count = 0
            for a, b in zip(other.split("/")[:-1], file.split("/")[:-1]):
                if a != b:
                    break
                count += 1
            return count
        nearest = max(map(shared_folders, found), default=0)
        return [f for f in found if shared_folders(f) == nearest]

    def _file_or_package(self, path: str) -> List[str]:
        options = (f"{path}/__init__.py".lstrip("/"), f"{path}.py")
        return [f for f in options if f in self.files][:1]

    def is_outside(self, file: str, module: str, name: str) -> bool:
        return not self.module_files(module, file) and not (
            name and self.module_files(_joined(module, name), file))

    # ── Names to targets ──

    def imported(self, file: str, module: str, name: str, seen=()) -> Target:
        """What `from module import name` gives, or `import module` without a name."""
        files = self.module_files(module, file)
        if name and not files:  # a folder without __init__.py
            files, name = self.module_files(_joined(module, name), file), ""
        if len(files) != 1:
            return None
        return self.in_module(files[0], name, seen) if name else files[0]

    def in_file(self, file: str, name: str, seen=()) -> Target:
        """A file-level name: defined there, imported there, or imported with a star."""
        if (file, name) in seen:
            return None
        seen = (*seen, (file, name))
        if name in self.top[file]:
            return self.top[file][name]
        if name in self.imports[file]:
            return self.imported(file, *self.imports[file][name], seen)
        for module in reversed(self.stars[file]):
            files = self.module_files(module, file)
            target = self.in_file(files[0], name, seen) if len(files) == 1 else None
            if target:
                return target
        return None

    def in_module(self, file: str, name: str, seen=()) -> Target:
        """`module.name`, where a package also holds the files in its folder."""
        target = self.in_file(file, name, seen)
        if target is None and file.endswith("__init__.py"):
            target = next(iter(self._file_or_package(file.removesuffix("__init__.py") + name)), None)
        return target

    def bases(self, cls: CodeChunk) -> List[CodeChunk]:
        if cls.chunk_id not in self._bases:
            self._bases[cls.chunk_id] = []  # stops a class whose base needs its own bases
            targets = [self.follow(_slashes(cls.file_path), name, line)
                       for name, line in self.base_names[cls.chunk_id]]
            self._bases[cls.chunk_id] = [t for t in targets if _is_class(t)]
        return self._bases[cls.chunk_id]

    def member(self, cls: CodeChunk, name: str, inherited_only: bool = False) -> Optional[CodeChunk]:
        """A method or inner class of `cls` or, depth first, of its bases."""
        seen, waiting = set(), [cls]
        while waiting:
            current = waiting.pop()
            if current.chunk_id in seen:
                continue
            seen.add(current.chunk_id)
            own = [c for c in self.inside[current.chunk_id] if c.name == name]
            if own and not (inherited_only and current is cls):
                return own[-1]
            waiting.extend(reversed(self.bases(current)))
        return None

    def follow(self, file: str, name: str, line: int) -> Target:
        """What a dotted name used on this line leads to."""
        around = self.around(file, line)
        cls = next((c for c in around if c.chunk_type == "class"), None)
        if name.startswith("super()."):
            return self.member(cls, name.removeprefix("super()."), inherited_only=True) if cls else None

        first, *rest = name.split(".")
        if cls and first == "cls" or cls and first == "self" and rest:
            target = cls
        else:
            local = [c for outer in around if outer.chunk_type == "function"
                     for c in reversed(self.inside[outer.chunk_id]) if c.name == first]
            target = local[0] if local else self.in_file(file, first)
        for part in rest:
            if isinstance(target, str):
                target = self.in_module(target, part)
            else:
                target = self.member(target, part) if _is_class(target) else None
        return target


def _is_class(target: Target) -> bool:
    return isinstance(target, CodeChunk) and target.chunk_type == "class"


def resolve_links(
    files: List[str], chunks: List[CodeChunk], references: List[Reference]
) -> Tuple[List[Link], Dict[str, int]]:
    """Links between chunk ids, and how many calls were linked, outside the repo or unresolved."""
    repo = _Repo(files, chunks, references)
    links: Dict[Tuple[str, str, str], int] = {}
    counts = {"linked": 0, "outside": 0, "unresolved": 0}
    counted = set()

    def add(source: CodeChunk, target_id: str, kind: str, line: int):
        if source.chunk_id != target_id:
            links.setdefault((source.chunk_id, target_id, kind), line)

    for found in repo.chunks.values():
        for c in found:
            if c.chunk_type == "function" and _is_class(repo.parent[c.chunk_id]):
                add(repo.parent[c.chunk_id], c.chunk_id, "CONTAINS", c.start_line)

    for r in references:
        file = _slashes(r.file)

        if r.kind == "import":
            source, name = repo.modules.get(file), "" if r.name == "*" else r.name
            if source is None:
                continue
            if repo.is_outside(file, r.module, name):
                add(source, f"outside:{r.module}:{r.name or r.module}", "IMPORTS", r.line)
                continue
            # A name that is no function or class is a constant in that file's module code
            target = repo.imported(file, r.module, name) or repo.imported(file, r.module, "")
            if isinstance(target, str):
                target = repo.modules.get(target)
            if target:
                add(source, target.chunk_id, "IMPORTS", r.line)

        elif r.kind == "inherit":
            source = repo.class_at(file, r.line)
            if source:
                target = repo.follow(file, r.name, r.line)
                target_id = target.chunk_id if _is_class(target) else f"outside::{r.name}"
                add(source, target_id, "INHERITS", r.line)

        else:
            source = repo.source_at(file, r.line)
            if source is None or (source.chunk_id, r.name) in counted:
                continue
            counted.add((source.chunk_id, r.name))
            plain = re.fullmatch(r"super\(\)\.\w+|\w+(\.\w+)*", r.name)
            target = repo.follow(file, r.name, r.line) if plain else None
            if isinstance(target, CodeChunk):
                counts["linked"] += 1
                add(source, target.chunk_id, "CALLS", r.line)
            elif plain and _is_outside_call(repo, file, r.name):
                counts["outside"] += 1
            else:
                counts["unresolved"] += 1
    return [(src, dst, kind, line) for (src, dst, kind), line in links.items()], counts


def _is_outside_call(repo: _Repo, file: str, name: str) -> bool:
    first = name.split(".")[0]
    if first in repo.imports[file]:
        return repo.is_outside(file, *repo.imports[file][first])
    return first == name and hasattr(builtins, name)
