"""
Workspace Manager — Multi-repo/branch session persistence.

Handles creating, saving, loading, and switching workspaces.
Each workspace stores: repo, branch, chat_history, stats, timestamps.

Data is persisted to:
    ~/.graphcoderag/workspaces/{workspace_id}/
        metadata.json     - repo, branch, timestamps, stats
        chat_history.json - full conversation with sources + traces

Each workspace has its own FAISS index (ws_{workspace_id}). Neo4j holds one
project's graph at a time: the one ingested last.
"""
import json
import hashlib
from pathlib import Path
from typing import Dict, List, Optional
from dataclasses import dataclass, field


# ── Storage directory ──
WORKSPACES_DIR = Path.home() / ".graphcoderag" / "workspaces"
WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)


@dataclass
class Workspace:
    """A single workspace representing one repo + branch."""
    workspace_id: str
    repo: str                  # e.g., "pallets/click" or "S:/path/to/repo"
    branch: str = "main"
    status: str = "active"     # "active", "history"
    created_at: str = ""
    last_accessed: str = ""
    stats: Dict = field(default_factory=dict)
    chat_history: List[Dict] = field(default_factory=list)

    def __post_init__(self):
        if not self.created_at:
            self.created_at = _now()
        if not self.last_accessed:
            self.last_accessed = _now()


class WorkspaceManager:
    """Manages multiple workspaces with disk persistence."""

    def __init__(self):
        self._workspaces: Dict[str, Workspace] = {}
        self._active_id: Optional[str] = None
        self._load_all_from_disk()

    # ── Public API ──

    def create_workspace(self, repo: str, branch: str = "main") -> Workspace:
        """Create a new workspace for a repo + branch."""
        ws_id = _make_id(repo, branch)

        # If workspace already exists, just activate it
        if ws_id in self._workspaces:
            return self.switch_to(ws_id)

        ws = Workspace(
            workspace_id=ws_id,
            repo=repo,
            branch=branch,
            status="active",
        )
        self._workspaces[ws_id] = ws
        self._active_id = ws_id
        self._save_workspace(ws)
        return ws

    def switch_to(self, workspace_id: str) -> Optional[Workspace]:
        """Switch to a different workspace."""
        if workspace_id not in self._workspaces:
            return None

        # Save current workspace state before switching
        if self._active_id and self._active_id in self._workspaces:
            self._save_workspace(self._workspaces[self._active_id])

        # Activate the target workspace
        ws = self._workspaces[workspace_id]
        ws.status = "active"
        ws.last_accessed = _now()
        self._active_id = workspace_id
        self._save_workspace(ws)
        return ws

    def get_active(self) -> Optional[Workspace]:
        """Get the currently active workspace."""
        if self._active_id and self._active_id in self._workspaces:
            return self._workspaces[self._active_id]
        return None

    def get_all_workspaces(self) -> List[Workspace]:
        """Get all workspaces, sorted by last_accessed (most recent first)."""
        return sorted(
            self._workspaces.values(),
            key=lambda w: w.last_accessed,
            reverse=True,
        )

    def get_active_workspaces(self) -> List[Workspace]:
        """Get workspaces with status 'active'."""
        return [w for w in self.get_all_workspaces() if w.status == "active"]

    def close_workspace(self, workspace_id: str):
        """Move a workspace to history (preserves data)."""
        if workspace_id in self._workspaces:
            ws = self._workspaces[workspace_id]
            ws.status = "history"
            self._save_workspace(ws)

            # If this was the active one, switch to another
            if self._active_id == workspace_id:
                active = self.get_active_workspaces()
                self._active_id = active[0].workspace_id if active else None

    def update_chat(self, ws: Workspace, message: dict):
        """Add a message to a workspace's chat history."""
        ws.chat_history.append(message)
        ws.last_accessed = _now()
        self._save_workspace(ws)

    def update_stats(self, ws: Workspace, stats: dict):
        """Replace a workspace's stats."""
        ws.stats = stats
        self._save_workspace(ws)

    # ── Persistence ──

    def _save_workspace(self, ws: Workspace):
        """Save a workspace to disk."""
        ws_dir = WORKSPACES_DIR / ws.workspace_id
        ws_dir.mkdir(parents=True, exist_ok=True)

        # Save metadata (without chat to keep it small)
        meta = {
            "workspace_id": ws.workspace_id,
            "repo": ws.repo,
            "branch": ws.branch,
            "status": ws.status,
            "created_at": ws.created_at,
            "last_accessed": ws.last_accessed,
            "stats": ws.stats,
        }
        with open(ws_dir / "metadata.json", "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)

        # Save chat history separately (can be large)
        with open(ws_dir / "chat_history.json", "w", encoding="utf-8") as f:
            json.dump(ws.chat_history, f, indent=2, default=str)

    def _load_all_from_disk(self):
        """Load all workspaces from disk."""
        if not WORKSPACES_DIR.exists():
            return

        for ws_dir in WORKSPACES_DIR.iterdir():
            if not ws_dir.is_dir():
                continue
            meta_path = ws_dir / "metadata.json"
            if not meta_path.exists():
                continue

            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)

                chat = []
                chat_path = ws_dir / "chat_history.json"
                if chat_path.exists():
                    with open(chat_path, "r", encoding="utf-8") as f:
                        chat = json.load(f)

                ws = Workspace(
                    workspace_id=meta["workspace_id"],
                    repo=meta["repo"],
                    branch=meta.get("branch", "main"),
                    status=meta.get("status", "history"),
                    created_at=meta.get("created_at", ""),
                    last_accessed=meta.get("last_accessed", ""),
                    stats=meta.get("stats", {}),
                    chat_history=chat,
                )
                self._workspaces[ws.workspace_id] = ws

                # Track the most recently active workspace
                if ws.status == "active":
                    if (self._active_id is None or
                            ws.last_accessed > self._workspaces.get(
                                self._active_id, ws).last_accessed):
                        self._active_id = ws.workspace_id

            except (json.JSONDecodeError, KeyError):
                continue


# ── Helpers ──

def _make_id(repo: str, branch: str) -> str:
    """Create a deterministic workspace ID from repo + branch."""
    raw = f"{repo}@{branch}".lower().strip()
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _now() -> str:
    """ISO timestamp."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
