"""Model files to phones over Wi-Fi, one phone at a time (coordinator, after the 10:13Z power cut: no multi-GB USB
copies on the hub).

    py wifimodel.py P1,P2,P3,P4,P7 C:\\Models\\Huihui-gemma-4-E2B-it-abliterated.i1-Q4_0.gguf

The laptop serves the one file, read-only, on its LAN address at a fixed port under a random one-time path, capped
at about 10 MB/s, and stops as soon as the copy is done (or after 30 minutes). The phone fetches it as root with
Termux's curl into /data/geeg/evalmodels/<file>, checks sha256 and keeps it there; each run then hard-links (or
copies) it where it needs it. Undo line per phone: rm the file.

The laptop's sha256 of a file is worked out once and kept in C:\\Geeg\\farm\\model_sha.json (by name, size, mtime),
never during a run.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import secrets
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
def _lan_ip(default: str = "192.168.1.7") -> str:
    """The laptop's own address on its current network (no packet is sent); the home default if none."""
    import os
    import socket
    if os.environ.get("GEEG_LAN_IP"):
        return os.environ["GEEG_LAN_IP"]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
            so.connect(("192.168.1.1", 9))
            return so.getsockname()[0]
    except OSError:
        return default


HOST, PORT = _lan_ip(), 8790
RATE = int(float(__import__("os").environ.get("WIFI_RATE_MB", "10")) * 1024 * 1024)
DIR = "/data/geeg/evalmodels"
TX = "/data/data/com.termux/files/usr"
SHAS = Path(r"C:\Geeg\farm\model_sha.json")


def sha_of(path: Path, store: Path | None = None) -> str:
    store = store or SHAS
    st = path.stat()
    key = f"{path.name}|{st.st_size}|{int(st.st_mtime)}"
    try:
        known = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    if key not in known:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for b in iter(lambda: f.read(1 << 22), b""):
                h.update(b)
        known[key] = h.hexdigest()
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps(known, indent=1), encoding="utf-8")
    return known[key]


class OneFile:
    """Serves one file at /<token>/<name>, read-only, rate-capped; everything else is 404. Stops when told."""

    def __init__(self, path: Path, host: str = HOST, port: int = PORT, rate: int = RATE):
        self.path, self.tok, self.rate, self.sent_all = path, secrets.token_urlsafe(24), rate, threading.Event()
        me = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path != f"/{me.tok}/{me.path.name}":
                    self.send_error(404)
                    return
                size = me.path.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                t0, n = time.time(), 0
                with me.path.open("rb") as f:
                    for b in iter(lambda: f.read(1 << 18), b""):
                        self.wfile.write(b)
                        n += len(b)
                        ahead = n / me.rate - (time.time() - t0)
                        if ahead > 0:
                            time.sleep(ahead)
                if n == size:
                    me.sent_all.set()

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer((host, port), H)
        self.url = f"http://{host}:{port}/{self.tok}/{path.name}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


COPY_LOCK = Path(r"C:\Geeg\wifi-copy.lock")   # one Wi-Fi copy at a time across every process (stager, runs)


class CopyLock:
    """Cross-process: a file with the holder's pid; a dead holder's lock is taken over."""

    def __init__(self, path: Path = COPY_LOCK, wait_s: float = 7200):
        self.path, self.wait_s = path, wait_s

    def __enter__(self):
        import os
        end = time.time() + self.wait_s
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    pid = int(self.path.read_text() or 0)
                except (OSError, ValueError):
                    pid = 0
                if pid and not _alive(pid):
                    self.path.unlink(missing_ok=True)
                    continue
                if time.time() > end:
                    raise TimeoutError("Wi-Fi copy lock")
                time.sleep(5)

    def __exit__(self, *a):
        self.path.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    import subprocess
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                         creationflags=0x08000000).stdout
    return str(pid) in out


def free_port(start: int = PORT, tries: int = 10) -> int:
    import socket
    for port in range(start, start + tries):
        with socket.socket() as so:
            try:
                so.bind((HOST, port))
                return port
            except OSError:
                continue
    return start


def has(p, serial: str, name: str, sha: str) -> bool:
    out = str(p.su(serial, f"[ -f {DIR}/{name} ] && sha256sum {DIR}/{name}", check=False, timeout=600))
    return out.split()[:1] == [sha]


def copy_to(wid: str, local: Path, p=None, make_worker=None, server=OneFile) -> dict:
    """One phone: skip if it already has the file; else fetch over Wi-Fi, check sha256, keep it."""
    import provision
    import workerbake as wb
    p = p or provision
    w = p.load_workers()[wid]
    s, name, sha = w["serial"], local.name, sha_of(local)
    if has(p, s, name, sha):
        return {"id": wid, "file": name, "sha256": sha, "copied": False, "ok": True}
    # already on the phone as a serving model: link it in, no copy
    out = str(p.su(s, f"[ -f /data/geeg/models/{name} ] && sha256sum /data/geeg/models/{name}", check=False, timeout=600))
    if out.split()[:1] == [sha]:
        p.su(s, f"mkdir -p {DIR}; ln /data/geeg/models/{name} {DIR}/{name} 2>/dev/null || cp /data/geeg/models/{name} {DIR}/{name}",
             check=False, timeout=600)
        if has(p, s, name, sha):
            (make_worker or wb.Worker)(wid, w).undo(f"eval model {name} linked from models", f"rm -f {DIR}/{name}")
            return {"id": wid, "file": name, "sha256": sha, "copied": False, "linked": True, "ok": True}
    free_kb = int((str(p.su(s, "df -k /data | tail -1", check=False)).split() or ["", "", "", "0"])[3] or 0)
    if free_kb * 1024 < local.stat().st_size + 2 * 1024 ** 3:
        return {"id": wid, "file": name, "ok": False, "why": "not enough room on the phone"}
    (make_worker or wb.Worker)(wid, w).undo(f"eval model {name} over Wi-Fi", f"rm -f {DIR}/{name}")
    with (CopyLock() if server is OneFile else _NoLock()):
        if has(p, s, name, sha):  # another process copied it while this one waited
            return {"id": wid, "file": name, "sha256": sha, "copied": False, "ok": True}
        try:
            srv = server(local, port=free_port()) if server is OneFile else server(local)
        except OSError as e:  # the laptop is not on the phones' network (e.g. a hotspot)
            return {"id": wid, "file": name, "ok": False, "why": f"cannot serve on the LAN: {e.__class__.__name__}"}
        t0 = time.time()
        try:
            p.su(s, f"mkdir -p {DIR}; chmod 700 {DIR}; LD_LIBRARY_PATH={TX}/lib {TX}/bin/curl -sf --max-time 1800 "
                    f"-o {DIR}/{name}.part {srv.url}", check=False, timeout=1900)
        finally:
            srv.stop()
        secs = round(time.time() - t0)
    out = str(p.su(s, f"sha256sum {DIR}/{name}.part 2>/dev/null", check=False, timeout=600))
    if out.split()[:1] != [sha]:
        p.su(s, f"rm -f {DIR}/{name}.part", check=False)
        return {"id": wid, "file": name, "ok": False, "why": "sha256 did not match", "s": secs}
    p.su(s, f"mv {DIR}/{name}.part {DIR}/{name}; chmod 644 {DIR}/{name}", check=False)
    mbs = round(local.stat().st_size / 1e6 / max(secs, 1), 1)
    return {"id": wid, "file": name, "sha256": sha, "copied": True, "ok": True, "s": secs, "MB_s": mbs}


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def place(p, serial: str, name: str, dest_dir: str, owner: str | None = None, ctx_dir: str | None = None) -> bool:
    """Put a kept model where a run needs it: hard link (same /data filesystem), else copy; chown and relabel."""
    cmd = (f"[ -f {DIR}/{name} ] || exit 3; mkdir -p {dest_dir}; rm -f {dest_dir}/{name}; "
           f"ln {DIR}/{name} {dest_dir}/{name} 2>/dev/null || cp {DIR}/{name} {dest_dir}/{name}")
    if owner:
        cmd += f"; chown -R {owner} {ctx_dir or dest_dir}; restorecon -R {ctx_dir or dest_dir}"
    p.su(serial, cmd + "; ls " + f"{dest_dir}/{name}", check=False, timeout=600)
    return name in str(p.su(serial, f"ls {dest_dir}/{name} 2>/dev/null", check=False))


def kept(p, serial: str, name: str) -> bool:
    return bool(str(p.su(serial, f"ls {DIR}/{name} 2>/dev/null", check=False)).strip())


if __name__ == "__main__":
    model = Path(sys.argv[2])
    for wid in sys.argv[1].split(","):
        r = copy_to(wid, model)
        print(json.dumps(r), flush=True)
        if not r["ok"]:
            break
