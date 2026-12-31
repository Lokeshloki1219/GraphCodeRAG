# MCP Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An AI coding tool can load a Python repo, search it, and ask its code graph who uses a function and what a change to it affects.

**Architecture:** One new file, `run_mcp.py`, holds four small tools that call the existing loading, search and graph functions. The text of the two graph answers moves out of the printing code in `run_query.py`, so the command line and the server share it.

**Tech Stack:** Python 3.10, `mcp` 2.3 (`MCPServer`, and `Client` for tests), pytest. Nothing else is new.

**Spec:** `docs/superpowers/specs/2026-12-30-mcp-server-design.md`

## Global Constraints

- Work on branch `claude/nice-swirles-ed9544`, which starts from `faster-loading-and-tests`. Commit after each task. Never push, open a pull request or merge.
- `git add` files by name only. Never read, print or commit `.env` or `test_neo4j.py`.
- Never touch the main folder's files or its `data/faiss_index/`. The real check uses this worktree's own `data/`.
- Ranking, chunking and search settings do not change. What the command line prints does not change.
- No text may say that the graph improves search.
- `requirements.txt` gets `mcp>=2.3,<3`.
- `python` below is `venv/Scripts/python.exe` in the main folder.
- `FAST` = the six test files of the README plus `tests/test_mcp.py`, run in groups at the same time. 233 tests pass before this work.

## Review Focus

Inputs the spec implies but does not test. Each is pinned in the task named.

1. A load fails halfway: the tool gives the reason and the server keeps running (Task 2).
2. A repo holds a linked file that leads outside the allowed folders: nothing is loaded (Task 2).
3. A network path (`\\server\share`): refused before the computer contacts that server, because Windows would send it the user's sign-in details (Task 2).
4. The AI calls two tools at the same moment: both answers are right (Task 3).
5. A function with hundreds of users: the answer is cut and says how many places are missing (Task 3).

## File Structure

| File | Responsibility |
|---|---|
| `run_mcp.py` | New: the server, its four tools, which folders are allowed |
| `run_query.py` | The text of the graph answers, apart from printing it |
| `run_ingestion.py` | Returns everything that was parsed, not only the pieces |
| `tests/test_mcp.py` | New: all four tools through the SDK's client |
| `requirements.txt`, `README.md` | The SDK, and how to set it up |

---

### Task 1: Let other code use the graph answers and the load result

**Files:** Modify `run_query.py:211-291`, `run_ingestion.py:40-125`. Test: `tests/test_cli.py`.

**Interfaces, produced:**
- `run_query.graph_answer(folder, target: str, lines) -> str`. `lines(graph, definition)` gives lines of text. Raises `ValueError` (unknown name, or several definitions) or `GraphNotLoaded`, with the text the command line prints today.
- `run_query.callers_lines(graph, definition)` and `run_query.impact_lines(graph, definition)`: generators of lines. The hint "Use --impact." stays in `show_callers`.
- `run_ingestion.run_ingestion(...) -> ParsedRepo`, also when no code was found.

- [ ] **Step 1:** In `test_an_empty_folder_does_not_erase_the_previous_load`, expect `run_ingestion.run_ingestion(repo).chunks == []`. Add:

```python
def test_a_graph_answer_can_be_used_without_printing(tmp_path, capsys):
    run_ingestion.run_ingestion(_repo(tmp_path / "app"))
    folder = Path(faiss_store.FAISS_INDEX_DIR) / pick_cli_repo()
    capsys.readouterr()
    text = run_query.graph_answer(folder, "help", run_query.callers_lines)
    assert "run   app.py:5" in text and capsys.readouterr().out == ""
    with pytest.raises(ValueError, match='named "nope"'):
        run_query.graph_answer(folder, "nope", run_query.callers_lines)
```

- [ ] **Step 2:** Run `tests/test_cli.py`. Expected: those two fail.
- [ ] **Step 3:** Move the code. `_ask_graph` prints what `graph_answer` returns, or the error's text.
- [ ] **Step 4:** Run `tests/test_cli.py tests/test_benchmark.py`. Expected: all pass, with no other test changed.
- [ ] **Step 5:** Commit `run_query.py run_ingestion.py tests/test_cli.py`.

### Task 2: The server and `load_repository`

**Files:** Create `run_mcp.py`, `tests/test_mcp.py`. Modify `requirements.txt`.

**Interfaces, produced:**
- `run_mcp.mcp: MCPServer`, named `graphcoderag`. `run_mcp.FOLDERS: list`, filled from the command line by `main()`.
- `load_repository(path: str) -> str`
- `_working()`: a context manager for every tool. One call at a time; printed text goes to stderr; every error becomes a `ToolError` with its message in the words of these tools.
- Test helper `call(tool, **arguments) -> (is_error, text)` through `Client(run_mcp.mcp)`.

**Rules:**
- Allowed: `FOLDERS`, else `CLAUDE_PROJECT_DIR`, else nothing.
- Check the path as written first (`os.path.abspath`, which does not touch the disk or network), then the real path (`resolve`), then the real path of every file from `scan_repository`.
- A failed load ends in `sys.exit(1)`; the reason is the exit's `__context__`.

- [ ] **Step 1:** Write the failing tests: `test_loading_says_what_was_stored` (name, file, piece and link counts; stdout stays empty), `test_a_file_that_cannot_be_read_is_named`, `test_only_allowed_folders_are_loaded` (outside, `..`, a named folder replaces the open project, none allowed), `test_a_network_path_is_refused_before_it_is_opened` (`Path.resolve` must not be called with it), `test_a_link_to_a_file_outside_is_refused` (`scan_repository` replaced, as Windows needs special rights to make links), `test_a_failed_load_gives_the_reason`, `test_a_folder_without_python_code`, `test_a_missing_folder`, `test_the_tools_say_what_they_do` (four tools once Task 3 is done; only loading is not read-only; every input has a description).
- [ ] **Step 2:** Run them. Expected: `No module named 'run_mcp'`.
- [ ] **Step 3:** Write the server with this one tool.
- [ ] **Step 4:** Run them. Expected: pass.
- [ ] **Step 5:** Commit `run_mcp.py tests/test_mcp.py requirements.txt`.

### Task 3: `search_code`, `find_callers`, `find_impact`

**Files:** Modify `run_mcp.py`, `tests/test_mcp.py`.

**Interfaces, produced:** `search_code(question: str, repo: str = "") -> str`, `find_callers(name: str, repo: str = "") -> str`, `find_impact(name: str, repo: str = "") -> str`.

**Rules:**
- First line: `Repository: <name>   <folder>   loaded <YYYY-MM-DD HH:MM>`. The time is that of the file the answer comes from (`metadata.json` or `graph.sqlite`).
- Search calls `HybridRetriever.retrieve(question)` with its defaults and keeps its order. At most `MAX_CODE = 1500` characters of each result.
- Callers and impact list at most `MAX_PLACES = 100` places, then `... and N more places`. Impact also says that it follows uses up to 3 steps.
- Both end with the count of unresolved calls and "Test files are not loaded, so uses in tests are not listed."
- A damaged or missing index is an error that says to load the repo again, not "nothing found".

- [ ] **Step 1:** Write the failing tests: `test_search_gives_the_same_results_as_the_command_line` (names in the order of `HybridRetriever`), `test_long_code_is_cut_and_says_so`, `test_callers`, `test_callers_of_a_class_point_to_impact`, `test_impact_names_the_places`, `test_many_callers_are_cut_and_counted`, `test_several_repos_must_be_chosen`, `test_no_repo_is_loaded`, `test_unknown_and_unclear_names`, `test_a_repo_without_a_graph` (search works, callers says load again), `test_a_damaged_index_is_not_called_empty`, `test_two_calls_at_once` (the model loader is entered once at a time). No error may contain `run_ingestion.py`, `--repo` or `--impact`.
- [ ] **Step 2:** Run them. Expected: unknown tool.
- [ ] **Step 3:** Write the three tools.
- [ ] **Step 4:** Run `FAST`. Expected: all pass.
- [ ] **Step 5:** Commit `run_mcp.py tests/test_mcp.py`.

### Task 4: Real check, README, reviews

**Files:** Modify `README.md`, both documents of this part.

- [ ] **Step 1:** From a script in the scratch folder, start `run_mcp.py` as its own program through the SDK's `Client`, with the real model. Load a small repo, search it, ask for callers and impact. Record how long the start and the first search take.
- [ ] **Step 2:** Check that Claude Code can connect to it, without changing the user's settings: `claude mcp add` is not run for them.
- [ ] **Step 3:** README: what it is, the setup command, the JSON block for other tools, allowed folders, the slow first search, large repos without a graphics card, test files, the new file in the project tree and in the test command.
- [ ] **Step 4:** Review the whole change with the ecc Python and security skills and the ponytail review. Fix what is real.
- [ ] **Step 5:** Run `FAST` once more and commit by name.
