"""Does the 640x368 clip size make Wan lose a subject that 832x480 held?

The owner: "why is Leo standing and transitioning into a human so frequently - this is an absolute regression".
The SCRIPTS did not change (21.7% of shots asked for an off-stance pose before the change, 28.6% after, on 35
shots - noise). So if the videos got worse the cause is downstream, and the one thing that changed in the clip
stage at that moment is the resolution.

Controlled: the SAME finished keyframes, the same motion text, the same seed per shot, the same LoRAs and steps.
Only width and height change. Both clips are written out, because a morph is a thing you watch, not a number.

usage: resprobe.py <job dir> <shot> [<shot> ...]
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path.home() / "RoyVa/agents/img_video"
OUT = Path("/tmp/claude-1000/-home-somdutta-RoyVa/ce3b3b5e-b087-4516-afa2-6ccbcf7d2a2a/scratchpad/res")
sys.path.insert(0, str(ROOT))
from img_video import comfy, config, video, wan  # noqa: E402

JOB = Path(sys.argv[1]) if Path(sys.argv[1]).is_dir() else ROOT / "jobs" / sys.argv[1]
WANT = [int(x) for x in sys.argv[2:]] or [2, 6]
cfg, caps = config.load()
base = cfg["comfy"]["url"]
sb = json.loads((JOB / "video" / "storyboard.json").read_text())
req = json.loads((JOB / "state.json").read_text())["request"]
c, shipped = video.wan_settings(cfg, caps, req.get("aspect", "16:9"), sb["wan"])
w0 = c["wan"]
frames = caps["video"]["frames"]
shots = [s for s in sb["shots"] if s["i"] in WANT]
OUT.mkdir(parents=True, exist_ok=True)
print(f"{JOB.name}: shots {[s['i'] for s in shots]}, shipped size {shipped[0]}x{shipped[1]}, {w0['steps']} steps\n")

import os
SIZES = [tuple(int(v) for v in s.split("x")) for s in os.environ.get("SIZES", "640x368,832x480").split(",")]
for width, height in SIZES:
    comfy.wait_until_free(base)
    tag = f"{width}x{height}"
    names = [wan.upload(base, open(s["image"], "rb").read(), f"res_{tag}_still{s['i']}.png") for s in shots]
    batch = [{"prompt": s["motion"], "image_name": n, "seed": 70000 + s["i"]} for s, n in zip(shots, names)]      # the seed follows the SHOT, so both sizes animate the same noise
    t0 = time.time()
    _, lat = wan.run_multi(base, wan.hi_workflow(w0, batch, width, height, frames), w0["timeout"])
    ta = time.time()
    lnames = [wan.upload(base, lat[str(2200 + k)], f"res_{tag}_hi{k}.latent") for k in range(len(shots))]
    vids, _ = wan.run_multi(base, wan.lo_workflow(w0, batch, lnames, width, height, frames, 16), w0["timeout"])
    tb = time.time()
    for k, (_key, data) in enumerate(sorted(vids.items())):
        p = OUT / f"shot{shots[k]['i']}_{tag}.mp4"
        p.write_bytes(data if isinstance(data, bytes) else bytes(data))
        print(f"  shot {shots[k]['i']} at {tag} -> {p.name}")
    print(f"  {tag}: {ta - t0:.1f}s + {tb - ta:.1f}s for {len(shots)} clip(s)\n")
print(f"written to {OUT}")
