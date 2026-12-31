# GraphCodeRAG

**Graph-Enhanced Code Retrieval-Augmented Generation**

A hybrid RAG system that combines **AST-aware code chunking** with a **code graph** (one SQLite file per repository) to improve code retrieval quality over standard vector-only RAG approaches.

> Built for AI for Engineers (Spring 2026) — Final Project

![Architecture](docs/graphcoderag_architecture_overview.jpg)

*The picture shows the first version. The graph is now stored in a SQLite file per repository.*

---

## Key Innovation

Standard RAG only finds **semantically similar** code via vector cosine similarity. GraphCodeRAG also finds **structurally related** code by traversing knowledge graph edges:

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
- It does **not** clearly make search find more files. On 148 real questions about 10 projects, 7 got better with the graph and 4 got worse, which can easily be chance. See [Evaluation Results](#evaluation-results).
- Calls on variables are not linked, because their type is not read yet. Every answer says how many calls could not be resolved.
- Search follows every kind except `CONTAINS` and `REFERENCES`. References were not tried in search.

---

## Tech Stack

| Component        | Technology                                    |
|-----------------|-----------------------------------------------|
| Code Parsing     | Tree-sitter (AST extraction)                 |
| Code Graph       | SQLite, built into Python (one file per repo) |
| Vector Database  | **FAISS**                                    |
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

# Does the graph help search? 148 questions; needs an NVIDIA card and several hours, can be stopped and continued
python -m graphcoderag.evaluation.benchmark --download    # once: at most 620 MB
python -m graphcoderag.evaluation.benchmark

# Run the fast tests (no model, no network)
python -m pytest tests/test_regressions.py tests/test_all.py tests/test_links.py tests/test_graph_store.py tests/test_cli.py tests/test_benchmark.py tests/test_mcp.py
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
| `search_code` | Finds the code that fits a question |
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
- **The first search takes longer,** about 13 seconds on the test laptop, because the embedding model has to start. The very first one also downloads the model. Callers and impact do not need it.
- **Large repositories without a graphics card:** Claude Code stops a call that shows no progress for 30 minutes. Load a repository with more than about 9,000 pieces of code with `run_ingestion.py` the first time.
- **Test files are not loaded,** so uses in tests are not listed. Every answer about uses says so, and how many calls could not be resolved.

**Coming from an older version?** Load your repositories again. Older loads have no graph file: the web app still searches them, but shows "No graph: load this repo again". The command line tools only see repositories loaded with this version.

---

## Project Structure

```
GraphCodeRAG/
├── graphcoderag/                    # Core package
│   ├── config.py                    # Central configuration (paths, models, keys)
│   ├── ingestion/                   # Code parsing pipeline
│   │   ├── pipeline.py              # A folder in, chunks and links out
│   │   ├── languages.py             # What differs per language (Python for now)
│   │   ├── file_scanner.py          # Walk and filter code files
│   │   ├── ast_parser.py            # Tree-sitter AST extraction
│   │   ├── code_chunker.py          # Function/class/module chunking + metadata
│   │   ├── dependency_extractor.py  # Calls, imports and base classes named in a file
│   │   └── link_resolver.py         # What those names lead to, across files
│   ├── storage/                     # Index and graph files
│   │   ├── embedding.py             # CodeRankEmbed embedding (singleton)
│   │   ├── faiss_store.py           # FAISS vector store + metadata indexes
│   │   └── graph_store.py           # SQLite code graph, callers and impact
│   ├── retrieval/                   # Hybrid retrieval engine
│   │   ├── vector_retriever.py      # Two-phase filtered + unfiltered search
│   │   ├── graph_retriever.py       # Multi-hop graph traversal (batched)
│   │   ├── hybrid_retriever.py      # Merge + rerank with metadata-aware boosts
│   │   └── query_analyzer.py        # Query entity extraction for filtered search
│   ├── generation/                  # LLM answer generation
│   │   ├── generator.py             # Ollama (local) + Claude (cloud) backends
│   │   └── prompt_templates.py      # QA / Explain / Debug templates
│   ├── evaluation/                  # Comparative evaluation suite
│   │   ├── metrics.py               # MRR, Recall@K, Precision@K, NDCG, Hit Rate
│   │   ├── llm_judge.py             # Gemini cross-model judge (5-level rubric)
│   │   ├── baseline_rag.py          # Standard RAG baseline (character chunking)
│   │   ├── run_evaluation.py        # Evaluation orchestrator
│   │   ├── benchmark.py             # The 148 questions: does the graph help search?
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

**Does search with the graph find the right files more often than search without it? There is no clear difference.** On 148 real questions, the graph made 7 better and 4 worse. Chance alone gives a split at least this uneven in 55 of 100 cases (exact sign test, p = 0.549). Both methods were right on 96 questions and wrong on 41.

A gain of 10 points would very likely have been noticed (about 9 times in 10). A small gain could still be there. The graph's proven use is answering "who uses this?" and "what does a change affect?".

Run in December 2026 on an RTX 4050 laptop. None of the 148 questions failed. Every result is in [benchmark_148.jsonl](evaluation_results/benchmark_148.jsonl).

### All numbers

Only the question above was tested. The rest is for information, and does not show which method is better.

| Found in the first pieces of code | Questions | Plain text | Code only | With graph |
|:---|:---:|:---:|:---:|:---:|
| All changed files, first 1 | 148 | 62 (42%) | 68 (46%) | 68 (46%) |
| All changed files, first 5 | 148 | 73 (49%) | 89 (60%) | 89 (60%) |
| **All changed files, first 10** | 148 | 79 (53%) | 100 (68%) | 103 (70%) |
| At least one changed file, first 1 | 148 | 75 (51%) | 82 (55%) | 82 (55%) |
| At least one changed file, first 5 | 148 | 85 (57%) | 102 (69%) | 102 (69%) |
| At least one changed file, first 10 | 148 | 89 (60%) | 111 (75%) | 112 (76%) |
| All changed functions, first 10 | 118 | - | 49 (42%) | 48 (41%) |

- **Plain text** cuts files into pieces of equal length. **Code only** cuts them into functions and classes. **With graph** adds linked code to that.

All changed files in the first 10 pieces, per project:

| Project | Questions | Plain text | Code only | With graph |
|:---|:---:|:---:|:---:|:---:|
| yt-dlp | 27 | 25 | 24 | 25 |
| dask | 20 | 13 | 18 | 17 |
| diffusers | 17 | 5 | 8 | 8 |
| Click | 15 | 6 | 6 | 8 |
| pytest | 15 | 7 | 9 | 11 |
| sqlglot | 15 | 4 | 12 | 11 |
| modin | 12 | 7 | 6 | 5 |
| mypy | 11 | 2 | 4 | 5 |
| keras | 8 | 4 | 6 | 6 |
| sentence-transformers | 8 | 6 | 7 | 7 |

### How it was tested

- **Questions:** 15 about Click, written by hand; 15 pytest bugs from SWE-bench Lite; and 118 GitHub issues from [Loc-Bench](https://arxiv.org/html/2503.09089v1), from all its projects with at least 8 questions and under 150 MB on GitHub. The question is the issue's title and text without the issue form, cut at 500 characters.
- **Version:** each bug is searched in the code as it was just before its fix. The Click questions use the current code.
- **Right** means that every file the real fix changed is among the first 10 pieces of code.
- **Equal chances:** code only sometimes finds fewer than 10 pieces (20 of the 148 questions). There, only as many pieces of the graph's list count for the main question.
- **One question, asked once,** with the settings as they were. Nothing was tuned on these results.

### What to know about these numbers

- The tables of May 2026 are gone, because they searched pytest bugs in code where they were already fixed. The new scores can be lower for that reason, and cannot be compared with the old ones.
- Four diffusers questions share one text but have different answers, so no method can get them all right.
- In one sqlglot question (4434), Loc-Bench lists only some of the files that the fix changed.
- Code outside functions and classes that is longer than 1,500 characters is not searchable yet, such as long tables of constants. This holds for code only and with graph.
- The embedding model may have seen these projects in training. That can raise all three methods.
- **For later tuning:** changes may be tried on Click, pytest, dask, sqlglot, mypy and sentence-transformers. yt-dlp, diffusers, modin and keras are held back to confirm a gain.

### Test it on your own repository

`python run_selftest.py --repo <name>` takes the newest changes in the repository's git history, uses each title as a question and checks whether search finds the files that were changed. It never touches your files or branch. Repositories loaded from a GitHub address come without their history; the command then shows how to get it. It says how well search works there, not whether the graph helps: 30 questions are too few for that.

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
