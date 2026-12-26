import hmac
import os
import secrets
import time
import zipfile
from datetime import timedelta
from functools import wraps

from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for

import runner

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(
    MAX_CONTENT_LENGTH=50 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RAILWAY_ENVIRONMENT_ID") and os.environ.get("RAILWAY_DEPLOYMENT_ID")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=14),
)
PASSWORD = os.environ.get("APP_PASSWORD", "")


def signed_in(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("ok"):
            abort(401)
        # A custom header can't be sent cross-site without CORS approval.
        if request.method != "GET" and request.headers.get("X-Requested-With") != "host":
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def project(view):
    @wraps(view)
    @signed_in
    def wrapped(pid, *args, **kwargs):
        meta = runner.load(pid)
        if not meta:
            abort(404)
        return view(meta, *args, **kwargs)
    return wrapped


def public(meta):
    return {**meta, "status": runner.job(meta["id"]).status}


@app.errorhandler(ValueError)
@app.errorhandler(zipfile.BadZipFile)
def bad_request(error):
    return jsonify(error=str(error)), 400


@app.get("/")
def index():
    if not session.get("ok"):
        return render_template("login.html", configured=bool(PASSWORD))
    return render_template("index.html")


@app.post("/login")
def login():
    given = request.form.get("password", "")
    if PASSWORD and hmac.compare_digest(given.encode(), PASSWORD.encode()):
        session.permanent = True
        session["ok"] = True
        return redirect(url_for("index"))
    time.sleep(1.5)  # slows guessing
    return render_template("login.html", configured=bool(PASSWORD), wrong=True), 401


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.get("/api/projects")
@signed_in
def projects():
    return jsonify([public(m) for m in runner.list_projects()])


@app.post("/api/projects")
@signed_in
def create():
    upload = request.files.get("file")
    name = request.form.get("name", "")
    if upload and upload.filename:
        meta = runner.create(name, upload.filename, upload=upload)
    else:
        meta = runner.create(name, request.form.get("filename", "bot.py"),
                             content=request.form.get("code", ""))
    return jsonify(public(meta))


@app.get("/api/projects/<pid>")
@project
def detail(meta):
    return jsonify({**public(meta), "files": runner.source_list(meta["id"])})


@app.patch("/api/projects/<pid>")
@project
def update(meta):
    data = request.get_json()
    for key in ("name", "env", "packages", "entry"):
        if key in data:
            meta[key] = str(data[key])[:20000]
    runner.safe_path(meta["id"], meta["entry"])
    runner.save(meta)
    return jsonify(public(meta))


@app.delete("/api/projects/<pid>")
@project
def delete(meta):
    runner.delete(meta["id"])
    return jsonify(ok=True)


@app.post("/api/projects/<pid>/<action>")
@project
def control(meta, action):
    if action not in ("start", "stop", "restart"):
        abort(404)
    if action != "start":
        runner.stop(meta["id"])
    if action != "stop":
        runner.start(meta["id"])
    return jsonify(public(runner.load(meta["id"])))


@app.get("/api/projects/<pid>/file")
@project
def read_file(meta):
    path = runner.safe_path(meta["id"], request.args.get("path", ""))
    if not path.is_file() or path.stat().st_size > 1_000_000:
        raise ValueError("File can't be opened in the editor")
    return jsonify(content=path.read_text(encoding="utf-8", errors="replace"))


@app.put("/api/projects/<pid>/file")
@project
def write_file(meta):
    data = request.get_json()
    path = runner.safe_path(meta["id"], data["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data["content"], encoding="utf-8")
    return jsonify(ok=True)


@app.get("/api/projects/<pid>/logs")
@project
def logs(meta):
    j = runner.job(meta["id"])
    after = request.args.get("after", 0, type=int)
    with runner.lock:
        lines = [(n, text) for n, text in j.lines if n > after]
    return jsonify(lines=lines, status=j.status)


@app.post("/api/projects/<pid>/input")
@project
def send_input(meta):
    if not runner.send(meta["id"], str(request.get_json().get("text", ""))):
        raise ValueError("The project isn't running")
    return jsonify(ok=True)


runner.resume()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), threaded=True)
