//! Anthropic Messages API 客户端：流式（SSE）优先、非流式兜底。
//!
//! 请求头同时带 `Authorization: Bearer` 与 `x-api-key` 及
//! `anthropic-version: 2023-06-01`，通吃智谱/Kimi/DeepSeek/MiniMax/Anthropic；
//! 模型名尾部 `[1m]` 自动剥离（对齐现有 `_wire_model`）。

use serde_json::{json, Value};
use std::io::BufRead;
use std::time::Duration;

const ANTHROPIC_VERSION: &str = "2023-06-01";
pub const MAX_TURNS: usize = 30; // 单轮 tool 闭环上限，防死循环

pub struct ApiClient {
    pub base_url: String,
    pub api_key: String,
    agent: ureq::Agent,
    /// 网络与代理（J 2026-12-24 批首班）：TAO_PROXY_URL 指了代理时的生效地址；
    /// 策略要求走代理的席位由 tao_seat.sh 导出。None＝直连。
    proxy_url: Option<String>,
    /// 代理地址配了但解析不了：请求一律明报错（策略要代理不偷偷改直连）。
    proxy_error: Option<String>,
    /// r2 验收收紧：tao_seat.sh 在「策略要代理但拿不到／策略器故障」时导出
    /// TAO_PROXY_REQUIRED=1 且不给 URL——此时必须阻止请求（连不上也不许直连）。
    proxy_required: bool,
}

/// 一个待执行的模型工具调用（tool_use block）。
#[derive(Debug, Clone)]
pub struct ToolUseRequest {
    pub id: String,
    pub name: String,
    pub input: Value,
}

/// 一轮模型回复的聚合结果。
#[derive(Debug, Default)]
pub struct TurnResult {
    /// 完整 content blocks（text / tool_use），保持顺序
    pub content: Vec<Value>,
    /// 所有 text block 拼接
    pub text: String,
    pub tool_uses: Vec<ToolUseRequest>,
    pub stop_reason: Option<String>,
    pub usage: Option<Value>,
    pub model: Option<String>,
}

impl TurnResult {
    pub fn is_tool_call(&self) -> bool {
        !self.tool_uses.is_empty()
    }
    /// 汇总本轮 usage（input+output），供会话层累计。
    pub fn usage_num(&self, key: &str) -> u64 {
        self.usage
            .as_ref()
            .and_then(|u| u.get(key).and_then(|v| v.as_u64()))
            .unwrap_or(0)
    }
}

fn retry_delay(code: u16, after: Option<&str>, attempt: u64) -> Option<u64> {
    if attempt >= 2 || !matches!(code, 429 | 503 | 529) {
        return None;
    }
    // 429 没有可遵守的短恢复时间时，不猜额度何时恢复。
    let wait = match after {
        Some(raw) => raw.parse::<u64>().ok()?,
        None if code == 429 => return None,
        None => 1 << attempt,
    };
    (wait <= 10).then_some(wait.max(1))
}

/// 网络与代理（J 2026-12-24 批首班）：TAO_PROXY_URL 只收 `http://host:port`
/// （Tao 的两种代理出口——mihomo 混合端口／复用的 Clash 混合端口——都是 HTTP
/// 代理；socks 要开 ureq 的 socks-proxy feature，本版不收并在报错里说清）。
/// ureq 2 的 Proxy::new 对裸串也放行，这里自己严一遍。
pub fn parse_proxy_url(raw: &str) -> Result<String, String> {
    let rest = raw
        .strip_prefix("http://")
        .ok_or_else(|| "代理地址要 http://host:port（socks5 暂不支持，用 mihomo/Clash 的混合端口即可）".to_string())?;
    let host_port = rest.split('/').next().unwrap_or("");
    if host_port.is_empty() || !host_port.contains(':') {
        return Err(format!("代理地址缺端口：{raw}（形如 http://127.0.0.1:7890）"));
    }
    if raw.chars().any(|c| c.is_whitespace()) {
        return Err(format!("代理地址不能含空白：{raw}"));
    }
    Ok(raw.to_string())
}

impl ApiClient {
    pub fn new(base_url: &str, api_key: &str) -> ApiClient {
        let mut builder = ureq::AgentBuilder::new()
            .timeout_connect(Duration::from_secs(30))
            .timeout_read(Duration::from_secs(180))
            .timeout_write(Duration::from_secs(60));
        // 网络与代理：TAO_PROXY_URL（http://host:port）只作用于模型 API 请求；
        // 地址无效时不回落直连——记下错误，请求时明报（fail-closed）。
        let mut proxy_url: Option<String> = None;
        let mut proxy_error: Option<String> = None;
        if let Ok(raw) = std::env::var("TAO_PROXY_URL") {
            let raw = raw.trim().to_string();
            if !raw.is_empty() {
                match parse_proxy_url(&raw).and_then(|p| {
                    ureq::Proxy::new(&p).map(|_| p).map_err(|e| format!("ureq 拒了代理地址：{e}"))
                }) {
                    Ok(p) => {
                        builder = builder.proxy(ureq::Proxy::new(&p).expect("已过 parse_proxy_url"));
                        proxy_url = Some(p);
                    }
                    Err(e) => proxy_error = Some(format!("TAO_PROXY_URL 无效（{raw}）：{e}")),
                }
            }
        }
        ApiClient {
            base_url: base_url.trim_end_matches('/').to_string(),
            api_key: api_key.to_string(),
            agent: builder.build(),
            proxy_url,
            proxy_error,
            proxy_required: std::env::var("TAO_PROXY_REQUIRED")
                .map(|v| v.trim() == "1" || v.eq_ignore_ascii_case("true"))
                .unwrap_or(false),
        }
    }

    /// 模型名上线速配：剥尾部 `[1m]`（其余保持原样）。
    pub fn wire_model(model: &str) -> String {
        model
            .strip_suffix("[1m]")
            .unwrap_or(model)
            .to_string()
    }

    fn url(&self) -> String {
        format!("{}/v1/messages", self.base_url)
    }

    /// 构造请求体。tools 直接收序列化好的声明数组（内置＋MCP 合并后传入）。
    pub fn build_body(
        model: &str,
        system: &str,
        messages: &[Value],
        tools: &[Value],
        stream: bool,
    ) -> Value {
        json!({
            "model": Self::wire_model(model),
            "max_tokens": 8192,
            "system": system,
            "messages": messages,
            "tools": tools,
            "stream": stream,
        })
    }

    fn post(&self, body: &Value) -> Result<ureq::Response, String> {
        // r2 验收：策略要代理而没有可用代理（REQUIRED=1 且无 URL）——请求发出前就
        // 阻止，宁可报错也不直连。
        if self.proxy_required && self.proxy_url.is_none() {
            return Err("策略要求走代理，但代理不可用（未运行或没地址）；已阻止本次模型请求，"
                .to_string() + "不自动改直连——启动代理或把模式改回直连再重试");
        }
        // 策略要代理而代理地址无效：请求前就明报错，不发直连（scope 第 3 条）。
        if let Some(err) = &self.proxy_error {
            return Err(format!("{}；按策略不自动改直连", err));
        }
        // 只重试本次被明确拒绝的请求，不能重新跑包含工具的整轮。
        let mut attempt = 0;
        loop {
            let response = self.agent
                .post(&self.url())
                .set("Authorization", &format!("Bearer {}", self.api_key))
                .set("x-api-key", &self.api_key)
                .set("anthropic-version", ANTHROPIC_VERSION)
                .send_json(body);
            if let Err(ureq::Error::Status(code, resp)) = &response {
                if let Some(wait) = retry_delay(*code, resp.header("Retry-After"), attempt) {
                    attempt += 1;
                    eprintln!("[tao-agent] 模型暂不可用 HTTP {code}，{wait} 秒后重试当前请求（{attempt}/2）");
                    for _ in 0..wait * 10 {
                        std::thread::sleep(Duration::from_millis(100));
                        if crate::elog::INTERRUPTED.load(std::sync::atomic::Ordering::SeqCst) {
                            return Err(crate::elog::INTERRUPT_ERR.into());
                        }
                    }
                    continue;
                }
            }
            return response.map_err(|e| match e {
                ureq::Error::Status(code, resp) => {
                    // HTTP 有响应：401/403＝密钥/账户错误，5xx/429＝服务端，都按状态分类报
                    let text = resp.into_string().unwrap_or_default();
                    let msg = serde_json::from_str::<Value>(&text)
                        .ok()
                        .and_then(|v| {
                            v.pointer("/error/message")
                                .and_then(|m| m.as_str())
                                .map(|s| s.to_string())
                        })
                        .unwrap_or_else(|| text.chars().take(500).collect());
                    match code {
                        401 | 403 => format!("HTTP {}: 账户或密钥错误: {}", code, msg),
                        _ => format!("HTTP {}: {}", code, msg),
                    }
                }
                // 连接层失败（网络/代理不通）：与账户错误区分，代理故障不改直连
                other => {
                    let via = self
                        .proxy_url
                        .as_ref()
                        .map(|p| format!("（经代理 {}）", p))
                        .unwrap_or_default();
                    format!("连接失败{}: {}；不自动改直连", via, other)
                }
            });
        }
    }

    /// 发一轮对话。`on_text` 在每个 text delta 到达时回调（流式打印用）。
    /// 响应若非 event-stream（网关不支持），自动按非流式 JSON 解析。
    pub fn stream_message(
        &self,
        body: &Value,
        on_text: &mut dyn FnMut(&str),
    ) -> Result<TurnResult, String> {
        let resp = self.post(body)?;
        let ctype = resp.content_type().to_string();
        let turn = if ctype.contains("event-stream") {
            self.parse_sse(resp, on_text)
        } else {
            self.parse_json_message(resp)
        }?;
        if turn.content.is_empty() || turn.stop_reason.as_deref() == Some("max_tokens")
            || (turn.is_tool_call() && turn.stop_reason.as_deref() != Some("tool_use"))
            || turn.tool_uses.iter().any(|t| t.id.is_empty() || t.name.is_empty() || !t.input.is_object()) {
            return Err("模型回复不完整，本次未执行工具，请核对后继续".into());
        }
        Ok(turn)
    }

    fn parse_json_message(&self, resp: ureq::Response) -> Result<TurnResult, String> {
        let text = resp
            .into_string()
            .map_err(|e| format!("读响应失败: {}", e))?;
        let v: Value =
            serde_json::from_str(&text).map_err(|e| format!("响应非 JSON: {}；原文: {}", e, text.chars().take(300).collect::<String>()))?;
        if v.get("type").and_then(|t| t.as_str()) == Some("error") {
            return Err(format!(
                "API 错误: {}",
                v.pointer("/error/message").and_then(|m| m.as_str()).unwrap_or("未知")
            ));
        }
        let mut out = TurnResult::default();
        out.model = v.get("model").and_then(|m| m.as_str()).map(String::from);
        out.stop_reason = v
            .get("stop_reason")
            .and_then(|s| s.as_str())
            .map(String::from);
        out.usage = v.get("usage").cloned();
        if let Some(blocks) = v.get("content").and_then(|c| c.as_array()) {
            for b in blocks {
                out.content.push(b.clone());
                match b.get("type").and_then(|t| t.as_str()) {
                    Some("text") => {
                        if let Some(t) = b.get("text").and_then(|t| t.as_str()) {
                            out.text.push_str(t);
                        }
                    }
                    Some("tool_use") => {
                        out.tool_uses.push(ToolUseRequest {
                            id: b.get("id").and_then(|i| i.as_str()).unwrap_or_default().to_string(),
                            name: b.get("name").and_then(|n| n.as_str()).unwrap_or_default().to_string(),
                            input: b.get("input").cloned().unwrap_or_else(|| json!({})),
                        });
                    }
                    _ => {}
                }
            }
        }
        Ok(out)
    }

    fn parse_sse(
        &self,
        resp: ureq::Response,
        on_text: &mut dyn FnMut(&str),
    ) -> Result<TurnResult, String> {
        let reader = resp.into_reader();
        let mut buf = std::io::BufReader::new(reader);

        #[derive(Default)]
        struct Block {
            kind: String,
            text: String,
            tool_id: String,
            tool_name: String,
            tool_json: String,
        }
        let mut blocks: Vec<Block> = Vec::new();
        let mut out = TurnResult::default();
        let mut in_usage_out = serde_json::Map::new();
        let mut done = false;

        let mut line = String::new();
        loop {
            line.clear();
            let n = buf.read_line(&mut line).map_err(|e| format!("SSE 读失败: {}", e))?;
            if n == 0 {
                break; // 流结束
            }
            let line = line.trim_end_matches(['\n', '\r']);
            let Some(data) = line.strip_prefix("data:") else {
                continue; // event: 行 / 注释 / 空行都跳过（用 data.type 分发）
            };
            let data = data.trim();
            if data.is_empty() {
                continue;
            }
            let v: Value = match serde_json::from_str(data) {
                Ok(v) => v,
                Err(_) => return Err("SSE 消息损坏，未执行工具".into()),
            };
            match v.get("type").and_then(|t| t.as_str()).unwrap_or("") {
                "message_start" => {
                    if let Some(u) = v.pointer("/message/usage") {
                        for k in ["input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"] {
                            if let Some(n) = u.get(k).and_then(|x| x.as_u64()) {
                                in_usage_out.insert(k.to_string(), json!(n));
                            }
                        }
                    }
                    out.model = v
                        .pointer("/message/model")
                        .and_then(|m| m.as_str())
                        .map(String::from);
                }
                "content_block_start" => {
                    let idx = v.get("index").and_then(|i| i.as_u64()).unwrap_or(0) as usize;
                    let cb = v.get("content_block").cloned().unwrap_or_else(|| json!({}));
                    let kind = cb.get("type").and_then(|t| t.as_str()).unwrap_or("").to_string();
                    let mut b = Block {
                        kind: kind.clone(),
                        ..Default::default()
                    };
                    if kind == "text" {
                        b.text = cb.get("text").and_then(|t| t.as_str()).unwrap_or("").to_string();
                    } else if kind == "tool_use" {
                        b.tool_id = cb.get("id").and_then(|i| i.as_str()).unwrap_or("").to_string();
                        b.tool_name = cb.get("name").and_then(|n| n.as_str()).unwrap_or("").to_string();
                        // 有的实现直接给完整 input
                        if let Some(inp) = cb.get("input") {
                            if inp.is_object() && !inp.as_object().unwrap().is_empty() {
                                b.tool_json = inp.to_string();
                            }
                        }
                    }
                    while blocks.len() <= idx {
                        blocks.push(Block::default());
                    }
                    blocks[idx] = b;
                }
                "content_block_delta" => {
                    let idx = v.get("index").and_then(|i| i.as_u64()).unwrap_or(0) as usize;
                    let d = v.get("delta").cloned().unwrap_or_else(|| json!({}));
                    let dt = d.get("type").and_then(|t| t.as_str()).unwrap_or("");
                    while blocks.len() <= idx {
                        blocks.push(Block::default());
                    }
                    match dt {
                        "text_delta" => {
                            let t = d.get("text").and_then(|t| t.as_str()).unwrap_or("");
                            blocks[idx].text.push_str(t);
                            out.text.push_str(t);
                            on_text(t);
                        }
                        "input_json_delta" => {
                            let p = d
                                .get("partial_json")
                                .and_then(|t| t.as_str())
                                .unwrap_or("");
                            blocks[idx].tool_json.push_str(p);
                        }
                        _ => {}
                    }
                }
                "content_block_stop" => {}
                "message_delta" => {
                    if let Some(sr) = v.pointer("/delta/stop_reason").and_then(|s| s.as_str()) {
                        out.stop_reason = Some(sr.to_string());
                    }
                    if let Some(u) = v.get("usage") {
                        if let Some(n) = u.get("output_tokens").and_then(|x| x.as_u64()) {
                            in_usage_out.insert("output_tokens".to_string(), json!(n));
                        }
                        // DEV-TAO-3（2026-12-15 智谱网关实测）：message_start 的 usage
                        // 恒为全 0，真实 input_tokens（含缓存分项）在收尾的
                        // message_delta.usage 里——在此覆盖；只认 start 会让
                        // input_tokens 永远记 0，按上下文算的自动换手线全部失效。
                        for k in ["input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"] {
                            if let Some(n) = u.get(k).and_then(|x| x.as_u64()) {
                                in_usage_out.insert(k.to_string(), json!(n));
                            }
                        }
                    }
                }
                "message_stop" => {
                    done = true;
                }
                "error" => {
                    return Err(format!(
                        "SSE 错误: {}",
                        v.pointer("/error/message")
                            .and_then(|m| m.as_str())
                            .unwrap_or("未知")
                    ));
                }
                _ => {} // ping 等
            }
            if done {
                break;
            }
        }

        if !done {
            return Err("模型流中断，未收到 message_stop，本次未执行工具".into());
        }
        for b in &blocks {
            match b.kind.as_str() {
                "tool_use" => {
                    let input: Value = if b.tool_json.trim().is_empty() {
                        json!({})
                    } else {
                        serde_json::from_str(&b.tool_json)
                            .map_err(|e| format!("tool_use input 解析失败: {}", e))?
                    };
                    out.content.push(json!({
                        "type": "tool_use",
                        "id": b.tool_id,
                        "name": b.tool_name,
                        "input": input,
                    }));
                    out.tool_uses.push(ToolUseRequest {
                        id: b.tool_id.clone(),
                        name: b.tool_name.clone(),
                        input,
                    });
                }
                "text" => {
                    out.content
                        .push(json!({"type": "text", "text": b.text}));
                }
                _ => {}
            }
        }
        if !in_usage_out.is_empty() {
            out.usage = Some(Value::Object(in_usage_out));
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retry_only_short_explicit_rejections() {
        assert_eq!(retry_delay(503, None, 1), Some(2));
        assert_eq!(retry_delay(429, Some("3"), 0), Some(3));
        for (code, after, n) in [(429,None,0), (429,Some("600"),0), (401,None,0), (500,None,0), (529,None,2)] {
            assert_eq!(retry_delay(code, after, n), None);
        }
    }

    #[test]
    fn test_wire_model() {
        assert_eq!(ApiClient::wire_model("glm-5.3-flash[1m]"), "glm-5.3-flash");
        assert_eq!(ApiClient::wire_model("claude-sonnet-4"), "claude-sonnet-4");
        assert_eq!(ApiClient::wire_model("kimi-k2[1m]"), "kimi-k2");
    }

    #[test]
    fn test_build_body() {
        let tools: Vec<Value> = crate::tools::builtin_tools(false)
            .iter()
            .map(|t| t.to_json())
            .collect();
        let body = ApiClient::build_body(
            "m[1m]",
            "sys",
            &[json!({"role": "user", "content": "hi"})],
            &tools,
            true,
        );
        assert_eq!(body["model"], "m");
        assert_eq!(body["stream"], true);
        assert_eq!(body["max_tokens"], 8192);
        assert_eq!(body["system"], "sys");
        let names: Vec<_> = body["tools"].as_array().unwrap().iter()
            .map(|tool| tool["name"].as_str().unwrap()).collect();
        assert_eq!(names, ["AskUserQuestion", "CronCreate", "CronList", "CronDelete",
            "Bash", "TaskOutput", "Read", "Write", "Edit", "Glob"]);
        assert_eq!(body["messages"][0]["role"], "user");
    }

    #[test]
    fn test_turn_result_usage_num() {
        let mut t = TurnResult::default();
        t.usage = Some(json!({"input_tokens": 100, "output_tokens": 20}));
        assert_eq!(t.usage_num("input_tokens"), 100);
        assert_eq!(t.usage_num("output_tokens"), 20);
        assert_eq!(t.usage_num("nope"), 0);
    }

    #[test]
    fn proxy_env_invalid_fails_closed() {
        // 网络与代理（J 2026-12-24 批首班）：TAO_PROXY_URL 指了非法地址时，
        // 请求必须明报错且不回落直连（fail-closed）。
        std::env::set_var("TAO_PROXY_URL", "not-a-proxy-url");
        let c = ApiClient::new("http://example.invalid", "k");
        std::env::remove_var("TAO_PROXY_URL");
        assert!(c.proxy_error.is_some(), "非法代理地址应记入 proxy_error");
        let err = c.post(&json!({})).unwrap_err();
        assert!(err.contains("不自动改直连"), "报错要说清不改直连，实际：{}", err);
    }

    #[test]
    fn proxy_url_parsing_strict() {
        assert!(parse_proxy_url("http://127.0.0.1:7890").is_ok());
        assert!(parse_proxy_url("http://host.docker.internal:7897").is_ok());
        assert!(parse_proxy_url("not-a-proxy-url").is_err());
        assert!(parse_proxy_url("socks5://127.0.0.1:1080").is_err());
        assert!(parse_proxy_url("http://127.0.0.1").is_err());
        assert!(parse_proxy_url("http://127.0.0.1 :7890").is_err());
    }

    #[test]
    fn proxy_required_without_url_blocks_request() {
        // r2 验收：策略要代理而代理缺失（REQUIRED=1 且无 URL）——请求必须被阻止，
        // 假服务端直连计数为 0。
        std::env::remove_var("TAO_PROXY_URL");
        std::env::set_var("TAO_PROXY_REQUIRED", "1");
        let c = ApiClient::new("http://127.0.0.1:1", "k");
        std::env::remove_var("TAO_PROXY_REQUIRED");
        let err = c.post(&json!({})).unwrap_err();
        assert!(err.contains("已阻止") && err.contains("不自动改直连"), "实际：{}", err);
    }
}
