//! Human-readable single-line logging, matching the production reference
//! format (`LEVEL MM-DD HH:MM:SS [file:line] event key=value ...`).
//!
//! Terminal sessions use this format (with ANSI colours), while redirected
//! stderr keeps the JSON envelope for Loki / ELK / Better Stack. The choice is
//! automatic via `IsTerminal` and can be forced with `TP_OBS_LOG_FORMAT`
//! (`human` / `json`) and `TP_OBS_LOG_COLOR` (`auto` / `always` / `never`).

use std::fmt::Write as _;
use std::io::{IsTerminal, Write as _};
use std::sync::OnceLock;

use serde_json::{Map, Value};

use crate::jsonlog::{now_ns, render_json_log, utc_timestamp_ms};

const DEBUG: &str = "\x1b[37m";
const INFO: &str = "\x1b[32m";
const WARNING: &str = "\x1b[33m";
const ERROR: &str = "\x1b[31m";
const CRITICAL: &str = "\x1b[35m";
const GREY: &str = "\x1b[90m";
const RESET: &str = "\x1b[0m";

fn level_color(level: &str) -> &'static str {
    match level {
        "debug" => DEBUG,
        "info" => INFO,
        "warning" | "warn" => WARNING,
        "error" => ERROR,
        "critical" => CRITICAL,
        _ => GREY,
    }
}

fn short_file(source: Option<(&str, u32)>, logger: &str) -> String {
    match source {
        Some((file, line)) if line > 0 => {
            let base = file.rsplit('/').next().unwrap_or(file);
            format!("{base}:{line}")
        }
        _ => logger.to_owned(),
    }
}

pub fn field_text(value: &Value) -> String {
    match value {
        Value::String(text) => {
            let plain = !text.is_empty()
                && text.chars().all(|ch| {
                    ch.is_ascii_alphanumeric() || matches!(ch, '-' | '_' | '.' | '/' | ':' | '@')
                });
            if plain {
                text.clone()
            } else {
                serde_json::to_string(text).unwrap_or_default()
            }
        }
        other => other.to_string(),
    }
}

/// Render one human-readable log line with an explicit clock and colour choice.
pub fn render_human_log<'a, I>(
    logger: &str,
    level: &str,
    event: &str,
    fields: I,
    source: Option<(&str, u32)>,
    timestamp_ns: u128,
    color: bool,
) -> String
where
    I: IntoIterator<Item = (&'a str, &'a Value)>,
{
    let level = level.to_ascii_lowercase();
    let location = short_file(source, logger);
    let timestamp = utc_timestamp_ms(timestamp_ns);
    // "2025-11-26T12:26:40.123+00:00" -> "11-26 12:26:40"
    let stamp = format!("{} {}", &timestamp[5..10], &timestamp[11..19]);

    let mut output = String::with_capacity(96 + event.len());
    if color {
        let _ = write!(
            output,
            "{}{}{} {}{}{} [{}] ",
            level_color(&level),
            level,
            RESET,
            GREY,
            stamp,
            RESET,
            location,
        );
    } else {
        let _ = write!(output, "{level} {stamp} [{location}] ");
    }
    output.push_str(event);
    let mut entries: Vec<(&str, String)> = fields
        .into_iter()
        .map(|(key, value)| (key, field_text(value)))
        .collect();
    entries.sort_by(|a, b| a.0.cmp(b.0));
    for (key, value) in entries {
        let _ = write!(output, " {key}={value}");
    }
    output
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum LogFormat {
    Human,
    Json,
}

fn log_format() -> LogFormat {
    static FORMAT: OnceLock<LogFormat> = OnceLock::new();
    *FORMAT.get_or_init(|| match std::env::var("TP_OBS_LOG_FORMAT").as_deref() {
        Ok("human") => LogFormat::Human,
        Ok("json") => LogFormat::Json,
        _ => {
            if std::io::stderr().is_terminal() {
                LogFormat::Human
            } else {
                LogFormat::Json
            }
        }
    })
}

fn use_color() -> bool {
    static COLOR: OnceLock<bool> = OnceLock::new();
    *COLOR.get_or_init(|| match std::env::var("TP_OBS_LOG_COLOR").as_deref() {
        Ok("always") => true,
        Ok("never") => false,
        _ => std::io::stderr().is_terminal(),
    })
}

/// Emit one event, choosing the format from the terminal and environment.
/// `file` / `line` come from the caller's `file!()` / `line!()` macros.
pub fn emit_event_at(
    logger: &str,
    level: &str,
    event: &str,
    file: &str,
    line: u32,
    fields: Map<String, Value>,
) {
    let line_text = match log_format() {
        LogFormat::Human => render_human_log(
            logger,
            level,
            event,
            fields.iter().map(|(key, value)| (key.as_str(), value)),
            Some((file, line)),
            now_ns(),
            use_color(),
        ),
        LogFormat::Json => render_json_log(
            logger,
            level,
            event,
            fields.iter().map(|(key, value)| (key.as_str(), value)),
            now_ns(),
            std::process::id(),
        ),
    };
    let stderr = std::io::stderr();
    let mut locked = stderr.lock();
    let _ = writeln!(locked, "{line_text}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const NS: u128 = 1_764_160_000_123_000_000;

    #[test]
    fn human_line_matches_the_reference_shape() {
        let fields = [("request_id", json!("req-1")), ("count", json!(3))];
        let line = render_human_log(
            "megalm.gateway.chat",
            "WARNING",
            "response_format_invalid",
            fields.iter().map(|(key, value)| (*key, value)),
            Some(("crates/server/src/replica_metrics.rs", 219)),
            NS,
            false,
        );
        assert_eq!(
            line,
            "warning 11-26 12:26:40 [replica_metrics.rs:219] response_format_invalid count=3 request_id=req-1"
        );
    }

    #[test]
    fn colours_only_wrap_the_level_and_grey_metadata() {
        let fields: [(&str, Value); 0] = [];
        let line = render_human_log(
            "megalm",
            "error",
            "failed",
            fields.iter().map(|(key, value)| (*key, value)),
            None,
            NS,
            true,
        );
        assert!(line.starts_with("\x1b[31merror\x1b[0m \x1b[90m11-26 12:26:40\x1b[0m [megalm]"));
    }

    #[test]
    fn field_values_are_quoted_only_when_needed() {
        assert_eq!(field_text(&json!("req-1")), "req-1");
        assert_eq!(field_text(&json!("a b")), "\"a b\"");
        assert_eq!(field_text(&json!(true)), "true");
        assert_eq!(field_text(&json!([1, 2])), "[1,2]");
    }
}
