"""Self-repair stage 1, offline: redaction, logging, repeat counts, the plain summary and the crash-loop guard.
Runs in a temp folder (never touches the real friday.db or errors.log), no Gemini, no audio.
From the FRIDAY folder:  py -3.10 -W ignore tests\\test_errors.py"""
import os, re, shutil, sqlite3, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import error_log

WORK = os.path.join(tempfile.gettempdir(), "friday_error_test")
shutil.rmtree(WORK, ignore_errors=True)
os.makedirs(WORK)
os.chdir(WORK)
fails = []
def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        fails.append(name)

# 1. redaction: a fake key in the environment, a Google key shape, an OAuth token, an email, a long secret
os.environ["FAKE_TEST_API_KEY"] = "sk-test-1234567890"
raw = ("key sk-test-1234567890 and AIzaSyA1234567890abcdefghijklmnopqrstu and ya29.a0AfH6SMBfaketoken "
       "and 1//0gFAKErefreshTOKENabcdefghij and rahul.k@gmail.com and abcdefghijklmnopqrstuvwxyz0123456789ABCD")
red = error_log.redact(raw)
for secret in ("sk-test-1234567890", "AIzaSyA", "ya29.", "1//0gFAKE", "rahul.k@gmail.com", "abcdefghijklmnopqrstuvwxyz0123456789"):
    check(f"redacts {secret[:12]}...", secret not in red, red)

# 2. record_error writes errors.log and the table; the same error twice counts as 2
def crash():
    items = ["first", "second"]
    return items[2]
for _ in range(2):
    try:
        crash()
    except Exception as e:
        row = error_log.record_error(e, command="test crash with rahul.k@gmail.com")
check("errors.log written", os.path.exists("errors.log") and "IndexError" in open("errors.log", encoding="utf-8").read())
n = sqlite3.connect("friday.db").execute("SELECT COUNT(*) FROM errors").fetchone()[0]
check("2 rows in the errors table", n == 2, n)
check("command was redacted", "[email]" in row["command"] and "gmail" not in row["command"], row["command"])
check("innermost frame found", row["function"] == "crash" and row["file"] == "test_errors.py", f"{row['file']} {row['function']}")
last = error_log.last_error()
check("repeat count is 2", last and last["count"] == 2, last and last["count"])
summary = error_log.error_summary(last)
print("      summary:", summary)
check("summary is plain English", "IndexError" in summary and "past the end of a list" in summary and "2 times" in summary)

# 3. the crash-loop guard from FRIDAY.py: the same error 3 times in a minute outside a command stops FRIDAY
src = open(os.path.join(HERE, "..", "FRIDAY.py"), encoding="utf-8").read()
start = src.index("ERROR_TIMES = {}")
ns = {"error_log": error_log, "time": time, "re": re, "speak": lambda t, log_it=True: print("      FRIDAY:", t)}
exec(src[start:src.index("def test_crash(", start)], ns)
stopped = None
for i in range(3):
    try:
        crash()
    except Exception as e:
        try:
            ns["handle_error"](e, "")
        except SystemExit as s:
            stopped = (i + 1, str(s))
check("guard stops on the 3rd repeat", stopped and stopped[0] == 3, stopped)
try:
    crash()
except Exception as e:
    ns["handle_error"](e, "test crash")          # inside a command: never stops FRIDAY
check("errors during a command never stop FRIDAY", True)

os.chdir(tempfile.gettempdir())
shutil.rmtree(WORK, ignore_errors=True)
print(f"\n{'all passed' if not fails else str(len(fails)) + ' failed: ' + ', '.join(fails)}")
