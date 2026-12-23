//! 引擎日志（DEV-TAO-4 三）：`/app/logs/tao-agent-<座位号>.log`，按座位分文件。
//!
//! 记录：每轮开始/结束、调模型的耗时与用量、每次工具调用的名称/耗时/成败、
//! 被中断、换手、消息收发。单行 JSON 一事件；单文件 5MB 上限、轮转保留 3 份
//! （本文件＋.1＋.2）。日志只写名称/数量/耗时/路径，绝不写消息正文与密钥。
//!
//! 全局句柄（OnceLock）：进程启动时 init 一次，各模块直接 `elog::event(...)`。
//! 目录不存在（宿主/测试环境）＝静默不记，绝不影响主流程。

use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::OnceLock;

/// 默认日志目录（容器内；父目录不存在＝未启用）。
pub const DEFAULT_LOG_DIR: &str = "/app/logs";
/// 单文件上限 5MB；超限轮转。
pub const MAX_FILE_BYTES: u64 = 5 * 1024 * 1024;
/// 轮转保留份数（含当前文件共 3 份：log / log.1 / log.2）。
#[allow(dead_code)]
pub const KEEP_ROTATIONS: u32 = 2;

static ENGINE_LOG: OnceLock<Option<EngineLog>> = OnceLock::new();
static SEAT_TAG: OnceLock<String> = OnceLock::new();

/// 停下功能（DEV-TAO-4 一）：SIGINT 处理器置位，run_turn 循环顶与主循环取走。
/// 信号到达时不管引擎在等模型还是在等子进程，最迟在下一步边界前收手。
pub static INTERRUPTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

pub fn set_interrupted() {
    INTERRUPTED.store(true, std::sync::atomic::Ordering::SeqCst);
}

/// 取走中断标志（消费型读；误按的标志不连累下一轮）。
pub fn take_interrupted() -> bool {
    INTERRUPTED.swap(false, std::sync::atomic::Ordering::SeqCst)
}

/// 新一轮开场清残留：停下后的连点、空闲时误按留下的标志不连累下一轮
/// （DEV-TAO-4 验收线「停下后马上再发话不能搞死」的守门）。
pub fn clear_interrupted() {
    INTERRUPTED.store(false, std::sync::atomic::Ordering::SeqCst)
}

/// run_turn 的中断错误串（主循环按它分「被中断」与「真出错」）。
pub const INTERRUPT_ERR: &str = "SIGINT 中断本轮（已产出内容保留）";

pub struct EngineLog {
    path: PathBuf,
}

/// 按座位初始化（幂等；首次调用生效）。座位号里的路径敏感字符换 `_`。
pub fn init(seat: Option<&str>) {
    let tag = seat
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(sanitize_tag)
        .unwrap_or_else(|| "unknown".to_string());
    let _ = SEAT_TAG.set(tag);
    let _ = ENGINE_LOG.get_or_init(|| {
        let base = std::path::Path::new(DEFAULT_LOG_DIR);
        if !base.is_dir() {
            return None; // 目录不存在＝未启用（宿主/测试），静默
        }
        let tag = SEAT_TAG.get().cloned().unwrap_or_else(|| "unknown".into());
        Some(EngineLog {
            path: base.join(format!("tao-agent-{}.log", tag)),
        })
    });
}

/// 测试用：显式指定日志目录（绕过 /app/logs 依赖）。
#[allow(dead_code)]
pub fn init_dir(seat: Option<&str>, dir: &std::path::Path) -> bool {
    let tag = seat
        .map(sanitize_tag)
        .unwrap_or_else(|| "unknown".to_string());
    let _ = SEAT_TAG.set(tag);
    let _ = ENGINE_LOG.get_or_init(|| {
        if !dir.is_dir() {
            return None;
        }
        Some(EngineLog {
            path: dir.join(format!("tao-agent-{}.log", SEAT_TAG.get().cloned().unwrap_or_default())),
        })
    });
    ENGINE_LOG.get().map(|o| o.is_some()).unwrap_or(false)
}

fn sanitize_tag(s: &str) -> String {
    s.chars()
        .map(|c| if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') { c } else { '_' })
        .collect()
}

fn rotate_if_needed(path: &std::path::Path) {
    let Ok(meta) = std::fs::metadata(path) else { return };
    if meta.len() >= MAX_FILE_BYTES {
        rotate_now(path);
    }
}

/// 纯换名：log → log.1 → log.2（log.2 直接删）。
fn rotate_now(path: &std::path::Path) {
    let to2 = path.with_extension("log.2");
    let to1 = path.with_extension("log.1");
    let _ = std::fs::remove_file(&to2);
    let _ = std::fs::rename(&to1, &to2);
    let _ = std::fs::rename(path, &to1);
}

/// 记一条事件（单行 JSON；未启用/写失败全静默）。
pub fn event(kind: &str, fields: Value) {
    let Some(Some(log)) = ENGINE_LOG.get().map(|o| o.as_ref()) else {
        return;
    };
    let mut rec = json!({
        "ts": crate::util::iso8601_now(),
        "seat": SEAT_TAG.get().cloned().unwrap_or_default(),
        "event": kind,
    });
    if let (Some(obj), Some(f)) = (rec.as_object_mut(), fields.as_object()) {
        for (k, v) in f {
            obj.insert(k.clone(), v.clone());
        }
    }
    rotate_if_needed(&log.path);
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&log.path) {
        use std::io::Write;
        let _ = writeln!(f, "{}", rec);
        let _ = f.flush();
    }
}

// ---------- 语义化事件（各模块照调） ----------

/// 一轮开始。
pub fn turn_start() {
    event("turn_start", json!({}));
}

/// 一轮结束（ok=正常收尾；interrupted=被中断；error=出错）。
pub fn turn_end(outcome: &str, steps: usize, ms: u128) {
    event("turn_end", json!({ "outcome": outcome, "steps": steps, "ms": ms as u64 }));
}

/// 一次模型调用（耗时＋本轮 usage 摘要；usage 为 0 的键省略）。
pub fn model_call(ms: u128, usage: Option<&Value>) {
    let mut obj = serde_json::Map::new();
    obj.insert("ms".to_string(), json!(ms as u64));
    if let Some(u) = usage {
        for k in ["input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"] {
            if let Some(n) = u.get(k).and_then(|x| x.as_u64()) {
                if n > 0 {
                    obj.insert(k.to_string(), json!(n));
                }
            }
        }
    }
    event("model_call", Value::Object(obj));
}

/// 一次工具调用（名称/耗时/成败；不记输入输出内容）。
pub fn tool_call(name: &str, ms: u128, ok: bool) {
    event("tool_call", json!({ "tool": name, "ms": ms as u64, "ok": ok }));
}

/// 被中断（停下功能）。
pub fn interrupted() {
    event("interrupted", json!({ "by": "sigint" }));
}

/// 提问没等到答案（引擎班 ENG-2）：提问卡等答案时这一轮被停下（reason=interrupted），
/// 或标准输入关了（stdin_closed）。只记原因，不记题目与答案。
pub fn ask_unanswered(reason: &str) {
    event("ask_unanswered", json!({ "reason": reason }));
}

/// 换手（成功/失败一句）。
pub fn handover(ok: bool, tokens: u64, note: &str) {
    event("handover", json!({ "ok": ok, "tokens": tokens, "note": note }));
}

/// 收到一条席位消息（只记发件人与长度，不记正文）。
pub fn msg_in(from: &str, chars: usize) {
    event("msg_in", json!({ "from": from, "chars": chars }));
}

/// 发出一条席位消息（tao-msg CLI 发送路径）。
pub fn msg_out(to: &str, chars: usize) {
    event("msg_out", json!({ "to": to, "chars": chars }));
}

/// 轮进行标记文件（停下按钮的「正在生成」判据）：turn 写 / 删 / 进行中定时续写。
/// 文件 `<dir>/tao-turn-<座位>.json`：{"pid":…,"started":…}；后端对注册席位
/// 查它的存在与新旧判 turn_active。
pub const TURN_STATE_DIR: &str = "/app/runtime/tao-state";

/// 心跳续写间隔（秒）。后端按标记文件的**修改时间**判新旧（`backend/main.py` 的
/// `_tao_turn_active`：10 分钟内的文件才算在忙），所以一轮没收尾就定时碰一下修改时间——
/// 一步很长（长命令、等答题）时，状态灯与停下按钮不再中途灭掉。
pub const TURN_TOUCH_SECS: u64 = 60;

/// 续写线程的代次计数：每开一轮、每收一轮各加一；线程醒来发现代次不是自己那一轮就退出。
static TURN_TICK_GEN: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

fn turn_marker_path(dir: &std::path::Path, seat: &str) -> PathBuf {
    dir.join(format!("tao-turn-{}.json", sanitize_tag(seat)))
}

/// 开轮：写标记文件（内容照旧）并起一个续写线程；回自己那一轮的代次。
/// 没有座位号、目录不在、写不进去＝静默不记、不起线程（回 None）。
fn turn_begin_marker_in(
    dir: &std::path::Path,
    seat: Option<&str>,
    every: std::time::Duration,
    tick_gen: &'static std::sync::atomic::AtomicU64,
) -> Option<u64> {
    let seat = seat.map(|s| s.trim()).filter(|s| !s.is_empty())?;
    std::fs::write(
        turn_marker_path(dir, seat),
        json!({ "pid": std::process::id(), "started": crate::util::iso8601_now() }).to_string(),
    )
    .ok()?;
    let gen = tick_gen.fetch_add(1, std::sync::atomic::Ordering::SeqCst) + 1;
    let (dir, seat) = (dir.to_path_buf(), seat.to_string());
    std::thread::spawn(move || turn_ticker(&dir, &seat, gen, every, tick_gen));
    Some(gen)
}

/// 收轮：先叫停续写线程（代次加一），再删标记文件。
fn turn_end_marker_in(
    dir: &std::path::Path,
    seat: Option<&str>,
    tick_gen: &std::sync::atomic::AtomicU64,
) {
    let Some(seat) = seat.map(|s| s.trim()).filter(|s| !s.is_empty()) else { return };
    tick_gen.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    let _ = std::fs::remove_file(turn_marker_path(dir, seat));
}

pub fn turn_begin_marker(seat: Option<&str>) {
    turn_begin_marker_in(
        std::path::Path::new(TURN_STATE_DIR),
        seat,
        std::time::Duration::from_secs(TURN_TOUCH_SECS),
        &TURN_TICK_GEN,
    );
}

pub fn turn_end_marker(seat: Option<&str>) {
    turn_end_marker_in(std::path::Path::new(TURN_STATE_DIR), seat, &TURN_TICK_GEN);
}

/// 续写：只把**已有**标记文件的修改时间碰成现在；文件不在（这一轮已收尾）或打不开回 false——
/// 绝不新建（否则收轮后被旧线程建回来，这一席会白显示「在忙」最多 10 分钟）。
fn turn_marker_touch(dir: &std::path::Path, seat: &str) -> bool {
    std::fs::OpenOptions::new()
        .write(true)
        .open(turn_marker_path(dir, seat))
        .and_then(|f| f.set_modified(std::time::SystemTime::now()))
        .is_ok()
}

/// 续写线程的一跳：代次不是自己那一轮了、或标记文件已不在 → 回 false（线程退出）；否则续写后回 true。
fn turn_tick(
    dir: &std::path::Path,
    seat: &str,
    gen: u64,
    tick_gen: &std::sync::atomic::AtomicU64,
) -> bool {
    tick_gen.load(std::sync::atomic::Ordering::SeqCst) == gen && turn_marker_touch(dir, seat)
}

fn turn_ticker(
    dir: &std::path::Path,
    seat: &str,
    gen: u64,
    every: std::time::Duration,
    tick_gen: &std::sync::atomic::AtomicU64,
) {
    loop {
        std::thread::sleep(every);
        if !turn_tick(dir, seat, gen, tick_gen) {
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn test_init_dir_write_and_rotate() {
        let dir = std::env::temp_dir().join(format!("tao-elog-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        // OnceLock 全局一次——本测试进程独占初始化权；用小上限文件验证写入
        assert!(init_dir(Some("cap1:footman1"), &dir), "目录存在应启用");
        event("turn_start", json!({}));
        event("tool_call", json!({ "tool": "Bash", "ms": 12, "ok": true }));
        let f = dir.join("tao-agent-cap1_footman1.log");
        let content = std::fs::read_to_string(&f).unwrap();
        let lines: Vec<&str> = content.lines().collect();
        assert_eq!(lines.len(), 2, "got: {}", content);
        let r0: Value = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(r0["seat"], "cap1_footman1", "座位号路径敏感字符转下划线");
        assert_eq!(r0["event"], "turn_start");
        let r1: Value = serde_json::from_str(lines[1]).unwrap();
        assert_eq!(r1["tool"], "Bash");
        assert_eq!(r1["ok"], true);
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_sanitize_tag() {
        assert_eq!(sanitize_tag("cap1:cap1"), "cap1_cap1");
        assert_eq!(sanitize_tag("w1:p2/.."), "w1_p2_..", "'.' 在白名单内保留（tag 只作文件名中段）");
        assert_eq!(sanitize_tag("plain-seat_1.2"), "plain-seat_1.2");
    }

    #[test]
    fn test_rotate_naming() {
        // MAX 太大不易触达：直接验证轮转函数的三段换名逻辑
        let dir = std::env::temp_dir().join(format!("tao-elog-rot-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let p = dir.join("tao-agent-x.log");
        std::fs::write(&p, "current").unwrap();
        std::fs::write(p.with_extension("log.1"), "old1").unwrap();
        rotate_now(&p);
        assert_eq!(std::fs::read_to_string(p.with_extension("log.1")).unwrap(), "current");
        assert_eq!(std::fs::read_to_string(p.with_extension("log.2")).unwrap(), "old1");
        assert!(!p.exists(), "当前文件已轮走");
        std::fs::remove_dir_all(&dir).ok();
    }

    // ── 引擎班：轮进行标记文件的续写（定时碰修改时间、只碰不建） ──
    // 每条测试用自己的代次计数（static 才能交给线程），互不串扰。
    static GEN_T1: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    static GEN_T2: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    static GEN_T3: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    static GEN_T4: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    static GEN_T5: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

    fn state_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("tao-turn-{}-{}", tag, std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn age_secs(path: &std::path::Path) -> u64 {
        let m = std::fs::metadata(path).unwrap().modified().unwrap();
        std::time::SystemTime::now()
            .duration_since(m)
            .map(|d| d.as_secs())
            .unwrap_or(0)
    }

    fn backdate(path: &std::path::Path, secs: u64) {
        let f = std::fs::OpenOptions::new().write(true).open(path).unwrap();
        f.set_modified(
            std::time::SystemTime::now() - std::time::Duration::from_secs(secs),
        )
        .unwrap();
    }

    #[test]
    fn test_turn_marker_begin_touch_end_in_dir() {
        let dir = state_dir("t1");
        let hour = std::time::Duration::from_secs(3600);
        // 开轮：标记文件在，记的是本进程号
        assert!(turn_begin_marker_in(&dir, Some("cap1:cap1"), hour, &GEN_T1).is_some());
        let p = turn_marker_path(&dir, "cap1:cap1");
        assert_eq!(p, dir.join("tao-turn-cap1_cap1.json"));
        let body: Value = serde_json::from_str(&std::fs::read_to_string(&p).unwrap()).unwrap();
        assert_eq!(body["pid"], std::process::id());
        assert!(body["started"].is_string());
        // 续写只碰修改时间：内容不变、修改时间变新
        backdate(&p, 7200);
        assert!(age_secs(&p) > 7000, "倒拨后应是两小时前");
        let before = std::fs::read_to_string(&p).unwrap();
        assert!(turn_marker_touch(&dir, "cap1:cap1"));
        assert!(age_secs(&p) < 60, "续写后修改时间应是现在");
        assert_eq!(std::fs::read_to_string(&p).unwrap(), before, "续写不改内容");
        // 收轮：标记文件删掉
        turn_end_marker_in(&dir, Some("cap1:cap1"), &GEN_T1);
        assert!(!p.exists(), "收轮后标记文件应删掉");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_turn_marker_touch_never_creates() {
        let dir = state_dir("t2");
        assert!(!turn_marker_touch(&dir, "cap1:cap1"), "标记文件不在时续写应回 false");
        assert!(
            !turn_marker_path(&dir, "cap1:cap1").exists(),
            "续写绝不新建标记文件"
        );
        assert!(
            turn_begin_marker_in(&dir.join("nope"), Some("cap1:cap1"), std::time::Duration::from_secs(60), &GEN_T2).is_none(),
            "上级目录不在：写不进去、不起线程"
        );
        assert_eq!(GEN_T2.load(std::sync::atomic::Ordering::SeqCst), 0, "写不进去时代次不动");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_turn_tick_stops_when_generation_is_stale_or_marker_gone() {
        let dir = state_dir("t3");
        let hour = std::time::Duration::from_secs(3600);
        let gen = turn_begin_marker_in(&dir, Some("solo1:solo1"), hour, &GEN_T3).unwrap();
        let p = turn_marker_path(&dir, "solo1:solo1");
        backdate(&p, 7200);
        assert!(turn_tick(&dir, "solo1:solo1", gen, &GEN_T3), "自己那一轮、文件在：应续写");
        assert!(age_secs(&p) < 60);
        // 代次不是自己的（那一轮已收尾）：不碰修改时间
        backdate(&p, 7200);
        assert!(!turn_tick(&dir, "solo1:solo1", gen - 1, &GEN_T3));
        assert!(age_secs(&p) > 7000, "代次不对时不该碰修改时间");
        // 标记文件已不在（代次仍是自己那一轮）：退出、不新建
        std::fs::remove_file(&p).unwrap();
        assert!(!turn_tick(&dir, "solo1:solo1", gen, &GEN_T3), "标记文件已不在：应退出");
        assert!(!p.exists());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_turn_ticker_refreshes_until_turn_ends_and_never_resurrects() {
        let dir = state_dir("t4");
        let every = std::time::Duration::from_millis(40);
        let gen = turn_begin_marker_in(&dir, Some("cap1:footman1"), every, &GEN_T4).unwrap();
        let p = turn_marker_path(&dir, "cap1:footman1");
        // 一轮没结束：续写线程反复把修改时间碰新（不只碰一次）
        for _ in 0..2 {
            backdate(&p, 7200);
            std::thread::sleep(std::time::Duration::from_millis(300));
            assert!(p.exists());
            assert!(age_secs(&p) < 10, "一轮没结束：续写线程应把修改时间碰新");
        }
        // 收轮后：标记文件不再出现（旧线程醒来不会把它建回来）
        turn_end_marker_in(&dir, Some("cap1:footman1"), &GEN_T4);
        assert!(!p.exists());
        std::thread::sleep(std::time::Duration::from_millis(400));
        assert!(!p.exists(), "收轮后标记文件不该被续写线程建回来");
        // 紧接着开下一轮：新标记文件在；再收轮照样删掉、照样不回来
        let gen2 = turn_begin_marker_in(&dir, Some("cap1:footman1"), every, &GEN_T4).unwrap();
        assert!(gen2 > gen, "每开一轮代次加一");
        std::thread::sleep(std::time::Duration::from_millis(200));
        assert!(p.exists(), "下一轮进行中标记文件应在");
        turn_end_marker_in(&dir, Some("cap1:footman1"), &GEN_T4);
        assert!(!p.exists());
        std::thread::sleep(std::time::Duration::from_millis(400));
        assert!(!p.exists());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_turn_end_bumps_generation() {
        let dir = state_dir("t5");
        let hour = std::time::Duration::from_secs(3600);
        let g0 = GEN_T5.load(std::sync::atomic::Ordering::SeqCst);
        let g1 = turn_begin_marker_in(&dir, Some("wiki"), hour, &GEN_T5).unwrap();
        assert_eq!(g1, g0 + 1, "开轮：代次加一");
        turn_end_marker_in(&dir, Some("wiki"), &GEN_T5);
        assert_eq!(
            GEN_T5.load(std::sync::atomic::Ordering::SeqCst),
            g0 + 2,
            "收轮：代次再加一（叫停续写线程）"
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_turn_marker_without_seat_is_noop() {
        let dir = state_dir("t6");
        let hour = std::time::Duration::from_secs(3600);
        assert!(turn_begin_marker_in(&dir, None, hour, &GEN_T5).is_none());
        assert!(turn_begin_marker_in(&dir, Some("  "), hour, &GEN_T5).is_none());
        turn_end_marker_in(&dir, None, &GEN_T5);
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 0, "没有座位号：不写不删");
        std::fs::remove_dir_all(&dir).ok();
    }
}
