//! 按会话文件载入历史（ENG-3，2026-12-18）：自研席位「接着聊」时席位带会话号重拉，拉起器把那条对话的
//! 会话文件原样传给 `--session-file` 并带 `--load-history`——这里把文件里的对话装进会话内存，
//! 引擎从接着上次的地方往下聊（新话照旧追加写进同一份文件）。
//!
//! 规矩：
//! - 只认 `type`：只收 `user` 与 `assistant` 的行；`result`、事件、`clear`、`compact` 都跳过，
//!   别的行哪怕带着 `message.content` 也不算对话。
//! - 解析不了的行跳过，不整份报错：引擎被杀时写了半截的、磁盘满写坏的（不是 UTF-8 的）都只算一行坏的。
//! - `user` 的内容是字符串就包成「一个文字块」（对齐 `Session::push_user_text`），是块数组原样收。
//! - 没有真东西的行不装（空数组、只有空文字块）：空消息接口多半不收，装了一条后面每轮都发不出去。
//! - 工具结果里的图片块换成一句文字（旧截图占上下文，载入时不带）。
//! - 末尾半截的工具调用不装：最后一条是带 `tool_use` 的 assistant 而后面没有对应结果，接口会拒。
//! - 按字节预算从尾部往前装；停的位置往前挪到最近的一条「普通用户话」（不是工具结果的承载者）——
//!   一问一答、一对 `tool_use`／`tool_result` 都不拆开；裁过就在最前面加一条说明。
//! - 整份都装得下而文件开头是孤儿工具结果或 assistant（接口要求第一句是 user）才剔开头；裁过的不剔——
//!   留段最前面有那条说明，后面紧跟一对工具调用是合法的。
//! - 只读文件，不改写。
//! - 只有带了 `--load-history` 才读文件（`load_for_start`）：别的路径带着旧文件重启，不莫名其妙装一整段旧历史。

use serde_json::{json, Value};
use std::fs::File;
use std::io::{self, BufRead, BufReader};
use std::path::Path;

/// 默认预算（装进来的消息按 JSON 序列化后的字节数）。
pub const DEFAULT_MAX_BYTES: usize = 96 * 1024;
/// 环境变量：改预算（正整数，字节）。
pub const MAX_BYTES_ENV: &str = "TAO_RESUME_HISTORY_MAX_BYTES";

/// 图片块换成的这句文字。
pub const IMAGE_NOTE: &str = "（图片略：载入历史时不带旧图）";

#[derive(Debug, Default, PartialEq)]
pub struct LoadedHistory {
    pub messages: Vec<Value>,
    /// 文件里 user／assistant 行的总数（认得出、有真东西的）
    pub total: usize,
    /// 没装进来的条数（按预算裁掉的，加上开头被剔的孤儿结果／assistant）
    pub trimmed: usize,
    /// 末尾被剔掉的半截工具调用条数
    pub dropped_dangling: usize,
}

/// 预算：环境变量给了正整数就用它；没给、而配了自动压缩窗口（tokens），取「窗口 tokens 数」与默认值里
/// 小的那个——按 1 字节当 1 token 保守估（中文多算、英文 JSON 少算），装进来的不至于一开口就顶到窗口。
pub fn max_bytes(env_val: Option<&str>, compact_window: Option<u64>) -> usize {
    if let Some(v) = env_val.and_then(|s| s.trim().parse::<usize>().ok()) {
        if v > 0 {
            return v;
        }
    }
    match compact_window {
        Some(w) if w > 0 => (w as usize).min(DEFAULT_MAX_BYTES),
        _ => DEFAULT_MAX_BYTES,
    }
}

fn is_type(v: &Value, t: &str) -> bool {
    v.get("type").and_then(|x| x.as_str()) == Some(t)
}

fn is_role(msg: &Value, role: &str) -> bool {
    msg.get("role").and_then(|r| r.as_str()) == Some(role)
}

/// 一条 tool_result 的内容：块数组里的 image 块换成文字块；其余原样。
fn strip_images(content: &Value) -> Value {
    match content {
        Value::Array(blocks) => Value::Array(
            blocks
                .iter()
                .map(|b| {
                    if is_type(b, "image") {
                        json!({ "type": "text", "text": IMAGE_NOTE })
                    } else {
                        b.clone()
                    }
                })
                .collect(),
        ),
        other => other.clone(),
    }
}

/// user 消息的内容统一成块数组；认不出（没有内容、或是别的形状）回 None。
fn user_blocks(content: &Value) -> Option<Vec<Value>> {
    match content {
        Value::String(s) => Some(vec![json!({ "type": "text", "text": s })]),
        Value::Array(blocks) => Some(
            blocks
                .iter()
                .map(|b| {
                    if is_type(b, "tool_result") {
                        let mut t = b.clone();
                        if let Some(c) = t.get("content") {
                            t["content"] = strip_images(c);
                        }
                        t
                    } else {
                        b.clone()
                    }
                })
                .collect(),
        ),
        _ => None,
    }
}

fn assistant_blocks(content: &Value) -> Option<Vec<Value>> {
    match content {
        Value::String(s) => Some(vec![json!({ "type": "text", "text": s })]),
        Value::Array(blocks) => Some(blocks.to_vec()),
        _ => None,
    }
}

/// 一条消息里有没有真东西：空数组、或只有空文字块（模型偶尔回空的）不算。
fn has_substance(blocks: &[Value]) -> bool {
    blocks.iter().any(|b| {
        !(is_type(b, "text")
            && b.get("text")
                .and_then(|t| t.as_str())
                .map_or(true, |t| t.trim().is_empty()))
    })
}

fn content_array(msg: &Value) -> Option<&Vec<Value>> {
    msg.get("content").and_then(|c| c.as_array())
}

/// 末尾半截：带 `tool_use` 的 assistant（后面没有对应结果）。
fn is_dangling_tool_use(msg: &Value) -> bool {
    is_role(msg, "assistant")
        && content_array(msg).map_or(false, |a| a.iter().any(|b| is_type(b, "tool_use")))
}

/// 工具结果的承载者（user 消息、第一个块是 tool_result）。
fn is_tool_result_msg(msg: &Value) -> bool {
    is_role(msg, "user")
        && content_array(msg)
            .and_then(|a| a.first())
            .map_or(false, |b| is_type(b, "tool_result"))
}

fn msg_bytes(m: &Value) -> usize {
    serde_json::to_vec(m).map(|v| v.len()).unwrap_or(0)
}

/// 读文件，把 user／assistant 行变成接口形状的消息（还没按预算裁、没剔半截）。
fn read_messages(path: &Path) -> io::Result<Vec<Value>> {
    let file = File::open(path)?;
    let mut out = Vec::new();
    // 按字节切行：不是 UTF-8 的半截行也只当一行坏的跳过（按文字读会整份报错）
    for line in BufReader::new(file).split(b'\n') {
        let line = line?;
        if line.iter().all(|b| b.is_ascii_whitespace()) {
            continue;
        }
        let Ok(rec) = serde_json::from_slice::<Value>(&line) else {
            continue;
        };
        let content = rec.get("message").and_then(|m| m.get("content"));
        let blocks = if is_type(&rec, "user") {
            content.and_then(user_blocks).map(|b| (json!("user"), b))
        } else if is_type(&rec, "assistant") {
            content.and_then(assistant_blocks).map(|b| (json!("assistant"), b))
        } else {
            None
        };
        if let Some((role, blocks)) = blocks {
            if has_substance(&blocks) {
                out.push(json!({ "role": role, "content": blocks }));
            }
        }
    }
    Ok(out)
}

/// 按会话文件载入历史。文件不在＝空（照旧空会话，不算错）。
pub fn load_history(path: &Path, max_bytes: usize) -> io::Result<LoadedHistory> {
    let mut all = match read_messages(path) {
        Ok(v) => v,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(LoadedHistory::default()),
        Err(e) => return Err(e),
    };
    let total = all.len();
    let mut dropped_dangling = 0;
    loop {
        let dangling = all.last().map_or(false, is_dangling_tool_use);
        if !dangling {
            break;
        }
        all.pop();
        dropped_dangling += 1;
    }
    // 预算：从尾部往前累加，超了就停；至少留最后一条
    let mut cut = all.len();
    let mut sum = 0usize;
    while cut > 0 {
        let b = msg_bytes(&all[cut - 1]);
        if cut < all.len() && sum + b > max_bytes {
            break;
        }
        sum += b;
        cut -= 1;
    }
    // 停的位置往前挪到最近的一条「普通用户话」：不拆开一对 tool_use／tool_result，也不让一句答话离开它的问题
    while cut > 0 && !(is_role(&all[cut], "user") && !is_tool_result_msg(&all[cut])) {
        cut -= 1;
    }
    let mut trimmed = cut;
    let mut messages: Vec<Value> = all[cut..].to_vec();
    // 整份都装得下、而文件开头就是孤儿工具结果或 assistant：剔掉（接口要求第一句是 user）。
    // 裁过的（cut > 0）不在这里剔——最前面会加一条 user 的说明，后面紧跟一对工具调用是合法的
    if cut == 0 {
        while messages
            .first()
            .map_or(false, |m| is_tool_result_msg(m) || is_role(m, "assistant"))
        {
            messages.remove(0);
            trimmed += 1;
        }
    }
    if trimmed > 0 {
        messages.insert(
            0,
            json!({
                "role": "user",
                "content": [{
                    "type": "text",
                    "text": format!(
                        "[载入历史] 这场对话更早的 {} 条没载入（只带最近的一段）；需要时请翻会话记录或问用户。",
                        trimmed
                    ),
                }],
            }),
        );
    }
    Ok(LoadedHistory { messages, total, trimmed, dropped_dangling })
}

/// 启动载入的结果（`main.rs` 只认这四种）。
#[derive(Debug, PartialEq)]
pub enum StartLoad {
    /// 没带 `--load-history`：不读文件
    NotRequested,
    /// 带了旗标，但文件里没有可载入的对话（文件不在、或一条 user／assistant 都没有）
    NothingToLoad,
    /// 装进来了：用的预算与载入结果
    Loaded { max_bytes: usize, history: LoadedHistory },
    /// 文件读不了：照旧空会话，不让席位起不来
    Failed(String),
}

/// 启动时载不载、怎么载，都在这里定（`main.rs` 调一次）：带了旗标才读文件；
/// 预算先看环境变量，没给再按压缩窗口与默认值（`max_bytes`）。
pub fn load_for_start(flag: bool, env_val: Option<&str>, compact_window: Option<u64>, path: &Path) -> StartLoad {
    if !flag {
        return StartLoad::NotRequested;
    }
    let max_bytes = max_bytes(env_val, compact_window);
    match load_history(path, max_bytes) {
        Ok(h) if h.total > 0 => StartLoad::Loaded { max_bytes, history: h },
        Ok(_) => StartLoad::NothingToLoad,
        Err(e) => StartLoad::Failed(e.to_string()),
    }
}

/// 载入结果的一句摘要：屏幕打一行、会话文件里记一条 `history_loaded` 事件（页面与量尺按它核对）。
/// 「装进」不把最前面那条说明算在内，装进＋没带＋剔掉半截＝文件里共几条。
pub fn loaded_brief(max_bytes: usize, h: &LoadedHistory) -> String {
    let loaded = h.total - h.trimmed - h.dropped_dangling;
    let notice = if h.trimmed > 0 { "｜最前面加 1 条说明" } else { "" };
    format!(
        "装进 {} 条｜文件里共 {} 条｜预算 {} 字节｜没带 {} 条｜末尾半截剔掉 {} 条{}",
        loaded, h.total, max_bytes, h.trimmed, h.dropped_dangling, notice
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp_file(name: &str, lines: &[Value]) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("tao-hist-{}-{}", std::process::id(), name));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("s.jsonl");
        let mut text = String::new();
        for v in lines {
            text.push_str(&v.to_string());
            text.push('\n');
        }
        std::fs::write(&path, text).unwrap();
        path
    }

    /// 放一份按字节的会话文件（坏行、不是 UTF-8 的行用）。
    fn tmp_bytes_file(name: &str, bytes: &[u8]) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("tao-hist-{}-{}", std::process::id(), name));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("s.jsonl");
        std::fs::write(&path, bytes).unwrap();
        path
    }

    /// 几行好记录的原始字节（每行后带换行）。
    fn joined(lines: &[Value]) -> Vec<u8> {
        let mut bytes = Vec::new();
        for v in lines {
            bytes.extend_from_slice(v.to_string().as_bytes());
            bytes.push(b'\n');
        }
        bytes
    }

    fn rec(rtype: &str, content: Value) -> Value {
        json!({ "type": rtype, "timestamp": "2026-12-18T01:00:00Z", "message": { "role": rtype, "content": content } })
    }
    fn text(t: &str) -> Value {
        json!({ "type": "text", "text": t })
    }
    fn tool_use(id: &str) -> Value {
        json!({ "type": "tool_use", "id": id, "name": "Read", "input": { "file_path": "x" } })
    }
    fn tool_result(id: &str, content: &str) -> Value {
        json!({ "type": "tool_result", "tool_use_id": id, "content": content })
    }
    fn u(text_value: &str) -> Value {
        rec("user", json!([text(text_value)]))
    }
    fn a(blocks: Value) -> Value {
        rec("assistant", blocks)
    }
    fn roles(h: &LoadedHistory) -> Vec<String> {
        h.messages.iter().map(|m| m["role"].as_str().unwrap_or("").to_string()).collect()
    }
    fn cleanup(p: &std::path::Path) {
        let _ = std::fs::remove_dir_all(p.parent().unwrap());
    }

    #[test]
    fn test_plain_dialog_and_skipped_lines() {
        let p = tmp_file(
            "plain",
            &[
                json!({ "type": "clear", "timestamp": "t", "prev_file": "a", "new_file": "b" }),
                u("一"),
                a(json!([text("答")])),
                json!({ "type": "result", "timestamp": "t", "message": { "summary": "done" } }),
                json!({ "type": "interrupted", "timestamp": "t", "message": { "summary": "x" } }),
                json!({ "type": "compact", "timestamp": "t", "message": { "before_msgs": 3 } }),
                rec("user", json!("二")),
                a(json!([text("答二")])),
            ],
        );
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant", "user", "assistant"]);
        assert_eq!((h.total, h.trimmed, h.dropped_dangling), (4, 0, 0));
        // 字符串内容的 user 行也包成「一个文字块」
        assert_eq!(h.messages[2]["content"], json!([text("二")]));
        assert_eq!(h.messages[1]["content"], json!([text("答")]));
        cleanup(&p);
    }

    #[test]
    fn test_only_type_decides_even_with_content() {
        // 事件行哪怕带着 message.role 与 message.content（以后加了流式之类的行就会这样），也不算对话：只认 type
        let ev = json!({ "type": "stream_event", "timestamp": "t", "message": { "role": "assistant", "content": [text("半截")] } });
        let p = tmp_file("typeonly", &[u("一"), ev.clone(), a(json!([text("答")])), ev]);
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant"]);
        assert_eq!((h.total, h.trimmed, h.dropped_dangling), (2, 0, 0));
        cleanup(&p);
    }

    #[test]
    fn test_string_content_wrapped_for_both_roles() {
        let p = tmp_file("str", &[rec("user", json!("问")), rec("assistant", json!("答"))]);
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant"]);
        assert_eq!(h.messages[0]["content"], json!([text("问")]));
        assert_eq!(h.messages[1]["content"], json!([text("答")]));
        cleanup(&p);
    }

    #[test]
    fn test_line_without_content_skipped() {
        // 没有 message.content（或不是字符串／数组）的 user／assistant 行认不出：跳过
        let p = tmp_file(
            "nocontent",
            &[
                json!({ "type": "user", "timestamp": "t", "message": {} }),
                json!({ "type": "assistant", "timestamp": "t", "message": { "role": "assistant", "content": 123 } }),
                u("在"),
                a(json!([text("答")])),
            ],
        );
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant"]);
        assert_eq!((h.total, h.trimmed), (2, 0));
        cleanup(&p);
    }

    #[test]
    fn test_lines_without_substance_skipped() {
        // 空数组、只有空文字块的 user／assistant 行：不装（装了接口多半不收，后面每轮都发不出去）
        let p = tmp_file(
            "nosubstance",
            &[u("一"), a(json!([])), a(json!([text(""), text("   ")])), rec("user", json!([])), rec("user", json!([text("")])), a(json!([text("答")]))],
        );
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant"]);
        assert_eq!((h.total, h.trimmed), (2, 0));
        cleanup(&p);
    }

    #[test]
    fn test_bad_line_does_not_fail_the_load() {
        // 引擎被杀时最后一行可能只写了一半：坏行跳过，前面的照装，不整份报错
        let mut bytes = joined(&[u("一"), a(json!([text("答")])), u("二")]);
        bytes.extend_from_slice(b"{\"type\":\"assistant\",\"timestamp\":\"t\",\"message\":{\"role\":\"assista");
        let p = tmp_bytes_file("badline", &bytes);
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant", "user"]);
        assert_eq!((h.total, h.trimmed), (3, 0));
        cleanup(&p);
    }

    #[test]
    fn test_invalid_utf8_line_skipped() {
        // 磁盘满写坏了半截的多字节字：按字节切行只当一行坏的跳过，前面的照装
        let mut bytes = joined(&[u("一"), a(json!([text("答")]))]);
        bytes.extend_from_slice(b"{\"type\":\"assistant\",\"timestamp\":\"t\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"\xe4\xb8");
        let p = tmp_bytes_file("badutf8", &bytes);
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant"]);
        assert_eq!((h.total, h.trimmed), (2, 0));
        cleanup(&p);
    }

    #[test]
    fn test_missing_file_is_empty_not_error() {
        let h = load_history(Path::new("/nonexistent-dir-for-test/x.jsonl"), DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(h, LoadedHistory::default());
    }

    #[test]
    fn test_file_without_dialog_is_empty() {
        let p = tmp_file("empty", &[json!({ "type": "result", "timestamp": "t" })]);
        std::fs::write(&p, "不是 JSON 的一行\n\n   \n".to_string()).unwrap();
        assert_eq!(load_history(&p, DEFAULT_MAX_BYTES).unwrap(), LoadedHistory::default());
        cleanup(&p);
    }

    #[test]
    fn test_tool_roundtrip_kept_whole() {
        let p = tmp_file(
            "tools",
            &[u("看文件"), a(json!([tool_use("t1")])), rec("user", json!([tool_result("t1", "内容")])), a(json!([text("好")]))],
        );
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant", "user", "assistant"]);
        assert_eq!(h.messages[1]["content"][0]["id"], "t1");
        assert_eq!(h.messages[2]["content"][0]["tool_use_id"], "t1");
        assert_eq!(h.messages[2]["content"][0]["content"], "内容");
        assert_eq!(h.trimmed, 0);
        cleanup(&p);
    }

    #[test]
    fn test_trailing_tool_result_not_dangling() {
        // 一轮停在「工具结果回来了、模型还没接着答」：末尾的工具结果不算半截（半截只看带 tool_use 的 assistant），原样装
        let p = tmp_file(
            "tailresult",
            &[u("看"), a(json!([tool_use("t1")])), rec("user", json!([tool_result("t1", "内容")]))],
        );
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user", "assistant", "user"]);
        assert_eq!(h.messages[2]["content"][0]["tool_use_id"], "t1");
        assert_eq!((h.total, h.trimmed, h.dropped_dangling), (3, 0, 0));
        cleanup(&p);
    }

    #[test]
    fn test_trailing_dangling_tool_use_dropped() {
        // 被打断的那一轮：模型要调工具、结果还没回来——末尾的半截 assistant 不装（连着几条都这样逐条剔）
        let p = tmp_file("dangling", &[u("做"), a(json!([tool_use("t1")])), a(json!([tool_use("t2")]))]);
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!(roles(&h), ["user"]);
        assert_eq!((h.total, h.dropped_dangling, h.trimmed), (3, 2, 0));
        cleanup(&p);
    }

    #[test]
    fn test_budget_cut_never_splits_a_tool_pair() {
        // 预算只够「工具结果＋收尾」：停的位置落在工具结果上，往前挪到最近的一条普通用户话——
        // 那一对 tool_use／tool_result 连着它的问题一起留着；更早的一问一答算没装进来
        let big = "x".repeat(2000);
        let p = tmp_file(
            "cut",
            &[u("更早的问"), a(json!([text("更早的答")])), u("第一句"), a(json!([tool_use("t1")])),
              rec("user", json!([tool_result("t1", big.as_str())])), a(json!([text("收尾")]))],
        );
        let last = json!({ "role": "assistant", "content": [text("收尾")] });
        let res = json!({ "role": "user", "content": [tool_result("t1", big.as_str())] });
        let max = msg_bytes(&last) + msg_bytes(&res) + 5;
        let h = load_history(&p, max).unwrap();
        assert_eq!(roles(&h), ["user", "user", "assistant", "user", "assistant"]);
        assert_eq!(h.messages[1]["content"][0]["text"], "第一句");  // 问题留着
        assert_eq!(h.messages[2]["content"][0]["id"], "t1");       // 工具调用与它的结果在一起
        assert_eq!(h.messages[3]["content"][0]["tool_use_id"], "t1");
        assert!(h.messages[0]["content"][0]["text"].as_str().unwrap().contains("2 条没载入"));
        assert_eq!((h.total, h.trimmed, h.dropped_dangling), (6, 2, 0));
        cleanup(&p);
    }

    #[test]
    fn test_budget_cut_moves_back_to_the_question() {
        // 预算停下时留在半路的是一句答话（它前面那句问话很长、装不下）：往前挪回它的那句问话——
        // 宁可超预算多带这一问一答，也不让答话离开问题；挪到头正好整份都留下，就不加说明
        let big = "y".repeat(2000);
        let p = tmp_file(
            "moveback",
            &[u(big.as_str()), a(json!([text("答")])), u("再问"), a(json!([text("再答")]))],
        );
        let first = json!({ "role": "assistant", "content": [text("答")] });
        let q = json!({ "role": "user", "content": [text("再问")] });
        let last = json!({ "role": "assistant", "content": [text("再答")] });
        let max = msg_bytes(&first) + msg_bytes(&q) + msg_bytes(&last) + 1;
        let h = load_history(&p, max).unwrap();
        assert_eq!(roles(&h), ["user", "assistant", "user", "assistant"]);
        assert_eq!(h.messages[0]["content"][0]["text"], big.as_str()); // 是那句长问话本身，不是说明
        assert_eq!(h.messages[1]["content"][0]["text"], "答");
        assert_eq!((h.total, h.trimmed), (4, 0));
        cleanup(&p);
    }

    #[test]
    fn test_budget_loads_exactly_what_fits() {
        // 十问十答：预算正好够最后三对（多给 1 字节、不够再带一条）——装进来的就是这三对（6 条）；
        // 既不多装（不裁）也不少装（裁得过狠）
        let say = |i: usize| format!("答{}{}", i, "长".repeat(40));
        let lines: Vec<Value> = (0..10).flat_map(|i| [u(&format!("问{}", i)), a(json!([text(&say(i))]))]).collect();
        let p = tmp_file("exact", &lines);
        let bytes_of = |i: usize| {
            msg_bytes(&json!({ "role": "user", "content": [text(&format!("问{}", i))] }))
                + msg_bytes(&json!({ "role": "assistant", "content": [text(&say(i))] }))
        };
        let max = bytes_of(7) + bytes_of(8) + bytes_of(9) + 1;
        let h = load_history(&p, max).unwrap();
        assert_eq!(roles(&h), ["user", "user", "assistant", "user", "assistant", "user", "assistant"]);
        assert_eq!(h.messages[1]["content"][0]["text"], "问7");
        assert_eq!(h.messages.last().unwrap()["content"][0]["text"], say(9));
        assert!(h.messages[0]["content"][0]["text"].as_str().unwrap().contains("14 条没载入"));
        assert_eq!((h.total, h.trimmed, h.dropped_dangling), (20, 14, 0));
        cleanup(&p);
    }

    #[test]
    fn test_budget_keeps_last_message_when_it_alone_exceeds() {
        // 预算连最后一句（人刚问、模型还没答的那句）都装不下：至少留最后一条（不然续接等于没续上），其余算没带
        let huge = "长".repeat(3000);
        let p = tmp_file(
            "oversize",
            &[u("更早的问"), a(json!([text("更早的答")])), u(huge.as_str())],
        );
        let h = load_history(&p, 10).unwrap();
        assert_eq!(roles(&h), ["user", "user"]);
        assert!(h.messages[0]["content"][0]["text"].as_str().unwrap().contains("2 条没载入"));
        assert_eq!(h.messages[1]["content"][0]["text"], huge.as_str());
        assert_eq!((h.total, h.trimmed), (3, 2));
        cleanup(&p);
    }

    #[test]
    fn test_budget_keeps_tail_and_prepends_notice() {
        let lines: Vec<Value> = (0..20)
            .flat_map(|i| [u(&format!("问{}", i)), a(json!([text(&format!("答{}", "长".repeat(300)))]) )])
            .collect();
        let p = tmp_file("tail", &lines);
        let full = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        assert_eq!((full.total, full.trimmed), (40, 0));
        let small = load_history(&p, 4000).unwrap();
        assert!(small.trimmed > 0 && small.trimmed < 40);
        assert_eq!(small.messages.last(), full.messages.last());    // 尾部原样在
        assert_eq!(small.total, 40);
        assert_eq!(small.messages[0]["role"], "user");              // 开头是那条说明
        assert!(small.messages[0]["content"][0]["text"].as_str().unwrap().contains("没载入"));
        assert_eq!(small.messages[1], full.messages[full.messages.len() - (small.messages.len() - 1)]);
        cleanup(&p);
    }

    #[test]
    fn test_image_block_replaced_by_text() {
        let content = json!([text("摘要"), { "type": "image", "source": { "type": "base64", "media_type": "image/png", "data": "AAAA" } }]);
        let p = tmp_file("img", &[u("看图"), a(json!([tool_use("t1")])), rec("user", json!([{ "type": "tool_result", "tool_use_id": "t1", "content": content }]))]);
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        // 末尾这条工具结果没有后续答话：它不算半截（半截只看带 tool_use 的 assistant），原样装
        assert_eq!(h.messages[2]["content"][0]["content"], json!([text("摘要"), text(IMAGE_NOTE)]));
        cleanup(&p);
    }

    #[test]
    fn test_leading_orphan_result_and_assistant_dropped() {
        // 文件开头就是孤儿工具结果、接着又是 assistant：接口要求第一句是 user，开头这几条剔掉并计入没带
        let p = tmp_file(
            "lead",
            &[rec("user", json!([tool_result("t0", "旧结果")])), a(json!([text("没有上文的答")])), u("人才说的第一句"), a(json!([text("答")]))],
        );
        let h = load_history(&p, DEFAULT_MAX_BYTES).unwrap();
        // 开头两条剔掉、计入没带，最前面是那条说明
        assert_eq!(roles(&h), ["user", "user", "assistant"]);
        assert_eq!((h.total, h.trimmed), (4, 2));
        assert_eq!(h.messages[1]["content"][0]["text"], "人才说的第一句");
        cleanup(&p);
    }

    #[test]
    fn test_max_bytes_env_wins() {
        assert_eq!(max_bytes(Some("2048"), None), 2048);
        assert_eq!(max_bytes(Some(" 4096 "), Some(1)), 4096); // 环境变量优先于窗口，两头空白不要紧
    }

    #[test]
    fn test_max_bytes_bad_value_falls_back() {
        assert_eq!(max_bytes(Some("abc"), None), DEFAULT_MAX_BYTES); // 解析不了
        assert_eq!(max_bytes(Some("0"), None), DEFAULT_MAX_BYTES);   // 不是正整数
        assert_eq!(max_bytes(Some(""), None), DEFAULT_MAX_BYTES);
    }

    #[test]
    fn test_max_bytes_small_window_wins() {
        assert_eq!(max_bytes(None, Some(50_000)), 50_000); // 窗口比默认小：按窗口
    }

    #[test]
    fn test_max_bytes_big_window_capped_at_default() {
        assert_eq!(max_bytes(None, Some(5_000_000)), DEFAULT_MAX_BYTES); // 窗口比默认大：按默认
    }

    #[test]
    fn test_max_bytes_zero_window_is_default() {
        assert_eq!(max_bytes(None, Some(0)), DEFAULT_MAX_BYTES); // 窗口填 0 等于没配
    }

    fn dialog_file(name: &str) -> std::path::PathBuf {
        tmp_file(
            name,
            &[u("上一轮的问"), a(json!([text("上一轮的答")])), u("再问"), a(json!([text("再答")]))],
        )
    }

    #[test]
    fn test_start_without_flag_never_reads() {
        // 别的路径带着旧文件重启（没带旗标）：文件里有对话也不装
        let p = dialog_file("start_noflag");
        assert_eq!(load_for_start(false, None, None, &p), StartLoad::NotRequested);
        assert_eq!(
            load_for_start(false, Some("2048"), None, Path::new("/nonexistent-dir-for-test/x.jsonl")),
            StartLoad::NotRequested
        );
        cleanup(&p);
    }

    #[test]
    fn test_start_with_flag_loads_and_takes_budget_from_env() {
        let p = dialog_file("start_flag");
        let r = load_for_start(true, Some("2048"), Some(5_000_000), &p);
        let h = match &r {
            StartLoad::Loaded { max_bytes, history } => {
                assert_eq!(*max_bytes, 2048); // 环境变量优先于窗口
                history
            }
            other => panic!("应装进来，却是 {:?}", other),
        };
        assert_eq!(roles(h), ["user", "assistant", "user", "assistant"]);
        assert_eq!(loaded_brief(2048, h), "装进 4 条｜文件里共 4 条｜预算 2048 字节｜没带 0 条｜末尾半截剔掉 0 条");
        cleanup(&p);
    }

    #[test]
    fn test_start_with_flag_but_nothing_to_load() {
        // 文件不在、或文件里没有对话：不算装进来，也不算错
        assert_eq!(
            load_for_start(true, None, None, Path::new("/nonexistent-dir-for-test/x.jsonl")),
            StartLoad::NothingToLoad
        );
        let p = tmp_file("start_empty", &[json!({ "type": "clear", "timestamp": "t" })]);
        assert_eq!(load_for_start(true, None, None, &p), StartLoad::NothingToLoad);
        cleanup(&p);
    }

    #[test]
    fn test_start_unreadable_file_does_not_fail() {
        // 读不了（这里拿目录当文件）：回 Failed，不 panic——席位照旧起得来
        let dir = std::env::temp_dir().join(format!("tao-hist-{}-start_dir", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        assert!(matches!(load_for_start(true, None, None, &dir), StartLoad::Failed(_)));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_loaded_brief_counts_add_up() {
        // 摘要给屏幕、会话文件事件和量尺看：装进几条、文件里共几条、没带几条、剔了几条半截，各是各的数，加起来对得上
        let p = tmp_file(
            "brief",
            &[u("更早的问"), a(json!([text("更早的答")])), u("做"), a(json!([tool_use("t1")])), a(json!([tool_use("t2")]))],
        );
        let only_last = json!({ "role": "user", "content": [text("做")] });
        let max = msg_bytes(&only_last) + 1;
        let h = load_history(&p, max).unwrap();
        assert_eq!(roles(&h), ["user", "user"]);
        assert_eq!(h.messages.len(), 2); // 一条说明＋一句「做」
        assert_eq!(
            loaded_brief(max, &h),
            format!("装进 1 条｜文件里共 5 条｜预算 {} 字节｜没带 2 条｜末尾半截剔掉 2 条｜最前面加 1 条说明", max)
        );
        cleanup(&p);
    }
}
