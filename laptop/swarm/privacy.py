"""Nothing personal to worker phones: the ONE screen every route that sends text to a phone goes through (H3).

Routes: the agent packet (/agent/next: real, overnight, shadow and practice jobs, /jobs parts and their context
blocks, /check), the shared-pool sync (/agent/memory), and the older direct route (/tasks -> the phone's
llama-server). Each calls `gate(payload, route, worker)` right before the bytes leave; a hit raises `Refused` and
nothing is sent. Submits are screened too (`screen`), so personal work is refused at the door with a reason.

What counts as personal: an item tagged personal/private/contact/..., an item marked personal, an item whose source
is cfg's own words (chat, voice, the N30), an email address, a phone number, a street address, or a name on the
deny list (C:\\Geeg\\deny_names.txt, written by the laptop app; it stays on the laptop and is never sent).

Known limit: a pattern screen can't recognise a private sentence that has no name, number or tag in it. Keeping
personal context out by construction is the laptop senders' job (H1, H2); this screen is the last check, not the
only one.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "worker-agent"))
import workmem  # noqa: E402

ROOT = Path(os.environ.get("GEEG_ROOT", r"C:\Geeg"))
DENY_FILE = ROOT / "deny_names.txt"
PERSONAL_MODELS = ROOT / "personal_models.txt"  # model files tuned on cfg's own chats: never pushed to a phone
PERSONAL_SOURCES = {"cfg", "user", "owner", "chat", "voice", "n30", "laptop-chat", "cfg-words"}
RECORDER: list | None = None  # tests set a list: every payload that passes the gate is appended (route, worker, x)


class Refused(ValueError):
    pass


def deny_names() -> tuple:
    f = DENY_FILE
    return tuple(l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()) if f.exists() else ()


def personal_item(it: dict) -> str | None:
    """Marks on an item (not its text): personal tag, personal flag, or cfg's words as its source."""
    tags = it.get("tags")
    if isinstance(tags, (list, tuple, set)) and {str(t).lower() for t in tags} & workmem.PERSONAL_TAGS:
        return "personal tag"
    if it.get("personal") in (True, 1, "1", "true", "yes"):
        return "marked personal"
    src = str(it.get("source") or "").lower().split(":")[0]
    if src in PERSONAL_SOURCES:
        return "from cfg's own words"
    return None


def screen(x, names: tuple | None = None) -> str | None:
    """The reason x must not go to a worker phone, or None."""
    names = deny_names() if names is None else names
    if isinstance(x, dict):
        why = personal_item(x)
        if why:
            return why
        for v in x.values():
            why = screen(v, names)
            if why:
                return why
        return None
    if isinstance(x, (list, tuple)):
        for v in x:
            why = screen(v, names)
            if why:
                return why
        return None
    if isinstance(x, str) and workmem.personal(x, (), names):
        return "email, phone number, address or a name on the deny list"
    return None


def gate(payload, route: str, worker: str | None = None):
    """Last check before text leaves for a phone. Raises Refused; otherwise returns the payload unchanged."""
    why = screen(payload)
    if why:
        raise Refused(f"{route}: refused for worker phones ({why})")
    if RECORDER is not None:
        RECORDER.append((route, worker, payload))
    return payload


def model_ok(path) -> bool:
    """H13: a model tuned on cfg's chats is never offered to a worker: listed in personal_models.txt, a
    `<model>.personal` marker beside it, or 'personal'/'cfg' in its name."""
    p = Path(str(path))
    if re.search(r"(?i)(personal|\bcfg\b|cfg[-_]chat|n30[-_]chat)", p.name):
        return False
    if Path(str(p) + ".personal").exists():
        return False
    if PERSONAL_MODELS.exists():
        listed = {l.strip().lower() for l in PERSONAL_MODELS.read_text(encoding="utf-8").splitlines() if l.strip()}
        if p.name.lower() in listed or str(p).lower() in listed:
            return False
    return True


def gate_passes() -> tuple[bool, str]:
    """Run the privacy gate (test_privacy_gate) hidden; deploys to phones refuse to go ahead unless it passes."""
    import subprocess
    here = Path(__file__).resolve().parent
    p = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", "-q", "test_privacy_gate"], cwd=here,
                       capture_output=True, text=True, timeout=300,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return p.returncode == 0, (p.stdout + p.stderr)[-1500:]
