"""SyncTeX: running it (synctex view and edit) and reading a build's SyncTeX file, for forward
search (a source line to a spot in the PDF; forward.py too) and inverse search (a spot to a source line)."""

import array
import gzip
import math
import os
import re
import shlex
import shutil
import threading
import time
import zlib

from . import config
from .files import clean_file, job_file, open_output, read_capped, shown_synctex, shown_synctexes, within
from .latex import find_bib_entry
from .tools import container_argv, pdf_tool, run_tool, synctex_unavailable


def run_synctex(paper_root, *args):
    """Run `synctex <args>` and return its result records (dicts of the Key:value lines).

    Without a synctex on the host, it runs in the TeX Live image (~0.2 s); with neither, there are
    no records (synctex_unavailable says why). In shared mode always in the image, confined: SyncTeX
    parses the build's files, which the paper's TeX writes. At most four at once (SPAWNS), each for
    up to a minute.
    """
    return run_synctexes(paper_root, [args])[0]


RUN_MARK = "latex-workbench synctex run"  # (run_synctexes: what starts each run's output)


def run_synctexes(paper_root, runs):
    """run_synctex for each argument list of runs, in one tool run (one container, rather than one each: a
    container takes longer to start than SyncTeX to answer): a list of their records, one list per run."""
    if not runs:
        return []
    cmd = ["synctex", *runs[0]] if len(runs) == 1 else [
        "sh", "-c", f'for n; do echo "{RUN_MARK}"; eval "set -- $n"; synctex "$@"; done', "sh",
        *(" ".join(shlex.quote(str(a)) for a in args) for args in runs)]
    if config.SHARED or not shutil.which("synctex"):
        if not shutil.which("podman"):
            return [[] for _ in runs]
        cmd = [*container_argv(paper_root), *cmd]
    try:
        code, out = run_tool(cmd, paper_root, timeout=60, kind="synctex", capture=4_000_000, group=True)  # (a batch: a shell)
    except OSError:
        return [[] for _ in runs]
    found = [[]] if len(runs) == 1 else []
    for line in out.splitlines():
        if line == RUN_MARK and len(runs) > 1:
            found.append([])
            continue
        key, sep, value = line.partition(":")
        if not found:
            continue
        records = found[-1]
        if key == "Output":  # each result record starts with Output:
            records.append({})
        if sep and records:
            records[-1][key] = value
    return (found + [[] for _ in runs])[:len(runs)]


def to_int(text, default=None):
    """int(text), or default for text that isn't a number (SyncTeX's output comes from files the paper's TeX wrote)."""
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


class Kept:
    """Values computed from a file, once per version of it: each key (e.g. a SyncTeX file's path) keeps the value for
    one version (its stamp), so that a new build replaces the last one's rather than adding to it, and the requests that
    ask at once (as the viewer's do when a new PDF arrives) wait for one computation rather than each making its own.
    At most size keys, the oldest dropped first. Nothing is computed while the lock is held, so a computation may use
    other Kept values, and a value is returned as computed, never read back after another request changed the table.
    With miss_ttl, a value that hit() calls a miss (by default an empty one: a lookup that found nothing, or failed for
    now) is kept for only that many seconds, then computed again."""

    def __init__(self, size):
        self.size, self.lock, self.entries = size, threading.Lock(), {}

    def get(self, key, stamp, compute, miss_ttl=None, hit=bool):
        with self.lock:
            entry = self.entries.get(key)
            mine = entry is None or entry["stamp"] != stamp or entry.get("expires", math.inf) < time.monotonic()
            if mine:
                self.entries.pop(key, None)
                while len(self.entries) >= self.size:
                    self.entries.pop(next(iter(self.entries)))
                entry = self.entries[key] = {"stamp": stamp, "done": threading.Event()}
        if not mine:
            entry["done"].wait()
            if "value" in entry:
                return entry["value"]
            return compute()  # (the first one failed)
        try:
            entry["value"] = value = compute()
            if miss_ttl is not None and not hit(value):
                entry["expires"] = time.monotonic() + miss_ttl
        except BaseException:
            with self.lock:
                if self.entries.get(key) is entry:
                    del self.entries[key]
            raise
        finally:
            entry["done"].set()
        return value


def stamp(path):
    """A file's version, as the caches here tell them apart: (mtime in ns, size), or None if there is none."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def version(path):
    """A file's path and stamp, or None if there is none: what a value computed from it depends on."""
    found = stamp(path)
    return found and (path, *found)


def kept_as(synctex_gz):
    """Where the values computed from a build's SyncTeX file are kept (Kept's key): one place for the build's own file
    and the copy of it in build/shown/ (shown_synctex reads the newer: the build's own while its PDF is published),
    which hold the same, so that only one of them is kept."""
    folder, name = os.path.split(synctex_gz)
    return os.path.dirname(folder) if os.path.basename(folder) in ("shown", "clean") else folder, name


SYNCTEX_TEXTS = Kept(4)  # (synctex_text: the live build's and the notes-free one's, of a document or two)
INPUT_RE = re.compile(r"^Input:([^:\n]*)(?::(.*))?$", re.M)
PAGE_START_RE = re.compile(r"^\{(\d+)$", re.M)  # (a page's first record: {page)


def synctex_text(synctex_gz):
    """A build's SyncTeX file, read once for every lookup here (synctex_boxes, synctex_points, page_nodes, page_turns):
    ({tag: input path}, [(page, its {page line, its records)]: the text of each page's records, compressed (a long
    paper's take megabytes), in order, from what comes before the first page as page 0), as far as read_synctex
    reads the file; empty if there is none. The pages' text: synctex_pages."""
    return SYNCTEX_TEXTS.get(kept_as(synctex_gz), version(synctex_gz), lambda: read_synctex(synctex_gz))


def synctex_pages(synctex_gz, wanted=None):
    """(page, its {page line, the text of its records) for each page of a build's SyncTeX file (synctex_text), or only
    for those in wanted."""
    for page, head, packed in synctex_text(synctex_gz)[1]:
        if wanted is None or page in wanted:
            yield page, head, zlib.decompress(packed).decode()


def read_synctex(synctex_gz):
    """synctex_text's value, read now: up to SYNCTEX_LIMIT bytes in whole lines and RECORD_LIMIT lines (a file the
    paper's TeX made could hold far more), decompressed as they are read; a page at a time, so that the whole text is
    never in memory at once. Nothing if there is no file."""
    f = open_output(synctex_gz)
    if f is None:
        return {}, []
    inputs, pages, parts, page, head = {}, [], [], 0, ""
    size = lines = 0
    tail = ""  # (the start of a line that the next part ends)
    with f, gzip.open(f, "rt", errors="replace") as text:
        while True:
            try:
                part = text.read(1 << 16)  # (a file cut off loses at most this much of what came before)
            except (OSError, EOFError, zlib.error):  # (not gzip, or cut off: what came before)
                part = ""
            done, joined = not part, tail + part
            cut = len(joined) if done else joined.rfind("\n") + 1
            body, tail = joined[:cut], joined[cut:]
            if size + len(body) + len(tail) > config.SYNCTEX_LIMIT:  # (the whole lines within the limits; a longer line)
                body, done = body[:body.rfind("\n", 0, config.SYNCTEX_LIMIT - size) + 1], True
            if lines + body.count("\n") >= config.RECORD_LIMIT:
                end = -1
                for _ in range(config.RECORD_LIMIT - lines):
                    end = body.find("\n", end + 1)
                body, done = body[:end + 1], True
            size, lines = size + len(body), lines + body.count("\n")
            inputs.update((m[1], os.path.normpath(m[2] or "")) for m in INPUT_RE.finditer(body))
            start = 0
            for m in PAGE_START_RE.finditer(body):  # (a page's records start after its {page line)
                parts.append(body[start:m.start()])
                pages.append((page, head, zlib.compress("".join(parts).encode(), 1)))
                parts, page, head, start = [], int(m[1]), m[0], m.end()
            parts.append(body[start:])
            if done:
                break
    pages.append((page, head, zlib.compress("".join(parts).encode(), 1)))
    return inputs, pages


# Where the bibliography starts and ends (bib_span), for each viewer's status poll: looked up once per build, with
# one SyncTeX run. The status poll never waits for it (refs_start without wait): it answers PENDING meanwhile, and a
# worker per document and variant (live or notes-free) looks up the build on show when it runs, so the builds that came
# and went while it was busy are never looked up.
BIB_SPAN_LOCK = threading.Lock()  # (one lookup at a time: each runs SyncTeX, often in a container)
BIB_SPANS = {}  # (synctex_gz: (its stamp, the span))
PENDING = "pending"  # (refs_start without wait: the lookup for the build on show runs meanwhile)
BIB_WORKERS, WORKERS_LOCK = {}, threading.Lock()  # ((paper_root, pdf_name, clean): whether it is wanted again)


def bib_files(paper_root, pdf_name, clean=False):
    """(synctex_gz, bbl, pdf) of the build on show, the live one or the notes-free one, for bib_span."""
    f, synctex_gz = clean_file if clean else job_file, shown_synctex(paper_root, pdf_name, clean)
    return synctex_gz, f(paper_root, pdf_name, ".bbl"), synctex_gz[:-len(".synctex.gz")] + ".pdf"


def bib_span(paper_root, files, cache=None):
    """Where the bibliography starts and ends: ({"page", "x", "y"}, {"page", "x", "y"} or None) (points from the
    page's top-left), or None. Maps the first line of the .bbl to the PDF, and the last one (or, as the last lines may
    have no boxes, the nearest of the seven before it that has some), in one SyncTeX run, once per build (cache, by
    default BIB_SPANS): files = (synctex_gz, bbl, pdf) (bib_files). A result is kept under the version it was looked up
    from, read once the lock is held: a lookup that waited behind another may find the build changed meanwhile."""
    cache = BIB_SPANS if cache is None else cache
    synctex_gz, bbl, pdf = files
    known, version = cache.get(synctex_gz), stamp(synctex_gz)
    if version is None:
        return None
    if known and known[0] == version:
        return known[1]
    with BIB_SPAN_LOCK:
        known, version = cache.get(synctex_gz), stamp(synctex_gz)
        if version is None:
            return None
        if known and known[0] == version:
            return known[1]
        span = look_up_bib(paper_root, files)
        cache.pop(synctex_gz, None)
        if len(cache) >= 16:
            cache.pop(next(iter(cache)))
        cache[synctex_gz] = (version, span)
    return span


def look_up_bib(paper_root, files):
    """bib_span's lookup, made now."""
    synctex_gz, bbl, pdf = files
    text = read_capped(bbl)
    if text is None:
        return None
    last = text.count("\n") + 1
    # The .bbl as TeX read it, which SyncTeX matches: shared mode's notes-free pass reads it in a folder of its own
    # (build/clean-<n>/) before it moves to build/clean/.
    read = [path for path in synctex_text(synctex_gz)[0].values() if os.path.basename(path) == os.path.basename(bbl)]
    bbl = os.path.normpath(bbl) if os.path.normpath(bbl) in read else read[-1] if read else bbl

    def where(records):
        rec = next((r for r in records if "Page" in r), None)
        if not rec:
            return None
        try:
            page = int(rec["Page"])
            x, y = on_page(page_turns(synctex_gz).get(page), float(rec["h"]), float(rec["v"]) - float(rec["H"]))
        except (KeyError, ValueError):  # (a record that isn't what SyncTeX writes)
            return None
        return {"page": page, "x": x, "y": y}
    lines = [1, *range(last, max(1, last - 8), -1)]  # (\end{thebibliography} and blank lines have no boxes)
    found = [where(r) for r in run_synctexes(paper_root, [("view", "-i", f"{n}:0:{bbl}", "-o", pdf) for n in lines])]
    return found[0] and (found[0], next(filter(None, found[1:]), None))


def refs_start(paper_root, pdf_name, clean=False, wait=True):
    """Where the bibliography starts, in the live build or the notes-free one (bib_span). Without wait, PENDING while
    it is being looked up: the lookup goes to the variant's worker (want_bib_span), and the status poll goes on."""
    files = bib_files(paper_root, pdf_name, clean)
    if wait:
        span = bib_span(paper_root, files)
    else:
        known, version = BIB_SPANS.get(files[0]), stamp(files[0])
        if version is None or not os.path.isfile(files[1]):
            return None
        if not known or known[0] != version:
            want_bib_span(paper_root, pdf_name, clean)
            return PENDING
        span = known[1]
    return span and span[0]


def want_bib_span(paper_root, pdf_name, clean):
    """Have the variant's worker look up the build on show: start it, or, while it runs, have it look again once it
    is done (requests meanwhile merge into that one)."""
    key = (paper_root, pdf_name, clean)
    with WORKERS_LOCK:
        if key in BIB_WORKERS:
            BIB_WORKERS[key] = True
            return
        BIB_WORKERS[key] = False
    threading.Thread(target=bib_span_worker, args=(key,), daemon=True).start()


def bib_span_worker(key):
    """Look up the bibliography of the build on show of a document's variant (key: want_bib_span's) until no one has
    asked again since the last lookup began; then end."""
    paper_root, pdf_name, clean = key
    try:
        while True:
            bib_span(paper_root, bib_files(paper_root, pdf_name, clean))
            with WORKERS_LOCK:
                if not BIB_WORKERS[key]:
                    del BIB_WORKERS[key]
                    return
                BIB_WORKERS[key] = False
    except BaseException:
        with WORKERS_LOCK:
            BIB_WORKERS.pop(key, None)
        raise


SYNCTEX_BOX_RE = re.compile(r"^([\[(h])(\d+),(\d+):(-?\d+),(-?\d+):(-?\d+),(-?\d+),(-?\d+)", re.M)  # vboxes, hboxes
BOXES, POINTS = Kept(4), Kept(4)  # (synctex_boxes, synctex_points: per SyncTeX file, its last build)


def synctex_boxes(synctex_gz):
    """{(file, line): [(page, left, top, right, bottom)]}: the boxes each source line made (points
    from the page's top-left, where they are drawn: on_page), from a build's SyncTeX file."""
    turns = page_turns(synctex_gz)
    return BOXES.get(kept_as(synctex_gz), (version(synctex_gz), str(turns)), lambda: line_boxes(synctex_gz, turns))


def line_boxes(synctex_gz, turns):
    """synctex_boxes' value, found now."""
    inputs, boxes = synctex_text(synctex_gz)[0], {}
    for page, _, text in synctex_pages(synctex_gz):
        turn = turns.get(page)
        for _, tag, line, *size in SYNCTEX_BOX_RE.findall(text):
            x, y, w, h, d = (int(v) * PT for v in size)
            rect = (x, y - h, x + w, y + d) if turn is None else rect_on_page(turn, (x, y - h, x + w, y + d))
            key = (inputs.get(tag), int(line))
            (boxes.get(key) or boxes.setdefault(key, Packed(5))).add(page, *(round(c, 1) for c in rect))
    return boxes


class Packed:
    """A list of tuples of numbers of one length (a source line's boxes or points: synctex_boxes, synctex_points),
    packed in an array of doubles: a fifth of the memory of tuples, for the hundreds of thousands of them a long
    paper's SyncTeX file holds. It reads as the list of tuples, the first of each (a page) an int."""
    __slots__ = ("width", "data")

    def __init__(self, width):
        self.width, self.data = width, array.array("d")

    def add(self, *values):
        self.data.extend(values)

    def __len__(self):
        return len(self.data) // self.width

    def __iter__(self):
        data, width = self.data, self.width
        for i in range(0, len(data), width):
            yield (int(data[i]), *data[i + 1:i + width])

    def __getitem__(self, i):
        if isinstance(i, slice):
            return list(self)[i]
        n = len(self)
        if not -n <= i < n:
            raise IndexError("Packed index out of range")
        i, width = i % n, self.width
        return (int(self.data[i * width]), *self.data[i * width + 1:(i + 1) * width])

    def __eq__(self, other):
        return list(self) == list(other) if isinstance(other, (Packed, list)) else NotImplemented

    def __repr__(self):
        return repr(list(self))


SYNCTEX_NODE_RE = re.compile(r"([\[(hvkgx$])(\d+),(\d+):(-?\d+),(-?\d+)(?::(-?\d+)(?:,(-?\d+),(-?\d+))?)?")
PT = 72 / 72.27 / 65536  # (scaled points to PDF points)


NODES = Kept(8)  # (page_nodes: the last few pages read)


def page_nodes(synctex_gz, page):
    """A page's records in a build's SyncTeX file: ({tag: input path}, [(kind, tag, line, h, v, width, height, depth)]
    in scaled points, with (")",) and ("]",) where a box ends). The last few pages read are kept."""
    return NODES.get((kept_as(synctex_gz), page), version(synctex_gz), lambda: read_page_nodes(synctex_gz, page))


def read_page_nodes(synctex_gz, page):
    """page_nodes' value, found now: the records from the page's {page line to its end (the first } line)."""
    text = next((text for _, head, text in synctex_pages(synctex_gz, {page}) if head == f"{{{page}"), "")
    nodes = []
    for record in text.split("\n"):
        if not record:
            continue
        if record[0] == "}":
            break
        if record[0] in ")]":
            nodes.append((record[0],))
        elif m := SYNCTEX_NODE_RE.match(record):
            nodes.append((m[1], m[2], int(m[3]), *(int(v or 0) for v in m.groups()[3:])))
    return synctex_text(synctex_gz)[0], nodes


def box_extent(box):
    """(left, top, right, bottom) of a box [h, v, width, height, depth] (a negative width runs left of h)."""
    h, v, w, ht, dp = box
    return (h + w, v - ht, h, v + dp) if w < 0 else (h, v - ht, h + w, v + dp)


# Turned pages. A page with a /Rotate, such as pdflscape's landscape pages, is typeset upright, drawn rotated (graphicx's
# \rotatebox), and turned back by the viewer. SyncTeX records what the rotated box holds as laid out before the rotation,
# around the spot it is drawn from, so its records run off the page. Positions here, as everywhere in latex-workbench, are on
# the page as the PDF stores it, before its /Rotate (PDF points from its top-left: SyncTeX's frame, \pdfsavepos's and
# PDF.js's user space), and the viewer turns them as it shows the page; page_turns says how to move SyncTeX's records
# there (on_page, rect_on_page) and back (as_recorded), and shown_point where they are on the page as it is shown.


def mapped_pdf(synctex_gz):
    """The PDF that a build's SyncTeX file maps: the one beside it, else the one published from it (build/shown/ keeps
    only SyncTeX files; the notes-free pass's PDF moves to build/, and the live build's is published as <doc>.pdf), else
    None. In shared mode, never through a link (the paper's TeX writes the build folder)."""
    folder, name = os.path.split(synctex_gz[:-len(".synctex.gz")] + ".pdf")
    build = os.path.dirname(folder) if os.path.basename(folder) in ("shown", "clean") else folder
    published = name.endswith("-live.pdf") and os.path.join(build if config.PUBLISH else os.path.dirname(build), name[:-9] + ".pdf")
    return next((p for p in (os.path.join(folder, name), os.path.join(build, name), published)
                 if p and os.path.isfile(p) and not (config.SHARED and os.path.islink(p))), None)


PAGE_INFO_RE = re.compile(r"^Page\s+(\d+) (size|rot):\s+(-?[\d.]+)(?: x ([\d.]+))?", re.M)


ROTATIONS = Kept(16)


def page_rotations(pdf):
    """{page: {"rotate", "W", "H"}} for the pages of a PDF that have a /Rotate (90, 180 or 270): it, and the page's size as
    stored (points), from pdfinfo; {} without poppler. Cached per PDF and version."""
    return ROTATIONS.get(pdf, stamp(pdf), lambda: read_rotations(pdf))


def read_rotations(pdf):
    """page_rotations' value, read now."""
    info = {}
    for m in PAGE_INFO_RE.finditer(pdf_tool(["pdfinfo", "-f", "1", "-l", "1000000", pdf])):
        page = info.setdefault(int(m[1]), {"rotate": 0, "W": 0.0, "H": 0.0})
        if m[2] == "rot":
            page["rotate"] = int(float(m[3])) % 360
        elif m[4]:
            page["W"], page["H"] = float(m[3]), float(m[4])
    return {page: p for page, p in info.items() if p["rotate"] in (90, 180, 270) and p["W"] and p["H"]}


def turned(x, y, h, v, angle):
    """(x, y) rotated by angle (90, 180 or 270 degrees, counterclockwise on the page as graphicx rotates) around (h, v),
    in points from the page's top-left (y down)."""
    dx, dy = x - h, y - v
    dx, dy = {90: (dy, -dx), 180: (-dx, -dy), 270: (-dy, dx)}.get(angle, (dx, dy))
    return h + dx, v + dy


def turned_rect(rect, h, v, angle):
    """A rectangle (left, top, right, bottom) rotated as turned rotates its corners."""
    (a, b), (c, d) = turned(rect[0], rect[1], h, v, angle), turned(rect[2], rect[3], h, v, angle)
    return min(a, c), min(b, d), max(a, c), max(b, d)


def page_turns(synctex_gz):
    """{page: {"rotate", "W", "H", "blocks"}} for the pages of the PDF that a build's SyncTeX file maps (mapped_pdf) that
    have a /Rotate (page_rotations). blocks: [(h, v, angle, extent)], the boxes drawn rotated on the page (in PDF points
    from its top-left): the spot each is drawn from, its rotation (turned), and its extent as SyncTeX records it. graphicx
    draws a rotated box from a box with no width at that spot, as it does a scaled one, so a box counts as rotated where
    it is directly in such a box at its spot, runs off the page as recorded, and fits on it rotated by the page's /Rotate
    (or the other way); the outermost such box. A page with /Rotate and no such box (\\pdfpageattr{/Rotate 90} alone) has
    no blocks. {} without poppler or without turned pages. Cached per SyncTeX file and build."""
    pdf = mapped_pdf(synctex_gz)
    rotations = page_rotations(pdf) if pdf else {}
    if not rotations:
        return {}
    return TURNS.get(kept_as(synctex_gz), (version(synctex_gz), pdf, stamp(pdf)), lambda: find_turns(synctex_gz, rotations))


TURNS = Kept(8)


def find_turns(synctex_gz, rotations):
    """page_turns' value, found now from the turned pages' records."""
    turns = {page: {**info, "blocks": []} for page, info in rotations.items()}
    for page, _, text in synctex_pages(synctex_gz, turns):
        stack, inside = [], None  # (inside: the depth of the rotated block the records are in)
        for record in text.split("\n"):
            c = record[:1]
            if not c:
                continue
            if c in ")]":
                stack = stack[:-1]
                inside = inside if inside is not None and len(stack) >= inside else None
            elif c in "([" and (m := SYNCTEX_NODE_RE.match(record)):
                box = [int(v or 0) for v in m.groups()[3:]]
                parent = stack[-1] if stack else None
                stack.append((c, box))
                if inside is None and parent and parent[0] == "(" and parent[1][2] == 0 and parent[1][:2] == box[:2]:
                    if block := rotated_block(turns[page], box):
                        turns[page]["blocks"].append(block)
                        inside = len(stack)
    return turns


def rotated_block(turn, box):
    """(h, v, angle, extent) of a box [h, v, width, height, depth] (scaled points) that runs off a turned page (turn:
    page_turns') as recorded and fits on it rotated around its spot, else None."""
    h, v, extent = box[0] * PT, box[1] * PT, tuple(c * PT for c in box_extent(box))
    fits = lambda r: r[0] >= -1 and r[1] >= -1 and r[2] <= turn["W"] + 1 and r[3] <= turn["H"] + 1
    if fits(extent):
        return None
    return next(((h, v, angle, extent) for angle in dict.fromkeys((turn["rotate"], (360 - turn["rotate"]) % 360))
                 if fits(turned_rect(extent, h, v, angle))), None)


def block_at(turn, x, y, drawn=False):
    """The rotated block of a turned page (turn: page_turns', or None) that holds a point as SyncTeX records it (with
    drawn, as it is drawn), else None. A side of a block that runs off the page holds what lies beyond it (an overfull
    line)."""
    for h, v, angle, extent in turn["blocks"] if turn else ():
        if drawn:
            left, top, right, bottom = turned_rect(extent, h, v, angle)
            if left - 0.5 <= x <= right + 0.5 and top - 0.5 <= y <= bottom + 0.5:
                return h, v, angle
            continue
        left, top, right, bottom = extent
        if ((left < -1 or x >= left - 0.5) and (right > turn["W"] + 1 or x <= right + 0.5)
                and (top < -1 or y >= top - 0.5) and (bottom > turn["H"] + 1 or y <= bottom + 0.5)):
            return h, v, angle
    return None


def on_page(turn, x, y):
    """Where a point that SyncTeX records (PDF points from the page's top-left) is drawn on a turned page (turn:
    page_turns', or None): rotated, in a rotated block."""
    block = block_at(turn, x, y)
    return turned(x, y, *block) if block else (x, y)


def rect_on_page(turn, rect):
    """on_page for a rectangle (left, top, right, bottom): rotated with the block that holds its center."""
    block = block_at(turn, (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
    return turned_rect(rect, *block) if block else tuple(rect)


def as_recorded(turn, x, y):
    """A point on a turned page (turn: page_turns', or None) where SyncTeX records it: rotated back, in the area a rotated
    block is drawn on."""
    block = block_at(turn, x, y, drawn=True)
    return turned(x, y, block[0], block[1], 360 - block[2]) if block else (x, y)


def shown_point(turn, x, y):
    """A point on a page as stored (points from its top-left) on the page as shown, turned by its /Rotate (clockwise);
    turn: page_turns' or page_rotations', or None for a page shown as stored."""
    if not turn:
        return x, y
    W, H = turn["W"], turn["H"]
    return {90: (H - y, x), 180: (W - x, H - y), 270: (y, W - x)}.get(turn["rotate"], (x, y))


def shown_size(turn):
    """(width, height) of a turned page (page_turns' or page_rotations') as it is shown."""
    return (turn["H"], turn["W"]) if turn["rotate"] % 180 else (turn["W"], turn["H"])


def line_at(synctex_gz, page, x, y):
    """The source (input path, line) that SyncTeX recorded at a point of a page (PDF points from the top-left), for a
    point where synctex edit answers line 0: pdfTeX draws a clipped graphic through a form, which SyncTeX records
    without a line, while the boxes around it carry the \\includegraphics line. The tightest box with a line around the
    point (the innermost of equal ones), else the nearest record with a line; None without one. (As lattice's
    records.rs source_at finds it.)"""
    return next(iter(lines_near(synctex_gz, page, x, y)), None)


TEXT_ABOVE, TEXT_BELOW = 7.0, 2.0  # (PDF points: the line of text around the baseline a glue, kern or math record is on)


def lines_near(synctex_gz, page, x, y, limit=1, text=False, reach=(1.0, 1.0)):
    """The source lines (input path, line) that SyncTeX recorded around a point of a page (PDF points from the
    top-left, as SyncTeX records it), best first, at most limit: as line_at ranks them, by the distance from the point
    to each record, then the record's size, then the innermost; each line by its best record. With text, the lines of
    the text around the point: only records within reach (across, up or down) points of it (line_records)."""
    return lines_within(line_records(synctex_gz, page, x, y, text), limit, reach if text else None)


def line_records(synctex_gz, page, x, y, text=False):
    """[(across, down, rank, (input path, line))] for each record with a line on a page, from one walk of them: how far
    the point is from it across and up or down (PDF points), and its rank (lines_near's). With text, only those of text:
    no vertical boxes (a float's or a page's, whose line is where TeX finished them) or bare points (which a box without
    glue can get from the line where TeX shipped the page out); a record of a spot on a baseline (glue, a kern, math)
    stands for the line of text it is in, TEXT_ABOVE over the baseline to TEXT_BELOW under it."""
    inputs, nodes = page_nodes(synctex_gz, page)
    records, depth = [], 0
    for i, node in enumerate(nodes):
        if len(node) == 1:
            depth -= 1
            continue
        kind, tag, line = node[:3]
        depth += kind in "(["
        if not line or tag not in inputs or text and kind in "[vx":
            continue
        left, top, right, bottom = (c * PT for c in box_extent(node[3:]))
        if text and kind in "gk$":
            top, bottom = top - TEXT_ABOVE, bottom + TEXT_BELOW
        across, down = max(left - x, 0, x - right), max(top - y, 0, y - bottom)
        rank = (across ** 2 + down ** 2, (right - left) * (bottom - top), -depth, i)  # (i: the first of equals)
        records.append((across, down, rank, (inputs[tag], line)))
    return records


def lines_within(records, limit=None, reach=None):
    """The lines of records (line_records'), each by its best record, best first, at most limit; with reach, only
    records within reach (across, up or down) points of the point."""
    ranks = {}
    for across, down, rank, at in records:
        if reach and (across > reach[0] or down > reach[1]):
            continue
        if at not in ranks or rank < ranks[at]:
            ranks[at] = rank
    return sorted(ranks, key=ranks.get)[:limit]


def contain(box, extent):
    """Grow box ([h, v, width, height, depth]) to hold extent, as synctex grows a horizontal box by what it holds (its
    _synctex_make_hbox_contain_box: one side at a time)."""
    left, top, right, bottom = extent
    h, v, w, ht, dp = box
    if w < 0:
        if left < h + w:
            box[2] = left - h
        elif right > h:
            box[0], box[2] = right, h + w - right
    elif left < h:
        box[0], box[2] = left, h + w - left
    elif right > h + w:
        box[2] = right - h
    if top < v - ht:
        box[3] = v - top
    elif bottom > v + dp:
        box[4] = bottom - v


LAID_OUT, ANCHORED, UNPLACED = 0, 1, 2  # (where what a box holds is: as recorded, kept if inside its box, or elsewhere)


def laid_out(synctex_gz, page):
    """[((h, v, width, height) that synctex view reports for a horizontal box of a page, (h, v, width, height) that TeX
    laid it out at)] (PDF points), where the two differ. SyncTeX records what a scaled, resized or rotated box holds at
    its size before the transformation (graphicx draws it from a box with no width, an \\rlap, around the original), and
    synctex view grows every box around it to hold that: \\includegraphics[width=3cm] of a large figure answers a
    rectangle the figure's original size. This measures each box as synctex does, and again without what was not laid
    out where SyncTeX records it: what a box with some size but no width or no height holds has no place of its own, and
    counts as the nearest box around it that was laid out; what a box with no size at all holds (a pgf anchor) keeps its
    place while that is inside the box around it. (After lattice's records.rs corrections, which replays synctex.)"""
    def frame_of(kind, box, place):
        w, ht, dp = box[2:]
        return {"hbox": kind == "(", "declared": box, "seen": list(box), "laid": list(box), "solid": w > 0 and ht + dp > 0,
                "empty": w == 0 and ht + dp == 0, "place": place, "index": None, "waiting": []}

    def content(frame):  # (where what the frame holds is)
        return max(frame["place"], LAID_OUT if frame["solid"] else ANCHORED if frame["empty"] else UNPLACED)

    def holds(outer, inner, slack=0.5 / PT):
        return (inner[0] >= outer[0] - slack and inner[1] >= outer[1] - slack and inner[2] <= outer[2] + slack
                and inner[3] <= outer[3] + slack)

    def grow(frame, seen, laid):  # (synctex grows a horizontal box by the horizontal boxes inside it, never a vertical one)
        if frame and frame["hbox"]:
            contain(frame["seen"], seen)
            if frame["solid"]:
                contain(frame["laid"], laid)

    _, nodes = page_nodes(synctex_gz, page)
    stack, boxes = [], []  # (boxes: [reported, laid] per horizontal box)
    for node in nodes:
        parent = stack[-1] if stack else None
        if len(node) == 1:
            if not stack:
                continue
            frame = stack.pop()
            parent = stack[-1] if stack else None
            resolved = frame["laid"] if frame["hbox"] else frame["declared"]
            for index, own in frame["waiting"]:
                boxes[index][1] = own if own and holds(box_extent(resolved), box_extent(own)) else resolved
            if frame["index"] is not None:
                boxes[frame["index"]][0] = frame["seen"]
                own = frame["laid"] if frame["solid"] else frame["seen"]
                trust = frame["place"] if frame["solid"] else content(frame)
                if trust == LAID_OUT:
                    boxes[frame["index"]][1] = own
                else:
                    around = next((f for f in reversed(stack) if f["place"] == LAID_OUT and f["solid"]), None)
                    if around:
                        around["waiting"].append((frame["index"], own if trust == ANCHORED else None))
            if frame["hbox"]:
                grow(parent, box_extent(frame["seen"]), box_extent(frame["laid"]))
            continue
        kind, (h, v, w, ht, dp) = node[0], node[3:]
        if kind in "([":
            frame = frame_of(kind, [h, v, w, ht, dp], content(parent) if parent else LAID_OUT)
            if frame["hbox"]:
                frame["index"] = len(boxes)
                boxes.append([frame["declared"], None])
            stack.append(frame)
        elif kind == "h":
            grow(parent, box_extent([h, v, w, ht, dp]), box_extent([h, v, w, ht, dp]))
        elif kind == "k":  # (a kern: the stretch of baseline it covers)
            grow(parent, (min(h, h - w), v, max(h, h - w), v), (min(h, h - w), v, max(h, h - w), v))
        elif kind in "gx$":  # (a point; rules and void vertical boxes never grow their box)
            grow(parent, (h, v, h, v), (h, v, h, v))
    points = lambda box: tuple(c * PT for c in box[:4])
    return [(points(reported), points(laid)) for reported, laid in boxes if laid and reported[:4] != laid[:4]]


def laid_box(box, corrections):
    """A box that synctex view reported ((h, v, width, height), PDF points) as TeX laid it out (laid_out), where that is
    inside it: only a box that synctex grew is measured again (one whose content was moved, an \\llap's, keeps its own)."""
    rect = lambda h, v, w, ht: (min(h, h + w), v - ht, max(h, h + w), v)
    for at, to in corrections:
        if all(abs(a - b) < 0.01 for a, b in zip(at, box)):
            outer, inner = rect(*box), rect(*to)
            if all(i >= o - 0.5 for i, o in zip(inner[:2], outer[:2])) and all(i <= o + 0.5 for i, o in zip(inner[2:], outer[2:])):
                return to
    return box


def forward_target(paper_root, src, line, clean=False):
    """Forward search: where source line src:line (absolute path) is in the most recent build that
    has it (or in the notes-free build), as published (shown_synctex). Returns (pdf, {"page", "x", "y",
    "w", "h"}) in points from the page's top-left, or None.
    """
    for synctex_gz, _ in shown_synctexes(paper_root, clean):
        job = os.path.basename(synctex_gz)[: -len(".synctex.gz")]
        pdf = os.path.join(paper_root, config.BUILD, *(["clean"] if clean else []), f"{job}.pdf")  # (the job's, as named)
        records = [r for r in run_synctex(paper_root, "view", "-i", f"{line}:0:{src}", "-o", synctex_gz[: -len(".synctex.gz")] + ".pdf")
                   if "Page" in r]
        if not records:
            continue
        # A long source line can span several output lines: cover all of them on the first page, each box as TeX laid
        # it out (laid_out), and none that has no size (what a clipped graphic's form records).
        page = records[0]["Page"]
        try:
            reported = [tuple(float(r[k]) for k in "hvWH") for r in records if r["Page"] == page]
            corrections = laid_out(synctex_gz, int(page))
        except (KeyError, ValueError):  # (a record that isn't what SyncTeX writes)
            continue
        reported = [box for box in reported if box[2] or box[3]] or reported
        # Each where it is drawn (on a turned page, a rotated block's records rotated: page_turns).
        turn = page_turns(synctex_gz).get(int(page))
        boxes = [rect_on_page(turn, (h, v - ht, h + abs(w), v))
                 for h, v, w, ht in (laid_box(box, corrections) for box in reported)]
        x, y = min(b[0] for b in boxes), min(b[1] for b in boxes)
        return pdf, {"page": int(page), "x": x, "y": y, "w": max(b[2] for b in boxes) - x, "h": max(b[3] for b in boxes) - y}
    return None


SYNCTEX_POINT_RE = re.compile(r"^([gkx$])(\d+),(\d+):(-?\d+),(-?\d+)", re.M)  # glue, kerns, points, math


def synctex_points(synctex_gz):
    """{(file, line): [(page, x, y)]}: where each source line's words, spaces, and math
    landed (points from the page's top-left, y at the baseline, where they are drawn: on_page), from a
    build's SyncTeX file."""
    turns = page_turns(synctex_gz)
    return POINTS.get(kept_as(synctex_gz), (version(synctex_gz), str(turns)), lambda: line_points(synctex_gz, turns))


def line_points(synctex_gz, turns):
    """synctex_points' value, found now."""
    inputs, points = synctex_text(synctex_gz)[0], {}
    for page, _, text in synctex_pages(synctex_gz):
        turn = turns.get(page)
        for _, tag, line, h, v in SYNCTEX_POINT_RE.findall(text):
            x, y = int(h) * PT, int(v) * PT
            x, y = (x, y) if turn is None else on_page(turn, x, y)
            key = (inputs.get(tag), int(line))
            (points.get(key) or points.setdefault(key, Packed(3))).add(page, round(x, 1), round(y, 1))
    return points


def synctex_input(paper_root, name, page, x, y, clean, synctex_gz=None):
    """PDF position -> (the input file as SyncTeX recorded it, line), or (status, message) when there
    is none. name: the published PDF; x, y in PDF points from the page's top-left (on the page as
    stored: page_turns); clean for a position in the notes-free PDF. synctex_gz: the SyncTeX file to read, if
    already picked (shown_synctex)."""
    if not name.endswith(".pdf") or os.path.basename(name) != name:
        return 400, "bad file"
    synctex_gz = synctex_gz or shown_synctex(paper_root, name, clean)  # (the notes-free PDF itself moves to build/)
    pdf = synctex_gz[:-len(".synctex.gz")] + ".pdf"
    if not os.path.isfile(synctex_gz):
        return 404, f"no {os.path.relpath((clean_file if clean else job_file)(paper_root, name, '.pdf'), paper_root)} yet"
    x, y = as_recorded(page_turns(synctex_gz).get(page), x, y)  # (where SyncTeX has it, on a turned page)
    result = next((r for r in run_synctex(paper_root, "edit", "-o", f"{page}:{x:.2f}:{y:.2f}:{pdf}") if "Input" in r), {})
    if "Input" not in result:
        missing = synctex_unavailable()
        return (503, missing) if missing else (404, "no source location here")
    line = to_int(result.get("Line"), 0)
    if line <= 0:  # (e.g. a clipped graphic: the records around the point have its line)
        return line_at(synctex_gz, page, x, y) or (os.path.normpath(result["Input"]), 1)
    return os.path.normpath(result["Input"]), line


BIBITEM_RE = re.compile(r"\\bibitem\s*(?:\[(?:[^][]|\[[^]]*\])*\])?\s*\{([^{}]+)\}|\\entry\{([^{}]+)\}")


def bib_source(paper_root, bbl, line):
    """Where an entry of the bibliography comes from: (path, line) of the @type{key, in the paper's .bib files for the
    entry at line of the build's .bbl (bbl: its path), whose key is that of the last \\bibitem (or biblatex's \\entry)
    to start by that line; None if there is none."""
    text = read_capped(bbl)
    if text is None or line < 1:
        return None
    keys = BIBITEM_RE.findall("\n".join(text.split("\n")[:line]))
    found = find_bib_entry(paper_root, (keys[-1][0] or keys[-1][1]).strip()) if keys else None
    return found and (os.path.join(paper_root, found[0]), found[1])


def inverse_search(paper_root, name, page, x, y, clean, bib=False, look_up=None, synctex_gz=None):
    """PDF position -> (source path, line), or (status, message) when there is none (synctex_input, of synctex_gz if
    given, or look_up given (name, page, x, y, clean): the viewer's, cached). With bib, an entry of the bibliography
    goes to its .bib entry (bib_source), not the .bbl that the build wrote."""
    found = (look_up or (lambda *spot: synctex_input(paper_root, *spot, synctex_gz)))(name, page, x, y, clean)
    if isinstance(found[0], int):
        return found
    src, line = found
    if bib and src.endswith(".bbl") and (entry := bib_source(paper_root, src, line)):
        return entry
    if within(src, os.path.join(paper_root, config.BUILD)):  # generated, e.g. the table of contents
        return 404, f"generated text ({os.path.basename(src)}); no source line"
    return src, line


REACH = 72  # (PDF points: how near the point, in its line of text, the line synctex edit answers has text of its own)


def nearby_sources(paper_root, name, page, x, y, clean, found, limit=4, synctex_gz=None):
    """The source lines (path, line) where the text at a PDF position may come from, in the order to try them:
    found, inverse_search's answer, then the lines of the text that holds the point (lines_near, best first), up to
    limit more, none generated in the build folder. found comes last when no record of its own line has text in the
    point's line of text within REACH points of it: synctex edit can answer a box around the text (in a table cell
    without glue, the page's, whose line is where TeX broke the page). x, y and clean as synctex_input takes them, and
    synctex_gz, the SyncTeX file found came from (shown_synctex's by default); [found] without one."""
    synctex_gz = synctex_gz or shown_synctex(paper_root, name, clean)
    if not os.path.isfile(synctex_gz):
        return [found]
    x, y = as_recorded(page_turns(synctex_gz).get(page), x, y)
    at = lambda path, line: (os.path.normpath(os.path.join(paper_root, path)), line)  # (as recorded: maybe relative)
    build = os.path.join(paper_root, config.BUILD)
    records = line_records(synctex_gz, page, x, y, text=True)  # (one walk of the page's records, for both)
    near = [spot for spot in (at(*spot) for spot in lines_within(records, reach=(1.0, 1.0)))
            if not within(spot[0], build) and spot != at(*found)][:limit]  # (the generated ones dropped first)
    texts = {at(*spot) for spot in lines_within(records, reach=(REACH, 0))}
    return [found, *near] if at(*found) in texts or not near else [*near, found]


def note_sources(paper_root, name, page, x, y, clean, limit=4):
    """For a note at a PDF position: (inverse_search's answer, nearby_sources' lines), both from one SyncTeX file,
    picked once (a build published between the two would mix two builds' lines); with only the answer among the lines
    if that file changed meanwhile. ((status, message), None) without an answer."""
    synctex_gz = shown_synctex(paper_root, name, clean)
    before = version(synctex_gz)
    found = inverse_search(paper_root, name, page, x, y, clean, synctex_gz=synctex_gz)
    if isinstance(found[0], int):
        return found, None
    near = nearby_sources(paper_root, name, page, x, y, clean, found, limit, synctex_gz)
    return found, near if version(synctex_gz) == before else [found]
