"""Complete products: a document, a spreadsheet or a code project, checked before it is called done
(finish plan, step 3 item 4). Standard library only.

    make(kind, request, ladder, root) -> {"ok", "kind", "dir", "files", "summary", "tries", "by", "problems"}

`ladder` is the list of brains to use, weakest first: [(label, ask)], ask(messages, max_tokens) -> text.
Every product goes check -> redo (same brain, told exactly what was wrong) -> escalate (next brain up).
Nothing is called done on the model's word:

  document     written in Markdown, saved as .md, .docx (Word) and .html (prints to PDF). Checks: long enough for
               what was asked, has headings, ends properly, and is the thing itself, not an outline or a promise.
  spreadsheet  the model returns CSV; saved as .csv and .xlsx. Checks: a header, at least two data rows, every row
               the same width, numbers that parse.
  code         the model returns named files in fenced blocks, with tests. The project is written to its own
               folder and its tests are RUN (python -I -m unittest, hidden, time-limited, without Geeg's tokens in
               the environment). Done only when the tests pass.

Code a model wrote is run on this laptop. That is what "passes its own tests" needs; it runs in its own
folder with a time limit and a cleaned environment, but it is not a sandbox, so only cfg's own requests
reach this path.
"""
from __future__ import annotations

import csv
import html
import io
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

KINDS = ("document", "spreadsheet", "code")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
TEST_TIMEOUT_S = 90
HALF = re.compile(r"\b(?:here(?:'s| is) an outline|i (?:will|would|can|could) (?:write|draft|expand)(?: (?:out|on))? (?:this|it|the (?:full|rest|whole)|a full|each section)|"
                  r"would you like me to|let me know if you(?:'d| would) like|to be (?:written|added|completed)|"
                  r"(?:rest|remainder) of the (?:document|report|code) (?:goes|here))|\[(?:insert|your|add|todo)[^\]]*\]|\.\.\.\s*$|"
                  r"#\s*todo\b|pass\s+#\s*implement", re.I)
PLAIN = re.compile(r"\b(letter|essay|email|e-mail|note|speech|toast|poem|story|bio|statement|message)\b", re.I)      # written without headings
SECRET_ENV = re.compile(r"TOKEN|KEY|SECRET|PASSWORD|GEEG_", re.I)


def slug(text: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n].strip("-") or "product"


def words(text: str) -> int:
    return len(re.findall(r"\b[\w'’-]+\b", text))


def wanted_words(request: str) -> int:
    """How long the request says it should be; else a floor by what it is called."""
    m = re.search(r"(?:about|around|roughly|at least|~)?\s*(\d{2,5})\s*[- ]?words?", request, re.I)
    if m:
        return int(int(m.group(1)) * 0.7)
    if re.search(r"\b(one[- ]page|1[- ]page|report|guide|essay|article|handbook|proposal)\b", request, re.I):
        return 250
    return 110


# ---------- prompts ----------
ROLE = {
    "document": "You are a writer producing a finished document.",
    "spreadsheet": "You build spreadsheets from a request.",
    "code": "You are a careful programmer delivering a small, complete, tested project.",
}
RULES = {
    "document": ["Write the whole document now, in Markdown, starting with a # title and using ## headings.",
                 "It must be complete and ready to use: never an outline, a plan for a document, or an offer to write more.",
                 "No notes to the reader about what you did; the document only."],
    "spreadsheet": ["Reply with CSV only, inside one ```csv fenced block: a header row, then the data rows.",
                    "Every row has the same number of columns. Quote any cell that contains a comma. Plain numbers, no units or currency signs in number cells.",
                    "Fill it with the real rows the request needs; never placeholders."],
    "code": ["Python 3, standard library only.",
             "Reply with exactly two or more files. Each file is one fenced ```python block, and the line just before the block is the file name in backticks, like `slug.py`.",
             "One file holds the code. A second file named test_<something>.py holds the tests: it imports from the first file and uses unittest.TestCase.",
             "Layout to follow:\n`slug.py`\n```python\n<the code>\n```\n`test_slug.py`\n```python\nimport unittest\nfrom slug import <names>\n\nclass Tests(unittest.TestCase):\n    <test methods for the normal cases and the edge cases>\n```",
             "The code must be complete and runnable: no TODOs, no omitted parts. A script keeps its work in functions and runs only under if __name__ == \"__main__\":, so the tests can import it.",
             "The tests are run with: python -m unittest. They must pass, so check each expected value by hand before you write it."],
}


def messages(kind: str, request: str, feedback: str = "", previous: str = "") -> list[dict]:
    rules = list(RULES[kind])
    if kind == "document":
        if PLAIN.search(request):
            rules[0] = "Write the whole piece now, as the piece itself: no headings, no title line unless it is part of the piece."
        asked = re.search(r"(\d{2,5})\s*[- ]?words?", request, re.I)
        rules.append(f"Length: close to {asked.group(1)} words; count before you finish." if asked else
                     f"Length: at least {int(wanted_words(request) * 1.3)} words of real content.")
    system = ROLE[kind] + "\n\nRules:\n" + "\n".join("- " + r for r in rules)
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": request}]
    if feedback:
        msgs += [{"role": "assistant", "content": previous[:6000]},
                 {"role": "user", "content": "That is not done yet. Problems found by the check:\n" + feedback[:2500] +
                  "\n\nFix every one and give the complete result again, in the same format." +
                  (" Give every file again in full, the test file too. Keep comments to one short line each: no notes to yourself,"
                   " no working-out in the code. If a test expects something the request never asked for, the test is wrong:"
                   " correct that test instead of bending the code to it." if kind == "code" else "")}]
    return msgs


# ---------- parsing ----------
def fenced(text: str) -> list[tuple[str, str, str]]:
    """[(name or '', language, body)] for each fenced block; the name is looked for just before the block."""
    out = []
    for m in re.finditer(r"```([\w+-]*)[ \t]*\n(.*?)```", text, re.S):
        before = text[max(0, m.start() - 160):m.start()]
        last = before.strip().splitlines()[-1] if before.strip() else ""
        nm = re.search(r"([\w./-]+\.(?:py|csv|md|txt|json|toml|cfg|ini|sh|js|html|css))\b", last)
        first = m.group(2).split("\n", 1)[0]
        inline = re.match(r"\s*(?:#|//)\s*(?:file(?:name)?:\s*)?([\w./-]+\.\w+)\s*$", first)
        out.append(((nm.group(1) if nm else inline.group(1) if inline else ""), m.group(1).lower(), m.group(2)))
    return out


def safe_name(name: str) -> str | None:
    name = name.replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    if not name or ".." in name.split("/") or name.startswith("/") or ":" in name or len(name) > 120:
        return None
    return name


# ---------- writers (stdlib) ----------
def _docx(md: str) -> bytes:
    def run(text: str, bold: bool = False) -> str:
        return (f'<w:r>{"<w:rPr><w:b/></w:rPr>" if bold else ""}<w:t xml:space="preserve">{html.escape(text, quote=False)}</w:t></w:r>')

    def para(line: str, style: str = "") -> str:
        bits = re.split(r"(\*\*[^*]+\*\*)", line)
        runs = "".join(run(b[2:-2], True) if b.startswith("**") and b.endswith("**") and len(b) > 4 else run(b) for b in bits if b)
        return f'<w:p>{f"<w:pPr><w:pStyle w:val=\"{style}\"/></w:pPr>" if style else ""}{runs}</w:p>'
    body = []
    for line in md.splitlines():
        s = line.strip()
        if not s:
            continue
        h = re.match(r"(#{1,3})\s+(.*)", s)
        if h:
            body.append(para(h.group(2), f"Heading{len(h.group(1))}"))
        elif re.match(r"([-*•]|\d+[.)])\s+", s):
            body.append(para("• " + re.sub(r"^([-*•]|\d+[.)])\s+", "", s)))
        else:
            body.append(para(s))
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f'<w:body>{"".join(body)}</w:body></w:document>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
              + "".join(f'<w:style w:type="paragraph" w:styleId="Heading{i}"><w:name w:val="heading {i}"/><w:pPr><w:spacing w:before="240" w:after="120"/></w:pPr>'
                        f'<w:rPr><w:b/><w:sz w:val="{sz}"/></w:rPr></w:style>' for i, sz in ((1, 36), (2, 28), (3, 24))) + "</w:styles>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/_rels/document.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr("word/document.xml", doc)
        z.writestr("word/styles.xml", styles)
    return buf.getvalue()


def _html(md: str, title: str) -> str:
    out, in_list = [], False
    for line in md.splitlines():
        s = line.strip()
        item = re.match(r"([-*•]|\d+[.)])\s+(.*)", s)
        if in_list and not item:
            out.append("</ul>")
            in_list = False
        if not s:
            continue
        e = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", html.escape(item.group(2) if item else s, quote=False))
        h = re.match(r"(#{1,3})\s+(.*)", s)
        if h:
            out.append(f"<h{len(h.group(1))}>{re.sub(r'^#+ +', '', e)}</h{len(h.group(1))}>")
        elif item:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{e}</li>")
        else:
            out.append(f"<p>{e}</p>")
    if in_list:
        out.append("</ul>")
    return ('<!doctype html><meta charset="utf-8"><title>' + html.escape(title) + "</title><style>body{font:16px/1.55 Georgia,serif;max-width:720px;"
            "margin:40px auto;padding:0 20px;color:#111}h1,h2,h3{font-family:system-ui,sans-serif;line-height:1.25}</style>" + "\n".join(out))


def _col(n: int) -> str:
    s = ""
    while n >= 0:
        s, n = chr(65 + n % 26) + s, n // 26 - 1
    return s


def _xlsx(rows: list[list[str]]) -> bytes:
    def cell(r: int, c: int, v: str) -> str:
        ref = f"{_col(c)}{r + 1}"
        if r and re.fullmatch(r"-?\d+(\.\d+)?", v.strip()):
            return f'<c r="{ref}"><v>{v.strip()}</v></c>'
        return f'<c r="{ref}" t="inlineStr"{" s=\"1\"" if r == 0 else ""}><is><t xml:space="preserve">{html.escape(v, quote=False)}</t></is></c>'
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
             + "".join(f'<row r="{r + 1}">' + "".join(cell(r, c, v) for c, v in enumerate(row)) + "</row>" for r, row in enumerate(rows))
             + "</sheetData></worksheet>")
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{ns}" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                   '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr("xl/styles.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="{ns}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
                   '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                   '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs></styleSheet>')
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


# ---------- checks ----------
def check_document(text: str, request: str) -> list[str]:
    p = []
    body = re.sub(r"```.*?```", "", text, flags=re.S)
    n, need = words(body), wanted_words(request)
    if n < need:
        p.append(f"Too short: {n} words, and the request needs about {int(need / 0.7) if need > 250 else need} or more.")
    asked = re.search(r"(\d{2,5})\s*[- ]?words?", request, re.I)
    if asked and n > int(asked.group(1)) * 1.4 + 20:
        p.append(f"Too long: {n} words, and the request asks for about {asked.group(1)}.")
    if not PLAIN.search(request) and len(re.findall(r"^#{1,3}\s+\S", text, re.M)) < 2:
        p.append("It needs a # title and at least one ## section heading.")
    m = HALF.search(text)
    if m:
        p.append(f"It is not the finished document: it says \"{m.group(0).strip()[:60]}\". Write the content itself.")
    last = text.rstrip().splitlines()[-1].strip() if text.strip() else ""
    prose = len(last.split()) >= 9 and not re.match(r"([-*•#>|]|\d+[.)]|\[[ x]\])", last)      # a list item or a sign-off ends as it likes
    if prose and last[-1] not in ".!?)\"'”’*`|:":
        p.append("It stops mid-sentence. Finish it.")
    return p


def parse_sheet(text: str) -> list[list[str]]:
    blocks = [b for _, lang, b in fenced(text) if lang in ("csv", "")] or [text]
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(blocks[0].strip())) if any(c.strip() for c in row)]


def check_sheet(rows: list[list[str]]) -> list[str]:
    p = []
    if len(rows) < 3:
        return ["It needs a header row and at least two rows of data."]
    widths = {len(r) for r in rows}
    if len(widths) > 1:
        bad = next(i for i, r in enumerate(rows) if len(r) != len(rows[0]))
        p.append(f"Row {bad + 1} has {len(rows[bad])} columns but the header has {len(rows[0])}. Every row must match the header (quote cells that contain commas).")
    if len(rows[0]) < 2:
        p.append("It needs at least two columns.")
    if any(re.search(r"\b(placeholder|lorem|todo|xxx|n/a)\b|^\.\.\.$", c, re.I) for r in rows[1:] for c in r):
        p.append("It has placeholder cells. Fill in real values.")
    return p


def run_tests(folder: Path, run=subprocess.run, timeout: float = TEST_TIMEOUT_S) -> tuple[bool, str]:
    """python -I -m unittest in the project's own folder: hidden, time-limited, without Geeg's tokens or keys."""
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
    try:
        r = run([sys.executable, "-I", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py"], cwd=str(folder), env=env,
                capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, f"The tests did not finish in {int(timeout)} seconds (an endless loop, or waiting for input)."
    except OSError as e:
        return False, f"The tests could not be started: {e}"
    out = ((r.stderr or "") + (r.stdout or "")).strip()
    ran = re.search(r"Ran (\d+) tests?", out)
    if r.returncode == 0 and ran and int(ran.group(1)) > 0:
        return True, f"{ran.group(1)} tests passed"
    if ran and int(ran.group(1)) == 0:
        return False, "No tests were found. Add a test_<name>.py file with unittest.TestCase classes."
    return False, out[-1800:] or f"The tests failed with exit code {r.returncode}."


def write_code(text: str, folder: Path, keep: dict | None = None) -> tuple[list[str], list[str]]:
    """`keep` = the files of the try before: one the redo left out (often the tests) is carried over, not lost."""
    files, problems = {}, []
    for name, lang, body in fenced(text):
        name = safe_name(name) if name else None
        if not name and (lang in ("python", "py", "python3") or (not lang and re.search(r"^(?:def |class |import |from \w+ import )", body, re.M))):
            name = "test_main.py" if re.search(r"\bunittest\b|\bdef test_", body) and "test_main.py" not in files else "main.py" if "main.py" not in files else None
        if name:
            files[name] = body if body.endswith("\n") else body + "\n"
    if files:
        for n, body in (keep or {}).items():
            files.setdefault(n, body)
    if files and not any(Path(n).name.startswith("test_") and n.endswith(".py") for n in files):
        both = next((n for n, b in files.items() if n.endswith(".py") and re.search(r"unittest\.TestCase|\bdef test_\w+\(self", b)), None)
        if both:      # code and tests in one file: unittest only finds test_*.py, so it is kept under that name too
            files["test_" + Path(both).name] = files[both]
    if not files:
        return [], ["No files were found. Give each file in its own fenced block with its file name on the line before it."]
    if not any(Path(n).name.startswith("test_") and n.endswith(".py") for n in files):
        problems.append("There is no test file. Add test_<name>.py with unittest tests.")
    for n, body in files.items():
        if HALF.search(body) or re.search(r"^\s*\.\.\.\s*$", body, re.M):
            problems.append(f"{n} is not complete (it has a placeholder or TODO). Write all of it.")
    for name, body in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return sorted(files), problems


def write(kind: str, text: str, request: str, folder: Path, run=subprocess.run, step=lambda s: None,
          keep: dict | None = None) -> tuple[list[str], str, list[str]]:
    """Save what the model gave as files in `folder` and check it. -> (files, summary, problems)."""
    folder.mkdir(parents=True, exist_ok=True)
    files, summary, problems = [], "", []
    if kind == "document":
        md = text.strip()
        problems = check_document(md, request)
        title = (re.search(r"^#\s+(.+)$", md, re.M) or [None, request[:60]])[1].strip()
        base = slug(title)
        (folder / f"{base}.md").write_text(md + "\n", encoding="utf-8")
        (folder / f"{base}.docx").write_bytes(_docx(md))
        (folder / f"{base}.html").write_text(_html(md, title), encoding="utf-8")
        files, summary = [f"{base}.md", f"{base}.docx", f"{base}.html"], f"{title} ({words(md)} words)"
    elif kind == "spreadsheet":
        rows = parse_sheet(text)
        problems = check_sheet(rows)
        base = slug(request, 30)
        if rows:
            with open(folder / f"{base}.csv", "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(rows)
            (folder / f"{base}.xlsx").write_bytes(_xlsx(rows))
            files, summary = [f"{base}.csv", f"{base}.xlsx"], f"{len(rows) - 1} rows, {len(rows[0])} columns"
    else:
        files, problems = write_code(text, folder, keep)
        if files and not problems:
            step("Running its tests")
            ok, out = run_tests(folder, run)
            summary = out if ok else ""
            problems = [] if ok else ["The tests do not pass:\n" + out]
    return files, summary, problems


def gist(problem: str) -> str:
    """One line for the reply: the first line, plus the line of a test run that says what broke."""
    lines = [ln.strip() for ln in problem.splitlines() if ln.strip()]
    if not lines:
        return "it failed its check"
    tell = next((ln for ln in lines[1:] if re.match(r"\w+(Error|Exception)\b", ln)), "") \
        or next((ln for ln in lines[1:] if re.match(r"(FAILED|FAIL:|ERROR:)", ln)), "")
    return (lines[0][:200] + (" " + tell[:200] if tell else "")).strip()


def new_folder(root: str | Path, request: str) -> Path:
    return Path(root) / "products" / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug(request)}"


def locate(root: str | Path, folder: str, name: str) -> Path | None:
    """The file of a product, for download; None unless it is really inside <root>/products/<folder>."""
    name = safe_name(name)
    if not name or not re.fullmatch(r"[\w-]{1,80}", folder):
        return None
    base = (Path(root) / "products" / folder).resolve()
    path = (base / name).resolve()
    return path if base in path.parents and path.is_file() else None


# ---------- the loop: make, check, redo, escalate ----------
def make(kind: str, request: str, ladder: list, root: str | Path, redo: int = 1, run=subprocess.run, on_step=None,
         max_tokens: int = 2600) -> dict:
    assert kind in KINDS
    step = on_step or (lambda s: None)
    folder = new_folder(root, request)
    tries, problems, text, label = 0, [], "", ""
    for rung, (label, ask) in enumerate(ladder):
        feedback = ""
        for attempt in range(redo + 1):
            tries += 1
            step(f"{'Writing' if not feedback else 'Fixing'} the {kind}" + (f" (moved up to {label})" if rung and not attempt else ""))
            try:
                text = ask(messages(kind, request, feedback, text if feedback else ""), max_tokens) or ""
            except Exception as e:
                problems = [f"{label} could not answer: {str(e)[:160]}"]
                break
            keep = {}
            if folder.exists():
                for f in sorted(folder.rglob("*"), reverse=True):
                    if f.is_file() and kind == "code" and feedback and f.suffix == ".py" and "__pycache__" not in f.parts:
                        try:
                            keep[f.relative_to(folder).as_posix()] = f.read_text(encoding="utf-8")
                        except (OSError, UnicodeDecodeError):
                            pass
                    f.unlink() if f.is_file() else f.rmdir()
            step(f"Checking the {kind}")
            files, summary, problems = write(kind, text, request, folder, run, step, keep)
            if not problems:
                return {"ok": True, "kind": kind, "dir": str(folder), "files": files, "summary": summary, "tries": tries, "by": label,
                        "problems": [], "text": text}
            feedback = "\n".join("- " + p for p in problems)
    return {"ok": False, "kind": kind, "dir": str(folder), "files": sorted(f.relative_to(folder).as_posix() for f in folder.rglob("*")
                                                                          if f.is_file() and "__pycache__" not in f.parts)
            if folder.exists() else [], "summary": "", "tries": tries, "by": label, "problems": problems,
            "text": text}
