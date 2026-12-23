//! 完整座位号直投原生队列。以下两级通道仅用于旧式短名。
//!
//! `msg send` 发送端两级：①优先经 herdr CLI 公开投递口把消息送进目标席位 pane
//! （`herdr agent prompt`，herdr 不认 tao-agent 的 pane 回退 `pane send-text`＋
//! `send-keys enter`）——文本即刻进对方 stdin，空闲席当场唤醒开跑；
//! ②herdr 不可用（无 socket／无 herdr／找不到目标 pane）时回退本地文件队列
//! 总线 `<bus-dir>/<席位>/`（默认 /app/runtime/tao-bus/<席位>/），一条消息一个
//! JSON 文件（{"from","text","ts"}），「临时文件＋rename」原子投递；常驻
//! tao-agent 后台线程轮询收件，以 `<tao:message from="...">...</tao:message>`
//! 注入对话循环唤醒回复。`msg send`／`msg list` 子命令不依赖 API key，
//! 可从任意进程（或模型工具调 Bash）投递／查看。

use serde_json::Value;
use std::collections::VecDeque;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// 默认总线根目录（容器内；宿主用 --bus-dir 指定）。
pub const DEFAULT_BUS_DIR: &str = "/app/runtime/tao-bus";

#[derive(Debug, Clone)]
pub struct BusMessage {
    pub from: String,
    pub text: String,
}

/// 席位名合法性：字母数字与 `._:-`（pane id 形如 w1:p2），禁路径分隔与 `..`。
pub fn valid_seat(name: &str) -> bool {
    !name.is_empty()
        && name != "."
        && name != ".."
        && !name.starts_with('.')
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-' | ':'))
}

fn now_nanos() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos()
}

/// 投递一条消息：写 `<bus>/<to>/<纳秒>.json`（临时文件＋rename 原子落名）。
pub fn send(bus_dir: &Path, from: &str, to: &str, text: &str) -> Result<PathBuf, String> {
    if !valid_seat(to) {
        return Err(format!("目标席位名非法: {}", to));
    }
    if text.trim().is_empty() {
        return Err("消息内容为空".to_string());
    }
    let dir = bus_dir.join(to);
    std::fs::create_dir_all(&dir).map_err(|e| format!("建总线目录 {} 失败: {}", dir.display(), e))?;
    let body = serde_json::json!({
        "from": from,
        "text": text,
        "ts": crate::util::iso8601_now(),
    });
    let final_path = dir.join(format!("{}-{}.json", now_nanos(), std::process::id()));
    let tmp = dir.join(format!(".tmp-{}-{}", now_nanos(), std::process::id()));
    std::fs::write(&tmp, body.to_string())
        .map_err(|e| format!("写消息临时文件失败: {}", e))?;
    std::fs::rename(&tmp, &final_path).map_err(|e| format!("消息落名失败: {}", e))?;
    Ok(final_path)
}

/// 只读查看某席位收件箱（不消费）。
pub fn list(bus_dir: &Path, seat: &str) -> Result<Vec<(String, BusMessage)>, String> {
    if !valid_seat(seat) {
        return Err(format!("席位名非法: {}", seat));
    }
    let dir = bus_dir.join(seat);
    let mut names: Vec<String> = match std::fs::read_dir(&dir) {
        Ok(rd) => rd
            .filter_map(|e| e.ok())
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|n| n.ends_with(".json"))
            .collect(),
        Err(_) => Vec::new(), // 收件箱目录不存在＝空
    };
    names.sort();
    let mut out = Vec::new();
    for n in names {
        let p = dir.join(&n);
        if let Ok(text) = std::fs::read_to_string(&p) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                out.push((
                    n,
                    BusMessage {
                        from: v
                            .get("from")
                            .and_then(|x| x.as_str())
                            .unwrap_or("unknown")
                            .to_string(),
                        text: v
                            .get("text")
                            .and_then(|x| x.as_str())
                            .unwrap_or("")
                            .to_string(),
                    },
                ));
            }
        }
    }
    Ok(out)
}

/// 注入对话循环的统一包装文本。
pub fn wrap_message(m: &BusMessage) -> String {
    format!("<tao:message from=\"{}\">{}</tao:message>", m.from, m.text)
}

/// 新单包装（T-RUST-9：mode="new"，收方先清场再接——footman 一律不带上一单上下文）。
pub fn wrap_order(m: &BusMessage) -> String {
    format!(
        "<tao:message from=\"{}\" mode=\"new\">{}</tao:message>",
        m.from, m.text
    )
}

/// 续办包装（--continue：不清场，进当前对话）。
pub fn wrap_continue(m: &BusMessage) -> String {
    format!(
        "<tao:message from=\"{}\" mode=\"continue\">{}</tao:message>",
        m.from, m.text
    )
}

/// 收方解析统一包装：返回 (from, mode, 正文)。mode："new"＝新单（先清场再接）、
/// "continue"＝续办、""＝旧格式无 mode（按续办处理，向后兼容）。
pub fn parse_wrap(text: &str) -> Option<(String, String, String)> {
    let start = text.find("<tao:message")?;
    let open_end = text[start..].find('>')? + start;
    let open = &text[start..=open_end];
    let inner_start = open_end + 1;
    let close = text[inner_start..].find("</tao:message>")? + inner_start;
    let inner = text[inner_start..close].trim().to_string();
    let mut from = String::new();
    let mut mode = String::new();
    for attr in ["from", "mode"] {
        let pat = format!("{}=\"", attr);
        if let Some(p) = open.find(&pat) {
            let rest = &open[p + pat.len()..];
            if let Some(q) = rest.find('"') {
                let v = &rest[..q];
                if attr == "from" {
                    from = v.to_string();
                } else {
                    mode = v.to_string();
                }
            }
        }
    }
    Some((from, mode, inner))
}

/// 收方统一呈现：正文已是包装→原样（保留 mode）；裸文本→旧式包装。
pub fn present_incoming(m: &BusMessage) -> String {
    if parse_wrap(&m.text).is_some() {
        m.text.clone()
    } else {
        wrap_message(m)
    }
}

// ---------- 待办队列（T-RUST-9：目标忙时消息排队，交回执并清场后再接） ----------

/// 目标忙 → 消息落 `<bus>/<席位>/pending/`（同 JSON 格式；收方在无未交回执
/// 派单且空闲时取出，先清场再接）。
pub fn send_pending(bus_dir: &Path, from: &str, to: &str, text: &str) -> Result<PathBuf, String> {
    if !valid_seat(to) {
        return Err(format!("目标席位名非法: {}", to));
    }
    let dir = bus_dir.join(to).join("pending");
    std::fs::create_dir_all(&dir).map_err(|e| format!("建待办队列 {} 失败: {}", dir.display(), e))?;
    let body = serde_json::json!({
        "from": from,
        "text": text,
        "ts": crate::util::iso8601_now(),
        "queued": true,
    });
    let final_path = dir.join(format!("{}-{}.json", now_nanos(), std::process::id()));
    let tmp = dir.join(format!(".tmp-{}-{}", now_nanos(), std::process::id()));
    std::fs::write(&tmp, body.to_string()).map_err(|e| format!("写待办临时文件失败: {}", e))?;
    std::fs::rename(&tmp, &final_path).map_err(|e| format!("待办落名失败: {}", e))?;
    Ok(final_path)
}

/// 只读查看待办队列（不消费）。
pub fn list_pending(bus_dir: &Path, seat: &str) -> Result<Vec<(String, BusMessage)>, String> {
    if !valid_seat(seat) {
        return Err(format!("席位名非法: {}", seat));
    }
    let dir = bus_dir.join(seat).join("pending");
    let mut names: Vec<String> = match std::fs::read_dir(&dir) {
        Ok(rd) => rd
            .filter_map(|e| e.ok())
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|n| n.ends_with(".json"))
            .collect(),
        Err(_) => return Ok(Vec::new()),
    };
    names.sort();
    let mut out = Vec::new();
    for n in names {
        let p = dir.join(&n);
        if let Ok(text) = std::fs::read_to_string(&p) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                out.push((
                    n,
                    BusMessage {
                        from: v.get("from").and_then(|x| x.as_str()).unwrap_or("unknown").to_string(),
                        text: v.get("text").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                    },
                ));
            }
        }
    }
    Ok(out)
}

/// 取走待办队列最老一条（FIFO 头）；文件随即删除。
pub fn pop_pending(bus_dir: &Path, seat: &str) -> Option<BusMessage> {
    let items = list_pending(bus_dir, seat).ok()?;
    let (name, m) = items.into_iter().next()?;
    let p = bus_dir.join(seat).join("pending").join(name);
    let _ = std::fs::remove_file(&p);
    Some(m)
}

// ---------- herdr 通道投递（T-RUST-8） ----------

/// 沙箱内 herdr 守护进程 socket 的解析：显式 HERDR_SOCKET_PATH 优先，
/// 否则沙箱标准路径存在才用（都没有 → None，调用方回退文件队列）。
pub fn herdr_socket() -> Option<String> {
    if let Ok(v) = std::env::var("HERDR_SOCKET_PATH") {
        let t = v.trim().to_string();
        if !t.is_empty() {
            return Some(t);
        }
    }
    let def = "/tmp/herdr-sandbox-home/herdr.sock";
    if Path::new(def).exists() {
        Some(def.to_string())
    } else {
        None
    }
}

/// 从 `herdr pane list` 的 JSON 输出里挑目标席位的 pane：返回 (pane_id, agent)。
/// 匹配顺序：① label 精确等于席位名 ② label 忽略大小写相等 ③ cwd 尾段等于
/// 席位名；每级取第一个命中（footman 席常共享 cwd，label 先行可区分）。
/// agent 字段随 pane 带回（herdr 不认 tao-agent 时为空，发送端据此跳过
/// `agent prompt` 直接走 pane 打字口）。
pub fn pick_pane_id(list_json: &str, seat: &str) -> Option<(String, String)> {
    let v: Value = serde_json::from_str(list_json).ok()?;
    let panes = v
        .get("result")?
        .get("panes")?
        .as_array()?;
    fn label_of(p: &Value) -> &str {
        p.get("label").and_then(|x| x.as_str()).unwrap_or("")
    }
    fn id_of(p: &Value) -> Option<(String, String)> {
        Some((
            p.get("pane_id").and_then(|x| x.as_str())?.to_string(),
            p.get("agent").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        ))
    }
    for p in panes {
        if label_of(p) == seat {
            return id_of(p);
        }
    }
    for p in panes {
        if label_of(p).eq_ignore_ascii_case(seat) {
            return id_of(p);
        }
    }
    for p in panes {
        let cwd = p.get("cwd").and_then(|x| x.as_str()).unwrap_or("");
        if Path::new(cwd).file_name().and_then(|f| f.to_str()) == Some(seat) {
            return id_of(p);
        }
    }
    None
}

/// 经 herdr CLI 投递（可注入二进制名与 socket，供测试替换）。返回通道描述；
/// 任何一步失败返回 Err，由调用方回退本地文件队列。投递文本用统一包装形式，
/// 两条通道（herdr／文件队列）在对方会话里语义一致。
pub fn deliver_via_herdr_bin(
    herdr_bin: &str,
    socket: Option<&str>,
    to: &str,
    text: &str,
) -> Result<String, String> {
    use std::process::Command;
    let sock = socket
        .map(String::from)
        .or_else(|| herdr_socket())
        .ok_or("找不到 herdr socket（HERDR_SOCKET_PATH 未设且沙箱标准路径不存在）")?
        ;
    let run = |args: &[&str]| -> Result<(bool, String, String), String> {
        let out = Command::new(herdr_bin)
            .env("HERDR_SOCKET_PATH", &sock)
            .args(args)
            .output()
            .map_err(|e| format!("跑 {} 失败: {}", herdr_bin, e))?;
        Ok((
            out.status.success(),
            String::from_utf8_lossy(&out.stdout).to_string(),
            String::from_utf8_lossy(&out.stderr).to_string(),
        ))
    };
    let (ok, stdout, stderr) = run(&["pane", "list"])?;
    if !ok {
        return Err(format!(
            "herdr pane list 失败: {}",
            stderr.trim().chars().take(160).collect::<String>()
        ));
    }
    let (pane, agent) = pick_pane_id(&stdout, to)
        .ok_or(format!("herdr 里找不到席位 {} 的 pane（回退本地队列）", to))?;
    // ① 正规提交口：herdr 认得的 agent（如 claude 席）；不认 tao-agent（agent 空）直接跳过
    if !agent.is_empty() {
        let (ok, _o, err) = run(&["agent", "prompt", &pane, text])?;
        if ok {
            return Ok(format!("herdr agent-prompt pane={}", pane));
        }
        let _ = err;
    }
    // ② 等价投递口：pane 级打字＋回车（tao-agent pane＝herdr 不认的 agent 时也走这里）
    let (ok, _o, err) = run(&["pane", "send-text", &pane, text])?;
    if !ok {
        return Err(format!(
            "pane send-text 失败: {}",
            err.trim().chars().take(120).collect::<String>()
        ));
    }
    let (ok, _o, err) = run(&["pane", "send-keys", &pane, "enter"])?;
    if !ok {
        return Err(format!(
            "pane send-text 已发但 send-keys enter 失败: {}",
            err.trim().chars().take(120).collect::<String>()
        ));
    }
    Ok(format!("herdr pane-send-text pane={}", pane))
}

/// 默认二进制名的 herdr 投递。
pub fn deliver_via_herdr(to: &str, text: &str) -> Result<String, String> {
    deliver_via_herdr_bin("herdr", None, to, text)
}

/// 本席位收件箱监听器：后台线程轮询、消息进共享队列，主循环 poll 取走。
pub struct BusInbox {
    queue: Arc<Mutex<VecDeque<BusMessage>>>,
}

impl BusInbox {
    /// 有席位名才监听；总线目录用显式值或默认值（父目录存在才启用）。
    /// 启用失败/未启用返回 None（调用方打印一句说明，不影响主流程）。
    pub fn maybe_start(bus_dir: Option<&Path>, seat: Option<&str>) -> Option<BusInbox> {
        let seat = seat?;
        if !valid_seat(seat) {
            eprintln!("[tao-agent] 席位消息总线未启用：席位名非法（{}）", seat);
            return None;
        }
        let root: PathBuf = match bus_dir {
            Some(d) => d.to_path_buf(),
            None => {
                let def = Path::new(DEFAULT_BUS_DIR);
                match def.parent() {
                    Some(p) if p.is_dir() => def.to_path_buf(),
                    _ => {
                        eprintln!(
                            "[tao-agent] 席位消息总线未启用：默认目录 {} 的父目录不存在（用 --bus-dir 指定）",
                            DEFAULT_BUS_DIR
                        );
                        return None;
                    }
                }
            }
        };
        let inbox_dir = root.join(seat);
        if let Err(e) = std::fs::create_dir_all(&inbox_dir) {
            eprintln!(
                "[tao-agent] 席位消息总线未启用：建收件箱 {} 失败: {}",
                inbox_dir.display(),
                e
            );
            return None;
        }
        let queue = Arc::new(Mutex::new(VecDeque::new()));
        let q = Arc::clone(&queue);
        let root2 = root.clone();
        let seat2 = seat.to_string();
        std::thread::spawn(move || loop {
            // 收：按文件名 FIFO 逐条读、入队、删文件；解析失败的直接删（不堵队）
            if let Ok(rd) = std::fs::read_dir(root2.join(&seat2)) {
                let mut names: Vec<String> = rd
                    .filter_map(|e| e.ok())
                    .map(|e| e.file_name().to_string_lossy().to_string())
                    .filter(|n| n.ends_with(".json"))
                    .collect();
                names.sort();
                for n in names {
                    let p = root2.join(&seat2).join(&n);
                    match std::fs::read_to_string(&p)
                        .ok()
                        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
                    {
                        Some(v) => {
                            let m = BusMessage {
                                from: v
                                    .get("from")
                                    .and_then(|x| x.as_str())
                                    .unwrap_or("unknown")
                                    .to_string(),
                                text: v
                                    .get("text")
                                    .and_then(|x| x.as_str())
                                    .unwrap_or("")
                                    .to_string(),
                            };
                            if let Ok(mut g) = q.lock() {
                                g.push_back(m);
                            }
                        }
                        None => eprintln!("[tao-agent] 总线消息 {} 解析失败，已丢弃", n),
                    }
                    let _ = std::fs::remove_file(&p);
                }
            }
            std::thread::sleep(Duration::from_millis(250));
        });
        Some(BusInbox { queue })
    }

    /// 取走全部已收到的消息（对话循环每轮调用）。
    pub fn poll(&self) -> Vec<BusMessage> {
        match self.queue.lock() {
            Ok(mut g) => g.drain(..).collect(),
            Err(_) => Vec::new(),
        }
    }
}

// ---------- msg 子命令（不依赖 API key） ----------

pub const MSG_USAGE: &str = "tao-agent msg — 席位间异步通信

用法:
  tao-agent msg send <目标席位> <内容...>   完整号直投原生队列；短名兼容 herdr；
                                            本组助手回队长自动续办。
                                            默认「先清场再投递」（对方交完回执清场后
                                            以新会话接单）；要对方带当前上下文续办
                                            才加 --continue
  tao-agent msg list [席位]                查看收件箱（不消费；缺省用 --seat）
选项:
  --bus-dir <目录>        总线根目录（默认 /app/runtime/tao-bus）
  --seat <席位名>         本席位名（msg list 缺省值；send 的发件人缺省值）
  --from <席位名>         send 时覆盖发件人名
  --continue              续办投递：不清对方场，直接进对方当前会话
  --dispatch-file <文件>  忙闲判定的派单登记簿（默认 /app/data/tao-dispatch.json；
                          目标有 start/timeout 未交回执的单 → 消息入对方待办队列）";

fn split_flags(args: &[String]) -> (Option<PathBuf>, Option<String>, Vec<String>, bool, Option<PathBuf>) {
    let mut bus_dir = None;
    let mut seat = None;
    let mut rest = Vec::new();
    let mut cont = false;
    let mut dispatch_file = None;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--bus-dir" if i + 1 < args.len() => {
                bus_dir = Some(PathBuf::from(&args[i + 1]));
                i += 2;
            }
            "--seat" if i + 1 < args.len() => {
                seat = Some(args[i + 1].clone());
                i += 2;
            }
            "--from" if i + 1 < args.len() => {
                seat = Some(args[i + 1].clone());
                i += 2;
            }
            "--dispatch-file" if i + 1 < args.len() => {
                dispatch_file = Some(PathBuf::from(&args[i + 1]));
                i += 2;
            }
            "--continue" => {
                cont = true;
                i += 1;
            }
            _ => {
                rest.push(args[i].clone());
                i += 1;
            }
        }
    }
    (bus_dir, seat, rest, cont, dispatch_file)
}

/// `msg` 子命令入口。退出码 0=成功、2=用法错误、1=执行失败。
pub fn cli_main(args: &[String]) -> i32 {
    let (bus_dir, seat, rest, cont, dispatch_file) = split_flags(args);
    let seat = seat.or_else(|| std::env::var("TAO_AGENT_SEAT").ok());
    let root = bus_dir.unwrap_or_else(|| PathBuf::from(DEFAULT_BUS_DIR));
    let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
    match sub {
        "send" => {
            let to = match rest.get(1) {
                Some(t) => t.clone(),
                None => {
                    eprintln!("{}", MSG_USAGE);
                    return 2;
                }
            };
            let text = rest[2..].join(" ");
            if text.trim().is_empty() {
                eprintln!("{}", MSG_USAGE);
                return 2;
            }
            let from = seat.clone().unwrap_or_else(|| "unknown".to_string());
            if !valid_seat(&from) || !valid_seat(&to) { eprintln!("席位名非法"); return 2; }
            let native = crate::seats::parse_seat_id(&to).is_some();
            // An assistant's reply must never clear its captain's running conversation.
            let cont = cont || matches!((crate::seats::parse_seat_id(&from), crate::seats::parse_seat_id(&to)),
                (Some((a, crate::seats::SeatClass::Footman, _)), Some((b, crate::seats::SeatClass::Cap, _))) if a == b);
            // DEV-TAO-4：发送端也按发件座位记引擎日志（CLI 独立进程，临时 init）
            crate::elog::init(Some(&from));
            let m = BusMessage {
                from: from.clone(),
                text: text.clone(),
            };
            // T-RUST-9：默认先清场再投递（新单包装）；--continue 才续办。
            // 目标忙（登记簿里有 start/timeout 未交回执的单）→ 入待办队列，
            // 等对方交回执并清场后再接。
            let dispatch_path =
                dispatch_file.unwrap_or_else(|| PathBuf::from(crate::dispatch::DEFAULT_DISPATCH_FILE));
            let wrapped = if cont {
                wrap_continue(&m)
            } else {
                wrap_order(&m)
            };
            if !cont && crate::dispatch::has_open_dispatch_for(&dispatch_path, &to) {
                // 待办队列也存包装文本（带 mode=new），收方出队时才走「先清场」
                match send_pending(&root, &from, &to, &wrapped) {
                    Ok(p) => {
                        println!(
                            "目标 {} 忙（有未交回执的派单），已入待办队列：{}（对方交回执并清场后接）",
                            to,
                            p.display()
                        );
                        return 0;
                    }
                    Err(e) => {
                        eprintln!("[tao-agent] {}", e);
                        return 1;
                    }
                }
            }
            // T-RUST-8：herdr 通道优先（投递即唤醒），文件队列只作回退
            let via = if native {
                match send(&root, &from, &to, &wrapped) {
                    Ok(_) => "原生席位队列".to_owned(),
                    Err(e) => { eprintln!("{e}"); return 1; }
                }
            } else { match deliver_via_herdr(&to, &wrapped) {
                Ok(how) => how,
                Err(he) => {
                    eprintln!("[tao-msg] herdr 通道不可用（{}），回退本地文件队列", he);
                    // 回退队列也存包装文本（带 mode），收方 present_incoming 原样呈现
                    match send(&root, &from, &to, &wrapped) {
                        Ok(p) => format!("本地队列 {}", p.display()),
                        Err(e) => {
                            eprintln!("[tao-agent] {}", e);
                            return 1;
                        }
                    }
                }
            }};
            println!(
                "已投递给 {}（{}，{}）",
                to,
                via,
                if cont { "续办" } else { "先清场再接" }
            );
            crate::elog::msg_out(&to, text.chars().count());
            0
        }
        "list" => {
            let target = rest.get(1).cloned().or_else(|| seat.clone());
            let Some(target) = target else {
                eprintln!("msg list 需要席位名参数或 --seat");
                return 2;
            };
            match list(&root, &target) {
                Ok(items) => {
                    if items.is_empty() {
                        println!("（{} 的收件箱为空）", target);
                    } else {
                        println!("{} 条待收消息（{}）:", items.len(), target);
                        for (n, m) in &items {
                            let brief: String = m.text.chars().take(80).collect();
                            println!("- {} from={} {}", n, m.from, brief);
                        }
                    }
                    0
                }
                Err(e) => {
                    eprintln!("[tao-agent] {}", e);
                    1
                }
            }
        }
        "pending" => {
            // 查看待办队列（不消费）
            let target = rest.get(1).cloned().or_else(|| seat.clone());
            let Some(target) = target else {
                eprintln!("msg pending 需要席位名参数或 --seat");
                return 2;
            };
            match list_pending(&root, &target) {
                Ok(items) => {
                    if items.is_empty() {
                        println!("（{} 的待办队列为空）", target);
                    } else {
                        println!("{} 条待办（{}）:", items.len(), target);
                        for (n, m) in &items {
                            let brief: String = m.text.chars().take(80).collect();
                            println!("- {} from={} {}", n, m.from, brief);
                        }
                    }
                    0
                }
                Err(e) => {
                    eprintln!("[tao-agent] {}", e);
                    1
                }
            }
        }
        _ => {
            eprintln!("{}", MSG_USAGE);
            2
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmpbus(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!(
            "tao-msg-{}-{}",
            tag,
            std::process::id()
        ));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn test_seat_name_validation() {
        assert!(valid_seat("cap1"));
        assert!(valid_seat("w1:p2"));
        assert!(valid_seat("footman1-w2"));
        assert!(!valid_seat(""));
        assert!(!valid_seat(".."));
        assert!(!valid_seat("."));
        assert!(!valid_seat("a/b"));
        assert!(!valid_seat("../x"));
        assert!(!valid_seat("带空格"));
    }

    #[test]
    fn test_send_list_and_inbox_roundtrip() {
        let bus = tmpbus("rt");
        // 投两条：FIFO 顺序
        let p1 = send(&bus, "cap1", "w1:p2", "第一条任务").unwrap();
        let p2 = send(&bus, "relena", "w1:p2", "第二条任务").unwrap();
        assert!(p1.to_string_lossy().ends_with(".json"));
        assert!(p2.file_name().unwrap().to_string_lossy() != p1.file_name().unwrap().to_string_lossy());

        // list 只看不消费：两次都 2 条
        let items = list(&bus, "w1:p2").unwrap();
        assert_eq!(items.len(), 2);
        assert_eq!(items[0].1.from, "cap1");
        assert_eq!(items[0].1.text, "第一条任务");
        let again = list(&bus, "w1:p2").unwrap();
        assert_eq!(again.len(), 2, "list 不得消费消息");

        // 监听器收走：from/text 保序，文件已删
        let inbox = BusInbox::maybe_start(Some(&bus), Some("w1:p2")).expect("总线应启用");
        let mut got = Vec::new();
        for _ in 0..40 {
            got = inbox.poll();
            if got.len() >= 2 {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        assert_eq!(got.len(), 2, "两条消息都应收到");
        assert_eq!(got[0].from, "cap1");
        assert_eq!(got[0].text, "第一条任务");
        assert_eq!(got[1].from, "relena");
        assert!(list(&bus, "w1:p2").unwrap().is_empty(), "收走的文件应删除");

        // wrap 格式
        assert_eq!(
            wrap_message(&got[0]),
            "<tao:message from=\"cap1\">第一条任务</tao:message>"
        );
        std::fs::remove_dir_all(&bus).ok();
    }

    #[test]
    fn test_send_rejects_bad_target_and_empty() {
        let bus = tmpbus("bad");
        assert!(send(&bus, "a", "../escape", "x").is_err());
        assert!(send(&bus, "a", "ok seat", "x").is_err());
        assert!(send(&bus, "a", "w1:p2", "  ").is_err());
        std::fs::remove_dir_all(&bus).ok();
    }

    #[test]
    fn test_maybe_start_gates() {
        // 无席位名：不启用
        assert!(BusInbox::maybe_start(Some(Path::new("/tmp")), None).is_none());
        // 非法席位名：不启用
        assert!(BusInbox::maybe_start(Some(Path::new("/tmp")), Some("../x")).is_none());
        // 显式 bus-dir：正常启用
        let bus = tmpbus("gate");
        assert!(BusInbox::maybe_start(Some(&bus), Some("s1")).is_some());
        std::fs::remove_dir_all(&bus).ok();
    }

    #[test]
    fn test_cli_split_flags() {
        let args: Vec<String> = vec![
            "--bus-dir", "/tmp/b",
            "--from", "cap1",
            "send",
            "w1:p2",
            "你好",
            "啊",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let (bus, seat, rest, cont, df) = split_flags(&args);
        assert_eq!(bus, Some(PathBuf::from("/tmp/b")));
        assert_eq!(seat.as_deref(), Some("cap1"));
        assert_eq!(rest, vec!["send", "w1:p2", "你好", "啊"]);
        assert!(!cont);
        assert_eq!(df, None);
        // --continue 与 --dispatch-file
        let args2: Vec<String> = vec![
            "--continue",
            "--dispatch-file",
            "/tmp/d.json",
            "send",
            "w1:p2",
            "x",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        let (_b, _s, _r, cont2, df2) = split_flags(&args2);
        assert!(cont2);
        assert_eq!(df2, Some(PathBuf::from("/tmp/d.json")));
    }

    #[test]
    fn test_wrap_modes_and_parse() {
        let m = BusMessage {
            from: "cap".to_string(),
            text: "任务正文".to_string(),
        };
        // 旧格式（无 mode）→ 解析为空 mode（按续办处理）
        let (f, md, inner) = parse_wrap(&wrap_message(&m)).unwrap();
        assert_eq!((f.as_str(), md.as_str(), inner.as_str()), ("cap", "", "任务正文"));
        // 新单 / 续办
        let (_, md2, _) = parse_wrap(&wrap_order(&m)).unwrap();
        assert_eq!(md2, "new");
        let (_, md3, _) = parse_wrap(&wrap_continue(&m)).unwrap();
        assert_eq!(md3, "continue");
        // 裸文本 → None
        assert!(parse_wrap("普通输入没有包装").is_none());
        // present_incoming：已包装原样（mode 保留）、裸文本包旧式
        let inmsg = BusMessage {
            from: "cap".to_string(),
            text: wrap_order(&m),
        };
        assert_eq!(present_incoming(&inmsg), wrap_order(&m), "已包装的原样保留 mode");
        let bare = BusMessage {
            from: "x".to_string(),
            text: "裸的".to_string(),
        };
        assert_eq!(present_incoming(&bare), wrap_message(&bare));
        // 正文里再出现 <tao:message 时取最外层（自闭合到第一个结束标）
        let nested = "<tao:message from=\"a\">外<tao:message from=\"b\">内</tao:message></tao:message>";
        let (_, _, inner2) = parse_wrap(nested).unwrap();
        assert!(inner2.starts_with("外<tao:message"), "got: {}", inner2);
    }

    #[test]
    fn test_pending_queue_roundtrip_fifo() {
        let bus = tmpbus("pend");
        let p1 = send_pending(&bus, "cap", "cap1:footman", "第二单").unwrap();
        assert!(p1.to_string_lossy().contains("pending"), "落 pending/ 子目录");
        send_pending(&bus, "cap", "cap1:footman", "第三单").unwrap();
        // list 不消费
        let items = list_pending(&bus, "cap1:footman").unwrap();
        assert_eq!(items.len(), 2);
        assert_eq!(items[0].1.text, "第二单", "FIFO");
        let again = list_pending(&bus, "cap1:footman").unwrap();
        assert_eq!(again.len(), 2);
        // pop 取最老一条并删文件
        let m1 = pop_pending(&bus, "cap1:footman").unwrap();
        assert_eq!(m1.text, "第二单");
        assert!(list_pending(&bus, "cap1:footman").unwrap().len() == 1);
        let m2 = pop_pending(&bus, "cap1:footman").unwrap();
        assert_eq!(m2.text, "第三单");
        assert!(pop_pending(&bus, "cap1:footman").is_none(), "空队列出 None");
        std::fs::remove_dir_all(&bus).ok();
    }

    #[test]
    fn test_pending_rejects_bad_target() {
        let bus = tmpbus("pendbad");
        assert!(send_pending(&bus, "a", "../escape", "x").is_err());
        std::fs::remove_dir_all(&bus).ok();
    }

    fn pane_list_fixture() -> String {
        // herdr pane list 的真实形状（裁剪版）：label/cwd/pane_id/agent
        r#"{"id":"cli:pane:list","result":{"panes":[
            {"label":"Cap1","cwd":"/share/cap1","pane_id":"w1:p2","agent":"claude","agent_status":"idle"},
            {"label":"footman1","cwd":"/share/cap1","pane_id":"w1:p3","agent":"claude","agent_status":"unknown"},
            {"label":"Mechanics","cwd":"/share/resident","pane_id":"w2:p2","agent":null,"agent_status":"unknown"},
            {"label":"vnc","cwd":"/share/resident","pane_id":"w3:p3","agent":null,"agent_status":"unknown"}
        ]}}"#
        .to_string()
    }

    #[test]
    fn test_pick_pane_id_label_first() {
        let j = pane_list_fixture();
        // ① label 精确
        assert_eq!(pick_pane_id(&j, "footman1").unwrap().0, "w1:p3");
        // ② label 忽略大小写（席位名 cap1 ↔ label Cap1）
        assert_eq!(pick_pane_id(&j, "cap1").unwrap().0, "w1:p2");
        assert_eq!(pick_pane_id(&j, "mechanics").unwrap().0, "w2:p2");
        // ③ cwd 尾段兜底：同目录多席（常驻三席都在 /share/resident）按 panes 顺序取第一个
        assert_eq!(pick_pane_id(&j, "resident").unwrap().0, "w2:p2");
        // agent 字段带回
        assert_eq!(pick_pane_id(&j, "footman1").unwrap().1, "claude");
        // 找不到 → None（调用方回退文件队列）
        assert_eq!(pick_pane_id(&j, "nobody"), None);
        assert_eq!(pick_pane_id("不是json", "cap1"), None);
        assert_eq!(pick_pane_id("{\"result\":{\"panes\":[]}}", "cap1"), None);
    }

    #[test]
    fn test_deliver_via_herdr_fails_without_socket_or_bin() {
        // 二进制不存在 → Err（调用方回退文件队列），绝不 panic、绝不误投
        let r = deliver_via_herdr_bin(
            "tao-herdr-not-exist-xyz",
            Some("/tmp/tao-test-no-sock.sock"),
            "cap1",
            "x",
        );
        assert!(r.is_err());
        // socket 缺失且环境变量没有 → Err
        let saved = std::env::var("HERDR_SOCKET_PATH").ok();
        std::env::remove_var("HERDR_SOCKET_PATH");
        let r = deliver_via_herdr_bin("tao-herdr-not-exist-xyz", None, "cap1", "x");
        assert!(r.is_err());
        if let Some(v) = saved {
            std::env::set_var("HERDR_SOCKET_PATH", v);
        }
    }
}
