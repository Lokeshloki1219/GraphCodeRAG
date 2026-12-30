"""
Dependency Extractor -- Lists the names a Python file uses: calls, decorators, imports, base
classes, and names used without a call, such as type hints or a function passed along.

It looks at one file at a time and does not know what a name leads to. link_resolver.py
turns these references into the links of the code graph.

Usage:
    from graphcoderag.ingestion.dependency_extractor import extract_references
    references = extract_references(tree, source_code, file_path)
"""
import re
from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class Reference:
    """A name used in a file, before it is known what it leads to."""
    kind: str          # "call", "decorate", "use", "import" or "inherit"
    file: str
    line: int
    name: str          # call: "helper", "self.save", "super().save"; import: the name, "*" or ""
    module: str = ""   # import only, with its dots: "..core"
    alias: str = ""    # import: its "as" name; inherit: the class that has this base


# Node type -> the field that gives a value to a name
BINDS = {
    "assignment": "left", "augmented_assignment": "left", "for_statement": "left", "for_in_clause": "left",
    "named_expression": "name", "as_pattern": "alias", "default_parameter": "name",
    "typed_default_parameter": "name",
}
PATTERNS = ("pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern",
            "dictionary_splat_pattern", "as_pattern_target")
# Names given a value inside one of these are not the file's names of the same spelling
SCOPES = ("function_definition", "lambda", "list_comprehension", "set_comprehension",
          "dictionary_comprehension", "generator_expression")

# Types that take plain text -> the first argument that can be text: Annotated[str, "the name"]
PLAIN_ARGUMENTS = {"Literal": 0, "Annotated": 1}


def _bound(node) -> list:
    """The identifiers that this node itself gives a value: assignment targets and parameters."""
    if node.type in BINDS:
        patterns = [node.child_by_field_name(BINDS[node.type])]
    else:
        patterns = list(node.named_children) if node.type in ("parameters", "lambda_parameters") else []
    found = []
    while patterns:
        pattern = patterns.pop()
        if pattern is None:
            continue
        if pattern.type == "identifier":
            found.append(pattern)
        elif pattern.type == "typed_parameter":
            patterns.append(pattern.named_children[0])
        elif pattern.type in PATTERNS:
            patterns.extend(pattern.named_children)
    return found


def _is_dotted(node) -> bool:
    """a or a.b.c, but not a().b"""
    while node.type == "attribute":
        node = node.child_by_field_name("object")
    return node.type == "identifier"


def extract_references(tree, source_code: str, file: str) -> List[Reference]:
    """Every name the file uses that may lead to a definition, in the order of the source."""
    source = source_code.encode("utf-8")

    def text(node) -> str:
        return source[node.start_byte:node.end_byte].decode("utf-8") if node else ""

    def local_names(scope) -> frozenset:
        names, waiting = set(), list(scope.children)
        while waiting:
            node = waiting.pop()
            names.update(map(text, _bound(node)))
            if node.type not in ("function_definition", "class_definition"):
                waiting.extend(node.children)
        return frozenset(names)

    found: List[Reference] = []

    def use(name: str, line: int, local: frozenset):
        first = name.split(".")[0]
        if name not in ("self", "cls") and (first not in local or first in ("self", "cls")):
            found.append(Reference("use", file, line, name))

    skipped = set()  # ids of nodes that name something instead of using it
    hints = set()  # ids of nodes in type hints already searched for quoted names
    waiting = [(tree.root_node, "", frozenset())]
    while waiting:
        node, role, local = waiting.pop()  # role: "call" or "decorate" for the name that is called
        line = node.start_point[0] + 1
        if node.id in skipped:
            continue

        if role == "call" or role and node.type != "call":
            found.append(Reference(role, file, line, text(node)))
            if _is_dotted(node):
                if node.type == "attribute":  # Color.parse() also uses Color
                    use(text(node.child_by_field_name("object")), line, local)
                continue
        elif node.type in ("identifier", "attribute") and _is_dotted(node):
            use(text(node), line, local)
            continue

        elif node.type == "type" and node.id not in hints:
            parts, plain = [node], set()  # plain: ids of nodes whose strings are not type hints
            while parts:  # quoted type hints
                part = parts.pop()
                parts.extend(part.children)
                hints.add(part.id)
                if part.type in ("generic_type", "subscript"):
                    first = PLAIN_ARGUMENTS.get(text(part).partition("[")[0].split(".")[-1].strip())
                    arguments = [a for n in part.named_children[1:]
                                 for a in (n.named_children if n.type == "type_parameter" else [n])]
                    plain.update(a.id for a in arguments[first:] if first is not None)
                if part.type == "call" or part.id in plain:
                    plain.update(child.id for child in part.children)
                elif part.type == "string_content":
                    quoted = re.sub(r"(['\"]).*?\1", "", text(part))  # "Literal['a']"
                    for name in re.findall(r"[^\W\d][\w.]*", quoted):
                        use(name, line, local)

        elif node.type == "class_definition":
            bases = node.child_by_field_name("superclasses")
            for base in bases.named_children if bases else []:
                if base.type == "subscript":  # Base[int]
                    base = base.child_by_field_name("value")
                if base.type in ("identifier", "attribute"):
                    skipped.add(base.id)
                    found.append(Reference(
                        "inherit", file, line, text(base), alias=text(node.child_by_field_name("name"))))

        elif node.type in ("import_statement", "import_from_statement"):
            module = text(node.child_by_field_name("module_name")).replace(" ", "")
            if any(child.type == "wildcard_import" for child in node.children):
                found.append(Reference("import", file, line, "*", module))
            for item in node.children_by_field_name("name"):
                alias = item.child_by_field_name("alias")
                name = text(item.child_by_field_name("name") if alias else item)
                if module:
                    found.append(Reference("import", file, line, name, module, text(alias)))
                else:  # import a.b
                    found.append(Reference("import", file, line, "", name, text(alias)))
            continue

        skipped.update(n.id for n in _bound(node))
        if node.type in ("function_definition", "class_definition", "keyword_argument"):
            skipped.add(node.child_by_field_name("name").id)
        elif node.type == "attribute":  # a().b
            skipped.add(node.child_by_field_name("attribute").id)
        if node.type in SCOPES:
            local = local | local_names(node)
        called = node.child_by_field_name("function") if node.type == "call" else None
        for child in reversed(node.children):
            child_role = ""
            if called and child.id == called.id:
                child_role = role or "call"
            elif node.type == "decorator" and child.type in ("call", "identifier", "attribute"):
                child_role = "decorate"
            waiting.append((child, child_role, local))
    return found
