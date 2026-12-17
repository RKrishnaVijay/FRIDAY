
import base64
import datetime
import os
import re
from collections import Counter
from email.message import EmailMessage
from email.utils import getaddresses

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

BASE = os.path.dirname(os.path.abspath(__file__))
CLIENT_FILE = os.path.join(BASE, "client_secret.json")
TOKEN_FILE = os.path.join(BASE, "token.json")
SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",   # read and add calendar events
    "https://www.googleapis.com/auth/gmail.readonly",    # read sender and subject of unread mail
    "https://www.googleapis.com/auth/gmail.compose",     # create drafts and send mail
]
# account -> (token file, scopes). The second inbox is read-only: FRIDAY never sends from it.
ACCOUNTS = {
    "main": (TOKEN_FILE, SCOPES),
    "second": (os.path.join(BASE, "token_second.json"), ["https://www.googleapis.com/auth/gmail.readonly"]),
}
TIMEZONE = "Asia/Kolkata"


def get_creds(interactive=False, account="main"):
    """Returns valid credentials, or None if that account is not connected (or the token expired)."""
    token_file, scopes = ACCOUNTS[account]
    creds = None
    if os.path.exists(token_file):
        creds = Credentials.from_authorized_user_file(token_file, scopes)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save(creds, token_file)
            return creds
        except Exception as e:
            print(f"Google token refresh failed ({account}): {e}")
    if not interactive:
        return None
    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_FILE, scopes)
    creds = flow.run_local_server(port=0, prompt="select_account")   # lets you pick which Google account
    _save(creds, token_file)
    return creds


def _save(creds, token_file=TOKEN_FILE):
    with open(token_file, "w", encoding="utf-8") as f:
        f.write(creds.to_json())


def second_connected():
    return os.path.exists(ACCOUNTS["second"][0])


def _svc(name, version, account="main"):
    creds = get_creds(account=account)
    if creds is None:
        return None
    return build(name, version, credentials=creds, cache_discovery=False)


# ---------- Calendar ----------
def upcoming_events(days=3, limit=8):
    """List of (title, start_iso, has_time), or None if Google is not connected."""
    svc = _svc("calendar", "v3")
    if svc is None:
        return None
    now = datetime.datetime.utcnow()
    res = svc.events().list(
        calendarId="primary",
        timeMin=now.isoformat() + "Z",
        timeMax=(now + datetime.timedelta(days=days)).isoformat() + "Z",
        singleEvents=True, orderBy="startTime", maxResults=limit).execute()
    out = []
    for e in res.get("items", []):
        start = e["start"].get("dateTime") or e["start"].get("date")
        out.append((e.get("summary", "Untitled"), start, "dateTime" in e["start"]))
    return out


HOLIDAY_CAL = "en.indian#holiday@group.v.calendar.google.com"   # Google's public "Holidays in India"


def holidays(days=30, limit=10):
    """Upcoming Indian holidays: [(name, date), ...] soonest first, or None if Google is not connected."""
    svc = _svc("calendar", "v3")
    if svc is None:
        return None
    now = datetime.datetime.utcnow()
    res = svc.events().list(
        calendarId=HOLIDAY_CAL,
        timeMin=now.isoformat() + "Z",
        timeMax=(now + datetime.timedelta(days=days)).isoformat() + "Z",
        singleEvents=True, orderBy="startTime", maxResults=limit).execute()
    return [(e.get("summary", "Holiday"), datetime.date.fromisoformat(e["start"]["date"]))
            for e in res.get("items", []) if "date" in e["start"]]


def add_event(title, start, end):
    """start and end are naive local datetimes. Returns True on success."""
    svc = _svc("calendar", "v3")
    if svc is None:
        return False
    body = {"summary": title,
            "start": {"dateTime": start.isoformat(timespec="seconds"), "timeZone": TIMEZONE},
            "end": {"dateTime": end.isoformat(timespec="seconds"), "timeZone": TIMEZONE}}
    svc.events().insert(calendarId="primary", body=body).execute()
    return True


# ---------- Gmail ----------
def unread(limit=5, account="main"):
    """(approx_total, [(from, subject), ...]) or None if that account is not connected."""
    svc = _svc("gmail", "v1", account)
    if svc is None:
        return None
    res = svc.users().messages().list(userId="me", q="is:unread in:inbox", maxResults=limit).execute()
    items = []
    for m in res.get("messages", []):
        msg = svc.users().messages().get(userId="me", id=m["id"], format="metadata",
                                         metadataHeaders=["From", "Subject"]).execute()
        h = {x["name"]: x["value"] for x in msg["payload"]["headers"]}
        items.append((h.get("From", ""), h.get("Subject", "(no subject)")))
    return res.get("resultSizeEstimate", len(items)), items


def mail_between(start, end, limit=30, account="main"):
    """Mail received between two naive local datetimes: [(from, subject, snippet), ...] newest first,
    or None if that account is not connected. Snippet is Gmail's short preview, not the full body."""
    svc = _svc("gmail", "v1", account)
    if svc is None:
        return None
    q = f"after:{int(start.timestamp())} before:{int(end.timestamp())} -in:chats"   # epoch seconds = exact local day
    res = svc.users().messages().list(userId="me", q=q, maxResults=limit).execute()
    items = []
    for m in res.get("messages", []):
        msg = svc.users().messages().get(userId="me", id=m["id"], format="metadata",
                                         metadataHeaders=["From", "Subject"]).execute()
        h = {x["name"]: x["value"] for x in msg["payload"]["headers"]}
        items.append((h.get("From", ""), h.get("Subject", "(no subject)"), msg.get("snippet", "")))
    return items


def pick_addresses(name, header_values, me=""):
    """From raw From/To/Cc header strings, the (display_name, email) pairs that match name,
    most frequent first. Pure function, so it can be tested without Gmail."""
    words = re.findall(r"[a-z]+", name.lower())
    if not words:
        return []
    counts, display = Counter(), {}
    for disp, addr in getaddresses(header_values):
        addr = addr.strip().lower()
        if not addr or "@" not in addr or addr == me.lower():
            continue
        disp_l = disp.lower()
        local = addr.split("@")[0]
        in_name = all(re.search(rf"\b{w}\b", disp_l) for w in words)
        in_local = all(w in local for w in words)
        if in_name or in_local:
            counts[addr] += 1
            if disp and addr not in display:
                display[addr] = disp.strip().strip('"')
    return [(display.get(a, a), a) for a, _ in counts.most_common()]


def find_address(name, limit=15):
    """Search recent Gmail for someone called name. [(display_name, email), ...] best first,
    or None if Google is not connected. Reads headers only, never message bodies."""
    svc = _svc("gmail", "v1")
    if svc is None:
        return None
    clean = " ".join(re.findall(r"[A-Za-z]+", name))
    if not clean:
        return []
    me = svc.users().getProfile(userId="me").execute().get("emailAddress", "")
    res = svc.users().messages().list(userId="me", q=f'from:"{clean}" OR to:"{clean}"',
                                      maxResults=limit).execute()
    headers = []
    for m in res.get("messages", []):
        msg = svc.users().messages().get(userId="me", id=m["id"], format="metadata",
                                         metadataHeaders=["From", "To", "Cc"]).execute()
        headers += [x["value"] for x in msg["payload"]["headers"] if x["name"] in ("From", "To", "Cc")]
    return pick_addresses(clean, headers, me)


def _raw(to, subject, body):
    msg = EmailMessage()
    if to:
        msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def send(to, subject, body):
    svc = _svc("gmail", "v1")
    if svc is None:
        return False
    svc.users().messages().send(userId="me", body={"raw": _raw(to, subject, body)}).execute()
    return True


def draft(to, subject, body):
    svc = _svc("gmail", "v1")
    if svc is None:
        return False
    svc.users().drafts().create(userId="me", body={"message": {"raw": _raw(to, subject, body)}}).execute()
    return True


if __name__ == "__main__":
    if not os.path.exists(CLIENT_FILE):
        raise SystemExit("client_secret.json is missing. Download it from Google Cloud and put it in " + BASE)
    import sys
    account = sys.argv[1] if len(sys.argv) > 1 else "main"
    if account not in ACCOUNTS:
        raise SystemExit("Use: py -3.10 google_services.py   or   py -3.10 google_services.py second")
    get_creds(interactive=True, account=account)
    print(f"Connected. {os.path.basename(ACCOUNTS[account][0])} saved. You can start FRIDAY now.")