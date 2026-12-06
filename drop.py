#!/usr/bin/env python3
"""Drop – jednoduchý „AirDrop“ pro lokální síť.

Spusť na jednom počítači (python3 drop.py). Ostatní zařízení (Windows, telefon…)
nic instalovat nemusí: stačí v prohlížeči otevřít adresu, kterou Drop vypíše.
Soubory jdou oběma směry. Pokud Drop běží na víc počítačích, najdou se samy.
Přijaté soubory se ukládají do Stažené/Drop. Jen standardní knihovna Pythonu.
"""
import http.client
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser

PORT = int(os.environ.get("DROP_PORT", 8765))
DISCOVERY_PORT = 8766
NAME = os.environ.get("DROP_NAME") or socket.gethostname().split(".")[0]
ID = uuid.uuid4().hex
SAVE_DIR = os.environ.get("DROP_DIR") or os.path.join(os.path.expanduser("~"), "Downloads", "Drop")
OUTBOX = os.path.join(tempfile.gettempdir(), f"drop-outbox-{PORT}")
CHUNK = 1024 * 1024
PEER_TIMEOUT = 7      # jiné Drop aplikace se hlásí každé 2 s
WEB_TIMEOUT = 90      # prohlížeč na pozadí se může ozývat i řídce

peers = {}      # id -> {name, ip, port, seen}            (jiné instance Drop)
clients = {}    # id -> {name, ip, seen, outbox: [...]}   (prohlížeče bez instalace)
received = []   # [{name, size, sender, time}]
lock = threading.Lock()
CLIENT_RE = re.compile(r"^w[a-z0-9]{6,40}$")


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # nic se neodešle, jen zjistí rozhraní
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ---------------------------------------------------------------- discovery
def broadcaster():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    msg = json.dumps({"app": "drop", "id": ID, "name": NAME, "port": PORT}).encode()
    while True:
        targets = {"255.255.255.255"}
        ip = local_ip()
        if ip != "127.0.0.1":
            targets.add(ip.rsplit(".", 1)[0] + ".255")
        for t in targets:
            try:
                s.sendto(msg, (t, DISCOVERY_PORT))
            except OSError:
                pass
        time.sleep(2)


def listener():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    s.bind(("", DISCOVERY_PORT))
    while True:
        data, (ip, _) = s.recvfrom(4096)
        try:
            m = json.loads(data)
            if m.get("app") != "drop" or m.get("id") == ID:
                continue
            with lock:
                peers[str(m["id"])] = {
                    "name": str(m.get("name", "?"))[:64],
                    "ip": ip,
                    "port": int(m.get("port", 8765)),
                    "seen": time.time(),
                }
        except (ValueError, KeyError, TypeError):
            continue


# ---------------------------------------------------------------- files
def safe_name(name):
    name = os.path.basename(name.replace("\\", "/")).strip().strip(".")
    for ch in '<>:"/\\|?*\0':
        name = name.replace(ch, "_")
    return name[:200] or "soubor"


def unique_path(name):
    base, ext = os.path.splitext(name)
    path, i = os.path.join(SAVE_DIR, name), 1
    while os.path.exists(path):
        path = os.path.join(SAVE_DIR, f"{base} ({i}){ext}")
        i += 1
    return path


def open_folder():
    os.makedirs(SAVE_DIR, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(SAVE_DIR)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", SAVE_DIR])
    else:
        subprocess.Popen(["xdg-open", SAVE_DIR])


TRAY = None    # ikona v liště (pystray), pokud běží s --tray


def notify(text):
    print(text, flush=True)
    if TRAY is not None:
        try:
            TRAY.notify(text, "NovuAir")
            return
        except Exception:
            pass
    if sys.platform == "darwin":
        script = f'display notification {json.dumps(text)} with title "Drop"'
        subprocess.Popen(["osascript", "-e", script], stderr=subprocess.DEVNULL)


def content_disposition(name):
    ascii_name = name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name)}"


# ---------------------------------------------------------------- http
class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "Drop/1.1"

    def log_message(self, *args):
        pass

    def is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def reply(self, code, body=b"", ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def route(self):
        u = urllib.parse.urlparse(self.path)
        return u.path, dict(urllib.parse.parse_qsl(u.query))

    def body_length(self):
        try:
            return int(self.headers.get("Content-Length", ""))
        except ValueError:
            return None

    def read_body_to(self, path, length):
        remaining = length
        with open(path, "wb") as f:
            while remaining > 0:
                chunk = self.rfile.read(min(CHUNK, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining:
            raise IOError("přenos přerušen")

    # ---- GET
    def do_GET(self):
        path, q = self.route()
        if path == "/":
            self.reply(200, PAGE, "text/html; charset=utf-8")
        elif path == "/api/state":
            self.handle_state(q)
        elif path == "/download":
            self.handle_download(q)
        else:
            self.reply(404, {"error": "nenalezeno"})

    def handle_state(self, q):
        now = time.time()
        base = {"name": NAME, "url": f"http://{local_ip()}:{PORT}", "local": self.is_local()}
        if not self.is_local():
            cid = q.get("client", "")
            files = []
            if CLIENT_RE.match(cid):
                with lock:
                    c = clients.setdefault(cid, {"outbox": []})
                    c.update(name=str(q.get("cname", "Prohlížeč"))[:40] or "Prohlížeč",
                             ip=self.client_address[0], seen=now)
                    files = [{"fid": f["fid"], "name": f["name"], "size": f["size"]} for f in c["outbox"]]
            return self.reply(200, {**base, "files": files})
        with lock:
            for k in [k for k, p in peers.items() if now - p["seen"] > PEER_TIMEOUT]:
                del peers[k]
            plist = [{"id": k, "name": p["name"], "ip": p["ip"], "web": False} for k, p in peers.items()]
            plist += [{"id": k, "name": c["name"], "ip": c["ip"], "web": True}
                      for k, c in clients.items() if now - c["seen"] < WEB_TIMEOUT]
            rec = list(received[-30:])
        plist.sort(key=lambda p: p["name"].lower())
        self.reply(200, {**base, "folder": SAVE_DIR, "peers": plist, "received": rec})

    def handle_download(self, q):
        cid, fid = q.get("client", ""), q.get("fid", "")
        with lock:
            c = clients.get(cid)
            entry = next((f for f in c["outbox"] if f["fid"] == fid), None) if c else None
        if not entry or not os.path.exists(entry["path"]):
            return self.reply(404, {"error": "soubor už není k dispozici"})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(entry["size"]))
        self.send_header("Content-Disposition", content_disposition(entry["name"]))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(entry["path"], "rb") as f:
                shutil.copyfileobj(f, self.wfile, CHUNK)
        except OSError:
            return  # stahování přerušeno – soubor necháme ve frontě
        with lock:
            if entry in c["outbox"]:
                c["outbox"].remove(entry)
        try:
            os.remove(entry["path"])
        except OSError:
            pass

    # ---- POST
    def do_POST(self):
        path, q = self.route()
        if path == "/upload":
            self.handle_upload(q)
        elif path == "/send" and self.is_local():
            if q.get("peer", "") in clients:
                self.handle_send_web(q)
            else:
                self.handle_send(q)
        elif path == "/quit" and self.is_local() and self.headers.get("X-NovuAir") == "quit":
            self.reply(200, {"ok": True})
            threading.Thread(target=self.server.quit, daemon=True).start()
        elif path == "/open-folder" and self.is_local():
            open_folder()
            self.reply(200, {"ok": True})
        else:
            self.reply(403, {"error": "zakázáno"})

    def handle_upload(self, q):
        length = self.body_length()
        if length is None:
            return self.reply(411, {"error": "chybí délka"})
        name = safe_name(q.get("name", "soubor"))
        sender = q.get("from") or self.client_address[0]
        os.makedirs(SAVE_DIR, exist_ok=True)
        final = unique_path(name)
        tmp = final + ".part"
        try:
            self.read_body_to(tmp, length)
            os.replace(tmp, final)
        except Exception as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self.reply(500, {"error": str(e)})
        with lock:
            received.append({"name": os.path.basename(final), "size": length,
                             "sender": sender[:64], "time": time.time()})
        notify(f"Přijato od {sender}: {os.path.basename(final)}")
        self.reply(200, {"ok": True, "saved": os.path.basename(final)})

    def handle_send_web(self, q):
        """Soubor pro prohlížeč: uloží se do fronty a prohlížeč si ho stáhne."""
        length = self.body_length()
        if length is None:
            return self.reply(411, {"error": "chybí délka"})
        os.makedirs(OUTBOX, exist_ok=True)
        fid = uuid.uuid4().hex
        path = os.path.join(OUTBOX, fid)
        try:
            self.read_body_to(path, length)
        except Exception as e:
            try:
                os.remove(path)
            except OSError:
                pass
            return self.reply(500, {"error": str(e)})
        with lock:
            c = clients.get(q["peer"])
            if not c:
                os.remove(path)
                return self.reply(404, {"error": "prohlížeč už není připojený"})
            c["outbox"].append({"fid": fid, "name": safe_name(q.get("name", "soubor")),
                                "size": length, "path": path})
        self.reply(200, {"ok": True, "queued": True})

    def handle_send(self, q):
        with lock:
            peer = peers.get(q.get("peer", ""))
        if not peer:
            return self.reply(404, {"error": "zařízení už není v síti"})
        length = self.body_length()
        if length is None:
            return self.reply(411, {"error": "chybí délka"})
        qs = urllib.parse.urlencode({"name": q.get("name", "soubor"), "from": NAME})
        try:
            conn = http.client.HTTPConnection(peer["ip"], peer["port"], timeout=60)
            conn.putrequest("POST", "/upload?" + qs)
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(length))
            conn.endheaders()
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(CHUNK, remaining))
                if not chunk:
                    break
                conn.send(chunk)
                remaining -= len(chunk)
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            self.reply(resp.status, body)
        except OSError as e:
            self.reply(502, {"error": f"nelze se spojit s {peer['name']}: {e}"})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"
    on_quit = None

    def quit(self):
        if self.on_quit:
            self.on_quit()      # ikona v liště ukončí smyčku a tím i aplikaci
        else:
            self.shutdown()


PAGE = r"""<!doctype html>
<html lang="cs"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Drop</title>
<style>
:root{--bg:#f5f5f7;--card:#fff;--fg:#1d1d1f;--mut:#86868b;--acc:#0a84ff;--line:#e5e5ea}
@media (prefers-color-scheme:dark){:root{--bg:#1c1c1e;--card:#2c2c2e;--fg:#f5f5f7;--mut:#98989d;--line:#3a3a3c}}
*{box-sizing:border-box}body{margin:0;font:15px/1.4 -apple-system,"Segoe UI",system-ui,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:720px;margin:0 auto;padding:32px 20px}
h1{font-size:28px;margin:0}.sub{color:var(--mut);margin:4px 0 28px}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:28px 0 10px;display:flex;justify-content:space-between}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px}
.dev{background:var(--card);border:2px dashed var(--line);border-radius:16px;padding:22px 12px;text-align:center;cursor:pointer;transition:.15s;position:relative;overflow:hidden}
.dev:hover,.dev.over{border-color:var(--acc);transform:translateY(-2px)}
.ico{width:52px;height:52px;border-radius:50%;background:var(--acc);color:#fff;display:grid;place-items:center;margin:0 auto 10px;font-size:22px;font-weight:600}
.web .ico{background:#5e5ce6}
.nm{font-weight:600;word-break:break-word}.ip{color:var(--mut);font-size:12px}
.bar{position:absolute;left:0;bottom:0;height:4px;background:var(--acc);width:0;transition:width .1s}
.st{font-size:12px;color:var(--mut);min-height:16px;margin-top:4px}
.empty{color:var(--mut);background:var(--card);border-radius:16px;padding:22px;text-align:center;grid-column:1/-1}
ul{list-style:none;padding:0;margin:0;background:var(--card);border-radius:16px;overflow:hidden}
li{padding:10px 16px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;gap:12px}li:last-child{border:0}
li .m{color:var(--mut);white-space:nowrap;font-size:13px}
a,button{background:none;border:0;color:var(--acc);font:inherit;cursor:pointer;padding:0;text-decoration:none;text-transform:none;letter-spacing:0}
.hint{color:var(--mut);font-size:13px;margin-top:24px}
code{background:var(--card);padding:2px 6px;border-radius:6px;user-select:all}
</style></head><body><main>
<h1>Drop</h1><div class="sub" id="sub">…</div>
<h2 id="sendh">Zařízení v síti</h2><div class="grid" id="peers"></div>
<h2><span id="recvh">Přijaté</span><button id="open">Otevřít složku</button></h2><ul id="list"></ul>
<div class="hint" id="hint"></div>
<input type="file" id="pick" multiple hidden>
</main><script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=n=>n<1024?n+' B':n<1048576?(n/1024).toFixed(0)+' kB':n<1073741824?(n/1048576).toFixed(1)+' MB':(n/1073741824).toFixed(2)+' GB';
function guess(){const u=navigator.userAgent;const b=/iPhone/.test(u)?'iPhone':/iPad/.test(u)?'iPad':/Android/.test(u)?'Android':/Windows/.test(u)?'Windows PC':/Mac/.test(u)?'Mac':'Prohlížeč';return b+' '+Math.random().toString(36).slice(2,5).toUpperCase()}
const CID=localStorage.dropId||(localStorage.dropId='w'+Math.random().toString(36).slice(2,12)+Date.now().toString(36));
const CNAME=localStorage.dropName||(localStorage.dropName=guess());
let S=null,target=null,busy={},fetched=new Set();
function card(p){return `<div class="dev${p.web?' web':''}" data-id="${esc(p.id)}"><div class="ico">${esc((p.name[0]||'?').toUpperCase())}</div><div class="nm">${esc(p.name)}</div><div class="ip">${esc(p.ip)}</div><div class="st"></div><div class="bar"></div></div>`}
function setCards(list,empty){
  if(Object.keys(busy).length)return;
  const ids=list.map(p=>p.id+p.name).join();
  if($('peers').dataset.ids===ids&&$('peers').children.length)return;
  $('peers').dataset.ids=ids;
  $('peers').innerHTML=list.length?list.map(card).join(''):`<div class="empty">${empty}</div>`;
}
async function refresh(){
  try{S=await (await fetch('/api/state?client='+CID+'&cname='+encodeURIComponent(CNAME),{cache:'no-store'})).json()}
  catch(e){$('sub').textContent='Spojení s Drop se ztratilo…';return}
  if(!S.local){
    $('sub').textContent='Připojeno k počítači '+S.name+' · tento prohlížeč je „'+CNAME+'“';
    $('sendh').textContent='Poslat soubory';$('recvh').textContent='Od '+S.name;$('open').hidden=true;
    setCards([{id:'__self',name:S.name,ip:'klepni nebo sem přetáhni soubory'}]);
    $('list').innerHTML=S.files.length?S.files.map(f=>`<li><span>${esc(f.name)}</span><span class="m">${fmt(f.size)} · <a href="${dl(f)}">Stáhnout</a></span></li>`).join(''):'<li><span class="m">Zatím nic – nech stránku otevřenou, soubory se stáhnou samy</span></li>';
    for(const f of S.files)if(!fetched.has(f.fid)){fetched.add(f.fid);const a=document.createElement('a');a.href=dl(f);a.download=f.name;document.body.appendChild(a);a.click();a.remove()}
    $('hint').textContent='';return;
  }
  $('sub').textContent='Tento počítač: '+S.name;
  setCards(S.peers.map(p=>({...p,ip:p.web?'prohlížeč · '+p.ip:p.ip})),'Zatím nikdo. Na Windows nebo telefonu otevři v prohlížeči adresu níže.');
  $('list').innerHTML=S.received.length?S.received.slice().reverse().map(r=>`<li><span>${esc(r.name)}</span><span class="m">${fmt(r.size)} · ${esc(r.sender)}</span></li>`).join(''):'<li><span class="m">Zatím nic</span></li>';
  $('hint').innerHTML='Na jiném zařízení ve stejné Wi-Fi otevři <code>'+esc(S.url)+'</code> – nic se neinstaluje.';
}
const dl=f=>'/download?client='+CID+'&fid='+f.fid;
function send(id,files){
  const el=document.querySelector(`.dev[data-id="${CSS.escape(id)}"]`);if(!el||!files.length)return;
  busy[id]=1;const st=el.querySelector('.st'),bar=el.querySelector('.bar');
  const total=files.reduce((a,f)=>a+f.size,0)||1;let done=0,i=0,queued=false;
  const fail=m=>{st.textContent='✕ '+m;bar.style.width=0;delete busy[id]};
  const next=()=>{
    if(i>=files.length){st.textContent=queued?'Odesláno – stahuje se ✓':'Odesláno ✓';bar.style.width=0;delete busy[id];setTimeout(()=>st.textContent='',5000);return}
    const f=files[i++],x=new XMLHttpRequest();
    x.open('POST',id==='__self'?'/upload?name='+encodeURIComponent(f.name)+'&from='+encodeURIComponent(CNAME):'/send?peer='+encodeURIComponent(id)+'&name='+encodeURIComponent(f.name));
    x.upload.onprogress=e=>{const p=(done+e.loaded)/total*100;bar.style.width=p+'%';st.textContent=`${i}/${files.length} · ${p.toFixed(0)} %`};
    x.onload=()=>{let r={};try{r=JSON.parse(x.responseText)}catch(e){}if(x.status!==200)return fail(r.error||'chyba');queued=queued||r.queued;done+=f.size;next()};
    x.onerror=()=>fail('spojení selhalo');
    x.send(f);
  };next();
}
const devOf=e=>e.target.closest&&e.target.closest('.dev');
$('peers').addEventListener('click',e=>{const d=devOf(e);if(d){target=d.dataset.id;$('pick').click()}});
$('pick').addEventListener('change',e=>{send(target,[...e.target.files]);e.target.value=''});
$('peers').addEventListener('dragover',e=>{const d=devOf(e);if(d){e.preventDefault();d.classList.add('over')}});
$('peers').addEventListener('dragleave',e=>{const d=devOf(e);if(d)d.classList.remove('over')});
$('peers').addEventListener('drop',e=>{const d=devOf(e);if(!d)return;e.preventDefault();d.classList.remove('over');send(d.dataset.id,[...e.dataTransfer.files].filter(f=>f.size||f.type))});
document.addEventListener('dragover',e=>e.preventDefault());document.addEventListener('drop',e=>e.preventDefault());
$('open').onclick=()=>fetch('/open-folder',{method:'POST'});
refresh();setInterval(refresh,2000);
</script></body></html>"""


# ---------------------------------------------------------------- background / autostart
APP = "NovuAir"
SCRIPT = os.path.abspath(__file__)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def data_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
    path = os.path.join(base, APP)
    os.makedirs(path, exist_ok=True)
    return path


def background_python():
    """pythonw.exe běží bez okna konzole; jinde stačí běžný interpret."""
    if sys.platform == "win32":
        w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(w):
            return w
    return sys.executable


def autostart_command():
    return f'"{background_python()}" "{SCRIPT}" --tray'


def autostart_enabled():
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
            return True
    except OSError:
        return False


def set_autostart(on):
    if sys.platform != "win32":
        print("Autostart is set up automatically only on Windows.")
        return False
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, APP)
            except OSError:
                pass
    return True


def start_in_background():
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([background_python(), SCRIPT, "--tray"], cwd=os.path.dirname(SCRIPT),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=flags, close_fds=True)


def install():
    if set_autostart(True):
        print(f"{APP} will start automatically when you sign in to Windows.")
    start_in_background()
    print(f"{APP} is now running in the background. Look for its icon in the system tray.")
    print(f"Open it any time at http://localhost:{PORT}")


def uninstall():
    if set_autostart(False):
        print(f"{APP} will no longer start with Windows.")
    try:
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=3)
        conn.request("POST", "/quit", headers={"X-NovuAir": "quit"})
        conn.getresponse().read()
        print(f"The running {APP} was stopped.")
    except OSError:
        pass


def tray_image():
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=(10, 132, 255, 255))
    d.polygon([(32, 13), (49, 33), (38, 33), (38, 51), (26, 51), (26, 33), (15, 33)], fill="white")
    return img


def run_tray(server):
    """Ikona v oznamovací oblasti. Bez pystray/Pillow běží Drop dál, jen bez ikony."""
    global TRAY
    try:
        import pystray
        image = tray_image()
    except ImportError:
        print("pystray/Pillow not installed - running without a tray icon.", flush=True)
        server.serve_forever()
        return
    url = f"http://localhost:{PORT}"

    def quit_app(icon, _item):
        icon.stop()

    items = [
        pystray.MenuItem(f"Open {APP}", lambda: webbrowser.open(url), default=True),
        pystray.MenuItem("Open received files", lambda: open_folder()),
    ]
    if sys.platform == "win32":
        items.append(pystray.MenuItem("Start with Windows", lambda: set_autostart(not autostart_enabled()),
                                      checked=lambda _item: autostart_enabled()))
    items += [pystray.Menu.SEPARATOR, pystray.MenuItem("Quit", quit_app)]
    TRAY = pystray.Icon(APP, image, f"{APP} – {NAME}", pystray.Menu(*items))
    server.on_quit = TRAY.stop
    threading.Thread(target=server.serve_forever, daemon=True).start()
    TRAY.run()
    TRAY = None


def main():
    args = sys.argv[1:]
    if "--install" in args:
        return install()
    if "--uninstall" in args:
        return uninstall()
    tray = "--tray" in args
    if sys.stdout is None or sys.stderr is None:  # pythonw.exe: žádná konzole
        log = open(os.path.join(data_dir(), "drop.log"), "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stderr = log
    try:
        server = Server(("", PORT), Handler)
    except OSError:
        print(f"Port {PORT} je obsazený – Drop už nejspíš běží. Otevírám ho v prohlížeči.")
        webbrowser.open(f"http://localhost:{PORT}")
        return
    shutil.rmtree(OUTBOX, ignore_errors=True)
    threading.Thread(target=listener, daemon=True).start()
    threading.Thread(target=broadcaster, daemon=True).start()
    url = f"http://localhost:{PORT}"
    print(f"Drop běží jako „{NAME}“")
    print(f"  Tady:             {url}")
    print(f"  Z Windows/mobilu: http://{local_ip()}:{PORT}   (stejná Wi-Fi)")
    print(f"  Přijaté soubory:  {SAVE_DIR}", flush=True)
    try:
        if tray:
            run_tray(server)
        else:
            print("Ukončíš Ctrl+C (nebo zavřením okna).")
            if not os.environ.get("DROP_NO_BROWSER"):
                webbrowser.open(url)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        shutil.rmtree(OUTBOX, ignore_errors=True)


if __name__ == "__main__":
    main()
