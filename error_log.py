"""FRIDAY's error log (self-repair, stage 1): record crashes with secrets removed, and explain them in plain words.
Never opens .env, token.json, token_second.json or client_secret.json. Writes errors.log and an `errors` table
next to friday.db (relative paths, like the rest of FRIDAY, so the offline tests write to their own temp folder)."""
import datetime
import os
import re
import sqlite3
import traceback

DB = "friday.db"
LOG = "errors.log"
OUR_FILES = ("FRIDAY.py", "dashboard.py", "google_services.py", "error_log.py")

FEATURES = {   # function name -> the feature you'd recognise; anything else shows its function name
    "take_note": "Take Note", "save_note": "Take Note", "voice_note_from_dashboard": "Voice notes",
    "set_reminder_by_voice": "Reminders", "add_reminder": "Reminders", "add_reminder_at": "Reminders",
    "check_reminders": "Reminders", "list_reminders": "Reminders", "cancel_reminders": "Reminders",
    "save_tasks_from_text": "Adding tasks", "insert_tasks": "Adding tasks", "add_todo": "To-do list",
    "list_todos": "To-do list", "complete_todo": "To-do list", "tell_task_plan": "My tasks",
    "check_task_nudges": "Task nudges", "focus_now": "Focus", "check_focus": "Focus check-ins",
    "finish_task_by_voice": "Finishing tasks", "write_email_by_voices": "Writing email", "refine_email": "Writing email",
    "send_last_email": "Sending email", "check_email": "Checking email", "build_mail_briefing": "Email briefing",
    "yesterday_mail_briefing": "Email briefing", "briefing": "Morning briefing", "tell_calender": "Calendar",
    "add_event_by_voice": "Calendar", "tell_holidays": "Holidays", "summarize_whatsapp": "WhatsApp summary",
    "log_expense_by_voice": "Expenses", "tell_spending": "Expenses", "undo_last_expense": "Expenses",
    "journal_command": "Journal", "open_site": "Opening websites", "navigate": "Navigation",
    "get_weather": "Weather", "ask_friday": "Questions", "ask_gemini": "Gemini", "ask_local": "Local AI",
    "wait_for_wake_word": "Wake word", "listen": "Listening", "speak": "Speaking", "test_crash": "Test crash",
}

MEANINGS = {   # one plain sentence per common error type
    "IndexError": "It means the code asked for an item past the end of a list.",
    "KeyError": "It means the code looked something up that wasn't there.",
    "TypeError": "It means two kinds of value were mixed up, like adding text to a number.",
    "ValueError": "It means a value had the right type but made no sense, like turning 'abc' into a number.",
    "AttributeError": "It means the code used something that doesn't exist on that object, often a None.",
    "NameError": "It means the code used a name that was never defined, often a typo.",
    "ZeroDivisionError": "It means the code divided by zero.",
    "FileNotFoundError": "It means a file the code needed wasn't there.",
    "JSONDecodeError": "It means a reply that should have been JSON wasn't, usually a confused AI answer.",
    "OperationalError": "It means the database refused a command, often a missing table or column, or a locked file.",
    "ConnectionError": "It means the internet or a local service couldn't be reached.",
    "TimeoutError": "It means something took too long to answer.",
    "OSError": "It means Windows refused something: a file, the microphone or the speakers.",
}


def redact(text):
    """Removes secrets before anything is written or sent: values of KEY/TOKEN/SECRET/PASSWORD environment
    variables (.env is already loaded into the environment, so .env itself is never opened), Google API keys,
    OAuth tokens, email addresses, and any other long key-like string."""
    text = str(text)
    for name, value in os.environ.items():
        if value and len(value) >= 6 and re.search(r"KEY|TOKEN|SECRET|PASSWORD", name, re.I):
            text = text.replace(value, f"[{name}]")
    text = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[api key]", text)
    text = re.sub(r"ya29\.[0-9A-Za-z_\-.]+", "[token]", text)
    text = re.sub(r"1//[0-9A-Za-z_\-]{20,}", "[token]", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[email]", text)
    text = re.sub(r"\b[A-Za-z0-9_\-]{32,}\b", "[secret]", text)
    return text


def _table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS errors(
        id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, command TEXT, place TEXT, feature TEXT, file TEXT,
        line INTEGER, function TEXT, kind TEXT, message TEXT, traceback TEXT, signature TEXT)""")


def record_error(exc, command="", where="main loop"):
    """Writes one redacted error to errors.log and the errors table. Returns the row as a dict."""
    frames = traceback.extract_tb(exc.__traceback__)
    ours = [f for f in frames if os.path.basename(f.filename) in OUR_FILES]
    frame = ours[-1] if ours else (frames[-1] if frames else None)   # the innermost line of OUR code
    func = frame.name if frame else "?"
    row = {
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "command": redact(command)[:200],
        "place": where,
        "feature": FEATURES.get(func, "main loop" if func == "<module>" else func),
        "file": os.path.basename(frame.filename) if frame else "?",
        "line": frame.lineno if frame else 0,
        "function": func,
        "kind": type(exc).__name__,
        "message": redact(exc)[:300],
        "traceback": redact("".join(traceback.format_exception(type(exc), exc, exc.__traceback__))),
    }
    row["signature"] = f"{row['kind']}|{row['file']}|{row['line']}"   # same type at the same line = a repeat
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"=== {row['time']} | {row['kind']} in {row['feature']} | {row['file']}:{row['line']} "
                    f"in {row['function']} | {row['place']} | heard: {row['command']!r}\n{row['traceback']}\n")
    except OSError as e:
        print(f"Could not write errors.log: {e}")
    try:
        conn = sqlite3.connect(DB, timeout=3)
        _table(conn)
        conn.execute("INSERT INTO errors (time, command, place, feature, file, line, function, kind, message, "
                     "traceback, signature) VALUES (:time, :command, :place, :feature, :file, :line, :function, "
                     ":kind, :message, :traceback, :signature)", row)
        conn.commit()
        conn.close()
    except sqlite3.Error as e:
        print(f"Could not save the error to friday.db: {e}")
    print(f"[error logged] {row['kind']} in {row['feature']} ({row['file']}:{row['line']}): {row['message']}")
    return row


def last_error():
    """The newest error as a dict, with "count" = how many times that same error has happened. None if none."""
    try:
        conn = sqlite3.connect(DB, timeout=3)
        _table(conn)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM errors ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            conn.close()
            return None
        row = dict(row)
        row["count"] = conn.execute("SELECT COUNT(*) FROM errors WHERE signature=?", (row["signature"],)).fetchone()[0]
        conn.close()
        return row
    except sqlite3.Error:
        return None


def error_summary(row):
    """Plain-English summary built from the error type. No AI."""
    when = row["time"][11:16]
    article = "an" if row["kind"][:1].upper() in "AEIOU" else "a"
    s = f"The last error was {article} {row['kind']} in {row['feature']}, {row['file']} line {row['line']}"
    if row.get("command"):
        s += f", when you said '{row['command'][:60]}'"
    s += f", at {when}. " + MEANINGS.get(row["kind"], "Something in the code didn't work as expected.")
    if row.get("count", 1) > 1:
        s += f" It has happened {row['count']} times."
    return s
