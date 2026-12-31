# GraphCodeRAG

**Code search and a code graph for Python repositories**

Ask where something is in a Python codebase, who uses it, and what a change to it affects. Search mixes **three clues**: meaning, the same words, and past changes. A **code graph** answers the questions about uses. Everything is stored in a few files per repository.

> Built for AI for Engineers (Spring 2026) — Final Project

![Architecture](docs/graphcoderag_architecture_overview.jpg)

*The picture shows the first version. The graph is now stored in a SQLite file per repository, and search on the command line and in the MCP server no longer uses it.*

---

## Key Innovation

### Search with three clues

| Clue | What it looks at | Example for "why does the login time out?" |
|---|---|---|
| Meaning | An embedding model compares the question with every function and class | `check_session()`, although it shares no word with the question |
| Same words | The names and words in the code. `getUserName` also counts as get, user and name | `LOGIN_TIMEOUT = 30` |
| Past changes | Messages of earlier git commits, and the files they changed | The files of an older commit "Fix login timeout" |

Every clue makes its own ranking, and all three count the same. The first 5 results are the best pieces of code. The other 5 each come from a file that is not shown yet, where possible, because one change often needs several files.

Above the results, a line says whether **the first one** can be trusted: "sure" when all clues agree on its file, "not sure" when they do not. Projects with fewer than 10 files get no such line.

**In a final test on 64 real bug reports that were not used to build it, this found all changed files 52 times. The earlier search with the graph found them 44 times.** The very first result did not get better. See [Evaluation Results](#evaluation-results).

Mixing these clues is not a new idea: CodeNib and ContextSmith, for example, combined them before. What this project adds is a small version that runs on a laptop, tested on questions that were kept apart.

### A code graph for "who uses this?"

| Edge Type    | What It Captures              |
|-------------|-------------------------------|
| `IMPORTS`    | Cross-file dependencies       |
| `CALLS`      | Function call chains          |
| `CONTAINS`   | Class → method relationships  |
| `INHERITS`   | Class hierarchies             |
| `INSTANTIATES` | Where objects of a class are created |
| `DECORATES`  | Functions and classes under a decorator |
| `REFERENCES` | Names used without a call: type hints, `isinstance`, callbacks |

Links are followed exactly, across files: through imports, re-exports, `self`, `super()` and base classes. A link is stored only when the code shows where it leads.

**What the graph is good for:** answering "who uses this, and how?" and "what does a change affect?".

- In a random sample of 150 links between files in Click and pytest, all 150 were right. See [how this was checked](evaluation_results/link_accuracy_python.md).
- It did **not** clearly make search find more files, so the new search does not use it. On 148 real questions about 10 projects, 7 got better with the graph and 4 got worse, which can easily be chance.
- Calls on variables are not linked, because their type is not read yet. Every answer says how many calls could not be resolved.
- The website answers questions with the new search too. Its map and "What could break?" use the graph.

---

## Tech Stack

| Component        | Technology                                    |
|-----------------|-----------------------------------------------|
| Code Parsing     | Tree-sitter (AST extraction)                 |
| Code Graph       | SQLite, built into Python (one file per repo) |
| Vector Database  | **FAISS**                                    |
| Word search      | SQLite FTS5, built into Python               |
| Embeddings       | **nomic-ai/CodeRankEmbed** (768d, 137M params) |
| LLM              | Qwen 2.5 Coder 7B (local via Ollama)         |
| LLM Judge        | Gemini 2.0 Flash Lite (cross-model evaluator)|
| Frontend         | Vanilla JS + FastAPI (single-page app)        |
| Backend          | FastAPI (REST API)                            |
| AI coding tools  | MCP server (official Python SDK)              |

---

## Quick Start

### Prerequisites

- **Python 3.10+**
- **Ollama** with `qwen2.5-coder:7b-instruct` model pulled

### Setup

```bash
# 1. Clone the repository
git clone https://github.com/Lokeshloki1219/GraphCodeRAG.git
cd GraphCodeRAG

# 2. Create virtual environment
python -m venv venv
.\venv\Scripts\activate        # Windows
# source venv/bin/activate     # Linux/Mac

# 3. Install dependencies
pip install -r requirements.txt
# Optional, with an NVIDIA graphics card: embeds code several times faster (1.9 GB download)
pip install --no-deps "torch==2.11.0+cu130" --index-url https://download.pytorch.org/whl/cu130

# 4. Configure environment
# Copy .env.example to .env and fill in your settings
# Local mode is the default — no paid API keys needed

# 5. Start the local LLM
ollama serve
ollama pull qwen2.5-coder:7b-instruct
```

### Usage

```bash
# Load a Python repository: from GitHub, or from a folder on this computer
python run_ingestion.py --repo-url https://github.com/pallets/click
python run_ingestion.py --repo-path path/to/your/project
# Every repository keeps its own index and graph, in its own folder
# --repo-url downloads no history; it then prints the command that gets it, for the clue "past changes"
# Loading it again embeds only the code that changed

# Query the codebase (CLI)
python run_query.py --query "How does Click parse arguments?" --show-context
python run_query.py --interactive
python run_query.py --query "..." --repo click      # needed when several repositories are loaded

# Ask the code graph (no LLM and no embedding model needed)
python run_query.py --callers echo                  # who calls, creates, decorates with or refers to it?
python run_query.py --impact Context.invoke         # how much can a change to it affect?
python run_query.py --callers utils.py:echo         # when several files define the name

# Launch the Web UI (FastAPI)
uvicorn graphcoderag.app.api:app --reload --port 8000
# Then open http://localhost:8000

# How well does search work on your own repository? Tests it on up to 30 of its past changes
python run_selftest.py --repo click

# Compare the searches on 84 practice questions; needs an NVIDIA card and about 1 hour, can be stopped and continued
python -m graphcoderag.evaluation.benchmark --download    # once: at most 620 MB
python -m graphcoderag.evaluation.benchmark

# Run the fast tests (no model, no network)
python -m pytest tests/test_regressions.py tests/test_all.py tests/test_links.py tests/test_graph_store.py tests/test_cli.py tests/test_benchmark.py tests/test_mcp.py tests/test_mix.py tests/test_web_app.py
```

### Use it from an AI coding tool (MCP)

`run_mcp.py` is an MCP server: it lets tools like Claude Code load a repository, search it and ask its code graph. It runs on your computer and needs no Ollama and no API key. The code it finds is given to your AI tool, which sends it to its provider like any other file it reads. Setup for Claude Code, once, for all your projects (use the full paths on your computer):

```powershell
claude mcp add --scope user graphcoderag -- C:\path\to\GraphCodeRAG\venv\Scripts\python.exe C:\path\to\GraphCodeRAG\run_mcp.py
```

On Linux or Mac, the first path ends in `venv/bin/python`. Start Claude Code again in a Python project and ask, for example: "Load this repository with graphcoderag. Who uses `Context.invoke`, and what would a change to it affect?"

| Tool | What it does |
|---|---|
| `load_repository` | Loads a folder. Again after the code changed: only what changed is processed |
| `search_code` | Finds the 10 best pieces of code for a question, and says whether the first one can be trusted |
| `find_callers` | Who calls, creates, decorates with or refers to a function or class? |
| `find_impact` | What can a change to it affect, up to 3 steps away? |

For other tools, put this in their MCP settings. The last line names the folder that holds your projects:

```json
{
  "mcpServers": {
    "graphcoderag": {
      "command": "C:\\path\\to\\GraphCodeRAG\\venv\\Scripts\\python.exe",
      "args": [
        "C:\\path\\to\\GraphCodeRAG\\run_mcp.py",
        "C:\\path\\to\\your\\projects"
      ]
    }
  }
}
```

Good to know:

- **Which folders can be loaded:** only those inside the folders named in the setup. If none is named, only the project that is open in Claude Code. Repositories you loaded before, also with `run_ingestion.py`, can always be asked about.
- **Load the whole repository,** not the package folder inside it. Otherwise imports between its files are not followed and uses are missing.
- **Answers describe the code as it was when it was loaded,** and start with that time. They come from the index, so ask for a new load after larger changes.
- **Past changes need the git history,** with more than 20 commits. Without it, search uses the other two clues, and loading says so. Copies that an older version made with `--repo-url` have no history. This gets it, then load again: `git -C path/to/copy fetch --unshallow`
- **Ask in English.** Words in other alphabets are not matched with the words of the code. The word "parse" does not find the name `_parse`, only `_parse` does; the clue "meaning" can still find it.
- **The first search takes longer,** about 13 seconds on the test laptop, because the embedding model has to start. The very first one also downloads the model. Callers and impact do not need it.
- **Large repositories without a graphics card:** Claude Code stops a call that shows no progress for 30 minutes. Load a repository with more than about 9,000 pieces of code with `run_ingestion.py` the first time.
- **Test files are not loaded,** so uses in tests are not listed. Every answer about uses says so, and how many calls could not be resolved.

**Coming from an older version?** Load your repositories once more with `run_ingestion.py`. The command line and the MCP server only see repositories loaded that way with a recent version; anything older is embedded again completely, which can take minutes. If search says "Load it again", only the word index is missing or does not fit: that load keeps what was embedded and takes seconds. The web app still searches loads from before the code graph, but shows "No graph: load this repo again".

---

## Project Structure

```
GraphCodeRAG/
├── graphcoderag/                    # Core package
│   ├── config.py                    # Central configuration (paths, models, keys)
│   ├── ingestion/                   # Code parsing pipeline
│   │   ├── pipeline.py              # A folder in, chunks and links out
│   │   ├── history.py               # Past changes, read from git
│   │   ├── languages.py             # What differs per language (Python for now)
│   │   ├── file_scanner.py          # Walk and filter code files
│   │   ├── ast_parser.py            # Tree-sitter AST extraction
│   │   ├── code_chunker.py          # Function/class/module chunking + metadata
│   │   ├── dependency_extractor.py  # Calls, imports and base classes named in a file
│   │   └── link_resolver.py         # What those names lead to, across files
│   ├── storage/                     # Index and graph files
│   │   ├── embedding.py             # CodeRankEmbed embedding (singleton)
│   │   ├── faiss_store.py           # FAISS vector store + metadata indexes
│   │   ├── clue_store.py            # SQLite word index of the code and of past changes
│   │   └── graph_store.py           # SQLite code graph, callers and impact
│   ├── retrieval/                   # Search
│   │   ├── mix_retriever.py         # The new search: three clues, and sure or not sure
│   │   ├── vector_retriever.py      # Two-phase filtered + unfiltered search
│   │   ├── graph_retriever.py       # Multi-hop graph traversal (batched)
│   │   ├── hybrid_retriever.py      # The earlier search with the graph (comparison)
│   │   └── query_analyzer.py        # Query entity extraction for filtered search
│   ├── generation/                  # LLM answer generation
│   │   ├── generator.py             # Ollama (local) + Claude (cloud) backends
│   │   └── prompt_templates.py      # QA / Explain / Debug templates
│   ├── evaluation/                  # Comparative evaluation suite
│   │   ├── metrics.py               # MRR, Recall@K, Precision@K, NDCG, Hit Rate
│   │   ├── llm_judge.py             # Gemini cross-model judge (5-level rubric)
│   │   ├── baseline_rag.py          # Standard RAG baseline (character chunking)
│   │   ├── run_evaluation.py        # Evaluation orchestrator
│   │   ├── benchmark.py             # Practice and final test on real questions
│   │   ├── questions.py             # Where the questions come from, and their text
│   │   ├── git_versions.py          # Read an old version without touching the checkout
│   │   └── swebench_runner_v2.py    # SWE-bench runner (4-way, all 4 repos)
│   └── app/                         # Web interface
│       ├── api.py                   # FastAPI REST backend (security hardened)
│       ├── workspace_manager.py     # Workspace management
│       └── static/                  # Frontend SPA
│           ├── index.html           # Main HTML shell
│           ├── styles/              # CSS stylesheets (6 files)
│           └── scripts/             # Modular JS (13 files)
├── scripts/
│   ├── check_search.py              # Compare search with saved results
│   └── compute_final_metrics.py     # Generate presentation tables (7 metrics)
├── tests/
│   ├── test_regressions.py          # Fast offline regression tests
│   ├── test_all.py                  # Parser, chunker and link tests
│   ├── test_links.py                # Which links must and must not be made
│   ├── test_graph_store.py          # The SQLite graph file
│   ├── test_cli.py                  # The command line tools
│   ├── test_benchmark.py            # Benchmark, old versions and self-test
│   ├── test_mcp.py                  # The MCP server
│   ├── test_mix.py                  # The new search, its word index and its label
│   ├── conftest.py                  # Settings for all tests
│   ├── test_two_tier.py             # Parent/child chunks (needs the embedding model)
│   ├── test_retrieval.py            # Live check (needs a loaded repo)
│   ├── test_metadata_retrieval.py   # Integration test suite (13 tests)
│   └── test_hybrid_metadata.py      # Hybrid retrieval test (needs a loaded repo)
├── evaluation_results/              # Saved evaluation runs, link accuracy check
├── run_ingestion.py                 # CLI: ingest a repository
├── run_query.py                     # CLI: questions, callers, impact
├── run_selftest.py                  # CLI: test search on your own past changes
├── run_mcp.py                       # MCP server for AI coding tools
└── requirements.txt                 # Python dependencies
```

---

## Evaluation Results

**Does the new search find all the files a fix needs more often than the search with the graph? Yes.** On 64 real bug reports it was better on 10 and worse on 2. Chance alone gives a split at least this uneven in about 4 of 100 cases (exact sign test, p = 0.039; the limit set before the test was 5 in 100). Both searches were right on 42 questions and wrong on 10.

These 64 questions come from four projects that were held back: they were not used to build the new search (only in the earlier comparison below), and it was tested on them once, in December 2026, on an RTX 4050 laptop. None failed. Every result is in [benchmark_exam_64.jsonl](evaluation_results/benchmark_exam_64.jsonl).

**What did not get better:**

- **The first result alone.** It held all changed files 34 times, with the graph 37 times.
- **The exact functions.** All changed functions were found 18 times, with the graph 21 times.
- **The clue "past changes" shows no clear gain of its own.** With it, search found all changed files on 52 questions, without it on 50 (3 better, 1 worse, p = 0.625). Most of the gain comes from the other parts of the new search.

These differences can easily be chance (p = 0.648 for each of the first two). So the claim is only this: all the needed files are among the 10 results more often.

### All numbers of the final test

Only the question above was tested. The rest is for information.

| Found in the first pieces of code, 64 questions | Plain text | Code only | With graph | New, without past changes | New search |
|:---|:---:|:---:|:---:|:---:|:---:|
| All changed files, first 1 | 30 (47%) | 37 (58%) | 37 (58%) | 35 (55%) | 34 (53%) |
| All changed files, first 5 | 37 (58%) | 41 (64%) | 41 (64%) | 44 (69%) | 42 (66%) |
| **All changed files, first 10** | 41 (64%) | 44 (69%) | 44 (69%) | 50 (78%) | **52 (81%)** |
| At least one changed file, first 1 | 32 (50%) | 39 (61%) | 39 (61%) | 36 (56%) | 35 (55%) |
| At least one changed file, first 5 | 38 (59%) | 43 (67%) | 43 (67%) | 45 (70%) | 44 (69%) |
| At least one changed file, first 10 | 42 (66%) | 45 (70%) | 46 (72%) | 51 (80%) | 53 (83%) |
| All changed functions, first 10 | - | 20 (31%) | 21 (33%) | 22 (34%) | 18 (28%) |

- **Plain text** cuts files into pieces of equal length. **Code only** cuts them into functions and classes. **With graph** adds linked code to that.

All changed files in the first 10 pieces, per project:

| Project | Questions | Plain text | Code only | With graph | New search |
|:---|:---:|:---:|:---:|:---:|:---:|
| yt-dlp | 27 | 25 | 24 | 25 | 25 |
| diffusers | 17 | 5 | 8 | 8 | 10 |
| modin | 12 | 7 | 6 | 5 | 10 |
| keras | 8 | 4 | 6 | 6 | 7 |

**Can the label be trusted?** "Sure" was right 12 of 13 times (92%), "not sure" 23 of 51 times (45%). Right means that the first result is in a file that the fix changed. On these projects it said "sure" for only 13 of the 64 questions.

### Practice

The new search was built with the other 84 questions, so its numbers there prove nothing: 74 with all changed files in the first 10, and 59 with the graph. They are in [benchmark_practice_84.jsonl](evaluation_results/benchmark_practice_84.jsonl).

### The earlier comparison: does the graph help search?

**There is no clear difference.** On all 148 questions, the graph made 7 better and 4 worse (p = 0.549). All changed files were in the first 10 pieces for 79 questions with plain text, 100 with code only and 103 with the graph. Every result is in [benchmark_148.jsonl](evaluation_results/benchmark_148.jsonl).

### How it was tested

- **Questions:** 148 in all, 84 for practice and 64 for the final test. They are 15 about Click, written by hand; 15 pytest bugs from SWE-bench Lite; and 118 GitHub issues from [Loc-Bench](https://arxiv.org/html/2503.09089v1), from all its projects with at least 8 questions and under 150 MB on GitHub. The question is the issue's title and text without the issue form, cut at 500 characters.
- **Version:** each bug is searched in the code as it was just before its fix. The Click questions use the current code.
- **Past changes** are only those from before the bug's fix.
- **Right** means that every file the real fix changed is among the first 10 pieces of code.
- **Equal chances:** the search with the graph sometimes finds fewer than 10 pieces (2 of the 64 questions). There, only as many pieces of the new search count for the main question.
- **One question, asked once.** The question, the limit of 5 in 100 and the settings were fixed before the final test.

### What to know about these numbers

- Showing more different files raises "all changed files" almost by itself. That is part of the gain.
- Half of the gain comes from one project: 5 of the 10 better answers are for modin. Without modin it is 5 better and 2 worse, which is no clear difference (p = 0.453).
- Only 3 of the 64 questions need more than one file, so the final test says little about large changes.
- The tables of May 2026 are gone, because they searched pytest bugs in code where they were already fixed. The new scores can be lower for that reason, and cannot be compared with the old ones.
- Four diffusers questions share one text but have different answers, so no method can get them all right.
- In one sqlglot question (4434), Loc-Bench lists only some of the files that the fix changed.
- Code outside functions and classes that is longer than 1,500 characters, such as a long table of constants, cannot be found by its meaning yet. The new search can still find it by its words and past changes.
- The embedding model may have seen these projects in training. That can raise the scores of every method.
- **No untouched questions are left.** yt-dlp, diffusers, modin and keras were held back for the final test and are used up now. A later change to the search needs new questions to confirm a gain.

### Test it on your own repository

`python run_selftest.py --repo <name>` takes the newest changes in the repository's git history, uses each title as a question and checks whether search finds the files that were changed. It never touches your files or branch. Repositories loaded from a GitHub address come without their history; the command then shows how to get it. For each question, search only knows the changes made before it. 30 questions give a rough picture, not a comparison of two searches.

---

## Configuration

All settings are controlled via a `.env` file:

```env
# Free local mode (default — no API keys needed)
USE_LOCAL_LLM=true
LOCAL_LLM_MODEL=qwen2.5-coder:7b-instruct

# Gemini (for LLM-as-Judge evaluation)
GEMINI_API_KEY=your-key-here
JUDGE_MODEL=gemini-2.0-flash-lite

# Optional: paid cloud APIs
# ANTHROPIC_API_KEY=sk-ant-...
# OPENAI_API_KEY=sk-...
```

---

## Security Hardening

The production deployment includes the following security measures:
- **CORS**: Restricted to `localhost:8000` origins only
- **SSRF Prevention**: Repository URL ingestion validates against an allowlist
- **Path Traversal**: File content API only serves files inside the active workspace's repo
- **XSS Mitigation**: DOMPurify sanitizes all LLM output; HTML-escaping on names, paths and search results
- **Exception Safety**: Error details go to the server log, not to the browser

---

## License

Academic project — AI for Engineers, Spring 2026.
