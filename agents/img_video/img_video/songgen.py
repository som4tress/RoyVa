"""The agent's client for the ACE-Step music service (scripts/local/acestep-rocm, a container on the owner's machine). The address comes from config only (the comfy host and [music] service_port, or [music] service_url),
and the caller holds the shared GPU lock. Any failure is a SongError; the caller then uses the local library."""
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


class SongError(Exception): pass


def base_url(cfg):
    m = cfg.get("music") or {}
    if m.get("service_url"): return str(m["service_url"]).rstrip("/")
    host = urllib.parse.urlparse(cfg["comfy"]["url"]).hostname
    return f"http://{host}:{int(m.get('service_port', 8199))}"


def generate(cfg, caption, lyrics, seconds, dst, log=lambda m: None, seed=None, bpm=None):
    """Ask the service for a song of about `seconds` seconds (instrumental when `lyrics` is empty) and write the wav to `dst`."""
    m = cfg.get("music") or {}; body = {"caption": caption, "lyrics": lyrics or "", "seconds": max(10, min(240, int(round(seconds))))}
    if seed is not None: body["seed"] = int(seed)
    if bpm: body["bpm"] = int(bpm)                                                     # the tempo the director chose (the service accepts 40-200); without it the model picks one
    req = urllib.request.Request(base_url(cfg) + "/generate", data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "X-Token": str(m.get("service_token") or "")})
    try:
        with urllib.request.urlopen(req, timeout=float(m.get("service_timeout", 300))) as r: data = r.read()
    except urllib.error.HTTPError as e:
        try: why = json.loads(e.read() or b"{}").get("error") or e.reason
        except (ValueError, OSError): why = e.reason
        raise SongError({409: "the GPU is busy"}.get(e.code, f"the music service said {e.code}: {str(why)[:100]}") if e.code != 409 else f"the GPU is busy ({why})")
    except (urllib.error.URLError, OSError, TimeoutError) as e: raise SongError(f"the music service is not reachable: {str(e)[:100]}")
    if len(data) < 1000 and not data.startswith(b"RIFF"): raise SongError("the music service returned no audio")
    dst = Path(dst); dst.write_bytes(data); return dst
