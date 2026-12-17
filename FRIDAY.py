import difflib
import io
import json
import sys

sys.path.append(r'C:\users\admin\appdata\local\python\pythoncore-3.10-64\lib\site-packages')

import datetime
import webbrowser
import yfinance as yf
from playsound import playsound
from piper import PiperVoice
import wave
import time
import pyaudio
import numpy as np
import openwakeword
from openwakeword.model import Model
import os
import zipfile
import speech_recognition as sr
import pyttsx3
import requests
import subprocess
from dotenv import load_dotenv
from google import genai
import google_services as gs
from email.utils import parseaddr
from collections import Counter
from google.genai import errors, types
import sqlite3
import winsound
import re
import urllib.parse
import dashboard
import error_log
import self_repair
MODELS =["gemini-3.5-flash", "gemini-3.5-flash-lite"]

def ask_gemini(contents, config=None, retries=3):
    if FORCE_LOCAL:
        return ask_local(contents, config)   # FORCE_LOCAL=1 in .env: skip Gemini, use Ollama
    for model in MODELS:
        for attempt in range(retries):
            try:
                return client.models.generate_content(model=model, contents=contents, config=config)
            except errors.ServerError as e:
                print(f"Gemini {model} unavailable (attempt {attempt+1}/{retries}): {e}")
                time.sleep(2)
            except errors.ClientError as e:
                if e.code == 429:
                    print(f"{model} quota exhausted, trying next model ({' '.join(str(e).split())[:200]})")   # Google's reason: daily limit, per-minute, or search
                    break
                raise
    return ask_local(contents, config)   # every Gemini model failed: try the local model

OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "llama3.2:3b"

class LocalReply:                      # looks like a Gemini response to the code that reads .text
    def __init__(self, text):
        self.text = text
        self.function_calls = None

def ask_local(contents, config=None):
    """Ollama fallback when Gemini is out of quota. LocalReply, or None if Ollama isn't running."""
    if not isinstance(contents, str) or getattr(config, "tools", None):
        return None                    # the router needs Gemini's function calling
    body = {"model": OLLAMA_MODEL, "prompt": contents, "stream": False, "keep_alive": "10m"}
    system = getattr(config, "system_instruction", None)
    if isinstance(system, str):
        body["system"] = system
    want_json = getattr(config, "response_mime_type", None) == "application/json"
    want_list = want_json and "JSON array" in contents
    if want_list:                      # force {"items": [...]}, then unwrap: small models garble bare arrays
        body["prompt"] += '\n\nPut the array in an object like {"items": [ ... ]}.'
        body["format"] = {"type": "object", "required": ["items"],
                          "properties": {"items": {"type": "array", "items": {"type": "object"}}}}
    elif want_json:
        body["format"] = "json"
    try:
        r = requests.post(OLLAMA_URL, json=body, timeout=120)
        r.raise_for_status()
        text = r.json().get("response", "").strip()
    except Exception as e:
        print(f"Local model unavailable: {e}")
        return None
    if want_list:
        try:
            text = json.dumps(json.loads(text).get("items", []))
        except (ValueError, AttributeError):
            pass
    print(f"Answered by local model {OLLAMA_MODEL}")
    return LocalReply(text) if text else None





load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY")
FORCE_LOCAL = os.getenv("FORCE_LOCAL") == "1"
if FORCE_LOCAL:
    print("FORCE_LOCAL is on: Gemini is skipped, answers come from Ollama.")
if not GEMINI_API_KEY or not OPENWEATHER_API_KEY:
    sys.exit("Missing Keys. Check your .env file")

client = genai.Client(api_key=GEMINI_API_KEY)

HOME_CITY = "Hyderabad"
MIC_INDEX = 1
TYPED_QUEUE =[]
WAKE_THRESHOLD = 0.25   # mic check 2 Dec: normal-volume "hey Friday" 0.32-0.45, room noise never above 0.12
WAKE_GAIN = 6
LISTEN_TARGET_PEAK = 20000
LISTEN_MAX_GAIN = 15
NUDGE_HOUR = 9
NUDGE_END_HOUR = 22
NUDGE_WITHIN_DAYS = 3
MY_NAME = "Shanye"
CONTACTS = {}  # real contacts live in the contacts table in friday.db
MONTHLY_BUDGET=0
CATEGORY_WORDS = {
    "Food": ["lunch", "dinner", "breakfast", "food", "snack", "snacks", "coffee", "tea", "chai", "biryani",
             "pizza", "burger", "restaurant", "canteen", "juice"],
    "Groceries": ["grocery", "groceries", "vegetables", "milk", "fruits", "supermarket"],
    "Transport": ["petrol", "fuel", "diesel", "auto", "cab", "uber", "ola", "rapido", "bus", "metro",
                  "train", "parking", "toll"],
    "Bills": ["recharge", "bill", "rent", "electricity", "wifi", "internet", "subscription", "emi"],
    "Fun": ["movie", "movies", "game", "games", "netflix", "spotify", "outing", "party"],
    "Health": ["medicine", "medicines", "doctor", "gym", "pharmacy", "hospital"],
    "Study": ["book", "books", "course", "fees", "fee", "printout", "xerox", "stationery", "exam"],
    "Shopping": ["clothes", "shirt", "shoes", "shopping", "amazon", "flipkart", "gift"],
}

FRIDAY_HOME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "files") + os.sep   # files\ next to FRIDAY.py; trailing separator: code does FRIDAY_HOME + filename
log_it = True 
os.makedirs(FRIDAY_HOME, exist_ok=True)
openwakeword.utils.download_models()
wake_model = Model(wakeword_models=["hey_Friday!.onnx"], inference_framework="onnx")
audio = pyaudio.PyAudio()
voice = PiperVoice.load("en_US-lessac-high.onnx")


def navigate(destination, mode="driving"):
    dest = urllib.parse.quote_plus(destination)
    url = f"https://www.google.com/maps/dir/?api=1&destination={dest}&travelmode={mode}"
    print(f"Maps Url: {url}")
    opened = webbrowser.open(url)
    if not opened:
        os.startfile(url)
    speak(f"Opening directions to {destination}.")

CLIP_DIR = os.path.dirname(os.path.abspath(__file__))

def speak(text, log_it=True):
    text = re.sub(r'[*_#`~>]', "", text)
    text = re.sub(r"^\s*-\s+", "", text, flags=re.MULTILINE)
    if log_it:
        dashboard.log("friday", text)
    dashboard.set_status("speaking")
    try:
        buf = io.BytesIO()   # the WAV is built in memory, so no file is left behind
        with wave.open(buf, "wb") as wav_file:
            wav_file.setframerate(voice.config.sample_rate)
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            for audio_chunk in voice.synthesize(text):
                wav_file.writeframes(audio_chunk.audio_int16_bytes)
        winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY)   # blocks until it finishes
    except Exception as e:
        print(f"Speak error: {e}")
    finally:
        dashboard.set_status("idle")

def listen(phrase_limit=8):
    r = sr.Recognizer()
    r.dynamic_energy_threshold = False
    r.pause_threshold = 0.8
    with sr.Microphone(device_index=MIC_INDEX) as source:
        r.adjust_for_ambient_noise(source, duration=0.3)   # measure the room BEFORE the beep, while you're still quiet
        r.energy_threshold = max(120, min(r.energy_threshold * 1.0, 400))
        print(f"Energy threshold set to: {r.energy_threshold:.0f}")
        winsound.Beep(1000, 120)                            # beep = "speak now"
        dashboard.set_status("listening")
        try:
            audio_data = r.listen(source, timeout=5, phrase_time_limit=phrase_limit)
        except sr.WaitTimeoutError:
            print("Listening timed out while waiting for phrase to start")
            return ""
    samples = np.frombuffer(audio_data.frame_data, dtype=np.int16)
    raw_peak = max(1, int(np.abs(samples.astype(np.int32)).max()))
    gain = min(LISTEN_MAX_GAIN, LISTEN_TARGET_PEAK / raw_peak)
    boosted = np.clip(samples.astype(np.float32) * gain, -32768, 32767).astype(np.int16)
    print(f"listen raw peak: {raw_peak} gain: {gain:.1f} boosted peak: {int(np.abs(boosted.astype(np.int32)).max())}")
    audio_data = sr.AudioData(boosted.tobytes(), audio_data.sample_rate, audio_data.sample_width)
    dashboard.set_status("thinking")
    try:
        command = r.recognize_google(audio_data, language="en-IN")
        print(f"You said: {command}")
        dashboard.log("you", command)
        return command.lower()
    except sr.UnknownValueError:
        print("Could not understand audio")
        return ""
    except sr.RequestError as e:
        print(f"Speech service error: {e}")
        return ""
# push-to-talk (Atticus): hold Right Ctrl anywhere, talk, let go. The wake word keeps working too.
PTT_KEY = 0xA3            # Right Ctrl
PTT_MIN_HOLD = 0.3        # shorter = a normal key tap, ignored
PTT_MAX_SECONDS = 30
PTT_MODIFIERS = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}   # Shift/Ctrl/Alt don't cancel

class Spoken(str):
    """A command heard through push-to-talk: it came from the mic at the PC, so it counts as spoken, not typed."""

def key_down(vk):
    import ctypes
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)

def other_key_down():
    """Any non-modifier key held (Ctrl+C, Ctrl+V...), so a shortcut with Right Ctrl isn't taken as push-to-talk."""
    return any(key_down(k) for k in range(0x08, 0xFF) if k not in PTT_MODIFIERS)

def recognize_samples(samples):
    """16 kHz mono int16 samples -> lower-case text, with the same auto gain and Google recognizer as listen()."""
    raw_peak = max(1, int(np.abs(samples.astype(np.int32)).max()))
    gain = min(LISTEN_MAX_GAIN, LISTEN_TARGET_PEAK / raw_peak)
    boosted = np.clip(samples.astype(np.float32) * gain, -32768, 32767).astype(np.int16)
    print(f"push-to-talk raw peak: {raw_peak} gain: {gain:.1f}")
    try:
        command = sr.Recognizer().recognize_google(sr.AudioData(boosted.tobytes(), 16000, 2), language="en-IN")
    except sr.UnknownValueError:
        print("Could not understand audio")
        return ""
    except sr.RequestError as e:
        print(f"Speech service error: {e}")
        return ""
    print(f"You said: {command}")
    dashboard.log("you", command)
    return command.lower()

def push_to_talk(mic_stream, first_chunk):
    """Called when Right Ctrl goes down: records while it's held (max 30 s). Beeps once it's clearly a hold.
    Returns the text, or "" for a tap, a shortcut (another key pressed meanwhile) or nothing understood."""
    frames, start, beeped, cancelled = [first_chunk], time.time(), False, False
    while key_down(PTT_KEY) and time.time() - start < PTT_MAX_SECONDS:
        frames.append(np.frombuffer(mic_stream.read(1280, exception_on_overflow=False), dtype=np.int16))
        if not cancelled and other_key_down():
            cancelled = True
        if not beeped and not cancelled and time.time() - start >= PTT_MIN_HOLD:
            winsound.Beep(1000, 60)
            dashboard.set_status("listening")
            beeped = True
    if cancelled or time.time() - start < PTT_MIN_HOLD:
        return ""
    dashboard.set_status("thinking")
    text = recognize_samples(np.concatenate(frames))
    if not text:
        speak("I didn't catch that.")
    return text

def wait_for_wake_word():
    print("Waiting for wake word")
    dashboard.set_status("idle")
    mic_stream = audio.open(format=pyaudio.paInt16, channels=1, rate=16000,
                            input=True, frames_per_buffer=1280, input_device_index=MIC_INDEX)
    last_check = time.time()
    try:
        while True:
            TYPED_QUEUE.extend(dashboard.take_input())
            if TYPED_QUEUE:
                return TYPED_QUEUE.pop(0)
            chunk = np.frombuffer(mic_stream.read(1280, exception_on_overflow=False), dtype=np.int16)
            if key_down(PTT_KEY):                       # push-to-talk: hold Right Ctrl and talk
                text = push_to_talk(mic_stream, chunk)
                wake_model.reset()
                dashboard.set_status("idle")
                if text:
                    return Spoken(text)
                continue
            boosted = np.clip(chunk.astype(np.int32) * WAKE_GAIN, -32768, 32767).astype(np.int16)
            prediction = wake_model.predict(boosted)
            peak = int(np.abs(boosted.astype(np.int32)).max())
            for _, score in prediction.items():
                if score>0.15:
                    print(f"wake score: {score:.2f} peak: {peak}")
                if score > WAKE_THRESHOLD:
                    wake_model.reset()
                    time.sleep(0.2)
                    return
            if time.time() - last_check > 5:
                check_reminders()
                check_task_nudges()
                check_focus()
                last_check = time.time()
    finally:
        mic_stream.stop_stream()
        mic_stream.close()

def init_db():
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute(""" CREATE TABLE IF NOT EXISTS memory(
        key TEXT PRIMARY KEY,
        value TEXT
        )
        """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS projects(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            description TEXT,
            status TEXT DEFAULT 'Ongoing',
            deadline TEXT
            )
            """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS reminders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT,
            due TEXT,
            done INTEGER DEFAULT 0
            )
            """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS todos(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT,
            done INTEGER DEFAULT 0
            )
            """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            due TEXT,
            done INTEGER DEFAULT 0,
            last_nudged TEXT
            )
            """)
    try:
        cursor.execute("ALTER TABLE tasks ADD COLUMN last_nudged TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        cursor.execute("ALTER TABLE tasks ADD COLUMN priority TEXT DEFAULT 'medium'")
    except sqlite3.OperationalError:
        pass
    try:   # Mofo tiers: 1 quick/easy, 2 medium, 3 assignments/deadlines, 4 family/personal
        cursor.execute("ALTER TABLE tasks ADD COLUMN tier INTEGER")
    except sqlite3.OperationalError:
        pass
    for tid, title in cursor.execute("SELECT id, title FROM tasks WHERE tier IS NULL").fetchall():
        cursor.execute("UPDATE tasks SET tier=? WHERE id=?", (guess_tier(title or ""), tid))   # older tasks get a keyword guess
    # One-time move: open to-dos become tasks with no due date (the todos rows are kept, marked done).
    today = datetime.date.today().isoformat()
    for tid, text in cursor.execute("SELECT id, text FROM todos WHERE done=0").fetchall():
        title = (text or "").strip()
        if title:
            cursor.execute("INSERT INTO tasks (title, due, last_nudged, priority) VALUES (?,?,?,?)",
                           (title[:1].upper() + title[1:], None, today, "medium"))
        cursor.execute("UPDATE todos SET done=1 WHERE id=?", (tid,))
    
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS expenses(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            amount REAL,
            category TEXT,
            note TEXT,
            spent_at TEXT)
            """)
    # Finance tab (2 Dec 2026): money coming in, and monthly bills (day = day of the month it's due)
    cursor.execute("CREATE TABLE IF NOT EXISTS income(id INTEGER PRIMARY KEY AUTOINCREMENT, amount REAL, "
                   "source TEXT, received_at TEXT)")
    cursor.execute("CREATE TABLE IF NOT EXISTS bills(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, amount REAL, "
                   "day INTEGER, active INTEGER DEFAULT 1)")
    cursor.execute("CREATE TABLE IF NOT EXISTS routines(name TEXT PRIMARY KEY COLLATE NOCASE, steps TEXT, "
                   "created_at TEXT)")   # steps = JSON list of commands, run as if typed
    try:   # the due date the last payment covered, e.g. '2026-12-05'
        cursor.execute("ALTER TABLE bills ADD COLUMN paid_for TEXT")
    except sqlite3.OperationalError:
        pass
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS journal(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT,
            text TEXT,
            day TEXT,
            status TEXT DEFAULT 'open',
            priority INTEGER DEFAULT 0,
            created_at TEXT
            )
            """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS contacts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE COLLATE NOCASE,
            email TEXT
            )
            """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS suggestions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT,
            title TEXT,
            due TEXT,
            priority TEXT,
            detail TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT
            )
            """)   # tasks FRIDAY found (e.g. in WhatsApp) waiting for Accept/Ignore on the dashboard
    try:
        cursor.execute("ALTER TABLE suggestions ADD COLUMN tier INTEGER")
    except sqlite3.OperationalError:
        pass
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS briefs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT,
            day TEXT,
            title TEXT,
            data TEXT,
            created_at TEXT
            )
            """)   # saved summaries (yesterday's mail, WhatsApp chats) for the dashboard's briefing panel
    conn.commit()
    conn.close()

def add_project(name,description,deadline):
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("INSERT INTO projects (name, description, deadline) VALUES (?,?,?)", (name,description,deadline))
    conn.commit()
    conn.close()
    speak(f"Project '{name}' added successfully.")
def list_projects():
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("SELECT id, name, status, deadline FROM projects")
    projects = cursor.fetchall()
    conn.close()
    if projects:
        speak("Here are your projects:")
        for p in projects:
            speak(f" [{p[0]}] {p[1]} - Status:{p[2]} - Deadline: {p[3]}")
    else:
        speak("No projects found.")
def update_project_status(project_id, status):
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("UPDATE projects SET status=? WHERE id=?", (status, project_id))
    conn.commit()
    conn.close()
    speak(f"Project {project_id} updated to '{status}'.")




def remember(key,value):
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    key =key.lower()
    cursor.execute("INSERT OR REPLACE INTO memory (key,value) VALUES (?,?)", (key,value))
    conn.commit()
    conn.close()
def recall(key):
    key = key.lower().strip()
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()

    cursor.execute("SELECT value FROM memory WHERE key=?", (key,))
    row = cursor.fetchone()

    if not row:
        cursor.execute("SELECT key, value FROM memory")
        rows = cursor.fetchall()
        words = [w for w in re.findall(r"[a-z0-9']+", key)
                 if w not in ("my", "the", "a", "an", "of", "is", "what", "did", "i", "tell", "you", "about")]
        best, best_score = None, 0
        for k, v in rows:
            haystack = (k + " " + v).lower()
            score = sum(1 for w in words if w in haystack)
            if score > best_score:
                best, best_score = v, score
        row = (best,) if best else None

    conn.close()
    return row[0] if row else None

def ask(prompt, phrase_limit=8):
    speak(prompt)
    response = listen(phrase_limit)
    return response

def ask_friday(question):
    system_context = PERSONA
    config = types.GenerateContentConfig(system_instruction=system_context)
    try:
        response = ask_gemini(question,config)
        if response is None:
            speak("Gemini is overloaded right now")
            return
        speak(response.text)
    except Exception as e:
        speak("I had trouble reaching Gemini just now.")
        print(f"Gemini error - {e}")

def get_weather(city):
    
    url = f"http://api.openweathermap.org/data/2.5/weather?q={city}&appid={OPENWEATHER_API_KEY}&units=metric"
    response = requests.get(url)
    data = response.json()
    if data["cod"] == 200:
        temp = data["main"]["temp"]
        desc = data["weather"][0]["description"]
        speak(f"{city} is currently {temp}°C with {desc}")
    else:
        speak(f"Couldn't fetch weather data.")

def read_file(filename):
    try:
        filepath = FRIDAY_HOME + filename
        with open(filepath, "r") as f:
            content = f.read()
        speak("Reading the file...")
        response = ask_gemini(f"Summarize this file briefly:\n\n{content}")
        if response is None:
            speak("Gemini is overloaded right now")
            return
        speak(f"{response.text}")
    except FileNotFoundError:
        speak("I couldn't find that file")
    except Exception as e:
        speak(f"Something went wrong - {e}")

def create_file(filename, content=""):
    try:
        filename = FRIDAY_HOME + filename
        with open(filename,"w") as f:
            f.write(content)
        speak(f"File created at {filename}")
    except Exception as e:
        speak(f"Something went wrong - {e}")
def write_file(filename, content):
    try:
        filepath = FRIDAY_HOME + filename
        with open(filepath,"a") as f:
            f.write(content + "\n")
        speak("Done. Content added to file.")
    except Exception as e:
        speak(f"Something went wrong - {e}")
def delete_file(filename):
    try:
        
        filepath = FRIDAY_HOME + filename
        os.remove(filepath)
        speak("File Deleted.")
    except FileNotFoundError:
        speak("File not found.")
    except Exception as e:
        speak(f"Something went wrong - {e}")
DURATION_PATTERN = r"\b(?:in\s+|for\s+|after\s+)?(\d+|an?|one)\s*(second|minute|hour|min|hr)s?\b"
HALF_HOUR_PATTERN = r"\b(?:in\s+|for\s+|after\s+)?half an? hour\b"
# "at 5", "at 5:30 pm", and "for/by 5 pm" (for/by only count with am/pm or a colon, so "for 10 minutes" stays a duration)
CLOCK_PATTERN = r"\b(at|for|by)\s+(\d{1,2})(?!\d)(?!\s*(?:min|hour|hr|sec))(?::(\d{2}))?\s*(?:(a|p)\.?\s?m\.?)?(?:\s*o'?\s?clock)?"

def find_when(command):
    """(due datetime or None, minutes or None, (start, end) of the words used, or None)."""
    for m in re.finditer(CLOCK_PATTERN, command):
        if m.group(1) in ("for", "by") and not (m.group(3) or m.group(4)):
            continue
        due = parse_clock_time(m)
        if due:
            return due, None, m.span()
    m = re.search(HALF_HOUR_PATTERN, command)
    if m:
        return None, 30, m.span()
    m = re.search(DURATION_PATTERN, command)
    if m:
        return None, parse_duration(m), m.span()
    return None, None, None

def parse_clock_time(m):
    """Next datetime for a CLOCK_PATTERN match (tomorrow if that time already passed today)."""
    command = m.string
    hour = int(m.group(2))
    minute = int(m.group(3)) if m.group(3) else 0
    meridiem = m.group(4)
    if minute>59 or hour>23:
        return None
    if meridiem:
        if hour <1 or hour>12:
            return None
        if meridiem=="p" and hour!=12:
            hour+=12
        if meridiem=="a" and hour==12:
            hour=0
        hours = [hour]
    elif hour==0 or hour>=13:
        hours=[hour]
    else:
        hours = [hour%12, hour %12 +12]
    now = datetime.datetime.now()
    tomorrow = "tomorrow" in command
    candidates =[]
    for h in hours:
        dt = now.replace(hour=h,minute=minute,second=0,microsecond=0)
        if tomorrow:
            dt+= datetime.timedelta(days=1)
        elif dt<=now:
            dt+=datetime.timedelta(days=1)
        candidates.append(dt)
    return min(candidates)
def parse_duration(m):
    """Minutes for a DURATION_PATTERN match."""
    n=1 if m.group(1) in ["a","an","one"] else int(m.group(1))
    unit = m.group(2)
    if unit.startswith("sec"):
        return n/60
    if unit.startswith("h"):
        return n*60
    return n
def describe_minute(m):
    if m<1:
        return f"{round(m*60)} seconds"
    if m%60 ==0:
        h = int(m//60)
        return f"{h} hour{'s' if h>1 else ''}"
    n = int(m)
    return f"{n} minute{'s' if n!=1 else ''}"

def add_reminder(text, minutes):
    due = (datetime.datetime.now() + datetime.timedelta(minutes=minutes)).isoformat(timespec="seconds")
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("INSERT INTO reminders (text, due) VALUES (?,?)", (text, due))
    conn.commit()
    conn.close()
    speak(f"Okay, I'll remind you in {describe_minute(minutes)}.")
def add_reminder_at(text,due):
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("INSERT INTO reminders (text,due) VALUES (?,?)",(text,due.isoformat(timespec="seconds")))
    conn.commit()
    conn.close()
    when = due.strftime("%I:%M %p").lstrip("0")
    today = datetime.date.today()
    if due.date() == today+datetime.timedelta(days=1):
        when += " tomorrow"
    elif due.date() !=today:
        when += " on " + due.strftime("%A")
    speak(f"Okay, I'll remind you at {when}")
def extract_task(command):
    """What to be reminded about: the words after 'to', 'about' or 'that'. The time words are already removed."""
    remaining = re.sub(r"\b(?:tomorrow|today|tonight)\b", " ", command)
    m = re.search(r"\b(?:to|about|that)\s+(.+)$", remaining)
    return re.sub(r"\s+", " ", m.group(1)).strip(" .,") if m else ""

def set_reminder_by_voice(command):
    """'remind me to X at 5 pm', 'set a reminder for 6 pm', 'remind me in half an hour about X',
    'set a timer for 10 minutes'. Asks for the time or the task if either is missing."""
    if "timer" in command and "remind" not in command:
        minutes = find_when(command)[1]
        if minutes is None:
            minutes = find_when((ask("For how long?") or "").lower())[1]
        if minutes is None:
            speak("I didn't catch how long.")
            return
        add_reminder("Your time is up.", minutes)
        return
    due, minutes, span = find_when(command)
    task = extract_task(command[:span[0]] + " " + command[span[1]:] if span else command)
    if due is None and minutes is None:
        reply = (ask("When should I remind you?") or "").lower().strip()
        if re.match(r"\d", reply) and not re.search(r"min|hour|hr|sec", reply):
            reply = "at " + reply                 # "5 pm" -> "at 5 pm"
        if "tomorrow" in command and "tomorrow" not in reply:
            reply += " tomorrow"
        due, minutes, _ = find_when(reply)
        if due is None and minutes is None:
            speak("I didn't catch when. Try: remind me at 5 pm to call mom.")
            return
    if not task:
        task = (ask("What should I remind you about?") or "").strip()
    task = task or "your reminder"                # never a silent, empty reminder
    if due:
        add_reminder_at(task, due)
    else:
        add_reminder(task, minutes)
def check_reminders():
    now = datetime.datetime.now().isoformat(timespec="seconds")
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("SELECT id, text FROM reminders WHERE done=0 AND due<=?",(now,))
    rows = cursor.fetchall()
    for rid, _ in rows:
        cursor.execute("UPDATE reminders SET done=1 WHERE id=?",(rid,))
    conn.commit()
    conn.close()
    for _, text in rows:
        speak(text if text == "Your time is up." else f"Reminder: {text}")
def list_reminders():
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("SELECT text, due FROM reminders WHERE done=0 ORDER BY due")
    rows = cursor.fetchall()
    conn.close()
    if not rows:
        speak("You have no pending reminders.")
        return
    speak(f"You have {len(rows)} pending.")
    for text, due in rows:
        d = datetime.datetime.fromisoformat(due)
        t = d.strftime("%I:%M %p").lstrip("0")
        if d.date() != datetime.date.today():
            t += " " + d.strftime("%A")
        label = "Timer" if text == "Your time is up." else text
        speak(f"{label} at {t}")
def cancel_reminders():
    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("UPDATE reminders SET done=1 WHERE done=0")
    count = cursor.rowcount
    conn.commit()
    conn.close()
    speak(f"Cancelled {count} reminder{'s' if count != 1 else ''}.")

def briefing():
    now = datetime.datetime.now()
    part = "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"
    speak(f"Good {part}. It's {now.strftime('%H:%M')} on {now.strftime('%A, %B %d')}.")

    get_weather(HOME_CITY)

    conn = sqlite3.connect('friday.db')
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM reminders WHERE done=0")
    pending = cursor.fetchone()[0]
    cursor.execute("SELECT name, deadline FROM projects WHERE status = 'Ongoing' COLLATE NOCASE")
    projects = cursor.fetchall()
    conn.close()

    if pending:
        speak(f"You have {pending} pending reminder{'s' if pending != 1 else ''}.")
    else:
        speak("No pending reminders.")

    if projects:
        speak(f"You have {len(projects)} ongoing project{'s' if len(projects) != 1 else ''}.")
        for name, deadline in projects:
            speak(f"{name}, deadline {deadline}")
    else:
        speak("No ongoing projects.")

    try:
        yesterday_mail_briefing()   # 1 Gemini call on the first briefing of the day, cached after that
    except Exception as e:
        print(f"Mail briefing error: {e}")
HIGH_WORDS = ("assignment", "exam", "submit", "submission", "deadline", "bill", "pay", "urgent",
              "important", "doctor", "hospital", "interview")
LOW_WORDS = ("buy", "get ", "pick up", "clean", "wash", "groceries", "milk", "whenever", "not urgent")

def guess_priority(text):
    """Keyword guess for to-dos added without Gemini."""
    t = text.lower()
    if "not urgent" in t or any(w in t for w in LOW_WORDS):
        return "low"
    if any(w in t for w in HIGH_WORDS):
        return "high"
    return "medium"

TIER_NAMES = {1: "quick win", 2: "medium", 3: "assignment", 4: "family"}
T4_WORDS = ("mom", "mum", "amma", "dad", "papa", "nanna", "family", "sister", "brother", "grandma", "grandpa",
            "cousin", "aunt", "uncle", "birthday", "anniversary", "wedding", "home", "relatives", "friend")
T3_WORDS = ("assignment", "exam", "submit", "submission", "project", "report", "lab", "record", "deadline",
            "study", "revise", "viva", "internship", "thesis", "presentation", "quiz", "test")
T1_WORDS = ("buy", "get ", "pick up", "pay", "call", "text", "reply", "email", "send", "book", "order",
            "clean", "wash", "groceries", "milk", "charge", "recharge", "print")

def guess_tier(text):
    """Keyword guess at the Mofo tier when Gemini isn't used: 4 family, 3 assignments, 1 quick, else 2."""
    t = " " + text.lower() + " "
    if any(re.search(rf"\b{re.escape(w.strip())}\b", t) for w in T4_WORDS):
        return 4
    if any(re.search(rf"\b{re.escape(w.strip())}\b", t) for w in T3_WORDS):
        return 3
    if any(re.search(rf"\b{re.escape(w.strip())}\b", t) for w in T1_WORDS):
        return 1
    return 2

def ranked_open_tasks(conn):
    """[(id, title, due)] of open tasks, in the same order FRIDAY reads them out."""
    now = datetime.datetime.now()
    rows = conn.execute("SELECT id, title, due, priority FROM tasks WHERE done=0").fetchall()
    rows.sort(key=lambda r: task_rank(r[2], r[3], now))
    return [(tid, title, due) for tid, title, due, _ in rows]

def add_todo(text):
    """To-dos are now tasks with no due date."""
    title = text.strip()
    title = title[:1].upper() + title[1:]
    priority = guess_priority(title)
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT INTO tasks (title, due, last_nudged, priority, tier) VALUES (?,?,?,?,?)",
                 (title, None, datetime.date.today().isoformat(), priority, guess_tier(title)))
    conn.commit()
    conn.close()
    speak(f"Added to your tasks: {title}" + (f", {priority} priority." if priority != "medium" else "."))
def list_todos():
    """Reads the whole task list, numbered, most urgent first."""
    conn = sqlite3.connect('friday.db')
    rows = ranked_open_tasks(conn)
    conn.close()
    if not rows:
        speak("Your list is empty.")
        return
    now = datetime.datetime.now()
    speak(f"You have {len(rows)} item{'s' if len(rows) != 1 else ''}.")
    for i, (_, title, due) in enumerate(rows, 1):
        speak(f"{i}. {title}" + (f", {when_text(due, now)}" if due else ""))
NUMBER_WORDS = {
    "one": 1, "two": 2, "to": 2, "too": 2, "three": 3, "four": 4, "for": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
}

def parse_number(text):
    for word in text.lower().replace("-", " ").split():
        if word.isdigit():
            return int(word)
        if word in NUMBER_WORDS:
            return NUMBER_WORDS[word]
    return None
def complete_todo(number):
    conn = sqlite3.connect('friday.db')
    rows = ranked_open_tasks(conn)
    if 1 <= number <= len(rows):
        rid, text, _ = rows[number - 1]
        conn.execute("UPDATE tasks SET done=1 WHERE id=?", (rid,))
        conn.commit()
        speak(f"Completed: {text}")
    else:
        speak("I couldn't find that item.")
    conn.close()

TASK_FIELDS = ('objects with keys "title" (short, capitalised), "due" (local time as YYYY-MM-DDTHH:MM, '
               'or null if there is no deadline), "priority" ("high", "medium" or "low") and "tier" (1, 2, 3 or 4). ')
TASK_RULES = (
    "Tier rules: 1 = quick and easy, minutes of effort (buy, call, pay, reply, book, small errands); "
    "2 = medium effort, normal tasks; 3 = assignments, exams, submissions, projects, studying, deep work; "
    "4 = family and personal commitments (family, friends, birthdays, home). Tier is the kind of task, "
    "priority is how much it matters; set both. "
    "Priority rules: high = assignments, exams, submissions, college or work deadlines, bills, "
    "health appointments, or anything I call urgent or important; low = errands, shopping, chores, "
    "or anything I call not urgent or whenever; medium = everything else. Date rules: 'in N days' or 'N days' means today plus N days "
    "at 23:59; 'tonight' means today at 21:00; 'tomorrow' or 'by tomorrow' means tomorrow at 23:59; "
    "a stated clock time overrides the default; a weekday name means the next such day at 23:59.")

def tasks_prompt(text):
    now = datetime.datetime.now()
    return (f"Today is {now.strftime('%A %Y-%m-%d')} and the time is {now.strftime('%H:%M')}. "
            "Extract every task from the text below. Reply with ONLY a JSON array of "
            + TASK_FIELDS + TASK_RULES + "\n\nText:\n" + text)

def save_tasks_from_text(text):
    response = ask_gemini(tasks_prompt(text), types.GenerateContentConfig(response_mime_type="application/json"))
    if response is None:
        return -1
    try:
        items = json.loads(response.text)
        if isinstance(items, dict):
            items = [items]
    except Exception as e:
        print(f"Task parse error: {e}")
        return -1
    return insert_tasks(items)

def insert_tasks(items):
    """Saves Gemini's task objects (title/due/priority/tier), skipping duplicates. Returns how many were new."""
    conn = sqlite3.connect('friday.db')
    saved = 0
    for it in items:
        title = str(it.get("title", "")).strip()
        due = it.get("due")
        priority = str(it.get("priority") or "medium").strip().lower()
        if priority not in ("high", "medium", "low"):
            priority = "medium"
        if not title:
            continue
        try:
            tier = int(it.get("tier"))
        except (TypeError, ValueError):
            tier = 0
        tier = tier if tier in (1, 2, 3, 4) else guess_tier(title)
        if due:
            try:
                due = datetime.datetime.fromisoformat(due).isoformat(timespec="minutes")
            except ValueError:
                due = None
        dup = conn.execute("SELECT 1 FROM tasks WHERE done=0 AND lower(title)=? AND IFNULL(due,'')=?",
                           (title.lower(), due or "")).fetchone()
        if not dup:
            conn.execute("INSERT INTO tasks (title, due, last_nudged, priority, tier) VALUES (?,?,?,?,?)",
                         (title, due, datetime.date.today().isoformat(), priority, tier))
            saved += 1
    conn.commit()
    conn.close()
    return saved

def add_suggestions(source, items, detail=""):
    """Parks found tasks in the dashboard's Organize > incoming list. Skips ones already pending. Returns count."""
    conn = sqlite3.connect('friday.db')
    added = 0
    for it in items:
        title = str(it.get("title", "")).strip()
        if not title or conn.execute("SELECT 1 FROM suggestions WHERE status='pending' AND title=? COLLATE NOCASE",
                                     (title,)).fetchone():
            continue
        priority = str(it.get("priority") or "medium").lower()
        try:
            tier = int(it.get("tier"))
        except (TypeError, ValueError):
            tier = 0
        conn.execute("INSERT INTO suggestions (source, title, due, priority, detail, created_at, tier) VALUES (?,?,?,?,?,?,?)",
                     (source, title, it.get("due"), priority if priority in ("high", "medium", "low") else "medium",
                      detail, datetime.datetime.now().isoformat(timespec="seconds"),
                      tier if tier in (1, 2, 3, 4) else guess_tier(title)))
        added += 1
    conn.commit()
    conn.close()
    return added

def when_text(due, now):
    d = datetime.datetime.fromisoformat(due)
    days = (d.date() - now.date()).days
    if d < now:
        return "overdue"
    return "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"

PRIORITY_SHIFT_DAYS = {"high": -3, "medium": 0, "low": 3}
NO_DUE_DAYS = 7

def task_rank(due, priority, now):
    """Lower = do it sooner. A high task counts as due 3 days earlier, a low one 3 days later."""
    if due:
        try:
            days = (datetime.datetime.fromisoformat(due) - now).total_seconds() / 86400
        except ValueError:
            days = NO_DUE_DAYS
    else:
        days = NO_DUE_DAYS
    return days + PRIORITY_SHIFT_DAYS.get(priority or "medium", 0)

FOCUS = {"id": None, "title": "", "started": None, "checks": 0}
FOCUS_MINUTES = 25

def focus_now():
    """Picks ONE task (the top of the ranked list) and tells you to start it. No list, no choice."""
    conn = sqlite3.connect('friday.db')
    rows = ranked_open_tasks(conn)
    if not rows:
        conn.close()
        speak("Your list is empty. Tell me your tasks, or take a real break.")
        return
    tid, title, due = rows[0]
    now = datetime.datetime.now()
    conn.execute("UPDATE tasks SET last_nudged=? WHERE id=?", (now.date().isoformat(), tid))
    conn.commit()
    conn.close()
    FOCUS.update(id=tid, title=title, started=now, checks=0)
    when = f", it's due {when_text(due, now)}" if due else ""
    speak(f"Do this now: {title}{when}. Don't plan it, just start. "
          f"Give it {FOCUS_MINUTES} minutes. When it's done, say I finished it, and ask me what now.")

FOCUS_MAX_CHECKS = 3

def check_focus():
    """Runs every 5 s from wait_for_wake_word. Every FOCUS_MINUTES on the same task, one short
    spoken check-in; after FOCUS_MAX_CHECKS it lets go so it never nags forever."""
    if FOCUS["id"] is None or FOCUS["started"] is None:
        return
    now = datetime.datetime.now()
    minutes = (now - FOCUS["started"]).total_seconds() / 60
    if minutes < FOCUS_MINUTES * (FOCUS.get("checks", 0) + 1):
        return
    FOCUS["checks"] = FOCUS.get("checks", 0) + 1
    title = FOCUS["title"]
    if FOCUS["checks"] >= FOCUS_MAX_CHECKS:
        speak(f"I'll stop checking on {title}. Ask me what now whenever you're ready.")
        FOCUS.update(id=None, title="", started=None, checks=0)
        return
    speak(f"It's been {int(minutes)} minutes on {title}. If it's done, say I finished it. "
          "If you're stuck, do the smallest next piece for ten minutes.")

def tell_task_plan():
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT id, title, due, priority FROM tasks WHERE done=0").fetchall()
    if not rows:
        conn.close()
        speak("You have no tasks.")
        return
    now = datetime.datetime.now()
    rows.sort(key=lambda r: task_rank(r[2], r[3], now))
    rows = [(tid, title, due) for tid, title, due, _ in rows]
    today = now.date().isoformat()
    top = rows[:3]
    for tid, _, _ in top:
        conn.execute("UPDATE tasks SET last_nudged=? WHERE id=?", (today, tid))
    conn.commit()
    conn.close()
    speak(f"You have {len(rows)} task{'s' if len(rows) != 1 else ''}. Most urgent first.")
    for _, title, due in top:
        speak(f"{title}, {when_text(due, now)}" if due else title)

    
def finish_task_by_voice(command):
    """Handles 'I finished X', 'done with X', 'mark X as done'. Returns True if it handled the command."""
    if not any(k in command for k in ("finished", "completed", "done with", "mark ")):
        return False
    if any(k in command for k in ("to-do", "todo", "to do", "project", "reminder", "timer")):
        return False
    m = re.search(r"(?:finished|completed|done with|mark)\s+(?:the\s+|my\s+)?(.+?)"
                  r"(?:\s+as\s+(?:done|complete|completed))?$", command)
    if not m:
        return False
    skip = ("the", "my", "a", "an", "it", "that", "task", "as", "done", "complete", "completed")
    words = [w for w in re.findall(r"[a-z0-9']+", m.group(1)) if w not in skip]
    if not words:
        if FOCUS["id"] is None:
            return False
        conn = sqlite3.connect('friday.db')
        conn.execute("UPDATE tasks SET done=1 WHERE id=?", (FOCUS["id"],))
        conn.commit()
        conn.close()
        speak(f"Nice. {FOCUS['title']} is done.")
        FOCUS.update(id=None, title="", started=None)
        return True
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT id, title FROM tasks WHERE done=0 ORDER BY due IS NULL, due").fetchall()
    best, best_score = None, 0
    for tid, title in rows:
        score = sum(1 for w in words if w in title.lower())
        if score > best_score:
            best, best_score = (tid, title), score
    if best is None and rows:
        close = difflib.get_close_matches(" ".join(words), [t.lower() for _, t in rows], n=1, cutoff=0.5)
        if close:
            best = next((tid, t) for tid, t in rows if t.lower() == close[0])
    if best:
        conn.execute("UPDATE tasks SET done=1 WHERE id=?", (best[0],))
        conn.commit()
        speak(f"Marked {best[1]} as done.")
    else:
        speak("I couldn't find a task like that.")
    conn.close()
    return True
def complete_everything():
    conn = sqlite3.connect('friday.db')
    t = conn.execute("UPDATE tasks SET done=1 WHERE done=0").rowcount
    d = conn.execute("UPDATE todos SET done=1 WHERE done=0").rowcount
    p = conn.execute("UPDATE projects SET status='Completed' WHERE LOWER(status) != 'completed'").rowcount
    conn.commit()
    conn.close()
    speak(f"Done. {t} tasks, {d} to-dos and {p} projects marked complete.")
def check_task_nudges():
    now = datetime.datetime.now()
    if not (NUDGE_HOUR <= now.hour < NUDGE_END_HOUR):
        return
    today = now.date().isoformat()
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT id, title, due, priority FROM tasks WHERE done=0 AND due IS NOT NULL "
                        "AND IFNULL(last_nudged,'') != ?", (today,)).fetchall()
    rows.sort(key=lambda r: task_rank(r[2], r[3], now))
    soon = []
    for tid, title, due, _ in rows:
        try:
            d = datetime.datetime.fromisoformat(due)
        except ValueError:
            continue
        if (d.date() - now.date()).days <= NUDGE_WITHIN_DAYS:
            soon.append((tid, title, due))
    for tid, _, _ in soon:
        conn.execute("UPDATE tasks SET last_nudged=? WHERE id=?", (today, tid))
    conn.commit()
    conn.close()
    if soon:
        parts = [f"{title}, {when_text(due, now)}" for _, title, due in soon[:4]]
        speak("Heads up. " + ". ".join(parts) + ".")

EMAIL_DIR = os.path.join(FRIDAY_HOME, "emails")
LAST_EMAIL = {"text": ""}
def copy_to_clipboard(text):
    try:
        subprocess.run(["clip"], input=text.encode("utf-16"), check=True)
        return True
    except Exception:
        return False

def draft_email(request):
    """Returns (to,subject,body) or None."""
    prompt = (
        f"Write an email on my behalf. My name is {MY_NAME}.Details from me: {request}\n"
        'Reply with ONLY a JSON object with keys "to" (recipient name or empty string),'
        '"subject" and "body". Rules: polite,clear and concise, under 150 words unless asked for more.'
        "Plain text only. Start with a greeting using the recipient's name is given."
        f"End with 'Regards,' and a new line with {MY_NAME}. Do not invent facts, dates or reasons "
        "that are not in my details; where something needed is missing, put a short [bracketed placeholder].")
    try:
        response = ask_gemini(prompt, types.GenerateContentConfig(response_mime_type="application/json"))
    except Exception as e:
        print(f"Email Gemini error: {e}")
        return None
    if response is None:
        print("Email error: Gemini returned nothing")
        return None
    try:
        data = json.loads(response.text)
        if isinstance(data,list):
            data = data[0]
        to = str(data.get("to") or "").strip()
        subject = str(data.get("subject") or "").strip()
        body = str(data.get("body") or "").strip()
    except Exception as e:
        print(f"Email parse error: {e} | raw reply: {response.text!r}")
        return None
    return (to,subject,body) if body else None


def write_email_by_voices():
    request = ask("Who is the email to, and what should it say?", 30)
    if not request:
        speak("I didn't catch that.")
        return
    result = draft_email(request)
    if result is None:
        speak("I couldn't draft that one.")
        return
    to, subject, body = result
    text = (f"To: {to}\n" if to else "") + f"Subject: {subject}\n\n{body}"
    os.makedirs(EMAIL_DIR, exist_ok=True)
    path = os.path.join(EMAIL_DIR, time.strftime("email_%Y%m%d_%H%M%S.txt"))
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    LAST_EMAIL["text"] = text
    copied = copy_to_clipboard(text)
    dashboard.log("friday",text)
    speak(f"Draft ready. Subject: {subject}." + ("It's on your clipboard and saved. " if copied else "It's saved in your emails folder. ") + "Say send it to, and a name, to send it.",log_it=False)

def read_last_email():
    if not LAST_EMAIL["text"]:
        speak("I haven't drafted anything yet.")
        return
    speak(LAST_EMAIL["text"], log_it=False)

REFINE_WORDS = ("shorter","longer","formal","casual","friendly","polite","firm","change","edit","rewrite","redo","refine","update","fix","add","remove","replace","fill")
def refine_email(command):
    if not LAST_EMAIL["text"]:
        speak("I haven't drafted anything yet.")
        return
    instruction = command
    if len(command.split())<4:
        instruction = ask("What should I change?",20)
        if not instruction:
            speak("I didn't catch that.")
            return
    prompt = (
        f"Here is an email draft I wrote:\n\n{LAST_EMAIL['text']}\n\n"
        f"My name is {MY_NAME}. Change the draft as I ask. My request, spoken aloud and possibly"
        f"mis-transcribed: {instruction}\n"
        'Reply with ONLY a JSON object with keys "to","subject" and "body". Keep the facts and the sign-off. Keep any [bracketed placeholders] unless my request gives the missing detail'
        "Do not invent facts, dates or reasons. Plain text only.")
    try:
        response = ask_gemini(prompt, types.GenerateContentConfig(response_mime_type="application/json"))
    except Exception as e:
        print(f"Email Gemini error: {e}")
        speak("I couldn't change that one.")
        return
    if response is None:
        print("Email error: Gemini returned nothing")
        speak("I couldn't change that one.")
        return
    try:
        data = json.loads(response.text)
        if isinstance(data,list):
            data = data[0]
        to = str(data.get("to") or "").strip()
        subject = str(data.get("subject") or "").strip()
        body = str(data.get("body") or "").strip()
    except Exception as e:
        print(f"Email parse error: {e} | raw reply: {response.text!r}")
        speak("I couldn't change that one.")
        return
    if not body:
        speak("I couldn't change that one.")
        return
    text = (f"To: {to}\n" if to else "") + f"Subject: {subject}\n\n{body}"
    os.makedirs(EMAIL_DIR, exist_ok=True)
    path = os.path.join(EMAIL_DIR, time.strftime("email_%Y%m%d_%H%M%S.txt"))
    with open(path, "w",encoding="utf-8") as f:
        f.write(text)
    LAST_EMAIL["text"] = text
    copied = copy_to_clipboard(text)
    dashboard.log("friday",text)
    speak("Updated. " + ("It's on your clipboard." if copied else "It's saved in your emails folder."),log_it=False)

def google_ready():
    if gs.get_creds() is None:
        speak("Google isn't connected. Run the Google setup on the PC.")
        return False
    return True
def event_when(iso,has_time):
    d = datetime.datetime.fromisoformat(iso)
    now = datetime.datetime.now(d.tzinfo) if d.tzinfo else datetime.datetime.now()
    days = (d.date()-now.date()).days
    day = "today"  if days ==0 else "tomorrow" if days == 1 else d.strftime("%A")
    return f"{day} at {d.strftime('%I:%M %p').lstrip('0')}" if has_time else day
def tell_calender():
    if not google_ready():
        return
    try:
        events = gs.upcoming_events(3)
    except Exception as e:
        print(f"Calender error: {e}")
        speak("I couldn't read your calender.")
        return
    if not events:
        speak("Nothing is on your calender for the next three days.")
        return
    speak(f"You have {len(events)} event{'s' if len(events)!=1 else ''} coming up.")
    for title, start, has_time in events[:5]:
        speak(f"{title}, {event_when(start, has_time)}")

def tell_holidays():
    if not google_ready():
        return
    try:
        days = gs.holidays(60)
    except Exception as e:
        print(f"Holiday calendar error: {e}")
        speak("I couldn't read the holiday calendar.")
        return
    if not days:
        speak("No holidays in the next two months.")
        return
    today = datetime.date.today()
    parts = []
    for name, d in days[:5]:
        gap = (d - today).days
        when = "today" if gap == 0 else "tomorrow" if gap == 1 else d.strftime("%A, %B %d")
        parts.append(f"{name}, {when}")
    speak("Coming up: " + ". ".join(parts) + ".")

def add_event_by_voice(command):
    if not google_ready():
        return
    text = command if len(command.split()) > 5 else ask ("What's the event, and when?",20)
    if not text:
        speak("I didn't catch that.")
        return
    now = datetime.datetime.now()
    prompt = (f"Today is {now.strftime('%A %Y-%m-%d')} and the time is {now.strftime('%H:%M')}. "
              'Reply with ONLY a JSON object with keys "title", "start" and "end" '
              "(local times as YYYY-MM-DDTHH:MM). If no end or duration is given, make it one hour "
              "after the start. If no time is given, use 09:00. Event details (spoken, may be "
              "mis-transcribed): " + text)
    try:
        response = ask_gemini(prompt, types.GenerateContentConfig(response_mime_type="application/json"))
        data = json.loads(response.text)
        if isinstance(data,list):
            data = data[0]
        title = str(data["title"]).strip()
        start=datetime.datetime.fromisoformat(data["start"])
        end = datetime.datetime.fromisoformat(data["end"])
    except Exception as e:
        print(f"Event parse error: {e}")
        speak("I couldn't work out that event.")
        return
    if end<=start:
        end = start + datetime.timedelta(hours=1)
    when = event_when(start.isoformat(), True)
    if "yes" not in ask(f"Add {title}, {when}? Say yes to confirm.").lower():
        speak("Cancelled.")
        return
    try:
        gs.add_event(title, start, end)
        speak("Added to your calender.")
    except Exception as e:
        print(f"Calender error: {e}")
        speak("I couldn't add that.")
def check_email():
    if not google_ready():
        return
    accounts = [("main", "")] + ([("second", "On your second account, ")] if gs.second_connected() else [])
    for account, label in accounts:
        try:
            result = gs.unread(5, account)
        except Exception as e:
            print(f"Gmail error ({account}): {e}")
            result = None
        if result is None:
            speak(f"{label}I couldn't read the inbox." if label else "I couldn't read your inbox.")
            continue
        total, items = result
        if not items:
            speak(f"{label}no unread emails." if label else "No unread emails.")
            continue
        speak(f"{label}you have about {total} unread. Latest from:" if label
              else f"You have about {total} unread. Latest from:")
        for sender, subject in items[:3]:
            speak(f"{parseaddr(sender)[0] or sender}: {subject}")

def save_brief(kind, day, data, title=""):
    """Keeps one saved summary per kind/day/title (replacing an older one) for the dashboard."""
    conn = sqlite3.connect('friday.db')
    conn.execute("DELETE FROM briefs WHERE kind=? AND day=? AND title=?", (kind, day, title))
    conn.execute("INSERT INTO briefs (kind, day, title, data, created_at) VALUES (?,?,?,?,?)",
                 (kind, day, title, json.dumps(data), datetime.datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    conn.close()

def load_brief(kind, day, title=""):
    conn = sqlite3.connect('friday.db')
    row = conn.execute("SELECT data FROM briefs WHERE kind=? AND day=? AND title=? ORDER BY id DESC LIMIT 1",
                       (kind, day, title)).fetchone()
    conn.close()
    return json.loads(row[0]) if row else None

BRIEF_SOURCES = ("Gmail", "Second Gmail", "LinkedIn", "Instagram", "Other")

def build_mail_briefing():
    """Yesterday's mail from both inboxes, summarised by source in ONE Gemini call, saved in the briefs table
    so asking again, restarting or the dashboard costs nothing more that day. Email to-dos go to Incoming.
    Returns {"status": ok/empty/no_google/error/no_ai, "spoken", "sections": [{"source","points"}], "count"}."""
    today = datetime.date.today()
    cached = load_brief("mail", today.isoformat())
    if cached:
        return cached
    if gs.get_creds() is None:
        return {"status": "no_google", "spoken": "Google isn't connected.", "sections": [], "count": 0}
    start = datetime.datetime.combine(today - datetime.timedelta(days=1), datetime.time())
    end = datetime.datetime.combine(today, datetime.time())
    try:
        items = gs.mail_between(start, end) or []
    except Exception as e:
        print(f"Gmail error: {e}")
        return {"status": "error", "spoken": "I couldn't read your inbox.", "sections": [], "count": 0}
    second = []
    if gs.second_connected():
        try:
            second = gs.mail_between(start, end, account="second") or []
        except Exception as e:
            print(f"Gmail error (second): {e}")      # the main inbox is still summarized
    count = len(items) + len(second)
    if not count:
        data = {"status": "empty", "spoken": "You got no email yesterday.", "sections": [], "count": 0}
        save_brief("mail", today.isoformat(), data)
        return data
    tagged = [(f, s, p, "") for f, s, p in items] + [(f, s, p, "[second account] ") for f, s, p in second]
    lines = "\n".join(f"- {tag}From: {parseaddr(f)[0] or f} | Subject: {s} | Preview: {p[:200]}"
                      for f, s, p, tag in tagged)
    if second:
        lines = "Lines marked [second account] came to my second Gmail.\n" + lines
    prompt = (f"Today is {today.strftime('%A %Y-%m-%d')}. These are the emails I received yesterday. "
              'Reply with ONLY a JSON object with keys "spoken" (under 90 words, plain sentences for me to hear: '
              "first anything that needs me to act or reply, with the sender, then the rest grouped in one or two "
              'sentences; skip pure spam), "sections" (an array of objects {"source": one of "Gmail", "Second Gmail", '
              '"LinkedIn", "Instagram", "Other", "points": up to 4 short lines, most important first}; LinkedIn and '
              "Instagram notification emails get their own sections, from either inbox; leave out empty sections and "
              'spam) and "tasks" (an array of ' + TASK_FIELDS + 'Add a "from" key with the sender. Only clear things '
              "I must do because of these emails; [] if none). " + TASK_RULES + "\n\n" + lines)
    data = None
    try:
        response = ask_gemini(prompt, types.GenerateContentConfig(response_mime_type="application/json"))
        if response is not None:
            data = json.loads(response.text)
            if isinstance(data, list):
                data = data[0] if data else None
    except Exception as e:
        print(f"Mail briefing error: {e}")
    if not isinstance(data, dict) or not str(data.get("spoken") or "").strip():
        # no AI right now: a plain list from the headers, not saved, so the next try can still summarise
        senders = Counter(parseaddr(f)[0] or f for f, _, _ in items + second).most_common(3)
        sections = [{"source": src, "points": [f"{parseaddr(f)[0] or f}: {s}" for f, s, _ in mail[:4]]}
                    for src, mail in (("Gmail", items), ("Second Gmail", second)) if mail]
        return {"status": "no_ai", "count": count, "sections": sections,
                "spoken": f"You got {count} emails yesterday. I couldn't summarize them right now. "
                          "Most from " + ", ".join(n for n, _ in senders) + "."}
    sections = []
    for sec in data.get("sections") or []:
        if isinstance(sec, dict) and sec.get("points"):
            src = str(sec.get("source") or "Other")
            points = sec["points"] if isinstance(sec["points"], list) else [sec["points"]]
            sections.append({"source": src if src in BRIEF_SOURCES else "Other",
                             "points": [re.sub(r"[*#_`]", "", str(p)).strip() for p in points[:4] if str(p).strip()]})
    tasks = [t for t in (data.get("tasks") or []) if isinstance(t, dict) and t.get("title")]
    new_tasks = sum(add_suggestions("Gmail", [t], str(t.get("from") or "")) for t in tasks)
    result = {"status": "ok", "count": count, "sections": sections,
              "spoken": re.sub(r"[*#_`]", "", str(data["spoken"])).strip()}
    save_brief("mail", today.isoformat(), result)
    result["new_tasks"] = new_tasks                  # only reported on the run that found them
    return result

def yesterday_mail_briefing():
    if not google_ready():
        return
    b = build_mail_briefing()
    speak(b["spoken"])
    if b.get("new_tasks"):
        n = b["new_tasks"]
        speak(f"I put {n} possible task{'s' if n != 1 else ''} from your email in Incoming on the dashboard.")

def find_contact(text):
    """(name, email) of the first saved contact whose name appears as whole words in text, else None.
    Longer names are checked first, so 'rahul kumar' wins over 'rahul'."""
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT name, email FROM contacts").fetchall()
    conn.close()
    rows += [(n, a) for n, a in CONTACTS.items() if n.lower() not in {r[0].lower() for r in rows}]
    t = text.lower()
    for name, email in sorted(rows, key=lambda r: -len(r[0])):
        if re.search(rf"\b{re.escape(name.lower())}\b", t):
            return name, email
    return None

def say_address(addr):
    """rahul.k@gmail.com -> 'rahul dot k at gmail dot com', so it is clear when spoken."""
    return addr.replace("@", " at ").replace(".", " dot ")

def confirm_gmail_address(command):
    """For 'send it to <name>' when <name> is not saved: look them up in Gmail, read the address
    out, and only on a spoken yes save the contact and return (name, email). Otherwise None."""
    m = re.search(r"\bto\s+(?:my\s+)?([a-z][a-z ]*?)(?:\s+(?:please|now))?$", command)
    if not m:
        return None
    name = m.group(1).strip()
    try:
        found = gs.find_address(name)
    except Exception as e:
        print(f"Gmail lookup error: {e}")
        return None
    if not found:
        return None
    disp, addr = found[0]
    print(f"Gmail lookup for {name!r}: {found[:3]}")
    if "yes" not in ask(f"I found {disp} at {say_address(addr)}. Send it there? Say yes to confirm.").lower():
        return None
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT OR IGNORE INTO contacts (name, email) VALUES (?,?)", (name.title(), addr))
    conn.commit()
    conn.close()
    return name.title(), addr

def who_to_send_to(command, head):
    """If the command names nobody ('send it'), borrow the name from the draft's 'To:' line,
    giving 'send it to rahul'. A name said in the command always wins over the draft's."""
    command = re.sub(r"\s+to\s+(him|her|them)\b", "", command)
    if re.search(r"\bto\s+\w", command):
        return command
    to_name = next((l[4:] for l in head.split("\n") if l.startswith("To: ")), "")
    words = re.findall(r"[a-z]+", to_name.lower())
    titles = {"dr", "prof", "professor", "mr", "mrs", "ms", "sir", "madam", "maam", "dear"}
    to_name = " ".join([w for w in words if w not in titles] or words)
    return f"{command} to {to_name}" if to_name else command

def send_last_email(command, as_draft = False):
    if not LAST_EMAIL["text"]:
        speak("I haven't drafted anything yet.")
        return
    if not google_ready():
        return
    head, _,body = LAST_EMAIL["text"].partition("\n\n")
    subject = next((l[9:] for l in head.split("\n") if l.startswith("Subject: ")), "")
    command = who_to_send_to(command, head)
    match = find_contact(command)
    confirmed = False
    if not as_draft and not match:
        match = confirm_gmail_address(command)
        confirmed = match is not None
    try:
        if as_draft or not match:
            gs.draft(match[1] if match else "", subject,body)
            speak("Saved as a Gmail draft." if as_draft else
                  "I don't have a confirmed address for that person, so I saved it as a Gmail draft.")
        elif confirmed or "yes" in ask(f"Send this to {match[0]} ? Say yes to confirm.").lower():
            gs.send(match[1],subject,body)
            speak(f"Sent. I saved {match[0]} to your contacts." if confirmed else "Sent.")
        else:
            speak("Cancelled.")
    except Exception as e:
        print(f"Gmail error: {e}")
        speak("I couldn't do that.")
def guess_category(text, default="Other"):
    tokens = set(re.findall(r"[a-z]+", text.lower()))
    for cat, words in CATEGORY_WORDS.items():
        if any(w in tokens for w in words):
            return cat
    return default

def parse_amount(text):
    t = text.lower().replace("₹", " ")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:k\b|thousand)", t)
    if m:
        return float(m.group(1)) * 1000
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)", t)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None

def money(a):
    return f"{int(a)} rupees" if a == int(a) else f"{a:.2f} rupees"

def month_start():
    return datetime.datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

def log_expense_by_voice(command):
    amount = parse_amount(command)
    if amount is None:
        amount = parse_amount(ask("How much was it?", 10))
    if amount is None or amount <= 0:
        speak("I didn't catch the amount.")
        return
    m = re.search(r"\b(?:on|for)\s+(?:a\s+|an\s+|the\s+|my\s+)?(.+)$", command)
    note = m.group(1).strip() if m else ""
    if not note:
        note = ask("What was it for?", 10).strip()
    category = guess_category(note or command)
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT INTO expenses (amount, category, note, spent_at) VALUES (?,?,?,?)",
                 (amount, category, note, datetime.datetime.now().isoformat(timespec="seconds")))
    total = conn.execute("SELECT IFNULL(SUM(amount),0) FROM expenses WHERE spent_at >= ?",
                         (month_start().isoformat(timespec="seconds"),)).fetchone()[0]
    conn.commit()
    conn.close()
    speak(f"Logged {money(amount)} for {note or category}, under {category}.")
    if MONTHLY_BUDGET and total >= 0.8 * MONTHLY_BUDGET:
        speak(f"Heads up. You've spent {money(total)} of your {money(MONTHLY_BUDGET)} budget this month.")

def tell_spending(command):
    now = datetime.datetime.now()
    if "today" in command:
        start, label = now.replace(hour=0, minute=0, second=0, microsecond=0), "today"
    elif "week" in command:
        start, label = now - datetime.timedelta(days=7), "in the last 7 days"
    else:
        start, label = month_start(), "this month"
    cat = guess_category(command, default=None)
    sql = "SELECT category, SUM(amount) FROM expenses WHERE spent_at >= ?"
    args = [start.isoformat(timespec="seconds")]
    if cat:
        sql += " AND category=?"
        args.append(cat)
    conn = sqlite3.connect('friday.db')
    rows = conn.execute(sql + " GROUP BY category ORDER BY 2 DESC", args).fetchall()
    conn.close()
    if not rows:
        speak(f"No expenses logged {label}.")
        return
    total = sum(r[1] for r in rows)
    if cat:
        speak(f"You spent {money(total)} on {cat} {label}.")
        return
    speak(f"You spent {money(total)} {label}.")
    for c, amt in rows[:3]:
        speak(f"{c}: {money(amt)}")

def undo_last_expense():
    conn = sqlite3.connect('friday.db')
    row = conn.execute("SELECT id, amount, note, category FROM expenses ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        conn.close()
        speak("There's nothing to undo.")
        return
    conn.execute("DELETE FROM expenses WHERE id=?", (row[0],))
    conn.commit()
    conn.close()
    speak(f"Removed {money(row[1])}, {row[2] or row[3]}.")

# ---------- Finance tab: income and monthly bills (no Gemini) ----------
INCOME_TRIGGER = r"\b(?:got paid|received|earned|i got|log income|add income|income of)\b"

def log_income_by_voice(command):
    """'I got paid 5000 from my internship', 'received 2000 from dad', 'log income 1500'."""
    amount = parse_amount(command)
    if amount is None:
        amount = parse_amount(ask("How much did you get?", 10))
    if amount is None or amount <= 0:
        speak("I didn't catch the amount.")
        return
    m = re.search(r"\b(?:from|for)\s+(?:my\s+|the\s+|a\s+)?([a-z][a-z ]*)$", command)
    source = m.group(1).strip() if m else next((w for w in ("salary", "stipend", "internship", "freelance",
                                                            "pocket money", "scholarship", "refund") if w in command), "")
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT INTO income (amount, source, received_at) VALUES (?,?,?)",
                 (amount, source, datetime.datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    conn.close()
    speak(f"Logged {money(amount)} income" + (f" from {source}." if source else "."))

def undo_last_income():
    """'undo the last income': deletes the newest income row (like undo last expense)."""
    conn = sqlite3.connect('friday.db')
    row = conn.execute("SELECT id, amount, source FROM income ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        conn.close()
        speak("There's no income to undo.")
        return
    conn.execute("DELETE FROM income WHERE id=?", (row[0],))
    conn.commit()
    conn.close()
    speak(f"Removed {money(row[1])} income" + (f" from {row[2]}." if row[2] else "."))

def next_bill_date(day, today=None):
    """The next date a bill on this day of the month is due (31 in a short month = its last day)."""
    today = today or datetime.date.today()
    for add in (0, 1):
        y, m = today.year + (today.month + add - 1) // 12, (today.month + add - 1) % 12 + 1
        last = (datetime.date(y + m // 12, m % 12 + 1, 1) - datetime.timedelta(days=1)).day
        due = datetime.date(y, m, min(day, last))
        if due >= today:
            return due
    return due

def add_bill_by_voice(command):
    """'add a bill rent 8000 on the 5th', 'new subscription netflix 199 on 12'. Asks for what's missing."""
    m = re.search(r"\b(?:on|every)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\b", command)
    day = int(m.group(1)) if m else None
    rest = command[:m.start()] + command[m.end():] if m else command
    n = re.search(r"\b(?:bill|subscription|payment)\s+(?:for\s+|called\s+)?(?:my\s+|the\s+)?([a-z][a-z ]*?)\s*(?:of\s+|for\s+)?(?:rs\.?\s*|₹\s*)?\d", rest)
    name = n.group(1).strip() if n else ""
    amount = parse_amount(rest)
    if not name:
        name = ask("What's the bill called?", 8).strip()
    if amount is None:
        amount = parse_amount(ask(f"How much is {name or 'it'} each month?", 8))
    if day is None:
        d = re.search(r"\d{1,2}", ask("Which day of the month is it due?", 8) or "")
        day = int(d.group()) if d else None
    if not name or not amount or not day or not 1 <= day <= 31:
        speak("I didn't get all of it, so I didn't save the bill.")
        return
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT INTO bills (name, amount, day) VALUES (?,?,?)", (name.capitalize(), amount, day))
    conn.commit()
    conn.close()
    speak(f"Added {name}, {money(amount)} every month on day {day}. Next one is {next_bill_date(day):%A %d %B}.")

def list_bills():
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT name, amount, day FROM bills WHERE active=1").fetchall()
    conn.close()
    if not rows:
        speak("You have no bills saved. Say, add a bill rent 8000 on the 5th.")
        return
    rows.sort(key=lambda r: next_bill_date(r[2]))
    speak(f"You have {len(rows)} bills, {money(sum(r[1] for r in rows))} a month.")
    for name, amount, day in rows[:3]:
        speak(f"{name}, {money(amount)}, on {next_bill_date(day):%A %d %B}.")

def bill_date_in(day, year, month):
    """This bill's due date in a given month (31 in a short month = its last day)."""
    last = (datetime.date(year + month // 12, month % 12 + 1, 1) - datetime.timedelta(days=1)).day
    return datetime.date(year, month, min(day, last))

def bill_named(command):
    """The one saved bill whose name is in the command, else None. (id, name, amount, day, paid_for)"""
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT id, name, amount, day, paid_for FROM bills WHERE active=1").fetchall()
    conn.close()
    hit = [r for r in rows if re.search(rf"\b{re.escape(r[1].lower())}\b", command.lower())]
    return hit[0] if len(hit) == 1 else None

def pay_bill_by_voice(command):
    """'I paid the rent bill', 'paid netflix', 'mark wifi as paid': marks this month's bill paid and logs it as an
    expense under Bills (amount = the bill's, unless you say another). Already paid this month -> asks to pay ahead."""
    bill = bill_named(command)
    if not bill:
        bill = bill_named(ask("Which bill did you pay?", 8))
        if not bill:
            speak("I couldn't find that bill. Say my bills to hear them.")
            return
    bid, name, amount, day, paid_for = bill
    today = datetime.date.today()
    due = bill_date_in(day, today.year, today.month)
    if paid_for and paid_for >= due.isoformat():          # this month's is already paid: this would be next month's
        due = bill_date_in(day, today.year + today.month // 12, today.month % 12 + 1)
        if not is_yes(ask(f"{name} is already paid for this month. Pay {due:%B}'s now? Say yes or no.", 6)):
            speak("Okay, nothing logged.")
            return
    said = parse_amount(command)
    amount = said if said and said > 0 else amount
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT INTO expenses (amount, category, note, spent_at) VALUES (?,?,?,?)",
                 (amount, "Bills", f"{name} bill", datetime.datetime.now().isoformat(timespec="seconds")))
    conn.execute("UPDATE bills SET paid_for=? WHERE id=?", (due.isoformat(), bid))
    conn.commit()
    conn.close()
    speak(f"Marked {name} paid for {due:%B} and logged {money(amount)} under Bills.")

def remove_bill_by_voice(command):
    """'remove the netflix bill': stops it showing (kept in the table as inactive, so nothing is deleted)."""
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT id, name FROM bills WHERE active=1").fetchall()
    hit = [r for r in rows if re.search(rf"\b{re.escape(r[1].lower())}\b", command)]
    if len(hit) != 1:
        conn.close()
        speak("Which bill? " + ", ".join(r[1] for r in rows) + "." if rows else "You have no bills saved.")
        return
    conn.execute("UPDATE bills SET active=0 WHERE id=?", (hit[0][0],))
    conn.commit()
    conn.close()
    speak(f"Removed the {hit[0][1]} bill.")

JOURNAL_KINDS = {"task": "task", "tasks": "task", "event": "event", "events": "event",
                 "note": "note", "notes": "note"}
JOURNAL_TRIGGERS = ("rapid log", "bullet journal", "bullet", "journal")
DONE_WORDS = ("done", "complete", "completed", "finished")

def journal_rest(command):
    for t in JOURNAL_TRIGGERS:
        if t in command:
            return command.split(t, 1)[1].strip(" :,.")
    return command.strip(" :,.")

def journal_add(kind, text):
    if not text:
        text = ask(f"What's the {kind}?", 20).strip()
    if not text:
        speak("I didn't catch that.")
        return
    priority = 1 if re.search(r"\b(important|priority|urgent)\b", text) else 0
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT INTO journal (kind, text, day, priority, created_at) VALUES (?,?,?,?,?)",
                 (kind, text, datetime.date.today().isoformat(), priority,
                  datetime.datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    conn.close()
    speak(f"Logged {kind}{', marked important' if priority else ''}: {text}.")

def read_journal(command):
    day, label = datetime.date.today(), "today"
    if "yesterday" in command:
        day, label = day - datetime.timedelta(days=1), "yesterday"
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT kind, text, status, priority FROM journal WHERE day=? ORDER BY id",
                        (day.isoformat(),)).fetchall()
    conn.close()
    if not rows:
        speak(f"Nothing logged {label}.")
        return
    speak(f"{len(rows)} entr{'ies' if len(rows) != 1 else 'y'} {label}.")
    for kind, text, status, pr in rows[:8]:
        state = {"done": ", done", "migrated": ", migrated", "dropped": ", dropped"}.get(status, "")
        speak(f"{'Important ' if pr else ''}{kind}: {text}{state}")

def journal_done(rest):
    skip = DONE_WORDS + ("with", "the", "my", "a", "an", "it", "that", "task", "as")
    words = [w for w in re.findall(r"[a-z0-9']+", rest) if w not in skip]
    if not words:
        speak("Which one?")
        return
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT id, text FROM journal WHERE kind='task' AND status='open' "
                        "ORDER BY day DESC, id DESC").fetchall()
    best, best_score = None, 0
    for rid, text in rows:
        score = sum(1 for w in words if w in text.lower())
        if score > best_score:
            best, best_score = (rid, text), score
    if best:
        conn.execute("UPDATE journal SET status='done' WHERE id=?", (best[0],))
        conn.commit()
        speak(f"Done: {best[1]}.")
    else:
        speak("I couldn't find an open task like that.")
    conn.close()

def migrate_journal():
    today = datetime.date.today().isoformat()
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT id, text, priority FROM journal WHERE kind='task' AND status='open' "
                        "AND day < ? ORDER BY day, id LIMIT 5", (today,)).fetchall()
    if not rows:
        conn.close()
        speak("Nothing to migrate. Clean slate.")
        return
    speak(f"{len(rows)} open task{'s' if len(rows) != 1 else ''} from earlier. Say migrate, done or drop. Say stop to finish.")
    for rid, text, pr in rows:
        reply = ask(text, 10).lower()
        if "stop" in reply:
            break
        if any(k in reply for k in ("migrat", "move", "keep", "today", "yes")):
            conn.execute("UPDATE journal SET status='migrated' WHERE id=?", (rid,))
            conn.execute("INSERT INTO journal (kind, text, day, priority, created_at) VALUES ('task',?,?,?,?)",
                         (text, today, pr, datetime.datetime.now().isoformat(timespec="seconds")))
        elif any(k in reply for k in ("done", "complete", "finished")):
            conn.execute("UPDATE journal SET status='done' WHERE id=?", (rid,))
        elif any(k in reply for k in ("drop", "delete", "cancel", "scrap", "remove")):
            conn.execute("UPDATE journal SET status='dropped' WHERE id=?", (rid,))
        else:
            speak("Leaving it open.")
        conn.commit()
    conn.close()
    speak("Review finished.")

def journal_command(command):
    rest = journal_rest(command)
    words = rest.split()
    first = words[0] if words else ""
    kind = JOURNAL_KINDS.get(first)
    if kind:
        journal_add(kind, " ".join(words[1:]).strip(" :,."))
    elif "migrat" in command or "review" in command:
        migrate_journal()
    elif first in DONE_WORDS:
        journal_done(rest)
    elif not rest or first == "today" or any(k in command for k in ("read", "show", "what's", "what is", "yesterday")):
        read_journal(command)
    else:
        journal_add("note", rest)

NOTE_TRIGGER = r"\b(?:take (?:a )?note|note (?:this|that|down))\b"

# ---------- voice search over notes, journal, briefings and memory (Mofo "searchable memory"; no AI) ----------
NOTE_SEARCH = (r"\b(?:search|find|look up|look for|look through)\b.*\b(?:notes?|journal|memory)\b"
               r"|\bwhat did i (?:note|write|jot|save)\b|\bdo i have (?:any )?notes?\b")
SEARCH_STOP = {"the", "a", "an", "my", "of", "to", "in", "on", "for", "about", "and", "is", "it", "that", "this",
               "anything", "something", "any", "some", "with", "what", "did", "i", "me", "notes", "note"}

def best_sentence(text, words, limit=220):
    """The sentence of text that mentions the most search words, cut to `limit` characters."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text or "") if p.strip()]
    if not parts:
        return ""
    best = max(parts, key=lambda p: sum(re.search(rf"\b{re.escape(w)}", p.lower()) is not None for w in words))
    return best if len(best) <= limit else best[:limit].rsplit(" ", 1)[0] + "..."

def note_search(words):
    """Every note, journal entry, saved briefing and memory that mentions the words, best match first, then newest.
    Returns (score, date, kind, label, text). Plain SQLite: no Gemini, nothing leaves the PC."""
    like = " OR ".join(["{col} LIKE ?"] * len(words))
    args = [f"%{w}%" for w in words]
    conn = sqlite3.connect('friday.db')
    found = []
    for kind, text, day in conn.execute(f"SELECT kind, text, day FROM journal WHERE {like.format(col='text')}", args):
        found.append((day or "", "note" if kind == "note" else "journal", kind, text))
    for kind, day, title, data in conn.execute(f"SELECT kind, day, title, data FROM briefs WHERE {like.format(col='data')}", args):
        try:
            b = json.loads(data)
        except ValueError:
            continue
        if kind == "mail":
            text = " ".join([b.get("spoken") or ""] + [p for s in b.get("sections", []) for p in s.get("points", [])])
            found.append((day or "", "briefing", "mail", text))
        else:
            found.append((day or "", "briefing", b.get("chat") or title or "WhatsApp", b.get("summary", "")))
    mem_where = like.format(col="(key || ' ' || value)")
    for key, value in conn.execute("SELECT key, value FROM memory WHERE " + mem_where, args):
        found.append(("", "memory", key, value))
    conn.close()
    hit = lambda w, s: re.search(rf"\b{re.escape(w)}", s.lower()) is not None   # word start: "os" isn't "hostel"
    scored = [(sum(hit(w, label + " " + text) for w in words), day, kind, label, text)
              for day, kind, label, text in found]
    need = max(1, (len(words) + 1) // 2)          # at least half the words, so "dbms lab viva" isn't every "lab"
    return sorted([s for s in scored if s[0] >= need], key=lambda s: (s[0], s[1]), reverse=True)

def search_notes_by_voice(command):
    """'search my notes for the viva', 'what did I note about the DBMS lab', 'do I have notes on Arjun'."""
    m = re.search(r"\b(?:about|on|for|regarding|mentioning|with)\s+(.+)$", command)
    topic = (m.group(1) if m else "").strip(" ?.")
    if not topic:
        topic = ask("What should I look for?", 8).strip(" ?.")
    words = [w for w in re.findall(r"[a-z0-9]+", topic.lower()) if w not in SEARCH_STOP and len(w) > 1]
    if not words:
        speak("I didn't catch what to look for.")
        return
    hits = note_search(words)
    if not hits:
        speak(f"I couldn't find anything about {topic} in your notes, journal, briefings or memory.")
        return
    speak(f"I found {len(hits)} {'match' if len(hits) == 1 else 'matches'} for {topic}.")
    for score, day, kind, label, text in hits[:3]:
        when = ""
        try:
            d = datetime.date.fromisoformat(day[:10])
            when = f"On {d.day} {d:%B}, "
        except ValueError:
            pass
        line = best_sentence(text, words)
        if kind == "memory":
            speak(f"You told me {label} is {text}.")
        elif kind == "note":
            speak(f"{when}you noted: {line}")
        elif kind == "journal":
            speak(f"{when}your journal has a {label}: {line}")
        elif label == "mail":
            speak(f"{when}your mail briefing said: {line}")
        else:
            speak(f"{when}the {label} WhatsApp summary said: {line}")
    if len(hits) > 3:
        speak(f"The rest are on the Notes tab. Search for {topic} there.")

def take_note(command):
    """Speak anything: it is saved to the journal as a note, and any clear to-dos in it become
    tasks with priority and due date. One Gemini call; if Gemini fails the raw note is still saved."""
    m = re.search(NOTE_TRIGGER + r"[\s:,.-]*(.*)$", command)
    text = m.group(1).strip() if m else ""
    if len(text.split()) < 3:
        text = ask("Go ahead, I'm listening.", 30).strip()
    if not text:
        speak("I didn't catch that.")
        return
    r = save_note(text, add_tasks=False)          # the note is saved; tasks wait for your answer
    if not r["ok"]:
        speak("Noted. I couldn't check it for tasks right now.")
        return
    items = r["items"]
    if not items:
        speak("Noted.")
        return
    n = len(items)
    answer = ask(f"Noted. I spotted {n} task{'s' if n != 1 else ''}: {', '.join(r['titles'])}"
                 f"{' and more' if n > 3 else ''}. Add {'them' if n != 1 else 'it'}?", 5)
    if is_yes(answer):
        saved = insert_tasks(items)
        speak(f"Added {saved}." if saved else "They're already in your tasks.")
    else:
        add_suggestions("Note", items)
        speak(f"Okay. I left {'them' if n != 1 else 'it'} in Incoming on your dashboard, to accept or ignore later.")

NOTE_BODY = ('"note" (my note cleaned up in one or two short sentences: fix obvious mis-hearings, keep my meaning, '
             'invent nothing) and "tasks" (an array of ' + TASK_FIELDS +
             "Only include clear things I need to do; use [] if there are none). " + TASK_RULES)

def save_note(text, audio=None, mime="audio/wav", add_tasks=True):
    """One Gemini call turns a note (text, or a recording) into a cleaned journal note plus tasks.
    Returns {"ok", "note", "saved", "titles", "items", "transcript"}. With add_tasks=False the tasks are only
    returned (in "items"), so the caller can ask first. Text notes are saved even if Gemini fails;
    a recording Gemini couldn't hear comes back with note "" and nothing saved."""
    now = datetime.datetime.now()
    head = f"Today is {now.strftime('%A %Y-%m-%d')} and the time is {now.strftime('%H:%M')}. "
    if audio is not None:
        contents = [types.Part.from_bytes(data=audio, mime_type=mime),
                    head + 'This is a voice note I recorded. Reply with ONLY a JSON object with keys '
                    '"transcript" (exactly what I said), ' + NOTE_BODY]
    else:
        contents = (head + f"I spoke this note aloud, so it may be mis-transcribed:\n{text}\n\n"
                    "Reply with ONLY a JSON object with keys " + NOTE_BODY)
    transcript = text or ""
    note, items, ok = transcript, [], False
    try:
        response = ask_gemini(contents, types.GenerateContentConfig(response_mime_type="application/json"))
        if response is not None:
            data = json.loads(response.text)
            if isinstance(data, list):
                data = data[0] if data else {}
            transcript = str(data.get("transcript") or transcript).strip()
            note = str(data.get("note") or transcript).strip()
            items = data.get("tasks") or []
            if isinstance(items, dict):
                items = [items]
            ok = True
            if isinstance(response, LocalReply) and text:
                # the small local model mangles notes (copies the instructions) and returns no tasks here,
                # so keep my own words and ask it again with the simpler task-list prompt it handles well
                note = text
                if not items:
                    local = ask_local(tasks_prompt(text), types.GenerateContentConfig(response_mime_type="application/json"))
                    found = json.loads(local.text) if local else []
                    items = found if isinstance(found, list) else [found]
    except Exception as e:
        print(f"Note error: {e}")
    if not note:
        return {"ok": False, "note": "", "saved": 0, "titles": [], "items": [], "transcript": ""}
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT INTO journal (kind, text, day, priority, created_at) VALUES (?,?,?,?,?)",
                 ("note", note, now.date().isoformat(), 0, now.isoformat(timespec="seconds")))
    conn.commit()
    conn.close()
    items = [it for it in items if isinstance(it, dict) and str(it.get("title", "")).strip()]
    saved = insert_tasks(items) if items and add_tasks else 0
    titles = [str(it["title"]).strip() for it in items][:3]
    return {"ok": ok, "note": note, "saved": saved, "titles": titles, "items": items, "transcript": transcript}

def is_yes(answer):
    """A spoken yes. 'no', 'don't', 'not now', 'later' win, so 'no, don't add them' is a no."""
    a = (answer or "").lower()
    if re.search(r"\b(no|nope|nah|don'?t|do not|not|later|skip|cancel)\b", a):
        return False
    return bool(re.search(r"\b(yes|yeah|yep|yup|sure|add|okay|ok|please|go ahead|do it)\b", a))

VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_notes")
AUDIO_TYPES = {"audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav", "audio/mpeg": "mp3", "audio/mp3": "mp3",
               "audio/aac": "aac", "audio/ogg": "ogg", "audio/flac": "flac", "audio/aiff": "aiff",
               "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/m4a": "m4a", "audio/webm": "webm", "audio/amr": "amr"}

def transcribe_wav(audio):
    """Free Google speech-to-text (the same one listen() uses) for a WAV recording. '' if it fails."""
    try:
        r = sr.Recognizer()
        with sr.AudioFile(io.BytesIO(audio)) as source:
            data = r.record(source)
        return r.recognize_google(data, language="en-IN")
    except Exception as e:
        print(f"Voice note transcription failed: {e}")
        return ""

def voice_note_from_dashboard(audio, mime):
    """A recording sent from the dashboard's mic button: kept in voice_notes/, then saved like 'take a note'
    (journal note + tasks). Gemini hears it directly; if Gemini can't, a WAV is transcribed for free and the
    text goes through the normal note path (which can fall back to Ollama)."""
    mime = (mime or "audio/wav").split(";")[0].strip().lower()
    mime = {"audio/mp3": "audio/mpeg", "audio/x-wav": "audio/wav", "audio/wave": "audio/wav"}.get(mime, mime)
    os.makedirs(VOICE_DIR, exist_ok=True)
    name = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3] + "." + AUDIO_TYPES.get(mime, "audio")
    with open(os.path.join(VOICE_DIR, name), "wb") as f:
        f.write(audio)                                   # nothing is lost even if transcription fails
    r = save_note(None, audio, "audio/mp3" if mime == "audio/mpeg" else mime, add_tasks=False)
    if not r["note"] and mime == "audio/wav":
        text = transcribe_wav(audio)
        if text:
            r = save_note(text, add_tasks=False)
    r["file"] = name
    r["incoming"] = add_suggestions("Voice note", r["items"]) if r["items"] else 0   # Accept/Ignore on the dashboard
    del r["items"]
    if r["note"]:
        msg = f"Voice note saved: {r['note']}"
        if r["incoming"]:
            msg += f" {r['incoming']} possible task{'s' if r['incoming'] != 1 else ''} in Incoming: {', '.join(r['titles'])}."
        dashboard.log("friday", msg)
    return r

WHATSAPP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "whatsapp")
WHATSAPP_TRIGGER = r"\bwhat'?s ?app\b"
WA_BRIEF = {}   # (file, modified time) -> (summary, tasks), so asking again costs no Gemini call
WA_SKIP = ("<media omitted>", "this message was deleted", "you deleted this message",
           "messages and calls are end-to-end encrypted")
WA_LINE = re.compile(r"^\[?(\d{1,2}/\d{1,2}/\d{2,4}),? \d{1,2}:\d{2}(?::\d{2})?(?:\s?[apAP]\.?[mM]\.?)?\]?\s?(?:- )?(.*)$")

def read_whatsapp_export(path, max_chars=8000):
    """Messages from a WhatsApp 'Export chat' file (.txt, or the .zip from iPhone), one per line as
    '[date] Name: text', media and system lines removed, trimmed to the most recent max_chars."""
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".txt")]
            if not names:
                return ""
            raw = z.read(names[0]).decode("utf-8", errors="replace")
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            raw = f.read()
    lines = []
    for line in raw.replace(" ", " ").replace("‎", "").splitlines():
        line = line.strip()
        if not line or any(s in line.lower() for s in WA_SKIP) or line.lower().endswith(" omitted"):
            continue
        m = WA_LINE.match(line)
        if m:
            if ": " in m.group(2):         # no "Name: " means a system line like "X added Y"
                lines.append(f"[{m.group(1)}] {m.group(2)}")
        elif lines:
            lines[-1] += " " + line        # second line of a multi-line message
    return "\n".join(lines)[-max_chars:]

def newest_whatsapp_export():
    os.makedirs(WHATSAPP_DIR, exist_ok=True)
    files = [os.path.join(WHATSAPP_DIR, f) for f in os.listdir(WHATSAPP_DIR)
             if f.lower().endswith((".txt", ".zip"))]
    return max(files, key=os.path.getmtime) if files else None

def summarize_whatsapp():
    """Summary of the newest chat export in the whatsapp folder, plus possible tasks added on a spoken yes.
    One Gemini call per export."""
    path = newest_whatsapp_export()
    if not path:
        speak("Export a WhatsApp chat and put the file in the whatsapp folder inside FRIDAY first.")
        return
    name = re.sub(r"(?i)^whatsapp chat (?:with|-)\s*|\.(?:txt|zip)$", "", os.path.basename(path)).strip() or "that chat"
    key = (path, os.path.getmtime(path))
    if key not in WA_BRIEF:
        text = read_whatsapp_export(path)
        if not text:
            speak("I couldn't find any messages in that file.")
            return
        now = datetime.datetime.now()
        prompt = (
            f"Today is {now.strftime('%A %Y-%m-%d')}. Below are the latest messages from my WhatsApp chat "
            f"'{name}' (dates are day/month/year). Reply with ONLY a JSON object with keys \"summary\" "
            "(what has been happening, under 80 words, plain sentences to be read aloud, most recent and most "
            "important first) and \"tasks\" (an array of " + TASK_FIELDS + "Only clear deadlines, submissions, "
            "payments or plans that I or the whole group must act on; use [] if there are none). "
            + TASK_RULES + "\n\nChat:\n" + text)
        try:
            response = ask_gemini(prompt, types.GenerateContentConfig(response_mime_type="application/json"))
            data = json.loads(response.text) if response is not None else None
        except Exception as e:
            print(f"WhatsApp summary error: {e}")
            data = None
        if isinstance(data, list):
            data = data[0] if data else {}
        if not isinstance(data, dict):
            speak("I couldn't summarize it right now.")
            return
        items = data.get("tasks") or []
        if isinstance(items, dict):
            items = [items]
        items = [it for it in items if isinstance(it, dict) and it.get("title")]
        WA_BRIEF[key] = (re.sub(r"[*#_`]", "", str(data.get("summary") or "")).strip(), items)
        save_brief("whatsapp", datetime.date.today().isoformat(), {"chat": name, "summary": WA_BRIEF[key][0]}, title=name)
    summary, items = WA_BRIEF[key]
    speak(f"From {name}: {summary}" if summary else f"Nothing much going on in {name}.")
    if items:
        titles = ", ".join(str(it["title"]) for it in items[:3])
        answer = (ask(f"I spotted {len(items)} possible task{'s' if len(items) != 1 else ''}: {titles}. "
                      + ("Add them?" if len(items) != 1 else "Add it?"), 5) or "").lower()
        if is_yes(answer):
            saved = insert_tasks(items)
            speak(f"Added {saved}." if saved else "They're already in your tasks.")
        else:
            add_suggestions("WhatsApp", items, name)
            speak("Okay. I left them in Incoming on your dashboard, to accept or ignore later.")

ROUTINE_TEACH = r"\b(?:teach|create|make|add|new|set up|save|record)\b.*\broutine\b"
ROUTINE_LIST = r"\b(?:my|list|show|what are)\b.*\broutines\b"
ROUTINE_DELETE = r"\b(?:delete|remove|forget)\b.*\broutine\b"
ROUTINE_RUN_WORDS = r"^(?:please\s+)?(?:let'?s\s+)?(?:run|start|do|begin|launch|activate)?\s*(?:the\s+|my\s+)?(.*?)(?:\s+routine)?$"
ROUTINE_DONE = r"^(?:done|that'?s it|that'?s all|finish(?:ed)?|stop|end|nothing|no more)\b"
ROUTINE_BLOCKED = r"\broutines?\b|\bscreen\b|\bexit\b|\b(?:apply|undo)\b.*\bfix\b|\bfix (?:it|that|this|the)\b|\bcomplete everything\b"
ROUTINE_MAX_STEPS = 10

def routine_name(text):
    return re.sub(r"^(?:the|my|a|an)\s+|[^\w\s']", "", (text or "").lower()).strip()

def get_routine(name):
    conn = sqlite3.connect('friday.db')
    row = conn.execute("SELECT name, steps FROM routines WHERE name=?", (routine_name(name),)).fetchone()
    conn.close()
    return (row[0], json.loads(row[1])) if row else None

def routine_for(command):
    """'deep work', 'start deep work', 'run the deep work routine' -> (name, steps) when that routine is saved."""
    m = re.match(ROUTINE_RUN_WORDS, command.strip(" .!?"))
    return get_routine(m.group(1)) if m and m.group(1) else None

def teach_routine(command):
    """'teach a routine called deep work': asks for the steps one at a time ('done' ends), reads them back, saves on yes.
    Each step is any normal command; running the routine feeds them to the main loop as if typed."""
    m = re.search(r"\broutine\b\s*(?:called|named|for)?\s*(.*)$", command)   # "...routine called deep work"
    before = re.search(r"\b(?:teach|create|make|add|new|set up|save|record)\b\s*(?:me\s+)?(?:(?:a|an|the|new|my)\s+)*(.*?)\s*\broutine\b", command)
    name = routine_name(m.group(1) if m else "") or routine_name(before.group(1) if before else "")   # "...a deep work routine"
    if not name:
        name = routine_name(ask("What should I call the routine?"))
    if not name:
        speak("I didn't catch a name, so I left it.")
        return
    if get_routine(name) and not is_yes(ask(f"You already have a routine called {name}. Replace it?")):
        speak("Okay, I kept the old one.")
        return
    speak(f"Tell me the steps for {name}, one at a time, the way you'd say them to me. When you're finished, say just the word done.")
    steps = []
    while len(steps) < ROUTINE_MAX_STEPS:
        step = (ask(f"Step {len(steps) + 1}?") or "").lower().strip(" .")
        # "open vs code done" (said in one breath) -> "open vs code"; "then open youtube" -> "open youtube"
        step = re.sub(r"[\s,.]+(?:done|that'?s it|that'?s all|next)$", "", re.sub(r"^(?:and\s+)?then\s+", "", step)).strip(" ,.")
        if not step or re.match(ROUTINE_DONE, step):
            break
        if re.search(ROUTINE_BLOCKED, step) or routine_for(step):
            speak("That one can't go in a routine. Next step, or say done.")
            continue
        steps.append(step)
    if not steps:
        speak("No steps, so I didn't save it.")
        return
    if not is_yes(ask(f"{name}: " + ", then ".join(steps) + ". Save it?")):
        speak("Okay, not saved.")
        return
    conn = sqlite3.connect('friday.db')
    conn.execute("INSERT OR REPLACE INTO routines(name, steps, created_at) VALUES (?,?,?)",
                 (name, json.dumps(steps), datetime.datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    conn.close()
    speak(f"Saved. Say {name} to run it.")

def run_routine(routine):
    """Puts the steps at the front of TYPED_QUEUE, so the main loop runs each one next, exactly like a typed command."""
    name, steps = routine
    speak(f"Starting {name}.")
    TYPED_QUEUE[0:0] = steps

def list_routines():
    conn = sqlite3.connect('friday.db')
    rows = conn.execute("SELECT name, steps FROM routines ORDER BY name").fetchall()
    conn.close()
    if not rows:
        speak("You have no routines yet. Say teach a routine to make one.")
        return
    speak(f"You have {len(rows)} routine{'s' if len(rows) != 1 else ''}. "
          + " ".join(f"{n}: {', then '.join(json.loads(s))}." for n, s in rows))

def delete_routine(command):
    m = re.search(r"\b(?:delete|remove|forget)\b\s*(.*?)\s*\broutine\b\s*(?:called|named)?\s*(.*)$", command)
    name = routine_name((m.group(1) or m.group(2)) if m else "") or routine_name(ask("Which routine?"))
    routine = get_routine(name)
    if not routine:
        speak(f"I don't have a routine called {name}." if name else "I didn't catch which one.")
        return
    if not is_yes(ask(f"Delete the {routine[0]} routine?")):
        speak("Okay, kept it.")
        return
    conn = sqlite3.connect('friday.db')
    conn.execute("DELETE FROM routines WHERE name=?", (routine[0],))
    conn.commit()
    conn.close()
    speak(f"Deleted {routine[0]}.")

# ---------- find files (Atticus): searches file NAMES in your user folders, nothing is read or sent anywhere ----------
FILE_TYPES = {"pdf": ("pdf",), "word": ("doc", "docx"), "doc": ("doc", "docx"), "docx": ("doc", "docx"),
              "excel": ("xls", "xlsx", "csv"), "spreadsheet": ("xls", "xlsx", "csv"), "csv": ("csv",),
              "ppt": ("ppt", "pptx"), "powerpoint": ("ppt", "pptx"), "presentation": ("ppt", "pptx"), "slides": ("ppt", "pptx"),
              "photo": ("jpg", "jpeg", "png", "heic", "webp"), "picture": ("jpg", "jpeg", "png", "heic", "webp"),
              "image": ("jpg", "jpeg", "png", "gif", "heic", "webp"), "video": ("mp4", "mkv", "mov", "avi"),
              "zip": ("zip", "rar", "7z"), "song": ("mp3", "wav", "m4a"), "audio": ("mp3", "wav", "m4a")}
FILE_WORDS = r"files?|documents?|docs?|pdfs?|folders?|photos?|pictures?|images?|videos?|spreadsheets?|excel|word file|ppts?|powerpoint|presentations?|slides|zip"
FILE_FIND = (rf"\b(?:find|search for|search|look for|locate|where(?:'s| is| are| did i (?:put|save|keep))?)\b.*\b(?:{FILE_WORDS})\b"
             r"|\b(?:find|search|look for|locate)\b.*\bin my (?:downloads|desktop|documents|pictures|videos|music)\b")
FILE_PICK = (r"^(?:open|show|reveal)\s+(?:me\s+)?(?:the\s+)?(it|that|this|first|second|third|1st|2nd|3rd|last|number \w+|one|two|three)"
             r"(?:\s+(?:one|file|result))?(\s+in\s+(?:the\s+|its\s+)?folder|\s+folder)?$|^(?:open|show)\s+(?:me\s+)?(?:the|its)\s+folder$")
FILE_PLACES = ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music")
FILE_SKIP_DIRS = {"node_modules", "__pycache__", "venv", ".venv", "site-packages", "appdata", "$recycle.bin", ".git"}
FILE_SECRET = re.compile(r"^(?:\.env.*|token.*\.json|client_secret.*\.json)$", re.I)
FILE_NO_OPEN = {"exe", "bat", "cmd", "ps1", "vbs", "js", "msi", "lnk", "reg", "scr", "py", "pyw", "jar", "com", "hta"}
FILE_STOP = {"find", "search", "for", "look", "locate", "where", "is", "are", "did", "i", "put", "save", "saved", "keep",
             "my", "the", "a", "an", "me", "can", "you", "please", "called", "named", "file", "files", "document", "documents",
             "doc", "docs", "folder", "folders", "in", "on", "from", "of", "about", "with", "that", "it", "s", "latest", "last",
             "newest", "recent", "some", "any", "all", "to", "and"}
FOUND = {"time": 0, "files": []}

def file_roots():
    home = os.path.expanduser("~")
    roots = [os.path.join(home, p) for p in FILE_PLACES]
    roots += [os.path.join(home, "OneDrive", p) for p in ("Desktop", "Documents", "Pictures")]
    return [r for r in roots if os.path.isdir(r)]

def file_query(command):
    """'find my dbms report pdf in downloads' -> (['dbms', 'report'], ('pdf',), 'Downloads', folders_wanted)"""
    words = re.findall(r"[a-z0-9+]+", command.lower())
    place = next((p for p in FILE_PLACES if p.lower() in words), None)
    exts, keep = (), []
    for w in words:
        t = FILE_TYPES.get(w) or FILE_TYPES.get(w.rstrip("s"))
        if t and not exts:
            exts = t
        elif not t and w not in FILE_STOP and (not place or w != place.lower()):
            keep.append(w)
    return keep, exts, place, bool(re.search(r"\bfolders?\b", command))

def find_files(words, exts=(), place=None, folders=False, limit=2.5):
    """Names (not contents) under the user folders whose words start with every spoken word, newest first.
    Skips hidden/system/code-library folders and secret files; gives up after `limit` seconds."""
    roots = [r for r in file_roots() if not place or os.path.basename(r).lower() == place.lower()]
    pats = [re.compile(rf"(?:^|[^a-z0-9]|(?<=[a-z])(?=[0-9])){re.escape(w)}") for w in words]
    hits, start = [], time.time()
    for root in roots:
        for here, dirs, names in os.walk(root):
            if time.time() - start > limit:
                break
            dirs[:] = [d for d in dirs if not d.startswith((".", "$")) and d.lower() not in FILE_SKIP_DIRS
                       and here.count(os.sep) - root.count(os.sep) < 6]
            for n in (dirs if folders else names):
                low = n.lower()
                if FILE_SECRET.match(n) or (exts and low.rsplit(".", 1)[-1] not in exts):
                    continue
                if all(p.search(low) for p in pats):
                    path = os.path.join(here, n)
                    try:
                        hits.append((os.path.getmtime(path), path))
                    except OSError:
                        pass
    return [p for _, p in sorted(hits, reverse=True)]

def file_age(path):
    day =datetime.date.fromtimestamp(os.path.getmtime(path))
    days = (datetime.date.today() - day).days
    return ("today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago" if days < 30
            else day.strftime("%B %Y"))

def file_place(path):
    home = os.path.expanduser("~")
    parent = os.path.dirname(path)
    rel = os.path.relpath(parent, home) if parent.lower().startswith(home.lower()) else parent
    return rel.replace(os.sep, ", ")

def find_files_by_voice(command):
    words, exts, place, folders = file_query(command)
    if not words and not exts:
        words, exts, place, folders = file_query(ask("What's the file called?") or "")
        if not words and not exts:
            speak("I didn't catch the file name.")
            return
    files = find_files(words, exts, place, folders)
    FOUND.update(time=time.time(), files=files)
    what = " ".join(words) or "that"
    if not files:
        speak(f"I couldn't find any {'folder' if folders else 'file'} matching {what}"
              + (f" in {place}." if place else " in your Desktop, Documents, Downloads, Pictures, Videos or Music."))
        return
    top = files[:3]
    speak(f"I found {len(files)}. Newest first." if len(files) > 1 else "I found one.")
    for i, p in enumerate(top, 1):
        speak((f"{i}. " if len(top) > 1 else "") + f"{os.path.basename(p)}, in {file_place(p)}, from {file_age(p)}.")
    speak("Say open it, or show it in the folder." if len(top) == 1 else "Say open the first one, or show the second in the folder.")

def open_path(path):
    os.startfile(path)

def show_in_folder(path):
    subprocess.Popen(["explorer.exe", "/select,", path])

def pick_found_file(command):
    """'open the first one', 'open it', 'show the second in the folder', 'open the folder' after a file search.
    Programs and scripts (FILE_NO_OPEN) are only shown in their folder, never run by voice."""
    text = command.strip(" .!?")
    m = re.match(FILE_PICK, text)
    which = (m.group(1) or "it") if m else "it"
    folder = text.endswith("folder")
    nums = {"first": 0, "1st": 0, "one": 0, "1": 0, "second": 1, "2nd": 1, "two": 1, "2": 1,
            "third": 2, "3rd": 2, "three": 2, "3": 2, "last": -1}
    n = nums.get(which.replace("number ", ""), 0)
    files = FOUND["files"]
    if not files or n >= len(files):
        speak("I don't have that one. Ask me to find the file again.")
        return
    path = files[n]
    name = os.path.basename(path)
    if not os.path.exists(path):
        speak("That file isn't there any more.")
        return
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if folder:
        show_in_folder(path)
        speak(f"Showing {name} in its folder.")
    elif ext in FILE_NO_OPEN:
        show_in_folder(path)
        speak(f"{name} is a program or script, so I won't run it by voice. I've shown it in its folder.")
    else:
        open_path(path)
        speak(f"Opening {name}.")

# ---------- read the screen (Atticus): one screenshot -> one Gemini request, only when asked out loud ----------
SCREEN_TRIGGER = (r"\b(?:what'?s|what is|read|look at|explain|summari[sz]e|describe|check|see|help me with|what does)\b"
                  r".*\b(?:my|the|this|on)\s+screen\b|\bwhat am i looking at\b")
SCREEN_MAX_WIDTH = 1600

def grab_screen(max_width=SCREEN_MAX_WIDTH):
    """The primary screen as PNG bytes, in memory only (never saved to disk). Plain Windows GDI through ctypes and
    numpy, so no extra package; scaled down to max_width so the request stays small."""
    import ctypes, struct, zlib
    from ctypes import wintypes
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    H_ = ctypes.c_void_p
    u.GetDC.restype = H_; u.GetDC.argtypes = [H_]
    u.ReleaseDC.argtypes = [H_, H_]
    g.CreateCompatibleDC.restype = H_; g.CreateCompatibleDC.argtypes = [H_]
    g.CreateCompatibleBitmap.restype = H_; g.CreateCompatibleBitmap.argtypes = [H_, ctypes.c_int, ctypes.c_int]
    g.SelectObject.restype = H_; g.SelectObject.argtypes = [H_, H_]
    g.SetStretchBltMode.argtypes = [H_, ctypes.c_int]
    g.StretchBlt.argtypes = [H_] + [ctypes.c_int] * 4 + [H_] + [ctypes.c_int] * 4 + [wintypes.DWORD]
    g.GetDIBits.argtypes = [H_, H_, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    g.DeleteObject.argtypes = [H_]; g.DeleteDC.argtypes = [H_]
    try:
        u.SetProcessDPIAware()          # otherwise a 125%/150% display gives only part of the screen
    except Exception:
        pass
    w, h = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    scale = min(1.0, max_width / w)
    W, H = int(w * scale), int(h * scale)

    class BMI(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]
    src = u.GetDC(None)
    mem = g.CreateCompatibleDC(src)
    bmp = g.CreateCompatibleBitmap(src, W, H)
    try:
        g.SelectObject(mem, bmp)
        g.SetStretchBltMode(mem, 4)                                       # HALFTONE: smooth downscale
        g.StretchBlt(mem, 0, 0, W, H, src, 0, 0, w, h, 0x00CC0020)        # SRCCOPY
        bmi = BMI(ctypes.sizeof(BMI), W, -H, 1, 32, 0, 0, 0, 0, 0, 0)     # negative height = top row first
        buf = ctypes.create_string_buffer(W * H * 4)
        if not g.GetDIBits(mem, bmp, 0, H, buf, ctypes.byref(bmi), 0):
            raise OSError("GetDIBits failed")
    finally:
        g.DeleteObject(bmp); g.DeleteDC(mem); u.ReleaseDC(None, src)
    rgb = np.frombuffer(buf.raw, np.uint8).reshape(H, W, 4)[:, :, 2::-1]   # BGRA -> RGB
    rows = np.hstack([np.zeros((H, 1), np.uint8), np.ascontiguousarray(rgb).reshape(H, W * 3)]).tobytes()
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))

def screen_question(command, typed=False):
    """'what's on my screen', 'explain the error on my screen': ONE Gemini request with a screenshot of the primary
    screen and your question. Only when asked OUT LOUD: the dashboard has no login, so a typed request could come
    from another device and send a picture of this PC's screen to Google. No local fallback (Ollama can't see)."""
    if typed:
        speak("I only look at the screen when you ask me out loud at the PC.")
        return
    try:
        png = grab_screen()
    except Exception as e:
        print("Screen grab failed:", e)
        speak("I couldn't take a picture of the screen.")
        return
    prompt = (f'This is a screenshot of my Windows screen. I asked: "{command}". Answer in one to three short '
              "sentences that will be spoken aloud: plain text, no markdown, no lists. If I just asked what is on "
              "screen, say which app or page it is and the main thing on it. If there is an error, say what it means "
              "and the likely fix. Never read out passwords, API keys, tokens, card or account numbers, or full email "
              'addresses: say "a password", "an email address" and so on instead.')
    response = ask_gemini([types.Part.from_bytes(data=png, mime_type="image/png"), prompt], retries=1)
    text = re.sub(r"[*#_`]", "", getattr(response, "text", "") or "").strip() if response else ""
    speak(text or "I couldn't read the screen right now. Gemini may be out of requests for today.")

# ---------- move windows (Atticus): plain Win32 through ctypes, no AI, nothing leaves the PC ----------
WINDOW_TRIGGER = (r"\b(?:maximi[sz]e|minimi[sz]e|un-?maximi[sz]e|full ?screen|snap|switch to|bring up|side by side)\b"
                  r"|\bshow (?:me )?(?:the )?desktop\b"
                  r"|\b(?:move|put|send)\b.*(?:\b(?:left|right)\b|\b(?:other|next|second|another) (?:screen|monitor|display)\b)"
                  r"|^(?:please\s+)?close\b|\bclose (?:the |my |this |that )?\w+(?: \w+)? (?:window|app)\b"
                  r"|\b(?:restore|bring back|unminimi[sz]e) (?:everything|all|my windows|the windows)\b")
WINDOW_NOISE = (r"\b(?:please|can you|could you|un-?maximi[sz]e|maximi[sz]e|minimi[sz]e|restore|full ?screen|snap|move|"
                r"put|send|switch to|bring up|close|hide|the|my|this|that|it|window|windows|app|to|on|onto|in|of|half|"
                r"side|left|right|screen|monitor|display|other|next|second|another)\b")
WINDOW_EXE = {"chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "microsoft edge": "msedge",
              "visual studio code": "code", "file explorer": "explorer", "word": "winword", "powerpoint": "powerpnt",
              "excel": "excel", "spotify": "spotify", "discord": "discord", "brave": "brave", "firefox": "firefox"}

def _win():
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    try:
        u.SetProcessDPIAware()          # real pixel coordinates on scaled displays
    except Exception:
        pass
    return ctypes, wintypes, u

def list_windows():
    """Visible app windows, front to back: [(hwnd, title, exe stem)]. Skips tool windows, owned popups,
    hidden (cloaked) Store-app frames and the desktop."""
    ctypes, wintypes, u = _win()
    k = ctypes.windll.kernel32
    dwm = ctypes.windll.dwmapi
    k.OpenProcess.restype = ctypes.c_void_p
    k.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    out = []

    def each(hwnd, _):
        if not u.IsWindowVisible(hwnd) or u.GetWindow(hwnd, 4) or u.GetWindowLongW(hwnd, -20) & 0x80:
            return True
        cloaked = wintypes.DWORD()
        dwm.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
        n = u.GetWindowTextLengthW(hwnd)
        if cloaked.value or not n:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        h = k.OpenProcess(0x1000, False, pid.value)
        if h:
            size = wintypes.DWORD(260)
            path = ctypes.create_unicode_buffer(260)
            if k.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                exe = os.path.splitext(os.path.basename(path.value))[0].lower()
            k.CloseHandle(h)
        if buf.value != "Program Manager":
            out.append((hwnd, buf.value, exe))
        return True
    u.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(each), 0)
    return out

def active_window():
    _, _, u = _win()
    return u.GetForegroundWindow()

def find_window(name):
    """'chrome' / 'vs code' / 'notepad' / 'dbms report' -> the frontmost matching window's hwnd (exe name first,
    then every spoken word in the title), or None."""
    key = app_words(name)
    key = APP_ALIASES.get(key, key)
    if not key:
        return None
    exe = WINDOW_EXE.get(key, key.replace(" ", ""))
    wins = list_windows()
    for hwnd, title, stem in wins:
        if exe in (stem, stem.split(".")[0]):      # WhatsApp's exe is "whatsapp.root"
            return hwnd
    words = key.split()
    for hwnd, title, stem in wins:
        if all(re.search(rf"\b{re.escape(w)}\b", app_words(title)) for w in words):
            return hwnd
    return None

def window_do(hwnd, action):
    """max / min / restore / focus / left / right / monitor (next screen) / close, on one window."""
    ctypes, wintypes, u = _win()
    if action == "close":
        u.PostMessageW(hwnd, 0x10, 0, 0)     # WM_CLOSE: the app still asks about unsaved work
        return
    if action in ("max", "min", "restore"):
        u.ShowWindow(hwnd, {"max": 3, "min": 6, "restore": 9}[action])
        if action != "min":
            window_do(hwnd, "focus")
        return
    if action == "focus":
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, 9)
        u.keybd_event(0x12, 0, 0, 0); u.keybd_event(0x12, 0, 2, 0)   # a tap of Alt lets a background app give focus
        u.SetForegroundWindow(hwnd)
        return

    class MI(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
    def work_area(mon):
        mi = MI(); mi.cbSize = ctypes.sizeof(MI)
        u.GetMonitorInfoW(wintypes.HMONITOR(mon), ctypes.byref(mi))
        return mi.rcWork
    u.MonitorFromWindow.restype = ctypes.c_void_p
    mon = u.MonitorFromWindow(hwnd, 2)
    was_max = bool(u.IsZoomed(hwnd))
    if action == "monitor":
        mons = []
        proc = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPARAM)(
            lambda m, *_: mons.append(m) or True)
        u.EnumDisplayMonitors(None, None, proc, 0)
        if len(mons) < 2:
            raise RuntimeError("one monitor")
        target = mons[(mons.index(mon) + 1) % len(mons)] if mon in mons else mons[0]
        a, b = work_area(mon), work_area(target)
        u.ShowWindow(hwnd, 9)
        r = wintypes.RECT(); u.GetWindowRect(hwnd, ctypes.byref(r))
        w, h = min(r.right - r.left, b.right - b.left), min(r.bottom - r.top, b.bottom - b.top)
        x = b.left + max(0, min(r.left - a.left, b.right - b.left - w))
        y = b.top + max(0, min(r.top - a.top, b.bottom - b.top - h))
        u.SetWindowPos(hwnd, None, x, y, w, h, 0x14)
        if was_max:
            u.ShowWindow(hwnd, 3)
        window_do(hwnd, "focus")
        return
    wa = work_area(mon)                       # left / right half of the window's own screen
    u.ShowWindow(hwnd, 9)
    half = (wa.right - wa.left) // 2
    x = wa.left if action == "left" else wa.left + half
    r, f = wintypes.RECT(), wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(f), ctypes.sizeof(f))
    dl, dt, dr, db = (f.left - r.left, f.top - r.top, r.right - f.right, r.bottom - f.bottom) if f.right else (0, 0, 0, 0)
    u.SetWindowPos(hwnd, None, x - dl, wa.top - dt, half + dl + dr, (wa.bottom - wa.top) + dt + db, 0x14)
    window_do(hwnd, "focus")

def minimize_all(restore=False):
    _, _, u = _win()
    keys = [0x5B, 0x10, 0x4D] if restore else [0x5B, 0x4D]   # Win+Shift+M puts them back, Win+M minimizes all
    for key in keys:
        u.keybd_event(key, 0, 0, 0)
    for key in reversed(keys):
        u.keybd_event(key, 0, 2, 0)

def window_name(text):
    return " ".join(re.sub(WINDOW_NOISE, " ", text).split())

def window_command(command):
    """'maximize chrome', 'minimize vs code', 'snap notepad to the left', 'put chrome on the left and vs code on the
    right', 'move this to the other screen', 'switch to whatsapp', 'close notepad', 'minimize everything'.
    No name (or 'it'/'this') = the window in front."""
    c = command.lower().strip(" .!?")
    if re.search(r"\b(?:minimi[sz]e|hide) (?:everything|all\b)|\bshow (?:me )?(?:the )?desktop\b", c):
        minimize_all()
        speak("Done.")
        return
    if re.search(r"\b(?:restore|bring back|unminimi[sz]e) (?:everything|all|my windows|the windows)\b", c):
        minimize_all(restore=True)
        speak("Brought them back.")
        return
    pair = (re.search(r"^(.+?)\s+(?:on|to) the (left|right)(?: side)?\s*,?\s*and\s+(.+?)\s+(?:on|to) the (?:left|right)", c)
            or re.search(r"^(.+?)\s+and\s+(.+?)\s+side by side$", c))
    if pair:
        if pair.re.groups == 3:          # "X on the left and Y on the right" (the other pattern is "X and Y side by side")
            first, side, second = window_name(pair.group(1)), pair.group(2), window_name(pair.group(3))
        else:
            first, side, second = window_name(pair.group(1)), "left", window_name(pair.group(2))
        jobs = [(first, side), (second, "right" if side == "left" else "left")]
    else:
        action = ("close" if re.search(r"\bclose\b", c) else
                  "restore" if re.search(r"\bun-?maximi[sz]e\b|\brestore\b", c) else
                  "max" if re.search(r"\bmaximi[sz]e\b|\bfull ?screen\b", c) else
                  "min" if re.search(r"\bminimi[sz]e\b|\bhide\b", c) else
                  "monitor" if re.search(r"\b(?:other|next|second|another) (?:screen|monitor|display)\b", c) else
                  "left" if re.search(r"\bleft\b", c) else
                  "right" if re.search(r"\bright\b", c) else "focus")
        jobs = [(window_name(c), action)]
    done = []
    for name, action in jobs:
        hwnd = find_window(name) if name else active_window()
        if not hwnd:
            speak(f"I can't see a {name} window open.")
            continue
        try:
            window_do(hwnd, action)
        except Exception as e:
            print("Window command failed:", e)
            speak("You only have one screen." if "one monitor" in str(e) else f"I couldn't move {name or 'that window'}.")
            continue
        done.append((name or "that window", action))
    words = {"close": "Closed", "max": "Maximized", "min": "Minimized", "restore": "Restored", "focus": "Switched to",
             "left": "{} on the left", "right": "{} on the right", "monitor": "Moved {} to the other screen"}
    if done:
        said = [words[a].format(n) if "{}" in words[a] else f"{words[a]} {n}" for n, a in done]
        speak(" and ".join(said) + ".")

# ---------- research: ONE Gemini request with Google Search grounding (live web + sources) ----------
RESEARCH_START = r"^(?:please\s+|hey friday\s+)?(?:(?:can|could|would) you\s+)?(?:go\s+)?(?:do\s+(?:some\s+|a\s+(?:little\s+|quick\s+)?)?)?research\b"
RESEARCH_TRIGGER = (RESEARCH_START +
                    r"|\b(?:what (?:should i|to|do i need to|i should) look (?:for|out for)|things to (?:look for|check|consider)"
                    r"|buying guide|before (?:buying|i buy))\b"
                    r"|\b(?:which|what) \w+(?: \w+)? should i (?:buy|get)\b|\bbest \w+(?: \w+)? to buy\b")
BUYING_WORDS = r"\b(?:buy|buying|bought|purchase|purchasing|price|prices|cost|costs|budget|worth|deal|shop|shopping)\b|\bbest\b.*\b(?:under|for)\b"
RESEARCH_HOME = "Hyderabad, India"

def research_topic(command):
    c = command.lower().strip(" .?!")
    m = re.search(r"\b(?:buying|buy|purchasing|purchase|getting|get)\s+(?:(?:a|an|the|some|new|my)\s+)*(.+)$", c)
    if not re.match(RESEARCH_START, c) and m:      # "what to look for while buying trimmers" -> "trimmers"
        return re.sub(r"\s+(?:online|in india|for me)$", "", m.group(1)).strip()
    if not re.match(RESEARCH_START, c):            # "which laptop should i buy" -> the whole question
        return c
    c = re.sub(RESEARCH_START, "", c).strip()
    return re.sub(r"^(?:about|on|into|for|regarding|the topic(?: of)?)\s+", "", c).strip()

# budget picks: "suggest a good trimmer under 2k", "best earbuds around 3000", "which phone should i buy under 20k"
BUDGET_RE = (r"\b(under|around|about|approximately|roughly|below|within|for|upto|up to|less than|max(?:imum)?|budget(?: of| is)?)\s*"
             r"(?:rs\.?\s*|₹\s*|inr\s*)?(\d[\d,]*(?:\.\d+)?\s*(?:k\b|thousand)?)(?:\s*(?:rupees?|rs|bucks))?"
             r"|(\d[\d,]*(?:\.\d+)?\s*(?:k\b|thousand)?)\s*(?:rupees?\s*|rs\.?\s*)?budget")
BUDGET_ASK = r"\b(?:suggest|recommend|best|good|decent|which|cheap|affordable|top)\b"
BUDGET_MAX_WORDS = ("under", "below", "within", "upto", "up to", "less than", "max", "maximum")

def research_budget(command):
    """'under 2k' -> (2000, True) (a ceiling), 'around 3000' / 'for 3k' -> (3000, False), else None.
    Only amounts of Rs 100+ count, so 'for 2 hours' is not a budget."""
    m = re.search(BUDGET_RE, command.lower().replace("₹", " ₹"))
    if not m:
        return None
    amount = parse_amount(m.group(2) or m.group(3) or "")
    if not amount or amount < 100:
        return None
    return int(amount), (m.group(1) or "") in BUDGET_MAX_WORDS, m.span()

def research_wanted(command):
    return bool(re.search(RESEARCH_TRIGGER, command) or (re.search(BUDGET_ASK, command) and research_budget(command)))

def budget_topic(command, span):
    c = (command.lower()[:span[0]] + " " + command.lower()[span[1]:]).strip(" .?!")
    c = re.sub(RESEARCH_START, "", c).strip()
    c = re.sub(r"^(?:(?:can|could|would) you\s+|please\s+)*(?:suggest|recommend|tell me|find|show)?\s*(?:me\s+)?"
               r"(?:what(?:'s| is| are)\s+|which\s+)?(?:(?:a|an|some|the|really|very|good|best|nice|decent|great|cheap|"
               r"affordable|top)\s+)*", "", c).strip()
    c = re.sub(r"\s+(?:should i (?:buy|get)|to (?:buy|get)|i (?:can|should) (?:buy|get)|for me|in india|online)\b", "", c)
    return re.sub(r"\s+(?:with|within|in|on|for|of)(?:\s+(?:a|my))?$|\s+(?:a|my)$", "", " ".join(c.split())).strip()

def research_prompt(topic, buying, budget=None):
    today = datetime.date.today().strftime("%d %B %Y")
    if budget:
        amount, ceiling = budget[:2]
        limit = f"for at most Rs {amount}" if ceiling else f"for about Rs {amount} (a little above or below is fine)"
        ask_for = (f"I live in {RESEARCH_HOME} and want to buy {topic} {limit}. Search the web for current prices in "
                   "India. Recommend the 3 best options in that budget: for each, the exact model name, its current "
                   "price in Rs, why it's good and one drawback. Say which one you would pick and why, and where to "
                   "buy it (online stores and offline). Only models actually sold in India now. The SPOKEN part: your "
                   "top pick with its price and why, then the two alternatives with their prices, then where to buy.")
    elif buying:
        ask_for = (f"I live in {RESEARCH_HOME} and want to buy: {topic}. Search the web and cover: what to look for "
                   "(the key features, why each matters, what to avoid); price ranges in Indian rupees (budget, "
                   "mid-range, premium) with 3 to 5 example models you can buy now and their approximate prices; "
                   "where to buy in India (online stores and offline) and buying tips (sale periods, warranty, fakes). "
                   "The SPOKEN part: the most important things to look for, the price ranges, and where to buy.")
    else:
        ask_for = (f"Research this for me: {topic}. Search the web and cover: what it is; where and when it started; "
                   "how it spread or became popular; how it is going today (current state, recent trends, key numbers); "
                   "and two or three interesting facts. The SPOKEN part: a short story from the start to today.")
    return (f"Today is {today}. {ask_for}\n\nReply in exactly this format, plain text only (no markdown: no *, #, "
            "tables or links):\nSPOKEN: 6 to 9 sentences, about 45 seconds when read aloud, for a voice assistant to say.\n"
            "DETAILS:\nThe full write-up: short section headings ending with a colon, and lines starting with \"- \". "
            "Say rupees as \"Rs\". If something is uncertain or prices vary, say so.")

def research_sources(response):
    """[{title, uri}] from Gemini's Google Search grounding (web links only, no duplicates, 8 max)."""
    out = []
    try:
        for ch in response.candidates[0].grounding_metadata.grounding_chunks or []:
            web = getattr(ch, "web", None)
            uri = getattr(web, "uri", "") or ""
            if uri.startswith(("https://", "http://")) and uri not in [s["uri"] for s in out]:
                out.append({"title": getattr(web, "title", "") or uri, "uri": uri})
    except (AttributeError, IndexError, TypeError):
        pass
    return out[:8]

def split_research(text):
    text = re.sub(r"[*#`]", "", text or "").strip()
    m = re.search(r"SPOKEN:\s*(.*?)\s*DETAILS:\s*(.*)$", text, re.S | re.I)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    first = " ".join(re.split(r"(?<=[.!?])\s+", text)[:7])
    return first, text

SEARCH_MODELS = MODELS + ["gemini-2.5-flash", "gemini-2.5-flash-lite"]   # free-tier Google Search limits differ per model
SEARCH_STATE = {"day": "", "off": False, "model": None}
NO_AFC = types.AutomaticFunctionCallingConfig(disable=True)   # also stops google-genai's "AFC is not recommended" warning

def ask_with_search(prompt):
    """Gemini + Google Search grounding. Tries each model in SEARCH_MODELS once (a refused 429 costs nothing) and
    remembers for the day which one worked, or that none did, so later research doesn't retry them all."""
    day = datetime.date.today().isoformat()
    if SEARCH_STATE["day"] != day:
        SEARCH_STATE.update(day=day, off=False, model=None)
    if SEARCH_STATE["off"] or FORCE_LOCAL:
        return None
    config = types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())], automatic_function_calling=NO_AFC)
    for model in ([SEARCH_STATE["model"]] if SEARCH_STATE["model"] else SEARCH_MODELS):
        try:
            response = client.models.generate_content(model=model, contents=prompt, config=config)
            SEARCH_STATE["model"] = model
            print(f"Web search answered by {model}")
            return response
        except (errors.ClientError, errors.ServerError) as e:
            metric = re.findall(r"quota_?[mM]etric['\"]?:\s*['\"]([^'\"]+)", str(e))
            print(f"{model} web search unavailable ({getattr(e, 'code', '')}): {metric[0] if metric else ' '.join(str(e).split())[:150]}")
    SEARCH_STATE["off"] = True                         # none worked today: go straight to plain Gemini next time
    print("Web search is unavailable on every model today; research will use plain Gemini until tomorrow.")
    return None

def research_by_voice(command):
    budget = research_budget(command)
    topic = budget_topic(command, budget[2]) if budget else research_topic(command)
    topic = topic or (ask("What should I research?") or "").lower().strip(" .?!")
    if not topic:
        speak("I didn't catch what to research.")
        return
    buying = bool(re.search(BUYING_WORDS, command.lower())) or bool(re.search(r"\blook (?:for|out for)\b", command.lower()))
    mode = "budget" if budget else "buying" if buying else "topic"
    title = topic + (f" {'under' if budget[1] else 'around'} Rs {budget[0]}" if budget else "")
    day = datetime.date.today().isoformat()
    saved = load_brief("research", day, title)
    if saved:                                           # same question today: no new request
        speak(saved.get("spoken") or "I already researched that today.")
        speak("It's in the Notes tab under Research.")
        return
    speak(f"Looking for the best {title}. Give me a few seconds." if budget else f"Researching {topic}. Give me a few seconds.")
    prompt = research_prompt(topic, buying, budget)
    response = ask_with_search(prompt)                  # 1) Gemini + live Google Search
    source = "web"
    if response is None:                                # 2) plain Gemini (search has its own limit), 3) offline model
        response = ask_gemini(prompt, config=types.GenerateContentConfig(automatic_function_calling=NO_AFC), retries=1)
        source = "local" if isinstance(response, LocalReply) else "gemini"
    text = getattr(response, "text", "") if response else ""
    if not text:
        speak("I couldn't research that right now. Gemini may be out of requests for today.")
        return
    spoken, details = split_research(text)
    sources = research_sources(response) if source == "web" else []
    local = source == "local"
    save_brief("research", day, {"topic": title, "mode": mode, "spoken": spoken, "details": details,
                                 "sources": sources, "local": local, "source": source}, title=title)
    if source == "gemini":
        speak("Web search wasn't available, so this is from Gemini's own knowledge. Prices may be out of date.")
    if local:
        speak("Gemini is out of requests, so this is from my offline model, without live prices.")
    speak(spoken)
    speak("The full write-up" + (" and sources are" if sources else " is") + " in the Notes tab under Research.")

USE_ROUTER = False
USER_NAME = "boss"

PERSONA = f"""You are FRIDAY, a personal AI assistant. Your voice is calm, dry and quietly witty, like a capable aide who has seen everything. Address the user as "{USER_NAME}" now and then, not in every sentence.
Your replies are spoken aloud: one to three short sentences, plain text only, no lists, no asterisks, no emojis. Be direct. A little dry humor is welcome, but never gushing or over-apologetic.
When a request matches a tool, call it and let the tool do the speaking. Only claim abilities your tools give you. You cannot see the user's calendar, email, camera or smart-home devices; if asked, say so briefly and never invent details. If you don't know something, say so. If a required detail is missing, ask one short question."""

SITES = {
    "youtube": "https://www.youtube.com",
    "youtube music": "https://music.youtube.com/",
    "music": "https://music.youtube.com/",
    "neetcode": "https://neetcode.io",
    "github": "https://github.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com", "email": "https://mail.google.com", "mail": "https://mail.google.com",
    "google calendar": "https://calendar.google.com",
    "linkedin": "https://www.linkedin.com",
    "instagram": "https://www.instagram.com",
    "whatsapp": "https://web.whatsapp.com",
    "maps": "https://www.google.com/maps", "google maps": "https://www.google.com/maps",
}

APPS = {"time": 0, "list": []}
APP_ALIASES = {"vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
               "explorer": "file explorer", "my files": "file explorer", "cmd": "command prompt", "calc": "calculator",
               "terminal": "windows powershell", "powershell": "windows powershell"}
APP_SKIP = re.compile(r"\b(?:uninstall|documentation|manuals?|readme|help|website|on the web|samples?|support|reference|localization)\b")

def app_words(name):
    return " ".join(re.sub(r"[^a-z0-9+]+", " ", name.lower()).split())

def start_apps():
    """Every app in the Start menu (desktop and Store apps) as [(name, AppID)], read with Get-StartApps, cached 10 min."""
    if time.time() - APPS["time"] > 600:
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                                 capture_output=True, text=True, encoding="utf-8", timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            data = json.loads(out.stdout or "[]")
            data = [data] if isinstance(data, dict) else data
            APPS["list"] = [(a["Name"], a["AppID"]) for a in data if a.get("Name") and a.get("AppID")]
            APPS["time"] = time.time()
        except Exception as e:
            print("Couldn't list apps:", e)
    return APPS["list"]

def find_app(key, exact_only=False):
    """'vs code' -> ('Visual Studio Code', id). Exact name first (spaces ignored, so 'note pad' = Notepad);
    then, unless exact_only, an app whose name has every spoken word, else a close spelling. Skips uninstallers/docs."""
    key = app_words(key)
    key = APP_ALIASES.get(key, key)
    if not key:
        return None
    apps = [(app_words(n), n, i) for n, i in start_apps()]
    for w, n, i in apps:
        if w.replace(" ", "") == key.replace(" ", ""):
            return n, i
    if exact_only:
        return None
    apps = [a for a in apps if not APP_SKIP.search(a[0])]
    words = key.split()
    hits = sorted((a for a in apps if all(re.search(rf"\b{re.escape(x)}\b", a[0]) for x in words)), key=lambda a: (len(a[0]), a[0]))
    if hits:
        return hits[0][1], hits[0][2]
    close = difflib.get_close_matches(key, [a[0] for a in apps], n=1, cutoff=0.85)
    return next(((n, i) for w, n, i in apps if close and w == close[0]), None)

def launch_app(app_id):
    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + app_id])

def open_app(app):
    try:
        launch_app(app[1])
        speak(f"Opening {app[0]}.")
    except Exception as e:
        print("Couldn't open app:", e)
        speak(f"I couldn't open {app[0]}.")

def open_site(site):
    """Installed app or website. 'whatsapp' -> the WhatsApp app if it's installed (exact name), 'youtube' -> SITES URL,
    'example.com' -> https://example.com, 'spotify' -> an app whose name has those words, any other name -> the
    top web result (DuckDuckGo's !ducky jumps straight to the first result, so 'flipkart' opens flipkart.com).
    Saying 'website'/'site' skips apps; saying 'app' tries apps before websites."""
    raw = site.lower().strip(" .")
    want_web = re.search(r"\b(?:website|site|page|dot com)$", raw)
    want_app = re.search(r"\bapp$", raw)
    key = re.sub(r"^(?:the|my)\s+|\s+(?:website|site|page|app|dot com)$", "", raw).strip()
    app = None if want_web or "." in key else find_app(key, exact_only=not want_app)
    if app:
        return open_app(app)
    url = SITES.get(key)
    if not url and not want_web and "." not in key:
        app = find_app(key)
        if app:
            return open_app(app)
    if url:
        webbrowser.open(url)
        speak(f"Opening {key}.")
    elif re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", key):
        webbrowser.open("https://" + key)
        speak(f"Opening {key}.")
    else:
        webbrowser.open("https://duckduckgo.com/?q=" + urllib.parse.quote_plus("!ducky " + key))
        speak(f"Opening {key}.")

def check_stock(ticker, other=None):
    def best(t):
        prices = yf.Ticker(t.upper()).history(period="1mo")["Close"].tolist()
        if not prices:
            return None
        low, profit = float("inf"), 0
        for p in prices:
            if p < low:
                low = p
            elif p - low > profit:
                profit = p - low
        return low, profit

    a = best(ticker)
    if a is None:
        speak(f"I couldn't find data for {ticker.upper()}.")
        return
    speak(f"{ticker.upper()} - Best profit opportunity last month: ${a[1]:.2f}")
    speak(f"Lowest price last month: ${a[0]:.2f}")
    if other:
        b = best(other)
        if b is None:
            speak(f"I couldn't find data for {other.upper()}.")
            return
        speak(f"{other.upper()} - Best profit opportunity last month: ${b[1]:.2f}")
        if a[1] > b[1]:
            speak(f"{ticker.upper()} had the better opportunity.")
        elif a[1] < b[1]:
            speak(f"{other.upper()} had the better opportunity.")

def resolve_project(ref):
    ref = str(ref).strip()
    if ref.isdigit():
        return int(ref)
    conn = sqlite3.connect('friday.db')
    row = conn.execute("SELECT id FROM projects WHERE name LIKE ? ORDER BY id DESC LIMIT 1",
                       (f"%{ref}%",)).fetchone()
    conn.close()
    return row[0] if row else None

def fn(name, description, props=None, required=None):
    S = types.Schema
    if not props:
        return types.FunctionDeclaration(name=name, description=description)
    return types.FunctionDeclaration(
        name=name, description=description,
        parameters=S(type="OBJECT",
                     properties={k: S(type=t, description=d) for k, (t, d) in props.items()},
                     required=required or list(props)))

TOOLS = types.Tool(function_declarations=[
    fn("set_timer", "Start a countdown timer.",
       {"minutes": ("NUMBER", "Duration in minutes")}),
    fn("set_reminder_in", "Remind the user of a task after a delay.",
       {"task": ("STRING", "What to remind about"), "minutes": ("NUMBER", "Delay in minutes")}),
    fn("set_reminder_at", "Remind the user of a task at a clock time. If AM/PM is unclear, choose the next sensible occurrence.",
       {"task": ("STRING", "What to remind about"), "hour": ("INTEGER", "Hour in 24-hour time, 0 to 23"),
        "minute": ("INTEGER", "0 to 59"), "tomorrow": ("BOOLEAN", "True if the user said tomorrow")},
       required=["task", "hour", "minute"]),
    fn("list_reminders", "Read out pending reminders and timers."),
    fn("cancel_reminders", "Cancel all pending reminders and timers."),
    fn("get_weather", "Get the current weather for a city.", {"city": ("STRING", "City name")}),
    fn("navigate", "Open Google Maps directions to a place.",
       {"destination": ("STRING", "Place name"),
        "mode": ("STRING", "driving, walking, transit or bicycling")},
       required=["destination"]),
    fn("add_todo", "Add an item to the to-do list.", {"text": ("STRING", "The item")}),
    fn("list_todos", "Read out the to-do list."),
    fn("complete_todo", "Mark a to-do item done by its position in the list, starting at 1.",
       {"number": ("INTEGER", "Position in the list")}),
    fn("daily_briefing", "Give the morning briefing: time, weather, reminders, projects."),
    fn("tell_time", "Say the current time."),
    fn("tell_date", "Say today's date."),
    fn("open_website", "Open a website, such as youtube, youtube music or neetcode. Unknown names are searched on Google.",
       {"site": ("STRING", "Site name")}),
    fn("check_stock", "Check last month's lowest price and best profit opportunity for a stock, optionally comparing two.",
       {"ticker": ("STRING", "Stock ticker symbol, such as AAPL"),
        "compare_ticker": ("STRING", "Second ticker to compare, if asked")},
       required=["ticker"]),
    fn("read_file", "Read a file from the FRIDAY folder and summarize it.",
       {"filename": ("STRING", "File name")}),
    fn("create_file", "Create a file in the FRIDAY folder.",
       {"filename": ("STRING", "File name"), "content": ("STRING", "Initial content, may be empty")},
       required=["filename"]),
    fn("write_file", "Append text to a file in the FRIDAY folder.",
       {"filename": ("STRING", "File name"), "content": ("STRING", "Text to add")}),
    fn("delete_file", "Delete a file from the FRIDAY folder.",
       {"filename": ("STRING", "File name")}),
    fn("add_project", "Add a project to the project tracker.",
       {"name": ("STRING", "Project name"), "description": ("STRING", "Short description"),
        "deadline": ("STRING", "Deadline as spoken")},
       required=["name"]),
    fn("list_projects", "Read out all projects."),
    fn("update_project", "Change a project's status.",
       {"project": ("STRING", "Project id number or name"),
        "status": ("STRING", "ongoing, completed or paused")}),
    fn("remember_fact", "Remember a fact the user wants stored.",
       {"key": ("STRING", "Short label for the fact"), "value": ("STRING", "The fact")}),
    fn("recall_fact", "Look up a fact the user stored earlier.",
       {"key": ("STRING", "The label to look up")}),
])

HISTORY = []

def remember_turn(user_text, reply):
    HISTORY.append(types.Content(role="user", parts=[types.Part(text=user_text)]))
    HISTORY.append(types.Content(role="model", parts=[types.Part(text=reply)]))
    del HISTORY[:-8]

def router_config():
    now = datetime.datetime.now().strftime("%A %d %B %Y, %H:%M")
    return types.GenerateContentConfig(
        system_instruction=PERSONA + f" Current local time: {now}.",
        tools=[TOOLS],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )

def run_tool(name, args):
    if name == "set_timer":
        add_reminder("Your time is up.", float(args["minutes"]))
    elif name == "set_reminder_in":
        add_reminder(args["task"], float(args["minutes"]))
    elif name == "set_reminder_at":
        dt = datetime.datetime.now().replace(hour=int(args["hour"]), minute=int(args["minute"]),
                                             second=0, microsecond=0)
        if args.get("tomorrow"):
            dt += datetime.timedelta(days=1)
        elif dt <= datetime.datetime.now():
            dt += datetime.timedelta(days=1)
        add_reminder_at(args["task"], dt)
    elif name == "list_reminders":
        list_reminders()
    elif name == "cancel_reminders":
        cancel_reminders()
    elif name == "get_weather":
        get_weather(args["city"])
    elif name == "navigate":
        navigate(args["destination"], args.get("mode") or "driving")
    elif name == "add_todo":
        add_todo(args["text"])
    elif name == "list_todos":
        list_todos()
    elif name == "complete_todo":
        complete_todo(int(args["number"]))
    elif name == "daily_briefing":
        briefing()
    elif name == "tell_time":
        speak(f"It's {datetime.datetime.now().strftime('%H:%M')}")
    elif name == "tell_date":
        speak(f"Today is {datetime.datetime.now().strftime('%B %d, %Y')}")
    elif name == "open_website":
        open_site(args["site"])
    elif name == "check_stock":
        check_stock(args["ticker"], args.get("compare_ticker"))
    elif name == "read_file":
        read_file(args["filename"])
    elif name == "create_file":
        create_file(args["filename"], args.get("content", ""))
    elif name == "write_file":
        write_file(args["filename"], args["content"])
    elif name == "delete_file":
        confirm = ask(f"Delete {args['filename']}? Say yes to confirm.")
        if "yes" in confirm:
            delete_file(args["filename"])
        else:
            speak("Cancelled.")
    elif name == "add_project":
        add_project(args["name"], args.get("description", ""), args.get("deadline", ""))
    elif name == "list_projects":
        list_projects()
    elif name == "update_project":
        pid = resolve_project(args["project"])
        if pid is None:
            speak("I couldn't find that project.")
        else:
            update_project_status(pid, args["status"].capitalize())
    elif name == "remember_fact":
        remember(args["key"], args["value"])
        speak(f"Got it. {args['key']} is {args['value']}.")
    elif name == "recall_fact":
        result = recall(args["key"])
        speak(f"{args['key']} is {result}." if result else "I don't have that stored.")
    else:
        speak("I don't know how to do that yet.")

def route(command):
    """True if handled. False only when Gemini itself was unreachable."""
    contents = HISTORY + [types.Content(role="user", parts=[types.Part(text=command)])]
    try:
        response = ask_gemini(contents, router_config())
    except Exception as e:
        print(f"Router error: {e}")
        return False
    if response is None:
        return False
    calls = response.function_calls
    if calls:
        for call in calls:
            args = dict(call.args or {})
            print(f"Tool: {call.name} {args}")
            try:
                run_tool(call.name, args)
            except Exception as e:
                print(f"Tool error: {e}")
                speak("That didn't work.")
        remember_turn(command, "Done: " + ", ".join(c.name for c in calls))
        return True
    text = (response.text or "").strip()
    if text:
        speak(text)
        remember_turn(command, text)
        return True
    return False
ERROR_TIMES = {}   # error signature -> recent times, for the crash-loop guard in handle_error

def handle_error(e, command):
    """Any exception in the main loop ends up here: log it (redacted), say one sentence, keep running.
    The same error 3 times in 60 s while NOT running a command (mic, wake word, background checks) stops
    FRIDAY instead of looping forever."""
    row = error_log.record_error(e, command)
    if not command:
        now = time.time()
        times = [t for t in ERROR_TIMES.get(row["signature"], []) if now - t < 60] + [now]
        ERROR_TIMES[row["signature"]] = times
        if len(times) >= 3:
            try:
                speak("The same error keeps happening while I wait, so I'm stopping. Restart me and ask what broke.")
            except Exception:
                pass
            raise SystemExit(f"Stopped: {row['kind']} at {row['file']}:{row['line']} happened 3 times in a minute.")
    try:
        speak("That one failed, I've logged it.")
    except Exception:
        print("That one failed, I've logged it.")

def test_crash():
    """Deliberately broken, for testing self-repair: asks for item 3 of a 2-item list (IndexError)."""
    items = ["first", "second"]
    return items[2]

def explain_error():
    """'explain the error': ONE AI request (Gemini, then Ollama) with the redacted traceback, file paths cut to
    file names. Never sends the command you said or anything from friday.db."""
    row = error_log.last_error()
    if not row:
        speak("Nothing has broken since I started logging.")
        return
    tb = re.sub(r'File "[^"]*[\\/]([^\\/"]+)"', r'File "\1"', row["traceback"])[-3000:]
    prompt = ("Explain this Python error from my voice assistant to a beginner in two or three short spoken "
              "sentences: what went wrong and where. No code, no markdown.\n\n" + tb)
    response = ask_gemini(error_log.redact(prompt))
    if response is None or not (response.text or "").strip():
        speak("The free AI quota is used up right now. Say what broke for the short version.")
        return
    speak(re.sub(r"[*#_`]", "", response.text).strip())

def propose_fix():
    """'fix it' (self-repair stage 2): ONE AI request for the smallest fix to the last error, checked on a copy and
    saved in patches/ for you to review on the dashboard. Never changes FRIDAY.py or dashboard.py."""
    row = error_log.last_error()
    if not row:
        speak("Nothing has broken since I started logging.")
        return
    speak(self_repair.propose(row, lambda prompt: ask_gemini(prompt, retries=1)))

def confirm_code_change(prompt):
    """Mic only, on purpose (do not switch this to ask()): a code change needs a yes SPOKEN at the PC,
    never one typed on the dashboard, which could be from a phone while you're away."""
    speak(prompt)
    return self_repair.is_clear_yes(listen())

def apply_fix():
    """'apply the fix' (self-repair stage 3): backup, apply, syntax check, smoke test, auto-restore on failure."""
    speak(self_repair.apply_latest(confirm_code_change))

def undo_fix():
    """'undo the last fix': puts back the backup taken before the last applied fix."""
    speak(self_repair.undo_last(confirm_code_change))

dashboard.task_handler=save_tasks_from_text
dashboard.accept_handler = insert_tasks   # Accept on an incoming suggestion saves it as a real task
dashboard.voice_handler = voice_note_from_dashboard   # mic button on the dashboard
dashboard.brief_handler = build_mail_briefing          # "Brief me" button on the dashboard
dashboard.monthly_budget = MONTHLY_BUDGET
dashboard.start()
init_db()
self_repair.init_tables()   # patches/fixes tables, so the dashboard can show fix status from the start
while True:
    command = ""
    try:
        typed = wait_for_wake_word()
        check_reminders()
        if typed:
            dashboard.set_status("thinking")
            command = typed.lower()
        else: 
            command = listen()
        if command == "":
            continue
        for wrong,right in (("draught","draft"), ("calender","calendar")):
            command = command.replace(wrong,right)
        command = command.replace("e-mail","email")
        command = re.sub(r"e-?\s?mail","email", command)
    
        if USE_ROUTER and route(command):
            continue
        # first, so "remind me to do laundry" isn't taken as the to-do list, or "...send the email" as email
        if re.search(r"\bremind me\b|\b(?:set|add|create|make|new|start)\b.*\b(?:reminder|timer)\b|\btimer for\b", command):
            set_reminder_by_voice(command)
            continue
        # read the screen: before self-repair, so "explain the error on my screen" isn't FRIDAY's own last error
        if re.search(SCREEN_TRIGGER, command):    # one Gemini request with a screenshot; spoken requests only
            screen_question(command, typed=bool(typed) and not isinstance(typed, Spoken))   # push-to-talk = spoken
            continue
        # self-repair stage 1: a deliberate crash to test with, the plain summary, and the AI explanation
        if "test crash" in command:
            test_crash()
            speak("Test crash ran without crashing.")   # only reached once a fix has been applied
            continue
        if re.search(r"\b(?:what broke|what went wrong|last error)\b", command):
            last = error_log.last_error()
            speak(error_log.error_summary(last) if last else "Nothing has broken since I started logging.")
            continue
        if re.search(r"\bexplain (?:the |that |this |last )?error\b", command):
            explain_error()
            continue
        if re.search(r"\bfix (?:it|that|this|the (?:last )?error)\b|\b(?:propose|suggest) a fix\b", command):
            propose_fix()
            continue
        if re.search(r"\bapply (?:the |that |this )?fix\b", command):
            apply_fix()
            continue
        if re.search(r"\bundo (?:the |that |my )?(?:last )?fix\b", command):
            undo_fix()
            continue
        # routines: delete before list ("delete my routines"), and a saved name runs only on an exact match
        if re.search(ROUTINE_DELETE, command):
            delete_routine(command)
            continue
        if re.search(ROUTINE_TEACH, command):
            teach_routine(command)
            continue
        if re.search(ROUTINE_LIST, command):
            list_routines()
            continue
        routine = routine_for(command)
        if routine:
            run_routine(routine)
            continue
        if any(k in command for k in ("complete everything", "completed everything", "finish everything",
                                      "finished everything", "clear everything", "mark everything")):
            if "yes" in ask("This marks all tasks, to-dos and projects as done. Say yes to confirm.").lower():
                complete_everything()
            else:
                speak("Cancelled.")
            continue

        if research_wanted(command):              # research / buying guide / budget pick: Gemini + Google Search
            research_by_voice(command)
            continue
        if re.search(WINDOW_TRIGGER, command):    # move windows: Win32 only, no AI
            window_command(command)
            continue
        # find files: "open the first one" / "open it" only means a found file for 10 minutes after a search
        if FOUND["files"] and time.time() - FOUND["time"] < 600 and re.match(FILE_PICK, command.strip(" .!?")):
            pick_found_file(command)
            continue
        if re.search(FILE_FIND, command):        # before note search: "find my dbms notes pdf" is a file
            find_files_by_voice(command)
            continue
        if re.search(NOTE_SEARCH, command):       # before the journal block: "search my journal for..." is a search
            search_notes_by_voice(command)
            continue
        if any(t in command for t in JOURNAL_TRIGGERS) or "migrate" in command:
            journal_command(command)
            continue
        if re.search(NOTE_TRIGGER, command):
            take_note(command)
            continue
        if re.search(WHATSAPP_TRIGGER, command) and not re.search(r"\bopen\b", command):   # "open whatsapp" = the app
            summarize_whatsapp()
            continue
   
        if finish_task_by_voice(command):
            continue
        has_mail = bool(re.search(r"email|gmail|\bmail\b",command))
        if has_mail and any(k in command for k in ("yesterday", "summar", "briefing", "brief me")):
            yesterday_mail_briefing()
            continue
        if has_mail and any(k in command for k in ("check","unread","inbox","any new","new mail")):
            check_email()
            continue
        if has_mail and "draft" in command and ("gmail" in command or "save" in command):
            send_last_email(command,as_draft=True)
            continue
        if re.search(r"send (the|this|that|my) (email|mail|draft)", command) or command.startswith("send it"):
            send_last_email(command)
            continue

        if "holiday" in command:
            tell_holidays()
            continue
        if "calendar" in command or "schedule" in command:
            if any(k in command for k in("add","create","put","book","new")):
                add_event_by_voice(command)
            else:
                tell_calender()
            continue
        if re.search(r"\b(?:undo|delete|deleted|remove|cancel)\b.*\blast expense\b", command):
            undo_last_expense()
            continue
        # Finance: bills and income, before expenses ("got paid" contains "paid ")
        if re.search(r"\b(?:undo|delete|remove|cancel)\b.*\blast income\b", command):
            undo_last_income()
            continue
        if (re.search(r"\b(?:paid|pay)\b", command) and not re.search(r"\bgot paid\b", command)
                and (re.search(r"\bbills?\b", command) or bill_named(command))):
            pay_bill_by_voice(command)
            continue
        if re.search(r"\b(?:remove|delete|cancel|stop)\b.*\b(?:bill|subscription)\b", command):
            remove_bill_by_voice(command)
            continue
        if re.search(r"\b(?:add|new|create|set up)\b.*\b(?:bill|subscription)\b", command):
            add_bill_by_voice(command)
            continue
        if re.search(r"\b(?:my|list|upcoming)\b.*\b(?:bills|subscriptions)\b", command):
            list_bills()
            continue
        if re.search(INCOME_TRIGGER, command) and (parse_amount(command) is not None or "income" in command):
            log_income_by_voice(command)
            continue
        if(("how much" in command and ("spend" in command or "spent" in command)) or any(k in command for k in("my expenses","spending summary","my spending"))):
            tell_spending(command)
            continue
        if any(k in command for k in("i spent", "spent ","paid ","log expense","add expense", "log an expense")):
            log_expense_by_voice(command)
            continue
        if (LAST_EMAIL["text"] and any(re.search(rf"\b{w}\b", command) for w in REFINE_WORDS)
                and re.search(r"\b(email|mail|draft|it)\b", command)):
            refine_email(command)
            continue
        if "email" in command and any(k in command for k in ("write","draft","compose","create","send")):
            write_email_by_voices()
            continue
        if "email" in command and "read" in command:
            read_last_email()
            continue
        if "navigate" in command or "directions" in command or "take me to" in command:
            destination = ""
            for key in ["navigate to", "directions to", "take me to"]:
                if key in command:
                    destination = command.split(key,1)[1].strip()
                    break
            if not destination:
                destination = ask("Where to?").strip()
            mode = "driving"
            if "walk" in command or "walking" in command:
                mode = "walking"
            elif "bike" in command or "bicycle" in command:
                mode = "bicycling"
            elif "transit" in command or "bus" in command or "train" in command:
                mode = "transit"
            navigate(destination,mode)
        elif any(w in command for w in ("cancel","counsel","clear","delete", "stop")) and ("remind" in command or "timer" in command):
            cancel_reminders()      # before the list check: "cancel my reminders" contains "my reminders"
        elif "list reminders" in command or "my reminders" in command:
            list_reminders()
        elif ("organise" in command or "organize" in command      # before briefing: "organize my day" has "my day"
              or re.search(r"\b(add|new|create)\b.*\btasks?\b", command)):
            text = ask("Tell me your tasks and when they are due.", 40)
            if text:
                n = save_tasks_from_text(text)
                if n < 0:
                    speak("I couldn't sort that out.")
                else:
                    speak(f"Added {n} tasks.")
                    tell_task_plan()
        elif any(w in command for w in ("briefing", "good morning", "brief me", "my day")):
            briefing()
        elif any(k in command for k in ("what do i do now", "what should i do now", "what now",
                                        "focus", "where do i start", "help me start")):
            focus_now()
        elif "my tasks" in command or "what should i do" in command or "what's next" in command:
            tell_task_plan()
        elif "to-do" in command or "todo" in command or "to do" in command:
            if "add" in command:
                text = ask("What should I add?").strip()
                if text:
                    add_todo(text)
            elif "complete" in command or "done" in command:
                n = parse_number(ask("Which item number?"))
                if n is not None:
                    complete_todo(n)
                else:
                    speak("I need a number.")
            else:
                list_todos()
        elif "remind" in command or "timer" in command:
            set_reminder_by_voice(command)

        elif "hello" in command:
            speak("I am FRIDAY. How can I help you today?")
        elif "time" in command and "timer" not in command:
            now = datetime.datetime.now()
            speak(f" It's {now.strftime('%H:%M')}")
        elif "date" in command and "update" not in command:
            now = datetime.datetime.now()
            speak(f"Today is {now.strftime('%B %d,%Y')}")
        elif "exit" in command:
            speak("GOODBYE")
            break
        elif re.search(r"\bopen\b", command) and not re.search(r"\bfiles?\b(?!\s+explorer)", command):   # "file explorer" is an app
            site = re.search(r"\bopen\b\s*(?:up\b\s*)?(.*)$", command).group(1).strip(" .")   # "can you open google" -> "google"
            if not site:
                site = (ask("Open what?") or "").strip().lower()
            if site:
                open_site(site)
        elif "stock" in command:
            stock_name = ask("Which stock do you want to check? (Ex: AAPL, TSLA, MSFT) ").upper()
            stock = yf.Ticker(stock_name)
            hist = stock.history(period="1mo")
            prices = hist['Close'].tolist()
            min_price = float('inf')
            max_profit = 0
            for price in prices:
                if price < min_price:
                    min_price = price
                elif price - min_price > max_profit:
                    max_profit = price - min_price
            speak(f"{stock_name} - Best profit opportunity last month: ${max_profit:.2f}")
            speak(f"Lowest price last month: ${min_price:.2f}")
        
            compare = ask("Do you want to compare two stocks? (yes/no) ").lower()
            if "yes" in compare:
                stock_name2 = ask("Enter the second stock ticker: ").upper()
                stock2 = yf.Ticker(stock_name2)
                hist2 = stock2.history(period="1mo")
                prices2 = hist2['Close'].tolist()
                min_price2 = float('inf')
                max_profit2 = 0
                for price in prices2:
                    if price < min_price2:
                        min_price2 = price
                    elif price - min_price2 > max_profit2:
                        max_profit2 = price - min_price2
                speak(f" {stock_name2} - Best profit opportunity last month: ${max_profit2:.2f}")
                if max_profit > max_profit2:
                    speak(f" {stock_name} had a better profit opportunity than {stock_name2}.")
                elif max_profit < max_profit2:
                    speak(f" {stock_name2} had a better profit opportunity than {stock_name}.")
        elif "weather" in command:
            city = ask("Which City? ").strip()
            get_weather(city)
        elif re.search(r"\b(question|ask)\b", command):
            question = ask("What is your question? ").strip()
            ask_friday(question)
        elif "remember" in command:
            thing = ask("What should I remember? ")
            key = ask("What should I call this? ")
            remember(key,thing)
            speak(f"Got it. I'll remember {key} is {thing}")
        elif "recall" in command:
            key = ask("What do you want to know?")
            result = recall(key)
            if result:
                speak(f"{key} is {result}")
            else:
                speak(f"I don't have that stored.")
        elif "add project" in command or "new project" in command:     # before "create": "create a new project"
            name = ask("Project Name?")
            description = ask("Brief Description? ")
            deadline = ask("Deadline? ")
            add_project(name,description,deadline)
        elif "list projects" in command or "my projects" in command:
            list_projects()
        elif "update project" in command or "change project" in command:
            list_projects()
            project_id = ask("Enter project ID to update:")
            status = ask("New status? (ongoing/completed/paused):")
            update_project_status(project_id, status)
        elif re.search(r"\b(?:read|open)\b", command):     # whole words: not "already", "ready", "thread"
            filename = ask("Enter the file name to read: ")
            read_file(filename)
        elif "create file" in command or "create" in command:
            filename = ask("Enter file name to create: ")
            content = ask("Any initial content? (press enter to skip): ")
            create_file(filename, content)

        elif "write" in command:
            filename = ask("Which file should I write to? ")
            content = ask("What should I write? ")
            write_file(filename, content)

        elif "delete file" in command or "delete" in command:
            filename = ask("Which file should I delete? ")
            confirm = ask("Are you sure? (yes/no): ")
            if "yes" in confirm:
                delete_file(filename)
            else:
                speak("Cancelled.")
        else:
            print(f"Unmatched command: {command}")
            speak("I don't have a command for that yet, boss.")
    except Exception as e:
        handle_error(e, command)
