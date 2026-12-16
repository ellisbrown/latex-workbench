# The viewer

The viewer is a PDF.js page that latex-workbench serves for each preview. Open the
URL that the preview prints (see [setup.md](setup.md#3-first-run-from-a-terminal));
after the first visit, `http://localhost:44100/` opens the only preview or
lists them all. In a shared preview, coauthors see only what their role
allows: see [shared-mode.md](shared-mode.md#roles).

- [The layout](#the-layout)
- [The top bar](#the-top-bar)
- [The PDF's bar](#the-pdfs-bar)
- [Building and errors](#building-and-errors)
- [Source and PDF: SyncTeX](#source-and-pdf-synctex)
- [Notes](#notes)
- [The source pane](#the-source-pane)
- [Changes and comparing](#changes-and-comparing)
- [Downloads and the review copy](#downloads-and-the-review-copy)
- [The sidebar](#the-sidebar)
- [Page limit and space](#page-limit-and-space)
- [Pre-submission checks](#pre-submission-checks)
- [Keyboard shortcuts](#keyboard-shortcuts)

## The layout

The window holds the sidebar, the source pane and the PDF side by side, each
with a header of its own, under a top bar. Drag the right edge of the sidebar or
of the source pane to resize it.

- **Source | Split | PDF** (top bar; for those who may edit): the LaTeX alone,
  beside the PDF, or the PDF alone. `e` switches between Split and PDF.
- **Pop-out PDF** (top bar): opens the PDF in a window of its own, e.g. on a
  second screen. It follows the main window: Show in PDF, and the notes and
  checks you click there, show their spot in it too. Double-clicking it opens the
  source line where the main window would: in the main window's source pane when
  that is open, else in VS Code; with neither, it opens a main window at that
  line. With the PDF popped out, **Source** gives the LaTeX the whole main
  window; without a pop-out, Show in PDF brings the PDF back beside it.
- **Look** (⋯ menu, and the theme button in the top bar): the theme, **Auto**,
  **Light** or **Dark**. Auto, the default, follows your system's light or dark
  appearance, and switches as soon as the system does (e.g. at sunset); Light
  and Dark keep to theirs whatever the system's. Four surface tints (Graphite,
  Paper, Sage, Mist), and **Invert PDF colors**, for reading the pages dark:
  each theme remembers it for itself, on in the dark theme and off in the light
  one until you change it (the menu says which theme you are changing it for).
  Every window of the viewer follows, the pop-out PDF too.

## The top bar

From left to right:

| Control | What it does |
| --- | --- |
| Sidebar button | Opens the [sidebar](#the-sidebar). |
| Document menu | Switches to another root `.tex` file of the paper; every open viewer follows. It also lists the papers that other previews on the machine show, and opens their viewers. |
| ← → | Back and forward after following a link, a reference or a forward search. |
| Source, Split, PDF | The [layout](#the-layout). |
| Go to… | The [palette](#the-palette) (Cmd/Ctrl+K). |
| Pop-out | The PDF in a window of its own ([layout](#the-layout)). |
| Space hints | [Space hints](#page-limit-and-space). |
| Δ | [Change highlights](#changes-and-comparing), with the baseline ("vs …") and arrows to step through the changes. |
| Download | Its menu (on hover or click) saves the PDF four ways, and the arXiv package ([Downloads](#downloads-and-the-review-copy)). |
| Avatars | Who else has the paper open, for editors and the owner; rest the pointer on one for their name and the file and line they are on. |
| Name badge | In a shared preview, your name and role. |
| ⚠ TeX image missing | The TeX Live image is not pulled ([setup](setup.md#2-get-the-code-and-the-tex-image)). |
| ⟳ restart to update | latex-workbench changed on disk since this preview started; restart its task, then reload. |
| ↻ | Rebuilds from scratch, e.g. after another build (`make`) replaced the PDF and SyncTeX no longer matches it. |
| Pages, status | The [page badge](#page-limit-and-space) and the build's status. |
| Theme | The theme in use: a screen for Auto (the system's), a sun for Light, a moon for Dark. A click shows the other theme: Light or Dark, or Auto when the other theme is your system's, so that the viewer follows the system again. Auto, Light and Dark are all in the ⋯ menu. |
| ⋯ | The look ([layout](#the-layout)), Compare with an earlier version, Keyboard shortcuts, the Welcome guide, Sign out (in token and personal-link modes: the browser forgets its sign-in, for every preview at that address, until you open the link with `?t=` again; hidden in local mode and behind a trusted proxy), and the version, which links to the repository. On a narrow window, the top bar stays one row: the controls that don't fit move into this menu, least used first. |

## The PDF's bar

| Control | What it does |
| --- | --- |
| Page | Page number, and the previous and next page. |
| Search | Search the PDF (Cmd/Ctrl F). |
| Zoom | Fit width, fit page, or a percentage; trackpad pinch zooms the PDF too. |
| Notes: off / on | Switches between the notes-free build and the build with the notes in the text ([Notes](#notes)). |
| Margin bubbles | Shows or hides the notes as bubbles in the margin of the notes-free view. |
| Comment as… | Who you are, for writing notes. |

When the PDF's pane is narrow, the controls that don't fit move into its own ⋯
menu at the right of its bar.

Hovering over a reference shows a preview of its target (in a two-column paper,
the target's column; all of a `figure*`). Scroll position and zoom survive
rebuilds, reloads and browser restarts.

## Building and errors

latexmk rebuilds the paper whenever one of its files changes. The viewer
reloads in place: while a rebuild with the same pages is drawn, each page
keeps showing its previous version, so nothing blanks. The PDF is replaced
only after a successful run, so a failed build keeps the previous PDF with a
red banner, and SyncTeX keeps working on it; click an error to open its line.
The same errors go to VS Code's Problems panel as `file:line` diagnostics,
through the task's problem matcher.
In the source pane, the build's errors and warnings are also marked in the
text and listed under it ([the source pane](#the-source-pane)).

Beside the live build, a second build without the notes runs in the
background. It gives the notes-free view, and the page count without notes.
It starts beside each pass of the live build, so the notes-free view updates
about when the live build ends; when the live build ends with other
cross-references or citations than that pass started from, the build without
notes runs again after it, and the view updates a little later.

## Source and PDF: SyncTeX

- **PDF to source:** double-click the PDF. The source line opens in VS Code
  (`code -g`, or `LATEX_WORKBENCH_EDITOR`), or in the source pane while it is open
  or when VS Code can't be reached (the status line says why the first time;
  the page then stops trying VS Code until it reloads), with the cursor on the
  word you double-clicked when that word is in the line (else at the line's
  start).
  An entry of the bibliography opens its entry in the `.bib` file.
- **Source to PDF:** the forward-search key in VS Code (setup step 5),
  `latex-workbench forward FILE LINE`, or Show in PDF in the source pane scrolls the viewer
  to the line and highlights it.
- **Landscape pages** (`pdflscape`'s `landscape` environment) show upright, and
  both directions work on them, as do the margin notes, the change highlights
  and the figures and tables there. This needs poppler (`pdfinfo`), which says
  which pages are turned. A table that `rotating`'s `sidewaystable` turns on a
  portrait page is not a turned page: SyncTeX places it as if it were upright,
  so both directions miss it.

## Notes

Notes are the paper's note macros: commands of one argument, in either of two
styles.

- **Through `\todotxt`:** the note macros go through one inner macro,
  `\todotxt`, which the paper defines too, e.g. in its preamble:

  ```latex
  \newcommand{\todotxt}[1]{\textcolor{red}{#1}}   % (with xcolor)
  \newcommand{\ab}[1]{\todotxt{[AB: #1]}}
  ```

- **Declared:** any other one-argument macros, named in a comment line of
  their own in any of the paper's `.tex` files (`macros.tex`, say):

  ```latex
  % latex-workbench: notes \ab \cd \TODO
  \newcommand{\ab}[1]{\textcolor{blue}{[AB: #1]}}
  \newcommand{\cd}[1]{{\color{teal}[CD]: #1}}
  \newcommand{\TODO}[1]{\textbf{\color{red}[TODO: #1]}}
  ```

  (Before 0.5.0 it was `% latex-live: notes ...`, which is no longer read.) A wrapper of todonotes' `\todo` works too, e.g.
  `\newcommand{\todoAB}[1]{\todo[color=green!40]{AB: #1}}`. When the paper
  has no note macros but defines some that look like notes, the Notes tab shows
  editors the line to add. Nothing becomes a note unless it is declared: a
  macro that colors numbers in a table looks the same.

A note macro may be defined with `\newcommand` (and `\renewcommand`,
`\providecommand`), `\DeclareRobustCommand`, `\def\ab#1{...}`, or
`\NewDocumentCommand` with one `m` argument. The author's label is the bold
`XX:` in the definition, or for a declared macro its `[XX: #1]` or `XX: #1`
tag, else the macro's name. Not notes: macros with an optional or a second
argument (`\note{AB}{text}`), todonotes' own `\todo` and `\missingfigure`
(whose boxes the notes-free view leaves out all the same), fixme, changes,
bare `\marginpar`, and colored text with no note macro.

Each author's notes take the color their macro's definition gives them (with
`\newcommand{\ab}[1]{\todotxt{\textcolor{teal}{[AB: #1]}}}`, teal), lightened
where it would be hard to read, or a color of their own without one. The
sidebar lists each note in full, and it and the bubbles show notes as typeset
rather than as typed: curly quotes, dashes, and simple math (`$\alpha$` as α).

- **Notes-free view.** Notes: off (the default) shows the notes-free build, the
  paper as submitted, with each note in a margin bubble wired to a caret where
  it sits in the text. Hover a bubble to expand it; click it to open the source.
  In two columns, a bubble sits beside its column (left of the page for the left
  column). Where the PDF is too narrow for that (beside the source, say), the
  bubbles all go right of the page, and narrower still, only the carets show:
  rest the pointer on one to read its note. Notes: on shows the live build,
  notes in the text.
- **Writing a note.** Pick who you are in Comment as… (in a shared preview,
  you comment as yourself), select text in the PDF, and press 💬 or `c`. Your
  note goes into the source right after the selected words, and the rebuild
  shows it. Words in captions and table cells are found too, as are words
  that the paper's own macros print (`\newcommand{\method}{FooNet}`).
  Select a table's or figure's label (Table 1) to put the note at the start of
  its caption. A few words of plain text at the end of what you comment on work
  best: the note goes where all of them are when a place nearby has them, and
  never inside a macro's definition. Typed text is escaped, so `%`, `&` and
  `_` are safe; characters pdflatex can't set (✓, →, emoji) are refused, and so
  is a note, reply or reason longer than 2,000 characters as written into the
  source (where `\` takes 16).
- **Reply, resolve, edit, delete.** In the bubbles and the sidebar, notes get
  ✓ (resolve), others' notes ↩ (reply: your note goes right after theirs), and
  your own ✎ (edit). ✕ (delete) appears only on notes written from the same
  tab, as an undo. Resolving asks why, and comments the note out on its own
  lines after the line that held it (a comment line doesn't break the
  paragraph):

  ```
  % RESOLVED 2026-10-19 (EB): defined the baseline in Sec. 4.
  % \ab{Define the baseline.}
  ```

- **Where notes don't go.** A note never lands inside a heading, another note,
  or text marked as protected (`LATEX_WORKBENCH_PROTECTED`,
  see [setup](setup.md#environment-variables)). Words of the selection that
  can't be found in the source (math, references) are dropped from its end.
- **Unsaved editors.** If the file is open with unsaved changes in your editor,
  save it first; otherwise, saving later offers to overwrite the note. The
  source pane merges the note in by itself.

## The source pane

Split (or `e`) opens the LaTeX beside the PDF, and Source shows it alone ([the
layout](#the-layout)); drag its right edge to resize it. The bar under the text
shows the cursor's line and column, whether your edits are saved, the last
build's state (building, how long it took, or its errors, and its warnings),
and the word count (of the selection, when there is one), without commands and
comments.

- The file menu (▾) lists the paper's `.tex`, `.bib`, `.sty` and `.cls` files by
  folder, with a filter. Each file you open gets a tab, and the tabs come back
  when you return to the paper; a dot marks edits not saved yet, and a colored
  dot each person who has that file open too.
- Edits save by themselves a moment after you stop typing (Cmd/Ctrl+S saves at
  once), and the PDF rebuilds.
- In the braces of `\ref` (`\eqref`, `\cref`, `\autoref`…), it offers the
  paper's labels, with the line each is on; in those of `\cite` (`\citet`,
  `\citep`…), the keys of its `.bib` files, with their titles; in those of
  `\includegraphics`, the paper's figures; in those of `\begin`, common
  environments, with their `\end`; and after a `\`, common commands (Tab goes
  to the next field).
- Resting the pointer on a citation key shows what the Refs tab knows of its
  entry: its title, its authors (shortened), venue and year, how often the
  paper cites it, and links to arXiv and the DOI where the entry has them.
  **Show in Refs** opens the entry in the [Refs tab](#the-sidebar) (so does
  "Show *key* in Refs" in the [palette](#the-palette), with the cursor on the
  key), and **Open** *file:line* opens it in its `.bib` file. A key that no
  `.bib` file has gets a card that says it is not in the bibliography, with a
  button to add an entry.
- Resting the pointer on a reference or a figure shows a card: the line with
  the label, with a link to it, or a preview of the figure.
- Headings and environments fold (the arrows beside the line numbers, or
  Ctrl+Shift+[ and ]; Cmd+Alt+[ and ] on a Mac). The rail at the right edge
  has a mark for each heading of the file; click one to go there.
- Notes are tinted in their author's color. Cmd/Ctrl+B and Cmd/Ctrl+I wrap the
  selection in `\textbf` and `\textit`, and Cmd/Ctrl+/ comments lines out or
  back in.
- The build's errors and warnings are underlined in the text, with a dot beside
  the line; resting the pointer on one shows what the log says. The build's
  state in the bar under the text (or Cmd/Ctrl+Shift+L) opens the build log
  under the text: all its errors and warnings, or only one kind (boxes too
  wide or too loose with the warnings), or the end of the log itself; click
  one to go to its line.
- A colored bar beside a line, with a name at its end, marks the line where
  someone else's cursor is (yours, in another tab of your own preview).
- If the file changed meanwhile (saved in another editor or tab, or a note from
  the viewer), your edits are merged with that change. Where both changed the
  same lines, the pane shows both versions between `<<<<<<<` and `>>>>>>>`
  lines and saves again once you have settled them; or you keep your version or
  the other one whole.
- A file that changes on disk reloads in place. Edits that could not be saved
  yet stay in the browser and are offered back when you open the file again.
- With an [agent plugin](agent-plugins.md) set up, "Polish with the agent" in
  the palette proposes a revision of the selection (or of the paragraph at the
  cursor), shown under it as a word diff to accept (Cmd/Ctrl+Enter) or reject
  (Esc).

## Changes and comparing

- **Change highlights** (Δ or `d`; off by default): a word-level diff of the
  text against a baseline, plus outlines on changed figures. The "vs" button
  switches the baseline: the last push (the commit that the branch's
  remote-tracking branch is at, so no network; the default), the last commit
  (`HEAD`, rebuilt when it moves; the default when nothing was pushed), or the
  previous build. `,` and `.` (or the arrows in the top bar) step through the changes.
- **Compare with an earlier version** (in the ⋯ menu): latexdiff of the working
  tree against a commit that changed the paper's files (those the History tab
  lists), in a new tab. When the document with latexdiff's
  marks doesn't build, it is built again with plainer marks (changes in math,
  figures and citations unmarked), and the tab says "plainer marks". Files that
  `\input` each other in a loop stop the comparison with a message naming them.

## Downloads and the review copy

The download button's menu saves:

- **PDF with notes:** the PDF as built (`<doc>-with-notes.pdf` when the paper
  has notes).
- **PDF without notes (as submitted):** an exact build, as you would submit it,
  saved as `<doc>.pdf`: its own bibtex run (a citation only in a note drops
  out) and as many passes as the references need, made once per build of the
  document.
- **PDF with notes in the margin** (`<doc>-with-margin-notes.pdf`), a copy to
  read the notes away from the preview: the pages without notes, unchanged, on
  wider pages, with each note in a margin beside its column (left of the page
  for the left column of two). A note is typeset as the paper shows it (math,
  references, its author's label and color), numbered at its spot in the text
  and wired to it. In a crowded margin the notes keep their order and are set
  smaller; those that still don't fit continue on pages after the paper, under
  the same numbers. Resolved notes, protected markers, and notes the document
  leaves out (in a conditional that is off, say) are left out. A note that
  can't be pinned to its exact spot (one between paragraphs, say) is placed by
  its source line instead; the status line says how many were. A citation only
  in notes shows its key (with natbib, its authors and year). A landscape page
  shows upright, with the margin beside it. The pages' links don't work in this
  copy.
- **PDF with notes as comments** (`<doc>-with-comments.pdf`), built with the
  copy above: the pages without notes at their own size (a landscape page
  upright), with each note as a PDF comment (a sticky note) where it sits,
  with its author and number. In Acrobat, Preview, Zotero and other PDF
  readers, the notes are listed with the reader's comments, and readers can
  reply to them there. The pages' links don't work in this copy either.
- **arXiv package (.tar.gz)** (`<doc>-arxiv.tar.gz`), the sources to upload to
  arXiv, which publishes them: the files the build without notes reads (no
  unused files, no build leftovers), its `.bbl` (arXiv doesn't run BibTeX),
  and `.tex` files without their `%` comments, their notes' text, and
  `\iffalse` blocks and `comment` environments that take whole lines. What TeX
  reads verbatim stays, and the notes stay switched off. The package is then
  built on its own, as arXiv would, and its PDF compared with the PDF without
  notes: the status line says whether it matches, or where it differs (in red),
  and a package that doesn't build is not saved. The arXiv source check then
  reads the package, for what is left (private terms, say). Made once per
  build of the document.

In a shared preview, every coauthor can download the four PDFs, viewers too;
the arXiv package, which holds every source file, is the owner's.

## The sidebar

Each tab refreshes when it opens and after each build; Checks, Refs, Files
and History also have a refresh button (↻) in their top bar. Files looks
again every 10 seconds while it shows, and History when a new commit comes.
Where the tabs don't fit with their names, they show their icons alone.

- **Outline:** numbered as in the paper (appendix letters too), with pages per
  section.
- **Pages:** thumbnails, with pages over the limit shaded.
- **Notes:** grouped by author.
- **Checks:** the [pre-submission checks](#pre-submission-checks).
- **Figures:** every figure and table, cropped from its page, with its caption;
  click one to go to it.
- **Refs** (editors): the entries of the paper's `.bib` files, with how often
  the paper cites each (3×, 0×: click it to go to the first citation), to
  filter and sort. **Cite** types `\cite{key}` at the source pane's cursor
  (Enter in the filter cites the first entry listed), and **.bib** opens the
  entry. **+** adds an entry: look up an arXiv ID or a DOI, or paste BibTeX,
  then change it if you like and add it to a `.bib` file (a key the paper has
  already is refused). **Check** (the shield) lists keys and titles that are there twice,
  entries never cited, and, from Crossref, years that differ, DOIs it doesn't know, and preprints
  published since. Looking up IDs and the Crossref part of Check go online, to arXiv and Crossref
  (Check sends the cited entries' titles); a preview that doesn't allow that
  says so, while pasting BibTeX and local bibliography checks still work ([setup](setup.md#environment-variables)).
- **Files** (editors): the paper's sources and figures, in folders that fold,
  with a filter and a colored dot for each person who has a file open. Click a
  source to open it in the source pane, or a figure to see it, with a button
  that types its `\includegraphics` at the cursor. **+** makes a new `.tex`,
  `.bib`, `.sty` or `.cls` file (in a folder, if you name one), and the upload
  button adds a figure (PNG, JPEG, PDF, SVG, EPS, WebP or GIF, up to 10 MB); each
  file renames, moves or goes from the buttons on its row. Nothing is ever
  written over a file that is there, a rename keeps a source a source and a
  figure a figure, and the main file stays. Names hold letters, digits, `-`,
  `_`, `+` and dots (but `-`, `+` and `.` can't start one), at most four
  folders deep.
- **History** (editors): the commits that changed the paper's folder, newest
  first, under the changes not committed yet (dot files and the build folder
  left out). Click one to see the files it changed and what changed in each.
  **Compare** shows the paper with what changed since that commit marked, as
  [Compare with an earlier version](#changes-and-comparing) does, and
  **Restore** puts a source file back as that commit left it, or, for a file
  that the commit removed, as it was just before. A file open in the source
  pane is saved first and then shows the restored text; a removed file comes
  back under its name, never over another file.

## Page limit and space

- **Page badge:** main-text pages against the venue's limit, with and without
  notes. The main text ends at the references, or at an earlier unnumbered
  statement that the venue doesn't count; its tooltip names the venue and
  those statements. The limit and the statements come from the style the
  document loads (below); `--page-limit` sets another limit, e.g. 4 for an
  ACL short paper, or a camera-ready's extra page. With another style, there
  is no limit, and the main text ends at the statements that venues such as
  ICLR and ICML don't count: AI use, ethics, reproducibility, impact, and
  acknowledgments.

  | Venue | Style | Pages | Also not counted |
  |---|---|---|---|
  | ICLR | `iclr<year>_conference` | 9 | AI use, ethics and reproducibility statements; acknowledgments |
  | NeurIPS | `neurips_<year>` | 9 | Acknowledgments |
  | COLM | `colm<year>_conference` | 9 | Ethics and reproducibility statements; acknowledgments |
  | ICML | `icml<year>` | 8 | AI disclosure and impact statements; acknowledgments |
  | AISTATS | `aistats<year>` | 8 | AI use statement |
  | UAI | `uai<year>` (class) | 8 | |
  | CoRL | `corl_<year>` | 8 | Acknowledgments |
  | CVPR (and 3DV) | `cvpr` | 8 | LLM usage statement |
  | ICCV | `iccv` | 8 | |
  | WACV | `wacv` | 8 | |
  | ACL, EMNLP, NAACL, EACL, COLING (ARR) | `acl` | 8 (long papers) | Limitations; ethical considerations; acknowledgments |
  | AAAI | `aaai<year>` | 7 | |
  | IJCAI | `ijcai<yy>` | 7 | Ethics statement |
  | ECCV | `eccv` | 14 | |
  | BMVC | `bmvc2k` (class) | 14 | |

  The limits are those of the version for review, and the references and
  everything after them never count. Anything else before them counts, e.g.
  CoRL's Limitations and AAAI's ethics statements. TMLR has no page limit. A
  style that venues with other limits share (`llncs`, `spconf`, `acmart`,
  `IEEEtran`) sets none.
- **Space hints (✂):** marks short last lines of paragraphs and large blank
  gaps in the main text, with arrows to step through them.
- **Two columns:** LaTeX reports the page layout on each build. With two
  columns, the viewer reads the text column by column, ignores review line
  numbers beside either column, and measures page fill, space hints and note
  anchors per column.

## Pre-submission checks

The Checks tab of the sidebar lists, each as ok, info, warning or failure:

- **Anonymity:** author names (git `user.name` and the note-macro comments)
  and `LATEX_WORKBENCH_ANON_TERMS` in the PDF (a setting that is not a regular
  expression is named there); checked when page 1 says "Anonymous", as
  blind-review styles print it.
- **Draft notes and switches**, **undefined references and citations**,
  **placeholder text**.
- **Fonts** (unembedded and Type 3), **raster image resolution**, and **file
  size** (warning past 40 MB, failure past 50 MB).
- **arXiv source:** arXiv publishes the source, so this reads the newest
  arXiv package (in the paper root, a `.tar.gz`, `.tgz` or `.zip` file, or
  folder with a root `.tex`, with `arxiv` in its name; or the one the download
  menu made) and lists what it would expose: `%`
  comments in `.tex` files, notes (hidden ones too), `\iffalse` blocks and
  `comment` environments, private terms (`LATEX_WORKBENCH_PRIVATE_TERMS`), personal
  paths (also in figure PDFs), files the build doesn't read, files over 10 MB,
  leftover build files, and a missing `.bbl`. Private terms, personal paths and
  a missing `.bbl` fail the check; the rest warn. It says when the package is
  older than the sources. Without a package, it reads the files the build reads
  (what uploading the sources as they are would expose) and only informs
  (private terms and personal paths warn). A
  finding in a package file opens the project source when that file is the
  same, or when its line is found there.
- **Bibliography entries** (bibtex warnings) and **bibliography consistency**
  (duplicates, venue names).
- **Generated figures and tables** older than the script that makes them
  (`.py`, `.r`, `.jl`, `.m` or `.ipynb`, anywhere in the paper) or its data.
- **Figure and table placement:** floats off the text area, far from their
  first reference, or never referenced. References are the commands ending in
  `ref` (`\ref`, `\cref`, `\autoref`, macros like `\figref`) and
  `\hyperref[...]`. Pages that hold only floats don't count toward the distance,
  floats in the back matter count only references from there, and rotated
  (`sideways`) floats aren't checked against the text area.
- **Consistent terms**, **typos**, and **overfull lines**.

## The palette

Cmd/Ctrl+K (or Go to… in the top bar) opens a box that goes to a source file,
a heading of the outline, or a command (the theme: Auto, Light or Dark; the
PDF's colors; the layout, the sidebar and its tabs, the change highlights, Notes
on or off, the downloads, Compare, rebuilding, citing or adding a reference…);
type to narrow it down, or start with `>` for the commands alone. Editors also
search the text of every source file in it (Cmd/Ctrl+Shift+F, or Search): each
match opens its file at that spot. Aa matches case, and `.*` takes the text as
a regular expression (not in a shared preview, which searches for the text as
typed).

## Keyboard shortcuts

`?` in the viewer lists the ones your role can use. The tabs of the sidebar,
the source pane and the build log are one stop for Tab each: the arrow keys
move along them, and Enter opens one (Delete closes a file's tab). So are the
theme's Auto, Light and Dark in the ⋯ menu, where the arrow keys choose one.
Rows of the Files tab and the build log open with Enter, and a file's row shows
its buttons while it has the focus.

| Key | Does |
| --- | --- |
| Cmd/Ctrl K | The [palette](#the-palette): go to a file, a heading or a command |
| Cmd/Ctrl Shift F | Search the text of every source file (editors) |
| Cmd/Ctrl F | Search; Enter / Shift Enter for the next / previous match, Esc to clear |
| Cmd/Ctrl G / Shift Cmd/Ctrl G | Next / previous match of the search |
| Ctrl + / Ctrl − | Zoom in / out |
| Ctrl 0 | Fit width |
| Alt ← / Alt → (or Cmd [ / Cmd ]) | Back / forward after a link |
| `d` | Change highlights on / off |
| `,` / `.` | Previous / next change |
| `c` | Comment on the selected text |
| `e` | Split or PDF: the source pane beside the PDF, or not (Cmd/Ctrl S there saves at once) |
| Cmd/Ctrl B, I, / | In the source pane: bold, italic, comment out or back in |
| Ctrl Shift [ / ] (Cmd Alt [ / ] on a Mac) | In the source pane: fold / unfold at the cursor; Ctrl Alt [ / ] folds or unfolds all |
| Esc, then Tab | Leave the source pane for the controls after it (Tab alone indents) |
| Cmd/Ctrl Enter, Esc | On the agent's revision: accept it, dismiss it |
| Cmd/Ctrl Shift L | The build log under the source (editors; in the source pane, with no text selected) |
| Double-click | Open the source line |
| `?` | The list of shortcuts |
