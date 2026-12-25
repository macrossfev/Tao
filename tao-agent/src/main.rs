//! tao-agent — tao 自研极简 agent 引擎。
//!
//! Phase 1：流式对话＋5 大工具＋Skill＋JSONL 日志。
//! Phase 2：MCP 客户端＋定时调度器＋自动压缩＋提问卡暂停回传。
//! Phase 3（T-RUST-7）：席位间消息总线（msg send/list＋后台收件）＋
//! 定时任务落盘持久化＋本地知识库三工具（WikiSearch/Read/RawPut）。
//! Phase 4（T-RUST-8）：msg 发送端 herdr 通道优先（投递即唤醒）＋
//! 派单登记簿（dispatch register/list/validate/requeue/close）＋
//! 断点存取（/save、/load 斜杠命令，配 cron 落盘跨重启续传）。
//! Phase 5（T-RUST-9）：座位绑定表（/app/data/tao-seats.json，座位永不变、
//! 绑定可改）＋两类技能自动装配（职能跟座位、人格跟人，/skills 只读查看）＋
//! 派单清场（/clear 新开会话文件留档旧件；tao-msg 默认先清场再投递、忙时
//! 入待办队列、交回执清场后接；footman 一律不带上一单上下文）＋上下文换手
//! （450k 准备 / 500k 优先 / 550k 仅提醒，存档→新会话→加载断点，不走压缩）。
//! 零版权风险：全部代码为本仓原创（Rust 标准库＋serde/ureq/glob 三个通用开源依赖）。

mod api;
mod cli;
mod compact;
mod continuity;
mod cron;
mod dispatch;
mod elog;
mod handover;
mod history;
mod input;
mod jobs;
mod jsonlog;
mod mcp;
mod msg;
mod runtime;
mod save;
mod seats;
mod session;
mod skill;
mod tao_md;
mod team;
mod tools;
mod util;
mod wiki;

use api::ApiClient;
use cli::Config;
use cron::Scheduler;
use jsonlog::JsonlLog;
use mcp::McpManager;
use msg::BusInbox;
use session::{ExecEnv, Session};
use skill::SkillLoader;
use std::io::Write;
use wiki::Wiki;

/// 停下功能（DEV-TAO-4）：SIGINT=中断当前这一轮（流式读被 EINTR 打断、
/// 正在跑的子进程同组一起收信号），进程不退出，回到可接下一句的状态。
extern "C" fn on_sigint(_sig: i32) {
    elog::set_interrupted();
}

fn install_sigint() {
    unsafe {
        let mut act: libc::sigaction = std::mem::zeroed();
        act.sa_sigaction = on_sigint as *const () as usize;
        // 不带 SA_RESTART：阻塞中的 read 收 EINTR 当场返回，正在流式读的
        // 模型回合立刻断掉；子进程同进程组一起被 SIGINT 杀掉。
        act.sa_flags = 0;
        libc::sigemptyset(&mut act.sa_mask);
        libc::sigaction(libc::SIGINT, &act, std::ptr::null_mut());
    }
}

fn take_interrupted() -> bool {
    elog::take_interrupted()
}

/// 一轮开始：心跳标记文件（后端「正在生成」判据）＋引擎日志；
/// 开场先清掉上一轮/空闲连点残留的中断标志，不让它秒杀本轮。
fn turn_begin(cfg: &Config) {
    elog::clear_interrupted();
    elog::turn_start();
    elog::turn_begin_marker(cfg.seat.as_deref());
}

/// 一轮正常/出错收尾。
fn turn_settle(cfg: &Config, outcome: &str, steps: usize, started: std::time::Instant) {
    elog::turn_end(outcome, steps, started.elapsed().as_millis());
    elog::turn_end_marker(cfg.seat.as_deref());
}

/// 一轮出错收尾：分清「被中断」与「真出错」。回 true＝被 SIGINT 中断。
fn turn_err_interrupted(
    cfg: &Config,
    log: &JsonlLog,
    started: std::time::Instant,
    err: &str,
) -> bool {
    if take_interrupted() || err.contains("SIGINT") {
        elog::interrupted();
        log.log_event(
            "interrupted",
            "本轮被停下（Ctrl+C／网页「停下」）；以上已产出内容保留",
        );
        turn_settle(cfg, "interrupted", 0, started);
        true
    } else {
        turn_settle(cfg, "error", 0, started);
        false
    }
}

fn main() {
    let mut args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("--job-worker") {
        if jobs::worker(&args[1..]).is_err() {
            std::process::exit(1);
        }
        return;
    }
    // msg 子命令（tao-agent msg … / tao-msg msg …）：不依赖 API key，独立入口
    if args.first().map(|s| s.as_str()) == Some("msg") {
        let code = msg::cli_main(&args[1..]);
        std::process::exit(code);
    }
    // dispatch 子命令（T-RUST-8 派单登记簿）：不依赖 API key，独立入口
    if args.first().map(|s| s.as_str()) == Some("dispatch") {
        let code = dispatch::cli_main(&args[1..]);
        std::process::exit(code);
    }
    // seats 子命令（T-RUST-9 座位编制与绑定）：不依赖 API key，独立入口
    if args.first().map(|s| s.as_str()) == Some("seats") {
        let code = seats::cli_main(&args[1..]);
        std::process::exit(code);
    }
    // 容器内软链 /usr/local/bin/tao-msg -> tao-agent：argv[0] 是 tao-msg 时，
    // 允许省略 msg 前缀直接 `tao-msg send …` / `tao-msg list …`
    let argv0 = std::env::args().next().unwrap_or_default();
    if std::path::Path::new(&argv0)
        .file_name()
        .map(|f| f == "tao-msg")
        .unwrap_or(false)
        && args.first().map(|s| s.as_str()) != Some("msg")
    {
        args.insert(0, "msg".to_string());
        let code = msg::cli_main(&args[1..]);
        std::process::exit(code);
    }
    let mut cfg = match cli::parse(&args) {
        Ok(c) => c,
        Err(msg) => {
            eprintln!("{}", msg);
            std::process::exit(2);
        }
    };
    if let Err(e) = run(&mut cfg) {
        eprintln!("[tao-agent] {}", e);
        std::process::exit(1);
    }
}

fn resolve_scheduler(cfg: &Config) -> Scheduler {
    let seat = cfg.seat.as_deref().or(cfg.tao_seat.as_deref());
    if let Some(path) = &cfg.cron_file {
        return Scheduler::with_persist(path, seat);
    }
    let base = std::path::Path::new(cron::DEFAULT_CRON_FILE);
    if !base.parent().is_some_and(|p| p.is_dir()) {
        return Scheduler::new();
    }
    if seat.is_some() && base.is_file() {
        eprintln!("[tao-agent] 旧共享定时表未分配席位，不自动导入：{}", base.display());
    }
    Scheduler::with_persist(&cron::default_path(base, seat), seat)
}

/// ENG-3：启动载入的结果落到会话内存与会话文件上。装进来了就打一行、往会话文件记一条
/// `history_loaded` 事件（页面与量尺按它核对）；没装进来的只往屏幕说一句，照旧空会话。
fn apply_history(session: &mut Session, log: &JsonlLog, loaded: history::StartLoad) {
    match loaded {
        history::StartLoad::Loaded { max_bytes, history: h } => {
            let brief = history::loaded_brief(max_bytes, &h);
            println!("[tao-agent] 已按会话文件载入历史：{}", brief);
            log.log_event("history_loaded", &brief);
            session.messages = h.messages;
        }
        history::StartLoad::NotRequested => {}
        history::StartLoad::NothingToLoad => {
            eprintln!("[tao-agent] --load-history：会话文件里没有可载入的对话，照旧空会话")
        }
        history::StartLoad::Failed(e) => {
            eprintln!("[tao-agent] 载入历史失败（照旧空会话继续）: {}", e)
        }
    }
}

fn run(cfg: &mut Config) -> Result<(), String> {
    // DEV-TAO-4：SIGINT=中断本轮不退进程；引擎日志按座位分文件（/app/logs 不在即静默）
    install_sigint();
    if let Some(seat) = &cfg.seat {
        std::env::set_var("TAO_AGENT_SEAT", seat);
        // Child CLI calls must use the same instance even after a Bash `cd`.
        for (var, explicit, default) in [
            ("TAO_AGENT_WIKI_DIR", cfg.wiki_dir.as_deref(), wiki::DEFAULT_WIKI_DIR),
            ("TAO_AGENT_DISPATCH_FILE", cfg.dispatch_file.as_deref(), dispatch::DEFAULT_DISPATCH_FILE),
            ("TAO_AGENT_SEATS_FILE", cfg.seats_file.as_deref(), seats::DEFAULT_SEATS_FILE),
        ] {
            let path = explicit.unwrap_or_else(|| std::path::Path::new(default));
            std::env::set_var(var, std::path::absolute(path).map_err(|e| e.to_string())?);
        }
    }
    elog::init(cfg.seat.as_deref());
    // T-RUST-9：座位装配（--tao-seat 有 → 按绑定表合并两类技能；无 → 沿用 --skills-dir）
    let asm = runtime::assemble_seat(cfg);

    // MCP：显式或默认配置存在才启用；单个 server 失败不炸整体
    let mut mcp_mgr: Option<McpManager> = None;
    let mut mcp_tool_count = 0usize;
    if let Some(path) = &cfg.mcp_config {
        match McpManager::load(path) {
            Ok((mgr, errors)) => {
                mcp_tool_count = mgr.tool_defs().len();
                for e in &errors {
                    eprintln!("[tao-agent] MCP 警告: {}", e);
                }
                eprintln!(
                    "[tao-agent] MCP 已启用：{} 个 server、{} 个工具",
                    mgr.servers.len(),
                    mcp_tool_count
                );
                mcp_mgr = Some(mgr);
            }
            Err(e) => eprintln!("[tao-agent] MCP 启用失败（继续无 MCP 运行）: {}", e),
        }
    }

    let scheduler = resolve_scheduler(cfg);
    let wiki = Wiki::resolve(cfg.wiki_dir.as_deref());
    if let Some(w) = &wiki {
        eprintln!(
            "[tao-agent] 知识库已启用：{}（WikiSearch/WikiRead/WikiRawPut）",
            w.root.display()
        );
    }
    let inbox = BusInbox::maybe_start(cfg.bus_dir.as_deref(), cfg.seat.as_deref());

    // UX20-1：启动时读当前工作目录本层的 Tao.md（缺失维持现状，读取失败带诊断）
    let tao_md = tao_md::prompt_section_for(None);
    let system = runtime::build_system_prompt(
        cfg,
        &asm.skills,
        mcp_tool_count,
        wiki.as_ref(),
        inbox.as_ref(),
        asm.identity.as_deref(),
        asm.persona.as_deref(),
        tao_md.as_deref(),
    );
    let mut skills = asm.skills;
    let mut tools_defs = tools::builtin_tools(!skills.entries.is_empty());
    tools_defs.extend(tools::wiki_tools());
    let client = ApiClient::new(&cfg.base_url, &cfg.api_key);
    let mut log = JsonlLog::new(&cfg.session_file)
        .map_err(|e| format!("会话日志创建失败 {}: {}", cfg.session_file.display(), e))?;
    if cfg.prompt.is_none() && std::env::var_os("TAO_SESSION_TRACK").as_deref() == Some(cfg.session_file.as_os_str()) {
        let seat = cfg.tao_seat.as_deref().ok_or("缺唯一座位号")?;
        log.cursor = Some(continuity::Cursor::claim(
            &cfg.session_file, seat, std::env::var("TAO_SESSION_EXPECT").ok().as_deref(),
        ).map_err(|e| format!("席位会话登记失败: {e}"))?);
    }
    let compact_cfg = cfg.compact_window.map(compact::CompactConfig::new);
    let mut session = Session::new(system);

    // ENG-3（接着聊真做成）：带 --load-history（自研席位「接着聊」带会话号重拉）时按会话文件载入历史，
    // 引擎从接着上次的地方往下聊；没带旗标不读文件，载不进来照旧空会话，不让席位起不来。
    apply_history(
        &mut session,
        &log,
        history::load_for_start(
            cfg.load_history,
            std::env::var(history::MAX_BYTES_ENV).ok().as_deref(),
            cfg.compact_window,
            &cfg.session_file,
        ),
    );

    let result = match cfg.prompt.take() {
        Some(p) => run_oneshot(cfg, &client, &mut session, &tools_defs, &skills, &scheduler, wiki.as_ref(), inbox.as_ref(), mcp_mgr.as_mut(), compact_cfg, &log, &p),
        None => run_interactive(cfg, &client, &mut session, &mut tools_defs, &mut skills, &scheduler, wiki.as_ref(), inbox, mcp_mgr.as_mut(), compact_cfg, &mut log, mcp_tool_count),
    };
    if let Some(m) = mcp_mgr.as_mut() {
        m.shutdown_all();
    }
    result
}

/// 提问卡的标准输入源：渲染问题到 stdout，阻塞读一行答案。
fn stdin_ask(render: &str) -> String {
    print!("{}", render);
    let _ = std::io::stdout().flush();
    let mut line = String::new();
    let _ = std::io::stdin().read_line(&mut line);
    line.trim().to_string()
}


/// 一行输入进「先到的行」队列：只留去掉首尾空白后非空的（空行不算一句话）。
fn park_line(parked: &mut std::collections::VecDeque<String>, line: String) {
    let text = line.trim();
    if !text.is_empty() {
        parked.push_back(text.to_string());
    }
}

/// 提问卡的答案来源（交互进程专用，引擎班 ENG-2）：答案从常驻 stdin 读线程的通道取，
/// 不自己再碰键盘输入——原先等答案走 `stdin_ask`，与读线程各读一处标准输入、抢同一把
/// 互斥锁，答案全被读线程收走（Tao 自研席位一提问就卡住：答不上，「停下」也收不掉）。
/// 提问之前就排着的行（席位在忙时用户先打的话）不当答案，搬进 `parked`，这一轮结束后
/// 当作用户的下一句。**空串＝没作答。**
struct AskSource<'a> {
    rx: &'a std::sync::mpsc::Receiver<Option<String>>,
    parked: &'a mut std::collections::VecDeque<String>,
    /// 中断标志：正式运行接引擎全局那一个；单测接自己的，不碰全局
    interrupted: &'a std::sync::atomic::AtomicBool,
    /// 记一条「提问没等到答案」：正式运行接引擎日志；单测接自己的
    on_unanswered: &'a dyn Fn(&str),
}

impl<'a> AskSource<'a> {
    fn new(
        rx: &'a std::sync::mpsc::Receiver<Option<String>>,
        parked: &'a mut std::collections::VecDeque<String>,
    ) -> AskSource<'a> {
        AskSource {
            rx,
            parked,
            interrupted: &elog::INTERRUPTED,
            on_unanswered: &elog::ask_unanswered,
        }
    }

    /// 通道里已排队的行全部搬进 `parked`。读到 EOF（标准输入关了）就停手、回 true——
    /// EOF 这个信号本结构不存，读到了由调用方当场收尾。
    fn drain(&mut self) -> bool {
        while let Ok(line) = self.rx.try_recv() {
            match line {
                Some(line) => park_line(self.parked, line),
                None => return true,
            }
        }
        false
    }

    /// 记一条「没作答」（原因 interrupted＝这一轮被停下；stdin_closed＝标准输入关了）、回空串。
    fn unanswered(&self, reason: &str) -> String {
        (self.on_unanswered)(reason);
        String::new()
    }

    /// 标准输入关了：置中断标志（这一轮照「已停下」收尾，模型不接着编）、记原因、回空串。
    fn stdin_closed(&mut self) -> String {
        self.interrupted.store(true, std::sync::atomic::Ordering::SeqCst);
        self.unanswered("stdin_closed")
    }

    /// 空档判定（两轮之间）：通道里有现成的行就搬进 `parked`——有就先办输入，不叫空档；
    /// `parked` 空且通道空才叫空档。行一条不丢（原先 `try_recv().is_err()` 会把排队的行取走丢掉）。
    fn is_idle(&mut self) -> bool {
        self.drain();
        self.parked.is_empty()
    }

    /// 把问题打到屏幕，等一行答案。
    fn wait(&mut self, render: &str) -> String {
        print!("{}", render);
        let _ = std::io::stdout().flush();
        self.recv_answer()
    }

    /// 等答案的主体：先排空提问之前就排队的行（读到 EOF 就按「标准输入关了」收尾）；
    /// 再每 200 毫秒醒一次——拿到非空的行就回它（空行接着等）；控制行不当答案（ASK-1，
    /// 放回队首、这一轮照「已停下」收尾）；每超时一次只看不取地看一眼
    /// 中断标志（`run_turn` 靠取走它收尾），置了就记 interrupted、回空串；通道断（标准输入
    /// 关了）就置中断标志、记 stdin_closed、回空串——模型拿不到答案不该接着编。
    fn recv_answer(&mut self) -> String {
        if self.drain() {
            return self.stdin_closed();
        }
        loop {
            match self.rx.recv_timeout(std::time::Duration::from_millis(200)) {
                Ok(Some(line)) => {
                    // ASK-1：控制行不当答案——放回「先到的行」队首、置中断标志（这一轮照「已停下」
                    // 收尾，模型拿不到答案不该接着编）、记一条没作答（原因 command）；这一轮收尾后
                    // 主循环从队首取到它照办（/clear 真清场、/exit 真退）。原先不论内容都当答案：
                    // 页面清场发的 /clear、后端重启席位发的 /exit 都会被记成这张提问卡的答案。
                    let is_control = {
                        let t = line.trim();
                        is_control_line(t) || crate::msg::parse_wrap(t).is_some()
                    };
                    if is_control {
                        self.parked.push_front(line.trim().to_string());
                        self.interrupted.store(true, std::sync::atomic::Ordering::SeqCst);
                        return self.unanswered("command");
                    }
                    let answer = line.trim();
                    if !answer.is_empty() {
                        return answer.to_string();
                    }
                }
                Ok(None) | Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                    return self.stdin_closed();
                }
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                    if self.interrupted.load(std::sync::atomic::Ordering::SeqCst) {
                        return self.unanswered("interrupted");
                    }
                }
            }
        }
    }
}

/// 主循环在两轮之间认得的命令行（`run_interactive` 里那串分支的整行口径；入参是去过首尾
/// 空白的整行）。ASK-1：提问卡等答案时取到这类行不当答案（见 `AskSource::recv_answer`）——
/// 主循环那张表改了，这里要跟着改（`test_is_control_line_matches_main_loop_table` 钉着名单）。
fn is_control_line(line: &str) -> bool {
    matches!(line, "/exit" | "/quit" | "/clear" | "/skills" | "/handover" | "/crons" | "/jobs")
        || line.starts_with("/jobs ")
        || line == "/save"
        || line.starts_with("/save ")
        || line == "/load"
        || line.starts_with("/load ")
}

/// 注入轮的提问答案来源：与主循环共用同一条读线程通道、同一个「先到的行」队列。
fn ask_from<'a>(
    rx: &'a std::sync::mpsc::Receiver<Option<String>>,
    parked: &'a mut std::collections::VecDeque<String>,
) -> impl FnMut(&str) -> String + 'a {
    let mut src = AskSource::new(rx, parked);
    move |q: &str| src.wait(q)
}

#[allow(clippy::too_many_arguments)]
fn run_oneshot(
    cfg: &Config,
    client: &ApiClient,
    session: &mut Session,
    tools_defs: &[tools::ToolDef],
    skills: &SkillLoader,
    scheduler: &Scheduler,
    wiki: Option<&Wiki>,
    inbox: Option<&BusInbox>,
    mcp: Option<&mut McpManager>,
    compact_cfg: Option<compact::CompactConfig>,
    log: &JsonlLog,
    prompt: &str,
) -> Result<(), String> {
    session.push_user_text(prompt);
    log.log_user(&serde_json::json!([{ "type": "text", "text": prompt }]));

    let mut stdout = std::io::stdout();
    {
        let mut env = ExecEnv {
            client,
            model: &cfg.model,
            tools: tools_defs,
            skills: Some(skills),
            scheduler: Some(scheduler),
            mcp,
            wiki,
            compact: compact_cfg,
            log,
            on_text: &mut |t: &str| {
                print!("{}", t);
                let _ = stdout.flush();
            },
            on_tool: &mut |name: &str, brief: &str| {
                eprintln!("[tao-agent] ⚙ {}: {}", name, brief);
            },
            ask_input: &mut |q: &str| stdin_ask(q),
        };
        let started = std::time::Instant::now();
        turn_begin(cfg);
        let summary = match session.run_turn(&mut env) {
            Ok(s) => {
                turn_settle(cfg, "ok", s.steps, started);
                s
            }
            Err(e) => {
                if turn_err_interrupted(cfg, log, started, &e) {
                    eprintln!("⛔ 本轮已停下");
                    return Ok(());
                }
                turn_settle(cfg, "error", 0, started);
                return Err(e);
            }
        };
        println!();
        log.log_result(
            &format!("一次性问答完成，{} 步", summary.steps),
            summary.steps,
            None,
        );
    }
    // 一次性模式只提示，不替交互席认领或核销持久化任务。
    for ev in scheduler.due_preview(cron::now_ms()) {
        let msg = cron::event_as_message(&ev);
        eprintln!("[tao-agent] ⏰ {}", msg);
        log.write(serde_json::json!({
            "type": "cron",
            "timestamp": util::iso8601_now(),
            "message": {"text": msg},
        }));
    }
    // 一次性模式：总线消息同样只收不发（打印＋留痕，等下一次会话处理）
    if let Some(inbox) = inbox {
        for m in inbox.poll() {
            let wrapped = msg::wrap_message(&m);
            eprintln!("[tao-agent] ✉ {}", wrapped);
            log.write(serde_json::json!({
                "type": "bus_message",
                "timestamp": util::iso8601_now(),
                "message": {"from": m.from, "text": m.text},
            }));
        }
    }
    Ok(())
}

/// 注入一轮对话（定时事件／总线消息共用）：推送用户文本→跑一轮→打印回复。
#[allow(clippy::too_many_arguments)]
fn run_injected_turn(
    cfg: &Config,
    client: &ApiClient,
    session: &mut Session,
    tools_defs: &[tools::ToolDef],
    skills: &SkillLoader,
    scheduler: &Scheduler,
    wiki: Option<&Wiki>,
    mcp: Option<&mut McpManager>,
    compact_cfg: Option<compact::CompactConfig>,
    log: &JsonlLog,
    text: &str,
    ask_input: &mut dyn FnMut(&str) -> String,
) -> bool {
    log.log_user(&serde_json::json!([{ "type": "text", "text": text }]));
    session.push_user_text(text);
    let mut env = ExecEnv {
        client,
        model: &cfg.model,
        tools: tools_defs,
        skills: Some(skills),
        scheduler: Some(scheduler),
        mcp,
        wiki,
        compact: compact_cfg,
        log,
        on_text: &mut |_t: &str| {
            // 注入轮：文本收尾后统一打印
        },
        on_tool: &mut |name: &str, brief: &str| {
            println!("⚙ {}: {}", name, brief);
        },
        ask_input,
    };
    let started = std::time::Instant::now();
    turn_begin(cfg);
    match session.run_turn(&mut env) {
        Ok(summary) => {
            println!("{}", summary.text);
            println!();
            log.log_result(&format!("注入轮完成，{} 步", summary.steps), summary.steps, None);
            turn_settle(cfg, "ok", summary.steps, started);
            true
        }
        Err(e) => {
            if turn_err_interrupted(cfg, log, started, &e) {
                println!("⛔ 本轮已停下（以上已产出内容保留，可继续说下一句）");
            } else {
                eprintln!("[tao-agent] 出错: {}", e);
            }
            false
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn run_interactive(
    cfg: &mut Config,
    client: &ApiClient,
    session: &mut Session,
    tools_defs: &mut Vec<tools::ToolDef>,
    skills: &mut SkillLoader,
    scheduler: &Scheduler,
    wiki: Option<&Wiki>,
    inbox: Option<BusInbox>,
    mut mcp: Option<&mut McpManager>,
    compact_cfg: Option<compact::CompactConfig>,
    log: &mut JsonlLog,
    mcp_tools: usize,
) -> Result<(), String> {
    println!(
        "tao-agent 就绪（模型 {}，effort {}{}）。/clear 清场开新会话（旧文件留档），/skills 看装配技能，/handover 手动换手，/crons 定时任务，/jobs [编号] 后台任务，/save 存断点，/load 载断点，/exit 退出。",
        cfg.model,
        cfg.effort.as_str(),
        cfg.tao_seat
            .as_deref()
            .map(|s| format!("，座位 {}（按绑定表装配）", s))
            .unwrap_or_default()
    );
    // 换手线（T-RUST-9）：座位绑定表里有覆盖就用覆盖，没有用默认；启动时读一次
    let handover_cfg: seats::HandoverCfg = {
        let doc = cfg
            .seats_file
            .clone()
            .or_else(seats::default_path)
            .and_then(|p| seats::load(&p).ok());
        seats::handover_cfg_for(doc.as_ref(), cfg.tao_seat.as_deref())
    };
    let mut handover_locked = false; // 加载失败停下报人后锁自动换手
    let mut reminded_over = false;   // 550k 只提醒一句
    let mut last_attempt_ms = 0u64;  // 存档失败后 60 秒冷却，不每 200ms 硬试
    // 已载入待用的断点（/load 或换手后不立即跑轮，拼进下一条用户消息一起给模型）
    let mut pending_bp = if cfg.load_history && cfg.session_file.is_file() {
        continuity::pending(&cfg.session_file).map_err(|e| format!("恢复断点失败: {e}"))?
    } else { None };
    // stdin 读移到独立线程：主循环才能在等输入的同时被定时器／总线消息唤醒
    let (line_tx, line_rx) = std::sync::mpsc::channel::<Option<String>>();
    std::thread::spawn(move || {
        // 行先按到达间隔并成块再进通道（UPL-2）：一段多行的话算一句，隔得远的行各算各的（input.rs）。
        // 被信号打断（停下功能 DEV-TAO-4 的 SIGINT）不是 EOF：input::StdinRaw 自己接着等。
        input::pump(
            &mut input::StdinRaw,
            input::MERGE_GAP,
            &std::time::Instant::now,
            |item| line_tx.send(item).is_ok(),
        );
    });
    // 两轮之间先到的输入行（席位在忙时用户先打的话、提问之前就排队的行）：一条不丢，
    // 轮到 ③ 优先当作用户的下一句处理（引擎班 ENG-2）
    let mut parked: std::collections::VecDeque<String> = std::collections::VecDeque::new();
    let mut need_prompt = true;
    let mut team_feed = team::Feed::default();
    loop {
        let mut injected_this_tick = false;

        // ① 总线消息注入：mode=new 的单先清场再接（footman 一律不带上一单上下文）
        if let Some(inbox) = &inbox {
            let mail = inbox.poll();
            if mail.is_empty() && AskSource::new(&line_rx, &mut parked).is_idle() {
                if let (Some(path), Some(seat)) = (&cfg.dispatch_file, &cfg.seat) {
                    match team_feed.next(path, seat) {
                        Ok(Some((fresh, text))) => {
                            if fresh && (!session.messages.is_empty() || pending_bp.is_some()) {
                                let mut ctx = runtime::RotationCtx { skills, mcp_tools, wiki, inbox: Some(inbox), save_dir: save::resolve_save_dir(), tao_md_dir: None };
                                match runtime::perform_rotation(cfg, session, log, &mut ctx, "协作新单") {
                                    Ok(_) => {
                                        pending_bp = None;
                                        *tools_defs = rebuild_tool_defs(&ctx.skills, wiki);
                                    }
                                    Err(e) => return Err(format!("协作换手失败，未执行新单：{e}")),
                                }
                            }
                            let text = attach_breakpoint(&mut pending_bp, text);
                            println!("📋 {}", text.chars().take(200).collect::<String>());
                            need_prompt = true;
                            injected_this_tick = true;
                            run_injected_turn(cfg, client, session, tools_defs, skills, scheduler, wiki, mcp.as_deref_mut(), compact_cfg, log, &text, &mut ask_from(&line_rx, &mut parked));
                        }
                        Err(e) => eprintln!("[tao-agent] 工单读取失败：{e}"),
                        Ok(None) => {}
                    }
                }
            }
            for m in mail {
                elog::msg_in(&m.from, m.text.chars().count());
                let presented = msg::present_incoming(&m);
                let text = prepare_fresh_order(cfg, session, log, skills, tools_defs, wiki, Some(inbox), mcp_tools, &mut pending_bp, presented)?;
                let wrapped = attach_breakpoint(&mut pending_bp, text);
                let brief: String = wrapped.chars().take(200).collect();
                println!("✉ {}", brief);
                need_prompt = true;
                injected_this_tick = true;
                run_injected_turn(cfg, client, session, tools_defs, skills, scheduler, wiki, mcp.as_deref_mut(), compact_cfg, log, &wrapped, &mut ask_from(&line_rx, &mut parked));
            }
        }

        // ②.5 待办队列接单（T-RUST-9）：目标席位交完回执（登记簿无 start/timeout
        // 指向本席）且空闲时，取出最老一条待办——先清场再接
        if !injected_this_tick {
            if let Some(seat) = cfg.seat.clone() {
                let bus_root = cfg
                    .bus_dir
                    .clone()
                    .unwrap_or_else(|| std::path::PathBuf::from(msg::DEFAULT_BUS_DIR));
                let dispatch_path = cfg
                    .dispatch_file
                    .clone()
                    .unwrap_or_else(|| std::path::PathBuf::from(dispatch::DEFAULT_DISPATCH_FILE));
                let has_pending = msg::list_pending(&bus_root, &seat)
                    .map(|v| !v.is_empty())
                    .unwrap_or(false);
                if has_pending && !dispatch::has_open_dispatch_for(&dispatch_path, &seat) {
                    if let Some(m) = msg::pop_pending(&bus_root, &seat) {
                        elog::msg_in(&m.from, m.text.chars().count());
                        let presented = msg::present_incoming(&m);
                        let text = prepare_fresh_order(cfg, session, log, skills, tools_defs, wiki, inbox.as_ref(), mcp_tools, &mut pending_bp, presented)?;
                        let wrapped = attach_breakpoint(&mut pending_bp, text);
                        println!("📥 待办接单（先清场）：{}", wrapped.chars().take(160).collect::<String>());
                        need_prompt = true;
                        injected_this_tick = true;
                        run_injected_turn(cfg, client, session, tools_defs, skills, scheduler, wiki, mcp.as_deref_mut(), compact_cfg, log, &wrapped, &mut ask_from(&line_rx, &mut parked));
                    }
                }
            }
        }

        // ②.6 上下文换手（T-RUST-9）：安全空档＝当前 tick 没有注入、两轮之间
        if !injected_this_tick && !handover_locked {
            let idle = AskSource::new(&line_rx, &mut parked).is_idle(); // 通道里有行就搬进 parked；parked 空且通道空才叫空档（有就先办输入，行不丢）
            let zone = handover::zone_of(session.last_input_tokens, &handover_cfg);
            let over = zone == handover::Zone::Over;
            let due = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis() as u64;
            if zone != handover::Zone::Normal && !session.messages.is_empty() && idle {
                if handover_cfg.enabled && due.saturating_sub(last_attempt_ms) >= 60_000 {
                    last_attempt_ms = due;
                    let mut ctx = runtime::RotationCtx {
                        skills,
                        mcp_tools,
                        wiki,
                        inbox: inbox.as_ref(),
                        save_dir: save::resolve_save_dir(),
                        tao_md_dir: None,
                    };
                    match handover::attempt(cfg, client, session, log, &mut ctx, None) {
                        Ok(out) => {
                            pending_bp = Some(out.pending_bp);
                            println!(
                                "🔄 换手完成：上下文 {} tokens，存档 {}，新会话 {}（断点已载入，下一条消息续上）",
                                out.tokens_before,
                                out.archive.display(),
                                out.new_session.display()
                            );
                        }
                        Err(handover::HandoverError::Archive(e)) => {
                            // 存档失败不换：原地等下一个空档重试（60 秒冷却）
                            eprintln!("[tao-agent] 换手存档失败（不换，等下个空档重试）：{}", e);
                        }
                        Err(handover::HandoverError::Load(e)) => {
                            // 新会话加载失败停下报人：锁自动换手，绝不带空上下文继续
                            handover_locked = true;
                            eprintln!(
                                "[tao-agent] 换手校验/加载失败，停下报人（自动换手已锁定；存档文件在原处，人工 /load 可续）：{}",
                                e
                            );
                        }
                    }
                } else if over && !reminded_over {
                    // 550k 以上仍未换（座位线 disabled 或换手失败）：只提醒一句，不打断
                    reminded_over = true;
                    eprintln!(
                        "[tao-agent] 提醒：上下文已超 {} tokens 仍未换手（线 {}）——只提醒不打断",
                        handover_cfg.remind_tokens,
                        if handover_cfg.enabled { "自动换手未成" } else { "本座位线 disabled" }
                    );
                }
            }
        }

        // 每轮至多一项，先让输入、派单和换手得到处理机会；不预取后续任务。
        if !injected_this_tick && !handover_locked && AskSource::new(&line_rx, &mut parked).is_idle() {
            match scheduler.claim(cron::now_ms()) {
                Ok(Some(ev)) => {
                    let msg = attach_breakpoint(&mut pending_bp, cron::event_as_message(&ev));
                    println!("⏰ 定时任务 {}", ev.job_id);
                    log.log_event("cron", &format!("认领定时任务 {}", ev.job_id));
                    need_prompt = true;
                    let ok = run_injected_turn(cfg, client, session, tools_defs, skills, scheduler,
                        wiki, mcp.as_deref_mut(), compact_cfg, log, &msg, &mut ask_from(&line_rx, &mut parked));
                    if let Err(e) = scheduler.settle(ev.job_id, ok, cron::now_ms()) {
                        eprintln!("[tao-agent] {e}");
                    } else if !ok {
                        eprintln!("[tao-agent] 定时任务 {} 未正常结束，请核对 /crons，勿直接重做", ev.job_id);
                    }
                }
                Err(e) => eprintln!("[tao-agent] {e}"),
                Ok(None) => {}
            }
        }

        // ③ 等用户输入（线程通道，200ms 一醒，醒来先查①②）
        if cfg.interactive && need_prompt {
            print!("› ");
            let _ = std::io::stdout().flush();
            need_prompt = false;
        }
        let line = match parked.pop_front() {
            Some(l) => l, // 两轮之间先到的行：优先当作用户的下一句
            None => match line_rx.recv_timeout(std::time::Duration::from_millis(200)) {
                Ok(Some(l)) => l,
                Ok(None) => break, // EOF（管道结束）
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => continue,
                Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
            },
        };
        let mut input = line.trim().to_string();
        if input.is_empty() {
            continue;
        }
        // /save、/load（T-RUST-8 断点存取）：前缀匹配，可带参数
        if input == "/save" || input.starts_with("/save ") {
            let name = input
                .strip_prefix("/save")
                .map(|r| r.trim())
                .filter(|s| !s.is_empty());
            save::handle_save(cfg, client, session, log, name);
            need_prompt = true;
            continue;
        }
        if input == "/load" || input.starts_with("/load ") {
            let arg = input
                .strip_prefix("/load")
                .map(|r| r.trim())
                .filter(|s| !s.is_empty());
            if let Some(wrapped) = save::handle_load(log, arg) {
                log.durable(serde_json::json!({
                    "type": "breakpoint_pending", "pending_bp": wrapped,
                    "timestamp": util::iso8601_now(),
                })).map_err(|e| format!("断点挂载未落盘：{e}"))?;
                pending_bp = Some(wrapped);
            }
            need_prompt = true;
            continue;
        }
        match input.as_str() {
            "/exit" | "/quit" => break,
            "/clear" => {
                // T-RUST-9：清场＝新开一个会话文件（旧文件原样留档）＋按当前绑定重装
                let mut ctx = runtime::RotationCtx {
                    skills,
                    mcp_tools,
                    wiki,
                    inbox: inbox.as_ref(),
                    save_dir: save::resolve_save_dir(),
                    tao_md_dir: None,
                };
                match runtime::perform_rotation(cfg, session, log, &mut ctx, "user /clear") {
                    Ok(new_file) => {
                        pending_bp = None;
                        let n = ctx.skills.entries.len();
                        println!(
                            "(已清场：新会话文件 {}，按当前绑定重装 {} 项技能)",
                            new_file.display(),
                            n
                        );
                        *tools_defs = rebuild_tool_defs(&ctx.skills, wiki);
                    }
                    Err(e) => eprintln!("[tao-agent] 清场失败：{}", e),
                }
                need_prompt = true;
                continue;
            }
            "/skills" => {
                // 只读查看当前装配了哪些技能（职能＋人格两类）
                println!("{}", skills.list_prompt());
                need_prompt = true;
                continue;
            }
            "/handover" => {
                if handover_locked {
                    println!("（换手已锁定——上次加载失败停下报人；人工 /load 断点文件可续）");
                } else {
                    let mut ctx = runtime::RotationCtx {
                        skills,
                        mcp_tools,
                        wiki,
                        inbox: inbox.as_ref(),
                        save_dir: save::resolve_save_dir(),
                        tao_md_dir: None,
                    };
                    match handover::attempt(cfg, client, session, log, &mut ctx, None) {
                        Ok(out) => {
                            pending_bp = Some(out.pending_bp);
                            println!(
                                "🔄 换手完成：存档 {}，新会话 {}（断点已载入）",
                                out.archive.display(),
                                out.new_session.display()
                            );
                        }
                        Err(handover::HandoverError::Archive(e)) => {
                            println!("换手存档失败（不换）：{}", e);
                        }
                        Err(handover::HandoverError::Load(e)) => {
                            handover_locked = true;
                            println!("换手加载失败，停下报人：{}", e);
                        }
                    }
                }
                need_prompt = true;
                continue;
            }
            cmd if cmd == "/jobs" || cmd.starts_with("/jobs ") => {
                match jobs::query(log, cmd[5..].trim()) {
                    Ok(text) => println!("{text}"),
                    Err(e) => eprintln!("[tao-agent] 后台任务查询失败：{e}"),
                }
                need_prompt = true;
                continue;
            }
            "/crons" => {
                match crate::cron::cron_list(&serde_json::Value::Null, scheduler) {
                    Ok(text) => println!("{text}"),
                    Err(e) => eprintln!("[tao-agent] {e}"),
                }
                continue;
            }
            _ => {}
        }
        if msg::parse_wrap(&input).is_some() {
            input = prepare_fresh_order(cfg, session, log, skills, tools_defs, wiki, inbox.as_ref(), mcp_tools, &mut pending_bp, input)?;
        }
        // 已 /load 的断点拼进下一条用户消息，一起交模型（上下文恢复即接续）
        let input = attach_breakpoint(&mut pending_bp, input);
        session.push_user_text(&input);
        log.log_user(&serde_json::json!([{ "type": "text", "text": input }]));

        // 提问答案与主循环共用同一条读线程通道、同一个「先到的行」队列（引擎班 ENG-2）
        let mut ask_src = AskSource::new(&line_rx, &mut parked);
        let mut env = ExecEnv {
            client,
            model: &cfg.model,
            tools: tools_defs,
            skills: Some(skills),
            scheduler: Some(scheduler),
            mcp: mcp.as_deref_mut(),
            wiki,
            compact: compact_cfg,
            log,
            on_text: &mut |_t: &str| {}, // 文本统一在结束后打印，避免与工具状态交错
            on_tool: &mut |name: &str, brief: &str| {
                println!("⚙ {}: {}", name, brief);
            },
            ask_input: &mut |q: &str| ask_src.wait(q),
        };
        let started = std::time::Instant::now();
        turn_begin(cfg);
        match session.run_turn(&mut env) {
            Ok(summary) => {
                println!("{}", summary.text);
                println!();
                log.log_result(&format!("一轮完成，{} 步", summary.steps), summary.steps, None);
                turn_settle(cfg, "ok", summary.steps, started);
            }
            Err(e) => {
                if turn_err_interrupted(cfg, log, started, &e) {
                    println!("⛔ 本轮已停下（以上已产出内容保留，可继续说下一句）");
                    println!();
                } else {
                    eprintln!("[tao-agent] 出错: {}", e);
                }
            }
        }
    }
    Ok(())
}

/// 新单统一入口（总线/待办两条通道共用）：mode=new 且会话非空 → 先清场再接；
/// 保留发件人与原始正文。
#[allow(clippy::too_many_arguments)]
fn prepare_fresh_order(
    cfg: &mut Config,
    session: &mut Session,
    log: &mut JsonlLog,
    skills: &mut SkillLoader,
    tools_defs: &mut Vec<tools::ToolDef>,
    wiki: Option<&Wiki>,
    inbox: Option<&BusInbox>,
    mcp_tools: usize,
    pending_bp: &mut Option<String>,
    presented: String,
) -> Result<String, String> {
    let Some((_, mode, _)) = msg::parse_wrap(&presented) else { return Ok(presented); };
    if mode == "new" && (!session.messages.is_empty() || pending_bp.is_some()) {
        let mut ctx = runtime::RotationCtx {
            skills,
            mcp_tools,
            wiki,
            inbox,
            save_dir: save::resolve_save_dir(),
            tao_md_dir: None,
        };
        match runtime::perform_rotation(cfg, session, log, &mut ctx, "新单先清场") {
            Ok(new_file) => {
                *pending_bp = None;
                println!("(新单先清场：新会话文件 {})", new_file.display());
                *tools_defs = rebuild_tool_defs(&ctx.skills, wiki);
            }
            Err(e) => return Err(format!("新单清场失败，未执行：{e}")),
        }
    }
    if mode == "new" {
        // 收方接单自动标记登记簿（忙闲判定的依据；无登记簿/无单可标都静默）
        if let Some(seat) = cfg.seat.clone() {
            let dp = cfg
                .dispatch_file
                .clone()
                .unwrap_or_else(|| std::path::PathBuf::from(dispatch::DEFAULT_DISPATCH_FILE));
            crate::dispatch::mark_first_open_accepted(&dp, &seat);
        }
    }
    Ok(presented)
}

fn attach_breakpoint(pending: &mut Option<String>, text: String) -> String {
    match pending.take() {
        Some(bp) => format!("{bp}\n\n---\n\n{text}"),
        None => text,
    }
}

fn rebuild_tool_defs(skills: &SkillLoader, _wiki: Option<&Wiki>) -> Vec<tools::ToolDef> {
    let mut defs = tools::builtin_tools(!skills.entries.is_empty());
    defs.extend(tools::wiki_tools());
    defs
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::mpsc;
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};

    // ── ENG-3：启动时按会话文件载入历史（自研席位「接着聊」） ──
    #[test]
    fn test_apply_history_loads_into_session_and_logs_event() {
        use serde_json::{json, Value};
        let dir = std::env::temp_dir().join(format!("tao-test-hist-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("s.jsonl");
        let write_dialog = || {
            let lines = [
                json!({ "type": "clear", "timestamp": "t", "prev_file": "a", "new_file": "b" }),
                json!({ "type": "user", "timestamp": "t", "message": { "role": "user", "content": [{ "type": "text", "text": "上一轮的问" }] } }),
                json!({ "type": "assistant", "timestamp": "t", "message": { "role": "assistant", "content": [{ "type": "text", "text": "上一轮的答" }] } }),
                json!({ "type": "result", "timestamp": "t", "message": { "summary": "done" } }),
            ];
            let mut text = String::new();
            for v in &lines {
                text.push_str(&v.to_string());
                text.push('\n');
            }
            std::fs::write(&path, &text).unwrap();
        };
        write_dialog();
        // ① 带旗标：对话装进会话内存；会话文件旧内容还在，后面多一条 history_loaded 事件
        let log = JsonlLog::new(&path).unwrap();
        let mut session = Session::new("系统提示词".to_string());
        apply_history(&mut session, &log, history::load_for_start(true, Some("2048"), None, &path));
        assert_eq!(session.messages.len(), 2, "一问一答复原进会话内存");
        assert_eq!(session.messages[0]["role"], "user");
        assert_eq!(session.messages[0]["content"][0]["text"], "上一轮的问");
        assert_eq!(session.messages[1]["role"], "assistant");
        assert_eq!(session.messages[1]["content"][0]["text"], "上一轮的答");
        let after = std::fs::read_to_string(&path).unwrap();
        let lines: Vec<&str> = after.lines().collect();
        assert_eq!(lines.len(), 5, "旧 4 行还在，后面多一条事件");
        assert!(lines[1].contains("上一轮的问") && lines[2].contains("上一轮的答"), "旧内容一个字不动");
        let ev: Value = serde_json::from_str(lines[4]).unwrap();
        assert_eq!(ev["type"], "history_loaded");
        assert_eq!(ev["message"]["summary"], "装进 2 条｜文件里共 2 条｜预算 2048 字节｜没带 0 条｜末尾半截剔掉 0 条");
        // ② 没带旗标：会话内存不动、会话文件不动
        let mut fresh = Session::new("系统提示词".to_string());
        apply_history(&mut fresh, &log, history::load_for_start(false, None, None, &path));
        assert!(fresh.messages.is_empty(), "没带旗标不装");
        assert_eq!(std::fs::read_to_string(&path).unwrap(), after, "没带旗标不往会话文件写");
        std::fs::remove_dir_all(&dir).ok();
    }

    // ── 引擎班 ENG-2：提问答案来源 AskSource（答案从常驻读线程的通道取） ──
    /// 一次「等答案」的测试台：等答案的结果走 done 通道回。中断标志、原因小本各一份自己的
    /// （不碰引擎全局那一个，别的单测不受连累）。
    struct AskRig {
        flag: Arc<AtomicBool>,
        reasons: Arc<Mutex<Vec<String>>>,
        done: mpsc::Receiver<(String, VecDeque<String>)>,
    }

    /// 起一个线程跑 recv_answer（它会阻塞等答案）。`pre` 在起线程之前先往通道里放东西
    /// （提问之前就排队的行／EOF）；发送端回给测试线程（要它什么时候到就什么时候写）。
    fn start_recv(
        parked: VecDeque<String>,
        pre: impl FnOnce(&mpsc::Sender<Option<String>>),
    ) -> (AskRig, mpsc::Sender<Option<String>>) {
        let (tx, rx) = mpsc::channel();
        pre(&tx);
        let flag = Arc::new(AtomicBool::new(false));
        let reasons = Arc::new(Mutex::new(Vec::<String>::new()));
        let (done_tx, done) = mpsc::channel();
        let (flag2, reasons2) = (Arc::clone(&flag), Arc::clone(&reasons));
        std::thread::spawn(move || {
            let mut parked = parked;
            let record = |reason: &str| reasons2.lock().unwrap().push(reason.to_string());
            let mut src = AskSource {
                rx: &rx,
                parked: &mut parked,
                interrupted: flag2.as_ref(),
                on_unanswered: &record,
            };
            let answer = src.recv_answer();
            let _ = done_tx.send((answer, parked));
        });
        (AskRig { flag, reasons, done }, tx)
    }

    impl AskRig {
        /// 最多等 5 秒——等不到判失败，不让单测挂死。回 (答案, 先到的行)。
        fn finish(&self) -> (String, VecDeque<String>) {
            match self.done.recv_timeout(Duration::from_secs(5)) {
                Ok(v) => v,
                Err(e) => panic!("recv_answer 5 秒没回（{:?}）", e),
            }
        }

        fn reasons(&self) -> Vec<String> {
            self.reasons.lock().unwrap().clone()
        }
    }

    /// 让等答案的线程先排空、进入 200 毫秒一醒的等待。
    fn settle() {
        std::thread::sleep(Duration::from_millis(400));
    }

    #[test]
    fn test_ask_source_returns_nonempty_line_from_channel() {
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        tx.send(Some("   \n".to_string())).unwrap(); // 空行：不算答案，接着等
        settle();
        tx.send(Some("  面条 \n".to_string())).unwrap();
        let (answer, parked) = rig.finish();
        assert_eq!(answer, "面条", "回的应是去掉首尾空白的非空行");
        assert!(parked.is_empty(), "提问之后到的行不当「先到的行」：{:?}", parked);
        assert!(rig.reasons().is_empty(), "答上了不记「没作答」");
        assert!(!rig.flag.load(Ordering::SeqCst), "答上了不置中断标志");
    }

    #[test]
    fn test_ask_source_parks_lines_queued_before_question() {
        let (rig, tx) = start_recv(VecDeque::new(), |tx| {
            tx.send(Some("/save\n".to_string())).unwrap(); // 席位在忙时用户先打的话
            tx.send(Some("  \n".to_string())).unwrap(); // 空行不留
        });
        settle();
        tx.send(Some("面条\n".to_string())).unwrap(); // 提问显示之后才答的
        let (answer, parked) = rig.finish();
        assert_eq!(answer, "面条", "提问之前排队的行不当答案");
        assert_eq!(
            parked.into_iter().collect::<Vec<_>>(),
            vec!["/save".to_string()],
            "先打的行原样留给下一轮"
        );
        assert!(rig.reasons().is_empty());
    }

    #[test]
    fn test_ask_source_interrupted_returns_empty_within_tick() {
        let (rig, _tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        rig.flag.store(true, Ordering::SeqCst); // 页面「停下」：信号处理器置的就是这个标志
        let t0 = Instant::now();
        let (answer, parked) = rig.finish();
        assert!(answer.is_empty(), "空串＝没作答");
        assert!(
            t0.elapsed() < Duration::from_secs(1),
            "置了标志应在一拍（200 毫秒）左右回，实耗 {:?}",
            t0.elapsed()
        );
        assert_eq!(rig.reasons(), vec!["interrupted".to_string()]);
        assert!(parked.is_empty());
    }

    #[test]
    fn test_ask_source_stdin_closed_returns_empty_and_sets_interrupted() {
        // ① 提问之后标准输入关了：读线程放手（发送端没了）
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        drop(tx);
        let (answer, parked) = rig.finish();
        assert!(answer.is_empty(), "空串＝没作答");
        assert!(rig.flag.load(Ordering::SeqCst), "标准输入关了要置中断标志：这一轮照「已停下」收尾");
        assert_eq!(rig.reasons(), vec!["stdin_closed".to_string()]);
        assert!(parked.is_empty());
        // ② 提问之后关的：读线程先报 EOF 再放手
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        tx.send(None).unwrap();
        let (answer, _parked) = rig.finish();
        assert!(answer.is_empty(), "空串＝没作答");
        assert!(rig.flag.load(Ordering::SeqCst));
        assert_eq!(rig.reasons(), vec!["stdin_closed".to_string()]);
        // ③ 提问之前就关了（EOF 排在通道里）：当场收尾，不等
        let (rig, _tx) = start_recv(VecDeque::new(), |tx| tx.send(None).unwrap());
        let (answer, _parked) = rig.finish();
        assert!(answer.is_empty(), "提问之前就读到 EOF：当场按「标准输入关了」收");
        assert!(rig.flag.load(Ordering::SeqCst));
        assert_eq!(rig.reasons(), vec!["stdin_closed".to_string()]);
    }

    // ── ASK-1：等答案时来的控制行不当答案——放回队首、这一轮照「已停下」收尾 ──
    #[test]
    fn test_ask_source_control_line_is_parked_not_answered() {
        // ① 页面清场发的 /clear 不再被记成答案
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        tx.send(Some("/clear\n".to_string())).unwrap();
        let (answer, parked) = rig.finish();
        assert!(answer.is_empty(), "控制行不当答案：空串＝没作答");
        assert_eq!(
            parked.into_iter().collect::<Vec<_>>(),
            vec!["/clear".to_string()],
            "原行（去过首尾空白）放回队首，这一轮收尾后主循环照办"
        );
        assert!(rig.flag.load(Ordering::SeqCst), "要置中断标志：这一轮照「已停下」收尾");
        assert_eq!(rig.reasons(), vec!["command".to_string()]);
        // ② 后端重启席位发的 /exit 同样（前后带空白也算）
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        tx.send(Some("  /exit  \n".to_string())).unwrap();
        let (answer, parked) = rig.finish();
        assert!(answer.is_empty(), "控制行不当答案：空串＝没作答");
        assert_eq!(parked.into_iter().collect::<Vec<_>>(), vec!["/exit".to_string()]);
        assert!(rig.flag.load(Ordering::SeqCst));
        assert_eq!(rig.reasons(), vec!["command".to_string()]);
        // ③ 放回的行排在队首：提问之前就排着的话仍在它后面
        let (rig, tx) = start_recv(VecDeque::new(), |tx| {
            tx.send(Some("先打的一句\n".to_string())).unwrap();
        });
        settle();
        tx.send(Some("/crons\n".to_string())).unwrap();
        let (answer, parked) = rig.finish();
        assert!(answer.is_empty());
        assert_eq!(
            parked.into_iter().collect::<Vec<_>>(),
            vec!["/crons".to_string(), "先打的一句".to_string()],
            "控制行排队首、先到的行排在后面，一条不丢"
        );
    }

    #[test]
    fn test_ask_source_wrapped_order_is_parked_not_answered() {
        // 打字通道的新单包装（收尾标记到了、整张单齐）在等答案时到：不当答案，放回队首
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        tx.send(Some(
            "<tao:message from=\"veda\" mode=\"new\">新单</tao:message>\n".to_string(),
        ))
        .unwrap();
        let (answer, parked) = rig.finish();
        assert!(answer.is_empty(), "完整的打字通道包装单不当答案");
        assert_eq!(
            parked.into_iter().collect::<Vec<_>>(),
            vec!["<tao:message from=\"veda\" mode=\"new\">新单</tao:message>".to_string()]
        );
        assert!(rig.flag.load(Ordering::SeqCst));
        assert_eq!(rig.reasons(), vec!["command".to_string()]);
    }

    #[test]
    fn test_ask_source_unknown_slash_text_is_still_answer() {
        // 答一个路径（主循环不认识的 /… 行）照旧当答案——只有那张表上的命令才算控制行
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        tx.send(Some("/etc/hosts\n".to_string())).unwrap();
        let (answer, parked) = rig.finish();
        assert_eq!(answer, "/etc/hosts", "主循环不认识的 /… 行照旧当答案");
        assert!(parked.is_empty());
        assert!(rig.reasons().is_empty(), "答上了不记「没作答」");
        assert!(!rig.flag.load(Ordering::SeqCst), "答上了不置中断标志");
        // 半截的包装单（收尾标记没到）不算控制行
        let (rig, tx) = start_recv(VecDeque::new(), |_| {});
        settle();
        tx.send(Some("<tao:message from=\"veda\" mode=\"new\">半截\n".to_string())).unwrap();
        let (answer, parked) = rig.finish();
        assert_eq!(answer, "<tao:message from=\"veda\" mode=\"new\">半截");
        assert!(parked.is_empty());
        assert!(!rig.flag.load(Ordering::SeqCst));
    }

    #[test]
    fn test_is_control_line_matches_main_loop_table() {
        for l in [
            "/exit", "/quit", "/clear", "/skills", "/handover", "/crons",
            "/save", "/save 名字", "/load", "/load 断点一",
        ] {
            assert!(is_control_line(l), "应是控制行：{}", l);
        }
        for l in [
            "/etc/hosts", "/ask 记号测试", "/save名", "/loading", "/clearx",
            "米饭", "1, 3", "", " /clear",
        ] {
            assert!(!is_control_line(l), "不该是控制行：{:?}", l);
        }
    }

    #[test]
    fn test_ask_source_is_idle_keeps_queued_lines() {
        let (tx, rx) = mpsc::channel::<Option<String>>();
        tx.send(Some("  \n".to_string())).unwrap(); // 空行不算一句话
        tx.send(Some(" 第二句 \n".to_string())).unwrap(); // 席位在忙时用户先打的话
        let flag = AtomicBool::new(false);
        let reasons = Mutex::new(Vec::<String>::new());
        let record = |reason: &str| reasons.lock().unwrap().push(reason.to_string());
        let mut parked = VecDeque::new();
        {
            let mut src = AskSource {
                rx: &rx,
                parked: &mut parked,
                interrupted: &flag,
                on_unanswered: &record,
            };
            assert!(!src.is_idle(), "通道里有现成的行：不叫空档（有就先办输入）");
            assert!(!src.is_idle(), "parked 里还有行：仍不叫空档");
        }
        assert_eq!(
            parked.pop_front().as_deref(),
            Some("第二句"),
            "行没丢、空行不留"
        );
        assert!(parked.is_empty());
        // 通道空、parked 空才叫空档（发送端还在＝标准输入没关）
        let mut src = AskSource {
            rx: &rx,
            parked: &mut parked,
            interrupted: &flag,
            on_unanswered: &record,
        };
        assert!(src.is_idle());
        assert!(reasons.lock().unwrap().is_empty(), "空档判定不记「没作答」");
        assert!(!flag.load(Ordering::SeqCst), "空档判定不碰中断标志");
    }
}
