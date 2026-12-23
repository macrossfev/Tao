//! 上下文自动压缩（Auto-Compact）。
//!
//! 以最近一次 API 响应的 `usage.input_tokens`（即整个请求上下文的真实规模）
//! 对比阈值（窗口 × 比例，默认 80%）判定；触发时把早期对话交给模型摘要，
//! 重组为「摘要 user 消息 + 最近几轮」，tool_use/tool_result 配对保持完整，
//! 并在 JSONL 写 `compact` 事件。

use crate::api::ApiClient;
use crate::jsonlog::JsonlLog;
use serde_json::{json, Value};

#[derive(Debug, Clone, Copy)]
pub struct CompactConfig {
    pub window: u64,
    pub ratio: f64,
}

impl CompactConfig {
    pub fn new(window: u64) -> Self {
        CompactConfig {
            window,
            ratio: 0.8,
        }
    }
    pub fn threshold(&self) -> u64 {
        (self.window as f64 * self.ratio) as u64
    }
}

/// 保留最近几轮（一问一答为两步，4 条 ≈ 2 轮）。
pub const KEEP_STEPS: usize = 4;

pub fn should_compact(last_input_tokens: u64, cfg: Option<&CompactConfig>) -> bool {
    match cfg {
        Some(c) => c.window > 0 && last_input_tokens >= c.threshold(),
        None => false,
    }
}

/// 该 user 消息是否是 tool_result 承载者（孤儿约束的关键）。
fn is_tool_result_msg(m: &Value) -> bool {
    m.get("role").and_then(|r| r.as_str()) == Some("user")
        && m.get("content")
            .and_then(|c| c.as_array())
            .and_then(|a| a.first())
            .and_then(|b| b.get("type"))
            .and_then(|t| t.as_str())
            == Some("tool_result")
}

/// 选出 keep 段起点：保证 keep 段不以孤儿 tool_result 开头（起点若是
/// tool_result 承载者则前移到其 tool_use 主人），摘要段为完整前缀。
pub fn safe_keep_start(messages: &[Value], want: usize) -> usize {
    if messages.is_empty() {
        return 0;
    }
    let mut idx = messages.len().saturating_sub(want);
    while idx > 0 && is_tool_result_msg(&messages[idx]) {
        idx -= 1;
    }
    idx
}

/// 执行压缩：调模型摘要早期对话并原地重写 `messages`。
/// 压缩空间不足（没什么可压）返回 Ok(false)；成功返回 Ok(true)。
pub fn compact_messages(
    client: &ApiClient,
    model: &str,
    messages: &mut Vec<Value>,
    log: &JsonlLog,
    before_tokens: u64,
) -> Result<bool, String> {
    let idx = safe_keep_start(messages, KEEP_STEPS);
    if idx == 0 {
        return Ok(false); // 早期段为空，无从压缩
    }
    let early_json = serde_json::to_string(&messages[..idx]).unwrap_or_default();
    let keep: Vec<Value> = messages[idx..].to_vec();

    let summarize_system =
        "你是会话摘要器。把给出的对话历史压缩成简洁中文摘要（不超过 500 字），\
         保留：用户核心目标、已完成的关键操作与结果、未完成事项、重要决定。直接输出摘要正文，不要客套。";
    let summarize_body = serde_json::json!({
        "model": ApiClient::wire_model(model),
        "max_tokens": 2048,
        "system": summarize_system,
        "messages": [
            {"role": "user", "content": json!([
                {"type": "text", "text": format!("请摘要以下对话历史：\n\n{}", early_json)}
            ])}
        ],
        "stream": true,
    });
    let mut summary = String::new();
    {
        let resp = client.stream_message(&summarize_body, &mut |t| summary.push_str(t))?;
        summary = resp.text;
    }
    if summary.trim().is_empty() {
        return Err("摘要响应为空".to_string());
    }

    let before_msgs = messages.len();
    let mut new_msgs = Vec::with_capacity(keep.len() + 1);
    new_msgs.push(json!({
        "role": "user",
        "content": json!([
            {"type": "text", "text": format!(
                "[会话已自动压缩] 早期对话摘要如下（原 {} 条消息 → 摘要 {} 字）：\n\n{}\n\n（以下为最近对话）",
                idx,
                summary.chars().count(),
                summary.trim()
            )}
        ])
    }));
    new_msgs.extend(keep);
    *messages = new_msgs;

    log.write(json!({
        "type": "compact",
        "timestamp": crate::util::iso8601_now(),
        "message": {
            "before_tokens": before_tokens,
            "before_msgs": before_msgs,
            "after_msgs": messages.len(),
            "summary_chars": summary.chars().count(),
        },
    }));
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_threshold_and_should_compact() {
        let c = CompactConfig::new(10_000);
        assert_eq!(c.threshold(), 8_000);
        assert!(!should_compact(7_999, Some(&c)));
        assert!(should_compact(8_000, Some(&c)));
        assert!(!should_compact(999_999, None), "无配置不压缩");
        assert!(!should_compact(999_999, Some(&CompactConfig::new(0))), "窗口 0 不压缩");
    }

    fn u(text: &str) -> Value {
        json!({"role": "user", "content": json!([{"type": "text", "text": text}])})
    }
    fn a(text: &str) -> Value {
        json!({"role": "assistant", "content": json!([{"type": "text", "text": text}])})
    }
    fn tr(id: &str) -> Value {
        json!({"role": "user", "content": json!([
            {"type": "tool_result", "tool_use_id": id, "content": "r"}
        ])})
    }
    fn tu(id: &str) -> Value {
        json!({"role": "assistant", "content": json!([
            {"type": "tool_use", "id": id, "name": "Bash", "input": {}}
        ])})
    }

    #[test]
    fn test_safe_keep_start_avoids_orphan_tool_result() {
        // 序列: u, a, tu(t1), tr(t1), a, u, tu(t2), tr(t2)
        let msgs = vec![u("q1"), a("r1"), tu("t1"), tr("t1"), u("q2"), a("r2"), tu("t2"), tr("t2")];
        // want=2 → 起点落在 idx 6（tr(t2) 孤儿）→ 前移到 idx 6? 6 是 tu(t2)？数：0u 1a 2tu 3tr 4u 5a 6tu 7tr
        let idx = safe_keep_start(&msgs, 2);
        assert_eq!(idx, 6, "want=2 从 6(tr) 前移到 6? 实为 6 是 tu(t2)——keep 含配对");
        // 直接核红线：keep 段第一条不是 tool_result
        let keep = &msgs[idx..];
        assert!(!is_tool_result_msg(&keep[0]));

        // want=3 → 起点 5（a）OK
        let idx = safe_keep_start(&msgs, 3);
        assert_eq!(idx, 5);
        assert!(!is_tool_result_msg(&msgs[idx..][0]));

        // want=4 → 起点 4（u q2）OK
        let idx = safe_keep_start(&msgs, 4);
        assert_eq!(idx, 4);

        // 极端：want 覆盖到头
        let idx = safe_keep_start(&msgs, 100);
        assert_eq!(idx, 0);
    }

    #[test]
    fn test_safe_keep_start_edge_cases() {
        assert_eq!(safe_keep_start(&[], 4), 0);
        let only_tr = vec![tr("x")];
        assert_eq!(safe_keep_start(&only_tr, 1), 0, "无 tool_use 主人可移时回到 0");
    }
}
