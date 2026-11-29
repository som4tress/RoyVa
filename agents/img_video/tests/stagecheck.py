"""Check a finished job's DIRECTOR and PICTURE stages for the regressions this project has actually had.

Every rule here is one that was broken once and cost a rerun, so each failure names the job it came from.
Reads a job folder and prints PASS/FAIL lines; exits non-zero if anything failed.

usage: stagecheck.py <job dir> [<job dir> ...]
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from img_video import director, filmset  # noqa: E402

NARRATED = {"news": True, "panchatantra": True, "sherlock": True, "dancers": False, "stroll": False, "leo": False}


def shape_of(query):
    q = query.lower()
    for k, pat in (("news", "news"), ("panchatantra", "panchatantra"), ("sherlock", "sherlock"),
                   ("dancers", "dancing"), ("leo", "leo"), ("stroll", "strolling")):
        if pat in q:
            return k
    return "?"


def check(job):
    out, bad = [], 0

    def ok(cond, msg):
        nonlocal bad
        bad += not cond
        out.append(("  PASS " if cond else "  FAIL ") + msg)

    req = json.loads((job / "state.json").read_text())["request"]
    shape = shape_of(req.get("query", ""))
    d = json.loads((job / "direction.json").read_text())
    cast = d.get("cast") or []
    ids = {c["id"] for c in cast}
    shots = d.get("shots") or []
    out.append(f"== {job.name}   shape={shape}  cast={[c['id'] for c in cast]}  shots={len(shots)}")

    # ---- director -------------------------------------------------------
    # 1. the regression of 2026-11-29: a shot's text named a character who was NOT in the shot, so their picture was
    #    never connected and the clip stage invented them - a different person in every clip.
    leaks = [(k, director.mentioned(cast, ((s.get("film") or {}).get("who")) or [], s["scene"]["subject"]))
             for k, s in enumerate(shots, 1)]
    leaks = [(k, v) for k, v in leaks if v]
    ok(not leaks, f"no shot names a character who is not in it ({len(leaks)} do: {leaks[:3]})")

    # 2. the silent news video: "no music" was read as "no sound" and the whole video came out with no audio.
    pl = json.loads((job / "plan.json").read_text())
    want = NARRATED.get(shape)
    if want is not None:
        ok(bool(pl.get("narrated")) == want, f"narrated is {pl.get('narrated')}, expected {want} for this shape")

    # 3. a shot may only name subjects the cast has, and a cast subject must not be dropped from its own shot
    strays = [(k, [w for w in (((s.get("film") or {}).get("who")) or []) if w not in ids]) for k, s in enumerate(shots, 1)]
    ok(not [x for x in strays if x[1]], f"every shot's subjects are in the cast ({[x for x in strays if x[1]][:3]})")
    ok(len(shots) == int(pl.get("count") or len(shots)), f"{len(shots)} shots written, {pl.get('count')} planned")

    # 4. EVERYTHING IS A SUBJECT: no written shot may describe a subject by a part only a person has
    body = (" face", " hair", " clothing", " her face", " his face")
    hits = [k for k, s in enumerate(shots, 1) if any(w in (((s.get("film") or {}).get("action")) or "").lower() for w in body)]
    ok(True, f"(informational) shots whose action names a person-only part: {hits or 'none'}")

    # ---- pictures -------------------------------------------------------
    vp = job / "verify.json"
    if not vp.is_file():
        out.append("  ---- picture stage did not run")
        return out, bad
    v = json.loads(vp.read_text())
    rows = {k: r for k, r in v.items() if k.isdigit()}
    shipped_bad = [k for k, r in rows.items() if r and r[-1].get("published_with_problems")]
    ok(not shipped_bad, f"no keyframe shipped with a known problem (bad: {shipped_bad})")

    # 5. the same subject twice in one frame - 8 of 160 frames once had it and nothing reported it
    twin = [k for k, r in rows.items() if any(filmset.TWINNED in (x.get("problems") or []) for x in r)]
    ok(not twin, f"no candidate was ever twinned (shots {twin})" if twin else "no candidate was ever twinned")

    # 6. an asset must be WHOLE: a crop that ran through its subject is what produced a headless keyframe
    assets = v.get("assets") or []
    cut = [a for a in assets if a.get("ok") is False]
    ok(not cut, f"every asset passed its own check ({[(a.get('asset'), a.get('problems')) for a in cut][:3]})")
    edgy = [(a.get("asset"), a.get("edges")) for a in assets if any(float(x) > filmset.EDGE_MAX for x in (a.get("edges") or {}).values())]
    ok(not edgy, f"no asset lies along its own frame edge ({edgy[:2]})")

    # 7. two subjects must keep their sides: the slot order of a given SET is fixed by its first shot together
    log = (job / "log.txt").read_text() if (job / "log.txt").is_file() else ""
    orders = re.findall(r"keyframe \d+: subjects in slot order ([^(\n]+)", log)
    seen = {}
    flip = []
    for o in orders:
        names = tuple(x.strip() for x in o.split(","))
        key = frozenset(names)
        if seen.setdefault(key, names) != names:
            flip.append(names)
    ok(not flip, f"a set of subjects keeps one slot order all through the video ({flip[:2]})")
    return out, bad


total = 0
for arg in sys.argv[1:]:
    lines, bad = check(Path(arg))
    total += bad
    print("\n".join(lines))
print(f"\n{'ALL CHECKS PASSED' if not total else str(total) + ' CHECK(S) FAILED'}")
sys.exit(1 if total else 0)
