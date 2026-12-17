"""Self-repair stage 3, offline: apply with backup + real smoke test, the restart guard, undo, automatic restore
when the smoke test fails, refusals, backup rotation, line endings and the dashboard smoke test.
Works on a throwaway COPY of the code (self_repair.CODE_DIR), with its own broken function, so it passes whether
or not the real test_crash has been fixed. No AI, no audio, no network. Never touches the real files.
From the FRIDAY folder:  py -3.10 -W ignore tests\\test_apply_fix.py"""
import ast, hashlib, os, shutil, sqlite3, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
import self_repair as sr

def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()
REAL = {f: sha(os.path.join(ROOT, f)) for f in ("FRIDAY.py", "dashboard.py", "self_repair.py", "error_log.py")}

WORK = os.path.join(tempfile.gettempdir(), "friday_apply_test")
shutil.rmtree(WORK, ignore_errors=True)
CODE = os.path.join(WORK, "code")
os.makedirs(os.path.join(CODE, "tests"))
for f in ("FRIDAY.py", "dashboard.py", "error_log.py", "self_repair.py"):
    shutil.copy(os.path.join(ROOT, f), CODE)
shutil.copy(os.path.join(HERE, "test_all_commands.py"), os.path.join(CODE, "tests"))
# our own broken function in the copy, before the main loop
F = os.path.join(CODE, "FRIDAY.py")
src = open(F, encoding="utf-8").read()
mark = "dashboard.task_handler=save_tasks_from_text"
src = src.replace(mark, 'def demo_broken():\n    items = ["first", "second"]\n    return items[2]\n\n' + mark, 1)
open(F, "w", encoding="utf-8", newline="\n").write(src)
ORIGINAL = open(F, "rb").read()
sr.CODE_DIR = CODE
os.chdir(WORK)   # friday.db and patches/ go here

fails = []
def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        fails.append(name)

node = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "demo_broken")
ROW = {"id": 1, "file": "FRIDAY.py", "function": "demo_broken", "line": node.end_lineno, "kind": "IndexError",
       "signature": f"IndexError|FRIDAY.py|{node.end_lineno}",
       "traceback": f'  File "FRIDAY.py", line {node.end_lineno}, in demo_broken\nIndexError: list index out of range\n'}
GOOD = ("--- a/FRIDAY.py\n+++ b/FRIDAY.py\n@@ @@\n def demo_broken():\n     items = [\"first\", \"second\"]\n"
        "-    return items[2]\n+    return items[-1]\n")
class Reply:
    def __init__(self, t): self.text = t
def add_proposal(diff, function="demo_broken", expl="Test fix."):
    conn = sr._db()
    conn.execute("INSERT INTO patches (time, signature, file, function, explanation, diff, status) "
                 "VALUES ('2026-12-02T20:00:00', 'manual', 'FRIDAY.py', ?, ?, ?, 'proposed')", (function, expl, diff))
    conn.commit(); conn.close()
def status():
    conn = sqlite3.connect("friday.db")
    s = conn.execute("SELECT status FROM patches ORDER BY id DESC").fetchone()[0]
    conn.close(); return s
def backups(prefix="FRIDAY.py."):
    d = os.path.join(CODE, "backups")
    return sorted(f for f in os.listdir(d) if f.startswith(prefix)) if os.path.isdir(d) else []
yes, no = (lambda p: True), (lambda p: False)

# 1. the spoken yes is strict
check("clear yes", sr.is_clear_yes("yes apply it") and not sr.is_clear_yes("okay sure")
      and not sr.is_clear_yes("yes, no wait") and not sr.is_clear_yes(""))

# 2. propose, then say no: nothing changes, no backup
say = sr.propose(ROW, lambda p: Reply("EXPLANATION: Reads the last item.\n```diff\n" + GOOD + "```"))
check("proposal saved", say.startswith("I have a fix for demo_broken"), say)
say = sr.apply_latest(no)
check("no -> not applied", say == "Okay, not applied." and open(F, "rb").read() == ORIGINAL and not backups(), say)

# 3. yes -> applied, with the REAL smoke test
say = sr.apply_latest(yes)
new = open(F, "rb").read()
check("applied", say.startswith("Applied, with a backup"), say)
check("fix is in the file", b"return items[-1]" in new and new.count(b"return items[2]") == ORIGINAL.count(b"return items[2]") - 1)
check("line endings kept (LF)", new.count(b"\r") == ORIGINAL.count(b"\r") == 0)
check("backup is the exact original", len(backups()) == 1 and
      open(os.path.join(CODE, "backups", backups()[0]), "rb").read() == ORIGINAL)
check("status applied + history row", status() == "applied" and
      sqlite3.connect("friday.db").execute("SELECT COUNT(*) FROM fixes WHERE action='apply' AND result='ok'").fetchone()[0] == 1)
fn = next(n for n in ast.walk(ast.parse(new.decode())) if isinstance(n, ast.FunctionDef) and n.name == "demo_broken")
g = {}; exec(compile(ast.Module([fn], []), "x", "exec"), g)
check("patched function no longer crashes", g["demo_broken"]() == "second")

# 4. restart guard
check("second apply waits for a restart", sr.apply_latest(yes).startswith("Restart me first"))

# 5. undo (allowed straight away), then nothing left to undo
say = sr.undo_last(no)
check("undo needs a yes", say == "Okay, not undone." and open(F, "rb").read() == new, say)
say = sr.undo_last(yes)
check("undo restores the original bytes", say.startswith("Undone") and open(F, "rb").read() == ORIGINAL, say)
check("status undone", status() == "undone")
check("nothing more to undo", sr.undo_last(yes) == "There's no applied fix to undo.")

# 6. a fix that passes every stage-2 check but breaks commands -> smoke test fails -> restored
sr.APPLIED = False
add_proposal("@@ @@\n def is_yes(answer):\n+    return False\n", function="is_yes")
say = sr.apply_latest(yes)
print("        said:", say)
check("smoke failure restores the code", "stopped working" in say and "put the old code back" in say
      and open(F, "rb").read() == ORIGINAL, say)
check("status failed", status() == "failed")

# 7. stale proposal
add_proposal("@@ @@\n def demo_broken():\n-    return items[99]\n+    return 1\n")
say = sr.apply_latest(yes)
check("stale proposal refused", "can't be applied any more" in say and status() == "stale"
      and open(F, "rb").read() == ORIGINAL, say)

# 8. undo refused if the file changed after the fix
add_proposal(GOOD)
say = sr.apply_latest(yes, smoke=lambda f, b: None)
check("applied (fake smoke)", say.startswith("Applied"), say)
open(F, "ab").write(b"# edited later\n")
say = sr.undo_last(yes)
check("undo refused after a later edit", "changed since that fix" in say and open(F, "rb").read().endswith(b"# edited later\n"), say)
open(F, "wb").write(ORIGINAL)

# 9. anything going wrong after the write restores the code
sr.APPLIED = False
add_proposal(GOOD)
def boom(f, b): raise TimeoutError
say = sr.apply_latest(yes, smoke=boom)
check("exception during smoke -> restored", "put the old code back" in say and open(F, "rb").read() == ORIGINAL, say)

# 9b. no baseline (the test couldn't run on the current code) -> fail closed, code unchanged
sr.APPLIED = False
add_proposal(GOOD)
real_results = sr._command_results
sr._command_results = lambda data, tmp, name: None if name == "before" else real_results(data, tmp, name)
say = sr.apply_latest(yes)
sr._command_results = real_results
check("no baseline -> not applied", "couldn't run the test" in say and open(F, "rb").read() == ORIGINAL, say)

# 10. backups: never overwritten, newest 10 kept per file
before = backups()
made = [sr._backup("x.py", str(i).encode()) for i in range(12)]
check("12 backups -> 10 kept", len(backups("x.py.")) == 10 and len(set(made)) == 12)
check("kept ones are the newest, untouched", [open(p, "rb").read() for p in made[2:]] == [str(i).encode() for i in range(2, 12)])
check("other files' backups untouched", backups() == before)

# 11. line endings: CRLF file, only the function's bytes change
raw = b"x = 0\r\ndef f():\r\n    return 1\r\n\r\ny = 2\r\n"
out = sr._splice(raw, {"start": 2, "end": 3}, "def f():\n    return 2")
check("CRLF kept by the splice", out == b"x = 0\r\ndef f():\r\n    return 2\r\n\r\ny = 2\r\n", out)

# 12. dashboard smoke test
check("dashboard smoke passes", sr.smoke_test("dashboard.py", None) is None)
D = os.path.join(CODE, "dashboard.py"); good_dash = open(D, "rb").read()
open(D, "wb").write(good_dash.replace(b'"errors": errors(),', b'"errors": 1 / 0,'))
check("dashboard smoke catches a broken /data", sr.smoke_test("dashboard.py", None) is not None)
open(D, "wb").write(good_dash)

check("real files untouched", all(sha(os.path.join(ROOT, f)) == h for f, h in REAL.items()))
os.chdir(HERE)
shutil.rmtree(WORK, ignore_errors=True)
print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAILED: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
