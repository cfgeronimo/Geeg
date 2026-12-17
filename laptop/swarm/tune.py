"""Turn worker phones into compute-only machines (roadmap phase 17). Standard library only.

  py tune.py apply  P1|all      debloat, settings, boot tuning script; writes undo.sh (phone + laptop)
  py tune.py undo   P1|all      run /data/geeg/tune/undo.sh on the phone (then reboot it yourself)
  py tune.py status P1|all      what is applied: disabled count, swappiness, charge limit, last temps
  py tune.py clocks on|off P1|all   speed plan step A: hold the fast cores and memory bus at max while the model
                                server works (saved values come back at idle, on "off" and in undo.sh)

Every change is reversible. The phone keeps /data/geeg/tune/undo.sh (one line per change, in
reverse) and a copy goes to C:\\Geeg\\workers\\<ID>\\undo.sh. Apps are disabled (pm disable-user),
never uninstalled. Thermal throttling, battery protection, bootloader and partitions are not touched.
Kept on purpose: Google Play services / Play Store / location (Pokemon GO and its helpers are
installed on every worker and need them) and every app the owner installed.
"""
from __future__ import annotations

import datetime as _dt
import json
import sys

import provision as p

# Disabled when present and enabled. Exact names only, so an unknown package is never touched.
DEBLOAT = """
com.google.android.youtube com.google.android.apps.youtube.music com.google.android.videos
com.google.android.apps.photos com.google.android.apps.maps com.google.android.gm com.google.android.apps.docs
com.google.android.calendar com.google.android.apps.messaging com.google.android.googlequicksearchbox
com.google.android.apps.tips com.google.android.apps.wellbeing com.google.android.feedback
com.google.android.apps.nbu.files com.google.android.apps.recorder com.google.android.apps.walletnfcrel
com.google.android.apps.wearables.maestro.companion com.google.android.projection.gearhead com.google.ar.core
com.google.vr.apps.ornament com.google.android.apps.helprtc com.google.android.apps.diagnosticstool
com.google.android.apps.internal.betterbug com.google.android.apps.safetyhub com.google.android.apps.scone
com.google.android.apps.healthdata com.google.android.marvin.talkback com.google.android.accessibility.soundamplifier
com.google.audio.hearing.visualization.accessibility.scribe com.google.android.tts com.google.android.apps.restore
com.google.android.apps.wallpaper com.google.android.apps.wallpaper.nexus com.google.pixel.livewallpaper
com.breel.wallpapers19 com.breel.wallpapers20a com.google.android.apps.emojiwallpaper com.google.intelligence.sense
com.google.ambient.streaming com.google.android.as com.google.oslo com.google.android.calculator
com.google.android.deskclock com.google.android.GoogleCamera com.google.android.apps.camera.services
com.google.android.printservice.recommendation com.google.android.partnersetup com.google.android.markup
com.google.android.uvexposurereporter com.google.android.apps.carrier.log com.google.android.gms.location.history
com.google.android.apps.turbo com.google.android.turboadapter com.google.android.apps.customization.pixel
com.android.chrome com.android.dreams.basic com.android.wallpaper.livepicker com.android.protips
com.android.bookmarkprovider com.android.musicfx com.android.facelock com.android.DeviceAsWebcam
com.oneplus.gallery cn.oneplus.photos com.oneplus.gamespace net.oneplus.odm net.oneplus.odm.provider net.oneplus.push
com.oneplus.opbackup com.oneplus.backuprestore.remoteservice cn.oneplus.nvbackup com.oneplus.screenrecord
com.oneplus.account com.oneplus.appupgrader net.oneplus.widget com.oneplus.calculator com.oneplus.deskclock
com.oneplus.aod com.oneplus.brickmode com.oneplus.wallpaper net.oneplus.wallpaperresources net.oneplus.commonlogtool
com.oem.oemlogkit com.oem.logkitsdservice com.oneplus.opbugreportlite com.oneplus.diagnosemanager
com.oneplus.diagnoseManager com.oneplus.camera com.oneplus.camera.service com.oneplus.faceunlock com.oneplus.ifaaservice
com.oneplus.gamespace com.dsi.ant.server com.dolby.daxservice com.oneplus.dirac.simplemanager se.dirac.acs
com.facebook.appmanager com.facebook.services com.facebook.system com.amazon.appmanager
com.motorola.camera3 com.motorola.camera3.content.ai com.motorola.faceunlock com.motorola.paks.notification
com.lenovo.lsf.user com.motorola.imagertuning_v
""".split()

GLOBAL = {"window_animation_scale": "0", "transition_animation_scale": "0", "animator_duration_scale": "0",
          "wifi_sleep_policy": "2", "wifi_scan_always_enabled": "0", "ble_scan_always_enabled": "0",
          "stay_on_while_plugged_in": "0", "cached_apps_freezer": "enabled",
          "activity_manager_constants": "max_cached_processes=8"}
SYSTEM = {"screen_off_timeout": "15000", "screen_brightness_mode": "0", "screen_brightness": "1"}

# per phone type: big-core mask, swappiness, charge-limit method
TYPE = {"ONEPLUS": ("f0", "60", "oneplus"), "moto": ("c0", "", "moto"),
        "Pixel 4a": ("c0", "60", "pixel"), "Pixel 4": ("f0", "60", "pixel")}
CORECTL = {"f0": ("4", "4"), "c0": ("6", "2")}  # big-cluster first cpu, cores to keep up
TUNE_DIR = "/data/geeg/tune"


def phone_type(w: dict) -> tuple[str, str, str]:
    for k in ("Pixel 4a", "Pixel 4", "ONEPLUS", "moto"):
        if k in w["model"]:
            return TYPE[k]
    raise ValueError(w["model"])


def get(s: str, ns: str, key: str) -> str:
    return p.sh(s, f"settings get {ns} {key}", check=False).strip()


def apply(wid: str, w: dict) -> dict:
    s = w["serial"]
    mask, swap, charge = phone_type(w)
    old_undo = p.su(s, f"cat {TUNE_DIR}/undo.sh 2>/dev/null", check=False)
    first = "geeg-tune undo" not in old_undo
    undo = []  # newest first in the file
    if first:
        for ns, d in (("global", GLOBAL), ("system", SYSTEM)):
            for k in d:
                v = get(s, ns, k)
                undo.append(f"settings delete {ns} {k}" if v == "null" else f"settings put {ns} {k} '{v}'")
        if get(s, "global", "bluetooth_on") == "1":
            undo.append("svc bluetooth enable || cmd bluetooth_manager enable")
        if "mState=on" in p.sh(s, "dumpsys nfc | grep -m1 mState", check=False).replace(" ", ""):
            undo.append("svc nfc enable")
        undo.append(f"echo {p.su(s, 'cat /proc/sys/vm/swappiness').strip()} > /proc/sys/vm/swappiness")
        cc = f"/sys/devices/system/cpu/cpu{CORECTL[mask][0]}/core_ctl/min_cpus"
        v = p.su(s, f"cat {cc} 2>/dev/null", check=False).strip()
        if v.isdigit():
            undo.append(f"echo {v} > {cc}")
        undo.append("dumpsys deviceidle enable; echo geeg > /sys/power/wake_unlock")
        if charge == "oneplus":
            undo.append("echo 1 > /sys/class/power_supply/battery/charging_enabled")
        if charge == "pixel":
            c = "/sys/devices/platform/soc/soc:google,charger"
            undo.append(f"echo {p.su(s, f'cat {c}/charge_stop_level').strip()} > {c}/charge_stop_level; "
                        f"echo {p.su(s, f'cat {c}/charge_start_level').strip()} > {c}/charge_start_level")
        undo.append("touch /data/geeg/disable-tune; rm -f /data/adb/service.d/geeg-tune.sh; pkill -f [g]eeg-tune.sh")
    if charge == "moto" and "qpnp_adaptive_charge" not in old_undo:  # added after the first apply
        m = "/sys/module/qpnp_adaptive_charge/parameters"
        undo.append(f"echo {p.su(s, f'cat {m}/upper_limit').strip()} > {m}/upper_limit; "
                    f"echo {p.su(s, f'cat {m}/lower_limit').strip()} > {m}/lower_limit")

    enabled = set(p.sh(s, "pm list packages -e").replace("package:", "").split())
    disabled = []
    for pkg in DEBLOAT:
        if pkg in enabled and pkg not in disabled:
            out = p.sh(s, f"pm disable-user --user 0 {pkg}", check=False)
            if "disabled" in out.lower():
                disabled.append(pkg)
                undo.append(f"pm enable {pkg}")

    for ns, d in (("global", GLOBAL), ("system", SYSTEM)):
        for k, v in d.items():
            p.sh(s, f"settings put {ns} {k} '{v}'", check=False)
    p.sh(s, "svc bluetooth disable 2>/dev/null || cmd bluetooth_manager disable", check=False)
    p.sh(s, "svc nfc disable", check=False)
    p.sh(s, "pm trim-caches 999G", check=False)
    # dropping caches evicts a running model's mmapped pages and can starve Android: only when the
    # model server is stopped and more than 1 GB is free
    p.su(s, "sm fstrim 2>/dev/null; A=$(sed -n 's/^MemAvailable: *\\([0-9]*\\).*/\\1/p' /proc/meminfo); "
            "if ! pidof llama-server >/dev/null && [ \"$A\" -gt 1000000 ]; then sync; echo 3 > /proc/sys/vm/drop_caches; fi",
         check=False, timeout=600)

    cc_cpu, cc_min = CORECTL[mask]
    if not p.su(s, f"cat /sys/devices/system/cpu/cpu{cc_cpu}/core_ctl/min_cpus 2>/dev/null", check=False).strip():
        cc_cpu = cc_min = ""
    clocks = "1" if conf_value(p.su(s, f"cat {TUNE_DIR}/tune.conf 2>/dev/null", check=False), "CLOCKS") == "1" else "0"
    conf = f'SWAPPINESS="{swap}"\nBIGMASK="{mask}"\nCORECTL_CPU="{cc_cpu}"\nCORECTL_MIN="{cc_min}"\nCHARGE={charge}\nCHG_LOW=40\nCHG_HIGH=80\nNICE=-10\nCLOCKS={clocks}\n'
    body = "#!/system/bin/sh\n# geeg-tune undo: run as root, then reboot. Newest change first.\n" + \
        "\n".join(reversed(undo)) + "\n" + "\n".join(l for l in old_undo.splitlines()
                  if l.strip() and not l.startswith("#!") and "geeg-tune undo:" not in l) + "\n"
    tmp = p.HERE / f".tune-{wid}"
    tmp.mkdir(exist_ok=True)
    (tmp / "tune.conf").write_text(conf, newline="\n")
    (tmp / "undo.sh").write_text(body, newline="\n")
    (tmp / "disabled.txt").write_text("\n".join(disabled) + "\n", newline="\n")
    try:
        for f in ("tune.conf", "undo.sh", "disabled.txt"):
            p.adb(s, "push", str(tmp / f), f"/data/local/tmp/geeg-{f}")
        p.adb(s, "push", str(p.HERE / "worker" / "geeg-tune.sh"), "/data/local/tmp/geeg-tune.sh")
    finally:
        for f in tmp.iterdir():
            f.unlink()
        tmp.rmdir()
    p.su(s, f"mkdir -p {TUNE_DIR} && cd /data/local/tmp && mv geeg-tune.conf {TUNE_DIR}/tune.conf && "
            f"mv geeg-undo.sh {TUNE_DIR}/undo.sh && chmod 700 {TUNE_DIR}/undo.sh && "
            f"cat geeg-disabled.txt >> {TUNE_DIR}/disabled.txt && rm geeg-disabled.txt && "
            "mv geeg-tune.sh /data/adb/service.d/geeg-tune.sh && chmod 755 /data/adb/service.d/geeg-tune.sh && "
            f"chown -R 0:0 {TUNE_DIR} /data/adb/service.d/geeg-tune.sh && rm -f {TUNE_DIR}/.tuned")
    p.su(s, "pkill -f [g]eeg-tune.sh; sleep 1", check=False)
    p.su(s, "setsid sh /data/adb/service.d/geeg-tune.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)
    local = p.GEEG_ROOT / "workers" / wid
    local.mkdir(parents=True, exist_ok=True)
    (local / "undo.sh").write_text(p.su(s, f"cat {TUNE_DIR}/undo.sh"), newline="\n")
    (local / "tune.json").write_text(json.dumps({"applied": _dt.datetime.now().isoformat(timespec="seconds"),
                                                 "mask": mask, "swappiness": swap, "charge": charge,
                                                 "disabled_now": disabled}, indent=2) + "\n")
    return {"id": wid, "disabled": len(disabled), "mask": mask, "swappiness": swap or "unchanged", "charge": charge}


def conf_value(text: str, key: str) -> str:
    """The last KEY=value in a tune.conf / serve.conf text, without quotes ("" when absent)."""
    val = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(key + "="):
            val = line[len(key) + 1:].strip().strip('"').strip("'")
    return val


def set_conf(text: str, key: str, value: str) -> str:
    """tune.conf text with KEY set to value (old KEY lines dropped, the new one last)."""
    lines = [l for l in text.splitlines() if l.strip() and not l.strip().startswith(key + "=")]
    return "\n".join(lines + [f"{key}={value}"]) + "\n"


CLOCKS_UNDO = f"[ -f {TUNE_DIR}/clocks-restore.sh ] && sh {TUNE_DIR}/clocks-restore.sh  # geeg-tune clocks"


def clocks(wid: str, w: dict, on: bool) -> dict:
    s = w["serial"]
    conf = p.su(s, f"cat {TUNE_DIR}/tune.conf", check=False)
    if "BIGMASK=" not in conf:
        raise RuntimeError("tune is not applied on this phone (py tune.py apply first)")
    if not on:
        p.su(s, f"[ -f {TUNE_DIR}/clocks-restore.sh ] && sh {TUNE_DIR}/clocks-restore.sh", check=False)
    new = set_conf(conf, "CLOCKS", "1" if on else "0")
    tmp = p.HERE / f".tune-{wid}.conf"
    tmp.write_text(new, newline="\n")
    try:
        p.adb(s, "push", str(tmp), "/data/local/tmp/geeg-tune.conf")
    finally:
        tmp.unlink()
    undo_text = p.su(s, f"cat {TUNE_DIR}/undo.sh", check=False)
    add = "" if "geeg-tune clocks" in undo_text else \
        f" && sed -i '2a {CLOCKS_UNDO}' {TUNE_DIR}/undo.sh"   # first lines of undo run first
    p.su(s, f"mv /data/local/tmp/geeg-tune.conf {TUNE_DIR}/tune.conf && chown 0:0 {TUNE_DIR}/tune.conf{add}")
    p.su(s, "pkill -f [g]eeg-tune.sh; sleep 1", check=False)
    p.su(s, "setsid sh /data/adb/service.d/geeg-tune.sh </dev/null >/dev/null 2>&1", check=False, timeout=60)
    saved = p.su(s, f"cat {TUNE_DIR}/clocks.orig 2>/dev/null", check=False).strip().splitlines()
    return {"id": wid, "clocks": "on" if on else "off", "nodes_saved": len(saved)}


def undo(wid: str, w: dict) -> dict:
    out = p.su(w["serial"], f"sh {TUNE_DIR}/undo.sh 2>&1 | tail -3", check=False, timeout=300)
    return {"id": wid, "undo": out.strip(), "next": "reboot the phone"}


def status(wid: str, w: dict) -> dict:
    s = w["serial"]
    r = p.su(s, f"wc -l < {TUNE_DIR}/disabled.txt; cat /proc/sys/vm/swappiness; tail -1 {TUNE_DIR}/temps.log; "
                f"tail -1 {TUNE_DIR}/tune.log; ls /data/geeg/disable-tune 2>/dev/null", check=False)
    return {"id": wid, "status": r.strip().splitlines()}


def main(argv: list[str]) -> int:
    if argv and argv[0] == "clocks":
        if len(argv) < 3 or argv[1] not in ("on", "off"):
            print(__doc__)
            return 2
        on = argv[1] == "on"
        argv = ["clocks", argv[2]]
        fn = lambda wid, w: clocks(wid, w, on)  # noqa: E731
    elif len(argv) < 2 or argv[0] not in ("apply", "undo", "status"):
        print(__doc__)
        return 2
    else:
        fn = {"apply": apply, "undo": undo, "status": status}[argv[0]]
    for wid, w in p.targets(argv[1]):
        try:
            print(json.dumps(fn(wid, w)))
        except Exception as e:  # keep going with the other phones
            print(json.dumps({"id": wid, "error": str(e)[:300]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
