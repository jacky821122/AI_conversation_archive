"""Launch a Playwright browser that this project owns, on any machine.

Why: `playwright install` puts browsers in one cache shared by every project on the
machine, and each install deletes builds it thinks nobody uses. Pinning the Python package
does not protect the browser it needs. So the browser is kept next to its owner instead
(PLAYWRIGHT_BROWSERS_PATH), and is downloaded when missing.

Order for Chromium: PLAYWRIGHT_CHROMIUM if set (used as is) -> own browser -> download it,
with a time limit -> any Chromium already on this machine -> Unavailable, with the reason.
WebKit and Firefox need the exact build, so they stop after the download.

Library:  with chromium() as browser: ...
Command:  python pw_browser.py chromium webkit    (exit 0 = all own browsers launch, 2 = not all)
The command never counts another browser as success: callers rely on it before running code
that only looks in PLAYWRIGHT_BROWSERS_PATH=0.

Standard library plus a pinned `playwright`; Python 3.10+. This file is copied, not shared:
the original belongs to the visual-answer skill (github.com/jacky821122/visual-answer).
Change it there first, then copy it whole.
"""
import contextlib
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time

INSTALL_LIMIT = 180  # seconds; with a dead network, playwright's own retries take minutes
RETRY_AFTER = 20 * 3600  # after a failed download, skip it until about the next day
NAMES = {"chrome", "chrome-headless-shell", "headless_shell", "chrome.exe",
         "chrome-headless-shell.exe", "Chromium", "Google Chrome for Testing"}


class Unavailable(RuntimeError):
    """No usable browser. The message says why and what to do."""


def _say(text):
    print(f"[browser] {text}", file=sys.stderr, flush=True)


def _reason(error):
    """The useful part of a Playwright error, which is mostly box drawing."""
    text = str(error)
    if "missing dependencies" in text or "error while loading shared libraries" in text:
        return ("system libraries are missing; run once with sudo: "
                f"{sys.executable} -m playwright install-deps")
    lines = [ln.strip("║╔╗╚╝═ \t") for ln in text.splitlines()]
    return next((ln for ln in lines if ln), type(error).__name__)[:200]


def _shared_dirs(ambient):
    home = pathlib.Path.home()
    dirs = [ambient] if ambient and ambient != "0" else []
    dirs += [home / ".cache/ms-playwright", home / "Library/Caches/ms-playwright"]
    if os.environ.get("LOCALAPPDATA"):
        dirs.append(pathlib.Path(os.environ["LOCALAPPDATA"]) / "ms-playwright")
    return [pathlib.Path(d) for d in dirs]


def _existing_chromiums(ambient):
    """Chromium binaries already on this machine, newest Playwright build first."""
    builds = []
    for root in _shared_dirs(ambient):
        for d in root.glob("chromium*-*"):
            rev = re.search(r"-(\d+)$", d.name)
            if rev:
                builds += [(int(rev[1]), str(f)) for f in d.rglob("*")
                           if f.name in NAMES and f.is_file() and os.access(f, os.X_OK)]
    found = [path for _, path in sorted(builds, reverse=True)]
    found += filter(None, map(shutil.which, (
        "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge")))
    found += [p for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                          "/Applications/Chromium.app/Contents/MacOS/Chromium") if os.path.exists(p)]
    return list(dict.fromkeys(found))


def _own_dir(home):
    if home != "0":
        return pathlib.Path(home)
    import playwright
    return pathlib.Path(playwright.__file__).parent / "driver/package/.local-browsers"


def _stop(proc):
    if proc.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        proc.wait()


def _install(name, home):
    """Download the build this Playwright version needs. Returns None, or why it failed."""
    stamp = _own_dir(home) / f".{name}-download-failed"
    with contextlib.suppress(OSError):
        if time.time() - stamp.stat().st_mtime < RETRY_AFTER:
            return f"the last download failed within a day (delete {stamp} to retry now)"
    _say(f"{name} does not start; downloading it if needed into {_own_dir(home)}")
    cmd = [sys.executable, "-m", "playwright", "install", name]
    if name == "chromium":
        cmd.insert(-1, "--only-shell")
    # Own process group: the download runs in a grandchild that must stop too.
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=INSTALL_LIMIT)
        if proc.returncode == 0:
            stamp.unlink(missing_ok=True)
            return None
        errors = [ln for ln in out.splitlines() if re.search(r"error|fail", ln, re.I)]
        why = "download failed: " + (errors[0].strip()[:200] if errors else f"exit {proc.returncode}")
    except subprocess.TimeoutExpired:
        why = f"download did not finish in {INSTALL_LIMIT}s"
    finally:
        _stop(proc)  # also on Ctrl-C
    with contextlib.suppress(OSError):
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
    return why


def _launch(p, name, home, ambient, fallback, options):
    kind = getattr(p, name)
    explicit = os.environ.get("PLAYWRIGHT_CHROMIUM") if name == "chromium" and fallback else None
    if explicit:
        try:
            return kind.launch(executable_path=explicit, **options)
        except Exception as e:
            raise Unavailable(f"PLAYWRIGHT_CHROMIUM={explicit} does not start: {_reason(e)}") from e
    try:
        return kind.launch(**options)
    except Exception as e:
        why = _reason(e)
        if "system libraries" not in why:
            # Missing, or left half-extracted by an interrupted download. When the browser is
            # complete this does nothing and takes under a second.
            failed = _install(name, home)
            if failed is None:
                try:
                    return kind.launch(**options)
                except Exception as e2:
                    failed = _reason(e2)
            why = failed
    if name == "chromium" and fallback:
        for path in _existing_chromiums(ambient):
            try:
                browser = kind.launch(executable_path=path, **options)
            except Exception:
                continue
            _say(f"own browser unavailable ({why}); using {path}")
            return browser
        why += "; no other Chromium on this machine starts either (PLAYWRIGHT_CHROMIUM=<path> selects one)"
    raise Unavailable(f"{name}: {why}")


@contextlib.contextmanager
def launch(name="chromium", home="0", fallback=True, **options):
    """Yield a running browser. home: folder that holds the browser; "0" keeps it inside the
    installed playwright package, so it lives and dies with the virtual environment.
    fallback=False accepts only the owner's own browser."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise Unavailable(f"the playwright package is not installed in {sys.executable}") from e
    ambient = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(home)  # read when the driver starts
    try:
        with sync_playwright() as p:
            browser = _launch(p, name, str(home), ambient, fallback, options)
            try:
                yield browser
            finally:
                browser.close()
    finally:
        if ambient is None:
            os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
        else:
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = ambient


def chromium(home="0", **options):
    return launch("chromium", home, **options)


def cache_home(owner):
    """A folder of the owner's own, for scripts run by `uv run`: `uv cache prune` deletes
    their environment, so a browser kept inside it would not last."""
    base = os.environ.get("XDG_CACHE_HOME") or os.environ.get("LOCALAPPDATA") or pathlib.Path.home() / ".cache"
    return pathlib.Path(base) / owner / "ms-playwright"


def main(names):
    ok = True
    for name in names or ["chromium"]:
        try:
            with launch(name, fallback=False) as browser:
                print(f"{name} {browser.version} ok")
        except Unavailable as e:
            ok = False
            print(f"UNAVAILABLE {e}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
