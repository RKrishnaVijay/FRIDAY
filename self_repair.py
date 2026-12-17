"""FRIDAY self-repair.
Stage 2: propose a fix for the last error as a checked diff (saved in patches/ and the `patches` table; the
real files are only read). Stage 3: apply the newest proposal after a spoken yes (backup, syntax check, smoke
test, automatic restore on failure) and undo it. This file is not on the editable list, so a fix can never
change these checks. Terminal undo, for when FRIDAY won't start:  py -3.10 self_repair.py undo"""
import ast
import datetime
import hashlib
import json
import os
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

import error_log

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_DIR = HERE            # where the real FRIDAY.py / dashboard.py live; the tests point this at a throwaway copy
DB = "friday.db"           # relative, like the rest of FRIDAY
PATCH_DIR = "patches"
KEEP_BACKUPS = 10          # per file
EDITABLE = ("FRIDAY.py", "dashboard.py")
PROTECTED_FUNCS = ("handle_error", "explain_error", "propose_fix", "apply_fix", "undo_fix", "confirm_code_change",
                   "ask_gemini", "ask_local")
SMOKE_SKIP = {"test crash", "what broke", "explain the error", "fix it", "apply the fix", "undo the last fix"}
APPLIED = False            # a fix was applied in this run: the next one waits for a restart
MAX_PROPOSALS = 3          # per error (same signature), rejected ones count too
MAX_CHANGED = 20           # added + removed lines
BLOCKED = [                # never allowed on an added line: (pattern, what to call it)
    (r"\bimport\b", "an import"), (r"load_dotenv|getenv|environ|\.env\b", "the .env settings"),
    (r"token|client_secret|API_KEY", "secrets"), (r"requests\.|urllib|socket", "network calls"),
    (r"subprocess|os\.system", "running programs"), (r"(?<![\w.])(?:eval|exec)\(|__import__", "running code"),
    (r"(?<![\w.])open\(|os\.remove|unlink|shutil|rmtree", "file access"),
    (r"(?i)\bdelete\s+from\b|\bdrop\s+(?:table|column)\b", "deleting data"), (r"while True", "a new loop"),
]
PLACEHOLDER = re.compile(r"\[(?:secret|api key|token|email)\]|\[[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)[A-Z0-9_]*\]")
HEADER = re.compile(r"^(?:---|\+\+\+) (?:[ab]/)?(\S+?\.py)\b")


def _db():
    conn = sqlite3.connect(DB, timeout=3)
    conn.execute("""CREATE TABLE IF NOT EXISTS patches(
        id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, error_id INTEGER, signature TEXT, file TEXT,
        function TEXT, explanation TEXT, diff TEXT, before TEXT, after TEXT, status TEXT, reason TEXT,
        model TEXT, path TEXT)""")
    try:
        conn.execute("ALTER TABLE patches ADD COLUMN backup TEXT")   # stage 3
    except sqlite3.OperationalError:
        pass
    conn.execute("""CREATE TABLE IF NOT EXISTS fixes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, action TEXT, patch_id INTEGER, file TEXT, function TEXT,
        backup TEXT, hash_before TEXT, hash_after TEXT, result TEXT, undone INTEGER DEFAULT 0)""")
    return conn


def init_tables():
    _db().close()


def _read(file):
    with open(os.path.join(CODE_DIR, file), encoding="utf-8") as f:
        return f.read()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _hash(file):
    with open(os.path.join(CODE_DIR, file), "rb") as f:
        return _sha(f.read())


def proposals_for(signature):
    conn = _db()
    n = conn.execute("SELECT COUNT(*) FROM patches WHERE signature=?", (signature,)).fetchone()[0]
    conn.close()
    return n


def find_function(row):
    """The function the error happened in, as a dict, or (None, reason). Runs BEFORE any AI request."""
    file, name, line = row.get("file"), row.get("function"), row.get("line") or 0
    if file not in EDITABLE:
        return None, f"that error is in {file}, and I only propose fixes for FRIDAY.py and dashboard.py"
    if name in PROTECTED_FUNCS:
        return None, f"it's in {name}, which is part of my error handling, so I won't touch it"
    if name in ("<module>", "?", "", None):
        return None, "that error is in the main loop itself, and I don't propose changes there"
    source = _read(file)
    funcs = [n for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    around = [f for f in funcs if f.lineno <= line <= f.end_lineno]
    node = min(around, key=lambda f: f.end_lineno - f.lineno) if around else None   # innermost def
    if node is None or node.name != name:       # lines moved since the error: look it up by name instead
        same = [f for f in funcs if f.name == name]
        if len(same) != 1:
            return None, "the code changed since that error. Trigger it again and ask me then"
        node = same[0]
    lines = source.split("\n")
    return {"file": file, "name": node.name, "start": node.lineno, "end": node.end_lineno,
            "source": "\n".join(lines[node.lineno - 1:node.end_lineno])}, None


def build_prompt(row, func):
    """Redacted traceback + the one function. Never what you said, never friday.db, .env or token files."""
    tb = re.sub(r'File "[^"]*[\\/]([^\\/"]+)"', r'File "\1"', row["traceback"])[-3000:]
    f = func["file"]
    return error_log.redact(
        f"My Python voice assistant crashed. Propose the SMALLEST fix.\n\nTraceback:\n{tb}\n\n"
        f"The function {func['name']} in {f} (it starts at line {func['start']}):\n```python\n{func['source']}\n```\n\n"
        "Rules: change only lines inside this function and keep everything else identical. No new imports, "
        "no network, no file access. Keep the indentation exactly (spaces). Copy unchanged lines exactly.\n"
        "Reply in exactly this format and nothing else:\n"
        "EXPLANATION: <one plain sentence for a beginner: what the fix does>\n"
        f"```diff\n--- a/{f}\n+++ b/{f}\n@@ @@\n <unchanged line>\n-<old line>\n+<new line>\n```")


def parse_reply(text):
    """(explanation, diff, None) or (None, None, reason)."""
    text = text or ""
    m = re.search(r"```(?:diff|patch)?[ \t]*\r?\n(.*?)```", text, re.S)
    if m:
        diff = m.group(1)
    else:
        m = re.search(r"^(?:--- |@@).*", text, re.M | re.S)
        if not m:
            return None, None, "the AI didn't send a diff"
        diff = m.group(0)
    e = re.search(r"EXPLANATION:\s*(.+)", text)
    explanation = e.group(1).strip() if e else ""
    if not explanation:
        before = [l.strip() for l in text[:text.find(diff)].splitlines() if l.strip() and not l.startswith("```")]
        explanation = before[0] if before else "No explanation given."
    explanation = re.sub(r"[*_`#]", "", explanation)[:300]
    if not explanation.endswith((".", "!", "?")):
        explanation += "."
    return explanation, diff, None


def parse_diff(diff):
    """(files named in the headers, hunks as lists of (tag, text)) or raises ValueError."""
    files, hunks, cur = [], [], None
    for line in diff.replace("\r", "").split("\n"):
        h = HEADER.match(line)
        if h:
            files.append(os.path.basename(h.group(1)))
            cur = None
            continue
        if line.startswith("@@"):
            cur = []
            hunks.append(cur)
            continue
        if cur is None or line.startswith("\\"):        # text before the first hunk, "\ No newline"
            continue
        if line == "":
            cur.append((" ", ""))                       # a blank context line without its space
        elif line[0] in " -+":
            cur.append((line[0], line[1:]))
        else:
            raise ValueError("the diff has a line I can't read")
    while hunks and hunks[-1] and hunks[-1][-1] == (" ", ""):
        hunks[-1].pop()                                 # trailing blank lines at the very end
    hunks = [h for h in hunks if h]
    if not hunks:
        raise ValueError("the diff has no changes in it")
    return files, hunks


def apply_diff(source, hunks, start, end):
    """Applies the hunks to a COPY. Each hunk's old lines must match exactly once around the function, and
    every removed/added line must be inside it. Returns (new source, new end line) or raises ValueError."""
    lines = source.split("\n")
    s, e = start - 1, end                               # function = lines[s:e]
    for hunk in hunks:
        old = [t for tag, t in hunk if tag != "+"]
        if not old:
            raise ValueError("a part of the diff has no unchanged lines to place it by")
        same = lambda i: all(lines[i + k].rstrip() == old[k].rstrip() for k in range(len(old)))
        spots = [i for i in range(max(0, s - len(old)), min(len(lines) - len(old), e) + 1) if same(i)]
        if not spots:
            anywhere = any(same(i) for i in range(len(lines) - len(old) + 1))
            raise ValueError("it changes lines outside that function" if anywhere
                             else "the diff doesn't match the current code")
        if len(spots) > 1:
            raise ValueError("the diff matches more than one place, so it's unclear where it goes")
        i, k, new = spots[0], 0, []
        for tag, t in hunk:
            if tag == "-" and not s <= i + k < e:
                raise ValueError("it changes lines outside that function")
            if tag == "+" and not s < i + k <= e:
                raise ValueError("it adds lines outside that function")
            if tag != "-":
                new.append(t)
            if tag != "+":
                k += 1
        lines[i:i + len(old)] = new
        e += len(new) - len(old)
    return "\n".join(lines), e


def check_fix(func, diff):
    """Every stage-2 check, on a copy. Returns (after, None) or (None, reason). The real file is never written."""
    file = func["file"]
    before_hash = _hash(file)
    try:
        files, hunks = parse_diff(diff)
    except ValueError as e:
        return None, str(e)
    wrong = [f for f in files if f != file]
    if wrong:
        return None, f"it names {wrong[0]}, but the error is in {file}"
    changed = [(tag, t) for h in hunks for tag, t in h if tag != " "]
    if not changed:
        return None, "the diff changes nothing"
    if len(changed) > MAX_CHANGED:
        return None, f"it changes {len(changed)} lines, more than the {MAX_CHANGED} I allow"
    for h in hunks:
        for tag, t in h:
            if PLACEHOLDER.search(t):
                return None, "it touches a line I had hidden for privacy"
            for pattern, what in BLOCKED if tag == "+" else ():
                if re.search(pattern, t):
                    return None, f"it adds {what}, which fixes aren't allowed to do"
    try:
        new_source, new_end = apply_diff(_read(file), hunks, func["start"], func["end"])
        ast.parse(new_source)
    except ValueError as e:
        return None, str(e)
    except SyntaxError as e:
        return None, f"the fixed code isn't valid Python (line {e.lineno})"
    os.makedirs(PATCH_DIR, exist_ok=True)
    copy = os.path.join(PATCH_DIR, f"_check_{file}")
    try:
        with open(copy, "w", encoding="utf-8") as f:
            f.write(new_source)
        py_compile.compile(copy, cfile=copy + "c", doraise=True)
    except py_compile.PyCompileError:
        return None, "the fixed code doesn't compile"
    finally:
        for p in (copy, copy + "c"):
            if os.path.exists(p):
                os.remove(p)
    if _hash(file) != before_hash:
        return None, f"{file} changed while I was checking, so I stopped"
    return "\n".join(new_source.split("\n")[func["start"] - 1:new_end]), None


def save_proposal(row, func, explanation, diff, after, status, reason, model):
    stamp = datetime.datetime.now()
    os.makedirs(PATCH_DIR, exist_ok=True)
    path = os.path.join(PATCH_DIR, f"{stamp:%Y%m%d-%H%M%S-%f}"[:-3] + f"_{func['name']}.diff")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# FRIDAY fix proposal for {row['kind']} in {func['file']}:{row['line']} ({func['name']})\n"
                f"# status: {status}{': ' + reason if reason else ''} | model: {model}\n# {explanation}\n{diff}\n")
    conn = _db()
    conn.execute("INSERT INTO patches (time, error_id, signature, file, function, explanation, diff, before, after, "
                 "status, reason, model, path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (stamp.isoformat(timespec="seconds"), row.get("id"), row["signature"], func["file"], func["name"],
                  explanation, error_log.redact(diff), error_log.redact(func["source"]),
                  error_log.redact(after or ""), status, reason, model, path))
    conn.commit()
    conn.close()
    return path


def propose(row, ask):
    """'fix it'. ask(prompt) -> reply with .text, or None. Makes at most ONE ask. Returns what to say."""
    used = proposals_for(row["signature"])
    if used >= MAX_PROPOSALS:
        return "I've tried three fixes for this error. It needs a person to look at it."
    func, reason = find_function(row)
    if not func:
        return f"I can't propose a fix: {reason}."
    reply = ask(build_prompt(row, func))
    if reply is None or not (getattr(reply, "text", "") or "").strip():
        return "The free AI quota is used up and the local model isn't running, so no fix this time. Try later."
    model = "local" if type(reply).__name__ == "LocalReply" else "gemini"
    explanation, diff, reason = parse_reply(reply.text)
    after = None
    if diff is not None:
        after, reason = check_fix(func, diff)
    status = "rejected" if reason else "proposed"
    save_proposal(row, func, explanation or "", diff if diff is not None else reply.text[:2000], after,
                  status, reason, model)
    where = f"{func['name']} in {func['file']}"
    if status == "proposed":
        say = f"I have a fix for {where}: {explanation} It's on the dashboard for you to review. Nothing has been changed."
    else:
        left = MAX_PROPOSALS - used - 1
        say = (f"The suggested fix for {where} was rejected: {reason}. "
               + {0: "No tries left for this error.", 1: "One try left."}.get(left, f"{left} tries left."))
    if model == "local":
        say += " This came from the local model, so check it carefully."
    return say


# ---------------- stage 3: apply (spoken yes, backup, checks, auto-restore) and undo ----------------

def is_clear_yes(answer):
    """Stricter than FRIDAY's is_yes, for code changes: the word "yes", and nothing negative."""
    a = (answer or "").lower()
    return bool(re.search(r"\byes\b", a)) and not re.search(r"\b(no|not|don'?t|do not|cancel|stop|wait)\b", a)


def _backup(file, data):
    """Exact byte copy in backups/. Never overwrites one; keeps the newest KEEP_BACKUPS per file."""
    folder = os.path.join(CODE_DIR, "backups")
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    for n in range(100):
        path = os.path.join(folder, f"{file}.{stamp}-{n:02d}.bak")   # always numbered, so names sort by age
        try:
            with open(path, "xb") as f:              # "x": fails if it exists, so nothing is ever overwritten
                f.write(data)
            break
        except FileExistsError:
            continue
    else:
        raise OSError("could not find a free backup name")
    mine = sorted(f for f in os.listdir(folder) if f.startswith(file + ".") and f.endswith(".bak"))
    for old in mine[:-KEEP_BACKUPS]:
        os.remove(os.path.join(folder, old))
    return path


def _write(path, data):
    """Temp file next to it, then os.replace: a crash mid-write can't leave half a file."""
    tmp = path + ".writing"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _splice(raw, func, after):
    """Swaps only the function's lines in the original bytes; every other byte (and its line endings) stays."""
    lines = raw.split(b"\n")
    s, e = func["start"] - 1, func["end"]
    cr = b"\r" if lines[s].endswith(b"\r") else b""
    new = b"\n".join(lines[:s] + [l.encode("utf-8") + cr for l in after.split("\n")] + lines[e:])
    out = new.split(b"\n")
    tail = len(lines) - e
    if out[:s] != lines[:s] or (tail and out[-tail:] != lines[e:]):
        raise ValueError("bytes outside the function would change")
    return new


def _syntax(path):
    try:
        with open(path, encoding="utf-8") as f:
            ast.parse(f.read())
        with tempfile.TemporaryDirectory() as tmp:
            py_compile.compile(path, cfile=os.path.join(tmp, "check.pyc"), doraise=True)
    except (SyntaxError, py_compile.PyCompileError, ValueError) as e:
        return f"the file doesn't compile any more ({type(e).__name__})"
    return None


def _run(args, cwd):
    return subprocess.run([sys.executable, "-W", "ignore"] + args, cwd=cwd, capture_output=True, text=True,
                          timeout=120, encoding="utf-8", errors="replace")


def _command_results(friday_bytes, tmp, name):
    """Runs the command test (everything faked: no audio, no AI, no network) on this version of FRIDAY.py."""
    folder = os.path.join(tmp, name)
    os.makedirs(folder)
    with open(os.path.join(folder, "FRIDAY.py"), "wb") as f:
        f.write(friday_bytes)
    for helper in ("error_log.py", "self_repair.py"):
        shutil.copy(os.path.join(CODE_DIR, helper), folder)
    r = _run([os.path.join(CODE_DIR, "tests", "test_all_commands.py"), os.path.join(folder, "FRIDAY.py"),
              os.path.join(tmp, name + "_work"), "--smoke"], tmp)
    line = next((l for l in r.stdout.splitlines() if l.startswith("SMOKE ")), None)
    return json.loads(line[6:]) if line else None


DASH_SMOKE = """import sys, os, pathlib
sys.path.insert(0, sys.argv[1])
import dashboard
dashboard.DB_PATH = pathlib.Path(os.path.abspath("empty.db"))
dashboard.weather = lambda: {}
dashboard.forecast = lambda: None
dashboard.google_cal = lambda: {"events": [], "holidays": []}
c = dashboard.app.test_client()
codes = [c.get("/").status_code, c.get("/data").status_code]
print("DASH", codes)
sys.exit(0 if codes == [200, 200] else 1)
"""


def smoke_test(file, backup_path):
    """None if fine, else what broke. No audio, no Gemini, no network; runs in a separate process."""
    with tempfile.TemporaryDirectory() as tmp:
        if file == "dashboard.py":
            script = os.path.join(tmp, "dash_smoke.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(DASH_SMOKE)
            r = _run([script, CODE_DIR], tmp)
            return None if r.returncode == 0 else "the dashboard didn't load its pages"
        with open(backup_path, "rb") as f:
            before = _command_results(f.read(), tmp, "before")
        with open(os.path.join(CODE_DIR, file), "rb") as f:
            after = _command_results(f.read(), tmp, "after")
    if before is None:        # no baseline = nothing to compare against: fail closed, never apply unchecked
        return "I couldn't run the test on the current code, so I can't check the fix"
    if after is None:
        return "FRIDAY wouldn't start in the test"
    passed_before = {i for i, (cmd, ok) in enumerate(before or []) if ok}
    for i, (cmd, ok) in enumerate(after):
        if cmd not in SMOKE_SKIP and i in passed_before and not ok:
            return f"the command '{cmd}' stopped working"
    if len(after) < len(before):
        return "the test stopped early"
    return None


def _set_patch(pid, status, reason=None, backup=None):
    conn = _db()
    conn.execute("UPDATE patches SET status=?, reason=COALESCE(?, reason), backup=COALESCE(?, backup) WHERE id=?",
                 (status, reason, backup, pid))
    conn.commit()
    conn.close()


def _log_fix(action, pid, file, function, backup, before, after, result):
    conn = _db()
    conn.execute("INSERT INTO fixes (time, action, patch_id, file, function, backup, hash_before, hash_after, result) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", (datetime.datetime.now().isoformat(timespec="seconds"), action, pid,
                                                file, function, backup, before, after, result))
    conn.commit()
    conn.close()


def apply_latest(confirm, smoke=None):
    """'apply the fix'. confirm(prompt) -> True only on a spoken yes. Returns what to say."""
    global APPLIED
    smoke = smoke or smoke_test
    if APPLIED:
        return "Restart me first, so the last change is actually running."
    conn = _db()
    row = conn.execute("SELECT id, file, function, explanation, diff FROM patches WHERE status='proposed' "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    if not row:
        return "There's no fix waiting for review."
    pid, file, fname, explanation, diff = row
    func, why = find_function({"file": file, "function": fname, "line": 0})
    after = None
    if func:
        after, why = check_fix(func, diff)
    if after is None:
        _set_patch(pid, "stale", why)
        return f"That fix can't be applied any more: {why}."
    if not confirm(f"This changes {fname} in {file}: {explanation} Say yes to apply it."):
        return "Okay, not applied."
    path = os.path.join(CODE_DIR, file)
    with open(path, "rb") as f:
        raw = f.read()
    backup = _backup(file, raw)
    try:
        _write(path, _splice(raw, func, after))
        problem = _syntax(path) or smoke(file, backup)
        if not problem:
            with open(path, "rb") as f:
                new_hash = _sha(f.read())
            _set_patch(pid, "applied", None, backup)
            _log_fix("apply", pid, file, fname, backup, _sha(raw), new_hash, "ok")
    except Exception as e:                      # timeout, locked DB, anything: never leave it half-applied
        problem = f"something went wrong while applying ({type(e).__name__})"
    if problem:
        _write(path, raw)
        restored = _hash(file) == _sha(raw)
        try:
            _set_patch(pid, "failed", problem, backup)
            _log_fix("apply", pid, file, fname, backup, _sha(raw), _sha(raw), "failed: " + problem)
        except Exception:
            pass
        if not restored:
            return f"The check failed: {problem}. Restoring didn't match. Copy {backup} back over {file} by hand."
        return f"The check failed: {problem}. I put the old code back, so nothing changed."
    APPLIED = True
    return "Applied, with a backup. Restart me to use it. I don't reload code while running."


def undo_last(confirm):
    """'undo the last fix': restores the backup taken before the newest applied fix. Returns what to say."""
    conn = _db()
    row = conn.execute("SELECT id, patch_id, file, function, backup, hash_after FROM fixes WHERE action='apply' "
                       "AND result='ok' AND undone=0 ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    if not row:
        return "There's no applied fix to undo."
    fid, pid, file, fname, backup, hash_after = row
    name = os.path.basename(backup)
    if _hash(file) != hash_after:
        return f"{file} changed since that fix, so I won't undo it automatically. The backup is backups\\{name}."
    if not os.path.exists(backup):
        return f"The backup for that fix is gone, so I can't undo it."
    if not confirm(f"This puts {fname} in {file} back to how it was before the fix. Say yes to undo it."):
        return "Okay, not undone."
    path = os.path.join(CODE_DIR, file)
    with open(path, "rb") as f:
        current = f.read()
    with open(backup, "rb") as f:
        old = f.read()
    safety = _backup(file, current)              # the undo itself can be reverted by hand
    try:
        _write(path, old)
        problem = _syntax(path)
        if not problem:
            conn = _db()
            conn.execute("UPDATE fixes SET undone=1 WHERE id=?", (fid,))
            conn.commit()
            conn.close()
            _set_patch(pid, "undone")
            _log_fix("undo", pid, file, fname, safety, _sha(current), _sha(old), "ok")
    except Exception as e:
        problem = f"something went wrong ({type(e).__name__})"
    if problem:
        _write(path, current)
        return f"Undo failed: {problem}. I left the code as it was."
    return "Undone. Restart me to use the old code."


if __name__ == "__main__":
    if sys.argv[1:] == ["undo"]:
        os.chdir(HERE)                           # friday.db lives next to this file
        print(undo_last(lambda prompt: is_clear_yes(input(prompt + " Type yes: "))))
    else:
        print("Usage: py -3.10 self_repair.py undo")
