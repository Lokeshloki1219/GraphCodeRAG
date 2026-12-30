# Faster Loading and Real Tests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Loading a repo again embeds only what changed, search is tested on 148 real questions in the right code versions, and one command shows how well search works on the user's own repo.

**Architecture:** `FaissVectorStore.replace` keeps vectors by a hash of the embedded text. `git_versions.write_version` writes any old version of a repo into a temporary folder. The benchmark and the self-test are both built on these two.

**Tech Stack:** Python 3.10, FAISS, git, pytest, standard library. No new packages.

**Spec:** `docs/superpowers/specs/2026-12-29-faster-loading-and-real-tests-design.md`

## Global Constraints

- New branch `faster-loading-and-tests`, started from `code-graph-foundation`. Commit after each task. Never push or merge: pull request 1 stays as it is until the user asks.
- Never `git add -A`. Not part of this work: `EVALUATION_REPORT_FINAL`, `GraphCodeRAG_M2_T04__final_PPT.pptx`, the two `GraphCodeRAG_Project_Document*.docx`, `show_results.py`, `evaluation_results/click_rerun_20261229_051837.json`, `evaluation_results/pytest_rerun_20261229_054640.json`.
- Do not touch `.env`, `neo4j-install/`, the Neo4j database, `data/baseline_2026-12-29/` or existing folders in `data/faiss_index/`. Live checks set `config.FAISS_INDEX_DIR` to a temporary folder before `faiss_store` is imported, as `scripts/check_search.py` does.
- Python chunks, ranking and search settings do not change.
- **Ask the user before the Loc-Bench download** (Task 5): about 620 MB at most from GitHub and 3 MB from Hugging Face, into `data/benchmark/`.
- Loc-Bench question texts are never committed or written into a result file.
- Use the project's Python, `venv/Scripts/python.exe`, shortened to `python` below. The default one cannot use the graphics card.
- `FAST` = `python -m pytest tests/test_regressions.py tests/test_all.py tests/test_links.py tests/test_graph_store.py tests/test_cli.py tests/test_benchmark.py -q` (`test_benchmark.py` exists from Task 2 on). It passes at the end of every task: 164 tests today, plus the new ones.

## Review Focus

Inputs the spec implies but does not test. Each is pinned in the task named.

1. The program stops between saving the two files during the *first* load after the upgrade, when the old details file has no checksum yet: it is still noticed (Task 1).
2. The web chat on a damaged index says "load it again". It does not let the LLM answer without code (Task 1).
3. The user's repo has uncommitted work, a partial checkout (sparse) or a loaded folder that is only part of the git repo: old versions are complete, and nothing of the user's changes (Tasks 2 and 6).
4. A benchmark run is continued after the search code changed: it refuses, so old and new results never mix (Task 4).
5. One question fails (git, parsing, no links): the run goes on, the question is listed, and it is tried again next time (Task 4).

## File Structure

| File | Responsibility |
|---|---|
| `graphcoderag/storage/faiss_store.py` | Fingerprints, checksum, `replace` |
| `run_ingestion.py`, `graphcoderag/app/api.py`, `graphcoderag/evaluation/swebench_runner_v2.py` | Use `replace` |
| `graphcoderag/ingestion/file_scanner.py` | `is_code_file` split out of `scan_repository` |
| `graphcoderag/evaluation/git_versions.py` | New: write an old version into a folder |
| `graphcoderag/evaluation/questions.py` | New: the 148 questions and their text |
| `graphcoderag/evaluation/metrics.py` | Adds `all_found` and `sign_test` |
| `graphcoderag/evaluation/benchmark.py` | New: run the questions, save, report |
| `run_selftest.py` | New: pick commits, run, report |
| `tests/test_benchmark.py` | New: Tasks 2 to 6. Task 1 uses `test_regressions.py` and `test_cli.py` |

---

### Task 1: Keep the vectors of unchanged code

**Files:** Modify `faiss_store.py`, `run_ingestion.py:70-79`, `api.py:300-320,361-366,443-448`, `swebench_runner_v2.py:82-88`. Test: `tests/test_regressions.py`, `tests/test_cli.py`.

**Interfaces:**
- Produces: `FaissVectorStore.replace(self, chunks: list, batch_size: int = 8) -> Tuple[int, int]` (embedded, kept). `FaissVectorStore.damaged: bool`.
- `add_chunks` and `clear` stay: the live tests use them.

- [x] **Step 1: Create the branch and commit what is already written**

```bash
git switch -c faster-loading-and-tests
git add README.md docs/superpowers/specs/2026-12-29-faster-loading-and-real-tests-design.md docs/superpowers/plans/2026-12-29-faster-loading-and-real-tests.md
git commit -m "docs: Design and plan for faster loading and real tests"
```

- [x] **Step 2: Write the failing tests** in `tests/test_regressions.py` (existing helpers `_parse`, `fake_embed`, fixture `sandbox`). `_store()` is `faiss_store.FaissVectorStore("t")`. `embedded` is a fixture that wraps `faiss_store.embed_texts` and collects every text it receives.

```python
def test_loading_again_embeds_only_new_text(embedded):
    chunks, _ = _parse("def a():\n    pass\n\ndef b():\n    pass\n")
    assert _store().replace(chunks) == (len(chunks), 0)
    embedded.clear()
    assert _store().replace(chunks) == (0, len(chunks)) and embedded == []

    # b changed, a only moved down: the vector stays, the line number is new
    changed, _ = _parse("\n\ndef a():\n    pass\n\ndef b():\n    return 1\n")
    new, kept = _store().replace(changed)
    assert new == len(embedded) and all("return 1" in t for t in embedded) and kept
    store = _store()
    fresh = faiss_store.FaissVectorStore("fresh"); fresh.replace(changed)
    assert store.chunk_ids == fresh.chunk_ids and store.metadata == fresh.metadata
    assert np.allclose(store.index.reconstruct_n(0, store.count()), fresh.index.reconstruct_n(0, fresh.count()))
```

More tests, one behaviour each:

| Test | Asserts |
|---|---|
| `test_a_renamed_file_is_embedded_again` | same source under another path: kept is 0 |
| `test_another_model_embeds_everything` | `faiss_store.SFR_EMBEDDING_MODEL` patched to `"other"`: kept is 0 |
| `test_removed_code_is_dropped` | `replace` with the first chunk only: `count() == 1`, `metadata` has one entry |
| `test_an_old_index_is_searchable_and_embeds_once` | delete `fingerprints` and `index_sha256` from `metadata.json`: `search` finds something, `damaged` is False, next `replace` keeps 0, the one after embeds 0 |
| `test_a_failed_embedding_keeps_the_saved_index` | `embed_texts` raises: both files are byte for byte as before |
| `test_a_crash_between_the_two_files_is_noticed` | parametrized over a new and an old-style details file. `os.replace` raises on its second call during `replace`. A new store is `damaged`, `count() == 0`, `search` returns `[]`; the next `replace` keeps 0 and clears `damaged` |
| `test_chat_on_a_damaged_index_asks_to_load_again` | damaged `ws_` index: `/api/chat` content contains `Load this repository again`, `LLMGenerator.generate` is never called; `/api/search` gives 409 |
| `test_evaluation_embeds_changed_code_with_the_same_lines` | `_sync_store` with chunks of equal id and other code: the changed text is embedded |

In `tests/test_cli.py`: `test_loading_again_says_what_was_kept`. The second `run_ingestion` of the same repo prints `Embedded 0 pieces, kept 2`.

- [x] **Step 3: Run them.** `python -m pytest tests/test_regressions.py tests/test_cli.py -q` Expected: the new tests FAIL (`replace` missing), the old ones pass.

- [x] **Step 4: Implement in `faiss_store.py`**
  - Fingerprint: `sha256(f"{SFR_EMBEDDING_MODEL}\0{chunk.to_embedding_text()}")`, hex. `self.fingerprints: List[str]`, in the order of `chunk_ids`, saved in `metadata.json` as `"fingerprints"`. Missing means `[]`.
  - `add_chunks` also appends fingerprints. If an old index has none, it pads with `""`, and `""` is never reused.
  - `replace` builds index, metadata and ids from the new chunks in chunk order, taking known vectors with `index.reconstruct`. It assigns the new state and saves only after embedding worked.
  - `_save` writes both `.tmp` files, puts the SHA-256 of the index file into the details as `"index_sha256"`, and then replaces **`metadata.json` first, `index.faiss` second**. With this order, a crash in between always leaves a new checksum beside an old index.
  - `_load`: if `index_sha256` is there and does not match the file, set `damaged = True`, start empty, and `logger.warning(f"The saved index of {name} is incomplete. Load the repository again.")`.

- [x] **Step 5: Use it.**
  - `run_ingestion.py`: `new, kept = vector_store.replace(all_chunks)`, print `Embedded {new:,} pieces, kept {kept:,}` in place of the two lines there now.
  - `api.py`: `vs.replace(repo.chunks)`. In chat, a damaged store returns `{"role": "assistant", "content": "The saved index is incomplete. Load this repository again.", "trace": {}}` before anything is searched. In `/api/search`, `HTTPException(409, "The saved index is incomplete. Load this repository again.")`, raised outside the `try` that turns errors into 500.
  - `_sync_store`: always `replace`, and print both numbers.

- [x] **Step 6: Run `FAST`.** Expected: all pass.

- [x] **Step 7: Check on real code**, the two repos at the same time.
  - `python scripts/check_search.py click --exact` and the same for `pytest`. Expected: recall unchanged, and the same output as the code before this task. (8 of 45 lists differ from the saved results in both repos; the code before this task gives the same 8.)
  - A throwaway script, with indexes in a temporary folder: load, load again, compare. Expected: the second load embeds 0. Then change one line and load once more. Expected: the vectors differ from a fresh load by less than 0.00001 in every number, and the 15 questions return the same top 10.

- [x] **Step 8: Commit** `feat: Embed only the code that changed`

### Task 2: Old versions of a repo

**Files:** Create `graphcoderag/evaluation/git_versions.py`, `tests/test_benchmark.py`.

**Interfaces:**
- Produces: `git(repo, *args, env: dict = None) -> str` (output, raises `CalledProcessError`). `write_version(repo, commit: str, folder) -> Path` returns `folder/"code"`. Calling it again with the same folder changes only the files that differ.

- [ ] **Step 1: Write the failing tests.** Fixture `history`: a real git repo in `tmp_path` with three commits (add `app.py` and `old.py`; change `app.py`; delete `old.py`) and a `.gitattributes` with `old.py export-ignore`.

| Test | Asserts |
|---|---|
| `test_an_old_version_is_complete` | first commit: both files with their old text, also the export-ignored one |
| `test_the_same_folder_can_take_the_next_version` | first, then last commit: `old.py` is gone, `app.py` is new |
| `test_the_users_repo_is_untouched` | the repo has a changed file, a staged file and an untracked file. `git status --porcelain`, `rev-parse HEAD`, `symbolic-ref HEAD` and the bytes of `.git/index` are the same before and after, also when the call fails on an unknown commit |
| `test_a_sparse_checkout_still_gives_all_files` | after `git sparse-checkout set nothing`, the version is complete |
| `test_a_partial_copy_gets_its_files` | `git clone --filter=blob:none --no-checkout file://…` of `history`, with `uploadpack.allowFilter` set in the source: complete |

- [ ] **Step 2: Run them.** `python -m pytest tests/test_benchmark.py -q` Expected: FAIL, no module `git_versions`.

- [ ] **Step 3: Implement.** The one command, with `GIT_INDEX_FILE=<folder>/index` and `GIT_LFS_SKIP_SMUDGE=1` added to the environment:

```
git -C <repo> -c gc.auto=0 -c core.longpaths=true -c core.sparseCheckout=false
    -c core.fsmonitor=false -c submodule.recurse=false
    --work-tree=<folder>/code read-tree --reset -u <commit>
```

Not `checkout-index`: in a partial copy it downloads files one by one.

- [ ] **Step 4: Run the tests, then `FAST`.** Expected: all pass.
- [ ] **Step 5: Check** on `data/repos/pytest`: write the versions of the 15 bugs (`base_commit` in `data/swebench/swebench_lite_selected.json`) one after another into one temporary folder. Expected: every file in `relevant_files` exists in its version.
- [ ] **Step 6: Commit** `feat: Read old versions of a repo without touching it`

### Task 3: Questions and what counts as right

**Files:** Create `graphcoderag/evaluation/questions.py`. Modify `metrics.py`. Test: `tests/test_benchmark.py`.

**Interfaces:**
- Produces, in `questions.py`:
  - `@dataclass Question: id: str; repo: str; commit: str; created: int; text: str; files: List[str]; functions: List[str]`. `commit` is `""` for the code as it is. `functions` are `path.py:Class.method`, empty where unknown.
  - `clean_texts(texts: List[str]) -> List[str]`, called once per project.
  - `load_questions(locbench: Path = LOCBENCH) -> List[Question]`: Click 15, pytest 15 and, if the file exists, Loc-Bench 118.
  - `LOCBENCH = DATA_DIR / "benchmark" / "locbench.json"`, `LOCBENCH_REPOS` (the 8 names below).
- Produces, in `metrics.py`: `all_found(found: List[str], wanted: List[str]) -> bool` and `sign_test(better: int, worse: int) -> float`.

- [ ] **Step 1: Write the failing tests**

```python
def test_form_text_is_removed_and_the_title_stays():
    form = "\n\n### Checklist\n- [x] I searched\nDO NOT REMOVE OR SKIP THE ISSUE TEMPLATE\n<!-- hidden\nnote -->\n"
    texts = clean_texts([f"Title {i}{form}Real report {i}" for i in range(3)])
    assert texts == [f"Title {i} Real report {i}" for i in range(3)]

def test_a_line_in_two_questions_stays_and_text_ends_at_500():
    assert clean_texts(["A\nsame", "B\nsame"]) == ["A same", "B same"]
    assert len(clean_texts(["T\n" + "word " * 300])[0]) == 500

def test_the_same_title_three_times_stays():
    assert clean_texts(["Crash", "Crash", "Crash"]) == ["Crash"] * 3

def test_right_means_every_changed_file():
    assert all_found(["b.py", "x\\a.py"], ["x/a.py", "b.py"])
    assert not all_found(["b.py"], ["x/a.py", "b.py"])
    assert not all_found(["b.py"], [])

@pytest.mark.parametrize("better, worse, p", [(4, 0, .125), (6, 0, .03125), (15, 5, .0414), (5, 15, .0414), (3, 3, 1), (0, 0, 1)])
def test_sign_test(better, worse, p):
    assert sign_test(better, worse) == pytest.approx(p, abs=1e-4)
```

Also `test_locbench_rows_become_questions`: a made-up `locbench.json` with one row of a chosen project and one of another gives one question, with files taken from `edit_functions` without repeats.

- [ ] **Step 2: Run them.** Expected: FAIL on import.
- [ ] **Step 3: Implement.**
  - `clean_texts` rules, in order: remove `<!-- … -->` over several lines; keep the first line; drop later lines that are empty, match `^\s*([-*]\s*)?\[[ xX]\]`, start with `#`, or appear in 3 or more texts; join, collapse spaces, cut at 500.
  - `sign_test`: `n = better + worse`, `min(1, 2 * sum(comb(n, i) for i in range(max(better, worse), n + 1)) / 2**n)`, and 1 for `n == 0`.
  - `LOCBENCH_REPOS`: `yt-dlp/yt-dlp`, `dask/dask`, `huggingface/diffusers`, `tobymao/sqlglot`, `modin-project/modin`, `python/mypy`, `keras-team/keras`, `UKPLab/sentence-transformers`.
  - Loc-Bench `created` is `created_at` (milliseconds). For pytest it is the commit's own date, from `git show -s --format=%ct`. Click has none, so 0.
- [ ] **Step 4: Run `FAST`.** Expected: all pass.
- [ ] **Step 5: Commit** `feat: Clean question texts and an exact test for differences`

### Task 4: Run the benchmark, first on Click and pytest

**Files:** Create `graphcoderag/evaluation/benchmark.py`. Modify `swebench_runner_v2.py` (`ensure_baseline_ingested`, `ensure_ast_ingested`). Test: `tests/test_benchmark.py`.

**Interfaces:**
- Consumes: `write_version`, `git`, `load_questions`, `Question`, `all_found`, `sign_test`, and `retrieve_all_pipelines(query, baseline_col, ast_col, top_k)` as it is.
- Produces: `ensure_baseline_ingested(repo_key: str, path: str = None)`, `ensure_ast_ingested(repo_key: str, path: str = None)`; `path` defaults to `REPOS[repo_key]["path"]`. `run(questions, repos: Dict[str, Path], out: Path) -> None`. `report(rows: List[dict], total: int) -> str`.
- Command: `python -m graphcoderag.evaluation.benchmark [--repos click,pytest,sqlglot] [--out FILE] [--cpu]`. Default `--out` is `data/benchmark/results.jsonl`.

One line per question in `--out`:

```json
{"id": "...", "repo": "...", "commit": "...", "wanted": {"files": [], "functions": []},
 "found": {"A": [["path.py", "name"]], "B_vec": [], "B_hybrid": []}}
```

or `{"id": "...", "repo": "...", "error": "..."}`. The first line is `{"code": <git describe --always --dirty --abbrev=40 of this project>, "model": <name>}`.

- [ ] **Step 1: Write the failing tests** (sandbox fixture, `history` repo, no model)

| Test | Asserts |
|---|---|
| `test_each_question_is_searched_in_its_own_version` | one question on the first and one on the last commit: `old.py` can be found only in the first |
| `test_a_stopped_run_continues` | run 1 of 2 questions, then both: the first line for question 1 is unchanged, two rows in total |
| `test_a_failed_question_is_listed_and_tried_again` | unknown commit: an `error` row, the next question still runs; after the commit is corrected, a second run replaces the error |
| `test_results_of_other_code_are_not_mixed` | another `code` in line 1: `SystemExit` that names the file and says to choose another `--out` |
| `test_an_answer_outside_the_version_is_an_error` | wanted file not in the version: `error` row |
| `test_no_question_text_in_the_results` | the text of the question is not in the file |
| `test_without_a_graphics_card_it_stops` | `torch.cuda.is_available` patched to False: `SystemExit` naming `venv/Scripts/python.exe` and `--cpu`; with `--cpu` it runs |

And for the report, from made-up rows (`_rows(only_graph, only_code, both)`):

```python
def test_the_answer_comes_only_from_a_complete_run():
    rows = _rows(only_graph=6, only_code=0, both=10)           # 16 questions
    assert "clear difference: better with the graph (6 better, 0 worse, p = 0.031)" in report(rows, total=16)
    assert "no clear difference (4 better, 0 worse, p = 0.125)" in report(_rows(4, 0, 10), total=14)
    assert "No answer yet: 16 of 148 questions" in report(rows, total=148)
    assert "clear difference: worse with the graph" in report(_rows(0, 6, 10), total=16)
```

- [ ] **Step 2: Run them.** Expected: FAIL on import.
- [ ] **Step 3: Implement.**
  - Per project: one `tempfile.TemporaryDirectory(ignore_cleanup_errors=True)`, questions sorted by `created`, collections from `repo_key = "bench_" + <short name>`. Consecutive questions on the same commit are not loaded again.
  - Rows are appended and flushed at once. A question that is tried again replaces its error row when the file is read: the last row for an id counts.
  - `report`: the main question first (B_vec against B_hybrid, all wanted files in the top 10 pieces, limit p < 0.05). Failed questions count as run and are listed by id. Then a table for information: the three methods, all and at least one file, top 1, 5 and 10; functions in the top 10 for the questions that have them, `-` for plain text; one line per project.
- [ ] **Step 4: Run `FAST`.** Expected: all pass.
- [ ] **Step 5: Run it** on Click and pytest: `python -m graphcoderag.evaluation.benchmark --repos click,pytest --out data/benchmark/trial.jsonl`. Expected: 30 questions, 0 errors, "No answer yet: 30 of 148". Note the time per version. Stop it once in the middle and start it again.
- [ ] **Step 6: Commit** `feat: Test search in the version each bug was found in`

### Task 5: Loc-Bench and the main question

**Files:** Modify `benchmark.py`. Test: `tests/test_benchmark.py`. Create `evaluation_results/benchmark_148.jsonl`.

**Interfaces:**
- Produces: `python -m graphcoderag.evaluation.benchmark --download`; `clone(repo: str) -> Path` into `data/benchmark/repos/<owner>__<name>`.

- [ ] **Step 1: Write the failing tests.** `test_an_interrupted_clone_is_not_used`: `clone` works in `<name>.tmp` and renames at the end; a leftover `.tmp` folder is not taken for a clone. `test_download_says_what_and_how_much_first`: the text names GitHub, Hugging Face, 620 MB and `data/benchmark`, and is printed before the first download starts.
- [ ] **Step 2: Run, implement, run.** Clone with `git clone --filter=blob:none --no-checkout https://github.com/<repo>`. If a commit is missing: `git fetch origin <commit>`. The questions come from `https://datasets-server.huggingface.co/rows?dataset=czlll/Loc-Bench_V1&config=default&split=test`, 100 rows per call. Any count other than 118 stops with a message. Without `--download`, the benchmark runs what is there and says what is missing.
- [ ] **Step 3: Commit** `feat: Add 118 questions from Loc-Bench`. The code must not change after this until the full run is done: the results are tied to it.
- [ ] **Step 4: STOP. Ask the user for the download** (source, size, folder). Go on only after a yes.
- [ ] **Step 5: Download, then run sqlglot** (`--repos sqlglot`). Expected: 15 questions. Read a few results by hand: is the wanted file named in the form in which search returns it?
- [ ] **Step 6: The full run**, in the background, more than an hour. Expected: 148 rows, and an answer to the main question. If more than 7 questions (5%) failed, find the cause first and start again with a new `--out`.
- [ ] **Step 7: Save and commit.** Copy the results to `evaluation_results/benchmark_148.jsonl`. Check that no question text is in it: take 40 characters from the middle of every Loc-Bench text and look for them, 0 hits expected. Commit `test: Results of 148 questions`. **Do not tune anything in this plan, whatever the answer is.**

### Task 6: Self-test

**Files:** Create `run_selftest.py`. Modify `file_scanner.py`. Test: `tests/test_benchmark.py`.

**Interfaces:**
- Consumes: `git`, `write_version`, `pick_cli_repo`, `_source`, `ensure_ast_ingested(repo_key, path)`, `all_found`.
- Produces: `is_code_file(rel_path) -> bool` in `file_scanner.py`: the skip rules of `scan_repository`, which now calls it. In `run_selftest.py`: `@dataclass Change: commit: str; title: str; files: List[str]`, `pick_changes(repo: Path, limit: int = 30) -> List[Change]`, `main(argv=None) -> int`.
- Command: `python run_selftest.py [--repo NAME]`.

- [ ] **Step 1: Write the failing tests** for `pick_changes`, on a small git repo built from a table of (title, author, files, lines).

Skipped, one case each: `Upgrade ruff`, `Drop an accidental typo`, `Bump version to 2`, `Revert "Add x"`, `[pre-commit.ci] update hooks`, `docs: explain the cache better`, `Fix crash now` (3 words), an author with `[bot]`, 6 changed files, 4 changed lines, only a new file, only `tests/helper.py`, only `scripts/x.py`, `config: handle an empty value here` for `pkg/config/argparsing.py`, `Make runner stop on first error` for `pkg/runner.py`.

Kept: `Handle trailing comma in argument names` for `pkg/structures.py`; the same with a changed test file beside it, which is not in `files`; `Let pkg start without a home folder` for `pkg/structures.py`, because `pkg` holds all of the code.

And for `main`, with the sandbox fixture and `limit` questions from a repo with 12 fitting commits:

| Test | Asserts |
|---|---|
| `test_the_selftest_reports_and_changes_nothing` | prints `Testing search on 12 past changes`, three result lines `__ of 12`, `up to 28 points`. The bytes of the loaded index and graph, `git status`, `HEAD` and `.git/index` are unchanged |
| `test_stopping_halfway_changes_nothing` | `KeyboardInterrupt` in the third question: the same checks |
| `test_a_repo_without_history_gets_the_command` | a `--depth 1` clone: exit 1, prints `git -C "<path>" fetch --unshallow` |
| `test_too_few_changes` | 9 fitting commits: exit 1, says `9` and that 10 are needed |
| `test_a_folder_inside_a_git_repo` | loaded folder is `<repo>/backend`: paths are relative to `backend`, other folders are ignored |
| `test_not_a_git_repo` | exit 1 with a message, no traceback |

- [ ] **Step 2: Run them.** Expected: FAIL on import.
- [ ] **Step 3: Implement.**
  - History: `git -c core.quotepath=false log --no-merges --no-renames --relative --name-status --format=%x01%H%x02%an%x02%s -- .`. Changed lines come from `diff --numstat`, only for commits that pass the other rules, because this can download files in a partial copy.
  - Housekeeping titles, ignoring case. At the start, as a whole word (so that `Circular imports …` is not `ci`): `build(`, `chore`, `ci`, `style`, `docs`, `[docs]`, `bump`, `upgrade`, `release`, `prepare`, `merge`, `revert`, `[pre-commit`, `[automated`. Anywhere, as a word: typo(s), lint, linter, ruff, mypy, pylint, formatting, reformat, whitespace, spelling, docstring(s), changelog, comment(s), annotation(s).
  - Folders whose files never count: `tests`, `test`, `testing`, `docs`, `doc`, `scripts`, and everything `is_code_file` refuses.
  - Before the first question, copy the loaded index folder to a new collection `selftest_<name>` so that its vectors are reused, search in `folder/"code"/<git rev-parse --show-prefix>`, version `<commit>~1`, `retrieve(title, final_top_k=10)`. Delete the copy at the end, also after an error or Ctrl+C.
  - In a partial copy (`git config --get-regexp remote\..*\.promisor`), say before the start that git may download older files into the repo's `.git` folder.
  - Report text: as in section 6 of the spec, "off by up to" `round(98 / sqrt(n))` points. If there is no graph for a version, that change is left out and counted in one line.
- [ ] **Step 4: Run `FAST`.** Expected: all pass, also the scanner tests that exist today.
- [ ] **Step 5: Run it** on pytest, loaded from the command line into a temporary index folder. Expected: 30 changes. Read the 30 titles: none is housekeeping or names its file. `git -C data/repos/pytest status` is the same as before.
- [ ] **Step 6: Commit** `feat: Test search on the user's own past changes`

### Task 7: README, final checks

**Files:** Modify `README.md`.

- [ ] **Step 1: Replace the evaluation section.** The main question and its answer first, in plain words, then the table from `report`. Say how the questions were chosen, what "right" means, that the May 2026 tables are gone because they searched pytest bugs in code where they were already fixed, and that scores may be lower for that reason. Correct line 34 ("On our 30 questions…"). Add the two commands, the new files in the project tree, and one sentence that a second load embeds only changes. Mention the split into "improve" and "held back" projects for later tuning.
- [ ] **Step 2: Check every "Done when" line** of the spec, each with a command and its output. The one that needs its own run: reload pytest one commit later with `CUDA_VISIBLE_DEVICES=-1`. Expected: under 15 s without the start of the model.
- [ ] **Step 3: Run `FAST`, the live tests and `check_search.py` for both repos.** Known: `test_graph_retriever_by_chunk_id` gives an old error under pytest; it only works as a script.
- [ ] **Step 4: Commit** `docs: Show the new results`
