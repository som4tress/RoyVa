#!/usr/bin/env bash
# Runs ON the 3090 box (fed through `ssh ... bash -s <mode>` by acestep.sh). Do NOT source _box.sh here.
# ACE-Step 1.5 music audition. Everything lives in ~/acestep (own folder, own venv); ComfyUI, its container and the stripe are not touched.
# Modes:  check | install | audition | song | library | stripe | audit
# Facts used (from the project's own docs, read 2026-11-22; nothing here has been run yet):
#   Python 3.11-3.12, installer uv (`uv sync`), repo github.com/ACE-Step/ACE-Step-1.5, checkpoints via `uv run acestep-download`
#   (main bundle ~10 GB: vae, Qwen3-Embedding-0.6B, acestep-v15-turbo 2B, acestep-5Hz-lm-1.7B), Python API generate_music().
#   The CLI is wizard-only, so generation uses the Python API. Weights licence is NOT confirmed: `check` reads it from the model card.
# Every command that could read stdin is given </dev/null, because this script itself arrives on stdin.
MODE="${1:-check}"
A="$HOME/acestep"
REPO="$A/ACE-Step-1.5"
CK="$A/checkpoints"
STRIPE="/mnt/models/acestep"   # the striped disk (/dev/md127): once the stripe copies exist they are used instead of the home-disk ones
# only after `stripe` finished completely (marker file), so an interrupted copy is never used
if [ -f "$STRIPE/.ready" ]; then CK="$STRIPE/checkpoints"; export UV_PROJECT_ENVIRONMENT="$STRIPE/venv"; fi
OUT="$A/out"
export PATH="$HOME/.local/bin:$PATH"
export ACESTEP_CHECKPOINTS_DIR="$CK"
mkdir -p "$A"

check() {
  echo "== GPU (name, used/total MiB) and compute processes"
  nvidia-smi --query-gpu=name,memory.used,memory.total --format=csv,noheader </dev/null
  nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader </dev/null
  echo "== tools"
  for t in python3 git curl ffmpeg uv; do printf '%-8s' "$t"; command -v "$t" || echo "(missing)"; done
  python3 --version
  echo "== free space in $A (need about 25 GB: ~10 GB models + python env)"
  df -h "$A" | tail -1
  echo "== weights licence from the Hugging Face model cards (read before using outputs commercially)"
  for r in ACE-Step/Ace-Step1.5 ACE-Step/acestep-5Hz-lm-1.7B; do
    python3 - "$r" </dev/null <<'PY'
import json, sys, urllib.request
r = sys.argv[1]
try:
    d = json.load(urllib.request.urlopen(f"https://huggingface.co/api/models/{r}", timeout=20))
    print(f"  {r}: license = {(d.get('cardData') or {}).get('license')}  (tags: {[t for t in d.get('tags', []) if t.startswith('license')]})")
except Exception as e:
    print(f"  {r}: could not read ({e})")
PY
  done
  echo "== installed?"
  [ -d "$REPO" ] && echo "repo: yes" || echo "repo: no"
  [ -d "$CK" ] && du -sh "$CK" 2>/dev/null || echo "checkpoints: none"
}

install() {
  need_gb=25
  free_gb=$(df -BG --output=avail "$A" | tail -1 | tr -dc '0-9')
  if [ "${free_gb:-0}" -lt "$need_gb" ]; then echo "STOP: only ${free_gb} GB free in $A, need $need_gb"; exit 1; fi
  command -v git >/dev/null || { echo "STOP: git is missing (sudo apt install git), then rerun"; exit 1; }
  command -v curl >/dev/null || { echo "STOP: curl is missing, then rerun"; exit 1; }
  if ! command -v uv >/dev/null; then
    echo "== installing uv (official installer, into ~/.local/bin, no sudo)"
    curl -LsSf https://astral.sh/uv/install.sh | sh </dev/null || { echo "STOP: uv install failed"; exit 1; }
    export PATH="$HOME/.local/bin:$PATH"
  fi
  if [ ! -d "$REPO/.git" ]; then
    echo "== cloning ACE-Step 1.5"
    git clone https://github.com/ACE-Step/ACE-Step-1.5.git "$REPO" </dev/null || { echo "STOP: clone failed"; exit 1; }
  else
    echo "== repo already there (left as is)"
  fi
  cd "$REPO" || exit 1
  git log -1 --format='commit %h %cd' </dev/null
  echo "== uv sync (Python env + CUDA torch; several minutes; safe to rerun)"
  uv sync </dev/null || { echo "STOP: uv sync failed"; exit 1; }
  echo "== downloading the main model bundle into $CK (resumable; safe to rerun)"
  mkdir -p "$CK"
  uv run acestep-download </dev/null || { echo "STOP: model download failed (rerun to resume)"; exit 1; }
  echo "== sizes"; du -sh "$CK" "$REPO/.venv" 2>/dev/null
  echo "install done. Next: acestep.sh audition"
}

audition() {
  [ -d "$REPO" ] && [ -d "$CK" ] || { echo "STOP: run install first"; exit 1; }
  echo "== GPU before"
  nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader </dev/null
  used=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits </dev/null | head -1 | tr -dc '0-9')
  if [ "${used:-0}" -gt 14000 ]; then
    echo "STOP: ${used} MiB of the GPU are in use (ComfyUI probably holds models). Free it first (comfy restart) or tell me; I will not kill anything."
    exit 1
  fi
  mkdir -p "$OUT"
  cat > "$A/audition.py" <<'PY'
import json, os, subprocess, sys, time
import torch
from acestep.handler import AceStepHandler
from acestep.llm_inference import LLMHandler
from acestep.inference import GenerationParams, GenerationConfig, generate_music

root, ck, out = sys.argv[1], sys.argv[2], sys.argv[3]
# Mood/instrument/tempo only: never an artist or a song name. Instrumental only.
CUES = [
  ("romantic_120", 120, "romantic instrumental, soft solo piano with warm strings, slow waltz feel, gentle and tender, spacious, no drums", 72),
  ("romantic_60",   60, "romantic instrumental, soft solo piano with warm strings, slow waltz feel, gentle and tender, spacious, no drums", 72),
  ("whimsical_32",  32, "whimsical magical instrumental, celesta and light strings, playful and adventurous, mysterious but warm, light pizzicato", 100),
  ("mystery_30",    30, "tense mystery instrumental, low cello and sparse piano, slow build, dark and suspenseful, quiet", 70),
  ("calm_30",       30, "calm ambient instrumental, soft pads and gentle acoustic guitar, relaxed, peaceful, no drums", 66),
  ("upbeat_30",     30, "upbeat cheerful instrumental, bright acoustic guitar and light percussion, optimistic, friendly, steady groove", 112),
]
t0 = time.time()
dit = AceStepHandler()
dit.initialize_service(project_root=root, config_path="acestep-v15-turbo", device="cuda")
llm = LLMHandler()
llm.initialize(checkpoint_dir=ck, lm_model_path="acestep-5Hz-lm-1.7B", backend="pt", device="cuda")
load_s = time.time() - t0
print(f"models loaded in {load_s:.1f} s", flush=True)
rows = []
for name, dur, caption, bpm in CUES:
    torch.cuda.reset_peak_memory_stats()
    t = time.time()
    p = GenerationParams(caption=caption, lyrics="[Instrumental]", instrumental=True, bpm=bpm, duration=dur, seed=42, thinking=False)
    c = GenerationConfig(batch_size=1, audio_format="wav", use_random_seed=False)
    r = generate_music(dit, llm, p, c, save_dir=out)
    s = time.time() - t
    path = r.audios[0]["path"] if r.success and r.audios else None
    if path:
        dst = os.path.join(out, name + ".wav")
        os.replace(path, dst); path = dst
    rows.append({"cue": name, "seconds_audio": dur, "gen_s": round(s, 1), "peak_vram_gb": round(torch.cuda.max_memory_reserved() / 1e9, 2), "ok": bool(path), "file": path})
    print(rows[-1], flush=True)
json.dump({"load_s": round(load_s, 1), "rows": rows}, open(os.path.join(out, "timing.json"), "w"), indent=1)
PY
  cd "$REPO" || exit 1
  echo "== generating 6 cues (one at a time)"
  uv run python "$A/audition.py" "$REPO" "$CK" "$OUT" </dev/null 2>&1 | tee "$A/audition.log"
  echo "== GPU after"
  nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader </dev/null
  ls -la "$OUT"
}

song() {
  [ -d "$REPO" ] && [ -d "$CK" ] || { echo "STOP: run install first"; exit 1; }
  used=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits </dev/null | head -1 | tr -dc '0-9')
  echo "GPU in use: ${used} MiB"
  if [ "${used:-0}" -gt 14000 ]; then echo "STOP: ${used} MiB of the GPU are in use. I will not kill anything."; exit 1; fi
  mkdir -p "$OUT"
  cat > "$A/song.py" <<'PY'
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
    dst = os.path.join(out, f"leo_song_{i+1}.wav"); os.replace(a["path"], dst); files.append(dst)
row = {"load_s": round(load_s, 1), "gen_s": round(gen_s, 1), "peak_vram_gb": round(torch.cuda.max_memory_reserved()/1e9, 2), "ok": bool(files), "files": files}
print(row, flush=True)
json.dump(row, open(os.path.join(out, "song_timing.json"), "w"), indent=1)
PY
  cd "$REPO" || exit 1
  uv run python "$A/song.py" "$REPO" "$CK" "$OUT" </dev/null 2>&1 | tee "$A/song.log" | grep -E "^\{|Error|Traceback|models" 
  ls -la "$OUT" | grep leo_song
}

stripe() {
  # Copies the checkpoints to the stripe and rebuilds the venv there. The home-disk copies are NOT deleted (delete by hand after verify).
  [ -d "$REPO" ] && [ -d "$A/checkpoints" ] || { echo "STOP: run install first"; exit 1; }
  [ -d /mnt/models ] && [ -w /mnt/models ] || { echo "STOP: /mnt/models is missing or not writable by this user"; exit 1; }
  findmnt -n -o SOURCE,FSTYPE /mnt/models </dev/null
  free_gb=$(df -BG --output=avail /mnt/models | tail -1 | tr -dc '0-9')
  [ "${free_gb:-0}" -ge 30 ] || { echo "STOP: only ${free_gb} GB free on /mnt/models, need 30"; exit 1; }
  mkdir -p "$STRIPE"
  echo "== copying checkpoints (9.4 GB, rate-limited so the VMs sharing the box keep working)"
  rsync -a --info=progress2 --bwlimit=200m "$A/checkpoints/" "$STRIPE/checkpoints/" </dev/null || { echo "STOP: copy failed"; exit 1; }
  echo "== rebuilding the python env on the stripe (uv sync, several minutes)"
  cd "$REPO" || exit 1
  UV_PROJECT_ENVIRONMENT="$STRIPE/venv" uv sync </dev/null || { echo "STOP: uv sync failed"; exit 1; }
  echo "== verify (CPU only, no model is loaded): torch imports from the stripe venv and sees the GPU"
  UV_PROJECT_ENVIRONMENT="$STRIPE/venv" uv run python -c "import torch,sys;print('torch',torch.__version__,'cuda',torch.cuda.is_available(),'from',sys.prefix)" </dev/null
  du -sh "$STRIPE/checkpoints" "$STRIPE/venv"
  findmnt -T "$STRIPE/checkpoints" -n -o SOURCE,TARGET </dev/null
  touch "$STRIPE/.ready"
  echo "stripe copy done. New runs use $STRIPE. Old copies still in $A (checkpoints, ACE-Step-1.5/.venv): delete them only after a successful 'song' run."
}

audit() {
  # Read-only: which model files / container images live OFF the stripe and would be reloaded from the slow disk?
  echo "== mounts"; findmnt -o SOURCE,TARGET,FSTYPE,SIZE,USED /mnt/models / </dev/null
  echo "== model folders (size, device)"
  for d in "$HOME/comfyui/data/models" /mnt/models "$HOME/acestep" "$HOME/llm-server/models" "$HOME/.cache/huggingface" "$HOME/.cache/uv"; do
    [ -e "$d" ] && { printf '%-45s %-8s %s\n' "$d" "$(du -sh "$d" 2>/dev/null | cut -f1)" "$(findmnt -T "$d" -n -o SOURCE </dev/null)"; }
  done
  echo "== docker (image storage location and images)"
  if command -v docker >/dev/null; then
    docker info --format 'root dir: {{.DockerRootDir}}' </dev/null 2>&1 | head -2
    d=$(docker info --format '{{.DockerRootDir}}' </dev/null 2>/dev/null); [ -n "$d" ] && findmnt -T "$d" -n -o SOURCE </dev/null
    docker images --format '{{.Repository}}:{{.Tag}}  {{.Size}}' </dev/null 2>&1 | head -15
  else echo "docker not found for this user"; fi
}

library() {
  # One-time batch: a small library of instrumental tracks, one per mood, for the music step of the pipeline (picked locally by mood; no GPU or ssh at run time).
  [ -d "$REPO" ] && [ -d "$CK" ] || { echo "STOP: run install first"; exit 1; }
  used=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits </dev/null | head -1 | tr -dc '0-9')
  echo "GPU in use: ${used} MiB"
  if [ "${used:-0}" -gt 14000 ]; then echo "STOP: ${used} MiB of the GPU are in use. I will not kill anything."; exit 1; fi
  mkdir -p "$OUT/library"
  cat > "$A/library.py" <<'PY'
import json, os, sys, time, datetime
import torch
from acestep.handler import AceStepHandler
from acestep.llm_inference import LLMHandler
from acestep.inference import GenerationParams, GenerationConfig, generate_music

root, ck, out = sys.argv[1], sys.argv[2], sys.argv[3]
SECONDS = 120
# id, description (what the pipeline matches a request's mood against), tempo, prompt (mood, instruments, tempo: never an artist or a song name; instrumental only)
MOODS = [
  ("upbeat_news", "upbeat punchy news-bumper feel, playful and confident, good for satire or a news roundup", 118, "upbeat punchy instrumental, bright synth stabs and tight drums, confident and playful, news-bumper energy, driving groove, comedic"),
  ("playful_comedy", "light, quirky and funny, pizzicato and woodwinds", 108, "playful comedic instrumental, pizzicato strings and bouncy woodwinds, quirky and light-hearted, mischievous"),
  ("romantic", "romantic and tender, soft piano and strings, slow waltz feel", 72, "romantic instrumental, soft solo piano with warm strings, slow waltz feel, gentle and tender, spacious, no drums"),
  ("whimsical_magic", "magical and whimsical, celesta and light strings, adventurous", 100, "whimsical magical instrumental, celesta and light strings, playful and adventurous, mysterious but warm, light pizzicato"),
  ("tense_mystery", "tense and suspenseful, low cello and sparse piano", 70, "tense mystery instrumental, low cello and sparse piano, slow build, dark and suspenseful, quiet"),
  ("calm_ambient", "calm and peaceful ambient, pads and gentle guitar", 66, "calm ambient instrumental, soft pads and gentle acoustic guitar, relaxed, peaceful, no drums"),
  ("epic_cinematic", "big and epic cinematic, heroic orchestra", 90, "epic cinematic instrumental, heroic brass and driving strings, big drums, rising and triumphant"),
  ("rock_energetic", "energetic rock, driving guitars and drums, fast and loud", 140, "energetic rock instrumental, driving electric guitars and powerful drums, fast and loud, racing energy"),
  ("sad_melancholic", "sad and melancholic, slow piano and strings", 60, "sad melancholic instrumental, slow solo piano with sustained strings, reflective, sparse, no drums"),
  ("upbeat_cheerful", "cheerful and friendly, acoustic guitar and light percussion", 112, "upbeat cheerful instrumental, bright acoustic guitar and light percussion, optimistic, friendly, steady groove"),
  ("dramatic_orchestral", "dramatic orchestral tension and release", 84, "dramatic orchestral instrumental, tense strings and timpani, building intensity, cinematic"),
  ("spooky_dark", "spooky and dark, eerie textures", 76, "spooky dark instrumental, eerie low drones and sparse bells, creeping and ominous, quiet"),
]
t0 = time.time()
dit = AceStepHandler(); dit.initialize_service(project_root=root, config_path="acestep-v15-turbo", device="cuda")
llm = LLMHandler(); llm.initialize(checkpoint_dir=ck, lm_model_path="acestep-5Hz-lm-1.7B", backend="pt", device="cuda")
print(f"models loaded in {time.time() - t0:.1f} s", flush=True)
man = []
for mid, desc, bpm, caption in MOODS:
    t = time.time()
    p = GenerationParams(caption=caption, lyrics="[Instrumental]", instrumental=True, bpm=bpm, duration=SECONDS, seed=7, thinking=False)
    c = GenerationConfig(batch_size=1, audio_format="wav", use_random_seed=False)
    r = generate_music(dit, llm, p, c, save_dir=out)
    path = r.audios[0]["path"] if r.success and r.audios else None
    if not path: print("FAILED", mid, flush=True); continue
    dst = os.path.join(out, mid + ".wav"); os.replace(path, dst)
    man.append({"id": mid, "file": mid + ".wav", "mood": desc, "tempo_bpm": bpm, "seconds": SECONDS, "prompt": caption, "source": "ACE-Step 1.5 (MIT licence), generated " + datetime.date.today().isoformat(), "vocals": False})
    print(mid, round(time.time() - t, 1), "s", flush=True)
json.dump(man, open(os.path.join(out, "manifest.json"), "w"), indent=1)
print("library of", len(man), "tracks written", flush=True)
PY
  cd "$REPO" || exit 1
  uv run python "$A/library.py" "$REPO" "$CK" "$OUT/library" </dev/null 2>&1 | tee "$A/library.log" | grep -E "models loaded|s$|FAILED|library of|Traceback|Error"
  ls "$OUT/library" | head -20
}

case "$MODE" in
  check) check ;;
  install) install 2>&1 | tee -a "$A/install.log" ;;
  audition) audition ;;
  song) song ;;
  library) library ;;
  stripe) stripe 2>&1 | tee -a "$A/stripe.log" ;;
  audit) audit ;;
  *) echo "usage: bash -s check|install|audition"; exit 2 ;;
esac
