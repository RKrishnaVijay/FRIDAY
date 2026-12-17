"""30-second wake word check: is it the mic or the code?
Stop FRIDAY first (Ctrl+C), then from the FRIDAY folder:  py -3.10 -W ignore tests\\mic_check.py
Stay quiet for the first 5 seconds, then say "hey Friday" every few seconds, from where you normally sit.
Uses the same mic, model, gain and threshold as FRIDAY.py. Nothing is recorded or saved."""
import os, re, sys, time
import numpy as np
import pyaudio
from openwakeword.model import Model

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(os.path.join(HERE, ".."))                      # the model file loads by relative path, like FRIDAY
src = open("FRIDAY.py", encoding="utf-8").read()
MIC_INDEX = int(re.search(r"^MIC_INDEX\s*=\s*(\d+)", src, re.M).group(1))
WAKE_GAIN = float(re.search(r"^WAKE_GAIN\s*=\s*([\d.]+)", src, re.M).group(1))
WAKE_THRESHOLD = float(re.search(r"^WAKE_THRESHOLD\s*=\s*([\d.]+)", src, re.M).group(1))

model = Model(wakeword_models=["hey_Friday!.onnx"], inference_framework="onnx")
audio = pyaudio.PyAudio()
print(f"Mic: [{MIC_INDEX}] {audio.get_device_info_by_index(MIC_INDEX)['name']} | gain x{WAKE_GAIN:g} | threshold {WAKE_THRESHOLD}")
stream = audio.open(format=pyaudio.paInt16, channels=1, rate=16000, input=True,
                    frames_per_buffer=1280, input_device_index=MIC_INDEX)
print("Quiet for 5 seconds, then say 'hey Friday' every few seconds...\n")
print(" sec  raw mic peak   best wake score")
quiet, loud, hits, near = [], [], 0, 0
t0 = time.time()
sec_peak, sec_score, sec = 0, 0.0, 0
while time.time() - t0 < 30:
    chunk = np.frombuffer(stream.read(1280, exception_on_overflow=False), dtype=np.int16)
    raw = int(np.abs(chunk.astype(np.int32)).max())
    boosted = np.clip(chunk.astype(np.int32) * WAKE_GAIN, -32768, 32767).astype(np.int16)
    score = max(model.predict(boosted).values())
    sec_peak, sec_score = max(sec_peak, raw), max(sec_score, score)
    if score > WAKE_THRESHOLD:
        hits += 1
        model.reset()
    now = int(time.time() - t0)
    if now != sec:
        mark = "  <- DETECTED" if sec_score > WAKE_THRESHOLD else ("  <- near miss" if sec_score > 0.15 else "")
        near += 0.15 < sec_score <= WAKE_THRESHOLD
        print(f" {sec:>3}  {sec_peak:>12}   {sec_score:>6.2f}{mark}")
        (quiet if sec < 5 else loud).append(sec_peak)
        sec, sec_peak, sec_score = now, 0, 0.0
stream.close(); audio.terminate()

room = int(np.median(quiet)) if quiet else 0
voice = int(np.percentile(loud, 90)) if loud else 0
print(f"\nRoom noise (raw peak): {room} | your voice (raw peak): {voice} | detections: {hits} | near misses: {near}")
if voice < 2000:
    print("VERDICT: the mic is very quiet. Raise the Windows mic level/boost (see FRIDAY's notes), or sit closer.")
elif voice < room * 3:
    print("VERDICT: your voice is barely louder than the room noise: background noise or a bad mic position.")
elif near and not hits:
    print("VERDICT: the mic hears you, but scores fall just short: lowering WAKE_THRESHOLD a little would help.")
elif hits:
    print("VERDICT: mic and wake word are fine here. If FRIDAY still misses sometimes, it is the timing in the code.")
else:
    print("VERDICT: loud enough, but the model never got close: check the mic choice (MIC_INDEX) and the phrase.")
