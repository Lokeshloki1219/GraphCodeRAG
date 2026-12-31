"""Old versions of a git repo, written into a folder of their own. The repo's own files stay as they are."""
import os
import subprocess
from pathlib import Path


# With these git tells its hooks, and the programs they start, where a repo is
PLACES = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
          "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_SHALLOW_FILE", "GIT_GRAFT_FILE")


def git(repo, *args, env: dict = None) -> str:
    """Run git in *repo* and return what it prints. Raises CalledProcessError."""
    env = {**{name: value for name, value in os.environ.items() if name not in PLACES}, **(env or {})}
    # core.fsmonitor in a repo's settings can name a program
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.fsmonitor=false", *args], capture_output=True, env=env)
    # Not text=True: that turns a \r in a file name into \n
    out, error = (text.decode("utf-8", errors="replace") for text in (done.stdout, done.stderr))
    if done.returncode:
        raise subprocess.CalledProcessError(done.returncode, done.args, out, error)
    return out


def is_partial(repo) -> bool:
    """Whether git left out files when it copied this repo, and downloads them when they are needed."""
    # Any value counts: git takes true, yes, on and 1, and older versions name the remote instead
    try:
        git(repo, "config", "--get-regexp", r"^(remote\..*\.promisor|extensions\.partialclone)$")
        return True
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:  # 1: there is no such setting
            raise
        return False


def write_version(repo, commit: str, folder) -> Path:
    """
    Write all files of *commit* into folder/code and return that path.

    The same folder can take one version after another: only files that differ are written.
    The branch, the files and the git index of *repo* are not used.
    """
    folder = Path(folder).resolve()
    code = folder / "code"
    code.mkdir(parents=True, exist_ok=True)
    # Not checkout-index: in a partial copy of a repo it downloads the files one by one.
    # The settings switch off what a user may have set for their own checkout.
    # shortcut: filters named in the repo's own settings run, as in any checkout, until old versions of
    # repos are read whose .git folder came from someone else. A clone brings no settings along
    git(repo, "-c", "gc.auto=0", "-c", "core.longpaths=true", "-c", "core.sparseCheckout=false",
        "-c", "submodule.recurse=false",
        "-c", f"core.hooksPath={folder / 'no-hooks'}",
        f"--work-tree={code}", "read-tree", "--reset", "-u", commit,
        env={"GIT_INDEX_FILE": str(folder / "index"), "GIT_LFS_SKIP_SMUDGE": "1"})
    return code
