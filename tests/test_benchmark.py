"""Tests for old versions, questions, the benchmark and the self-test. Fast and offline."""
import subprocess
from pathlib import Path

import pytest

from graphcoderag.evaluation.git_versions import git, write_version

pytestmark = pytest.mark.usefixtures("sandbox")


# ── Old versions of a repo ──

def _commit(repo, title, files, author="Dev"):
    """Commit these files. None deletes a file. Returns the commit."""
    for name, text in files.items():
        path = Path(repo) / name
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", f"user.name={author}", "-c", "user.email=dev@example.com", "commit", "-q", "-m", title)
    return git(repo, "rev-parse", "HEAD").strip()


def _new_repo(folder):
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    return folder


@pytest.fixture
def history(tmp_path):
    """A repo with three commits: (folder, [first, second, third])."""
    repo = _new_repo(tmp_path / "history")
    return repo, [
        _commit(repo, "first", {"app.py": "def one():\n    pass\n", "old.py": "def gone():\n    pass\n",
                                ".gitattributes": "old.py export-ignore\n"}),
        _commit(repo, "second", {"app.py": "def two():\n    pass\n"}),
        _commit(repo, "third", {"old.py": None}),
    ]


def _state(repo):
    return (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"),
            git(repo, "symbolic-ref", "HEAD"), (Path(repo) / ".git" / "index").read_bytes(),
            {p.name: p.read_bytes() for p in Path(repo).glob("*.py")})


def test_an_old_version_is_complete(history, tmp_path):
    repo, commits = history
    code = write_version(repo, commits[0], tmp_path / "v")
    assert "def one" in (code / "app.py").read_text() and (code / "old.py").exists()


def test_the_same_folder_can_take_the_next_version(history, tmp_path):
    repo, commits = history
    write_version(repo, commits[0], tmp_path / "v")
    code = write_version(repo, commits[2], tmp_path / "v")
    assert "def two" in (code / "app.py").read_text() and not (code / "old.py").exists()


def test_the_users_repo_is_untouched(history, tmp_path):
    repo, commits = history
    (repo / "app.py").write_text("def mine():\n    pass\n")
    (repo / "staged.py").write_text("x = 1\n")
    git(repo, "add", "staged.py")
    (repo / "new.py").write_text("y = 1\n")
    before = _state(repo)
    write_version(repo, commits[0], tmp_path / "v")
    with pytest.raises(subprocess.CalledProcessError):
        write_version(repo, "0" * 40, tmp_path / "v")
    assert _state(repo) == before


def test_a_sparse_checkout_still_gives_all_files(history, tmp_path):
    repo, commits = history
    git(repo, "sparse-checkout", "set", "--no-cone", "nothing")
    assert not (repo / "app.py").exists()
    assert (write_version(repo, commits[0], tmp_path / "v") / "app.py").exists()


def test_a_partial_copy_gets_its_files(history, tmp_path):
    repo, commits = history
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    git(tmp_path, "clone", "-q", "--filter=blob:none", "--no-checkout", repo.as_uri(), "partial")
    code = write_version(tmp_path / "partial", commits[0], tmp_path / "v")
    assert "def one" in (code / "app.py").read_text() and (code / "old.py").exists()
