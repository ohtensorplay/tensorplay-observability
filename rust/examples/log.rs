//! Parity helper: render one JSON log line from stdin fields with a fixed clock.
//! Used by scripts/check_log_parity.sh to compare against Python's JsonLogFormatter.

use serde_json::Map;

fn main() {
    let mut input = String::new();
    std::io::Read::read_to_string(&mut std::io::stdin(), &mut input).unwrap();
    let fields: Map<String, serde_json::Value> = serde_json::from_str(&input).unwrap();
    let mut args = std::env::args().skip(1);
    let logger = args.next().unwrap_or_else(|| "tp".into());
    let level = args.next().unwrap_or_else(|| "info".into());
    let event = args.next().unwrap_or_else(|| "event".into());
    let timestamp_ns: u128 = args.next().unwrap_or_else(|| "0".into()).parse().unwrap();
    let pid: u32 = args.next().unwrap_or_else(|| "0".into()).parse().unwrap();
    print!(
        "{}",
        tensorplay_observability::render_json_log(
            &logger,
            &level,
            &event,
            fields.iter().map(|(key, value)| (key.as_str(), value)),
            timestamp_ns,
            pid,
        )
    );
}
