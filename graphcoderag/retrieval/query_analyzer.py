"""
Query Analyzer — Lightweight entity extraction from natural language queries.

Parses a user query to identify mentioned code entities (class names, file
names, function names) by matching against the set of entities known to the
FAISS metadata index.  This is intentionally simple string matching — the
universe of possible entities is bounded by what was ingested, so NLP is
unnecessary.

Usage:
    from graphcoderag.retrieval.query_analyzer import QueryAnalyzer
    analyzer = QueryAnalyzer()
    entities = analyzer.extract_entities(
        "How does the Command class parse arguments?",
        known_classes={"Command", "Group"},
        known_files={"core.py", "cli.py"},
        known_functions={"parse_args", "invoke"},
    )
    # entities.classes == ["Command"]
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Set


@dataclass
class QueryEntities:
    """Entities extracted from a natural language query."""
    classes: List[str] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    functions: List[str] = field(default_factory=list)
    raw_query: str = ""

    @property
    def has_entities(self) -> bool:
        """True if any entities were extracted."""
        return bool(self.classes or self.files or self.functions)


# Matches tokens like identifiers, file names (foo.py), dotted paths (Cls.method)
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


class QueryAnalyzer:
    """Extracts code entity mentions from a user query.

    The extraction is purely string-matching against known entities
    pulled from the FAISS metadata indexes.  It never calls an LLM.
    """

    @staticmethod
    def _group_by_lower(names: Set[str], key=lambda name: name) -> Dict[str, List[str]]:
        """Map each lower-cased key to every name that has it, in a fixed order."""
        groups: Dict[str, List[str]] = {}
        for name in sorted(n for n in names if n):
            groups.setdefault(key(name).lower(), []).append(name)
        return groups

    def extract_entities(
        self,
        query: str,
        known_classes: Set[str],
        known_files: Set[str],
        known_functions: Set[str],
    ) -> QueryEntities:
        """
        Identify class names, file names, and function names in *query*.

        Args:
            query: Raw natural language question.
            known_classes: Set of class names present in the FAISS index.
            known_files: Set of file paths (basenames OK) in the FAISS index.
            known_functions: Set of function/method names in the FAISS index.

        Returns:
            QueryEntities with de-duplicated lists.
        """
        entities = QueryEntities(raw_query=query)

        # Build case-insensitive lookup maps  (lower -> all originals)
        cls_map = self._group_by_lower(known_classes)
        file_map = self._group_by_lower(known_files)
        # Also index basenames so "core.py" matches "src/core.py"
        file_basename_map = self._group_by_lower(
            known_files, key=lambda f: f.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
        func_map = self._group_by_lower(known_functions)

        tokens = _TOKEN_RE.findall(query)

        seen_cls: set = set()
        seen_files: set = set()
        seen_funcs: set = set()

        for token in tokens:
            low = token.lower()

            # --- Handle dotted tokens like "Command.parse_args" ---
            if "." in token:
                parts = token.split(".")
                for part in parts:
                    p_low = part.lower()
                    if p_low in cls_map and p_low not in seen_cls:
                        entities.classes.extend(cls_map[p_low])
                        seen_cls.add(p_low)
                    if p_low in func_map and p_low not in seen_funcs:
                        entities.functions.extend(func_map[p_low])
                        seen_funcs.add(p_low)
                # Also check the full dotted name as a file (e.g., "config.py")
                if low in file_map and low not in seen_files:
                    entities.files.extend(file_map[low])
                    seen_files.add(low)
                elif low in file_basename_map and low not in seen_files:
                    entities.files.extend(file_basename_map[low])
                    seen_files.add(low)
                continue

            # --- Plain token matching ---
            # Check file (with or without .py suffix)
            if low in file_map and low not in seen_files:
                entities.files.extend(file_map[low])
                seen_files.add(low)
            elif low in file_basename_map and low not in seen_files:
                entities.files.extend(file_basename_map[low])
                seen_files.add(low)
            elif (low + ".py") in file_basename_map and low not in seen_files:
                entities.files.extend(file_basename_map[low + ".py"])
                seen_files.add(low)

            # Check class (case-insensitive)
            if low in cls_map and low not in seen_cls:
                entities.classes.extend(cls_map[low])
                seen_cls.add(low)

            # Check function
            if low in func_map and low not in seen_funcs:
                entities.functions.extend(func_map[low])
                seen_funcs.add(low)

        return entities
