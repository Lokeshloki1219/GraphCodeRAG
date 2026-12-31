# Website Atlas Implementation Plan

**Goal:** Build the design in `docs/superpowers/specs/2026-12-31-website-atlas-design.md`.

**Architecture:** The same FastAPI server and plain JavaScript page, no build step. The map becomes the
background of the page and the panels float over it. `Stage` owns which view and which panel shows, `Graph` owns the map.

**Tech stack:** FastAPI, plain JavaScript and CSS, D3 7.9.0, marked 12.0.2, DOMPurify 3.1.6.

## Global constraints

- No change to ranking, chunking, search settings or the benchmark, and no test of the search is run again.
- No new package. Page text claims nothing the README does not prove.
- Text contrast at least 4.5:1, full keyboard use, no motion with "reduce motion".

## Tasks

- [ ] **1. Honest results.** `get_evaluation()` in `api.py` returns `{"comparison": {...}, "newer": {...}}`, counted
  from `benchmark_148.jsonl` and `benchmark_exam_64.jsonl` with `all_found` and `sign_test`.
  Tests: 148 questions, 79, 100, 103, 7 better, 4 worse, p 0.549; 64 questions, 44, 52, p 0.039; missing files give nulls.
- [ ] **2. Crashes.** `files.js` looks for rows only inside `#flist`. `chat.js` turns `\` into `/` in saved sources.
- [ ] **3. Page frame.** `index.html`, `variables.css`, `layout.css`, `components.css`, `tabs.js`, `app.js`:
  floating panels, first screen, phone sheet and bar. `Events 'layout:changed'` fires when a panel opens or closes.
- [ ] **4. Atlas map.** `graph.js`, `graph.css`, `example-map.json`: `Graph._free()` gives the rectangle that no panel
  covers, `Graph.colour(path)` the folder's colour, `Graph.example()` draws Click behind the first screen.
- [ ] **5. Panels.** `chat.js`, `code-viewer.js`, `evaluation.js` and their styles.
- [ ] **6. Check.** Every flow in a real browser at 1440, 1180, 768 and 390 px, by keyboard, with reduced motion;
  no console errors; contrast measured; full test suite.

## Review focus

- A repository loaded before the graph existed: files show, the card says links are missing.
- An answer whose files are not on this map: a message, and the map is not dimmed.
- More than 150 files: the card says its counts are for this map only.
- Closing the last repository while the Code view or a file is open: back to the first screen.
- Very long file names, and a bug report of 40 lines as the question.
