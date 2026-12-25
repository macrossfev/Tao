//! 派单登记簿（T-RUST-8）：`/app/data/tao-dispatch.json`。
//!
//! captain 派单登记（`register`，状态 start）→ footman 完工登记（`close`，
//! 状态 receipt）→ `validate` 超时扫描提醒（start 超上限的标 timeout 并打印
//! 提醒行，供 cron／队长例行扫）→ 超时单 `requeue` 重置计时重派，或 close 销号。
//! 登记簿与待通知状态同一次原子写入；写者在独立锁文件上串行读改写。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::{Path, PathBuf};

/// 默认登记簿文件（容器内；宿主/测试用 --dispatch-file 指定）。
pub const DEFAULT_DISPATCH_FILE: &str = "/app/data/tao-dispatch.json";

/// 默认回执上限（分钟）。
pub const DEFAULT_TIMEOUT_MIN: u64 = 120;

pub const STATE_START: &str = "start";
pub const STATE_RECEIPT: &str = "receipt";
pub const STATE_TIMEOUT: &str = "timeout";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Entry {
    pub id: String,
    pub from: String,
    pub to: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub receipt_path: Option<String>,
    /// Legacy: start | timeout | receipt. Team: start | timeout | blocked | review |
    /// optimize (accepted or stopped, awaiting retrospective) | approved | failed | unverified.
    pub state: String,
    pub created_at_ms: u64,
    #[serde(default)]
    pub receipt_at_ms: Option<u64>,
    #[serde(default = "default_timeout")]
    pub timeout_min: u64,
    #[serde(default)]
    pub requeues: u32,
    #[serde(default)]
    pub notes: Vec<String>,
    /// 收方接单自动标记（T-RUST-9）：None＝登记了但还没投到/没被接单；
    /// 忙闲判定只认已接单的——派单即登记（登记先于投递），登记本身不算忙。
    #[serde(default)]
    pub accepted_at_ms: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub team: Option<crate::team::Workflow>,
}

fn default_timeout() -> u64 {
    DEFAULT_TIMEOUT_MIN
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Registry {
    pub version: u32,
    pub dispatches: Vec<Entry>,
}

impl Registry {
    fn empty() -> Registry {
        Registry {
            version: 1,
            dispatches: Vec::new(),
        }
    }
}

pub fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

fn auto_id() -> String {
    format!(
        "{}-{}",
        crate::util::tag_now(),
        std::process::id()
    )
}

pub fn load(path: &Path) -> Result<Registry, String> {
    let text = match std::fs::read_to_string(path) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Registry::empty()),
        Err(e) => return Err(format!("读取登记簿 {}: {}", path.display(), e)),
    };
    let v: Value = serde_json::from_str(&text)
        .map_err(|e| format!("登记簿 {} 不是合法 JSON（{}）；请人工修复或删除后重登记", path.display(), e))?;
    let reg: Registry = serde_json::from_value(v)
        .map_err(|e| format!("登记簿 {} 结构不符（{}）", path.display(), e))?;
    Ok(reg)
}

// Lock the sidecar, not the inode replaced by save().
pub fn writer(path: &Path) -> Result<std::fs::File, String> {
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    let file = std::fs::OpenOptions::new().create(true).truncate(false).write(true)
        .open(path.with_extension("dispatch.lock")).map_err(|e| e.to_string())?;
    file.lock().map_err(|e| format!("登记簿加锁失败: {e}"))?;
    Ok(file)
}

pub fn save(path: &Path, reg: &Registry) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .map_err(|e| format!("建登记簿目录 {} 失败: {}", parent.display(), e))?;
        }
    }
    let body = serde_json::to_string_pretty(reg).map_err(|e| format!("序列化失败: {}", e))?;
    let tmp = path.with_extension(format!("tmp-{}", std::process::id()));
    std::fs::write(&tmp, body).map_err(|e| format!("写登记簿临时文件失败: {}", e))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("登记簿落名失败: {}", e))?;
    Ok(())
}

/// 目标席位是否忙（T-RUST-9）：登记簿里存在 to==seat、状态 start/timeout
/// 且**已接单**（accepted_at_ms 有值，还没 close 交回执）的派单。
/// 登记未投递的不算忙（派单即登记，登记先于投递）；文件不存在/坏文件按
/// 「不忙」处理——投递不该因登记簿损坏而堵死。
pub fn has_open_dispatch_for(file: &Path, seat: &str) -> bool {
    let Ok(reg) = load(file) else {
        return false;
    };
    reg.dispatches.iter().any(|e| {
        e.to == seat && (crate::team::reserved(e) || ((e.state == STATE_START || e.state == STATE_TIMEOUT)
            && e.accepted_at_ms.is_some()))
    })
}

/// 收方接新单时自动标记：把指向 seat 的最老一条 start 且未接的单打上
/// accepted 时间戳（返回是否标到）。幂等；无单可标不报错。
pub fn mark_first_open_accepted(file: &Path, seat: &str) -> bool {
    if !file.exists() { return false; }
    let Ok(_guard) = writer(file) else { return false; };
    let mut reg = match load(file) {
        Ok(r) => r,
        Err(_) => return false,
    };
    let now = now_ms();
    let mut marked = false;
    for e in reg.dispatches.iter_mut() {
        if e.team.is_none() && e.to == seat && e.state == STATE_START && e.accepted_at_ms.is_none() {
            e.accepted_at_ms = Some(now);
            e.notes.push("accepted（收方接单自动标记）".to_string());
            marked = true;
            break;
        }
    }
    if marked {
        return save(file, &reg).is_ok();
    }
    false
}

/// 超时扫描（纯函数供测试）：start 且已过上限的条目标 timeout、补 note，
/// 返回提醒行列表（一行一单）。
pub fn scan_timeouts(entries: &mut [Entry], now_ms: u64) -> Vec<String> {
    let mut lines = Vec::new();
    for e in entries.iter_mut() {
        if e.state != STATE_START {
            continue;
        }
        let limit_ms = e.timeout_min.saturating_mul(60_000);
        let elapsed = now_ms.saturating_sub(e.created_at_ms);
        if elapsed >= limit_ms {
            e.state = STATE_TIMEOUT.to_string();
            if let Some(wf) = &mut e.team { wf.alert = true; }
            e.notes.push(format!(
                "validate 超时标记（已 {} 分钟 / 上限 {} 分钟）",
                elapsed / 60_000,
                e.timeout_min
            ));
            let action = if e.team.is_some() { "先核对实际进度，禁止自动重派或销号" } else { "requeue 重派或 close 销号" };
            lines.push(format!(
                "⏰ 超时提醒：{} 派给 {} 已 {} 分钟未回执（上限 {} 分钟）——{}",
                e.id, e.to, elapsed / 60_000, e.timeout_min, action
            ));
        }
    }
    lines
}

fn elapsed_min(e: &Entry, now_ms: u64) -> u64 {
    let anchor = e.receipt_at_ms.unwrap_or(e.created_at_ms);
    now_ms.saturating_sub(anchor) / 60_000
}

fn line_of(e: &Entry, now_ms: u64) -> String {
    format!(
        "{} [{}] {}→{} 已 {}分/上限 {}分 {} {}（重派 {} 次）",
        e.id,
        e.state,
        e.from,
        e.to,
        elapsed_min(e, now_ms),
        e.timeout_min,
        e.title,
        e.receipt_path.as_deref().unwrap_or("-"),
        e.requeues
    )
}

// ---------- 子命令 ----------

pub const DISPATCH_USAGE: &str = "tao-agent dispatch — 派单登记簿（不依赖 API key）

用法:
  dispatch assign <单号> --to <本组执行席或对方队长> --title <任务与验收线> [--timeout-min N]
  dispatch direct <单号> --title <任务与验收线> --reason <例外理由> --complexity simple|complex
      亲办复杂单另须 --reviewer <非作者队长>。两种新单都须：
      --goal <目标> --tradeoff <取舍> (--page notes/…md | --query <检索词> [--gap <实际缺口>])
  dispatch submit|block <单号> --round N --note <成果或阻塞原因> --evidence <实测>
      --deviation <偏差> --suggestion <建议> [--receipt-path <路径>]
  dispatch approve|return|stop <单号> --round N --note <验收依据、补做要求或停试原因>
      退回沿用本单未变依据，否则须重给 --tradeoff 及 --page 或 --query [--gap]。
      新单可加 --issue 问题键 --method 方法键。退回不写则沿用；改变下一轮问题或方法须加 --change 实质差异。
      同一问题三败禁止同法再派；第三次打回保留 blocked，整理证据报 J，再 stop → optimize。
  dispatch optimize <单号> --round N --judgment <判断复盘> --action <行动复盘>
      --kind add|correct|supplement|simplify|retire|reuse|unverified --note <改进或结论依据>
      前五类投本库 raw 后销号，停试不算通过。原状重试不重复投稿。
  dispatch overview                                           汇总各团队未结工单
  dispatch show <单号>                                        原始记录 JSON（含 team.loop；旧单无此字段）
  运行席由引擎识别；独立调用用 --from <席>。隔离实例另传 --wiki-dir 与 --seats-file。
  以下为兼容旧式登记（close 不可代替新单验收）：
  dispatch register [单号] --from <席> --to <席> [--title 一句话]
                    [--receipt-path 路径] [--timeout-min N]   派单登记（状态 start）
  dispatch list [--state start|receipt|timeout]               列出登记
  dispatch validate                                           超时扫描提醒（标 timeout）
  dispatch requeue <单号> [--note 一句话]                      超时/卡住单重派（重置计时）
  dispatch close <单号> [--note 一句话]                        完工登记（状态 receipt）
选项:
  --dispatch-file <文件>   登记簿路径（默认 /app/data/tao-dispatch.json）";

/// 通用旗标拆分：`--名 值` 收进表，其余按序进 rest。
pub fn split_flags(args: &[String]) -> (std::collections::HashMap<String, String>, Vec<String>) {
    let mut flags = std::collections::HashMap::new();
    let mut rest = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        if a.starts_with("--") && i + 1 < args.len() {
            flags.insert(a.trim_start_matches('-').to_string(), args[i + 1].clone());
            i += 2;
        } else {
            rest.push(a.clone());
            i += 1;
        }
    }
    (flags, rest)
}

fn flag_or<'a>(flags: &'a std::collections::HashMap<String, String>, k: &str) -> Option<&'a str> {
    flags.get(k).map(|s| s.as_str())
}

/// `dispatch` 子命令入口。退出码 0=成功、2=用法错误、1=执行失败。
pub fn cli_main(args: &[String]) -> i32 {
    let (mut flags, rest) = split_flags(args);
    // Bash tools inherit the running engine's instance. A CLI outside the engine can
    // still supply all three paths explicitly (web adapter and isolated tests).
    for (key, var) in [("wiki-dir", "TAO_AGENT_WIKI_DIR"), ("seats-file", "TAO_AGENT_SEATS_FILE"),
                       ("dispatch-file", "TAO_AGENT_DISPATCH_FILE")] {
        if let Ok(path) = std::env::var(var) {
            if flags.get(key).is_some_and(|v| v != &path) {
                eprintln!("不可覆盖本实例的 --{key}");
                return 1;
            }
            flags.insert(key.to_owned(), path);
        }
    }
    let file: PathBuf = flag_or(&flags, "dispatch-file")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(DEFAULT_DISPATCH_FILE));
    let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
    let _guard = if matches!(sub, "list" | "show" | "overview") { None } else {
        match writer(&file) {
            Ok(g) => Some(g),
            Err(e) => { eprintln!("{e}"); return 1; }
        }
    };
    match sub {
        "assign" | "direct" | "submit" | "block" | "approve" | "return" | "stop" | "optimize" | "show" | "overview" => {
            match crate::team::command(&file, &flags, &rest) {
                Ok(line) => { println!("{line}"); 0 }
                Err(e) => { eprintln!("{e}"); 1 }
            }
        }
        "register" if std::env::var_os("TAO_AGENT_SEAT").is_some() => {
            eprintln!("运行席新单须用 assign 或 direct；register 只保留给外部兼容调用");
            1
        }
        "register" => cmd_register(&file, &flags, rest.get(1).map(|s| s.as_str())),
        "list" => cmd_list(&file, flag_or(&flags, "state")),
        "validate" => cmd_validate(&file),
        "requeue" => match rest.get(1) {
            Some(id) => cmd_requeue(&file, id, flag_or(&flags, "note")),
            None => {
                eprintln!("requeue 需要单号参数");
                eprintln!("{}", DISPATCH_USAGE);
                2
            }
        },
        "close" => match rest.get(1) {
            Some(id) => cmd_close(&file, id, flag_or(&flags, "note")),
            None => {
                eprintln!("close 需要单号参数");
                eprintln!("{}", DISPATCH_USAGE);
                2
            }
        },
        _ => {
            eprintln!("{}", DISPATCH_USAGE);
            2
        }
    }
}

fn cmd_register(file: &Path, flags: &std::collections::HashMap<String, String>, id: Option<&str>) -> i32 {
    let Some(from) = flag_or(flags, "from") else {
        eprintln!("register 需要 --from（派单席位）");
        return 2;
    };
    let Some(to) = flag_or(flags, "to") else {
        eprintln!("register 需要 --to（接单席位）");
        return 2;
    };
    if !crate::msg::valid_seat(from) || !crate::msg::valid_seat(to) {
        eprintln!("席位名非法（只许字母数字与 ._:-）：from={} to={}", from, to);
        return 2;
    }
    let timeout_min: u64 = match flag_or(flags, "timeout-min") {
        Some(v) => match v.parse() {
            Ok(n) if n > 0 => n,
            _ => {
                eprintln!("--timeout-min 非法值: {}（正整数分钟）", v);
                return 2;
            }
        },
        None => DEFAULT_TIMEOUT_MIN,
    };
    let mut reg = match load(file) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    let id = id.map(String::from).unwrap_or_else(auto_id);
    if reg.dispatches.iter().any(|e| e.id == id) {
        eprintln!("单号 {} 已登记（不许重复）；换一个号或先 close/requeue", id);
        return 1;
    }
    if reg.dispatches.iter().any(|e| e.to == to && crate::team::reserved(e)) {
        eprintln!("{to} 在办协作单，不能重复分配");
        return 1;
    }
    let entry = Entry {
        id: id.clone(),
        from: from.to_string(),
        to: to.to_string(),
        title: flag_or(flags, "title").unwrap_or("").to_string(),
        receipt_path: flag_or(flags, "receipt-path").map(String::from),
        state: STATE_START.to_string(),
        created_at_ms: now_ms(),
        receipt_at_ms: None,
        timeout_min,
        requeues: 0,
        notes: Vec::new(),
        accepted_at_ms: None, team: None,
    };
    reg.dispatches.push(entry);
    if let Err(e) = save(file, &reg) {
        eprintln!("{}", e);
        return 1;
    }
    println!(
        "已登记 单号={} 状态=start {}→{} 上限 {}分钟{}",
        id,
        from,
        to,
        timeout_min,
        flag_or(flags, "receipt-path")
            .map(|p| format!(" 回执路径={}", p))
            .unwrap_or_default()
    );
    println!("完工登记: tao-agent dispatch close {}；查询: tao-agent dispatch list", id);
    0
}

fn cmd_list(file: &Path, state: Option<&str>) -> i32 {
    let reg = match load(file) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    let now = now_ms();
    let mut shown = 0;
    for e in &reg.dispatches {
        if let Some(s) = state {
            if e.state != s {
                continue;
            }
        }
        println!("{}", line_of(e, now));
        shown += 1;
    }
    if shown == 0 {
        println!(
            "（{}）",
            state
                .map(|s| format!("没有状态为 {} 的登记", s))
                .unwrap_or_else(|| "登记簿为空".to_string())
        );
    } else {
        println!("— 共 {} 条", shown);
    }
    0
}

fn cmd_validate(file: &Path) -> i32 {
    let mut reg = match load(file) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    let now = now_ms();
    let lines = scan_timeouts(&mut reg.dispatches, now);
    let newly = lines.len();
    if !lines.is_empty() {
        if let Err(e) = save(file, &reg) {
            eprintln!("{}", e);
            return 1;
        }
    }
    for l in &lines {
        println!("{}", l);
    }
    // 回执文件已落但还没 close 的单：给队长一句提示
    for e in &reg.dispatches {
        if e.state == STATE_START {
            if let Some(p) = &e.receipt_path {
                if Path::new(p).exists() {
                    println!("↩ {} 回执文件已落（{}），验收后可 close 销号", e.id, p);
                }
            }
        }
    }
    let n_start = reg.dispatches.iter().filter(|e| e.state == STATE_START).count();
    let n_receipt = reg.dispatches.iter().filter(|e| e.state == STATE_RECEIPT).count();
    let n_timeout = reg.dispatches.iter().filter(|e| e.state == STATE_TIMEOUT).count();
    println!(
        "validate 完成：登记共 {}（start {} / receipt {} / timeout {}，本次新标超时 {}）",
        reg.dispatches.len(),
        n_start,
        n_receipt,
        n_timeout,
        newly
    );
    0
}

fn cmd_requeue(file: &Path, id: &str, note: Option<&str>) -> i32 {
    let mut reg = match load(file) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    let Some(e) = reg.dispatches.iter_mut().find(|e| e.id == id) else {
        eprintln!("查无单号 {}", id);
        return 1;
    };
    if e.team.is_some() {
        eprintln!("协作单必须由执行席 submit/block、原队长 approve/return");
        return 1;
    }
    if e.state == STATE_RECEIPT {
        eprintln!("单号 {} 已完工登记（receipt），不重派", id);
        return 1;
    }
    e.state = STATE_START.to_string();
    e.created_at_ms = now_ms();
    e.requeues += 1;
    e.notes.push(format!(
        "requeue{}",
        note.map(|n| format!("：{}", n)).unwrap_or_default()
    ));
    let requeues = e.requeues;
    if let Err(e2) = save(file, &reg) {
        eprintln!("{}", e2);
        return 1;
    }
    println!("已重派 单号={} 状态=start（计时已重置，第 {} 次）", id, requeues);
    0
}

fn cmd_close(file: &Path, id: &str, note: Option<&str>) -> i32 {
    let mut reg = match load(file) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    let Some(e) = reg.dispatches.iter_mut().find(|e| e.id == id) else {
        eprintln!("查无单号 {}", id);
        return 1;
    };
    if e.team.is_some() {
        eprintln!("协作单必须由执行席 submit/block、原队长 approve/return");
        return 1;
    }
    if e.state == STATE_RECEIPT {
        println!("单号 {} 已是 receipt（重复 close 忽略）", id);
        return 0;
    }
    e.state = STATE_RECEIPT.to_string();
    e.receipt_at_ms = Some(now_ms());
    e.notes.push(format!(
        "close{}",
        note.map(|n| format!("：{}", n)).unwrap_or_default()
    ));
    if let Err(e2) = save(file, &reg) {
        eprintln!("{}", e2);
        return 1;
    }
    println!("已完工登记 单号={} 状态=receipt", id);
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmpfile(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("tao-dispatch-{}-{}", tag, std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        d.join("tao-dispatch.json")
    }

    fn entry(id: &str, state: &str, created_before_min: u64, timeout_min: u64) -> Entry {
        Entry {
            id: id.to_string(),
            from: "captain".to_string(),
            to: "footman1".to_string(),
            title: "测试单".to_string(),
            receipt_path: None,
            state: state.to_string(),
            created_at_ms: now_ms().saturating_sub(created_before_min * 60_000),
            receipt_at_ms: None,
            timeout_min,
            requeues: 0,
            notes: Vec::new(),
            accepted_at_ms: None, team: None,
        }
    }

    #[test]
    fn test_has_open_dispatch_for_busy_gate() {
        let p = tmpfile("busy");
        // 文件不存在 → 不忙
        assert!(!has_open_dispatch_for(&p, "cap1:footman"));
        let mut reg = load(&p).unwrap();
        reg.dispatches.push(entry("b1", STATE_START, 0, 30)); // to=footman1 默认
        reg.dispatches[0].to = "cap1:footman".to_string();
        save(&p, &reg).unwrap();
        // 登记了但没被接单 → 不忙（第一单能直投）
        assert!(!has_open_dispatch_for(&p, "cap1:footman"), "登记≠忙");
        // 收方接单自动标记 → 忙
        assert!(mark_first_open_accepted(&p, "cap1:footman"));
        let reg = load(&p).unwrap();
        assert!(reg.dispatches[0].accepted_at_ms.is_some());
        assert!(has_open_dispatch_for(&p, "cap1:footman"), "已接未交＝忙");
        assert!(!has_open_dispatch_for(&p, "cap1:cap1"), "别人不忙");
        // 重复标记幂等（只标未接的第一条）
        assert!(!mark_first_open_accepted(&p, "cap1:footman"));
        // receipt 后不忙；timeout 且已接仍算忙
        let mut reg = load(&p).unwrap();
        reg.dispatches[0].state = STATE_RECEIPT.to_string();
        save(&p, &reg).unwrap();
        assert!(!has_open_dispatch_for(&p, "cap1:footman"));
        let mut reg = load(&p).unwrap();
        reg.dispatches[0].state = STATE_TIMEOUT.to_string();
        save(&p, &reg).unwrap();
        assert!(has_open_dispatch_for(&p, "cap1:footman"), "已接的 timeout 也算未交");
        // 坏文件 → 不忙（不堵投递）
        std::fs::write(&p, "{{{bad").unwrap();
        assert!(!has_open_dispatch_for(&p, "cap1:footman"));
        std::fs::remove_dir_all(p.parent().unwrap()).ok();
    }

    #[test]
    fn test_scan_timeouts_marks_and_reminds() {
        let mut es = vec![
            entry("a", STATE_START, 10, 120),   // 未超时
            entry("b", STATE_START, 130, 120),  // 超时 → timeout
            entry("c", STATE_RECEIPT, 999, 1),  // 已完工不受扫描
            entry("d", STATE_TIMEOUT, 999, 1),  // 已标过不重复
        ];
        let lines = scan_timeouts(&mut es, now_ms());
        assert_eq!(lines.len(), 1, "只 b 超时: {:?}", lines);
        assert!(lines[0].contains("b") && lines[0].contains("requeue"));
        assert_eq!(es[0].state, STATE_START);
        assert_eq!(es[1].state, STATE_TIMEOUT);
        assert!(es[1].notes.iter().any(|n| n.contains("超时标记")));
        assert_eq!(es[2].state, STATE_RECEIPT);
        assert_eq!(es[3].state, STATE_TIMEOUT);
    }

    #[test]
    fn test_registry_load_save_roundtrip_and_missing_is_empty() {
        let p = tmpfile("rt");
        let mut reg = load(&p).unwrap();
        assert!(reg.dispatches.is_empty(), "不存在的文件＝空登记簿");
        reg.dispatches.push(entry("x", STATE_START, 0, 30));
        save(&p, &reg).unwrap();
        let reg2 = load(&p).unwrap();
        assert_eq!(reg2.dispatches.len(), 1);
        assert_eq!(reg2.dispatches[0].id, "x");
        assert_eq!(reg2.dispatches[0].timeout_min, 30);
        assert_eq!(reg2.version, 1);
        // 原子写不留临时文件
        assert!(!p.with_extension(format!("tmp-{}", std::process::id())).exists());
        std::fs::remove_dir_all(p.parent().unwrap()).ok();
    }

    #[test]
    fn test_load_rejects_corrupt_file() {
        let p = tmpfile("bad");
        std::fs::write(&p, "不是json{{{").unwrap();
        assert!(load(&p).is_err());
        std::fs::remove_dir_all(p.parent().unwrap()).ok();
    }

    #[test]
    fn test_cli_register_duplicate_close_roundtrip() {
        let p = tmpfile("cli");
        let f = p.to_string_lossy().to_string();
        let mk = |a: &[&str]| -> Vec<String> { a.iter().map(|s| s.to_string()).collect() };
        // 缺 --to → 用法错误 2
        assert_eq!(cli_main(&mk(&["register", "--from", "captain", "--dispatch-file", &f])), 2);
        // 正常登记
        assert_eq!(
            cli_main(&mk(&["register", "T1", "--from", "captain", "--to", "footman1",
                           "--title", "第一单", "--timeout-min", "5", "--dispatch-file", &f])),
            0
        );
        // 重复单号 → 1
        assert_eq!(
            cli_main(&mk(&["register", "T1", "--from", "captain", "--to", "footman1",
                           "--dispatch-file", &f])),
            1
        );
        // close 完工登记 → 0；重复 close 幂等 → 0
        assert_eq!(cli_main(&mk(&["close", "T1", "--dispatch-file", &f])), 0);
        assert_eq!(cli_main(&mk(&["close", "T1", "--dispatch-file", &f])), 0);
        let reg = load(&p).unwrap();
        assert_eq!(reg.dispatches[0].state, STATE_RECEIPT);
        assert!(reg.dispatches[0].receipt_at_ms.is_some());
        // close 后 requeue 拒绝 → 1
        assert_eq!(cli_main(&mk(&["requeue", "T1", "--dispatch-file", &f])), 1);
        // 查无单号 → 1
        assert_eq!(cli_main(&mk(&["close", "NOPE", "--dispatch-file", &f])), 1);
        // requeue 超时单：造一条已超时的（timeout-min 最小 1，直接改文件注入）
        let mut reg = load(&p).unwrap();
        let mut e = entry("T2", STATE_START, 0, 1);
        e.created_at_ms = now_ms() - 120_000; // 2 分钟前，上限 1 分钟 → 超时
        reg.dispatches.push(e);
        save(&p, &reg).unwrap();
        assert_eq!(cli_main(&mk(&["validate", "--dispatch-file", &f])), 0);
        let reg = load(&p).unwrap();
        assert_eq!(reg.dispatches[1].state, STATE_TIMEOUT);
        // requeue → start 且计时重置（created_at 更新后再 validate 不再标）
        assert_eq!(cli_main(&mk(&["requeue", "T2", "--note", "重派一次", "--dispatch-file", &f])), 0);
        let reg = load(&p).unwrap();
        assert_eq!(reg.dispatches[1].state, STATE_START);
        assert_eq!(reg.dispatches[1].requeues, 1);
        assert_eq!(cli_main(&mk(&["validate", "--dispatch-file", &f])), 0);
        let reg = load(&p).unwrap();
        assert_eq!(reg.dispatches[1].state, STATE_START, "重置后不再超时");
        // list 带状态过滤 → 0
        assert_eq!(cli_main(&mk(&["list", "--state", "start", "--dispatch-file", &f])), 0);
        std::fs::remove_dir_all(p.parent().unwrap()).ok();
    }

    #[test]
    fn test_split_flags_generic() {
        let args: Vec<String> = vec![
            "register",
            "T9",
            "--from",
            "a",
            "--title",
            "你好 世界",
            "--timeout-min",
            "30",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let (flags, rest) = split_flags(&args);
        assert_eq!(rest, vec!["register", "T9"]);
        assert_eq!(flags.get("from").map(|s| s.as_str()), Some("a"));
        assert_eq!(flags.get("title").map(|s| s.as_str()), Some("你好 世界"));
        assert_eq!(flags.get("timeout-min").map(|s| s.as_str()), Some("30"));
    }
}
