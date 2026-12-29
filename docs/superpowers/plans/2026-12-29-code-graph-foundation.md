# Code Graph Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Neo4j with one SQLite graph file per repo, follow calls exactly across files, and answer "who calls this?" and "what is affected if I change this?" for Python repos.

**Architecture:** One function, `parse_repository`, turns a folder into chunks and links. `GraphStore` keeps the links in `graph.sqlite` beside that repo's FAISS index and holds all SQL. The storage swap comes first with today's link rules, so every later change can be measured on its own.

**Tech Stack:** Python 3.10, built-in `sqlite3` (3.40), tree-sitter, FAISS, FastAPI, pytest. No new packages.

**Spec:** `docs/superpowers/specs/2026-12-29-code-graph-foundation-design.md`. This plan covers steps 1 to 4 of its section 5. Steps 5 and 6 (declared types, other languages) come after self-testing and get their own plan.

## Global Constraints

- Work in this checkout, not a separate worktree: `data/` is not in git, and the checks need it.
- Branch `code-graph-foundation`. Commit locally after each task; never push. Commit messages end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- Never `git add -A`. These files are not part of this work: `EVALUATION_REPORT_FINAL`, `GraphCodeRAG_M2_T04__final_PPT.pptx`, the two `GraphCodeRAG_Project_Document*.docx`, `show_results.py`, `*_rerun_20261229_051837.json`, `*_rerun_20261229_054640.json`.
- Do not touch `.env`, `neo4j-install/`, the Neo4j database, or existing folders in `data/faiss_index/`. Never write into `data/baseline_2026-12-29/`.
- Python chunks must not change: same ids, same text, same order.
- Stored paths keep their current form (backslashes on Windows). Only the resolver and name lookups normalise slashes.
- A link is stored only when the code shows where it leads. Two equally good targets mean no link.
- All values reach SQL as parameters.
- File recall at 10 must not fall below Click 0.789 and pytest 0.600. If it does, stop and report it. Do not tune.
- Run Python as `venv/Scripts/python.exe`, shortened to `python` below. The fast tests are `python -m pytest tests/test_regressions.py tests/test_all.py -q`; they must pass at the end of every task.

## Review Focus

Inputs the spec implies but does not test. Each is pinned in the task named.

1. The web app reads a graph while the same repo is being loaded: the reader gets the old graph or "load it again", never a crash (Task 1).
2. A repo path with spaces, `#` or non-English letters: the graph file still opens (Task 1).
3. Two folders with the same name loaded from the command line: both stay, and the user is asked which one (Task 4).
4. A repo file named like a standard module (`_pytest/warnings.py`): `import warnings` must not link to it (Task 7).
5. Files that import each other, or classes that inherit in a circle: loading finishes (Task 7).

## File Structure

| File | Responsibility |
|---|---|
| `graphcoderag/storage/graph_store.py` | Rewritten: the SQLite file, all SQL |
| `graphcoderag/ingestion/pipeline.py` | New: `parse_repository` |
| `graphcoderag/ingestion/link_resolver.py` | New: raw references to links |
| `graphcoderag/ingestion/languages.py` | New: one table entry per language, Python only for now |
| `graphcoderag/ingestion/dependency_extractor.py` | Task 7 replaces its class with `extract_references` |
| `scripts/check_search.py` | New: compares search with the saved baseline |
| `tests/test_graph_store.py`, `tests/test_links.py`, `tests/test_cli.py` | New |

---

### Task 0: Branch and earlier work

- [ ] **Step 1:** `git switch -c code-graph-foundation`
- [ ] **Step 2:** Run the fast tests. Expected: 35 passed, 1 skipped.
- [ ] **Step 3:** Commit the finished fix from before this plan: `graphcoderag/retrieval/query_analyzer.py`, `graphcoderag/storage/faiss_store.py`, `tests/test_regressions.py`, `evaluation_results/click_rerun_20261229_055903.json`, `evaluation_results/pytest_rerun_20261229_060216.json`. Message: `fix: Make search results the same on every run`.
- [ ] **Step 4:** Commit `docs/superpowers/` with message `docs: Design and plan for the code graph foundation`.

### Task 1: The SQLite graph store

**Files:** Rewrite `graphcoderag/storage/graph_store.py`. Create `tests/test_graph_store.py`. Delete `test_graph_links_methods_in_neo4j` from `tests/test_regressions.py`.

The command line, web app and evaluation cannot use the graph between this task and Task 5. The fast tests replace the store, so they stay green.

**Interfaces, produces:**

```python
Link = Tuple[str, str, str, int]      # source id, target id, kind, line
LINK_KINDS = ("CALLS", "IMPORTS", "CONTAINS", "INHERITS")

class GraphNotLoaded(RuntimeError): ...   # "This repository has no graph. Load it again."

class GraphStore:                     # also a context manager
    def __init__(self, folder, create: bool = False)   # folder / "graph.sqlite"
    def clear(self) -> None
    def replace(self, chunks: list, links: List[Link], counts: Dict[str, int]) -> None
    def get_neighbors_by_chunk_ids_batch(self, chunk_ids, hops=2, edge_types=None) -> List[Dict]
    def find(self, name: str, file: str = "") -> List[Dict]
    def callers(self, ids: List[str]) -> List[Dict]            # node fields + "line" of the call
    def impact(self, ids: List[str], depth: int = 3) -> List[Dict]   # node fields + "distance"
    def sample(self, limit: int = 80) -> List[Dict]            # {"a": node, "b": node, "kind": str}
    def get_graph_stats(self) -> Dict
    def close(self) -> None
```

Node fields are the columns of the spec's `node` table. A link to an outside package has the target `outside:<module>:<name>` and no node row.

**Decisions:**

- Tables as in the spec, plus `info(key TEXT PRIMARY KEY, value INTEGER)` for the counts.
- `PRAGMA user_version` is 1 for a loaded graph and 0 for a new or cleared one. Set it inside the same transaction as the data (checked: a rollback restores it). Open with `isolation_level=None` and write with an explicit `BEGIN IMMEDIATE`.
- Without `create`, open read-only through `Path(...).resolve().as_uri() + "?mode=ro"`. A missing file or any version other than 1 raises `GraphNotLoaded`. With `create`, a file of another version gets its tables dropped and made again.
- `replace` skips chunks with `is_child`. A chunk without a `language` attribute is stored as `python`.
- Neighbours use this query. An `OR` on the two directions is much slower on large graphs. It matched a plain graph walk on 600 random checks, at most 12 ms each:

```sql
WITH RECURSIVE near(id, d) AS (
  SELECT chunk_id, 0 FROM node WHERE chunk_id IN (:seeds)
  UNION SELECT dst, d + 1 FROM near JOIN link ON src = id WHERE d < :hops AND kind IN (:kinds)
  UNION SELECT src, d + 1 FROM near JOIN link ON dst = id WHERE d < :hops AND kind IN (:kinds))
SELECT n.*, min(d) AS distance FROM near JOIN node n ON n.chunk_id = id
WHERE n.chunk_id NOT IN (:seeds) GROUP BY n.chunk_id ORDER BY distance, n.chunk_id
```

- `impact` walks only from target to source, over CALLS, INHERITS and IMPORTS. For a class, its CONTAINS targets join the starting set. Starting ids are never in the result.
- `find` matches the full name (`Context.invoke`) first; only if there is none, methods whose last part matches. `file` matches the end of the path at a `/`. Module nodes are never returned.
- `get_graph_stats` keeps today's keys (`nodes_Function`, `nodes_Class`, `nodes_Module`, `nodes_ExternalModule`, `edges_<KIND>`, `total_nodes`, `total_edges`) and adds `counts`. `nodes_ExternalModule` is the number of distinct `outside:` targets and is part of `total_nodes`.

- [ ] **Step 1: Write the failing tests.** Fixture `small(tmp_path)`: a store in `tmp_path / "my répo #1"` holding class `A`, method `A.save`, functions `go`, `top` and `other`, and the module nodes of `m.py` and `n.py`. Links: `A` CONTAINS `A.save`; `go` CALLS `A.save` (line 7); `top` CALLS `go`; both module nodes IMPORT `outside:os:os`. Ids equal the names, except that the two module nodes have the ids `module m` and `module n`.

```python
def names(rows): return {r["name"] for r in rows}

def test_neighbours_carry_their_distance(small):
    rows = small.get_neighbors_by_chunk_ids_batch(["A.save"], hops=2, edge_types=["CALLS"])
    assert [(r["chunk_id"], r["distance"]) for r in rows] == [("go", 1), ("top", 2)]

def test_two_files_importing_the_same_package_are_two_steps_apart(small):
    rows = small.get_neighbors_by_chunk_ids_batch(["module m"], hops=2, edge_types=["IMPORTS"])
    assert [(r["chunk_id"], r["distance"]) for r in rows] == [("module n", 2)]

def test_callers_and_impact(small):
    assert [(r["name"], r["line"]) for r in small.callers(["A.save"])] == [("go", 7)]
    assert small.callers(["A"]) == []
    assert [(r["name"], r["distance"]) for r in small.impact(["A"])] == [("go", 1), ("top", 2)]
    assert names(small.impact(["A"], depth=1)) == {"go"}

def test_find_accepts_a_full_or_a_last_name(small):
    assert names(small.find("A.save")) == names(small.find("save")) == {"A.save"}
    assert small.find("save", file="other.py") == []

def test_a_failed_replace_leaves_no_half_written_graph(tmp_path, small_data): ...
    # after clear(), a replace whose links raise half way: opening raises GraphNotLoaded

def test_a_missing_cleared_or_older_graph_asks_to_load_again(tmp_path): ...
    # three cases, each: pytest.raises(GraphNotLoaded, match="Load it again");
    # opening a missing graph for reading creates no file

def test_two_repos_do_not_share_a_graph(tmp_path): ...
    # replace in folder one; folder two still raises GraphNotLoaded

def test_reading_while_the_repo_is_loaded_again(small): ...
    # keep one reader open, call clear() and replace() from a second GraphStore: no exception;
    # the reader then returns the new graph
```

- [ ] **Step 2:** `python -m pytest tests/test_graph_store.py -q`. Expected: failures, `GraphStore` still needs Neo4j.
- [ ] **Step 3:** Write `graph_store.py` to the interface and decisions above.
- [ ] **Step 4:** Run the new tests and the fast tests. Expected: all pass.
- [ ] **Step 5:** Commit: `feat: Store each repo's graph in its own SQLite file`.

### Task 2: One function that parses a repo

**Files:** Create `graphcoderag/ingestion/pipeline.py`, `graphcoderag/ingestion/link_resolver.py`, `tests/test_links.py`.

**Interfaces, produces:**

```python
# pipeline.py
@dataclass
class ParsedRepo:
    files: List[FileInfo]
    chunks: List[CodeChunk]
    links: List[Link]
    counts: Dict[str, int]
    failed: List[Tuple[str, str]]     # rel_path, error text

def parse_repository(repo_path: str) -> ParsedRepo

# link_resolver.py, removed again in Task 8
def link_by_name(chunks, edges: List[DependencyEdge]) -> List[Link]
```

`link_by_name` repeats today's Neo4j rules on whole chunks (`is_child` skipped), matching `display_name`, without self-links, keeping one link per source, target and kind:

| Kind | Source | Target |
|---|---|---|
| CALLS | same file and `source_name` | same file and `target_name` |
| CONTAINS | class, same file | function, same file |
| IMPORTS | module node of the file | every chunk with that name in any file; if none, `outside:<target_module>:<target_name>` |
| INHERITS | same file and `source_name` | every chunk with that name in any file; if none, `outside:<target_module>:<target_name>` |

- [ ] **Step 1: Write the failing tests** in `tests/test_links.py`: `test_links_by_name` (one small source per table row, including a same-named function in another file that CALLS must not reach) and `test_one_unreadable_file_does_not_stop_the_load` (make `CodeChunker.chunk_file` raise for `bad.py`: the other file's chunks are there and `failed[0][0] == "bad.py"`).
- [ ] **Step 2:** Run them. Expected: import error.
- [ ] **Step 3:** Implement both. `parse_repository` uses `scan_repository`, `PythonASTParser`, `CodeChunker`, `DependencyExtractor`, then `link_by_name`. `counts` is `{}` for now.
- [ ] **Step 4:** Run the new and the fast tests. Expected: pass.
- [ ] **Step 5:** Commit: `refactor: Parse a repository in one place`.

### Task 3: Search and evaluation use the new graph

**Files:** Modify `retrieval/graph_retriever.py`, `retrieval/hybrid_retriever.py`, `evaluation/swebench_runner_v2.py`, `evaluation/run_evaluation.py` (all under `graphcoderag/`), `tests/test_regressions.py`, `tests/test_retrieval.py`, `tests/test_hybrid_metadata.py`. Create `scripts/check_search.py`.

**Interfaces, consumes:** Tasks 1 and 2. **Produces:** `scripts/check_search.py <click|pytest> [--exact]`, exit code 0 or 1.

**Decisions:**

- `HybridRetriever`: when `graph_store` is None it opens `GraphStore(self.vector_retriever.store.index_dir)` and closes it in `close()`. On `GraphNotLoaded` it logs the current warning and searches by vector only. `GraphRetriever(graph_store)` always gets a store, so `_owns_store` goes away. `_expand` keeps its filter, because `--skip-vector` can leave an older index beside a newer graph.
- `ensure_ast_ingested`: `parse_repository`, then `clear()`, then `_sync_store`, then `replace(...)`. It still raises `RuntimeError` when the graph has no links. `retrieve_all_pipelines` raises `RuntimeError("No graph for <collection>; hybrid results would be vector-only")`.
- `run_evaluation.py` uses `HybridRetriever(collection_name=ensure_ast_ingested("click"))`, since its questions are about Click. The two live tests use `swebench_click_faiss` instead of the default folder.
- `check_search.py`:
  - Copies `data/baseline_2026-12-29/faiss` to a temporary folder and sets `config.FAISS_INDEX_DIR` to it before importing `faiss_store`.
  - Stops with an error if the index's chunk ids differ from the current chunks. It must never embed a repo again.
  - Runs `retrieve_all_pipelines` for each saved question and compares with the saved file named in the spec's step 0 (`repos.<key>.retrieval.per_case[].results`).
  - Prints average file recall for A, B_vec and B_hybrid, and the ids of better and worse questions. Exits 1 if the B_hybrid average is below the saved one.
  - With `--exact`, also compares sorted (score to 4 decimals, chunk id) lists for all three pipelines, prints every difference and exits 1 if there is one.

- [ ] **Step 1:** In `tests/test_regressions.py`, change `test_evaluation_stops_when_the_graph_is_offline` to `test_evaluation_stops_without_a_graph` (no patching; an empty sandbox index; `match="No graph"`). Add `test_search_uses_the_graph_beside_its_index`: two collections with the `SOURCE` chunks, a graph only in the first; the first retriever has a `graph_retriever`, the second has None. Remove the `offline` patch from the `ingested` fixture.
- [ ] **Step 2:** Run the fast tests. Expected: the changed and new tests fail.
- [ ] **Step 3:** Make the changes above and write the script.
- [ ] **Step 4:** Run the fast tests. Expected: pass.
- [ ] **Step 5: Check against Neo4j's results,** both at once: `python scripts/check_search.py click --exact` and `python scripts/check_search.py pytest --exact`. Expected: recall 0.722 / 0.722 / 0.789 and 0.400 / 0.533 / 0.600, no differences. A difference is acceptable only if the swapped chunks have the same score; write down each one. Otherwise stop and find the cause.
- [ ] **Step 6:** Commit: `feat: Search and evaluate with the SQLite graph`.

### Task 4: One folder per repo on the command line

**Files:** Modify `run_ingestion.py`, `run_query.py`, `graphcoderag/storage/faiss_store.py`. Create `tests/test_cli.py`.

**Interfaces, produces** (in `faiss_store.py`):

```python
def cli_collection(repo_path: str) -> str   # "cli_<folder name>_<8 hex of sha256 of the resolved path>"
def cli_repos() -> List[str]                # loaded cli_* folder names, sorted
def pick_cli_repo(name: str = "") -> str    # ValueError with a message for the user
```

**Decisions:**

- `pick_cli_repo`: `name` is the plain folder name or the full `cli_...` name. No repo loaded: `No repository is loaded. Run run_ingestion.py first.` No match: name it and list the loaded ones. Several matches, or no name and several repos: list the full names and ask for `--repo`.
- `run_query.py` gets `--repo`, used by `--query` and `--interactive`. It prints the `ValueError` text and exits 1.
- Load order in `run_ingestion`: parse; stop if there are no chunks, leaving the previous load alone; graph `clear()`; index; graph `replace`. `--skip-graph` clears and stops there. `--skip-vector` leaves the index and replaces the graph. If the index step fails, the graph stays cleared and the exit code is 1.

- [ ] **Step 1: Write the failing tests** (they need the `sandbox` fixture; move it to `tests/conftest.py`):

```python
def test_two_repos_with_the_same_folder_name_both_stay(tmp_path): ...
    # load x/app and y/app: len(cli_repos()) == 2; pick_cli_repo("app") raises ValueError naming both;
    # pick_cli_repo(cli_repos()[0]) returns it

def test_the_only_repo_needs_no_name(tmp_path): ...
def test_skip_graph_leaves_no_older_graph(tmp_path): ...      # load, load with skip_graph=True: GraphNotLoaded
def test_a_failed_index_leaves_no_older_graph(tmp_path, monkeypatch): ...   # add_chunks raises on the second load
def test_an_empty_folder_does_not_erase_the_previous_load(tmp_path): ...
```

- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3:** Implement. `run_ingestion` calls `parse_repository` and loses its own loop, its "Neo4j" wording and the edge list built from `DependencyEdge`; the summary table uses `get_graph_stats()`.
- [ ] **Step 4:** Run the new and the fast tests. Expected: pass.
- [ ] **Step 5:** Commit: `feat: Keep every command line repo in its own folder`.

### Task 5: The web app, and the last of Neo4j

**Files:** Modify `graphcoderag/app/api.py`, `app/workspace_manager.py` (docstring), `app/static/scripts/app.js`, `app/static/scripts/state.js`, `graphcoderag/config.py`, `graphcoderag/storage/__init__.py`, `graphcoderag/evaluation/baseline_rag.py` and `graphcoderag/ingestion/dependency_extractor.py` (docstrings), `scripts/compute_final_metrics.py` (messages), `requirements.txt`, `.env.example`, `tests/test_regressions.py`, `tests/test_all.py`.

**Decisions:**

- `_ingest_and_create_workspace` uses `parse_repository` and the load order of Task 4. Its workspace statistics keep their keys: `edges` is the number of links, `imports` and `calls` count links by kind. The error text loses "(is Neo4j running?)".
- `_load_graph_data` uses `GraphStore(_store(workspace).index_dir).sample()`. The JSON it returns keeps its shape; the label is `chunk_type.title()`. When there are no links, the 40 standalone nodes are no longer shown.
- `/api/stats` returns `"graph": bool` instead of `"neo4j"`: true when the active workspace's graph opens. In `app.js`: true shows `Connected`; false with a workspace shows `No graph: load this repo again`; no workspace shows `No repo loaded`. `state.js` uses `graphLoaded`.
- Remove the three `NEO4J_*` settings, `neo4j>=5.0.0`, and the Neo4j lines of `.env.example`. `test_settings_are_saved_applied_and_checked` uses `OTHER=1` as its unrelated line.

- [ ] **Step 1: Change the tests first.** Delete `RecordingGraph`; the `ingested` fixture uses the real store. In `test_ingesting_again_replaces_old_code` and `test_an_empty_repo_does_not_erase_the_loaded_graph`, check the node names in the real graph. Add:

```python
def test_status_and_graph_view_use_the_active_repos_graph(ingested):
    assert api.get_stats()["graph"] is True
    assert {"source": "Runner.run", "target": "Runner.help", "type": "CALLS"} in api.get_graph()["edges"]
    GraphStore(api._store(ingested[0].get_active()).index_dir, create=True).clear()
    assert api.get_stats()["graph"] is False
    assert api.get_graph() == {"nodes": [], "edges": []}
```

- [ ] **Step 2:** Run the fast tests. Expected: fail.
- [ ] **Step 3:** Make the changes.
- [ ] **Step 4:** Run the fast tests. Then `git grep -il neo4j -- . ":!docs" ":!README.md"` must list only `.gitignore`.
- [ ] **Step 5: Look at it.** Start the web app, load `data/repos/click`, open the graph view, ask nothing (no LLM needed). Expected: pill `Connected`, links drawn, no console errors.
- [ ] **Step 6:** Commit: `feat: Remove Neo4j`.

### Task 6: The language table, and faster scoring

Two small, separate changes, each with its own check and commit.

**Files:** Create `graphcoderag/ingestion/languages.py`. Modify `ingestion/ast_parser.py`, `ingestion/file_scanner.py`, `ingestion/code_chunker.py`, `ingestion/pipeline.py`, `storage/faiss_store.py`, `retrieval/hybrid_retriever.py`, and every use of `PythonASTParser` in `graphcoderag/` and `tests/`.

**Interfaces, produces:**

```python
# languages.py
@dataclass(frozen=True)
class Language:
    name: str
    extensions: Tuple[str, ...]
    grammar: Callable                 # tree_sitter_python.language
    function_nodes: Tuple[str, ...]
    class_nodes: Tuple[str, ...]
    test_files: Tuple[str, ...]       # ("test_*.py", "*_test.py")
LANGUAGES: Dict[str, Language]        # {"python": ...}
def language_of(path: str) -> Optional[Language]

# ast_parser.py: PythonASTParser becomes CodeParser; parse_source gains language: str = "python"
# code_chunker.py: CodeChunk gains language: str = "python"; it is not part of the embedded text
# faiss_store.py: metadata gains "language"
def part_ids(self, chunk_id: str) -> List[str]    # parts of a large chunk that have a vector
```

- [ ] **Step 1:** Add `test_scanner_uses_the_language_table` (`a.py` found; `a.js`, `test_a.py`, `a_test.py` not) and `test_chunks_know_their_language`. Run them. Expected: fail.
- [ ] **Step 2:** Implement the table, the rename and the `language` field. Add nothing for other languages yet.
- [ ] **Step 3: Chunks identical.** For each repo, take `asdict(c)` of every chunk from `parse_repository` in order, drop `language`, and hash with `sha256(json.dumps(list, sort_keys=True).encode())`. Expected on this Windows machine:
  - Click, 1,069 chunks: `11d72ba107e2b80c2c7be9bdf8cb300195d705c494de421a8d7a7e3fb0a3ee9d`
  - pytest, 4,645 chunks: `8ebf80b704f1071176ee2558269c702755f751e22bb8f9074fba4a9f7d8db6cd`
- [ ] **Step 4:** Run the fast tests and both `check_search.py ... --exact`. Expected: pass, no differences. Commit: `refactor: Describe languages in a table`.
- [ ] **Step 5:** Add `test_a_large_graph_result_is_scored_by_its_best_part`: a graph result over 1,500 characters without its own vector gets the score of its best part, and `embed_texts` is never called. Run it. Expected: fail.
- [ ] **Step 6:** In `_merge_and_score`: use the chunk's own vector; otherwise the highest similarity among `part_ids`; only if there is neither, embed the name as today.
- [ ] **Step 7:** Run the fast tests and both `check_search.py` without `--exact`. Expected: 0.789 and 0.600, no question worse. Commit: `perf: Score large functions by their best part`.

### Task 7: The exact link rules

**Files:** Modify `graphcoderag/ingestion/dependency_extractor.py`, `graphcoderag/ingestion/link_resolver.py`, `tests/test_links.py`. Loading keeps using `link_by_name` until Task 8.

**Interfaces, produces:**

```python
# dependency_extractor.py
@dataclass(frozen=True)
class Reference:
    kind: str          # "call", "import" or "inherit"
    file: str
    line: int
    name: str          # call: "helper", "self.save", "super().save"; import: the name, "*" or ""
    module: str = ""   # import only, with its dots: "..core"
    alias: str = ""
def extract_references(tree, source_code: str, file: str) -> List[Reference]

# link_resolver.py
def resolve_links(files: List[str], chunks, references: List[Reference]) -> Tuple[List[Link], Dict[str, int]]
    # counts: {"linked": n, "outside": n, "unresolved": n}, one per source and called name
```

`data/baseline_2026-12-29/resolver_prototype.py` is a working trial of these rules. Use it as the reference, but write clear names and small functions, not a copy. **Rules, beyond the spec's list:**

- References are collected from the whole file, also inside functions, `if TYPE_CHECKING` and `try`.
- **The source is found by line, not by name:** the outermost function chunk around the line, else the innermost class, else the module node. Chunks start at their decorator, so decorator calls fall to the decorated function by themselves.
- A name in a file means its last file-level definition. Python keeps the last one, which also skips `@overload` stubs.
- A function inside a function is only visible inside that outer function, and wins there. It is never a method, although the parser names it `Class.inner`.
- `self`, `cls` and `super()` mean the innermost class around the line. A method lies directly within its class's lines. Base classes are tried in order, depth first, each once.
- A file's module name starts below the highest folder in an unbroken chain of `__init__.py`: `src/_pytest/warnings.py` is `_pytest.warnings`. Only if nothing matches, a dotted name may match the end of a path.
- An absolute import whose first part is in `sys.stdlib_module_names` is outside.
- `import a.b` binds `a`; `import a.b as x` binds `a.b`. `from x import *` is followed, the last one first.
- An imported name that is a constant links to that file's module node.
- An import with two equally near files makes no link and is not stored as outside. (The trial version stores it as outside; this is the one intended difference.)
- A call is outside when its first part is imported from outside, or it is a plain builtin name. Every other call without a target is unresolved.

- [ ] **Step 1: Write the failing tests.** Helper `linked(files: Dict[str, str]) -> Set[Tuple[str, str, str]]` parses the sources and returns `("file:display_name", kind, "file:display_name" or outside target)`. `CORE` defines `run()` and `class Base` with `save()`; `pkg/__init__.py` is empty unless given.

| Test case | Source | Must be linked |
|---|---|---|
| imported name | `pkg/a.py`: `from pkg.core import run`, `go()` calls `run()` | `pkg/a.py:go` CALLS `pkg/core.py:run` |
| alias | `from .core import run as r`, `r()` | same |
| module attribute | `from . import core`, `core.run()` | same |
| dotted import | `b.py`: `import pkg.core`, `pkg.core.run()` | `b.py:go` CALLS `pkg/core.py:run` |
| re-export | `pkg/__init__.py`: `from .core import run`; `b.py`: `import pkg`, `pkg.run()` | same |
| star re-export | `pkg/__init__.py`: `from .core import *`; `b.py`: `from pkg import run` | same |
| import in a function | `go()` holds `from pkg.core import run` and calls it | same |
| inherited method | `class Kid(Base)`, `go` calls `self.save()` | `pkg/a.py:Kid.go` CALLS `pkg/core.py:Base.save` |
| super | `Kid.save` calls `super().save()` | `pkg/a.py:Kid.save` CALLS `pkg/core.py:Base.save` |
| base through a module | `from pkg import core`, `class Kid(core.Base)` | `pkg/a.py:Kid` INHERITS `pkg/core.py:Base` |
| decorator | `@deco()` above `went` | `a.py:went` CALLS `a.py:deco` |
| file level | `run()` outside any function | `a.py:module_level` CALLS `a.py:run` |
| constant | `from .conf import X` | `pkg/a.py:module_level` IMPORTS `pkg/conf.py:module_level` |
| outside | `import os` | `a.py:module_level` IMPORTS `outside:os:os` |
| method | `class A` with `m` | `a.py:A` CONTAINS `a.py:A.m` |
| nearest file | `x/util.py` and `y/util.py`; `x/a.py`: `from util import run` | `x/a.py:go` CALLS `x/util.py:run` |
| broken syntax | `def bad(:` between two good functions | `a.py:go` CALLS `a.py:good` |

Separate tests for what must not be linked:

```python
def test_overload_stubs_are_never_a_target(): ...      # three f in one file: the only CALLS target is the last
def test_an_inner_function_wins_only_inside_its_function(): ...
def test_a_standard_module_is_not_the_repo_file_of_the_same_name(): ...
    # pkg/warnings.py defines warn(); pkg/a.py: import warnings; warnings.warn(): no CALLS link, and
    # IMPORTS goes to "outside:warnings:warnings"
def test_two_equally_near_files_make_no_link(): ...    # a.py beside x/ and y/: no CALLS, no IMPORTS
def test_an_untyped_variable_makes_no_link(): ...      # x.save(): counts == {"unresolved": 1} plus zeros
def test_imports_and_base_classes_in_a_circle_finish(): ...
```

- [ ] **Step 2:** Run them. Expected: import error.
- [ ] **Step 3:** Implement `extract_references` and `resolve_links`.
- [ ] **Step 4:** Run the new and the fast tests. Expected: pass.
- [ ] **Step 5:** Commit: `feat: Follow imports and base classes to exact links`.

### Task 8: Switch to exact links and measure them

**Files:** Modify `graphcoderag/ingestion/pipeline.py`, `run_ingestion.py`, `tests/test_all.py`, `tests/test_regressions.py`. Delete `link_by_name`, `DependencyEdge`, `DependencyExtractor` and their tests. Create `evaluation_results/link_accuracy_python.md`.

- [ ] **Step 1:** Change the four `test_dependency_extractor_*` tests, `test_full_pipeline_click` and `test_edges_use_the_same_names_as_nodes` to the new functions. In the Click test, every CONTAINS, CALLS and in-repo IMPORTS link must join two existing chunk ids.
- [ ] **Step 2:** `parse_repository` calls `resolve_links` and fills `counts`. `run_ingestion.py` prints them in the spec's two-line format (section 4.3).
- [ ] **Step 3:** Run the fast tests. Expected: pass.
- [ ] **Step 4: Search.** Both `check_search.py`, without `--exact`. Expected: 0.789 and 0.600, no question worse. If not, stop and report.
- [ ] **Step 5: Missing links.** Compare with the trial version, which stores 580 calls in Click and 2,079 in pytest. Explain every call that only one of them has. The trial already finds every call the older `link_prototype.py` recovered, except two in pytest's `failure_demo.py`, where the older one was wrong: it linked to a `Foo` class inside another function.
- [ ] **Step 6: Speed on pytest.** `parse_repository` plus `replace` under 10 seconds; a neighbour lookup under 50 ms (median of 100).
- [ ] **Step 7: Accuracy by reading.** With `random.seed(1)`, take 150 cross-file links from both repos together, only in-repo targets. Read the code at each and mark right or wrong. At least 143 must be right. Then read 50 unresolved calls whose last part is a name in the repo, and count how many the rules should have linked. Write both results to `evaluation_results/link_accuracy_python.md`, with every wrong or missed one listed.
- [ ] **Step 8:** Commit: `feat: Load repositories with exact links`.

### Task 9: "Who calls this?" and the README

**Files:** Modify `run_query.py`, `tests/test_cli.py`, `README.md`.

**Interfaces, produces** (in `run_query.py`):

```python
def show_callers(target: str, repo: str = "") -> int     # exit code
def show_impact(target: str, repo: str = "") -> int
```

**Decisions:**

- `--callers NAME` and `--impact NAME`, where NAME is `echo`, `Context.invoke` or `utils.py:echo`. Neither imports the search model or the LLM.
- Results of `find` are grouped by file and name. Overloads and property setters share both, so one group is one definition and all its ids are used. Several groups: list them as `file.py:name`, ask for one, return 1. None: `No function or class named "NAME" in this repository.`, return 1.
- Output as in the spec (section 4.5), paths with `/`. No callers: `No callers found.` For a class, `--callers` adds `Callers of its methods are not included. Use --impact.`
- Always end with `<n> calls in this repository could not be resolved, so this list may be incomplete.`

- [ ] **Step 1: Write the failing tests,** reading the output with `capsys`, on a small loaded repo: callers of a function name the caller, its file and line; `impact` of a class counts callers of its methods; two functions of the same name in different files return 1 and list both; `file.py:name` picks one; three overloads in one file count as one definition; an unknown name returns 1; a repo without a graph prints "Load it again" and returns 1.
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3:** Implement.
- [ ] **Step 4: Try it for real.** `python run_ingestion.py --repo-path data/repos/click`, then `--callers echo` and `--impact Context`. Check three printed callers in the source. (Loading embeds Click on the CPU; run it in the background.)
- [ ] **Step 5: README.** Remove every Neo4j mention and setup step. Add `--repo`, `--callers`, `--impact` and "load your repos again". Say plainly that the graph is for answering who calls what, and that on our 30 questions exact links did not change file recall. Link `link_accuracy_python.md` and give its real numbers. Do not change the older evaluation tables.
- [ ] **Step 6:** Run every test file in this plan, both `check_search.py`, and `git grep -il neo4j -- . ":!docs"` (only `.gitignore`).
- [ ] **Step 7:** Commit: `feat: Answer who calls a function and what a change affects`.
