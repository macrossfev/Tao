//! 标准 JSONL 会话日志：逐条实时追加。
//!
//! 字段对齐 tao `session_reader` 可读口径：`type` / `timestamp` /
//! `message` / `usage`。写入的行类型：
//! - `user`      用户输入（或 tool_result 回传）
//! - `assistant` 模型回复（含 text / tool_use content blocks）
//! - `result`    一轮问答的收尾摘要

use serde_json::{json, Value};
use std::fs::OpenOptions;
use std::io::Write;
use std::path::Path;

pub struct JsonlLog {
    path: std::path::PathBuf,
    pub cursor: Option<crate::continuity::Cursor>,
}

impl JsonlLog {
    pub fn new(path: &Path) -> std::io::Result<JsonlLog> {
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                std::fs::create_dir_all(parent)?;
            }
        }
        Ok(JsonlLog {
            path: path.to_path_buf(),
            cursor: None,
        })
    }

    /// 切会话和挂断点前必须知道是否写成，不走普通日志的尽力写入。
    pub fn durable(&self, record: Value) -> std::io::Result<()> {
        let mut f = OpenOptions::new().create(true).append(true).open(&self.path)?;
        writeln!(f, "{}", record)?;
        f.sync_all()
    }

    /// 追加一行（实时 flush）。
    pub fn write(&self, record: Value) {
        let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&self.path) else {
            eprintln!("[tao-agent] JSONL 日志打开失败: {}", self.path.display());
            return;
        };
        let _ = writeln!(f, "{}", record);
        let _ = f.flush();
    }

    /// 用户输入行。
    pub fn log_user(&self, content: &Value) {
        self.write(json!({
            "type": "user",
            "timestamp": crate::util::iso8601_now(),
            "message": { "role": "user", "content": content },
        }));
    }

    /// 工具结果行（对齐 claude 口径：`toolUseResult` 顶层字段供提问卡回填答案）。
    pub fn log_tool_results(&self, tool_results: &Value, tool_use_result: Option<&Value>) {
        let mut rec = json!({
            "type": "user",
            "timestamp": crate::util::iso8601_now(),
            "message": { "role": "user", "content": tool_results },
        });
        if let Some(tur) = tool_use_result {
            rec["toolUseResult"] = tur.clone();
        }
        self.write(rec);
    }

    /// 模型回复行（对齐 claude 口径：model 与 usage 都在 message 里，
    /// model 保留原样含 `[1m]`——后端 telemetry 按它判窗口档）。
    pub fn log_assistant(&self, content: &Value, model: &str, usage: Option<&Value>) {
        let mut message = json!({
            "role": "assistant",
            "content": content,
            "model": model,
        });
        if let Some(u) = usage {
            message["usage"] = u.clone();
        }
        let rec = json!({
            "type": "assistant",
            "timestamp": crate::util::iso8601_now(),
            "message": message,
        });
        self.write(rec);
    }

    /// 一轮收尾摘要行。
    pub fn log_result(&self, summary: &str, turns: usize, usage: Option<&Value>) {
        self.write(json!({
            "type": "result",
            "timestamp": crate::util::iso8601_now(),
            "message": { "summary": summary, "turns": turns },
            "usage": usage,
        }));
    }

    /// 事件行（DEV-TAO-4：interrupted 等非消息事件；transcript 解析按 type
    /// 取 user/assistant，其余类型天然跳过，不影响网页气泡流）。
    pub fn log_event(&self, kind: &str, summary: &str) {
        self.write(json!({
            "type": kind,
            "timestamp": crate::util::iso8601_now(),
            "message": { "summary": summary },
        }));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_jsonl_write_and_read_back() {
        let dir = std::env::temp_dir().join(format!("tao-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("s.jsonl");
        let log = JsonlLog::new(&path).unwrap();
        log.log_user(&json!("你好"));
        log.log_assistant(
            &json!([{"type":"text","text":"在"}]),
            "glm-5.3-flash[1m]",
            Some(&json!({"input_tokens":1,"output_tokens":2})),
        );
        log.log_tool_results(
            &json!([{"type":"tool_result","tool_use_id":"t1","content":"ok"}]),
            Some(&json!({"answers": {"问题": "答案"}})),
        );
        log.log_result("done", 1, None);

        let content = std::fs::read_to_string(&path).unwrap();
        let lines: Vec<&str> = content.lines().collect();
        assert_eq!(lines.len(), 4);
        let r0: Value = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0["type"], "user");
        assert_eq!(r0["message"]["role"], "user");
        assert!(r0["timestamp"].is_string());
        let r1: Value = serde_json::from_str(lines[1]).unwrap();
        assert_eq!(r1["type"], "assistant");
        // claude 口径：model 与 usage 都在 message 里，model 保留 [1m]
        assert_eq!(r1["message"]["model"], "glm-5.3-flash[1m]");
        assert_eq!(r1["message"]["usage"]["output_tokens"], 2);
        let r2: Value = serde_json::from_str(lines[2]).unwrap();
        assert_eq!(r2["type"], "user");
        assert_eq!(r2["toolUseResult"]["answers"]["问题"], "答案");
        let r3: Value = serde_json::from_str(lines[3]).unwrap();
        assert_eq!(r3["type"], "result");
        assert_eq!(r3["message"]["turns"], 1);
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_jsonl_appends_not_truncates() {
        let dir = std::env::temp_dir().join(format!("tao-test2-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("s.jsonl");
        {
            let log = JsonlLog::new(&path).unwrap();
            log.log_user(&json!("a"));
        }
        {
            let log = JsonlLog::new(&path).unwrap();
            log.log_user(&json!("b"));
        }
        let content = std::fs::read_to_string(&path).unwrap();
        assert_eq!(content.lines().count(), 2, "重开日志不得截断旧内容");
        std::fs::remove_dir_all(&dir).ok();
    }
}
