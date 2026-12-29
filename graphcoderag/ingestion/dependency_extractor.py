"""
Dependency Extractor -- Lists the names a Python file uses: calls, imports and base classes.

It looks at one file at a time and does not know what a name leads to. link_resolver.py
turns these references into the links of the code graph.

Usage:
    from graphcoderag.ingestion.dependency_extractor import extract_references
    references = extract_references(tree, source_code, file_path)
"""
from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class Reference:
    """A name used in a file, before it is known what it leads to."""
    kind: str          # "call" (also a decorator), "import" or "inherit"
    file: str
    line: int
    name: str          # call: "helper", "self.save", "super().save"; import: the name, "*" or ""
    module: str = ""   # import only, with its dots: "..core"
    alias: str = ""    # import: its "as" name; inherit: the class that has this base


def extract_references(tree, source_code: str, file: str) -> List[Reference]:
    """Every call, import and base class in the file, in the order of the source."""
    source = source_code.encode("utf-8")

    def text(node) -> str:
        return source[node.start_byte:node.end_byte].decode("utf-8") if node else ""

    found: List[Reference] = []
    waiting = [tree.root_node]
    while waiting:
        node = waiting.pop()
        waiting.extend(reversed(node.children))
        line = node.start_point[0] + 1

        if node.type == "call":
            found.append(Reference("call", file, line, text(node.child_by_field_name("function"))))

        elif node.type == "decorator":  # @deco; @deco() holds a call
            if node.named_children[0].type in ("identifier", "attribute"):
                found.append(Reference("call", file, line, text(node.named_children[0])))

        elif node.type == "class_definition":
            bases = node.child_by_field_name("superclasses")
            for base in bases.named_children if bases else []:
                if base.type == "subscript":  # Base[int]
                    base = base.child_by_field_name("value")
                if base.type in ("identifier", "attribute"):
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
    return found
