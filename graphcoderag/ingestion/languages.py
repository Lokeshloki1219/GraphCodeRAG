"""Languages -- what the scanner, parser and chunker need to know about each one."""
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

import tree_sitter_python


@dataclass(frozen=True)
class Language:
    name: str
    extensions: Tuple[str, ...]
    grammar: Callable
    function_nodes: Tuple[str, ...]
    class_nodes: Tuple[str, ...]
    test_files: Tuple[str, ...]  # file name patterns


LANGUAGES: Dict[str, Language] = {
    "python": Language(
        name="python",
        extensions=(".py",),
        grammar=tree_sitter_python.language,
        function_nodes=("function_definition", "async_function_definition"),
        class_nodes=("class_definition",),
        test_files=("test_*.py", "*_test.py"),
    ),
}


def language_of(path: str) -> Optional[Language]:
    """The language of a file, by its extension. None if it is not supported."""
    suffix = Path(path).suffix.lower()
    return next((lang for lang in LANGUAGES.values() if suffix in lang.extensions), None)
