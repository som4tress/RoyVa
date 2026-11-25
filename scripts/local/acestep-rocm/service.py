#!/usr/bin/env python3
"""ACE-Step music service: the owner's working `song` / `library` code behind one small HTTP door. Runs in the ROCm container on the owner's own machine (scripts/local/acestep-rocm/acestep-local.sh start); the 3090 box no longer has ACE-Step. One request at a time. The models are loaded for a request and FREED after it (nothing stays on the shared GPU between songs).
A request is refused with 409 when the GPU does not have room (ComfyUI keeps models loaded after a job; ACE-Step peaks at 12-15 GB), never guessing: the agent then uses its local library.
  GET  /health   -> {"ok", "gpu_used_mib", "max_used_mib", "room", "busy"}            (needs the token)
  POST /generate -> JSON {caption, lyrics ("" = instrumental), seconds 10-240, seed?, bpm?}  ->  200 audio/wav | 400 bad request | 401 | 409 {"error": "gpu_busy"|"busy"} | 500
Environment: ACE_PORT (8199), ACE_HOST (0.0.0.0), ACE_MAX_USED_MIB (9000; 0 = no GPU check, for this machine's AMD GPU), ACE_KEEP_LOADED (1 = keep the models loaded between songs), ACE_TOKEN_FILE, ACE_ROOT (ACE-Step repo), ACE_CHECKPOINTS, ACE_OUT. No artist or song names in prompts (the planner writes moods only)."""
import gc
import hmac
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("ACE_PORT", "8199")); HOST = os.environ.get("ACE_HOST", "0.0.0.0")
MAX_USED_MIB = int(os.environ.get("ACE_MAX_USED_MIB", "9000"))
LOCK = threading.Lock()


def validate(req):
    """The normalised request, or ValueError."""
    if not isinstance(req, dict): raise ValueError("the request must be a JSON object")
    caption = req.get("caption"); lyrics = req.get("lyrics") or ""; seconds = req.get("seconds", 30)
    if not isinstance(caption, str) or not caption.strip(): raise ValueError("caption is required")
    caption = caption.strip()
    if len(caption) > 500: raise ValueError("caption is longer than 500 characters")
    if not isinstance(lyrics, str) or len(lyrics) > 3000: raise ValueError("lyrics must be text of at most 3000 characters")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 10 <= seconds <= 240: raise ValueError("seconds must be 10-240")
    seed = req.get("seed"); bpm = req.get("bpm")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)): raise ValueError("seed must be an integer")
    if bpm is not None and (isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or not 40 <= bpm <= 200): raise ValueError("bpm must be 40-200")
    lyrics = lyrics.strip()
    return {"caption": caption, "lyrics": lyrics, "seconds": int(round(seconds)), "seed": seed, "bpm": int(bpm) if bpm else None, "instrumental": not lyrics}


def has_room(used_mib, max_used_mib): return isinstance(used_mib, int) and used_mib <= max_used_mib       # unknown usage means no: never guess on a shared GPU


def room_ok(used_mib, max_used_mib):
    """The gate used by the handlers: a limit of 0 switches the check off (this machine's own AMD GPU: no nvidia-smi, 96 GB shared); otherwise has_room."""
    return True if max_used_mib == 0 else has_room(used_mib, max_used_mib)


def token_ok(expected, given): return bool(expected) and isinstance(given, str) and hmac.compare_digest(expected, given)


def gpu_used_mib():
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL).stdout.strip().splitlines()
        return int(o[0].strip())
    except (OSError, ValueError, IndexError, subprocess.SubprocessError): return None


_MODELS = {}                                                                         # ACE_KEEP_LOADED=1: the loaded handlers stay here between songs (saves about 23 s a song on this machine)


def generate_audio(p, root, ck, out_dir):
    """The working song / library code of the 22 Nov audition (the same calls): turbo DiT + the 1.7B LM, thinking off. Returns the path of the wav. Frees the models afterwards unless ACE_KEEP_LOADED=1."""
    import torch                                                                    # imported here: validating a request never needs a GPU library
    from acestep.handler import AceStepHandler
    from acestep.llm_inference import LLMHandler
    from acestep.inference import GenerationParams, GenerationConfig, generate_music
    keep = os.environ.get("ACE_KEEP_LOADED") == "1"; dit = llm = None
    try:
        if keep and "m" in _MODELS: dit, llm = _MODELS["m"]
        else:
            dit = AceStepHandler(); dit.initialize_service(project_root=root, config_path="acestep-v15-turbo", device="cuda")
            llm = LLMHandler(); llm.initialize(checkpoint_dir=ck, lm_model_path="acestep-5Hz-lm-1.7B", backend="pt", device="cuda")
            if keep: _MODELS["m"] = (dit, llm)
        kw = {"caption": p["caption"], "lyrics": p["lyrics"] or "[Instrumental]", "instrumental": p["instrumental"], "duration": p["seconds"], "seed": p["seed"] if p["seed"] is not None else 7, "thinking": False}
        if p["bpm"]: kw["bpm"] = p["bpm"]
        r = generate_music(dit, llm, GenerationParams(**kw), GenerationConfig(batch_size=1, audio_format="wav", use_random_seed=False), save_dir=out_dir)
        if not (r.success and r.audios): raise RuntimeError("ACE-Step returned no audio")
        return r.audios[0]["path"]
    finally:
        if not keep:
            del dit, llm; gc.collect()
            try: torch.cuda.empty_cache()
            except Exception: pass                                                  # noqa: BLE001  (freeing is best effort)


class Handler(BaseHTTPRequestHandler):
    server_version = "acestep-service/1"
    def log_message(self, fmt, *a): sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % a)); sys.stderr.flush()

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def _auth(self):
        try: expected = open(os.environ["ACE_TOKEN_FILE"]).read().strip()
        except (KeyError, OSError): expected = ""
        if token_ok(expected, self.headers.get("X-Token")): return True
        self._send(401, {"error": "token"}); return False

    def do_GET(self):
        if self.path != "/health": return self._send(404, {"error": "not found"})
        if not self._auth(): return
        used = gpu_used_mib(); self._send(200, {"ok": True, "gpu_used_mib": used, "max_used_mib": MAX_USED_MIB, "room": room_ok(used, MAX_USED_MIB), "busy": LOCK.locked()})

    def do_POST(self):
        if self.path != "/generate": return self._send(404, {"error": "not found"})
        if not self._auth(): return
        try: p = validate(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 20000)) or b"null"))
        except (ValueError, json.JSONDecodeError) as e: return self._send(400, {"error": str(e)[:200]})
        if not LOCK.acquire(blocking=False): return self._send(409, {"error": "busy"})
        try:
            used = gpu_used_mib()
            if not room_ok(used, MAX_USED_MIB): return self._send(409, {"error": "gpu_busy", "gpu_used_mib": used, "max_used_mib": MAX_USED_MIB})
            t0 = time.time(); self.log_message("song: %ds %s", p["seconds"], "instrumental" if p["instrumental"] else "with vocals")
            with tempfile.TemporaryDirectory(dir=os.environ.get("ACE_OUT")) as d:
                path = generate_audio(p, os.environ["ACE_ROOT"], os.environ["ACE_CHECKPOINTS"], d)
                data = open(path, "rb").read()
            self.log_message("song done in %.1fs, %d bytes", time.time() - t0, len(data)); self._send(200, data, "audio/wav")
        except Exception as e:                                                      # noqa: BLE001  (the caller must always get an answer)
            self.log_message("song failed: %s: %s", type(e).__name__, str(e)[:200]); self._send(500, {"error": f"{type(e).__name__}: {str(e)[:200]}"})
        finally: LOCK.release()


def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler); print(f"acestep-service on :{PORT}, max GPU use {MAX_USED_MIB} MiB", flush=True)
    try: srv.serve_forever()
    except KeyboardInterrupt: pass


if __name__ == "__main__": main()
