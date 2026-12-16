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
from .latex import BRACE_RE, INPUT_RE, Braces, blank_comments, brace_group, escaped, false_blocks, project_macros, read_tex
from .notes import declared_notes, escape_note, note_kinds, notes, shown_notes, source_digests
from .roles import at_least
from .sources import EDITABLE_SIZE, NOTE_LOCK, SourceChanged, SourceTooBig, read_source, write_source, wrote
from .synctex import note_sources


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


# The commands that define a macro: the name they define, its arguments' specification and its body are not typeset
# there (definition_end).
DEFINE_RE = re.compile(r"(?:new|renew|provide)(?:command|robustcmd)|DeclareRobustCommand|"
                       r"(?:New|Renew|Provide|Declare)(?:Expandable)?DocumentCommand|[gex]?def|let")
LET_RE = re.compile(r"\s*=?\s*")
SPACES_RE = re.compile(r"[\s\x7f]*")  # (white space, and blank_comments' mark of a line that was all comment)
# Text typeset as written: \verb|...| and the verbatim environments, where a \def is no definition and no note goes.
VERB = r"\\verb\*?(?P<delim>[^a-zA-Z\s*])[^\n]*?(?:(?P=delim)|$)"
VERBATIM = r"\\begin\s*\{(?P<env>verbatim\*?|Verbatim\*?|lstlisting|minted|comment)\}"
VERB_RE, VERBATIM_RE = re.compile(VERB, re.M), re.compile(VERBATIM)
DEFINITION_OR_VERBATIM_RE = re.compile(r"\\(?P<define>%s)(?![a-zA-Z@])\*?|(?P<verb>%s)|%s" % (DEFINE_RE.pattern, VERB, VERBATIM), re.M)
# Bounds on the letters that the paper's macros add (MacroText, source_letters): each macro's text counts up to
# MACRO_LETTERS letters, the bodies read for one note's placement up to MACRO_WORK characters in all, and the letters
# that macros add to a stretch of the source up to MACRO_SHARE times its length (plus MACRO_LETTERS); so that no macro,
# however long or often used, makes a placement slow or large (it runs holding NOTE_LOCK).
MACRO_LETTERS, MACRO_WORK, MACRO_SHARE = 1000, 100_000, 2


class MacroText:
    """The letters that the paper's macros without arguments typeset (latex.project_macros' {name: body}, e.g.
    \\newcommand{\\method}{FooNet\\xspace}): the PDF shows that text, not the name. Each macro's are read when first
    asked for, as source_letters reads the source (no \\phantom's text), with the macros it uses, six deep; within
    MACRO_LETTERS and MACRO_WORK (past which a macro not read yet typesets nothing). Only a macro's letters read in
    full are kept, with how deep they go (so that a macro kept counts as deep as it is): not those cut short by the
    depth, a macro that uses itself, or MACRO_WORK."""

    def __init__(self, bodies):
        self.bodies, self.known, self.work, self.active, self.cut, self.deep = bodies, {}, MACRO_WORK, [], False, 0

    def __bool__(self):
        return bool(self.bodies)

    def letters(self, name):
        """The letters that \\<name> typesets, or None if it is none of the paper's macros."""
        if name not in self.bodies:
            return None
        if name in self.known and len(self.active) + self.known[name][1] <= 6:
            self.deep = max(self.deep, self.known[name][1])
            return self.known[name][0]
        if len(self.active) >= 6 or name in self.active or self.work <= 0:
            self.cut = True  # (so what uses it isn't kept either)
            return ""
        body = self.bodies[name][:self.work]
        self.work -= len(body)
        outer = (self.cut, self.deep) if self.active else (False, 0)
        self.cut, self.deep = len(body) < len(self.bodies[name]), 0
        self.active.append(name)
        try:
            text = source_letters(body, 0, len(body), self, MACRO_LETTERS)[0]
        finally:
            self.active.pop()
        if not self.cut:
            self.known[name] = text, self.deep + 1
        self.cut, self.deep = self.cut or outer[0], max(outer[1], self.deep + 1)
        return text


def source_letters(raw, lo, hi, macros=None, limit=None):
    """(key, at): plain_key of raw[lo:hi] as it would typeset, roughly (without comments, command names, the arguments
    of NO_TEXT_ARG_RE commands, or definitions; a macro of the paper's as its letters, from macros, a MacroText), with
    at[i] the index in raw of key[i] (for a macro's letters, the end of its name). At most limit letters; the macros'
    letters at most MACRO_SHARE times as many as raw[lo:hi] has characters, plus MACRO_LETTERS (then a macro adds
    none). Nothing past hi is read, but for a few characters of a command's name."""
    key, at, i = [], [], lo
    room = MACRO_SHARE * (hi - lo) + MACRO_LETTERS
    while i < hi and (limit is None or len(key) < limit):
        c = raw[i]
        if c == "%":  # to the end of the line
            i = raw.find("\n", i, hi)
            i = hi if i < 0 else i
        elif c == "\\":
            m = CMD_RE.match(raw, i)
            i, name = m.end(), m.group(1)
            if not name:
                continue
            if name == "verb" and (verb := VERB_RE.match(raw, m.start())):  # (verbatim text: no note goes there)
                i = min(hi, verb.end())
            elif name == "begin" and (verbatim := VERBATIM_RE.match(raw, m.start())):
                i = verbatim_end(raw, verbatim, hi)
            elif NO_TEXT_ARG_RE.fullmatch(name):
                i = arguments_end(raw, i, hi, 2 if TWO_ARGS_RE.fullmatch(name) else 1)
            elif DEFINE_RE.fullmatch(name):
                i = definition_end(raw, i, hi, name)
            elif macros is not None and room > 0 and (text := macros.letters(name)):
                text = text[:room]
                room -= len(text)
                key.extend(text)
                at.extend([m.end() - 1] * len(text))
        else:
            if not c.isascii():
                for k in plain_key(c):
                    key.append(k)
                    at.append(i)
            elif c.isalnum():  # (plain_key's, quicker)
                key.append(c.lower())
                at.append(i)
            i += 1
    if limit is not None:
        del key[limit:], at[limit:]
    return "".join(key), at


def group_end(raw, i, hi):
    """Index after the {...} group at raw[i], as brace_group finds it, or hi if it doesn't close before hi (brace_group
    reads on to the end of the text for a group that doesn't close: for many of them, a time quadratic in the text's
    length)."""
    depth = 0
    for m in BRACE_RE.finditer(raw, i, hi):
        if not escaped(raw, m.start()):
            depth += 1 if m.group() == "{" else -1
            if depth == 0:
                return m.end()
    return hi


def arguments_end(raw, i, hi, args):
    """Index after the args arguments (and any [...] options) of a command, from raw[i] just after its name; not past
    hi."""
    while i < hi:
        if raw[i].isspace():
            i += 1
        elif raw[i] == "[":
            i = raw.find("]", i, hi)
            i = hi if i < 0 else i + 1
        elif raw[i] == "{" and args:
            i, args = group_end(raw, i, hi), args - 1
        elif raw[i] == "\\" and args:  # (an argument without braces: \phantom\method)
            i, args = CMD_RE.match(raw, i).end(), args - 1
        else:
            break
    return i


def blank_end(raw, i, hi):
    """Index of the first character from raw[i] on that is neither white space (nor blank_comments' mark) nor in a
    comment, or hi."""
    while i < hi:
        if raw[i].isspace() or raw[i] == "\x7f":
            i += 1
        elif raw[i] == "%":
            i = raw.find("\n", i, hi)
            i = hi if i < 0 else i + 1
        else:
            break
    return min(i, hi)


def definition_end(raw, i, hi, command):
    """Index after the rest of a definition, from raw[i] just after its command (DEFINE_RE's): the name it defines,
    its arguments' specification and its body, comments among them, none of which is typeset there (a note among them
    would break the definition, or go into every use of the macro); not past hi. One whose body or option doesn't end
    (before a paragraph break, for an option) is taken to run to hi: where it ends is unknown, so no note goes there."""
    i = blank_end(raw, i, hi)
    if raw.startswith("{", i):  # (\newcommand{\name})
        i = group_end(raw, i, hi)
    elif raw.startswith("\\", i):
        i = CMD_RE.match(raw, i).end()
    else:
        return i
    if command == "let":  # (\let\a\b, \let\a=\b)
        i = LET_RE.match(raw, i, hi).end()
        return min(hi, CMD_RE.match(raw, i).end() if raw.startswith("\\", i) else i + 1)
    if command.endswith("def"):  # (its parameters, #1#2 or delimited, run to its body)
        j = raw.find("{", i, hi)
        return hi if j < 0 else group_end(raw, j, hi)
    groups = 2 if command.endswith("DocumentCommand") else 1  # (an argument specification, then the body)
    while groups and (i := blank_end(raw, i, hi)) < hi:
        if raw[i] == "[":
            if (end := bracket_end(raw, i, hi)) == i + 1:
                return hi
            i = end
        elif raw[i] == "{":
            i, groups = group_end(raw, i, hi), groups - 1
        else:
            break
    return i


def inside_definition(raw, i, spans):
    """The end of the definition that holds raw[i] (spans: definitions(raw)), or None if none does."""
    k = bisect.bisect_right(spans, (i, len(raw) + 1)) - 1
    return spans[k][1] if k >= 0 and spans[k][0] < i < spans[k][1] else None


def verbatim_end(raw, m, hi):
    """Index after the verbatim environment that a match m of VERBATIM begins (after its \\end), or hi if it doesn't end
    before hi."""
    end = raw.find("\\end{%s}" % m.group("env"), m.end(), hi)
    return hi if end < 0 else end + len("\\end{%s}" % m.group("env"))


def definitions(raw):
    """[(start, end)] of the definitions in raw (definition_end's), in order, none inside another or in verbatim text: a
    note never goes there, and a stretch searched for the selection's words starts after one it would start in. In a
    time linear in raw's length."""
    text, spans, after = blank_comments(raw), [], 0
    for m in DEFINITION_OR_VERBATIM_RE.finditer(text):
        if m.start() < after or escaped(text, m.start()):
            continue
        if m.group("define"):
            after = definition_end(text, m.end(), len(text), m.group("define"))
            spans.append((m.start(), after))
        else:
            after = m.end() if m.group("verb") else verbatim_end(text, m, len(text))
    return spans


def bracket_end(raw, i, hi=None):
    """Index after the [...] at raw[i] (an optional argument, its braces balanced), or after the [ alone if it
    doesn't close before a paragraph break (or hi)."""
    depth = 0
    for j in range(i + 1, len(raw) if hi is None else hi):
        c = raw[j]
        if c in "{}" and not escaped(raw, j):
            depth += 1 if c == "{" else -1
        if depth < 0 or c == "\n" and PARAGRAPH_BREAK_RE.match(raw, j):
            break
        if c == "]" and depth == 0 and not escaped(raw, j):  # (\] is no bracket)
            return j + 1
    return i + 1


def token_end(raw, i):
    """Index after the rest of the token raw[i - 1] belongs to: on through punctuation, closing
    braces, and attached commands such as ~\\cite{...} (with their optional arguments, spaces and
    all), to the next space outside braces and math; never past a comment, an alignment tab &, a
    row break \\\\, or into a definition, nor onto a command whose option doesn't close (before it)."""
    depth = 0
    math = raw.count("$", raw.rfind("\n", 0, i) + 1, i) % 2 == 1
    while i < len(raw):
        c = raw[i]
        if c == "\\":
            m = CMD_RE.match(raw, i)
            if raw.startswith("\\\\", i) or m.group(1) and DEFINE_RE.fullmatch(m.group(1)):
                break
            j = m.end()
            while raw.startswith("[", j):  # (as \citep[see][p.~3]{key})
                if (end := bracket_end(raw, j)) == j + 1:
                    return i
                j = end
            i = j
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
SELECTION_WORDS = 64  # (the selection's last words that count: the note goes after them)
# (find_site's last resort: the most files it reads, the most bytes of a file it reads, and the characters it searches)
INCLUDED_FILES, INCLUDED_BYTES, INCLUDED_CHARS = 4, 1_000_000, 200_000
COMMAND_RE = re.compile(r"\\[a-zA-Z@]")  # (a control word: in a match of the source's own letters, maybe a macro)
LABEL_NUMBER_RE = re.compile(r"[a-z]?\d+[a-z\d]*")  # (the number of a caption's label, as plain_key has it: 1, a1, s3, 2b)
CAPTION_RE = re.compile(r"\\(sub)?caption(of)?(\*)?\s*")
ENV_RE = re.compile(r"\\(begin|end)\s*\{\s*([^{}\s]+)\s*\}")
FLOAT_RE = re.compile(r"(?:wrap|sideways|SC)?(figure|table|algorithm)\*?|sub(?:figure|table)")
# The words that a caption's label starts with (as plain_key has them), by the kind of float; and the macros that name
# it, which the paper may set (\renewcommand{\figurename}{Fig.}).
LABEL_WORDS = {"figure": ("figure", "fig"), "table": ("table", "tab"), "algorithm": ("algorithm", "alg")}
LABEL_NAMES = {"figure": "figurename", "table": "tablename"}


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


def words_hit(raw, key, at, line, starts, words):
    """Where in raw a note after the selection's words (selection_words) goes: (index, dropped, span, first, last), or
    None; key and at: source_letters' of the stretch of raw to look in. After the token where the selection's last words
    end, the occurrence nearest line (starts: line_starts); trailing words not found in the source (math, references)
    are dropped (dropped counts them), span is how many of the words before them matched (up to 4), and first and last
    are the indexes in raw of the match's first and last letters."""
    for end in range(len(words), 0, -1):
        for span in (4, 3, 2, 1):
            chunk = "".join(words[end - span:end]) if span <= end else ""
            # (one short word alone matches too easily, unless it is the whole selection)
            if len(chunk) < 3 or (span == 1 and len(words) > 1 and len(chunk) < 6):
                continue
            hits = [m.start() for m in re.finditer(re.escape(chunk), key)]
            if hits:
                best = min(hits, key=lambda h: abs(bisect.bisect_right(starts, at[h]) - line))
                last = at[best + len(chunk) - 1]
                return token_end(raw, last + 1), len(words) - end, span, at[best], last
    return None


def grade(hit, words):
    """How well words_hit's hit holds words: 2 for all of them (their last four, at most), 1 for two or more of the last
    ones (or the one word), 0 for some, with trailing ones dropped; with the dropped words and the span to break ties."""
    whole = 2 if hit[2] >= min(4, len(words)) else 1 if hit[2] >= min(2, len(words)) else 0
    return (whole if not hit[1] else 0), -hit[1], hit[2]


def note_site(raw, line, selection, macros=None):
    """(index, dropped): where in raw a note on the selected PDF text goes, given the line SyncTeX
    put the selection's end on: after the token where the selection's last words end (words_hit).
    Trailing words not found in the source (math, references) are dropped (dropped counts them);
    index is None if none are found. macros: find_site's."""
    site = find_site([(None, raw, line)], selection, macros)
    return (site[2], site[3]) if site else (None, 0)


def float_kind(text, pos):
    """The kind of float whose environment holds text[pos] (comments blanked): "figure", "table" or "algorithm"; None
    in a subfigure or a subtable (whose captions' labels are (a), (b)); "" in none (a caption in a file that a float
    \\inputs)."""
    stack, open_ = [], {}  # (open_: how many of each are on the stack, so that an \end without a \begin costs nothing)
    for m in ENV_RE.finditer(text, 0, pos):
        name = m.group(2)
        if m.group(1) == "begin":
            stack.append(name)
            open_[name] = open_.get(name, 0) + 1
        elif open_.get(name):
            while (top := stack.pop()) != name:
                open_[top] -= 1
            open_[name] -= 1
    for name in reversed(stack):
        if kind := FLOAT_RE.fullmatch(name):
            return kind.group(1)
    return ""


def caption_text(raw, line, starts):
    """(start, end, kind): the text (the indexes inside its braces) of the caption (\\caption, \\captionof, \\subcaption)
    whose text ends on line or runs through it, with no other text on its first line or the line of its closing brace,
    or None. SyncTeX puts a caption's words on that line: TeX typesets them from the argument it has read by then. kind:
    the float whose label the class typesets before the text (Table 1), as float_kind or \\captionof's type has it, or
    None for a caption without one (\\caption*, \\subcaption, \\captionof a type without LABEL_WORDS). In a time linear
    in raw's length, however many captions it holds."""
    text, found, edges = blank_comments(raw), None, {}
    captions = list(CAPTION_RE.finditer(text))
    braces = Braces(text) if captions else None

    def letters_at(n):  # (the indexes in raw of the first and the last letter that line n typesets, or None)
        if n not in edges:
            at = source_letters(text, starts[n - 1], starts[n] if n < len(starts) else len(raw))[1]
            edges[n] = (at[0], at[-1]) if at else None
        return edges[n]

    for k, m in enumerate(captions):
        i, kind = m.end(), None
        if m.group(2):  # (\captionof{type})
            if not text.startswith("{", i):
                continue
            kind, i = i, braces.end(i) or len(text)
        i = SPACES_RE.match(text, i).end()
        if text.startswith("[", i):  # (a short caption, for the list of figures; it holds no other caption)
            depth, stop = 0, captions[k + 1].start() if k + 1 < len(captions) else len(text)
            for j in range(i, stop):
                if text[j] in "{}" and not escaped(text, j):
                    depth += 1 if text[j] == "{" else -1
                if text[j] == "]" and depth == 0:
                    break
            else:
                continue
            i = SPACES_RE.match(text, j + 1).end()
        if not text.startswith("{", i):
            continue
        end = braces.end(i) or len(text)
        first, close = bisect.bisect_right(starts, m.start()), bisect.bisect_right(starts, end - 1)
        if not bisect.bisect_right(starts, i) <= line <= close:
            continue
        before, after = letters_at(first), letters_at(close)  # (no other text on the caption's first line or its last)
        if (before is None or before[0] >= m.start()) and (after is None or after[1] < end):
            found = i + 1, end - 1, m, kind
    if not found:
        return None
    start, end, m, kind = found
    if m.group(1) or m.group(3):
        kind = None
    elif kind is not None:  # (\captionof's type: the text of its {...})
        kind = text[kind + 1:(braces.end(kind) or kind + 1) - 1].strip()
        kind = kind if kind in LABEL_WORDS else None
    else:
        kind = float_kind(text, m.start())
    return start, end, kind


def caption_site(raw, cap, starts, line, words, labels, hit_in):
    """(index, dropped, lead, grade) for a selection in a caption (cap: caption_text's) that starts with its label
    (Table 1, Fig. 2:), which the class typesets and the source lacks: after the words that follow the label, in the
    caption's text (hit_in finds them: search_sources'); for a selection of the label alone, at the start of the text
    (lead: the note goes before it). None for a caption without a label, or a selection that doesn't start with a word
    of the label of the caption's kind of float (labels(kind, word) says; for a caption whose float this file doesn't
    begin, of any kind) and a number."""
    start, end, kind = cap
    if kind is None or len(words) < 2 or not LABEL_NUMBER_RE.fullmatch(words[1]) or not labels(kind, words[0]):
        return None
    if words[2:]:
        hit = hit_in(raw, start, end, line, starts, words[2:], False)
        return hit and (hit[0], hit[1], False, grade(hit, words[2:]))
    return SPACES_RE.match(blank_comments(raw), start, end).end(), 0, True, (2, 0, 2)


def find_site(sources, selection, macros=None, included=None):
    """Where a note on the selected PDF text goes: (key, raw, index, dropped, lead), or None if none of the words are
    found. sources: [(key, raw, line)], the source lines the selection's end may be on, the likeliest first
    (synctex.nearby_sources); a key names one source (its path, say). The selection's last SELECTION_WORDS words count.

    The places to look, in order: a caption that ends on the first source's line or runs through it (caption_text),
    as SyncTeX puts all of a caption's words on the line of its closing brace: in its text, then for a selection that
    starts with the caption's label, which the class typesets and the source lacks (caption_site; lead: the note goes
    before the caption's text); then radius by radius (RADII), each source's lines around its line (or its caption), a
    source but the first only within RADII[0] lines; last, the files that an \\input or \\include within RADII[0] lines
    of a source's line reads (included(key, raw, lo, hi) gives their (key, raw) for such commands in raw[lo:hi]; at most
    INCLUDED_FILES of them, each up to INCLUDED_CHARS characters). The first place that holds all of the words wins
    (grade 2); else the first with two or more of the last ones (1); else the first in the first source with some.
    Never in a definition (definitions).

    In each place, first the source's own letters, then, unless they hold all of the words, the paper's macros as the
    text they typeset too: macros, a MacroText, or a function that gives one (called when first needed)."""
    words = selection_words(selection)[-SELECTION_WORDS:]
    places = []
    for key, raw, line in sources:
        starts = line_starts(raw)
        line = min(max(line, 1), len(starts))
        places.append((key, raw, starts, line, caption_text(raw, line, starts)))
    return search_sources(places, words, macros, included)


def search_sources(sources, words, macros, included):
    """find_site's search of sources, [(key, raw, starts, line, caption_text's)], for words: (key, raw, index, dropped,
    lead), or None."""
    letters, defs, blanks, paper = {}, {}, {}, [macros]

    def macro_text():  # (the paper's MacroText, or None if it has none)
        if callable(paper[0]):
            paper[0] = paper[0]()
        return paper[0] or None

    def labels(kind, word):  # (whether word starts a label of kind: LABEL_WORDS', else the paper's \figurename or \tablename)
        kinds = [kind] if kind else list(LABEL_WORDS)
        if any(word in LABEL_WORDS[k] for k in kinds):
            return True
        return bool(text := macro_text()) and any(text.letters(LABEL_NAMES[k]) == word for k in kinds if k in LABEL_NAMES)

    def blanked(raw):  # (raw with its comments blanked, at the same indexes: the letters are read from it)
        if id(raw) not in blanks:
            blanks[id(raw)] = blank_comments(raw)
        return blanks[id(raw)]

    def inside(raw, i):  # (the end of the definition that holds raw[i], or None)
        if id(raw) not in defs:
            defs[id(raw)] = definitions(raw)
        return inside_definition(raw, i, defs[id(raw)])

    def hit_in(raw, lo, hi, line, starts, words=words, by_line=True):
        """words_hit's best hit for words in raw[lo:hi], with the source's own letters or with the macros' too: the one
        with more of the words, then (by_line) the nearer line; with the source's own letters alone if they hold all of
        the words on line itself (or anywhere, without by_line: in a caption, whose words SyncTeX puts on one line), and
        the match runs over no command, which may be a macro that prints more (else the macros' letters decide)."""
        lo, best = inside(raw, lo) or lo, None
        far = lambda hit: abs(bisect.bisect_right(starts, hit[0]) - line) if by_line else 0
        rank = lambda hit: (grade(hit, words)[0], -far(hit), grade(hit, words))
        for expand in (False, True):
            across = best and COMMAND_RE.search(raw, best[3], best[4])
            if lo >= hi or expand and best and rank(best)[:2] == (2, 0) and not across:
                break
            text = macro_text() if expand else None
            if expand and text is None:
                break
            if expand and across:
                best = None
            if (id(raw), lo, hi, expand) not in letters:  # (each stretch read once: for a short file, the radii's are the same)
                letters[id(raw), lo, hi, expand] = source_letters(blanked(raw), lo, hi, text)  # (no brace in a comment counts)
            hit = words_hit(raw, *letters[id(raw), lo, hi, expand], line, starts, words)
            if hit and inside(raw, hit[0]) is None and (best is None or rank(hit) > rank(best)):
                best = hit
        return best

    def hits():
        """(rank, key, raw, (index, dropped, lead), grade) for each place that holds some of the words, in find_site's
        order; rank: the source's, None for an included file."""
        if sources and sources[0][4]:
            key, raw, starts, line, cap = sources[0]
            if hit := hit_in(raw, cap[0], cap[1], line, starts, by_line=False):
                yield 0, key, raw, (hit[0], hit[1], False), grade(hit, words)
            if site := caption_site(raw, cap, starts, line, words, labels, hit_in):
                yield 0, key, raw, site[:3], site[3]
        spans = [(min(bisect.bisect_right(starts, cap[0]), line), max(bisect.bisect_right(starts, cap[1]), line)) if cap
                 else (line, line) for key, raw, starts, line, cap in sources]
        for radius in RADII:
            for rank, (key, raw, starts, line, cap) in enumerate(sources):
                if (rank == 0 or radius == RADII[0]) and \
                        (hit := hit_in(raw, *around(starts, *spans[rank], radius, len(raw)), line, starts)):
                    yield rank, key, raw, (hit[0], hit[1], False), grade(hit, words)
        read = set()
        for key, raw, starts, line, cap in sources if included else ():
            children = iter(included(key, raw, *around(starts, line, line, RADII[0], len(raw))))
            while len(read) < INCLUDED_FILES and (child := next(children, None)):
                if child[0] in read:
                    continue
                read.add(child[0])
                text = child[1]
                head = min(len(text), INCLUDED_CHARS)
                if hit := hit_in(text, 0, head, 1, line_starts(text[:head])):
                    yield None, child[0], text, (hit[0], hit[1], False), grade(hit, words)

    best = None
    for rank, key, raw, site, quality in hits():
        if inside(raw, site[0]) is not None:  # (as a caption's label can be, in a macro's body)
            continue
        if quality[0] == 2:
            return key, raw, *site
        if (quality[0] or rank == 0) and (best is None or quality[0] > best[1]):
            best = (key, raw, *site), quality[0]
    return best and best[0]


def walk_groups(text, lo, points):
    """(point, stack) for each of points (indexes from lo on, in order): stack, the indexes of the unescaped { still
    open there, outermost first, from one pass over text[lo:] (the same list each time, changing as the walk goes on)."""
    stack, braces = [], BRACE_RE.finditer(text, lo)
    m = next(braces, None)
    for point in points:
        while m and m.start() < point:
            if not escaped(text, m.start()):
                if m.group() == "{":
                    stack.append(m.start())
                elif stack:
                    stack.pop()
            m = next(braces, None)
        yield point, stack


def enclosing_group(text, lo, pos):
    """Index of the innermost { still open at pos, scanning from lo, or None."""
    stack = next(walk_groups(text, lo, [pos]))[1]
    return stack[-1] if stack else None


def command_before(text, lo, hi):
    """(name, starred) of the control word that text[lo:hi] ends with, white space after it left out, or None: in a
    time bound by that word and that space."""
    while hi > lo and text[hi - 1].isspace():
        hi -= 1
    starred = hi > lo and text[hi - 1] == "*"
    end = hi = hi - starred
    while hi > lo and (text[hi - 1].isalpha() or text[hi - 1] == "@"):
        hi -= 1
    if end == hi or hi == lo or text[hi - 1] != "\\" or escaped(text, hi - 1):
        return None
    return text[hi:end], starred


HEADING_NAME_RE = re.compile(r"part|chapter|(?:sub)*section|(?:sub)?paragraph|title")


def safe_site(raw, pos, note_macros=()):
    """(index, protected): where a note meant for raw[pos] goes. Out of a heading's argument or
    another note (after it), and out of text marked LATEX_WORKBENCH_PROTECTED: after the caption or other
    group holding the marker, or after a marker that ends the paragraph or starts the next one; never into a
    definition (after it). In a time linear in the paragraph's length."""
    text = blank_comments(raw)  # (a commented-out marker protects nothing)
    breaks = list(PARAGRAPH_BREAK_RE.finditer(text))
    start = max([b.end() for b in breaks if b.end() <= pos], default=0)
    following = [b for b in breaks if b.start() >= pos]
    end = following[0].start() if following else len(text)
    names, braces, outside = set(note_macros), Braces(text), None
    for group in reversed(list(next(walk_groups(text, start, [pos]))[1])):  # (innermost to outermost)
        if (word := command_before(text, start, group)) and (HEADING_NAME_RE.fullmatch(word[0]) or word[0] in names and not word[1]):
            outside = group
    if outside is not None:
        pos = braces.end(outside) or len(text)
    if not config.PROTECTED_RE:
        return inside_definition(raw, pos, definitions(raw)) or pos, False
    markers = list(config.PROTECTED_RE.finditer(text, start, end))
    if following:  # a marker opening the next paragraph protects this one
        m = config.PROTECTED_RE.match(text, re.compile(r"\s*").match(text, following[0].end()).end())
        markers += [m] if m else []
    spans = definitions(raw)  # (a marker in a macro's definition marks no text there)
    markers = [m for m in markers if inside_definition(raw, m.start(), spans) is None]
    sites, groups = [], dict((point, stack[-1] if stack else None)
                             for point, stack in walk_groups(text, start, sorted({m.start() for m in markers})))
    for m in markers:
        group = groups[m.start()]
        sites.append((braces.end(group) or len(text)) if group is not None else m.end())
    site = min((s for s in sites if s >= pos), default=None)
    return (site, True) if site is not None else (inside_definition(raw, pos, spans) or pos, False)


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
            found, near = note_sources(root, pdf, *spot)
            if isinstance(found[0], int):
                return found[0], {"error": found[1]}
            src, line = found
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

    def text_of(path):  # (None for a file that can't take a note: not the paper's, or past EDITABLE_SIZE)
        if path not in texts:
            try:
                texts[path] = read_source(path) if path in files and os.path.getsize(path) <= EDITABLE_SIZE else None
            except (OSError, UnicodeDecodeError, SourceChanged):
                texts[path] = None
        return texts[path]

    def size_of(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return INCLUDED_BYTES + 1

    def included(path, raw, lo, hi):  # (the paper's .tex files that \input or \include in raw[lo:hi] read)
        for m in INPUT_RE.finditer(blank_comments(raw[lo:hi])):
            name = os.path.join(root, m.group(1).strip())
            child = next((p for p in map(os.path.realpath, (name, name + ".tex")) if p in files and p != path), None)
            if child and (child in texts or size_of(child) <= INCLUDED_BYTES) and text_of(child) is not None:
                yield child, texts[child]

    sources = [(path, text_of(path), n) for path, n in dict.fromkeys(order) if text_of(path) is not None]
    macros = lambda: MacroText(project_macros(root, fls_file(root, req["pdf"])))  # (read only if need be: find_site)
    site = find_site(sources, str(req.get("selection", "")), macros, included)
    if site is None:
        rel = os.path.relpath(found[0], os.path.realpath(root))  # (found's is a real path)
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
