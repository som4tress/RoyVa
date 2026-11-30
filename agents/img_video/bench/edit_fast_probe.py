"""Does dropping the keyframe graph's second text encoder (cfg 1) change the PICTURE, and what does it save? USES THE 3090: tell the owner first.
usage: python3 edit_fast_probe.py <plate.png> <subject1.png> <subject2.png> [rounds=3]
Step 1 PARITY: one prompt and seed through the original graph (empty-prompt encoder "4n" kept) and the trimmed one; decoded pixels must be identical (compared with ffmpeg PSNR).
Step 2 TIMING: the first render is a warm-up and is discarded; then `rounds` of original and trimmed, each with a UNIQUE prompt (ComfyUI caches by node inputs: a repeated prompt would skip the positive encoder
and measure nothing), the order swapped each round. Seconds are the client-side wall time of comfy.run, which includes the upload-free graph only."""
import os, subprocess, sys, time
sys.path.insert(0, os.path.expanduser("~/RoyVa/agents/img_video"))
from img_video import comfy, config

cfg, caps = config.load(); e = dict(cfg["edit"], cfg=1.0, timeout=900); base = cfg["comfy"]["url"]
files = sys.argv[1:4]; rounds = int(sys.argv[4]) if len(sys.argv) > 4 else 3
if len(files) < 3: sys.exit(__doc__)
out = os.path.expanduser("~/RoyVa/runtime/bench/edit_fast"); os.makedirs(out, exist_ok=True)
names = [comfy.upload(base, open(p, "rb").read(), f"fastprobe_{i}_{os.path.basename(p)}") for i, p in enumerate(files)]
W, H = 1328, 744


def original(prompt, seed):
    g = comfy.edit_workflow(prompt, names, seed, W, H, e)       # cfg 1: trimmed. Rebuild the original by hand: the empty-prompt encoder over the same pictures.
    g["4n"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["2", 0], "prompt": "", "vae": ["3", 0], **{k: v for k, v in g["4"]["inputs"].items() if k.startswith("image")}}}
    g["6"]["inputs"]["negative"] = ["4n", 0]
    return g


def trimmed(prompt, seed): return comfy.edit_workflow(prompt, names, seed, W, H, e)


COUNT = [0]


def fresh():
    """A new plate for EVERY render (a small hue shift, uploaded under a new name). The empty-prompt encoder "4n" has only the pictures and an empty prompt as inputs, so with the same pictures every
    round ComfyUI serves it from cache and the timing hides exactly what is being measured (the first version of this probe did that and reported 1.3 s; the Codex handoff of 2026-11-29 was right)."""
    COUNT[0] += 1; tmp = f"{out}/plate_{COUNT[0]}.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", files[0], "-vf", f"hue=h={COUNT[0] * 3}", tmp], check=True)
    return [comfy.upload(base, open(tmp, "rb").read(), f"fastprobe_plate_{COUNT[0]}_{os.getpid()}.png")] + names[1:]


def go(make, prompt, seed, tag, imgs=None):
    global names
    keep = names
    if imgs: names = imgs
    try: t = time.time(); png = comfy.run(base, make(prompt, seed), timeout=900); s = time.time() - t
    finally: names = keep
    open(f"{out}/{tag}.png", "wb").write(png); return s


P = "Picture 1 is the place. Picture 2 and Picture 3 stand side by side in the place of Picture 1, both fully visible, a medium shot. ({})"
print("warm-up (discarded)"); go(trimmed, P.format("warm"), 1, "warm")
print("step 1: parity"); pim = fresh(); go(original, P.format("parity"), 7, "parity_original", pim); go(trimmed, P.format("parity"), 7, "parity_trimmed", pim)
r = subprocess.run(["ffmpeg", "-hide_banner", "-i", f"{out}/parity_original.png", "-i", f"{out}/parity_trimmed.png", "-lavfi", "psnr", "-f", "null", "-"], capture_output=True, text=True).stderr
print("  " + [l for l in r.splitlines() if "PSNR" in l][-1].split("]")[-1].strip(), "(inf = pixel-identical)")
print("step 2: timing, unique prompt per render"); T = {"original": [], "trimmed": []}
for k in range(rounds):
    for name, make in (((("original", original), ("trimmed", trimmed)) if k % 2 == 0 else (("trimmed", trimmed), ("original", original)))):
        s = go(make, P.format(f"{name}{k}"), 100 + k, f"t_{name}_{k}", fresh()); T[name].append(s); print(f"  round {k + 1} {name}: {s:.1f} s")
for n, v in T.items(): print(f"{n}: mean {sum(v) / len(v):.1f} s over {len(v)} renders")
