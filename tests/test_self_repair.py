"""Self-repair stage 2, offline: finding the function, every refusal and rejection rule, saving proposals, the
3-per-error limit, and that FRIDAY.py is never changed. Temp folder, fake AI replies, no requests, no audio.
From the FRIDAY folder:  py -3.10 -W ignore tests\\test_self_repair.py"""
import ast, hashlib, os, shutil, sqlite3, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import self_repair

REAL = os.path.join(HERE, "..", "FRIDAY.py")
sha = lambda: hashlib.sha256(open(REAL, "rb").read()).hexdigest()
START_HASH = sha()
WORK = os.path.join(tempfile.gettempdir(), "friday_repair_test")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK)
os.chdir(WORK)
fails = []
def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        fails.append(name)

# the real test_crash in FRIDAY.py, wherever it is today
src = open(REAL, encoding="utf-8").read()
node = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "test_crash")
body = src.split("\n")[node.lineno - 1:node.end_lineno]
after_fn = src.split("\n")[node.end_lineno:node.end_lineno + 2]          # the lines after it (blank, next def)
ROW = {"id": 1, "file": "FRIDAY.py", "function": "test_crash", "line": node.end_lineno, "kind": "IndexError",
       "signature": f"IndexError|FRIDAY.py|{node.end_lineno}", "traceback": 'Traceback:\n  File "C:\\x\\FRIDAY.py", '
       f'line {node.end_lineno}, in test_crash\n    return items[2]\nIndexError: list index out of range\n'}

def diff_of(*hunk_lines, file="FRIDAY.py"):
    return f"--- a/{file}\n+++ b/{file}\n@@ -1,4 +1,4 @@\n" + "\n".join(hunk_lines) + "\n"
ctx = lambda lines: [" " + l for l in lines]
GOOD = diff_of(*ctx(body[:-1]), "-" + body[-1], "+    return items[-1]", *ctx(after_fn))   # with context past the end

class Reply:
    def __init__(self, text): self.text = text
class LocalReply(Reply): pass
asked = []
def asker(text):
    def ask(prompt):
        asked.append(prompt)
        return None if text is None else Reply(text)
    return ask

# 1. finding the function, and refusing before any request
func, why = self_repair.find_function(ROW)
check("finds test_crash", func and func["name"] == "test_crash" and func["start"] == node.lineno, why)
check("refuses other files", "only propose fixes" in self_repair.find_function(dict(ROW, file="google_services.py"))[1])
check("refuses the main loop", "main loop" in self_repair.find_function(dict(ROW, function="<module>"))[1])
check("refuses protected functions", "error handling" in self_repair.find_function(dict(ROW, function="handle_error"))[1])
check("refuses a function that's gone", "changed" in self_repair.find_function(dict(ROW, function="no_such_function"))[1])
moved, _ = self_repair.find_function(dict(ROW, line=5))
check("finds a moved function by name", moved and moved["name"] == "test_crash")
prompt = self_repair.build_prompt(ROW, func)
check("prompt has the function, short paths", "return items[2]" in prompt and "C:\\x" not in prompt)

# 2. a good fix is accepted, saved, and the real file is untouched
say = self_repair.propose(ROW, asker("EXPLANATION: Reads the last item instead of a third one that doesn't exist.\n```diff\n" + GOOD + "```"))
check("good fix accepted", say.startswith("I have a fix for test_crash in FRIDAY.py") and "Nothing has been changed" in say, say)
conn = sqlite3.connect("friday.db")
row = conn.execute("SELECT status, after, path FROM patches ORDER BY id DESC").fetchone()
check("saved as proposed", row[0] == "proposed" and "items[-1]" in row[1], row)
check(".diff file written", os.path.exists(row[2]))
check("no _check_ copy left", not [f for f in os.listdir("patches") if f.startswith("_check_")])

# 3. every rejection rule, on the real file (check_fix never writes it)
cases = {
    "wrong file": (diff_of(*ctx(body[:-1]), "-" + body[-1], "+    return items[-1]", file="dashboard.py"), "names dashboard.py"),
    "text not found": (diff_of("     items = ['x']", "-    return items[99]", "+    return 1"), "doesn't match"),
    "outside function": (diff_of(" " + body[-1], " ", "-" + after_fn[-1], "+def explain_error2():"), "outside"),
    "placeholder": (diff_of(" " + body[-2], "-" + body[-1], "+    return '[secret]'"), "hidden for privacy"),
    "import added": (diff_of(" " + body[-2], "+    import os", " " + body[-1]), "an import"),
    "network added": (diff_of(" " + body[-2], "+    requests.get('http://x')", " " + body[-1]), "network"),
    "file delete added": (diff_of(" " + body[-2], "+    os.remove('friday.db')", " " + body[-1]), "file access"),
    "syntax error": (diff_of(" " + body[-2], "-" + body[-1], "+    return items["), "valid Python"),
    "too big": (diff_of(" " + body[-2], *["+    x = 1"] * 21, " " + body[-1]), "more than"),
    "no changes": (diff_of(*ctx(body)), "changes nothing"),
}
for name, (d, expect) in cases.items():
    after, why = self_repair.check_fix(func, d)
    check(f"rejects: {name}", after is None and why and expect in why, why)

# 4. ambiguous placement, on a made-up file
srcx = "def f():\n    x = 1\n    y = 2\n    x = 1\n    y = 2\n"
_, hunks = self_repair.parse_diff("@@ @@\n     x = 1\n-    y = 2\n+    y = 3\n")
try:
    self_repair.apply_diff(srcx, hunks, 1, 5); check("rejects: matches twice", False)
except ValueError as e:
    check("rejects: matches twice", "more than one place" in str(e), e)

# 5. reading the AI's reply
check("reply without a diff", self_repair.parse_reply("Sorry, I can't help.")[2] == "the AI didn't send a diff")
ex, d, _ = self_repair.parse_reply("Use the last item\n```diff\n" + GOOD + "```\nHope that helps!")
check("reply without EXPLANATION line", ex == "Use the last item." and d.startswith("--- a/FRIDAY.py"), ex)
ex, d, _ = self_repair.parse_reply("EXPLANATION: **Fix** it\n" + GOOD)
check("reply without a code fence", ex == "Fix it." and "+    return items[-1]" in d, ex)

# 6. rejected replies are saved too, and count toward the limit; the 4th asks nothing
say = self_repair.propose(ROW, asker("EXPLANATION: x\n```diff\n" + cases["import added"][0] + "```"))
check("rejected fix is spoken with tries left", "was rejected: it adds an import" in say and "One try left" in say, say)
say = self_repair.propose(ROW, asker("no diff here"))
check("third try: none left", "No tries left" in say, say)
n = len(asked)
say = self_repair.propose(ROW, asker("EXPLANATION: x\n```diff\n" + GOOD + "```"))
check("4th proposal refused without asking", "tried three fixes" in say and len(asked) == n, say)

# 7. quota gone: nothing saved; local model: warned
ROW2 = dict(ROW, signature="IndexError|FRIDAY.py|other")
before = conn.execute("SELECT COUNT(*) FROM patches").fetchone()[0]
say = self_repair.propose(ROW2, asker(None))
check("no reply: quota message, nothing saved", "quota is used up" in say and
      conn.execute("SELECT COUNT(*) FROM patches").fetchone()[0] == before, say)
say = self_repair.propose(ROW2, lambda p: LocalReply("EXPLANATION: Last item.\n```diff\n" + GOOD + "```"))
check("local model answer is flagged", "local model" in say and
      conn.execute("SELECT model FROM patches ORDER BY id DESC").fetchone()[0] == "local", say)
conn.close()

check("FRIDAY.py unchanged by all of this", sha() == START_HASH)
os.chdir(HERE)
shutil.rmtree(WORK, ignore_errors=True)
print(f"\n{'ALL PASS' if not fails else str(len(fails)) + ' FAILED: ' + ', '.join(fails)}")
sys.exit(1 if fails else 0)
