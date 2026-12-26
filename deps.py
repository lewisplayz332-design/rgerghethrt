"""Find the third-party packages a project imports."""
import ast
import json
import re
import sys
from pathlib import Path

# import name -> PyPI name, where they differ
PIP_NAMES = {
    "telegram": "python-telegram-bot", "discord": "discord.py", "nextcord": "nextcord",
    "dotenv": "python-dotenv", "PIL": "Pillow", "cv2": "opencv-python-headless",
    "bs4": "beautifulsoup4", "yaml": "PyYAML", "sklearn": "scikit-learn",
    "Crypto": "pycryptodome", "nacl": "PyNaCl", "dateutil": "python-dateutil",
    "jwt": "PyJWT", "telebot": "pyTelegramBotAPI", "serial": "pyserial",
    "OpenSSL": "pyOpenSSL", "googleapiclient": "google-api-python-client",
    "github": "PyGithub", "skimage": "scikit-image", "attr": "attrs",
    "motor": "motor", "bson": "pymongo", "psycopg2": "psycopg2-binary",
    "MySQLdb": "mysqlclient", "docx": "python-docx", "pptx": "python-pptx",
    "fitz": "PyMuPDF", "socks": "PySocks", "slugify": "python-slugify",
    "websocket": "websocket-client", "youtube_dl": "youtube_dl", "magic": "python-magic",
}

NODE_BUILTINS = set(
    "assert async_hooks buffer child_process cluster console constants crypto dgram "
    "diagnostics_channel dns domain events fs http http2 https inspector module net os "
    "path perf_hooks process punycode querystring readline repl stream string_decoder "
    "sys test timers tls trace_events tty url util v8 vm wasi worker_threads zlib sqlite".split()
)

JS_SUFFIXES = {".js", ".mjs", ".cjs", ".ts", ".mts", ".cts"}
JS_IMPORT = re.compile(
    r"""(?:\brequire\s*\(\s*|\bimport\s*\(\s*|\bfrom\s+|^\s*import\s+)['"]([^'"\n]+)['"]""", re.M
)


def source_files(root: Path, suffixes):
    for path in root.rglob("*"):
        if path.suffix in suffixes and "node_modules" not in path.parts and path.is_file():
            yield path


def python_packages(root: Path):
    local = {p.stem for p in root.rglob("*.py")} | {p.name for p in root.rglob("*") if p.is_dir()}
    modules, code = set(), []
    for path in source_files(root, {".py"}):
        text = path.read_text(encoding="utf-8", errors="replace")
        code.append(text)
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue  # running it will show the error
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
    third_party = modules - set(sys.stdlib_module_names) - local
    packages = {pip_name(m, "\n".join(code)) for m in third_party}
    return sorted(packages)


def pip_name(module, code=""):
    # py-cord and discord.py share the `discord` import; only py-cord has these.
    if module == "discord" and re.search(r"discord\.(Bot\(|Option\b)|\.slash_command\b", code):
        return "py-cord"
    if module == "google":
        if "generativeai" in code:
            return "google-generativeai"
        return "google-genai"
    return PIP_NAMES.get(module, module)


def node_package(spec):
    """'@scope/name/sub' -> '@scope/name'; None for relative and built-in imports."""
    if spec.startswith((".", "/", "#", "node:", "http:", "https:")):
        return None
    parts = spec.split("/")
    name = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
    if name in NODE_BUILTINS or not re.fullmatch(r"(@[\w.-]+/)?[\w][\w.-]*", name):
        return None
    return name


def node_packages(root: Path):
    declared = set()
    manifest = root / "package.json"
    if manifest.exists():
        try:
            data = json.loads(manifest.read_text())
            declared = set(data.get("dependencies", {})) | set(data.get("devDependencies", {}))
        except (ValueError, AttributeError):
            pass
    found = set()
    for path in source_files(root, JS_SUFFIXES):
        for spec in JS_IMPORT.findall(path.read_text(encoding="utf-8", errors="replace")):
            name = node_package(spec)
            if name:
                found.add(name)
    return sorted(found - declared)
