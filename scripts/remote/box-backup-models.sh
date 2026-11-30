#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Step 1 of 3. Backs up the model stripe (/mnt/models on the box) to THIS machine as ONE compressed tar file (zstd on the box if it has it, else gzip; owner 2026-11-30: compress, the box is free while the owner's son is at school; the box side runs at the lowest CPU/disk priority and at most 6 threads). The stripe is RAID 0, so this is the only second copy of ~270 GB.
# The tar is streamed over ssh (nothing is written on the box; the box side runs at the lowest CPU and disk priority), and its sha256 is computed WHILE it streams.
# Nothing is deleted anywhere. Takes roughly 40-90 minutes; run it when the box is not rendering. Progress: ls -l ~/box-backup/
# Run:  ! nohup bash ~/RoyVa/scripts/remote/box-backup-models.sh > ~/box-backup.log 2>&1 &
OUT="$HOME/box-backup"; mkdir -p "$OUT"
ls "$OUT"/models.tar* >/dev/null 2>&1 && { echo "REFUSING: a models.tar* exists already in $OUT (move it away first)"; exit 1; }
FREE=$(df --output=avail -B1G "$OUT" | tail -1); [ "$FREE" -gt 400 ] || { echo "REFUSING: only ${FREE} GB free here, need about 400"; exit 1; }
echo "$(date) listing the stripe"; ssh ${BOX_SSH} "cd /mnt/models && find . -type f -printf '%P\t%s\n' | sort" > "$OUT/models.list"; echo "files: $(wc -l < "$OUT/models.list")  bytes: $(awk -F'\t' '{s+=$2} END{print s}' "$OUT/models.list")"
if ssh ${BOX_SSH} 'command -v zstd >/dev/null'; then EXT=tar.zst; CMP='zstd -T6 -3 -q'; else EXT=tar.gz; CMP='gzip -1'; fi
echo "$EXT" > "$OUT/models.ext"; echo "$(date) streaming the tar ($EXT)"
ssh ${BOX_SSH} "nice -n 19 ionice -c3 tar -C /mnt/models -cf - . | nice -n 19 $CMP" | tee >(sha256sum | cut -d' ' -f1 > "$OUT/models.tar.sha256.stream") > "$OUT/models.$EXT"
echo "$(date) done: $(ls -l "$OUT/models.$EXT" | awk '{print $5}') bytes (the stripe held $(awk -F'\t' '{s+=$2} END{print s}' "$OUT/models.list") bytes). Next: bash ~/RoyVa/scripts/remote/box-backup-verify.sh"
