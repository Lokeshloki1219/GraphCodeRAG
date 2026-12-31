# GraphCodeRAG upgrade, part 5: search that finds all the files (version 2)

Date: 2026-12-30. Status: approved on 2026-12-30. Builds on part 4 (the MCP server).

## 1. Why

Search often finds part of the answer. "How does Click handle type conversion?" needs `types.py`
and `core.py`, but all results come from `types.py`. Three causes, seen in the practice questions:

- **Results crowd together.** The 10 results of code only come from 3.3 files on average.
- **Bug reports describe symptoms.** They rarely use the words that the code uses.
- **The graph did not fix it.** On 148 questions it made 7 better and 4 worse (p = 0.549).

This upgrade changes how results are chosen. Reading code, the vectors and the graph stay as they are.

## 2. Goals

1. Search finds every needed file clearly more often than today, shown on questions that were not
   used to build it.
2. Every answer says whether its first result can be trusted: "sure" or "not sure".
3. It stays local and free: no paid model, no new download.

**Not in this part:** the website, which keeps today's search (its files are being changed in another
session); other languages; a new or trained embedding model; long code outside functions; settings
tuned per project.

**What would make it a failure:** a good score that comes from tuning on the final questions; a later
change leaking into the history a question is searched with; "sure" on answers that are often wrong; a
claim that the method is new. CodeNib and ContextSmith already combine these three clues, and CodeNib
already trusts a result when they agree.

## 3. What is known

A throwaway trial on 2026-12-30 used the 84 practice questions (Click, pytest, dask, sqlglot, mypy,
sentence-transformers). The other 64 were not touched.

| | All files in 10 results | All functions |
|---|---|---|
| Today, code only | 56 of 84 | 29 of 54 |
| Today, with graph | 59 of 84 | 27 of 54 |
| **The mix in section 4** | **74 of 84** | **33 of 54** |
| The mix without past changes | 71 of 84 | 29 of 54 |

- Compared with today's graph search, the mix made 17 questions better and 2 worse. **This is not
  proof:** it is the best of many settings, on the same questions. With the setting chosen on five
  projects and tried on the sixth, an earlier version of the mix found 70 of 84.
- Click's copy has no history, so its 15 questions used two clues, here and in practice later.
- Part of the gain is a simpler search by meaning. Ranking all pieces by their best vector, without
  today's bonuses and early stop, already found 62.
- **Did not help:** settings tuned per project; going from similar tests to the code they check;
  learning how far to trust results from the project's own past instead of from other projects.

| Costs, measured on this laptop's processor | Largest practice project (mypy, 9,129 pieces) |
|---|---|
| Read 7,000 past changes from git | 0.4 s per load |
| Build the word index | 1.9 s per load, 4.2 MB |
| Ask it: code, then past changes | 28 ms + 11 ms per question |

## 4. How search works

Each clue gives every piece of code a rank. A "piece" here is a whole function, class or module, never
a part of a large one.

| Clue | Rank comes from |
|---|---|
| Meaning | The highest cosine similarity among the piece's own vector and those of its parts. No bonuses |
| Same words | SQLite's word search (FTS5, `bm25()`) over file path, class, name and code |
| Past changes | The same word search over git commit messages. The files those commits changed get the points |

**Words.** `getUserName` counts as `getusername`, `get`, `user` and `name`; the same for `get_user_name`.
Words of one letter do not count. Common English words (scikit-learn's list, already installed with
sentence-transformers) are removed from the question only. This matters: with them, the mix found 71
files and 28 functions instead of 74 and 33. A piece fits if it has at least one of the words.

**Past changes.** The 50 best commits are used. Each shares its word score equally among the Python files
it changed; the points of a file are added up, and every piece in it takes the file's rank. Commits that
changed more than 10 Python files are skipped. With 20 or fewer commits, the clue is left out.
Tests and other files that are not loaded count when a commit's score is shared and for the limit of 10, but
they get no points and no rank. So they can never be among the "3 best files" of the label below.

**Combining.** A piece gets `1 / (60 + rank)` from each clue, and nothing from a clue where it has no
points. The three are added with equal weight.

**Choosing 10 results.** The first 5 are the best 5 by score. Each of the other 5 is the best piece from
a file not shown yet. When no new file is left, the best remaining pieces fill up. For another number of
results, the first half (rounded up) is by score. Equal scores are ordered by file path and line, so
the same question always gives the same answer.

### The label

"Sure" means: for **every clue the project has**, the file of the first result is among that clue's 3 best
files. A project without usable history has two clues. A project with fewer than 10 files gets no label.

| First result is in a file that the fix changed | Sure | Not sure |
|---|---|---|
| 84 practice questions | 45 of 54 (83%) | 8 of 30 (27%) |
| 300 past changes of five projects | 84% | 58% |

It speaks **only about the first result**. It does not tell whether all files were found: every rule tried
for that was of little use on the final mix, and the learned one was a coin flip. An earlier number, 35 of
37, came from another version of the search and does not hold here.

```
Repository: cli_click_1a2b3c4d   C:\code\click   loaded 2026-12-30 14:05
The first result is probably in the right file: all clues agree on it.

1. ParamType.convert   src/click/types.py:88-101   (function)
...
```

Otherwise the second line is: "Not sure about the first result: the clues do not agree. Check the others
too."

### What happens to the graph

It keeps the job it is good at: `find_callers`, `find_impact`, `--callers` and `--impact` do not change. It
does not choose search results. Six ways to add it to the mix were tried:

| | Files | Functions |
|---|---|---|
| The mix | 74 | 33 |
| Graph as a fourth clue, weight 0.25 / 0.5 / 1 | 75 / 74 / 71 | 31 / 30 / 26 |
| Graph picks the last 1 / 2 / 3 results | 73 / 75 / 72 | 33 / 33 / 33 |

One question more or less is chance, so the simpler search wins.

## 5. What is stored, and when

Each loaded repo gets one more file beside its index: `clues.sqlite`, with the words of the code, the words
of the commit messages, and the files each commit changed.

- **Loading** deletes the old file first and writes the new one last, after the vectors. If a load stops
  halfway, search sees that the file is missing and asks to load again. The graph works the same way.
- **Repos loaded before this upgrade** have no such file. Search asks to load them again. That keeps all
  vectors, so it takes seconds. Search never silently leaves a clue out because of a missing file.
- `--skip-vector` leaves this file alone too.
- **Git** is asked for the newest 7,000 changes without merges, only in the loaded folder. Nothing in the repo
  is changed or downloaded, and git must not start other programs that the repo's settings name. Renamed
  files count under the name in that commit.
- **No git, no history, or a shallow copy:** loading works, and search uses two clues. Loading then says so. For
  a shallow copy it prints the command that gets the history, as the self-test does. This is the normal
  case for `--repo-url`, which downloads without history.

## 6. What changes for the user

| | Change |
|---|---|
| `search_code` (MCP) | New search and the label. 10 results instead of up to 13 |
| `run_query.py --query` | New search and the label. 10 results by default instead of 15, because that is what was tested and the language model reads only 10 anyway. `--vector-only` searches as it does today |
| `run_selftest.py` | Tests the new search, with the history as it was before each change |
| Benchmark | A fourth method, "new mix", beside the three of today |
| Website | Nothing. Switching it is a small change of its own later |

Today's searches stay in the code: the website uses them and the benchmark compares with them.

## 7. The final exam

**The one question:** does the new mix find all changed files in the first 10 pieces more often than
today's search with the graph, on the 64 held-back questions (yt-dlp 27, diffusers 17, modin 12, keras 8)?

- **Practice first.** The finished code must find at least 72 of 84 on the practice questions, counting all 10
  results. The trial found 74. The label must say "sure" 48 to 60 times and be right at least 78% of those
  times, and at most 40% of the "not sure" times. The trial had 54 times, 83% and 27%. If anything is
  outside, find the difference before going on. Practice can be repeated.
- **No exam by accident.** The benchmark refuses the four held-back projects unless it is told that this is
  the exam.
- **Then one time.** The code is committed before the run. The exam is not repeated after a change to the
  search. A run that was interrupted continues with the same code.
- **Same rules as before:** the exact two-sided sign test, clear if p < 0.05, and no answer if more than 5% of
  the questions could not be run (4 or more).
- **Equal chances.** If today's search returns fewer than 10 pieces, only as many from the start of the new
  mix's list count. In practice this changed nothing: 17 better, 2 worse.
- **If a crash needs a fix in the code,** all 64 are run again with the fixed code. Every question that had
  already run must give the same results. If one differs, the fix changed the search: there is no second exam,
  and today's search stays. The README mentions the second run.
- **Where:** in the existing benchmark folder, which has the questions, projects and vectors. Nothing is
  downloaded.
- **History is cut at the question's version.** No later commit is ever read.

Today's search finds 44 of the 64, so at most 20 can get better. Clear wins are, for example, 6 better
and 0 worse, 8 and 1, or 10 and 2. If the real gain is as large as in practice, the exam notices it about
86 times in 100. If it is smaller (15% better, 5% worse), only about 34 times in 100.

| Result | What happens |
|---|---|
| Clearly better | The new mix becomes the search of the command line, the MCP server and the self-test |
| No clear difference, worse, or no answer | Today's search stays. The README says what was tried and what came out |

**The label is checked in the same run.** It stays if "sure" is right at least 70% of the time and at least
15 points more often than "not sure". Otherwise it is removed and the README says why.

Functions, single projects, and the mix without past changes are shown for information only.

## 8. Approaches considered

| | Good | Bad |
|---|---|---|
| Meaning, words, spread over files | Least work | Practice: 71 files, 29 functions |
| **The same with past changes and a label (chosen by the user)** | Best balance: 74 and 33 | Past changes help less with little history, and their gain (5 better, 2 worse) is not proven |
| Train a search model on past bug fixes | Could go further | Slow, risky, and done by others |

My calls within that:

| Question | Chosen | Not chosen |
|---|---|---|
| Word search | SQLite, already used for the graph | Own code or a new package: 9 of 10 results are the same |
| Where | A new branch in this project | A new project: it would have to copy the reader, vectors, benchmark and MCP server |
| Trust | A rule without learned numbers | A learned one: a coin flip for "all files found" |

## 9. Order of work

Each step ends with all tests passing.

1. Store the words and past changes when a repo is loaded.
2. The new search and the label.
3. The fourth benchmark method, then practice.
4. The exam, once.
5. Only if it passed: switch the three programs. In both cases: update the README.

Steps 1 to 3 do not change what users get from search. If the exam is not passed, step 1's file is no longer
written, because nothing would read it.

## 10. Done when

- Practice reaches the numbers in section 7, and the exam has run as described there.
- The README shows the exam result, good or bad, next to the older results.
- Loading an unchanged repo still embeds 0 pieces, and takes at most 5 s longer for mypy.
- A question takes at most 0.1 s longer than today for mypy, after the model has started.
- The same question gives the same 10 results after a restart.
- `git status`, the branch and the git index of a loaded repo are unchanged by a load.
- Tests cover: name splitting; a question with only common words; a question with quotes or other signs
  that mean something to SQLite; fewer than 6 files; a repo without git, with a shallow copy, and with a
  commit message in another alphabet; a subfolder of a repo; Windows and Linux paths; a load that stops
  halfway; an index from before the upgrade; and a later commit that must not be used.

## 11. Risks

- **The practice gain may shrink.** That is why there is an exam, and a rule for losing it.
- **"Right" counts files.** Spreading over files helps that number almost by itself. So functions are shown
  too: they went from 27 to 33 in practice, which is not a clear gain (p = 0.07).
- **The label's rule was chosen on the practice questions.** 12 of its 45 right "sure" answers are the
  easier Click questions. Without them it is 33 of 42.
- **Commit messages differ.** Projects with messages like "fix" get little from the third clue.
- **The embedding model may have seen these projects in training.** That can raise all methods.

## 12. Changes after the builder check

A fresh reviewer read this design as its builder and compared it with the code. Nothing in it was wrong, but
six rules were missing. The author decided them: equal list lengths in the exam; how files that are not
loaded count; what happens after a crash or without an answer; that Click has no history; practice numbers for
the label; and 10 results on the command line.

## 13. Left to the builder

Names of files, classes and tables, the exact wording of messages, and how the benchmark report shows the
fourth method.
