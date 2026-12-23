//! Structured single-line JSON logging, the Rust counterpart of
//! `tp_observability.jsonlog.JsonLogFormatter`.
//!
//! The Python formatter emits a fixed envelope (`timestamp`, `level`, `logger`,
//! `event`, `pid`) followed by caller fields, in that order, as compact JSON
//! with UTF-8 left unescaped. Rendering the envelope here — instead of letting
//! `serde_json::Map` sort keys or letting each gateway hand-roll a timestamp —
//! keeps stderr logs byte-identical across Python workers and Rust gateways.
//! Field keys may override envelope keys, matching Python's
//! `payload.update(fields)` behavior.

use std::fmt::Write as _;
use std::io::Write;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value};

/// Nanoseconds since the Unix epoch, for callers that already have a clock.
pub fn now_ns() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos()
}

/// Howard Hinnant's `civil_from_days`: days since 1970-01-01 -> (y, m, d).
fn civil_from_days(days: i64) -> (i64, i64, i64) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let day_of_era = z - era * 146_097;
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let year = year_of_era + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_prime = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_prime + 2) / 5 + 1;
    let month = month_prime + if month_prime < 10 { 3 } else { -9 };
    (year + if month <= 2 { 1 } else { 0 }, month, day)
}

/// `datetime.fromtimestamp(ts, tz=utc).isoformat(timespec="milliseconds")`.
pub fn utc_timestamp_ms(ns: u128) -> String {
    let seconds = (ns / 1_000_000_000) as i64;
    let millis = ((ns % 1_000_000_000) / 1_000_000) as u32;
    let days = seconds.div_euclid(86_400);
    let within_day = seconds.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{millis:03}+00:00",
        within_day / 3_600,
        (within_day % 3_600) / 60,
        within_day % 60,
    )
}

fn set_field(entries: &mut Vec<(String, Value)>, key: &str, value: Value) {
    if let Some(existing) = entries.iter_mut().find(|(name, _)| name == key) {
        existing.1 = value;
    } else {
        entries.push((key.to_owned(), value));
    }
}

/// Render one JSON log line with an explicit clock, for cross-language parity.
pub fn render_json_log<'a, I>(
    logger: &str,
    level: &str,
    event: &str,
    fields: I,
    timestamp_ns: u128,
    pid: u32,
) -> String
where
    I: IntoIterator<Item = (&'a str, &'a Value)>,
{
    let mut entries = Vec::with_capacity(5);
    set_field(
        &mut entries,
        "timestamp",
        Value::String(utc_timestamp_ms(timestamp_ns)),
    );
    set_field(
        &mut entries,
        "level",
        Value::String(level.to_ascii_lowercase()),
    );
    set_field(&mut entries, "logger", Value::String(logger.to_owned()));
    set_field(&mut entries, "event", Value::String(event.to_owned()));
    set_field(&mut entries, "pid", Value::Number(pid.into()));
    for (key, value) in fields {
        set_field(&mut entries, key, value.clone());
    }

    let mut output = String::with_capacity(160 + event.len());
    output.push('{');
    for (index, (key, value)) in entries.iter().enumerate() {
        if index > 0 {
            output.push(',');
        }
        // to_string on a Value/str cannot fail; keep the compact separators
        // used by json.dumps(..., separators=(",", ":")).
        let _ = write!(
            output,
            "{}:{}",
            serde_json::to_string(key).unwrap_or_default(),
            serde_json::to_string(value).unwrap_or_default()
        );
    }
    output.push('}');
    output
}

/// Write one log line to any sink, taking the clock once per event.
pub fn write_json_log<W: Write>(
    writer: &mut W,
    logger: &str,
    level: &str,
    event: &str,
    fields: &Map<String, Value>,
) -> std::io::Result<()> {
    writeln!(
        writer,
        "{}",
        render_json_log(
            logger,
            level,
            event,
            fields.iter().map(|(key, value)| (key.as_str(), value)),
            now_ns(),
            std::process::id(),
        )
    )
}

/// Emit one structured event to stderr as a single, lock-protected line.
pub fn emit_event(logger: &str, level: &str, event: &str, fields: Map<String, Value>) {
    let stderr = std::io::stderr();
    let mut locked = stderr.lock();
    let _ = write_json_log(&mut locked, logger, level, event, &fields);
}

#[cfg(test)]
mod tests {
    use super::*;

    const NS: u128 = 1_764_160_000_123_000_000; // 2025-11-26T12:26:40.123+00:00

    #[test]
    fn envelope_matches_python_json_log_formatter() {
        let fields = Map::new();
        assert_eq!(
            render_json_log(
                "megalm",
                "WARNING",
                "parser_degraded",
                fields.iter().map(|(key, value)| (key.as_str(), value)),
                NS,
                42
            ),
            format!(
                r#"{{"timestamp":"2025-11-26T12:26:40.123+00:00","level":"warning","logger":"megalm","event":"parser_degraded","pid":42}}"#
            )
        );
    }

    #[test]
    fn caller_fields_follow_the_envelope_and_can_override_it() {
        let fields = [
            ("request_id", Value::String("req-1".into())),
            ("level", Value::String("overridden".into())),
            ("msg", Value::String("a\"b\\c".into())),
        ];
        let rendered = render_json_log(
            "megalm.gateway.chat",
            "warning",
            "response_format_invalid",
            fields.iter().map(|(key, value)| (*key, value)),
            NS,
            7,
        );
        assert_eq!(
            rendered,
            r#"{"timestamp":"2025-11-26T12:26:40.123+00:00","level":"overridden","logger":"megalm.gateway.chat","event":"response_format_invalid","pid":7,"request_id":"req-1","msg":"a\"b\\c"}"#
        );
    }

    #[test]
    fn timestamp_handles_epoch_and_negative_days() {
        assert_eq!(utc_timestamp_ms(0), "1970-01-01T00:00:00.000+00:00");
        assert_eq!(
            utc_timestamp_ms(123_000_000),
            "1970-01-01T00:00:00.123+00:00"
        );
    }

    #[test]
    fn write_json_log_emits_one_complete_line() {
        let mut fields = Map::new();
        fields.insert("version".into(), Value::from(3));
        let mut buffer = Vec::new();
        write_json_log(&mut buffer, "tp", "info", "ready", &fields).unwrap();
        let line = String::from_utf8(buffer).unwrap();
        assert_eq!(line.lines().count(), 1);
        let payload: Value = serde_json::from_str(line.trim_end()).unwrap();
        assert_eq!(payload["logger"], "tp");
        assert_eq!(payload["level"], "info");
        assert_eq!(payload["event"], "ready");
        assert_eq!(payload["version"], 3);
        assert_eq!(payload["pid"], std::process::id());
        assert!(payload["timestamp"]
            .as_str()
            .is_some_and(|value| value.ends_with("+00:00")));
    }
}
