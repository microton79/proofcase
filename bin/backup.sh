#!/bin/bash
# Daily sqlite snapshot of proofcase — keeps the last 14, one per day.
# Called from /opt/data/scripts/lan-front.sh (idempotent: only runs once a day).
set -u
DB=/opt/data/proofcase/data/proofcase.db
DIR=/opt/data/proofcase/backups
PY=/opt/data/venv/bin/python
mkdir -p "$DIR"
STAMP=$(date +%F)
OUT="$DIR/proofcase-$STAMP.db"
[ -f "$OUT" ] && exit 0
"$PY" - "$DB" "$OUT" <<'EOF'
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
with sqlite3.connect(src) as a, sqlite3.connect(dst) as b:
    a.backup(b)          # consistent snapshot even while the gate is writing
EOF
ls -1t "$DIR"/proofcase-*.db 2>/dev/null | tail -n +15 | while read -r old; do rm -f "$old"; done
echo "$(date '+%F %T') backup -> $OUT" >> /opt/data/proofcase/cache/gate.log
