"""Runs inside the matting venv (rembg + onnxruntime + numpy, which the agent's own venv has not, exactly as Chatterbox runs in the tts venv).

Two jobs, because both need pixels and the agent cannot see pixels:
  <venv python> -I matte_worker.py <in.png> <out.png> <model>              CUT the subject out (rembg) and report what was kept
  <venv python> -I matte_worker.py <in.png> - --inspect                    MEASURE the picture only: no rembg, nothing written

WHY the cut exists: a photographed subject used to get one generative "clean" edit, and that edit REDRAWS the subject - a small dark night photo has too little face detail to survive it, and the
owner's wife came back as a visibly different woman. Matting moves no pixel of her.
WHY inspect exists: a DRAWN subject has no background to remove - CHAR_PROMPT asks for a plain light grey one - so rembg can only subtract, and measured over 29 drawn assets on 2026-11-28 it
subtracted three different ways: it deleted thin structure (a bare tree came back a bare trunk), it welded a hard halo onto soft structure (smoke, a wire chair, a white cat) and it bit chunks
out of subjects whose own colour matched the background (a chrome sphere). The drawn path therefore measures instead of cutting.
"""
import json
import sys
import time

import numpy as np
from PIL import Image, ImageOps

EDGE_BAND = 3     # pixels of each side counted as "the edge": one row is noise, three is the cut
RING = 10         # pixels of the picture's frame taken as "the background", which a whole subject must leave empty
INK_TOL = 26      # how far a pixel must be from the background colour to count as subject (0-255 per channel)


def bands(m):
    """How much of each edge of the picture the mask `m` covers. A subject lying along an edge was cut off there by the RECTANGLE, not by the background."""
    return {k: round(float((v > 0.5).mean()), 4) for k, v in
            {"left": m[:, :EDGE_BAND], "right": m[:, -EDGE_BAND:], "top": m[:EDGE_BAND, :], "bottom": m[-EDGE_BAND:, :]}.items()}


src, dst = sys.argv[1], sys.argv[2]
inspect = "--inspect" in sys.argv
t0 = time.time()
im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")      # a phone photo carries its rotation in EXIF: an uncropped one would otherwise be matted sideways
rgb = np.asarray(im).astype(np.int16)

rings = [rgb[:RING, :, :], rgb[-RING:, :, :], rgb[:, :RING, :].transpose(1, 0, 2), rgb[:, -RING:, :].transpose(1, 0, 2)]
ring = np.concatenate([x.reshape(-1, 3) for x in rings])
sat = float((ring.max(1) - ring.min(1)).mean())                   # 0 for any shade of grey, large for a colour: a sky drawn instead of the plain grey that was asked for
detail = float(np.mean([np.abs(np.diff(x, axis=1)).mean() for x in rings]))      # ~0 for a flat wall OR a smooth studio gradient, large for scene content (foam, leaves, a street)
bg = np.median(ring, axis=0)                                      # the frame of the picture IS the background: taking the median here, not over the whole picture, keeps a big subject from becoming "the background"
ink = np.abs(rgb - bg).max(2) > INK_TOL                           # "not the background" - a subject mask that rembg had no hand in, reliable exactly when the background is plain

ys, xs = np.where(ink)
h, w = ink.shape
box = ([round(float(xs.min()) / w * 1000, 1), round(float(ys.min()) / h * 1000, 1),      # where the subject actually IS, in the 0-1000 the rest of the pipeline speaks
        round(float(xs.max() + 1) / w * 1000, 1), round(float(ys.max() + 1) / h * 1000, 1)] if xs.size else None)
out = {"secs": round(time.time() - t0, 2), "sat": round(sat, 2), "detail": round(detail, 3),
       "ink": round(float(ink.mean()), 4), "ink_edges": bands(ink), "ink_box": box}
if not inspect:
    from rembg import new_session, remove
    cut = remove(im, session=new_session(sys.argv[3]))            # RGBA: the subject's own pixels untouched, everything else transparent
    cut.save(dst)
    a = np.array(cut.getchannel("A"))
    out.update({"secs": round(time.time() - t0, 2),
                "alpha": round(float((a > 128).mean()), 4),       # how much of the picture was kept: nothing kept means no subject was found, and the caller falls back
                "edges": bands(a > 128)})
print(json.dumps(out), flush=True)
