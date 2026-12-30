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
- It does **not** make search find more files so far. On our 30 questions about Click and pytest, exact links left file recall unchanged. See [Evaluation Results](#evaluation-results).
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

# Run SWE-bench evaluation (all 4 repos)
python -m graphcoderag.evaluation.swebench_runner_v2 --retrieval-only

# Generate final presentation metrics
python scripts/compute_final_metrics.py

# Run the fast tests (no model, no network)
python -m pytest tests/test_regressions.py tests/test_all.py tests/test_links.py tests/test_graph_store.py tests/test_cli.py
```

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
│   ├── test_two_tier.py             # Parent/child chunks (needs the embedding model)
│   ├── test_retrieval.py            # Live check (needs a loaded repo)
│   ├── test_metadata_retrieval.py   # Integration test suite (13 tests)
│   └── test_hybrid_metadata.py      # Hybrid retrieval test (needs a loaded repo)
├── evaluation_results/              # Saved evaluation runs, link accuracy check
├── run_ingestion.py                 # CLI: ingest a repository
├── run_query.py                     # CLI: questions, callers, impact
└── requirements.txt                 # Python dependencies
```

---

## Evaluation Results

Evaluated on **4 real-world Python repositories** from SWE-bench Lite using **60 test cases** (15 per repo).
Run on **NVIDIA RTX A6000** (49GB VRAM) via Thunder Compute, May 2026. "GCR" is GraphCodeRAG, "Std RAG" is the character-chunk baseline.

> **Read these numbers with care. A rerun is needed.**
> - **The graph added nothing in this run.** Vector-only and hybrid retrieval returned the same files for all 60 questions, so the gains below come from AST-aware chunking and metadata search, not from graph traversal.
> - **The baseline had a handicap.** It also indexed test files, which GraphCodeRAG skips. Part of the gap comes from that.
> - NDCG was recalculated from the saved results after a bug fix (repeated files were counted more than once, giving values above 1).
>
> The code for all three is fixed. The tables still show the May 2026 retrieval results.

### MRR — Mean Reciprocal Rank

| Repository     | Size             | Std RAG @1 | **GCR @1** | Std RAG @5 | **GCR @5** | Std RAG @10 | **GCR @10** |
|:---|:---|:---:|:---:|:---:|:---:|:---:|:---:|
| **Click**      | ~20k LOC | 0.667 | **0.867** (+0.200) | 0.783 | **0.922** (+0.139) | 0.793 | **0.922** (+0.129) |
| **PyTest**     | ~50k LOC | 0.267 | **0.333** (+0.067) | 0.267 | **0.372** (+0.106) | 0.267 | **0.379** (+0.112) |
| **Sklearn**    | ~80k LOC | 0.067 | **0.200** (+0.133) | 0.100 | **0.213** (+0.113) | 0.108 | **0.213** (+0.105) |
| **Django**     | ~300k LOC | 0.200 | **0.533** (+0.333) | 0.222 | **0.583** (+0.361) | 0.222 | **0.583** (+0.361) |
| **Average**    | | 0.300 | **0.483** (+0.183) | 0.343 | **0.523** (+0.180) | 0.348 | **0.524** (+0.177) |

### File Recall + Hit Rate

| Repository     | HR@1 Std | **HR@1 GCR** | FR@5 Std | **FR@5 GCR** | FR@10 Std | **FR@10 GCR** |
|:---|:---:|:---:|:---:|:---:|:---:|:---:|
| **Click**      | 67% | **87%** | 56.1% | **63.3%** (+7.2) | 66.7% | **73.9%** (+7.2) |
| **PyTest**     | 27% | **33%** | 26.7% | **46.7%** (+20.0) | 26.7% | **53.3%** (+26.7) |
| **Sklearn**    | 7%  | **20%** | 13.3% | **26.7%** (+13.3) | 20.0% | **26.7%** (+6.7) |
| **Django**     | 20% | **53%** | 26.7% | **66.7%** (+40.0) | 26.7% | **66.7%** (+40.0) |
| **Average**    | 30% | **48%** | 30.7% | **50.8%** (+20.1) | 35.0% | **55.1%** (+20.1) |

### NDCG — Normalized Discounted Cumulative Gain

| Repository     | Std RAG @5 | **GCR @5** | Std RAG @10 | **GCR @10** |
|:---|:---:|:---:|:---:|:---:|
| **Click**      | 0.553 | **0.670** (+0.117) | 0.597 | **0.711** (+0.115) |
| **PyTest**     | 0.267 | **0.395** (+0.129) | 0.267 | **0.415** (+0.148) |
| **Sklearn**    | 0.109 | **0.226** (+0.117) | 0.130 | **0.226** (+0.096) |
| **Django**     | 0.233 | **0.604** (+0.371) | 0.233 | **0.604** (+0.371) |
| **Average**    | 0.290 | **0.474** (+0.183) | 0.307 | **0.489** (+0.182) |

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
