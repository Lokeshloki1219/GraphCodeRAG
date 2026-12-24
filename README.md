# GraphCodeRAG

**Graph-Enhanced Code Retrieval-Augmented Generation**

A hybrid RAG system that combines **AST-aware code chunking** with **Neo4j knowledge graph traversal** to improve code retrieval quality over standard vector-only RAG approaches.

> Built for AI for Engineers (Spring 2026) — Final Project

![Architecture](docs/graphcoderag_architecture_overview.jpg)

---

## Key Innovation

Standard RAG only finds **semantically similar** code via vector cosine similarity. GraphCodeRAG also finds **structurally related** code by traversing knowledge graph edges:

| Edge Type    | What It Captures              |
|-------------|-------------------------------|
| `IMPORTS`    | Cross-file dependencies       |
| `CALLS`      | Function call chains          |
| `CONTAINS`   | Class → method relationships  |
| `INHERITS`   | Class hierarchies             |

The goal is to surface files that vector search alone misses, such as callers, callees and parent classes. This gain is **not measured yet**: see [Evaluation Results](#evaluation-results).

---

## Tech Stack

| Component        | Technology                                    |
|-----------------|-----------------------------------------------|
| Code Parsing     | Tree-sitter (AST extraction)                 |
| Knowledge Graph  | Neo4j 5.x (Cypher queries)                   |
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
- **Neo4j Desktop** or Community Edition (running on `bolt://localhost:7687`)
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

# 4. Configure environment
# Copy .env.example to .env and fill in your settings
# Local mode is the default — no paid API keys needed

# 5. Start required services
# Start Neo4j Desktop (or neo4j console)
ollama serve
ollama pull qwen2.5-coder:7b-instruct
```

### Usage

```bash
# Ingest a Python repository
python run_ingestion.py --repo-path data/repos/click
python run_ingestion.py --repo-url https://github.com/pallets/click
# Neo4j holds one project's graph at a time: the one ingested last

# Query the codebase (CLI)
python run_query.py --query "How does Click parse arguments?" --show-context
python run_query.py --interactive

# Launch the Web UI (FastAPI)
uvicorn graphcoderag.app.api:app --reload --port 8000
# Then open http://localhost:8000

# Run SWE-bench evaluation (all 4 repos; replaces the graph in Neo4j)
python -m graphcoderag.evaluation.swebench_runner_v2 --retrieval-only

# Generate final presentation metrics
python scripts/compute_final_metrics.py

# Run the fast tests (no model, no Neo4j)
python -m pytest tests/test_regressions.py tests/test_all.py
```

---

## Project Structure

```
GraphCodeRAG/
├── graphcoderag/                    # Core package
│   ├── config.py                    # Central configuration (paths, models, keys)
│   ├── ingestion/                   # Code parsing pipeline
│   │   ├── file_scanner.py          # Walk and filter .py files
│   │   ├── ast_parser.py            # Tree-sitter AST extraction
│   │   ├── code_chunker.py          # Function/class/module chunking + metadata
│   │   └── dependency_extractor.py  # IMPORTS/CALLS/CONTAINS/INHERITS edges
│   ├── storage/                     # Dual database layer
│   │   ├── embedding.py             # CodeRankEmbed embedding (singleton)
│   │   ├── faiss_store.py           # FAISS vector store + metadata indexes
│   │   └── graph_store.py           # Neo4j knowledge graph + Cypher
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
│   └── compute_final_metrics.py     # Generate presentation tables (7 metrics)
├── tests/
│   ├── test_regressions.py          # Fast offline regression tests
│   ├── test_all.py                  # Parser, chunker and edge tests
│   ├── test_two_tier.py             # Parent/child chunks (needs the embedding model)
│   ├── test_retrieval.py            # Live check (needs an ingested repo + Neo4j)
│   ├── test_metadata_retrieval.py   # Integration test suite (13 tests)
│   └── test_hybrid_metadata.py      # Hybrid retrieval test with Neo4j
├── evaluation_results/              # Saved May 2026 evaluation run
├── run_ingestion.py                 # CLI: ingest a repository
├── run_query.py                     # CLI: query the system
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

# Neo4j
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your-neo4j-password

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
