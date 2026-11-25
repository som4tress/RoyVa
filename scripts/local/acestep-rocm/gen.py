"""Stage 2 test: the box service's own generate_audio() (scripts/remote/acestep-service/service.py, mounted at /svc) on the gfx1151 GPU: a 20 s instrumental, timed, with the peak GPU memory."""
import json, os, shutil, sys, time
sys.path.insert(0, "/svc")
import torch, service
p = service.validate({"caption": "calm romantic instrumental, soft piano and gentle strings, no drums", "lyrics": "", "seconds": 20, "seed": 42})
os.makedirs("/work/out", exist_ok=True); t = time.time()
path = service.generate_audio(p, "/opt/ace", "/work/checkpoints", "/work/out")
secs = time.time() - t; dst = "/work/out/romantic_20s_rocm" + os.environ.get("GEN_TAG", "") + ".wav"; shutil.copy(path, dst)
print(json.dumps({"ok": True, "total_s_including_model_load": round(secs, 1), "peak_reserved_gb": round(torch.cuda.max_memory_reserved() / 1e9, 2), "bytes": os.path.getsize(dst), "file": dst}), flush=True)
