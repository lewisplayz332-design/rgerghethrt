const $ = (s) => document.querySelector(s);
let current = null, after = 0, projects = [];

async function api(path, options = {}) {
  const headers = { "X-Requested-With": "host" };
  if (options.json) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.json);
  }
  const res = await fetch("/api/projects" + path, { ...options, headers });
  if (res.status === 401) location.reload();
  const data = await res.json().catch(() => ({ error: res.statusText }));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function toast(message) {
  $("#toast").textContent = message;
  $("#toast").hidden = false;
  setTimeout(() => ($("#toast").hidden = true), 4000);
}
const guard = (fn) => (event) => {
  event?.preventDefault();
  return fn(event).catch((e) => toast(e.message));
};

function setStatus(status) {
  $("#status").textContent = status;
  $("#dot").className = "dot " + status;
  const active = ["installing", "running", "restarting"].includes(status);
  $("#start").hidden = active;
  $("#stop").hidden = !active;
}

async function refresh() {
  projects = await api("");
  $("#list").replaceChildren(...projects.map((p) => {
    const b = document.createElement("button");
    b.className = "item" + (p.id === current ? " on" : "");
    const dot = document.createElement("span");
    dot.className = "dot " + p.status;
    const name = document.createElement("span");
    name.textContent = p.name;
    b.append(dot, name);
    b.onclick = guard(() => open(p.id));
    return b;
  }));
}

const options = (select, files, value) => {
  select.replaceChildren(...files.map((f) => new Option(f, f)));
  if (files.includes(value)) select.value = value;
};

async function open(id) {
  const p = await api("/" + id);
  current = id;
  after = 0;
  $("#log").replaceChildren();
  $("#empty").hidden = true;
  $("#view").hidden = false;
  $("#view").style.display = "contents";
  $("#title").textContent = p.name;
  for (const key of ["name", "env", "packages"]) $("#" + key).value = p[key];
  options($("#entry"), p.files, p.entry);
  options($("#file"), p.files, p.entry);
  setStatus(p.status);
  await loadFile();
  await poll();
  await refresh();
}

async function loadFile() {
  $("#code").value = "";
  const data = await api(`/${current}/file?path=${encodeURIComponent($("#file").value)}`);
  $("#code").value = data.content;
}

async function poll() {
  const id = current;
  if (!id) return;
  const data = await api(`/${id}/logs?after=${after}`);
  if (id !== current) return;
  const log = $("#log");
  const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  for (const [n, text] of data.lines) {
    if (n <= after) continue;
    after = n;
    const line = document.createElement("div");
    line.textContent = text || " ";
    if (text.startsWith("> ")) line.className = "sys";
    else if (text.startsWith("Hint:")) line.className = "hint";
    else if (/error|exception|traceback/i.test(text)) line.className = "err";
    log.append(line);
  }
  if (follow && data.lines.length) log.scrollTop = log.scrollHeight;
  setStatus(data.status);
}

const saveFile = () => api(`/${current}/file`, { method: "PUT", json: { path: $("#file").value, content: $("#code").value } });
const control = async (action) => {
  setStatus((await api(`/${current}/${action}`, { method: "POST" })).status);
  await refresh();
};
const tab = (name) => {
  for (const b of document.querySelectorAll("[data-tab]")) b.classList.toggle("on", b.dataset.tab === name);
  for (const id of ["console", "files", "settings"]) $("#" + id).hidden = id !== name;
};

for (const b of document.querySelectorAll("[data-tab]")) b.onclick = () => tab(b.dataset.tab);
for (const b of document.querySelectorAll("[data-new]")) b.onclick = () => $("#dialog").showModal();
$("#cancel").onclick = () => $("#dialog").close();
for (const action of ["start", "stop", "restart"]) $("#" + action).onclick = guard(() => control(action));
$("#file").onchange = guard(loadFile);
$("#save").onclick = guard(saveFile);
$("#deploy").onclick = guard(async () => { await saveFile(); tab("console"); await control("restart"); });
$("#apply").onclick = guard(async () => {
  const json = Object.fromEntries(["name", "env", "packages", "entry"].map((k) => [k, $("#" + k).value]));
  await api("/" + current, { method: "PATCH", json });
  $("#title").textContent = json.name;
  tab("console");
  await control("restart");
});
$("#remove").onclick = guard(async () => {
  if (!confirm("Delete this project and its files?")) return;
  await api("/" + current, { method: "DELETE" });
  current = null;
  $("#view").hidden = true;
  $("#view").style.display = "none";
  $("#empty").hidden = false;
  await refresh();
});
$("#input").onsubmit = guard(async () => {
  const input = $("#input input");
  await api(`/${current}/input`, { method: "POST", json: { text: input.value } });
  input.value = "";
});
$("#create").onsubmit = async (event) => {
  event.preventDefault();
  $("#createError").textContent = "";
  try {
    const p = await api("", { method: "POST", body: new FormData($("#create")) });
    $("#dialog").close();
    $("#create").reset();
    await open(p.id);
    tab("console");
    await control("start");
  } catch (e) {
    $("#createError").textContent = e.message;
  }
};

$("#view").style.display = "none";
refresh().then(() => projects.length && open(projects[0].id)).catch((e) => toast(e.message));
(async function loop() {
  try { await poll(); await refresh(); } catch {}
  setTimeout(loop, 1500);
})();
