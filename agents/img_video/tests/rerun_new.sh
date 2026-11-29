#!/usr/bin/env bash
# Three SHAPES the suite has never run, twice each (owner, 2026-11-29). Each one is here for a reason:
#
#   sherlock  a drawn single subject carrying RESEARCHED material across several places. Tests the research ->
#             narration path with an invented cast (the news shape has researched material but a studio that never
#             changes; Leo has many places but no research). Also tests `about`: each line must name its subject.
#   dancers   TWO drawn subjects of the SAME KIND, touching, in ONE place. This is the closest thing to the news
#             desk, so it is the real test of the slot-order fix outside news - and the hardest case for `twinned`,
#             because two people of the same kind in close contact is exactly what a duplicate looks like.
#   panchatantra  a narrated STORY whose subjects are ANIMALS. Tests the genericity rule (no prompt may assume a
#             subject is a person) on the narrated path, and duplicates among look-alike animals.
#
# One at a time on the shared box. ONLY the finished videos go to Telegram.
set -u
cd "$HOME/RoyVa" || exit 1
. scripts/env.sh >/dev/null 2>&1
S=/tmp/claude-1000/-home-somdutta-RoyVa/ce3b3b5e-b087-4516-afa2-6ccbcf7d2a2a/scratchpad
cd agents/img_video || exit 1

SHERLOCK_Q="a 30 second video of Sherlock Holmes investigating the Jensen saga, examining clues and piecing the story together, narrated"
DANCERS_Q="a 30 second video of a couple dancing together to a slow romantic ballad in a candlelit ballroom"
PANCHA_Q="a 30 second narrated story from the Panchatantra, told from beginning to end"

run_one() {
  local label=$1 n=$2 q=$3
  echo "=== $label run $n  start $(date +%H:%M:%S) ==="
  local t0=$(date +%s)
  python3 -m img_video run "$q" --video --aspect 16:9 --seconds 30 > "$S/${label}_$n.log" 2>&1
  local rc=$? t1=$(date +%s) job=$(ls -1dt jobs/*/ | head -1)
  local mins=$(( (t1-t0)/60 )) secs=$(( (t1-t0)%60 ))
  echo "    exit=$rc ${mins}m${secs}s ${job}"
  grep -hE "keyframe\(s\):|slot order|stage clips: done|stage voice: done|PUBLISHED WITH PROBLEMS|simplified" "${job}log.txt" 2>/dev/null | sed 's/^ */    /'
  python3 -c "
import json,subprocess
p='${job}video/video.mp4'
a=subprocess.run(['ffprobe','-v','error','-show_entries','stream=codec_type','-of','csv=p=0',p],capture_output=True,text=True).stdout.split()
print('    streams:', ' '.join(a) or 'NONE')
sb=json.load(open('${job}video/storyboard.json'))
print('    narrated:', sb.get('narrated'), '| narrators:', [n['gender'] for n in (sb.get('narrators') or [])])
d=json.load(open('${job}direction.json'))
print('    cast:', [c['id'] for c in d['cast']], '| kind:', d.get('kind'))
" 2>/dev/null
  if [ -f "${job}video/video.mp4" ]; then
    bash "$S/sendvid.sh" "${job}video/video.mp4" "$label run $n - ${mins}m${secs}s" || true
  else
    echo "    NO VIDEO PRODUCED"
  fi
  echo "=== $label run $n  end $(date +%H:%M:%S) ==="
}

for n in 1 2; do run_one dancers      "$n" "$DANCERS_Q"; done
for n in 1 2; do run_one panchatantra "$n" "$PANCHA_Q"; done
for n in 1 2; do run_one sherlock     "$n" "$SHERLOCK_Q"; done
echo "ALL DONE $(date +%H:%M:%S)"
