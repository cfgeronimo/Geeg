r"""Drives the N30's screen for a check of Geegee without the microphone: find a thing by its words and tap it, type, take a picture.

It takes the phone's screen while it runs, so ask cfg first when he is using the phone.

usage: python tools\n30-ui.py <command> [args]
  texts                 every text and description on the screen, top to bottom
  tap "<words>" [nth]   taps the nth (default 0) thing whose text or description contains the words
  has "<words>"         exit code 0 when something on the screen contains the words
  type "<words>"        types into the focused box
  shot <file.png>       saves a picture of the screen
  swipe up|down         scrolls a screenful
  back                  the back key
"""
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

ADB = [r"C:\Android\sdk\platform-tools\adb.exe", "-s", "de55e241"]


def adb(*args, binary=False):
    out = subprocess.run(ADB + list(args), capture_output=True, timeout=60)
    return out.stdout if binary else out.stdout.decode("utf-8", "replace")


def nodes():
    raw = adb("exec-out", "uiautomator", "dump", "/dev/tty")
    start = raw.find("<?xml")
    end = raw.rfind("</hierarchy>")
    if start < 0 or end < 0:
        return []
    root = ET.fromstring(raw[start:end + len("</hierarchy>")])
    found = []
    for n in root.iter("node"):
        words = (n.get("text") or "") or (n.get("content-desc") or "")
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds") or "")
        if words and m:
            x1, y1, x2, y2 = map(int, m.groups())
            found.append((y1, x1, words, ((x1 + x2) // 2, (y1 + y2) // 2)))
    return sorted(found)


def main():
    cmd = sys.argv[1]
    if cmd == "texts":
        for y, x, words, _ in nodes():
            print(f"{y:5d} {x:5d}  {words[:150]!r}")
    elif cmd in ("tap", "has"):
        want = sys.argv[2].lower()
        nth = int(sys.argv[3]) if len(sys.argv) > 3 else 0
        hits = [n for n in nodes() if want in n[2].lower()]
        if len(hits) <= nth:
            print(f"not on the screen: {sys.argv[2]!r}")
            sys.exit(1)
        if cmd == "tap":
            x, y = hits[nth][3]
            adb("shell", "input", "tap", str(x), str(y))
            print(f"tapped {hits[nth][2][:60]!r} at {x},{y}")
        else:
            print(f"there: {hits[nth][2][:100]!r}")
    elif cmd == "type":
        text = sys.argv[2].replace(" ", "%s").replace("'", "")
        adb("shell", "input", "text", text)
    elif cmd == "shot":
        data = adb("exec-out", "screencap", "-p", binary=True)
        with open(sys.argv[2], "wb") as f:
            f.write(data)
        print(f"saved {sys.argv[2]} ({len(data)} bytes)")
    elif cmd == "swipe":
        if sys.argv[2] == "up":
            adb("shell", "input", "swipe", "540", "700", "540", "1900", "300")
        else:
            adb("shell", "input", "swipe", "540", "1900", "540", "700", "300")
    elif cmd == "back":
        adb("shell", "input", "keyevent", "4")
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
