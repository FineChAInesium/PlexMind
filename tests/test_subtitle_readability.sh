#!/bin/bash
# format_srt_readability: a fast line too long for one row is broken in two
# without changing its timing; dialogue and styled lines keep their breaks.
set -u
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_ROOT=$(mktemp -d)
trap 'rm -rf "$TEMP_ROOT"' EXIT
fail=0

cat > "$TEMP_ROOT/in.srt" <<'EOF'
1
00:00:01,000 --> 00:00:03,000
In other words, you break us up because you're not coupled up.

2
00:00:04,000 --> 00:00:06,000
- Is it warm in there, really warm, properly warm, yes?

3
00:00:07,000 --> 00:00:08,000
Short line.
EOF

LOG_FILE="$TEMP_ROOT/log" bash -c 'source "$1"; format_srt_readability "$2"' _ "$ROOT_DIR/scripts/lib.sh" "$TEMP_ROOT/in.srt" > "$TEMP_ROOT/count"

expected='1
00:00:01,000 --> 00:00:03,000
In other words, you break us up because
you'"'"'re not coupled up.

2
00:00:04,000 --> 00:00:06,000
- Is it warm in there, really warm, properly warm, yes?

3
00:00:07,000 --> 00:00:08,000
Short line.'
if [ "$(cat "$TEMP_ROOT/in.srt")" = "$expected" ]; then
    echo "PASS: fast long line wrapped in place, dialogue kept"
else
    echo "FAIL: unexpected output"; cat "$TEMP_ROOT/in.srt"; fail=1
fi
[ "$(cat "$TEMP_ROOT/count")" = "1" ] && echo "PASS: one change counted" || { echo "FAIL: count $(cat "$TEMP_ROOT/count")"; fail=1; }
exit $fail
