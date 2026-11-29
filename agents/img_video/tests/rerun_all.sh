#!/usr/bin/env bash
# Every use case twice, after the slot-order change. One at a time on the shared box.
# ONLY the finished videos go to Telegram - no keyframes, nothing in between (owner, 2026-11-29).
set -u
cd "$HOME/RoyVa" || exit 1
. scripts/env.sh >/dev/null 2>&1
S=/tmp/claude-1000/-home-somdutta-RoyVa/ce3b3b5e-b087-4516-afa2-6ccbcf7d2a2a/scratchpad
cd agents/img_video || exit 1

COUPLE_REF=$HOME/RoyVa/agents/img_video/jobs/20261128-124246-a-30-second-video-of-me-and-my-w/reference/ref1.jpg
LEO_REF=$HOME/RoyVa/agents/img_video/jobs/20261128-104110-a-30-second-video-of-my-dog-leo/reference/ref1.jpg

STROLL_Q="a 30 second video of me and my wife from the attached photo strolling through downtown San Jose, with an upbeat catchy romantic song"
LEO_Q="a 30 second video of my dog Leo from the attached photo exploring different parts of Hogwarts castle with Harry Potter - the great hall, the moving staircases, the courtyard and the lake - with a catchy upbeat song"
NEWS_Q="a 30 second news video with one male news anchor and one female news anchor sitting together in a newsroom studio, a screen wall behind them showing a graphic for each story, taking turns reading the top technology headlines of the day, factual reporting, no music"

run_one() {
  local label=$1 n=$2 q=$3 ref=${4:-} who=${5:-}
  echo "=== $label run $n  start $(date +%H:%M:%S) ==="
  local t0=$(date +%s)
  if [ -n "$ref" ]; then
    python3 -m img_video run "$q" --video --aspect 16:9 --seconds 30 --reference "$ref|$who" > "$S/${label}_$n.log" 2>&1
  else
    python3 -m img_video run "$q" --video --aspect 16:9 --seconds 30 > "$S/${label}_$n.log" 2>&1
  fi
  local rc=$? t1=$(date +%s) job=$(ls -1dt jobs/*/ | head -1)
  local mins=$(( (t1-t0)/60 )) secs=$(( (t1-t0)%60 ))
  echo "    exit=$rc ${mins}m${secs}s ${job}"
  grep -hE "keyframe\(s\):|slot order|stage clips: done|stage voice: done|PUBLISHED WITH PROBLEMS" "${job}log.txt" 2>/dev/null | sed 's/^ */    /'
  # the slot order that was really used, per shot, so the left/right table can be built without opening every picture
  python3 -c "
import json
d=json.load(open('${job}direction.json')); cast=[c['id'] for c in d['cast']]
print('    cast:', cast)
for k,s in enumerate(d['shots'],1):
    w=(s.get('film') or {}).get('who') or []
    if len(w)>1: print(f'    shot {k}: who={w}')
" 2>/dev/null
  if [ -f "${job}video/video.mp4" ]; then
    bash "$S/sendvid.sh" "${job}video/video.mp4" "$label run $n - ${mins}m${secs}s - slot order pinned to the cast" || true
  else
    echo "    NO VIDEO PRODUCED"
  fi
  echo "=== $label run $n  end $(date +%H:%M:%S) ==="
}

for n in 1 2; do run_one news   "$n" "$NEWS_Q"; done
for n in 1 2; do run_one leo    "$n" "$LEO_Q"    "$LEO_REF"    "my dog Leo"; done
for n in 1 2; do run_one stroll "$n" "$STROLL_Q" "$COUPLE_REF" "me and my wife"; done
echo "ALL DONE $(date +%H:%M:%S)"
