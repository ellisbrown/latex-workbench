"""Notes written from the viewer (POST /note): select text in the PDF, and a note macro of the
author picked in the toolbar goes into the source right after the selected words; the viewer also
edits, resolves (comments out, under a "% RESOLVED <date> (<initials>): <reason>" line), replies to,
and deletes notes. Text that LATEX_WORKBENCH_PROTECTED marks (config.PROTECTED_RE) stays as written: a new
note goes after the paragraph or caption it marks, and the marker itself can't be changed here."""

import bisect
import os
import re
import time
import unicodedata

from . import config
from .commits import charge, commit_others, paused, remember_write, source_budget, updating
from .files import fls_file, project_tex_files, within
from .latex import INPUT_RE, blank_comments, brace_group, escaped, false_blocks, project_macros, read_tex
from .notes import declared_notes, escape_note, note_kinds, notes, shown_notes, source_digests
from .roles import at_least
from .sources import EDITABLE_SIZE, NOTE_LOCK, SourceChanged, SourceTooBig, read_source, write_source, wrote
from .synctex import inverse_search, nearby_sources


# Characters pdflatex sets from UTF-8 without extra packages: ASCII, Latin-1, and the usual
# typographic ones. Others (✓, →, emoji) would stop the build, so notes refuse them.
TYPESETTABLE = set(map(chr, range(0x20, 0x7F))) | set(map(chr, range(0xA0, 0x100))) | set("‘’“”–—…•€")


# Characters of a note's text as written into the source (escaped: a \ becomes \textbackslash{}), of a reply's, and
# of a resolve's reason: a long note is better in the paper's text, and notes must not grow a file without bound.
NOTE_LIMIT = 2000


class Refused(Exception):
    """A note's write that note_request turns down: its (status, JSON)."""


def too_long(written):
    """An error message if written, a note's text as it goes into the source, is past NOTE_LIMIT, else None."""
    return f"a note holds at most {NOTE_LIMIT} characters as written into the source" if len(written) > NOTE_LIMIT else None


CMD_RE = re.compile(r"\\([a-zA-Z@]+)\*?|\\.?", re.S)
# Commands whose (first) argument is not typeset as written: references, citations, labels,
# environment names, file names, colors, lengths, space as wide as some text, a caption's type and settings, text
# measured for a length.
NO_TEXT_ARG_RE = re.compile(r"[a-zA-Z]*ref|[a-zA-Z]*cite[a-zA-Z]*|label|begin|end|includegraphics|input|include|"
                            r"url|href|[hv]space|[hv]?phantom|(?:text|page)?color|definecolor|setlength|addtolength|captionof|captionsetup|"
                            r"setto(?:width|height|depth)")
TWO_ARGS_RE = re.compile(r"setto(?:width|height|depth)")  # (of those, the ones whose second argument is not typeset either)
HEADING_RE = re.compile(r"\\(?:part|chapter|(?:sub)*section|(?:sub)?paragraph|title)\*?\s*$")
PARAGRAPH_BREAK_RE = re.compile(r"\n[ \t]*\n")


def untypesettable(text):
    """An error message for the first character of text that pdflatex can't set, or None."""
    c = next((c for c in text if c not in TYPESETTABLE and not c.isspace()), None)
    return c and f"pdflatex can't set “{c}” (U+{ord(c):04X}); write it out in words"


def plain_key(text):
    """Letters and digits of text, lowercased and without accents: PDF text and source compare on these."""
    return "".join(c for c in unicodedata.normalize("NFKD", text).casefold() if c.isalnum())


def macro_letters(macros):
    """{name: plain_key of the text it typesets} for the paper's macros without arguments (latex.project_macros'
    {name: body}) that typeset some, e.g. \\newcommand{\\method}{FooNet\\xspace}: the PDF shows that text, not the name.
    Read as source_letters reads the source (no \\phantom's text), with the macros they use, six deep."""
    letters = {}
    for _ in range(6):
        letters = {name: source_letters(body, 0, len(body), letters)[0][:1000] for name, body in macros.items()}
    return {name: key for name, key in letters.items() if key}


def source_letters(raw, lo, hi, macros=None):
    """(key, at): plain_key of raw[lo:hi] as it would typeset, roughly (without comments, command
    names, or the arguments of NO_TEXT_ARG_RE commands; a macro of the paper's in macros, macro_letters'
    {name: letters}, as its letters), with at[i] the index in raw of key[i] (for a macro's letters, the
    end of its name)."""
    key, at, i = [], [], lo
    while i < hi:
        c = raw[i]
        if c == "%":  # to the end of the line
            i = raw.find("\n", i)
            i = hi if i < 0 else i
        elif c == "\\":
            m = CMD_RE.match(raw, i)
            i = m.end()
            if m.group(1) and NO_TEXT_ARG_RE.fullmatch(m.group(1)):
                args = 2 if TWO_ARGS_RE.fullmatch(m.group(1)) else 1
                while i < hi:
                    if raw[i].isspace():
                        i += 1
                    elif raw[i] == "[":
                        i = raw.find("]", i)
                        i = hi if i < 0 else i + 1
                    elif raw[i] == "{" and args:
                        i, args = brace_group(raw, i)[1], args - 1
                    elif raw[i] == "\\" and args:  # (an argument without braces: \phantom\method)
                        i, args = CMD_RE.match(raw, i).end(), args - 1
                    else:
                        break
            elif m.group(1) and macros and m.group(1) in macros:
                key.extend(macros[m.group(1)])
                at.extend([m.end() - 1] * len(macros[m.group(1)]))
        else:
            for k in plain_key(c):
                key.append(k)
                at.append(i)
            i += 1
    return "".join(key), at


def bracket_end(raw, i):
    """Index after the [...] at raw[i] (an optional argument, its braces balanced), or after the [ alone if it
    doesn't close before a paragraph break."""
    depth = 0
    for j in range(i + 1, len(raw)):
        c = raw[j]
        depth += {"{": 1, "}": -1}.get(c, 0)
        if depth < 0 or c == "\n" and PARAGRAPH_BREAK_RE.match(raw, j):
            break
        if c == "]" and depth == 0:
            return j + 1
    return i + 1


def token_end(raw, i):
    """Index after the rest of the token raw[i - 1] belongs to: on through punctuation, closing
    braces, and attached commands such as ~\\cite{...} (with their optional arguments, spaces and
    all), to the next space outside braces and math; never past a comment, an alignment tab &, or a
    row break \\\\."""
    depth = 0
    math = raw.count("$", raw.rfind("\n", 0, i) + 1, i) % 2 == 1
    while i < len(raw):
        c = raw[i]
        if c == "\\":
            if raw.startswith("\\\\", i):
                break
            i = CMD_RE.match(raw, i).end()
            while raw.startswith("[", i):  # (as \citep[see][p.~3]{key})
                i = bracket_end(raw, i)
            continue
        if c in "%&" or (c.isspace() and depth == 0 and not math):
            break
        if c == "$":
            math = not math
        elif c == "{":
            depth += 1
        elif c == "}":
            depth = max(0, depth - 1)
        i += 1
    return i


RADII = (3, 12, 40)  # (lines around SyncTeX's: it is usually right; look further only if need be)
LABEL_NUMBER_RE = re.compile(r"[a-z]?\d+[a-z\d]*")  # (the number of a caption's label, as plain_key has it: 1, a1, s3, 2b)
CAPTION_RE = re.compile(r"\\(?:sub)?caption(of)?\*?\s*")
SPACES_RE = re.compile(r"[\s\x7f]*")  # (white space, and blank_comments' mark of a line that was all comment)


def selection_words(selection):
    """The selected PDF text's words, as plain_key has them (none empty)."""
    return [k for k in map(plain_key, selection.split()) if k]


def line_starts(raw):
    return [0] + [m.end() for m in re.finditer("\n", raw)]


def around(starts, first, last, radius, size):
    """(lo, hi): the indexes of the lines from radius lines before line first to radius lines after line last
    (1-based; starts: line_starts)."""
    lo = starts[max(0, first - 1 - radius)]
    return lo, starts[last + radius] if last + radius < len(starts) else size


def words_hit(raw, lo, hi, line, starts, words, macros=None):
    """Where in raw[lo:hi] a note after the selection's words (selection_words) goes: (index, dropped, span), or None.
    After the token where the selection's last words end, the occurrence nearest line (starts: line_starts); trailing
    words not found in the source (math, references) are dropped (dropped counts them), and span is how many of the
    words before them matched (up to 4)."""
    key, at = source_letters(raw, lo, hi, macros)
    for end in range(len(words), 0, -1):
        for span in (4, 3, 2, 1):
            chunk = "".join(words[end - span:end]) if span <= end else ""
            # (one short word alone matches too easily, unless it is the whole selection)
            if len(chunk) < 3 or (span == 1 and len(words) > 1 and len(chunk) < 6):
                continue
            hits = [m.start() for m in re.finditer(re.escape(chunk), key)]
            if hits:
                best = min(hits, key=lambda h: abs(bisect.bisect_right(starts, at[h]) - line))
                return token_end(raw, at[best + len(chunk) - 1] + 1), len(words) - end, span
    return None


def note_site(raw, line, selection, macros=None):
    """(index, dropped): where in raw a note on the selected PDF text goes, given the line SyncTeX
    put the selection's end on: after the token where the selection's last words end (words_hit).
    Trailing words not found in the source (math, references) are dropped (dropped counts them);
    index is None if none are found. macros: macro_letters'."""
    site = find_site([(None, raw, line)], selection, macros)
    return (site[2], site[3]) if site else (None, 0)


def caption_text(raw, line, starts):
    """(start, end): the text (the indexes inside its braces) of the caption (\\caption, \\captionof, \\subcaption)
    whose text ends on line or runs through it, with no other text on its first line or the line of its closing brace,
    or None. SyncTeX puts a caption's words on that line: TeX typesets them from the argument it has read by then."""
    text, found = blank_comments(raw), None
    for m in CAPTION_RE.finditer(text):
        i = m.end()
        if m.group(1):  # (\captionof{type})
            if not text.startswith("{", i):
                continue
            i = brace_group(text, i)[1]
        i = SPACES_RE.match(text, i).end()
        if text.startswith("[", i):  # (a short caption, for the list of figures)
            depth = 0
            for j in range(i, len(text)):
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                if text[j] == "]" and depth == 0:
                    break
            i = SPACES_RE.match(text, j + 1).end()
        if not text.startswith("{", i):
            continue
        end = brace_group(text, i)[1]
        if not bisect.bisect_right(starts, i) <= line <= bisect.bisect_right(starts, end - 1):
            continue
        first, close = bisect.bisect_right(starts, m.start()), bisect.bisect_right(starts, end - 1)
        before = source_letters(raw, starts[first - 1], m.start())[0]  # (no other text on the caption's lines)
        after = source_letters(raw, end, starts[close] if close < len(starts) else len(raw))[0]
        if not before and not after:
            found = (i + 1, end - 1)
    return found


def caption_site(raw, line, starts, words, macros=None):
    """(index, dropped, lead) for a selection in a caption that starts with its label (Table 1, Fig. 2:), which the
    class typesets and the source lacks: after the words that follow the label, in the caption's text; for a
    selection of the label alone, at the start of the text (lead: the note goes before it). None otherwise."""
    cap = caption_text(raw, line, starts)
    if not cap or len(words) < 2 or not words[0].isalpha() or not LABEL_NUMBER_RE.fullmatch(words[1]):
        return None
    if words[2:]:
        hit = words_hit(raw, *cap, line, starts, words[2:], macros)
        return hit and (hit[0], hit[1], False)
    return SPACES_RE.match(blank_comments(raw), cap[0], cap[1]).end(), 0, True


def find_site(sources, selection, macros=None, included=None):
    """Where a note on the selected PDF text goes: (key, raw, index, dropped, lead), or None if none of the words are
    found. sources: [(key, raw, line)], the source lines the selection's end may be on, the likeliest first
    (synctex.nearby_sources); a key names one source (its path, say). macros: macro_letters'.

    First, in a caption that ends on the first source's line or runs through it (caption_text), as SyncTeX puts all of
    a caption's words on the line of its closing brace: in its text alone, then for a selection that starts with the
    caption's label, which the class typesets and the source lacks (caption_site; lead: the note goes before the
    caption's text). Then radius by radius (RADII), the first at which a source's lines around its line (or its
    caption) hold the words (words_hit) wins, the first such source in order; a source but the first counts only
    within RADII[0] lines, with none of the words dropped and two or more matched (or a one-word selection). Last, the files that an \\input or \\include within RADII[0]
    lines of a source's line reads: included(key, raw, lo, hi) gives their [(key, raw)] for such commands in raw[lo:hi]."""
    words = selection_words(selection)
    sources = [(key, raw, starts, min(max(line, 1), len(starts)))
               for key, raw, line in sources for starts in (line_starts(raw),)]

    def first_of(hits):
        """find_site's answer for the first good one of hits, [(rank, key, raw, words_hit's)], or None."""
        for rank, key, raw, hit in hits:
            if hit and (rank == 0 or not hit[1] and hit[2] >= min(2, len(words))):
                return key, raw, hit[0], hit[1], False
        return None

    caps = [caption_text(raw, line, starts) for key, raw, starts, line in sources]
    if sources and caps[0]:
        key, raw, starts, line = sources[0]
        if site := first_of([(0, key, raw, words_hit(raw, *caps[0], line, starts, words, macros))]):
            return site
        if site := caption_site(raw, line, starts, words, macros):
            return key, raw, *site
    spans = [(min(bisect.bisect_right(starts, cap[0]), line), max(bisect.bisect_right(starts, cap[1]), line)) if cap
             else (line, line) for (key, raw, starts, line), cap in zip(sources, caps)]
    for radius in RADII:
        if site := first_of([(rank, key, raw, words_hit(raw, *around(starts, *spans[rank], radius, len(raw)), line, starts,
                                                       words, macros))
                            for rank, (key, raw, starts, line) in enumerate(sources) if rank == 0 or radius == RADII[0]]):
            return site
    for key, raw, starts, line in sources if included else ():
        for child, text in included(key, raw, *around(starts, line, line, RADII[0], len(raw))):
            if hit := words_hit(text, 0, len(text), 1, line_starts(text), words, macros):
                return child, text, hit[0], hit[1], False
    return None


def enclosing_group(text, lo, pos):
    """Index of the innermost { still open at pos, scanning from lo, or None."""
    stack = []
    for j in range(lo, pos):
        if text[j] not in "{}" or escaped(text, j):
            continue
        if text[j] == "{":
            stack.append(j)
        elif stack:
            stack.pop()
    return stack[-1] if stack else None


def safe_site(raw, pos, note_macros=()):
    """(index, protected): where a note meant for raw[pos] goes. Out of a heading's argument or
    another note (after it), and out of text marked LATEX_WORKBENCH_PROTECTED: after the caption or other
    group holding the marker, or after a marker that ends the paragraph or starts the next one."""
    text = blank_comments(raw)  # (a commented-out marker protects nothing)
    breaks = list(PARAGRAPH_BREAK_RE.finditer(text))
    start = max([b.end() for b in breaks if b.end() <= pos], default=0)
    following = [b for b in breaks if b.start() >= pos]
    end = following[0].start() if following else len(text)
    note_re = re.compile(r"\\(?:%s)\s*$" % "|".join(map(re.escape, note_macros))) if note_macros else None
    group, outside = enclosing_group(text, start, pos), None
    while group is not None:  # innermost to outermost
        if HEADING_RE.search(text, start, group) or (note_re and note_re.search(text, start, group)):
            outside = group
        group = enclosing_group(text, start, group)
    if outside is not None:
        pos = brace_group(text, outside)[1]
    if not config.PROTECTED_RE:
        return pos, False
    markers = list(config.PROTECTED_RE.finditer(text, start, end))
    if following:  # a marker opening the next paragraph protects this one
        m = config.PROTECTED_RE.match(text, re.compile(r"\s*").match(text, following[0].end()).end())
        markers += [m] if m else []
    sites = []
    for m in markers:
        group = enclosing_group(text, start, m.start())
        sites.append(brace_group(text, group)[1] if group is not None else m.end())
    site = min((s for s in sites if s >= pos), default=None)
    return (site, True) if site is not None else (pos, False)


def note_request(server, req, user):
    """POST /note, from user (a principal): add a note at a selection in the PDF, or edit, resolve, reply
    to, or delete one. Returns (status, JSON).

    Every request names pdf (the published PDF), whose last build lists the paper's .tex files.
    add: page, x, y (PDF points from the page's top-left, at the selection's end), clean (the
    notes-free PDF), selection (its text), macro, and text (plain; escaped here).
    edit / resolve / reply / delete: source (a .tex path in the paper), line, macro, and tex (the
    note's argument as /notes and /margin gave it); edit also text (plain) or latex (written as is);
    resolve also who (the resolver's note macro, for the initials) and text (the reason); reply also
    who (the replier's note macro) and text (plain).

    A coauthor in shared mode (user, a principal other than the owner) writes as their own note
    macro whatever macro or who the request names, edits and deletes only their own notes, writes
    LaTeX (latex) only as an editor, and only in the shared document; anyone who may comment may
    resolve anyone's note. While the shared copy can't take a write (a git merge in progress, or
    others' edits there can't be committed first), 503 (updating). A note's text, a reply's and a resolve's reason
    take at most NOTE_LIMIT characters as written, and no note takes a file past EDITABLE_SIZE (413); a coauthor's notes
    count against what they write in a day (source_budget: with LATEX_WORKBENCH_COMMIT, a file not among their writes still
    to commit costs its size), past which 429.
    """
    root, real_root = server.paper_root, os.path.realpath(server.paper_root)
    try:
        action, pdf = req.get("action", "add"), req["pdf"]
        if not isinstance(pdf, str) or not pdf.endswith(".pdf") or os.path.basename(pdf) != pdf:
            return 400, {"error": "bad pdf"}
        coauthor = user["role"] != "owner"
        if coauthor and not at_least(user, "commenter"):
            return 403, {"error": "viewers can read the notes but not write them"}
        if coauthor and pdf != server.default_pdf:
            return 403, {"error": f"this preview shares {server.default_pdf} only"}
        if coauthor and "latex" in req and user["role"] == "commenter":
            return 403, {"error": "commenters write notes as plain text (LaTeX takes the editor role)"}
        files = {os.path.realpath(p): p for p in project_tex_files(root, fls_file(root, pdf))}
        kinds = note_kinds((read_tex(p) for p in files.values()), declared_notes(files.values()))
        if coauthor and user["macro"] not in kinds:
            return 403, {"error": f"your note macro \\{user['macro']} is not defined in the paper" if user["macro"]
                         else "the users file gives you no note macro, so you can't write notes"}
        if coauthor and action in ("add", "resolve", "reply"):  # (as themselves, whoever the request says)
            req = {**req, ("macro" if action == "add" else "who"): user["macro"]}
        macro = req["macro"]
        if macro not in kinds:
            return 400, {"error": f"\\{macro} is not a note macro of this paper"}
        if coauthor and action in ("edit", "delete") and macro != user["macro"]:
            return 403, {"error": "you can edit or delete only your own notes"}
        if action == "add":
            spot = int(req["page"]), float(req["x"]), float(req["y"]), bool(req.get("clean"))
            found = inverse_search(root, pdf, *spot)
            if isinstance(found[0], int):
                return found[0], {"error": found[1]}
            src, line = found
            near = nearby_sources(root, pdf, *spot, found)
        elif action in ("edit", "resolve", "reply", "delete"):
            src, line = os.path.join(root, req["source"]), int(req["line"])
            if action in ("resolve", "reply") and req["who"] not in kinds:
                return 400, {"error": f"\\{req['who']} is not a note macro of this paper"}
        else:
            return 400, {"error": f"unknown action {action}"}
        asked = (str(req["source"]) if action != "add"  # (as asked or found: never where a link leads)
                 else os.path.relpath(src, root if within(src, root) else real_root))
        src = os.path.realpath(src)
        rel = os.path.relpath(src, real_root)  # (as the editor and the Files tab name it, for the daily budget and commits)
        if src not in files:
            return 403, {"error": f"{asked} is not one of the paper's .tex files"}
        if action == "add":  # (the lines to try, each file as checked here: never resolved again)
            order = [(src, line) if spot == found else (real, spot[1]) for spot in near
                     for real in (os.path.realpath(spot[0]),) if spot == found or real in files]
        with NOTE_LOCK:
            if paused(server):
                return updating()
            raw = read_source(src)

            def write(path, old, new):  # (within what user may write today; others' edits there committed first, as theirs)
                refusal, cost = source_budget(server, user, rel, old.encode("utf-8"), new.encode("utf-8"))
                if refusal:
                    raise Refused(*refusal)
                if not commit_others(server, user, rel):  # (LATEX_WORKBENCH_COMMIT)
                    raise Refused(*updating())
                write_source(path, old, new)
                charge(server, user, cost)

            try:
                if action == "add":
                    result = add_site(root, files, (src, raw, line), order, req)
                    if result[0] != 200:
                        return result
                    src, raw, site = result[1]
                    rel = os.path.relpath(src, real_root)  # (the file the note goes in: write's, the budget's and the commit's)
                    result = add_note(src, rel, raw, site, macro, kinds[macro], req, list(kinds), write)
                else:
                    hidden_guard = None
                    if coauthor and not at_least(user, "editor"):
                        kept = (getattr(server, "shared", None) or {}).get("shown")
                        if not kept:
                            visible = set()
                        elif kept.get("sources") == source_digests(root, pdf):
                            visible = {
                                (n.get("file"), n.get("macro"), " ".join((n.get("tex") or "").replace("\x7f", " ").split()))
                                for n in shown_notes(server, pdf, notes(root, pdf))
                            }
                            kept["visible"] = set(visible)
                        else:  # (stale build: fail closed to notes already shown by the last build or written via /note since)
                            visible = set(kept.get("visible") or ())
                        hidden_guard = (visible, rel)
                    result = change_note(src, rel, raw, line, macro, action, req, kinds, write, hidden_guard=hidden_guard)
            except Refused as e:
                return e.args
            if result[0] == 200:
                if config.SHARED and (kept := (getattr(server, "shared", None) or {}).get("shown")) is not None \
                        and action in ("add", "edit", "reply"):
                    kept.setdefault("visible", set()).add((rel, result[1].get("macro", macro),
                                                           " ".join(str(result[1].get("tex", "")).split())))
                remember_write(server, user, rel, "notes")  # (to be committed as theirs: LATEX_WORKBENCH_COMMIT)
                wrote(server, user, rel)
        return result
    except UnicodeDecodeError:
        return 415, {"error": "the source file is not UTF-8"}
    except (KeyError, TypeError, ValueError) as e:
        return 400, {"error": f"bad request ({type(e).__name__}: {e})"}
    except SourceChanged:
        return 409, {"error": "the source file changed meanwhile (saved in an editor?); try again"}
    except SourceTooBig:
        return 413, {"error": f"the source file would grow past {EDITABLE_SIZE // 1_000_000} MB, which the editor no longer opens"}


def add_site(root, files, found, order, req):
    """Where a new note goes, for note_request: (200, (path, raw, (index, dropped, lead))) with the text of the file it
    goes in, or (status, error). found: (path, raw, line), inverse_search's answer (its real path) and its file's text;
    order: the source lines to try, found's among them (synctex.nearby_sources), each a real path that note_request
    checked; files: the paper's .tex files, {real path: path}. The note's text is checked first (400 for one pdflatex
    can't set, or none; 413 past NOTE_LIMIT)."""
    typed = unicodedata.normalize("NFC", str(req["text"]))
    if error := untypesettable(typed):
        return 400, {"error": error}
    if not (text := escape_note(typed)):
        return 400, {"error": "empty note"}
    if error := too_long(text):
        return 413, {"error": error}
    texts = {found[0]: found[1]}

    def text_of(path):
        if path not in texts:
            try:
                texts[path] = read_source(path) if path in files else None
            except (OSError, UnicodeDecodeError, SourceChanged):
                texts[path] = None
        return texts[path]

    def included(path, raw, lo, hi):  # (the paper's .tex files that \input or \include in raw[lo:hi] read)
        for m in INPUT_RE.finditer(blank_comments(raw), lo, hi):
            name = os.path.join(root, m.group(1).strip())
            child = next((p for p in map(os.path.realpath, (name, name + ".tex")) if p in files and p != path), None)
            if child and text_of(child) is not None:
                yield child, texts[child]

    sources = [(path, text_of(path), n) for path, n in dict.fromkeys(order) if text_of(path) is not None]
    macros = macro_letters(project_macros(root, fls_file(root, req["pdf"])))
    site = find_site(sources, str(req.get("selection", "")), macros, included)
    if site is None:
        rel = os.path.relpath(found[0], root)
        return 422, {"error": f"couldn't find the selected words near {rel}:{found[2]}; select a few words of plain text"}
    return 200, (site[0], site[1], site[2:])


def add_note(src, rel, raw, site, macro, author, req, note_macros, write=write_source):
    """Write \\<macro>{text} at site, add_site's (index, dropped, lead), in raw (the text of src): after the selected
    words, or before the caption text that follows a selected label (lead), or where safe_site moves it; with write
    (note_request's: within what the user may write)."""
    pos, dropped, lead = site
    text = escape_note(unicodedata.normalize("NFC", str(req["text"])))  # (add_site checked it)
    at, protected = safe_site(raw, pos, note_macros)
    note = f"\\{macro}{{{text}}}"
    write(src, raw, raw[:at] + (f"{note} " if lead and at == pos else f" {note}") + raw[at:])
    return 200, {"source": rel, "line": raw.count("\n", 0, at) + 1, "author": author, "protected": protected,
                 "dropped": dropped, "macro": macro, "tex": text}


def cut_note(raw, start, end):
    """(new, after): raw without the note at raw[start:end], and the index in new where the line
    after the note's begins. A note alone on its line(s) takes the line with it; otherwise the
    space before it goes too, as add_note wrote it."""
    bol, eol = raw.rfind("\n", 0, start) + 1, raw.find("\n", end)
    eol = len(raw) if eol < 0 else eol
    if not raw[bol:start].strip() and not raw[end:eol].strip():  # the note's own line: remove the line
        return (raw[:bol] + raw[eol + 1:], bol) if eol < len(raw) else (raw[:max(0, bol - 1)], max(0, bol - 1))
    spaced = start > 0 and raw[start - 1] in " \t" and (end == len(raw) or raw[end].isspace())
    new = raw[:start - spaced] + raw[end:]
    return new, new.find("\n", start - spaced) + 1 or len(new)


def change_note(src, rel, raw, line, macro, action, req, kinds, write=write_source, hidden_guard=None):
    """Edit, resolve, reply to, or delete the \\<macro>{tex} use nearest line of raw (the text of src), with write (as
    add_note); kinds is {note macro: author label}. When hidden_guard is given (commenters in shared mode: (visible set
    or None, rel)), notes inside \\iffalse blocks and (when the build's sources are current) notes absent from shown_notes
    are treated as not found so hidden notes cannot be probed or modified."""
    text = re.sub(r"((?<!\\)(?:\\\\)*)%.*", lambda m: m.group(1) + " " * (len(m.group()) - len(m.group(1))), raw)  # (notes in comments don't count)
    hidden = false_blocks(text) if hidden_guard is not None else ()
    visible = hidden_guard[0] if hidden_guard is not None else None
    want = " ".join(str(req["tex"]).split())
    uses = []
    for m in re.finditer(r"\\(%s)\s*(?=\{)" % re.escape(macro), text):
        end = brace_group(text, m.end())[1]
        if any(s <= m.start() < e for s, e in hidden):
            continue
        norm = " ".join(text[m.end() + 1:end - 1].split())
        if norm == want:
            at_line = text.count("\n", 0, m.start()) + 1
            if visible is not None and (rel, macro, norm) not in visible:
                continue
            uses.append((abs(at_line - line), m.start(), m.end(), end))
    if not uses:
        return 409, {"error": f"this note is no longer in {rel} as shown; wait for the rebuild and try again"}
    _, start, brace, end = min(uses)  # the one nearest its line (lines move as the file is edited)
    if config.PROTECTED_RE and config.PROTECTED_RE.search(raw[start:end]):
        return 403, {"error": "this note marks protected text; edit it in the source if you mean to"}
    out = {"source": rel, "line": raw.count("\n", 0, start) + 1}
    if action == "delete":
        new = cut_note(raw, start, end)[0]
    elif action == "edit":
        typed = unicodedata.normalize("NFC", str(req["latex"] if "latex" in req else req["text"]))
        if error := untypesettable(typed):
            return 400, {"error": error}
        body = typed if "latex" in req else escape_note(typed)
        if not body.strip():
            return 400, {"error": "empty note (delete it instead)"}
        if error := too_long(body):
            return 413, {"error": error}
        if brace_group("{" + body + "}", 0)[1] != len(body) + 2 or re.search(r"(?<!\\)(?:\\\\)*%|\r?\n[ \t]*\r?\n", body):
            return 400, {"error": "unbalanced braces, a % comment, or a blank line in the note's LaTeX"}
        new = raw[:brace + 1] + body + raw[end - 1:]
        out["tex"] = " ".join(body.split())
    else:  # resolve, reply: typed text, on one line
        typed = " ".join(unicodedata.normalize("NFC", str(req["text"])).split())
        if error := untypesettable(typed):
            return 400, {"error": error}
        if not typed:
            return 400, {"error": "say why it is resolved" if action == "resolve" else "empty reply"}
        if error := too_long(typed if action == "resolve" else escape_note(typed)):  # (a reason is written as typed, in a comment)
            return 413, {"error": error}
        who = req["who"]
        if action == "reply":  # right after the note (or after the protected text it sits in)
            site, out["protected"] = safe_site(raw, end, list(kinds))
            out.update(line=raw.count("\n", 0, site) + 1, author=kinds[who], macro=who, tex=escape_note(typed))
            new = raw[:site] + f" \\{who}{{{out['tex']}}}" + raw[site:]
        else:  # commented out on its own lines after the note's line, every line with %, with the
            # line's indentation; a comment-only line doesn't end a paragraph
            bol = raw.rfind("\n", 0, start) + 1
            indent = re.match(r"[ \t]*", raw[bol:]).group()
            nl = "\r\n" if "\r\n" in raw[bol:raw.find("\n", end) + 1 or len(raw)] else "\n"
            lines = [f"RESOLVED {time.strftime('%Y-%m-%d')} ({kinds[who]}): {typed}"] + raw[start:end].split("\n")
            block = "".join(f"{indent}% {row.strip()}".rstrip() + nl for row in lines)
            new, after = cut_note(raw, start, end)
            new = new[:after] + ("" if after == 0 or new[after - 1] == "\n" else nl) + block + new[after:]
    write(src, raw, new)
    return 200, out
