//! CLI 参数与环境变量解析（手写解析，零额外依赖）。
//!
//! 对齐现有 claude 启动口：--effort / --permission-mode / --model /
//! --skills-dir / --session-file / -p（一次性）／默认交互模式。

use std::path::PathBuf;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Effort {
    Low,
    Medium,
    High,
    Max,
}

impl Effort {
    pub fn parse(s: &str) -> Option<Effort> {
        match s {
            "low" => Some(Effort::Low),
            "medium" => Some(Effort::Medium),
            "high" => Some(Effort::High),
            "max" => Some(Effort::Max),
            _ => None,
        }
    }
    pub fn as_str(&self) -> &'static str {
        match self {
            Effort::Low => "low",
            Effort::Medium => "medium",
            Effort::High => "high",
            Effort::Max => "max",
        }
    }
}

#[derive(Debug)]
pub struct Config {
    /// 模型名（尾部 `[1m]` 由 API 层剥除，这里保留原样）
    pub model: String,
    pub effort: Effort,
    pub permission_mode: String,
    pub skills_dir: Option<PathBuf>,
    /// MCP 配置文件路径（None = 尝试 cwd 的 mcp-config.json，不存在则不启用）
    pub mcp_config: Option<PathBuf>,
    /// JSONL 会话日志路径
    pub session_file: PathBuf,
    /// 一次性提问（非交互模式）；None = 交互模式
    pub prompt: Option<String>,
    pub base_url: String,
    pub api_key: String,
    /// TAO_AUTO_COMPACT_WINDOW（Phase 1 只记录不启用自动压缩）
    pub compact_window: Option<u64>,
    /// ENG-3：启动时按会话文件载入历史（自研席位「接着聊」带会话号重拉时由拉起器传）
    pub load_history: bool,
    /// 是否 stdout 是 TTY（决定交互提示）
    pub interactive: bool,
    /// 本席位名（T-RUST-7：消息总线收件箱目录名＋发件人身份）
    pub seat: Option<String>,
    /// 消息总线根目录（默认 /app/runtime/tao-bus，父目录存在才启用）
    pub bus_dir: Option<PathBuf>,
    /// 定时任务持久化文件（默认按席位分表，无席位用 /app/data/tao-cron.json，父目录存在才启用）
    pub cron_file: Option<PathBuf>,
    /// 知识库根目录（默认 /share/llmwiki，存在才启用）
    pub wiki_dir: Option<PathBuf>,
    /// T-RUST-9：本席座位 id（<组>:<座位>，如 cap1:cap1）；有则按绑定表自动装配
    pub tao_seat: Option<String>,
    /// 座位绑定文件（默认 /app/data/tao-seats.json，父目录存在才默认启用）
    pub seats_file: Option<PathBuf>,
    /// 派单登记簿（默认 /app/data/tao-dispatch.json；忙闲判定与 dispatch 子命令同源）
    pub dispatch_file: Option<PathBuf>,
}

fn env_any_with<F: Fn(&str) -> Option<String>>(names: &[&str], lookup: &F) -> Option<String> {
    for n in names {
        if let Some(v) = lookup(n) {
            let t = v.trim().to_string();
            if !t.is_empty() {
                return Some(t);
            }
        }
    }
    None
}

fn env_any(names: &[&str]) -> Option<String> {
    env_any_with(names, &|n| std::env::var(n).ok())
}

/// 解析命令行参数与环境变量。缺模型密钥时返回 Err（人话提示文案）。
pub fn parse(args: &[String]) -> Result<Config, String> {
    parse_with_env(args, |n| std::env::var(n).ok())
}

/// parse 的可注入环境版（UX20-2a：单测在隔离环境验证 Tao 名优先与旧名回退；
/// 生产路径 parse 直接读进程环境，行为一致）。
pub fn parse_with_env<F: Fn(&str) -> Option<String>>(args: &[String], env: F) -> Result<Config, String> {
    let mut model: Option<String> = None;
    let mut effort = Effort::Max;
    let mut permission_mode = String::from("default");
    let mut skills_dir: Option<PathBuf> = None;
    let mut mcp_config: Option<PathBuf> = None;
    let mut compact_window: Option<u64> = None;
    let mut load_history = false;
    let mut session_file: Option<PathBuf> = None;
    let mut prompt: Option<String> = None;
    let mut seat: Option<String> = None;
    let mut bus_dir: Option<PathBuf> = None;
    let mut cron_file: Option<PathBuf> = None;
    let mut wiki_dir: Option<PathBuf> = None;
    let mut tao_seat: Option<String> = None;
    let mut seats_file: Option<PathBuf> = None;
    let mut dispatch_file: Option<PathBuf> = None;

    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        let mut need_val = |name: &str| -> Result<String, String> {
            i += 1;
            if i >= args.len() {
                return Err(format!("{} 缺参数值", name));
            }
            Ok(args[i].clone())
        };
        match a.as_str() {
            "--effort" => {
                let v = need_val("--effort")?;
                effort = Effort::parse(&v).ok_or_else(|| format!("--effort 非法值: {}", v))?;
            }
            "--permission-mode" => {
                permission_mode = need_val("--permission-mode")?;
            }
            "--model" => {
                model = Some(need_val("--model")?);
            }
            "--skills-dir" => {
                let v = need_val("--skills-dir")?;
                skills_dir = Some(PathBuf::from(v));
            }
            "--mcp-config" => {
                let v = need_val("--mcp-config")?;
                mcp_config = Some(PathBuf::from(v));
            }
            "--compact-window" => {
                let v = need_val("--compact-window")?;
                compact_window = Some(v.parse::<u64>().map_err(|_| format!("--compact-window 非法值: {}", v))?);
            }
            "--session-file" => {
                let v = need_val("--session-file")?;
                session_file = Some(PathBuf::from(v));
            }
            "--load-history" => {
                load_history = true;
            }
            "--seat" => {
                let v = need_val("--seat")?;
                seat = Some(v);
            }
            "--bus-dir" => {
                let v = need_val("--bus-dir")?;
                bus_dir = Some(PathBuf::from(v));
            }
            "--cron-file" => {
                let v = need_val("--cron-file")?;
                cron_file = Some(PathBuf::from(v));
            }
            "--wiki-dir" => {
                let v = need_val("--wiki-dir")?;
                wiki_dir = Some(PathBuf::from(v));
            }
            "--tao-seat" => {
                let v = need_val("--tao-seat")?;
                tao_seat = Some(v);
            }
            "--seats-file" => {
                let v = need_val("--seats-file")?;
                seats_file = Some(PathBuf::from(v));
            }
            "--dispatch-file" => {
                let v = need_val("--dispatch-file")?;
                dispatch_file = Some(PathBuf::from(v));
            }

            "-p" | "--prompt" => {
                let v = need_val("--prompt")?;
                prompt = Some(v);
            }
            "--help" | "-h" => {
                return Err(USAGE.to_string());
            }
            other => {
                return Err(format!("未知参数: {}", other));
            }
        }
        i += 1;
    }

    // UX20-2a（规格 2）：配置名 Tao 原生优先——TAO_* 有值就用 Tao 值（同两者都有时
    // Tao 胜）；旧 ANTHROPIC_* 与 CLAUDE_CODE_AUTO_COMPACT_WINDOW 仅作内部兼容回退。
    // 显式 CLI 参数（--model／--compact-window）仍是最高优先（上方 or_else 顺序）。
    // API 协议字段与兼容接口 URL（anthropic-version、/api/anthropic）不是品牌文案，不替换。
    let base_url = env_any_with(&["TAO_BASE_URL", "ANTHROPIC_BASE_URL"], &env)
        .unwrap_or_else(|| "https://open.bigmodel.cn/api/anthropic".to_string());
    let api_key = env_any_with(&["TAO_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"], &env)
        .ok_or("尚未配置模型服务，请在工作台设置中配置后再启动")?;
    let model = model
        .or_else(|| env_any_with(&["TAO_MODEL", "ANTHROPIC_MODEL"], &env))
        .unwrap_or_else(|| "glm-5.3-flash[1m]".to_string());
    let compact_window =
        compact_window
            .or_else(|| env_any_with(&["TAO_AUTO_COMPACT_WINDOW", "CLAUDE_CODE_AUTO_COMPACT_WINDOW"], &env)
                .and_then(|v| v.parse::<u64>().ok()));
    // MCP 配置：显式指定 > cwd 默认文件（存在才用）
    let mcp_config = mcp_config.or_else(|| {
        let p = PathBuf::from("mcp-config.json");
        if p.is_file() {
            Some(p)
        } else {
            None
        }
    });

    let session_file = session_file.unwrap_or_else(|| {
        PathBuf::from(format!("tao-agent-session-{}.jsonl", crate::util::tag_now()))
    });

    // T-RUST-9 默认：登记簿/座位表在 /app/data 下才默认启用（宿主/测试用显式旗标）
    if dispatch_file.is_none() {
        let d = std::path::Path::new(crate::dispatch::DEFAULT_DISPATCH_FILE);
        if d.parent().map(|p| p.is_dir()).unwrap_or(false) {
            dispatch_file = Some(d.to_path_buf());
        }
    }
    if seats_file.is_none() {
        let d = std::path::Path::new(crate::seats::DEFAULT_SEATS_FILE);
        if d.parent().map(|p| p.is_dir()).unwrap_or(false) {
            seats_file = Some(d.to_path_buf());
        }
    }
    if tao_seat.is_none() {
        if let Some(v) = env("TAO_SEAT") {
            let t = v.trim().to_string();
            if !t.is_empty() {
                tao_seat = Some(t);
            }
        }
    }

    let interactive = prompt.is_none() && atty_stdout();

    Ok(Config {
        model,
        effort,
        permission_mode,
        skills_dir,
        mcp_config,
        session_file,
        prompt,
        base_url,
        api_key,
        compact_window,
        load_history,
        interactive,
        seat,
        bus_dir,
        cron_file,
        wiki_dir,
        tao_seat,
        seats_file,
        dispatch_file,
    })
}

fn atty_stdout() -> bool {
    // 不引依赖：直接查 /proc/self/fd/1 链接目标是否为 tty 设备
    std::fs::read_link("/proc/self/fd/1")
        .map(|p| p.to_string_lossy().starts_with("/dev/pts/") || p.to_string_lossy() == "/dev/tty")
        .unwrap_or(false)
}

const USAGE: &str = "tao-agent — 自研极简 agent 引擎 (Phase 1)

用法: tao-agent [选项]
  --effort <low|medium|high|max>   思考深度档位（默认 max）
  --permission-mode <模式>          权限模式记录（默认 default）
  --model <模型名>                  模型（默认 TAO_MODEL 或 glm-5.3-flash[1m]）
  --skills-dir <目录>               Skill 扫描目录（*/SKILL.md）
  --mcp-config <文件>               MCP 配置（缺省读 cwd 的 mcp-config.json，无则不启用）
  --compact-window <tokens>         自动压缩窗口（缺省读 TAO_AUTO_COMPACT_WINDOW）
  --session-file <文件>             JSONL 会话日志路径
  --load-history                   启动时按会话文件载入历史（自研席位「接着聊」带会话号重拉时由拉起器传）
  -p, --prompt <文本>               一次性提问（非交互）
  --seat <席位名>                   本席身份（消息总线收件箱＋发件身份；
                                    DEV-TAO-3 起传唯一座位号 <组>:<座位>，
                                    如 cap1:footman1；同目录多席按座位号分收件箱）
  --bus-dir <目录>                  席位消息总线根目录（默认 /app/runtime/tao-bus）
  --cron-file <文件>                定时任务持久化文件（默认按席位分表，无席位用 /app/data/tao-cron.json）
  --wiki-dir <目录>                 本地知识库根目录（默认 /share/llmwiki）
  --tao-seat <座位id>               本席座位（<组>:<座位>，如 cap1:cap1）；
                                    有则按绑定表自动装配两类技能（职能＋人格）
  --seats-file <文件>               座位绑定表（默认 /app/data/tao-seats.json）
  --dispatch-file <文件>            派单登记簿（默认 /app/data/tao-dispatch.json）
子命令（不依赖 API key）:
  tao-agent msg send <席位> <内容>  向其他席位投递消息（herdr 通道优先，
                                    投递即唤醒；herdr 不可用回退本地文件队列）
  tao-agent msg list [席位]         查看收件箱（不消费）
  tao-agent dispatch register/list/validate/requeue/close
                                    派单登记簿（默认 /app/data/tao-dispatch.json）
环境变量: TAO_BASE_URL / TAO_API_KEY / TAO_MODEL / TAO_AUTO_COMPACT_WINDOW
          （显式旗标最高；TAO_* 优先，旧引擎环境变量名仅作内部兼容回退）
交互命令: /clear 清场开新会话（旧文件留档、按当前绑定重装技能）, /skills 查看装配技能,
          /handover 手动换手, /crons 定时任务, /save 存断点, /load 载断点, /exit 退出";

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_basic() {
        let args: Vec<String> = vec![
            "--effort", "high",
            "--permission-mode", "bypassPermissions",
            "--model", "glm-5.3-flash[1m]",
            "--skills-dir", "/tmp/skills",
            "--mcp-config", "/tmp/mcp.json",
            "--compact-window", "100000",
            "--session-file", "/tmp/s.jsonl",
            "-p", "你好",
        ].iter().map(|s| s.to_string()).collect();
        let c = parse(&args).unwrap();
        assert_eq!(c.effort, Effort::High);
        assert_eq!(c.permission_mode, "bypassPermissions");
        assert_eq!(c.model, "glm-5.3-flash[1m]");
        assert_eq!(c.skills_dir, Some(PathBuf::from("/tmp/skills")));
        assert_eq!(c.mcp_config, Some(PathBuf::from("/tmp/mcp.json")));
        assert_eq!(c.compact_window, Some(100_000));
        assert_eq!(c.session_file, PathBuf::from("/tmp/s.jsonl"));
        assert_eq!(c.prompt.as_deref(), Some("你好"));
        assert!(!c.interactive);
    }

    #[test]
    fn test_parse_defaults() {
        let args: Vec<String> = vec![];
        let c = parse(&args).unwrap();
        assert_eq!(c.effort, Effort::Max);
        assert_eq!(c.permission_mode, "default");
        assert!(c.prompt.is_none());
        // cwd 无 mcp-config.json 时默认不启用（有则启用）
        assert_eq!(c.mcp_config, None);
        // compact_window 随宿主环境（测试进程可能带 CLAUDE_CODE_AUTO_COMPACT_WINDOW），不硬断言
        assert!(c.session_file.to_string_lossy().starts_with("tao-agent-session-"));
        assert!(c.session_file.to_string_lossy().ends_with(".jsonl"));
    }

    #[test]
    fn test_parse_errors() {
        // 未知参数
        let args = vec!["--bogus".to_string()];
        assert!(parse(&args).is_err());
        // 缺值
        let args = vec!["--effort".to_string()];
        assert!(parse(&args).is_err());
        // 非法 effort
        let args = vec!["--effort".to_string(), "ultra".to_string()];
        assert!(parse(&args).is_err());
    }

    #[test]
    fn test_parse_load_history_flag_known() {
        // ENG-3：--load-history 是布尔旗标、不带值。原版引擎不认它（当未知参数回 Err）——这一条在原版上应红
        let args: Vec<String> = vec!["--load-history".to_string()];
        assert!(parse(&args).is_ok(), "不认 --load-history 会回 Err");
    }

    #[test]
    fn test_parse_load_history_flag_sets_it() {
        // 不带旗标是 false；带了是 true
        assert!(!parse(&[]).unwrap().load_history);
        let args: Vec<String> = vec![
            "--load-history".to_string(),
            "--session-file".to_string(),
            "/tmp/s.jsonl".to_string(),
        ];
        assert!(parse(&args).unwrap().load_history);
    }

    #[test]
    fn test_effort_parse() {
        assert_eq!(Effort::parse("max"), Some(Effort::Max));
        assert_eq!(Effort::parse("nope"), None);
    }

    // ================================================== UX20-2a：Tao 原生配置名

    #[test]
    fn test_env_tao_names_win_over_legacy() {
        // 同两者都有时 Tao 值胜（UX20-2a 规格 2）
        let env = |k: &str| -> Option<String> {
            match k {
                "TAO_BASE_URL" => Some("http://tao-base".to_string()),
                "ANTHROPIC_BASE_URL" => Some("http://legacy-base".to_string()),
                "TAO_API_KEY" => Some("tao-key".to_string()),
                "ANTHROPIC_AUTH_TOKEN" => Some("legacy-key".to_string()),
                "TAO_MODEL" => Some("tao-model".to_string()),
                "ANTHROPIC_MODEL" => Some("legacy-model".to_string()),
                "TAO_AUTO_COMPACT_WINDOW" => Some("111".to_string()),
                "CLAUDE_CODE_AUTO_COMPACT_WINDOW" => Some("222".to_string()),
                _ => None,
            }
        };
        let c = parse_with_env(&[], env).unwrap();
        assert_eq!(c.base_url, "http://tao-base");
        assert_eq!(c.api_key, "tao-key");
        assert_eq!(c.model, "tao-model");
        assert_eq!(c.compact_window, Some(111));
    }

    #[test]
    fn test_env_legacy_fallback_when_no_tao() {
        // 旧名仅内部兼容回退：没配 TAO_* 时照旧能起
        let env = |k: &str| -> Option<String> {
            match k {
                "ANTHROPIC_AUTH_TOKEN" => Some("legacy-key".to_string()),
                "ANTHROPIC_MODEL" => Some("legacy-model".to_string()),
                "CLAUDE_CODE_AUTO_COMPACT_WINDOW" => Some("12345".to_string()),
                _ => None,
            }
        };
        let c = parse_with_env(&[], env).unwrap();
        assert_eq!(c.api_key, "legacy-key");
        assert_eq!(c.model, "legacy-model");
        assert_eq!(c.compact_window, Some(12345));
    }

    #[test]
    fn test_env_empty_tao_value_falls_back_to_legacy() {
        // TAO_* 置空串＝未配置，落回旧名（「Tao 值胜」指有值而言）
        let env = |k: &str| -> Option<String> {
            match k {
                "TAO_API_KEY" => Some("   ".to_string()),
                "ANTHROPIC_API_KEY" => Some("legacy-key".to_string()),
                _ => None,
            }
        };
        let c = parse_with_env(&[], env).unwrap();
        assert_eq!(c.api_key, "legacy-key");
    }

    #[test]
    fn test_env_missing_key_human_message_no_legacy_names() {
        // 缺模型密钥：人话提示，不再把旧环境变量名扔给人，也不吞失败（Err 上抛）
        let env = |_: &str| -> Option<String> { None };
        let msg = parse_with_env(&[], env).unwrap_err();
        assert!(msg.contains("尚未配置模型服务"), "实际报错: {msg}");
        assert!(msg.contains("工作台设置"), "实际报错: {msg}");
        assert!(!msg.contains("ANTHROPIC"), "人话报错不该再扔旧环境变量名: {msg}");
    }

    #[test]
    fn test_cli_flag_beats_env() {
        // 显式 CLI 参数仍最高优先
        let env = |k: &str| -> Option<String> {
            match k {
                "TAO_MODEL" => Some("tao-model".to_string()),
                "TAO_API_KEY" => Some("k".to_string()),
                _ => None,
            }
        };
        let args = ["--model".to_string(), "cli-model".to_string(),
                    "--compact-window".to_string(), "777".to_string()];
        let c = parse_with_env(&args, env).unwrap();
        assert_eq!(c.model, "cli-model");
        assert_eq!(c.compact_window, Some(777));
    }

    #[test]
    fn test_help_lists_tao_env_names() {
        // --help 列正式 Tao 名（UX20-2a 规格 2）
        assert!(USAGE.contains("TAO_BASE_URL"));
        assert!(USAGE.contains("TAO_API_KEY"));
        assert!(USAGE.contains("TAO_MODEL"));
        assert!(USAGE.contains("TAO_AUTO_COMPACT_WINDOW"));
        // API 协议字段不是品牌文案，不机械替换
        assert!(USAGE.contains("msg send"));
    }
}
