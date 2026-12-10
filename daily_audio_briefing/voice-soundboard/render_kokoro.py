import sys, soundfile as sf
sys.path.insert(0, '/Users/roti/pontus/News-Summarizer-new/daily_audio_briefing')
from kokoro_onnx import Kokoro
k = Kokoro('/Users/roti/pontus/News-Summarizer-new/daily_audio_briefing/kokoro-v1.0.onnx', '/Users/roti/pontus/News-Summarizer-new/daily_audio_briefing/voices.bin')
t = open('sample.txt').read().strip()
for v in ['am_adam', 'am_michael', 'bm_george', 'bm_lewis']:
    a, sr = k.create(t, voice=v, speed=1.0, lang='en-gb' if v.startswith('b') else 'en-us')
    sf.write(f'kokoro-{v}.wav', a, sr); print('wrote', v, flush=True)
