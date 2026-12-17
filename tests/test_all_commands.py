"""Runs FRIDAY's real main loop over a list of typed commands, offline.
Mic, speakers, wake word, Gemini, Google, browser, stocks and weather are all faked; the database is a
blank throwaway copy. Prints PASS/FAIL per command. Never touches .env, tokens or the real friday.db.
Run from the FRIDAY folder:  py -3.10 -W ignore tests\\test_all_commands.py   (add -v to see every reply)"""
import datetime, json, os, shutil, sqlite3, sys, tempfile, types as pytypes

args = [a for a in sys.argv[1:] if a not in ("-v", "--smoke")]
SMOKE = "--smoke" in sys.argv   # self-repair stage 3: print a machine-readable result line for the smoke test
FRIDAY_PY = os.path.abspath(args[0]) if args else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "FRIDAY.py")
WORK = args[1] if len(args) > 1 else os.path.join(tempfile.gettempdir(), "friday_command_test")
if os.path.exists(WORK):
    shutil.rmtree(WORK)
os.makedirs(WORK); os.chdir(WORK)
os.environ.update(GEMINI_API_KEY="test", OPENWEATHER_API_KEY="test")

# ---------- fake modules for hardware and outside services ----------
def fake(name, **attrs):
    m = pytypes.ModuleType(name); m.__dict__.update(attrs); sys.modules[name] = m; return m
class Anything:                                  # absorbs any attribute or call
    def __init__(self, *a, **k): pass
    def __getattr__(self, n): return Anything()
    def __call__(self, *a, **k): return Anything()
class FakeHist:
    def __getitem__(self, k): return self
    def tolist(self): return [100.0, 90.0, 120.0, 110.0]
class FakeTicker:
    def __init__(self, n): pass
    def history(self, period=None): return FakeHist()
fake("yfinance", Ticker=FakeTicker)
fake("playsound", playsound=lambda *a, **k: None)
fake("piper", PiperVoice=Anything())
fake("pyaudio", PyAudio=Anything, paInt16=8)
fake("openwakeword", utils=Anything()); fake("openwakeword.model", Model=Anything)
fake("speech_recognition", Recognizer=Anything, Microphone=Anything, AudioData=Anything,
     UnknownValueError=Exception, RequestError=Exception, WaitTimeoutError=Exception)
fake("pyttsx3", init=lambda *a, **k: Anything())
fake("dotenv", load_dotenv=lambda *a, **k: None)          # never loads the real .env
fake("dashboard", set_status=lambda *a: None, start=lambda *a: None, log=lambda *a: None,
     take_input=lambda: None, task_handler=None, monthly_budget=0)
GS_CALLS = []
def gs_call(name, ret):
    def f(*a, **k): GS_CALLS.append(name); return ret
    return f
fake("google_services", get_creds=gs_call("get_creds", object()), second_connected=lambda: False,
     unread=gs_call("unread", (2, [("Prof Rao <rao@uni.edu>", "Lab moved")])),
     mail_between=gs_call("mail_between", [("Prof Rao <rao@uni.edu>", "Lab moved", "room 204")]),
     upcoming_events=gs_call("upcoming_events", []), holidays=gs_call("holidays", []),
     add_event=gs_call("add_event", True), send=gs_call("SEND", True), draft=gs_call("draft", True),
     find_address=gs_call("find_address", []))

sys.path.insert(0, os.path.dirname(FRIDAY_PY))   # so FRIDAY's own modules (error_log) import from the temp folder
src = open(FRIDAY_PY, encoding="utf-8").read()
split = src.index("dashboard.task_handler=save_tasks_from_text")
ns = {"__name__": "friday_test", "__file__": os.path.join(WORK, "FRIDAY.py")}
exec(compile(src[:split], "FRIDAY.py", "exec"), ns)       # all definitions, no main loop

# ---------- fakes inside FRIDAY ----------
SPOKEN, ASKS, BROWSER = [], [], []
CASE = {"answers": [], "gemini": None}
class Reply:
    def __init__(self, t): self.text = t; self.function_calls = None
ns["speak"] = lambda text, log_it=True: SPOKEN.append(str(text))
def fake_ask(prompt, *a, **k):
    ASKS.append(prompt)
    return CASE["answers"].pop(0) if CASE["answers"] else ""
ns["ask"] = fake_ask
ns["listen"] = lambda *a, **k: ""
def fake_gemini(contents, config=None, retries=3):
    g = CASE["gemini"]
    return Reply(g[9:] if g and g.startswith("NOSEARCH:") else g) if g else None
ns["ask_gemini"] = fake_gemini
# research's web-search call: "NOSEARCH:" = Google Search refused (429), so the plain request answers instead
ns["ask_with_search"] = lambda prompt: None if not CASE["gemini"] or CASE["gemini"].startswith("NOSEARCH:") else Reply(CASE["gemini"])
ns["webbrowser"] = pytypes.SimpleNamespace(open=lambda url, *a, **k: BROWSER.append(url) or True)
class FakeResp:
    def json(self): return {"cod": 200, "name": "Hyderabad", "main": {"temp": 24, "feels_like": 25, "humidity": 40},
                            "weather": [{"description": "clear sky"}]}
ns["requests"] = pytypes.SimpleNamespace(get=lambda *a, **k: FakeResp(), post=lambda *a, **k: FakeResp())
ns["subprocess"] = pytypes.SimpleNamespace(run=lambda *a, **k: None)
home = os.path.join(WORK, "home") + "/"; os.makedirs(home)
ns["FRIDAY_HOME"] = home; ns["EMAIL_DIR"] = os.path.join(home, "emails"); ns["WHATSAPP_DIR"] = os.path.join(WORK, "whatsapp")
ns["check_reminders"] = lambda: None
LAUNCHED = []   # installed apps: a fixed list, and launching only records the AppID (never starts anything)
ns["start_apps"] = lambda: [(n, "id:" + n) for n in ("Spotify", "WhatsApp", "Visual Studio Code", "Notepad", "Notepad++",
                            "File Explorer", "Zoom Workplace", "Uninstall Zoom Workplace", "Word 2016", "WordPad")]
ns["launch_app"] = lambda app_id: LAUNCHED.append(app_id)
# find files: a fake home with a few files (older first); opening/showing only records the path
_fh = os.path.join(WORK, "filehome")
for _i, _rel in enumerate(["Documents/Hostel fees.pdf", "Downloads/DBMS_Report_final.pdf", "Documents/dbms notes.docx",
                           "Desktop/setup.exe", "Downloads/.env", "Documents/OS Assignment/q1.txt"]):
    _p = os.path.join(_fh, *_rel.split("/")); os.makedirs(os.path.dirname(_p), exist_ok=True)
    open(_p, "w").close(); os.utime(_p, (1.7e9 + _i * 86400, 1.7e9 + _i * 86400))
ns["file_roots"] = lambda: [os.path.join(_fh, d) for d in ("Desktop", "Documents", "Downloads")]
ns["grab_screen"] = lambda *a, **k: b"\x89PNG fake"   # never takes a real screenshot
WINDOWS = []    # move windows: fake open windows, actions only recorded (nothing on screen moves)
ns["list_windows"] = lambda: [(1, "FRIDAY.py - FRIDAY - Visual Studio Code", "code"), (2, "YouTube - Google Chrome", "chrome"),
                              (3, "Untitled - Notepad", "notepad"), (4, "WhatsApp", "applicationframehost")]
ns["active_window"] = lambda: 99
ns["window_do"] = lambda hwnd, action: WINDOWS.append((hwnd, action))
ns["minimize_all"] = lambda restore=False: WINDOWS.append(("all", "restore" if restore else "min"))
OPENED = []
ns["open_path"] = lambda p: OPENED.append(("open", os.path.basename(p)))
ns["show_in_folder"] = lambda p: OPENED.append(("show", os.path.basename(p)))
ns["init_db"]()
# self-repair can never write the real code from here: point it at a throwaway copy, whatever a case answers
_code_copy = os.path.join(WORK, "code_copy"); os.makedirs(_code_copy)
for _f in ("FRIDAY.py", "dashboard.py"):
    if os.path.exists(os.path.join(os.path.dirname(FRIDAY_PY), _f)):
        shutil.copy(os.path.join(os.path.dirname(FRIDAY_PY), _f), _code_copy)
ns["self_repair"].CODE_DIR = _code_copy

# ---------- trace which FRIDAY functions the main loop calls directly ----------
INFRA = {"ask", "speak", "listen", "wait_for_wake_word", "check_reminders", "remember_turn"}
CALLS, DEPTH = [], [0]
def trace(name, fn):
    def wrapper(*a, **k):
        DEPTH[0] += 1
        try:
            r = fn(*a, **k)
        finally:
            DEPTH[0] -= 1
        if DEPTH[0] == 0 and name not in INFRA and not (name == "finish_task_by_voice" and not r):
            CALLS.append(name)
        return r
    return wrapper
for name, obj in list(ns.items()):
    if callable(obj) and getattr(obj, "__globals__", None) is ns and not isinstance(obj, type):
        ns[name] = trace(name, obj)

TASKS_JSON = json.dumps([{"title": "Submit OS assignment", "due": "2026-12-04T23:59", "priority": "high"}])
# (typed command, answers to FRIDAY's questions, Gemini reply or None, expected handler or "say:<text>")
# a fake AI reply for "fix it": the smallest fix to test_crash, built from today's FRIDAY.py
_crash = src[src.index("def test_crash():"):].split("\n")[:4]
FIX_REPLY = ("EXPLANATION: Reads the last item instead of a third one that doesn't exist.\n```diff\n--- a/FRIDAY.py\n"
             "+++ b/FRIDAY.py\n@@ @@\n" + "".join(" " + l + "\n" for l in _crash[:3]) + "-" + _crash[3] +
             "\n+    return items[-1]\n```")
COFFEE = ("SPOKEN: Coffee is a drink made from roasted coffee beans. It started in Ethiopia and spread through Yemen.\n"
          "DETAILS:\nOrigins:\n- Ethiopia, around the 9th century\nToday:\n- About 2 billion cups a day")
TRIMMER = ("SPOKEN: Look for battery life, blade material and length settings. Budget ones cost Rs 800 to 1500. "
           "Buy on Amazon or Flipkart.\nDETAILS:\nWhat to look for:\n- Battery life of 60 minutes or more\nPrices:\n- Budget: Rs 800-1500")
CASES = [
    ("remind me to call mom at 5 pm", [], None, "set_reminder_by_voice"),
    ("remind me to do laundry in 10 minutes", [], None, "set_reminder_by_voice"),
    ("set a reminder for 6 pm to submit the form", [], None, "set_reminder_by_voice"),
    ("add a reminder", ["5 pm", "pay rent"], None, "set_reminder_by_voice"),
    ("remind me in half an hour about the meeting", [], None, "set_reminder_by_voice"),
    ("remind me tomorrow at 9 am to go to the gym", [], None, "set_reminder_by_voice"),
    ("remind me to send the email at 5:30 pm", [], None, "set_reminder_by_voice"),
    ("set a timer for 10 minutes", [], None, "set_reminder_by_voice"),
    ("set a timer", ["5 minutes"], None, "set_reminder_by_voice"),
    ("remind me to finish my journal at 8 pm", [], None, "set_reminder_by_voice"),
    ("remind me to take a note at 7 pm", [], None, "set_reminder_by_voice"),
    ("remind me at 6", ["drink water"], None, "set_reminder_by_voice"),
    ("list reminders", [], None, "list_reminders"),
    ("what are my reminders", [], None, "list_reminders"),
    ("cancel my reminders", [], None, "cancel_reminders"),
    ("add a task", ["submit os assignment by friday"], TASKS_JSON, "save_tasks_from_text"),
    ("organize my day", ["submit os assignment by friday"], TASKS_JSON, "save_tasks_from_text"),
    ("my tasks", [], None, "tell_task_plan"),
    ("what should i do now", [], None, "focus_now"),
    ("i finished it", [], None, "finish_task_by_voice"),
    ("add to my to-do list", ["buy milk"], None, "add_todo"),
    ("my to-do list", [], None, "list_todos"),
    ("mark to-do as done", ["1"], None, "complete_todo"),
    ("complete everything", ["no"], None, "say:Cancelled"),
    ("take a note the wifi password is in the drawer", [], json.dumps({"note": "Wifi password is in the drawer.", "tasks": []}), "take_note"),
    ("take a note submit the os assignment by friday", ["yes"], json.dumps({"note": "Submit OS assignment by Friday.",
        "tasks": [{"title": "Submit OS assignment", "due": "2026-12-04T23:59", "priority": "high", "tier": 3}]}), "say:Added 1"),
    ("note this down call the hostel office", ["no, don't add it"], json.dumps({"note": "Call the hostel office.",
        "tasks": [{"title": "Call hostel office", "priority": "medium", "tier": 1}]}), "say:in Incoming"),
    ("journal", [], None, "journal_command"),
    ("journal task buy printer ink", [], None, "journal_command"),
    ("summarize my whatsapp", [], None, "summarize_whatsapp"),
    ("summarize yesterday's email", [], json.dumps({"spoken": "Prof Rao says the lab moved.", "sections": [
        {"source": "Gmail", "points": ["Prof Rao: lab moved to room 204"]}], "tasks": []}), "say:Prof Rao says the lab moved"),
    ("brief me on my email", [], None, "say:Prof Rao says the lab moved"),
    ("check my email", [], None, "check_email"),
    ("write an email", ["email professor rao asking for an extension"], json.dumps({"to": "Prof Rao", "subject": "Extension", "body": "Dear Prof Rao, could I have two more days?"}), "write_email_by_voices"),
    ("make the email shorter", [], json.dumps({"to": "Prof Rao", "subject": "Extension", "body": "Two more days, please?"}), "refine_email"),
    ("read my last email", [], None, "read_last_email"),
    ("save it as a gmail draft", [], None, "send_last_email"),
    ("send it to rahul", ["no"], None, "send_last_email"),
    ("what's on my calendar", [], None, "tell_calender"),
    ("add a dentist appointment to my calendar tomorrow at 5 pm", ["no"], json.dumps({"title": "Dentist", "start": "2026-12-02T17:00", "end": "2026-12-02T18:00"}), "add_event_by_voice"),
    ("any holidays coming up", [], None, "tell_holidays"),
    ("i spent 200 on lunch", [], None, "log_expense_by_voice"),
    ("how much did i spend this week", [], None, "tell_spending"),
    ("my spending", [], None, "tell_spending"),
    ("undo last expense", [], None, "undo_last_expense"),
    ("delete my last expense", [], None, "undo_last_expense"),
    ("paid 150 for an uber", [], None, "log_expense_by_voice"),
    ("plan my day", [], None, "briefing"),
    ("stop the timer", [], None, "cancel_reminders"),
    ("good morning", [], None, "briefing"),
    ("brief me", [], None, "briefing"),
    ("navigate to charminar", [], None, "navigate"),
    ("hello", [], None, "say:I am FRIDAY"),
    ("what time is it", [], None, "say:It's"),
    ("what's the date today", [], None, "say:Today is"),
    ("open youtube", [], None, "say:Opening youtube"),
    ("open music", [], None, "say:Opening music"),
    ("open google", [], None, "say:Opening google"),
    ("can you open the github website", [], None, "say:Opening github"),
    ("open my email", [], None, "say:Opening email"),
    ("open stackoverflow.com", [], None, "say:Opening stackoverflow.com"),
    ("open the dbms syllabus", [], None, "say:Opening dbms syllabus"),
    ("open flipkart", [], None, "say:Opening flipkart"),
    ("open hacker rank", [], None, "say:Opening hacker rank"),
    ("open", ["linkedin"], None, "say:Opening linkedin"),
    ("open spotify", [], None, "say:Opening Spotify"),
    ("open vs code", [], None, "say:Opening Visual Studio Code"),
    ("open whatsapp", [], None, "say:Opening WhatsApp"),               # installed app wins over web.whatsapp.com
    ("open the whatsapp website", [], None, "say:Opening whatsapp"),   # ...unless you say website
    ("open note pad", [], None, "say:Opening Notepad."),               # not Notepad++
    ("open file explorer", [], None, "say:Opening File Explorer"),
    ("open zoom", [], None, "say:Opening Zoom Workplace"),             # not the uninstaller
    ("open word", [], None, "say:Opening Word 2016"),
    ("teach a routine called deep work", ["open vs code done", "then open youtube", "apply the fix", "done", "yes"], None,
     "say:Saved. Say deep work to run it"),                          # "apply the fix" is refused as a step
    ("deep work", [], None, "say:Opening youtube"),                   # the second step ran too
    ("start the deep work routine", [], None, "say:Opening Visual Studio Code"),
    ("my routines", [], None, "say:deep work: open vs code, then open youtube."),
    ("teach a routine called deep work", ["no"], None, "say:I kept the old one"),
    ("create a study routine", ["done"], None, "say:Tell me the steps for study"),
    ("delete the deep work routine", ["yes"], None, "say:Deleted deep work"),
    ("deep work", [], None, "say:I don't have a command"),
    ("what's on my screen", [], "A code editor.", "say:when you ask me out loud at the PC"),   # typed: never looks
    ("explain the error on my screen", [], None, "say:when you ask me out loud at the PC"),
    ("ptt:what's on my screen", [], "A code editor with FRIDAY.py open.", "say:A code editor with FRIDAY.py open"),   # spoken
    ("find the screenshot photo", [], None, "find_files_by_voice"),                       # "screenshot" isn't "screen"
    ("teach a routine called check", ["read my screen", "done"], None, "say:That one can't go in a routine"),
    ("research about coffee", [], COFFEE, "say:Coffee is a drink made from roasted coffee beans"),
    ("research about coffee", [], None, "say:Coffee is a drink made from roasted coffee beans"),   # saved today: no request
    ("tell me what to look for while buying trimmers", [], TRIMMER, "say:Look for battery life"),
    ("research", ["the history of cricket"], "SPOKEN: Cricket began in England.\nDETAILS:\n- 16th century", "say:Cricket began in England"),
    ("can you do some research on quantum dots", [], None, "say:I couldn't research that right now"),   # no Gemini, no local
    ("which laptop should i buy", [], "SPOKEN: Get 16 GB of RAM.\nDETAILS:\n- RAM", "say:Get 16 GB of RAM"),
    ("add a task research paper due friday", ["research paper due friday"], TASKS_JSON, "save_tasks_from_text"),
    ("suggest me a good trimmer under 2k", [], "SPOKEN: My pick is the Philips BT3241 at about Rs 1,600.\nDETAILS:\n- Philips BT3241",
     "say:My pick is the Philips BT3241"),
    ("suggest me a good trimmer under 2k", [], None, "say:My pick is the Philips BT3241"),          # saved: no request
    ("best earbuds around 3000 rupees", [], "NOSEARCH:SPOKEN: Try the boAt Airdopes.\nDETAILS:\n- boAt",
     "say:Web search wasn't available"),                                                          # plain Gemini fallback
    ("i paid 120 for lunch", [], None, "log_expense_by_voice"),                                     # not a budget   # "research" mid-sentence: a task
    ("maximize chrome", [], None, "say:Maximized chrome."),
    ("minimize vs code", [], None, "say:Minimized vs code."),
    ("snap notepad to the left", [], None, "say:notepad on the left."),
    ("put chrome on the left and vs code on the right", [], None, "say:chrome on the left and vs code on the right."),
    ("notepad and chrome side by side", [], None, "say:notepad on the left and chrome on the right."),
    ("switch to whatsapp", [], None, "say:Switched to whatsapp."),        # Store app: matched by title
    ("move this to the other screen", [], None, "say:Moved that window to the other screen."),
    ("maximize it", [], None, "say:Maximized that window."),
    ("maximize spotify", [], None, "say:I can't see a spotify window open."),
    ("close notepad", [], None, "say:Closed notepad."),
    ("minimize everything", [], None, "say:Done."),
    ("restore all my windows", [], None, "say:Brought them back."),
    ("focus", [], None, "focus_now"),                                    # still the task focus, not a window
    ("find my dbms report pdf", [], None, "say:DBMS_Report_final.pdf"),
    ("open it", [], None, "say:Opening DBMS_Report_final.pdf"),
    ("find my dbms files", [], None, "say:I found 2"),
    ("show the second in the folder", [], None, "say:Showing DBMS_Report_final.pdf in its folder"),   # newest first
    ("where is my setup file", [], None, "say:setup.exe"),
    ("open the first one", [], None, "say:is a program or script, so I won't run it"),
    ("find my env file", [], None, "say:I couldn't find any file matching env"),          # secrets never listed
    ("find my os pdf", [], None, "say:I couldn't find any file matching os"),              # not "hostel"
    ("find the os assignment folder", [], None, "say:OS Assignment"),
    ("find a file", ["hostel fees"], None, "say:Hostel fees.pdf"),
    ("open a file", ["notes.txt"], None, "read_file"),
    ("i already did that", [], None, "say:I don't have a command"),
    ("check a stock", ["aapl", "no"], None, "say:Best profit"),
    ("what's the weather", ["hyderabad"], None, "get_weather"),
    ("i have a question", ["what is a deadlock"], "A deadlock is when two processes wait on each other.", "ask_friday"),
    ("remember something", ["blue", "my favourite colour"], None, "remember"),
    ("search my notes for the wifi password", [], None, "say:you noted: Wifi password is in the drawer"),
    ("what did i note about the os assignment", [], None, "say:I found 1 match for the os assignment"),   # not "hostel"
    ("search my journal for printer ink", [], None, "say:your journal has a task: buy printer ink"),
    ("do i have notes on my favourite colour", [], None, "say:You told me my favourite colour is blue"),
    ("find my notes about zebra crossings", [], None, "say:I couldn't find anything about zebra crossings"),
    ("search my notes", ["", ], None, "say:I didn't catch what to look for"),
    ("recall something", ["my favourite colour"], None, "recall"),
    ("add project", ["friday", "voice assistant", "december"], None, "add_project"),
    ("create a new project", ["portfolio", "website", "january"], None, "add_project"),
    ("my projects", [], None, "list_projects"),
    ("update project", ["1", "paused"], None, "update_project_status"),
    ("create file", ["notes.txt", "hello"], None, "create_file"),
    ("write to a file", ["notes.txt", "more"], None, "write_file"),
    ("read a file", ["notes.txt"], None, "read_file"),
    ("delete file", ["notes.txt", "no"], None, "say:Cancelled"),
    ("test crash", [], None, "say:That one failed, I've logged it"),
    ("what broke", [], None, "say:IndexError in Test crash"),
    ("explain the error", [], "The code asked for the third item of a two-item list in test_crash.", "say:third item"),
    ("fix it", [], FIX_REPLY, "say:I have a fix for test_crash in FRIDAY.py"),
    ("apply the fix", [], None, "say:Okay, not applied"),          # the mic hears nothing, so no yes
    ("undo the last fix", [], None, "say:There's no applied fix to undo"),
    ("add a bill rent 8000 on the 5th", [], None, "say:Added rent, 8000 rupees every month on day 5"),
    ("new subscription netflix 199 on 12", [], None, "say:Added netflix, 199 rupees every month on day 12"),
    ("add a bill", ["wifi", "799", "the 20th"], None, "say:Added wifi, 799 rupees every month on day 20"),
    ("my bills", [], None, "say:You have 3 bills, 8998 rupees a month"),
    ("remove the netflix bill", [], None, "say:Removed the Netflix bill"),
    ("i got paid 5000 from my internship", [], None, "say:Logged 5000 rupees income from internship"),
    ("received 2000 from dad", [], None, "say:Logged 2000 rupees income from dad"),
    ("undo the last income", [], None, "say:Removed 2000 rupees income from dad"),
    ("undo the last income", [], None, "say:Removed 5000 rupees income from internship"),
    ("undo the last income", [], None, "say:There's no income to undo"),
    ("i paid the rent bill", [], None, "say:and logged 8000 rupees under Bills"),
    ("paid wifi 750", [], None, "say:and logged 750 rupees under Bills"),
    ("i paid the rent bill", ["no"], None, "say:Okay, nothing logged"),
    ("i paid 120 for lunch", [], None, "log_expense_by_voice"),
    ("blah blah gibberish", [], None, "say:I don't have a command"),
    ("exit", [], None, "say:GOODBYE"),
]

RESULTS, STATE = [], {"i": -1}
class Done(Exception): pass
def finish_case():
    i = STATE["i"]
    if i < 0:
        return
    cmd, _, _, want = CASES[i]
    got = list(CALLS)
    ok = any(want[4:] in s for s in SPOKEN) if want.startswith("say:") else want in got
    if "handle_error" in got and cmd != "test crash":   # the main loop now catches crashes: don't let one pass silently
        ok = False
        want += " (but it CRASHED: see errors.log in the test folder)"
    RESULTS.append((ok, cmd, want, got, list(SPOKEN), list(ASKS)))
def next_command():
    if ns["TYPED_QUEUE"]:            # a routine's steps run inside the same case, like the real wait_for_wake_word
        return ns["TYPED_QUEUE"].pop(0)
    finish_case()
    STATE["i"] += 1
    if STATE["i"] >= len(CASES):
        raise Done
    cmd, answers, gem, _ = CASES[STATE["i"]]
    CASE.update(answers=list(answers), gemini=gem)
    for lst in (CALLS, SPOKEN, ASKS):
        lst.clear()
    return ns["Spoken"](cmd[4:]) if cmd.startswith("ptt:") else cmd   # "ptt:" = heard through push-to-talk
ns["wait_for_wake_word"] = next_command

loop = src[src.index("while True:", split):]
try:
    exec(compile(loop, "FRIDAY.py-main-loop", "exec"), ns)
    finish_case()                                  # "exit" breaks the loop
except Done:
    pass
except Exception as e:
    import traceback; traceback.print_exc()
    finish_case()

if SMOKE:
    print("SMOKE " + json.dumps([[cmd, ok] for ok, cmd, *_ in RESULTS]))
fails = 0
for ok, cmd, want, got, spoken, asks in RESULTS:
    fails += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {cmd!r:62} -> {', '.join(got) or '-'}")
    if not ok or "-v" in sys.argv:
        print(f"        wanted {want}; asked {asks}; said {[s[:70] for s in spoken]}")
print(f"\n{len(RESULTS) - fails}/{len(CASES)} passed, {fails} failed"
      + ("" if len(RESULTS) == len(CASES) else f" (loop stopped after {len(RESULTS)})"))

c = sqlite3.connect("friday.db")
print("\nreminders saved:")
for text, due in c.execute("SELECT text, due FROM reminders ORDER BY id"):
    print(f"  {due}  {text}")
print("tasks:", c.execute("SELECT title, done FROM tasks").fetchall())
print("expenses:", c.execute("SELECT amount, category FROM expenses").fetchall())
print("research saved:", [(t, json.loads(d)["mode"]) for t, d in c.execute("SELECT title, data FROM briefs WHERE kind='research'")])
c.close()
print("SEND called:", "SEND" in GS_CALLS, "| browser opened:", BROWSER, "| apps launched:", LAUNCHED, "| files:", OPENED, "| windows:", WINDOWS)
print("FRIDAY.py unchanged by 'fix it':", open(FRIDAY_PY, encoding="utf-8").read() == src)
