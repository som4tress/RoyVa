#!/usr/bin/env bash
# Run the DIRECTOR (and optionally the picture stage) for every shape, N times each, and check each job.
# No clips, no voice, no assembly - those are minutes of GPU that prove nothing about these two stages.
#   STOP=direct  (default) plan + research + director. No GPU at all beyond the local vision model for a photo.
#   STOP=images  also makes the assets and the keyframes.
#   N=2          runs per shape.
#   SHAPES="sherlock panchatantra"   only these shapes (default: all). Any [section] key can be overridden for one run with IMG_VIDEO_<SECTION>_<KEY>, e.g. IMG_VIDEO_EDIT_MAX_IN_SHOT=3.
set -u
cd "$HOME/RoyVa" || exit 1
. scripts/env.sh >/dev/null 2>&1
cd agents/img_video || exit 1
STOP=${STOP:-direct}
N=${N:-2}
OUT=${OUT:-/tmp/claude-1000/-home-somdutta-RoyVa/ce3b3b5e-b087-4516-afa2-6ccbcf7d2a2a/scratchpad}
COUPLE_REF=$HOME/RoyVa/agents/img_video/jobs/20261128-124246-a-30-second-video-of-me-and-my-w/reference/ref1.jpg
LEO_REF=$HOME/RoyVa/agents/img_video/jobs/20261128-104110-a-30-second-video-of-my-dog-leo/reference/ref1.jpg

JOBS=""
one() {                                     # one(label, query, [ref], [who])
  local label=$1 q=$2 ref=${3:-} who=${4:-} n=$5
  [ -n "${SHAPES:-}" ] && case " $SHAPES " in *" $label "*) ;; *) return 0;; esac      # SHAPES="sherlock panchatantra" runs only those
  echo "=== $label $n  $(date +%H:%M:%S) ==="
  if [ -n "$ref" ]; then
    python3 -m img_video run "$q" --video --aspect 16:9 --seconds 30 --stop-after "$STOP" --reference "$ref|$who" > "$OUT/sc_${label}_$n.log" 2>&1
  else
    python3 -m img_video run "$q" --video --aspect 16:9 --seconds 30 --stop-after "$STOP" > "$OUT/sc_${label}_$n.log" 2>&1
  fi
  local rc=$? job=$(ls -1dt jobs/*/ | head -1)
  echo "    exit=$rc $job"
  [ $rc -eq 0 ] && JOBS="$JOBS ${job%/}"
}

for n in $(seq 1 "$N"); do
  one news  "a 30 second news video with one male news anchor and one female news anchor sitting together in a newsroom studio, a screen wall behind them showing a graphic for each story, taking turns reading the top technology headlines of the day, factual reporting, no music" "" "" "$n"
  one dancers "a 30 second video of a couple dancing together to a slow romantic ballad in a candlelit ballroom" "" "" "$n"
  one panchatantra "a 30 second narrated story from the Panchatantra, told from beginning to end" "" "" "$n"
  one sherlock "a 30 second video of Sherlock Holmes investigating the Jensen saga, examining clues and piecing the story together, narrated" "" "" "$n"
  one leo "a 30 second video of my dog Leo from the attached photo exploring different parts of Hogwarts castle with Harry Potter - the great hall, the moving staircases, the courtyard and the lake - with a catchy upbeat song" "$LEO_REF" "my dog Leo" "$n"
  one stroll "a 30 second video of me and my wife from the attached photo strolling through downtown San Jose, with an upbeat catchy romantic song" "$COUPLE_REF" "me and my wife" "$n"
done

echo
echo "######## CHECKS ########"
# shellcheck disable=SC2086
python3 tests/stagecheck.py $JOBS
