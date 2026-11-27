"""Animation stages for a finished image set: storyboard (local LLM) -> voice (CPU) || clips (3090) -> video (ffmpeg). Everything lands in <job>/video/.
Nothing here is specific to a topic: the pictures, captions and the model decide the content; capabilities.json and config.toml decide the numbers."""
import math
import json
import re
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, guard, music, voices, wan


CHAIN_VALUES = ("off", "auto", "svi", "frame")
MAX_TAKE = 8          # most shots chained into one take: measured without decay over 8 SVI clips (12 not measured yet)


def chain_setting(cfg):
    """[director] chain: "off" (default: every shot is its own picture and clip, joined by crossfades, as before), or how shots the director marks as continuing are chained into one take: "auto" (SVI when the box has it, else
    last-frame chaining), "svi" or "frame". When on, the clips also use the [takes] clip size, steps and LoRAs, and no clip is slowed down (lines get the voice speed-up only)."""
    m = (cfg.get("director") or {}).get("chain") or "off"
    if m not in CHAIN_VALUES: raise ValueError(f"[director] chain must be one of {', '.join(CHAIN_VALUES)}, not {m!r}")
    return m


def chained(cfg): return chain_setting(cfg) != "off"


LINE_SAFETY = 1.10      # a line's spoken length is estimated from its characters and the voice's measured rate; 10% more frames than that (the voice can also speed up 15%)


def line_frames(caps, text, gender="", lead=0.0, hand_over=0.0):
    """Frames for a clip that only has to cover its narration line (take quality, stitched): the estimated speech + the gap (+ the lead-in before the first line, + the crossfade into the next shot), rounded up to
    Wan's 4n+1 frames, at least 33 (2 s), at most the full clip. A clip without a line keeps the full length."""
    v = caps["video"]; rate = config.cap(caps, "tts_chars_per_second")
    if gender and gender in (caps.get("tts_chars_per_second_voices") or {}): rate = config.cap(caps, "tts_chars_per_second_voices", gender)
    need = len(" ".join(str(text).split())) / rate * LINE_SAFETY + STITCH_GAP + lead + hand_over
    n = math.ceil(need * v["wan_fps"]); n = n + (1 - n) % 4                          # 4n+1
    return max(33, min(v["frames"], n))


def take_quality(cfg):
    """[director] take_quality (default on): what chaining brought, without the chaining. The writer asks for natural real-time pace with everyone kept in frame, the first picture of every take (every shot when nothing
    is chained) shows each photographed subject's face, the clips use the [takes] size/steps/LoRAs/pace, and no clip is slowed down (lines get the voice speed-up only). Always on when chain is on."""
    return chained(cfg) or bool((cfg.get("director") or {}).get("take_quality", True))


def take_groups(flags):
    """[[shot numbers]] (1-based): a shot whose flag is set continues the take before it, up to MAX_TAKE shots per take."""
    groups = []
    for i, f in enumerate(flags, 1):
        if f and groups and len(groups[-1]) < MAX_TAKE: groups[-1].append(i)
        else: groups.append([i])
    return groups


def wan_settings(cfg, caps, aspect, size):
    """(config, clip size) for the director's clips: its own [wan] values, or with chaining on the [takes] ones (832x480, 4 steps, the 1022 LoRAs, the high-noise strength)."""
    if not take_quality(cfg): return cfg, tuple(size)
    from . import takes
    return takes.wan_cfg(cfg, caps, aspect)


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
    secs = _dur(path); tmp = path.with_name(path.stem + ".fit.mp4")
    for share in (0.93, 0.80, 0.65):                                     # the encoder overshoots its target a little: aim lower if the first try is still too big
        v_bps = max(150_000, int((max_bytes * 8 / secs - audio_bps) * share))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-b:v", str(v_bps), "-maxrate", str(int(v_bps * 1.3)), "-bufsize", str(v_bps * 2),
                        "-c:a", "copy", "-movflags", "+faststart", str(tmp)], check=True)
        if tmp.stat().st_size <= max_bytes: break
    tmp.replace(path); return True


MIN_TEMPO = 0.92      # a line may be spoken this much slower to fill its clip (barely audible); shorter lines leave a pause after them rather than a shorter video
STITCH_GAP = 0.15     # seconds of silence between two lines when the clips are stitched to the narration (take quality)


def narration_budget(caps, genders=None, tempo_only=False, stitched=False):
    """Characters one narration line may have: the clip may be slowed by max_slow to fit a longer line, minus the lead-in and tail padding, times the measured speaking rate. The rate is the default voice's unless
    tempo_only: the clip is chained to the next and is never slowed: only the voice's speed-up (max_tempo) gives room.
    `genders` names reference voices with a measured rate (capabilities tts_chars_per_second_voices): then the slowest of them sets it (the reference voices are slower than the default one)."""
    v, p = caps["video"], caps["padding"]; rate = config.cap(caps, "tts_chars_per_second")
    known = [config.cap(caps, "tts_chars_per_second_voices", g) for g in (genders or []) if g in (caps.get("tts_chars_per_second_voices") or {})]
    if known: rate = min(known)
    if stitched: return int((clip_seconds(caps) * v["max_tempo"] - STITCH_GAP) * rate)          # each shot plays as long as its line: no lead-in or tail pause per shot, only the voice speed-up limits the line
    room = v["max_tempo"] if tempo_only else v["max_slow"]
    return int((clip_seconds(caps) * room - p["lead_seconds"] - p["tail_seconds"]) * rate)


def clip_text(cfg, s):
    """What Wan is told for one clip: the shot's motion and, with take quality, the same look line its picture used (each character's clothes and details), so that moving hands, faces and clothes keep them (measured 2026-11-26: gloves in 13/13 pictures, lost mid-clip in 7/13 clips)."""
    look = re.sub(r"\s*\([^)]*reference image[^)]*\)", "", (s.get("cast_line") or "")).strip()           # "(left in reference image 1)" means nothing to the clip model
    return f"{s['motion'].rstrip()} {look}" if look and take_quality(cfg) else s["motion"]


def storyboard(job, cfg, caps, defer_music=False):
    """No model call: the director already wrote motion and narration for every shot (with the narration length budget). This only attaches the pictures and the sizes.
    defer_music: the song is not made here but planned ("music_plan") and made by music_track() in parallel with the clips (take quality)."""
    vdir(job); res, dr = job.read("result.json"), job.read("direction.json"); sz = caps["video"]["sizes"][job.state["request"]["aspect"]]
    narrated = job.read("plan.json").get("narrated", True)
    nars = dr.get("narrators") or []                                   # only when the request asked for several narrators: each shot then carries its speaker's reference recording and delivery settings
    refs = voices.require_refs(cfg, nars) if nars else {}; gender = {x["id"]: x["gender"] for x in nars}
    def own_voice(s):
        if not nars: return {}
        ex, cf = voices.emotion_params(cfg.get("emotions"), s.get("emotion"), cfg["voice"]["exaggeration"], cfg["voice"]["cfg_weight"])
        return {"speaker": s.get("speaker"), "voice_ref": refs[gender.get(s.get("speaker"), nars[0]["gender"])], "exaggeration": ex, "cfg_weight": cf}
    base = {"title": res["title"], "narrated": narrated, "narration_char_budget": narration_budget(caps, [x["gender"] for x in nars], stitched=take_quality(cfg)), "clip_seconds": round(clip_seconds(caps), 2), "wan": sz["wan"], "out": sz["out"],
            **({"narrators": nars} if nars else {}),
            "shots": [{"i": i, "image": im["path"], "topic": im["topic"], "motion": clip_text(cfg, s), "narration": s.get("narration", ""), **own_voice(s), **({"continues": True} if s.get("continues") else {})} for i, (im, s) in enumerate(zip(res["images"], dr["shots"]), 1)]}
    track = None
    if dr.get("music"):                                                 # background music: a song generated for this video ([music] generate, the local ACE-Step service), else a library track by mood; mixed under the voices at the end
        n = len(dr.get("shots") or []); secs = n * clip_seconds(caps) * (caps["video"]["max_slow"] if narrated else 1.0)              # the longest the video can be (a narrated clip may be slowed); a shorter video cuts the song
        plan = {"mood": dr["music"]["mood"], "lyrics": dr["music"].get("lyrics", ""), "seconds": round(secs, 1), "narrated": narrated, **({"bpm": dr["music"]["bpm"]} if dr["music"].get("bpm") else {})}
        if defer_music: job.write("video/storyboard.json", {**base, "music_plan": plan}); return
        track = _make_track(job, cfg, plan)
    job.write("video/storyboard.json", {**base, **({"music": track} if track else {})})


def _make_track(job, cfg, plan):
    """The song for a music plan: generated by the local service, else a library track by mood; None when nothing fits. Shaped for the mix (id, path, level, duck)."""
    mc = cfg.get("music") or {}
    track = music.make(cfg, plan["mood"], plan.get("lyrics", ""), plan["seconds"], vdir(job), job.log, fallback=lambda mood: music.choose(cfg, {"mood": mood}), bpm=plan.get("bpm"))
    if not track: job.log("  music: no song and no track of the library fits the mood; the video has no music"); return None
    return {"id": track["id"], "path": track["path"], "mood": track.get("mood", plan["mood"]), "source": track.get("source", "generated" if track.get("generated") else ""),
            "level_lufs": float(mc.get("level_lufs", -26.0)) if plan["narrated"] else float(mc.get("solo_lufs", -16.0)), "duck": bool(mc.get("duck", True))}


def music_track(job, cfg, caps):
    """The deferred song ([director] take_quality): made while the 3090 renders the clips, written to video/music.json for the assembly."""
    plan = job.read("video/storyboard.json").get("music_plan")
    job.write("video/music.json", {"music": _make_track(job, cfg, plan) if plan else None})


def sb_music(job, sb):
    """The track the assembly mixes: the storyboard's own, else the one made in parallel (video/music.json), else None."""
    if sb.get("music"): return sb["music"]
    f = vdir(job) / "music.json"
    return (job.read("video/music.json") or {}).get("music") if f.is_file() else None


def voice(job, cfg, caps):
    py = os.path.expanduser(cfg["tts"]["python"]); sb = vdir(job) / "storyboard.json"
    r = subprocess.run([py, str(Path(__file__).with_name("voice_worker.py")), str(sb), str(cfg["voice"]["exaggeration"]), str(cfg["voice"]["cfg_weight"])], capture_output=True, text=True)
    (vdir(job) / "voice.log").write_text(r.stdout + r.stderr)
    if r.returncode != 0: raise RuntimeError("voice failed: " + (r.stderr or r.stdout)[-300:])


def clips(job, cfg, caps):
    with guard.gpu_lock(log=job.log): _clips(job, cfg, caps)


def _clips(job, cfg, caps):
    sb = job.read("video/storyboard.json"); d = vdir(job)
    if take_quality(cfg): return _chained_clips(job, cfg, caps, sb, d)          # with nothing chained: every shot a single clip, all in one batch, at the take settings
    T = wan.animate(cfg, caps, [{"i": s["i"], "image": s["image"], "motion": s["motion"]} for s in sb["shots"]], tuple(sb["wan"]), job.id[-14:].replace("-", ""), lambda i: d / f"clip{i}.mp4", job.log)
    job.write("video/clips_timing.json", T); job.log("  clips: " + ", ".join(f"{k} {v}s" for k, v in T.items()))


def _chained_clips(job, cfg, caps, sb, d):
    """Shots that continue the one before form a take: its clips are chained from the take's first picture (SVI, else last-frame), so the take has no cut. A take of one shot is a plain clip, all of them in one batch.
    Writes clip{i}.mp4 for every shot and video/takes.json ({"groups", "skip"}: the frames at the start of a chained clip that replay the previous clip's end)."""
    from . import takes
    by = {s["i"]: s for s in sb["shots"]}; groups = take_groups([bool(s.get("continues")) and chained(cfg) for s in sb["shots"]]); aspect = job.state["request"]["aspect"]
    c2, size = wan_settings(cfg, caps, aspect, sb["wan"]); tag = job.id[-12:].replace("-", ""); T = {}; skip = 0
    singles = [g[0] for g in groups if len(g) == 1]; multi = [g for g in groups if len(g) > 1]
    job.log(f"  takes: {len(groups)} ({len(multi)} chained: " + ", ".join(f"shots {g[0]}-{g[-1]}" for g in multi) + ")" if multi else f"  takes: {len(groups)}, none chained")
    gender = {x["id"]: x["gender"] for x in sb.get("narrators") or []}; xf = caps["padding"]["crossfade_seconds"]
    lined = [i for i in singles if sb.get("narrated", True) and by[i].get("narration")]; first = min(lined) if lined else None
    fit = bool((cfg.get("takes") or {}).get("fit_clips_to_lines", False))          # off: 2026-11-26 the estimate under-measured a slower voice; 12 of 13 lines overran their clips and a 60 s request came out at 29 s
    frames = {} if not fit else {i: line_frames(caps, by[i]["narration"], gender.get(by[i].get("speaker"), ""), caps["padding"]["lead_seconds"] if i == first else 0.0, xf if i != max(by) else 0.0) for i in lined}       # rendered only as long as its line needs
    if frames: job.log("  clip lengths (frames) fitted to the lines: " + ", ".join(f"{i}:{f}" for i, f in sorted(frames.items())))
    if singles: T = wan.animate(c2, caps, [{"i": i, "image": by[i]["image"], "motion": by[i]["motion"], **({"frames": frames[i]} if i in frames else {})} for i in singles], size, tag, lambda i: d / f"clip{i}.mp4", job.log)
    if multi:
        cd = d / "chain"; cd.mkdir(exist_ok=True)
        plan = {"takes": [{"segments": len(g)} for g in multi], "motions": [by[i]["motion"] for g in multi for i in g]}
        out = takes.chain(cfg, caps, plan, {t: Path(by[g[0]]["image"]) for t, g in enumerate(multi)}, cd, job.log, tag=tag, aspect=aspect, mode=chain_setting(cfg))
        skip = out.skip
        for t, g in enumerate(multi):
            for k, i in enumerate(g): shutil.copyfile(out[t][k], d / f"clip{i}.mp4")
    job.write("video/takes.json", {"groups": groups, "skip": skip}); job.write("video/clips_timing.json", T)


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
    sbm = sb_music(job, sb)
    if sbm and Path(sbm["path"]).is_file():          # the optional background music, mixed under the voices
        mixed = d / "video_music.mp4"; mix_music(out, Path(sbm["path"]), mixed, narrated, sbm["level_lufs"], sbm.get("duck", True)); mixed.replace(out)
    before = out.stat().st_size
    if fit_size(out, int(cfg["limits"]["max_video_mb"] * 1024 * 1024)): job.log(f"  video file {before / 1e6:.1f} MB is over the {cfg['limits']['max_video_mb']} MB upload limit: re-encoded to {out.stat().st_size / 1e6:.1f} MB")
    cut = [r["shot"] for r in report if r["line_cut"]]
    if cut: job.log(f"  WARNING: narration of shot(s) {cut} runs past its clip and was cut")
    job.write("video.json", {"path": str(out), "seconds": round(_dur(out), 1), "mb": round(out.stat().st_size / 1e6, 1), "title": sb["title"], "cut_lines": cut, **({"music": sbm["id"]} if sbm else {}),
                             "shots": [{k: v2 for k, v2 in r.items() if k != "seg"} for r in report]})


def line_starts(clip_durs, audio_durs, lead, tail):
    """When each line starts: at its clip's start plus the lead-in, but never before the previous line has ended."""
    starts, t, prev_end = [], 0.0, 0.0
    for c, a in zip(clip_durs, audio_durs):
        s = max(t + lead, prev_end + tail if starts else 0.0); starts.append(round(s, 3)); prev_end = s + a; t += c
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


def _smooth(src, dst, caps, ow, oh, seconds=None):
    """A clip at its natural speed, smoothed to the output frame rate and scaled to the output size, without sound; `seconds` keeps only its start (a clip stitched to its line)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), *(["-t", f"{seconds:.3f}"] if seconds else []), "-vf", f"minterpolate=fps={caps['video']['out_fps']}:mi_mode=mci:mc_mode=aobmc:vsbmc=1,scale={ow}:{oh}:flags=lanczos", "-an",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(dst)], check=True)


def _assemble_takes(job, cfg, caps, sb, d):
    """The video when chaining is on: each take is one continuous piece (chained clips faded across their overlap), takes are joined by the usual crossfade, nothing is slowed down; each line starts at its shot's start
    plus the lead-in (never before the previous line ended) and is sped up at most max_tempo; then the music."""
    v, pad = caps["video"], caps["padding"]; ow, oh = sb["out"]; tk = job.read("video/takes.json"); groups, skip = tk["groups"], int(tk.get("skip") or 0)
    narrated = sb.get("narrated", True); xf = pad["crossfade_seconds"]
    said = {s["i"]: _dur(d / f"say{s['i']}.wav") for s in sb["shots"] if narrated and s.get("narration") and (d / f"say{s['i']}.wav").is_file()}
    trim, tempo = {}, {}                                                     # take quality: a one-clip take with a line plays only as long as its line (stitched to the narration): no pause at every shot change
    first_line = min(said) if said else None
    for gi, g in enumerate(groups):
        i = g[0]
        if len(g) != 1 or i not in said: continue
        clip = _dur(d / f"clip{i}.mp4"); after = xf if gi < len(groups) - 1 else 0.0; lead = pad["lead_seconds"] if i == first_line else 0.0
        tempo[i] = min(v["max_tempo"], max(MIN_TEMPO, said[i] / max(0.5, clip - lead - STITCH_GAP - after)))       # the line is fitted to its full clip: slightly slower (>= MIN_TEMPO) or faster (<= max_tempo)
        if said[i] / tempo[i] + lead + STITCH_GAP + after < clip - 0.05 and (cfg.get("takes") or {}).get("trim_to_lines", False): trim[i] = lead + said[i] / tempo[i] + STITCH_GAP + after       # (off) cut the shot to its line
    def one_take(g):                                                         # join a take's clips (if several), then smooth it to the output rate and size; the takes run in parallel (each ffmpeg is one take)
        clips = [d / f"clip{i}.mp4" for i in g]; src = clips[0]; o = d / f"take{g[0]}.mp4"
        if len(g) > 1 and skip:
            src = d / f"take{g[0]}_join.mp4"; overlap_join(clips, src, v["frames"], v["wan_fps"], skip); ds = nominal_durs(len(g), v["frames"], v["wan_fps"], skip)
        elif len(g) > 1:                                                     # last-frame chaining: the clips follow each other without an overlap
            (d / f"take{g[0]}.txt").write_text("".join(f"file '{c.name}'\n" for c in clips)); src = d / f"take{g[0]}_join.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(d / f"take{g[0]}.txt"), "-c", "copy", str(src)], check=True); ds = [_dur(c) for c in clips]
        else: ds = [trim.get(g[0]) or _dur(src)]
        _smooth(src, o, caps, ow, oh, trim.get(g[0]) if len(g) == 1 else None); return o, list(ds)
    with ThreadPoolExecutor(min(8, max(1, len(groups)))) as ex: done = list(ex.map(one_take, groups))         # in order
    segs, shot_durs = [o for o, _ in done], [ds for _, ds in done]
    for k in range(len(shot_durs) - 1): shot_durs[k][-1] -= xf                    # the crossfade into the next take eats the end of this take's last shot
    durs = [x for ds in shot_durs for x in ds]; silent = d / "silent.mp4"
    if len(segs) == 1: shutil.copyfile(segs[0], silent)
    else:
        fg, vl, _ = xfade_filter([_dur(p) for p in segs], xf, audio=False)
        subprocess.run(["ffmpeg", "-v", "error", "-y", *[x for p in segs for x in ("-i", str(p))], "-filter_complex", fg, "-map", f"[{vl}]", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(silent)], check=True)
    out = d / "video.mp4"; cut = []
    ids = [s["i"] for s in sb["shots"] if narrated and s.get("narration") and (d / f"say{s['i']}.wav").is_file()]
    if ids:
        adur = [(_dur(d / f"say{i}.wav") if i in ids else 0.0) for i in range(1, len(durs) + 1)]; use = [i - 1 for i in ids]
        if tempo:                                                            # stitched: each line starts with its shot (the first after the lead-in), right after the previous line, sped up as planned
            tempos = [tempo.get(k + 1) or min(v["max_tempo"], max(1.0, adur[k] / max(0.5, durs[k] - STITCH_GAP))) for k in use]; starts, t, prev_end = [0.0] * len(durs), 0.0, None
            for k in range(len(durs)):
                if k in use:
                    starts[k] = round(max(t + (pad["lead_seconds"] if k + 1 == first_line else 0.0), (prev_end + STITCH_GAP) if prev_end is not None else 0.0), 3); prev_end = starts[k] + adur[k] / tempos[use.index(k)]
                t += durs[k]
        else:
            starts = line_starts(durs, adur, pad["lead_seconds"], pad["tail_seconds"])
            tempos = [min(v["max_tempo"], max(1.0, adur[k] / max(0.5, durs[k] - pad["lead_seconds"]))) for k in use]
        cut = [k + 1 for k, t in zip(use, tempos) if starts[k] + adur[k] / t > sum(durs[:k + 1]) + pad["tail_seconds"] + 0.01]       # a line that runs into the next shot (it is never cut off; the next line waits)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(silent), *[x for k in use for x in ("-i", str(d / f"say{k + 1}.wav"))], "-filter_complex", audio_graph([starts[k] for k in use], tempos=tempos), "-map", "0:v", "-map", "[a]",
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-t", f"{_dur(silent):.3f}", "-movflags", "+faststart", str(out)], check=True)
    else: shutil.copyfile(silent, out)
    sbm = sb_music(job, sb)
    if sbm and Path(sbm["path"]).is_file():
        mixed = d / "video_music.mp4"; mix_music(out, Path(sbm["path"]), mixed, bool(ids), sbm["level_lufs"], sbm.get("duck", True)); mixed.replace(out)
    before = out.stat().st_size
    if fit_size(out, int(cfg["limits"]["max_video_mb"] * 1024 * 1024)): job.log(f"  video file {before / 1e6:.1f} MB is over the {cfg['limits']['max_video_mb']} MB upload limit: re-encoded to {out.stat().st_size / 1e6:.1f} MB")
    if cut: job.log(f"  note: the line(s) of shot(s) {cut} run into the next shot")
    job.write("video.json", {"path": str(out), "seconds": round(_dur(out), 1), "mb": round(out.stat().st_size / 1e6, 1), "title": sb["title"], "cut_lines": cut, **({"music": sbm["id"]} if sbm else {}),
                             "takes": groups, "chained": bool(skip) or any(len(g) > 1 for g in groups)})
