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
from graphcoderag.config import DATA_DIR, PROJECT_ROOT
from graphcoderag.ingestion.file_scanner import clone_dir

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


_DAMAGED = "The saved index is incomplete. Load this repository again."


def _open_graph(workspace):
    """The code graph of one workspace. Raises GraphNotLoaded when it has none."""
    from graphcoderag.storage.graph_store import GraphStore
    return GraphStore(_store(workspace).index_dir)


# ── Pydantic Models ──

class ChatRequest(BaseModel):
    message: str
    workspace_id: Optional[str] = None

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
    return {
        "stats": active.stats if active else {},
        "graph": bool(active) and _has_graph(active),
        "workspace": {
            "id": active.workspace_id,
            "repo": active.repo,
            "branch": active.branch,
        } if active else None,
    }


MAP_NODES = 150  # more than this cannot be read on a screen


@app.get("/api/map")
def get_map(file: str = ""):
    """The repository file by file, or with `file` the functions and classes inside that file."""
    from graphcoderag.storage.graph_store import GraphNotLoaded
    active = _get_wm().get_active()
    if not active:
        return {"nodes": [], "links": [], "total": 0, "graph": False}
    try:
        with _open_graph(active) as graph:
            nodes, links = graph.inside_file(file) if file else graph.file_map()
    except GraphNotLoaded:  # an older load: its files are known, their links are not
        if file:
            raise HTTPException(409, "This repository has no graph. Load it again.")
        pieces = Counter(m["file_path"].replace("\\", "/")
                         for m in _store(active).metadata.values() if not m.get("is_child"))
        nodes = [{"id": path, "type": "file", "pieces": n} for path, n in pieces.most_common(MAP_NODES)]
        return {"nodes": nodes, "links": [], "total": len(pieces), "graph": False}

    degree = Counter()
    for link in links:
        degree[link["source"]] += link["n"]
        degree[link["target"]] += link["n"]
    shown = sorted(nodes, key=lambda n: (-degree[n["id"]], n["id"]))[:MAP_NODES]
    ids = {n["id"] for n in shown}
    return {"nodes": shown, "total": len(nodes), "graph": True,
            "links": [link for link in links if link["source"] in ids and link["target"] in ids]}


@app.get("/api/impact")
def get_impact(file: str):
    """The files that a change to this one can reach, nearest first, up to 3 steps away."""
    from graphcoderag.storage.graph_store import GraphNotLoaded
    active = _get_wm().get_active()
    if not active:
        raise HTTPException(400, "No active workspace")
    try:
        with _open_graph(active) as graph:
            places = graph.impact([n["id"] for n in graph.inside_file(file)[0] if n["type"] != "file"])
    except GraphNotLoaded:
        raise HTTPException(409, "This repository has no graph. Load it again.")
    steps = {}
    for place in places:  # nearest first
        steps.setdefault(place["file_path"].replace("\\", "/"), place["distance"])
    return {"files": [{"id": path, "steps": n} for path, n in steps.items()]}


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

    resp = _run_query(msg, active)

    # A known bug report: also say which files the developers changed
    for item in _swebench_items():
        # A browser changes line endings, so only the words are compared
        if msg.split() == item.get("problem_statement", "").split():
            resp["fixed_files"] = item.get("relevant_files", [])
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
        store = _store(active)
        if store.damaged:
            raise HTTPException(409, _DAMAGED)
        results = store.search(req.query, top_k=req.top_k)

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
    except HTTPException:
        raise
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

def _run_query(query: str, workspace) -> dict:
    """Find the code for a question by meaning, words and past changes, and let the model answer from it."""
    try:
        from graphcoderag.retrieval.mix_retriever import LABELS, MixRetriever
        from graphcoderag.generation.generator import LLMGenerator
        from graphcoderag.storage.clue_store import CluesNotLoaded

        try:
            # Closed before the answer is written: Windows cannot load the repository again while its files are open
            with MixRetriever(f"ws_{workspace.workspace_id}") as search:
                if search.store.damaged:
                    return {"role": "assistant", "content": f"Error: {_DAMAGED}", "trace": {}, "load_again": True}
                results, sure = search.retrieve(query)
        except CluesNotLoaded as e:
            return {"role": "assistant", "content": f"Error: {e}", "trace": {}, "load_again": True}

        generator = LLMGenerator()
        answer = generator.generate(query, results)

        return {
            "role": "assistant",
            "content": answer,
            "trace": {
                "label": LABELS.get(sure, ""),
                "sources": [
                    {"file": r.file_path.replace("\\", "/"), "name": r.name, "score": round(r.score, 3),
                     "source": r.source, "start": r.start_line, "end": r.end_line}
                    for r in results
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
        # The whole history, for the past changes, but without the old contents of the files
        git("clone", "--filter=blob:none", "--single-branch", "-b", branch, "--", repo_url, str(target))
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

        from graphcoderag.ingestion.history import past_changes
        from graphcoderag.ingestion.pipeline import parse_repository
        from graphcoderag.storage import faiss_store
        from graphcoderag.storage.clue_store import InUse, clear_clues, write_clues
        from graphcoderag.storage.graph_store import GraphStore
        from run_ingestion import _only_load

        path = str(_repo_path(repo_input, branch))
        repo = parse_repository(path)
        for path, error in repo.failed:
            logger.warning(f"Skipped {path}: {error}")
        if not repo.chunks:
            return "No Python code found in this repository"

        # The same order as in run_ingestion.py
        collection = f"ws_{_make_id(repo_input, branch)}"
        folder = Path(faiss_store.FAISS_INDEX_DIR) / collection
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with _only_load(folder), GraphStore(folder, create=True) as graph:
                store = faiss_store.FaissVectorStore(collection)  # reads the older vectors, so not before the lock
                # First, so that a failed load never leaves an older graph or word index behind
                clear_clues(folder)
                graph.clear()
                store.replace(repo.chunks)
                graph.replace(repo.chunks, repo.links, repo.counts)
                commits, past_note = past_changes(path)
                write_clues(folder, repo.chunks, commits)
        except InUse as e:
            return str(e)

        link_kinds = Counter(kind for _, _, kind, _ in repo.links)
        chunk_types = Counter(c.chunk_type for c in repo.chunks)
        wm.update_stats(wm.create_workspace(repo_input, branch), {
            "files": len(repo.files),
            "chunks": len(repo.chunks),
            "edges": len(repo.links),
            "functions": chunk_types.get("function", 0),
            "classes": chunk_types.get("class", 0),
            "imports": link_kinds.get("IMPORTS", 0),
            "calls": link_kinds.get("CALLS", 0),
            "past_note": past_note,
        })
        return None

    except subprocess.CalledProcessError as e:
        logger.error(f"git failed: {e.stderr}")
        return "Git could not download the repository. Check the address and the branch."
    except Exception:
        logger.exception("Ingestion failed")
        return "Unexpected error. The server log has the details."


# ═══════════════════════════════════════════════════════════════
#  DATA LOADERS
# ═══════════════════════════════════════════════════════════════

def _has_graph(workspace) -> bool:
    from graphcoderag.storage.graph_store import GraphNotLoaded
    try:
        _open_graph(workspace).close()
        return True
    except GraphNotLoaded:
        return False


# ═══════════════════════════════════════════════════════════════
#  EVALUATION ENDPOINT
# ═══════════════════════════════════════════════════════════════

RESULTS_DIR = PROJECT_ROOT / "evaluation_results"


def _saved_results(name: str) -> list:
    """The answered questions of one saved test, or [] when the file is not there."""
    try:
        lines = (RESULTS_DIR / name).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    return [row for row in map(json.loads, lines) if "found" in row]  # the first line names the code version


@app.get("/api/evaluation")
def get_evaluation():
    """How often each search had every file the fix changed in its first 10 pieces of code. Counted from saved tests."""
    from graphcoderag.evaluation.metrics import all_found, sign_test

    def hit(row, method, top=10):
        return all_found([path for path, _ in row["found"][method][:top]], row["wanted"]["files"])

    def count(rows, method):
        return sum(hit(row, method) for row in rows)

    def compare(pairs):
        better, worse = pairs.count((False, True)), pairs.count((True, False))
        return {"better": better, "worse": worse, "p": sign_test(better, worse)}

    rows, exam = _saved_results("benchmark_148.jsonl"), _saved_results("benchmark_exam_64.jsonl")
    projects = Counter(row["repo"] for row in rows)
    # As in the test itself: the new search gets no more places than the search with the graph used
    places = [min(10, len(row["found"]["B_hybrid"])) for row in exam]
    pairs = [(row["repo"], (hit(row, "B_hybrid", n), hit(row, "mix", n))) for row, n in zip(exam, places)]
    return {
        "search": rows and {
            "questions": len(rows),
            "plain": count(rows, "A"), "code": count(rows, "B_vec"), "graph": count(rows, "B_hybrid"),
            **compare([(hit(row, "B_vec"), hit(row, "B_hybrid")) for row in rows]),
            "projects": [{"repo": repo.split("/")[-1], "questions": n,
                          "plain": count([r for r in rows if r["repo"] == repo], "A"),
                          "graph": count([r for r in rows if r["repo"] == repo], "B_hybrid")}
                         for repo, n in projects.most_common()],
        } or None,
        "newer": exam and {
            "questions": len(exam), "graph": count(exam, "B_hybrid"), "new": count(exam, "mix"),
            **compare([pair for _, pair in pairs]),
            # Half of the gain comes from this one project
            "without_modin": compare([pair for repo, pair in pairs if repo != "modin-project/modin"]),
        } or None,
    }


# ═══════════════════════════════════════════════════════════════
#  STATIC FILES + ENTRYPOINT
# ═══════════════════════════════════════════════════════════════

# Serve static files (CSS, JS)
STATIC_DIR = Path(__file__).parent / "static"
STATIC_DIR.mkdir(exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.middleware("http")
async def check_for_newer_files(request, call_next):
    """After an update the browser must not mix old and new page files."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

@app.get("/")
def serve_frontend():
    index_path = STATIC_DIR / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return {"message": "Frontend not found. Place index.html in graphcoderag/app/static/"}
