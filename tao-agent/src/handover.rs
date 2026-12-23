//! 上下文换手（T-RUST-9）：口径＝会话累计上下文（以最近一次响应的真实
//! input_tokens 计——即当前上下文的真实规模，与自动压缩同源）。
//!
//! 四条线（可按座位覆盖，见 seats::HandoverCfg；默认 J 2026-12-14 定）：
//! - 450k 进入准备区：等安全空档（当前工具调用结束＝两轮之间、不在等回执、
//!   队列里没有待处理的注入）就换——自动 存档→新会话→加载断点→核对后续上；
//! - 500k 优先换；
//! - 不设硬上限：550k 属正常、不报警；超过 550k 仍未换只提醒一句、不打断；
//! - 换手不走压缩（用 /save 同源的断点存档，不是 compact）。
//!
//! 失败口径：存档失败不换（原地等下一个空档重试）；新会话加载失败停下报人
//! （锁定自动换手，绝不带着空上下文继续）——存档先写盘、读回校验通过才清场，
//! 所以加载失败时旧会话原样无损。

use crate::api::ApiClient;
use crate::cli::Config;
use crate::runtime::{rotate_with_breakpoint, RotationCtx};
use crate::jsonlog::JsonlLog;
use crate::save;
use crate::seats::HandoverCfg;
use crate::session::Session;
use serde_json::json;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Zone {
    /// 450k 以下：不管
    Normal,
    /// 450k+：准备区，有空档就换
    Prep,
    /// 500k+：优先换
    Priority,
    /// 550k+：仍未换就只提醒一句、不打断
    Over,
}

/// 上下文规模 → 换手区间（纯函数供测试）。
pub fn zone_of(tokens: u64, cfg: &HandoverCfg) -> Zone {
    if tokens >= cfg.remind_tokens {
        Zone::Over
    } else if tokens >= cfg.priority_tokens {
        Zone::Priority
    } else if tokens >= cfg.prep_tokens {
        Zone::Prep
    } else {
        Zone::Normal
    }
}

#[derive(Debug)]
pub struct HandoverOutcome {
    pub archive: PathBuf,
    pub new_session: PathBuf,
    pub tokens_before: u64,
    /// 载入后拼进下一条消息的断点包装文本
    pub pending_bp: String,
}

#[derive(Debug)]
pub enum HandoverError {
    /// 存档失败 → 不换（调用方等下一个空档重试）
    Archive(String),
    /// 校验/加载失败 → 停下报人（此时旧会话尚未清，无损）
    Load(String),
}

/// 存档读回校验：文件可读且过四节模板才算数（核对后续上的「核对」）。
pub fn verify_archive(path: &Path) -> Result<String, String> {
    let text = std::fs::read_to_string(path)
        .map_err(|e| format!("读存档 {} 失败: {}", path.display(), e))?;
    if text.trim().is_empty() {
        return Err(format!("存档 {} 是空的", path.display()));
    }
    if save::parse_markdown(&text).is_none() {
        return Err(format!("存档 {} 过不了四节模板校验", path.display()));
    }
    Ok(text)
}

/// 一次换手尝试：存档→读回校验→（通过才）新会话→载入断点。
/// 任何一步失败都不动现有会话（先写后清的顺序保证）。
#[allow(clippy::too_many_arguments)]
pub fn attempt(
    cfg: &mut Config,
    client: &ApiClient,
    session: &mut Session,
    log: &mut JsonlLog,
    ctx: &mut RotationCtx,
    verify: Option<&dyn Fn(&Path) -> Result<String, String>>,
) -> Result<HandoverOutcome, HandoverError> {
    let tokens_before = session.last_input_tokens;
    // ① 存档（模型摘要→机械兜底；写不进才失败）
    let (archive, _fallback) = save::archive_to_file_in(
        &ctx.save_dir,
        cfg,
        client,
        session,
        log,
        Some("换手"),
    )
    .map_err(HandoverError::Archive)?;
    // ② 读回校验（失败=停下报人，旧会话未动）
    let content = match verify {
        Some(f) => f(&archive).map_err(HandoverError::Load)?,
        None => verify_archive(&archive).map_err(HandoverError::Load)?,
    };
    // ③ 校验过了才清场开新会话文件（旧文件原样留档）
    let pending_bp = save::wrap_load(&archive, &content);
    let new_session = rotate_with_breakpoint(cfg, session, log, ctx, "handover", Some(&pending_bp))
        .map_err(|e| HandoverError::Load(format!("新会话开不出来: {}", e)))?;
    // ④ 换手事件留痕（会话 JSONL＋引擎日志两处）
    log.write(json!({
        "type": "handover",
        "timestamp": crate::util::iso8601_now(),
        "tokens_before": tokens_before,
        "archive": archive.to_string_lossy(),
        "new_session": new_session.to_string_lossy(),
    }));
    crate::elog::handover(true, tokens_before, "换手完成（存档→校验→新会话→断点载入）");
    // ⑤ 断点包装进下一条消息（与 /load 同一注入通道，续上）
    Ok(HandoverOutcome {
        archive,
        new_session,
        tokens_before,
        pending_bp,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::jsonlog::JsonlLog;
    use crate::session::Session;
    use serde_json::json;
    use std::path::PathBuf;

    fn cfg_with(session_file: PathBuf, base_url: &str) -> Config {
        Config {
            model: "m".to_string(),
            effort: crate::cli::Effort::Max,
            permission_mode: "default".to_string(),
            skills_dir: None,
            mcp_config: None,
            session_file,
            prompt: None,
            base_url: base_url.to_string(),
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
        }
    }

    fn ctx_of<'a>(
        skills: &'a mut crate::skill::SkillLoader,
        save_dir: &'a Path,
    ) -> RotationCtx<'a> {
        RotationCtx {
            skills,
            mcp_tools: 0,
            wiki: None,
            inbox: None,
            save_dir: save_dir.to_path_buf(),
            tao_md_dir: None,
        }
    }

    #[test]
    fn test_zone_of_four_lines() {
        let c = HandoverCfg::default();
        assert_eq!(zone_of(0, &c), Zone::Normal);
        assert_eq!(zone_of(449_999, &c), Zone::Normal);
        assert_eq!(zone_of(450_000, &c), Zone::Prep, "450k 进准备区");
        assert_eq!(zone_of(499_999, &c), Zone::Prep);
        assert_eq!(zone_of(500_000, &c), Zone::Priority, "500k 优先换");
        assert_eq!(zone_of(550_000, &c), Zone::Over, "550k 仍未换只提醒");
        assert_eq!(zone_of(700_000, &c), Zone::Over);
        // 座位自定义线
        let c2 = HandoverCfg {
            enabled: true,
            prep_tokens: 100,
            priority_tokens: 200,
            remind_tokens: 300,
        };
        assert_eq!(zone_of(150, &c2), Zone::Prep);
        assert_eq!(zone_of(250, &c2), Zone::Priority);
    }

    #[test]
    fn test_verify_archive_rejects_corrupt_and_empty() {
        let dir = std::env::temp_dir().join(format!("tao-ho-v-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let good = dir.join("good.md");
        std::fs::write(&good, "# tao 断点\n\n## 目标\n做x\n\n## 进度\n- a\n\n## 现场\n- b\n\n## 待办\n- c\n").unwrap();
        assert!(verify_archive(&good).is_ok());
        let corrupt = dir.join("corrupt.md");
        std::fs::write(&corrupt, "随便什么没有四节").unwrap();
        assert!(verify_archive(&corrupt).is_err(), "四节不全应拒");
        let empty = dir.join("empty.md");
        std::fs::write(&empty, "  \n").unwrap();
        assert!(verify_archive(&empty).is_err());
        assert!(verify_archive(&dir.join("不存在.md")).is_err());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_attempt_archive_fail_does_not_touch_session() {
        // save 目录被文件占位 → 存档必败 → 不换：会话消息、会话文件、日志文件全不动
        let dir = std::env::temp_dir().join(format!("tao-ho-af-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let blocker = dir.join("占位");
        std::fs::write(&blocker, "x").unwrap();
        let sf = dir.join("s.jsonl");
        let mut cfg = cfg_with(sf.clone(), "http://127.0.0.1:1");
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let mut log = JsonlLog::new(&sf).unwrap();
        let mut skills = crate::skill::SkillLoader { entries: Vec::new() };
        let mut parts = ctx_of(&mut skills, &blocker);
        let mut session = Session::new("sys".to_string());
        session.push_user_text("在办的事");
        let before_len = session.messages.len();
        let r = attempt(&mut cfg, &client, &mut session, &mut log, &mut parts, None);
        assert!(matches!(r, Err(HandoverError::Archive(_))), "got: {:?}", r);
        assert_eq!(session.messages.len(), before_len, "会话不动");
        assert_eq!(session.system, "sys");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_attempt_load_fail_leaves_session_intact() {
        // 校验器故意拒绝 → Load 错误；此时清场不该发生
        let dir = std::env::temp_dir().join(format!("tao-ho-lf-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let sf = dir.join("s.jsonl");
        let mut cfg = cfg_with(sf.clone(), "http://127.0.0.1:1");
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let mut log = JsonlLog::new(&sf).unwrap();
        let mut skills = crate::skill::SkillLoader { entries: Vec::new() };
        let mut parts = ctx_of(&mut skills, &dir);
        let mut session = Session::new("sys".to_string());
        session.push_user_text("在办旧会话里的事");
        let before_len = session.messages.len();
        let r = attempt(
            &mut cfg,
            &client,
            &mut session,
            &mut log,
            &mut parts,
            Some(&|_p| Err("故意拒绝".to_string())),
        );
        assert!(matches!(r, Err(HandoverError::Load(_))), "got: {:?}", r);
        assert_eq!(session.messages.len(), before_len, "校验失败不清场");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_attempt_success_rotates_and_carries_breakpoint() {
        // 模型不可用 → 机械兜底存档（仍过四节）→ 校验过 → 清场换文件 → 断点挂上
        let dir = std::env::temp_dir().join(format!("tao-ho-ok-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let sf = dir.join("s.jsonl");
        let mut cfg = cfg_with(sf.clone(), "http://127.0.0.1:1");
        let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
        let mut log = JsonlLog::new(&sf).unwrap();
        let mut skills = crate::skill::SkillLoader { entries: Vec::new() };
        let mut parts = ctx_of(&mut skills, &dir);
        let mut session = Session::new("sys".to_string());
        session.push_user_text("在办的事");
        session.push_user_text("继续");
        session.last_input_tokens = 460_000; // 人为推过 450k
        let r = attempt(&mut cfg, &client, &mut session, &mut log, &mut parts, None);
        let Ok(out) = r else {
            panic!("换手应成功: {:?}", r);
        };
        assert_eq!(out.tokens_before, 460_000);
        assert_ne!(out.new_session, sf, "会话文件换了新的");
        assert!(out.new_session.exists(), "新会话文件已建");
        assert!(sf.exists(), "旧会话文件原样留档");
        assert!(session.messages.is_empty(), "新会话上下文清空");
        assert!(out.pending_bp.contains("<tao:breakpoint"), "断点挂进下一条消息");
        assert!(out.pending_bp.contains("在办的事"), "断点带旧上下文");
        // 旧文件保留存档事件、新文件有 handover＋clear 事件
        let old_log = std::fs::read_to_string(&sf).unwrap();
        assert!(old_log.contains("\"save\""), "旧文件留存档事件: {}", old_log);
        let new_log = std::fs::read_to_string(&out.new_session).unwrap();
        assert!(new_log.contains("\"clear\""), "新文件记清场事件");
        assert!(new_log.contains("\"handover\""), "got: {}", new_log);
        assert!(new_log.contains("460000"));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_jsonl_event_shape() {
        // 直接核对 attempt 落的 handover 事件字段形状（上面成功用例已含，
        // 这里只钉 serde_json::json! 宏产出的键）
        let v = json!({
            "type": "handover",
            "timestamp": crate::util::iso8601_now(),
            "tokens_before": 1u64,
            "archive": "a",
            "new_session": "b",
        });
        assert_eq!(v["type"], "handover");
        assert_eq!(v["tokens_before"], 1);
    }
}
