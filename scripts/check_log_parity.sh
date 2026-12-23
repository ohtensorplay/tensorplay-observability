#!/usr/bin/env bash
# Verify the Python and Rust JSON log envelopes produce byte-identical lines.
set -euo pipefail
cd "$(dirname "$0")/.."

FIELDS='{"a":"b\"c","msg":"café","request_id":"req-1","version":3}'
LOGGER=megalm.gateway.chat
LEVEL=WARNING
EVENT=response_format_invalid
NS=1764160000123000000
PID=42

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

python3 - "$LOGGER" "$EVENT" "$NS" "$PID" "$FIELDS" <<'PY' > "$tmp/python.txt"
import json
import logging
import sys
from tp_observability import jsonlog

logger, event, ns, pid, fields = sys.argv[1:6]
jsonlog.os.getpid = lambda: int(pid)
record = logging.LogRecord(logger, logging.WARNING, __file__, 1, event, (), None)
record.created = int(ns) / 1_000_000_000
setattr(record, jsonlog._FIELDS_KEY, json.loads(fields))
print(jsonlog.JsonLogFormatter().format(record), end="")
PY

(cd rust && printf '%s' "$FIELDS" | cargo run --locked -q --example log -- "$LOGGER" "$LEVEL" "$EVENT" "$NS" "$PID") > "$tmp/rust.txt"

diff -u "$tmp/python.txt" "$tmp/rust.txt"
echo "Python/Rust JSON log envelopes are byte-identical."
