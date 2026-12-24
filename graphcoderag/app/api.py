"""
GraphCodeRAG — FastAPI Backend
================================
REST API serving the GraphCodeRAG pipeline.
Serves the static HTML frontend and exposes API endpoints for
workspace management, chat, graph data, and ingestion.

Usage:
    uvicorn graphcoderag.app.api:app --reload --port 8000
"""
import os
import sys
import re
import json
import logging
import subprocess
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Optional

# Ensure project root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from graphcoderag.app.workspace_manager import WorkspaceManager, _make_id
from graphcoderag.config import DATA_DIR, NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, PROJECT_ROOT
from graphcoderag.ingestion.file_scanner import clone_dir, scan_repository

logger = logging.getLogger(__name__)

# ── App Setup ──
app = FastAPI(title="GraphCodeRAG", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:8000", "http://127.0.0.1:8000"], allow_methods=["*"], allow_headers=["*"])

# Singleton state
_wm: Optional[WorkspaceManager] = None
ENV_PATH = PROJECT_ROOT / ".env"


def _get_wm() -> WorkspaceManager:
    global _wm
    if _wm is None:
        _wm = WorkspaceManager()
    return _wm


def _is_url(repo: str) -> bool:
    return repo.startswith(("http://", "https://"))


def _repo_path(repo: str, branch: str) -> Path:
    """Where a workspace's source files are on this computer."""
    return clone_dir(repo, branch) if _is_url(repo) else Path(repo)


def _store(workspace):
    """The FAISS index of one workspace."""
    from graphcoderag.storage.faiss_store import FaissVectorStore
    return FaissVectorStore(collection_name=f"ws_{workspace.workspace_id}")


# ── Pydantic Models ──

class ChatRequest(BaseModel):
    message: str
    workspace_id: Optional[str] = None
    mode: str = "hybrid"          # "hybrid" | "vector" | "graph"
    context_files: list = []

class IngestRequest(BaseModel):
    repo_url: str
    branch: str = ""              # empty = the repository's default branch


# ═══════════════════════════════════════════════════════════════
#  API ENDPOINTS
# ═══════════════════════════════════════════════════════════════

@app.get("/api/workspaces")
def list_workspaces():
    wm = _get_wm()
    active = wm.get_active()
    result = []
    for ws in wm.get_all_workspaces():
        repo_str = ws.repo or ""
        repo_name = repo_str.rstrip("/").split("/")[-1] if "/" in repo_str else repo_str
        result.append({
            "id": ws.workspace_id,
            "repo": ws.repo,
            "repo_name": repo_name,
            "branch": ws.branch,
            "status": ws.status,
            "stats": ws.stats,
            "is_active": active and ws.workspace_id == active.workspace_id,
            "chat_count": len(ws.chat_history),
        })
    return {"workspaces": result, "active_id": active.workspace_id if active else None}


@app.put("/api/workspaces/{workspace_id}/activate")
def activate_workspace(workspace_id: str):
    wm = _get_wm()
    ws = wm.switch_to(workspace_id)
    if not ws:
        raise HTTPException(404, "Workspace not found")
    return {"status": "ok", "active_id": workspace_id}


@app.delete("/api/workspaces/{workspace_id}")
def close_workspace(workspace_id: str):
    wm = _get_wm()
    wm.close_workspace(workspace_id)
    return {"status": "ok"}


@app.post("/api/workspaces")
def create_workspace(req: IngestRequest):
    wm = _get_wm()
    repo_input = req.repo_url.strip()

    if not repo_input:
        raise HTTPException(400, "Repository URL/path is required")

    # SSRF Mitigation: only allow specific domains
    if _is_url(repo_input):
        parsed = urllib.parse.urlparse(repo_input)
        allowed_domains = ["github.com", "gitlab.com", "bitbucket.org"]
        if parsed.hostname not in allowed_domains:
            raise HTTPException(400, f"SSRF Protection: Domain {parsed.hostname} is not allowed.")

    # Run ingest synchronously for the demo so the UI progress bar tracks it!
    err = _ingest_and_create_workspace(wm, repo_input, req.branch.strip())
    if err:
        raise HTTPException(500, f"Ingestion failed: {err}")

    active = wm.get_active()
    return {
        "status": "ok",
        "workspace_id": active.workspace_id if active else None,
        "stats": active.stats if active else {},
    }


@app.get("/api/stats")
def get_stats():
    wm = _get_wm()
    active = wm.get_active()
    neo4j_ok = _check_neo4j()
    return {
        "stats": active.stats if active else {},
        "neo4j": neo4j_ok,
        "workspace": {
            "id": active.workspace_id,
            "repo": active.repo,
            "branch": active.branch,
        } if active else None,
    }


@app.get("/api/graph")
def get_graph():
    active = _get_wm().get_active()
    return _load_graph_data(active) if active else {"nodes": [], "edges": []}


@app.get("/api/files")
def get_files():
    active = _get_wm().get_active()
    return {"files": _load_file_list(active) if active else []}


def _swebench_items() -> list:
    """The SWE-bench issues used in the evaluation, or [] when they are not there."""
    try:
        data = json.loads((DATA_DIR / "swebench" / "swebench_lite_selected.json").read_text(encoding="utf-8"))
        return [item for cases in data["instances"].values() for item in cases]
    except FileNotFoundError:
        return []
    except (ValueError, KeyError, AttributeError) as e:
        logger.error(f"Could not read the SWE-bench issues: {e}")
        return []


@app.get("/api/chat/history")
def get_chat_history():
    wm = _get_wm()
    active = wm.get_active()
    if not active:
        return {"history": []}
    return {"history": active.chat_history}


@app.post("/api/chat")
def chat(req: ChatRequest):
    wm = _get_wm()
    active = wm.get_active()
    if not active:
        raise HTTPException(400, "No active workspace")

    msg = req.message.strip()
    if not msg:
        raise HTTPException(400, "Message is empty")

    # Save user message
    wm.update_chat(active, {"role": "user", "content": msg})

    # Run retrieval + generation with mode
    resp = _run_query(msg, active, mode=req.mode)
    
    # Check for Ground Truth match
    for item in _swebench_items():
        if msg == item.get("problem_statement", "").strip():
            resp["ground_truth"] = item.get("patch", "")
            break

    wm.update_chat(active, resp)

    return {"response": resp}


@app.get("/api/demo/questions")
def get_demo_questions():
    wm = _get_wm()
    active = wm.get_active()
    if not active or not active.repo:
        return {"questions": []}
    
    repo_name = active.repo.rstrip("/").split("/")[-1]
    if repo_name.endswith(".git"):
        repo_name = repo_name[:-4]
    
    return {"questions": [
        {"instance_id": item.get("instance_id", ""), "problem_statement": item.get("problem_statement", "")}
        for item in _swebench_items() if item.get("repo", "").endswith(repo_name)
    ]}


@app.get("/api/settings")
def get_settings():
    """Return current configuration settings from .env and config.py"""
    import graphcoderag.config as cfg
    return {
        "use_local_llm": cfg.USE_LOCAL_LLM,
        "local_llm_model": cfg.LOCAL_LLM_MODEL,
    }

class SettingsUpdate(BaseModel):
    use_local_llm: bool
    local_llm_model: str

@app.put("/api/settings")
def update_settings(req: SettingsUpdate, request: Request):
    """Apply the settings now and save them in .env."""
    if request.client.host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "Forbidden: Settings can only be modified locally")
    # The name is written into .env, so no quotes or line breaks
    if not re.fullmatch(r"[\w.:/-]+", req.local_llm_model):
        raise HTTPException(400, "Invalid model name")

    import graphcoderag.config as cfg
    cfg.USE_LOCAL_LLM = req.use_local_llm
    cfg.LOCAL_LLM_MODEL = req.local_llm_model

    values = {
        "USE_LOCAL_LLM": "true" if req.use_local_llm else "false",
        "LOCAL_LLM_MODEL": req.local_llm_model,
    }
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    lines = [line for line in lines if line.split("=")[0].strip() not in values]
    lines += [f"{key}={value}" for key, value in values.items()]
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return {"status": "success", "message": "Settings saved."}

class SearchRequest(BaseModel):
    query: str
    top_k: int = 15

@app.post("/api/search")
def global_search(req: SearchRequest):
    wm = _get_wm()
    active = wm.get_active()
    if not active:
        raise HTTPException(400, "No active workspace")

    try:
        results = _store(active).search(req.query, top_k=req.top_k)

        # Format results for frontend
        formatted = []
        for r in results:
            meta = r.get("metadata", {})
            formatted.append({
                "chunk_id": r["chunk_id"],
                "file": meta.get("file_path", "").replace("\\", "/"),
                "name": meta.get("name", ""),
                "type": meta.get("chunk_type", "function"),
                "line_start": meta.get("start_line", 0),
                "line_end": meta.get("end_line", 0),
                "docstring": meta.get("docstring", ""),
                "similarity": 1.0 - r.get("distance", 0.0)
            })
            
        return {"results": formatted}
    except Exception as e:
        logger.error(f"Search failed: {e}")
        raise HTTPException(500, "Internal Server Error")


@app.get("/api/graph/node/{name:path}")
def get_graph_node(name: str):
    """Get source code for a specific graph node of the active workspace."""
    active = _get_wm().get_active()
    for meta in _store(active).metadata.values() if active else ():
        if meta["name"] == name and not meta.get("is_child"):
            return {
                "entity_name": name,
                "entity_type": meta["chunk_type"],
                "file": meta["file_path"].replace("\\", "/"),
                "line_start": meta["start_line"],
                "line_end": meta["end_line"],
                "source_code": meta["source_code"],
                "signature": meta.get("signature") or "",
                "docstring": meta.get("docstring") or "",
            }
    raise HTTPException(404, f"Node '{name}' not found")


@app.get("/api/file-content")
def get_file_content(path: str = ""):
    """Get raw file content for the code viewer."""
    if not path:
        raise HTTPException(400, "path parameter required")
    active = _get_wm().get_active()
    if active:
        root = _repo_path(active.repo, active.branch).resolve()
        candidate = (root / path).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            content = candidate.read_text(encoding="utf-8", errors="replace")
            return {"path": path, "content": content, "lines": content.count('\n') + 1}
    raise HTTPException(404, "File not found")


# ═══════════════════════════════════════════════════════════════
#  PIPELINE FUNCTIONS
# ═══════════════════════════════════════════════════════════════

def _run_query(query: str, workspace, mode: str = "hybrid") -> dict:
    """Run retrieval + LLM generation with specified mode."""
    try:
        from graphcoderag.retrieval.hybrid_retriever import HybridRetriever
        from graphcoderag.generation.generator import LLMGenerator

        retriever = HybridRetriever(vector_store=_store(workspace))
        try:
            # Select retrieval mode
            if mode == "vector":
                results = retriever.retrieve_vector_only(query)
            elif mode == "graph":
                results = retriever.retrieve_graph_only(query)
            else:  # hybrid (default)
                results = retriever.retrieve(query)
        finally:
            retriever.close()

        vector_only = sum(1 for r in results if r.source == "vector")
        graph_only = sum(1 for r in results if r.source == "graph")
        hybrid = sum(1 for r in results if r.source == "hybrid")

        generator = LLMGenerator()
        answer = generator.generate(query, results)

        return {
            "role": "assistant",
            "content": answer,
            "mode": mode,
            "trace": {
                "vector_count": vector_only,
                "graph_count": graph_only + hybrid,
                "merged_count": len(results),
                "sources": [
                    {"file": r.file_path.replace("\\", "/"), "name": r.name, "score": round(r.score, 3), "source": r.source}
                    for r in results[:7]
                ],
            },
        }
    except Exception:
        logger.exception("Query failed")
        return {"role": "assistant", "content": "Error: the question could not be answered. "
                "The server log has the details.", "trace": {}}


def _clone(repo_url: str, branch: str) -> str:
    """Clone unless it is already here. Returns the branch, looked up when empty."""
    def git(*args) -> str:
        return subprocess.run(["git", *args], check=True, capture_output=True,
                              text=True, encoding="utf-8", errors="replace").stdout

    if not branch:
        # First line: "ref: refs/heads/<branch>\tHEAD"
        head = git("ls-remote", "--symref", "--", repo_url, "HEAD").splitlines()[0]
        branch = head.split("\t")[0].removeprefix("ref: refs/heads/")
    target = clone_dir(repo_url, branch)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "--depth", "1", "-b", branch, "--", repo_url, str(target))
    return branch


def _ingest_and_create_workspace(wm: WorkspaceManager, repo_input: str, branch: str = ""):
    """Ingest a repo and create workspace. Returns None on success, error string on failure."""
    try:
        if _is_url(repo_input):
            repo_name = repo_input.rstrip("/").split("/")[-1]
            if not re.match(r'^[a-zA-Z0-9_.\-]+$', repo_name):
                return f"Invalid repository name: {repo_name}"
            branch = _clone(repo_input, branch)
        elif not Path(repo_input).is_dir():
            return "Folder not found on this computer"
        branch = branch or "main"

        # Run pipeline
        from graphcoderag.ingestion.ast_parser import PythonASTParser
        from graphcoderag.ingestion.code_chunker import CodeChunker
        from graphcoderag.ingestion.dependency_extractor import DependencyExtractor
        from graphcoderag.storage.faiss_store import FaissVectorStore
        from graphcoderag.storage.graph_store import GraphStore

        files = scan_repository(str(_repo_path(repo_input, branch)))
        parser = PythonASTParser()
        chunker = CodeChunker()
        dep_ext = DependencyExtractor()

        all_chunks, all_edges = [], []
        for f in files:
            try:
                tree, src = parser.parse_file(f.abs_path)
                nodes = parser.extract_functions_and_classes(tree, src)
                all_chunks.extend(chunker.chunk_file(f.rel_path, nodes, src))
                all_edges.extend(dep_ext.extract_from_file(tree, src, f.rel_path))
            except Exception as e:
                logger.warning(f"Skipped {f.rel_path}: {e}")

        if not all_chunks:
            return "No Python code found in this repository"

        # Neo4j holds one project at a time. Connect first and replace its graph
        # last, so a failure before that leaves the loaded graph as it was.
        gs = GraphStore()
        try:
            vs = FaissVectorStore(collection_name=f"ws_{_make_id(repo_input, branch)}")
            vs.clear()
            vs.add_chunks(all_chunks)
            gs.clear()
            gs.store_chunks(all_chunks)
            gs.store_edges(all_edges)
        finally:
            gs.close()

        edge_types = Counter(e.edge_type for e in all_edges)
        chunk_types = Counter(c.chunk_type for c in all_chunks)
        wm.update_stats(wm.create_workspace(repo_input, branch), {
            "files": len(files),
            "chunks": len(all_chunks),
            "edges": len(all_edges),
            "functions": chunk_types.get("function", 0),
            "classes": chunk_types.get("class", 0),
            "imports": edge_types.get("IMPORTS", 0),
            "calls": edge_types.get("CALLS", 0),
        })
        return None

    except subprocess.CalledProcessError as e:
        logger.error(f"git failed: {e.stderr}")
        return "Git could not download the repository. Check the address and the branch."
    except Exception:
        logger.exception("Ingestion failed")
        return "Unexpected error. The server log has the details (is Neo4j running?)."


# ═══════════════════════════════════════════════════════════════
#  DATA LOADERS
# ═══════════════════════════════════════════════════════════════

def _load_graph_data(workspace):
    """Up to 80 edges of the workspace's graph; empty when Neo4j holds another project."""
    try:
        from graphcoderag.storage.graph_store import GraphStore
        ids = list(_store(workspace).metadata)
        gs = GraphStore()
        try:
            with gs.driver.session() as session:
                rows = [dict(r) for r in session.run(
                    "MATCH (a)-[r]->(b) WHERE a.chunk_id IN $ids AND b.chunk_id IN $ids "
                    "RETURN a, labels(a)[0] AS a_label, b, labels(b)[0] AS b_label, type(r) AS rel "
                    "LIMIT 80", ids=ids)]
                if not rows:
                    # No edges at all: show standalone nodes
                    rows = [dict(r) for r in session.run(
                        "MATCH (a) WHERE a.chunk_id IN $ids "
                        "RETURN a, labels(a)[0] AS a_label LIMIT 40", ids=ids)]
        finally:
            gs.close()

        nodes, edges = {}, []
        for row in rows:
            for side in ("a", "b"):
                n = row.get(side)
                if n is None or n["name"] in nodes:
                    continue
                file = (n["file_path"] or "").replace("\\", "/").split("/")[-1]
                display = n["name"].split(".")[-1]
                # Add context to short names
                if len(display) <= 3 and file:
                    display = f"{file.replace('.py', '')}.{display}"
                elif row[f"{side}_label"] == "Function":
                    display += "()"
                nodes[n["name"]] = {
                    "name": n["name"], "label": row[f"{side}_label"], "file": file,
                    "display": display, "parent": n["parent_class"] or "",
                }
            if "rel" in row:
                edges.append({"source": row["a"]["name"], "target": row["b"]["name"], "type": row["rel"]})
        return {"nodes": list(nodes.values()), "edges": edges}
    except Exception as e:
        logger.error(f"Graph load failed: {e}")
        return {"nodes": [], "edges": []}


def _load_file_list(workspace):
    """The 30 files with the most chunks."""
    counts = Counter(m["file_path"].replace("\\", "/")
                     for m in _store(workspace).metadata.values() if not m.get("is_child"))
    return [{"name": "/".join(path.split("/")[-2:]), "path": path, "chunks": n}
            for path, n in counts.most_common(30)]


def _check_neo4j():
    try:
        from neo4j import GraphDatabase
        with GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD)) as d:
            d.verify_connectivity()
        return True
    except Exception:
        return False


# ═══════════════════════════════════════════════════════════════
#  EVALUATION ENDPOINT
# ═══════════════════════════════════════════════════════════════

@app.get("/api/evaluation")
def get_evaluation():
    """Return evaluation metrics from actual evaluation runs on SWE-bench Lite."""
    eval_dir = Path(__file__).resolve().parent.parent.parent / "evaluation_results"
    latest_file = None
    
    if eval_dir.exists():
        json_files = list(eval_dir.glob("swebench_v2_*.json"))
        if json_files:
            latest_file = sorted(json_files)[-1]
            
    if not latest_file:
        # Fallback empty state
        return {
            "study": {"title": "No Evaluation Data Found", "instances": 0, "repositories": []},
            "methods": [],
            "metrics": {},
            "per_repo": [],
            "key_findings": ["Run swebench_runner_v2.py to generate evaluation metrics."]
        }

    try:
        data = json.loads(latest_file.read_text(encoding="utf-8"))
        repos = data.get("repos", {})
        
        metrics_dict = {}
        per_repo_list = []
        
        for repo_name, repo_data in repos.items():
            agg = repo_data.get("retrieval", {}).get("aggregated", {}).get("K=5", {})
            if not agg:
                continue
                
            standard = agg.get("A", {})
            hybrid = agg.get("B_hybrid", {})
            
            mrr_g = hybrid.get("mrr", 0)
            mrr_s = standard.get("mrr", 0)
            
            delta = mrr_g - mrr_s
            pct_delta = f"+{(delta / mrr_s * 100):.1f}%" if mrr_s > 0 and delta > 0 else f"{(delta / (mrr_s or 1) * 100):.1f}%"
            
            metrics_dict[f"mrr_{repo_name}"] = {
                "label": f"MRR@5 ({repo_name})",
                "description": f"Dynamic evaluation result from {latest_file.name}",
                "values": {"graphcoderag": mrr_g, "standard_rag": mrr_s},
                "repo": repo_name
            }
            
            per_repo_list.append({
                "repo": repo_name,
                "instances": len(repo_data["retrieval"].get("per_case", [])),
                "graphcoderag_mrr": mrr_g,
                "standard_mrr": mrr_s,
                "delta_mrr": pct_delta,
                "finding": f"GraphCodeRAG achieved an MRR of {mrr_g:.3f} compared to Standard RAG's {mrr_s:.3f}."
            })
            
        return {
            "study": {
                "title": f"Retrieval Evaluation -- {latest_file.name}",
                "instances": sum(r["instances"] for r in per_repo_list),
                "repositories": list(repos.keys()),
            },
            "methods": [
                {
                    "name": "GraphCodeRAG (AST+Vec)",
                    "description": "AST-aware chunking + hybrid retrieval",
                    "color": "#a855f7",
                },
                {
                    "name": "Standard RAG",
                    "description": "Character-based chunking + vector similarity",
                    "color": "#60a5fa",
                },
            ],
            "metrics": metrics_dict,
            "per_repo": per_repo_list,
            "key_findings": [
                f"Parsed from local execution: {latest_file.name}",
                "Metrics represent K=5 retrieval evaluation.",
                "Generation quality evaluation requires running the LLM-as-a-judge pipeline."
            ]
        }
    except Exception as e:
        logger.error(f"Failed to parse eval file: {e}")
        raise HTTPException(500, "Internal Server Error")


# ═══════════════════════════════════════════════════════════════
#  STATIC FILES + ENTRYPOINT
# ═══════════════════════════════════════════════════════════════

# Serve static files (CSS, JS)
STATIC_DIR = Path(__file__).parent / "static"
STATIC_DIR.mkdir(exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.get("/")
def serve_frontend():
    index_path = STATIC_DIR / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return {"message": "Frontend not found. Place index.html in graphcoderag/app/static/"}
