"""The owner-approved Leo song, run on this machine (ROCm container). This is the original song.py (box script of 22 Nov, now removed; in git history) unchanged except the output name: same caption, lyrics, bpm 120, 60 s, seed 42, two variants."""
import json, os, sys, time
import torch
from acestep.handler import AceStepHandler
from acestep.llm_inference import LLMHandler
from acestep.inference import GenerationParams, GenerationConfig, generate_music

root, ck, out = sys.argv[1], sys.argv[2], sys.argv[3]
# Original lyrics. Style words only: no film, composer, artist or song names.
CAPTION = "upbeat magical orchestral pop song, playful celesta and bright strings, light percussion, whimsical and adventurous, cheerful warm vocals, catchy chorus"
LYRICS = """[Verse 1]
Leo's got a lantern, tail held high
Up the moving staircases, watch him fly
Candles in the rafters, stars on the stone
A castle full of magic and he's not alone

[Chorus]
Run, Leo, run through the halls tonight
Chase the little sparkles, chase the light
Paws on the floor and the spell is on
Hey Leo, hey Leo, adventure's calling on

[Verse 2]
Past the sleepy portraits, round the tower stair
A wizard friend beside him, magic in the air
Every door swings open, every secret waits
A happy Labrador wagging at the gates

[Chorus]
Run, Leo, run through the halls tonight
Chase the little sparkles, chase the light
Paws on the floor and the spell is on
Hey Leo, hey Leo, adventure's calling on
"""
t0 = time.time()
dit = AceStepHandler()
dit.initialize_service(project_root=root, config_path="acestep-v15-turbo", device="cuda")
llm = LLMHandler()
llm.initialize(checkpoint_dir=ck, lm_model_path="acestep-5Hz-lm-1.7B", backend="pt", device="cuda")
load_s = time.time() - t0
torch.cuda.reset_peak_memory_stats()
t = time.time()
p = GenerationParams(caption=CAPTION, lyrics=LYRICS, bpm=120, duration=60, seed=42, thinking=False)
c = GenerationConfig(batch_size=2, audio_format="wav", use_random_seed=False)
r = generate_music(dit, llm, p, c, save_dir=out)
gen_s = time.time() - t
files = []
for i, a in enumerate(r.audios if r.success else []):
    dst = os.path.join(out, f"leo_song_rocm{os.environ.get('GEN_TAG', '')}_{i+1}.wav"); os.replace(a["path"], dst); files.append(dst)
row = {"load_s": round(load_s, 1), "gen_s": round(gen_s, 1), "peak_vram_gb": round(torch.cuda.max_memory_reserved()/1e9, 2), "ok": bool(files), "files": files}
print(row, flush=True)
json.dump(row, open(os.path.join(out, "song_timing.json"), "w"), indent=1)
