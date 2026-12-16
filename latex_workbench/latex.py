"""Reading the paper's LaTeX: balanced groups, comments, \\iffalse blocks, macro definitions, rough
plain text, and the root documents and the files they \\input."""

import bisect
import glob
import os
import re
import threading

from . import config
from .files import fls_inputs, in_paper
from .git import git_text


DOCCLASS_RE = re.compile(r"^[^%\n]*\\documentclass\b", re.M)


def root_docs(paper_root):
    """The root documents in the paper root: the .tex files with a \\documentclass that is not commented out."""
    docs = []
    for name in sorted(os.listdir(paper_root)) if os.path.isdir(paper_root) else ():
        if name.endswith(".tex"):
            try:
                with open(os.path.join(paper_root, name), errors="replace") as f:
                    if DOCCLASS_RE.search(f.read(65536)):
                        docs.append(name[:-4])
            except OSError:
                pass
    return docs


def paper_root_of(path):
    """The paper root for a file, e.g. the editor's current one: its folder if that holds a root
    document, else the nearest folder above that does (not past the top of its git checkout, or
    outside one, more than three folders up)."""
    folder = os.path.dirname(os.path.abspath(path))
    while not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    top = git_text(folder, ["rev-parse", "--show-toplevel"])
    top = os.path.realpath(top) if top else None
    for _ in range(100 if top else 4):
        if root_docs(folder):
            return folder
        if os.path.realpath(folder) == top or folder == os.path.dirname(folder):
            break
        folder = os.path.dirname(folder)
    return None


def source_tree(paper_root, doc):
    """The .tex files that doc reads through \\input and \\include, from the source (no build needed); in
    shared mode, only the paper's own (in_paper), at most 500."""
    seen, todo = set(), [os.path.join(paper_root, f"{doc}.tex")]
    while todo and len(seen) < 500:
        path = os.path.normpath(todo.pop())
        if path in seen or not os.path.isfile(path) or config.SHARED and not in_paper(paper_root, path):
            continue
        seen.add(path)
        for m in INPUT_RE.finditer(read_tex(path)):
            name = m.group(1).strip()
            todo.append(os.path.join(paper_root, name if name.endswith(".tex") else name + ".tex"))
    return seen


def pick_doc(paper_root, docs):
    """The root document whose sources were edited last. On a tie (the newest file is shared, e.g.
    a preamble), the one last built here (build/latex-workbench-doc)."""
    try:
        with open(os.path.join(paper_root, config.BUILD, "latex-workbench-doc")) as f:
            last = f.read().strip()
    except OSError:
        last = None

    def edited(doc):
        return max((os.path.getmtime(path) for path in source_tree(paper_root, doc)), default=0)

    return max(docs, key=lambda doc: (edited(doc), doc == last))


TEX_SYMBOLS = {"times": "×", "&": "&", "%": "%", "_": "_", "$": "$", "#": "#", "xspace": " ", "ldots": "…", "dots": "…",
               "cdots": "⋯", " ": " ", "\n": " ", "textasciitilde": "~", "textasciicircum": "^", "textbackslash": "\\",
               "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "approx": "≈", "pm": "±", "cdot": "·", "infty": "∞",
               "to": "→", "rightarrow": "→", "sim": "∼", "in": "∈",
               **dict(zip("alpha beta gamma delta epsilon varepsilon zeta eta theta lambda mu nu xi pi rho sigma tau phi varphi chi"
                          " psi omega Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega".split(), "αβγδϵεζηθλμνξπρστϕφχψωΓΔΘΛΞΠΣΦΨΩ"))}
# How the PDF shows what is typed: quotes, dashes and ties (not escaped: \~ is an accent), in this order.
TYPED_TEXT = (("---", "—"), ("--", "–"), ("``", "“"), ("''", "”"), ("`", "‘"), ("'", "’"), ("~", " "))
# Math in the text, $$...$$, $...$ or \(...\) (not \$): tex_to_text shows its letters and symbols.
INLINE_MATH_RE = re.compile(r"(?<!\\)\$\$?((?:\\.|[^$\\])+)\$\$?|\\\((.*?)\\\)", re.S)
# The color a color command takes before its text, or alone (\color{red}): \textcolor[rgb]{1,0,0}{...} -> {...}.
COLOR_SPEC_RE = re.compile(r"\\(?:textcolor|color|colorbox)\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}")
# The commands that define a macro (parse_definition reads what follows): \newcommand and its kin (group 1: new, renew
# or provide), \DeclareRobustCommand, and \def and its kin (group 3).
DEF_HEAD_RE = re.compile(r"\\(?:(new|renew|provide)command|(DeclareRobustCommand)|([gex]?def))(?![a-zA-Z@])\*?")
DEF_NAME_RE = re.compile(r"\s*(?:\{\s*\\([a-zA-Z@]+)\s*\}|\\([a-zA-Z@]+))")  # (the name defined: {\name} or \name)
SPACE_RE = re.compile(r"\s*")
INPUT_RE = re.compile(r"\\(?:input|include|subfile)\s*\{([^{}]+)\}")


def find_bib_entry(paper_root, key):
    """(relative .bib path, line) of the entry key in the paper's .bib files (those in the paper root and one folder
    below, in order: bib_entries), or None."""
    for bib in sorted(glob.glob(os.path.join(paper_root, "*.bib")) + glob.glob(os.path.join(paper_root, "*", "*.bib"))):
        try:
            entries = parsed_file(bib, bib_entries)
        except OSError:
            continue
        if line := next((e["line"] for e in entries if e["key"] == key), None):
            return os.path.relpath(bib, paper_root), line
    return None


def escaped(text, i):
    """Whether text[i] is escaped by an odd run of immediately preceding backslashes."""
    k = i
    while k > 0 and text[k - 1] == "\\":
        k -= 1
    return (i - k) % 2 == 1


def brace_group(text, i):
    """The balanced {...} group starting at text[i] == "{": (content, index after it)."""
    if i >= len(text) or text[i] != "{":
        return "", i + 1 if i < len(text) else len(text)
    depth = 1
    for j in range(i + 1, len(text)):
        if text[j] in "{}" and not escaped(text, j):
            depth += 1 if text[j] == "{" else -1
            if depth == 0:
                return text[i + 1:j], j + 1
    return "", len(text)


# BibTeX, read forgivingly (bib_entries), the one reading that the Refs panel, the editor's completions, the checks and
# SyncTeX's way back to a .bib entry share; parsed_file keeps each file's.
BIB_ENTRY_RE = re.compile(r"@(\w+)\s*[{(]\s*([^,\s{}()]+)\s*,")
ENTRY_START_RE = re.compile(r"(?m)^[ \t]*(@)[A-Za-z]+\s*[{(]")  # (where an @string, @comment or @preamble may begin too)
FIELD_RE = re.compile(r"\b([a-zA-Z][a-zA-Z0-9_-]*)\s*=\s*")


BRACE_RE = re.compile(r"[{}]")


class Braces:
    """The {...} groups of a text, from one pass over it: where each unescaped { opens and its group ends, as
    brace_group finds them, for code that looks at many groups of one text (brace_group on each of many that don't
    close takes a time quadratic in the text's length, and copies each group's text)."""

    def __init__(self, text):
        self.opens, self.ends, stack = [], {}, []
        for m in BRACE_RE.finditer(text):
            j = m.start()
            if escaped(text, j):
                continue
            if m.group() == "{":
                stack.append(j)
                self.opens.append(j)
            elif stack:
                self.ends[stack.pop()] = j + 1

    def end(self, i):
        """The index after the } that closes the group whose unescaped { is at i, or None (none closes it, or there is no
        such { at i)."""
        return self.ends.get(i)

    def next_open(self, i, hi):
        """The index of the first unescaped { from i on, before hi, or None."""
        k = bisect.bisect_left(self.opens, i)
        return self.opens[k] if k < len(self.opens) and self.opens[k] < hi else None


def bib_entries(text):
    """[{"key", "type" (in lower case), "line", "fields": {name in lower case: value as written (bib_fields)}}] of the entries in a
    .bib file's text, not @string, @comment or @preamble; each entry's body runs to where the next one may begin."""
    found = list(BIB_ENTRY_RE.finditer(text))
    starts = sorted({m.start() for m in found} | {m.start(1) for m in ENTRY_START_RE.finditer(text)} | {len(text)})
    entries, line, at = [], 1, 0
    for m in found:
        if m.group(1).lower() in ("comment", "string", "preamble"):
            continue
        line, at = line + text.count("\n", at, m.start()), m.start()
        entries.append({"key": m.group(2), "type": m.group(1).lower(), "line": line,
                        "fields": bib_fields(text[m.end():starts[bisect.bisect_left(starts, m.end())]])})
    return entries


def bib_fields(body):
    """{name in lower case: value as written (its braces kept: unbraced drops them), spaces collapsed} of the fields
    in one entry's body."""
    fields, i, n = {}, 0, len(body)
    while (m := FIELD_RE.search(body, i)) and m.end() < n:
        j = m.end()
        if body[j] == "{":
            value, i = brace_group(body, j)
        elif body[j] == '"':  # (it ends at a quote outside braces)
            k, depth = j + 1, 0
            while k < n and (body[k] != '"' or depth > 0):
                depth += {"{": 1, "}": -1}.get(body[k], 0)
                k += 1
            value, i = body[j + 1:k], k + 1
        else:
            k = j
            while k < n and body[k] not in ",}\r\n":
                k += 1
            value, i = body[j:k].strip(), k + 1
        fields.setdefault(m.group(1).lower(), " ".join(value.split()))
    return fields


def unbraced(value):
    """A BibTeX field's value (bib_fields') with its braces dropped, as the Refs panel and the completions show it."""
    return " ".join(value.replace("{", "").replace("}", "").split())


def read_text(path):
    """A file's text, bytes that don't decode replaced (parsed_file's reader by default)."""
    with open(path, errors="replace") as f:
        return f.read()


def parsed_file(path, parse, read=read_text, cache={}, lock=threading.Lock()):
    """parse(read(path)), kept until the file's modification time or size changes (at most 256 kept). Each reader
    keeps its own (the editor's reads only the files it opens, within its limits). OSError (and the reader's own
    errors) as reading raises them."""
    st = os.stat(path)
    key, version = (path, parse, read), (st.st_mtime_ns, st.st_size)
    with lock:
        kept = cache.get(key)
    if kept and kept[0] == version:
        return kept[1]
    value = parse(read(path))
    with lock:
        if len(cache) >= 256:
            cache.clear()
        cache[key] = (version, value)
    return value


def tex_order(paper_root, paths, read):
    """The parts of the files at paths (the project's .tex files the build read, in reading order) in the order TeX
    reads them, for definitions that depend on it, as (text, start, end, reached): from the root file (the first one)
    down through \\input/\\include, each file's text up to an input, that input's file, then on; then the files not
    reached that way (reached False), each whole. read(path) gives a file's text (comments taken out)."""
    done, wanted = set(), set(paths)  # (wanted: paths, looked up in a set)

    def walk(path, reached):
        done.add(path)
        try:
            text = read(path)
        except OSError:
            return
        pos = 0
        for m in [*INPUT_RE.finditer(text), None]:
            yield text, pos, m.start() if m else len(text), reached
            if m:
                pos = m.end()
                child = os.path.normpath(os.path.join(paper_root, m.group(1).strip()))
                child = next((c for c in (child, child + ".tex") if c in wanted and c not in done), None)
                if child:
                    yield from walk(child, reached)

    if paths:
        yield from walk(paths[0], True)
    for path in paths:
        if path not in done:
            yield from walk(path, False)


# What opens and closes a group in TeX: braces, \begingroup and \bgroup, and environments but the document.
SCOPE_RE = re.compile(r"\\(?:(begingroup|bgroup)|endgroup|egroup)(?![a-zA-Z@])|\\(begin|end)\s*\{\s*([^{}\s]+)\s*\}|([{}])")


def scope_depths(text):
    """(points, depths): where groups open or close in text, and how many are open after each, from one pass; a
    definition at depth 0 lasts (scope_depth)."""
    points, depths, depth = [], [], 0
    for m in SCOPE_RE.finditer(text):
        if m.group(3) == "document" or m.group(4) and escaped(text, m.start()):
            continue
        depth = depth + 1 if m.group(1) or m.group(2) == "begin" or m.group(4) == "{" else max(0, depth - 1)
        points.append(m.start())
        depths.append(depth)
    return points, depths


def scope_depth(scopes, i):
    """How many groups are open at text[i] (scopes: scope_depths(text))."""
    k = bisect.bisect_left(scopes[0], i)
    return scopes[1][k - 1] if k else 0


def option_end(text, i):
    """The index after the [...] at text[i] (its braces balanced; \\] is no bracket), or None if it doesn't close."""
    depth = 0
    for j in range(i + 1, len(text)):
        if text[j] in "{}" and not escaped(text, j):
            depth += 1 if text[j] == "{" else -1
        elif text[j] == "]" and depth == 0 and not escaped(text, j):
            return j + 1
    return None


def parse_definition(text, m, braces):
    """What the definition whose command DEF_HEAD_RE matched (m) in text (comments taken out) does: (name, value, end),
    or None if it is none. value: the text of a macro without arguments, or None for one with arguments (or a broken
    definition). end: the index after the definition (its body's closing brace), where another definition is in its
    body, not made until it is used; one whose option or body doesn't close runs to the end. name is None for an option
    that isn't a number of arguments: no definition, but read no further there. braces: Braces(text)."""
    n = DEF_NAME_RE.match(text, m.end())
    if not n:
        return None
    name, i = n.group(1) or n.group(2), n.end()
    i, args = SPACE_RE.match(text, i).end(), 0
    if m.group(3):  # (\def\name, then its parameters up to the body: none in a macro without arguments)
        if not text.startswith("{", i):
            body = braces.next_open(i, len(text))
            return name, None, len(text) if body is None else braces.end(body) or len(text)
    else:  # (\newcommand{\name}[args][default]{body})
        for option in range(2):
            if not text.startswith("[", i):
                break
            if (j := option_end(text, i)) is None:
                return name, None, len(text)
            if option == 0 and not text[i + 1:j - 1].strip().isdigit():
                return None, None, j
            args = int(text[i + 1:j - 1]) if option == 0 else args  # (then the first argument's default)
            i = SPACE_RE.match(text, j).end()
        if not text.startswith("{", i):
            return None, None, i  # (no body: no definition, but its options read)
    end = braces.end(i)
    return name, None if args else "" if end is None else text[i + 1:end - 1], end or len(text)


def project_macros(paper_root, fls):
    """{name: body} of the macros without arguments that the project's .tex files (those the build read) define.

    Definitions are read in TeX's order (tex_order), from the root file (the first one read) down through
    \\input/\\include, so a redefinition wins as in TeX, e.g. one in the root after \\input{preamble}, and one with
    arguments ends the macro's text (but one local to a group: not \\gdef or \\xdef, in braces, \\begingroup or an
    environment, the document's aside: scope_depths); a \\providecommand counts
    only for a macro not defined yet, and a definition in another's body or in \\iffalse not at all (it is made only when
    that macro is used, or never). Files not reached that way only add macros that are still undefined. In a time linear
    in the files' length.
    """
    macros, defined, parsed = {}, set(), {}
    paths = [os.path.normpath(os.path.join(paper_root, p)) for p in fls_inputs(fls) if p.endswith(".tex")]
    paths = [p for p in dict.fromkeys(paths) if in_paper(paper_root, p)]

    def read(path):
        with open(path, errors="replace") as f:
            return re.sub(r"((?<!\\)(?:\\\\)*)%.*\n?[ \t]*", r"\1", f.read())  # (a comment also eats the line break)

    last = None  # (the part read before: (text, end))
    for text, start, end, reached in tex_order(paper_root, paths, read):
        if id(text) not in parsed:  # (text, so that its id stays its own)
            blocks = false_blocks(text)
            # (a file reached through an \input starts as deep in groups as that \input is: the part before ends there)
            base = parsed[id(last[0])][6] + scope_depth(parsed[id(last[0])][5], last[1]) if reached and last else 0
            parsed[id(text)] = [text, Braces(text), 0, blocks, [b[0] for b in blocks], scope_depths(text), base]
        state, last = parsed[id(text)], (text, end)
        braces, blocks, block_starts, scopes, base = state[1], state[3], state[4], state[5], state[6]
        for m in DEF_HEAD_RE.finditer(text, start, end):
            k = bisect.bisect_right(block_starts, m.start()) - 1
            if m.start() < state[2] or escaped(text, m.start()) or k >= 0 and m.start() < blocks[k][1]:
                continue
            if not (found := parse_definition(text, m, braces)):
                continue
            name, value, state[2] = found
            if name is None or name in defined and (m.group(1) == "provide" or not reached):
                continue
            if value is not None and "#" not in value:
                macros[name] = value
            elif base + scope_depth(scopes, m.start()) == 0 or m.group(3) in ("gdef", "xdef"):  # (not one local to a group)
                macros.pop(name, None)
            else:
                continue
            defined.add(name)
    return macros


def tex_to_text(tex, macros, depth=0, typeset=False):
    """Rough plain text for a TeX snippet: expand project macros, keep a few symbols, drop other commands.
    \texorpdfstring gives its bookmark form, or with typeset=True the typeset one."""
    while (i := tex.find("\\texorpdfstring")) >= 0:
        typeset_text, k = brace_group(tex, tex.find("{", i))
        pdf_text, k = brace_group(tex, tex.find("{", k))
        tex = tex[:i] + (typeset_text if typeset else pdf_text) + tex[k:]
    if typeset:  # conditionals: the \else branch (e.g. a glyph's non-bold form)
        tex = re.sub(r"\\if\w*(?:[^\\]|\\(?!else|fi\b))*?\\else((?:[^\\]|\\(?!fi\b))*)\\fi\b", lambda m: m.group(1).strip(), tex)

    tex = COLOR_SPEC_RE.sub("", tex)  # (a color's name or values is no text: \textcolor{red}{...})
    # Inline math as its letters and symbols ($p_1$: p1), in a group of its own so that a symbol's name ends at the
    # math's end ($\Delta$x), and spaces after a symbol kept ($a \leq b$).
    tex = INLINE_MATH_RE.sub(lambda m: "{" + re.sub(r"(\\[a-zA-Z]+)(?=\s)", r"\1{}",
                                                    re.sub(r"(?<!\\)[_^]", "", m.group(1) or m.group(2) or "")) + "}", tex)
    for typed, shown in TYPED_TEXT:
        tex = re.sub(r"(?<!\\)" + re.escape(typed), shown, tex)

    def macro(m):
        name = m.group(1) or m.group(2)
        if name in macros and depth < 6:
            return tex_to_text(macros[name], macros, depth + 1, typeset)
        return TEX_SYMBOLS.get(name, "")
    # (spaces after a control word are TeX's to skip, not those after a control symbol: "50\% of")
    return re.sub(r"\\(?:([a-zA-Z@]+)\s*|(.))", macro, tex, flags=re.S).replace("{", "").replace("}", "")


COMMENT_RE = re.compile(r"((?<!\\)(?:\\\\)*)%.*")  # (a % after an even run of \ starts a comment, e.g. \\%)


def strip_comments(raw):
    """raw with TeX comments removed (keeping line numbers and any \\\\ before %)."""
    return COMMENT_RE.sub(r"\1", raw)


def read_tex(path):
    """File text with comments blanked (line numbers kept)."""
    try:
        with open(path, errors="replace") as f:
            return strip_comments(f.read())
    except OSError:
        return ""


def blank_comments(raw):
    """raw with its comments blanked, at the same length (indexes carry over). A line that is all
    comment keeps a \x7f: it doesn't end a paragraph in TeX."""
    def blank(m):
        prefix = m.group(1)
        start = m.start() + len(prefix)
        whole = not raw[raw.rfind("\n", 0, start) + 1:start].strip()
        return prefix + ("\x7f" if whole else " ") + " " * (len(m.group()) - len(prefix) - 1)
    return COMMENT_RE.sub(blank, raw)


IF_RE = re.compile(r"\\newif\s*\\if[a-zA-Z@]*|\\ifthenelse\b|\\(if[a-zA-Z@]*|fi)(?![a-zA-Z@])")


def false_blocks(text):
    """(start, end) of each \\iffalse ... \\fi block in comment-blanked text (to the end if unclosed)."""
    blocks, depth, start = [], 0, None
    for m in IF_RE.finditer(text):
        if not m.group(1):
            continue
        if start is None:
            if m.group(1) == "iffalse":
                start, depth = m.start(), 1
        else:
            depth += -1 if m.group(1) == "fi" else 1
            if depth == 0:
                blocks.append((start, m.end()))
                start = None
    return blocks + ([(start, len(text))] if start is not None else [])


RERUN_RE = re.compile(r"Rerun to get|may have changed\. Rerun|Please rerun|rerunfilecheck Warning")


def first_error(log):
    """The first error in a TeX log (a "! " line, or -file-line-error's file:line: one), or "" if there is none."""
    return next((line for line in log.splitlines() if line.startswith("! ") or re.match(r"^\S+:\d+: ", line)), "")
