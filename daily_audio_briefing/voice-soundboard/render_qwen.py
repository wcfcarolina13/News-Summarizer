import glob, os, shutil, tempfile
from mlx_audio.tts.utils import load_model
from mlx_audio.tts.generate import generate_audio
snap = glob.glob(os.path.expanduser("~/.cache/huggingface/hub/models--mlx-community--Qwen3-TTS-12Hz-1.7B-VoiceDesign-bf16/snapshots/*"))[0]
m = load_model(snap)
t = open('sample.txt').read().strip()
V = {
 "gravel": "A gravelly American man in his fifties, rough raspy voice like a lifelong smoker, low and unhurried, calm and confident, conversational. Not an announcer.",
 "husky": "A husky American man in his late thirties, slightly raspy and breathy low voice, warm and relaxed, talking to one person across a table. Not an announcer.",
 "whiskey": "A deep raspy baritone American man in his forties, whiskey-rough texture, steady measured pace, dry and matter-of-fact, like a podcast host reading an essay.",
}
for name, desc in V.items():
    d = tempfile.mkdtemp()
    generate_audio(model=m, text=t, instruct=desc, output_path=d, join_audio=True, verbose=False, max_tokens=1800)
    f = sorted(glob.glob(d + "/*.wav")); shutil.move(f[-1], f"qwen-{name}.wav"); print("wrote", name, flush=True)
