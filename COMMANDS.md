# FRIDAY commands

Say "Hey Friday" (or hold **Right Ctrl** to talk), then say one of the commands below.
You can also type them into the chat box on the dashboard.

Every example phrase here is one of the cases in `tests/test_all_commands.py`, so each one has been run through the real main loop.

**What the status labels mean**
- **Tested live**: used for real at the PC with the mic, real services and real data. These phrases also pass the automated tests.
- **Covered by automated tests**: the phrases pass `tests/test_all_commands.py`, which fakes the mic, Gemini, Google, the browser and the database. They haven't been confirmed live yet.

---

## Tasks and focus mode
**Status: tested live**

- Add tasks in plain words. Gemini fills in the title, due date, priority and tier.
- Add quick to-dos (tasks with no due date).
- Hear your tasks in ranked order.
- Ask what to do now. FRIDAY picks one task and checks in every 25 minutes.
- Mark the focus task as done.

| Say | What happens |
|---|---|
| `add a task` | Asks what the task is, then saves it with a due date and priority |
| `what should i do now` | Picks one task to focus on |
| `i finished it` | Marks the focus task as done |

## Reminders and timers
**Status: covered by automated tests**

- Set reminders with a time ("at 5 pm", "at 5:30 pm") or a delay ("in 10 minutes", "half an hour").
- Set timers.
- List or cancel your reminders.
- If the time or the task is missing, FRIDAY asks for it.

| Say | What happens |
|---|---|
| `remind me to do laundry in 10 minutes` | Reminder in 10 minutes |
| `set a reminder for 6 pm to submit the form` | Reminder at 6 pm |
| `set a timer for 10 minutes` | 10-minute timer |

## Calendar
**Status: tested live**

- Read your Google Calendar events.
- Add events to your Google Calendar. FRIDAY asks before saving.
- Upcoming public holidays in India (next 60 days).

| Say | What happens |
|---|---|
| `what's on my calendar` | Reads your upcoming events |
| `add a dentist appointment to my calendar tomorrow at 5 pm` | Creates the event after a yes |
| `any holidays coming up` | Reads the next holidays |

## Email
**Status: tested live** (reading the inbox on both Gmail accounts)

- Check unread mail on the main and second Gmail accounts.
- Get yesterday's mail briefing. It is saved, so asking again the same day costs nothing.
- Write an email with Gemini, then make it shorter or change it.
- Save the email as a Gmail draft, or send it after a spoken yes.

| Say | What happens |
|---|---|
| `check my email` | Reads your unread mail |
| `summarize yesterday's email` | Briefing of yesterday's mail, grouped by source |
| `write an email` | Asks what to write, then drafts it |

## Expenses and bills
**Status: covered by automated tests**

- Log spending.
- Hear what you spent this week.
- Undo the last expense.
- Log income and undo the last income.
- Add, list and remove monthly bills.
- Mark a bill as paid. This logs it under Bills.

| Say | What happens |
|---|---|
| `i spent 200 on lunch` | Logs a 200 rupee expense |
| `add a bill rent 8000 on the 5th` | Adds a monthly bill due on the 5th |
| `i paid the rent bill` | Marks it paid and logs the expense |

## Notes and voice notes
**Status: covered by automated tests**

- **Take Note mode:** FRIDAY cleans up the note and saves it to your journal. If it spots tasks in the note, it asks before adding them.
- **Search:** your notes, journal, briefings and memory, all on the PC with no AI.
- **Journal:** today's journal entries.
- **Dashboard voice notes:** recorded with the mic button in the dashboard composer, not by a phrase. Their tasks go to Incoming on the dashboard.

| Say | What happens |
|---|---|
| `take a note submit the os assignment by friday` | Saves the note, then asks whether to add the task |
| `what did i note about the os assignment` | Reads the best matches from your notes |
| `search my journal for printer ink` | Searches the journal |

## Desktop control
**Status: tested live**

- **Open apps and websites:** installed apps come first; say "website" to get the site instead.
- **Move windows:** maximize, minimize, snap left or right, side by side, switch to a window, move it to the other screen, close it.
- **Find files by name.** Then "open it", "open the second one" or "show the second in the folder". Programs and scripts are only shown in their folder, never run.
- **Routines:** teach steps once, then run them all with the routine's name.
- **Read the screen:** works only when asked out loud at the PC, never when typed. Example: `what's on my screen`.
- **Push-to-talk:** hold Right Ctrl instead of saying the wake word.

| Say | What happens |
|---|---|
| `open vs code` | Opens the Visual Studio Code app |
| `put chrome on the left and vs code on the right` | Snaps the two windows side by side |
| `find my dbms report pdf` | Lists matching files, newest first |

## Research
**Status: tested live** (answers without web search; Google Search grounding not yet confirmed on the free tier)

- **Research a topic:** what it is, where it came from, how it spread, and where it stands today.
- **Buying guide:** what to look for, price ranges in rupees, and where to buy.
- **Budget picks:** the best options under a price.
- **Saved answers:** results go to the Research folder on the dashboard. Asking the same thing again that day costs nothing.

| Say | What happens |
|---|---|
| `research about coffee` | Spoken overview, with details saved |
| `tell me what to look for while buying trimmers` | Buying guide |
| `suggest me a good trimmer under 2k` | Top picks under Rs 2,000 |

## Dashboard
**Status: tested live**

- **Where:** runs on port 5000 inside FRIDAY. Open it from a device on your home network.
- **Tabs:**
  - **Today:** calendar, Organize box, incoming suggestions, Today's Focus, Coming Up.
  - **Tasks:** lists with T1-T4 tiers.
  - **Notes & Knowledge:** search and folders, including Research.
  - **Finance:** spending vs income, bills.
  - **Calendar & Radar:** with weather.
  - **Errors:** crash log and fix proposals.
- **Chat box:** anything typed there is handled like a spoken command. Read the screen and applying code fixes still need your voice at the PC.

| Type in the dashboard | What happens |
|---|---|
| `my tasks` (chat box) | FRIDAY reads your ranked tasks |
| `organize my day` (chat box) | Asks for your tasks and saves them |
| `brief me` (chat box) | Morning briefing |

---

## Other commands
**Status: covered by automated tests**

| Say | What happens |
|---|---|
| `what's the weather` | Asks the city, then gives the weather |
| `my projects` | Lists your projects |
| `what broke` | Explains the last error in plain English (self-repair: `fix it`, `apply the fix`, `undo the last fix`) |
