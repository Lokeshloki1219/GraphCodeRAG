# GraphCodeRAG upgrade, part 2: faster loading and tests we can trust

Date: 2026-12-29. Status: part A approved after a review. Parts B and C were changed as
the review asked (section 12) and wait for approval. Nothing here is built yet.

## 1. Why

- **Loading wastes work.** Every load throws all vectors away and embeds the whole repo again,
  even if one line changed.
- **The search scores cannot be trusted.** They come from 30 questions on two projects. The 15
  pytest questions are bugs reported from 2019 to 2023, but the search runs on the code of May
  2026, where they are already fixed. For one of them the file no longer exists.
- **The unique feature is missing.** GraphCodeRAG should test itself on the user's own repo.

These belong together: testing on many versions of a repo is only practical if a load embeds
just what changed.

## 2. What is known

| Measured on 2026-12-29, on this laptop | |
|---|---|
| Embedding one piece of code, CPU | 113 to 192 ms |
| Embedding one piece of code, RTX 4050 | 16 ms |
| All of Click (977 pieces), RTX 4050 | 15 s |
| pytest pieces that are new after 1, 10, 50 and 200 commits | 0.3%, 2.6%, 7.4%, 17.0% of 4,273 |
| Python code in the first version of the eight test projects | 59 MB in total, 25 MB of it diffusers |

"Piece" means a part of the code that has its own vector.

## 3. Goals

1. Loading a repo again embeds only the pieces whose text changed.
2. Every bug question is searched in the code as it was just before the fix.
3. One question gets a trustworthy answer: does the graph help search? It uses 148 questions.
4. One command shows how well search works on the user's own repo.

**Not in this part:** the MCP connector, keyword search, other languages, a new embedding model,
judging written answers with an LLM, changes to the website, changing how search ranks results.

**What would make it a failure:** a vector that does not match the code it stands for; a change to
the user's repo or its git state; a score presented as more certain than it is.

## 4. Part A: keep the vectors of unchanged code

Each stored piece also saves a fingerprint: a hash of the embedding model's name and the exact text
that was embedded. On the next load, a piece with a known fingerprint takes its old vector. The rest
are embedded. Pieces that no longer exist are dropped.

- The text contains the file path and the code but no line numbers. Code that only moved up or down
  keeps its vector. Code in a renamed file is embedded again.
- `FaissVectorStore` gets one method, `replace(chunks)`, for the three places that now clear the
  store and add everything: the command line, the web app and the evaluation.
- The new index is built in memory and saved at the end. If embedding fails, the old vectors stay on
  disk. The graph is already marked as not loaded by then, as today, so the user is told to load again.
- **A crash while saving.** The vectors and their details are two files, saved one after the other. A
  crash in between leaves a pair that does not match, and the next load would reuse wrong vectors. So
  the details file also stores a checksum (SHA-256) of the vector file. If it does not match, search
  asks to load the repo again, and that load embeds everything.
- Indexes made before this change have no fingerprints and no checksum. They can still be searched,
  and their next load embeds everything once.
- Large classes are cut into parts by position, so one new line shifts all parts after it. A comment
  in Click's `Context` embedded 8 pieces again in one trial and 25 in another. Cutting classes in a
  different way would change search results, so it stays.
- The load says what it did: `Embedded 14 pieces, kept 4,259`.

This also fixes a fault in the evaluation. It keeps an index if the pieces have the same file, name
and line numbers, so code that changed without moving keeps an outdated vector.

## 5. Part B: tests on real bugs, in the right version

### The questions

| Set | Questions | |
|---|---|---|
| Click, written by hand | 15 | As today. They fit the current code |
| pytest bugs we already have | 15 | Now on the version just before each fix |
| Loc-Bench, 8 projects | 118 | New: bugs, feature requests and slow code |

[Loc-Bench](https://arxiv.org/html/2503.09089v1) is a public set of 560 real GitHub issues in 165
Python projects, with the version just before the fix and the functions that the fix changed. The
eight projects are all those with at least 8 questions and under 150 MB on GitHub.

**The text of a question** is made in the same way for every project:

1. Keep the title, which is the first line.
2. Remove what comes from the issue form: checkbox lines, headings, hidden comments, and every line
   that appears in 3 or more questions of the same project.
3. Join the rest and cut it at 500 characters, as today.

Without step 2, all 27 yt-dlp questions are mostly "DO NOT REMOVE OR SKIP THE ISSUE TEMPLATE". Tried
on all 118 questions, none becomes empty. Four
diffusers questions keep only their title: they share one text but have different answers, so no method
can find them all.

### What counts as right

- "Top 10" means the first 10 pieces of code that search returns, because those are what the user gets.
  They can come from fewer than 10 files.
- **Both methods get the same number of pieces.** Code only sometimes finds fewer than 10, because parts of
  one class are joined, and the graph then adds some. For the main question, only as many pieces of the
  graph's list count as code only found. More places would not mean better search.
- **Right** means that every file the fix changed is among them, as in the Loc-Bench paper. The same
  for functions. 33 of the 118 questions need several functions, 4 need several files.
- "At least one of the changed files" is reported next to it.

### The one main question

**Does search with the graph find the right files in the top 10 more often than code pieces only?**
It is asked once, on all 148 questions, with today's settings, before anything is tuned.

The answer comes from the questions where only one of the two is right, with an exact two-sided
sign test (a few lines of Python). It is a clear difference if chance alone gives a split at least as
one-sided in fewer than 5 of 100 cases. For example, 4 better and 0 worse is not clear: chance does that 1
time in 8. 6 better and 0 worse is.

How likely the test is to notice a real gain of 10 points (12% of questions better, 2% worse):

| Questions | Chance |
|---|---|
| 30 | 10% |
| 60 | 43% |
| 148 | 91% |

There is no answer if more than 5% of the questions could not be run.

All other numbers (top 1 and 5, functions, single projects, plain text pieces) are shown for
information, without saying which method is better.

### Later tuning

| To improve search with | Held back |
|---|---|
| Click 15, pytest 15, dask 20, sqlglot 15, mypy 11, sentence-transformers 8 | yt-dlp 27, diffusers 17, modin 12, keras 8 |

The rule: Click and pytest are used for improving, because their scores have been seen already. The
other eight are sorted by number of questions, then by name, and go to "held back" and "improve" in
turn. The 64 held-back questions are too few to notice small gains, so a change that is only
slightly better there is reported as "not shown".

### How a question is run

1. Get the code at the question's version into a temporary folder.
2. Load it with part A, starting from the previous version's vectors. Questions of a project run in
   date order, so that little changes in between.
3. Search with the same three methods as today: plain text pieces, code pieces, code pieces with graph.
4. Compare with the files and functions that the real fix changed, and save the result at once.

A stopped run continues where it was. A question that could not be run is listed and counted, never
dropped silently.

### Time and downloads

- The first loads of the eight projects are about 150,000 pieces: 40 to 65 minutes on the RTX 4050. The
  later versions come on top, so **the full run takes more than an hour**. sqlglot runs first to prove
  that everything works. It says little about the total, because diffusers is about nine times larger.
- It must run with the project's own Python (`venv/Scripts/python.exe`), the only one here that can
  use the graphics card. The command stops with a message if it would need the CPU, unless told to go on.
- About 620 MB at most from GitHub, and about 3 MB for the questions. They go into `data/` and are
  never committed. Loc-Bench states no licence on its page, so its questions stay out of this public
  repository.

## 6. Part C: self-test

It tells the user how well search works on their own repo. It does **not** say whether the graph is
better there: with 30 questions it would notice a real gain of 10 points only 1 time in 10.

```
$ python run_selftest.py --repo pytest

Testing search on 30 past changes of pytest
  The title of each change is the question. The files it changed are the answer.

  At least one changed file in the top 10     __ of 30
  All changed files in the top 10             __ of 30
  A changed file in first place               __ of 30

With 30 questions, each result can be off by up to 18 points in either direction.
Titles are short and written by developers, so real questions can score differently.
```

- **Which commits:** the newest 30 that fit all of these rules. Tests, documentation, scripts and
  `setup.py` do not count as changed files.
  - It changes 1 to 5 existing Python files, and at least 5 lines in them.
  - Not a merge, and not by a bot.
  - The title has at least 4 words and is not about housekeeping: releases, reverts, version
    upgrades, formatting, typos, comments, documentation, type annotations, tools such as ruff.
  - The title does not name a changed file or one of its folders, such as "config: ..." for
    `config/argparsing.py`. Folders that hold all of the code, such as `src/_pytest`, do not count.
- Tried on pytest, these rules leave no "Upgrade ruff" or "Drop an accidental backtick". 13 of the 30
  commits changed several files, which is why both kinds of result are shown.
- **The question** is the title only. The full message often describes the change itself.
- **Which code:** the version just before the change, in the same way as part B.
- **The user's checkout is never touched.** Old versions are written to a temporary folder with a
  temporary git index. The files, the branch and the user's own git index stay as they are, and so do
  the loaded search index and graph; the test works on a copy.
- **Partial copies.** Some copies of a repo hold only the newest files, and git downloads older ones when
  they are needed. All files of a version must be fetched in one go: tried on pytest, that took 2.8 s for 283 files,
  while one by one did not finish in 2 minutes. Git keeps the downloaded files inside the repo's
  `.git` folder. That is the only thing added, and the command says so before it starts.
- **No history:** repos loaded from a GitHub address are downloaded without history. The command then
  prints the one git command that fetches it, and stops. The same if fewer than 10 commits fit.
- **It changes no settings.** Choosing the search method for each repo needs far more than 30
  questions, or a different way of testing. Part B shows first whether there is a gain to choose.

## 7. Approaches considered

| Question | Chosen | Not chosen |
|---|---|---|
| How to find unchanged code | Compare each piece's text | Ask git for changed files: embeds whole files again, and needs git. One vector cache for all repos: more reuse, but it grows forever and needs cleaning |
| Where questions come from | Right versions, Loc-Bench and the repo's own history | Only more questions like today's: same flaw. An LLM that writes questions: costs money, and its questions tend to repeat words from the code |
| How to get old versions | `git read-tree` with a temporary index and folder (tried, works) | Switch the user's checkout: could lose their work. `git archive`: leaves out files that a project marks as not for release |

## 8. Order of work

Each step ends with all tests passing.

1. Part A, then load Click and pytest with it.
2. The code that reads an old version from git, and the 15 pytest bugs in the right version.
3. The rules for the question text and for what counts as right, with the sign test.
4. Loc-Bench: sqlglot, then the rest. **Asks before the download.** Then the main question.
5. Self-test.
6. Replace the old scores in the README, and say why they changed. They may go down.

## 9. Done when

- Loading an unchanged repo embeds 0 pieces.
- Kept vectors differ from a fresh load by less than 0.00001 in every number. Batch order and CPU or
  graphics card already change them by about 0.0000002.
- After a change, exactly the pieces whose text is new are embedded, and no others.
- After a crash between saving the two files, the next load embeds everything.
- Search on the 30 old questions gives the same results as before Part A.
- After a self-test, `git status`, the branch and the git index of the tested repo are unchanged, also
  when it is stopped halfway.
- Reloading pytest one commit later takes under 15 s without a graphics card, not counting the start of the model.
- Tests cover: a changed model name, moved code, a renamed file, an old index without fingerprints, a
  failed embedding, a repo without history, a partial copy, and uncommitted changes in the user's repo.

## 10. Risks

- **The graph may not help.** Then the main question says so, and the README does too. That is a result,
  not a failed test.
- **Asking again weakens the answer.** The main question is asked once. After tuning, only the held-back
  projects can confirm a gain.
- **Commit titles are not user questions.** Self-test scores do not compare repos with each other.
- **The embedding model may have seen these projects in training.** That can raise all three methods.
- **Without a graphics card**, the first load of a large project stays slow: about 8 to 14 minutes for pytest.

## 11. Left to the builder

Names of helper functions and files, and the layout of the saved report, using only what is already
installed.

## 12. Changes after the review

An outside review on 2026-12-29 approved part A with two fixes and asked for changes to parts B and C.
Its claims were checked before they were used.

| Changed | Why |
|---|---|
| Checksum of the vector file | A crash while saving could have left wrong vectors in use |
| Form text removed from questions | All 27 yt-dlp questions were mostly form text |
| One main question on all 148 | Smaller sets rarely notice a real gain |
| Exact sign test instead of "the builder decides" | A common method calls 4 to 0 a clear win |
| Self-test no longer compares methods | 30 questions are too few |
| "Right", "top 10" and the split are defined | They were open to interpretation |
| Stricter commit rules | Some titles were housekeeping or named the answer |
| Two "done when" checks reworded | One was wrong for large classes, one had no tolerance |

One estimate differs: the review expected 49 MB of Python and 65 minutes for the first loads. Counting
the real versions gives 59 MB and about 40 minutes.
