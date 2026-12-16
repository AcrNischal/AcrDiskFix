#!/usr/bin/env python3
"""AcrDiskFix web UI. Keep this file next to acrdiskfix.py, which supplies the disk logic."""
import ast
import importlib.util as iu
import json, os, queue, re, shutil, subprocess, sys, threading, time
from pathlib import Path

CORE = Path(__file__).resolve().with_name("acrdiskfix.py")
if not CORE.is_file():
    sys.exit(f"Put {CORE.name} in {CORE.parent} and run again.")
TREE = ast.parse(CORE.read_text())
HELPERS = {"which", "ask", "scan", "walk", "mounts", "fstab_specs", "protection",
           "fingerprint", "human", "label_error"}
# Load only constants and helpers, so the old Tk bootstrap and window never run.
exec(compile(ast.Module([n for n in TREE.body if isinstance(n, ast.Assign)
                         or isinstance(n, ast.FunctionDef) and n.name in HELPERS], []),
             str(CORE), "exec"), globals())

WEB_PREFS = Path.home() / ".config" / "acrdiskfix-web.json"
PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
TASK_NAMES = {
    "health": "Health check", "all": "Full SMART data", "attrs": "SMART attributes",
    "short": "Short self-test", "long": "Long self-test", "selflog": "Self-test log",
    "errlog": "Error log", "abort": "Abort self-test", "surface": "Surface scan",
    "speed": "Speed test", "kernel": "Kernel messages", "details": "Device details",
    "mount": "Mounting", "unmount": "Unmounting", "check": "Filesystem check",
    "repair": "Filesystem repair", "users": "Processes using it", "image": "Backup to image",
    "poweroff": "Powering off", "table": "New partition table", "format": "Formatting",
    "erase": "Erasing signatures", "layout": "Partition layout", "ids": "Stable IDs",
    "usage": "Disk usage", "sync": "Flushing writes", "open": "Opening folder"}


def bootstrap():
    if not iu.find_spec("ensurepip"):
        if not ask("Install python3-venv with apt?"):
            sys.exit(1)
        subprocess.run(["sudo", "apt-get", "install", "-y", "python3-venv"], check=True)
    if iu.find_spec("webview") and iu.find_spec("qtpy"):
        return
    python = str(VENV / "bin/python")
    if sys.prefix == str(VENV) or not os.path.exists(python) or \
            subprocess.run([python, "-c", "import webview, qtpy"], capture_output=True).returncode:
        if not ask(f"Install pywebview (Qt) from PyPI into {VENV}?"):
            sys.exit(1)
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
        subprocess.run([python, "-m", "pip", "install", "pywebview[qt]>=5,<7"], check=True)
    os.execv(python, [python, os.path.abspath(__file__)])


bootstrap()
import webview


class Var:
    """Value holder that also stands in for the status label and progress bar."""
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value

    def configure(self, text):
        self.value = text

    def start(self, *_):
        pass

    def stop(self):
        pass

    def selection(self):
        return (self.value,) if self.value else ()


class Dialogs:
    """Blocking dialogs drawn by the web page. One at a time."""
    def __init__(self):
        self.current, self.reply, self.count = None, None, 0
        self.lock, self.answered = threading.Lock(), threading.Event()

    def ask(self, kind, title, text):
        with self.lock:
            self.count += 1
            self.answered.clear()
            self.current = {"id": self.count, "kind": kind, "title": title, "text": text}
            self.answered.wait()
            self.current = None
            return self.reply

    def answer(self, number, value):
        if self.current and self.current["id"] == number:
            self.reply = value
            self.answered.set()

    def showinfo(self, title, text):
        self.ask("info", title, text)

    showwarning = showerror = showinfo

    def askyesno(self, title, text):
        return bool(self.ask("yesno", title, text))

    def askstring(self, title, text, **_):
        return self.ask("text", title, text)


messagebox = simpledialog = Dialogs()


class FileDialog:
    window = None

    def asksaveasfilename(self, initialfile="", defaultextension="", **_):
        kind = webview.FileDialog.SAVE if hasattr(webview, "FileDialog") else webview.SAVE_DIALOG
        path = self.window.create_file_dialog(kind, save_filename=initialfile or "disk" + defaultextension)
        return (path if isinstance(path, str) else path[0]) if path else ""


filedialog = FileDialog()


def tree_mounts(node):
    """Every mount point of a device and its children."""
    found = []

    def visit(n):
        for m in mounts(n) or []:
            if m and str(m) not in found:
                found.append(str(m))
        for child in n.get("children", []):
            visit(child)
    visit(node)
    return found


def progress(app):
    """Best-effort percentage from the status text or the current task's output."""
    recent = app.lines[app.task_line0:][-6:]
    for text in [app.status.get(), *reversed(recent)]:
        found = PCT_RE.findall(text or "")
        if found:
            value = float(found[-1])
            if "remaining" in text.lower():
                value = 100 - value
            if 0 <= value <= 100:
                return round(value, 1)
    return None


class App:
    def __init__(self):
        self.q, self.nodes, self.proc = queue.Queue(), {}, None
        self.busy = self.cancellable = False
        self.title_running = ""
        self.lines, self.generation, self.devices = [], 0, []
        self.dry, self.loops, self.ro, self.sat = (Var(False) for _ in range(4))
        self.table, self.part_for, self.fs, self.label = Var("gpt"), Var("exfat"), Var("exfat"), Var()
        self.tree, self.status, self.progress = Var(), Var("Ready"), Var()
        self.scan_lock, self.action_lock = threading.RLock(), threading.Lock()
        self.task_key = self.task_label = self.task_dev = ""
        self.task_line0, self.t0 = 0, None
        self.prefs = self.load_prefs()

    def load_prefs(self):
        try:
            data = json.loads(WEB_PREFS.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_prefs(self):
        try:
            WEB_PREFS.parent.mkdir(parents=True, exist_ok=True)
            WEB_PREFS.write_text(json.dumps(self.prefs))
        except OSError:
            pass

    def write(self, text):
        self.lines.append(f"{time.strftime('%H:%M:%S')}  {text}")

    def clear(self):
        self.lines, self.generation = [], self.generation + 1
        self.task_line0 = 0

    def export(self):
        path = filedialog.asksaveasfilename(initialfile=f"acrdiskfix-{time.strftime('%Y%m%d-%H%M')}.txt")
        if path:
            try:
                Path(path).write_text("\n".join(self.lines) + "\n")
            except OSError as e:
                messagebox.showerror("Export failed", str(e))

    def check_tools(self):
        missing = sorted({pkg for tool, pkg in TOOLS.items() if not which(tool)})
        if not missing:
            return
        text = "Missing packages: " + " ".join(missing)
        self.write(text)
        if not which("pkexec"):
            messagebox.showwarning("Missing tools", f"{text}\nRun: sudo apt install {' '.join(missing)}")
        elif messagebox.askyesno("Missing tools", text + "\n\nInstall them now with apt?"):
            self.run("Install packages", ["sh", "-c", 'apt-get update && apt-get install -y "$@"',
                                          "sh", *missing], root=True)

    # ---- extra features (read-only helpers built on the original run()) ----
    def x_selected(self):
        name = self.tree.get()
        item = self.nodes.get(name)
        return (name, item[0]) if item else (None, None)

    def x_layout(self):
        name, _ = self.x_selected()
        if name:
            self.run("Partition layout", ["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINT", name])

    def x_ids(self):
        name, _ = self.x_selected()
        if name:
            script = ('ls -l /dev/disk/by-id /dev/disk/by-uuid /dev/disk/by-label /dev/disk/by-path '
                      '2>/dev/null | grep -E -- "/$1$" || echo "No stable IDs found"')
            self.run("Stable IDs", ["sh", "-c", script, "sh", Path(name).name])

    def x_usage(self):
        name, node = self.x_selected()
        if not name:
            return
        points = tree_mounts(node)
        if not points:
            self.write("Not mounted. Mount it first to see usage.")
            return
        self.run("Disk usage", ["df", "-hT", *points])

    def x_sync(self):
        self.run("Flush writes", ["sync"])

    def x_open(self):
        name, node = self.x_selected()
        if not name:
            return
        points = tree_mounts(node)
        if not points:
            self.write("Not mounted. Mount it first to open its folder.")
        elif not which("xdg-open"):
            self.write("xdg-open is not installed. Folder: " + points[0])
        else:
            subprocess.Popen(["xdg-open", points[0]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.write("Opened " + points[0])

    def background(self):
        """Drain worker output and rescan when disks or mounts change."""
        seen, tick = "", 0
        while True:
            try:
                while not self.q.empty():
                    kind, data = self.q.get()
                    if kind == "line":
                        self.write(data)
                    elif kind == "status":
                        self.status.set(data)
                    else:
                        self.finish(*data)
                if tick % 20 == 0:
                    state = Path("/proc/partitions").read_text() + Path("/proc/self/mounts").read_text()
                    if state != seen:
                        seen = state
                        self.refresh()
            except Exception as e:
                self.write(f"Internal error: {e}")
            tick += 1
            time.sleep(0.1)

    def refresh(self):
        with self.scan_lock:
            try:
                disks = scan()
            except (OSError, TypeError, subprocess.CalledProcessError, ValueError) as e:
                self.write(f"Device scan failed: {e}")
                return
            nodes, rows = {}, []

            def add(node, disk, reason, depth):
                name = node["name"]
                if name in nodes:
                    return
                try:
                    nodes[name] = (node, disk, fingerprint(name, disk["name"]))
                except OSError:
                    return
                used = str(node["fsuse%"] or "").rstrip("%")
                rows.append({
                    "name": name, "depth": depth, "type": node["type"], "size": human(node["size"] or 0), "bytes": node["size"] or 0,
                    "fs": node["fstype"] or "", "label": node["label"] or "", "mounts": mounts(node),
                    "used": int(used) if used.isdigit() else None, "usb": disk["tran"] == "usb",
                    "model": (disk["model"] or "").strip(), "serial": disk["serial"] or "",
                    "protected": reason or "", "ro": bool(node["ro"])})
                for child in node.get("children", []):
                    add(child, disk, reason, depth + 1)

            for disk in disks:
                if disk["type"] == "rom" or "/zram" in disk["name"] or \
                        (disk["type"] == "loop" and not self.loops.get()):
                    continue
                add(disk, disk, protection(disk), 0)
            self.nodes, self.devices = nodes, rows
            if self.tree.get() not in nodes:
                self.tree.set("")


def borrow():
    """Attach the original disk operations to the new App, unchanged."""
    methods = [n for c in TREE.body if isinstance(c, ast.ClassDef) and c.name == "App"
               for n in c.body if isinstance(n, ast.FunctionDef)]
    names = [m.name for m in methods]
    keep = [m for m in methods if m.name in ("selected", "run", "worker", "finish", "cancel")
            or names.index(m.name) >= names.index("smart")]
    found = {}
    exec(compile(ast.Module(keep, []), str(CORE), "exec"), globals(), found)
    for name, function in found.items():
        setattr(App, name, function)


borrow()


PAGE = r'''<!doctype html><meta charset="utf-8"><style>
:root{color-scheme:light;--bg:#fff;--side:#f1f4fb;--panel:#fafbfe;--card:#fff;--line:#e6eaf3;--text:#141b2d;--mute:#6d7790;--blue:#2f6bff;--red:#e5484d;--shadow:#2f4a8f1f;--okbg:#e5f8ee;--ok:#12804a;--warnbg:#fff1da;--warn:#955d00}
[data-theme=dark]{color-scheme:dark;--bg:#0e1322;--side:#131a2d;--panel:#111727;--card:#1a2238;--line:#263050;--text:#e8ecf8;--mute:#8e99b8;--shadow:#00000066;--okbg:#12372a;--ok:#4fe0a0;--warnbg:#3b2d10;--warn:#ffc15a}
*{box-sizing:border-box;margin:0}
body{font:13.5px/1.45 Inter,Cantarell,Ubuntu,sans-serif;color:var(--text);background:var(--bg);height:100vh;display:grid;grid-template-columns:220px minmax(0,1fr) 340px;grid-template-rows:100%;overflow:hidden;transition:background .25s,color .25s}
svg.i{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;flex:none}
button,input,select{font:inherit;color:inherit}
button{cursor:pointer;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:7px 12px;display:inline-flex;gap:8px;align-items:center;transition:box-shadow .15s,border-color .15s,transform .15s,background .25s,opacity .2s}
button:hover:not(:disabled){border-color:#b9c8f5;box-shadow:0 6px 18px var(--shadow)}
button:disabled{opacity:.45;cursor:default}
button.running:disabled{opacity:1}
:focus-visible{outline:2px solid var(--blue);outline-offset:2px}
.none{color:var(--mute)}

/* sidebar */
.left{background:var(--side);display:flex;flex-direction:column;min-height:0;padding:12px 8px;gap:8px;transition:background .25s}
.brand{display:flex;gap:9px;align-items:center;font-size:15px;font-weight:700;padding:0 4px}
.brand>svg.i{background:var(--blue);color:#fff;border-radius:8px;padding:4px;width:26px;height:26px}
.brand .sp{flex:1}
.ibtn{padding:0;width:30px;height:30px;justify-content:center;border-radius:8px}.ibtn svg{width:16px;height:16px}
#find{width:100%;font-size:12.5px;padding:5px 9px}
aside{flex:1;overflow:auto;display:flex;flex-direction:column;gap:1px}
.dev{--c:var(--blue);position:relative;width:100%;text-align:left;background:none;border:0;border-left:3px solid var(--c);border-radius:8px;padding:4px 8px;gap:8px;font-size:12.5px;margin:0}
.dev.root{margin-top:7px}.dev.root:first-child{margin-top:0}
.dev.sub{font-size:12px;padding-top:3px;padding-bottom:3px}
.dev::before{content:"";position:absolute;inset:0;border-radius:6px;background:var(--c);opacity:0;transition:opacity .2s}
.dev.on::before{opacity:.16}.dev.on{color:var(--c);font-weight:600}
.dev>*{position:relative}
.dev svg.i{width:15px;height:15px;color:var(--c)}
.dev div{flex:1;min-width:0}
.dev small{display:block;color:var(--mute);font-size:11px;font-weight:400;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dev:hover:not(:disabled){box-shadow:none;border-color:var(--c);background:rgba(127,127,127,.1)}
label{display:flex;gap:8px;align-items:center;color:var(--mute);padding:2px 4px}
input[type=checkbox]{accent-color:var(--blue)}
#opts{display:flex;flex-direction:column;gap:2px}
#opts>button{margin-top:4px;justify-content:center}

/* main */
main{overflow:auto;padding:20px}
.hero{display:flex;gap:18px;align-items:center;margin-bottom:16px;--dc:var(--blue)}
.hero>svg.art{width:96px;height:112px;flex:none}
.fresh .hero>svg.art{animation:pop .45s cubic-bezier(.2,1.4,.4,1)}
.busy>svg.art{animation:bob 1.4s ease-in-out infinite}
.busy .plat{animation:s 1.1s linear infinite;transform-box:fill-box;transform-origin:center}
.art .a{fill:var(--dc)}.art .s{stroke:var(--dc);fill:none}.art .dk{fill:#2a3555}.art .dk2{fill:#46547c}.art .lt{fill:#cfd8ee}.art .wh{fill:#eef2fb}
h1{font-size:22px;overflow-wrap:anywhere}.sub{color:var(--mute)}
.pill,.chip{display:inline-block;border-radius:20px;padding:2px 11px;margin-top:6px;font-weight:600}
.pill{background:var(--okbg);color:var(--ok)}.pill.warn{background:var(--warnbg);color:var(--warn)}
.chip{background:var(--dc);color:#fff;margin-left:6px}
.big{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.big button{position:relative;overflow:hidden;flex-direction:column;justify-content:center;height:96px;border:0;color:#fff;font-weight:600;padding:8px}
.big button:hover:not(:disabled){transform:translateY(-2px)}
.big button.running{animation:glow 1.4s ease-in-out infinite}
.big svg{width:30px;height:30px}
.big .pbar{background:rgba(255,255,255,.25)}.big .pbar i{background:#fff}
h2{font-size:14px;margin:20px 0 9px}
.cap{display:flex;gap:2px;height:9px;border-radius:6px;overflow:hidden;background:var(--line)}
.cap i{min-width:3px;transform-origin:left}.fresh .cap i{animation:grow .7s cubic-bezier(.2,.8,.2,1) both}
.key{display:flex;flex-wrap:wrap;gap:12px;color:var(--mute);margin-top:7px}.key b{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(178px,1fr));gap:9px}
.tile{--c:var(--blue);position:relative;overflow:hidden;text-align:left;padding:10px;gap:11px}
.fresh .tile{animation:rise .35s both;animation-delay:calc(var(--i)*22ms)}
.tile:hover:not(:disabled){border-color:var(--c);transform:translateY(-1px)}
.tile.running{border-color:var(--c)}
.tile small{display:block;color:var(--mute);font-size:11.5px}
.tile.danger{border-style:dashed}
.ib{position:relative;display:grid;place-items:center;width:34px;height:34px;border-radius:10px;color:var(--c);flex:none}
.ib::before{content:"";position:absolute;inset:0;border-radius:10px;background:var(--c);opacity:.15}
.ib svg{position:relative}
.pbar{position:absolute;left:0;right:0;bottom:0;height:4px;background:rgba(127,127,127,.2);overflow:hidden}
.pbar i{display:block;height:100%;width:var(--pct,0%);background:var(--c,var(--blue));transition:width .4s}
.pbar.ind i{width:40%;animation:slide 1.1s ease-in-out infinite}
.form{display:flex;flex-wrap:wrap;gap:6px 10px;margin-bottom:10px}
select,input[type=text]{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:5px 8px;transition:background .25s}

/* right panel */
.log{border-left:1px solid var(--line);background:var(--panel);display:flex;flex-direction:column;min-height:0;transition:background .25s}
.head{padding:14px 14px 4px}
.seg{display:flex;background:var(--side);border:1px solid var(--line);border-radius:10px;padding:3px;gap:3px}
.seg button{flex:1;justify-content:center;border:0;background:none;border-radius:8px;padding:5px 8px}
.seg button:hover:not(:disabled){box-shadow:none}
.seg button.on{background:var(--card);color:var(--blue);font-weight:600;box-shadow:0 1px 4px var(--shadow)}
.row{display:flex;flex-wrap:wrap;gap:7px;align-items:center;padding:8px 14px}
#status{flex:1;color:var(--mute);overflow-wrap:anywhere}
.log[data-view=proc] pre,.log[data-view=proc] .logonly{display:none}
.log[data-view=log] #proc{display:none}
pre{flex:1;overflow:auto;margin:0 12px;padding:10px 12px;border-radius:12px;background:var(--card);border:1px solid var(--line);font:11.5px/1.6 "JetBrains Mono","Ubuntu Mono",monospace;white-space:pre-wrap;overflow-wrap:anywhere}
pre:empty::before{content:"Run an action to see its output here.";color:var(--mute)}
#proc{flex:1;overflow:auto;padding:6px 14px 10px;min-height:0}
.pcard{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;flex-direction:column;gap:10px;animation:rise .3s both}
.ptop{display:flex;gap:11px;align-items:center}.ptop>div{flex:1;min-width:0}.ptop b{display:block;font-size:15px}.ptop small{display:block;color:var(--mute);overflow-wrap:anywhere}
#pTime{font:600 15px/1 "JetBrains Mono","Ubuntu Mono",monospace;color:var(--blue)}
.ring{width:34px;height:34px;border-radius:50%;border:3px solid var(--line);border-top-color:var(--blue);animation:s .9s linear infinite;flex:none}
.idle .ring{animation:none;border-top-color:var(--line)}
.bar{height:10px;border-radius:6px;background:var(--line);overflow:hidden}
.bar i{display:block;height:100%;width:0;border-radius:6px;background:linear-gradient(90deg,var(--blue),#38c6f4);transition:width .4s}
.bar.ind i{width:35%;animation:slide 1.1s ease-in-out infinite}
.prow{display:flex;justify-content:space-between;color:var(--mute);font-size:12px}
#pCmd,#pOut{font:11px/1.55 "JetBrains Mono","Ubuntu Mono",monospace;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:6px 8px;overflow-wrap:anywhere}
#pCmd{color:var(--mute)}#pCmd:empty{display:none}
#pOut{white-space:pre-wrap;max-height:170px;overflow:auto}#pOut:empty::before{content:"No output yet.";color:var(--mute)}
.idle #pCancel{display:none}
h4{font-size:11.5px;color:var(--mute);text-transform:uppercase;letter-spacing:.06em;margin:14px 2px 6px}
#hist{list-style:none;padding:0;display:flex;flex-direction:column;gap:5px}
#hist li{display:flex;gap:9px;align-items:center;padding:6px 9px;border-radius:9px;background:var(--card);border:1px solid var(--line);animation:rise .3s both}
#hist li i{width:8px;height:8px;border-radius:50%;background:var(--c);flex:none}
#hist small{display:block;color:var(--mute);font-size:11.5px}
.spin{width:14px;height:14px;border:2px solid var(--line);border-top-color:var(--blue);border-radius:50%;animation:s .8s linear infinite}

dialog{margin:auto;width:min(460px,92vw);border:0;border-radius:16px;padding:22px;background:var(--card);box-shadow:0 24px 70px #14204040;color:var(--text)}
dialog[open]{animation:pop .25s cubic-bezier(.2,1.4,.4,1)}
dialog::backdrop{background:#14204066}dialog p{white-space:pre-wrap;margin:10px 0 16px;overflow-wrap:anywhere}dialog input{width:100%;margin-bottom:14px}dialog .row{padding:0;justify-content:flex-end}#yes{background:var(--blue);color:#fff;border-color:var(--blue)}
#toast{position:fixed;left:50%;bottom:22px;transform:translate(-50%,30px);background:var(--text);color:var(--bg);padding:8px 16px;border-radius:20px;opacity:0;pointer-events:none;transition:opacity .3s,transform .3s;z-index:9;max-width:80vw}
#toast.on{opacity:1;transform:translate(-50%,0)}
@keyframes s{to{transform:rotate(1turn)}}
@keyframes slide{0%{transform:translateX(-100%)}100%{transform:translateX(280%)}}
@keyframes rise{from{opacity:0;transform:translateY(10px)}}
@keyframes grow{from{transform:scaleX(0)}}
@keyframes pop{from{opacity:0;transform:scale(.85)}}
@keyframes bob{50%{transform:translateY(-4px)}}
@keyframes glow{50%{filter:brightness(1.15)}}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
<div class="left"><div class="brand"></div><input id="find" type="text" placeholder="Filter devices ( / )" aria-label="Filter devices"><aside></aside><div id="opts"></div></div>
<main><div class="hero"></div><div class="big"></div><div id="capacity"></div><div id="sections"></div></main>
<div class="log" data-view="proc">
 <div class="head"><div class="seg"><button id="tabP" class="on">Process</button><button id="tabL">Activity log</button></div></div>
 <div class="row"><span id="spin"></span><span id="status" role="status"></span></div>
 <section id="proc" class="idle">
  <div class="pcard">
   <div class="ptop"><div class="ring"></div><div><b id="pTitle"></b><small id="pSub"></small></div><span id="pTime"></span></div>
   <div class="bar" id="pBar"><i></i></div>
   <div class="prow"><span id="pPct"></span><span>Ctrl+L switches view</span></div>
   <div id="pCmd"></div>
   <div id="pOut"></div>
   <button id="pCancel">Cancel task</button>
  </div>
  <h4>Recent tasks</h4><ul id="hist"></ul>
 </section>
 <pre></pre>
 <div class="row" id="logbar"></div>
</div>
<dialog><h3></h3><p></p><input type="text" aria-label="Confirmation"><div class="row"><button id="no">Cancel</button><button id="yes">OK</button></div></dialog>
<div id="toast" role="status"></div>
<script>
const P={disk:'M3 14h18M5 5h14l2 9v5H3v-5zM7 17h.01M11 17h.01',usb:'M9 2h6v6H9zM7 8h10v10a4 4 0 0 1-4 4h-2a4 4 0 0 1-4-4z',part:'M4 4h16v16H4zM4 10h16',lock:'M6 11h12v10H6zM8 11V7a4 4 0 0 1 8 0v4',pulse:'M3 12h4l3-8 4 16 3-8h4',list:'M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01',clock:'M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',stop:'M6 6h12v12H6z',search:'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14M16 16l5 5',bolt:'M13 2 4 14h7l-1 8 9-12h-7z',info:'M12 11v6M12 7h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',up:'M12 16V4M7 9l5-5 5 5M4 20h16',down:'M12 4v12M7 11l5 5 5-5M4 20h16',check:'M4 12l5 5L20 6',tool:'M14 7a4 4 0 0 0 5 5l-9 9-4-4 9-9a4 4 0 0 0-1-1zM14 7l3-4a5 5 0 0 1 4 7l-2 2',users:'M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8M2 21a7 7 0 0 1 14 0M17 4a4 4 0 0 1 0 7M18 15a7 7 0 0 1 4 6',power:'M12 3v9M7 6a8 8 0 1 0 10 0',refresh:'M20 7v5h-5M19 12a7 7 0 1 1-2-6l3 3',trash:'M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14',moon:'M20 14A8 8 0 1 1 10 4a6 6 0 0 0 10 10z',sun:'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M5 19l1.5-1.5M17.5 6.5L19 5',folder:'M3 7h6l2 2h10v10H3z',copy:'M9 9h11v11H9zM5 15H4V4h11v1',layout:'M3 4h18v16H3zM3 10h18M9 10v10',hash:'M5 9h14M5 15h14M10 4 8 20M16 4l-2 16',pie:'M12 3v9h9a9 9 0 1 1-9-9z',flush:'M4 4v6h6M20 20v-6h-6M20 10A8 8 0 0 0 6 6M4 14a8 8 0 0 0 14 4',phone:'M7 2h10v20H7zM11 18h2',sd:'M7 3h8l3 3v15H7zM10 6v3M13 6v3',doc:'M6 3h8l4 4v14H6zM14 3v4h4'};
const ic=n=>`<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="${P[n]}"/></svg>`;
const esc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const $=s=>document.querySelector(s);
const PAL=['#2f6bff','#12b886','#ff8a3d','#a259ff','#ef4e7b','#14b8d4','#e0a800','#6c8a1f'];
const KIND={hdd:'Hard disk',ssd:'SSD',nvme:'NVMe SSD',usb:'USB flash drive',phone:'Phone',sdcard:'SD card',extdrive:'External drive',image:'Disk image'};
const KICON={hdd:'disk',ssd:'disk',nvme:'bolt',usb:'usb',phone:'phone',sdcard:'sd',extdrive:'disk',image:'doc'};
const ART={
hdd:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><rect class="dk" x="8" y="4" width="80" height="104" rx="13"/><g class="plat"><circle class="lt" cx="48" cy="46" r="29"/><circle class="wh" cx="48" cy="46" r="9"/><path d="M48 20v12" stroke="#fff" opacity=".6" stroke-width="3" stroke-linecap="round"/></g><path class="s" d="M75 88 52 52" stroke-width="6" stroke-linecap="round"/><circle class="a" cx="75" cy="88" r="7"/><circle fill="#2fd3a0" cx="22" cy="94" r="3.5"/></svg>',
ssd:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><rect class="dk" x="10" y="6" width="76" height="100" rx="10"/><rect class="a" x="22" y="18" width="52" height="8" rx="4"/><rect class="dk2" x="22" y="36" width="52" height="34" rx="6"/><rect class="wh" x="28" y="44" width="30" height="4" rx="2" opacity=".8"/><rect class="wh" x="28" y="54" width="40" height="4" rx="2" opacity=".45"/><rect class="dk2" x="22" y="78" width="22" height="12" rx="3"/><rect class="dk2" x="52" y="78" width="22" height="12" rx="3"/><circle fill="#2fd3a0" cx="76" cy="96" r="3"/></svg>',
nvme:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><rect class="dk" x="4" y="34" width="88" height="46" rx="6"/><path d="M8 44v26" stroke="#e6b422" stroke-width="6" stroke-dasharray="2 2"/><rect class="dk2" x="24" y="42" width="26" height="30" rx="3"/><rect class="dk2" x="56" y="42" width="14" height="30" rx="3"/><rect class="a" x="74" y="44" width="10" height="10" rx="2"/><circle class="wh" cx="82" cy="66" r="3"/></svg>',
usb:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><rect class="lt" x="30" y="4" width="36" height="34" rx="4"/><rect class="dk2" x="39" y="12" width="6" height="8" rx="1"/><rect class="dk2" x="51" y="12" width="6" height="8" rx="1"/><rect class="a" x="22" y="36" width="52" height="70" rx="12"/><circle class="wh" cx="40" cy="54" r="5" opacity=".9"/><rect class="wh" x="34" y="76" width="28" height="4" rx="2" opacity=".65"/><rect class="wh" x="34" y="86" width="18" height="4" rx="2" opacity=".4"/><circle fill="#2fd3a0" cx="62" cy="54" r="3"/></svg>',
phone:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><rect class="dk" x="20" y="4" width="56" height="104" rx="10"/><rect class="a" x="25" y="13" width="46" height="84" rx="5" opacity=".9"/><circle class="wh" cx="48" cy="8.5" r="2"/><rect class="wh" x="32" y="24" width="32" height="7" rx="3.5" opacity=".6"/><rect class="wh" x="32" y="44" width="12" height="12" rx="3" opacity=".4"/><rect class="wh" x="52" y="44" width="12" height="12" rx="3" opacity=".4"/><rect class="wh" x="32" y="62" width="12" height="12" rx="3" opacity=".4"/><rect class="wh" x="52" y="62" width="12" height="12" rx="3" opacity=".4"/><rect class="wh" x="38" y="102" width="20" height="2.5" rx="1.2" opacity=".6"/></svg>',
sdcard:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><path class="a" d="M20 8h38l18 18v78a6 6 0 0 1-6 6H26a6 6 0 0 1-6-6z"/><path d="M30 14v16M39 14v16M48 14v16" stroke="#e6b422" stroke-width="5" stroke-linecap="round"/><rect class="wh" x="30" y="58" width="36" height="30" rx="4" opacity=".9"/><rect class="dk2" x="35" y="66" width="20" height="4" rx="2"/><rect class="dk2" x="35" y="75" width="14" height="4" rx="2" opacity=".6"/></svg>',
extdrive:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><rect class="dk" x="8" y="10" width="80" height="92" rx="16"/><path class="a" d="M8 26a16 16 0 0 1 16-16h48a16 16 0 0 1 16 16v6H8z"/><rect class="dk2" x="22" y="46" width="52" height="30" rx="6"/><circle class="lt" cx="48" cy="61" r="8"/><circle fill="#2fd3a0" cx="22" cy="90" r="3.5"/><rect class="lt" x="58" y="87" width="16" height="6" rx="2" opacity=".6"/></svg>',
image:'<svg class="art" viewBox="0 0 96 112" aria-hidden="true"><path class="lt" d="M18 6h42l20 20v80H18z"/><path class="wh" d="M60 6v20h20z"/><circle class="a" cx="48" cy="68" r="22"/><circle class="wh" cx="48" cy="68" r="7"/><circle class="dk2" cx="48" cy="68" r="2.5"/></svg>'};
// [key, icon, title, subtitle, colour, danger]
const GROUPS=[
['Health and tests',['health','pulse','SMART health','Verdict and identity','#4f9dff'],['all','list','All SMART data','Every attribute','#6c8cff'],['attrs','pie','SMART attributes','Compact table','#38bdf8'],['short','clock','Short self-test','Quick drive check','#14b8d4'],['long','clock','Long self-test','Can take hours','#0ea5a5'],['selflog','list','Self-test log','Earlier results','#8b5cf6'],['errlog','list','Error log','Drive errors','#ff8a3d'],['abort','stop','Abort self-test','Stop a running test','#e5484d'],['surface','search','Surface scan','Read every block','#a259ff'],['speed','bolt','Speed test','1 GiB direct read','#f5a524']],
['Mount and files',['unmount','down','Unmount','Detach safely','#14b8d4'],['open','folder','Open folder','In file manager','#12b886'],['users','users','What is using it','Processes on mount','#8b5cf6'],['sync','flush','Flush writes','Run sync','#0ea5a5'],['repair','tool','Repair filesystem','Back up first','#f59e0b',1],['poweroff','power','Power off','Before unplugging','#ef4e7b']],
['Info and tools',['details','info','Device details','IDs and layout','#2f6bff'],['layout','layout','Partition layout','lsblk view','#4f9dff'],['ids','hash','Stable IDs','UUID, by-id paths','#6c8cff'],['usage','pie','Space usage','df for mounts','#12b886'],['kernel','info','Kernel messages','Disk and USB errors','#64748b'],['copy','copy','Copy path','To clipboard','#94a3b8']],
['Partition and format',['table','part','New partition table','Erases whole disk','#e5484d',1],['format','disk','Format partition','Erases partition','#f43f5e',1],['erase','trash','Erase signatures','Removes markers','#fb7185',1]]];
const BIG=[['health','pulse','Check health','#4f9dff,#2f6bff'],['mount','up','Mount','#38c6f4,#1497e0'],['image','down','Back up to image','#b26bff,#7a3df0'],['check','check','Check filesystem','#2fd3a0,#0fae86']];
const COL={};for(const g of GROUPS)for(const it of g.slice(1))COL[it[0]]=it[4];for(const b of BIG)COL[b[0]]=b[3].split(',')[1];
const OPTS=[['dry','Dry run'],['loops','Show loop devices'],['ro','Mount read-only'],['sat','USB SMART (-d sat)']];
let S={devices:[],selected:'',busy:false,prefs:{}},next=0,gen=0,seen='',shown=0,F='',lastSel=null,view='proc',theme='light',tt;
let wasBusy=false,lastLabel='',lastSecs=0,lastTask='',prefsOn=false,outN=-1;
const LOG=[],HIST=[];
const api=()=>window.pywebview.api;
const fmt=s=>String(Math.floor(s/60)).padStart(2,'0')+':'+String(s%60).padStart(2,'0');

function toast(t){const e=$('#toast');e.textContent=t;e.classList.add('on');clearTimeout(tt);tt=setTimeout(()=>e.classList.remove('on'),2600)}
function copyText(t,msg){const done=()=>toast(msg||'Copied');
 function fb(){const x=document.createElement('textarea');x.value=t;document.body.append(x);x.select();try{document.execCommand('copy');done()}catch(e){toast('Copy failed')}x.remove()}
 if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(t).then(done,fb);else fb()}
const local={copy:()=>copyText(S.selected,'Copied '+S.selected)};

$('.brand').innerHTML=ic('disk')+'AcrDiskFix<span class="sp"></span>';
const tb=document.createElement('button');tb.className='ibtn';$('.brand').append(tb);
function setTheme(t,save){theme=t;document.documentElement.dataset.theme=t;tb.innerHTML=ic(t=='dark'?'sun':'moon');tb.title=(t=='dark'?'Light':'Dark')+' mode (Ctrl+T)';tb.setAttribute('aria-label',tb.title);if(save)api().option('theme',t)}
tb.onclick=()=>setTheme(theme=='dark'?'light':'dark',1);
setTheme(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light',0);
function setView(v,save){view=v;$('.log').dataset.view=v;$('#tabP').classList.toggle('on',v=='proc');$('#tabL').classList.toggle('on',v=='log');if(save)api().option('view',v)}
$('#tabP').onclick=()=>setView('proc',1);$('#tabL').onclick=()=>setView('log',1);
$('#find').oninput=e=>{F=e.target.value.trim().toLowerCase();draw()};

for(const[k,t]of OPTS){const l=document.createElement('label');l.innerHTML=`<input type="checkbox">${t}`;l.firstChild.onchange=e=>api().option(k,e.target.checked);$('#opts').append(l)}
const rb=document.createElement('button');rb.innerHTML=ic('refresh')+'Refresh devices';rb.onclick=()=>api().action('refresh');$('#opts').append(rb);
for(const[k,t,lo]of[['cancel','Cancel task'],['export','Export',1],['clear','Clear',1],['copylog','Copy log',1]]){const b=document.createElement('button');b.id=k;b.textContent=t;if(lo)b.className='logonly';
 b.onclick=()=>{if(k=='cancel')return api().cancel();if(k=='copylog')return copyText(LOG.join('\n'),'Log copied');if(k=='clear'){$('pre').textContent='';LOG.length=0}api().action(k)};$('#logbar').append(b)}
$('#pCancel').onclick=()=>api().cancel();

const sel=(k,a)=>`<select data-k="${k}">${a.map(v=>`<option>${v}</option>`).join('')}</select>`;
const form=document.createElement('div');form.className='form';form.innerHTML=`<label>Table ${sel('table',['gpt','msdos'])}</label><label>Partition for ${sel('part_for',['exfat','ext4','vfat','none'])}</label><label>Filesystem ${sel('fs',['exfat','ext4','vfat'])}</label><label>Label <input type="text" data-k="label" maxlength="16" size="12"></label>`;
form.oninput=e=>api().option(e.target.dataset.k,e.target.value);

function kindOf(r){const m=(r.model+' '+r.label).toLowerCase(),n=r.name;
 if(r.type=='loop')return 'image';
 if(/mmcblk/.test(n)||/card reader|sdxc|sdhc|microsd|sd\/mmc/.test(m))return 'sdcard';
 if(/android|iphone|ipad|galaxy|pixel|redmi|xiaomi|oneplus|huawei|oppo|vivo|realme|samsung sm-|phone|tecno|infinix|nokia|motorola|mtp/.test(m))return 'phone';
 if(/nvme/.test(n))return 'nvme';
 if(r.usb)return(/ssd|portable|passport|elements|expansion|my book|backup|hdd|external/.test(m)||r.bytes>256e9)?'extdrive':'usb';
 return/ssd|solid/.test(m)?'ssd':'hdd'}
function meta(){const M={};let idx=-1,root=null;for(const d of S.devices){if(d.depth==0){idx++;root=d}M[d.name]={color:PAL[idx%PAL.length],idx,kind:kindOf(root),root}}return M}
function visible(){if(!F)return S.devices;const out=[];let grp=[];const flush=()=>{if(grp.some(d=>(d.name+' '+d.label+' '+d.model+' '+d.fs+' '+d.size).toLowerCase().includes(F)))out.push(...grp);grp=[]};for(const d of S.devices){if(d.depth==0)flush();grp.push(d)}flush();return out}
const K=()=>JSON.stringify([S.devices,S.selected,S.busy,S.task,S.pct==null,F]);

function button(box,k,cls,html,d,color){const b=document.createElement('button');b.className=cls;b.innerHTML=html;if(color)b.style.setProperty('--c',color);
 const run=S.busy&&S.task==k;b.disabled=S.busy||(!d&&k!='kernel');
 if(run){b.classList.add('running');b.insertAdjacentHTML('beforeend','<span class="pbar'+(S.pct==null?' ind':'')+'"><i></i></span>')}
 b.onclick=()=>local[k]?local[k]():api().action(k);box.append(b);return b}

function draw(){
 seen=K();const fresh=S.selected!=lastSel;lastSel=S.selected;document.body.classList.toggle('fresh',fresh);
 const M=meta(),list=visible();
 $('aside').innerHTML=list.map(d=>{const m=M[d.name];return `<button class="dev ${d.name==S.selected?'on':''} ${d.depth?'sub':'root'}" data-n="${esc(d.name)}" style="--c:${m.color};padding-left:${7+d.depth*14}px">${ic(d.protected?'lock':d.depth?'part':KICON[m.kind])}<div>${esc(d.label||d.name.replace('/dev/',''))}<small>${esc(d.size+' · '+(d.fs||d.model||d.type))}</small></div></button>`}).join('')||`<div class="none" style="padding:8px">${S.devices.length?'No devices match.':'No devices found.'}</div>`;
 for(const b of document.querySelectorAll('.dev'))b.onclick=()=>{S.selected=b.dataset.n;draw();api().select(b.dataset.n)};
 const i=S.devices.findIndex(x=>x.name==S.selected),d=S.devices[i],m=d&&M[d.name];
 const hero=$('.hero');hero.className='hero'+(S.busy?' busy':'');hero.style.setProperty('--dc',m?m.color:'var(--blue)');
 const title=d?(d.depth?(d.label||d.name.replace('/dev/','')):(d.model||d.label||d.name)):'Select a device';
 hero.innerHTML=(m?ART[m.kind]:ART.hdd)+`<div><h1>${esc(title)}</h1><div class="sub">${d?esc([d.name,d.size,d.fs,d.serial&&'serial '+d.serial,d.mounts.length&&'mounted at '+d.mounts.join(' and ')].filter(Boolean).join(', ')):'Choose a disk or partition from the left.'}</div>${d?`<span class="pill ${d.protected||d.ro?'warn':''}">${d.protected?'Protected: '+esc(d.protected):d.ro?'Read-only':'Not protected'}</span><span class="chip">${KIND[m.kind]}</span>`:''}</div>`;
 const big=$('.big');big.textContent='';for(const[k,n,t,c]of BIG)button(big,k,'',ic(n)+t,d,c.split(',')[1]).style.background=`linear-gradient(135deg,${c})`;
 let parts=[],end=i+1;if(d){while(end<S.devices.length&&S.devices[end].depth>d.depth)end++;parts=S.devices.slice(i+1,end).filter(x=>x.depth==d.depth+1)}
 const segs=parts.length?parts.map(x=>[x.bytes/d.bytes*100,(x.label||x.name.replace('/dev/',''))+' '+x.size]):d&&d.used!==null?[[d.used,d.used+'% used']]:[];
 const col=n=>parts.length?PAL[(m.idx+n)%PAL.length]:m.color;
 $('#capacity').innerHTML=d?`<h2>Capacity, ${esc(d.size)}</h2><div class="cap">${segs.map((x,n)=>`<i style="width:${x[0]}%;background:${col(n)}"></i>`).join('')}</div><div class="key">${segs.map((x,n)=>`<span><b style="background:${col(n)}"></b>${esc(x[1])}</span>`).join('')||'Mount it to see used space.'}</div>`:'';
 const root=$('#sections');root.textContent='';let c=0;
 for(const[title,...items]of GROUPS){const h=document.createElement('h2');h.textContent=title;root.append(h);if(title=='Partition and format')root.append(form);const g=document.createElement('div');g.className='grid';root.append(g);
  for(const[k,n,t,s,col,x]of items){const b=button(g,k,'tile'+(x?' danger':''),`<span class="ib">${ic(n)}</span><span>${t}<small>${s}</small></span>`,d,col);b.style.setProperty('--i',c++)}}
}
function hist(){$('#hist').innerHTML=HIST.length?HIST.map(h=>`<li style="--c:${COL[h.t]||'var(--blue)'}"><i></i><span>${esc(h.l)}<small>${esc(h.at)} · took ${fmt(h.s)}</small></span></li>`).join(''):'<li class="none">Nothing yet.</li>'}
function proc(){
 const busy=S.busy;$('#proc').classList.toggle('idle',!busy);
 $('#pTitle').textContent=busy?S.taskLabel:'No task running';
 $('#pSub').textContent=busy?[S.taskDev,S.taskSub].filter(Boolean).join(' · '):'Pick a device and run an action.';
 $('#pTime').textContent=busy?fmt(S.elapsed):'';
 const bar=$('#pBar'),ind=busy&&S.pct==null;bar.className='bar'+(ind?' ind':'');bar.firstChild.style.width=ind?'':(busy?S.pct:0)+'%';
 $('#pPct').textContent=busy?(S.pct==null?'Working…':S.pct+'%'):'';
 $('#pCmd').textContent=busy&&S.cmd?'$ '+S.cmd:'';
 $('#pCancel').disabled=!S.cancellable;
 if(outN!=LOG.length){outN=LOG.length;const o=$('#pOut');o.textContent=LOG.slice(-8).join('\n');o.scrollTop=o.scrollHeight}}
function ask(q){const m=$('dialog'),i=m.querySelector('input');shown=q.id;m.querySelector('h3').textContent=q.title;m.querySelector('p').textContent=q.text;i.value='';i.hidden=q.kind!='text';$('#no').hidden=q.kind=='info';
 const done=v=>{m.close();api().answer(q.id,v)};$('#yes').onclick=()=>done(q.kind=='text'?i.value:true);$('#no').onclick=()=>done(q.kind=='text'?null:false);m.oncancel=e=>{e.preventDefault();$(q.kind=='info'?'#yes':'#no').click()};i.onkeydown=e=>{if(e.key=='Enter')$('#yes').click()};m.showModal();(q.kind=='text'?i:$(q.kind=='info'?'#yes':'#no')).focus()}
async function poll(){
 try{S=await api().state(next,gen);
  if(S.generation!=gen){gen=S.generation;$('pre').textContent='';LOG.length=0;outN=-1}
  next=S.next;
  if(!prefsOn){prefsOn=true;if(S.prefs.theme)setTheme(S.prefs.theme,0);if(S.prefs.view)setView(S.prefs.view,0)}
  if(S.lines.length){LOG.push(...S.lines);if(LOG.length>4000)LOG.splice(0,LOG.length-3000);const p=$('pre');p.append(S.lines.join('\n')+'\n');p.scrollTop=p.scrollHeight}
  if(S.busy){lastLabel=S.taskLabel;lastSecs=S.elapsed;lastTask=S.task}
  if(wasBusy&&!S.busy){HIST.unshift({l:lastLabel,t:lastTask,s:lastSecs,at:new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})});HIST.length=Math.min(HIST.length,6);hist();toast(lastLabel+' finished in '+fmt(lastSecs))}
  wasBusy=S.busy;
  if(K()!=seen)draw();
  proc();
  document.documentElement.style.setProperty('--pct',(S.pct==null?0:S.pct)+'%');
  $('#status').textContent=S.status;$('#spin').className=S.busy?'spin':'';$('#cancel').disabled=!S.cancellable;
  if(S.dialog&&S.dialog.id!=shown)ask(S.dialog)}finally{setTimeout(poll,250)}}
addEventListener('keydown',e=>{
 if(e.ctrlKey&&!e.shiftKey&&!e.altKey){const k=e.key.toLowerCase();
  if(k=='r'){e.preventDefault();api().action('refresh')}else if(k=='l'){e.preventDefault();setView(view=='proc'?'log':'proc',1)}else if(k=='t'){e.preventDefault();setTheme(theme=='dark'?'light':'dark',1)}return}
 const t=e.target.tagName;if(t=='INPUT'||t=='SELECT'||t=='TEXTAREA'||document.querySelector('dialog[open]'))return;
 if(e.key=='/'){e.preventDefault();$('#find').focus()}
 else if(e.key=='ArrowDown'||e.key=='ArrowUp'){const l=visible(),i=l.findIndex(x=>x.name==S.selected),n=l[i+(e.key=='ArrowDown'?1:-1)];if(n){e.preventDefault();S.selected=n.name;draw();api().select(n.name)}}});
hist();draw();window.addEventListener('pywebviewready',poll);
</script>
'''


class Api:
    """The only functions the page can call."""
    def __init__(self, app):
        self._app = app

    def state(self, since, generation):
        a = self._app
        if generation != a.generation:
            since = 0
        lines = a.lines[since:]
        if a.busy:
            if a.t0 is None:
                a.t0 = time.time()
        else:
            a.t0 = None
        args = getattr(a.proc, "args", None) if a.busy else None
        cmd = " ".join(map(str, args)) if isinstance(args, (list, tuple)) else str(args or "")
        label = a.task_label or a.title_running or "Working"
        sub = a.title_running if a.title_running and a.title_running != label else ""
        return {"devices": a.devices, "selected": a.tree.get(), "lines": lines, "next": since + len(lines),
                "generation": a.generation, "status": a.status.get(), "busy": a.busy,
                "cancellable": a.cancellable, "dialog": messagebox.current,
                "task": a.task_key, "taskLabel": label, "taskSub": sub, "taskDev": a.task_dev,
                "pct": progress(a) if a.busy else None,
                "elapsed": int(time.time() - a.t0) if a.t0 else 0,
                "cmd": cmd[:240], "prefs": a.prefs}

    def select(self, name):
        if name in self._app.nodes:
            self._app.tree.set(name)

    def answer(self, number, value):
        messagebox.answer(number, value)

    def option(self, key, value):
        a = self._app
        if key in ("theme", "view"):
            a.prefs[key] = str(value)
            a.save_prefs()
        elif key in ("dry", "loops", "ro", "sat"):
            getattr(a, key).set(bool(value))
        elif key in ("table", "part_for", "fs", "label"):
            getattr(a, key).set(str(value))
        if key == "loops":
            a.refresh()

    def cancel(self):
        self._app.cancel()

    def action(self, key):
        a = self._app
        actions = {
            "health": lambda: a.smart("-H", "-i"), "all": lambda: a.smart("-x"),
            "attrs": lambda: a.smart("-A"),
            "short": lambda: a.smart("-t", "short"), "long": lambda: a.smart("-t", "long"),
            "selflog": lambda: a.smart("-l", "selftest"), "errlog": lambda: a.smart("-l", "error"),
            "abort": lambda: a.smart("-X"), "kernel": a.kernel, "surface": a.surface, "speed": a.speed,
            "details": a.details, "mount": a.mount, "unmount": a.unmount,
            "check": lambda: a.fsck(False), "repair": lambda: a.fsck(True), "users": a.users,
            "image": a.image, "poweroff": a.power_off, "table": a.new_table, "format": a.format,
            "erase": a.erase, "layout": a.x_layout, "ids": a.x_ids, "usage": a.x_usage,
            "sync": a.x_sync, "open": a.x_open,
            "refresh": a.refresh, "export": a.export, "clear": a.clear}
        if key in actions and a.action_lock.acquire(blocking=False):
            try:
                if key in TASK_NAMES:
                    a.task_key, a.task_label = key, TASK_NAMES[key]
                    a.task_dev, a.task_line0 = a.tree.get(), len(a.lines)
                actions[key]()
            except Exception as e:
                a.write(f"Error: {e}")
            finally:
                a.action_lock.release()


def main():
    app = App()
    window = webview.create_window("AcrDiskFix", html=PAGE, js_api=Api(app), width=1440, height=860,
                                   min_size=(1180, 660), background_color="#ffffff")
    filedialog.window = window

    def closing():
        if app.busy and not app.cancellable:
            app.status.set("Wait for the task to finish before closing.")
            return False
        app.cancel()

    window.events.closing += closing

    def start():
        threading.Thread(target=app.background, daemon=True).start()
        app.check_tools()

    webview.start(start, gui="qt")


if __name__ == "__main__":
    if os.geteuid() == 0:
        sys.exit("Run AcrDiskFix as your normal user. It asks for root only when needed.")
    main()