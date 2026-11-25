"""Wan 2.2 I2V chained with Stable Video Infinity (SVI 2.0 PRO): EXPERIMENTAL, separate from wan.py (which the director path and takes.py use unchanged).
Each clip is conditioned on the ORIGINAL picture (anchor) plus the last latent frame(s) of the previous clip (motion), instead of a re-decoded last frame, so colour/noise errors do not accumulate.
Same two-job design as wan.py (high-noise expert, then low-noise expert); the low-noise job also saves its final latent, which is the next clip's `prev_samples`.
Needs on the box: the SVI HIGH/LOW LoRAs (fetch-svi.sh) and the one-file node WanImageToVideoSVIProLocal (svi-node.sh + ComfyUI restart)."""
import time

from . import comfy, guard, wan, wsprobe

MOTION_CAP = 490          # the owner's hard limit for any prompt sent to the 3090 (box resets); the graph-wide ceiling in guard is higher

SVI_NODE = "WanImageToVideoSVIProLocal"
SVI_HI = "SVI_v2_PRO_Wan2.2-I2V-A14B_HIGH_lora_rank_128_fp16.safetensors"
SVI_LO = "SVI_v2_PRO_Wan2.2-I2V-A14B_LOW_lora_rank_128_fp16.safetensors"


def _loaders(w, expert, svi_lora):
    wf = wan._loaders(w, expert, 0, 0)
    wf["21"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["20", 0], "lora_name": svi_lora, "strength_model": 1.0}}      # SVI on top of the speed LoRA
    wf["9"]["inputs"]["model"] = ["21", 0]
    return wf


def _cond(wf, w, shot, width, height, frames, motion_count, prev_name):
    """Prompt + anchor picture (encoded at the clip size) + optional previous latent -> SVI node. Returns the SVI node id."""
    wf["1000"] = {"class_type": "CLIPTextEncode", "inputs": {"clip": ["3", 0], "text": shot["prompt"]}}
    wf["1100"] = {"class_type": "LoadImage", "inputs": {"image": shot["image_name"]}}
    wf["1101"] = {"class_type": "ImageScale", "inputs": {"image": ["1100", 0], "upscale_method": "lanczos", "width": width, "height": height, "crop": "center"}}
    wf["1102"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["1101", 0], "vae": ["4", 0]}}
    inp = {"positive": ["1000", 0], "negative": ["5", 0], "length": frames, "anchor_samples": ["1102", 0], "motion_latent_count": motion_count}
    if prev_name:
        wf["1103"] = {"class_type": "LoadLatent", "inputs": {"latent": prev_name}}; inp["prev_samples"] = ["1103", 0]
    wf["1200"] = {"class_type": SVI_NODE, "inputs": inp}
    return "1200"


def hi_graph(w, shot, width, height, frames, motion_count, prev_name):
    wf = _loaders(w, "hi", SVI_HI); n = _cond(wf, w, shot, width, height, frames, motion_count, prev_name); steps = w["steps"]; half = steps // 2
    wf["2000"] = {"class_type": "KSamplerAdvanced", "inputs": {"model": ["9", 0], "add_noise": "enable", "noise_seed": shot["seed"], "steps": steps, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple",
                  "positive": [n, 0], "negative": [n, 1], "latent_image": [n, 2], "start_at_step": 0, "end_at_step": half, "return_with_leftover_noise": "enable"}}
    wf["2200"] = {"class_type": "SaveLatent", "inputs": {"samples": ["2000", 0], "filename_prefix": "latents/svi_hi"}}
    return wf


def lo_graph(w, shot, hi_name, width, height, frames, fps, motion_count, prev_name):
    wf = _loaders(w, "lo", SVI_LO); n = _cond(wf, w, shot, width, height, frames, motion_count, prev_name); steps = w["steps"]; half = steps // 2
    wf["2100"] = {"class_type": "LoadLatent", "inputs": {"latent": hi_name}}
    wf["3000"] = {"class_type": "KSamplerAdvanced", "inputs": {"model": ["9", 0], "add_noise": "disable", "noise_seed": 0, "steps": steps, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple",
                  "positive": [n, 0], "negative": [n, 1], "latent_image": ["2100", 0], "start_at_step": half, "end_at_step": 10000, "return_with_leftover_noise": "disable"}}
    wf["3200"] = {"class_type": "SaveLatent", "inputs": {"samples": ["3000", 0], "filename_prefix": "latents/svi_final"}}               # the next clip's prev_samples
    wf["4000"] = {"class_type": "VAEDecode", "inputs": {"samples": ["3000", 0], "vae": ["4", 0]}}
    wf["4100"] = {"class_type": "CreateVideo", "inputs": {"images": ["4000", 0], "fps": float(fps)}}
    wf["4200"] = {"class_type": "SaveVideo", "inputs": {"video": ["4100", 0], "filename_prefix": "img_video_svi", "format": "mp4", "codec": "h264"}}
    return wf


def overlap_frames(motion_count):
    """Frames at the start of a clip that replay the previous clip's end: the anchor frame + 4 per carried latent frame (measured: they match at PSNR 35-38; dropping them removes the jerk at the joins)."""
    return 1 + 4 * motion_count if motion_count else 0


def check(cfg, w):
    base = cfg["comfy"]["url"]
    try: comfy._call(base, f"/object_info/{SVI_NODE}")
    except Exception as e: raise comfy.ComfyError(f"the {SVI_NODE} node is not on the ComfyUI server (run svi-node.sh and restart ComfyUI): {e}")
    missing = [n for n in (SVI_HI, SVI_LO) if n not in comfy._combo(base, "LoraLoaderModelOnly", "lora_name")]
    if missing: raise comfy.ComfyError("SVI LoRAs not offered by the server: " + ", ".join(missing))


def last_frame(src, dst):
    import subprocess
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-0.12", "-i", str(src), "-update", "1", "-frames:v", "1", str(dst)], check=True); return dst


def chain(cfg, caps, anchor_png, motions, out_dir, size, log=lambda m: None, motion_count=1, tag="svi", seed=1000, refresh_every=0, prefix="clip", on_clip=None):
    """One clip per motion prompt, every clip anchored to `anchor_png`; with refresh_every=K the anchor becomes the last frame of the previous clip at clips K, 2K, ... (so the scene can move on). Returns the list of mp4 paths."""
    from pathlib import Path
    base, w, v = cfg["comfy"]["url"], cfg["wan"], caps["video"]; width, height = size; frames, fps = v["frames"], v["wan_fps"]; out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    check(cfg, w); comfy.wait_until_free(base, log=log)
    anchor = wan.upload(base, open(anchor_png, "rb").read(), f"{tag}_anchor.png"); prev = None; clips = []
    for k, motion in enumerate(motions):
        if refresh_every and k and k % refresh_every == 0:
            anchor = wan.upload(base, open(last_frame(clips[-1], out_dir / f"anchor{k}.png"), "rb").read(), f"{tag}_anchor{k}.png")
        t0 = time.time(); shot = {"prompt": guard.cut(motion, MOTION_CAP), "image_name": anchor, "seed": seed + k}; use_prev = prev if motion_count else None
        _, lat = wan.run_multi(base, hi_graph(w, shot, width, height, frames, motion_count, use_prev), w["timeout"]); hi = wan.upload(base, lat["2200"], f"{tag}_hi{k}.latent")
        vids, fin = wan.run_multi(base, lo_graph(w, shot, hi, width, height, frames, fps, motion_count, use_prev), w["timeout"])
        p = out_dir / f"{prefix}{k}.mp4"; p.write_bytes(vids["4200"]); clips.append(p); prev = wan.upload(base, fin["3200"], f"{tag}_final{k}.latent")
        log(f"svi clip {k + 1}/{len(motions)} {round(time.time() - t0, 1)}s")
        if on_clip: on_clip(k)
    return clips
