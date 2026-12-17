# Installing and running FRIDAY

FRIDAY is developed and tested on Windows with Python 3.10.

## 1. Clone and install

```powershell
git clone https://github.com/Shayneeeee/FRIDAY.git
cd FRIDAY
py -3.10 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## 2. API keys

Copy `.env.example` to `.env` and fill in your own values:

```powershell
Copy-Item .env.example .env
```

- `GEMINI_API_KEY`: a free key from https://aistudio.google.com/apikey
- `OPENWEATHER_API_KEY`: a free key from https://openweathermap.org/api
- `FORCE_LOCAL`: `0` normally; `1` skips Gemini and answers with the local Ollama model only

## 3. Google sign-in (Gmail and Calendar)

1. In the Google Cloud Console, create an OAuth client.
2. Save it as `client_secret.json` in the project folder.
3. On the first run, a browser window opens for sign-in and `token.json` is created.

You can also sign in on its own, without starting FRIDAY:

```powershell
py -3.10 google_services.py
```

Never commit `client_secret.json` or `token.json`.

## 4. Voice (Piper)

- **What to download:** the Piper voice `en_US-lessac-high.onnx` and the `en_US-lessac-high.onnx.json` file that comes with it.
- **Where to put them:** the project folder, next to `FRIDAY.py`.
- **Why there:** `FRIDAY.py` loads the voice by a relative path, so it looks in the folder you start FRIDAY from:

```python
voice = PiperVoice.load("en_US-lessac-high.onnx")
```

## 5. Wake word

The custom "Hey Friday" model is personal and is not included in this repository. Use a stock openWakeWord model or train your own.

The model path is set in `FRIDAY.py`, near the top, just after the imports and settings:

```python
openwakeword.utils.download_models()
wake_model = Model(wakeword_models=["hey_Friday!.onnx"], inference_framework="onnx")
```

- **Your own model:** put the `.onnx` file in the project folder and change `"hey_Friday!.onnx"` to its file name.
- **A stock model:** use the model's name instead, for example `"hey_jarvis"`. `download_models()` fetches the stock models on startup.
- **Sensitivity:** `WAKE_THRESHOLD` (0.25) and `WAKE_GAIN` (6) are also set near the top of `FRIDAY.py`. Run `py -3.10 tests\mic_check.py` to see the scores your mic and voice get.

## 6. Run

From the project folder:

```powershell
cd FRIDAY
py -3.10 FRIDAY.py
```

- **Start it from the project folder.** `friday.db`, `.env` and the `.onnx` models load by relative path.
- **The dashboard starts on its own.** Just before the main loop, `FRIDAY.py` calls `dashboard.start()`, which runs the Flask app in a background thread on port 5000. You don't need a separate command for it.

## Dashboard

The dashboard runs on port 5000. Open it from another device on the same home network. Do not expose it to the internet.

- **On the PC:** http://localhost:5000
- **On a phone or laptop on the same network:** `http://<your-pc-ip>:5000`

You can also run the dashboard alone in demo mode. It cycles through fake statuses and chat messages, and adding tasks won't work without FRIDAY:

```powershell
py -3.10 dashboard.py
```

## Running the tests

Run these from the project folder. None of them use the mic, Gemini or Google, and none send email.

- **Every typed command through the real main loop** (add `-v` to see each case):

  ```powershell
  py -3.10 -W ignore tests\test_all_commands.py
  ```

- **Error logging and redaction:**

  ```powershell
  py -3.10 tests\test_errors.py
  ```

- **Self-repair fix proposals:**

  ```powershell
  py -3.10 tests\test_self_repair.py
  ```

- **Applying and undoing fixes** (runs on a temporary copy of the code):

  ```powershell
  py -3.10 tests\test_apply_fix.py
  ```

- **Not an automated test:** this one listens to your mic for 30 seconds and prints wake-word scores:

  ```powershell
  py -3.10 tests\mic_check.py
  ```
