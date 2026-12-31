# Website: the code atlas

Approved on 2026-12-31, from two pictures and a written description.

## Why

The website is the demo of GraphCodeRAG. The graph's proven use is "who uses this?" and "what does a
change affect?". It does not clearly make search better. The website must show the first and not claim
the second. The unfinished redesign hid the useful part, had three broken flows and showed withdrawn numbers.

## Approaches

1. **Code atlas (chosen).** Folders are coloured areas, files are towns, red lines show who uses a file
   or where an answer came from. Puts the proven use first.
2. Polish the dark and light look. Less work, but the two halves clash and the first screen stays empty.
3. Chat first with a small map. Easy to read, but it looks like any AI chat and hides the map.

## What it does

- **First screen, no repository open:** one sentence on what it is for, one address field, the closed
  repositories to open again, and Click's real map as the picture. Click's map is a saved file, named as an example.
- **Map:** fills the window. Panels float over it, and the map keeps its content in the part they leave free.
- **File card:** all files that use the file, then all files it uses. Red lines for the first, dark lines for the second.
- **Answer panel, right:** question as a heading, the answer, then the code it is based on. A dot means found
  by meaning, a diamond found through links, both shapes work without colour.
- **Code and Results:** white panels over the map.
- **Phone and tablet (up to 1024 px):** the map stays behind, the answer is a sheet from below that can be
  made taller, and one bar at the bottom changes between Ask, Map, Code, Results and Files.
- **Motion:** towns appear, lines draw themselves, the map glides to a file, panels slide in.
  All of it is off with "reduce motion".

## What must be fixed

- The file filter and closing the last repository crash: `.file` also matches files on the map.
- "Show on map" for old answers: paths with `\` become `/`. When no file of the answer is on the map, say so.
- Results: only the saved results of December 2026, counted from the result files. No test is run again.

## What stays the same

Every feature, the search the website uses, ranking, chunking, the benchmark and saved indexes.
D3, marked, DOMPurify and the fonts still come from the internet, as before.

## Not included

The new search on the website, storing fonts and libraries locally, a dark theme.
