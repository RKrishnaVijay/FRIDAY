# Installing and running FRIDAY

FRIDAY is developed and tested on Windows with Python 3.10.

- **Full setup:** [INSTALL.md](INSTALL.md) has every step in detail.
- **What to say:** [COMMANDS.md](COMMANDS.md) lists every command.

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

Never commit `client_secret.json` or `token.json`.

## 4. Voice (Piper)

- **Download:** the Piper voice `en_US-lessac-high.onnx` and its `en_US-lessac-high.onnx.json` file.
- **Where:** put both in the project folder, next to `FRIDAY.py`. FRIDAY loads the voice by a relative path.

## 5. Wake word

The custom "Hey Friday" model is personal and is not included in this repository. Use a stock openWakeWord model or train your own.

The model path is set near the top of `FRIDAY.py`, in the `wake_model = Model(wakeword_models=["hey_Friday!.onnx"], ...)` line. Change it to your model's file name, or to a stock model name such as `"hey_jarvis"`.

## 6. Run

```powershell
py -3.10 FRIDAY.py
```

- **Start it from the project folder.** The database and models load by relative path.
- **The dashboard starts on its own.** `FRIDAY.py` calls `dashboard.start()`, which runs it in a background thread.

## Dashboard

The dashboard runs on port 5000. Open it from another device on the same home network. Do not expose it to the internet.

## Running the tests

```powershell
py -3.10 -W ignore tests\test_all_commands.py
```

```powershell
py -3.10 tests\test_errors.py
```

```powershell
py -3.10 tests\test_self_repair.py
```

```powershell
py -3.10 tests\test_apply_fix.py
```
