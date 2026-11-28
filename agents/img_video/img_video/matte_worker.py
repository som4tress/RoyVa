"""Runs inside the matting venv (rembg + onnxruntime, which the agent's own venv has not, exactly as Chatterbox runs in the tts venv): one picture in, the same picture with everything
but its subject made transparent out, on this machine's CPU in about 0.1 s.
WHY it exists: a photographed subject used to get one generative "clean" edit, and that edit REDRAWS the subject - a small dark night photo has too little face detail to survive it, and the
owner's wife came back as a visibly different woman. Matting moves no pixel of her.
usage: <venv python> -I matte_worker.py <in.png> <out.png> <model>"""
import json
import sys
import time

from PIL import Image, ImageOps
from rembg import new_session, remove

src, dst, model = sys.argv[1], sys.argv[2], sys.argv[3]
t0 = time.time()
im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")      # a phone photo carries its rotation in EXIF: an uncropped one would otherwise be matted sideways
out = remove(im, session=new_session(model))                      # RGBA: the subject's own pixels untouched, everything else transparent
out.save(dst)
alpha = out.getchannel("A").histogram()
print(json.dumps({"secs": round(time.time() - t0, 2),
                  "alpha": round(sum(alpha[128:]) / float(max(1, out.width * out.height)), 4)}), flush=True)      # how much of the picture was kept: nothing kept means no subject was found, and the caller falls back
