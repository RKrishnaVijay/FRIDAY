import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

import error_log

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")
DB_PATH = BASE / "friday.db"
HOME_CITY = "Hyderabad"
monthly_budget = 0  # FRIDAY sets this: dashboard.monthly_budget = MONTHLY_BUDGET
task_handler = None  # FRIDAY sets this: function(text) -> number of tasks saved, or -1
accept_handler = None  # FRIDAY sets this: function([{"title","due","priority"}]) -> number saved
voice_handler = None   # FRIDAY sets this: function(audio_bytes, mime) -> {"ok","note","saved","titles","file"}
brief_handler = None   # FRIDAY sets this: function() -> today's mail briefing dict (1 Gemini call the first time each day)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024   # voice notes: about 10 minutes of the WAV the page records
logging.getLogger("werkzeug").setLevel(logging.ERROR)

_lock = threading.Lock()
_state = {"status": "idle", "log": []}
_weather = {"t": 0, "data": None}


def set_status(status):
    with _lock:
        _state["status"] = str(status).lower()


def log(who, text):
    with _lock:
        _state["log"].append({"who": who, "text": text, "t": time.strftime("%H:%M:%S")})
        _state["log"] = _state["log"][-30:]


def weather():
    if _weather["data"] and time.time() - _weather["t"] < 600:
        return _weather["data"]
    key = os.getenv("OPENWEATHER_API_KEY")
    if not key:
        return None
    try:
        r = requests.get("http://api.openweathermap.org/data/2.5/weather",
                         params={"q": HOME_CITY, "appid": key, "units": "metric"}, timeout=5).json()
        if r.get("cod") == 200:
            _weather["data"] = {"city": HOME_CITY, "temp": round(r["main"]["temp"]),
                                "feels": round(r["main"]["feels_like"]),
                                "desc": r["weather"][0]["description"],
                                "humidity": r["main"]["humidity"]}
            _weather["t"] = time.time()
    except Exception:
        pass
    return _weather["data"]


_forecast = {"t": 0, "data": None}


def forecast():
    """5-day forecast for HOME_CITY (OpenWeather's free 3-hour /forecast, grouped by day). Cached 3 hours;
    a failure waits 10 minutes before trying again. None if there's no key or no answer yet."""
    if time.time() - _forecast["t"] < (10800 if _forecast["data"] else 600):
        return _forecast["data"]
    _forecast["t"] = time.time()
    key = os.getenv("OPENWEATHER_API_KEY")
    if not key:
        return None
    try:
        r = requests.get("https://api.openweathermap.org/data/2.5/forecast",
                         params={"q": HOME_CITY, "appid": key, "units": "metric"}, timeout=5).json()
        days = {}
        for step in r.get("list", []):
            t = datetime.fromtimestamp(step["dt"])
            d = days.setdefault(t.date().isoformat(), {"temps": [], "noon": None, "first": None})
            d["temps"].append(step["main"]["temp"])
            w = step["weather"][0]
            d["first"] = d["first"] or w
            if 11 <= t.hour <= 14:
                d["noon"] = w          # the midday sky describes the day best
        out = []
        for day, d in sorted(days.items())[:5]:
            w = d["noon"] or d["first"]
            out.append({"date": day, "hi": round(max(d["temps"])), "lo": round(min(d["temps"])),
                        "main": w["main"], "desc": w["description"]})
        if out:
            _forecast["data"] = {"city": HOME_CITY, "days": out}
    except Exception as e:
        print(f"Dashboard forecast error: {e}")
    return _forecast["data"]


def query(sql):
    try:
        conn = sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=2)
        rows = conn.execute(sql).fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def bucket(d, now):
    if d < now:
        return "Overdue"
    days = (d.date() - now.date()).days
    return "Today" if days == 0 else "Tomorrow" if days == 1 else "Next 7 days" if days <= 7 else "Later"


def label(d, now):
    days = (d.date() - now.date()).days
    t = "" if (d.hour, d.minute) == (23, 59) else d.strftime(" %I:%M %p").replace(" 0", " ")
    if days == 0:
        return "today" + t
    return d.strftime("%a %d %b") + t + (" (in %d days)" % days if days > 1 else "")


def tasks():
    now, out = datetime.now(), []
    for tid, title, due, pri, tier in query("SELECT id, title, due, priority, tier FROM tasks WHERE done=0 ORDER BY due IS NULL, due"):
        try:
            d = datetime.fromisoformat(due) if due else None
        except ValueError:
            d = None
        out.append({"id": tid, "title": title, "due": due, "priority": pri or "medium", "tier": tier or 2,
                    "bucket": bucket(d, now) if d else "No deadline",
                    "label": label(d, now) if d else ""})
    return out


def expenses():
    now = datetime.now()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month0 = day0.replace(day=1)

    def total(t):
        r = query("SELECT IFNULL(SUM(amount), 0) FROM expenses WHERE spent_at >= '%s'" % t.isoformat(timespec="seconds"))
        return round(r[0][0], 2) if r else 0

    return {
        "today": total(day0), "week": total(now - timedelta(days=7)), "month": total(month0),
        "budget": monthly_budget,
        "cats": [[c, round(a, 2)] for c, a in query(
            "SELECT category, SUM(amount) FROM expenses WHERE spent_at >= '%s' "
            "GROUP BY category ORDER BY 2 DESC" % month0.isoformat(timespec="seconds"))],
        "recent": [list(r) for r in query("SELECT amount, category, note FROM expenses ORDER BY id DESC LIMIT 8")],
        "income": round((query("SELECT IFNULL(SUM(amount), 0) FROM income WHERE received_at >= '%s'"
                               % month0.isoformat(timespec="seconds")) or [[0]])[0][0], 2),
        "months": money_months(month0),
        "bills": bills(),
    }


def money_months(month0, n=6):
    """Spending and income for the last n months (this one included), oldest first, for the chart."""
    keys = []
    y, m = month0.year, month0.month
    for _ in range(n):
        keys.insert(0, "%04d-%02d" % (y, m))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    spent = dict(query("SELECT substr(spent_at, 1, 7), SUM(amount) FROM expenses WHERE spent_at >= '%s' GROUP BY 1" % keys[0]))
    got = dict(query("SELECT substr(received_at, 1, 7), SUM(amount) FROM income WHERE received_at >= '%s' GROUP BY 1" % keys[0]))
    return [{"m": k, "spent": round(spent.get(k, 0), 2), "income": round(got.get(k, 0), 2)} for k in keys]


def next_due(day, today):
    """Next date a monthly bill on this day is due (31 in a short month = its last day). Same rule as FRIDAY.py."""
    for add in (0, 1):
        y, m = today.year + (today.month + add - 1) // 12, (today.month + add - 1) % 12 + 1
        last = ((datetime(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)).day)
        due = datetime(y, m, min(day, last)).date()
        if due >= today:
            return due
    return due


def bills():
    """Active bills by next due date. Once a payment covers a due date ("I paid the rent bill"), the next one counts."""
    today = datetime.now().date()
    out = []
    rows = query("SELECT name, amount, day, paid_for FROM bills WHERE active=1") or [
        r + (None,) for r in query("SELECT name, amount, day FROM bills WHERE active=1")]   # before the paid_for column
    for name, amount, day, paid_for in rows:
        start = today
        if paid_for:
            start = max(today, datetime.fromisoformat(paid_for).date() + timedelta(days=1))
        due = next_due(day, start)
        this_month = next_due(day, today.replace(day=1))
        out.append({"name": name, "amount": amount, "day": day, "due": due.isoformat(), "in": (due - today).days,
                    "paid": bool(paid_for and paid_for >= this_month.isoformat())})
    return sorted(out, key=lambda b: b["due"])


def journal():
    today = datetime.now().date().isoformat()
    cols = ("id", "kind", "text", "status", "priority")
    rows = query("SELECT id, kind, text, status, priority FROM journal WHERE day = '%s' ORDER BY id" % today)
    carried = query("SELECT id, kind, text, status, priority FROM journal WHERE kind='task' "
                    "AND status='open' AND day < '%s' ORDER BY day, id LIMIT 10" % today)
    return {"today": [dict(zip(cols, r)) for r in rows], "carried": [dict(zip(cols, r)) for r in carried]}


_cal = {"t": 0, "data": {"events": [], "holidays": []}}


def google_cal():
    """Google events and Indian holidays for the next 60 days, cached 10 minutes.
    Empty lists if Google isn't connected, so the Cal tab still shows tasks."""
    if time.time() - _cal["t"] < 600:
        return _cal["data"]
    _cal["t"] = time.time()   # set first, so a failure waits 10 minutes before retrying
    try:
        import google_services as gs
        ev = gs.upcoming_events(60, 50) or []
        hol = gs.holidays(60, 20) or []
        _cal["data"] = {"events": [{"title": t, "start": s, "timed": h} for t, s, h in ev],
                        "holidays": [{"title": n, "date": d.isoformat()} for n, d in hol]}
    except Exception as e:
        print(f"Dashboard calendar error: {e}")
    return _cal["data"]


def briefing():
    """Today's saved mail briefing (made by FRIDAY's morning briefing or the Brief me button), plus WhatsApp chat
    summaries from the last 3 days. Reads the database only: never calls Gmail or Gemini."""
    today = datetime.now().date()
    mail = None
    for day, data in query("SELECT day, data FROM briefs WHERE kind='mail' ORDER BY day DESC, id DESC LIMIT 1"):
        try:
            mail = dict(json.loads(data), day=day, today=(day == today.isoformat()))
        except ValueError:
            pass
    since = (today - timedelta(days=3)).isoformat()
    chats = []
    for day, data in query("SELECT day, data FROM briefs WHERE kind='whatsapp' AND day >= '%s' ORDER BY id DESC LIMIT 4" % since):
        try:
            chats.append(dict(json.loads(data), day=day))
        except ValueError:
            pass
    return {"mail": mail, "whatsapp": chats}


@app.errorhandler(Exception)
def route_error(e):
    """A crash inside any dashboard route (voice note, Brief me, Accept...) is logged like a main-loop error."""
    if isinstance(e, HTTPException):          # 404 and friends are not crashes
        return e
    error_log.record_error(e, command=request.path, where="dashboard")
    return jsonify(ok=False, error="logged"), 500


def errors():
    """Errors grouped by signature (same type at the same line), newest first, with how many times each happened."""
    cols = ("id", "time", "command", "place", "feature", "file", "line", "function", "kind", "message", "traceback",
            "signature", "count")
    rows = query("SELECT e.id, e.time, e.command, e.place, e.feature, e.file, e.line, e.function, e.kind, e.message, "
                 "e.traceback, e.signature, g.n FROM errors e JOIN (SELECT signature, COUNT(*) AS n, MAX(id) AS m "
                 "FROM errors GROUP BY signature) g ON e.id = g.m ORDER BY e.id DESC LIMIT 30")
    return [dict(zip(cols, r)) for r in rows]


def patches():
    """Fix proposals (self-repair stage 2), newest first. Code only, redacted when saved. Read-only."""
    cols = ("id", "time", "signature", "file", "function", "explanation", "diff", "before", "after", "status",
            "reason", "model", "backup")
    return [dict(zip(cols, r[:-1] + (os.path.basename(r[-1] or ""),))) for r in query(
        "SELECT id, time, signature, file, function, explanation, diff, before, after, status, reason, model, backup "
        "FROM patches ORDER BY id DESC LIMIT 20")]


def fixes():
    """Fix history (self-repair stage 3): every apply and undo, newest first."""
    cols = ("time", "action", "file", "function", "backup", "result")
    return [dict(zip(cols, r[:4] + (os.path.basename(r[4] or ""), r[5]))) for r in query(
        "SELECT time, action, file, function, backup, result FROM fixes ORDER BY id DESC LIMIT 10")]


@app.route("/briefing", methods=["POST"])
def make_briefing():
    """The Brief me button: makes today's mail briefing if it isn't saved yet."""
    if brief_handler is None:
        return jsonify(status="error"), 400
    try:
        b = brief_handler()
        return jsonify(status=b.get("status", "error"), new_tasks=b.get("new_tasks", 0))
    except Exception as e:
        print(f"Briefing error: {e}")
        return jsonify(status="error"), 500


@app.route("/state")
def state():
    with _lock:
        return jsonify(_state)


@app.route("/data")
def data():
    return jsonify({
        "weather": weather(),
        "forecast": forecast(),
        "tasks": tasks(),
        "expenses": expenses(),
        "journal": journal(),
        "cal": google_cal(),
        "briefing": briefing(),
        "errors": errors(),
        "patches": patches(),
        "fixes": fixes(),
        "done_tasks": [{"id": i, "title": t, "priority": p or "medium", "tier": r or 2} for i, t, p, r in
                       query("SELECT id, title, priority, tier FROM tasks WHERE done=1 ORDER BY id DESC LIMIT 20")],
        "incoming": [{"id": i, "source": s, "title": t, "due": d, "priority": p, "detail": x, "tier": r or 2}
                     for i, s, t, d, p, x, r in
                     query("SELECT id, source, title, due, priority, detail, tier FROM suggestions "
                           "WHERE status='pending' ORDER BY id DESC LIMIT 10")],
        "reminders": [{"text": t, "due": d} for t, d in
                      query("SELECT text, due FROM reminders WHERE done=0 ORDER BY due")],
        "todos": [t for (t,) in query("SELECT text FROM todos WHERE done=0 ORDER BY id")],
        "projects": [{"name": n, "deadline": d} for n, s, d in
                     query("SELECT name, status, deadline FROM projects "
                           "WHERE status='Ongoing' COLLATE NOCASE")],
    })


@app.route("/add_tasks", methods=["POST"])
def add_tasks():
    text = ((request.get_json(silent=True) or {}).get("text") or "").strip()
    if not text or task_handler is None:
        return jsonify(ok=False, saved=0), 400
    n = task_handler(text)
    return jsonify(ok=n >= 0, saved=max(n, 0))


@app.route("/voice_note", methods=["POST"])
def voice_note():
    """The mic button: raw audio in the body, its type in Content-Type."""
    audio = request.get_data()
    if not audio or voice_handler is None:
        return jsonify(ok=False, note=""), 400
    try:
        return jsonify(voice_handler(audio, request.content_type or "audio/wav"))
    except Exception as e:
        print(f"Voice note error: {e}")
        return jsonify(ok=False, note=""), 500


@app.route("/suggestion/<int:sid>/<action>", methods=["POST"])
def suggestion(sid, action):
    """Accept: save the suggested task for real. Ignore: hide it."""
    if action not in ("accept", "ignore"):
        return jsonify(ok=False), 400
    try:
        conn = sqlite3.connect(DB_PATH, timeout=2)
        row = conn.execute("SELECT title, due, priority, tier FROM suggestions WHERE id=? AND status='pending'", (sid,)).fetchone()
        if row and action == "accept" and accept_handler is not None:
            accept_handler([{"title": row[0], "due": row[1], "priority": row[2], "tier": row[3]}])
        if row:
            conn.execute("UPDATE suggestions SET status=? WHERE id=?", ("accepted" if action == "accept" else "ignored", sid))
            conn.commit()
        conn.close()
    except Exception:
        return jsonify(ok=False), 500
    return jsonify(ok=True)


def query_args(sql, args):
    """Like query(), with ? parameters (for search text typed on the page). Read-only."""
    try:
        conn = sqlite3.connect(DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=2)
        rows = conn.execute(sql, args).fetchall()
        conn.close()
        return rows
    except Exception:
        return []


def _title(text, n=60):
    line = (text or "").strip().split("\n")[0]
    return line if len(line) <= n else line[:n].rsplit(" ", 1)[0] + "…"


def _split_note(text):
    """(title, body) for a note card: the first sentence as the title when it's short, the rest as the body,
    so the card doesn't repeat itself. A long first sentence: its first words as the title, the whole note below."""
    text = (text or "").strip()
    first = text.split("\n")[0]
    for i, ch in enumerate(first[:80]):
        if ch in ".!?" and (i + 1 == len(first) or first[i + 1] == " "):
            return first[:i + 1], text[i + 1:].strip()
    if len(first) <= 70:
        return first, text[len(first):].strip()
    return _title(text, 45), text


@app.route("/notes")
def notes():
    """Notes & Knowledge tab: Take Note / voice notes, the bullet journal, saved briefings and FRIDAY's memory,
    newest first, filtered by ?q= (plain text search). Read-only, fetched only while the tab is open."""
    q = (request.args.get("q") or "").strip()[:100]
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    out = {"notes": [], "journal": [], "briefings": [], "research": [], "memory": []}
    for jid, text, day, created in query_args(
            "SELECT id, text, day, created_at FROM journal WHERE kind='note' AND text LIKE ? ESCAPE '\\' "
            "ORDER BY id DESC LIMIT 200", (like,)):
        title, body = _split_note(text)
        out["notes"].append({"title": title, "text": body, "date": created or day, "tags": ["Note"]})
    for jid, kind, text, day, status in query_args(
            "SELECT id, kind, text, day, status FROM journal WHERE kind!='note' AND text LIKE ? ESCAPE '\\' "
            "ORDER BY id DESC LIMIT 200", (like,)):
        out["journal"].append({"title": _title(text, 90), "text": text if len(text or "") > 90 else "", "date": day,
                               "tags": [(kind or "").capitalize(), (status or "").capitalize()]})
    for kind, day, title, data in query_args(
            "SELECT kind, day, title, data FROM briefs WHERE (data LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\') "
            "ORDER BY id DESC LIMIT 100", (like, like)):
        try:
            b = json.loads(data)
        except ValueError:
            continue
        if kind == "mail":
            text = (b.get("spoken") or "") + "".join(
                "\n\n" + s.get("source", "") + ":\n" + "\n".join("• " + p for p in s.get("points", []))
                for s in b.get("sections", []))
            out["briefings"].append({"title": "Mail briefing", "text": text, "date": day, "tags": ["Briefing", "Gmail"]})
        elif kind == "research":       # FRIDAY's "research ..." answers: summary + write-up + web sources
            links = [s for s in b.get("sources", []) if str(s.get("uri", "")).startswith(("https://", "http://"))]
            out["research"].append({"title": (b.get("topic") or title or "Research").capitalize(),
                                    "text": (b.get("spoken") or "") + "\n\n" + (b.get("details") or ""),
                                    "links": [{"title": s.get("title") or s["uri"], "uri": s["uri"]} for s in links],
                                    "date": day, "tags": ["Research", {"buying": "Buying guide", "budget": "Budget pick"}.get(b.get("mode"), "Topic"),
                                                          "Offline model" if b.get("local") else
                                                          "No web search" if b.get("source") == "gemini" else ""]})
        else:
            out["briefings"].append({"title": "WhatsApp: " + (b.get("chat") or title or "chat"),
                                     "text": b.get("summary", ""), "date": day, "tags": ["Briefing", "WhatsApp"]})
    for key, value in query_args("SELECT key, value FROM memory WHERE key LIKE ? ESCAPE '\\' OR value LIKE ? ESCAPE '\\' "
                                 "ORDER BY key LIMIT 200", (like, like)):
        out["memory"].append({"title": key, "text": value, "date": "", "tags": ["Memory"]})
    return jsonify(out)


@app.route("/journal_done/<int:jid>", methods=["POST"])
def journal_done(jid):
    try:
        conn = sqlite3.connect(DB_PATH, timeout=2)
        conn.execute("UPDATE journal SET status='done' WHERE id=? AND kind='task'", (jid,))
        conn.commit()
        conn.close()
    except Exception:
        return jsonify(ok=False), 500
    return jsonify(ok=True)


@app.route("/task_done/<int:tid>", methods=["POST"])
def task_done(tid):
    try:
        conn = sqlite3.connect(DB_PATH, timeout=2)
        conn.execute("UPDATE tasks SET done=1 WHERE id=?", (tid,))
        conn.commit()
        conn.close()
    except Exception:
        return jsonify(ok=False), 500
    return jsonify(ok=True)


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FRIDAY</title>
<style>
  :root { --bg:#04070d; --panel:#0a121f; --line:#14304a; --text:#cfe8ff; --dim:#6f8aa5; --accent:#27d3ff; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font-family:Segoe UI,Arial,sans-serif; padding:20px; }
  h2 { margin:0 0 10px; font-size:12px; letter-spacing:3px; color:var(--dim); font-weight:600; }
  .grid { display:grid; gap:16px; grid-template-columns:repeat(12,1fr); }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:16px; }
  .s4 { grid-column:span 4; } .s6 { grid-column:span 6; } .s8 { grid-column:span 8; }
  @media (max-width:1000px) { .s4,.s6,.s8 { grid-column:span 12; } }
  .core { text-align:center; }
  .ring { width:150px; height:150px; margin:6px auto 10px; border-radius:50%; border:3px solid var(--line);
          border-top-color:var(--accent); box-shadow:0 0 24px rgba(39,211,255,.25); }
  .ring.idle { animation:spin 8s linear infinite; opacity:.6; }
  .ring.listening { animation:spin 2s linear infinite; border-top-color:#59f08a; box-shadow:0 0 28px rgba(89,240,138,.4); }
  .ring.thinking { animation:spin .8s linear infinite; border-top-color:#ffc247; box-shadow:0 0 28px rgba(255,194,71,.4); }
  .ring.speaking { animation:pulse 1s ease-in-out infinite; border-color:var(--accent); }
  @keyframes spin { to { transform:rotate(360deg); } }
  @keyframes pulse { 50% { transform:scale(1.07); box-shadow:0 0 40px rgba(39,211,255,.55); } }
  #status { font-size:22px; letter-spacing:5px; text-transform:uppercase; color:var(--accent); }
  #clock { font-size:44px; margin-top:8px; } #date { color:var(--dim); }
  .big { font-size:46px; color:var(--accent); } .sub { color:var(--dim); text-transform:capitalize; }
  .item { padding:7px 0; border-bottom:1px solid var(--line); display:flex; justify-content:space-between; gap:10px; }
  .item:last-child { border-bottom:0; } .when { color:var(--dim); white-space:nowrap; font-size:13px; }
  .empty { color:var(--dim); font-style:italic; }
  .grp { margin:12px 0 2px; font-size:12px; letter-spacing:3px; color:var(--accent); text-transform:uppercase; }
  .grp.Overdue { color:#ff6b6b; } .tk { cursor:pointer; } .tk:hover { background:#0f1c2e; }
  textarea { width:100%; height:70px; background:#060d17; color:var(--text); border:1px solid var(--line);
             border-radius:8px; padding:8px; font:inherit; resize:vertical; }
  button { margin-top:6px; background:var(--accent); color:#03131c; border:0; border-radius:8px;
           padding:8px 16px; font-weight:600; cursor:pointer; } #msg { margin-left:10px; color:var(--dim); font-size:13px; }
  #log { max-height:260px; overflow-y:auto; }
  .you { color:#8fe3a8; } .friday { color:var(--accent); } .t { color:var(--dim); font-size:12px; margin-right:8px; }
</style></head>
<body><div class="grid">
  <div class="panel core s4"><h2>F.R.I.D.A.Y.</h2><div id="ring" class="ring idle"></div>
    <div id="status">idle</div><div id="clock"></div><div id="date"></div></div>
  <div class="panel s4"><h2>WEATHER</h2><div id="wx" class="empty">loading</div></div>
  <div class="panel s4"><h2>REMINDERS AND TIMERS</h2><div id="rem"></div></div>
  <div class="panel s8"><h2>TASKS BY URGENCY (TAP ONE TO COMPLETE IT)
    <a href="/tasks" target="_blank" style="color:var(--accent);margin-left:12px;letter-spacing:1px">open in its own window</a></h2>
    <textarea id="tin" placeholder="Paste or type a messy list, e.g. Assignment 1 in 8 days, tuition tonight, groceries by tomorrow"></textarea>
    <button onclick="addTasks()">Organise</button><span id="msg"></span>
    <div id="tasks"></div></div>
  <div class="panel s4"><h2>CONVERSATION</h2><div id="log"></div></div>
  <div class="panel s6"><h2>TO-DO</h2><div id="todo"></div></div>
  <div class="panel s6"><h2>ONGOING PROJECTS</h2><div id="proj"></div></div>
</div>
<script>
const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
const list = (rows, empty) => rows.length ? rows.join('') : '<div class="empty">' + empty + '</div>';
const row = (a, b) => '<div class="item"><span>' + esc(a) + '</span><span class="when">' + esc(b) + '</span></div>';
const ORDER = ['Overdue', 'Today', 'Tomorrow', 'Next 7 days', 'Later', 'No deadline'];

function renderTasks(tasks) {
  document.getElementById('tasks').innerHTML = tasks.length ? ORDER.map(g => {
    const items = tasks.filter(t => t.bucket === g);
    return items.length ? '<div class="grp ' + g.split(' ')[0] + '">' + g + '</div>' + items.map(t =>
      '<div class="item tk" onclick="done(' + t.id + ')"><span>' + esc(t.title) + '</span><span class="when">' +
      esc(t.label) + '</span></div>').join('') : '';
  }).join('') : '<div class="empty">no tasks yet</div>';
}

async function addTasks() {
  const box = document.getElementById('tin'), msg = document.getElementById('msg');
  if (!box.value.trim()) return;
  msg.textContent = 'organising...';
  try {
    const r = await fetch('/add_tasks', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                         body: JSON.stringify({text: box.value})});
    const j = await r.json();
    msg.textContent = j.ok ? 'added ' + j.saved : 'could not organise that, try again';
    if (j.ok) box.value = '';
  } catch (e) { msg.textContent = 'could not reach FRIDAY'; }
  slow();
}
async function done(id) { await fetch('/task_done/' + id, {method: 'POST'}); slow(); }

async function fast() {
  try {
    const s = await (await fetch('/state')).json();
    document.getElementById('status').textContent = s.status;
    document.getElementById('ring').className = 'ring ' + s.status;
    document.getElementById('log').innerHTML = list(s.log.slice().reverse().map(e =>
      '<div class="item"><span><span class="t">' + e.t + '</span><span class="' + e.who + '">' +
      e.who.toUpperCase() + ':</span> ' + esc(e.text) + '</span></div>'), 'nothing yet');
  } catch (e) {}
  const now = new Date();
  document.getElementById('clock').textContent = now.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
  document.getElementById('date').textContent = now.toLocaleDateString([], {weekday: 'long', day: 'numeric', month: 'long'});
}

async function slow() {
  try {
    const d = await (await fetch('/data')).json();
    const w = d.weather;
    document.getElementById('wx').className = '';
    document.getElementById('wx').innerHTML = w
      ? '<div class="big">' + w.temp + '&deg;C</div><div class="sub">' + esc(w.desc) + ' in ' + esc(w.city) +
        '</div><div class="sub">feels like ' + w.feels + '&deg; / humidity ' + w.humidity + '%</div>'
      : '<div class="empty">weather unavailable</div>';
    renderTasks(d.tasks);
    document.getElementById('rem').innerHTML = list(d.reminders.map(r => row(
      r.text === 'Your time is up.' ? 'Timer' : r.text,
      new Date(r.due).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'}))), 'none pending');
    document.getElementById('todo').innerHTML = list(d.todos.map((t, i) => row((i + 1) + '. ' + t, '')), 'list is empty');
    document.getElementById('proj').innerHTML = list(d.projects.map(p => row(p.name, p.deadline || '')), 'no ongoing projects');
  } catch (e) {}
}
setInterval(fast, 1000); setInterval(slow, 15000); fast(); slow();
</script></body></html>"""


TASKS_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FRIDAY tasks</title>
<style>
  :root { --bg:#04070d; --panel:#0a121f; --line:#14304a; --text:#cfe8ff; --dim:#6f8aa5; --accent:#27d3ff; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font-family:Segoe UI,Arial,sans-serif; padding:24px; }
  .top { display:flex; justify-content:space-between; align-items:baseline; margin-bottom:14px; }
  h1 { margin:0; font-size:14px; letter-spacing:5px; color:var(--accent); font-weight:600; }
  #clock { color:var(--dim); font-size:18px; }
  .box { background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:18px; max-width:900px; }
  .grp { margin:18px 0 4px; font-size:13px; letter-spacing:3px; color:var(--accent); text-transform:uppercase; }
  .grp.Overdue { color:#ff6b6b; }
  .item { padding:11px 6px; border-bottom:1px solid var(--line); display:flex; justify-content:space-between;
          gap:12px; font-size:20px; cursor:pointer; }
  .item:hover { background:#0f1c2e; } .when { color:var(--dim); font-size:15px; white-space:nowrap; align-self:center; }
  .empty { color:var(--dim); font-style:italic; }
  textarea { width:100%; height:60px; background:#060d17; color:var(--text); border:1px solid var(--line);
             border-radius:8px; padding:8px; font:inherit; resize:vertical; }
  button { margin-top:6px; background:var(--accent); color:#03131c; border:0; border-radius:8px;
           padding:8px 16px; font-weight:600; cursor:pointer; } #msg { margin-left:10px; color:var(--dim); font-size:13px; }
</style></head>
<body><div class="top"><h1>TASKS BY URGENCY</h1><div id="clock"></div></div>
<div class="box">
  <textarea id="tin" placeholder="Paste or type a list, e.g. Assignment 1 in 8 days, tuition tonight"></textarea>
  <button onclick="addTasks()">Organise</button><span id="msg"></span>
  <div id="tasks"></div>
</div>
<script>
const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
const ORDER = ['Overdue', 'Today', 'Tomorrow', 'Next 7 days', 'Later', 'No deadline'];
function render(tasks) {
  document.getElementById('tasks').innerHTML = tasks.length ? ORDER.map(g => {
    const items = tasks.filter(t => t.bucket === g);
    return items.length ? '<div class="grp ' + g.split(' ')[0] + '">' + g + '</div>' + items.map(t =>
      '<div class="item" onclick="done(' + t.id + ')"><span>' + esc(t.title) + '</span><span class="when">' +
      esc(t.label) + '</span></div>').join('') : '';
  }).join('') : '<div class="empty">no tasks yet</div>';
}
async function load() {
  try { render((await (await fetch('/data')).json()).tasks); } catch (e) {}
  document.getElementById('clock').textContent = new Date().toLocaleString([], {weekday: 'long', hour: '2-digit', minute: '2-digit'});
}
async function addTasks() {
  const box = document.getElementById('tin'), msg = document.getElementById('msg');
  if (!box.value.trim()) return;
  msg.textContent = 'organising...';
  try {
    const j = await (await fetch('/add_tasks', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                               body: JSON.stringify({text: box.value})})).json();
    msg.textContent = j.ok ? 'added ' + j.saved : 'could not organise that, try again';
    if (j.ok) box.value = '';
  } catch (e) { msg.textContent = 'could not reach FRIDAY'; }
  load();
}
async function done(id) { await fetch('/task_done/' + id, {method: 'POST'}); load(); }
setInterval(load, 5000); load();
</script></body></html>"""


_inbox = []  # typed messages from the page; FRIDAY will read these in step 2


def take_input():
    with _lock:
        items, _inbox[:] = list(_inbox), []
    return items


@app.route("/say", methods=["POST"])
def say():
    text = ((request.get_json(silent=True) or {}).get("text") or "").strip()
    if not text:
        return jsonify(ok=False), 400
    with _lock:
        _inbox.append(text)
    log("you", text)
    return jsonify(ok=True)


CHAT_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FRIDAY</title>
<style>
  :root { --bg:#0c0c0b; --panel:#131312; --card:#1a1a18; --card2:#22211e; --line:rgba(255,255,255,.07);
          --text:#e8e3d7; --dim:#8d897e; --accent:#f0ead9; --red:#d98a74; --blue:#7fb0de; --green:#9cc59a; --gold:#d9c995; }
  * { box-sizing:border-box; }
  html, body { height:100%; margin:0; }
  body { height:100dvh; background:radial-gradient(1100px 600px at 15% -10%, #1c1b17 0%, var(--bg) 60%); color:var(--text);
         font-family:"Segoe UI Variable Text","Segoe UI",Arial,sans-serif; padding:14px; -webkit-font-smoothing:antialiased; }
  .app { display:flex; gap:14px; height:100%; }
  .main { flex:1; min-width:0; display:flex; flex-direction:column; background:var(--panel); border:1px solid var(--line);
          border-radius:20px; overflow:hidden; box-shadow:0 20px 60px rgba(0,0,0,.35); }
  .tabs { display:flex; align-items:center; gap:4px; padding:10px 12px; border-bottom:1px solid var(--line); }
  .tab { padding:9px 14px; cursor:pointer; color:var(--dim); border-radius:12px; user-select:none; transition:background .15s, color .15s; }
  .tab:hover { color:var(--text); background:rgba(255,255,255,.04); }
  .tab.on { color:var(--accent); background:var(--card2); box-shadow:inset 0 0 0 1px var(--line); }
  #st { margin-left:auto; padding:6px 12px 6px 26px; color:var(--dim); font-size:11px; letter-spacing:2px; text-transform:uppercase;
        border-radius:999px; background:var(--card); position:relative; }
  #st::before { content:""; position:absolute; left:11px; top:50%; width:7px; height:7px; margin-top:-3.5px; border-radius:50%; background:#5a574f; }
  #st.speaking, #st.listening { color:var(--accent); }
  #st.speaking::before, #st.listening::before { background:var(--green); box-shadow:0 0 10px var(--green); }
  #st.thinking { color:var(--gold); } #st.thinking::before { background:var(--gold); box-shadow:0 0 10px var(--gold); }
  .logo { padding:18px 26px 0; font-size:12px; letter-spacing:9px; color:var(--dim); font-weight:600; }
  .view { display:none; flex:1; overflow-y:auto; padding:6px 26px 26px; } .view.on { display:block; }
  .view::-webkit-scrollbar { width:8px; } .view::-webkit-scrollbar-thumb { background:#2a2925; border-radius:4px; }
  .row { display:flex; margin:10px 0; } .row.you { justify-content:flex-end; }
  .bub { max-width:72%; padding:11px 15px; border-radius:18px; line-height:1.45; white-space:pre-wrap; }
  .you .bub { background:#2b2a25; border-bottom-right-radius:6px; }
  .friday .bub { background:var(--card); border:1px solid var(--line); border-bottom-left-radius:6px; }
  .t { display:block; color:var(--dim); font-size:11px; margin-top:5px; }
  .grp { margin:22px 2px 8px; font-size:11px; letter-spacing:2.5px; color:var(--dim); text-transform:uppercase; font-weight:600; }
  .grp.Overdue { color:var(--red); }
  .item { padding:12px 14px; margin:6px 0; background:var(--card); border:1px solid var(--line); border-radius:12px;
          display:flex; justify-content:space-between; align-items:center; gap:12px; }
  .tk { cursor:pointer; transition:background .15s, transform .15s; } .tk:hover { background:var(--card2); transform:translateY(-1px); }
  .when { color:var(--dim); font-size:12.5px; white-space:nowrap; }
  .empty { color:var(--dim); padding:18px; text-align:center; border:1px dashed var(--line); border-radius:12px; margin-top:8px; }
  .pri { display:inline-block; width:7px; height:7px; border-radius:50%; margin-right:10px; vertical-align:middle; background:#5a574f; }
  .pri.high { background:var(--red); } .pri.medium { background:var(--gold); }
  .composer { width:260px; display:flex; flex-direction:column; gap:10px; background:var(--panel);
              border:1px solid var(--line); border-radius:20px; padding:12px; }
  .icons { display:flex; gap:8px; }
  .ib { flex:1; padding:10px 0; background:var(--card); color:var(--dim); border:1px solid var(--line); border-radius:12px; font-size:16px; }
  textarea { flex:1; width:100%; background:#0e0e0d; color:var(--text); border:1px solid var(--line);
             border-radius:14px; padding:12px; font:inherit; resize:none; outline:none; }
  textarea:focus { border-color:#4a473f; }
  #send { background:var(--accent); color:#111; border:0; border-radius:14px; padding:11px; cursor:pointer; transition:filter .15s; }
  #send:hover { filter:brightness(.92); }
  @media (max-width:700px) {
    body { padding:8px; }
    .app { flex-direction:column; gap:8px; }
    .main { display:grid; grid-template-columns:1fr 62px; grid-template-rows:auto 1fr; }
    .logo { grid-column:1; grid-row:1; padding:14px 16px 0; }
    .view { grid-column:1; grid-row:2; padding:4px 14px 14px; }
    .tabs { grid-column:2; grid-row:1 / span 2; flex-direction:column; align-items:stretch; padding:8px 6px;
            border-bottom:0; border-left:1px solid var(--line); }
    .tab { padding:12px 0; }
    #st { margin:auto 0 4px; padding:6px 0; text-align:center; font-size:8px; letter-spacing:1px; }
    #st::before { display:none; }
    .bub { max-width:88%; }
    .composer { width:auto; flex-direction:row; align-items:stretch; padding:8px; }
    #send { order:0; width:46px; } textarea { order:1; height:52px; } .icons { order:2; flex-direction:row; }
    .ib { padding:0 12px; }
    .view .hello { font-size:22px; }   /* ".view" prefix: these base rules come later in the file */
    .view .stats { grid-template-columns:repeat(3, 1fr); gap:6px; }
    .view .stat { padding:10px; } .view .stat .k { font-size:9px; letter-spacing:1px; } .view .stat .v { font-size:18px; }
    .view .stat .s { display:none; }
  }
  .tab, .ib, #send { display:flex; align-items:center; justify-content:center; }
  .bar { height:6px; background:#2a2925; border-radius:3px; margin:12px 0 4px; overflow:hidden; }
  .bar > div { height:100%; background:var(--accent); border-radius:3px; } .bar.over > div { background:var(--red); }
  .stats { display:grid; grid-template-columns:repeat(auto-fit, minmax(150px, 1fr)); gap:10px; margin-top:14px; }
  .stat { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:14px 16px; }
  .stat .k { color:var(--dim); font-size:11px; letter-spacing:2px; text-transform:uppercase; font-weight:600; }
  .stat .v { font-size:26px; font-weight:600; margin-top:6px; color:var(--accent); font-variant-numeric:tabular-nums; }
  .stat .s { color:var(--dim); font-size:12px; margin-top:2px; }
  .hello { font-size:28px; font-weight:600; color:var(--accent); margin:12px 0 4px; }
  .sub { color:var(--dim); }
  .next { padding:16px 18px; border-color:#3a3830; background:linear-gradient(135deg, #24231f, var(--card)); }
  .next > span:first-child { font-size:17px; font-weight:600; color:var(--accent); }
  .calhead { display:flex; justify-content:space-between; align-items:center; margin:12px 0 10px; font-size:15px; font-weight:600; color:var(--accent); }
  .nav { cursor:pointer; width:32px; height:32px; display:flex; align-items:center; justify-content:center; border-radius:10px;
         font-size:18px; color:var(--dim); background:var(--card); user-select:none; } .nav:hover { color:var(--accent); background:var(--card2); }
  .cal { display:grid; grid-template-columns:repeat(7,1fr); gap:4px; text-align:center; background:var(--card);
         border:1px solid var(--line); border-radius:16px; padding:10px; }
  .wd { color:var(--dim); font-size:11px; padding:4px 0 8px; font-weight:600; }
  .day { padding:7px 0 5px; border-radius:10px; font-size:13px; min-height:40px; } .day:hover { background:rgba(255,255,255,.04); }
  .day.today { background:var(--accent); color:#111; font-weight:700; } .day.today i.task { background:#111; }
  .dots { display:flex; justify-content:center; gap:3px; height:6px; margin-top:3px; }
  .dots i, .legend i { width:6px; height:6px; border-radius:50%; display:inline-block; }
  i.task { background:var(--accent); } i.event { background:var(--blue); } i.holiday { background:var(--red); }
  .legend { color:var(--dim); font-size:11px; margin:10px 2px 0; } .legend i { margin:0 4px 0 10px; }
  /* Today tab, laid out like the user's mock-up */
  .tgrid { display:grid; grid-template-columns:1fr; gap:14px; margin-top:8px; }
  @media (min-width:1000px) { .tgrid { grid-template-columns:1fr 1fr; align-items:start; } }
  .tlay { display:grid; grid-template-columns:210px minmax(0, 1fr); gap:14px; margin-top:8px; align-items:start; }
  .frow > div:not(.chk) { min-width:0; } .frow .fs { overflow:hidden; text-overflow:ellipsis; }
  .side { background:#181817; border:1px solid var(--line); border-radius:22px; padding:16px 10px; }
  .side-h { font-size:19px; font-weight:600; padding:0 10px 10px; }
  .sitem { display:flex; align-items:center; gap:10px; padding:10px 12px; border-radius:12px; cursor:pointer; color:var(--dim); }
  .sitem:hover { background:rgba(255,255,255,.04); color:var(--text); }
  .sitem.on { background:#26262a; color:var(--text); } .sitem .n { margin-left:auto; font-size:12px; color:var(--dim); }
  .sitem svg { flex:none; }
  .frow.donerow .ft { text-decoration:line-through; color:var(--dim); } .frow.donerow .chk { border-color:var(--green); background:rgba(156,197,154,.25); }
  @media (max-width:700px) {
    .tlay { grid-template-columns:minmax(0, 1fr); } .side { padding:8px; border-radius:16px; min-width:0; } .side-h { display:none; }
    #tk-side { display:flex; gap:6px; overflow-x:auto; } .sitem { white-space:nowrap; padding:8px 12px; }
  }
  .bsum { font-size:14px; line-height:1.5; margin-bottom:4px; }
  .bsrc { margin-top:10px; background:#202020; border-radius:16px; padding:12px 14px; }
  .bsrc ul { margin:8px 0 0; padding-left:18px; } .bsrc li { font-size:13px; line-height:1.45; margin:3px 0; color:var(--text); }
  .bsrc .wa { font-size:13px; line-height:1.45; margin-top:8px; }
  .col { display:flex; flex-direction:column; gap:14px; min-width:0; }
  .panel { background:#181817; border:1px solid var(--line); border-radius:22px; padding:18px; }
  .phead { display:flex; justify-content:space-between; align-items:flex-start; margin-bottom:12px; gap:10px; }
  .ptitle { font-size:19px; font-weight:600; color:var(--text); } .psub { color:var(--dim); font-size:12px; margin-top:3px; }
  .hr { display:flex; align-items:center; gap:6px; }
  .chip { background:#26262a; color:var(--text); font-size:12px; padding:6px 12px; border-radius:999px; white-space:nowrap; }
  .muted { color:var(--dim); font-size:13px; }
  .cal2 { display:grid; grid-template-columns:repeat(7, minmax(0, 1fr)); row-gap:4px; text-align:center; }
  .cal2 .wd { color:var(--dim); font-size:12px; padding:6px 0 8px; }
  .dd { position:relative; width:100%; max-width:40px; aspect-ratio:1; margin:auto; border-radius:50%; display:flex;
        align-items:center; justify-content:center; font-size:14px; cursor:pointer; }
  @media (max-width:700px) {
    .panel { padding:14px; border-radius:18px; } .ptitle { font-size:17px; }
    body #toast { bottom:96px; }   /* above the phone's bottom bar; "body" because the base rule comes later */
    .chip .city { display:none; } .hr .nav { width:28px; height:28px; }
    .dd { font-size:13px; } .tgrid .seg button { padding:8px 12px; font-size:13px; }   /* .tgrid: .seg comes later */
  }
  .dd:hover { background:rgba(255,255,255,.06); } .dd.sel { background:#2a2a2e; }
  .dd.today { background:#1d2b63; box-shadow:0 0 0 2px #3d56c8; color:#fff; font-weight:600; }
  .dots2 { position:absolute; bottom:3px; left:0; right:0; display:flex; justify-content:center; gap:3px; }
  .dots2 i, .legend2 i, .dayitem i { width:5px; height:5px; border-radius:50%; display:inline-block; flex:none; }
  i.dl { background:#e0604f; } i.ms { background:#e0b84a; }
  .legend2 { color:var(--dim); font-size:12px; margin:12px 2px 0; display:flex; align-items:center; gap:6px; }
  .legend2 i { margin-left:8px; } .legend2 i:first-child { margin-left:0; }
  .daybox { margin-top:14px; background:#121212; border:1px solid var(--line); border-radius:16px; padding:12px 14px; }
  .daybox .top { display:flex; justify-content:space-between; font-weight:600; }
  .daybox .top span:last-child { color:var(--dim); font-weight:400; font-size:12px; }
  .dayitem { margin-top:8px; background:#1f1f1f; border-radius:10px; padding:9px 12px; font-size:13px; display:flex; gap:9px; align-items:center; }
  .dayitem .when { margin-left:auto; }
  .org-in { display:flex; gap:8px; }
  .org-in input { flex:1; min-width:0; background:#232323; border:1px solid var(--line); border-radius:14px; color:var(--text);
                  padding:12px 14px; font:inherit; outline:none; } .org-in input:focus { border-color:#3d56c8; }
  #t-add-msg { margin-top:6px; min-height:4px; }
  .btn { background:#2f45b4; color:#fff; border:0; border-radius:999px; padding:10px 18px; font:inherit; font-weight:600; cursor:pointer; }
  .btn:hover { filter:brightness(1.12); } .btn.ghost { background:none; box-shadow:inset 0 0 0 1.5px #5a6fd6; color:#cfd6ff; }
  .sug { margin-top:10px; background:#202020; border-radius:16px; padding:12px 14px; }
  .sug .top { display:flex; justify-content:space-between; align-items:center; font-size:12px; color:var(--dim); gap:8px; }
  .src { background:#2b2b2b; color:var(--text); border-radius:999px; padding:3px 10px; display:inline-flex; align-items:center; gap:6px; }
  .src i { width:6px; height:6px; border-radius:50%; display:inline-block; }
  .sug .txt { margin:9px 0 10px; font-size:13.5px; line-height:1.4; } .sug .txt b { font-weight:600; }
  .sug .acts { display:flex; justify-content:flex-end; gap:8px; }
  .seg { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:6px; }
  .seg button { background:#232323; color:var(--text); border:0; border-radius:999px; padding:9px 16px; font:inherit; cursor:pointer; }
  .seg button.on { background:#1d2b63; box-shadow:inset 0 0 0 1.5px #3d56c8; }
  .frow, .rad { display:flex; align-items:center; gap:12px; background:#202020; border-radius:16px; padding:12px 14px; margin-top:8px; }
  .rad { align-items:flex-start; justify-content:space-between; }
  .chk { width:22px; height:30px; border:2px solid #9a968c; border-radius:8px; cursor:pointer; flex:none; }
  .chk:hover { border-color:var(--green); background:rgba(156,197,154,.15); }
  .ft { font-weight:600; } .fs { color:var(--dim); font-size:12px; margin-top:3px; }
  .rad .k { color:var(--dim); font-size:12px; margin-bottom:4px; }
  .score, .badge { margin-left:auto; background:#2b2b2b; border-radius:10px; padding:6px 10px; font-size:12px; white-space:nowrap; }
  .badge { font-weight:600; }
  #mic.rec { background:#5a1f1a; color:#fff; border-color:#e0604f; animation:recpulse 1.2s infinite; }
  @keyframes recpulse { 50% { box-shadow:0 0 0 6px rgba(224,96,79,.25); } }
  #mic .secs { font-size:12px; margin-left:6px; font-variant-numeric:tabular-nums; }
  #toast { position:fixed; left:0; right:0; margin:0 auto; width:fit-content; bottom:24px; max-width:min(560px, 92vw); background:#24231f;
           color:var(--text); border:1px solid #3a3830; border-radius:14px; padding:12px 16px; font-size:14px; line-height:1.4;
           box-shadow:0 12px 40px rgba(0,0,0,.5); display:none; z-index:10; }
  .tier { display:inline-block; font-size:10.5px; font-weight:700; letter-spacing:.5px; padding:2px 6px; border-radius:6px;
          margin-right:8px; vertical-align:1px; }
  .tier.t1 { background:rgba(156,197,154,.16); color:#a9d6a6; } .tier.t2 { background:rgba(127,176,222,.16); color:#9cc3ea; }
  .tier.t3 { background:rgba(224,96,79,.16); color:#ec8f81; } .tier.t4 { background:rgba(196,140,220,.16); color:#d3a7e6; }
  .tab { position:relative; }
  .ebadge { position:absolute; top:3px; right:3px; min-width:16px; height:16px; padding:0 4px; border-radius:8px;
            background:#e0604f; color:#fff; font-size:10px; font-weight:700; display:none; align-items:center; justify-content:center; }
  .errc { background:var(--card); border:1px solid var(--line); border-left:3px solid #e0604f; border-radius:12px; padding:12px 14px; margin:8px 0; }
  .errc .top { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  .errc .ek { color:#ec8f81; font-weight:700; } .errc .em { margin:6px 0 4px; }
  .errc details { margin-top:8px; } .errc summary { cursor:pointer; color:var(--dim); font-size:12px; }
  .errc pre { white-space:pre-wrap; word-break:break-word; font-size:11.5px; background:#101010; border-radius:8px;
              padding:10px; margin:8px 0 0; color:#c9c4b8; max-height:320px; overflow:auto; }
  .fix { margin-top:10px; padding-top:10px; border-top:1px solid var(--line); }
  .fix .pill { font-size:11px; font-weight:700; padding:2px 8px; border-radius:10px; }
  .fix .ok { background:rgba(230,190,90,.16); color:var(--gold); } .fix .no { background:rgba(224,96,79,.16); color:#ec8f81; }
  .fix .ba { display:grid; grid-template-columns:minmax(0, 1fr) minmax(0, 1fr); gap:8px; }
  .fix .ba .lbl { font-size:11px; color:var(--dim); margin-top:8px; }
  .fix .dl-add { color:#8fd19e; } .fix .dl-del { color:#ec8f81; } .fix .dl-hunk { color:var(--blue); }
  @media (max-width:700px) { .errc .fix .ba { grid-template-columns:minmax(0, 1fr); } }
  /* Calendar & Radar tab */
  .clay { display:grid; grid-template-columns:minmax(0, 1fr); gap:14px; margin-top:8px; }
  @media (min-width:1250px) { .clay { grid-template-columns:minmax(0, 1fr) 320px; align-items:start; } }   /* the chat panel takes ~420px */
  .mgrid { display:grid; grid-template-columns:repeat(7, minmax(0, 1fr)); border-top:1px solid var(--line); border-left:1px solid var(--line); }
  .mgrid .wd { text-align:center; border-right:1px solid var(--line); border-bottom:1px solid var(--line); padding:8px 0; }
  .mc { min-height:92px; padding:6px; border-right:1px solid var(--line); border-bottom:1px solid var(--line); cursor:pointer; min-width:0; }
  .mc:hover { background:rgba(255,255,255,.03); } .mc.out { color:#55534d; } .mc.sel { background:#202024; }
  .mc .n { font-size:13px; width:26px; height:26px; display:flex; align-items:center; justify-content:center; border-radius:50%; }
  .mc.today .n { background:#2f45b4; color:#fff; font-weight:600; }
  .ev { display:block; font-size:11px; line-height:1.35; padding:2px 6px; margin-top:3px; border-radius:6px; white-space:nowrap;
        overflow:hidden; text-overflow:ellipsis; }
  .ev.dl { background:rgba(224,96,79,.2); color:#f0a596; } .ev.rm { background:rgba(224,184,74,.18); color:#ecd08a; }
  .ev.gc { background:rgba(61,86,200,.3); color:#c7d1ff; } .ev.more { color:var(--dim); padding-left:2px; }
  i.rm { background:#e0b84a; } i.gc { background:#5a72e0; }
  .tlwrap { overflow-x:auto; }
  .tl { display:grid; grid-template-columns:repeat(14, minmax(34px, 1fr)); row-gap:6px; min-width:520px; }
  .tl .th { font-size:11px; color:var(--dim); text-align:center; padding-bottom:4px; border-bottom:1px solid var(--line); }
  .tl .th.now { color:#c7d1ff; font-weight:600; }
  .tbar { font-size:11.5px; padding:5px 8px; border-radius:7px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0;
          background:#5a2620; color:#f6c2b8; }   /* not .bar: the Money tab's budget bar already uses that name */
  .pin { font-size:11.5px; padding:5px 2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-width:0; }
  .pin i { width:8px; height:8px; border-radius:50%; display:inline-block; margin-right:6px; }
  .up .ft { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .wxnow { display:flex; align-items:baseline; gap:10px; margin-bottom:12px; } .wxnow .t { font-size:30px; font-weight:600; }
  .wx5 { display:grid; grid-template-columns:repeat(5, minmax(0, 1fr)); gap:6px; text-align:center; }
  .wx5 > div { background:#202020; border-radius:14px; padding:10px 2px; } .wx5 .ic { font-size:22px; margin:4px 0; }
  .wx5 .lo { color:var(--dim); }
  .up { display:flex; gap:12px; align-items:center; background:#202020; border-radius:14px; padding:10px 12px; margin-top:8px; }
  .up .date { width:40px; text-align:center; flex:none; } .up .date b { display:block; font-size:17px; }
  .up .date span { font-size:10.5px; color:var(--dim); text-transform:uppercase; } .up > div:last-child { min-width:0; }
  @media (max-width:700px) {
    .mc { min-height:52px; padding:3px; } .mc .n { font-size:12px; width:22px; height:22px; }
    .clay .ev { font-size:0; height:5px; padding:0; margin-top:2px; }   /* .clay: base rule comes earlier, phone shows thin bars */
    .clay .ev.more { display:none; }
  }
  /* Notes & Knowledge tab */
  .nsearch { background:#232323; border:1px solid var(--line); border-radius:12px; color:var(--text); padding:9px 12px; font:inherit;
             font-size:13px; outline:none; width:min(280px, 100%); } .nsearch:focus { border-color:#3d56c8; }
  .ncards { display:grid; grid-template-columns:repeat(auto-fill, minmax(240px, 1fr)); gap:10px; }
  .ncard { background:#202020; border-radius:16px; padding:13px 14px; cursor:pointer; min-width:0; display:flex; flex-direction:column; }
  .ncard:hover { background:#252525; } .ncard .nt { font-weight:600; font-size:14px; line-height:1.35; }
  .ncard .nx { color:#bdb8ad; font-size:12.5px; line-height:1.5; margin-top:6px; white-space:pre-wrap; overflow:hidden;
               display:-webkit-box; -webkit-line-clamp:5; -webkit-box-orient:vertical; }
  .nlinks { margin-top:10px; font-size:12px; color:#8f8a80; display:flex; flex-wrap:wrap; gap:6px 10px; align-items:baseline; }
  .nlinks a { color:var(--blue); text-decoration:none; max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .nlinks a:hover { text-decoration:underline; }
  .ncard.open { grid-column:1 / -1; } .ncard.open .nx { -webkit-line-clamp:unset; display:block; }
  .ntags { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-top:10px; padding-top:2px; }
  .ntag { font-size:10.5px; background:#2b2b2b; color:var(--dim); border-radius:6px; padding:2px 7px; }
  mark { background:rgba(224,184,74,.35); color:inherit; border-radius:3px; padding:0 1px; }
  #nb-side svg { flex:none; }
  @media (max-width:700px) { #v-jrnl .phead { flex-direction:column; } #v-jrnl .nsearch { width:100%; } #nb-side { display:flex; gap:6px; overflow-x:auto; } }
  /* Finance tab */
  .fhead { display:flex; justify-content:space-between; align-items:center; margin:8px 2px 12px; }
  .fcards { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:10px; }
  .fcard { background:#181817; border:1px solid var(--line); border-radius:18px; padding:14px 16px; min-width:0; }
  .fcard .k { color:var(--dim); font-size:12px; } .fcard .v { font-size:24px; font-weight:600; margin:6px 0 4px; }
  .fcard .s { color:var(--dim); font-size:12px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .fcard .bar { margin:8px 0 0; }
  .f2 { display:grid; grid-template-columns:minmax(0, 1fr); gap:14px; margin-top:14px; }
  @media (min-width:1250px) { .f2 { grid-template-columns:minmax(0, 1.4fr) minmax(0, 1fr); align-items:start; } }
  .lgd { display:flex; flex-wrap:wrap; justify-content:flex-end; gap:4px 14px; font-size:12px; color:var(--dim); } .lgd span { white-space:nowrap; } .lgd i { width:10px; height:10px; border-radius:3px; display:inline-block; margin-right:6px; vertical-align:-1px; }
  .fchart { position:relative; height:220px; margin:6px 0 4px; }
  .ygrid { position:absolute; inset:0 0 22px 0; display:flex; flex-direction:column; justify-content:space-between; }
  .ygrid div { border-top:1px solid #262624; height:0; } .ygrid span { position:relative; top:-8px; font-size:10.5px; color:#6f6b62; background:#181817; padding-right:6px; }
  .cols { position:absolute; inset:0 0 0 52px; display:flex; }
  .cg { flex:1; display:flex; flex-direction:column; align-items:center; cursor:default; min-width:0; }
  .cg.hov { background:rgba(255,255,255,.035); border-radius:8px; }
  .pair { flex:1; width:100%; display:flex; align-items:flex-end; justify-content:center; gap:2px; padding-bottom:0; margin-bottom:22px; position:relative; }
  .cb { width:min(16px, 30%); border-radius:4px 4px 0 0; min-height:0; }
  .xl { position:absolute; bottom:0; font-size:11px; color:var(--dim); }
  .cg { position:relative; }
  .ftip { position:absolute; top:4px; width:150px; display:none; background:#26251f; border:1px solid #3a3830; border-radius:10px;
          padding:8px 10px; font-size:12px; line-height:1.5; pointer-events:none; z-index:2; }
  .ftable summary { cursor:pointer; color:var(--dim); font-size:12px; margin-top:6px; }
  .ftable table { width:100%; border-collapse:collapse; font-size:12.5px; margin-top:6px; }
  .ftable th, .ftable td { text-align:left; padding:5px 4px; border-bottom:1px solid var(--line); } .ftable th { color:var(--dim); font-weight:500; }
  .up .amt { font-weight:600; white-space:nowrap; }
  .paid { font-size:11px; font-weight:600; color:#8fd19e; background:rgba(79,174,124,.16); border-radius:6px; padding:1px 6px; margin-left:6px; }
  @media (max-width:700px) { .view .fcards { grid-template-columns:repeat(2, minmax(0, 1fr)); } .fcard .v { font-size:20px; } }
  .flat .item { background:none; border:0; border-bottom:1px solid var(--line); border-radius:0; margin:0; padding:11px 4px; }
  .flat .grp { color:var(--accent); }
</style></head>
<body><div class="app">
  <div class="main">
    <div class="tabs">
      <div class="tab on" data-t="today" title="Today"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg></div><div class="tab" data-t="chat" title="Chat"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/></svg></div><div class="tab" data-t="cal" title="Calendar"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/></svg></div><div class="tab" data-t="todo" title="Tasks and to-do"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6h12M9 12h12M9 18h12"/><path d="M3.5 6l1.2 1.2L6.8 5M3.5 12l1.2 1.2L6.8 11M3.5 18l1.2 1.2L6.8 17"/></svg></div>
      <div class="tab" data-t="money" title="Money"><svg class="ic" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 6h10M7 10h10M10 6c5 0 5 7 0 7H8l7 6"/></svg></div><div class="tab" data-t="jrnl" title="Notes &amp; Knowledge"><svg class="ic" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3z"/><path d="M5 17a3 3 0 0 1 3-3h11"/></svg></div><div class="tab" data-t="proj" title="Projects"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></div>
      <div class="tab" data-t="err" title="Errors"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17v.5"/></svg><span class="ebadge" id="ebadge"></span></div>
      <div id="st">idle</div>
    </div>
    <div class="logo">FRIDAY</div>
    <div id="v-today" class="view on"><div class="tgrid"><div class="col">
      <section class="panel" id="t-cal"></section>
      <section class="panel"><div class="phead"><div class="ptitle">Organize</div><span class="muted" id="t-inc-n"></span></div>
        <div class="org-in"><input id="t-add" placeholder="e.g. Submit assignment Friday 5pm"><button class="btn" onclick="addTask()">Add</button></div>
        <div class="muted" id="t-add-msg"></div><div id="t-inc"></div></section>
      <section class="panel"><div class="phead"><div><div class="ptitle">Yesterday's Briefing</div><div class="psub" id="t-brief-day"></div></div>
        <button class="btn" id="t-brief-btn" onclick="makeBrief()">Brief me</button></div><div id="t-brief"></div></section>
    </div><div class="col">
      <section class="panel"><div class="phead"><div class="ptitle">Today's Focus</div></div>
        <div class="seg" id="t-seg"><button data-m="smart" class="on">Smart Priority</button><button data-m="soon">Deadline Soonest</button><button data-m="quick">Quick Wins</button></div>
        <div id="t-focus"></div></section>
      <section class="panel"><div class="phead"><div class="ptitle">Coming Up</div><span class="muted">Radar</span></div><div id="t-radar"></div></section>
    </div></div></div><div id="v-chat" class="view"></div><div id="v-proj" class="view"></div>
    <div id="v-cal" class="view"><div class="clay"><div class="col">
      <section class="panel" id="c-month"></section>
      <section class="panel"><div class="phead"><div><div class="ptitle">Radar</div><div class="psub">Next 14 days: a task's bar runs from today to its deadline</div></div></div>
        <div class="tlwrap"><div id="c-radar"></div></div></section>
    </div><div class="col">
      <section class="panel" id="c-wx"></section>
      <section class="panel"><div class="phead"><div class="ptitle">Upcoming Events</div><span class="muted">30 days</span></div><div id="c-up"></div></section>
    </div></div></div>
    <div id="v-todo" class="view"><div class="tlay">
      <aside class="side"><div class="side-h">Tasks <span class="muted" id="tk-total"></span></div><div id="tk-side"></div></aside>
      <div class="col">
        <section class="panel"><div class="phead"><div class="ptitle" id="tk-title">Today's Focus</div><span class="muted" id="tk-count"></span></div>
          <div class="seg" id="tk-seg"><button data-m="smart" class="on">Smart Priority</button><button data-m="soon">Deadline Soonest</button><button data-m="quick">Quick Wins</button></div>
          <div id="tk-list"></div></section>
        <section class="panel"><div class="phead"><div class="ptitle">Organize</div></div>
          <div class="org-in"><input id="tk-add" placeholder="e.g. Submit assignment Friday 5pm"><button class="btn" onclick="addTask('tk-add', 'tk-add-msg')">Add</button></div>
          <div class="muted" id="tk-add-msg"></div></section>
      </div></div></div><div id="v-money" class="view"></div><div id="v-jrnl" class="view"><div class="tlay">
      <aside class="side"><div class="side-h">Folders</div><div id="nb-side"></div></aside>
      <div class="col"><section class="panel"><div class="phead"><div><div class="ptitle" id="nb-title">All</div><div class="psub" id="nb-count"></div></div>
        <input id="nb-q" class="nsearch" placeholder="Search notes, briefings, memory" autocomplete="off"></div><div id="nb-list"></div></section></div>
    </div></div><div id="v-err" class="view"></div>
  </div>
  <div class="composer">
    <div class="icons"><input type="file" id="vn-file" accept="audio/*" capture hidden onchange="if (this.files[0]) uploadVoice(this.files[0], this.files[0].type); this.value = ''"><button class="ib" id="mic" onclick="micClick()" title="Voice note: tap to record, tap again to send. Saved to your journal; to-dos become tasks."><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg></button><button class="ib" disabled title="voice mode: coming later"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4"/></svg></button></div>
    <textarea id="msg" placeholder="Type to FRIDAY"></textarea><div id="toast"></div>
    <button id="send" onclick="send()" title="Send"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M6 11l6-6 6 6"/></svg></button>
  </div>
</div>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
const empty = t => '<div class="empty">' + t + '</div>';
const item = (a, b, extra) => '<div class="item ' + (extra || '') + '"><span>' + esc(a) + '</span><span class="when">' + esc(b) + '</span></div>';
const ORDER = ['Overdue', 'Today', 'Tomorrow', 'Next 7 days', 'Later', 'No deadline'];
const rs = n => '₹' + Math.round(n).toLocaleString('en-IN');
const stat = (k, v, s) => '<div class="stat"><div class="k">' + k + '</div><div class="v">' + v + '</div><div class="s">' + (s || '') + '</div></div>';
const showTab = t => document.querySelector('.tab[data-t="' + t + '"]').click();

document.querySelectorAll('.tab').forEach(t => t.onclick = () => {
  document.querySelectorAll('.tab').forEach(x => x.classList.toggle('on', x === t));
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('on', v.id === 'v-' + t.dataset.t));
});

async function send() {
  const box = $('msg'), text = box.value.trim();
  if (!text) return;
  box.value = '';
  showTab('chat');   // typed messages and FRIDAY's reply show in Chat
  await fetch('/say', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text: text})});
  fast();
}
$('msg').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } });
async function done(id) { await fetch('/task_done/' + id, {method: 'POST'}); slow(); }

async function fast() {
  try {
    const s = await (await fetch('/state')).json();
    $('st').textContent = s.status; $('st').className = s.status;
    const v = $('v-chat'), stick = v.scrollTop + v.clientHeight >= v.scrollHeight - 40;
    v.innerHTML = s.log.length ? s.log.map(e => '<div class="row ' + e.who + '"><div class="bub">' + esc(e.text) +
      '<span class="t">' + e.t + '</span></div></div>').join('') : empty('say hey Friday, or type below');
    if (stick) v.scrollTop = v.scrollHeight;
  } catch (e) {}
}

async function slow() {
  try {
    const d = await (await fetch('/data')).json();
    $('v-proj').innerHTML = d.projects.length ? d.projects.map(p => item(p.name, p.deadline || '')).join('') : empty('no ongoing projects');
    lastData = d; drawCal(d); drawToday(d); drawBrief(d.briefing); drawErrors(d.errors || [], d.patches || [], d.fixes || []);
    drawTasks(d);
    drawMoney(d.expenses);
    if ($('v-jrnl').classList.contains('on')) loadNotes();   // the Notes tab refreshes only while it's open
  } catch (e) {}
}
// ---------- Finance tab (the mock-up's rupee dashboard). Redrawn only when the numbers change, so hover survives ----------
let moneyKey = '';
const SPENT_C = '#5a72e0', INCOME_C = '#4fae7c';   // validated pair (dark surface): CVD and contrast checks pass
const monthName = k => new Date(k + '-01T00:00').toLocaleDateString([], {month: 'short'});
function drawMoney(m) {
  const key = JSON.stringify(m);
  if (key === moneyKey) return;
  moneyKey = key;
  const left = m.income - m.month, pct = m.budget > 0 ? Math.round(100 * m.month / m.budget) : null, next = m.bills[0];
  const billTotal = m.bills.reduce((s, b) => s + b.amount, 0);
  let h = '<div class="fhead"><div class="ptitle">&#8377; Dashboard</div><span class="muted">this month</span></div><div class="fcards">' +
    '<div class="fcard"><div class="k">Spent</div><div class="v">' + rs(m.month) + '</div><div class="s">' +
      (pct !== null ? pct + '% of ' + rs(m.budget) + ' budget' : 'today ' + rs(m.today) + ' &middot; 7 days ' + rs(m.week)) + '</div>' +
      (pct !== null ? '<div class="bar' + (pct > 100 ? ' over' : '') + '"><div style="width:' + Math.min(100, pct) + '%"></div></div>' : '') + '</div>' +
    '<div class="fcard"><div class="k">Income</div><div class="v">' + rs(m.income) + '</div><div class="s">' +
      (m.income ? 'logged this month' : 'say &ldquo;I got paid 5000 from&hellip;&rdquo;') + '</div></div>' +
    '<div class="fcard"><div class="k">Left</div><div class="v">' + (left < 0 ? '&minus;' : '') + rs(Math.abs(left)) + '</div><div class="s">' +
      (left < 0 ? 'spent more than came in' : 'income minus spending') + '</div></div>' +
    '<div class="fcard"><div class="k">Bills / month</div><div class="v">' + rs(billTotal) + '</div><div class="s">' +
      (next ? 'next: ' + esc(next.name) + (next.in === 0 ? ' today' : ' in ' + next.in + 'd') : 'no bills saved') + '</div></div></div>';
  // chart: spending vs income, last 6 months (2 series -> legend + hover + table view)
  const top = Math.max(1, ...m.months.map(x => Math.max(x.spent, x.income)));
  const nice = Math.pow(10, Math.floor(Math.log10(top))), max = Math.ceil(top / nice) * nice;
  h += '<div class="f2"><section class="panel"><div class="phead"><div class="ptitle">Spending vs income</div>' +
    '<div class="lgd"><span><i style="background:' + SPENT_C + '"></i>Spending</span><span><i style="background:' + INCOME_C + '"></i>Income</span></div></div>' +
    '<div class="fchart" id="fchart"><div class="ygrid">' + [max, max / 2, 0].map(v => '<div><span>' + rs(v) + '</span></div>').join('') + '</div><div class="cols">' +
    m.months.map(x => '<div class="cg" data-t="' + escA(new Date(x.m + '-01T00:00').toLocaleDateString([], {month: 'long', year: 'numeric'}) +
        ' | Spent ' + rs(x.spent) + ' | Income ' + rs(x.income)) + '"><div class="pair">' +
      '<div class="cb" style="height:' + (100 * x.spent / max) + '%;background:' + SPENT_C + '"></div>' +
      '<div class="cb" style="height:' + (100 * x.income / max) + '%;background:' + INCOME_C + '"></div></div>' +
      '<div class="xl">' + monthName(x.m) + '</div></div>').join('') + '</div><div class="ftip" id="ftip"></div></div>' +
    '<details class="ftable"><summary>Show as table</summary><table><tr><th>Month</th><th>Spent</th><th>Income</th></tr>' +
    m.months.map(x => '<tr><td>' + monthName(x.m) + '</td><td>' + rs(x.spent) + '</td><td>' + rs(x.income) + '</td></tr>').join('') +
    '</table></details></section>';
  // upcoming recurring bills
  h += '<section class="panel"><div class="phead"><div class="ptitle">Upcoming bills</div><span class="muted">' + m.bills.length + ' saved</span></div>' +
    (m.bills.length ? m.bills.map(b => '<div class="up"><div class="date"><b>' + new Date(b.due + 'T00:00').getDate() + '</b><span>' +
        new Date(b.due + 'T00:00').toLocaleDateString([], {month: 'short'}) + '</span></div><div style="flex:1;min-width:0"><div class="ft">' + esc(b.name) +
        (b.paid ? ' <span class="paid">&#10003; Paid this month</span>' : '') +
        '</div><div class="fs">' + (b.in === 0 ? 'Due today' : b.in === 1 ? 'Due tomorrow' : 'Next in ' + b.in + ' days') + ' &middot; every month on day ' + b.day +
        '</div></div><div class="amt">' + rs(b.amount) + '</div></div>').join('')
      : '<div class="muted">No bills yet. Say &ldquo;add a bill rent 8000 on the 5th&rdquo;.</div>') + '</section></div>';
  // categories and recent spending (as before)
  h += '<div class="f2"><section class="panel"><div class="phead"><div class="ptitle">By category</div><span class="muted">this month</span></div>' +
    (m.cats.length ? m.cats.map(c => item(c[0], rs(c[1]))).join('') : empty('nothing logged')) + '</section>' +
    '<section class="panel"><div class="phead"><div class="ptitle">Recent spending</div></div>' +
    (m.recent.length ? m.recent.map(r => item(r[2] || r[1], rs(r[0]))).join('') : empty('nothing logged')) + '</section></div>';
  $('v-money').innerHTML = h;
  const chart = $('fchart'), tip = $('ftip');   // hover: one tooltip per month group
  chart.querySelectorAll('.cg').forEach(g => {
    g.onmouseenter = () => { tip.innerHTML = g.dataset.t.split(' | ').map((s, i) => i ? s : '<b>' + s + '</b>').join('<br>');
      tip.style.display = 'block'; const r = g.getBoundingClientRect(), c = chart.getBoundingClientRect();
      tip.style.left = Math.min(c.width - 150, Math.max(0, r.left - c.left + r.width / 2 - 75)) + 'px'; g.classList.add('hov'); };
    g.onmouseleave = () => { tip.style.display = 'none'; g.classList.remove('hov'); };
  });
}
async function jdone(id) { await fetch('/journal_done/' + id, {method: 'POST'}); slow(); }
// ---------- Notes & Knowledge tab (mock-up's note tab; replaces the old Journal list, which is now the "Today" folder) ----------
const NB = [['all', 'All'], ['today', "Today's journal"], ['notes', 'Notes'], ['journal', 'Journal archive'], ['briefings', 'Briefings'], ['research', 'Research'], ['memory', 'Memory']];
const NB_IC = {all: 'M4 6h16M4 12h16M4 18h10', today: 'M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11',
               notes: 'M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h5', journal: 'M4 5h16v14H4zM4 9h16M9 13h6',
               briefings: 'M4 6l8 6 8-6M4 6h16v12H4z', research: 'M10.5 4a6.5 6.5 0 1 0 0 13a6.5 6.5 0 1 0 0-13zM20 20l-4.8-4.8', memory: 'M12 3a6 6 0 0 1 4 10.5V17H8v-3.5A6 6 0 0 1 12 3zM9 21h6'};
let nbFolder = 'all', nbData = null, nbKey = '', nbTimer = null, nbOpen = {};
async function loadNotes() {
  try { nbData = await (await fetch('/notes?q=' + encodeURIComponent($('nb-q').value.trim()))).json(); } catch (e) { return; }
  drawNotes();
}
function nbPick(f) { nbFolder = f; nbKey = ''; drawNotes(); }
function nbToggle(k) { nbOpen[k] = !nbOpen[k]; nbKey = ''; drawNotes(); }
function hl(s, q) {   // escape, then highlight the search words
  const e = esc(s);
  if (!q) return e;
  const words = q.split(/\\s+/).filter(Boolean).map(w => esc(w).replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&'));
  return words.length ? e.replace(new RegExp('(' + words.join('|') + ')', 'gi'), '<mark>$1</mark>') : e;
}
const nbDate = s => !s ? '' : new Date(s.length === 10 ? s + 'T00:00' : s).toLocaleDateString([], {day: 'numeric', month: 'short', year: 'numeric'});
function drawNotes() {
  if (!nbData) return;
  const q = $('nb-q').value.trim(), ql = q.toLowerCase(), j = (lastData || {}).journal || {today: [], carried: []};
  const today = j.today.concat(j.carried.filter(e => !j.today.some(t => t.id === e.id)))
    .filter(e => !ql || (e.text || '').toLowerCase().includes(ql));
  const lists = {};
  ['notes', 'journal', 'briefings', 'research', 'memory'].forEach(k => lists[k] = (nbData[k] || []).map((x, i) => Object.assign({key: k + i}, x)));
  lists.all = [].concat(lists.notes, lists.briefings, lists.research, lists.memory, lists.journal).sort((a, b) => (b.date || '').localeCompare(a.date || ''));
  const counts = {today: today.length};
  Object.keys(lists).forEach(k => counts[k] = lists[k].length);
  const key = JSON.stringify([nbData, today, nbFolder, q]);
  if (key === nbKey) return;   // nothing changed: keep the page as it is
  nbKey = key;
  $('nb-side').innerHTML = NB.map(([k, name]) => '<div class="sitem' + (k === nbFolder ? ' on' : '') + '" onclick="nbPick(\\'' + k + '\\')">' +
    '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' +
    NB_IC[k] + '"/></svg>' + name + '<span class="n">' + counts[k] + '</span></div>').join('');
  $('nb-title').textContent = NB.find(f => f[0] === nbFolder)[1];
  $('nb-count').textContent = counts[nbFolder] + (q ? ' matching “' + q + '”' : ' items') + (nbFolder === 'today' ? ' · tap a task to mark it done' : '');
  if (nbFolder === 'today') {
    const sym = e => e.status === 'done' ? '✕' : e.status === 'migrated' ? '>' : e.status === 'dropped' ? '×' : e.kind === 'event' ? '○' : e.kind === 'note' ? '–' : '•';
    $('nb-list').innerHTML = today.length ? today.map(e => { const tap = e.kind === 'task' && e.status === 'open';
      return '<div class="item' + (tap ? ' tk" onclick="jdone(' + e.id + ')' : '') + '"><span>' + sym(e) + ' ' + (e.priority ? '* ' : '') +
        hl(e.text, q) + '</span><span class="when">' + e.kind + '</span></div>'; }).join('')
      : empty(q ? 'nothing matches' : 'nothing logged today. Say "journal" to add to it.');
    return;
  }
  const items = lists[nbFolder];
  $('nb-list').innerHTML = items.length ? '<div class="ncards">' + items.map(x => '<div class="ncard' + (nbOpen[x.key] ? ' open' : '') +
      '" onclick="nbToggle(\\'' + x.key + '\\')"><div class="nt">' + hl(x.title, q) + '</div>' + (x.text && x.text !== x.title ? '<div class="nx">' + hl(x.text, q) + '</div>' : '') +
      (nbOpen[x.key] && x.links && x.links.length ? '<div class="nlinks">Sources: ' + x.links.map(l => '<a href="' + escA(l.uri) +
        '" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">' + esc(l.title) + '</a>').join('') + '</div>' : '') +
      '<div class="ntags">' + x.tags.filter(Boolean).map(t => '<span class="ntag">' + esc(t) + '</span>').join('') +
      '<span class="when" style="margin-left:auto">' + nbDate(x.date) + '</span></div></div>').join('') + '</div>'
    : empty(q ? 'nothing matches “' + esc(q) + '”' : {notes: 'No notes yet. Say "take a note" or use the mic button.', briefings: 'No saved briefings yet.',
        research: 'No research yet. Say "research about coffee" or "what to look for when buying a trimmer".',
        memory: 'Nothing remembered yet. Say "remember that ...".', journal: 'The journal is empty.', all: 'Nothing here yet.'}[nbFolder]);
}
$('nb-q').oninput = () => { clearTimeout(nbTimer); nbTimer = setTimeout(loadNotes, 250); };
document.querySelector('.tab[data-t="jrnl"]').addEventListener('click', loadNotes);

let calOff = 0, lastData = null;   // calOff: months away from this month
const dkey = d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
const pd = s => s.length === 10 ? new Date(s + 'T00:00') : new Date(s);   // all-day dates are local, not UTC
function calMove(n) { calOff += n; if (lastData) drawToday(lastData); }
// every dated thing: tasks are deadlines (red dot), reminders and Google events are milestones (yellow dot)
function dated(d) {
  return d.tasks.filter(t => t.due).map(t => ({d: new Date(t.due), s: t.title, c: 'dl'}))
    .concat(d.reminders.map(r => ({d: new Date(r.due), s: (r.text === 'Your time is up.' ? 'Timer' : r.text), c: 'ms'})))
    .concat((d.cal || {events: []}).events.map(e => ({d: pd(e.start), s: e.title, c: 'ms', allday: !e.timed})))
    .sort((a, b) => a.d - b.d);
}
// ---------- Calendar & Radar tab (from the user's mock-up). Holidays stay off the dashboard (user's choice) ----------
const escA = s => esc(s).replace(/"/g, '&quot;');   // for title="..." attributes
let cOff = 0, cSel = null;                          // months away from this month; the day you clicked
function cMove(n) { cOff = n === 0 ? 0 : cOff + n; cSel = null; if (lastData) drawCal(lastData); }
function cPick(k) { cSel = cSel === k ? null : k; if (lastData) drawCal(lastData); }
const KIND = {dl: 'Deadline', rm: 'Reminder', gc: 'Google event'};
const WX = {Clear: '☀️', Clouds: '☁️', Rain: '\U0001F327️', Drizzle: '\U0001F326️',
            Thunderstorm: '⛈️', Snow: '❄️'};   // anything else (haze, mist, smoke): a faded cloud (fog emoji isn't in every font)
function calItems(d) {   // deadlines (open tasks with a due date), reminders, Google events
  return d.tasks.filter(t => t.due).map(t => ({d: new Date(t.due), s: t.title, c: 'dl'}))
    .concat(d.reminders.map(r => ({d: new Date(r.due), s: (r.text === 'Your time is up.' ? 'Timer' : r.text), c: 'rm'})))
    .concat((d.cal || {events: []}).events.map(e => ({d: pd(e.start), s: e.title, c: 'gc', allday: !e.timed})))
    .sort((a, b) => a.d - b.d);
}
const timeOf = e => e.allday ? 'all day' : (e.c === 'dl' && e.d.getHours() === 23 && e.d.getMinutes() === 59) ? 'end of day'
  : e.d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
function drawCal(d) {
  const now = new Date(), today = dkey(now), items = calItems(d), by = {};
  items.forEach(e => (by[dkey(e.d)] = by[dkey(e.d)] || []).push(e));
  // 1. month grid with event chips
  const first = new Date(now.getFullYear(), now.getMonth() + cOff, 1);
  const weeks = Math.ceil((first.getDay() + new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate()) / 7);
  let h = '<div class="phead"><div><div class="ptitle">' + first.toLocaleDateString([], {month: 'long', year: 'numeric'}) +
    '</div><div class="psub">Deadlines, reminders and Google events</div></div><div class="hr"><span class="nav" onclick="cMove(-1)">&lsaquo;</span>' +
    '<span class="chip" style="cursor:pointer" onclick="cMove(0)">Today</span><span class="nav" onclick="cMove(1)">&rsaquo;</span></div></div><div class="mgrid">';
  ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].forEach(w => h += '<div class="wd">' + w + '</div>');
  for (let i = 0; i < weeks * 7; i++) {
    const day = new Date(first.getFullYear(), first.getMonth(), 1 - first.getDay() + i), k = dkey(day), dl = by[k] || [];
    h += '<div class="mc' + (day.getMonth() !== first.getMonth() ? ' out' : '') + (k === today ? ' today' : '') + (k === cSel ? ' sel' : '') +
      '" data-k="' + k + '" onclick="cPick(this.dataset.k)"><div class="n">' + day.getDate() + '</div>' +
      dl.slice(0, 2).map(e => '<span class="ev ' + e.c + '" title="' + escA(e.s) + '">' + esc(e.s) + '</span>').join('') +
      (dl.length > 2 ? '<span class="ev more">+' + (dl.length - 2) + ' more</span>' : '') + '</div>';
  }
  h += '</div><div class="legend2"><i class="dl"></i>Deadline<i class="rm"></i>Reminder<i class="gc"></i>Google event</div>';
  if (cSel) {
    const sl = by[cSel] || [];
    h += '<div class="daybox"><div class="top"><span>' + new Date(cSel + 'T00:00').toLocaleDateString([], {weekday: 'long', month: 'short', day: 'numeric'}) +
      '</span><span>' + sl.length + ' item' + (sl.length === 1 ? '' : 's') + '</span></div>' + (sl.length ? sl.map(e =>
        '<div class="dayitem"><i class="' + e.c + '"></i>' + esc(e.s) + '<span class="when">' + timeOf(e) + '</span></div>').join('')
        : '<div class="muted" style="margin-top:8px">Nothing on this day.</div>') + '</div>';
  }
  $('c-month').innerHTML = h;
  // 2. radar: the next 14 days; a task's bar runs from today to its deadline, events and reminders are pins on their day
  const DAYS = 14, t0 = new Date(now.toDateString());
  let r = '<div class="tl">';
  for (let i = 0; i < DAYS; i++) {
    const x = new Date(t0.getFullYear(), t0.getMonth(), t0.getDate() + i);
    r += '<div class="th' + (i === 0 ? ' now' : '') + '">' + (i === 0 ? 'Today' : x.toLocaleDateString([], {weekday: 'short'}).slice(0, 2) + ' ' + x.getDate()) + '</div>';
  }
  const rows = items.filter(e => dayNum(e.d) < DAYS && (e.c === 'dl' || dayNum(e.d) >= 0)).slice(0, 10);
  rows.forEach((e, i) => {
    const n = dayNum(e.d), row = 'grid-row:' + (i + 2) + ';';
    r += e.c === 'dl'
      ? '<div class="tbar" style="' + row + 'grid-column:1 / span ' + (Math.max(n, 0) + 1) + '" title="' + escA(e.s) + '">' +
        (n < 0 ? 'Overdue: ' : '') + esc(e.s) + '</div>'
      : n > DAYS - 5   // near the right edge: end the label at the day instead of starting there, so it isn't cut off
        ? '<div class="pin" style="' + row + 'grid-column:1 / ' + (n + 2) + ';text-align:right" title="' + escA(e.s) + '">' +
          esc(e.s) + ' <span class="muted">' + timeOf(e) + '</span><i class="' + e.c + '" style="margin:0 0 0 6px"></i></div>'
        : '<div class="pin" style="' + row + 'grid-column:' + (n + 1) + ' / -1" title="' + escA(e.s) + '"><i class="' + e.c + '"></i>' +
          esc(e.s) + ' <span class="muted">' + timeOf(e) + '</span></div>';
  });
  $('c-radar').innerHTML = rows.length ? r + '</div>' : '<div class="muted">Nothing due in the next two weeks.</div>';
  // 3. weather: now + 5-day forecast (cached 3 hours on the server)
  const f = d.forecast, w = d.weather;
  $('c-wx').innerHTML = '<div class="phead"><div class="ptitle">' + esc((f || w || {}).city || 'Weather') + '</div><span class="muted">5-day forecast</span></div>' +
    (w ? '<div class="wxnow"><span class="t">' + w.temp + '&deg;</span><span class="muted">' + esc(cap(w.desc)) + ' &middot; feels ' + w.feels +
         '&deg; &middot; humidity ' + w.humidity + '%</span></div>' : '') +
    (f && f.days.length ? '<div class="wx5">' + f.days.map(x => '<div title="' + escA(cap(x.desc)) + '"><div class="muted">' +
        (x.date === today ? 'Today' : new Date(x.date + 'T00:00').toLocaleDateString([], {weekday: 'short'})) + '</div><div class="ic">' +
        (WX[x.main] || '<span style="opacity:.5">\u2601\ufe0f</span>') + '</div><div>' + x.hi + '&deg; <span class="lo">' + x.lo + '&deg;</span></div></div>').join('') + '</div>'
      : '<div class="muted">No forecast yet. It needs the OpenWeather key and internet, and refreshes every 3 hours.</div>');
  // 4. upcoming: everything in the next 30 days
  const up = items.filter(e => dayNum(e.d) >= 0 && dayNum(e.d) <= 30).slice(0, 8);
  $('c-up').innerHTML = up.length ? up.map(e => '<div class="up"><div class="date"><b>' + e.d.getDate() + '</b><span>' +
      e.d.toLocaleDateString([], {month: 'short'}) + '</span></div><div><div class="ft">' + esc(e.s) + '</div><div class="fs"><i class="' + e.c +
      '" style="width:6px;height:6px;border-radius:50%;display:inline-block;margin-right:6px"></i>' + KIND[e.c] + ' &middot; ' +
      e.d.toLocaleDateString([], {weekday: 'short'}) + ', ' + timeOf(e) + '</div></div></div>').join('')
    : '<div class="muted">Nothing in the next 30 days.</div>';
}
const SHIFT = {high: -3, medium: 0, low: 3};   // same ranking as task_rank in FRIDAY.py
const dayNum = x => Math.round((new Date(x.toDateString()) - new Date(new Date().toDateString())) / 864e5);
const dueText = t => { if (!t.due) return 'Flexible'; const n = dayNum(new Date(t.due));
  return n < 0 ? 'Overdue' : n === 0 ? 'Due today' : n === 1 ? 'Due tomorrow' : 'Due in ' + n + ' days'; };
const shortDate = s => s ? pd(s).toLocaleDateString([], {month: 'short', day: 'numeric'}) : '';
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : '';
const TIER = {1: 'Quick', 2: 'Medium', 3: 'Assignment', 4: 'Family'};   // Mofo tiers T1-T4
const tierTag = t => '<span class="tier t' + (t || 2) + '" title="Tier ' + (t || 2) + ': ' + TIER[t || 2] + '">T' + (t || 2) + '</span>';
const SRC_DOT = {whatsapp: '#5fc27e', gmail: '#7fb0de', email: '#7fb0de', note: '#d98a74', 'voice note': '#e0b84a'};
function kindOf(title) {   // label for the Coming Up radar
  const t = title.toLowerCase();
  for (const [k, words] of [['Birthday', ['birthday', 'bday']], ['Exam', ['exam', 'test', 'quiz', 'midterm', 'viva']],
       ['Interview', ['interview']], ['Meeting', ['meeting', 'call', 'review']], ['Trip', ['trip', 'travel', 'flight', 'train']],
       ['Holiday', ['holiday', 'vacation']]])
    if (words.some(w => t.includes(w))) return k;
  return 'Event';
}
let selDay = null, focusMode = 'smart';
function pickDay(k) { selDay = k; if (lastData) drawToday(lastData); }
document.querySelectorAll('#t-seg button').forEach(b => b.onclick = () => {
  focusMode = b.dataset.m;
  document.querySelectorAll('#t-seg button').forEach(x => x.classList.toggle('on', x === b));
  if (lastData) drawToday(lastData);
});
$('t-add').addEventListener('keydown', e => { if (e.key === 'Enter') addTask(); });
$('tk-add').addEventListener('keydown', e => { if (e.key === 'Enter') addTask('tk-add', 'tk-add-msg'); });
async function addTask(boxId, msgId) {   // the Add box on Today and the one on the Tasks tab
  const box = $(boxId || 't-add'), msg = $(msgId || 't-add-msg'), text = box.value.trim();
  if (!text) return;
  msg.textContent = 'Adding...';
  try {
    const r = await (await fetch('/add_tasks', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                                  body: JSON.stringify({text: text})})).json();
    msg.textContent = !r.ok ? "Couldn't add that right now." :
      r.saved ? 'Added ' + r.saved + ' task' + (r.saved > 1 ? 's' : '') + '.' : 'Already in your tasks.';
    if (r.ok) box.value = '';
  } catch (e) { msg.textContent = "Couldn't reach FRIDAY."; }
  slow();
}
// ---------- shared task rows (Today's Focus and the Tasks tab) ----------
const rankT = t => (t.due ? (new Date(t.due) - new Date()) / 864e5 : 7) + (SHIFT[t.priority] || 0);
const scoreT = t => Math.round(Math.max(1, Math.min(99, 90 - rankT(t) * 7)));
function sortTasks(list, mode) {
  const order = {smart: (a, b) => rankT(a) - rankT(b),
                 soon: (a, b) => (a.due ? new Date(a.due) : 9e15) - (b.due ? new Date(b.due) : 9e15),
                 quick: (a, b) => ((a.tier || 2) - (b.tier || 2)) || (rankT(a) - rankT(b))}[mode];   // T1 first
  return list.slice().sort(order);
}
const focusRow = t => '<div class="frow"><div class="chk" title="mark done" onclick="done(' + t.id + ')"></div><div><div class="ft">' +
  tierTag(t.tier) + esc(t.title) + '</div><div class="fs">' + dueText(t) + ' &middot; ' + cap(t.priority) + ' importance &middot; ' +
  TIER[t.tier || 2] + '</div></div><span class="score">Score ' + scoreT(t) + '</span></div>';
// ---------- Tasks tab: lists on the left, the chosen list on the right ----------
const SVG = p => '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + p + '</svg>';
const TK_LISTS = [
  ['inbox', 'Inbox', SVG('<path d="M3 13h5l2 3h4l2-3h5"/><path d="M5 5h14l2 8v6H3v-6z"/>'), t => true],
  ['priority', 'Priority', SVG('<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>'), t => t.priority === 'high'],
  ['t1', 'Quick wins', SVG('<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>'), t => (t.tier || 2) === 1],
  ['t3', 'Assignments', SVG('<path d="M4 4h12l4 4v12H4z"/><path d="M8 12h8M8 16h5"/>'), t => (t.tier || 2) === 3],
  ['t4', 'Family', SVG('<path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/>'), t => (t.tier || 2) === 4],
  ['done', 'Completed', SVG('<path d="M20 6 9 17l-5-5"/>'), null],
];
let tkList = 'inbox', tkMode = 'smart';
document.querySelectorAll('#tk-seg button').forEach(b => b.onclick = () => {
  tkMode = b.dataset.m;
  document.querySelectorAll('#tk-seg button').forEach(x => x.classList.toggle('on', x === b));
  if (lastData) drawTasks(lastData);
});
function pickList(k) { tkList = k; if (lastData) drawTasks(lastData); }
function drawTasks(d) {
  const doneList = d.done_tasks || [];
  $('tk-total').textContent = '(' + d.tasks.length + ')';
  $('tk-side').innerHTML = TK_LISTS.map(([k, name, icon, keep]) => '<div class="sitem' + (k === tkList ? ' on' : '') +
    '" onclick="pickList(\\'' + k + '\\')">' + icon + name + '<span class="n">' + (keep ? d.tasks.filter(keep).length : doneList.length) +
    '</span></div>').join('');
  const [, name, , keep] = TK_LISTS.find(l => l[0] === tkList);
  $('tk-title').textContent = tkList === 'inbox' ? "Today's Focus" : name;
  $('tk-seg').style.display = keep ? '' : 'none';
  if (!keep) {   // Completed: the last 20 done tasks, newest first
    $('tk-count').textContent = doneList.length ? doneList.length + ' recent' : '';
    $('tk-list').innerHTML = doneList.length ? doneList.map(t => '<div class="frow donerow"><div class="chk"></div><div><div class="ft">' +
      tierTag(t.tier) + esc(t.title) + '</div><div class="fs">' + cap(t.priority) + ' importance &middot; ' + TIER[t.tier || 2] +
      '</div></div></div>').join('') : '<div class="muted">Nothing completed yet.</div>';
    return;
  }
  const list = sortTasks(d.tasks.filter(keep), tkMode);
  $('tk-count').textContent = list.length + ' open';
  $('tk-list').innerHTML = list.length ? list.map(focusRow).join('') : '<div class="muted">Nothing here.</div>';
}
// ---------- voice notes: record in the browser as 16 kHz WAV, send to FRIDAY ----------
let rec = null, recTimer = null;
const MIC_ICON = $('mic').innerHTML;
function toast(text, ms) {
  const t = $('toast'); t.textContent = text; t.style.display = 'block';
  clearTimeout(t.hide); if (ms) t.hide = setTimeout(() => t.style.display = 'none', ms);
}
async function micClick() {
  if (rec) return stopRec();
  // phones on http://<pc-ip>:5000 are not a "secure page", so the browser blocks the mic: pick/record a file instead
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { $('vn-file').click(); return; }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio: true});
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const source = ctx.createMediaStreamSource(stream), proc = ctx.createScriptProcessor(4096, 1, 1), chunks = [];
    proc.onaudioprocess = e => chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
    source.connect(proc); proc.connect(ctx.destination);
    rec = {stream: stream, ctx: ctx, proc: proc, chunks: chunks, t0: Date.now()};
    $('mic').classList.add('rec');
    const tick = () => { $('mic').innerHTML = MIC_ICON + '<span class="secs">' + Math.round((Date.now() - rec.t0) / 1000) + 's</span>'; };
    tick(); recTimer = setInterval(tick, 500);
    toast('Recording... tap the mic again to send.');
  } catch (e) { $('vn-file').click(); }
}
function stopRec() {
  const r = rec; rec = null; clearInterval(recTimer);
  $('mic').classList.remove('rec'); $('mic').innerHTML = MIC_ICON;
  r.proc.disconnect(); r.stream.getTracks().forEach(t => t.stop());
  const wav = toWav(r.chunks, r.ctx.sampleRate); r.ctx.close();
  if ((Date.now() - r.t0) < 800) { toast('Too short. Tap, speak, then tap again.', 3000); return; }
  uploadVoice(wav, 'audio/wav');
}
function toWav(chunks, rate) {   // mono 16-bit PCM at 16 kHz: small, and every speech engine reads it
  const target = 16000, ratio = rate / target;
  const len = chunks.reduce((n, c) => n + c.length, 0), all = new Float32Array(len);
  let o = 0; chunks.forEach(c => { all.set(c, o); o += c.length; });
  const n = Math.floor(len / ratio), v = new DataView(new ArrayBuffer(44 + n * 2));
  const w = (p, s) => { for (let i = 0; i < s.length; i++) v.setUint8(p + i, s.charCodeAt(i)); };
  w(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); w(8, 'WAVE'); w(12, 'fmt '); v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, target, true); v.setUint32(28, target * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const s = Math.max(-1, Math.min(1, all[Math.floor(i * ratio)]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([v], {type: 'audio/wav'});
}
async function uploadVoice(blob, type) {
  toast('Saving your voice note...');
  try {
    const r = await (await fetch('/voice_note', {method: 'POST', headers: {'Content-Type': type || 'audio/mpeg'}, body: blob})).json();
    toast(r.note ? 'Saved to your journal: ' + r.note + (r.incoming ? '  ' + r.incoming + ' possible task' + (r.incoming > 1 ? 's' : '') +
                   ' in Incoming (Accept or Ignore): ' + r.titles.join(', ') + '.' : '') + (r.ok ? '' : '  (Could not check it for tasks right now.)')
          : "Couldn't make out that recording. It's kept in FRIDAY's voice_notes folder.", 9000);
  } catch (e) { toast("Couldn't reach FRIDAY.", 5000); }
  slow();
}
const BRIEF_DOT = {'Gmail': '#7fb0de', 'Second Gmail': '#c48cdc', 'LinkedIn': '#5b9bd5', 'Instagram': '#e86aa0',
                   'WhatsApp': '#5fc27e', 'Other': '#8d897e'};
const srcPill = s => '<span class="src"><i style="background:' + (BRIEF_DOT[s] || '#8d897e') + '"></i>' + esc(s) + '</span>';
function drawBrief(b) {
  const m = b && b.mail, chats = (b && b.whatsapp) || [];
  $('t-brief-btn').style.display = (m && m.today) ? 'none' : '';      // made today already: no button, no extra Gemini call
  $('t-brief-day').textContent = m ? (m.today ? 'Made today' : 'Last made ' + shortDate(m.day)) + (m.count ? ' · ' + m.count + ' emails' : '') : '';
  let h = '';
  if (m) {
    h += '<div class="bsum">' + esc(m.spoken) + '</div>';
    h += (m.sections || []).map(s => '<div class="bsrc">' + srcPill(s.source) + '<ul>' +
      s.points.map(p => '<li>' + esc(p) + '</li>').join('') + '</ul></div>').join('');
  } else {
    h += '<div class="muted">Not made yet today. Say good morning to FRIDAY, or tap Brief me (uses 1 Gemini request).</div>';
  }
  h += chats.map(c => '<div class="bsrc">' + srcPill('WhatsApp') + ' <span class="muted">' + esc(c.chat) + '</span><div class="wa">' +
    esc(c.summary) + '</div></div>').join('');
  $('t-brief').innerHTML = h;
}
async function makeBrief() {
  const btn = $('t-brief-btn'); btn.disabled = true; btn.textContent = 'Briefing...';
  try {
    const r = await (await fetch('/briefing', {method: 'POST'})).json();
    toast({ok: 'Briefing ready.' + (r.new_tasks ? ' ' + r.new_tasks + ' possible task(s) added to Incoming.' : ''),
           empty: 'No email yesterday.', no_google: 'Google is not connected. Run the Google setup on the PC.',
           no_ai: "Couldn't summarize right now (Gemini busy). Try again later.", error: "Couldn't read your inbox."}[r.status]
          || "Couldn't make the briefing.", 6000);
  } catch (e) { toast("Couldn't reach FRIDAY.", 5000); }
  btn.disabled = false; btn.textContent = 'Brief me';
  slow();
}
// ---------- Errors tab (self-repair stage 1): read-only, everything here was redacted when it was logged ----------
const openErr = {};   // which tracebacks you expanded, so the 5-second refresh doesn't close them
function diffHtml(diff) {   // red/green lines, still escaped
  return (diff || '').split('\\n').map(l => {   // \\n: this page is a normal Python string
    const c = l.startsWith('@@') ? 'dl-hunk' : l.startsWith('+') && !l.startsWith('+++') ? 'dl-add' :
              l.startsWith('-') && !l.startsWith('---') ? 'dl-del' : '';
    return c ? '<span class="' + c + '">' + esc(l) + '</span>' : esc(l);
  }).join('\\n');
}
function fixHtml(sig, pats) {   // the newest proposal for this error (stage 2: review only, no Apply yet)
  const mine = pats.filter(p => p.signature === sig);
  if (!mine.length) return '';
  const p = mine[0], key = 'fix' + p.id;
  const st = {proposed: ['ok', 'Ready to review', 'Say "apply the fix" at the PC to apply it (you\\'ll be asked for a spoken yes).'],
              applied: ['ok', 'Applied', 'Backup: ' + p.backup + '. Restart FRIDAY to use it. Say "undo the last fix" to put it back.'],
              undone: ['no', 'Undone', 'The code from before this fix was put back.'],
              failed: ['no', 'Smoke test failed', 'Why: ' + p.reason + '. The old code was restored.'],
              stale: ['no', 'Stale', 'Why: ' + p.reason + '. Say "fix it" for a new proposal.'],
              rejected: ['no', 'Rejected', 'Why rejected: ' + p.reason]}[p.status] || ['no', p.status, ''];
  const ok = p.status !== 'rejected';
  return '<div class="fix"><div class="top"><span class="pill ' + st[0] + '">' + esc(st[1]) + '</span>' +
    '<span class="fs">' + esc(p.file) + ' &middot; ' + esc(p.function) + (p.model === 'local' ? ' &middot; local model' : '') + '</span>' +
    '<span class="when" style="margin-left:auto">Proposal ' + mine.length + ' of 3</span></div>' +
    '<div class="em">' + esc(p.explanation) + '</div><div class="fs">' + esc(st[2]) + '</div>' +
    (ok ? '<div class="ba"><div><div class="lbl">Before</div><pre>' + esc(p.before) + '</pre></div>' +
          '<div><div class="lbl">After</div><pre>' + esc(p.after) + '</pre></div></div>' : '') +
    '<details data-sig="' + key + '" ontoggle="openErr[this.dataset.sig] = this.open"' + (openErr[key] ? ' open' : '') +
    '><summary>' + (ok ? 'Diff' : 'What the AI sent') + '</summary><pre>' + diffHtml(p.diff) + '</pre></details></div>';
}
function historyHtml(fx) {   // every apply and undo, newest first
  return fx.length ? '<div class="grp">Fix history</div>' + fx.map(f => '<div class="item"><div><b>' + esc(f.action) + '</b> ' +
    esc(f.function) + ' in ' + esc(f.file) + ' &middot; ' + esc(f.result) + '</div><div class="when">' +
    esc(f.time.replace('T', ' ')) + (f.backup ? ' &middot; backup ' + esc(f.backup) : '') + '</div></div>').join('') : '';
}
function drawErrors(errs, pats, fx) {
  const b = $('ebadge'), total = errs.reduce((n, e) => n + e.count, 0);
  b.textContent = total > 99 ? '99+' : total; b.style.display = total ? 'flex' : 'none';
  $('v-err').innerHTML = errs.length ? '<div class="grp">Errors, newest first</div>' + errs.map(e =>
    '<div class="errc"><div class="top"><span class="ek">' + esc(e.kind) + '</span><span>' + esc(e.feature) + '</span>' +
    '<span class="when" style="margin-left:auto">×' + e.count + ' &middot; ' + esc(e.time.slice(0, 16).replace('T', ' ')) + '</span></div>' +
    '<div class="em">' + esc(e.message) + '</div><div class="fs">' + esc(e.file) + ':' + e.line + ' in ' + esc(e.function) +
    ' &middot; ' + esc(e.place) + (e.command ? ' &middot; you said &ldquo;' + esc(e.command) + '&rdquo;' : '') + '</div>' +
    '<details data-sig="' + esc(e.signature).replace(/"/g, '&quot;') + '" ontoggle="openErr[this.dataset.sig] = this.open"' +
    (openErr[e.signature] ? ' open' : '') + '><summary>Traceback</summary><pre>' + esc(e.traceback) + '</pre></details>' + fixHtml(e.signature, pats) + '</div>').join('') + historyHtml(fx)
    : empty('No errors logged. Say or type "test crash" to try it.') + historyHtml(fx);
}
async function sugg(id, act) { await fetch('/suggestion/' + id + '/' + act, {method: 'POST'}); slow(); }

function drawToday(d) {
  const now = new Date(), today = dkey(now);
  selDay = selDay || today;
  // 1. calendar card
  const ev = dated(d), marks = {};
  ev.forEach(e => { const k = dkey(e.d); (marks[k] = marks[k] || {})[e.c] = 1; });
  const first = new Date(now.getFullYear(), now.getMonth() + calOff, 1);
  const ndays = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
  let h = '<div class="phead"><div><div class="ptitle">' + first.toLocaleDateString([], {month: 'long', year: 'numeric'}) +
    '</div><div class="psub">Timeline &amp; Deadlines</div></div><div class="hr"><span class="nav" onclick="calMove(-1)">&lsaquo;</span>' +
    (d.weather ? '<span class="chip"><span class="city">' + esc(d.weather.city) + ' &middot; </span>' + d.weather.temp + '&deg;</span>' : '') +
    '<span class="nav" onclick="calMove(1)">&rsaquo;</span></div></div><div class="cal2">';
  ['S', 'M', 'T', 'W', 'T', 'F', 'S'].forEach(w => h += '<div class="wd">' + w + '</div>');
  for (let i = 0; i < first.getDay(); i++) h += '<div></div>';
  for (let n = 1; n <= ndays; n++) {
    const k = dkey(new Date(first.getFullYear(), first.getMonth(), n)), m = marks[k] || {};
    h += '<div class="dd' + (k === today ? ' today' : '') + (k === selDay && k !== today ? ' sel' : '') + '" onclick="pickDay(\\'' + k + '\\')">' + n +
      '<div class="dots2">' + ['dl', 'ms'].filter(c => m[c]).map(c => '<i class="' + c + '"></i>').join('') + '</div></div>';
  }
  h += '</div><div class="legend2"><i class="dl"></i>Deadline<i class="ms"></i>Milestone</div>';
  const sel = new Date(selDay + 'T00:00'), dayItems = ev.filter(e => dkey(e.d) === selDay);
  h += '<div class="daybox"><div class="top"><span>' + sel.toLocaleDateString([], {weekday: 'short', month: 'short', day: 'numeric'}) +
    (selDay === today ? ' &ndash; Today' : '') + '</span><span>' + dayItems.length + ' item' + (dayItems.length === 1 ? '' : 's') + '</span></div>' +
    (dayItems.length ? dayItems.map(e => '<div class="dayitem"><i class="' + e.c + '"></i>' + esc(e.s) +
      (e.allday ? '' : '<span class="when">' + e.d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) + '</span>') + '</div>').join('')
      : '<div class="muted" style="margin-top:8px">Nothing on this day.</div>') + '</div>';
  $('t-cal').innerHTML = h;
  // 2. organize: incoming suggestions
  const inc = d.incoming || [];
  $('t-inc-n').textContent = inc.length ? inc.length + ' incoming' : '';
  $('t-inc').innerHTML = inc.length ? inc.map(s => '<div class="sug"><div class="top"><span class="src"><i style="background:' +
      (SRC_DOT[(s.source || '').toLowerCase()] || '#8d897e') + '"></i>' + esc(s.source) + '</span><span>' +
      (s.due ? 'Due ' + shortDate(s.due) + ' &middot; ' : '') + cap(s.priority) + '</span></div><div class="txt">' +
      tierTag(s.tier) + (s.detail ? '<b>' + esc(s.detail) + ':</b> ' : '') + esc(s.title) + '</div><div class="acts"><button class="btn ghost" onclick="sugg(' +
      s.id + ',\\'ignore\\')">Ignore</button><button class="btn" onclick="sugg(' + s.id + ',\\'accept\\')">Accept</button></div></div>').join('')
    : '<div class="muted" style="margin-top:12px">Nothing incoming. Tasks FRIDAY spots in your WhatsApp chats land here.</div>';
  // 3. today's focus
  const focus = sortTasks(d.tasks, focusMode).slice(0, 6);
  $('t-focus').innerHTML = focus.length ? focus.map(focusRow).join('') : '<div class="muted">Nothing to do. Enjoy it.</div>';
  // 4. coming up radar: Google events, and task deadlines 3+ days away, next 60 days
  const radar = (d.cal || {events: []}).events.map(e => ({d: pd(e.start), s: e.title, k: kindOf(e.title)}))
    .concat(d.tasks.filter(t => t.due && dayNum(new Date(t.due)) >= 3).map(t => ({d: new Date(t.due), s: t.title, k: 'Deadline'})))
    .filter(e => dayNum(e.d) >= 0 && dayNum(e.d) <= 60).sort((a, b) => a.d - b.d).slice(0, 6);
  $('t-radar').innerHTML = radar.length ? radar.map(e => { const n = dayNum(e.d);
      return '<div class="rad"><div><div class="k">' + e.k + '</div><div class="ft">' + esc(e.s) + '</div><div class="fs">' +
        e.d.toLocaleDateString([], {month: 'short', day: 'numeric'}) + '</div></div><span class="badge">' + (n === 0 ? 'Today' : n + 'd') +
        '</span></div>'; }).join('')
    : '<div class="muted">Nothing on the radar for the next two months.</div>';
}
setInterval(fast, 1000); setInterval(slow, 5000); fast(); slow();
</script></body></html>"""


@app.route("/")
def index():
    return CHAT_PAGE


@app.route("/classic")
def classic():
    return PAGE


@app.route("/tasks")
def tasks_page():
    return TASKS_PAGE


def start(port=5000):
    t = threading.Thread(
        target=lambda: app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False),
        daemon=True,
    )
    t.start()


if __name__ == "__main__":
    # demo mode: cycles statuses and fake chat (task adding needs FRIDAY running)
    start()
    print("Dashboard running at http://localhost:5000  (Ctrl+C to stop)")
    while True:
        for s, who, msg in [("listening", None, None), ("thinking", "you", "what's the weather"),
                            ("speaking", "friday", "It is 28 degrees and clear."), ("idle", None, None)]:
            set_status(s)
            if who:
                log(who, msg)
            time.sleep(3)