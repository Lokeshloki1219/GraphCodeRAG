"""
Clue Store -- one SQLite file per repository, with the words of its code and of its past changes.

SQLite's own word search (FTS5) ranks both. The pieces are the parent chunks: whole functions,
classes and module code.

Usage:
    from graphcoderag.storage.clue_store import ClueStore, write_clues
    write_clues(folder, chunks, commits)
    with ClueStore(folder) as clues:
        clues.code("how are arguments parsed?")   # chunk_id -> points
        clues.past("how are arguments parsed?")   # file -> points
"""
import contextlib
import hashlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Tuple

Commit = Tuple[str, List[str]]  # message, and the Python files it changed, with /

FEWEST_COMMITS = 20  # with no more than this, past changes are left out
BEST_COMMITS = 50    # that a question can use
MOST_FILES = 10      # a commit that changed more says little about each of them

_WORDS = "fts5(words, content='', tokenize=\"unicode61 remove_diacritics 0 tokenchars '_'\")"
SCHEMA = f"""
    CREATE TABLE load (fingerprint TEXT);
    CREATE TABLE piece (id INTEGER PRIMARY KEY, chunk_id TEXT, file TEXT);
    CREATE TABLE changed (past INTEGER, file TEXT, share REAL, PRIMARY KEY (past, file)) WITHOUT ROWID;
    CREATE VIRTUAL TABLE code USING {_WORDS};
    CREATE VIRTUAL TABLE past USING {_WORDS};
"""


class CluesNotLoaded(RuntimeError):
    def __init__(self):
        super().__init__("The word index of this repository is missing, damaged or from another load. "
                         "If it is being loaded right now, wait. If not: Load it again.")


class CluesInUse(RuntimeError):
    def __init__(self):
        super().__init__("Another program is using the word index of this repository, for example to search. "
                         "Try again when it is done.")


@contextlib.contextmanager
def _changing_files():
    try:
        yield
    except PermissionError as error:  # Windows does not change a file that is open
        raise CluesInUse() from error


def split_words(text: str) -> List[str]:
    """Every name in lower case, and its parts: getUserName is getusername, get, user and name."""
    # shortcut: only a-z, words of other alphabets are not found. Changing it needs a new load of every repo
    words = []
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text):
        parts = [part.lower() for part in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", word)]
        words += [word.lower()] + (parts if len(parts) > 1 else [])
    return [word for word in words if len(word) > 1]


def _any_word(question: str) -> str:
    """The question for FTS5: pieces with at least one of its words, without common English ones."""
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS  # here, because it is slow to import
    words = dict.fromkeys(word for word in split_words(question) if word not in ENGLISH_STOP_WORDS)
    return " OR ".join(f'"{word}"' for word in words)


def fingerprint(code: Dict[str, str]) -> str:
    """Equal for loads of the same code. *code* holds the text of every piece by chunk_id."""
    digest = hashlib.sha256()
    for item in sorted(code.items()):
        digest.update(repr(item).encode())
    return digest.hexdigest()


def clear_clues(folder) -> None:
    """Delete the file, so that a load that stops halfway never leaves an older one behind."""
    with _changing_files():
        (Path(folder) / "clues.sqlite").unlink(missing_ok=True)


def write_clues(folder, chunks: list, commits: List[Commit] = ()) -> None:
    """Store the words of these chunks and commits, newest commit first."""
    path = Path(folder) / "clues.sqlite"
    unfinished = path.with_name("clues.sqlite.tmp")
    with _changing_files():
        unfinished.unlink(missing_ok=True)
    if len(commits) <= FEWEST_COMMITS:
        commits = ()
    db = sqlite3.connect(unfinished)
    try:
        db.executescript(SCHEMA)
        pieces = [(chunk, chunk.file_path.replace("\\", "/")) for chunk in chunks if not chunk.is_child]
        # Reversed, so that of equal ids the first one stays, as in the vector store
        db.execute("INSERT INTO load VALUES (?)",
                   [fingerprint({chunk.chunk_id: chunk.source_code for chunk, _ in reversed(pieces)})])
        db.executemany("INSERT INTO piece VALUES (?,?,?)",
                       ((n, chunk.chunk_id, file) for n, (chunk, file) in enumerate(pieces, 1)))
        texts = (f"{file} {chunk.parent_class or ''} {chunk.name}\n{chunk.source_code}" for chunk, file in pieces)
        for table, rows in (("code", texts), ("past", (message for message, _ in commits))):
            db.executemany(f"INSERT INTO {table}(rowid, words) VALUES (?,?)",
                           ((n, " ".join(split_words(text))) for n, text in enumerate(rows, 1)))
        db.executemany("INSERT INTO changed VALUES (?,?,?)",
                       ((n, file, 1 / len(files)) for n, (_, files) in enumerate(commits, 1)
                        if len(files) <= MOST_FILES for file in files))
        db.commit()
    finally:
        db.close()
    with _changing_files():
        os.replace(unfinished, path)


class ClueStore:
    """The clues of one repository, in <folder>/clues.sqlite, for reading."""

    def __init__(self, folder):
        path = Path(folder).resolve() / "clues.sqlite"
        if not path.is_file():
            raise CluesNotLoaded()
        self._db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            has_past, self.fingerprint, *_ = self._rows("""
                SELECT EXISTS (SELECT * FROM changed), (SELECT fingerprint FROM load), EXISTS (SELECT * FROM piece),
                       EXISTS (SELECT rowid FROM code), EXISTS (SELECT rowid FROM past)""", ())[0]
            self.has_past = bool(has_past)
        except sqlite3.OperationalError as error:  # a table is missing
            self.close()
            raise CluesNotLoaded() from error

    def _rows(self, sql: str, values) -> list:
        try:
            return self._db.execute(sql, values).fetchall()
        except sqlite3.DatabaseError as error:
            if type(error) is sqlite3.DatabaseError:  # damaged file; mistakes in the SQL are subclasses
                self.close()
                raise CluesNotLoaded() from error
            raise

    def code(self, question: str) -> Dict[str, float]:
        """Points of every piece that has a word of the question, by chunk_id."""
        words = _any_word(question)
        return dict(self._rows("SELECT chunk_id, -bm25(code) FROM code JOIN piece ON piece.id = code.rowid "
                               "WHERE code MATCH ?", [words])) if words else {}

    def past(self, question: str) -> Dict[str, float]:
        """Points of the loaded files that the best fitting commits changed."""
        words = _any_word(question)
        return dict(self._rows(f"""
            WITH best AS (SELECT rowid AS id, -bm25(past) AS points FROM past WHERE past MATCH ?
                          ORDER BY bm25(past), rowid LIMIT {BEST_COMMITS})
            SELECT file, sum(points * share) FROM best JOIN changed ON changed.past = best.id
            WHERE file IN (SELECT file FROM piece) GROUP BY file""", [words])) if words else {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        self._db.close()
