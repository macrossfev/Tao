//! 断点存取（T-RUST-8）：`/save` 把目标／进度／现场／待办写成 Markdown 断点文件，
//! `/load` 载回上下文接续。文件默认落 `/app/data/tao-saves/<席位>-<名称>.md`
//! （父目录不存在退到 `./tao-saves/`），与 cron 落盘（tao-cron.json）配合实现
//! 跨重启续传：重启后席位拉起，`/load 断点文件` 即恢复现场。
//!
//! 摘要生成：优先调一次模型按固定四节模板产出（同 compact 的流式调用）；
//! 模型不可用/输出不合模板时退回机械兜底（原始对话片段直录），绝不因摘要
//! 失败丢班。纯函数（build/parse/wrap/fallback）与本文件 IO 分离，可单测。

use crate::api::ApiClient;
use crate::cli::Config;
use crate::jsonlog::JsonlLog;
use crate::session::Session;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

/// 默认断点目录（容器内；父目录 /app/data 不在时退到 ./tao-saves）。
pub const DEFAULT_SAVE_DIR: &str = "/app/data/tao-saves";

pub const SEC_GOAL: &str = "## 目标";
pub const SEC_PROGRESS: &str = "## 进度";
pub const SEC_SCENE: &str = "## 现场";
pub const SEC_TODOS: &str = "## 待办";

/// 断点摘要器 system 提示词：只输出固定四节 Markdown。
pub const SAVE_SYSTEM_PROMPT: &str = "你是会话断点摘要器。把给出的对话历史整理成断点存档，\
输出 Markdown 且只含以下四节，标题一字不差：\n\
## 目标\n（这个会话在办什么事，一两句）\n\
## 进度\n（已完成的关键操作与结果，逐条「- 」）\n\
## 现场\n（重要路径、状态、证据、决定；逐条「- 」）\n\
## 待办\n（下一步动作，逐条「- 」，没有写（无））\n\
直接输出正文，不要客套、不要代码围栏。";

#[derive(Debug, Clone)]
pub struct BpMeta {
    pub seat: String,
    pub model: String,
    pub cwd: String,
    pub session_file: String,
    pub saved_at: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct BpContent {
    pub goal: String,
    pub progress: String,
    pub scene: String,
    pub todos: Vec<String>,
}

/// 断点 Markdown 全文（元信息头＋固定四节）。
pub fn build_markdown(meta: &BpMeta, c: &BpContent) -> String {
    let mut s = String::new();
    s.push_str(&format!(
        "# tao 断点 · {} · {}\n\n",
        if meta.seat.is_empty() { "未知席位" } else { &meta.seat },
        meta.saved_at
    ));
    s.push_str(&format!("- 席位：{}\n", meta.seat));
    s.push_str(&format!("- 模型：{}\n", meta.model));
    s.push_str(&format!("- 工作目录：{}\n", meta.cwd));
    s.push_str(&format!("- 会话文件：{}\n", meta.session_file));
    s.push_str(&format!("- 保存时间：{}\n\n", meta.saved_at));
    s.push_str(&format!("{}\n{}\n\n", SEC_GOAL, c.goal));
    s.push_str(&format!("{}\n{}\n\n", SEC_PROGRESS, c.progress));
    s.push_str(&format!("{}\n{}\n\n", SEC_SCENE, c.scene));
    s.push_str(SEC_TODOS);
    s.push('\n');
    if c.todos.is_empty() {
        s.push_str("（无）\n");
    } else {
        for t in &c.todos {
            s.push_str(&format!("- {}\n", t));
        }
    }
    s
}

/// 解析断点 Markdown（四节齐才认；缺节返回 None 由调用方走兜底）。
/// 待办取「- 」列表项；「（无）」视为空。
pub fn parse_markdown(text: &str) -> Option<BpContent> {
    let section = |head: &str, next: Option<&str>| -> Option<String> {
        let start = text.find(head)?;
        let body_start = start + head.len();
        let end = match next.and_then(|n| text[body_start..].find(n)) {
            Some(off) => body_start + off,
            None => text.len(),
        };
        Some(text[body_start..end].trim().to_string())
    };
    let goal = section(SEC_GOAL, Some(SEC_PROGRESS))?;
    let progress = section(SEC_PROGRESS, Some(SEC_SCENE))?;
    let scene = section(SEC_SCENE, Some(SEC_TODOS))?;
    let todos_body = section(SEC_TODOS, None)?;
    let todos: Vec<String> = todos_body
        .lines()
        .map(|l| l.trim())
        .filter(|l| l.starts_with("- "))
        .map(|l| l[2..].trim().to_string())
        .filter(|l| !l.is_empty() && l != "（无）")
        .collect();
    if goal.is_empty() && progress.is_empty() && scene.is_empty() && todos.is_empty() {
        return None;
    }
    Some(BpContent {
        goal,
        progress,
        scene,
        todos,
    })
}

/// 模型摘要不可用时的机械兜底：原始对话片段直录进「现场」。
pub fn fallback_content(recent: &str) -> BpContent {
    BpContent {
        goal: "（模型摘要不可用，本条为机械兜底——请人工补全目标）".to_string(),
        progress: "（未摘要——见「现场」原始记录）".to_string(),
        scene: truncate_chars(recent, 4000),
        todos: vec!["（未生成——模型摘要失败，请人工梳理）".to_string()],
    }
}

fn truncate_chars(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        s.to_string()
    } else {
        let t: String = s.chars().take(max).collect();
        format!("{}\n…[已截断，原 {} 字符]", t, s.chars().count())
    }
}

/// /load 注入对话的包装文本。
pub fn wrap_load(path: &Path, content: &str) -> String {
    format!(
        "<tao:breakpoint path=\"{}\">\n{}\n</tao:breakpoint>\n\n\
         （以上是本席位此前会话的断点存档，用于恢复上下文；请基于「待办」继续，\
         不必重复已完成的部分。）",
        path.display(),
        content
    )
}

/// 断点目录解析：默认目录父路径存在才用，否则退 ./tao-saves。
pub fn resolve_save_dir() -> PathBuf {
    let def = Path::new(DEFAULT_SAVE_DIR);
    if def.parent().map(|p| p.is_dir()).unwrap_or(false) {
        def.to_path_buf()
    } else {
        PathBuf::from("tao-saves")
    }
}

/// 文件名消毒：保留字母数字、`-_.` 与常用 CJK，其余压 `-`；空则按时间戳。
fn sanitize_name(name: &str) -> String {
    let mut out = String::new();
    for c in name.chars() {
        if c.is_ascii_alphanumeric()
            || matches!(c, '-' | '_' | '.')
            || ('\u{4E00}'..='\u{9FFF}').contains(&c)
        {
            out.push(c);
        } else if !out.ends_with('-') {
            out.push('-');
        }
    }
    let out = out.trim_matches('-').to_string();
    if out.is_empty() {
        crate::util::tag_now()
    } else {
        out
    }
}

/// 写断点文件：`<dir>/<席位>-<名称>.md`（同名覆盖，路径确定可预期）。
pub fn save_to_dir(dir: &Path, seat: &str, name: Option<&str>, md: &str) -> Result<PathBuf, String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("建断点目录 {} 失败: {}", dir.display(), e))?;
    let seat = sanitize_name(if seat.is_empty() { "seat" } else { seat });
    let name = sanitize_name(name.unwrap_or(""));
    let file = dir.join(format!("{}-{}.md", seat, name));
    std::fs::write(&file, md).map_err(|e| format!("写断点文件 {} 失败: {}", file.display(), e))?;
    Ok(file)
}

/// 列出断点文件（新到旧）。
pub fn list_saves(dir: &Path) -> Vec<PathBuf> {
    let Ok(rd) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut items: Vec<(std::time::SystemTime, PathBuf)> = rd
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| p.extension().map(|x| x == "md").unwrap_or(false))
        .filter_map(|p| {
            let m = std::fs::metadata(&p).ok()?.modified().ok()?;
            Some((m, p))
        })
        .collect();
    items.sort_by(|a, b| b.0.cmp(&a.0));
    items.into_iter().map(|(_, p)| p).collect()
}

/// 会话历史的文本简报（从尾往前收集 text 块，cap 字符）。
pub fn session_transcript_brief(session: &Session, max_chars: usize) -> String {
    let mut parts: Vec<String> = Vec::new();
    for m in session.messages.iter().rev() {
        let role = m.get("role").and_then(|r| r.as_str()).unwrap_or("?");
        let content = m.get("content");
        let mut texts: Vec<String> = Vec::new();
        match content {
            Some(Value::Array(a)) => {
                for b in a {
                    if b.get("type").and_then(|t| t.as_str()) == Some("text") {
                        if let Some(t) = b.get("text").and_then(|t| t.as_str()) {
                            texts.push(t.to_string());
                        }
                    }
                }
            }
            Some(Value::String(s)) => texts.push(s.clone()),
            _ => {}
        }
        for t in texts {
            parts.push(format!("[{}] {}", role, t));
        }
        let joined = parts.join("\n");
        if joined.chars().count() >= max_chars {
            break;
        }
    }
    parts.reverse();
    truncate_chars(&parts.join("\n"), max_chars)
}

fn model_sections(client: &ApiClient, model: &str, transcript: &str) -> Result<BpContent, String> {
    let body = json!({
        "model": ApiClient::wire_model(model),
        "max_tokens": 2048,
        "system": SAVE_SYSTEM_PROMPT,
        "messages": [
            {"role": "user", "content": json!([
                {"type": "text", "text": format!("请把以下对话历史整理成断点存档：\n\n{}", transcript)}
            ])}
        ],
        "stream": true,
    });
    // 流式路径走 on_text 回调；非流式 JSON 路径回调不触发、文本在 resp.text
    // （同 compact::compact_messages 的双取口径），两者取非空者。
    let mut streamed = String::new();
    let resp = client.stream_message(&body, &mut |t| streamed.push_str(t))?;
    let text = if resp.text.trim().is_empty() {
        streamed
    } else {
        resp.text
    };
    if text.trim().is_empty() {
        return Err("模型响应为空".to_string());
    }
    parse_markdown(&text).ok_or_else(|| "模型输出不合断点模板（缺节）".to_string())
}

/// 存档核心（handover 与 /save 共用）：模型摘要→兜底→写文件。
/// 全部成功返回 (路径, 是否兜底)；只有连文件都写不进去才算存档失败。
pub fn archive_to_file(
    cfg: &Config,
    client: &ApiClient,
    session: &Session,
    log: &JsonlLog,
    name: Option<&str>,
) -> Result<(PathBuf, bool), String> {
    archive_to_file_in(&resolve_save_dir(), cfg, client, session, log, name)
}

/// 同上，存档目录显式给定（测试与换手自检用）。
pub fn archive_to_file_in(
    dir: &Path,
    cfg: &Config,
    client: &ApiClient,
    session: &Session,
    log: &JsonlLog,
    name: Option<&str>,
) -> Result<(PathBuf, bool), String> {
    let meta = BpMeta {
        seat: cfg.seat.clone().unwrap_or_default(),
        model: cfg.model.clone(),
        cwd: std::env::current_dir()
            .map(|p| p.to_string_lossy().to_string())
            .unwrap_or_default(),
        session_file: cfg.session_file.to_string_lossy().to_string(),
        saved_at: crate::util::iso8601_now(),
    };
    let transcript = session_transcript_brief(session, 12_000);
    if transcript.is_empty() {
        return Err("会话还没有内容，无可保存的断点".to_string());
    }
    let content = match model_sections(client, &cfg.model, &transcript) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("[tao-agent] 模型摘要失败（{}），改用机械兜底", e);
            fallback_content(&transcript)
        }
    };
    let md = build_markdown(&meta, &content);
    let p = save_to_dir(dir, &meta.seat, name, &md)?;
    let used_fallback = content.progress.starts_with("（未摘要");
    log.write(json!({
        "type": "save",
        "timestamp": crate::util::iso8601_now(),
        "path": p.to_string_lossy(),
        "chars": md.chars().count(),
        "mode": if used_fallback { "fallback" } else { "model" },
    }));
    Ok((p, used_fallback))
}

/// `/save [名称]`：生成断点文件并写 JSONL 事件；输出走 stdout/stderr。
pub fn handle_save(
    cfg: &Config,
    client: &ApiClient,
    session: &Session,
    log: &JsonlLog,
    name: Option<&str>,
) {
    match archive_to_file(cfg, client, session, log, name) {
        Ok((p, fallback)) => {
            let chars = std::fs::read_to_string(&p)
                .map(|t| t.chars().count())
                .unwrap_or(0);
            println!(
                "断点已保存：{}（{} 字，{}）—— /load {} 可恢复",
                p.display(),
                chars,
                if fallback { "机械兜底" } else { "模型摘要" },
                p.display()
            );
        }
        Err(e) => eprintln!("[tao-agent] {}", e),
    }
}

/// `/load [文件|名称]`：无参数列出断点文件；有参数读文件返回包装文本
/// （None＝只列出，没载入）。
pub fn handle_load(log: &JsonlLog, arg: Option<&str>) -> Option<String> {
    let dir = resolve_save_dir();
    let Some(arg) = arg else {
        let files = list_saves(&dir);
        if files.is_empty() {
            println!("（{} 下还没有断点文件）", dir.display());
        } else {
            println!("断点文件（新到旧）：");
            for f in &files {
                println!("- {}", f.display());
            }
        }
        return None;
    };
    let cand = Path::new(arg);
    let path = if cand.is_absolute() || cand.exists() {
        cand.to_path_buf()
    } else {
        dir.join(arg)
    };
    let path = if path.exists() {
        path
    } else if path.extension().is_none() && path.with_extension("md").exists() {
        path.with_extension("md")
    } else {
        eprintln!("[tao-agent] 查无断点文件：{}", arg);
        return None;
    };
    let content = match std::fs::read_to_string(&path) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("[tao-agent] 读断点失败 {}: {}", path.display(), e);
            return None;
        }
    };
    let wrapped = wrap_load(&path, &content);
    println!(
        "断点已载入：{}（{} 字）——下一条消息会带上断点上下文继续",
        path.display(),
        content.chars().count()
    );
    log.write(json!({
        "type": "load",
        "timestamp": crate::util::iso8601_now(),
        "path": path.to_string_lossy(),
        "chars": content.chars().count(),
    }));
    Some(wrapped)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn meta() -> BpMeta {
        BpMeta {
            seat: "footman1".to_string(),
            model: "glm-5.3-flash[1m]".to_string(),
            cwd: "/share/cap1".to_string(),
            session_file: "/tmp/s.jsonl".to_string(),
            saved_at: "2026-12-13T14:00:00.000Z".to_string(),
        }
    }

    fn content() -> BpContent {
        BpContent {
            goal: "补齐 T-RUST-8 四件能力".to_string(),
            progress: "- msg 改完\n- dispatch 登记簿落地".to_string(),
            scene: "镜像已重建；探针容器在跑".to_string(),
            todos: vec!["跑探针".to_string(), "出包".to_string()],
        }
    }

    #[test]
    fn test_build_and_parse_roundtrip() {
        let md = build_markdown(&meta(), &content());
        assert!(md.contains("# tao 断点 · footman1"));
        assert!(md.contains("- 席位：footman1"));
        assert!(md.contains(SEC_GOAL) && md.contains(SEC_PROGRESS));
        assert!(md.contains(SEC_SCENE) && md.contains(SEC_TODOS));
        let p = parse_markdown(&md).expect("四节齐应解析成功");
        assert_eq!(p.goal, "补齐 T-RUST-8 四件能力");
        assert_eq!(p.progress, "- msg 改完\n- dispatch 登记簿落地");
        assert_eq!(p.scene, "镜像已重建；探针容器在跑");
        assert_eq!(p.todos, vec!["跑探针", "出包"]);
    }

    #[test]
    fn test_parse_rejects_missing_sections_and_empty_todo_marker() {
        assert!(parse_markdown("只有一段普通文字").is_none());
        let mut md = build_markdown(&meta(), &content());
        md = md.replace(SEC_SCENE, "## 其他");
        assert!(parse_markdown(&md).is_none(), "现场节被换掉应拒");
        // 待办「（无）」→ 空 todo 列表
        let mut md2 = build_markdown(&meta(), &content());
        md2 = md2.replace("- 跑探针\n- 出包\n", "（无）\n");
        let p2 = parse_markdown(&md2).unwrap();
        assert!(p2.todos.is_empty());
    }

    #[test]
    fn test_fallback_and_wrap_load() {
        let c = fallback_content("[user] 做探针\n[assistant] 完成");
        assert!(c.goal.contains("机械兜底"));
        assert!(c.scene.contains("做探针"));
        // 截断生效
        let long = "字".repeat(6000);
        assert!(fallback_content(&long).scene.chars().count() < 4200);
        let w = wrap_load(Path::new("/x/bp.md"), "断点正文");
        assert!(w.contains("<tao:breakpoint path=\"/x/bp.md\">"));
        assert!(w.contains("断点正文"));
        assert!(w.contains("待办"));
    }

    #[test]
    fn test_save_to_dir_and_list_saves() {
        let dir = std::env::temp_dir().join(format!("tao-save-{}", std::process::id()));
        let p1 = save_to_dir(&dir, "footman1", Some("探针 班"), "内容一").unwrap();
        assert!(p1.ends_with("footman1-探针-班.md"));
        assert_eq!(std::fs::read_to_string(&p1).unwrap(), "内容一");
        // 同名覆盖
        save_to_dir(&dir, "footman1", Some("探针-班"), "内容二").unwrap();
        assert_eq!(std::fs::read_to_string(&p1).unwrap(), "内容二");
        // 空名称 → 时间戳文件
        let p2 = save_to_dir(&dir, "", None, "x").unwrap();
        assert!(p2.file_name().unwrap().to_string_lossy().starts_with("seat-2"));
        // 列表含两个文件
        let files = list_saves(&dir);
        assert_eq!(files.len(), 2);
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_transcript_brief_uses_text_blocks() {
        let mut s = Session::new("sys".to_string());
        s.push_user_text("第一条");
        s.messages.push(json!({
            "role": "assistant",
            "content": json!([{"type": "text", "text": "回复一"}])
        }));
        let brief = session_transcript_brief(&s, 5000);
        assert!(brief.contains("[user] 第一条"), "got: {}", brief);
        assert!(brief.contains("[assistant] 回复一"));
        // 空会话 → 空串
        assert!(session_transcript_brief(&Session::new("s".to_string()), 100).is_empty());
    }

    #[test]
    fn test_sanitize_name() {
        assert_eq!(sanitize_name("探针 班/1"), "探针-班-1");
        assert_eq!(sanitize_name("abc.def_x-y"), "abc.def_x-y");
        // 空名/全非法字符 → 落时间戳标签（YYYYMMDD-HHMMSS 形状）
        assert_eq!(sanitize_name("").len(), 15);
        assert_eq!(sanitize_name("///").len(), 15);
        assert!(sanitize_name("").contains('-'));
    }

    #[test]
    fn test_archive_to_file_in_writes_and_reports_fallback() {
        // client 指向不可达端口：模型摘要必败 → 机械兜底，文件仍应写成功
        let dir = std::env::temp_dir().join(format!("tao-save-ar-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let cfg = crate::cli::Config {
            model: "m".to_string(),
            effort: crate::cli::Effort::Max,
            permission_mode: "default".to_string(),
            skills_dir: None,
            mcp_config: None,
            session_file: dir.join("s.jsonl"),
            prompt: None,
            base_url: "http://127.0.0.1:1".to_string(),
            api_key: "k".to_string(),
            compact_window: None,
            load_history: false,
            interactive: false,
            seat: Some("footman1".to_string()),
            bus_dir: None,
            cron_file: None,
            wiki_dir: None,
            tao_seat: None,
            seats_file: None,
            dispatch_file: None,
        };
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let log = JsonlLog::new(&cfg.session_file).unwrap();
        let mut s = Session::new("sys".to_string());
        s.push_user_text("在办的事");
        let (p, fallback) =
            archive_to_file_in(&dir, &cfg, &client, &s, &log, Some("换手")).unwrap();
        assert!(fallback, "模型不可用应走机械兜底");
        assert!(p.to_string_lossy().contains("footman1-换手"));
        let md = std::fs::read_to_string(&p).unwrap();
        assert!(parse_markdown(&md).is_some(), "兜底产物也须过四节模板");
        assert!(md.contains("在办的事"));
        // 空会话 → 存档失败（Err）
        let empty = Session::new("sys".to_string());
        assert!(archive_to_file_in(&dir, &cfg, &client, &empty, &log, None).is_err());
        // 写不进的目录（目录位被文件占着）→ 存档失败（Err）＝「存档失败不换」的失败形态
        let blocker = dir.join("占位文件");
        std::fs::write(&blocker, "x").unwrap();
        assert!(archive_to_file_in(
            &blocker,
            &cfg,
            &client,
            &s,
            &log,
            None
        )
        .is_err());
        std::fs::remove_dir_all(&dir).ok();
    }
}
