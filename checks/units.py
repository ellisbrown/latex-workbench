"""The unit checks: the server's parts on their own, without an instance (made-up input, stand-ins for TeX), in the
order unit_checks runs them: the review copy's layout and matching, shared mode's (shared_units), the downloads'
bounds, failures and waits, tool timeouts, the warm standby's snapshot, the
timing lines, the restart prompt, the static files the server sends, what the status poll and the viewer ask for over
and over (perf_units), the bibliography (bib_units), the Files tab (files_units), the History tab (history_units), the
agent hook (agent_units) and the note styles beyond \\todotxt's (notes_units); and the guards that every route has a
role case and CAPS is complete (guard_checks). They run with a scratch state folder (scratch_state), which they must
leave empty: each keeps its records in one of its own."""

import contextlib
import glob
import gzip
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from .base import ENV, HERE, PACKAGE, fail, ok, wait_for
from .helpers import fake_server, git, git_out, patched, put, put_bytes, read_bytes, read_text, tex_stand_in
from .static import link_modules
from .shared_units import baseline_failure_checks, build_folder_checks, build_link_checks, confinement_checks, shared_build_checks, shown_notes_checks, shutdown_tool_checks, stale_source_checks
from .perf_units import perf_checks
from .bib_units import bib_checks
from .files_units import files_checks
from .history_units import history_checks
from .agent_units import agent_checks
from .notes_units import notes_checks


def unit_checks():
    """The checks of the server's parts on their own, without an instance (made-up input, stand-ins for TeX), each with
    its records in a state folder of its own: the state folder they all see is a scratch one that must stay empty."""
    with tempfile.TemporaryDirectory(prefix="latex-workbench-units-state-") as state, scratch_state(state):
        run_unit_checks()
        left = sorted(os.path.relpath(os.path.join(folder, name), state) for folder, dirs, files in os.walk(state) for name in dirs + files)
        if left:
            fail(f"a unit check wrote in the state folder every check sees (config.STATE, LATEX_WORKBENCH_STATE), which would be the"
                 f" user's own, rather than in one of its own: {', '.join(left)}")
    ok("the unit checks keep their records in state folders of their own, never in the one every check sees (the user's)")


@contextlib.contextmanager
def scratch_state(state):
    """The state folder at state for the with block: config's (STATE and the files in it) and LATEX_WORKBENCH_STATE, for
    the processes the checks start, so that a check that reaches for the state folder rather than one of its own
    (fake_server's, patched config.STATE) leaves the user's alone, and shows."""
    from latex_workbench import config
    saved = [(env, env.get("LATEX_WORKBENCH_STATE")) for env in (os.environ, ENV)]
    os.environ["LATEX_WORKBENCH_STATE"] = ENV["LATEX_WORKBENCH_STATE"] = state
    try:
        with patched(config, STATE=state, TOKEN_FILE=os.path.join(state, "token"), INSTANCES=os.path.join(state, "instances"),
                     HUB_LOCK=os.path.join(state, "hub.lock"), HUB_FILE=os.path.join(state, "hub.json")):
            yield
    finally:
        for env, value in saved:
            if value is None:
                env.pop("LATEX_WORKBENCH_STATE", None)
            else:
                env["LATEX_WORKBENCH_STATE"] = value


def run_unit_checks():
    """The unit checks, in order."""
    for check in (layout_checks, matching_checks, confinement_checks, build_link_checks, build_folder_checks, shared_build_checks, shutdown_tool_checks, shown_notes_checks, stale_source_checks, bounds_checks, failed_export_checks,
                  waiting_download_checks, tool_timeout_checks, runner_checks, settings_checks, local_mode_checks, guard_checks, open_request_checks, standby_snapshot_checks, parent_watch_checks, timing_checks,
                  code_updated_checks, static_file_checks, source_swap_checks, forward_cache_checks, forward_script_checks, link_checks, completion_checks, assets_checks, search_checks, logs_checks, presence_checks, word_column_checks, venue_checks, diff_retry_checks,
                  arxiv_strip_checks, graphics_synctex_checks, note_site_checks, project_macro_checks, turned_page_checks, shown_synctex_checks, baseline_failure_checks, connection_cap_checks,
                  header_deadline_checks, tex_text_checks, note_display_checks, failed_answer_checks, missing_source_checks, in_flight_checks, note_limit_checks, perf_checks, bib_checks, files_checks, history_checks, agent_checks,
                  notes_checks):
        check()


def parent_watch_checks():
    """The non-Linux (macOS) parent-death supervisor (latex_workbench/parent_watch.py): SIGKILL on the parent stops
    both the child and grandchildren in its process group, normal exit propagates its exit status, repeated
    SIGTERM tears down the group cleanly, and start_latexmk checks for latexmk up front."""
    from latex_workbench import build
    from latex_workbench.standby import alive
    script = os.path.join(PACKAGE, "parent_watch.py")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-watch-") as tmp:
        # 1. Parent SIGKILL stops the child and a grandchild in its process group (even if the leader exits quickly).
        pidfile = os.path.join(tmp, "pids")
        child_code = (
            "import os, subprocess, sys, time\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({pidfile!r}, 'w').write(f'{{os.getpid()}} {{g.pid}}')\n"
            "time.sleep(60)\n"
        )
        parent_code = (
            "import os, subprocess, sys, time\n"
            "r_fd, w_fd = os.pipe()\n"
            f"subprocess.Popen([sys.executable, '-I', {script!r}, str(r_fd), sys.executable, '-c', {child_code!r}], pass_fds=(r_fd,))\n"
            "os.close(r_fd)\n"
            "time.sleep(60)\n"
        )
        parent = subprocess.Popen([sys.executable, "-c", parent_code])
        try:
            pids = wait_for("the supervised child and grandchild pids",
                            lambda: [int(p) for p in read_text(pidfile).split()] if os.path.isfile(pidfile) and len(read_text(pidfile).split()) == 2 else None,
                            timeout=10, step=0.05)
            os.kill(parent.pid, signal.SIGKILL)
            parent.wait(10)
            wait_for("the supervised process group to stop after SIGKILL on its parent",
                     lambda: all(not alive(p) for p in pids), timeout=10, step=0.05)
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait()
        # 2. Normal child exit propagates its exit status.
        r_fd, w_fd = os.pipe()
        try:
            watcher = subprocess.Popen([sys.executable, "-I", script, str(r_fd),
                                        sys.executable, "-c", "import sys; sys.exit(42)"], pass_fds=(r_fd,))
            os.close(r_fd)
            r_fd = None
            if watcher.wait(10) != 42:
                fail(f"parent_watch.py did not propagate exit status 42: {watcher.returncode}")
        finally:
            for fd in (r_fd, w_fd):
                if fd is not None:
                    os.close(fd)
        # 3. Repeated SIGTERM (e.g. Ctrl+C followed by stop_latexmk) stops the whole group cleanly.
        r_fd, w_fd = os.pipe()
        pidfile2 = os.path.join(tmp, "pids2")
        child_code2 = (
            "import os, subprocess, sys, time\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({pidfile2!r}, 'w').write(f'{{os.getpid()}} {{g.pid}}')\n"
            "time.sleep(60)\n"
        )
        try:
            watcher = subprocess.Popen([sys.executable, "-I", script, str(r_fd), sys.executable, "-c", child_code2],
                                       pass_fds=(r_fd,))
            os.close(r_fd)
            r_fd = None
            pids2 = wait_for("the second supervised group's pids",
                             lambda: [int(p) for p in read_text(pidfile2).split()] if os.path.isfile(pidfile2) and len(read_text(pidfile2).split()) == 2 else None,
                             timeout=10, step=0.05)
            watcher.terminate()
            watcher.terminate()
            watcher.wait(10)
            wait_for("the supervised group to stop after repeated SIGTERM",
                     lambda: all(not alive(p) for p in pids2), timeout=10, step=0.05)
        finally:
            for fd in (r_fd, w_fd):
                if fd is not None:
                    os.close(fd)
        # 4. A paused supervisor (SIGSTOP, confirmed in state T) is resumed by stop_latexmk and tears down its group.
        def is_stopped(pid):
            try:
                with open(f"/proc/{pid}/stat") as f:
                    return f.read().rsplit(")", 1)[1].split()[0] == "T"
            except OSError:
                out = subprocess.run(["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
                return out.startswith("T")

        r_fd, w_fd = os.pipe()
        pidfile3 = os.path.join(tmp, "pids3")
        child_code3 = (
            "import os, subprocess, sys, time\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({pidfile3!r}, 'w').write(f'{{os.getpid()}} {{g.pid}}')\n"
            "time.sleep(60)\n"
        )
        watcher3 = subprocess.Popen([sys.executable, "-I", script, str(r_fd), sys.executable, "-c", child_code3],
                                    pass_fds=(r_fd,), start_new_session=True)
        os.close(r_fd)
        srv_paused = fake_server(tmp)
        srv_paused.latexmk, srv_paused.latexmk_pipe = watcher3, w_fd
        try:
            pids3 = wait_for("the third supervised group's pids",
                             lambda: [int(p) for p in read_text(pidfile3).split()] if os.path.isfile(pidfile3) and len(read_text(pidfile3).split()) == 2 else None,
                             timeout=10, step=0.05)
            os.kill(watcher3.pid, signal.SIGSTOP)
            wait_for("the supervisor to enter state T", lambda: is_stopped(watcher3.pid), timeout=10, step=0.05)
            build.stop_latexmk(srv_paused)
            wait_for("the paused supervisor's group to stop",
                     lambda: all(not alive(p) for p in pids3), timeout=10, step=0.05)
        finally:
            if srv_paused.latexmk is not None:
                build.stop_latexmk(srv_paused)
        # 5. Leader exits on SIGTERM while a descendant ignores SIGTERM (confirmed via its own ready file):
        #    SIGKILL still stops the descendant through parent_watch.py, stop_group(kq=None), and the no-kqueue/no-waitid fallback.
        from latex_workbench import parent_watch
        for idx, (label, mode) in enumerate((("parent_watch", "watch"), ("stop_group(kq=None)", "stop"),
                                             ("stop_group(no-kq/no-waitid)", "fallback"))):
            pf, ready = os.path.join(tmp, f"pids-ign-{idx}"), os.path.join(tmp, f"ready-ign-{idx}")
            desc_ignore = (
                "import signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"open({ready!r}, 'w').write('ready')\n"
                "time.sleep(60)\n"
            )
            leader_code = (
                "import os, subprocess, sys, time\n"
                f"g = subprocess.Popen([sys.executable, '-c', {desc_ignore!r}])\n"
                f"open({pf!r}, 'w').write(f'{{os.getpid()}} {{g.pid}}')\n"
                "time.sleep(60)\n"
            )
            if mode == "watch":
                r_fd, w_fd = os.pipe()
                w = None
                try:
                    w = subprocess.Popen([sys.executable, "-I", script, str(r_fd), sys.executable, "-c", leader_code],
                                         pass_fds=(r_fd,), start_new_session=True)
                    os.close(r_fd)
                    r_fd = None
                    gpids = wait_for(f"{label} pids and ready", lambda: [int(p) for p in read_text(pf).split()]
                                     if os.path.isfile(ready) and os.path.isfile(pf) and len(read_text(pf).split()) == 2 else None,
                                     timeout=10, step=0.05)
                    os.close(w_fd)
                    w_fd = None
                    w.wait(10)
                    wait_for(f"{label} SIGTERM-ignoring descendant to stop",
                             lambda: all(not alive(p) for p in gpids), timeout=10, step=0.05)
                finally:
                    if w is not None and w.poll() is None:
                        w.kill()
                        w.wait(5)
                    for fd in (r_fd, w_fd):
                        if fd is not None:
                            os.close(fd)
            else:
                ch = subprocess.Popen([sys.executable, "-c", leader_code], start_new_session=True)
                try:
                    gpids = wait_for(f"{label} pids and ready", lambda: [int(p) for p in read_text(pf).split()]
                                     if os.path.isfile(ready) and os.path.isfile(pf) and len(read_text(pf).split()) == 2 else None,
                                     timeout=10, step=0.05)
                    if mode == "fallback":
                        # Exercise the no-kqueue, no-waitid fallback on both Linux and macOS.
                        no_kq_select = type("NoKq", (), {"__getattr__": lambda self, name: (_ for _ in ()).throw(AttributeError(name))})()
                        with patched(parent_watch, _can_waitid=lambda: False, select=no_kq_select):
                            parent_watch.stop_group(ch, None, -1, -1, False, grace=0.2)
                    else:
                        parent_watch.stop_group(ch, None, -1, -1, False, grace=2)
                    wait_for(f"{label} SIGTERM-ignoring descendant to stop",
                             lambda: all(not alive(p) for p in gpids), timeout=10, step=0.05)
                finally:
                    if ch.returncode is None:
                        with contextlib.suppress(OSError):
                            os.killpg(ch.pid, signal.SIGKILL)
                        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                            ch.wait(2)
        # 6. Missing latexmk fails up front on both platforms.
        server = fake_server(tmp)
        server.no_build, server.env = False, {}
        with patched(build.shutil, which=lambda name: None):
            try:
                build.start_latexmk(server)
                fail("start_latexmk did not fail up front when latexmk is missing")
            except FileNotFoundError:
                pass
    ok("parent_watch stops the child and its process group (including a SIGTERM-ignoring descendant, with or without kq)"
       " after SIGKILL, repeated SIGTERM, or SIGSTOP+stop_latexmk, propagates exit status, and checks for latexmk up front")


def local_mode_checks():
    """Local mode activation (config.resolve_local): automatic on macOS outside SSH, shared mode and named hosts;
    overridden by --local, --token, and LATEX_WORKBENCH_LOCAL (invalid values fail closed to token mode); refused when
    explicit with shared mode or named hosts."""
    from latex_workbench import config
    saved = {k: os.environ.get(k) for k in ("LATEX_WORKBENCH_LOCAL", "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")}
    try:
        for k in saved:
            os.environ.pop(k, None)
        with patched(config.sys, platform="darwin"), patched(config, SHARED=False, NAMED_HOSTS=[]):
            if config.resolve_local() != (True, None):
                fail(f"macOS clean default should enable local mode: {config.resolve_local()}")
            if config.resolve_local(cli_token=True) != (False, None):
                fail("macOS --token did not disable local mode")
            for bad in ("0", "false", "no", "off"):
                os.environ["LATEX_WORKBENCH_LOCAL"] = bad
                if config.resolve_local() != (False, None):
                    fail(f"LATEX_WORKBENCH_LOCAL={bad!r} did not fail closed to token mode on macOS")
            os.environ["LATEX_WORKBENCH_LOCAL"] = "0"
            if config.resolve_local(cli_local=True) != (True, None):
                fail("--local did not override LATEX_WORKBENCH_LOCAL=0")
            os.environ.pop("LATEX_WORKBENCH_LOCAL")
            for var, val in (("SSH_CONNECTION", "1.2.3.4 5 6.7.8.9 22"), ("SSH_CLIENT", "1.2.3.4 5 22"), ("SSH_TTY", "/dev/ttys001")):
                os.environ[var] = val
                if config.resolve_local() != (False, None):
                    fail(f"{var} did not disable automatic local mode on macOS")
                os.environ.pop(var)
        with patched(config.sys, platform="linux"), patched(config, SHARED=False, NAMED_HOSTS=[]):
            if config.resolve_local() != (False, None):
                fail("Linux default should not enable local mode")
            if config.resolve_local(cli_local=True) != (True, None):
                fail("Linux --local did not enable local mode")
            os.environ["LATEX_WORKBENCH_LOCAL"] = "1"
            if config.resolve_local() != (True, None):
                fail("Linux LATEX_WORKBENCH_LOCAL=1 did not enable local mode")
            if config.resolve_local(cli_token=True) != (False, None):
                fail("--token did not override LATEX_WORKBENCH_LOCAL=1")
            os.environ.pop("LATEX_WORKBENCH_LOCAL")
        with patched(config.sys, platform="darwin"), patched(config, SHARED=True, NAMED_HOSTS=[]):
            if config.resolve_local() != (False, None):
                fail("shared mode should not auto-enable local mode on macOS")
            if not config.resolve_local(cli_local=True)[1]:
                fail("--local with shared mode did not return an error")
        with patched(config.sys, platform="darwin"), patched(config, SHARED=False, NAMED_HOSTS=[("bridge.invalid", None)]):
            if config.resolve_local() != (False, None):
                fail("NAMED_HOSTS should not auto-enable local mode on macOS")
            if not config.resolve_local(cli_local=True)[1]:
                fail("--local with NAMED_HOSTS did not return an error")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    ok("local mode activates on macOS outside SSH/shared/named hosts, honors --local/--token/LATEX_WORKBENCH_LOCAL (failing"
       " closed on invalid values), and refuses shared mode or named hosts")


def timing_checks():
    """LATEX_WORKBENCH_TIMING=1's lines (timing.Runs): a notes-free pass's events count only in the line of the run that
    started or kept it, so that a pass a newer run superseded neither adds to the newer run's line nor ends it before
    the newer run's own pass does; the lines don't show the passes' names."""
    from latex_workbench import timing
    runs, lines = timing.Runs(), []
    feed = lambda *events: lines.extend(runs.feed([(float(i), name, detail) for i, name, detail in events]))
    feed((0, "run", ""), (1, "pass", ""), (2, "clean-start", "a"), (3, "run-end", ""))
    feed((4, "run", ""), (5, "clean-tex", "a"), (6, "pass", ""), (7, "clean-published", "a"), (8, "clean-start", "b"),
         (9, "run-end", ""))
    early = len(lines)
    feed((10, "clean-tex", "b"), (11, "clean-published", "b"))
    feed((12, "run", ""), (13, "clean-early", "seed-1"), (14, "pass", ""), (15, "clean-kept", "seed-1"), (16, "run-end", ""),
         (17, "clean-tex", "seed-1"), (18, "clean-published", "seed-1"))
    names = [[name for _, name, _ in run] for run in lines]
    if early != 1 or names != [["run", "pass", "clean-start", "run-end"],
                               ["run", "pass", "clean-start", "run-end", "clean-tex", "clean-published"],
                               ["run", "clean-early", "pass", "clean-kept", "run-end", "clean-tex", "clean-published"]]:
        fail(f"the timing lines take a superseded notes-free pass's events, or end early: {names} (lines before the second"
             f" run's pass ended: {early})")
    if "(" in timing.line("main", lines[1]).split("): ", 1)[1]:
        fail(f"a timing line shows the notes-free pass's name: {timing.line('main', lines[1])}")
    ok("timing lines leave out a superseded notes-free pass's events, which no longer end the next run's line early")


def code_updated_checks():
    """The viewer asks for a restart when the code on disk changes (status.code_updated): every module the
    server imports is watched, and a module changed, added or removed counts, but a file only touched or
    changed back does not."""
    from latex_workbench import config, status
    __import__("latex_workbench.main")  # (and with it every module the server imports)
    watched = set(status.server_files())
    for name, module in sorted(sys.modules.items()):
        if (name == "latex_workbench" or name.startswith("latex_workbench.")) and os.path.realpath(module.__file__) not in watched:
            fail(f"code_updated does not watch {module.__file__}")
    for path in glob.glob(os.path.join(PACKAGE, "*.py")):  # (and the scripts beside them that they import, maybe late)
        with open(path) as f:
            for name in re.findall(r"^\s*(?:import|from)\s+(\w+)", f.read(), re.M):
                script = os.path.join(PACKAGE, f"{name}.py")
                if os.path.isfile(script) and script not in watched:
                    fail(f"code_updated does not watch {name}.py, which {os.path.relpath(path, HERE)} imports")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(config, HERE=tmp):
        for name in ("VERSION", "a.py", "b.py"):
            put(os.path.join(tmp, name), f"{name}\n")
        started = {}
        b, c = os.path.join(tmp, "b.py"), os.path.join(tmp, "c.py")

        def updated(what, expected, stamps=iter(range(10, 100))):
            if os.path.exists(b):
                os.utime(b, ns=(next(stamps),) * 2)  # (each step a new time, however coarse the file system's)
            if status.code_updated(started) != expected:
                fail(f"code_updated after {what}: {not expected}")

        updated("starting", False)
        updated("touching a module", False)
        put(b, "changed\n")
        updated("changing a module", True)
        put(b, "b.py\n")
        updated("changing it back", False)
        put(c, "new\n")
        updated("adding a module", True)
        os.remove(c)
        updated("removing it again", False)
        os.remove(b)
        updated("removing a module", True)
    ok("a restart is asked for when a module of the server changes, is added or is removed")


def static_file_checks():
    """The server sends the viewer's own files from latex_workbench/ (handler.static_file): viewer.html and the
    files in pdfjs/, codemirror/ and viewer/, never a folder, a file elsewhere in latex_workbench/, a path through
    .., or a link out of the file's folder (a link within it is followed)."""
    from latex_workbench import config, handler
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(config, HERE=tmp):
        for name in ("viewer.html", "live.py", "viewer/main.js", "viewer/viewer.css", "pdfjs/build/pdf.min.mjs", "codemirror/view.js"):
            put(os.path.join(tmp, name), "x\n")
        os.symlink(os.path.join(tmp, "live.py"), os.path.join(tmp, "viewer", "out.js"))
        os.symlink(os.path.join(tmp, "viewer", "main.js"), os.path.join(tmp, "viewer", "in.js"))
        os.symlink(os.path.join(tmp, "pdfjs"), os.path.join(tmp, "viewer", "pdfjs"))
        served = ("/viewer.html", "/viewer/main.js", "/viewer/viewer.css", "/viewer/in.js", "/pdfjs/build/pdf.min.mjs",
                  "/codemirror/view.js", "/viewer/nope.js")  # (a missing file: SimpleHTTPRequestHandler answers 404)
        refused = ("/live.py", "/viewer/", "/viewer", "/viewer/../live.py", "/viewer/out.js", "/viewer/pdfjs/build/pdf.min.mjs",
                   "/viewer/\0.js", "/viewer.html/", "/latex_workbench/config.py", "/config.py", "/VERSION", "/pdfjsx/a.js")
        wrong = [p for p in served if not handler.static_file(p)] + [p for p in refused if handler.static_file(p)]
        if wrong:
            fail(f"static_file is wrong about {wrong}")
    ok("the server sends only the viewer's own files from latex_workbench/, never through .. or a link out of their folder")


def bounds_checks():
    """The downloads read TeX's output within bounds (config.OUTPUT_LIMIT and config.SYNCTEX_LIMIT, made smaller here),
    without TeX: a log, an .aux or a .bbl past its bound (files.read_output), the probe pass's log (review.run_probe,
    with a stand-in for TeX) and a SyncTeX file uncompressed (review_anchors.synctex_pages) stop a download with a message
    that says so, before they are read whole; within them, the probe's records are read as before, and so is a log
    whose wrapped lines split a UTF-8 character."""
    from latex_workbench import config, files, review, review_anchors, review_layout
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(config, OUTPUT_LIMIT=1 << 20, SYNCTEX_LIMIT=1 << 20):
        root = os.path.join(tmp, "paper")
        out = os.path.join(root, "build", "review", "main")
        os.makedirs(out)
        aux = os.path.join(out, "main-export.aux")
        put(aux, "\\relax\n" * 1000)
        if files.read_output(root, aux) != "\\relax\n" * 1000 or files.read_output(root, aux + ".gone") is not None:
            fail("files.read_output does not read a file within its bound as it is, or has a file that is gone")
        put_bytes(aux, b"Overfull \\hbox in caf\xc3\n\xa9\n")  # (TeX wraps its log at 79 bytes, splitting a UTF-8 character)
        try:
            if "Overfull" not in (files.read_output(root, aux) or ""):
                raise ValueError("nothing read")
        except ValueError as e:
            fail(f"files.read_output does not read a log whose wrapping split a UTF-8 character: {e}")
        put(aux, "\\relax\n" * 200_000)
        try:
            files.read_output(root, aux)
            fail("files.read_output read a file past its bound")
        except RuntimeError as e:
            if "build/review/main/main-export.aux is over 1 MB" not in str(e):
                fail(f"a file past its bound: {e}")

        stand_in = os.path.join(tmp, "tex")
        os.makedirs(stand_in)
        server = fake_server(root, tex_exec=tex_stand_in(stand_in))
        geo = review_layout.review_geometry({"W": 612, "H": 792, "columns": 1})
        notes = [{"id": 1, "macro": "eb", "body": "Check this", "call": "\\eb{Check this}"}]
        records = ("latex-workbench|pos|./body.tex|7|1|4000000|50000000|[EB: Check this]\n"
                   "latex-workbench|snippet|1|0|2|100.0pt|10.0pt|2.0pt\nlatex-workbench|snippet|1|1|3|90.0pt|8.0pt|1.0pt\n"
                   "latex-workbench|pages|1\n")
        put(os.path.join(stand_in, "log"), f"This is pdfTeX\n{'Overfull hbox in a paragraph' * 3}\n{records}"
                                           "Output written on main-export.pdf (3 pages, 1234 bytes).\n")
        put(os.path.join(stand_in, "pdf"), "%PDF-1.5\n")
        probe = review.run_probe(server, out, "main-export", "main", notes, geo)
        if (probe.get("pages"), [r[:3] for r in probe.get("pos", [])], sorted(probe.get("snippets", {}).get(1, {})),
                probe.get("pdf")) != (1, [["body.tex", 7, 1]], [0, 1], True) or not os.path.isfile(os.path.join(out, "probe.pdf")):
            fail(f"the probe's records, read from its log line by line, are not as written: {probe}")
        put(os.path.join(stand_in, "log"), "x" * 99 + "\n" + ("latex-workbench|seen|./body.tex|7|[EB: Check this]\n" * 30_000) + records)
        try:
            review.run_probe(server, out, "main-export", "main", notes, geo)
            fail("the probe's log was read past its bound")
        except RuntimeError as e:
            if "build/review/main/main-export.log is over 1 MB" not in str(e):
                fail(f"the probe's log past its bound: {e}")
        put(os.path.join(stand_in, "log"), f"{records}Output written on main-export.pdf (1 page, 1234 bytes).\n")
        put(os.path.join(tmp, "elsewhere.log"), records)
        script = os.path.join(stand_in, "tex.py")  # (the stand-in leaves a link where the log goes, in place of the log)
        relink = (f"os.remove(os.path.join(out, job + '.log'))\n"
                  f"os.symlink({os.path.join(tmp, 'elsewhere.log')!r}, os.path.join(out, job + '.log'))\nsys.exit(")
        put(script, read_text(script).replace("sys.exit(", relink, 1))
        with patched(config, SHARED=True):
            linked = review.run_probe(server, out, "main-export", "main", notes, geo)
        if linked.get("pos") or linked.get("pages"):
            fail(f"in shared mode, the probe's log was read through a link: {linked}")
        from latex_workbench import latex_report
        if latex_report.READ_LIMIT != config.READ_LIMIT:
            fail(f"latex_report.READ_LIMIT ({latex_report.READ_LIMIT}) is not config.READ_LIMIT ({config.READ_LIMIT})")
        lineno = os.path.join(tmp, "lineno.aux")
        put(lineno, "\\relax\n\\@LN{1}{2}\n")
        os.symlink(lineno, aux + ".link")
        with patched(latex_report, READ_LIMIT=1000):
            if not latex_report.uses_lineno(lineno) or latex_report.uses_lineno(aux + ".link"):
                fail("latex_report.uses_lineno does not read an .aux with lineno's records, or reads one through a link")
            put(lineno, "\\relax\n" * 200 + "\\@LN{1}{2}\n")
            if latex_report.uses_lineno(lineno):
                fail("latex_report.uses_lineno read an .aux past its bound")

        synctex = os.path.join(tmp, "export.synctex.gz")
        head = ("SyncTeX Version:1\nInput:1:/paper/body.tex\nContent:\n{1\n[1,7:4736286,4736286:30000000,40000000,0\n"
                "(1,7:4736286,9000000:30000000,655360,0\n")
        with gzip.open(synctex, "wt") as f:
            f.write(head + "h1,7:4736286,9000000:100000\n" * 10 + ")\n]\n}1\n")
        if list(review_anchors.synctex_pages(synctex)) != [1]:
            fail(f"review_anchors.synctex_pages does not read a small SyncTeX file: {review_anchors.synctex_pages(synctex)}")
        with gzip.open(synctex, "wt") as f:  # (a few KB compressed)
            f.write(head + "h1,7:4736286,9000000:100000\n" * 50_000 + ")\n]\n}1\n")
        try:
            review_anchors.synctex_pages(synctex)
            fail("a SyncTeX file was read past its bound")
        except RuntimeError as e:
            if "export.synctex.gz is over 1 MB uncompressed" not in str(e):
                fail(f"a SyncTeX file past its bound: {e}")
    ok("the downloads read TeX's logs, .aux, .bbl and SyncTeX files only up to a bound, past which they stop and say so;"
       " the probe's records are read from its log line by line (in shared mode, never through a link); a log whose"
       " wrapping split a UTF-8 character reads; lineno's records are looked for in a bounded read, never through a link")


def failed_export_checks():
    """An export that failed fails again at once for the same build of the document (export.exact_export, with a
    stand-in for TeX), as the review copy asks for it after /export did, and so does one that timed out; the
    next build is exported again."""
    from latex_workbench import config, export
    tmp = tempfile.mkdtemp(prefix="latex-workbench-check-")
    try:
        root = os.path.join(tmp, "paper")
        os.makedirs(os.path.join(root, config.BUILD))
        published = os.path.join(root, "main.pdf")
        put(published, "%PDF-1.5\n")
        stand_in = os.path.join(tmp, "tex")
        os.makedirs(stand_in)
        put(os.path.join(stand_in, "log"), "This is pdfTeX\n./main.tex:3: Undefined control sequence.\n")
        put(os.path.join(stand_in, "exit"), "1")
        server = fake_server(root, tex_exec=tex_stand_in(stand_in))

        def runs(what, error="./main.tex:3: Undefined control sequence."):
            try:
                export.exact_export(server, "main.pdf")
                fail(f"{what} went ahead, though TeX failed")
            except RuntimeError as e:
                if not str(e).startswith(error):
                    fail(f"{what} failed with: {e}")
            with open(os.path.join(stand_in, "calls")) as f:
                return len(f.read().splitlines())

        def new_build():
            st = os.stat(published)
            os.utime(published, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

        if (runs("the export"), runs("the export again, for the same build")) != (1, 1):
            fail("an export that failed was built again for the same build of the document")
        new_build()
        if runs("the export of a new build") != 2:
            fail("an export that failed was not built again for a new build of the document")
        new_build()

        def too_long(*args, **kwargs):  # (run_tool's answer for a run it stopped at its deadline)
            with open(os.path.join(stand_in, "calls"), "a") as f:
                f.write("timed out\n")
            return None, ""

        with patched(export, run_tool=too_long):
            if (runs("an export that times out", "a pass took over 10 minutes"),
                    runs("it again", "a pass took over 10 minutes")) != (3, 3):
                fail("an export that timed out was built again for the same build of the document")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok("an export that failed or timed out fails again at once for the same build (no second build for the review"
       " copy), and is built again for the next one")


def waiting_download_checks():
    """/export and /review wait while the document builds (export.start_export, review.start_review): a pass may publish
    the PDF before the run ends, and a download made then would lack the run's last pass; once the run ends, they
    start (a build of theirs that runs is reported as it is). With --no-build, a stale marker holds nothing up."""
    from latex_workbench import config, export, files, review
    tmp = tempfile.mkdtemp(prefix="latex-workbench-check-")
    try:
        root = os.path.join(tmp, "paper")
        os.makedirs(os.path.join(root, config.BUILD))
        put(os.path.join(root, "main.pdf"), "%PDF-1.5\n")
        status, building = files.job_file(root, "main.pdf", ".status.json"), files.job_file(root, "main.pdf", ".building")
        put(status, "{}")
        put(building, "")
        os.utime(building, (time.time() + 5, time.time() + 5))  # (a run that started after the last one ended)
        server = fake_server(root, no_build=True)
        if export.waiting_for_build(server, "main.pdf", {}) is not None:
            fail("with --no-build, the downloads wait for a build that a stopped one left marked as running")
        server.no_build = False
        for name, start in (("/export", export.start_export), ("/review", review.start_review)):
            code, state = start(server)
            if (code, state.get("state"), state.get("step")) != (200, "running", "waiting for the build in progress") or server.export or server.review:
                fail(f"{name} during a build: {code} {state}, {server.export or server.review}")
        server.export = {"pdf": "main.pdf", "state": "running", "step": "its own"}
        if export.start_export(server)[1].get("step") != "its own":
            fail("/export during a build did not report its own build that runs")
        os.utime(status, (time.time() + 10, time.time() + 10))  # (the run ended)
        if export.waiting_for_build(server, "main.pdf", {}) is not None:
            fail("/export still waits after the build ended")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok("the downloads wait while the document builds, and start once the run ends (with --no-build, at once)")


def layout_checks():
    """The review copy's gutters (review_layout.place_notes, review_layout.review_layout), on made-up notes, and the notes'
    text, with the paper's own macros spelled out, in the copy with the notes as comments (comments_tex)."""
    import random
    from latex_workbench import review_layout
    rng = random.Random(7)
    for _ in range(200):
        n = rng.randint(1, 12)
        heights = [rng.uniform(5, 60) for _ in range(n)]
        want = sorted(rng.uniform(0, 800) for _ in range(n))
        if sum(heights) + 5 * (n - 1) > 700:
            continue
        tops = review_layout.place_notes(want, heights, 40, 740, 5)
        if any(tops[i] + heights[i] + 5 > tops[i + 1] + 1e-6 for i in range(n - 1)) or tops[0] < 40 - 1e-6 \
                or tops[-1] + heights[-1] > 740 + 1e-6:
            fail(f"place_notes overlaps or leaves the gutter: {want} {heights} -> {tops}")
    geo = review_layout.review_geometry({"W": 612, "H": 792, "columns": 2})
    notes = [{"id": i, "page": 1 + i // 40, "x": 100 + 300 * (i % 2), "y": 60 + (i * 17) % 700, "author": "EB", "body": "x",
              "macro": "eb", "file": "a.tex", "line": i, "how": "exact"} for i in range(80)]
    sizes = {i: {0: [100 + 2 * i, 150, 6, 40], 1: [101 + 2 * i, 150, 5, 30]} for i in range(80)}
    notes[0]["body"] = "compare with \\method"  # (a macro of the paper's, which the comments' text spells out)
    plan = review_layout.review_layout(notes, {"pdf": True, "snippets": sizes}, geo, 2, {"method": "BaselineNet"})
    if sorted(n["id"] for n in plan["notes"]) != list(range(80)) or [n["n"] for n in plan["notes"]] != list(range(1, 81)):
        fail("review_layout lost or renumbered notes")
    first = next(n for n in plan["notes"] if n["id"] == 0)
    if first["text"] != "compare with BaselineNet" or review_layout.pdf_text(first["text"]).replace("\n", "") not in \
            review_layout.comments_tex(plan, {}, "20261107000000").replace("\n", ""):
        fail(f"a note's text for the comments, with the paper's own macro: {first['text']!r}")
    gutters = {}
    for n in plan["notes"]:
        gutters.setdefault((n["page"], n["side"]), []).append(n)
    for (page, side), group in gutters.items():
        placed = [n for n in group if n["top"] is not None]
        if [n["n"] for n in placed] != sorted(n["n"] for n in placed) or any(n["continued"] for n in placed):
            fail(f"page {page}, {side} gutter: notes out of order")
        for a, b in zip(placed, placed[1:]):
            if a["top"] + a["sizes"][a["size"]]["h"] > b["top"] + 1e-6:
                fail(f"page {page}, {side} gutter: notes {a['n']} and {b['n']} overlap")
        if any(n["top"] is None and not n["continued"] for n in group) or not all(n["size"] == 1 for n in group):
            fail(f"page {page}, {side} gutter: crowded notes not set smaller and continued")
    if plan["pages"] <= plan["paper"]:
        fail("crowded notes did not continue on pages after the paper")
    ok("the review copy's gutters keep notes in order and apart, set crowded ones smaller, then continue them")


def matching_checks():
    """The review copy's matching of the probe's records to notes (review_anchors.match_records): two authors'
    notes with the same text, on one line, each get their own record; a protected marker (no note, but
    recorded as its macro typesets it) whose text holds a note's, in another file or below the note in
    its own, gives that note no record, while a note whose typeset text no record has (an unusual macro)
    still gets the record that holds its text."""
    from latex_workbench import review_anchors
    templates = {"eb": r"{\color{Emerald}[\textbf{EB:} #1]}", "ab": r"{\color{Blue}[\textbf{AB:} #1]}"}
    notes = [{"id": i, "macro": macro, "file": "a.tex", "line": 5, "last": 5, "body": "Check this",
              "typeset": review_anchors.squeeze(templates[macro].replace("#1", "Check this"))} for i, macro in ((1, "eb"), (2, "ab"))]
    records = [("pos", "a.tex", 5, 1, 100.0, 200.0, r"{\color {Emerald}[\textbf {EB:} Check this]}"),
               ("pos", "a.tex", 5, 1, 300.0, 200.0, r"{\color {Blue}[\textbf {AB:} Check this]}")]
    matched = {k: [r[4] for r in v] for k, v in review_anchors.match_records(notes, records).items()}
    if matched != {1: [100.0], 2: [300.0]}:
        fail(f"two authors' notes with the same text got each other's records: {matched}")
    note = {"id": 3, "macro": "eb", "file": "b.tex", "line": 43, "last": 44, "body": "as written",
            "typeset": review_anchors.squeeze(templates["eb"].replace("#1", "as written"))}
    own = ("pos", "b.tex", 44, 8, 415.0, 207.0, r"{\color {Emerald}[\textbf {EB:} as written]}")
    for where in ("a.tex", "b.tex"):  # (the marker's record comes first, as its page does)
        marker = ("pos", where, 213, 5, 170.0, 222.0, r"{\color {Orange}{[\textbf {AB:} as written]}}")
        matched = {k: [r[3] for r in v] for k, v in review_anchors.match_records([note], [marker, own]).items()}
        if matched != {3: [8]}:
            fail(f"a protected marker in {where} (page 5) and a note with its text in b.tex (page 8): the note got pages {matched}")
    odd = {**note, "typeset": "[EB:aswritten]"}  # (as review_notes would make it of a macro it reads otherwise than TeX)
    if review_anchors.match_records([odd], [own]) != {3: [own]}:
        fail("a note whose typeset text no record has lost the record that holds its text")
    ok("the review copy tells apart two authors' notes with the same text, and gives no note a protected marker's record")


def tool_timeout_checks():
    """A tool run in a process group of its own (latex_workbench.tools.run_tool with group: a shell running tools in
    turn, as the batched SyncTeX lookups do) is stopped whole past its timeout, rather than the shell alone,
    whose child would hold the output (and the slot) until it ended."""
    from latex_workbench import tools
    began = time.monotonic()
    code, _ = tools.run_tool(["sh", "-c", "for n in 1 2; do sleep 20; done"], tempfile.gettempdir(), timeout=1, kind="check",
                             capture=1000, group=True)
    if code is not None or time.monotonic() - began > 5:
        fail(f"a shell's tool run past its timeout: exit {code} after {time.monotonic() - began:.1f} s (not stopped whole)")
    ok("a tool run in a process group of its own is stopped whole past its timeout")


def runner_checks():
    """The bounded runner that the tools, git and the agent hook share (latex_workbench.tools.run_bounded): what it keeps of
    stdout (the first bytes, and whether there was more), stopped there or not; stdin fed and stderr's end kept; past its
    timeout, None; with a process group of its own, nothing left running once it exits. Git through it (git.run_git):
    paths literal unless asked, a reading command without optional locks, file names as they are, and git's user.name
    (git_user); the first error of a TeX log (latex.first_error)."""
    from latex_workbench import latex, tools
    from latex_workbench.git import git_capped, git_user, run_git
    ran = tools.run_bounded([sys.executable, "-c", "import sys; sys.stdout.write('x' * 300000)"], 20, limit=1000)
    if (ran.code, len(ran.out), ran.more, ran.open) != (0, 1000, True, False):
        fail(f"a run past its limit, read to its end: {ran.code} {len(ran.out)} {ran.more} {ran.open}")
    began = time.monotonic()
    ran = tools.run_bounded([sys.executable, "-c", "import sys\nwhile True: sys.stdout.write('y' * 4096)"], 20, limit=5000,
                            stop_at_limit=True)
    if ran.code in (0, None) or ran.out != b"y" * 5000 or not ran.more or time.monotonic() - began > 5:
        fail(f"a run stopped at its limit: {ran.code} {len(ran.out)} {ran.more} after {time.monotonic() - began:.1f} s")
    ran = tools.run_bounded([sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read()[::-1]); sys.stderr.write('e' * 9000 + 'end')"],
                            20, data=b"abc" * 30000, limit=1 << 20, err_kept=100)
    if ran.code != 0 or ran.out != b"cba" * 30000 or ran.err != b"e" * 97 + b"end":
        fail(f"a run fed its stdin, its stderr's end kept: {ran.code} {len(ran.out)} {ran.err[-10:]!r}")
    began = time.monotonic()
    if tools.run_bounded(["sleep", "30"], 0.5).code is not None or time.monotonic() - began > 5:
        fail("a run past its timeout is not None, or not stopped")
    ran = tools.run_bounded(["sh", "-c", "sleep 60 >/dev/null & echo $!"], 20, limit=100, group=True)
    child = int(ran.out or b"0")

    def gone():
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True
        try:  # (a zombie its new parent has not reaped yet is gone too)
            with open(f"/proc/{child}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] == "Z"
        except OSError:
            return False
    wait_for("what a run in a group of its own left to be gone", gone, timeout=5)
    with tempfile.TemporaryDirectory(prefix="latex-workbench-git-check-") as root:
        git(root, "init", "-q")
        git(root, "config", "user.name", "Owner Example")
        put(os.path.join(root, "a.tex"), "a\n")
        put(os.path.join(root, "é.tex"), "e\n")
        git(root, "add", ".")
        listed = lambda *args, **kw: sorted(filter(None, run_git(root, ["ls-files", "-z", "--", *args], **kw).text.split("\0")))
        if listed("*.tex") or listed(":(glob)*.tex", literal=False) != ["a.tex", "é.tex"]:
            fail(f"git's paths: literal {listed('*.tex')}, with magic {listed(':(glob)*.tex', literal=False)}")
        env = lambda write: run_git(root, ["-c", "alias.e=!env", "e"], write=write).text
        if "GIT_OPTIONAL_LOCKS=0" not in env(False) or "GIT_OPTIONAL_LOCKS" in env(True):
            fail("git that only reads takes optional locks, or git that writes doesn't")
        if git_user(root) != "Owner Example":
            fail(f"git's user.name: {git_user(root)!r}")
        if git_capped(root, ["cat-file", "-p", "HEAD:nothing"], 100)[0] in (0, None):
            fail("a git command that fails succeeds")
    log = "This is pdfTeX\n(./main.tex\nLaTeX Warning: x\n./sec.tex:12: Undefined control sequence.\n! Emergency stop.\n"
    if latex.first_error(log) != "./sec.tex:12: Undefined control sequence." or latex.first_error("! Missing $.\nx") != "! Missing $.":
        fail(f"a TeX log's first error: {latex.first_error(log)!r}")
    ok("the bounded runner keeps a run's first bytes (stopping it there when asked), feeds its stdin, keeps its stderr's"
       " end, gives None past its timeout, and leaves nothing of a group running; git through it takes paths literally"
       " unless asked, reads without optional locks, and names files as they are; a TeX log's first error")


def old_names_checks():
    """latex-workbench's settings are read by their names only (LATEX_WORKBENCH_*), never by those before 0.5.0
    (LATEX_LIVE_*): in config, latex_report.py and standby.py, and as on/off settings; a preview refuses to start while
    one is set, naming it (rather than run without it). The state folder is LATEX_WORKBENCH_STATE, else ~/.config/latex-workbench: never ~/.config/latex-live (the
    one before 0.5.0), even when only that one is there, nor LATEX_LIVE_STATE."""
    from latex_workbench import config, standby
    from latex_workbench import latex_report
    for env, want in (({"LATEX_WORKBENCH_CHECK_X": "new"}, "new"), ({"LATEX_LIVE_CHECK_X": "old"}, "unset"),
                      ({"LATEX_WORKBENCH_CHECK_X": "", "LATEX_LIVE_CHECK_X": "old"}, ""), ({}, "unset")):
        got = [config.setting("LATEX_WORKBENCH_CHECK_X", "unset", env=env), latex_report.setting("LATEX_WORKBENCH_CHECK_X", "unset", env=env),
               standby.setting("LATEX_WORKBENCH_CHECK_X", "unset", env=env)]
        if got != [want] * 3:
            fail(f"a setting given as {env}: {got} (config, latex_report.py, standby.py), not {want!r}")
    clean = {k: v for k, v in os.environ.items() if "CHECK_FLAG" not in k}
    with patched(os, environ={**clean, "LATEX_LIVE_CHECK_FLAG": "1"}), contextlib.redirect_stderr(io.StringIO()) as err:
        got = config.flag("LATEX_WORKBENCH_CHECK_FLAG", False)
    if got or err.getvalue():
        fail(f"an on/off setting given only as LATEX_LIVE_CHECK_FLAG=1: {got}, {err.getvalue()!r}")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-state-") as tmp:
        new, old = os.path.join(tmp, "latex-workbench"), os.path.join(tmp, "latex-live")
        home = {"XDG_CONFIG_HOME": tmp}
        put(os.path.join(old, "token"), "o" * 22)
        got = [(what, config.state_folder({**home, **env}), want) for what, env, want in (
            ("only latex-live there", {}, new), ("LATEX_LIVE_STATE", {"LATEX_LIVE_STATE": os.path.join(tmp, "x")}, new),
            ("LATEX_WORKBENCH_STATE", {"LATEX_LIVE_STATE": "/a", "LATEX_WORKBENCH_STATE": os.path.join(tmp, "y")}, os.path.join(tmp, "y")))]
        wrong = [(what, folder) for what, folder, want in got if folder != want]
        if wrong:
            fail(f"the state folder chosen: {wrong}")
        probe = "import sys; sys.path.insert(0, '.'); from latex_workbench import auth, config; auth.load_token(); print(config.STATE)"
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("LATEX_WORKBENCH_", "LATEX_LIVE_"))}
        out = subprocess.run([sys.executable, "-c", probe], env={**clean, **home}, cwd=HERE, capture_output=True, text=True)
        token = (read_text(os.path.join(new, "token")) if os.path.isfile(os.path.join(new, "token")) else "").strip()
        if out.stdout.strip() != new or not token or token == "o" * 22 or read_text(os.path.join(old, "token")) != "o" * 22:
            fail(f"a preview where only latex-live's state folder is there used {out.stdout.strip()!r} {out.stderr[-300:]}, or"
                 " took its token, or changed it")
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("LATEX_WORKBENCH_", "LATEX_LIVE_"))}
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        refused = subprocess.run([sys.executable, os.path.join(PACKAGE, "live.py"), "--no-open", "--no-build"], cwd=tmp,
                                 capture_output=True, text=True, timeout=60,
                                 env={**clean, "XDG_CONFIG_HOME": tmp, "LATEX_LIVE_USERS": "/x/users.json", "LATEX_LIVE_HOST": "y"})
        if refused.returncode == 0 or "LATEX_LIVE_HOST, LATEX_LIVE_USERS" not in refused.stderr \
                or "LATEX_WORKBENCH_HOST" not in refused.stderr or os.listdir(tmp):
            fail(f"a preview given LATEX_LIVE_* settings doesn't refuse to start, naming them: {refused.returncode}"
                 f" {refused.stderr[-300:]!r} (and leaving {os.listdir(tmp)})")
    ok("settings are read by their names only (LATEX_WORKBENCH_*), never as LATEX_LIVE_* (their names before 0.5.0), with"
       " which a preview refuses to start, naming them; the state folder is LATEX_WORKBENCH_STATE, else ~/.config/latex-workbench, never"
       " ~/.config/latex-live (nor its token), even when only that one is there")


def settings_checks():
    """The on/off settings (config.flag): 1 on, 0 off, unset the default, anything else the default (or what it gives
    for an invalid value) with a warning; the build's environment drops a LATEX_WORKBENCH_EXEC that live.py inherited, so
    that --host-tex runs the host's TeX (main.build_env)."""
    from latex_workbench import config, main
    cases = (("1", True, True), ("0", True, False), ("", False, False), (" 1 ", False, True), ("yes", True, True),
             ("true", False, False))
    for value, default, want in cases:
        with patched(os, environ={**os.environ, "LATEX_WORKBENCH_CHECK_FLAG": value}), contextlib.redirect_stderr(io.StringIO()) as err:
            got = config.flag("LATEX_WORKBENCH_CHECK_FLAG", default)
        if got is not want or bool(err.getvalue()) is not (value.strip() not in ("", "0", "1")):
            fail(f"LATEX_WORKBENCH_CHECK_FLAG={value!r} (default {default}): {got}, warning {err.getvalue()!r}")
    with patched(os, environ={**os.environ, "LATEX_WORKBENCH_CHECK_FLAG": "on"}), contextlib.redirect_stderr(io.StringIO()):
        if config.flag("LATEX_WORKBENCH_CHECK_FLAG", True, invalid=False) is not False:
            fail("an invalid value of a setting that is off when invalid (LATEX_WORKBENCH_LOOKUPS) is on")
    with patched(os, environ={**os.environ, "LATEX_WORKBENCH_EXEC": "/elsewhere/tex-exec image /paper"}):
        env = main.build_env()
        if "LATEX_WORKBENCH_EXEC" in env or "LATEX_WORKBENCH_EXEC" in os.environ or env.get("LATEX_WORKBENCH_HOME") != config.HERE:
            fail(f"the build's environment keeps an inherited LATEX_WORKBENCH_EXEC: {env.get('LATEX_WORKBENCH_EXEC')}")
    old_names_checks()
    from latex_workbench import standby
    if "check.py" not in standby.command_line(os.getpid()) and "checks" not in standby.command_line(os.getpid()):
        fail(f"a process's command line (standby.command_line): {standby.command_line(os.getpid())!r}")
    probe = "import sys; sys.path.insert(0, '.'); from latex_workbench import config; print(config.TEXLIVE_IMAGE, config.IMAGE_MISSING)"
    env = {k: v for k, v in os.environ.items() if not k.startswith("LATEX_WORKBENCH_")}
    images = [subprocess.run([sys.executable, "-c", probe], env={**env, **extra}, cwd=HERE, capture_output=True,
                             text=True).stdout.split(" ", 1) for extra in ({}, {"LATEX_WORKBENCH_IMAGE": " localhost/small:1 "})]
    if [image for image, _ in images] != ["docker.io/minidocks/texlive:2024-full", "localhost/small:1"] \
            or any(f"podman pull {image}" not in missing for image, missing in images):
        fail(f"LATEX_WORKBENCH_IMAGE (unset, set) gives the images {images}")
    labels = []
    for image in (config.DEFAULT_IMAGE, "localhost/small:1"):
        with patched(config, TEXLIVE_IMAGE=image):
            labels.append(main.image_label())
    if labels != ["TeX Live 2024", "the image localhost/small:1"]:
        fail(f"the startup line names the default image and another one {labels}")
    ok("an on/off setting is 1 or 0 (unset: its default; else its default, with a warning), and the build's environment"
       " drops an inherited LATEX_WORKBENCH_EXEC; a process's command line read one way; LATEX_WORKBENCH_IMAGE chooses the TeX image,"
       " which the startup line names")


def handler_routes():
    """The requests that handler.Handler answers, as {(method, path)}: the GET routes that its get() compares the path
    with (path == "/x", path in ("/x", ...), path.startswith(READ_PATHS)), and the actions (handler.POSTS)."""
    import ast
    import inspect
    import textwrap
    from latex_workbench import handler, roles
    routes = {("POST", path) for path in handler.POSTS}
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(handler.Handler.get)))):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "path":
            for op, right in zip(node.ops, node.comparators):
                if isinstance(op, ast.Eq) and isinstance(right, ast.Constant):
                    routes.add(("GET", right.value))
                elif isinstance(op, ast.In) and isinstance(right, (ast.Tuple, ast.Set, ast.List)):
                    routes.update(("GET", e.value) for e in right.elts if isinstance(e, ast.Constant))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "startswith"
              and isinstance(node.func.value, ast.Name) and node.func.value.id == "path" and node.args):
            arg = node.args[0]
            if isinstance(arg, ast.Name) and arg.id == "READ_PATHS":
                routes.update(("GET", prefix) for prefix in roles.READ_PATHS)
            elif isinstance(arg, ast.Constant):
                routes.add(("GET", arg.value))
            elif isinstance(arg, ast.Tuple):
                routes.update(("GET", e.value) for e in arg.elts if isinstance(e, ast.Constant))
    return routes


def role_cases_missing(routes, text, elsewhere):
    """The routes (method, path) that the shared-mode checks' text has no request for: a request path literal (a prefix
    of READ_PATHS followed by a PDF's name), POST when the method sits next to it ("POST", "/x" or "/x", "POST", or a
    method variable after it, as in a loop over methods), else GET; or a route that elsewhere names another module for, in which it must appear."""
    def has_case(method, path, text):
        literal = r"""f?["']%s(?:["'?]|[\w.-]*\.pdf["'?])""" % re.escape(path)
        for m in re.finditer(literal, text):
            is_post = bool(re.search(r"""["']POST["'],\s*$""", text[max(0, m.start() - 12):m.start()])
                           or re.compile(r"""[^\n)]*?["'],\s*(?:["']POST["']|method\b)""").match(text, m.end() - 1))
            if is_post == (method == "POST"):
                return True
        return False

    return [(method, path) for method, path in sorted(routes)
            if not has_case(method, path, read_text(os.path.join(HERE, "checks", f"{elsewhere[(method, path)]}.py"))
                            if (method, path) in elsewhere else text)]


def guard_checks():
    """Guards that keep the checks and the docs complete: every route of the handler (every GET it answers, every
    action in handler.POSTS) has a role case in checks/shared_access.py (or in the module its ROLE_CASES_ELSEWHERE
    names), and CAPS (helpers) is every capability that GET me reports."""
    import ast
    from latex_workbench import handler
    from .helpers import CAPS
    routes = handler_routes()
    if len([r for r in routes if r[0] == "GET"]) < 20 or len(routes) < 40:
        fail(f"the routes found in handler.py look too few ({len(routes)}): has handler_routes lost track of them?")
    text = read_text(os.path.join(HERE, "checks", "shared_access.py"))  # (read, not imported: it is above this module)
    elsewhere = ast.literal_eval(re.search(r"^ROLE_CASES_ELSEWHERE = (\{.*\})$", text, re.M).group(1))  # {(method, path): module}
    missing = role_cases_missing(routes, text, elsewhere)
    if missing:
        fail(f"routes without a role case in checks/shared_access.py (add one per role that may and may not ask): {missing}")
    planted = {("GET", "/no-such-route"), ("POST", "/me"), ("GET", "/rebuild")}
    if role_cases_missing(planted, text, {}) != sorted(planted):
        fail("the role-case guard doesn't notice a route without a role case (or takes a GET's case for a POST's, or a"
             " POST's for a GET's)")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-caps-") as root:
        owner = {"id": "owner", "name": "", "macro": "", "role": "owner", "via": "token"}
        can = handler.me(fake_server(root, git_name="Owner"), owner)["can"]
    if set(can) != set(CAPS) or len(CAPS) != len(set(CAPS)):
        fail(f"CAPS in checks/helpers.py is not what GET me reports: missing {sorted(set(can) - set(CAPS))}, extra"
             f" {sorted(set(CAPS) - set(can))}")
    ok(f"every route of the handler ({len(routes)}) has a role case in the shared-mode checks, and CAPS is every"
       f" capability GET me reports ({len(CAPS)})")


def open_request_checks():
    """POST /open's body (navigation.open_source): a file and a line (a number or ASCII digits), maybe a column; anything
    else is 400 before anything opens, and a file outside the paper 404."""
    from latex_workbench import navigation
    with tempfile.TemporaryDirectory(prefix="latex-workbench-open-") as root:
        put(os.path.join(root, "main.tex"), "x\n")
        for req in ({}, {"file": "main.tex"}, {"file": ["main.tex"], "line": 1}, {"file": "main.tex", "line": True},
                    {"file": "main.tex", "line": "\u00b2"}, {"file": "main.tex", "line": 1.5}, {"file": "main.tex", "line": 1, "column": "x"},
                    {"file": "main\0.tex", "line": 1}):
            if navigation.open_source(root, req)[0] != 400:
                fail(f"POST /open with {req}: {navigation.open_source(root, req)}")
        if navigation.open_source(root, {"file": "../main.tex", "line": "2"})[0] != 404:
            fail("POST /open of a file outside the paper is not 404")
    ok("POST /open takes a file and a line (a number or digits), and refuses anything else before opening anything")


def standby_snapshot_checks():
    """The warm standby notices a name that appears in a folder the paper links to (latex_workbench/standby.snapshot and
    new_name, which look at the working directory: run in a process of their own), as TeX would find it
    (\\IfFileExists of a file that was missing), ignores latex-workbench's own sibling artifacts in build/ (by their exact
    names) while still noticing other files there, one named like them too, and retires an idle standby past IDLE_AGE
    instead of replacing it forever."""
    tmp = tempfile.mkdtemp(prefix="latex-workbench-check-")
    try:
        os.makedirs(os.path.join(tmp, "paper", "build"))
        os.makedirs(os.path.join(tmp, "assets"))
        os.symlink(os.path.join(tmp, "assets"), os.path.join(tmp, "paper", "assets"))
        os.symlink(".", os.path.join(tmp, "paper", "loop"))
        script = ("import os, sys, time\n"
                  f"sys.path.insert(0, {HERE!r})\n"
                  "from latex_workbench import standby\n"
                  "snap = standby.snapshot('build', 'main-live')\n"
                  "before = None if snap is None else standby.new_name(snap, 'build', 'main-live', 'build')\n"
                  "time.sleep(0.01)\n"
                  "for d in ('clean', 'clean-early', 'shown', 'export'):\n"
                  "    os.makedirs(os.path.join('build', d), exist_ok=True)\n"
                  "for f in ('main-clean.pdf', 'main-export.pdf', 'main-review.pdf', 'main-head-clean.pdf', 'latex-workbench-doc'):\n"
                  "    open(os.path.join('build', f), 'w').close()\n"
                  "own_live = standby.new_name(snap, 'build', 'main-live', 'build')\n"
                  "open(os.path.join('build', 'figure.pdf'), 'w').close()\n"
                  "extra_pdf = standby.new_name(snap, 'build', 'main-live', 'build')\n"
                  "os.remove(os.path.join('build', 'figure.pdf'))\n"
                  "open(os.path.join('build', 'main-figure-clean.pdf'), 'w').close()\n"
                  "look_alike = standby.new_name(snap, 'build', 'main-live', 'build')\n"
                  "os.remove(os.path.join('build', 'main-figure-clean.pdf'))\n"
                  "open(os.path.join('..', 'assets', 'optional.tex'), 'w').close()\n"
                  "linked = standby.new_name(snap, 'build', 'main-live', 'build')\n"
                  "clean = standby.snapshot('build', 'main-clean', os.path.join('build', 'clean'))\n"
                  "time.sleep(0.01)\n"
                  "for f in ('pdflatex4242.fls', 'main-live.building', 'main-live.status.json'):\n"
                  "    open(os.path.join('build', f), 'w').close()\n"
                  "open(os.path.join('build', 'clean', 'pid'), 'w').close()\n"
                  "transient = standby.new_name(clean, os.path.join('build', 'clean'), 'main-clean', 'build')\n"
                  "open(os.path.join('build', 'generated.tex'), 'w').close()\n"
                  "gen = standby.new_name(clean, os.path.join('build', 'clean'), 'main-clean', 'build')\n"
                  "print(snap is not None, before, own_live, extra_pdf, look_alike, linked, transient, gen)\n")
        r = subprocess.run([sys.executable, "-c", script], cwd=os.path.join(tmp, "paper"), capture_output=True, text=True, timeout=60)
        want = ["True", "None", "None", os.path.join("build", "figure.pdf"), os.path.join("build", "main-figure-clean.pdf"),
                os.path.join("assets", "optional.tex"), "None", os.path.join("build", "generated.tex")]
        if r.stdout.split() != want:
            fail(f"standby snapshot mismatch: {r.stdout}{r.stderr}")
        # Idle ceiling: a standby past MAX_AGE is replaced while active, and retired once idle past IDLE_AGE.
        from latex_workbench import standby
        cwd = os.getcwd()
        os.chdir(os.path.join(tmp, "paper"))
        try:
            for name, active_offset, expect_replace in (("active", -10, True), ("idle", -(standby.IDLE_AGE + 10), False)):
                folder = os.path.join("build", "standby", f"main-live-{name}")
                os.makedirs(os.path.join(folder, "out"), exist_ok=True)
                now = time.time()
                standby.write_json(os.path.join(folder, "standby.json"), {
                    "key": "k", "job": "main-live", "root": "main.tex", "line": 2, "build": "build", "out": "build",
                    "argv": [sys.executable, "-c", "import time; time.sleep(30)"], "env": {}, "pass": [],
                    "owner": os.getpid(), "owner_start": standby.process_start(os.getpid()),
                    "created": now - 700, "active": now + active_offset, "host": True})
                replaced = []
                with patched(standby, MAX_AGE=0, replace_standby=lambda info: replaced.append(info["active"])):
                    standby.keep(folder)
                if bool(replaced) != expect_replace:
                    fail(f"idle standby ({name}) replace_standby={replaced}, expected {expect_replace}")
        finally:
            os.chdir(cwd)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok("the warm standby notices files added in linked folders and build/ (ignoring latex-workbench's own sibling artifacts,"
       " by their exact names), and retires idle standbys past IDLE_AGE")


def source_swap_checks():
    """The browser editor and the notes read and write a source only as the file that was checked (sources.open_source,
    write_source): when a folder on its path or the file itself becomes a symbolic link after the check (to a file
    outside the paper, or to /dev/zero), a read or a save follows no link, writes nothing outside the paper and leaves
    no temporary file, and the editor answers 404 for the read and 409 for the save; a file that is just as it was
    reads and saves as before, keeping its mode."""
    from latex_workbench import editor, sources
    tmp = tempfile.mkdtemp(prefix="latex-workbench-check-")
    try:
        root, outside = os.path.join(tmp, "paper"), os.path.join(tmp, "outside")
        put(os.path.join(root, "main.tex"), "\\documentclass{article}\\begin{document}\\input{sub/ch}\\end{document}\n")
        put(os.path.join(root, "sub", "ch.tex"), "chapter\n")
        put(os.path.join(outside, "ch.tex"), "secret\n")
        os.chmod(os.path.join(root, "sub", "ch.tex"), 0o640)
        real = sources.editable_real(root, os.path.join("sub", "ch.tex"))
        server = fake_server(root, git_name="Owner")
        listed = {"main.tex": sources.editable_real(root, "main.tex"), os.path.join("sub", "ch.tex"): real}
        with patched(editor, editable_files=lambda server, fresh=True: listed):  # (as checked before the swap)
            status, body = editor.file_request(server, {"path": [os.path.join("sub", "ch.tex")]})
            if status != 200 or body.get("text") != "chapter\n":
                fail(f"the editor no longer reads a source: {status} {body}")
            status, saved_body = editor.save_request(server, {"path": os.path.join("sub", "ch.tex"), "base": body["version"],
                                                              "text": "chapter, saved\n"}, {"id": "owner", "name": None, "role": "owner"})
            if (status != 200 or sources.read_source(real) != "chapter, saved\n"
                    or os.stat(real).st_mode & 0o777 != 0o640):
                fail(f"the editor no longer saves a source as before (keeping its mode): {status} {saved_body}")
            os.rename(os.path.join(root, "sub"), os.path.join(root, "sub.was"))
            os.symlink(outside, os.path.join(root, "sub"))  # (a folder on the checked path, now a link out of the paper)
            read = editor.file_request(server, {"path": [os.path.join("sub", "ch.tex")]})
            save = editor.save_request(server, {"path": os.path.join("sub", "ch.tex"), "base": None, "text": "pwned\n",
                                                "force": True}, {"id": "owner", "name": None, "role": "owner"})
            try:
                sources.write_source(real, "secret\n", "pwned\n")
                wrote_through = True
            except sources.SourceChanged:
                wrote_through = False
            os.remove(os.path.join(root, "sub"))
            os.rename(os.path.join(root, "sub.was"), os.path.join(root, "sub"))
            os.remove(real)
            os.symlink("/dev/zero", real)  # (the file itself, now a link to something endless)
            try:
                sources.read_source(real)
                endless = True
            except sources.SourceChanged:
                endless = False
            final = editor.file_request(server, {"path": [os.path.join("sub", "ch.tex")]})
        with open(os.path.join(outside, "ch.tex")) as f:
            if f.read() != "secret\n" or wrote_through or os.listdir(outside) != ["ch.tex"]:
                fail("a save followed a folder swapped for a link out of the paper after the check")
        if read[0] != 404 or "secret" in str(read[1]) or save[0] != 409 or final[0] != 404 or endless:
            fail(f"after a swap for a link, the editor's read says {read}, its save {save}, and a read of a link to"
                 f" /dev/zero {final}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok("the editor and the notes read and write a source only as the file that was checked: a folder or the file swapped"
       " for a link since is never followed")


def forward_cache_checks():
    """Forward search (navigation.forward_request) makes a lookup once per build, but one that found nothing (it may
    have failed for now: a busy slot, the TeX Live image missing) is made again a few seconds later rather than kept
    for the build; requests for it meanwhile share it."""
    from latex_workbench import navigation
    calls, answers = [], [None, None]

    def target(*args):
        calls.append(args)
        return answers.pop(0) if answers else ("main.pdf", {"page": 1, "x": 0, "y": 0, "w": 1, "h": 1})
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(navigation, forward_target=target,
                                                                                  synctex_unavailable=lambda: None):
        root = os.path.join(tmp, "paper")
        put(os.path.join(root, "main.tex"), "text\n")
        server = fake_server(root)
        query = {"file": ["main.tex"], "line": ["1"]}
        first, again = navigation.forward_request(server, query), navigation.forward_request(server, query)
        for entry in server.results.entries.values():  # (as if the few seconds had passed)
            entry["expires"] = 0
        later = navigation.forward_request(server, query)
        for entry in server.results.entries.values():
            entry["expires"] = 0
        found = navigation.forward_request(server, query)
        if any("expires" in entry for entry in server.results.entries.values()):  # (a lookup that found the line is kept for the build)
            fail("forward search keeps what it found for only a few seconds")
        cached = navigation.forward_request(server, query)
    if first[0] != 404 or again[0] != 404 or later[0] != 404 or found[0] != 200 or cached[0] != 200 or len(calls) != 3:
        fail(f"forward search's misses are kept for the build, or not shared for a moment: {first[0]}, {again[0]}, {later[0]},"
             f" {found[0]}, {cached[0]} after {len(calls)} lookups")
    ok("forward search looks a line up again a few seconds after it found nothing, and keeps what it finds for the build")


def link_checks():
    """static's link of the viewer's modules (link_modules, with Node) finds what would blank the viewer, each in the
    module that has it: a name imported that its module doesn't export, a module that doesn't parse, an import of no
    file, a bare name the import map doesn't map, a name re-exported that its module doesn't export; and it follows the
    import map's names (also a folder's, name/), links a cycle across folders, and runs nothing (a module that throws)."""
    node = shutil.which("node")
    if not node:
        return print("skip: no node, so the check of the viewer's modules' link is not checked itself", flush=True)
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as root:
        for name, text in {"lib/a.js": "export const a = 1;\n", "lib/deep/b.js": "export const b = 2;\n",
                           "good.js": 'import { a } from "lib-a";\nimport { b } from "lib/deep/b.js";\nexport const c = a + b;\n',
                           "missing.js": 'import { c } from "./good.js";\nimport { d } from "./lib/a.js";\n',
                           "user.js": 'import "./missing.js";\n', "broken.js": "export const e = ;\n",
                           "nofile.js": 'import "./gone.js";\n', "unmapped.js": 'import "elsewhere";\n',
                           "lib/cycle.js": 'import { a } from "./a.js";\nimport { other } from "../other/cycle.js";\nexport const lib = a;\n',
                           "other/cycle.js": 'import { lib } from "../lib/cycle.js";\nimport { b } from "./b.js";\nexport const other = b;\n',
                           "other/b.js": 'export * from "../lib/deep/b.js";\nthrow new Error("run");\n',
                           "reexport.js": 'export { b, nope } from "./lib/deep/b.js";\n'}.items():
            put(os.path.join(root, name), text)
        found = link_modules(node, root, {"lib-a": "./lib/a.js?v=1", "lib/": "./lib/"},
                             ["good.js", "user.js", "missing.js", "broken.js", "nofile.js", "unmapped.js", "other/cycle.js", "reexport.js"])
    want = ["missing.js: The requested module './lib/a.js' does not provide an export named 'd'", "broken.js does not parse",
            "gone.js is not a file here", "unmapped.js imports elsewhere, which the import map does not map",
            "reexport.js: The requested module './lib/deep/b.js' does not provide an export named 'nope'"]
    if found["modules"] != 11 or len(found["problems"]) != len(want) or not all(
            any(p.startswith(w) for p in found["problems"]) for w in want):
        fail(f"the link of ES modules (link_modules) found {found}, not each of {want} once")
    ok("the check of the viewer's modules' link finds a missing export (also re-exported), a syntax error, a missing file"
       " and an unmapped name, each once, in the module that has it; it links a cycle, and runs nothing")


def forward_script_checks():
    """forward.py (the editor's "show line in PDF") says why when SyncTeX can't run (no synctex, and no podman to run
    it in), rather than that the line is in no build."""
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as root:
        put(os.path.join(root, "main.tex"), "text\n")
        put_bytes(os.path.join(root, "build", "main-live.synctex.gz"), gzip.compress(b""))  # (a build to find the paper by)
        r = subprocess.run([sys.executable, os.path.join(PACKAGE, "live.py"), "forward", "main.tex", "1"], cwd=root, capture_output=True,
                           text=True, timeout=60, env={"PATH": os.path.join(root, "nothing"), "HOME": root})
    if r.returncode != 1 or "no synctex" not in r.stderr:
        fail(f"forward.py without synctex or podman: exit {r.returncode}, {r.stderr.strip()!r} (not why SyncTeX can't run)")
    ok("forward.py says why SyncTeX can't run, rather than that the line is in no build")


# Lines of a source file, and double-clicked words in them as the viewer sends them, with the column each lands on
# (None: not there, or its places can't be told apart).
WORD_LINES = ["Quokka caf\\'e alpha beta alpha gamma \\cite[p.~2]{alpha} delta % alpha in a comment",
              "na\\\"{\\i}ve {\\em hy\\-phen} x\U0001d465 omega omega omega"]
WORD_CASES = [((1, {"word": "Café"}), 7), ((1, {"word": "alpha", "before": "beta", "after": "gamma"}), 25),
              ((1, {"word": "alpha", "after": "beta"}), 14), ((1, {"word": "alpha", "occurrence": "1", "count": "2"}), 25),
              ((1, {"word": "alpha", "occurrence": "1", "count": "3"}), None), ((1, {"word": "delta"}), 56),
              ((2, {"word": "NAÏVE"}), 0), ((2, {"word": "hyphen"}), 16), ((2, {"word": "omega", "before": "omega",
              "after": "omega"}), 36), ((1, {"word": "zebra"}), None), ((3, {"word": "alpha"}), None)]


def word_column_checks():
    """Inverse search finds the double-clicked word in its source line (navigation.word_column): by its neighbours, by
    its place among the line's same words when the PDF's line holds as many, through accents and markup, and not in a
    citation's key or a comment; a column in UTF-16 units (after a character outside the BMP)."""
    from latex_workbench import navigation
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        put(os.path.join(tmp, "main.tex"), "\n".join(WORD_LINES) + "\n")
        got = [navigation.word_column(os.path.join(tmp, "main.tex"), line, navigation.clicked_word({k: [v] for k, v in q.items()}))
               for (line, q), _ in WORD_CASES]
    wrong = [(case, column) for (case, want), column in zip(WORD_CASES, got) if column != want]
    if wrong:
        fail(f"inverse search puts the double-clicked word at the wrong column: {wrong}")
    ok("inverse search finds the double-clicked word in its line, by its neighbours or its place, through accents and markup")


def shown_synctex_checks():
    """Each publish keeps a copy of the pass's SyncTeX file in build/shown/ (latex_report.keep_synctex), which the
    lookups read once a failed pass has removed the build's own (files.shown_synctex); the copy is made only from a
    regular file (a FIFO doesn't hold it up) and never through a link planted in build/shown/."""
    from latex_workbench import latex_report
    from latex_workbench import files
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(latex_report, BUILD=os.path.join(tmp, "build")):
        build = latex_report.BUILD
        own, kept, outside = (os.path.join(build, "main-live.synctex.gz"), os.path.join(build, "shown", "main-live.synctex.gz"),
                              os.path.join(tmp, "outside"))
        put_bytes(own, b"first pass")
        latex_report.keep_synctex(own)
        if read_bytes(kept) != b"first pass":
            fail(f"keep_synctex did not copy the SyncTeX file to build/shown/: {os.listdir(build)}")
        os.remove(own)  # (as a failed pass does)
        if files.shown_synctex(tmp, "main.pdf") != kept:
            fail(f"after a failed pass, the lookups read {files.shown_synctex(tmp, 'main.pdf')}, not the copy kept")
        put_bytes(outside, b"not the server's to write")
        os.symlink(outside, os.path.join(build, "shown", ".main-live.synctex.gz.tmp"))
        put_bytes(own, b"second pass")
        latex_report.keep_synctex(own)
        if read_bytes(outside) != b"not the server's to write" or read_bytes(kept) != b"second pass":
            fail("keep_synctex wrote through a link in build/shown/, or kept no copy beside it")
        os.mkfifo(os.path.join(build, "fifo-live.synctex.gz"))
        copier = threading.Thread(target=latex_report.keep_synctex, args=(os.path.join(build, "fifo-live.synctex.gz"),),
                                  daemon=True)
        copier.start()
        copier.join(5)
        if copier.is_alive() or os.path.exists(os.path.join(build, "shown", "fifo-live.synctex.gz")):
            fail("keep_synctex waits on a FIFO, or copies from it")
    ok("a publish keeps a copy of its SyncTeX file, which the lookups read after a failed pass; only from a regular file,"
       " never through a link")


# A SyncTeX file of one page, as pdfTeX writes it for \includegraphics[width=0.3\linewidth] of a 320x240 bp figure
# (line 14) and the same with trim and clip of a 220x140 bp one (line 15): each graphic is a box at its scaled size
# around an \rlap (a box with no width) around one at its original size, and the clipped one draws a form that SyncTeX
# records without a line.
GRAPHICS_SYNCTEX = """SyncTeX Version:1
Input:1:/paper/main.tex
Output:pdf
Magnification:1000
Unit:1
X Offset:0
Y Offset:0
Content:
!100
{1
[1,10:4736286,46220574:26673152,41484288,0
(1,14:10998001,17010672:6783045,5087313,0
(1,14:10998001,17010672:0,5087326,0
(1,14:10998001,17010672:21050163,15787622,0
)
)
)
(1,15:17999499,17010672:6783045,4316487,0
(1,15:17999499,17010672:0,4316487,0
(1,15:17999499,17010672:14471936,9209407,0
f19:17999499,17010672
)
)
)
]
}1
Input:2:/paper/after.tex
"""
GRAPHICS_BBL = "\\begin{thebibliography}{2}\n\n\\bibitem[Doe(2021)]{doe2021}\nJane Doe.\n\\newblock Another.\n\n" \
               "\\bibitem[{Smith et~al.(2020)Smith, Roe, and\n  Poe}]{smith2020}\nJohn Smith.\n\n\\end{thebibliography}\n"
GRAPHICS_BIB = "@article{smith2020,\n  title={A},\n}\n\n@inproceedings{ doe2021 ,\n  title={B},\n}\n"


def graphics_synctex_checks():
    """SyncTeX around graphics and the bibliography (synctex.laid_out, line_at, bib_source): forward search measures a
    scaled graphic's boxes at the size TeX laid them out (synctex view grows them to the original's size); inverse search
    on a clipped graphic, where synctex edit answers line 0, finds the line of the boxes around the point; and an entry
    of the bibliography (a line of the .bbl) goes to its .bib entry."""
    from latex_workbench import synctex
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        synctex_gz = os.path.join(tmp, "main-live.synctex.gz")
        with gzip.open(synctex_gz, "wt") as f:
            f.write(GRAPHICS_SYNCTEX)
        found = {tuple(round(c, 2) for c in at): tuple(round(c, 2) for c in to) for at, to in synctex.laid_out(synctex_gz, 1)}
        want = {(167.19, 258.59, 320.0, 240.0): (167.19, 258.59, 103.11, 77.34),
                (273.62, 258.59, 220.0, 140.0): (273.62, 258.59, 103.11, 65.62)}
        if any(found.get(at) != to for at, to in want.items()):
            fail(f"forward search's boxes around scaled graphics, as laid out: {found}")
        llap, column = (59.39, 134.76, 12.61, 3.27), (72.0, 672.75, 228.64, 547.95)  # (lineno's number: moved, not grown)
        graphic = synctex.laid_box((167.19, 258.59, 320.0, 240.0), synctex.laid_out(synctex_gz, 1))
        if synctex.laid_box(llap, [(llap, column)]) != llap or tuple(round(c, 2) for c in graphic) != (167.19, 258.59, 103.11, 77.34):
            fail(f"forward search measures again a box that synctex did not grow, or not one it did: {graphic}")
        spots = [synctex.line_at(synctex_gz, 1, x, y) for x, y in ((323, 220), (218, 220), (600, 750))]
        if spots != [("/paper/main.tex", 15), ("/paper/main.tex", 14), ("/paper/main.tex", 10)]:
            fail(f"inverse search where synctex edit answers line 0 (a clipped graphic; far from any box): {spots}")
        put(os.path.join(tmp, "build", "main-live.bbl"), GRAPHICS_BBL)
        put(os.path.join(tmp, "refs.bib"), GRAPHICS_BIB)
        entries = [synctex.bib_source(tmp, os.path.join(tmp, "build", "main-live.bbl"), n) for n in (1, 4, 5, 10, 11)]
        bib = os.path.join(tmp, "refs.bib")
        if entries != [None, (bib, 5), (bib, 5), (bib, 1), (bib, 1)]:
            fail(f"inverse search on the bibliography's entries (lines of the .bbl): {entries}")
    ok("SyncTeX measures scaled graphics as laid out, finds a clipped graphic's line, and takes a bibliography entry to"
       " its .bib entry")


def sp(points):
    """PDF points as SyncTeX's scaled points."""
    return round(points * 72.27 / 72 * 65536)


# A SyncTeX page as pdfTeX records a table's row label: the page's box (line 14 of setup.tex, where TeX broke the page)
# and the float's (floats/tab.tex:12, its \end{table}) around the row's box (tables/body.tex:7, the line after the row)
# around the label's cell (tables/body.tex:6), which holds no glue, so that synctex edit can answer the page's box; glue
# on the row's baseline in the next cell; and the page's paragraph's last glue, on a line of text below the table.
NOTE_SYNCTEX = f"""SyncTeX Version:1
Input:1:/paper/setup.tex
Input:2:/paper/floats/tab.tex
Input:3:/paper/tables/body.tex
Output:pdf
Magnification:1000
Unit:1
X Offset:0
Y Offset:0
Content:
!100
{{1
[1,14:{sp(72)},{sp(721)}:{sp(468)},{sp(657)},0
[2,12:{sp(71)},{sp(224)}:{sp(470)},{sp(121)},0
(3,7:{sp(71)},{sp(184)}:{sp(470)},{sp(8)},{sp(2)}
(3,6:{sp(71)},{sp(184)}:{sp(62)},{sp(8)},{sp(2)}
)
g3,6:{sp(140)},{sp(184)}:{sp(4)}
)
]
g1,14:{sp(100)},{sp(240)}:{sp(4)}
]
}}1
"""
# The same table's label cell under nine generated lines' small boxes (build/gen.tex, as a table of contents' entries
# are), all nearer the point than the cell's.
NOTE_SYNCTEX_GENERATED = NOTE_SYNCTEX.replace("Input:3:/paper/tables/body.tex\n", "Input:3:/paper/tables/body.tex\nInput:4:build/gen.tex\n") \
    .replace("(3,6:", "".join(f"(4,{n}:{sp(99)},{sp(181)}:{sp(2)},{sp(2)},{sp(0)}\n)\n" for n in range(1, 10)) + "(3,6:")
NOTE_SETUP = "".join(f"Line {n} of the setup.\n" for n in range(1, 13)) + "Kilo lima stays here.\n\n" + \
    "".join(f"Line {n} of the setup.\n" for n in range(15, 19)) + "Its conditioning comes from the backbone.\n"
NOTE_TABLE = ("\\begin{table}[t]\n\\centering\n\\caption{\n    \\textbf{Alpha bravo charlie delta.}\n"
              "    Echo foxtrot \\method golf hotel.\n% a comment line\n% another\n% third\n}\n\\label{tab:x}\n"
              "\\input{tables/body}\n\\end{table}\nThe prose after it says echo foxtrot \\method golf too.\n")
NOTE_DEFINITION = ("\\newcommand{\\abstracttext}{\n" + "Filler words.\n" * 5 + "Kilo lima mike.\n}\n" + "Text.\n" * 3 +
                   "We say \\abstracttext here.\n")
NOTE_FIGURE = "\\begin{figure}\n\\centering\n\\caption{\n  Results per round.\n}\n\\end{figure}\n"
NOTE_BODY = ("\\begin{tabular}{lcc}\n\\toprule\n & Alpha & Beta \\\\\n\\midrule\nCapacity & None & Before mike \\\\\n"
             "Conditioning & Hidden states & Queries \\\\\n\\bottomrule\n\\end{tabular}\n")


def note_site_checks():
    """Where a note on selected PDF text goes (note_writer.find_site, add_site, add_note; synctex.lines_near): SyncTeX
    puts a caption's words on the line of its closing brace, and a table cell without glue may answer the page's box,
    so the words are also looked for in all of the caption and on the lines recorded around the point (the cell's);
    the paper's macros count as the text they typeset; a caption's label (Table 1), which the source lacks, takes the
    note to the start of the caption's text; and a file that an \\input on the line reads is searched too. A citation's
    optional arguments stay whole."""
    from latex_workbench import config, note_writer, synctex
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        synctex_gz = os.path.join(tmp, "main-live.synctex.gz")
        with gzip.open(synctex_gz, "wt") as f:
            f.write(NOTE_SYNCTEX)
        near = synctex.lines_near(synctex_gz, 1, 100, 180, 4, text=True)
        every = synctex.lines_near(synctex_gz, 1, 100, 180, 4)
        if near != [("/paper/tables/body.tex", 6), ("/paper/tables/body.tex", 7)] or len(every) != 4 or \
                synctex.line_at(synctex_gz, 1, 100, 180) != ("/paper/tables/body.tex", 6):
            fail(f"the lines recorded around a table cell, as text (want the cell's and its row's, no vertical box): {near};"
                 f" all of them: {every}")
        put_bytes(os.path.join(tmp, "build", "main-live.synctex.gz"), read_bytes(synctex_gz))
        weak = synctex.nearby_sources(tmp, "main.pdf", 1, 100, 180, False, ("/paper/setup.tex", 14))
        strong = synctex.nearby_sources(tmp, "main.pdf", 1, 100, 180, False, ("/paper/tables/body.tex", 6))
        if weak != [("/paper/tables/body.tex", 6), ("/paper/tables/body.tex", 7), ("/paper/setup.tex", 14)] or \
                strong != [("/paper/tables/body.tex", 6), ("/paper/tables/body.tex", 7)]:
            fail(f"the lines to try for a note: synctex edit's answer last when its line has no text near the point (the"
                 f" page's box), first otherwise: {weak}; {strong}")
        generated = os.path.join(tmp, "generated.synctex.gz")
        with gzip.open(generated, "wt") as f:
            f.write(NOTE_SYNCTEX_GENERATED)
        got = synctex.nearby_sources(tmp, "main.pdf", 1, 100, 180, False, ("/paper/setup.tex", 14), synctex_gz=generated)
        if got != [("/paper/tables/body.tex", 6), ("/paper/tables/body.tex", 7), ("/paper/setup.tex", 14)]:
            fail(f"the lines to try for a note under nine generated lines nearer the point (dropped before the first few are"
                 f" kept): {got}")
        shown, picks, seen = os.path.join(tmp, "build", "main-live.synctex.gz"), [], []
        other = os.path.join(tmp, "other.synctex.gz")  # (another build's: the row's line is 9 there)
        with gzip.open(other, "wt") as f:
            f.write(NOTE_SYNCTEX.replace("(3,7:", "(3,9:"))

        def pick(*args):  # (the shown SyncTeX file: the build's, then another's, as if a build were published meanwhile)
            picks.append(args)
            return shown if len(picks) == 1 else other

        def edit(root, name, page, x, y, clean, synctex_gz=None, touch=False):  # (synctex edit, on synctex_gz)
            seen.append(synctex_gz)
            if touch:
                os.utime(synctex_gz, ns=(time.time_ns(), time.time_ns() + 10**9))
            return "/paper/tables/body.tex", 6

        with patched(synctex, shown_synctex=pick, synctex_input=edit):
            one, picked = synctex.note_sources(tmp, "main.pdf", 1, 100, 180, False), len(picks)
        picks.clear()
        with patched(synctex, shown_synctex=pick, synctex_input=lambda *args: edit(*args, touch=True)):
            changed = synctex.note_sources(tmp, "main.pdf", 1, 100, 180, False)
        found = ("/paper/tables/body.tex", 6)
        if picked != 1 or len(picks) != 1 or seen != [shown, shown] or one != (found, [found, ("/paper/tables/body.tex", 7)]) \
                or changed != (found, [found]):
            fail(f"a note's lines, from one SyncTeX file (picked {picked} and {len(picks)} times; that synctex edit read:"
                 f" {seen}): {one}; once it changed meanwhile, synctex edit's answer alone: {changed}")
    bodies = {"method": "FooNet\\xspace", "empty": "\\relax", "both": "\\method{} too", "gap": "\\phantom{\\method}"}
    macros = note_writer.MacroText(bodies)
    if (got := {name: macros.letters(name) for name in (*bodies, "other")}) != \
            {"method": "foonet", "empty": "", "both": "foonettoo", "gap": "", "other": None}:
        fail(f"the letters that the paper's macros typeset (MacroText): {got}")
    table, body = ("tab", NOTE_TABLE, 9), ("body", NOTE_BODY, 6)

    bodies.update(distractor="Blue", target="Alpha Bravo")
    bodies["abstracttext"] = NOTE_DEFINITION[NOTE_DEFINITION.index("{\n") + 2:NOTE_DEFINITION.index("\n}")]
    macros = note_writer.MacroText(bodies)

    def site(sources, selection, included=None):
        found = note_writer.find_site(sources, selection, macros, included)
        return found and (found[0], found[1][found[2]:found[2] + 16], found[3], found[4])

    cases = [  # (sources, selection, (key, the text right after the note, dropped, lead))
        ([table], "Table 1", ("tab", "\\textbf{Alpha br", 0, True)),
        ([table], "Table 1 Alpha bravo", ("tab", " charlie delta.}", 0, False)),
        ([table], "Fig. 2: bravo charlie", ("tab", " delta.}\n    Ech", 0, False)),
        ([table], "Alpha bravo charlie delta.", ("tab", "\n    Echo foxtro", 0, False)),
        ([table], "Echo foxtrot FooNet", ("tab", " golf hotel.\n% a", 0, False)),
        ([table], "foxtrot FooNet golf", ("tab", " hotel.\n% a comm", 0, False)),
        ([("cap", "\\caption{\n  Echo foxtrot golf.\n  x\n  x\n  x\n}\nEcho foxtrot golf again.\n", 6)], "Echo foxtrot golf.",
         ("cap", "\n  x\n  x\n  x\n}\nE", 0, False)),
        ([table], "the Table 1", None),
        ([("setup", NOTE_SETUP, 14), body, ("body", NOTE_BODY, 7)], "Conditioning", ("body", " & Hidden states", 0, False)),
        ([("setup", NOTE_SETUP, 14), body], "Kilo lima Before", ("setup", " stays here.\n\nLi", 1, False)),
        ([body], "Hidden states", (("body", " & Queries \\\\\n\\b", 0, False))),
        ([("parent", "Some text.\n\\input{tables/body}\nMore text.\n", 2)], "Hidden states", None),
        ([("prose", "\\caption{\n  Kilo lima mike.\n} The prose says kilo lima mike too.\n", 3)], "says kilo lima mike",
         ("prose", " too.\n", 0, False)),
        ([("prose", "Text.\nAlpha bravo charlie delta, in the prose.\n", 2), table], "Alpha bravo charlie delta",
         ("prose", " in the prose.\n", 0, False)),
        ([("prose", "The prose says kilo lima mike. \\caption{\n  Kilo lima mike again.\n}\n", 1)], "kilo lima mike",
         ("prose", " \\caption{\n  Kil", 0, False)),
        # (all of the words in a later source beat some of them in the first; only the first's count with some)
        ([("prose", "The charlie golf in \\cref{x}.\n", 1), ("cap", "\\caption{\n  The charlie golf in Table 1.\n}\n", 3)],
         "charlie golf in Table 1", ("cap", "\n}\n", 0, False)),
        ([("prose", "The charlie golf in \\cref{x}.\n", 1), ("cap", "\\caption{\n  The charlie golf in Table 2.\n}\n", 3)],
         "charlie golf in Table 1", ("prose", " \\cref{x}.\n", 2, False)),
        ([("prose", "Kilo lima in \\cref{x}.\n" + "Filler.\n" * 9 + "Kilo lima in Table 1 too.\n", 1)], "Kilo lima in Table 1",
         ("prose", " too.\n", 0, False)),
        # (a caption's label: its float's word and a number, and none for \caption* or a subfigure's caption)
        ([("fig", NOTE_FIGURE, 4)], "Figure 2", ("fig", "Results per roun", 0, True)),
        ([("fig", NOTE_FIGURE, 4)], "Fig. 2: Results per", ("fig", " round.\n}\n\\end{f", 0, False)),
        ([("fig", NOTE_FIGURE, 4)], "Round 2", None),
        ([("fig", NOTE_FIGURE, 4)], "Table 2", None),
        ([("fig", NOTE_FIGURE.replace("caption", "caption*"), 4)], "Figure 2", None),
        ([("fig", NOTE_FIGURE.replace("\\caption", "\\begin{subfigure}{.5\\linewidth}\\caption"), 4)], "Figure 2", None),
        ([("cap", "\\caption{\n  Results per round.\n}\n", 3)], "Tab. 4", ("cap", "Results per roun", 0, True)),
        ([("cap", "\\caption{\n  Results per round.\n}\n", 3)], "Round 4", None),
        ([("alg", "\\begin{algorithm}[t]\n\\caption{Training loop.}\n\\end{algorithm}\n", 2)], "Algorithm 1",
         ("alg", "Training loop.}\n", 0, True)),
        # (a definition is not typeset where it is: neither the name it defines nor its body)
        ([("defs", "\\newcommand{\\method} {FooNet}\n\\def \\other{FooNet}\\let\\x\\method\nOurs, \\method, wins.\n", 1)],
         "FooNet", ("defs", " wins.\n", 0, False)),
        ([("defs", "\\renewcommand*{\\method}[1][x]{FooNet}\\NewDocumentCommand{\\y}{m}{FooNet #1}\nOurs, FooNet, wins.\n", 1)],
         "FooNet", ("defs", " wins.\n", 0, False)),
        ([("defs", "\\newcommand{\\method}% what it is\n{FooNet with more}\nOurs, \\method, wins.\n", 3)], "FooNet",
         ("defs", " wins.\n", 0, False)),
        ([("defs", NOTE_DEFINITION, 9)], "Kilo lima mike", ("defs", " here.\n", 0, False)),  # (a stretch that would start in one)
        ([("defs", "Word\\newcommand{\\method} {FooNet}\n", 1)], "Word", ("defs", "\\newcommand{\\met", 0, False)),
        # (the place with all of the words, or the most of them; the source's own letters first, then the macros')
        ([("first", "Gamma delta here.\n", 1), ("later", "Alpha beta gamma delta there.\n", 1)], "Alpha beta gamma delta",
         ("later", " there.\n", 0, False)),
        ([("near", "We use \\method every day.\n" + "Filler.\n" * 20 + "FooNet is literal here.\n", 1)], "FooNet",
         ("near", " every day.\nFill", 0, False)),
        ([("near", "We use \\method every day.\nFooNet is also literal here.\n", 1)], "FooNet", ("near", " every day.\nFooN", 0, False)),
        # (never in a definition: a caption's label in a macro's body, nor one whose option runs on; nor onto a broken option)
        ([("defs", "\\newcommand{\\fig}{\\begin{figure}\n\\caption{\n  Results.\n}\n\\end{figure}}\n", 4)], "Figure 1", None),
        ([("defs", "\\newcommand{\\method}[1][" + "x" * 1100 + "]{FooNet body}\n", 1)], "FooNet body", None),
        ([("cite", "Word\\cite[x\n", 1)], "Word", ("cite", "\\cite[x\n", 0, False)),
        ([("esc", "\\newcommand{\\dummy}[1][{\\{}]{#1}\nAlpha bravo here.\n", 2)], "Alpha bravo", ("esc", " here.\n", 0, False)),
        ([("esc", "\\newcommand{\\dummy}[1][a\\]b]{#1}\nAlpha bravo here.\n", 2)], "Alpha bravo", ("esc", " here.\n", 0, False)),
        ([("long", "\\newcommand{\\dummy}[1][" + "x" * 1100 + "]{#1}\nAlpha bravo here.\n", 2)], "Alpha bravo",
         ("long", " here.\n", 0, False)),
        ([("verb", "Type \\verb|\\def\\example| here.\nAlpha bravo here.\n", 2)], "Alpha bravo", ("verb", " here.\n", 0, False)),
        ([("comment", "\\def\\macro% example {\n{Replacement}\nAlpha bravo here.\n", 3)], "Alpha bravo", ("comment", " here.\n", 0, False)),
        ([("verb", "\\begin{verbatim}\n\\def\\x\nAlpha bravo there.\n\\end{verbatim}\nAlpha bravo here.\n", 3)], "Alpha bravo",
         ("verb", " here.\n", 0, False)),
        # (the source's own letters across a command that is a macro: its letters count)
        ([("over", "Alpha \\distractor Bravo. Later \\target.\n", 1)], "Alpha Bravo", ("over", "\n", 0, False)),
    ]
    wrong = [(selection, got, want) for sources, selection, want in cases if (got := site(sources, selection)) != want]
    rows = lambda key, raw, lo, hi: [("body", NOTE_BODY)] if "\\input{tables/body}" in raw[lo:hi] else []
    got = site([("parent", "Some text.\n\\input{tables/body}\nMore text.\n", 2)], "Hidden states", rows)
    if got != ("body", " & Queries \\\\\n\\b", 0, False):
        wrong.append(("Hidden states, through \\input", got, "in tables/body"))
    got = site([("parent", "Some text.\n\\input{tables/body}\nMore text.\n", 2)], "Hidden xylophone", rows)
    if got is not None:  # (an included file counts only with all of the words)
        wrong.append(("Hidden xylophone, through \\input", got, None))
    got = site([("parent", "Some Hidden text.\n\\input{tables/body}\nMore text.\n", 2)], "Hidden states", rows)
    if got != ("body", " & Queries \\\\\n\\b", 0, False):  # (all of the words there beat some in the first source)
        wrong.append(("Hidden states, through \\input, with Hidden in the parent", got, "in tables/body"))
    reads = []

    def many(key, raw, lo, hi):  # (an \input of many files: the last resort reads INCLUDED_FILES of them)
        for n in range(20):
            reads.append(n)
            yield f"child{n}", "Zulu yankee x-ray.\n" * 10
    if site([("parent", "\\input{a}\n", 1)], "Whiskey tango", many) is not None or set(reads) != set(range(note_writer.INCLUDED_FILES)):
        wrong.append(("Whiskey tango, through \\input of 20 files", len(reads), f"{note_writer.INCLUDED_FILES} files read"))
    named = note_writer.find_site([("fig", NOTE_FIGURE, 4)], "Abb. 2", note_writer.MacroText({"figurename": "Abb."}))
    if not named or named[2:] != (NOTE_FIGURE.index("Results"), 0, True):
        wrong.append(("Abb. 2, with \\renewcommand{\\figurename}{Abb.}", named, "at the caption's start"))
    hidden = note_writer.MacroText({"setup": "\\def\\x{Hidden}Shown", "loop": "Ring \\loop", "deep": "\\loop"})
    if (got := [hidden.letters(name) for name in ("setup", "loop", "deep")]) != ["shown", "ring", "ring"]:
        wrong.append(("the letters of a macro that defines another, and of macros that use themselves", got, "shown, ring, ring"))
    chain = note_writer.MacroText({**{name: "\\" + after for name, after in zip("abcdef", "bcdefg")}, "g": "Visible"})
    if (got := [chain.letters("a"), chain.letters("f")]) != ["", "visible"]:  # (seven deep from a; f's, read cut short then)
        wrong.append(("the letters of macros seven deep, then of the sixth", got, ["", "visible"]))
    chain = note_writer.MacroText(chain.bodies)
    if (got := [chain.letters("f"), chain.letters("a")]) != ["visible", ""]:  # (f's kept, but a still seven deep)
        wrong.append(("the letters of the sixth macro, then of macros seven deep", got, ["visible", ""]))
    marked = "Alpha bravo here.\n\\newcommand{\\method}{{Words \\eb{left as is}} More words.}\n"
    with patched(config, PROTECTED_RE=re.compile(r"\\eb\{left as is\}")):
        if (got := note_writer.safe_site(marked, marked.index(" here"), ["eb"])) != (marked.index(" here"), False):
            wrong.append(("a note before a protected mark in a definition", got, "where it was, unprotected"))
    for phantom in ("Room for \\phantom{\\method} and then FooNet itself.\n", "Room for \\phantom\\method{} then FooNet itself.\n",
                    "\\settowidth{\\gap}{\\method}Room, then FooNet itself.\n", "Room for \\gap{} then FooNet itself.\n"):
        if note_writer.note_site(phantom, 1, "FooNet", macros) != (phantom.index(" itself"), 0):
            wrong.append((f"FooNet, in {phantom!r}", note_writer.note_site(phantom, 1, "FooNet", macros), "after FooNet"))
    cite = "We follow the survey~\\citep[see][Ch.~3 and 4]{doe2021} closely.\n"
    if note_writer.note_site(cite, 1, "the survey") != (cite.index(" closely"), 0):
        wrong.append(("the survey (cited)", note_writer.note_site(cite, 1, "the survey"), "after the citation"))
    if wrong:
        fail("notes at the wrong place (selection, got, want): " + "; ".join(map(repr, wrong)))
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        for name, text in (("main.tex", "\\documentclass{article}\n\\newcommand{\\method}{FooNet\\xspace}\n\\begin{document}\n"
                                        "\\input{floats/tab}\n\\end{document}\n"),
                           ("floats/tab.tex", NOTE_TABLE), ("tables/body.tex", NOTE_BODY),
                           ("build/main-live.fls", "INPUT ./main.tex\nINPUT ./floats/tab.tex\nINPUT ./tables/body.tex\n")):
            put(os.path.join(tmp, name), text)
        root = os.path.realpath(tmp)
        files = {os.path.join(root, p): p for p in ("main.tex", "floats/tab.tex", "tables/body.tex")}
        src = os.path.join(root, "floats", "tab.tex")
        req = {"pdf": "main.pdf", "text": "On the table", "selection": "Table 1"}
        status, found = note_writer.add_site(root, files, (src, NOTE_TABLE, 9), [(src, 9)], req)
        if status != 200 or found[0] != src or found[2][2] is not True:
            fail(f"add_site for a caption's label: {status} {found}")
        calls, project_macros = [], note_writer.project_macros
        with patched(note_writer, project_macros=lambda *args: calls.append(args) or project_macros(*args)):
            plain = note_writer.add_site(root, files, (src, NOTE_TABLE, 9), [(src, 9)], {**req, "selection": "golf hotel"})
            read = len(calls)
            macro = note_writer.add_site(root, files, (src, NOTE_TABLE, 9), [(src, 9)], {**req, "selection": "foxtrot FooNet"})
        if read or len(calls) != 1 or plain[0] != 200 or macro[0] != 200 or not NOTE_TABLE[macro[1][2][0]:].startswith(" golf hotel"):
            fail(f"add_site reads the paper's macros only when the words aren't all in the source as written"
                 f" ({read}, then {len(calls)} times): {plain}; {macro}")
        note_writer.add_note(src, "floats/tab.tex", NOTE_TABLE, found[2], "eb", "EB", req, ["eb"])
        if "\\caption{\n    \\eb{On the table} \\textbf{Alpha" not in read_text(src):
            fail(f"a note on a caption's label is not at the start of its text:\n{read_text(src)}")
        req = {"pdf": "main.pdf", "text": "Two lines?", "selection": "Conditioning"}
        main, body = os.path.join(root, "main.tex"), os.path.join(root, "tables", "body.tex")
        status, found = note_writer.add_site(root, files, (main, read_text(main), 4), [(body, 6), (main, 4)], req)
        if status != 200 or found[0] != body:
            fail(f"add_site for a row label that SyncTeX puts on another file's line: {status} {found}")
        big, parent = os.path.join(root, "big.tex"), os.path.join(root, "parent.tex")
        put(big, "Hotel india juliett.\n" + "x\n" * note_writer.INCLUDED_CHARS + "Kilo lima mike.\n")
        put(parent, "Some text.\n\\input{big}\nMore text.\n")
        both = {**files, big: "big.tex", parent: "parent.tex"}
        start = note_writer.add_site(root, both, (parent, read_text(parent), 2), [(parent, 2)], {**req, "selection": "Hotel india juliett"})
        end = note_writer.add_site(root, both, (parent, read_text(parent), 2), [(parent, 2)], {**req, "selection": "Kilo lima mike"})
        huge = os.path.join(root, "huge.tex")  # (past INCLUDED_BYTES: not read)
        put(huge, "Hotel india juliett.\n" + "x\n" * (note_writer.INCLUDED_BYTES // 2))
        put(parent, "Some text.\n\\input{huge}\nMore text.\n")
        past = note_writer.add_site(root, {**both, huge: "huge.tex"}, (parent, read_text(parent), 2), [(parent, 2)],
                                    {**req, "selection": "Hotel india juliett"})
        if start[0] != 200 or start[1][:2] != (big, read_text(big)) or end[0] != 422 or past[0] != 422:
            fail(f"add_site through an \\input searches the start of the file (INCLUDED_CHARS), none past INCLUDED_BYTES:"
                 f" {start[0]} {start[1][0] if start[0] == 200 else start[1]}; {end}; {past}")
        alias = os.path.join(root, "build", "alias")  # (the paper root by another name: the message names the file in it)
        os.symlink(root, alias)
        status, found = note_writer.add_site(alias, files, (src, read_text(src), 9), [(src, 9)], {**req, "selection": "Zulu yankee"})
        if status != 422 or "near floats/tab.tex:9;" not in found.get("error", ""):
            fail(f"add_site for words that are nowhere: {status} {found}")
    ok("notes go after the selected words in a caption (SyncTeX's line is its closing brace), at its start for its label"
       " (its float's word and a number), in a table cell that SyncTeX puts elsewhere (generated lines left out), through"
       " the paper's macros (read only if need be) and an \\input, after a whole citation, never in a definition; all of"
       " the words in a later place beat some of them in the first; one SyncTeX file for a note's lines")


def project_macro_checks():
    """The paper's macros without arguments (latex.project_macros), as TeX defines them in its order (tex_order): a
    \\providecommand only for a macro not defined yet, an explicit [0], \\def with a space, a redefinition with arguments
    ending the macro's text (not one local to a group, nor a \\let), one in another's body or in \\iffalse not made, a file
    not reached through
    \\input adding only macros not defined yet. And the brace groups
    found in one pass (latex.Braces), as brace_group finds each."""
    from latex_workbench import latex
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        for name, text in (("main.tex", "\\documentclass{article}\n\\newcommand{\\aa}{Alpha}\\providecommand{\\aa}{Not alpha}\n"
                                        "\\providecommand{\\bb}{Bravo}\\newcommand{\\cc}[0]{Charlie}\\def \\dd {Delta}\n"
                                        "\\newcommand{\\ee}{Echo}\\renewcommand{\\ee}[1]{#1!}\\def\\ff#1{F#1}\\newcommand*\\gg{Golf}\n"
                                        "\\newcommand{\\kk}{Kilo}\\def\\kk#1.{K}\\newcommand{\\ll}[1][x]{L}\n"
                                        "\\def\\mm{Mike}\\def\\maker{\\renewcommand{\\mm}[1]{#1}}"
                                        "\\newcommand{\\nn}{November}\\renewcommand{\\nn}[1][{]}]{#1}\n"
                                        "\\newcommand{\\oo}{Oscar}{\\let\\oo\\relax}\\iffalse\\let\\oo\\relax\\fi"
                                        "\\newcommand{\\rr}{Romeo}{\\renewcommand{\\rr}[1]{#1}}\\iffalse\\renewcommand{\\rr}[1]{#1}"
                                        "\\newcommand{\\ss}{Sierra}\\fi{\\gdef\\oo#1{#1}}\\def\\tt{Tango}{\\gdef\\tt#1{#1}}"
                                        "\\newcommand{\\uu}{Uniform}\\begingroup\\renewcommand{\\uu}[1]{#1}\\endgroup"
                                        "\\newcommand{\\vv}{Victor}\\begin{quote}\\renewcommand{\\vv}[1]{#1}\\end{quote}"
                                        "\\newcommand{\\ww}{Whiskey}\\begin{quote}\\input{local}\\end{quote}"
                                        "\\def\\qq{Quebec}\\def\\qq#1" + "x" * 50 + "{#1}\n"
                                        "\\input{defs}\n\\begin{document}\n\\end{document}\n"),
                           ("defs.tex", "\\renewcommand{\\aa}{Alpha again}\\providecommand{\\hh}{Hotel}"
                                        "\\DeclareRobustCommand{\\jj}{Juliett}\n"),
                           ("local.tex", "\\renewcommand{\\ww}[1]{#1}\n"),
                           ("extra.tex", "\\newcommand{\\ii}{India}\\newcommand{\\bb}{Not bravo}\\newcommand{\\ee}{Not echo}\n"),
                           ("build/main-live.fls", "INPUT ./main.tex\nINPUT ./local.tex\nINPUT ./defs.tex\nINPUT ./extra.tex\n")):
            put(os.path.join(tmp, name), text)
        got = latex.project_macros(tmp, os.path.join(tmp, "build", "main-live.fls"))
    want = {"aa": "Alpha again", "bb": "Bravo", "cc": "Charlie", "dd": "Delta", "gg": "Golf", "hh": "Hotel", "jj": "Juliett",
            "ii": "India", "mm": "Mike", "rr": "Romeo", "uu": "Uniform", "vv": "Victor", "ww": "Whiskey"}
    if got != want:
        fail(f"the paper's macros without arguments: {got}, not {want}")
    for text in ("{a{b}c}{", "\\{x{y\\}z}}{", "}{{}", "\\\\{a}{"):
        braces = latex.Braces(text)
        if wrong := [i for i in range(len(text)) if text[i] == "{" and not latex.escaped(text, i) and
                     (braces.end(i) or len(text)) != latex.brace_group(text, i)[1]]:
            fail(f"Braces({text!r}) differs from brace_group at {wrong}")
    ok("the paper's macros without arguments are read in TeX's order: \\providecommand only if undefined, [0], \\def with"
       " a space, a redefinition with arguments ending one (not a local one), none from another's body or \\iffalse, a file"
       " not reached through"
       " \\input adding only new ones")


def turned_synctex():
    """A SyncTeX file of four pages (612 x 792 points), as pdflscape's pages record their bodies: a portrait page; a page
    whose body graphicx rotates by 90 degrees around (477.48, 672.75), from a box with no width there (/Rotate 90); one
    whose body it rotates by -90 degrees around (134, 124.8) (/Rotate 270); and a page with /Rotate 90 and nothing
    rotated on it."""
    sp = lambda *bp: ",".join(str(round(v * 65781.76)) for v in bp)
    block = lambda h, v: [f"(1,5:{sp(h, v)}:0,{sp(343.7)},0", f"[1,5:{sp(h, v)}:{sp(548, 343.7)},0",
                          f"(1,6:{sp(h, v - 200)}:{sp(548, 7)},{sp(2)}", f"x1,6:{sp(h + 30, v - 200)}",
                          f"(1,7:{sp(h, v - 100)}:{sp(600, 7)},{sp(2)}", f"x1,7:{sp(h + 590, v - 100)}", ")", ")", "]", ")"]
    body = lambda h, v: [f"(1,3:{sp(134, 672.75)}:{sp(343.7, 548)},0", *block(h, v), ")", f"x1,8:{sp(306, 720)}"]
    lines = ["SyncTeX Version:1", "Input:1:/paper/main.tex", "Output:pdf", "Magnification:1000", "Unit:1",
             "X Offset:0", "Y Offset:0", "Content:",
             "{1", f"[1,2:{sp(134, 672.75)}:{sp(343.7, 548)},0", f"x1,2:{sp(150, 200)}", "]", "}1",
             "{2", *body(477.48, 672.75), "}2", "{3", *body(134, 124.8), "}3",
             "{4", f"[1,9:{sp(134, 672.75)}:{sp(343.7, 548)},0", f"x1,9:{sp(150, 200)}", "]", "}4", "Postamble:"]
    return "\n".join(lines) + "\n"


def turned_page_checks():
    """Turned pages (synctex.page_turns, with a stand-in for pdfinfo): a block rotated by 90 degrees (pdflscape's, on a
    page with /Rotate 90) or by -90 (/Rotate 270) is found, and nothing on a portrait page or on a page with /Rotate but
    nothing rotated; SyncTeX's records in a block go where they are drawn, an overfull line's too, and back (inverse
    search), while the records outside it stay; the boxes and points of each line follow; without poppler, nothing
    changes; and where those pages are shown turned."""
    from latex_workbench import synctex
    info = "".join(f"Page    {n} size: 612 x 792 pts (letter)\nPage    {n} rot:  {r}\n" for n, r in ((1, 0), (2, 90), (3, 270), (4, 90)))
    pdfinfo = lambda argv, timeout=60: info if argv[0] == "pdfinfo" and argv[-1].endswith("main-live.pdf") else ""  # (the stand-in)
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(synctex, pdf_tool=pdfinfo):
        synctex_gz = os.path.join(tmp, "main-live.synctex.gz")
        with gzip.open(synctex_gz, "wt") as f:
            f.write(turned_synctex())
        put_bytes(os.path.join(tmp, "main-live.pdf"), b"%PDF-1.5\n")  # (what pdfinfo reads: the stand-in)
        turns = synctex.page_turns(synctex_gz)
        angles = {page: [b[2] for b in t["blocks"]] for page, t in turns.items()}
        if angles != {2: [90], 3: [270], 4: []}:
            fail(f"the rotated blocks of turned pages: {angles} (want 90 on page 2, 270 on page 3, none on page 4)")
        close = lambda a, b: len(a) == len(b) and all(abs(x - y) < 0.06 for p, q in zip(a, b) for x, y in zip(p, q))
        spots = [synctex.on_page(turns.get(page), x, y) for page, x, y in (
            (1, 150, 200), (2, 507.48, 472.75), (2, 1067.48, 572.75), (2, 306, 720), (3, 164, -75.2), (4, 150, 200))]
        if not close(spots, [(150, 200), (277.48, 642.75), (377.48, 82.75), (306, 720), (334, 154.8), (150, 200)]):
            fail(f"SyncTeX's records where they are drawn on turned pages: {spots}")
        back = [synctex.as_recorded(turns.get(page), *xy) for page, xy in ((2, (277.48, 642.75)), (3, (334, 154.8)), (2, (306, 720)))]
        if not close(back, [(507.48, 472.75), (164, -75.2), (306, 720)]):
            fail(f"inverse search's points on turned pages, where SyncTeX records them: {back}")
        boxes, points = synctex.synctex_boxes(synctex_gz), synctex.synctex_points(synctex_gz)
        line = boxes.get(("/paper/main.tex", 6), [])
        if not close(line, [(2, 270.48, 124.75, 279.48, 672.75), (3, 332.0, 124.8, 341.0, 672.8)]) or not close(
                points.get(("/paper/main.tex", 6), []), [(2, 277.48, 642.75), (3, 334.0, 154.8)]) or not close(
                points.get(("/paper/main.tex", 8), []), [(2, 306.0, 720.0), (3, 306.0, 720.0)]):
            fail(f"a turned page's boxes and points where they are drawn: {line}, {points.get(('/paper/main.tex', 6))},"
                 f" {points.get(('/paper/main.tex', 8))}")
        shown = [synctex.shown_point(turns[page], 277.48, 642.75) + synctex.shown_size(turns[page]) for page in (2, 3)]
        if not close(shown, [(149.25, 277.48, 792, 612), (642.75, 334.52, 792, 612)]):
            fail(f"where a turned page's points are shown, and its size: {shown}")
        synctex.pdf_tool = lambda argv, timeout=60: ""
        for path in (synctex_gz, os.path.join(tmp, "main-live.pdf")):  # (a new build: looked up again)
            os.utime(path, ns=(1, 1))
        if synctex.page_turns(synctex_gz) or not close(synctex.synctex_points(synctex_gz).get(("/paper/main.tex", 6), []),
                                                       [(2, 507.48, 472.75), (3, 164.0, -75.2)]):
            fail("without poppler, SyncTeX's records should stay as recorded")
    ok("turned pages: pdflscape's rotated body (90 or -90 degrees) is found, its records go where they are drawn and"
       " back, the rest stays, nothing changes without poppler, and the pages are shown turned")


def diff_retry_checks():
    """The latexdiff against a commit (baselines.build_diff, with stand-ins for latexdiff and pdflatex): when the
    marked document makes no PDF or has errors, it is built once more with plainer marks, and the PDF with fewer errors
    is published (saying so when it has the plainer marks); a pass that timed out is not tried again; and files that
    \\input each other in a loop, on either side, stop it before latexdiff runs (input_loop, which follows \\input,
    \\include and \\import as latexdiff does, and skips comments)."""
    from latex_workbench import baselines
    calls, outcome, TIMEOUT = [], {}, 99  # (outcome: a pass's errors with each marks, -1 for no PDF, or TIMEOUT)

    def run_tool(argv, cwd, **kwargs):  # (latexdiff writes a document; pdflatex makes a PDF of it, or not)
        if argv[0] == "latexdiff":
            calls.append("latexdiff plainer" if "--math-markup=off" in argv else "latexdiff full")
            return 0, "\\documentclass{article}\\begin{document}x\\end{document}\n"
        marks = next(c for c in reversed(calls) if c.startswith("latexdiff")).split()[1]
        what = outcome[marks]
        calls.append("pdflatex")
        put(os.path.join(root, "build", "diff", "main-diff.log"), "! Undefined control sequence.\n" * max(0, int(what)))
        if what >= 0:
            put(os.path.join(root, "build", "diff", "main-diff.pdf"), f"%PDF-1.5 {marks}\n")
        return (None if what == TIMEOUT else 0), ""
    stand_ins = {"run_tool": run_tool, "image_pulled": lambda: True, "container_argv": lambda root: []}
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(baselines, **stand_ins):
        root = os.path.join(tmp, "paper")
        put(os.path.join(root, "main.tex"), "\\documentclass{article}\\begin{document}\\input{a}\\end{document}\n")
        put(os.path.join(root, "a.tex"), "% \\input{main}\nText.\n")
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
            git(root, *args)
        sha = git_out(root, "rev-parse", "HEAD")
        results = []
        for full, plainer in ((0, 0), (-1, 0), (2, 0), (1, 2), (-1, -1), (TIMEOUT, 0), (2, TIMEOUT)):
            outcome.update(full=full, plainer=plainer)
            calls.clear()
            server = fake_server(root, diff={"rev": "HEAD"})
            baselines.build_diff(server, sha)
            published = os.path.join(root, "build", "main-diff.pdf")
            results.append((server.diff.get("state"), server.diff.get("plainer"), sum(c.startswith("latexdiff") for c in calls),
                            server.diff.get("state") == "done" and read_bytes(published).split()[-1].decode()))
        put(os.path.join(root, "a.tex"), "\\import{sub/}{c}\n")  # (names in what an \\import reads resolve from its folder)
        put(os.path.join(root, "sub", "c.tex"), "\\input{d}\n")
        put(os.path.join(root, "sub", "d.tex"), "\\include{c}\n")
        loop = baselines.input_loop(root, "main.tex")
        put(os.path.join(tmp, "subfile", "main.tex"), "\\input{sub/a}\n")  # (a file again, but resolving in another folder)
        put(os.path.join(tmp, "subfile", "sub", "a.tex"), "\\input{x}\n")
        put(os.path.join(tmp, "subfile", "x.tex"), "\\subfile{sub/a}\n")
        put(os.path.join(tmp, "subfile", "sub", "x.tex"), "Text.\n")
        no_loop = baselines.input_loop(os.path.join(tmp, "subfile"), "main.tex")
        server = fake_server(root, diff={"rev": "HEAD"})
        calls.clear()
        baselines.build_diff(server, sha)
    want = [("done", False, 1, "full"), ("done", True, 2, "plainer"), ("done", True, 2, "plainer"), ("done", False, 2, "full"),
            ("failed", None, 2, False), ("failed", None, 1, False), ("done", False, 2, "full")]
    if results != want:
        fail(f"the diff's second try with plainer marks: (state, plainer, latexdiff runs, the PDF published) {results}")
    if loop != ["sub/c.tex", "sub/d.tex", "sub/c.tex"] or no_loop or server.diff.get("state") != "failed" or calls or \
            "sub/c.tex → sub/d.tex → sub/c.tex" not in server.diff.get("msg", ""):
        fail(f"files that \\input each other in a loop: {loop} (and a file read again from another folder: {no_loop}); the"
             f" diff {server.diff} after {calls}")
    ok("a diff whose marked document doesn't build is built again with plainer marks (not after a timeout), and"
       " files that \\input each other in a loop stop it before latexdiff runs")


def venue_checks():
    """The venue whose style the document loads (document.venue: its page limit and the statements its limit leaves
    out), by a package or the class, named in full and not in a comment; --page-limit over its limit; each venue's
    style matches its own entry alone, and no style that venues with other limits share matches one; and each kind of
    statement that a venue leaves out has its heading in the viewer (pages.js STATEMENTS)."""
    from latex_workbench import document
    found = []
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        for i, (preamble, limit) in enumerate((
                ("\\documentclass{article}\\usepackage{iclr2027_conference,times}", None),
                ("\\documentclass[11pt]{article}\n\\usepackage[review]{acl}", None),
                ("\\documentclass[accepted]{uai2026}", None), ("\\documentclass{bmvc2k}", None),
                ("\\documentclass[runningheads]{llncs}\n\\usepackage[review,year=2026,ID=1]{eccv}", None),
                ("\\documentclass{article}\\usepackage [final] {corl_2026}", None),
                ("\\documentclass{article}\\usepackage{times}", None),
                ("\\documentclass{article}\n% \\usepackage{neurips_2026}\n\\usepackage{aclweb,icml2027x}", None),
                ("\\documentclass[11pt]{article}\\usepackage[review]{acl}", 4))):
            put(os.path.join(tmp, f"main{i}.tex"), preamble + "\n\\begin{document}\n\\end{document}\n")
            server = fake_server(tmp, page_limit=limit)
            v = document.venue(server, f"main{i}.pdf")
            found.append((v and v["name"], document.page_limit(server, f"main{i}.pdf"), v and v["uncounted"]))
    acl = ["limitations", "ethics", "acknowledgments"]
    if found != [("ICLR", 9, ["ai use", "ethics", "reproducibility", "acknowledgments"]), ("ACL", 8, acl), ("UAI", 8, []),
                 ("BMVC", 14, []), ("ECCV", 14, []), ("CoRL", 8, ["acknowledgments"]), (None, None, None),
                 (None, None, None), ("ACL", 4, acl)]:
        fail(f"venues, page limits and statements left out by the style a document loads: {found}")
    styles = {"ICLR": "iclr2027_conference", "NeurIPS": "neurips_2026", "COLM": "colm2026_conference", "ICML": "icml2027",
              "AISTATS": "aistats2027", "UAI": "uai2026", "CoRL": "corl_2026", "CVPR": "cvpr", "ICCV": "iccv", "WACV": "wacv",
              "ECCV": "eccv", "BMVC": "bmvc2k", "ACL": "acl", "AAAI": "aaai2027", "IJCAI": "ijcai27"}
    matches = {style: [name for pattern, name, *_ in document.VENUES if re.fullmatch(pattern, style)]
               for style in (*styles.values(), "article", "llncs", "spconf", "acmart", "IEEEtran", "ieeeconf", "tmlr",
                             "Interspeech", "times", "aclweb", "cvpr_v2", "neurips")}
    if sorted(name for _, name, *_ in document.VENUES) != sorted(styles) or \
            any(matches[style] != [name] for name, style in styles.items()) or \
            any(hits for style, hits in matches.items() if style not in styles.values()):
        fail(f"which venues each style matches: {matches}")
    with open(os.path.join(PACKAGE, "viewer", "pages.js"), encoding="utf-8") as f:
        block = re.search(r"^const STATEMENTS = \{(.*?)^\};", f.read(), re.S | re.M)
    kinds = set(re.findall(r'^\s*"?([\w ]+?)"?: \[', block.group(1), re.M)) if block else set()
    missing = {kind for *_, uncounted in document.VENUES for kind in uncounted} - kinds
    if missing or not kinds:
        fail(f"statements that venues leave out with no heading in the viewer (pages.js STATEMENTS): {sorted(missing) or kinds}")
    ok(f"the style a document loads (a package or the class) sets its venue, the page limit and what that leaves out, for"
       f" {len(document.VENUES)} venues, each style matching its own alone and no shared one; --page-limit over it")


def arxiv_strip_checks():
    """What the arXiv package takes out of a .tex file (arxiv.strip_source): comments (a trailing one keeps its %),
    \\iffalse blocks and comment environments that take whole lines, and the notes' text; not what TeX reads verbatim,
    an escaped %, a % in \\url's argument, inline blocks, or a comment environment the sources define. And how it
    compares PDFs (arxiv.pdf_difference: dates and IDs aside), and that the arXiv check reads the package made."""
    from latex_workbench import arxiv
    source = ("\\documentclass{article}\r\n% a whole-line comment\r\n\\usepackage{url}% loads url\r\n"
              "50\\% and a break\\\\% then a comment\n\\url{http://x.org/a%20b} and \\verb|50%| stay % but this goes\n"
              "\\foo{%\n  bar}\n%\n\\begin{verbatim}\n% kept \\eb{kept}\n\\end{verbatim}\n\\iffalse\nhidden \\iftrue\\fi\n  \\fi\n"
              "inline \\iffalse x\\fi{} stays\n\\begin{comment}\ngone\n\\end{comment}\n"
              "A note \\eb{secret\nover two lines} and \\eb{} and \\eb{#1}, \\verb|\\eb{shown}| \\eb{fix \\#42}.\n"
              "\\iffalse\nunclosed\n")
    want = ("\\documentclass{article}\r\n\\usepackage{url}%\r\n50\\% and a break\\\\%\n"
            "\\url{http://x.org/a%20b} and \\verb|50%| stay %\n\\foo{%\n  bar}\n%\n\\begin{verbatim}\n% kept \\eb{kept}\n"
            "\\end{verbatim}\ninline \\iffalse x\\fi{} stays\nA note \\eb{} and \\eb{} and \\eb{#1}, \\verb|\\eb{shown}| \\eb{}.\n"
            "\\iffalse\nunclosed\n")
    text, found = arxiv.strip_source(source, {"eb": "EB"})
    if text != want or found != {"comments": 4, "hidden": 2, "notes": 2}:
        fail(f"the arXiv package's sources: {text!r}, {dict(found)}")
    own = arxiv.strip_source("a\n\\begin{comment}\nshown\n\\end{comment}\n", comment_env=False)[0]
    closed = arxiv.strip_source("a\n\\begin{comment}\ngone\n\\end{comment}\nb\n")[0]
    if own != "a\n\\begin{comment}\nshown\n\\end{comment}\n" or closed != "a\nb\n":
        fail(f"comment environments in the arXiv package: the sources' own {own!r}, the comment package's {closed!r}")
    # todonotes: bare \todo, \todo{m}, braced brackets in options, and \missingfigure lose their text while \verb and wrapper defs stay.
    todo_src = ("\\newcommand{\\ab}[1]{\\todo[color=blue]{AB: #1}}\n"
                "Hi \\todo{secret note}, \\todo{m}, \\todo[caption={Draft [v2]}]{private text}, "
                "\\missingfigure[figwidth=6cm]{missing}, \\verb|\\todo{kept}| and \\ab{wrapped}.\n")
    todo_want = ("\\newcommand{\\ab}[1]{\\todo[color=blue]{AB: #1}}\n"
                 "Hi \\todo{}, \\todo{}, \\todo[caption={Draft [v2]}]{}, "
                 "\\missingfigure[figwidth=6cm]{}, \\verb|\\todo{kept}| and \\ab{}.\n")
    todo_out, todo_counts = arxiv.strip_source(todo_src, {"ab": "AB"}, todonotes=True)
    if todo_out != todo_want or todo_counts != {"notes": 5}:
        fail(f"todonotes stripping in arXiv package: {todo_out!r}, {dict(todo_counts)}")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        pdf = b"%%PDF-1.5\n1 0 obj << /CreationDate (D:%s) >> endobj\ntrailer << /ID [<%s> <%s>] >>\n"
        put_bytes(os.path.join(tmp, "a.pdf"), pdf % (b"20261107120000Z", b"ab" * 16, b"cd" * 16))
        put_bytes(os.path.join(tmp, "b.pdf"), pdf % (b"20250101000000Z", b"12" * 16, b"34" * 16))
        put_bytes(os.path.join(tmp, "c.pdf"), pdf.replace(b"1 0 obj", b"2 0 obj") % (b"20250101000000Z", b"12" * 16, b"34" * 16))
        put(os.path.join(tmp, "main.tex"), "\\documentclass{article}\n")
        os.makedirs(os.path.join(tmp, "build"))
        old = arxiv.arxiv_package(tmp, "main")
        put_bytes(os.path.join(tmp, "build", "main-arxiv.tar.gz"), b"")
        made = arxiv.arxiv_package(tmp, "main")
        same, other = (arxiv.pdf_difference(os.path.join(tmp, "a.pdf"), os.path.join(tmp, n)) for n in ("b.pdf", "c.pdf"))
    if same is not None or not other or old is not None or not made or not made[2].endswith("build/main-arxiv.tar.gz"):
        fail(f"comparing the arXiv package's PDF: dates and IDs apart {same!r}, otherwise {other!r};"
             f" the package the viewer made: {old}, {made}")
    paths = ("\\input{/data/u/a.tex} /scratch/u/b.pdf (/mnt/d/c) data/d.csv ./data/e ../mnt/f figures/data/g"
             " https://example.org/data/h \\texttt{repo}/data/i")
    if [m.group(0) for m in arxiv.PERSONAL_PATH_RE.finditer(paths)] != ["/data/u/a.tex", "/scratch/u/b.pdf", "/mnt/d/c)"]:
        fail(f"the personal paths the arXiv check finds: {[m.group(0) for m in arxiv.PERSONAL_PATH_RE.finditer(paths)]}")
    ok("the arXiv package's sources lose their comments (a trailing one keeps its %), whole-line hidden blocks and their notes'"
       " text, not what TeX reads verbatim; its PDF is compared dates and IDs aside; the arXiv check reads the package made;"
       " absolute paths under the usual mounts are personal, relative ones are not")


def completion_checks():
    """What the source pane completes (editor.label_lines, bib_completions): labels outside comments with their lines
    and the line around them, and a .bib file's keys with their titles, braced or quoted, and lines, without @string
    and the like; 15,000 entries in well under a second."""
    from latex_workbench import editor, latex
    labels, around = editor.label_lines("a\n% \\label{gone}\n\\label{one} % \\label{two}\n\\caption{A plot.}\n\\label{three}\n", True)
    keys = editor.bib_completions(latex.bib_entries('@string{x="y"}\n@misc{a, title = "Quoted {T}itle", year=1}\n@book{ b ,\n'
                                                    ' author={Z}}\n@article(c, title={A {Nested} Title},\n)\n'))
    if (labels != [("one", 3), ("three", 5)] or around != {"one": "\\label{one}", "three": "\\caption{A plot.}"}
            or keys != [{"key": "a", "title": "Quoted Title", "line": 2}, {"key": "b", "title": "", "line": 3},
                        {"key": "c", "title": "A Nested Title", "line": 5}]):
        fail(f"the source pane's completions: labels {labels} {around}, keys {keys}")
    big = "".join(f"@article{{key{i},\n  title={{Title {i}}},\n  year={{2020}}\n}}\n" for i in range(15000))
    began = time.monotonic()
    if len(editor.bib_completions(latex.bib_entries(big))) != 15000 or time.monotonic() - began > 1:
        fail(f"a .bib file of 15,000 entries took {time.monotonic() - began:.1f} s to read for completion")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-bib-check-") as root:  # (the same reading, for SyncTeX and the checks)
        put(os.path.join(root, "refs", "refs.bib"), "@string{s = {x}}\n@misc{\n  first,\n title={One}}\n@book{second, title={Two}}\n")
        put(os.path.join(root, "b.bib"), "@misc{other, title={Other}}\n")
        if latex.find_bib_entry(root, "second") != (os.path.join("refs", "refs.bib"), 5) or latex.find_bib_entry(root, "first") != (
                os.path.join("refs", "refs.bib"), 2) or latex.find_bib_entry(root, "s") or latex.find_bib_entry(root, "nothing"):
            fail(f"find_bib_entry: {latex.find_bib_entry(root, 'second')} {latex.find_bib_entry(root, 'first')}")
        time.sleep(0.01)
        put(os.path.join(root, "b.bib"), "@misc{other, title={Other}}\n@misc{later, title={Later}}\n")
        if latex.find_bib_entry(root, "later") != ("b.bib", 2):
            fail("find_bib_entry did not read a changed .bib file again")
    raw = latex.bib_entries("@misc{e, title = {A \\emph{Great}  Paper}}")[0]["fields"]["title"]
    if raw != "A \\emph{Great} Paper" or latex.unbraced(raw) != "A \\emphGreat Paper":  # (the checks strip commands from it)
        fail(f"a field's value as written: {raw!r}")
    ok("the source pane completes labels outside comments and a .bib file's keys with their titles, quickly; SyncTeX"
       " finds an entry with the same reading")


def assets_checks():
    """The paper's figures, which the source pane completes in \\includegraphics (sources.project_assets): images and
    PDFs in the paper's folders, not in the paper root (a PDF there), build/, dot folders, or through a link out of the
    paper; at most ASSETS_LIMIT, the walk stopping there; a list a few seconds old does until invalidate_assets."""
    from latex_workbench import sources
    with tempfile.TemporaryDirectory(prefix="latex-workbench-assets-") as root, tempfile.TemporaryDirectory() as elsewhere:
        for rel in ("figures/plot.pdf", "figures/sub/photo.PNG", "logo.png", "main.pdf", "build/figures/x.png",
                    ".hidden/y.png", "figures/.z.png", "figures/notes.txt", "a/b/c/d/deep.png", "a/b/c/d/e/deeper.png"):
            put_bytes(os.path.join(root, rel), b"x")
        put_bytes(os.path.join(elsewhere, "secret.png"), b"x")
        os.symlink(elsewhere, os.path.join(root, "linked"))
        os.symlink(os.path.join(elsewhere, "secret.png"), os.path.join(root, "figures", "out.png"))
        server = fake_server(root)
        found = [a["path"] for a in sources.project_assets(server)]
        want = ["a/b/c/d/deep.png", "figures/plot.pdf", "figures/sub/photo.PNG", "logo.png"]
        if found != want:
            fail(f"the paper's figures: {found}, not {want}")
        put_bytes(os.path.join(root, "figures", "new.png"), b"x")
        if "figures/new.png" in [a["path"] for a in sources.project_assets(server)]:
            fail("the paper's figures were looked for again within their few seconds")
        sources.invalidate_assets(server)
        if "figures/new.png" not in [a["path"] for a in sources.project_assets(server)]:
            fail("invalidate_assets did not make the figures be looked for again")
        for i in range(sources.ASSETS_LIMIT + 50):
            put_bytes(os.path.join(root, "many", f"{i:03}.png"), b"x")
        put_bytes(os.path.join(root, "past", "it.png"), b"x")  # (a folder after the one where the limit is reached)
        walked, walk = [], os.walk
        sources.os.walk = lambda *a, **k: (walked.append(step) or step for step in walk(*a, **k))
        try:
            sources.invalidate_assets(server)
            many = sources.project_assets(server)
        finally:
            sources.os.walk = walk
        if len(many) != sources.ASSETS_LIMIT or any(step[0].endswith(os.sep + "past") for step in walked):
            fail(f"past ASSETS_LIMIT figures: {len(many)} listed, the walk went on to {[w[0] for w in walked][-3:]}")
    ok("the source pane completes the paper's figures (not a root PDF, build/, dot folders or links out), at most"
       f" {sources.ASSETS_LIMIT}, the walk stopping there; the list is kept a few seconds, or until invalidated")


def search_checks():
    """Search in the sources (editor.search_request): the first match of each line (shown from a little before it on
    a long line), case-insensitive unless asked, as a regular expression only outside shared mode (with $ at the line's
    end, before a \\r), at most SEARCH_LIMIT matches; places in UTF-16 units, as the editor counts."""
    from latex_workbench import config, editor
    with tempfile.TemporaryDirectory(prefix="latex-workbench-search-") as root:
        put(os.path.join(root, "main.tex"), "\\documentclass{article}\r\n\\begin{document}\r\nAlpha beta. alpha\r\n\\input{sec}\r\n\\end{document}\r\n")
        put(os.path.join(root, "sec.tex"), "axb and a.b\n\U0001d6fc astral\n" + "word " * 80 + "needle\n" + "line\n" * 300)
        server = fake_server(root)
        search = lambda **q: editor.search_request(server, {k: [v] for k, v in q.items()})
        code, found = search(q="alpha")
        if code != 200 or found["matches"] != [{"file": "main.tex", "line": 3, "col": 0, "len": 5, "text": "Alpha beta. alpha", "at": 0}]:
            fail(f"search for alpha: {code} {found}")
        if search(q="alpha", case="1")[1]["matches"][0]["col"] != 12:
            fail(f"a case-sensitive search: {search(q='alpha', case='1')}")
        for shared, want in ((False, ["a b", "axb"]), (True, ["a.b"])):
            with patched(config, SHARED=shared):
                hits = [m["text"][m["at"]:m["at"] + m["len"]] for m in search(q="a.b", regex="1")[1]["matches"]]
            if hits != want:
                fail(f"search for a.b as a regular expression ({'shared' if shared else 'not shared'}): {hits}")
        if [(m["col"], m["at"], m["len"]) for m in search(q="astral")[1]["matches"]] != [(3, 3, 6)]:
            fail(f"search after a character outside the BMP (two UTF-16 units): {search(q='astral')}")
        far = search(q="needle")[1]["matches"]
        if [(m["col"], m["text"][:1], m["text"][m["at"]:m["at"] + m["len"]]) for m in far] != [(400, "…", "needle")]:
            fail(f"search for a word far into a long line: {far}")
        if [(m["file"], m["line"]) for m in search(q="article}$", regex="1")[1]["matches"]] != [("main.tex", 1)]:
            fail(f"search for article}}$ in a file with \\r\\n line ends: {search(q='article}$', regex='1')}")
        code, found = search(q="line")
        if len(found["matches"]) != editor.SEARCH_LIMIT or not found["truncated"] or search(q="(", regex="1")[0] != 400:
            fail(f"search for a word on 300 lines: {len(found['matches'])} matches (truncated: {found['truncated']})")
    ok("search in the sources finds each line's first match, case-insensitive unless asked, a regular expression only"
       f" outside shared mode, at most {editor.SEARCH_LIMIT} matches")


LOG = r"""This is pdfTeX, Version 3.141592653-2.6-1.40.25 (TeX Live 2024) (preloaded format=pdflatex)  14 APR 2026 12:00
entering extended mode
({root}/main.tex
LaTeX2e <2023-11-01>
(/usr/share/texlive/texmf-dist/tex/latex/base/article.cls
Document Class: article 2023/05/17 v1.4n Standard LaTeX document class
Package foo Warning: a package's own warning on input line 99.
(/usr/share/texlive/texmf-dist/tex/latex/base/size10.clo))
2026-04-14 12:00: a timestamp
bar.sty:12: a package's message
main.tex.bak:3: not a source file
(./sec/intro.tex
LaTeX Warning: Reference `x' on page 1 undefined on input line 7.
Overfull \hbox (12.0pt too wide) in paragraph at lines 3--9
[]\OT1/cmr/m/n/10 text (with an unbalanced parenthesis (and another

./sec/intro.tex:11: Undefined control sequence.
l.11 \foo
./sec/intro.tex:12: Missing ) inserted.
)
("./sec/related work.tex"
LaTeX Warning: Citation `y' on page 1 undefined on input line 4.
)
Package hyperref Warning: Token not allowed in a PDF string (Unicode):
(hyperref)                removing `math shift' on input line 20.
Package biblatex Warning: Conflicting options (see the manual,
(biblatex)                section 3.1) on input line 42.
main.tex:99999999999999999999: a line number far too long

build/main-live.aux:3: in the build folder
.hidden.tex:2: a dot file
../outside.tex:1: outside the paper
Underfull \hbox (badness 10000) in paragraph at lines 21--21
[]

)
Output written on build/main-live.pdf (1 page). See {real}/build and {root}.
"""


def logs_checks():
    """The build's log for editors (logs.read_log, build_logs): errors only where their file:line names a source file
    of the paper (not a timestamp, a package's message, a file in build/, a dot file or one outside the paper),
    warnings and boxes in the file TeX's log opened last (none in a package), a package's wrapped warning as one; the
    paper's folder as ./ in the raw log, also once links are resolved; the build's own errors after the log's; only
    the log's end is read, and a log parsed once until it changes."""
    from latex_workbench import config, logs
    with tempfile.TemporaryDirectory(prefix="latex-workbench-logs-") as tmp:
        real = os.path.join(tmp, "real")
        root = os.path.join(tmp, "paper")  # (a link to real: the log may name either)
        for name in ("main.tex", "sec/intro.tex", "sec/related work.tex", ".hidden.tex", "build/main-live.aux", "main.tex.bak"):
            put(os.path.join(real, name), "x\n")
        put(os.path.join(tmp, "outside.tex"), "x\n")
        os.symlink(real, root)
        server = fake_server(root, shared={"status": None})
        log = os.path.join(real, config.BUILD, "main-live.log")
        put(log, LOG.format(root=root, real=real))
        put(os.path.join(real, config.BUILD, "main-live.status.json"),
            '{"ok": false, "time": "12:00:00", "durationMs": 1234, "errors": [{"file": "sec/intro.tex", "line": 11,'
            ' "msg": "Undefined control sequence."}, {"file": null, "line": null, "msg": "a bibtex failure"}]}')
        found = logs.build_logs(server, "main.pdf")
        place = lambda d: (d["severity"], d["kind"], d["file"], d["line"])
        if [place(e) + (e["msg"],) for e in found["errors"]] != [("error", "error", "sec/intro.tex", 11, "Undefined control sequence."),
                                                                  ("error", "error", "sec/intro.tex", 12, "Missing ) inserted."),
                                                                  ("error", "error", None, None, "a bibtex failure")]:
            fail(f"the log's errors: {found['errors']}")
        want = [("warning", "warning", None, None), ("warning", "warning", "sec/intro.tex", 7),
                ("warning", "overfull", "sec/intro.tex", 9), ("warning", "warning", "sec/related work.tex", 4), ("warning", "warning", "main.tex", 20), ("warning", "warning", "main.tex", 42),
                ("info", "underfull", "main.tex", 21)]
        if [place(w) for w in found["warnings"]] != want or "removing `math shift'" not in found["warnings"][4]["msg"]:
            fail(f"the log's warnings: {[place(w) + (w['msg'][:40],) for w in found['warnings']]}")
        if root in found["raw"] or real in found["raw"] or "See ./build and ." not in found["raw"] or "(./main.tex" not in found["raw"]:
            fail(f"the raw log shows the paper's folder: {found['raw'][-200:]!r}")
        if (found["ok"], found["durationMs"], found["truncated"]) != (False, 1234, False):
            fail(f"the log's build: {found['ok']} {found['durationMs']} {found['truncated']}")
        parse, calls = logs.parse_log, []
        with patched(logs, parse_log=lambda *a: (calls.append(1), parse(*a))[1]):
            again = logs.build_logs(server, "main.pdf")
            if calls or again["warnings"] != found["warnings"]:
                fail("the log is parsed again while it is unchanged")
            filler = "".join(f"(./sec/intro.tex [{i}] line {i} of a long log)\n" for i in range(200_000))
            put(log, LOG.format(root=root, real=real) + filler + "./main.tex:5: Missing $ inserted.\n")
            t0 = time.monotonic()
            big = logs.build_logs(server, "main.pdf")
            took = time.monotonic() - t0
        if not calls or os.path.getsize(log) < 2 * logs.PARSE_LIMIT or not big["truncated"] or len(big["raw"]) > logs.RAW_TAIL:
            fail(f"a changed log is parsed again, and only its end: {len(calls)} parses, {os.path.getsize(log)} bytes,"
                 f" truncated {big['truncated']}, {len(big['raw'])} characters of it sent")
        if [place(e) for e in big["errors"]][:1] != [("error", "error", "main.tex", 5)] or took > 5:
            fail(f"the end of a long log: {big['errors'][:2]} in {took:.1f} s")
        put(log, "x" * (logs.RAW_TAIL + 10) + "\n" + "y" * (logs.RAW_TAIL + 10) + "\n")
        if not logs.build_logs(server, "main.pdf")["raw"].startswith("y"):
            fail("the end of a log whose last line is longer than what is sent is sent empty")
        from latex_workbench import latex_report
        with patched(latex_report, BUILD=os.path.join(real, config.BUILD)):
            began = os.path.join(latex_report.BUILD, "main-live.began")
            put(began, "run\n")
            os.utime(began, (time.time() - 3, time.time() - 3))
            took = latex_report.run_duration("main-live")
            again = latex_report.run_duration("main-live")
        with open(os.path.join(PACKAGE, "latexmkrc")) as f:
            first_pass = "[ -s $build/%R.began ] || echo run > $build/%R.began;" in f.read()
        if not (took and 3000 <= took < 6000) or again is not None or os.path.getsize(began) or not first_pass:
            fail(f"a run's time, from its first pass on: {took} ms, then {again}; latexmkrc marks the first pass: {first_pass}")
        many = "(./main.tex\n" + "".join(f"LaTeX Warning: Reference `r{n}' undefined on input line {n}.\n" for n in range(300))
        many += "Overfull \\hbox (9.0pt too wide) in paragraph at lines 3--4\n[] x\n\n)\n"
        _, warned = logs.parse_log(many, root)  # (as the checks' Overfull lines read it: boxes counted apart)
        if not any(w["kind"] == "overfull" and w["file"] == "main.tex" and w["line"] == 4 for w in warned):
            fail("an overfull box after 300 other warnings is not in the log's warnings")
    ok("the build's log: errors only in the paper's source files, warnings and boxes in the file they are in (each"
       " counted apart), the paper's folder as ./, only the end of a long log read, and a log parsed once until it"
       " changes; a build is timed from its first pass")


def presence_checks():
    """Who has the paper open (status.presence_request, presence): a page is listed with the file it has open only if
    the editor opens that file, and its line clamped; it drops out after PRESENCE_TTL, or as it leaves (which looks nothing else up); a user has at
    most PRESENCE_TABS pages listed and the list at most PRESENCE_LIMIT, without crowding out pages already there; the
    list names users and pages by opaque keys (no ids or roles), says which are the asker's, and reading it changes
    nothing."""
    from latex_workbench import status
    with tempfile.TemporaryDirectory(prefix="latex-workbench-presence-") as root:
        put(os.path.join(root, "main.tex"), "\\documentclass{article}\\begin{document}\\input{sec}\\end{document}\n")
        put(os.path.join(root, "sec.tex"), "x\n")
        put(os.path.join(root, "notes.txt"), "x\n")
        server = fake_server(root, git_name="Owner Example")
        ed = {"id": "ed", "name": "Eden Doyle", "role": "editor"}
        tk = {"id": "tk", "name": "Toni Kay", "role": "editor"}
        owner = {"id": "owner", "name": None, "role": "owner"}
        say = lambda user, **req: status.presence_request(server, req, user)
        code, answer = say(ed, tab="a1", open="sec.tex", line=7)
        if code != 200 or not isinstance(answer.get("tab"), str) or answer["tab"] in ("a1", "ed"):
            fail(f"POST presence: {code} {answer}")
        for req, want in (({"open": "notes.txt", "line": 3}, (None, None)), ({"open": "../main.tex", "line": 3}, (None, None)),
                          ({"open": "sec.tex", "line": 0}, ("sec.tex", 1)), ({"open": "sec.tex", "line": 10**12}, ("sec.tex", status.PRESENCE_LINE)),
                          ({"open": "sec.tex", "line": "7"}, ("sec.tex", None)), ({"open": "sec.tex", "line": True}, ("sec.tex", None)),
                          ({"open": None, "line": 5}, (None, None)), ({"open": ["sec.tex"]}, (None, None))):
            say(tk, tab="b1", **req)
            got = next((p["file"], p["line"]) for p in status.presence(server, ed) if p["name"] == "Toni Kay")
            if got != want:
                fail(f"POST presence with {req}: listed at {got}, not {want}")
        for tab in ("", "x" * 65, "a b", "a/b", None, 7):
            if say(tk, tab=tab)[0] != 400:
                fail(f"POST presence with the page name {tab!r} was taken")
        listed = status.presence(server, ed)
        if any(set(p) != {"user", "tab", "name", "file", "line", "you"} or {p["user"], p["tab"]} & {"ed", "tk", "a1", "b1"}
               for p in listed) or "editor" in json.dumps(listed):
            fail(f"the presence list shows more than names, keys and places (an id or a role?): {listed}")
        if [p["you"] for p in listed] != [True, False] or [p["you"] for p in status.presence(server, tk)] != [False, True]:
            fail(f"the presence list doesn't say which pages are the asker's: {listed}")
        say(owner, tab="o1")
        if not any(p["name"] == "Owner Example" for p in status.presence(server, ed)):
            fail("the owner of a preview without a users file is not listed by their git name")
        before = {k: dict(v) for k, v in server.presence.items()}
        for entry in server.presence.values():
            entry["seen"] -= status.PRESENCE_TTL + 1  # (all quiet for longer than the TTL)
        aged = {k: dict(v) for k, v in server.presence.items()}
        if status.presence(server, ed) or {k: dict(v) for k, v in server.presence.items()} != aged or len(aged) != len(before):
            fail("reading the presence list changed the table, or listed pages that went quiet")
        say(ed, tab="a1", open="sec.tex", line=2)
        if [p["name"] for p in status.presence(server, tk)] != ["Eden Doyle"] or len(server.presence) != 1:
            fail(f"pages that went quiet stay in the table after a POST: {server.presence}")
        with patched(status, editable_files=lambda *a, **k: fail("POST presence (leaving) looked up the editor's files")):
            say(ed, tab="a1", leave=True, open="sec.tex", line=3)
        if status.presence(server, tk) or server.presence:
            fail("a page that left is still listed")
        for i in range(status.PRESENCE_TABS):
            if say(ed, tab=f"t{i}")[0] != 200:
                fail(f"page {i + 1} of a user was not listed")
        code, answer = say(ed, tab="extra")
        if code != 429 or "of each user" not in answer.get("error", "") or say(ed, tab="t0", open="sec.tex", line=4)[0] != 200 \
                or say(tk, tab="b1")[0] != 200:
            fail(f"a user past {status.PRESENCE_TABS} pages: another of theirs is listed ({code} {answer}), or one already listed"
                 " or someone else is not")
        if len(server.presence) != status.PRESENCE_TABS + 1:
            fail(f"the presence table after a user's pages reached the cap: {len(server.presence)} entries")
        with patched(status, PRESENCE_LIMIT=len(server.presence)):
            code, answer = say(owner, tab="o2")
            if code != 429 or "of each user" in answer.get("error", "") or say(tk, tab="b1", open="sec.tex", line=1)[0] != 200:
                fail(f"a full presence table takes a new page, or says why not as if the user had too many ({code} {answer}),"
                     " or refuses one already listed")
    ok(f"presence: a page lists only a file the editor opens, its line clamped; it drops out when quiet (reading the list"
       f" changes nothing) or as it leaves; at most {status.PRESENCE_TABS} pages per user, a capped list, nothing crowded out;"
       f" names and opaque keys, no ids or roles")


def connection_cap_checks():
    """Every server (an instance's, a shared one's, the hub's) takes at most DualStackServer.CONNECTIONS connections
    at once: past that, it closes a new one at once, and takes new ones again as the others end; as many may wait to be
    taken (a burst of them is not reset). It starts without looking its address's name up (http.server's
    socket.getfqdn), which can take a minute on macOS."""
    import http.server
    import socket
    from latex_workbench import hub, web
    if not (issubclass(hub.HubServer, web.DualStackServer) and issubclass(web.LoopbackServer, web.DualStackServer)
            and web.DualStackServer.CONNECTIONS == 64):
        fail("not every server of latex-workbench keeps to the connection cap")
    if web.DualStackServer.request_queue_size < web.DualStackServer.CONNECTIONS:  # (where a full queue resets: a burst)
        fail(f"a server queues {web.DualStackServer.request_queue_size} connections to be taken, fewer than it takes at once")

    class Quiet(http.server.BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self):
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    with patched(socket, getfqdn=lambda *a: fail("a server looks its address's name up as it starts (slow on macOS)")):
        server = type("Capped", (web.DualStackServer,), {"CONNECTIONS": 2, "daemon_threads": True})(("::", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port, held = server.server_address[1], []
    try:
        for _ in range(2):  # (two idle connections hold both slots)
            held.append(socket.create_connection(("127.0.0.1", port), timeout=5))
        time.sleep(0.3)
        third = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            third.sendall(b"GET / HTTP/1.0\r\n\r\n")
            dropped = third.recv(100) == b""
        except ConnectionResetError:  # (macOS resets a connection closed with the request unread)
            dropped = True
        third.close()
        for s in held:
            s.close()
        wait_for("the slots to free", lambda: server.slots._value == 2, timeout=10, step=0.1)
        fourth = socket.create_connection(("127.0.0.1", port), timeout=5)
        fourth.sendall(b"GET / HTTP/1.0\r\n\r\n")
        answered = fourth.recv(100).startswith(b"HTTP/1.0 204")
        fourth.close()
    finally:
        server.shutdown()
        server.server_close()
    if not dropped or not answered:
        fail(f"a server at its connection cap: the next connection {'was dropped' if dropped else 'was served'}, and once"
             f" the others ended, a new one {'was' if answered else 'was not'} served")
    # Control: DualStackServer binds a free explicit port, and ignores non-EADDRINUSE probe errors (e.g. missing ::1).
    import errno
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as free_probe:
        free_probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        free_probe.bind(("::", 0))
        free_port = free_probe.getsockname()[1]
    real_socket = socket.socket

    class NoV6Loopback(real_socket):
        def bind(self, addr):
            if self.family == socket.AF_INET6 and addr[0] == "::1":
                raise OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")
            return super().bind(addr)

    with patched(web.sys, platform="darwin"), patched(web.socket, socket=NoV6Loopback):
        ctl = web.DualStackServer(("::", free_port), Quiet)
        ctl.server_close()
    # Collision: binding (::, port) must raise EADDRINUSE when another listener holds 127.0.0.1, 0.0.0.0 or ::1.
    for family, addr, v6only in ((socket.AF_INET, "127.0.0.1", False), (socket.AF_INET, "0.0.0.0", False),
                                 (socket.AF_INET6, "::1", True)):
        with socket.socket(family, socket.SOCK_STREAM) as other:
            if v6only:
                other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            other.bind((addr, 0))
            other.listen(1)
            busy = other.getsockname()[1]
            try:
                dup = web.DualStackServer(("::", busy), Quiet)
            except OSError as e:
                if e.errno != errno.EADDRINUSE:
                    fail(f"DualStackServer on busy {addr}:{busy} raised errno {e.errno}, not EADDRINUSE: {e}")
                continue
            dup.server_close()
            fail(f"DualStackServer bound (::, {busy}) while another listener already held {addr}:{busy}")
    ok("every server takes at most 64 connections at once, dropping new ones past that, and takes them again as others end;"
       " it starts without looking its address's name up, binds a free port even without ::1, and refuses a busy port with EADDRINUSE")


def header_deadline_checks():
    """Every server reads a request's line and headers within BaseHandler.HEADER_DEADLINE seconds, however slowly they
    trickle in (a byte now and then would otherwise hold a connection for ever), then closes the connection without an
    answer; a request sent at once is answered, and a body may take longer than the deadline (only the socket's own
    timeout bounds it)."""
    import socket
    from latex_workbench import web
    if web.BaseHandler.HEADER_DEADLINE != 10:
        fail(f"BaseHandler.HEADER_DEADLINE is {web.BaseHandler.HEADER_DEADLINE}, not 10 s")

    class Quick(web.BaseHandler):
        HEADER_DEADLINE = 1

        def do_GET(self):
            self.send_json(204 if self.path == "/" else 404, {})

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_json(200, {"read": len(body)})

    server = type("Deadline", (web.DualStackServer,), {"daemon_threads": True})(("::", 0), Quick)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as slow:
            began, closed = time.monotonic(), False
            try:
                for byte in b"GET / HTTP/1.0\r\nX-Slow: " + b"y" * 40:
                    slow.sendall(bytes([byte]))
                    time.sleep(0.2)
            except OSError:
                closed = True  # (reset: closed by the server)
            slow.settimeout(5)
            try:
                closed = closed or slow.recv(100) == b""
            except OSError:
                closed = True
            took = time.monotonic() - began
        with socket.create_connection(("127.0.0.1", port), timeout=5) as quick:
            quick.sendall(b"GET / HTTP/1.0\r\n\r\n")
            answered = quick.recv(100).startswith(b"HTTP/1.0 204")
        with socket.create_connection(("127.0.0.1", port), timeout=10) as body:
            body.sendall(b"POST /x HTTP/1.0\r\nContent-Length: 8\r\n\r\n")
            for byte in b"12345678":
                body.sendall(bytes([byte]))
                time.sleep(0.25)
            reply = body.recv(1000)
    finally:
        server.shutdown()
        server.server_close()
    if not closed or took > 4:
        fail(f"a request whose headers trickle in past the deadline (1 s here) was {'closed after' if closed else 'still open after'}"
             f" {took:.1f} s")
    if not answered or b'{"read": 8}' not in reply:
        fail(f"with the header deadline, a request sent at once was {'' if answered else 'not '}answered, and a body slower"
             f" than the deadline got {reply[:200]!r}")
    ok("every server takes a request's line and headers within 10 s however slowly they come, while a body may take longer")


def missing_source_checks():
    """A source that the last build read and that is gone since (renamed or removed in the Files tab) is left out of
    the files the requests read (files.project_tex_files), so the checks (with an anonymous author block, which reads
    each one for names), the margin notes and the arXiv check answer rather than fail until the next build."""
    from latex_workbench import checks, config, files, notes
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(config, SHARED=False):
        root = os.path.join(tmp, "paper")
        put(os.path.join(root, "main.tex"), "\\newcommand{\\eb}[1]{\\todotxt{#1}}\n\\begin{document}\nSome words. \\eb{a note}\n"
                                           "\\input{gone}\n\\end{document}\n")
        fls = os.path.join(root, "build", "main-live.fls")
        put(fls, f"PWD {root}\nINPUT main.tex\nINPUT gone.tex\n")
        put(os.path.join(root, "main.pdf"), "%PDF-1.5\n")
        put(os.path.join(root, "build", "clean", "main-clean.synctex.gz"), "not gzip")
        if [os.path.basename(p) for p in files.project_tex_files(root, fls)] != ["main.tex"]:
            fail(f"files.project_tex_files lists a source that is gone: {files.project_tex_files(root, fls)}")
        server = fake_server(root, checks={}, checks_running={}, checks_lock=threading.Lock(), shared=None, no_build=True,
                             latexmk=None)
        try:
            notes.margin_notes(root, "main.pdf")
            with patched(checks, pdf_pages_text=lambda pdf: ["Anonymous Authors\nSome words."]):
                found = checks.checks(server, "main.pdf")
        except OSError as e:
            return fail(f"a source the last build read, gone since, fails a request: {type(e).__name__}: {e}")
        if not any(c["title"] == "Anonymity" and c["level"] != "info" for c in found):
            fail(f"the checks did not look at the anonymous author block: {[c['title'] for c in found]}")
    ok("a source the last build read and that is gone since is left out of the checks, the margin notes and the arXiv check")


def note_display_checks():
    """What the viewer shows of a note (notes.notes): its text as typeset, in full, while what editing and resolving
    match stays the source as written; and each note macro's color (notes.note_authors), the one its definition sets,
    as CSS (notes.css_color): xcolor's models, base, dvips and svg names, mixes, todonotes options, redefinitions and
    the paper's own names, else none; plus brace_group/enclosing_group backslash parity, \\\\% comments and nested \\iffalse."""
    from latex_workbench import config, latex, note_writer, notes
    # brace_group / enclosing_group with \\} and trailing \, and \\% comment stripping
    if latex.brace_group(r"\ab{first line\\} rest", 3) != (r"first line\\", 17) \
            or latex.brace_group(r"{a}\\", 0) != ("a", 3) \
            or latex.brace_group(r"\ab{escaped \} brace}", 3) != (r"escaped \} brace", 21):
        fail("brace_group mishandles \\\\} or trailing backslash")
    if note_writer.enclosing_group(r"{\textbf{line\\} outside}", 0, 18) != 0:
        fail("enclosing_group mishandles \\\\}")
    stripped = latex.strip_comments(r"line1 \\% \ab{commented}")
    if stripped != r"line1 \\":
        fail(f"strip_comments missed \\\\%: {stripped!r}")
    if len(latex.blank_comments(r"a \\% bc")) != len(r"a \\% bc") or "%" in latex.blank_comments(r"a \\% bc"):
        fail("blank_comments mishandles \\\\%")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        src = os.path.join(tmp, "p.tex")
        put(src, "\\eb{hello}\n")
        for bad in (r"foo\\%bar", "line1\r\n\r\nline2"):
            code, _ = note_writer.change_note(src, "p.tex", "\\eb{hello}\n", 1, "eb", "edit",
                                              {"tex": "hello", "latex": bad}, {"eb": "EB"})
            if code != 400:
                fail(f"change_note accepted {bad!r} (status {code})")
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp:
        long = " ".join(["word"] * 150)
        put(os.path.join(tmp, "main.tex"), "\\newcommand{\\todotxt}[1]{#1}\\definecolor{mine}{RGB}{10,200,30}\n"
            "%% latex-workbench: notes \\gt\n"
            "\\newcommand{\\ad}[1]{\\todotxt{\\textcolor{Emerald}{[\\textbf{AD:} #1]}}}\n"
            "\\newcommand{\\be}[1]{\\todotxt{{\\color{mine!50}[\\textbf{BE:} #1]}}}\n\\newcommand{\\cy}[1]{\\todotxt{[\\textbf{CY:} #1]}}\n"
            "\\definecolor{blue}{RGB}{0,0,0}\\definecolor{blue}{RGB}{20,150,30}\\providecolor{red}{RGB}{0,0,0}\n"
            "\\providecolor{fresh}{HTML}{0A0B0C}\\providecolor{fresh}{HTML}{FFFFFF}\\newcommand{\\dz}[1]{\\todotxt{\\textcolor{blue}{#1}}}\n"
            "\\newcommand{\\ey}[1]{\\todotxt{\\textcolor{red}{#1}}}\\newcommand{\\fx}[1]{\\todotxt{\\textcolor{fresh}{#1}}}\n"
            "\\newcommand{\\gt}[1]{\\todo[inline, color=Crimson!50]{GT: #1}}\n"
            "\\newcommand{\\hx}[1]{\\todotxt{\\textcolor{red}{#1}}}\\renewcommand{\\hx}[1]{\\todotxt{\\textcolor{SteelBlue}{#1}}}\n"
            "Text \\ad{``Why'' $k$--means~here?} and \\be{%s} \\cy{50\\%%}.\n" % long)
        put(os.path.join(tmp, config.BUILD, "main-live.fls"), f"PWD {tmp}\nINPUT main.tex\n")
        found = {n["macro"]: n for n in notes.notes(tmp, "main.pdf")}
        ad = found.get("ad", {})
        if ad.get("text") != "“Why” k–means here?" or ad.get("tex") != "``Why'' $k$--means~here?" or ad.get("plain") is not None:
            fail(f"a note's text is not as typeset, or what editing it matches is not its source: {ad}")
        if found.get("be", {}).get("text") != long or found.get("cy", {}).get("plain") != "50%":
            fail(f"a long note's text is cut, or a plain one's source misread: {found}")
        colors = {a["macro"]: a.get("color") for a in notes.note_authors(tmp, "main.pdf")}
        if colors != {"ad": "#00b1a0", "be": "#84e48e", "cy": None, "dz": "#14961e", "ey": "#ff0000", "fx": "#0a0b0c",
                      "gt": "#ee8a9e", "hx": "#4682b4"}:
            fail(f"the note macros' colors are {colors}, not those their definitions set")
        # margin_notes skips notes inside nested \iffalse ... \iftrue ... \fi ... \fi
        put(os.path.join(tmp, "main.tex"), "\\newcommand{\\todotxt}[1]{#1}\\newcommand{\\ad}[1]{\\todotxt{[AD: #1]}}\n"
            "\\iffalse outer \\iftrue inner \\fi \\ad{nested hidden} \\fi\nVisible \\ad{shown note}.\n")
        clean_dir = os.path.join(tmp, config.BUILD, "clean")
        os.makedirs(clean_dir, exist_ok=True)
        with gzip.open(os.path.join(clean_dir, "main-clean.synctex.gz"), "wb") as f:
            f.write(b"SyncTeX Version:1\nInput:1:main.tex\n{1\n}1\n")
        with patched(notes, synctex_points=lambda _: {(os.path.join(tmp, "main.tex"), 2): [(1, 100.0, 200.0)],
                                                      (os.path.join(tmp, "main.tex"), 3): [(1, 100.0, 220.0)]},
                     page_turns=lambda _: {}, layout=lambda *_: {"left": 72, "top": 72, "bottom": 720}):
            m_texts = [n["text"] for n in notes.margin_notes(tmp, "main.pdf")]
        if m_texts != ["shown note"]:
            fail(f"margin_notes leaked a note inside nested \\iffalse: {m_texts}")
    for model, spec, want in (("rgb", "0.1,0.5,0.2", "#1a8033"), ("RGB", "255,0,10", "#ff000a"), ("HTML", "00A0B0", "#00a0b0"),
                              ("gray", "0.5", "#808080"), ("cmyk", "1,0,1,0", "#00ab4f"), ("", "teal", "#008080"),
                              ("", "Cyan", "#00b9f2"), ("", "ForestGreen", "#129f57"),
                              ("", "NavyBlue", "#086fbd"), ("", "Crimson", "#dc143c"), ("", "SteelBlue", "#4682b4"),
                              ("", "blue!60!black", "#000099"), ("", "red!50", "#ff8080"),
                              ("", "-red", None), ("", "nosuch", None), ("rgb", "2,0,0", None), ("rgb", "1,0", None),
                              ("HTML", "zz", None), ("hsb", "1,1,1", None), ("", "red!x", None), ("", "red!nan", None),
                              ("", "red!150", None), ("cmyk", "0.5,0.5,0.5,-0.5", None), ("rgb", "nan,0,0", None),
                              ("", "!".join(["red", "50"] * 5 + ["red"]), None)):
        if notes.css_color(model, spec) != want:
            fail(f"css_color({model!r}, {spec!r}) is {notes.css_color(model, spec)!r}, not {want!r}")
    if notes.css_color("", "loop", {"loop": ("", "loop")}) is not None:
        fail("css_color of a color the paper defines as itself does not give up")
    ok("a note shows as typeset and in full, and editing it still matches its source as written; a note macro's color is"
       " the one its definition sets (xcolor's models, base, dvips and svg names, mixes, todonotes options, redefinitions,"
       " the paper's own, which \\definecolor may redefine), as CSS, else none; \\\\}, \\\\% and nested \\iffalse parse cleanly")

def tex_text_checks():
    """The plain text of a note or a caption (latex.tex_to_text) keeps the spaces after a control symbol (\\% and \\&:
    TeX skips those after a control word only), and drops a color's name (\\textcolor{red}{...}); the arXiv check says
    a small package's size in KB, not as 0.0 MB (arxiv.size_text)."""
    from latex_workbench import arxiv, latex
    for tex, want in (("50\\% \\& under\\_score", "50% & under_score"), ("\\textcolor{red}{[EB: Caption note.]}", "[EB: Caption note.]"),
                      ("\\textcolor [rgb]{1,0,0} {x} and \\color{blue}y", " x and y"), ("Fig.\\ 3 and \\LaTeX{} too", "Fig. 3 and  too"),
                      ("\\emph{one} \\unknown two", "one two"),
                      ("``Quoted'' -- and --- don't, Fig.~3, \\~{n}", "“Quoted” – and — don’t, Fig. 3, n"),
                      ("$k$-means, $\\alpha$ is $a \\leq b$, $\\Delta$Score, $$x^2$$, $p_1,\\dots,p_n$ and \\(x^2\\)",
                       "k-means, α is a ≤ b, ΔScore, x2, p1,…,pn and x2"),
                      ("\\$5 \\# 1 \\textasciitilde{}\\textasciicircum{}\\textbackslash{}", "$5 # 1 ~^\\")):
        if (found := latex.tex_to_text(tex, {})) != want:
            fail(f"tex_to_text({tex!r}) is {found!r}, not {want!r}")
    for size, want in ((0, "1 KB"), (12_345, "12 KB"), (999_000, "999 KB"), (1_000_000, "1.0 MB"), (23_460_000, "23.5 MB")):
        if arxiv.size_text(size) != want:
            fail(f"arxiv.size_text({size}) is {arxiv.size_text(size)!r}, not {want!r}")
    ok("a note's or caption's plain text keeps the spaces after \\% and \\& and drops a color's name, and shows quotes,"
       " dashes, ties and simple math as typeset; a small arXiv package's size is in KB")


def failed_answer_checks():
    """A request whose handler fails before it answers gets a 500 with a message (BaseHandler.answer_failure), which
    the viewer shows, rather than a connection closed without an answer, which the hub and the viewer take for a
    preview they can't reach; one that fails after its answer began gets nothing more."""
    import email
    import socket
    from latex_workbench import web
    for raw_hdr in ("Transfer-Encoding: chunked\r\n\r\n", "Transfer-Encoding: \r\nTransfer-Encoding: chunked\r\n\r\n"):
        chunked = email.message_from_string(raw_hdr)
        if web.content_length(chunked, 1000) != (None, 411):
            fail(f"content_length did not refuse Transfer-Encoding with 411: {web.content_length(chunked, 1000)}")

    class Failing(web.BaseHandler):
        def do_GET(self):
            if self.path == "/late":
                self.send_json(200, {"fine": True})
            raise ValueError("a bug")

        def log_message(self, *args):
            pass

    class Quiet(web.DualStackServer):
        daemon_threads = True

        def handle_error(self, request, client_address):  # (the traceback is expected here)
            pass

    server = Quiet(("::", 0), Failing)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    answers = {}
    try:
        for path in ("/early", "/late"):
            with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5) as conn:
                conn.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
                data = b""
                while chunk := conn.recv(65536):
                    data += chunk
                answers[path] = data
    finally:
        server.shutdown()
        server.server_close()
    head, _, body = answers["/early"].partition(b"\r\n\r\n")
    if not head.startswith(b"HTTP/1.0 500") and not head.startswith(b"HTTP/1.1 500") or b'"error"' not in body or b"a bug" in body:
        fail(f"a request whose handler failed before answering got {answers['/early'][:300]!r} (want a 500 with a message"
             " that doesn't say what failed)")
    if answers["/late"].count(b"HTTP/1.") != 1 or b'{"fine": true}' not in answers["/late"]:
        fail(f"a request whose handler failed after answering got {answers['/late'][:300]!r}")
    ok("a request whose handler fails before answering gets a 500 with a message, not a closed connection")


def in_flight_checks():
    """In shared mode, a coauthor has at most handler.USER_REQUESTS requests in progress at once (the viewer's own files
    and /favicon.ico aside) and at most USER_SPAWNS of those that may start a process (SyncTeX, forward search, the
    commits and a commit's diff, a note): past that, refused; another user and the owner are not counted, nor anyone outside shared mode;
    a request that ends, also with an error, frees its place."""
    from latex_workbench import config, handler
    viewer = {"id": "vw", "role": "viewer"}
    with patched(config, SHARED=True):
        with contextlib.ExitStack() as held:
            spawns = [held.enter_context(handler.in_flight(viewer, "GET", "/synctex")) for _ in range(3)]
            if spawns != [True, True, False]:
                fail(f"a viewer's SyncTeX lookups at once, {handler.USER_SPAWNS} allowed: {spawns}")
            for method, path in (("GET", "/forward"), ("GET", "/history"), ("GET", "/history/diff"), ("GET", "/commits"),
                                 ("POST", "/note")):
                with handler.in_flight(viewer, method, path) as admitted:
                    if admitted:
                        fail(f"{method} {path} is not counted with the requests that may start a process")
            with handler.in_flight({"id": "ed", "role": "editor"}, "GET", "/synctex") as admitted:
                if not admitted:
                    fail("another user's SyncTeX lookup was refused for the viewer's")
            others = [held.enter_context(handler.in_flight(viewer, "GET", "/status/main.pdf"))
                      for _ in range(handler.USER_REQUESTS)]
            if others.count(True) != handler.USER_REQUESTS - 2 or others[-1]:
                fail(f"a viewer's requests at once, {handler.USER_REQUESTS} allowed: {others.count(True)} admitted with 2 lookups")
            for method, path in (("GET", "/viewer/main.js"), ("GET", "/pdfjs/pdf.mjs"), ("GET", "/viewer.html"),
                                 ("GET", "/favicon.ico")):
                with handler.in_flight(viewer, method, path) as admitted:
                    if not admitted:
                        fail(f"{method} {path}, one of the viewer's own files, was counted")
            with handler.in_flight(viewer, "GET", "/viewer/../live.py") as admitted:
                if admitted:
                    fail("a path that is not one of the viewer's files was not counted")
            with handler.in_flight({"id": "o", "role": "owner"}, "GET", "/synctex") as admitted:
                if not admitted:
                    fail("the owner's request was counted")
        try:
            with handler.in_flight(viewer, "GET", "/synctex"):
                raise ValueError("failed")
        except ValueError:
            pass
        if handler.IN_FLIGHT:
            fail(f"requests that ended still hold places: {dict(handler.IN_FLIGHT)}")
    with patched(config, SHARED=False), contextlib.ExitStack() as held:
        if not all(held.enter_context(handler.in_flight(viewer, "GET", "/synctex")) for _ in range(5)):
            fail("requests were counted outside shared mode")
    ok(f"in shared mode, a coauthor has at most {handler.USER_REQUESTS} requests in progress (the viewer's own files aside)"
       f" and {handler.USER_SPAWNS} that may start a process; others and the owner are not counted, nor anyone outside shared"
       " mode")


def note_limit_checks():
    """A note's text, a reply's and a resolve's reason take at most note_writer.NOTE_LIMIT characters as written into
    the source (a backslash escaped is 16), and an edit's LaTeX as much; no note takes a file past sources.EDITABLE_SIZE,
    which the editor no longer opens (write_source refuses any such write); a file that isn't the paper's is named in
    the refusal as asked, never by where its link leads."""
    from latex_workbench import config, note_writer, sources
    with tempfile.TemporaryDirectory(prefix="latex-workbench-check-") as tmp, patched(config, SHARED=config.SHARED):
        root = os.path.join(tmp, "paper")
        main = os.path.join(root, "main.tex")
        put(main, "\\newcommand{\\eb}[1]{\\todotxt{\\textbf{EB:} #1}}\n\\begin{document}\nSome words here. \\eb{first note}\n"
                  "\\end{document}\n")
        put(os.path.join(tmp, "outside", "secret.tex"), "x\n")
        os.symlink(os.path.join(tmp, "outside", "secret.tex"), os.path.join(root, "away.tex"))
        put(os.path.join(root, "build", "main-live.fls"), f"PWD {root}\nINPUT main.tex\nINPUT away.tex\n")
        server = fake_server(root, git_name="Owner")
        owner = {"id": "owner", "name": None, "role": "owner", "macro": "", "via": "token"}
        note = {"pdf": "main.pdf", "source": "main.tex", "line": 3, "macro": "eb", "tex": "first note", "who": "eb"}
        before = read_bytes(main)
        long = "x" * (note_writer.NOTE_LIMIT + 1)
        for what, req in (("a reply of backslashes", {**note, "action": "reply", "text": "\\" * 200}),
                          ("a long reply", {**note, "action": "reply", "text": long}),
                          ("a long reason to resolve", {**note, "action": "resolve", "text": long}),
                          ("a long edit", {**note, "action": "edit", "text": long}),
                          ("long LaTeX in an edit", {**note, "action": "edit", "latex": long})):
            if note_writer.note_request(server, req, owner)[0] != 413:
                fail(f"{what} past {note_writer.NOTE_LIMIT} characters as written was taken")
        added = note_writer.add_site(root, {os.path.realpath(main): main}, (os.path.realpath(main), before.decode(), 3),
                                     [(os.path.realpath(main), 3)], {"pdf": "main.pdf", "text": "\\" * 200, "selection": "words here"})
        if added[0] != 413 or read_bytes(main) != before:
            fail(f"a note of 200 backslashes (3200 characters escaped) was added: {added}")
        if note_writer.note_request(server, {**note, "action": "reply", "text": "y" * note_writer.NOTE_LIMIT}, owner)[0] != 200:
            fail(f"a reply of {note_writer.NOTE_LIMIT} characters was refused")
        grown = read_bytes(main).decode()
        padded = grown.replace("\\end{document}", "%" + "p" * (sources.EDITABLE_SIZE - len(grown) - 200) + "\n\\end{document}")
        put(main, padded)
        result = note_writer.note_request(server, {**note, "action": "reply", "text": "z" * 300}, owner)
        if result[0] != 413 or read_bytes(main).decode() != padded:
            fail(f"a reply that takes the file past {sources.EDITABLE_SIZE} bytes: {result}")
        try:
            sources.write_source(main, padded, padded + "q" * 300)
            fail("write_source took a file past EDITABLE_SIZE")
        except sources.SourceTooBig:
            pass
        config.SHARED = True
        result = note_writer.note_request(server, {**note, "action": "edit", "source": "away.tex", "line": 1, "text": "y"}, owner)
        if result[0] != 403 or "away.tex" not in result[1].get("error", "") or "secret" in str(result) or ".." in str(result):
            fail(f"a note in a link to a file outside the paper: {result} (want it named as asked)")
    ok(f"notes, replies and reasons take at most {note_writer.NOTE_LIMIT} characters as written; no write takes a source past"
       " 4 MB; a refusal names a file as asked, not where its link leads")
