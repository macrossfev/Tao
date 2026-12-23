//! 单席定时表。空闲时只认领一项，先持久化再交给对话；不为每项建线程。
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::cell::RefCell;
use std::collections::HashSet;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};

pub const DEFAULT_CRON_FILE: &str = "/app/data/tao-cron.json";

pub fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

pub fn default_path(base: &Path, seat: Option<&str>) -> PathBuf {
    match seat {
        None => base.to_owned(),
        Some(seat) => {
            let key: String = seat.bytes().map(|b| format!("{b:02x}")).collect();
            base.with_file_name("tao-cron")
                .join(format!("seat-{key}.json"))
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum State {
    Ready,
    Running,
    Review,
}

#[derive(Clone, Serialize, Deserialize)]
struct Job {
    id: u64,
    kind: String,
    ms: u64,
    message: String,
    created_at_ms: u64,
    due_ms: u64,
    state: State,
}

#[derive(Clone, Serialize, Deserialize)]
struct Table {
    version: u32,
    owner: String,
    next_id: u64,
    jobs: Vec<Job>,
}

impl Table {
    fn empty(owner: &str) -> Self {
        Self {
            version: 2,
            owner: owner.into(),
            next_id: 1,
            jobs: vec![],
        }
    }

    fn load(mut data: Value, owner: &str) -> Result<Self, String> {
        // v1 没有归属、认领记录或可靠的剩余时间。只在无席位的旧用法中读取，
        // 已到期 once 可能已经执行，不能自动重放。
        if data["version"] == 1 && owner.is_empty() {
            let mut next = 1;
            let now = now_ms();
            for j in data["jobs"].as_array_mut().ok_or("定时表缺少 jobs")? {
                let id = j["id"].as_u64().ok_or("旧任务缺少编号")?;
                next = next.max(id.checked_add(1).ok_or("编号溢出")?);
                let due = j["created_at_ms"]
                    .as_u64()
                    .and_then(|t| t.checked_add(j["ms"].as_u64()?))
                    .ok_or("旧任务时间无效")?;
                j["due_ms"] = due.into();
                j["state"] = if j["kind"] == "once" && due <= now {
                    "review"
                } else {
                    "ready"
                }
                .into();
            }
            data["next_id"] = next.into();
            data["owner"] = owner.into();
            data["version"] = 2.into();
        }
        let mut t: Self =
            serde_json::from_value(data).map_err(|e| format!("定时表格式或归属不明: {e}"))?;
        if t.version != 2 || t.owner != owner || t.next_id == 0 {
            return Err("版本、席位归属或编号不符".into());
        }
        let mut ids = HashSet::new();
        for j in &mut t.jobs {
            if j.id == 0
                || j.id >= t.next_id
                || !ids.insert(j.id)
                || !matches!(j.kind.as_str(), "once" | "interval")
                || (j.kind == "interval" && j.ms == 0)
                || j.created_at_ms
                    .checked_add(j.ms)
                    .is_none_or(|first| j.due_ms < first)
            {
                return Err(format!("定时任务 {} 数据无效", j.id));
            }
            if j.state == State::Running {
                j.state = State::Review;
            }
            if j.state == State::Review {
                eprintln!(
                    "[tao-agent] 定时任务 {} 上次结果不明，暂停待核对（/crons）",
                    j.id
                );
            }
        }
        Ok(t)
    }
}

struct Store {
    path: PathBuf,
    _lock: File,
}
impl Store {
    fn open(path: &Path, owner: &str) -> Result<(Self, Table), String> {
        let path = std::path::absolute(path).map_err(|e| e.to_string())?;
        fs::create_dir_all(path.parent().ok_or("无效路径")?).map_err(|e| e.to_string())?;
        // 固定的旁路锁跨 rename 有效；同席第二个进程不能加载旧快照。
        let lock = OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(path.with_added_extension("lock"))
            .map_err(|e| e.to_string())?;
        lock.try_lock()
            .map_err(|e| format!("定时表无法独占: {e}"))?;
        let table = match fs::read(&path) {
            Ok(bytes) => Table::load(
                serde_json::from_slice(&bytes).map_err(|e| e.to_string())?,
                owner,
            )?,
            Err(e) if e.kind() == io::ErrorKind::NotFound => Table::empty(owner),
            Err(e) => return Err(e.to_string()),
        };
        Ok((Self { path, _lock: lock }, table))
    }
    fn save(&self, t: &Table) -> io::Result<()> {
        let tmp = self.path.with_added_extension("tmp");
        let mut file = File::create(&tmp)?;
        file.write_all(&serde_json::to_vec(t)?)?;
        file.sync_all()?;
        fs::rename(tmp, &self.path)?;
        File::open(self.path.parent().unwrap())?.sync_all()
    }
}

pub struct Scheduler {
    store: Option<Store>,
    table: RefCell<Result<Table, String>>,
}
impl Scheduler {
    pub fn new() -> Self {
        Self {
            store: None,
            table: RefCell::new(Ok(Table::empty(""))),
        }
    }
    pub fn with_persist(path: &Path, seat: Option<&str>) -> Self {
        match Store::open(path, seat.unwrap_or("")) {
            Ok((store, t)) => Self {
                store: Some(store),
                table: RefCell::new(Ok(t)),
            },
            Err(e) => {
                let msg = format!("定时器停用，保留原表 {}: {e}", path.display());
                eprintln!("[tao-agent] {msg}");
                Self {
                    store: None,
                    table: RefCell::new(Err(msg)),
                }
            }
        }
    }
    fn update<R>(&self, change: impl FnOnce(&mut Table) -> Result<R, String>) -> Result<R, String> {
        let mut slot = self.table.borrow_mut();
        let mut t = slot.as_ref().map_err(Clone::clone)?.clone();
        let result = change(&mut t)?;
        if let Some(store) = &self.store {
            if let Err(e) = store.save(&t) {
                // rename 后目录同步失败时也不能沿旧快照继续写或投递。
                let msg = format!("定时表落盘失败，暂停调度等重启核对: {e}");
                *slot = Err(msg.clone());
                return Err(msg);
            }
        }
        *slot = Ok(t);
        Ok(result)
    }
    fn create(&self, kind: &str, ms: u64, message: &str) -> Result<u64, String> {
        let created_at_ms = now_ms();
        let due_ms = created_at_ms.checked_add(ms).ok_or("定时时间溢出")?;
        self.update(|t| {
            let id = t.next_id;
            t.next_id = id.checked_add(1).ok_or("定时编号耗尽")?;
            t.jobs.push(Job {
                id,
                kind: kind.into(),
                ms,
                message: message.into(),
                created_at_ms,
                due_ms,
                state: State::Ready,
            });
            Ok(id)
        })
    }
    pub fn due_preview(&self, now: u64) -> Vec<CronEvent> {
        let slot = self.table.borrow();
        let Ok(t) = slot.as_ref() else { return vec![] };
        t.jobs
            .iter()
            .filter(|j| j.state == State::Ready && j.due_ms <= now)
            .map(|j| CronEvent {
                job_id: j.id,
                message: j.message.clone(),
            })
            .collect()
    }
    /// 没有可交付任务时只扫内存。按到期时间排序，积压的同一周期只补一轮。
    pub fn claim(&self, now: u64) -> Result<Option<CronEvent>, String> {
        let index = {
            let slot = self.table.borrow();
            let Ok(t) = slot.as_ref() else {
                return Ok(None);
            };
            t.jobs
                .iter()
                .enumerate()
                .filter(|(_, j)| j.state == State::Ready && j.due_ms <= now)
                .min_by_key(|(_, j)| (j.due_ms, j.id))
                .map(|(i, _)| i)
        };
        let Some(index) = index else { return Ok(None) };
        self.update(|t| {
            let j = &mut t.jobs[index];
            j.state = State::Running;
            Ok(Some(CronEvent {
                job_id: j.id,
                message: j.message.clone(),
            }))
        })
    }
    pub fn settle(&self, id: u64, ok: bool, now: u64) -> Result<(), String> {
        self.update(|t| {
            // 本轮可以通过 CronDelete 取消自己的后续周期。
            let Some(i) = t
                .jobs
                .iter()
                .position(|j| j.id == id && j.state == State::Running)
            else {
                return Ok(());
            };
            let j = &mut t.jobs[i];
            if !ok {
                j.state = State::Review;
            } else if j.kind == "once" {
                t.jobs.remove(i);
            } else {
                let base = now.max(j.due_ms);
                j.due_ms = base.saturating_add(j.ms - (base - j.due_ms) % j.ms);
                j.state = State::Ready;
            }
            Ok(())
        })
    }
}

pub struct CronEvent {
    pub job_id: u64,
    pub message: String,
}

pub fn event_as_message(ev: &CronEvent) -> String {
    format!("[定时器触发 id={}] {}", ev.job_id, ev.message)
}

pub fn cron_create(input: &Value, sched: &Scheduler) -> Result<String, String> {
    let message = input["message"].as_str().ok_or("缺少 message")?;
    let kind = input["type"].as_str().ok_or("缺少 type")?;
    let ms = match kind {
        "once" => input["delay_ms"].as_u64().ok_or("缺少 delay_ms")?,
        "interval" => input["interval_ms"]
            .as_u64()
            .filter(|&ms| ms >= 100)
            .ok_or("interval_ms 最小 100ms")?,
        _ => return Err("type 只支持 once/interval".into()),
    };
    let id = sched.create(kind, ms, message)?;
    Ok(format!("定时任务已创建 id={id}（{kind}）：「{message}」"))
}

pub fn cron_list(_: &Value, sched: &Scheduler) -> Result<String, String> {
    let slot = sched.table.borrow();
    let jobs = &slot.as_ref().map_err(Clone::clone)?.jobs;
    if jobs.is_empty() {
        return Ok("（当前没有定时任务）".into());
    }
    let mut out = format!("{} 个定时任务：\n", jobs.len());
    for j in jobs {
        let state = match j.state {
            State::Ready => "待触发",
            State::Running => "执行中",
            State::Review => "暂停待核对，确认后再删除或重建",
        };
        out.push_str(&format!(
            "- id={} {} {}ms {} 「{}」（建于 {}，到期 {}）\n",
            j.id, j.kind, j.ms, state, j.message, j.created_at_ms, j.due_ms
        ));
    }
    Ok(out)
}

pub fn cron_delete(input: &Value, sched: &Scheduler) -> Result<String, String> {
    let id = input["id"].as_u64().ok_or("缺少数值参数 id")?;
    sched.update(|t| {
        let pos = t
            .jobs
            .iter()
            .position(|j| j.id == id)
            .ok_or_else(|| format!("定时任务 {id} 不存在"))?;
        t.jobs.remove(pos);
        Ok(format!("定时任务 {id} 已删除"))
    })
}

#[cfg(test)]
mod tests;
