"""Load a trial model onto a worker phone from the laptop app (Desktop -> Experiments -> Load).
Uses provision.py (phase 19): copy the GGUF from C:\\Models\\library if the phone lacks it (sha256
checked), then restart that phone's llama-server with it, keeping its thread and core settings.

Runs only when cfg presses Load. Never the N30 (provision refuses its serial) and never the laptop's
own model server (L1), which is started by hand. One load at a time; status is kept for the page.
"""
from __future__ import annotations

import json
import threading
import time

STATUS: dict[str, dict] = {}
_LOCK = threading.Lock()


def _file_for(model: str) -> str:
    return model if model.endswith(".gguf") else model + ".gguf"


def load(store, wid: str, model: str, prov=None, reload_workers=None) -> dict:
    """Blocking. Returns the new status for this worker."""
    if prov is None:
        import provision as prov
    if reload_workers is None:
        import coordinator as c
        reload_workers = c.load_worker_files
    name = _file_for(model)
    if wid.startswith("L"):
        raise ValueError("the laptop's model server is changed by hand (C:\\Tools\\llama.cpp), not from here")
    w = prov.load_workers().get(wid)
    if not w:
        raise ValueError("no such phone")
    if not (prov.MODELS_DIR / name).exists():
        raise ValueError(f"{name} is not in {prov.MODELS_DIR}; download it on the laptop first")
    if not _LOCK.acquire(blocking=False):
        raise ValueError("another load is running; try again when it finishes")
    try:
        STATUS[wid] = {"state": "copying", "model": name, "at": time.time()}
        has = prov.su(w["serial"], f"ls /data/geeg/models/{name}", check=False).strip().endswith(name)
        if not has:
            prov.cmd_push_model(wid, w, name)
        STATUS[wid] = {"state": "starting", "model": name, "at": time.time()}
        serve = prov.GEEG_ROOT / "workers" / wid / "serve.json"
        cur = json.loads(serve.read_text()) if serve.exists() else {}
        prov.cmd_serve(wid, w, name, str(cur.get("threads", 2)), cur.get("cpumask", ""), str(cur.get("ctx", 2048)))
        for x in reload_workers():
            store.upsert_worker(x)
        STATUS[wid] = {"state": "loaded", "model": name, "at": time.time()}
    except Exception as e:
        STATUS[wid] = {"state": "failed", "model": name, "at": time.time(), "error": str(e)[:300]}
    finally:
        _LOCK.release()
    return STATUS[wid]


def load_async(store, wid: str, model: str, **kw) -> dict:
    if wid.startswith("L"):
        raise ValueError("the laptop's model server is changed by hand (C:\\Tools\\llama.cpp), not from here")
    STATUS[wid] = {"state": "queued", "model": _file_for(model), "at": time.time()}
    threading.Thread(target=lambda: _safe(store, wid, model, kw), daemon=True).start()
    return STATUS[wid]


def _safe(store, wid, model, kw):
    try:
        load(store, wid, model, **kw)
    except Exception as e:
        STATUS[wid] = {"state": "failed", "model": _file_for(model), "at": time.time(), "error": str(e)[:300]}
