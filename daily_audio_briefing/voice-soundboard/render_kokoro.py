import os, sys, soundfile as sf
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # daily_audio_briefing/
sys.path.insert(0, APP_DIR)
from kokoro_onnx import Kokoro
k = Kokoro(os.path.join(APP_DIR, 'kokoro-v1.0.onnx'), os.path.join(APP_DIR, 'voices.bin'))
t = open('sample.txt').read().strip()
for v in ['am_adam', 'am_michael', 'bm_george', 'bm_lewis']:
    a, sr = k.create(t, voice=v, speed=1.0, lang='en-gb' if v.startswith('b') else 'en-us')
    sf.write(f'kokoro-{v}.wav', a, sr); print('wrote', v, flush=True)
