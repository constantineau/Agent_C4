"""Plain words in the Lab: no software or maths jargon in what a sailor reads (jargon pass).

Scans what the Lab shows a user and fails on any banned word:

  * vps/lab/web/*.html — text nodes and the title / placeholder / aria-label / alt attributes.
  * vps/lab/web/*.js — string and template literals that read as text (they hold a space, or start
    with a capital, or are the text between HTML tags inside a template). Code-ish literals (paths,
    selectors, ids, class lists) and comments are skipped. Pragmatic: it is a heuristic, not a parser.
  * vps/lab/app/*.py and shared/*.py — the messages the server writes for the Lab: HTTPException
    details, and string constants under keys / keyword names that the UI prints (message, note,
    error, detail, summary, why, hint, warning, label, title, text, ...). Docstrings, log calls and
    LLM prompts are not scanned.

The banned list is the approved glossary (2026-12-13): Pi engine -> "sensor computer", Orin ->
"GPU", copilot / AI / Coach -> "Boat Agent", Helm % -> "% of Polar", playbook -> "race plan",
freeze -> lock, push -> send, and the rest of the inventory's replacements.

ALLOWED is the short list of places a banned word must stay, each with its reason. Add to it only
when the word truly cannot go (a proper name, a file the user downloads by that name, ...).

Not scanned: pi/console and the GPU agent (their own pass), plume.js (the console's copy, served
by the Lab too), test files, and vendored code.
"""
import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
WEB = os.path.join(HERE, "web")
APP = os.path.join(HERE, "app")
SHARED = os.path.join(ROOT, "shared")

# word -> what to say instead (shown in the failure so the fix is obvious)
BANNED = [
    (r"\bPi engine\b", "sensor computer"),
    (r"(?-i:\bPi\b)", "sensor computer"),
    (r"(?-i:\bOrin\b)", "GPU"),
    (r"\bco-?pilot\b", "Boat Agent"),
    (r"(?-i:\bCoach\b)", "Boat Agent"),
    (r"\bllm-live\b", "Boat Agent"),
    (r"(?-i:\bAI\b)", "Boat Agent"),
    (r"\bHelm\s*%|\bhelm factor\b|\bhelm \{|\bhelm \d", "% of Polar"),
    (r"\bplaybooks?\b", "race plan"),
    (r"\bfreez(?:e|es|ing)\b|\bfrozen\b", "lock / locked"),
    (r"\bpush(?:es|ed|ing)?\b", "send / sent"),
    (r"\bredeploy\b|\bdeploy\b|\bLock-in\b", "send to the boat"),
    (r"\brevisions?\b|\bRev \d|\bRev \$", "version"),
    (r"\bsignatures?\b|\bsigned\b|\bunsigned\b|\bsha256\b|\(old id\)", "hide it"),
    (r"\bensembles?\b", "extra forecast runs"),
    (r"\bscenarios?\b", "forecasts"),
    (r"\bretro\b", "fleet review"),
    (r"\bcells?\b", "spots / measured points"),
    (r"\bsamples?\b", "readings"),
    (r"\bfixes\b(?! it)", "positions"),
    (r"\bRe-?score", "score again"),
    (r"\bpolar tweaks?\b|\brefinements?\b", "speed changes"),
    (r"\bmodel weights?\b|\bdefault weights\b", "how much each forecast counts"),
    (r"\bbaseline\b|\bblend\b|\bvs base\b", "main route / mix"),
    (r"\bStudy tie\b", "too close to call"),
    (r"\bRouter check\b|\bre-router\b|\bOrin optimizer\b", "route vs real races / GPU"),
    (r"\bActivate\b|\bactivated\b|\bNo active revision\b", "use this one / picked"),
    (r"\bChart overrides\b|\bClick Override\b", "fixed by hand / Use anyway"),
    (r"\bingest(?:ed|ion)?\b|\bIngest\b", "read"),
    (r"\broster\b", "boat list"),
    (r"\bevidence code\b", "method"),
    (r"(?-i:\bRMS\b)", "typical"),
    (r"\bframes\b|\bcycle\b", "hours / run"),
    (r"\bOFF-BOOK\b|\bDecision tree\b", "off plan / if this, then that"),
    (r"(?-i:\bGMT\b)", "UTC"),
    (r"\bVenue key\b", "drop it"),
    (r"\bprovider\b", "tracker site"),
    (r"\bLoading channels\b|\bthe channels\b", "the data"),
    (r"\bplume\b|\bPlume\b", "all forecasts"),
    (r"\bModel skill\b|\bModel routes\b|\bRoute per model\b", "forecast accuracy / route per forecast"),
    (r"(?-i:\bHelm\b)(?= +¤)|\bhelm +¤ +(?:·|→)", "% of Polar"),
    (r"\bconf\b|\bconfidence\b", "forecasts agree: high / some / low"),
    (r"(?-i:\bWeight\b)", "counts for"),
    (r"\bStation id\b|\bSI status\b|\bORC column\b|\bRating column\b", "station number / sailing instructions / rating used"),
    (r"(?-i:\bPlays\b)|\bTriggers when\b|\bspread\b", "what-ifs / starts when / range"),
    (r"(?-i:\bHDG\b)", "Heading"),
    (r"\bmatched to ORC\b|\bORC match\(es\)|\bno ORC match\b|\bpolar match\b", "found in ORC"),
    (r"\bEnsemble runs\b", "extra forecast runs"),
]
BANNED_RE = [(re.compile(p, re.I), w) for p, w in BANNED]

# (file, regex on the whole string, reason): a string that may keep a banned word.
ALLOWED = [
    ("vps/lab/web/shell.js", r"^(?:Lock-in & Deploy|Router check)$",
     "OLD_NAMES: the tab names before #372's menus, kept for the redirect test; never shown"),
    ("vps/lab/web/mapview.js", r"^(?::00 )?GMT$", "code: turns the browser's GMT into UTC"),
    ("vps/lab/web/app.js", r"^\^tracker provider", "code: a pattern that maps the server's check to plain words"),
    ("vps/lab/web/app.js", r"^ssh .*curl -sX POST",
     "the hand-run commands behind the 'For the tech' toggle: the boat's real URL paths"),
    ("shared/race_def.py", r"^tracker (?:block has no provider|provider ¤ not fetchable)",
     "a check the Lab shows through app.js's plain-words map (Tracker: no tracker site set)"),
]


def allowed(rel, text):
    t = re.sub(r"\s+", " ", text.strip())
    return any(rel == f and re.search(p, t) for f, p, _ in ALLOWED)


# ---------------------------------------------------------------- JS ----------
PRE_REGEX = set("(,=:[!&|?{};+-*%<>~^")


def js_literals(src):
    """Yield (line, text, is_template) for each string literal; template ${...} become ' ¤ '."""
    i, n, line = 0, len(src), 1
    prev = ""  # last significant char, to tell a regex literal from a divide

    def read_template(j):
        nonlocal line
        out, start_line = [], line
        while j < n:
            c = src[j]
            if c == "\\":
                out.append(src[j:j + 2]); j += 2; continue
            if c == "`":
                return j + 1, "".join(out), start_line
            if c == "$" and j + 1 < n and src[j + 1] == "{":
                out.append(" ¤ ")
                j = skip_expr(j + 2)
                continue
            if c == "\n":
                line += 1
            out.append(c); j += 1
        return j, "".join(out), start_line

    nested = []

    def skip_expr(j):
        nonlocal line
        depth = 1
        while j < n and depth:
            c = src[j]
            if c in "'\"":
                k = j + 1
                while k < n and src[k] != c:
                    k += 2 if src[k] == "\\" else 1
                nested.append((line, src[j + 1:k], False)); j = k + 1; continue
            if c == "`":
                j, t, ln = read_template(j + 1); nested.append((ln, t, True)); continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == "\n":
                line += 1
            j += 1
        return j

    while i < n:
        c = src[i]
        if c == "\n":
            line += 1; i += 1; continue
        if c.isspace():
            i += 1; continue
        if src.startswith("//", i):
            i = src.find("\n", i); i = n if i < 0 else i; continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2); j = n if j < 0 else j + 2
            line += src.count("\n", i, j); i = j; continue
        if c in "'\"":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            yield line, src[i + 1:j], False
            i = j + 1; prev = "a"; continue
        if c == "`":
            i, t, ln = read_template(i + 1)
            yield ln, t, True
            yield from nested; nested.clear()
            prev = "a"; continue
        if c == "/" and (prev == "" or prev in PRE_REGEX):
            j, cls = i + 1, False
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2; continue
                if src[j] == "[":
                    cls = True
                elif src[j] == "]":
                    cls = False
                elif src[j] == "/" and not cls:
                    break
                j += 1
            i = j + 1; prev = "a"; continue
        if c.isalnum() or c in "_$":
            j = i
            while j < n and (src[j].isalnum() or src[j] in "_$"):
                j += 1
            word = src[i:j]
            prev = "(" if word in ("return", "typeof", "case", "in", "of") else "a"
            i = j; continue
        prev = c; i += 1


ATTR_TEXT = re.compile(r"""\b(?:title|placeholder|aria-label|alt|data-tip)\s*=\s*(["'])(.*?)\1""", re.S)
TAG = re.compile(r"<[^<>]*>")
CODEISH = re.compile(r"^[\w$.#:/\-\[\]=*>+~^]*$")  # ids, selectors, paths, keys: no spaces


def visible(text, is_template):
    """The parts of a literal a user would read, or [] when it looks like code."""
    text = text.replace("\\n", " ").replace("\\'", "'").replace('\\"', '"')
    parts = []
    if "<" in text or ">" in text:
        parts += [m.group(2) for m in ATTR_TEXT.finditer(text)]
        body = TAG.sub(" ", text)
        # a literal that is the tail or head of a tag split around ${}: drop attribute soup
        body = re.sub(r"""^[^<>]*?(?:=\s*["'][^"']*["']\s*)+/?>""", " ", body)
        body = re.sub(r"""<[a-z][^>]*$""", " ", body)
        body = re.sub(r"""\b[\w-]+=(["'])[^"']*\1""", " ", body)
        parts.append(body)
    else:
        parts.append(text)
    if re.search(r"[.#]?[\w-]+\s*\{[^}]*:[^}]*;", text):  # a CSS block
        return []
    out = []
    for p in parts:
        s = re.sub(r"&\w+;|&#\d+;", " ", p).strip()
        if not re.search(r"[A-Za-z]{2}", s):
            continue
        if CODEISH.match(re.sub(r"\s*¤\s*", "", s)):
            # one bare token: show it only if it reads like a label (Capitalised word)
            if not re.match(r"^[A-Z][a-z]+[^_./#:]*$", s):
                continue
        if re.match(r"^(?:https?:|/api/|/|\.|#)[^ ]*$", s):
            continue
        out.append(s)
    return out


def scan_js(path, rel):
    src = open(path, encoding="utf-8").read()
    for line, lit, tmpl in js_literals(src):
        for text in visible(lit, tmpl):
            yield line, text


# -------------------------------------------------------------- HTML ----------
def scan_html(path, rel):
    src = open(path, encoding="utf-8").read()
    # inline scripts are JS
    for m in re.finditer(r"<script[^>]*>(.*?)</script>", src, re.S):
        base = src.count("\n", 0, m.start(1))
        for line, lit, tmpl in js_literals(m.group(1)):
            for text in visible(lit, tmpl):
                yield base + line, text
    blank = lambda m: re.sub(r"[^\n]", " ", m.group(0))  # keep line numbers
    body = re.sub(r"<!--.*?-->|<script[^>]*>.*?</script>|<style[^>]*>.*?</style>", blank, src, flags=re.S)
    for m in ATTR_TEXT.finditer(body):
        yield body.count("\n", 0, m.start()) + 1, m.group(2)
    for m in re.finditer(r">([^<>]+)<", body):
        t = m.group(1).strip()
        if re.search(r"[A-Za-z]{2}", t):
            yield body.count("\n", 0, m.start()) + 1, t


# ------------------------------------------------------------ Python ----------
SHOWN_KEYS = {"message", "msg", "note", "notes", "error", "detail", "summary", "why", "consider",
              "hint", "warning", "warnings", "reason", "label", "title", "text", "headline",
              "explain", "explanation", "status_text", "advice", "help", "caption", "blurb",
              "problem", "problems", "issues", "missing", "tip", "what", "say", "narrative",
              "tactics_note", "lock_note", "lock_problem", "headline", "fix", "reason_text",
              "assessment", "key_lesson", "proposed_learnings", "brain_edit", "boat_model_note"}
PROMPTISH = r"CHILD|SCRIPT|PROMPT|SYSTEM|SQL|QUERY|SCHEMA|INSTRUCT|TOOL|_RE$|PATTERN|FMT|URL|PATH|HEADER|UA$|AGENT"
LOG_FUNCS = {"print", "debug", "info", "warning", "error", "exception", "critical", "log"}


def strs(node):
    """String constants in an expression (f-string text parts too), as (line, text)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.lineno, node.value
    elif isinstance(node, ast.JoinedStr):
        yield node.lineno, "".join(v.value if isinstance(v, ast.Constant) else " ¤ " for v in node.values)
    elif isinstance(node, (ast.BinOp, ast.IfExp, ast.BoolOp, ast.Tuple, ast.List)):
        for ch in ast.iter_child_nodes(node):
            yield from strs(ch)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("join", "format"):
        yield from strs(node.func.value)
        for a in node.args:
            yield from strs(a)


def scan_py(path, rel):
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except SyntaxError:
        return
    for node in ast.walk(tree):
        hits = []
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name in LOG_FUNCS:
                continue
            if name == "HTTPException":
                for a in node.args[1:]:
                    hits.append(a)
                hits += [k.value for k in node.keywords if k.arg == "detail"]
            hits += [k.value for k in node.keywords if k.arg in SHOWN_KEYS]
            if name in ("append", "extend") and isinstance(fn, ast.Attribute):
                tgt = fn.value
                tname = tgt.attr if isinstance(tgt, ast.Attribute) else getattr(tgt, "id", "")
                if tname.rstrip("s") in {k.rstrip("s") for k in SHOWN_KEYS} or tname.endswith(("notes", "warnings", "problems", "msgs", "lines")):
                    hits += node.args
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value in SHOWN_KEYS and v is not None:
                    hits.append(v)
        elif isinstance(node, ast.Assign):
            # a module-level message constant: NO_ORIN = "No GPU on this boat." (not prompts / SQL)
            for t in node.targets:
                if (isinstance(t, ast.Name) and t.id.isupper() and not re.search(PROMPTISH, t.id)
                        and node in tree.body):
                    hits.append(node.value)
            for t in node.targets:
                if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value in SHOWN_KEYS:
                    hits.append(node.value)
        for h in hits:
            for line, text in strs(h):
                if " " in text.strip():
                    yield line, text


# ------------------------------------------------------------------ run -------
def files():
    for f in sorted(os.listdir(WEB)):
        p = os.path.join(WEB, f)
        if f.endswith(".html"):
            yield p, scan_html
        elif f.endswith(".js") and f != "plume.js" and not f.startswith("test_"):
            yield p, scan_js
    for d in (APP, os.path.join(APP, "geo"), os.path.join(APP, "wind"), SHARED):
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if f.endswith(".py") and not f.startswith("test_"):
                yield os.path.join(d, f), scan_py


def findings():
    out = []
    for path, scan in files():
        rel = os.path.relpath(path, ROOT)
        for line, text in scan(path, rel):
            for rx, instead in BANNED_RE:
                m = rx.search(text)
                if m and not allowed(rel, text):
                    out.append((rel, line, m.group(0), instead, text.strip()[:110]))
    return out


def main():
    bad = findings()
    for rel, line, word, instead, text in bad:
        print(f"  [FAIL] {rel}:{line}: '{word}' -> say '{instead}': {text!r}")
    for f, p, why in ALLOWED:
        assert why, f"ALLOWED entry for {f} needs a reason"
    # the scanner must still see jargon: a canary it has to catch
    canary = list(visible('`<b title="Orin copilot">Build playbook →</b>`'[1:-1], True))
    hit = any(rx.search(t) for t in canary for rx, _ in BANNED_RE)
    print(f"  [{'OK ' if hit else 'FAIL'}] scanner catches a planted jargon string")
    print(f"  [{'OK ' if not bad else 'FAIL'}] no jargon in Lab text ({len(bad)} found)")
    return 0 if (hit and not bad) else 1


if __name__ == "__main__":
    sys.exit(main())
