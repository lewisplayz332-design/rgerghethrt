"""Stores projects, installs their dependencies and supervises their processes."""
import collections
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

import deps

DATA = Path(os.environ.get("DATA_DIR", "data")).resolve()
PROJECTS = DATA / "projects"
PROJECTS.mkdir(parents=True, exist_ok=True)

RUNTIMES = {".py": "python", ".sh": "shell", **{s: "node" for s in deps.JS_SUFFIXES}}
ENTRY_GUESSES = ["main.py", "bot.py", "app.py", "index.js", "bot.js", "main.js",
                 "index.ts", "bot.ts", "main.ts", "start.sh", "main.sh"]
# Settings of the host itself, never handed to hosted code.
HOST_SECRETS = {"APP_PASSWORD", "SECRET_KEY"}
PACKAGE_SPEC = re.compile(r"^[@A-Za-z0-9][\w.@/\-\[\],<>=!~^*]*$")
HINTS = [
    ("PrivilegedIntentsRequired", "Turn on the intents your bot asks for: Discord Developer Portal > your app > Bot > Privileged Gateway Intents."),
    ("Used disallowed intents", "Turn on the intents your bot asks for: Discord Developer Portal > your app > Bot > Privileged Gateway Intents."),
    ("LoginFailure", "Discord rejected the token. Reset it in the Developer Portal and save the new one."),
    ("Improper token", "Discord rejected the token. Reset it in the Developer Portal and save the new one."),
    ("TokenInvalid", "Discord rejected the token. Reset it in the Developer Portal and save the new one."),
]

lock = threading.RLock()
jobs = {}  # project id -> Job


class Job:
    def __init__(self):
        self.status = "stopped"
        self.proc = None
        self.cancel = threading.Event()
        self.lines = collections.deque(maxlen=1500)
        self.seq = 0

    def log(self, text):
        with lock:
            self.seq += 1
            self.lines.append((self.seq, text[:4000]))

    @property
    def active(self):
        return self.status in ("installing", "running", "restarting")


def job(pid):
    with lock:
        return jobs.setdefault(pid, Job())


def root(pid):
    return PROJECTS / pid


def files_dir(pid):
    return root(pid) / "files"


def load(pid):
    if not re.fullmatch(r"[0-9a-f]{12}", pid):
        return None
    try:
        return json.loads((root(pid) / "meta.json").read_text())
    except (OSError, ValueError):
        return None


def save(meta):
    path = root(meta["id"]) / "meta.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta))
    tmp.replace(path)


def list_projects():
    metas = [load(p.name) for p in PROJECTS.iterdir() if p.is_dir()]
    return sorted((m for m in metas if m), key=lambda m: m["created"])


def safe_path(pid, name):
    base = files_dir(pid).resolve()
    path = (base / name).resolve()
    if base not in path.parents:
        raise ValueError("Invalid file name")
    return path


def source_list(pid):
    base = files_dir(pid)
    out = []
    for dirpath, dirs, names in os.walk(base):
        dirs[:] = [d for d in dirs if d not in ("node_modules", "__pycache__", ".git")]
        out += [str((Path(dirpath) / n).relative_to(base)) for n in names]
    return sorted(out)[:500]


def guess_entry(pid):
    names = source_list(pid)
    for guess in ENTRY_GUESSES:
        if guess in names:
            return guess
    runnable = [n for n in names if Path(n).suffix in RUNTIMES]
    return min(runnable, key=lambda n: (n.count("/"), n), default="")


def create(name, filename, content=None, upload=None):
    pid = uuid.uuid4().hex[:12]
    base = files_dir(pid)
    base.mkdir(parents=True)
    try:
        if upload is not None and filename.lower().endswith(".zip"):
            _unzip(upload, base)
        else:
            path = safe_path(pid, Path(filename).name)
            if path.suffix not in RUNTIMES:
                raise ValueError("Use a .py, .js, .ts, .sh or .zip file")
            if upload is not None:
                upload.save(path)
            else:
                path.write_text(content or "", encoding="utf-8")
        entry = guess_entry(pid)
        if not entry:
            raise ValueError("No runnable file found in the upload")
    except Exception:
        shutil.rmtree(root(pid), ignore_errors=True)
        raise
    meta = {"id": pid, "name": name.strip()[:60] or Path(filename).stem, "entry": entry,
            "env": "", "packages": "", "autorun": False, "created": time.time()}
    save(meta)
    return meta


def _unzip(upload, base):
    with zipfile.ZipFile(upload.stream) as archive:
        if sum(i.file_size for i in archive.infolist()) > 200 * 1024 * 1024:
            raise ValueError("Zip is over 200 MB unpacked")
        archive.extractall(base)  # zipfile strips absolute paths and ".."
    shutil.rmtree(base / "__MACOSX", ignore_errors=True)
    # Flatten a single wrapping folder.
    children = list(base.iterdir())
    if len(children) == 1 and children[0].is_dir():
        inner = children[0].rename(base / f".wrap-{uuid.uuid4().hex}")
        for item in inner.iterdir():
            item.rename(base / item.name)
        inner.rmdir()


def parse_env(text):
    env = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip("\"'")
    return env


def child_env(meta):
    env = {k: v for k, v in os.environ.items()
           if k not in HOST_SECRETS and not k.startswith("RAILWAY_")}
    env.update(PYTHONUNBUFFERED="1", NO_COLOR="1", PYTHON_COLORS="0")
    env.pop("FORCE_COLOR", None)
    env.update(parse_env(meta["env"]))
    return env


# ---------- processes ----------

def _spawn(j, cmd, cwd, env, on_line=None):
    """Run cmd to completion, streaming output into the job log."""
    with lock:
        if j.cancel.is_set():
            return -1
        j.proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1,
            start_new_session=True,
        )
        proc = j.proc
    for line in proc.stdout:
        line = line.rstrip("\n")
        j.log(line)
        if on_line:
            on_line(line)
    return proc.wait()


def _kill(proc):
    if not proc:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _python(pid):
    return str(root(pid) / "venv" / "bin" / "python")


def _pip(j, pid, args, env):
    uv = shutil.which("uv") or str(Path(sys.executable).parent / "uv")
    return _spawn(j, [uv, "pip", "install", "--python", _python(pid), *args], files_dir(pid), env)


def _npm(j, pid, args, env):
    return _spawn(j, ["npm", "install", "--no-audit", "--no-fund", *args], files_dir(pid), env)


def install(j, meta, runtime, extra=()):
    pid, base, env = meta["id"], files_dir(meta["id"]), child_env(meta)
    wanted = [p for p in meta["packages"].split() if PACKAGE_SPEC.match(p)] + list(extra)
    if runtime == "python":
        if not Path(_python(pid)).exists():
            shutil.rmtree(root(pid) / "venv", ignore_errors=True)
            uv = shutil.which("uv") or str(Path(sys.executable).parent / "uv")
            if _spawn(j, [uv, "venv", "--python", sys.executable, str(root(pid) / "venv")], base, env):
                raise RuntimeError("Could not create the Python environment")
        if (base / "requirements.txt").exists():
            if _pip(j, pid, ["-r", "requirements.txt"], env):
                raise RuntimeError("requirements.txt failed to install")
            found = []  # the project says what it needs
        else:
            found = deps.python_packages(base)
        packages = sorted(set(found) | set(wanted))
        if packages:
            j.log(f"> pip install {' '.join(packages)}")
            if _pip(j, pid, packages, env):
                # One bad guess must not block the rest.
                for package in packages:
                    if _pip(j, pid, [package], env):
                        j.log(f"Could not install {package}. Set the right name under Settings > Extra packages.")
    elif runtime == "node":
        if (base / "package.json").exists() and _npm(j, pid, [], env):
            raise RuntimeError("npm install failed")
        packages = sorted(set(deps.node_packages(base)) | set(wanted))
        packages = [p for p in packages
                    if not (base / "node_modules" / re.sub(r"(?<=.)@.*", "", p)).exists()]
        if packages:
            j.log(f"> npm install {' '.join(packages)}")
            if _npm(j, pid, packages, env):
                raise RuntimeError("npm install failed")


def command(meta, runtime):
    entry = str(safe_path(meta["id"], meta["entry"]))
    if runtime == "python":
        return [_python(meta["id"]), "-u", entry]
    if runtime == "node":
        return ["tsx" if entry.endswith("ts") and shutil.which("tsx") else "node", entry]
    return ["bash", entry]


def _missing_module(line, runtime):
    if runtime == "python":
        match = re.search(r"ModuleNotFoundError: No module named '([\w]+)", line)
        return deps.pip_name(match[1]) if match else None
    match = re.search(r"Cannot find (?:module|package) '([^']+)'", line)
    return deps.node_package(match[1]) if match else None


def _supervise(pid, j):
    try:
        meta = load(pid)
        runtime = RUNTIMES.get(Path(meta["entry"]).suffix)
        if not runtime or not safe_path(pid, meta["entry"]).is_file():
            raise RuntimeError(f"Entry file {meta['entry']!r} can't be run. Pick another under Settings.")
        j.log("> Checking dependencies")
        install(j, meta, runtime)
        tried, crashes = set(), 0
        while not j.cancel.is_set():
            missing, hints = [], set()

            def watch(line):
                name = _missing_module(line, runtime)
                if name and name not in tried:
                    missing.append(name)
                hints.update(text for key, text in HINTS if key in line)

            j.status = "running"
            j.log(f"> Starting {meta['entry']}")
            started = time.time()
            code = _spawn(j, command(meta, runtime), files_dir(pid), child_env(meta), watch)
            if j.cancel.is_set():
                break
            for hint in hints:
                j.log(f"Hint: {hint}")
            j.log(f"> Exited with code {code}")
            if code and missing:
                tried.update(missing)
                j.status = "installing"
                install(j, meta, runtime, extra=missing[:1])
                continue
            # Restart a crash that happened after a healthy run; a startup error would only repeat.
            crashes = crashes + 1 if time.time() - started < 60 else 1
            if code == 0 or time.time() - started < 30 or crashes > 5:
                j.status = "failed" if code else "finished"
                break
            j.status = "restarting"
            j.log("> Restarting in 5 seconds")
            j.cancel.wait(5)
    except Exception as error:
        j.log(f"Error: {error}")
        j.status = "failed"
    finally:
        if j.cancel.is_set():
            j.status = "stopped"
            j.log("> Stopped")
        elif j.status == "finished" and (meta := load(pid)):
            meta["autorun"] = False  # a finished script shouldn't rerun on redeploy
            save(meta)


def start(pid):
    with lock:
        j = job(pid)
        meta = load(pid)
        if j.active or not meta:
            return
        j.cancel = threading.Event()
        j.status = "installing"
        meta["autorun"] = True
        save(meta)
        j.thread = threading.Thread(target=_supervise, args=(pid, j), daemon=True)
        j.thread.start()


def stop(pid, remember=True):
    with lock:
        j = job(pid)
        j.cancel.set()
        proc = j.proc
        meta = load(pid)
        if meta and remember:
            meta["autorun"] = False
            save(meta)
    _kill(proc)
    thread = getattr(j, "thread", None)
    if thread:
        thread.join(timeout=10)


def delete(pid):
    stop(pid)
    shutil.rmtree(root(pid), ignore_errors=True)
    jobs.pop(pid, None)


def send(pid, text):
    j = job(pid)
    if j.status != "running" or not j.proc:
        return False
    try:
        j.proc.stdin.write(text + "\n")
        j.proc.stdin.flush()
    except OSError:
        return False
    j.log(f"$ {text}")
    return True


def resume():
    """Restart what was running before the host was redeployed."""
    for meta in list_projects():
        if meta["autorun"]:
            start(meta["id"])
