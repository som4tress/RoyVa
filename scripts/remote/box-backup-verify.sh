#!/usr/bin/env bash
# Step 2 of 3. Verifies the model backup on THIS machine (no box access):
#   (a) the file hashes to what the box computed (models.tar.zst.sha256, made on the box right after the tar: `sha256sum models.tar.zst`), and
#   (b) the archive holds every file the box listed, with the same sizes.
# Only when both pass does it write ~/box-backup/models.verified (box-free-old-models.sh insists on it unless told "no-backup").
# The tar was made on the box in /mnt/models/_backup and copied here with:
#   rsync -ah --partial --progress <box>:/mnt/models/_backup/models.tar.zst* ~/box-backup/
# (the streaming script box-backup-models.sh wrote a models.tar.sha256.stream instead; this script handles both.)
# Run:  ! bash ~/RoyVa/scripts/remote/box-backup-verify.sh [folder]     folder = where models.tar.zst and models.tar.zst.sha256 are (default ~/box-backup; a mounted USB drive works, nothing needs copying onto this machine).
# models.list (the box's file list) is read from that folder, else from ~/box-backup. The marker is always written to ~/box-backup/models.verified.
OUT="$HOME/box-backup"; mkdir -p "$OUT"; rm -f "$OUT/models.verified"; SRC="${1:-$OUT}"; cd "$SRC" || exit 1
[ -f models.list ] || cp "$OUT/models.list" ./models.list 2>/dev/null || { [ -f "$OUT/models.list" ] && LIST="$OUT/models.list"; }
LIST="${LIST:-models.list}"
if [ -s models.tar.zst.sha256 ]; then T=models.tar.zst; echo "$(date) checking the hash against the box's (a few minutes)"; sha256sum -c models.tar.zst.sha256 || { echo "FAIL: the file here is not what the box hashed"; exit 1; }
else EXT=$(cat models.ext 2>/dev/null); T="models.$EXT"; [ -f "$T" ] && [ -s models.tar.sha256.stream ] || { echo "missing backup files in $OUT (models.tar.zst and models.tar.zst.sha256 from the box)"; exit 1; }
  echo "$(date) hashing the file on disk"; ON=$(sha256sum "$T" | cut -d' ' -f1); ST=$(cat models.tar.sha256.stream); echo "on disk : $ON"; echo "streamed: $ST"; [ "$ON" = "$ST" ] || { echo "FAIL: not what was streamed"; exit 1; }; fi
[ -f "$LIST" ] || { echo "missing models.list (the box's file list)"; exit 1; }
echo "$(date) reading the archive's file list (decompresses it, a few minutes)"
tar -tvf "$T" 2>/dev/null | awk '$1 ~ /^-/ {n=$3; $1=$2=$3=$4=$5=""; sub(/^ +/,""); sub(/^\.\//,""); printf "%s\t%s\n", $0, n}' | grep -v '^_backup/' | sort > "$OUT/models.tar.list"
if diff -q "$LIST" "$OUT/models.tar.list" >/dev/null; then echo "OK: the archive holds all $(wc -l < "$LIST") files with the box's sizes"; date > "$OUT/models.verified"; echo "wrote $OUT/models.verified"
else echo "FAIL: the archive's file list differs from the box's list:"; diff "$LIST" "$OUT/models.tar.list" | head -10; exit 1; fi
