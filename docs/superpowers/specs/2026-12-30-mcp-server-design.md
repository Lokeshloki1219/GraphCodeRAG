# GraphCodeRAG upgrade, part 4: a connector for AI coding tools (MCP)

Date: 2026-12-30. Status: approved. Built with
[this plan](../plans/2026-12-30-mcp-server.md).

## 1. Why

AI coding tools such as Claude Code find code mostly by searching for words. That gives no exact
answer to "who uses this?" or "what does a change affect?". GraphCodeRAG has one. MCP is the
standard way to give such a tool new abilities, so a small MCP server makes GraphCodeRAG usable
from inside the tool.

## 2. Goals

1. An AI coding tool can load a Python repo, search it, and ask who uses a function or class and
   what a change to it affects.
2. Every answer says which repo it is about and when that repo was loaded.
3. Setup is one install and one command.

**Not in this part:** changes to ranking, chunking, search settings or the website; written answers
from an LLM (the AI tool is the LLM); loading from a GitHub address (`run_ingestion.py --repo-url`
does that); a server on the internet; a packaged installer; loading again by itself when code changes.

**What would make it a failure:** an answer about the wrong repo; reading a folder the user did not
allow; an incomplete list shown as complete; a claim that the graph improves search. On 148
questions it did not clearly do so (7 better, 4 worse, p = 0.549).

## 3. What is known

| Measured on 2026-12-30, on this laptop | |
|---|---|
| Starting the embedding model | 13 s (8 s to import, 5 s to load) |
| Turning one question into a vector, after that | 0.03 s (0.5 s the first time) |
| Importing the rest of the search code | 1 s |
| Opening the largest saved index (6 MB of details, 4,265 vectors) | 0.16 s |

- The current official MCP Python SDK is `mcp` 2.3.0. Version 2 renamed `FastMCP` to `MCPServer`.
  It runs ordinary functions in worker threads, and its `Client` can test a server without a network.
- An MCP server that runs locally talks through its standard output, so stray printed text can break
  it. `run_ingestion.py` prints a lot.
- Claude Code waits 30 s for a server to start. It moves a tool call to the background after 2
  minutes, and stops one that shows no sign of life for 30 minutes.
- Claude Code tells a server which project is open, in `CLAUDE_PROJECT_DIR`.

## 4. Approaches

| | For | Against |
|---|---|---|
| **A. A new small file that calls the existing functions (recommended)** | One file. Same loaded repos as the command line. Answers can be shaped for an AI. | The step that finds a function by name must be shared with `run_query.py`. |
| B. Run the command line tools and pass on what they print | Almost no code | `--impact` prints only counts, not names. Every search would wait 13 s for the model. |
| C. Call the website's API | Reuses the API | The website must be running, and it is only a demo. It keeps its repos in a separate place. |

## 5. The four tools

The server is `run_mcp.py`, next to `run_query.py`. It uses the official SDK and runs on the user's
own computer. All answers are plain text.

| Tool | Input | Answer |
|---|---|---|
| `load_repository` | `path` | The repo's name for the other tools, how many files, pieces and links were stored, and any files that could not be read |
| `search_code` | `question`, `repo` | The normal search results in their normal order: name, file, lines, and the code |
| `find_callers` | `name`, `repo` | Each place that calls, creates, decorates with or refers to it, with file and line |
| `find_impact` | `name`, `repo` | Each place a change can reach, nearest first, with the number of steps |

An example of `find_callers`. The names and numbers only show the layout:

```
Repository: cli_click_a6f3af32   S:\code\click   loaded 2026-12-30 14:02
echo   src/click/utils.py:223
called by
  Context.fail    src/click/core.py:690
  ...
312 calls in this repository could not be resolved, so this list may be incomplete.
```

- `name` works as on the command line: `echo`, `Context.invoke` or `utils.py:echo`. If several
  definitions match, the tool lists them so that the AI can choose one.
- **Long answers.** Search shows at most the first 1,500 characters of each piece and says how much
  is left out. Callers and impact name at most 100 places and say how many more there are. This keeps
  answers under Claude Code's warning level of 10,000 tokens.
- **What a list leaves out.** Test files are never loaded, and impact follows uses up to 3 steps. Both
  answers say so.
- The three question tools are marked as read-only, so an AI tool may allow them without asking.
  `load_repository` is not, because it writes an index.
- Errors say what to do next, in the words of these tools: "load it with `load_repository`", not
  "run `run_ingestion.py`".

## 6. Which repo a question is about

This is the command line's rule (`pick_cli_repo`). With one loaded repo, `repo` can be left out. With
several, the answer is a list of their names and folders, and the AI asks again with one of them.
There is no "current repo" that could silently be the wrong one, and every answer starts with the
repo's name, folder and load time.

The server and the command line share the same loaded repos. Files are opened anew for each question,
so a repo loaded in one is seen at once by the other. Answers describe the code as it was when it was
loaded. The tool descriptions say so. Loading again embeds only what changed.

## 7. The slow start of the model

The model starts at the first search, or at the first load that has new code. That one call takes
about 13 s longer. The server itself is ready in a few seconds, and callers and impact never need the
model.

Starting the model in the background right away was considered. It would take graphics memory in every
open session, also in those that never search.

Loading and searching take turns, so two calls at once cannot start the model twice or read a
half-saved index.

**Large repos without a graphics card.** At 0.11 to 0.19 s per piece, loading more than about 9,000
pieces for the first time can pass Claude Code's 30 minutes. The README advises loading such a repo
once with `run_ingestion.py`.

## 8. Which folders may be loaded

The AI chooses the path, and text it reads could trick it into choosing a private folder. So the
server only loads folders inside an allowed one:

1. the folders named in the setup command, if there are any;
2. otherwise the project that is open in Claude Code;
3. otherwise none, and the error explains how to name one.

The real path of the folder and of every file in it is checked, so `..` and links do not get around it. Repos that the user loaded before,
also from the command line, can always be asked about.

## 9. Changes to existing code

- `run_query.py`: the step that turns a name into one definition becomes a function that the server
  can use too. What the command line prints does not change.
- `run_ingestion.py`: returns everything it parsed, not only the pieces, so that the server can name the
  files that could not be read. What it prints does not change. The server keeps its printed text away from standard
  output and turns its "exit" on a failure into an error message.
- `requirements.txt`: `mcp>=2.3,<3`.

Added while building, after the first real try:

- Folders named `.claude` are skipped, on the command line and the website too. Claude Code keeps whole copies of a
  repo there, and every function would be found twice.
- Loading a package folder instead of the repo around it loses the imports between its files: `GraphStore` had 0 users
  that way and 7 when the whole repo was loaded. Loading and every answer now point this out.
- The list of definitions to choose from is cut at 100 as well.

## 10. Installing it

The project's Python needs the SDK. A trial run (nothing was installed) shows that this adds 9 small
packages and updates one, `idna` 3.11 to 3.22. PyTorch and the other large packages stay as they are.

For Claude Code, in every project:

```
claude mcp add --scope user graphcoderag -- <project>\venv\Scripts\python.exe <project>\run_mcp.py
```

For other tools, the README shows the same command as a JSON block, with the allowed folder added at
the end.

## 11. Tests

Offline and fast, in `tests/test_mcp.py`, with the fake model and temporary folders of the other
tests. They go through the SDK's own `Client`:

- each tool on a small repo: load, search, callers, impact;
- several repos loaded, none loaded, an unknown name, a name in two files;
- a folder outside the allowed ones, also through `..`, and no allowed folder at all;
- a repo without a graph, a damaged index, an empty folder, and a load that fails;
- long answers are cut and say so.

Then one real check: start `run_mcp.py` as a separate program, connect a client, and use all four
tools on a small repo with the real model. This uses this worktree's own `data/` folder. The indexes
in the main folder are not touched.
