# Installing and running FRIDAY

FRIDAY is developed and tested on Windows with Python 3.10.

## 1. Clone and install

```
git clone https://github.com/Shayneeeee/FRIDAY.git
cd FRIDAY
py -3.10 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## 2. API keys

Copy `.env.example` to `.env` and fill in your own values:

- `GEMINI_API_KEY`: a free key from https://aistudio.google.com/apikey
- `OPENWEATHER_API_KEY`: a free key from https://openweathermap.org/api
- `FORCE_LOCAL`: `0` normally; `1` skips Gemini and answers with the local Ollama model only

## 3. Google sign-in (Gmail and Calendar)

1. In the Google Cloud Console, create an OAuth client.
2. Save it as `client_secret.json` in the project folder.
3. On the first run, a browser window opens for sign-in and `token.json` is created.

Never commit `client_secret.json` or `token.json`.

## 4. Voice (Piper)

Download the Piper voice `en_US-lessac-high.onnx` and place it in the folder the code expects.

TODO: state the folder.

## 5. Wake word

The custom "Hey Friday" model is personal and is not included in this repository. Use a stock openWakeWord model or train your own.

TODO: state where the wake-word model path is set.

## 6. Run

```
py -3.10 FRIDAY.py
```

TODO: confirm the run command and how the dashboard starts.

## Dashboard

The dashboard runs on port 5000. Open it from another device on the same home network. Do not expose it to the internet.

## Running the tests

```
py -3.10 tests/test_all_commands.py
```

TODO: confirm the command, and list the other test files (`test_errors`, `test_self_repair`, `test_apply_fix`).
