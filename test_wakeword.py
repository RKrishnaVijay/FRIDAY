import pyaudio
import numpy as np
import openwakeword
from openwakeword.model import Model

# One-time download of openWakeWord's shared support models
# (these process raw audio before your custom model even sees it)
openwakeword.utils.download_models()

model = Model(
    wakeword_models=["hey_Friday!.onnx"],
    inference_framework="onnx"
)

audio = pyaudio.PyAudio()
mic_stream = audio.open(format=pyaudio.paInt16, channels=1, rate=16000,
                         input=True, frames_per_buffer=1280)

print("Listening for 'hey Friday'...")

while True:
    audio_chunk = np.frombuffer(mic_stream.read(1280), dtype=np.int16)
    prediction = model.predict(audio_chunk)
    for wake_word, score in prediction.items():
        if score > 0.5:
            print(f"Detected! ({wake_word}, score: {score:.2f})")