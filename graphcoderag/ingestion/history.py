"""History -- the past changes of a repository, read from git. Changes and downloads nothing."""
import subprocess
from pathlib import Path
from typing import List, Tuple

from graphcoderag.evaluation.git_versions import git
from graphcoderag.ingestion.languages import language_of
from graphcoderag.storage.clue_store import FEWEST_COMMITS, Commit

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


def how_to_unshallow(folder) -> str:
    return ("This copy was downloaded without its history. This command gets it:\n"
            f'  git -C "{Path(folder).resolve()}" fetch --unshallow')


def past_changes(folder) -> Tuple[List[Commit], str]:
    """The past changes that search can use, or a text that says why it will not use any."""
    no = "Search will not use past changes: "
    try:
        commits = read_history(folder)
        if len(commits) > FEWEST_COMMITS:
            return commits, ""
        shallow = git(folder, "rev-parse", "--is-shallow-repository").strip() == "true"
    except FileNotFoundError:
        return [], f"{no}git was not found on this computer."
    except subprocess.CalledProcessError as error:
        return [], f"{no}this folder has no git history that can be used. {error.stderr.strip()}"
    known = f"{len(commits)} past change{' is' if len(commits) == 1 else 's are'} known"
    note = f"{no}only {known}, and more than {FEWEST_COMMITS} are needed."
    if shallow:
        note += f"\n{how_to_unshallow(folder)}\nThen load the repository again."
    return [], note
