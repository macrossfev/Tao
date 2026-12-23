//! 后台命令由独立进程计时和收尾。只认文件锁与结果，不按 PID 猜存活，不重放。
use crate::jsonlog::JsonlLog;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

fn root(log: &JsonlLog) -> io::Result<PathBuf> {
    log.cursor.as_ref().map(|c| c.jobs_dir())
        .ok_or_else(|| io::Error::other("后台任务需要已绑定的唯一席位"))
}

pub fn start(log: &JsonlLog, command: &str, timeout: u64) -> io::Result<String> {
    let base = root(log)?;
    fs::create_dir_all(&base)?;
    let id = crate::util::new_session_id();
    let dir = base.join(&id);
    fs::create_dir(&dir)?;
    let lock = File::create_new(dir.join("active"))?;
    lock.try_lock()?;
    // stdin 持有锁，跨 exec 随监督进程生灭。与席位终端分开，席位退出不影响计时。
    let mut child = Command::new(std::env::current_exe()?)
        .arg("--job-worker").arg(&dir).arg(timeout.to_string()).arg(command)
        .process_group(0).stdin(lock).stdout(Stdio::null()).stderr(Stdio::null()).spawn()?;
    let notice = id.clone();
    std::thread::spawn(move || {
        let _ = child.wait();
        eprintln!("[tao-agent] 后台任务 {notice} 已收尾，请用 /jobs {notice} 核对结果");
    });
    Ok(format!("后台任务 {id} 已提交，使用 TaskOutput 查询，勿重发命令"))
}

fn run(dir: &Path, command: &str, timeout: Duration) -> io::Result<String> {
    let output = File::create_new(dir.join("output"))?;
    let mut child = Command::new("bash").arg("-c").arg(command)
        .process_group(0).stdin(Stdio::null()).stdout(output.try_clone()?).stderr(output).spawn()?;
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(format!("退出码 {}", status.code().unwrap_or(-1)));
        }
        if start.elapsed() >= timeout {
            // 尚未 wait 回收，自建进程组的组号不会被复用。
            unsafe { libc::kill(-(child.id() as i32), libc::SIGKILL); }
            child.wait()?;
            return Ok("超时，已终止".into());
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

pub fn worker(args: &[String]) -> io::Result<()> {
    let [path, ms, command] = args else { return Err(io::Error::other("后台参数不完整")); };
    let dir = Path::new(path);
    let timeout = ms.parse::<u64>().map_err(io::Error::other)?.min(600_000);
    let status = run(dir, command, Duration::from_millis(timeout))
        .unwrap_or_else(|e| format!("执行异常，结果待核对：{e}"));
    let tmp = dir.join("result.tmp");
    let mut f = File::create_new(&tmp)?;
    f.write_all(status.as_bytes())?;
    f.sync_all()?;
    fs::rename(tmp, dir.join("result"))?;
    File::open(dir)?.sync_all()
}

fn status(dir: &Path) -> io::Result<String> {
    let lock = File::options().write(true).open(dir.join("active"))?;
    match lock.try_lock() {
        Err(std::fs::TryLockError::WouldBlock) => Ok("运行中".into()),
        Err(std::fs::TryLockError::Error(e)) => Err(e),
        Ok(()) => match fs::read_to_string(dir.join("result")) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok("结果不明，请核对，勿直接重做".into()),
            other => other,
        },
    }
}

pub fn query(log: &JsonlLog, id: &str) -> io::Result<String> {
    let base = root(log)?;
    if id.is_empty() {
        let mut rows = Vec::new();
        if base.try_exists()? {
            for entry in fs::read_dir(base)? {
                let entry = entry?;
                if entry.file_type()?.is_dir() {
                    let state = status(&entry.path()).unwrap_or_else(|_| "状态待核对".into());
                    rows.push(format!("{} {state}", entry.file_name().to_string_lossy()));
                }
            }
        }
        return Ok(if rows.is_empty() { "本席无后台任务".into() } else { rows.join("\n") });
    }
    if id.len() != 36 || !id.bytes().all(|c| c.is_ascii_hexdigit() || c == b'-') {
        return Err(io::Error::other("任务号无效"));
    }
    let dir = base.join(id);
    let state = status(&dir)?;
    let mut buf = Vec::new();
    match File::open(dir.join("output")) {
        Ok(f) => { f.take(30001).read_to_end(&mut buf)?; }
        Err(e) if e.kind() == io::ErrorKind::NotFound => (),
        Err(e) => return Err(e),
    }
    let truncated = if buf.len() > 30000 { "\n[输出已截断]" } else { "" };
    buf.truncate(30000);
    Ok(format!("{id} {state}\n{}{truncated}", String::from_utf8_lossy(&buf)))
}
