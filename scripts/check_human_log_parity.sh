#!/usr/bin/env bash
# Verify the Python and Rust human log formatters produce byte-identical lines.
set -euo pipefail
cd "$(dirname "$0")/.."

FIELDS='{"a":"b\"c","msg":"café","request_id":"req-1","version":3}'
LOGGER=megalm.gateway.chat
LEVEL=WARNING
EVENT=response_format_invalid
FILE=crates/server/src/replica_metrics.rs
LINE=219
NS=1764160000123000000

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

python3 - "$LOGGER" "$EVENT" "$FILE" "$LINE" "$NS" "$FIELDS" <<'PY' > "$tmp/python.txt"
import json
import logging
import sys
from tp_observability import HumanLogFormatter

logger, event, path, line, ns, fields = sys.argv[1:7]
record = logging.LogRecord(logger, logging.WARNING, path, int(line), event, (), None)
record.created = int(ns) / 1_000_000_000
setattr(record, "_tp_fields", json.loads(fields))
print(HumanLogFormatter(color=False).format(record), end="")
PY

(cd rust && printf '%s' "$FIELDS" | cargo run --locked -q --example human -- "$LOGGER" "$LEVEL" "$EVENT" "$FILE" "$LINE" "$NS") > "$tmp/rust.txt"

diff -u "$tmp/python.txt" "$tmp/rust.txt"
echo "Python/Rust human log formatters are byte-identical."
