//! 会话层：消息历史管理 + 多轮 tool_use / tool_result 闭环循环 ＋ 自动压缩接线。

use crate::api::{ApiClient, TurnResult, MAX_TURNS};
use crate::compact::{self, CompactConfig};
use crate::cron::Scheduler;
use crate::jsonlog::JsonlLog;
use crate::mcp::McpManager;
use crate::skill::SkillLoader;
use crate::tools::{self, ToolContext, ToolDef};
use serde_json::{json, Value};

/// 一轮问答的执行环境（各子系统句柄＋回调）。
pub struct ExecEnv<'a> {
    pub client: &'a ApiClient,
    pub model: &'a str,
    /// 内置工具声明（MCP 远端工具动态合并）
    pub tools: &'a [ToolDef],
    pub skills: Option<&'a SkillLoader>,
    pub scheduler: Option<&'a Scheduler>,
    pub mcp: Option<&'a mut McpManager>,
    /// 本地知识库（None = 未接线，Wiki 工具报未启用）
    pub wiki: Option<&'a crate::wiki::Wiki>,
    pub compact: Option<CompactConfig>,
    pub log: &'a JsonlLog,
    pub on_text: &'a mut dyn FnMut(&str),
    pub on_tool: &'a mut dyn FnMut(&str, &str),
    /// 提问卡（AskUserQuestion）的答案来源
    pub ask_input: &'a mut dyn FnMut(&str) -> String,
}

pub struct Session {
    pub messages: Vec<Value>,
    pub system: String,
    pub input_tokens: u64,
    pub output_tokens: u64,
    /// 最近一次响应的 input_tokens（=当前上下文真实规模，压缩判定依据）
    pub last_input_tokens: u64,
}

/// 一轮（可能含多步工具）的汇总。
pub struct TurnSummary {
    pub text: String,
    pub steps: usize,
}

impl Session {
    pub fn new(system: String) -> Session {
        Session {
            messages: Vec::new(),
            system,
            input_tokens: 0,
            output_tokens: 0,
            last_input_tokens: 0,
        }
    }

    pub fn push_user_text(&mut self, text: &str) {
        self.messages.push(json!({
            "role": "user",
            "content": json!([{ "type": "text", "text": text }])
        }));
    }

    /// `/clear`：清空会话消息（system 保留），usage 归零重计。
    pub fn clear(&mut self) {
        self.messages.clear();
        self.input_tokens = 0;
        self.output_tokens = 0;
        self.last_input_tokens = 0;
    }

    fn accumulate(&mut self, r: &TurnResult) {
        self.input_tokens += r.usage_num("input_tokens");
        self.output_tokens += r.usage_num("output_tokens");
        let inp = r.usage_num("input_tokens");
        if inp > 0 {
            self.last_input_tokens = inp;
        }
    }

    /// 跑一轮完整问答：模型回复 → 有 tool_use 就执行并回传 → 直到最终文本。
    /// 每次请求前按 `compact` 配置检查自动压缩。
    pub fn run_turn(&mut self, env: &mut ExecEnv) -> Result<TurnSummary, String> {
        for step in 0..MAX_TURNS {
            // DEV-TAO-4：SIGINT 中断——本轮立刻收手（不再调模型），已产出内容保留
            if crate::elog::take_interrupted() {
                return Err(crate::elog::INTERRUPT_ERR.to_string());
            }
            // ① 请求前：自动压缩检查（以上一轮响应的真实 input_tokens 判定）
            if compact::should_compact(self.last_input_tokens, env.compact.as_ref()) {
                match compact::compact_messages(
                    env.client,
                    env.model,
                    &mut self.messages,
                    env.log,
                    self.last_input_tokens,
                ) {
                    Ok(true) => {
                        let n = self.last_input_tokens;
                        (env.on_tool)("Compact", &format!("上下文 {} tokens 超阈值，已自动压缩", n));
                        self.last_input_tokens = 0;
                    }
                    Ok(false) => {}
                    Err(e) => {
                        eprintln!("[tao-agent] 自动压缩失败（继续不压缩）: {}", e);
                    }
                }
            }

            // ② 请求体：内置工具 + MCP 远端工具合并
            let mut tool_jsons: Vec<Value> = env.tools.iter().map(|t| t.to_json()).collect();
            if let Some(m) = env.mcp.as_deref() {
                tool_jsons.extend(m.tool_defs());
            }
            let body = ApiClient::build_body(env.model, &self.system, &self.messages, &tool_jsons, true);
            let t_model = std::time::Instant::now();
            let result = env.client.stream_message(&body, env.on_text)?;
            crate::elog::model_call(t_model.elapsed().as_millis(), result.usage.as_ref());
            self.accumulate(&result);
            env.log.log_assistant(
                &Value::Array(result.content.clone()),
                env.model,
                result.usage.as_ref(),
            );

            if !result.is_tool_call() {
                return Ok(TurnSummary {
                    text: result.text,
                    steps: step + 1,
                });
            }

            // 模型要工具：先记 assistant 消息，再逐个执行
            self.messages.push(json!({
                "role": "assistant",
                "content": result.content,
            }));

            let mut tool_results: Vec<Value> = Vec::new();
            let mut ask_answers = serde_json::Map::new();
            let mut ctx = ToolContext {
                skills: env.skills,
                scheduler: env.scheduler,
                mcp: env.mcp.as_deref_mut(),
                wiki: env.wiki,
                log: env.log,
                ask_input: env.ask_input,
                pending_images: Vec::new(),
            };
            for tu in &result.tool_uses {
                let brief = tu
                    .input
                    .get("command")
                    .or_else(|| tu.input.get("file_path"))
                    .or_else(|| tu.input.get("pattern"))
                    .or_else(|| {
                        tu.input
                            .get("questions")
                            .and_then(|q| q.as_array())
                            .and_then(|a| a.first())
                            .and_then(|q| q.get("question"))
                    })
                    .or_else(|| tu.input.get("question"))
                    .or_else(|| tu.input.get("message"))
                    .or_else(|| tu.input.get("name"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .chars()
                    .take(120)
                    .collect::<String>();
                (env.on_tool)(&tu.name, &brief);

                let t_tool = std::time::Instant::now();
                let (content, is_error) = match tools::execute(&tu.name, &tu.input, &mut ctx) {
                    Ok(s) => (s, false),
                    Err(e) => (e, true),
                };
                crate::elog::tool_call(&tu.name, t_tool.elapsed().as_millis(), !is_error);
                let mut tr = json!({
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": content,
                });
                // DEV-TAO-4：Read 读到本地图片 → content 升为块数组（文本摘要＋
                // 图片 base64 块），模型真看到图（Anthropic tool_result 内容块口径）
                if !ctx.pending_images.is_empty() {
                    let mut blocks = vec![json!({ "type": "text", "text": content })];
                    blocks.append(&mut ctx.pending_images);
                    tr["content"] = json!(blocks);
                }
                if is_error {
                    tr["is_error"] = json!(true);
                } else if tu.name == "AskUserQuestion" {
                    // 提问卡答案回填口径（对齐 claude：toolUseResult.answers={问题:答案}）
                    let q = tu
                        .input
                        .get("questions")
                        .and_then(|q| q.as_array())
                        .and_then(|a| a.first())
                        .and_then(|q| q.get("question"))
                        .or_else(|| tu.input.get("question"))
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string();
                    if !q.is_empty() {
                        ask_answers.insert(q, json!(content));
                    }
                }
                tool_results.push(tr);
            }

            let tur = if ask_answers.is_empty() {
                None
            } else {
                Some(json!({ "answers": ask_answers }))
            };
            env.log.log_tool_results(&Value::Array(tool_results.clone()), tur.as_ref());
            self.messages.push(json!({
                "role": "user",
                "content": tool_results,
            }));
        }
        Err(format!(
            "单轮工具闭环超过 {} 步上限，停止以防死循环",
            MAX_TURNS
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cli::{Config, Effort};
    use crate::util::iso8601_now;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpListener;
    use std::path::PathBuf;
    use std::thread;

    // ---------- 本地 Mock HTTP Server（集成测试核心） ----------

    /// 极简 HTTP server：逐请求读 body，按脚本回 SSE；收到的请求体经 channel 送回。
    fn spawn_mock(
        plan_sse: Vec<Value>,
    ) -> (String, thread::JoinHandle<()>, std::sync::mpsc::Receiver<Value>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap().to_string();
        let (tx, rx) = std::sync::mpsc::channel();
        let handle = thread::spawn(move || {
            for (i, stream) in listener.incoming().enumerate() {
                let Ok(mut stream) = stream else { break };
                let mut reqline = String::new();
                let mut content_length = 0usize;
                let mut reader = BufReader::new(&mut stream);
                loop {
                    reqline.clear();
                    let n = reader.read_line(&mut reqline).unwrap();
                    if n == 0 {
                        break;
                    }
                    let l = reqline.trim_end();
                    if l.is_empty() {
                        break;
                    }
                    if let Some(v) = l.to_ascii_lowercase().strip_prefix("content-length:") {
                        content_length = v.trim().parse().unwrap_or(0);
                    }
                }
                let mut body = vec![0u8; content_length];
                reader.read_exact(&mut body).unwrap();
                let body_str = String::from_utf8_lossy(&body).to_string();
                if let Ok(v) = serde_json::from_str::<Value>(&body_str) {
                    let _ = tx.send(v);
                }
                drop(reader);
                let script = plan_sse.get(i).cloned().unwrap_or_else(|| json!({}));
                let payload = render_sse(&script);
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    payload.len(),
                    payload
                );
                stream.write_all(resp.as_bytes()).unwrap();
                stream.flush().unwrap();
                if i + 1 >= plan_sse.len() {
                    break;
                }
            }
        });
        (addr, handle, rx)
    }

    /// 把脚本 JSON 渲染成 SSE 响应文本。
    fn render_sse(script: &Value) -> String {
        let mut out = String::new();
        for e in script
            .get("events")
            .and_then(|e| e.as_array())
            .unwrap_or(&vec![])
        {
            out.push_str(&format!("event: {}\n", e["type"].as_str().unwrap_or("")));
            out.push_str(&format!("data: {}\n\n", e));
        }
        out
    }

    /// 脚本助手：第一回合返回 tool_use(Read)，第二回合返回最终文本。
    fn mock_scripts(file: &str) -> Vec<Value> {
        let first = json!({
            "events": [
                {"type": "message_start", "message": {"model": "mock-model", "usage": {"input_tokens": 42, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {}}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": format!("{{\"file_path\": \"{}\"}}", file)}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 7}},
                {"type": "message_stop"}
            ]
        });
        let second = json!({
            "events": [
                {"type": "message_start", "message": {"model": "mock-model", "usage": {"input_tokens": 55, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "文件"}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "读到了"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 9}},
                {"type": "message_stop"}
            ]
        });
        vec![first, second]
    }

    fn test_config(base_url: String) -> Config {
        Config {
            model: "mock[1m]".to_string(),
            effort: Effort::Max,
            permission_mode: "default".to_string(),
            skills_dir: None,
            mcp_config: None,
            session_file: PathBuf::from(
                std::env::temp_dir().join(format!("tao-it-{}.jsonl", std::process::id())),
            ),
            prompt: Some("读一下文件".to_string()),
            base_url,
            api_key: "test-key".to_string(),
            compact_window: None,
            load_history: false,
            interactive: false,
            seat: None,
            bus_dir: None,
            cron_file: None,
            wiki_dir: None,
            tao_seat: None,
            seats_file: None,
            dispatch_file: None,
        }
    }

    /// 组装 ExecEnv 的测试宏（宏展开在调用处，闭包与 ExecEnv 同生命周期）。
    /// 用法: make_env!(&cfg, &client, &log, &tools, &mut texts, &mut tools_log,
    ///                &mut answer, compact, skills, scheduler, mcp)
    macro_rules! make_env {
        ($cfg:expr, $client:expr, $log:expr, $tools:expr, $texts:expr, $tools_log:expr,
         $answer:expr, $compact:expr, $skills:expr, $sched:expr, $mcp:expr) => {
            ExecEnv {
                client: $client,
                model: &$cfg.model,
                tools: $tools,
                skills: $skills,
                scheduler: $sched,
                mcp: $mcp,
                compact: $compact,
                wiki: None,
                log: $log,
                on_text: &mut |t: &str| $texts.push_str(t),
                on_tool: &mut |n: &str, b: &str| {
                    $tools_log.push(format!("{}:{}", n, b))
                },
                ask_input: &mut |_q: &str| std::mem::take($answer),
            }
        };
    }

    #[test]
    fn test_full_tool_loop_with_mock() {
        let dir = std::env::temp_dir().join(format!("tao-it-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let target = dir.join("target.txt");
        std::fs::write(&target, "第一行\n第二行\n").unwrap();

        let scripts = mock_scripts(&target.to_string_lossy());
        let (addr, handle, rx) = spawn_mock(scripts);
        let cfg = test_config(format!("http://{}", addr));

        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let log = JsonlLog::new(&cfg.session_file).unwrap();
        let loader = SkillLoader::load(std::path::Path::new("/nonexistent"));
        let tools_defs = tools::builtin_tools(false);

        let mut session = Session::new("你是测试助手".to_string());
        session.push_user_text("读一下文件");
        log.log_user(&serde_json::json!([{ "type": "text", "text": "读一下文件" }]));

        let mut texts = String::new();
        let mut tools_log = Vec::new();
        let mut answer = String::new();
        {
            let mut env = make_env!(&cfg, &client, &log, &tools_defs, &mut texts, &mut tools_log, &mut answer, None, Some(&loader), None, None);
            let summary = session.run_turn(&mut env).expect("闭环应跑通");
            assert_eq!(summary.text, "文件读到了", "got: {:?}", summary.text);
            assert_eq!(summary.steps, 2);
        }

        // ② Mock 收到的第二个请求里有 tool_result，id 对上
        let req1 = rx.recv().unwrap();
        assert!(
            req1["tools"].as_array().unwrap().len() >= 9,
            "首个请求应带内置工具声明"
        );
        let req2 = rx.recv().unwrap();
        assert_eq!(req2["model"], "mock", "wire_model 应剥掉 [1m]");
        let last = req2["messages"].as_array().unwrap().last().unwrap();
        assert_eq!(last["role"], "user");
        let tr = &last["content"][0];
        assert_eq!(tr["type"], "tool_result");
        assert_eq!(tr["tool_use_id"], "toolu_1");
        assert!(tr["content"].as_str().unwrap().contains("第一行"));
        assert!(tr["content"].as_str().unwrap().contains("     1\t"));

        // ③ usage 累计：42+55 input, 7+9 output；last_input=55
        assert_eq!(session.input_tokens, 97);
        assert_eq!(session.output_tokens, 16);
        assert_eq!(session.last_input_tokens, 55);
        assert!(
            tools_log[0].starts_with("Read:") && tools_log[0].ends_with("target.txt"),
            "tools_log[0]: {}",
            tools_log[0]
        );

        // ④ JSONL 日志齐全：user → assistant(tool_use) → user(tool_result) → assistant(text)
        let content = std::fs::read_to_string(&cfg.session_file).unwrap();
        let types: Vec<String> = content
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap()["type"].as_str().unwrap().to_string())
            .collect();
        assert_eq!(
            types,
            vec!["user", "assistant", "user", "assistant"],
            "got: {:?}",
            types
        );

        handle.join().unwrap();
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_file(&cfg.session_file);
        let _ = iso8601_now(); // touch
    }

    #[test]
    fn test_auto_compact_flow() {
        // 脚本：req1 回 tool_use(Read) 且 input_tokens=9000（超阈值 8000）
        //       req2 = 摘要请求（回一段摘要文本）
        //       req3 = 压缩后的正式请求（回 final text）
        let dir = std::env::temp_dir().join(format!("tao-cp-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let target = dir.join("t.txt");
        std::fs::write(&target, "data").unwrap();
        let file_s = target.to_string_lossy().to_string();

        let step1 = json!({
            "events": [
                {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 9000, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": format!("{{\"file_path\": \"{}\"}}", file_s)}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 5}},
                {"type": "message_stop"}
            ]
        });
        // 摘要响应（非工具的纯文本）
        let step2 = json!({
            "events": [
                {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 300, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "用户在测试；刚读了 t.txt"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 12}},
                {"type": "message_stop"}
            ]
        });
        let step3 = json!({
            "events": [
                {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 400, "output_tokens": 1}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "压缩后继续回答"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 6}},
                {"type": "message_stop"}
            ]
        });

        let scripts = vec![step1, step2, step3];
        let (addr, handle, rx) = spawn_mock(scripts);
        let cfg = test_config(format!("http://{}", addr));
        let session_file = std::env::temp_dir().join(format!("tao-cp-{}.jsonl", std::process::id()));
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let log = JsonlLog::new(&session_file).unwrap();
        let tools_defs = tools::builtin_tools(false);

        // 9 条历史 + 1 条提问（压缩时 keep 4 条，压缩掉 6 条）
        let mut session = Session::new("sys".to_string());
        for i in 0..5 {
            session.push_user_text(&format!("历史问题 {}", i));
            session.messages.push(json!({"role":"assistant","content":json!([{"type":"text","text":format!("历史回答 {}", i)}])}));
        }
        session.push_user_text("新问题");
        let before = session.messages.len();
        assert_eq!(before, 11);

        let mut texts = String::new();
        let mut tools_log = Vec::new();
        let mut answer = String::new();
        {
            let mut env = make_env!(&cfg, &client, &log, &tools_defs, &mut texts, &mut tools_log, &mut answer, Some(CompactConfig::new(10_000)), None, None, None);
            let summary = session.run_turn(&mut env).unwrap();
            assert_eq!(summary.text, "压缩后继续回答");
            assert_eq!(summary.steps, 2, "step0 工具 + step1 final");
        }

        // req1: 原始（11 条消息）；req2: 摘要请求（system 是摘要器、无工具）；req3: 压缩后
        let req1 = rx.recv().unwrap();
        assert_eq!(req1["messages"].as_array().unwrap().len(), 11);
        let req2 = rx.recv().unwrap();
        assert!(
            req2["system"].as_str().unwrap().contains("摘要"),
            "第二个请求应是摘要请求，system: {}",
            req2["system"]
        );
        assert!(
            req2.get("tools")
                .and_then(|t| t.as_array())
                .map_or(true, |a| a.is_empty()),
            "摘要请求不带工具"
        );
        let req3 = rx.recv().unwrap();
        let msgs3 = req3["messages"].as_array().unwrap();
        assert_eq!(req1["messages"].as_array().unwrap().len(), 11);
        assert!(
            msgs3.len() < 11,
            "压缩后消息数应缩短：before=11 after={}",
            msgs3.len()
        );
        assert_eq!(msgs3.len(), 5, "1 摘要消息 + keep 4 条");
        let first_text = msgs3[0]["content"][0]["text"].as_str().unwrap();
        assert!(first_text.contains("会话已自动压缩"));
        assert!(first_text.contains("用户在测试"));
        // keep 段最后两条是新问题 + tool_result
        assert!(json!(msgs3[msgs3.len()-1]).to_string().contains("tool_result"));

        // on_tool 收到压缩通知
        assert!(
            tools_log.iter().any(|s| s.starts_with("Compact:")),
            "tools_log: {:?}",
            tools_log
        );
        // JSONL 有 compact 事件
        let content = std::fs::read_to_string(&session_file).unwrap();
        let types: Vec<String> = content
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap()["type"].as_str().unwrap().to_string())
            .collect();
        assert!(
            types.contains(&"compact".to_string()),
            "types: {:?}",
            types
        );

        handle.join().unwrap();
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_file(&session_file);
    }

    #[test]
    fn test_ask_user_loop() {
        // 模型先问（AskUserQuestion），用户答 "1"，模型继续给最终回复
        let scripts = vec![
            json!({
                "events": [
                    {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 10, "output_tokens": 1}}},
                    {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "ta", "name": "AskUserQuestion", "input": {}}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": "{\"question\": \"选哪条路？\", \"options\": [{\"label\": \"东路\"}, {\"label\": \"西路\"}]}"}},
                    {"type": "content_block_stop", "index": 0},
                    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 4}},
                    {"type": "message_stop"}
                ]
            }),
            json!({
                "events": [
                    {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 20, "output_tokens": 1}}},
                    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "你选了东路"}},
                    {"type": "content_block_stop", "index": 0},
                    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 5}},
                    {"type": "message_stop"}
                ]
            }),
        ];
        let (addr, handle, rx) = spawn_mock(scripts);
        let cfg = test_config(format!("http://{}", addr));
        let session_file = std::env::temp_dir().join(format!("tao-ask-{}.jsonl", std::process::id()));
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let log = JsonlLog::new(&session_file).unwrap();
        let tools_defs = tools::builtin_tools(false);

        let mut session = Session::new("sys".to_string());
        session.push_user_text("出发");
        let mut texts = String::new();
        let mut tools_log = Vec::new();
        let mut answer = "1".to_string();
        {
            let mut env = make_env!(&cfg, &client, &log, &tools_defs, &mut texts, &mut tools_log, &mut answer, None, None, None, None);
            let summary = session.run_turn(&mut env).unwrap();
            assert_eq!(summary.text, "你选了东路");
        }
        // 第二个请求的 tool_result 应是解析后的选项文本「东路」
        let _req1 = rx.recv().unwrap();
        let req2 = rx.recv().unwrap();
        let last = req2["messages"].as_array().unwrap().last().unwrap();
        let tr_text = last["content"][0]["content"].as_str().unwrap();
        assert_eq!(tr_text, "东路", "编号 1 应解析成选项 label");
        // JSONL 有 ask_user + answer 事件
        let content = std::fs::read_to_string(&session_file).unwrap();
        let types: Vec<String> = content
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap()["type"].as_str().unwrap().to_string())
            .collect();
        assert!(types.contains(&"ask_user".to_string()), "types: {:?}", types);
        assert!(types.contains(&"answer".to_string()));

        handle.join().unwrap();
        let _ = std::fs::remove_file(&session_file);
    }

    #[test]
    fn test_cron_tool_in_loop() {
        // 模型创建一个 50ms 的 once 任务，最终回复；随后真实触发事件进队列
        let scripts = vec![
            json!({
                "events": [
                    {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 10, "output_tokens": 1}}},
                    {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "tc", "name": "CronCreate", "input": {}}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": "{\"type\": \"once\", \"delay_ms\": 50, \"message\": \"时间到\"}"}},
                    {"type": "content_block_stop", "index": 0},
                    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 3}},
                    {"type": "message_stop"}
                ]
            }),
            json!({
                "events": [
                    {"type": "message_start", "message": {"model": "m", "usage": {"input_tokens": 15, "output_tokens": 1}}},
                    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "定时任务建好了"}},
                    {"type": "content_block_stop", "index": 0},
                    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 4}},
                    {"type": "message_stop"}
                ]
            }),
        ];
        let (addr, handle, _rx) = spawn_mock(scripts);
        let cfg = test_config(format!("http://{}", addr));
        let session_file = std::env::temp_dir().join(format!("tao-cron-{}.jsonl", std::process::id()));
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let log = JsonlLog::new(&session_file).unwrap();
        let tools_defs = tools::builtin_tools(false);
        let scheduler = Scheduler::new();

        let mut session = Session::new("sys".to_string());
        session.push_user_text("提醒我");
        let mut texts = String::new();
        let mut tools_log = Vec::new();
        let mut answer = String::new();
        {
            let mut env = make_env!(&cfg, &client, &log, &tools_defs, &mut texts, &mut tools_log, &mut answer, None, None, Some(&scheduler), None);
            let summary = session.run_turn(&mut env).unwrap();
            assert_eq!(summary.text, "定时任务建好了");
        }
        // tool_result 带任务 id
        // 等待真实触发
        std::thread::sleep(std::time::Duration::from_millis(180));
        let ev = scheduler.claim(crate::cron::now_ms()).unwrap().unwrap();
        assert_eq!(ev.message, "时间到");
        scheduler.settle(ev.job_id, true, crate::cron::now_ms()).unwrap();
        assert!(scheduler.claim(crate::cron::now_ms()).unwrap().is_none());
        handle.join().unwrap();
        let _ = std::fs::remove_file(&session_file);
    }

    #[test]
    fn test_non_streaming_fallback_with_mock() {
        // 网关不支持 event-stream：回普通 JSON message，客户端要兜底解析
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap().to_string();
        let msg = json!({
            "id": "msg_1", "type": "message", "role": "assistant",
            "model": "mock-model",
            "content": [{"type": "text", "text": "直接回答"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 4}
        });
        let body = msg.to_string();
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(&mut stream);
            let mut line = String::new();
            let mut len = 0usize;
            loop {
                line.clear();
                let n = reader.read_line(&mut line).unwrap();
                if n == 0 || line.trim_end().is_empty() {
                    break;
                }
                if let Some(v) = line.to_ascii_lowercase().strip_prefix("content-length:") {
                    len = v.trim().parse().unwrap_or(0);
                }
            }
            let mut buf = vec![0u8; len];
            reader.read_exact(&mut buf).unwrap();
            drop(reader);
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            stream.write_all(resp.as_bytes()).unwrap();
        });

        let cfg = test_config(format!("http://{}", addr));
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let tools_jsons: Vec<Value> = tools::builtin_tools(false).iter().map(|t| t.to_json()).collect();
        let body = ApiClient::build_body("mock[1m]", "sys", &[json!({"role":"user","content":[{"type":"text","text":"hi"}]})], &tools_jsons, true);
        let mut got = String::new();
        let r = client.stream_message(&body, &mut |t| got.push_str(t)).unwrap();
        assert_eq!(r.text, "直接回答");
        assert!(!r.is_tool_call());
        assert_eq!(r.stop_reason.as_deref(), Some("end_turn"));
        assert_eq!(r.usage_num("output_tokens"), 4);
        handle.join().unwrap();
    }

    #[test]
    fn test_clear_resets_messages() {
        let mut s = Session::new("sys".to_string());
        s.push_user_text("a");
        s.push_user_text("b");
        assert_eq!(s.messages.len(), 2);
        s.input_tokens = 100;
        s.last_input_tokens = 100;
        s.clear();
        assert!(s.messages.is_empty());
        assert_eq!(s.input_tokens, 0);
        assert_eq!(s.last_input_tokens, 0);
        assert_eq!(s.system, "sys");
    }

    #[test]
    fn test_usage_from_delta_overwrites_zero_start() {
        // DEV-TAO-3（2026-12-15 智谱网关实测形状）：message_start.usage 恒全 0，
        // 真实 input_tokens（含缓存分项）在收尾 message_delta.usage 里——
        // 修后 input/last_input 必须取 delta 真值，会话文件 assistant 行落真 input。
        let script = json!({
            "events": [
                {"type": "message_start", "message": {"model": "glm-5.4", "usage": {"input_tokens": 0, "output_tokens": 0}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "在"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                 "usage": {"input_tokens": 18, "output_tokens": 4, "cache_read_input_tokens": 7}},
                {"type": "message_stop"}
            ]
        });
        let (addr, handle, _rx) = spawn_mock(vec![script]);
        let cfg = test_config(format!("http://{}", addr));
        let session_file =
            std::env::temp_dir().join(format!("tao-usage-delta-{}.jsonl", std::process::id()));
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let log = JsonlLog::new(&session_file).unwrap();
        let mut session = Session::new("sys".to_string());
        session.push_user_text("只回两个字：在吗");
        let mut texts = String::new();
        let mut tools_log = Vec::new();
        let mut answer = String::new();
        {
            let mut env = make_env!(&cfg, &client, &log, &tools::builtin_tools(false), &mut texts,
                                    &mut tools_log, &mut answer, None, None, None, None);
            session.run_turn(&mut env).unwrap();
        }
        assert_eq!(session.input_tokens, 18, "input 必须取 message_delta 真值");
        assert_eq!(session.last_input_tokens, 18);
        assert_eq!(session.output_tokens, 4);
        let line = std::fs::read_to_string(&session_file).unwrap();
        let found = line
            .lines()
            .filter_map(|l| serde_json::from_str::<Value>(l).ok())
            .find(|v| v["type"] == "assistant" && v["message"]["usage"].is_object())
            .expect("assistant 行应带 usage");
        assert_eq!(found["message"]["usage"]["input_tokens"], 18);
        assert_eq!(found["message"]["usage"]["cache_read_input_tokens"], 7);
        handle.join().unwrap();
        let _ = std::fs::remove_file(&session_file);
    }
}
