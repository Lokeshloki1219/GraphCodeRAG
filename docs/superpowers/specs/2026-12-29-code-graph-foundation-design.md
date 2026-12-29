# GraphCodeRAG upgrade, part 1: code graph foundation

Date: 2026-12-29. Status: approved with changes after a review; this version contains the
changes (section 9). Nothing here is built yet.

## 1. Why

GraphCodeRAG should become a tool people can install and try on their own code, in
several languages, and use from coding agents. It is a portfolio project, so it also
needs something other tools do not have.

The direction agreed so far:

> Exact links like SpannerCG, local search like codebase-memory-mcp, and it tests
> itself on your repo to decide whether the graph helps there.

The work is built in this order. This document covers the two bold rows:

| Order | Delivers |
|---|---|
| **1. Foundation, Python only** | SQLite graph file, exact links, caller and impact questions (steps 0 to 4 in section 5) |
| 2. Self-testing | Learns from a repo's past fixes which search mix works there. The main feature. Own design |
| **3. More languages** | JavaScript, TypeScript, Java, and links from declared types (steps 5 and 6) |
| 4. Agent connection | An MCP server, so Claude Code and similar tools can use it. Own design |
| 5. Growth | Update only changed files, more languages, token test. Own design |

Self-testing comes before the other languages because it is the unique feature and does not
need them. All four languages are still in the plan.

The foundation has no unique feature of its own, and **it is not a search improvement**. On
our 30 questions, exact links left file recall unchanged on every one (section 5). Its value is answering "who
calls this?" and "what is affected?", and giving self-testing something to measure. The
README must describe it that way.

### What is wrong today (measured 2026-12-29)

| | Click | pytest |
|---|---|---|
| Calls stored (same file only) | 244 | 1,255 |
| Calls lost that imports or base classes can resolve | 179 | 616 |
| Links lost from calls outside functions, mostly decorators | 171 | 77 |
| Calls that need type information (upper limit) | 249 | 3,180 |
| Import links pointing to the wrong place | 5 of 161 | 15 of 626 |

- The big loss is missing calls. Wrong import links are only about 3%.
- Every repo loaded from the command line goes into the same folder (`code_chunks`), so a
  second repo replaces the first.
- Neo4j holds one repo at a time, and needs its own install and the right Java version.
- Parsing, scanning and link extraction only understand Python.

## 2. Goals

1. Each loaded repo has its own graph file. Loading one repo never affects another.
2. No database server to install or start.
3. Python, JavaScript, TypeScript and Java files are parsed, searched and linked. A repo
   may mix them.
4. A link is stored only when the code shows where it leads. Nothing is matched by name
   alone across files.
5. The user can ask "who calls this?" and "what is affected if I change this?"
6. The effect on search quality is measured one change at a time.

### Not in this document

MCP server, self-testing, updating only changed files, keyword search, tests as graph
nodes, a caller/impact screen in the web app, SCIP, team sharing, and changes to how
vector and graph results are merged.

### This would be a failure even if it runs

- Search on Click or pytest gets worse and nobody notices.
- "Exact" links turn out to be guesses.
- Existing Python results change because of the parser rewrite rather than better links.

## 3. Approaches considered

### Where the graph lives (decided: a file per repo)

| Option | Trade-off |
|---|---|
| **SQLite (recommended, and the design was requested on that basis)** | Built into Python. Fast enough on a synthetic graph 60 times pytest's size. Cypher queries become SQL |
| JSON file | Simplest, but every search reloads the whole graph (31 ms against 2.4 ms on pytest) |
| LadybugDB | Keeps Cypher, but new releases need Python 3.11+ and it adds a dependency. The backup choice |
| Neo4j | Recognised name, but every user must run a server |

### How to support several languages (my call, please check)

| Option | Trade-off |
|---|---|
| **One shared walker plus a small table per language (my pick)** | One code path to test. Adding a language means one table and one import rule |
| A parser class per language | Clear, but repeats the same walking code four times |
| Compiler tools (SCIP) | Most exact, but every user installs an extra tool per language and often needs a working build |

## 4. Design

### 4.1 Overview

```
repo folder
   |  scan: files of all supported languages
   v
parse each file ----> chunks (functions, classes, module code)
   |                  raw references ("run() calls helper", "imports x from y")
   v
resolve references across all files ----> links (from id, to id, kind, line)
   |                                      counts of what could not be resolved
   v
data/faiss_index/<repo>/   index.faiss, metadata.json, graph.sqlite (new)
```

**One folder per repo, also on the command line.** `run_ingestion.py` stores into
`cli_<folder name>_<short hash of the full path>` instead of `code_chunks`. `run_query.py`
gets `--repo <folder name>`. Without it, the only loaded repo is used; if there are several,
they are listed and the user picks. The old `code_chunks` folder is left alone but no longer
read by these two commands. The web app and the evaluation already use a folder per repo.

Today three places repeat the scan-parse-chunk loop: `run_ingestion.py`, `app/api.py` and
`evaluation/swebench_runner_v2.py`. Resolving needs all files at once, so the loop moves to
one function that all three call:

`graphcoderag/ingestion/pipeline.py`: `parse_repository(repo_path)` returns files, chunks,
links, link counts and a list of files that failed to parse. A failing file is skipped and
reported, as now.

### 4.2 Languages

Step 2 builds the language table with Python only. The other three rows are added in step 6.

New file `graphcoderag/ingestion/languages.py`, one entry per language: file endings,
grammar, syntax node names, test-file patterns and code-fence name.

| Language | File endings | Counts as a function | Counts as a class |
|---|---|---|---|
| Python | `.py` | functions, methods | classes |
| JavaScript | `.js .jsx .mjs .cjs` | functions, methods, arrow or function values with a name, functions assigned to `exports.x` / `module.exports.x` | classes |
| TypeScript | `.ts .tsx .mts .cts` | same as JavaScript | classes, interfaces, enums |
| Java | `.java` | methods, constructors | classes, interfaces, enums, records |

- New packages: `tree-sitter-javascript`, `tree-sitter-typescript`, `tree-sitter-java`. A
  trial run (without installing) found builds for this Python version.
- `PythonASTParser` becomes `CodeParser` and picks the grammar from the file ending. `.tsx`
  uses its own grammar.
- Comments directly above a function (JSDoc, Javadoc) fill the existing docstring field.
- Each chunk gets a `language` field. An index without it is treated as Python.
- `node_modules`, `dist` and `build` are already skipped. Also skip `target`, `.min.js`,
  `.d.ts` and files over 1 MB.
- Test files are skipped for every language, as they are for Python today.

**Rule: Python chunks must not change.** Same ids, same text, same order. Otherwise a
change in search results could come from the parser instead of the links. For the same
reason stored paths keep their current form, and only the resolver normalises slashes.

This rule keeps two existing gaps, which are listed here so nobody mistakes them for bugs in
the new code:

- Functions and classes inside a file-level `if` or `try` get no chunk of their own, so
  nothing can link to them (10 in Click and 39 in pytest by my count; the review counted 14
  and 62).
- File-level code over 1,500 characters has no vector, so meaning search cannot find it
  (8 files in Click, 26 in pytest).

Other Python-only places to update in step 6:

- File-name matching in questions (`query_analyzer.py`) assumes `.py`
- Code fences and the "Python codebase" system prompt (`prompt_templates.py`)
- "No Python code found" (`api.py`) and "Scanning Python files" (`index.html`)
- The import regex in `code_chunker.py`: kept for Python, other languages use extracted imports
- The code viewer colours everything as Python: other languages are shown uncoloured
- `graph.js` strips only `.py` from labels

### 4.3 Exact links

New file `graphcoderag/ingestion/link_resolver.py`. It takes all chunks and raw
references and returns links between chunk ids.

**Changed later on 2026-12-29:** there are seven kinds. INSTANTIATES (`Foo()`) and DECORATES
(`@foo`) are no longer part of CALLS, and REFERENCES is new: a name used without a call, such as a
type hint or a callback. Creating an object also makes a CALLS link to its constructor. Callers and
impact use all of them; search does not use REFERENCES. The text below is the first design.

The four link kinds stay: CALLS, IMPORTS, CONTAINS, INHERITS. Java and TypeScript
`implements` counts as INHERITS. Creating an object (`Foo()`, `new Foo()`) is a CALLS link
to the class.

**A call is resolved by the first rule that applies:**

1. `self.x`, `cls.x`, `this.x`, `super().x`: the class itself, then its base classes
2. A plain name defined in the same file. In Java: the enclosing class, then its base classes
3. A name the file imports: follow the import to the definition, including re-exports
   such as `__init__.py` or `index.ts`
4. `thing.x` where `thing` is an imported module or class
5. `thing.x` where the code declares the type of `thing`: Python and TypeScript
   annotations, Java parameters, variables and fields
6. Otherwise: no link. It is counted as outside the repo or as unresolved

**Where a call starts.** Calls outside functions count too. This matters more in JavaScript,
where much code runs at file level.

- Inside a function, including unnamed functions within it: the function
- In a decorator: the function or class being decorated
- Directly in a class body: the class
- Anywhere else, including unnamed callbacks at file level: the file's module node

**An import is followed like this:**

| Language | Rule |
|---|---|
| Python | Relative imports by folder. Absolute imports by matching the module path to a file; when several match, the one sharing the longest folder path with the importer |
| JavaScript, TypeScript | `./` and `../` paths, trying the known endings and `index` files, including `.js` written for a `.ts` file. Both `import` and `require` |
| Java | Package name plus class name. Same-package classes need no import. Wildcard and static imports are included |

- If two targets are still equally good, there is no link.
- `import x` with no names links to that file's module node.
- Python `@overload` entries are empty type stubs, so a call links only to the real function.
  Without this, one call to pytest's `raises` makes five links. Java overloads are real code,
  so there a call links to every overload in that class.
- Re-exports are followed for `module.name` too (`click.command`), not only for imported names.
- Base classes are resolved the same way as calls, no longer by name across the repo.
- **Links to outside packages stay, as today.** They make two files that import `os` count as
  two steps apart, which looks like noise. But dropping them from today's graph loses one
  question in each repo. With the new links it still lost one pytest question in my test,
  though not in the review's. Two questions are too few to decide, so self-testing will. They
  are stored as links to a name that is not a node, so they never appear as a result, a
  caller or an impact.

Every load prints the result, so gaps are visible (figures are invented):

```
Links     1,804 calls   642 imports   311 inheritance   2,950 contains
Calls     1,804 linked   2,410 outside the repo   1,120 not resolved
```

**Known limits:** calls through untyped variables; a local variable that reuses an imported
name; overriding methods (a call links to the declared class, not its subclasses); in
JavaScript, `Foo.prototype.x`, `tsconfig` aliases and packages inside a monorepo. Unmatched
JavaScript imports are counted separately, so we can see whether aliases should come next.

This changes an earlier deliberate choice to keep calls inside one file. That choice
avoided false matches on common names. Following the actual import keeps that protection.

### 4.4 Graph file

`graphcoderag/storage/graph_store.py` keeps the class name `GraphStore` and holds all the SQL.

```sql
CREATE TABLE node (
  chunk_id TEXT PRIMARY KEY, name TEXT, file_path TEXT, chunk_type TEXT,
  language TEXT, parent_class TEXT, start_line INTEGER, end_line INTEGER, docstring TEXT);
CREATE TABLE link (
  src TEXT, dst TEXT, kind TEXT, line INTEGER,
  PRIMARY KEY (src, dst, kind)) WITHOUT ROWID;
CREATE INDEX link_dst ON link(dst, kind);
```

| Method | Purpose |
|---|---|
| `replace(chunks, links, counts)` | Swap in a new graph and its link counts. Replaces `store_chunks` and `store_edges` |
| `clear()` | Empty the graph and mark it as not loaded |
| `get_neighbors_by_chunk_ids_batch(...)` | Same inputs and result fields as today, so search code barely changes. Order: distance, then id |
| `find(name)` | Chunks with that name, optionally limited to a file |
| `callers(ids)` | Direct callers |
| `impact(ids, depth=3)` | Everything that reaches these through calls, inheritance or imports. For a class, its methods are included as starting points, or callers of its methods would be missed |
| `get_graph_stats()`, `close()` | As now, plus the saved link counts |

- As today, large functions split for search appear once in the graph, as the whole function.
- `replace` runs in one transaction, so a half-written graph is never visible.
- **A graph never sits beside an index from another load.** Loading a repo clears the graph
  together with the index, before anything new is written. `--skip-graph` clears it too. If a
  load fails, there is no graph, rather than an old one that no longer matches.
- All values are passed as SQL parameters.
- The file stores a format version and the link counts. A missing file, a cleared graph or
  another version raises an error saying the repo must be loaded again. Opening for reading never creates an
  empty file.
- `HybridRetriever` opens the graph in the same folder as its vector index, so the two always
  belong to the same repo. With no graph it still falls back to vector-only search with a
  warning. The evaluation still stops instead.

**Faster scoring of graph results** (`hybrid_retriever.py`). A function over 1,500 characters
has no vector of its own, only its parts do. Today the model therefore embeds the names of
such results one at a time, for every question. With more links there are more of them. The
score will use the best matching part's stored vector instead:

| Names embedded per question (median) | Click | pytest |
|---|---|---|
| Today | 13 | 37 |
| Today's links, best part's vector | 1 | 4 |
| New links, best part's vector | 3 | 9 |

Each name took 0.1 s in my run and 0.2 to 0.4 s in the review's. File recall did not change.

### 4.5 Asking who calls what

Two options on the existing command line tool, for the repo loaded with `run_ingestion.py`
(example output, details invented):

```
> python run_query.py --callers echo
echo   src/click/utils.py:219
  called by
    prompt          src/click/termui.py:77
    Context.show    src/click/core.py:640

> python run_query.py --impact echo
  1 step    12 places in 5 files
  2 steps   31 places in 8 files
  3 steps   44 places in 11 files
```

If a name matches several definitions, list them and ask for `file.py:name`. If nothing
matches, say so. Neither option needs the search model or an LLM. Each answer also says how
many calls in the repo were not resolved, because the list may be incomplete.

### 4.6 Removing Neo4j

- Remove the settings, the package, the web app's connection check and the tests that need a server.
- `/api/stats` returns `graph` instead of `neo4j`. The status pill shows "Connected" or
  "No graph: load this repo again".
- The web graph view reads from the graph file through a `GraphStore` method.
- Update `README.md`, `.env.example` and the messages that mention Neo4j.
- **Not touched:** the user's Neo4j database, the `neo4j-install` folder and the `.env` file.
- Repos loaded before this must be loaded again to get a graph. Until then, repos in the web app
  still answer from vector search; repos loaded from the command line must be loaded again.

## 5. How we know it works

Changes are made and measured in this order, so each effect is visible separately. The
comparison is the saved results of 2026-12-29: 15 Click and 15 pytest questions.

| Step | Change | Must hold before going on |
|---|---|---|
| 0 | Keep the baseline safe | Done: `data/baseline_2026-12-29/` holds the indexes, the runner and the link prototype. `evaluation_results/click_rerun_20261229_055903.json` and `pytest_rerun_20261229_060216.json` hold chunk ids and scores |
| 1 | SQLite with the old linking rules, Neo4j removed | Same chunks and scores (4 decimals) for all 30 questions as saved. Any difference must be a tie in score |
| 2 | New parser with the language table, Python only | Python chunks identical to before |
| 3 | Best part's vector for scoring | File recall at 10 no lower than today: Click 0.789, pytest 0.600 |
| 4 | Exact links: imports, base classes, followed calls, calls outside functions, no overload stubs. Then the caller and impact commands | Same check, plus the link checks below |
| | **Self-testing is designed and built here** | |
| 5 | Links from declared types | Same check, reported separately |
| 6 | JavaScript, TypeScript, Java | Tests on small sample projects, then one real repo per language |

The indexes in `data/faiss_index/` are from April and must not be used for this comparison:
they share only 582 of Click's 1,069 chunks with the current code.

**What a throwaway test already shows** (file recall at 10, same questions and indexes):

| | Click | pytest |
|---|---|---|
| Vector search only | 0.722 | 0.533 |
| Today's graph (matches the saved chunks and scores on all 30) | 0.789 | 0.600 |
| Today's graph, outside packages dropped | 0.756 | 0.533 |
| Steps 3 and 4 as designed here | 0.789 | 0.600 |
| The same, outside packages dropped | 0.789 | 0.533 |

So steps 3 and 4 are expected to leave file recall as it is, and a drop would point to a
mistake. The chunks or scores behind it do change for 14 of the 30 questions.

- **Are the links right?** Check 150 random cross-file links per language by reading the code.
  At least 143 (95%) must be right. That would put the true accuracy between about 91% and
  98%; checking only 50 would leave it anywhere from 87% to 99%.
- **Are links missing?** The calls the prototype recovers (179 in Click, 616 in pytest) must be
  found, or each missing one explained. Also read 50 unresolved calls whose name exists in the
  repo and count how many should have been linked.
- **Tests per language:** definitions, each import form, re-exports, base classes, an
  ambiguous name that must give no link, and a file with broken syntax.
- **Storage tests:** two repos side by side, also from the command line; a failed load and
  `--skip-graph` leave no graph; missing file; impact of a class includes callers of its methods; caller and impact answers on a small known graph.
- **Speed on pytest:** building the graph under 10 seconds without embeddings, and a graph
  lookup under 50 ms.

If step 3, 4 or 5 lowers recall, the result is reported and the user decides. We do not tune
until the 30 questions look good: they are too few, and deciding when the graph helps is
self-testing's job.

## 6. Risks

| Risk | Answer |
|---|---|
| The graph may help search little. Published studies disagree, and exact links changed file recall on none of our 30 questions | We do not claim it helps. Self-testing can turn the graph off per repo |
| The search model may be weaker in some languages | Not measured in this document. Self-testing measures it using past fixes |
| 30 questions cannot prove a small gain | Reported as wins and losses, never as proof |
| More links may add noise around popular functions | Merge rules are unchanged, so the graph still cannot displace the top half of the vector results |

## 7. Left to the builder

- How the language table is laid out, and the shape of the raw references
- Class and function names not given above
- Which real JavaScript, TypeScript and Java repos to use. Downloading them, and installing
  the three packages, needs the user's OK first

## 8. Room for later parts

| Later | What makes it easy |
|---|---|
| Self-testing | `parse_repository` works on any folder, so an older copy of a repo can be loaded beside the current one |
| MCP server | `callers`, `impact` and search are plain functions it can call |
| Updating one file | Links are found by their source chunk, and chunks by file. Links pointing into the file must be resolved again |
| More languages | One table entry, one import rule, one sample project |
| Checked links (SCIP) | They would fill the same `link` table |
| Another database | All SQL is in one file |

## 9. Changes after the review

| Review point | Result |
|---|---|
| Baseline only in a temp folder | Confirmed. Copied and checked (step 0) |
| Saved results hold only file paths | Not so. The two files named in step 0 hold chunk ids and scores for all 30 questions, so the step 1 check works |
| Command line repos replace each other; `--skip-graph` leaves an old graph | Confirmed. Sections 4.1 and 4.4 |
| Step 3 changed two things at once | Confirmed. Outside links now stay, so only one thing changes |
| More names embedded per question | Confirmed. Own step before the new links |
| Calls outside functions | Confirmed. Most are decorators (161 of 171 in Click, 55 of 77 in pytest), so those start at the decorated function |
| Impact of a class misses its methods' callers; overload stubs | Confirmed. Sections 4.3 and 4.4 |
| Definitions without a chunk | Confirmed, with lower counts. Listed as a known limit |
| Weak accuracy check; no check for missed links | Confirmed. Section 5 |
| Self-testing before the other languages | Adopted. Section 1 |
