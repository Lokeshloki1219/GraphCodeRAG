"""Link Resolver -- turns references between names into links between chunk ids."""
import builtins
import re
import sys
from collections import defaultdict
from typing import Dict, List, Optional, Set, Tuple, Union

from graphcoderag.ingestion.code_chunker import CodeChunk
from graphcoderag.ingestion.dependency_extractor import Reference
from graphcoderag.storage.graph_store import Link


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

        # file, or chunk id of the function that holds the import -> local name -> (module, name)
        self.imports = defaultdict(dict)
        self.stars = defaultdict(list)                    # file -> modules imported with *
        self.base_names = defaultdict(list)               # class chunk id -> (name, line)
        self._bases: Dict[str, List[CodeChunk]] = {}
        for r in references:
            file = _slashes(r.file)
            if r.kind == "inherit":
                cls = self.class_at(file, r.line, r.alias)
                if cls:
                    self.base_names[cls.chunk_id].append((r.name, r.line))
            elif r.kind == "import" and r.name == "*":
                self.stars[file].append(r.module)
            elif r.kind == "import":
                module = r.module if r.name or r.alias else r.module.split(".")[0]
                around = self.around(file, r.line)
                scope = around[0].chunk_id if around and around[0].chunk_type == "function" else file
                self.imports[scope][r.alias or r.name or module] = (module, r.name)

    # ── Lines to chunks ──

    def around(self, file: str, line: int) -> List[CodeChunk]:
        """Functions and classes around a line, the innermost first."""
        return [c for c in reversed(self.chunks[file]) if c.start_line <= line <= c.end_line]

    def class_at(self, file: str, line: int, name: str) -> Optional[CodeChunk]:
        """The class `name` defined on this line. A class inside an `if` has no chunk."""
        found = next((c for c in self.around(file, line) if c.chunk_type == "class"), None)
        return found if found and found.name == name else None

    def own_class(self, around: List[CodeChunk], name: str) -> Optional[CodeChunk]:
        """The class that `self` or `cls` stands for: the first argument of the method around."""
        for c in around:
            if c.chunk_type == "class":  # in a method without a chunk of its own, as under an `if`
                return c if name == "self" else None
            if re.search(rf"^\s*{name}\s*(:[^=\n]+)?=[^=]|\bas {name}\s*($|[:,)])|\bfor {name} in\b",
                         c.source_code, re.M):
                return None  # the name is given another value
            signature = re.sub(r"#.*", "", c.signature or "")
            if re.search(rf"[(,*]\s*{name}\s*[,:=)]", signature):
                is_first = re.search(rf"\(\s*{name}\b", signature)
                return self.parent[c.chunk_id] if is_first and _is_class(self.parent[c.chunk_id]) else None
        return None

    def import_of(self, file: str, name: str, line: int) -> Optional[Tuple[str, str]]:
        """The (module, name) behind an imported name, in the functions around the line or the file."""
        for scope in (*(c.chunk_id for c in self.around(file, line)), file):
            if name in self.imports.get(scope, ()):
                return self.imports[scope][name]
        return None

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
        found = [f for f in self.by_module.get(module, []) if self._can_import(file, f)]
        if not found and "." in module:
            path = "/" + module.replace(".", "/")
            for end in (path + ".py", path + "/__init__.py"):
                # Inside a package the full name is needed: django.views is not sdk/django/views.py
                found += [f for f in self.files if f"/{f}".endswith(end)
                          and not self._is_package(f"/{f}"[1:-len(end)])]

        def shared_folders(other: str) -> int:
            count = 0
            for a, b in zip(other.split("/")[:-1], file.split("/")[:-1]):
                if a != b:
                    break
                count += 1
            return count
        nearest = max(map(shared_folders, found), default=0)
        return [f for f in found if shared_folders(f) == nearest]

    def _is_package(self, folder: str) -> bool:
        return f"{folder}/__init__.py" in self.files

    def _can_import(self, file: str, target: str) -> bool:
        """False for package code and a single file elsewhere: `import redis` is not examples/redis.py."""
        folder = target.rpartition("/")[0]
        return (not self._is_package(file.rpartition("/")[0]) or self._is_package(folder)
                or not folder or folder.split("/")[-1] == "src" or file.startswith(folder + "/"))

    def _file_or_package(self, path: str) -> List[str]:
        options = (f"{path}/__init__.py".lstrip("/"), f"{path}.py")
        return [f for f in options if f in self.files][:1]

    def is_outside(self, file: str, module: str, name: str) -> bool:
        return not self.module_files(module, file) and not (
            name and self.module_files(_joined(module, name), file))

    # ── Names to targets ──

    def imported(self, file: str, module: str, name: str, seen: Optional[Set] = None) -> Target:
        """What `from module import name` gives, or `import module` without a name."""
        files = self.module_files(module, file)
        if name and not files:  # a folder without __init__.py
            files, name = self.module_files(_joined(module, name), file), ""
        if len(files) != 1:
            return None
        return self.in_module(files[0], name, seen) if name else files[0]

    def in_file(self, file: str, name: str, seen: Optional[Set] = None) -> Target:
        """A file-level name: defined there, imported there, or imported with a star."""
        seen = set() if seen is None else seen  # shared by the whole lookup: each file is asked once
        if (file, name) in seen:
            return None
        seen.add((file, name))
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

    def in_module(self, file: str, name: str, seen: Optional[Set] = None) -> Target:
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
        for outer in around:
            if outer.chunk_type != "function":
                continue
            inner = [c for c in self.inside[outer.chunk_id] if c.name == first]
            if inner:
                target = inner[-1]
                break
            if first in self.imports.get(outer.chunk_id, ()):
                target = self.imported(file, *self.imports[outer.chunk_id][first])
                break
        else:
            target = self.own_class(around, first) if first in ("self", "cls") else self.in_file(file, first)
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
            source = repo.class_at(file, r.line, r.alias)
            if source:
                target = repo.follow(file, r.name, r.line)
                target_id = target.chunk_id if _is_class(target) else f"outside::{r.name}"
                add(source, target_id, "INHERITS", r.line)

        else:
            source = repo.source_at(file, r.line)
            if source is None or (source.chunk_id, r.kind, r.name) in counted:
                continue
            counted.add((source.chunk_id, r.kind, r.name))
            if r.kind == "use":
                target, name = repo.follow(file, r.name, r.line), r.name
                while target is None and name.rpartition(".")[0] not in ("", "self", "cls"):
                    name = name.rpartition(".")[0]  # Color.RED uses Color
                    target = repo.follow(file, name, r.line)
                if isinstance(target, CodeChunk):
                    add(source, target.chunk_id, "REFERENCES", r.line)
                continue
            plain = re.fullmatch(r"super\(\)\.\w+|\w+(\.\w+)*", r.name)
            target = repo.follow(file, r.name, r.line) if plain else None
            if isinstance(target, CodeChunk):
                counts["linked"] += 1
                kind = "INSTANTIATES" if _is_class(target) else "CALLS"
                add(source, target.chunk_id, "DECORATES" if r.kind == "decorate" else kind, r.line)
                constructor = repo.member(target, "__init__") if _is_class(target) else None
                if constructor:
                    add(source, constructor.chunk_id, "CALLS", r.line)
            elif plain and _is_outside_call(repo, file, r.name, r.line):
                counts["outside"] += 1
            else:
                counts["unresolved"] += 1
    return [(src, dst, kind, line) for (src, dst, kind), line in links.items()], counts


def _is_outside_call(repo: _Repo, file: str, name: str, line: int) -> bool:
    first = name.split(".")[0]
    imported = repo.import_of(file, first, line)
    if imported:
        return repo.is_outside(file, *imported)
    return first == name and hasattr(builtins, name)
