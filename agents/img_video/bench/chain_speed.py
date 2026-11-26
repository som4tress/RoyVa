"""Speed bench for [director] chain: re-renders the clips of a finished chained job (same pictures, motions, takes) at another clip size / step count, with the chained takes run ROUND-ROBIN
(clip k of every take: all high-noise jobs, then all low-noise jobs, so consecutive ComfyUI jobs use the same expert), then assembles the video like the pipeline. Writes a fresh bench job; the source job is untouched.
Usage: python3 bench/chain_speed.py SOURCE_JOB_ID WIDTH HEIGHT STEPS LABEL [compile]"""
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from img_video import comfy, config, guard, takes, video, wan, wan_svi          # noqa: E402
from img_video.jobs import Job                                                   # noqa: E402


def rr_chain(c2, caps, takes_in, d, size, log):
    """takes_in = [(anchor png, [motions])]. Returns {t: [clip paths]}. Same graphs and seeds as wan_svi.chain (seed 1000 + 100 t + k), only the order of the jobs differs."""
    base, w, v = c2["comfy"]["url"], c2["wan"], caps["video"]; width, height = size; frames, fps = v["frames"], v["wan_fps"]
    wan_svi.check(c2, w); comfy.wait_until_free(base, log=log)
    st = [{"anchor": wan.upload(base, Path(a).read_bytes(), f"rr{t}_anchor.png"), "prev": None, "clips": []} for t, (a, _) in enumerate(takes_in)]
    for k in range(max(len(m) for _, m in takes_in)):
        live = [t for t, (_, m) in enumerate(takes_in) if k < len(m)]; t0 = time.time(); hi = {}
        shot = {t: {"prompt": guard.cut(takes_in[t][1][k], wan_svi.MOTION_CAP), "image_name": st[t]["anchor"], "seed": 1000 + 100 * t + k} for t in live}
        for t in live:                                                       # every take's high-noise job first ...
            _, lat = wan.run_multi(base, wan_svi.hi_graph(w, shot[t], width, height, frames, 1, st[t]["prev"]), w["timeout"]); hi[t] = wan.upload(base, lat["2200"], f"rr{t}_hi{k}.latent")
        for t in live:                                                       # ... then every take's low-noise job
            vids, fin = wan.run_multi(base, wan_svi.lo_graph(w, shot[t], hi[t], width, height, frames, fps, 1, st[t]["prev"]), w["timeout"])
            p = Path(d) / f"rr_t{t}_{k}.mp4"; p.write_bytes(vids["4200"]); st[t]["clips"].append(p); st[t]["prev"] = wan.upload(base, fin["3200"], f"rr{t}_final{k}.latent")
        log(f"round {k + 1}: {len(live)} clip(s) in {time.time() - t0:.1f}s")
    return {t: s["clips"] for t, s in enumerate(st)}


def main(src_id, width, height, steps, label, compile_=""):
    cfg, caps = config.load(); root = config.jobs_dir(cfg); src = Job.load(root, src_id)
    sb = src.read("video/storyboard.json"); groups = src.read("video/takes.json")["groups"]
    cfg = {**cfg, "director": {**(cfg.get("director") or {}), "chain": "auto"}}
    c2, _ = takes.wan_cfg(cfg, caps, "16:9"); c2["wan"]["steps"] = int(steps); size = (int(width), int(height))
    if compile_ == "compile": c2["wan"]["torch_compile"] = True
    if compile_.startswith("batch="): c2["wan"]["max_batch_clips"] = int(compile_.split("=")[1])           # clips per ComfyUI batch
    job = Job.create(root, {"query": f"bench {label}: clips of {src_id}", "aspect": "16:9", "video": True, "bench": True}); d = video.vdir(job)
    job.write("video/storyboard.json", dict(sb, wan=list(size))); by = {s["i"]: s for s in sb["shots"]}; log = job.log
    singles = [g[0] for g in groups if len(g) == 1]; multi = [g for g in groups if len(g) > 1]; T = {}
    with guard.gpu_lock(log=log):
        comfy.preflight(cfg["comfy"]["url"], cfg["comfy"]); t0 = time.time()
        if singles: T["singles"] = wan.animate(c2, caps, [{"i": i, "image": by[i]["image"], "motion": by[i]["motion"]} for i in singles], size, f"b{label}", lambda i: d / f"clip{i}.mp4", log)["total"]
        t1 = time.time()
        out = rr_chain(c2, caps, [(by[g[0]]["image"], [by[i]["motion"] for i in g]) for g in multi], d, size, log) if multi else {}
        T["chained"] = round(time.time() - t1, 1); T["clips_total"] = round(time.time() - t0, 1)
    for t, g in enumerate(multi):
        for k, i in enumerate(g): shutil.copyfile(out[t][k], d / f"clip{i}.mp4")
    job.write("video/takes.json", {"groups": groups, "skip": wan_svi.overlap_frames(1)})
    video.assemble(job, cfg, caps); r = job.read("video.json")
    res = {"label": label, "size": size, "steps": int(steps), "compile": compile_ == "compile", "times": T, "video": r["path"], "seconds": r["seconds"], "job": job.id}
    print("RESULT " + json.dumps(res), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:7])
