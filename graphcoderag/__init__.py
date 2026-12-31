"""GraphCodeRAG — AST-Aware GraphRAG Developer Assistant."""
import os

# Windows looks for programs in the current folder first: a repo could bring its own git.exe
os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"

__version__ = "0.1.0"
