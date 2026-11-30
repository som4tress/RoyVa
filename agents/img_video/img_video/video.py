"""Animation stages for a finished image set: storyboard (local LLM) -> voice (CPU) || clips (3090) -> video (ffmpeg). Everything lands in <job>/video/.
Nothing here is specific to a topic: the pictures, captions and the model decide the content; capabilities.json and config.toml decide the numbers."""
import copy
import math
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, guard, music, voices, wan


def take_quality(cfg):
    """[director] take_quality (default on): the writer asks for natural real-time pace with everyone kept in frame, the first picture of every shot shows each photographed subject's face,
    the clips use the [takes] size/steps/LoRAs/pace, and no clip is slowed down (lines get the voice speed-up only)."""
    return bool((cfg.get("director") or {}).get("take_quality", True))


def wan_settings(cfg, caps, aspect, size):
    """(config for wan.animate, clip size): the [takes] section's size, steps, speed LoRAs and high-noise LoRA strength when it has them, else the director path's own [wan] values.
    The config is copied: the clip settings must not leak into the picture stages' cfg."""
    if not take_quality(cfg): return cfg, tuple(size)
    c = copy.deepcopy(cfg); t = cfg.get("takes") or {}
    if t.get("wan_steps"): c["wan"]["steps"] = int(t["wan_steps"])
    for k in ("lora_hi", "lora_lo", "max_batch_clips"):
        if t.get(k): c["wan"][k] = t[k]
    if t.get("hi_lora_strength"): c["wan"]["lora_hi_strength"] = float(t["hi_lora_strength"])
    wide = t.get("wan_width") and t.get("wan_height") and aspect == "16:9"       # the [takes] size is a 16:9 size: using it for a square or tall job
    size = (int(t["wan_width"]), int(t["wan_height"])) if wide else tuple(caps["video"]["sizes"][aspect]["wan"])      # stretched the picture into the clip and squeezed every face (2026-11-27)
    return c, size


def vdir(job):
    d = job.dir / "video"; d.mkdir(exist_ok=True); return d


def clip_seconds(caps):
    v = caps["video"]; return v["frames"] / v["wan_fps"]


def shots_for_seconds(caps, seconds):
    """How many shots make a video of about `seconds`: n shots last n * clip - (n - 1) * dissolve, so n = ceil((seconds - xf) / (clip - xf))."""
    xf = caps["padding"]["crossfade_seconds"]; return max(1, math.ceil((seconds - xf) / (clip_seconds(caps) - xf)))


def max_shots(cfg, caps, narrated):
    """The most shots a video may have so that it stays within [limits] max_video_seconds. A shot runs clip_seconds, or up to clip_seconds * max_slow when it is slowed to fit its voice, and shots overlap by the dissolve:
    n shots last n * per - (n - 1) * xf, so n <= (limit - xf) / (per - xf)."""
    xf = caps["padding"]["crossfade_seconds"]; per = clip_seconds(caps) * (caps["video"]["max_slow"] if narrated else 1.0)
    return max(1, int((cfg["limits"]["max_video_seconds"] - xf) / (per - xf)))


def rate_cap_args(durations, xf, max_bytes, narrated, audio_bps=160_000):
    """ffmpeg options that keep the final encode under `max_bytes` in ONE pass: crf 18 stays the quality target and -maxrate only bites on a long video (at crf 18 a 2-minute 720p video is 71.7 MB; Telegram takes 50 MB).
    The length is known before encoding: the shots minus the dissolves between them."""
    secs = max(1.0, sum(durations) - (len(durations) - 1) * xf)
    v_bps = max(150_000, int((max_bytes * 8 / secs - (audio_bps if narrated else 0)) * 0.93))
    return ["-maxrate", str(v_bps), "-bufsize", str(v_bps * 2)]


def fit_size(path, max_bytes, audio_bps=160_000):
    """Telegram refuses a bot upload over 50 MB, and the bridge skips such a file. A longer video at crf 18 is bigger (2 minutes at 720p: 71.7 MB), so when the file is over `max_bytes` its picture is re-encoded at the bitrate that fits (the sound is copied untouched).
    The clips are 576x320 pictures scaled up, so a few Mbit/s lose nothing visible. Returns True if it re-encoded."""
    path = Path(path)
    if path.stat().st_size <= max_bytes: return False
    secs = _dur(path); tmp = path.with_name(path.stem + ".fit.mp4"); log = str(path.with_name(path.stem + ".pass"))
    for share in (0.95, 0.85, 0.72):                                     # two passes at a slow preset (the old single pass at the default preset spent its bits unevenly: measured +0.3 dB for the same size); the encoder overshoots a little, so aim lower if the first try is still too big
        v_bps = max(150_000, int((max_bytes * 8 / secs - audio_bps) * share)); base = ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-c:v", "libx264", "-preset", "slow", "-threads", "4", "-pix_fmt", "yuv420p", "-b:v", str(v_bps), "-passlogfile", log]
        subprocess.run(base + ["-pass", "1", "-an", "-f", "null", "/dev/null"], check=True)
        subprocess.run(base + ["-pass", "2", "-c:a", "copy", "-movflags", "+faststart", str(tmp)], check=True)
        if tmp.stat().st_size <= max_bytes: break
    for x in path.parent.glob(path.stem + ".pass*"): x.unlink()
    tmp.replace(path); return True


def narration_budget(caps, genders=None, tempo_only=False):
    """Characters one narration line may have: the clip may be slowed by max_slow to fit a longer line, minus the lead-in and tail padding, times the measured speaking rate.
    `genders` names reference voices with a measured rate (capabilities tts_chars_per_second_voices): then the slowest of them sets it (the reference voices are slower than the default one).
    tempo_only: take quality never slows a clip down, so only the voice's speed-up (max_tempo) gives room."""
    v, p = caps["video"], caps["padding"]; rate = config.cap(caps, "tts_chars_per_second")
    known = [config.cap(caps, "tts_chars_per_second_voices", g) for g in (genders or []) if g in (caps.get("tts_chars_per_second_voices") or {})]
    if known: rate = min(known)
    room = v["max_tempo"] if tempo_only else v["max_slow"]
    return int((clip_seconds(caps) * room - p["lead_seconds"] - p["tail_seconds"]) * rate)


def storyboard(job, cfg, caps):
    """No model call: the director already wrote motion and narration for every shot (with the narration length budget). This only attaches the pictures and the sizes."""
    vdir(job); res, dr = job.read("result.json"), job.read("direction.json"); sz = caps["video"]["sizes"][job.state["request"]["aspect"]]
    narrated = job.read("plan.json").get("narrated", True)
    nars = dr.get("narrators") or []                                   # only when the request asked for several narrators: each shot then carries its speaker's reference recording and delivery settings
    refs = voices.require_refs(cfg, nars) if nars else {}; gender = {x["id"]: x["gender"] for x in nars}
    def own_voice(s):
        if not nars: return {}
        ex, cf = voices.emotion_params(cfg.get("emotions"), s.get("emotion"), cfg["voice"]["exaggeration"], cfg["voice"]["cfg_weight"])
        return {"speaker": s.get("speaker"), "voice_ref": refs[gender.get(s.get("speaker"), nars[0]["gender"])], "exaggeration": ex, "cfg_weight": cf}
    track = None
    if dr.get("music"):                                                 # background music: a song generated for this video ([music] generate, the local ACE-Step service), else a library track by mood; mixed under the voices at the end
        mc = cfg.get("music") or {}; n = len(dr.get("shots") or [])
        secs = n * clip_seconds(caps) * (caps["video"]["max_slow"] if narrated else 1.0)              # the longest the video can be (a narrated clip may be slowed); a shorter video cuts the song
        track = music.make(cfg, dr["music"]["mood"], dr["music"].get("lyrics", ""), secs, vdir(job), job.log, fallback=lambda mood: music.choose(cfg, {"mood": mood}))
        if track: track = {"id": track["id"], "path": track["path"], "mood": track.get("mood", dr["music"]["mood"]), "source": track.get("source", "generated" if track.get("generated") else ""), "level_lufs": float(mc.get("level_lufs", -26.0)) if narrated else float(mc.get("solo_lufs", -16.0)), "duck": bool(mc.get("duck", True))}
        else: job.log("  music: no song and no track of the library fits the mood; the video has no music")
    job.write("video/storyboard.json", {"title": res["title"], "narrated": narrated, "narration_char_budget": narration_budget(caps, [x["gender"] for x in nars], tempo_only=take_quality(cfg)), "clip_seconds": round(clip_seconds(caps), 2), "wan": sz["wan"], "out": sz["out"],
        **({"narrators": nars} if nars else {}), **({"music": track} if track else {}),
        "shots": [{"i": i, "image": im["path"], "topic": im["topic"], "motion": s["motion"], "narration": s.get("narration", ""), **own_voice(s)} for i, (im, s) in enumerate(zip(res["images"], dr["shots"]), 1)]})


def voice(job, cfg, caps):
    py = os.path.expanduser(cfg["tts"]["python"]); sb = vdir(job) / "storyboard.json"
    r = subprocess.run([py, str(Path(__file__).with_name("voice_worker.py")), str(sb), str(cfg["voice"]["exaggeration"]), str(cfg["voice"]["cfg_weight"])], capture_output=True, text=True)
    (vdir(job) / "voice.log").write_text(r.stdout + r.stderr)
    if r.returncode != 0: raise RuntimeError("voice failed: " + (r.stderr or r.stdout)[-300:])


def clips(job, cfg, caps):
    with guard.gpu_lock(log=job.log): _clips(job, cfg, caps)


def _clips(job, cfg, caps):
    """Every shot is animated as its own clip, all of them in one batch. With take quality on, the clips use the [takes] size/steps/LoRAs and video/takes.json records the shots as singleton takes
    (skip=0: no clip replays another's end), which is what the assembly reads."""
    sb = job.read("video/storyboard.json"); d = vdir(job)
    if not take_quality(cfg):
        T = wan.animate(cfg, caps, [{"i": s["i"], "image": s["image"], "motion": s["motion"]} for s in sb["shots"]], tuple(sb["wan"]), job.id[-14:].replace("-", ""), lambda i: d / f"clip{i}.mp4", job.log)
        job.write("video/clips_timing.json", T); job.log("  clips: " + ", ".join(f"{k} {v}s" for k, v in T.items())); return
    c2, size = wan_settings(cfg, caps, job.state["request"]["aspect"], sb["wan"])
    T = wan.animate(c2, caps, [{"i": s["i"], "image": s["image"], "motion": s["motion"]} for s in sb["shots"]], size, job.id[-12:].replace("-", ""), lambda i: d / f"clip{i}.mp4", job.log)
    job.write("video/takes.json", {"groups": [[s["i"]] for s in sb["shots"]], "skip": 0}); job.write("video/clips_timing.json", T)


def _dur(f): return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)]).decode().strip())


def xfade_filter(durations, xf, audio=True):
    """Filter graph that cross-dissolves N inputs (picture xfade, sound acrossfade). Returns (filter string, last video label, last audio label)."""
    vf, af = [], []; acc = durations[0]; vl, al = "0:v", "0:a"
    for k in range(1, len(durations)):
        vo, ao = f"v{k}", f"a{k}"
        vf.append(f"[{vl}][{k}:v]xfade=transition=fade:duration={xf}:offset={acc - xf:.3f}[{vo}]")
        if audio: af.append(f"[{al}][{k}:a]acrossfade=d={xf}[{ao}]")
        acc += durations[k] - xf; vl, al = vo, ao
    return ";".join(vf + af), vl, al


def mix_music(video_path, music_path, out_path, narrated, level_lufs, duck=True):
    """The video with a background track under it: the track is looped or cut to the video's length, set to `level_lufs`, faded in (2 s) and out (3 s); under narration it is also ducked by the voice (sidechain compression),
    so it drops while someone speaks and comes back in the gaps. The picture is copied untouched; the voice keeps the loudness its segments already have."""
    dur = _dur(video_path); fo = max(0.0, dur - 3.0)
    mu = f"[1:a]aloop=loop=-1:size=2000000000,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,loudnorm=I={level_lufs}:TP=-1.5:LRA=11,afade=t=in:d=2,afade=t=out:st={fo:.3f}:d=3"
    if narrated and duck: fg = f"{mu}[mu];[0:a]asplit=2[vo][sc];[mu][sc]sidechaincompress=threshold=0.02:ratio=10:attack=30:release=600[dk];[vo][dk]amix=inputs=2:duration=first:normalize=0[a]"
    elif narrated: fg = f"{mu}[mu];[0:a][mu]amix=inputs=2:duration=first:normalize=0[a]"
    else: fg = f"{mu}[a]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video_path), "-i", str(music_path), "-filter_complex", fg, "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-t", f"{dur:.3f}", str(out_path)], check=True)


def assemble(job, cfg, caps):
    sb = job.read("video/storyboard.json"); d = vdir(job); v, pad = caps["video"], caps["padding"]; ow, oh = sb["out"]; lead = int(pad["lead_seconds"] * 1000); report = []
    if take_quality(cfg) and (d / "takes.json").is_file(): return _assemble_takes(job, cfg, caps, sb, d)

    narrated = sb.get("narrated", True)

    def seg_silent(s):                                              # a video without a voice: each clip at its natural speed, smoothed to the output frame rate, no audio track
        i = s["i"]; c = _dur(d / f"clip{i}.mp4"); out = d / f"seg{i}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(d / f"clip{i}.mp4"), "-vf", f"minterpolate=fps={v['out_fps']}:mi_mode=mci:mc_mode=aobmc:vsbmc=1,scale={ow}:{oh}:flags=lanczos", "-an",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(out)], check=True)
        return {"shot": i, "clip_s": round(c, 2), "slow": 1.0, "line_cut": False, "seg": out}

    def seg(s):
        if not narrated: return seg_silent(s)
        i = s["i"]; c = _dur(d / f"clip{i}.mp4"); a = _dur(d / f"say{i}.wav"); need = a + pad["lead_seconds"] + pad["tail_seconds"]
        slow = min(v["max_slow"], max(1.0, need / c)); total = c * slow; tempo = min(v["max_tempo"], max(1.0, need / total))          # slow the picture first, then speed the voice up slightly, never cut a line
        vf = f"setpts={slow:.4f}*PTS,minterpolate=fps={v['out_fps']}:mi_mode=mci:mc_mode=aobmc:vsbmc=1,scale={ow}:{oh}:flags=lanczos"
        af = f"atempo={tempo:.3f},adelay={lead}|{lead},loudnorm=I=-16:TP=-1.5:LRA=11,apad=whole_dur={total:.3f}"
        out = d / f"seg{i}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(d / f"clip{i}.mp4"), "-i", str(d / f"say{i}.wav"), "-filter_complex", f"[0:v]{vf}[v];[1:a]{af}[a]", "-map", "[v]", "-map", "[a]", "-t", f"{total:.3f}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", str(out)], check=True)
        return {"shot": i, "clip_s": round(c, 2), "audio_s": round(a, 2), "slow": round(slow, 3), "tempo": round(tempo, 3), "line_cut": (a / tempo + pad["lead_seconds"]) > total + 0.01, "seg": out}
    with ThreadPoolExecutor(10) as ex: report = list(ex.map(seg, sb["shots"]))
    segs = [r["seg"] for r in report]; fg, vl, al = xfade_filter([_dur(p) for p in segs], pad["crossfade_seconds"], audio=narrated); out = d / "video.mp4"
    if len(segs) == 1: subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(segs[0]), "-c", "copy", "-movflags", "+faststart", str(out)], check=True)
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-y", *[x for p in segs for x in ("-i", str(p))], "-filter_complex", fg, "-map", f"[{vl}]", *(["-map", f"[{al}]"] if narrated else []), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
                        *rate_cap_args([_dur(p) for p in segs], pad["crossfade_seconds"], int(cfg["limits"]["max_video_mb"] * 1024 * 1024), narrated),
                        *(["-c:a", "aac", "-b:a", "160k"] if narrated else ["-an"]), "-movflags", "+faststart", str(out)], check=True)
    if sb.get("music") and Path(sb["music"]["path"]).is_file():          # the optional background music, mixed under the voices
        mixed = d / "video_music.mp4"; mix_music(out, Path(sb["music"]["path"]), mixed, narrated, sb["music"]["level_lufs"], sb["music"].get("duck", True)); mixed.replace(out)
    before = out.stat().st_size
    if fit_size(out, int(cfg["limits"]["max_video_mb"] * 1024 * 1024)): job.log(f"  video file {before / 1e6:.1f} MB is over the {cfg['limits']['max_video_mb']} MB upload limit: re-encoded to {out.stat().st_size / 1e6:.1f} MB")
    cut = [r["shot"] for r in report if r["line_cut"]]
    if cut: job.log(f"  WARNING: narration of shot(s) {cut} runs past its clip and was cut")
    job.write("video.json", {"path": str(out), "seconds": round(_dur(out), 1), "mb": round(out.stat().st_size / 1e6, 1), "title": sb["title"], "cut_lines": cut, **({"music": sb["music"]["id"]} if sb.get("music") else {}),
                             "shots": [{k: v2 for k, v2 in r.items() if k != "seg"} for r in report]})


def line_starts(clip_durs, audio_durs, lead, tail):
    """When each line starts: at its clip's start plus the lead-in, but never before the previous line has ended."""
    starts, t, prev_end = [], 0.0, 0.0
    for c, a in zip(clip_durs, audio_durs):
        s = max(t + lead, prev_end + tail if starts else 0.0); starts.append(round(s, 3)); prev_end = s + a; t += c
    return starts


FLOW_GAP, FLOW_AHEAD = 0.25, 3.0       # seconds: the pause between two lines, and how far a line may start before its own shot


def flow_starts(clip_durs, audio_durs, lead, tempo=1.0, gap=FLOW_GAP, ahead=FLOW_AHEAD):
    """When each line starts so that the voice FLOWS: a line follows the previous one after a short breath (`gap`), not at its own shot's start, so that short lines no longer leave seconds of silence
    (the news videos of 2026-11-29 were 40% silent and the one-minute tale 45%: every line sat at its own shot). It never starts more than `ahead` seconds before its own shot, so the voice stays with the picture;
    the first line starts `lead` into its shot. A line with no audio (0 s) gets None."""
    starts, shot_t, prev_end = [], 0.0, None
    for c, a in zip(clip_durs, audio_durs):
        if a > 0:
            s = shot_t + lead if prev_end is None else max(prev_end + gap, shot_t - ahead)
            starts.append(round(s, 3)); prev_end = s + a / tempo
        else: starts.append(None)
        shot_t += c
    return starts


def audio_graph(starts, ducked=False, tempos=None):
    ms = [f"[{k}:a]atempo={(tempos[k - 1] if tempos else 1.0):.3f},adelay={int(round(s * 1000))}|{int(round(s * 1000))},loudnorm=I=-16:TP=-1.5:LRA=11[a{k}]" for k, s in enumerate(starts, 1)]
    return ";".join(ms) + ";" + "".join(f"[a{k}]" for k in range(1, len(starts) + 1)) + f"amix=inputs={len(starts)}:duration=longest:normalize=0[a]"


def join_filter(n, frames, fps, skip):
    """ffmpeg filter that fades n clips of `frames` frames into one, each fade across the `skip` overlap frames (None for one clip)."""
    if n < 2: return None
    parts, length = [], frames
    for k in range(1, n):
        a = "[0:v]" if k == 1 else f"[x{k - 1}]"; parts.append(f"{a}[{k}:v]xfade=transition=fade:duration={skip / fps}:offset={(length - skip) / fps}[x{k}]"); length += frames - skip
    return ";".join(parts)


def nominal_durs(n, frames, fps, skip): return [frames / fps] + [(frames - skip) / fps] * (n - 1)


def overlap_join(clips, dst, frames, fps, skip):
    g = join_filter(len(clips), frames, fps, skip)
    subprocess.run(["ffmpeg", "-v", "error", "-y", *[x for c in clips for x in ("-i", str(c))], "-filter_complex", g, "-map", f"[x{len(clips) - 1}]", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "12", "-preset", "fast", str(dst)], check=True)


def _smooth(src, dst, caps, ow, oh):
    """A clip at its natural speed, smoothed to the output frame rate and scaled to the output size, without sound."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"minterpolate=fps={caps['video']['out_fps']}:mi_mode=mci:mc_mode=aobmc:vsbmc=1,scale={ow}:{oh}:flags=lanczos", "-an",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(dst)], check=True)


def _assemble_takes(job, cfg, caps, sb, d):
    """The video with take quality on: the takes (one shot each) are joined by the usual crossfade, nothing is slowed down; each line starts at its shot's start
    plus the lead-in (never before the previous line ended) and is sped up at most max_tempo; then the music."""
    v, pad = caps["video"], caps["padding"]; ow, oh = sb["out"]; tk = job.read("video/takes.json"); groups, skip = tk["groups"], int(tk.get("skip") or 0)
    narrated = sb.get("narrated", True); xf = pad["crossfade_seconds"]; segs, shot_durs = [], []
    for g in groups:
        clips = [d / f"clip{i}.mp4" for i in g]; src = clips[0]; o = d / f"take{g[0]}.mp4"
        if len(g) > 1 and skip:
            src = d / f"take{g[0]}_join.mp4"; overlap_join(clips, src, v["frames"], v["wan_fps"], skip); ds = nominal_durs(len(g), v["frames"], v["wan_fps"], skip)
        elif len(g) > 1:                                                     # last-frame chaining: the clips follow each other without an overlap
            (d / f"take{g[0]}.txt").write_text("".join(f"file '{c.name}'\n" for c in clips)); src = d / f"take{g[0]}_join.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(d / f"take{g[0]}.txt"), "-c", "copy", str(src)], check=True); ds = [_dur(c) for c in clips]
        else: ds = [_dur(src)]
        _smooth(src, o, caps, ow, oh); segs.append(o); shot_durs.append(list(ds))
    for k in range(len(shot_durs) - 1): shot_durs[k][-1] -= xf                    # the crossfade into the next take eats the end of this take's last shot
    durs = [x for ds in shot_durs for x in ds]; silent = d / "silent.mp4"
    if len(segs) == 1: shutil.copyfile(segs[0], silent)
    else:
        fg, vl, _ = xfade_filter([_dur(p) for p in segs], xf, audio=False)
        subprocess.run(["ffmpeg", "-v", "error", "-y", *[x for p in segs for x in ("-i", str(p))], "-filter_complex", fg, "-map", f"[{vl}]", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(silent)], check=True)
    out = d / "video.mp4"; cut = []
    ids = [s["i"] for s in sb["shots"] if narrated and s.get("narration") and (d / f"say{s['i']}.wav").is_file()]
    if ids:
        adur = [(_dur(d / f"say{i}.wav") if i in ids else 0.0) for i in range(1, len(durs) + 1)]; use = [i - 1 for i in ids]; vlen = _dur(silent)
        tempo = 1.0; starts = flow_starts(durs, adur, pad["lead_seconds"], tempo)
        end = max(starts[k] + adur[k] / tempo for k in use)
        if end > vlen - 0.3:                                               # the voice would run past the picture: speak a little faster (never above max_tempo), so the last line is finished, not cut off
            tempo = min(v["max_tempo"], end / max(1.0, vlen - 0.3)); starts = flow_starts(durs, adur, pad["lead_seconds"], tempo)
        tempos = [tempo for _ in use]
        cut = [k + 1 for k in use if starts[k] + adur[k] / tempo > vlen - 0.1]                  # a line that still ends after the picture (reported; the next shot's lines were already moved up)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(silent), *[x for k in use for x in ("-i", str(d / f"say{k + 1}.wav"))], "-filter_complex", audio_graph([starts[k] for k in use], tempos=tempos), "-map", "0:v", "-map", "[a]",
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-t", f"{_dur(silent):.3f}", "-movflags", "+faststart", str(out)], check=True)
    else: shutil.copyfile(silent, out)
    if sb.get("music") and Path(sb["music"]["path"]).is_file():
        mixed = d / "video_music.mp4"; mix_music(out, Path(sb["music"]["path"]), mixed, bool(ids), sb["music"]["level_lufs"], sb["music"].get("duck", True)); mixed.replace(out)
    before = out.stat().st_size
    if fit_size(out, int(cfg["limits"]["max_video_mb"] * 1024 * 1024)): job.log(f"  video file {before / 1e6:.1f} MB is over the {cfg['limits']['max_video_mb']} MB upload limit: re-encoded to {out.stat().st_size / 1e6:.1f} MB")
    if cut: job.log(f"  note: the line(s) of shot(s) {cut} run into the next shot")
    job.write("video.json", {"path": str(out), "seconds": round(_dur(out), 1), "mb": round(out.stat().st_size / 1e6, 1), "title": sb["title"], "cut_lines": cut, **({"music": sb["music"]["id"]} if sb.get("music") else {}),
                             "takes": groups, "chained": bool(skip) or any(len(g) > 1 for g in groups)})
