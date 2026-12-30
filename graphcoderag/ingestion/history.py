"""History -- the past changes of a repository, read from git. Changes and downloads nothing."""
from typing import List

from graphcoderag.evaluation.git_versions import git
from graphcoderag.ingestion.languages import language_of
from graphcoderag.storage.clue_store import Commit

NEWEST = 7000       # commits that are read
MAX_MESSAGE = 1000  # characters


def read_history(folder, commit: str = "HEAD") -> List[Commit]:
    """
    The commits up to *commit* that changed something in this folder, newest first, without merges.

    Raises CalledProcessError when there is no git repo or no commit, FileNotFoundError without git.
    """
    # --no-show-signature: a repo's settings can name the program that checks signatures
    log = git(folder, "-c", "core.quotepath=false", "log", "--no-merges", "--no-renames", "--no-show-signature",
              "--encoding=UTF-8", "--full-history", "--relative", "--name-only", "-n", str(NEWEST),
              "--format=%x01%B%x03", commit, "--", ".", env={"GIT_NO_LAZY_FETCH": "1"})
    commits = []
    for entry in log.split("\x01")[1:]:
        message, _, files = entry.rpartition("\x03")
        commits.append((message.strip()[:MAX_MESSAGE], [path for path in files.split("\n") if language_of(path)]))
    return commits
