"""
Graph Store -- one SQLite file per repository, holding its code graph.

Nodes are the parent chunks (functions, classes, module code). Links join two
chunk ids and have a kind. A link to an outside package points to
"outside:<module>:<name>", which has no node row, so it is never a result.

Usage:
    from graphcoderag.storage.graph_store import GraphStore
    with GraphStore(folder, create=True) as store:
        store.replace(chunks, links, counts)
    with GraphStore(folder) as store:
        store.callers([chunk_id])
"""
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

Link = Tuple[str, str, str, int]  # source id, target id, kind, line
USES = ("CALLS", "INSTANTIATES", "DECORATES", "REFERENCES")  # the closest use first
LINK_KINDS = (*USES, "IMPORTS", "CONTAINS", "INHERITS")

FORMAT = 2  # 0 is a new or cleared graph; 1 had no INSTANTIATES, DECORATES and REFERENCES
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS node (
         chunk_id TEXT PRIMARY KEY, name TEXT, file_path TEXT, chunk_type TEXT,
         language TEXT, parent_class TEXT, start_line INTEGER, end_line INTEGER, docstring TEXT)""",
    """CREATE TABLE IF NOT EXISTS link (
         src TEXT, dst TEXT, kind TEXT, line INTEGER,
         PRIMARY KEY (src, dst, kind)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS link_dst ON link(dst, kind)",
    "CREATE TABLE IF NOT EXISTS info (key TEXT PRIMARY KEY, value INTEGER)",
)
_PATH = "replace({}.file_path, '\\', '/')"  # paths are saved the way Windows writes them


class GraphNotLoaded(RuntimeError):
    def __init__(self):
        super().__init__("This repository has no graph. Load it again.")


def _marks(values) -> str:
    return ",".join("?" * len(values))


class GraphStore:
    """The code graph of one repository, in <folder>/graph.sqlite."""

    def __init__(self, folder, create: bool = False):
        """Open for reading, or with create=True for writing a new graph."""
        path = Path(folder).resolve() / "graph.sqlite"
        if not create and not path.is_file():
            raise GraphNotLoaded()
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._connect(path, "rwc" if create else "ro")
        if create:
            if self._is_damaged():  # the graph is about to be replaced anyway
                self.close()
                path.unlink()
                self._connect(path, "rwc")
            version = self._version()
            with self._write():
                if version not in (0, FORMAT):
                    for table in ("node", "link", "info"):
                        self._db.execute(f"DROP TABLE IF EXISTS {table}")
                    self._db.execute("PRAGMA user_version = 0")
                for statement in SCHEMA:
                    self._db.execute(statement)
            return
        try:
            loaded = self._version() == FORMAT
        except sqlite3.DatabaseError as e:
            self.close()
            raise GraphNotLoaded() from e
        if not loaded:
            self.close()
            raise GraphNotLoaded()

    def _connect(self, path: Path, mode: str) -> None:
        # isolation_level=None: transactions are only the explicit ones in _write
        self._db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, isolation_level=None)
        self._db.row_factory = sqlite3.Row

    def _version(self) -> int:
        return self._db.execute("PRAGMA user_version").fetchone()[0]

    def _is_damaged(self) -> bool:
        try:
            return self._db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok"
        except sqlite3.OperationalError:  # locked by another load: not damaged
            raise
        except sqlite3.DatabaseError:
            return True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _write(self):
        """A transaction: commits at the end, rolls back on an error."""
        self._db.execute("BEGIN IMMEDIATE")
        return self._db

    def _rows(self, sql: str, values) -> List[Dict[str, Any]]:
        try:
            return [dict(row) for row in self._db.execute(sql, values)]
        except sqlite3.DatabaseError as e:
            if type(e) is sqlite3.DatabaseError:  # damaged file; mistakes in the SQL are subclasses
                raise GraphNotLoaded() from e
            raise

    def _empty(self):
        for table in ("node", "link", "info"):
            self._db.execute(f"DELETE FROM {table}")
        self._db.execute("PRAGMA user_version = 0")

    # ── Writing ──

    def clear(self) -> None:
        """Empty the graph and mark it as not loaded."""
        with self._write():
            self._empty()

    def replace(self, chunks: list, links: Iterable[Link], counts: Dict[str, int]) -> None:
        """Swap in a new graph. Readers see the old one or the new one, never a mix."""
        with self._write():
            self._empty()
            self._db.executemany(
                "INSERT INTO node VALUES (?,?,?,?,?,?,?,?,?)",
                [(c.chunk_id, c.display_name, c.file_path, c.chunk_type, getattr(c, "language", "python"),
                  c.parent_class or "", c.start_line, c.end_line, c.docstring or "")
                 for c in chunks if not c.is_child])
            self._db.executemany("INSERT INTO link VALUES (?,?,?,?)", links)
            self._db.executemany("INSERT INTO info VALUES (?,?)", counts.items())
            self._db.execute(f"PRAGMA user_version = {FORMAT}")

    # ── Reading ──

    def get_neighbors_by_chunk_ids_batch(
        self, chunk_ids: List[str], hops: int = 2, edge_types: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Nodes within `hops` links of the given ones, in either direction, nearest first."""
        ids, kinds = list(chunk_ids), list(edge_types or LINK_KINDS)
        # Two branches: an OR over both directions cannot use the indexes well.
        return self._rows(f"""
            WITH RECURSIVE near(id, d) AS (
              SELECT chunk_id, 0 FROM node WHERE chunk_id IN ({_marks(ids)})
              UNION SELECT dst, d + 1 FROM near JOIN link ON src = id
                    WHERE d < ? AND kind IN ({_marks(kinds)})
              UNION SELECT src, d + 1 FROM near JOIN link ON dst = id
                    WHERE d < ? AND kind IN ({_marks(kinds)}))
            SELECT n.*, min(d) AS distance FROM near JOIN node n ON n.chunk_id = id
            WHERE n.chunk_id NOT IN ({_marks(ids)})
            GROUP BY n.chunk_id ORDER BY distance, n.chunk_id""",
            [*ids, hops, *kinds, hops, *kinds, *ids])

    def find(self, name: str, file: str = "") -> List[Dict[str, Any]]:
        """Functions and classes with this full name, else methods with this last name."""
        end = "/" + file.replace("\\", "/").lstrip("/")
        for test in ("name = ?", "substr(name, -length(?1) - 1) = '.' || ?1"):
            rows = self._rows(
                f"SELECT * FROM node WHERE chunk_type != 'module' AND {test} "
                "ORDER BY file_path, start_line", [name])
            if file:
                rows = [r for r in rows if ("/" + r["file_path"].replace("\\", "/")).endswith(end)]
            if rows:
                return rows
        return []

    def callers(self, ids: List[str]) -> List[Dict[str, Any]]:
        """What uses these directly: one row per kind of use, with the line of the first."""
        return self._rows(f"""
            SELECT n.*, l.kind AS kind, min(l.line) AS line FROM link l JOIN node n ON n.chunk_id = l.src
            WHERE l.kind IN ({_marks(USES)}) AND l.dst IN ({_marks(ids)})
            GROUP BY n.chunk_id, l.kind ORDER BY n.file_path, line""", [*USES, *ids])

    def impact(self, ids: List[str], depth: int = 3) -> List[Dict[str, Any]]:
        """Everything that reaches these through any use, base classes or imports.

        A class starts together with its methods, or callers of its methods would be missed.
        """
        kinds = (*USES, "INHERITS", "IMPORTS")
        return self._rows(f"""
            WITH RECURSIVE start(id) AS (
              SELECT chunk_id FROM node WHERE chunk_id IN ({_marks(ids)})
              UNION SELECT dst FROM link WHERE kind = 'CONTAINS' AND src IN ({_marks(ids)})),
            near(id, d) AS (
              SELECT id, 0 FROM start
              UNION SELECT src, d + 1 FROM near JOIN link ON dst = id
                    WHERE d < ? AND kind IN ({_marks(kinds)}))
            SELECT n.*, min(d) AS distance FROM near JOIN node n ON n.chunk_id = id
            WHERE n.chunk_id NOT IN (SELECT id FROM start)
            GROUP BY n.chunk_id ORDER BY distance, n.file_path, n.start_line""",
            [*ids, *ids, depth, *kinds])

    def file_map(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Every file, and how many links of each kind run from one file to another."""
        files = self._rows(
            f"SELECT {_PATH.format('n')} AS id, 'file' AS type, count(*) AS pieces FROM node n GROUP BY 1", ())
        links = self._rows(f"""
            SELECT {_PATH.format('a')} AS source, {_PATH.format('b')} AS target, l.kind AS kind, count(*) AS n
            FROM link l JOIN node a ON a.chunk_id = l.src JOIN node b ON b.chunk_id = l.dst
            WHERE a.file_path != b.file_path GROUP BY 1, 2, 3""", ())
        return files, links

    def inside_file(self, path: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """The functions and classes of one file. Whatever they link to elsewhere is shown as its file."""
        nodes = self._rows(f"""
            SELECT chunk_id AS id, name, chunk_type AS type, start_line, end_line
            FROM node n WHERE {_PATH.format('n')} = ?""", [path])
        links = self._rows(f"""
            SELECT CASE WHEN a.path = ?1 THEN l.src ELSE a.path END AS source,
                   CASE WHEN b.path = ?1 THEN l.dst ELSE b.path END AS target, l.kind AS kind, count(*) AS n
            FROM link l JOIN (SELECT chunk_id, {_PATH.format('n')} AS path FROM node n) a ON a.chunk_id = l.src
                        JOIN (SELECT chunk_id, {_PATH.format('n')} AS path FROM node n) b ON b.chunk_id = l.dst
            WHERE ?1 IN (a.path, b.path) AND l.src != l.dst GROUP BY 1, 2, 3""", [path])
        own = {n["id"] for n in nodes}
        others = {end for link in links for end in (link["source"], link["target"])} - own
        return nodes + [{"id": other, "type": "file"} for other in sorted(others)], links

    def get_graph_stats(self) -> Dict[str, Any]:
        """Node and link counts by type, and the counts saved when the repo was loaded."""
        def count(sql):
            return dict(tuple(row.values()) for row in self._rows(sql, ()))
        types = count("SELECT chunk_type, count(*) FROM node GROUP BY chunk_type")
        kinds = count("SELECT kind, count(*) FROM link GROUP BY kind")
        nodes = {f"nodes_{t.title()}": types.get(t, 0) for t in ("function", "class", "module")}
        nodes["nodes_ExternalModule"] = self._rows(
            "SELECT count(DISTINCT dst) AS n FROM link WHERE dst LIKE 'outside:%'", ())[0]["n"]
        links = {f"edges_{kind}": kinds.get(kind, 0) for kind in LINK_KINDS}
        return {**nodes, **links, "total_nodes": sum(nodes.values()), "total_edges": sum(links.values()),
                "counts": count("SELECT key, value FROM info")}

    def close(self) -> None:
        self._db.close()
