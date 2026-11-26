"""Cut-out of a reference photo: every subject (people, animals, things) kept with its own pixels, everything else replaced by plain grey, so the picture model gets the subject and never the photo's room.
Runs in its own venv (runtime/seg/venv, rembg on the CPU, no GPU). Usage: python cutout_worker.py MODEL SRC DST [SRC DST ...]"""
import os
import sys

from PIL import Image
from rembg import new_session, remove

GREY = (128, 128, 128)
MARGIN = 0.10           # space kept around the subjects, as a share of their width/height


def main(argv):
    model, pairs = argv[0], list(zip(argv[1::2], argv[2::2]))
    session = new_session(model)
    for src, dst in pairs:
        im = Image.open(src).convert("RGB")
        cut = remove(im, session=session, post_process_mask=True)           # RGBA: alpha = the subjects
        a = cut.split()[3]; box = a.point(lambda v: 255 if v > 32 else 0).getbbox() or (0, 0) + im.size     # the subjects' extent
        mx, my = int((box[2] - box[0]) * MARGIN), int((box[3] - box[1]) * MARGIN)
        box = (max(0, box[0] - mx), max(0, box[1] - my), min(im.width, box[2] + mx), min(im.height, box[3] + my))
        out = Image.new("RGB", im.size, GREY); out.paste(cut, mask=a); out = out.crop(box)                  # cropped to the subjects plus a margin: the reference is mostly subject, not grey
        tmp = dst + ".tmp.png"; out.save(tmp); os.replace(tmp, dst)
        print(f"cut {src} -> {dst}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
