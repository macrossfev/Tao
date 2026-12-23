//! MCP 客户端：stdio 上的 JSON-RPC 2.0（newline-delimited）。
//!
//! `--mcp-config`（或默认 `./mcp-config.json`）形如：
//! `{"mcpServers": {"ccc": {"command": "…", "args": […], "env": {…}}}}`
//! 拉起后走 initialize → tools/list，把远端工具注册成 `mcp__<server>__<tool>`；
//! 模型调用时转发 `tools/call` 并把 content 文本拼回 tool_result。

use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, Stdio};

pub const MCP_TOOL_PREFIX: &str = "mcp__";

pub struct McpServer {
    #[allow(dead_code)]
    pub name: String,
    child: Child,
    stdin: ChildStdin,
    reader: BufReader<std::process::ChildStdout>,
    next_id: u64,
}

impl McpServer {
    /// 拉起一个 stdio MCP server 并完成 initialize + tools/list。
    pub fn spawn(name: &str, cfg: &Value) -> Result<(McpServer, Vec<Value>), String> {
        let command = cfg
            .get("command")
            .and_then(|v| v.as_str())
            .ok_or_else(|| format!("MCP server {} 缺 command", name))?;
        let args: Vec<String> = cfg
            .get("args")
            .and_then(|v| v.as_array())
            .map(|a| {
                a.iter()
                    .filter_map(|x| x.as_str().map(String::from))
                    .collect()
            })
            .unwrap_or_default();
        let mut cmd = Command::new(command);
        cmd.args(&args).stdin(Stdio::piped()).stdout(Stdio::piped());
        // stderr 吞掉防死锁；显式 env 覆盖
        cmd.stderr(Stdio::null());
        if let Some(env) = cfg.get("env").and_then(|v| v.as_object()) {
            for (k, v) in env {
                if let Some(vs) = v.as_str() {
                    cmd.env(k, vs);
                }
            }
        }
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("MCP server {} 启动失败 ({}): {}", name, command, e))?;
        let stdin = child.stdin.take().ok_or("拿不到 stdin")?;
        let stdout = child.stdout.take().ok_or("拿不到 stdout")?;
        let mut srv = McpServer {
            name: name.to_string(),
            child,
            stdin,
            reader: BufReader::new(stdout),
            next_id: 1,
        };

        // initialize
        let init = srv.request(
            "initialize",
            json!({
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "tao-agent", "version": "0.1.0"},
            }),
        )?;
        if init.get("protocolVersion").is_none() && init.get("serverInfo").is_none() {
            return Err(format!("MCP server {} initialize 响应异常", name));
        }
        // initialized 通知（无 id，不等待）
        srv.notify("notifications/initialized", json!({}))?;
        // tools/list
        let listing = srv.request("tools/list", json!({}))?;
        let tools = listing
            .get("tools")
            .and_then(|t| t.as_array())
            .cloned()
            .unwrap_or_default();
        Ok((srv, tools))
    }

    fn send(&mut self, v: &Value) -> Result<(), String> {
        let line = format!("{}\n", v);
        self.stdin
            .write_all(line.as_bytes())
            .map_err(|e| format!("MCP 写 stdin 失败: {}", e))?;
        self.stdin
            .flush()
            .map_err(|e| format!("MCP flush 失败: {}", e))
    }

    fn notify(&mut self, method: &str, params: Value) -> Result<(), String> {
        self.send(&json!({"jsonrpc": "2.0", "method": method, "params": params}))
    }

    /// 发请求并按 id 等响应（中间的 notification/请求行跳过；EOF 视为 server 退出）。
    fn request(&mut self, method: &str, params: Value) -> Result<Value, String> {
        let id = self.next_id;
        self.next_id += 1;
        self.send(&json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}))?;
        let mut line = String::new();
        loop {
            line.clear();
            let n = self
                .reader
                .read_line(&mut line)
                .map_err(|e| format!("MCP 读 stdout 失败: {}", e))?;
            if n == 0 {
                return Err(format!(
                    "MCP server {} 在等待 {} 响应时退出（EOF）",
                    self.name, method
                ));
            }
            let Ok(v) = serde_json::from_str::<Value>(line.trim()) else {
                continue; // 非法行跳过
            };
            if v.get("id").and_then(|i| i.as_u64()) == Some(id) {
                if let Some(err) = v.get("error") {
                    return Err(format!(
                        "MCP {} 出错: {}",
                        method,
                        err.get("message")
                            .and_then(|m| m.as_str())
                            .unwrap_or("未知错误")
                    ));
                }
                return v
                    .get("result")
                    .cloned()
                    .ok_or_else(|| format!("MCP {} 响应缺 result", method));
            }
            // 其他行（notification 等）忽略继续读
        }
    }

    /// tools/call。结果 isError=true 或 JSON-RPC error 转为 Err。
    pub fn call_tool(&mut self, tool: &str, args: &Value) -> Result<String, String> {
        let result = self.request("tools/call", json!({"name": tool, "arguments": args}))?;
        let is_err = result
            .get("isError")
            .and_then(|b| b.as_bool())
            .unwrap_or(false);
        let mut text = String::new();
        if let Some(items) = result.get("content").and_then(|c| c.as_array()) {
            for item in items {
                if item.get("type").and_then(|t| t.as_str()) == Some("text") {
                    if let Some(t) = item.get("text").and_then(|t| t.as_str()) {
                        if !text.is_empty() {
                            text.push('\n');
                        }
                        text.push_str(t);
                    }
                }
            }
        }
        if is_err {
            Err(if text.is_empty() {
                "MCP 工具返回 isError".to_string()
            } else {
                text
            })
        } else {
            Ok(if text.is_empty() {
                "(无文本内容)".to_string()
            } else {
                text
            })
        }
    }

    pub fn shutdown(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for McpServer {
    fn drop(&mut self) {
        self.shutdown();
    }
}

/// 全部 MCP server 的管理器。
pub struct McpManager {
    pub servers: BTreeMap<String, (McpServer, Vec<Value>)>,
}

impl McpManager {
    /// 从配置文件加载并拉起全部 server。单个 server 失败不炸整体（收集错误）。
    pub fn load(path: &std::path::Path) -> Result<(McpManager, Vec<String>), String> {
        let text = std::fs::read_to_string(path)
            .map_err(|e| format!("MCP 配置读取失败 {}: {}", path.display(), e))?;
        let v: Value = serde_json::from_str(&text)
            .map_err(|e| format!("MCP 配置非法 JSON: {}", e))?;
        let servers_cfg = v
            .get("mcpServers")
            .and_then(|s| s.as_object())
            .ok_or("MCP 配置缺 mcpServers 对象")?;
        let mut servers = BTreeMap::new();
        let mut errors = Vec::new();
        for (name, cfg) in servers_cfg {
            match McpServer::spawn(name, cfg) {
                Ok((srv, tools)) => {
                    servers.insert(name.clone(), (srv, tools));
                }
                Err(e) => errors.push(e),
            }
        }
        Ok((McpManager { servers }, errors))
    }

    /// 全部远端工具的注册表：`mcp__<server>__<tool>` → ToolDef JSON。
    pub fn tool_defs(&self) -> Vec<Value> {
        let mut out = Vec::new();
        for (sname, (_srv, tools)) in &self.servers {
            for t in tools {
                let tname = t.get("name").and_then(|n| n.as_str()).unwrap_or_default();
                if tname.is_empty() {
                    continue;
                }
                out.push(json!({
                    "name": format!("{}{}__{}", MCP_TOOL_PREFIX, sname, tname),
                    "description": format!(
                        "[MCP server: {}] {}",
                        sname,
                        t.get("description").and_then(|d| d.as_str()).unwrap_or("")
                    ),
                    "input_schema": t.get("inputSchema").cloned().unwrap_or_else(|| json!({"type":"object"})),
                }));
            }
        }
        out
    }

    /// 分发 `mcp__<server>__<tool>` 调用。
    pub fn call(&mut self, qualified: &str, args: &Value) -> Result<String, String> {
        let rest = qualified
            .strip_prefix(MCP_TOOL_PREFIX)
            .ok_or_else(|| format!("非 MCP 工具名: {}", qualified))?;
        let (sname, tname) = rest
            .split_once("__")
            .ok_or_else(|| format!("MCP 工具名应形如 mcp__<server>__<tool>: {}", qualified))?;
        let (srv, _tools) = self
            .servers
            .get_mut(sname)
            .ok_or_else(|| format!("MCP server {} 未注册", sname))?;
        srv.call_tool(tname, args)
    }

    pub fn shutdown_all(&mut self) {
        for (srv, _) in self.servers.values_mut() {
            srv.shutdown();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mock_path() -> std::path::PathBuf {
        std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/mock_mcp_server.py")
    }

    fn load_mock() -> McpManager {
        let cfg = json!({
            "mcpServers": {
                "mock": {"command": "python3", "args": ["-I", mock_path().to_string_lossy()]},
                "broken": {"command": "/nonexistent-cmd-xyz"}
            }
        });
        let tmp = std::env::temp_dir().join(format!("tao-mcp-{}.json", std::process::id()));
        std::fs::write(&tmp, cfg.to_string()).unwrap();
        let (mgr, errors) = match McpManager::load(&tmp) {
            Ok(x) => x,
            Err(e) => panic!("load 不应整体失败: {}", e),
        };
        std::fs::remove_file(&tmp).ok();
        assert_eq!(errors.len(), 1, "broken server 应收集错误：{:?}", errors);
        assert!(errors[0].contains("broken"));
        mgr
    }

    #[test]
    fn test_mcp_initialize_list_call() {
        let mut mgr = load_mock();
        // 工具注册
        let defs = mgr.tool_defs();
        assert_eq!(defs.len(), 2);
        let names: Vec<&str> = defs
            .iter()
            .filter_map(|d| d.get("name").and_then(|n| n.as_str()))
            .collect();
        assert!(names.contains(&"mcp__mock__echo"));
        assert!(names.contains(&"mcp__mock__fail"));
        let echo = defs.iter().find(|d| d["name"] == "mcp__mock__echo").unwrap();
        assert!(echo["description"].as_str().unwrap().contains("[MCP server: mock]"));
        assert_eq!(echo["input_schema"]["type"], "object");

        // 正常调用
        let r = mgr
            .call("mcp__mock__echo", &json!({"text": "hello"}))
            .unwrap();
        assert_eq!(r, "echo:hello");

        // isError → Err
        let e = mgr.call("mcp__mock__fail", &json!({})).unwrap_err();
        assert!(e.contains("故意失败"), "got: {}", e);

        // 未注册 server / 非法名
        let e = mgr.call("mcp__nope__x", &json!({})).unwrap_err();
        assert!(e.contains("未注册"));
        let e = mgr.call("NotMcp", &json!({})).unwrap_err();
        assert!(e.contains("非 MCP 工具名"));

        mgr.shutdown_all();
    }

    #[test]
    fn test_load_missing_file() {
        let e = match McpManager::load(std::path::Path::new("/nonexistent-mcp.json")) {
            Err(e) => e,
            Ok(_) => panic!("缺失文件应报错"),
        };
        assert!(e.contains("读取失败"));
    }
}
