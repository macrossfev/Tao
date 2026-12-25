//! One ledger transaction per transition. A notice is part of the entry, not a second send.
use crate::dispatch::{self, Entry, Registry, STATE_START, STATE_TIMEOUT};
use crate::seats::{self, SeatClass, SeatsDoc};
use serde::{Deserialize, Serialize};
use std::{collections::HashMap, path::Path};

mod cycle;
use cycle::Cycle;
type Flags = HashMap<String, String>;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Workflow {
    pending: bool,
    note: String,
    #[serde(default)]
    pub alert: bool,
    // Old entries remain old, including when returned for another round.
    #[serde(default, rename = "loop", skip_serializing_if = "Option::is_none")]
    cycle: Option<Cycle>,
}

fn open(e: &Entry) -> bool {
    e.team.is_some() && !matches!(e.state.as_str(), "approved" | "failed" | "unverified")
}

pub fn reserved(e: &Entry) -> bool {
    // The owner's retrospective must remain visible without occupying the executor.
    open(e) && e.state != "optimize"
}

fn is_cap(seat: &str) -> bool {
    matches!(seats::parse_seat_id(seat), Some((_, SeatClass::Cap, _)))
}

fn route_allowed(from: &str, to: &str) -> bool {
    if from == to { return false; }
    if is_cap(to) {
        return is_cap(from) || std::env::var("TAO_SUPERVISOR_SEAT").as_deref() == Ok(from);
    }
    matches!((seats::parse_seat_id(from), seats::parse_seat_id(to)),
        (Some((a, SeatClass::Cap, _)), Some((b, SeatClass::Footman, _))) if a == b)
}

fn bound(doc: &SeatsDoc, seat: &str) -> Result<(), String> {
    if !seats::seat_declared(doc, seat) || seats::binding_for(doc, seat).is_none() {
        return Err(format!("席位未绑定：{seat}"));
    }
    Ok(())
}

fn optional<'a>(flags: &'a Flags, key: &str) -> Option<&'a str> {
    flags.get(key).map(|s| s.trim()).filter(|s| !s.is_empty())
}

fn arg<'a>(flags: &'a Flags, key: &str) -> Result<&'a str, String> {
    optional(flags, key).ok_or_else(|| format!("缺少 --{key}"))
}

fn create(reg: &mut Registry, flags: &Flags, id: &str, actor: &str, direct: bool) -> Result<(), String> {
    let to = if direct { actor } else { arg(flags, "to")? };
    let title = arg(flags, "title")?;
    if !direct && !route_allowed(actor, to) {
        return Err("只允许队长派本组执行席、跨组找队长，或从指定监督席派给队长".into());
    }
    let table = optional(flags, "seats-file").unwrap_or(seats::DEFAULT_SEATS_FILE);
    let doc = seats::load(Path::new(table))?;
    bound(&doc, actor)?;
    bound(&doc, to)?;
    if reg.dispatches.iter().any(|e| e.id == id) { return Err("重复单号".into()); }
    if reg.dispatches.iter().any(|e| reserved(e) && e.from == to && e.to == actor) {
        return Err("存在反向在途委托，不能互派等待".into());
    }
    if reg.dispatches.iter().any(|e| e.to == to && (reserved(e) || matches!(e.state.as_str(),STATE_START|STATE_TIMEOUT))) {
        return Err(format!("{to} 已有在办或待验收工单"));
    }
    let timeout_min = match flags.get("timeout-min") {
        Some(t) => t.parse::<u64>().ok().filter(|n| *n > 0).ok_or("上限须为正整数分钟")?,
        None => dispatch::DEFAULT_TIMEOUT_MIN,
    };
    let cycle = Cycle::start(flags, actor, &doc, direct)?;
    let now = dispatch::now_ms();
    reg.dispatches.push(Entry {
        id: id.into(), from: actor.into(), to: to.into(), title: title.into(),
        receipt_path: None, state: STATE_START.into(), created_at_ms: now, receipt_at_ms: None,
        timeout_min, requeues: 0, notes: vec![format!("{now} {actor} {}",cycle.mode)],
        accepted_at_ms: direct.then_some(now),
        team: Some(Workflow { pending: !direct, alert: false, note: String::new(), cycle: Some(cycle) }),
    });
    Ok(())
}

fn transition(e: &mut Entry, actor: &str, op: &str, flags: &Flags, round: u32) -> Result<(), String> {
    let note = arg(flags, "note")?;
    let now = dispatch::now_ms();
    let wf = e.team.as_mut().ok_or("非协作单")?;
    let reviewer = wf.cycle.as_ref().map_or(&e.from, |c| &c.reviewer);
    let review = e.state == "review" && actor == reviewer;
    let stalled = matches!(e.state.as_str(), "blocked" | STATE_TIMEOUT) && actor == e.from;
    match op {
        "submit" | "block" if actor == e.to && e.accepted_at_ms.is_some()
            && matches!(e.state.as_str(), STATE_START | STATE_TIMEOUT) => {
            if let Some(c) = &mut wf.cycle {
                c.record_act(actor, flags, round, op == "block")?;
                if op == "block" { c.mark_failure(note); }
            }
            e.state = if op == "block" { "blocked" } else { "review" }.into();
            e.receipt_at_ms = Some(now);
            e.receipt_path = optional(flags, "receipt-path").map(String::from);
            wf.pending = true;
        }
        "approve" if review => {
            if let Some(c) = &mut wf.cycle {
                c.verdict(actor, flags, round, op)?;
                e.state = "optimize".into();
                wf.pending = true;
            } else {
                e.state = "approved".into();
                wf.pending = false;
            }
        }
        "stop" if wf.cycle.is_some() && (stalled || (e.state == "review" && actor == e.from)) => {
            wf.cycle.as_mut().unwrap().verdict(actor, flags, round, op)?;
            e.state = "optimize".into();
            wf.pending = true;
        }
        "return" if review || stalled => {
            if let Some(c) = &mut wf.cycle {
                c.verdict(actor, flags, round, op)?;
                // A rejected third receipt is itself the third failure. Persist the rejection
                // and notify the owner, but do not queue a fourth round or leave it approvable.
                if review && c.mark_failure(note) {
                    e.state = "blocked".into();
                    wf.pending = true;
                    wf.alert = false;
                    wf.note = note.into();
                    e.notes.push(format!("{now} {actor} reject/stop-retry #{round}: {note}"));
                    return Ok(());
                }
                c.retry(flags, &e.state, &wf.note, e.receipt_path.clone())?;
            }
            e.requeues = round;
            e.state = STATE_START.into();
            e.created_at_ms = now;
            e.accepted_at_ms = None;
            e.receipt_at_ms = None;
            e.receipt_path = None;
            wf.pending = true;
        }
        _ => return Err(format!("{actor} 不能在 {} 状态执行 {op}",e.state)),
    }
    wf.alert = false;
    wf.note = note.into();
    e.notes.push(format!("{now} {actor} {op} #{round}: {note} {}", e.receipt_path.as_deref().unwrap_or("")));
    Ok(())
}

pub fn command(file: &Path, flags: &Flags, args: &[String]) -> Result<String, String> {
    let op = args[0].as_str();
    let mut reg = dispatch::load(file)?;
    if op == "overview" {
        let mut lines = Vec::new();
        for e in reg.dispatches.iter().filter(|e| open(e)) {
            let status = match e.state.as_str() {
                STATE_START if e.accepted_at_ms.is_some() => "running",
                STATE_START => "queued",
                other => other,
            };
            lines.push(format!("{} {} → {} [{}] 第{}轮 {}", e.id,e.from,e.to,status,e.requeues+1,e.title));
        }
        return Ok(format!("在途 {} 单\n{}",lines.len(),lines.join("\n")));
    }
    let id = args.get(1).filter(|s| crate::msg::valid_seat(s) && !s.starts_with('-')).ok_or("需要单号（字母数字 ._:-）")?;
    if args.len() != 2 { return Err("单号后须使用 --参数 值".into()); }
    let index = reg.dispatches.iter().position(|e| e.id == *id);
    if op == "show" {
        return serde_json::to_string_pretty(&reg.dispatches[index.ok_or("查无单号")?]).map_err(|e| e.to_string());
    }
    let caller = std::env::var("TAO_AGENT_SEAT").ok();
    let actor = match caller.as_deref() {
        Some(a) if flags.get("from").is_some_and(|v| v != a) => return Err("不得代其他席位操作".into()),
        Some(a) => a,
        None => arg(flags, "from")?,
    };
    if matches!(op, "assign"|"direct") {
        if flags.contains_key("round") { return Err("新单从第 1 轮开始，不指定 --round".into()); }
        create(&mut reg, flags, id, actor, op == "direct")?;
    } else {
        let idx = index.ok_or("查无单号")?;
        let round = arg(flags, "round")?.parse::<u32>().map_err(|_| "轮次无效")?;
        if round != reg.dispatches[idx].requeues + 1 { return Err("轮次已变化，请查看最新工单".into()); }
        if op == "optimize" {
            cycle::finish(file, &mut reg, idx, flags, actor)?;
        } else {
            transition(&mut reg.dispatches[idx], actor, op, flags, round)?;
        }
    }
    dispatch::save(file, &reg)?;
    let e = &reg.dispatches[index.unwrap_or(reg.dispatches.len()-1)];
    let result = format!("{} {}→{} 状态={} 轮次={}",id,e.from,e.to,e.state,e.requeues+1);
    if e.state == "blocked" {
        if let Some(alert) = e.team.as_ref().and_then(|w| w.cycle.as_ref()?.escalation.as_ref()) {
            let notice = format!("{result}；{}",alert.message);
            return if op == "return" { Err(notice) } else { Ok(notice) };
        }
    }
    Ok(result)
}

fn addressed(e: &Entry, seat: &str) -> bool {
    let Some(wf) = &e.team else { return false; };
    if wf.alert && e.from == seat { return true; }
    wf.pending && match e.state.as_str() {
        STATE_START | STATE_TIMEOUT => e.to == seat,
        "review" => wf.cycle.as_ref().map_or(&e.from, |c| &c.reviewer) == seat,
        "blocked" | "optimize" => e.from == seat,
        _ => false,
    }
}

/// Only called between model turns. Repeat the address check under the same lock as the CLI.
pub fn take(file: &Path, seat: &str) -> Result<Option<(bool, String)>, String> {
    if !dispatch::load(file)?.dispatches.iter().any(|e| addressed(e, seat)) { return Ok(None); }
    let _lock = dispatch::writer(file)?;
    let mut reg = dispatch::load(file)?;
    let Some(e) = reg.dispatches.iter_mut().find(|e| addressed(e, seat)) else { return Ok(None); };
    let wf = e.team.as_mut().unwrap();
    if wf.alert && e.from == seat {
        wf.alert = false;
        let text = format!("[超时提醒 {}] {} 第{}轮未交回。先查实际进度，不自动重派或销号。",e.id,e.to,e.requeues+1);
        dispatch::save(file, &reg)?;
        return Ok(Some((false, text)));
    }
    let round = e.requeues + 1;
    // In direct mode both ends have the same seat. Only a work notice can mark acceptance.
    let work = matches!(e.state.as_str(), STATE_START | STATE_TIMEOUT);
    let sender = if work { &e.from } else { &e.to };
    let mut detail = String::new();
    if let Some(c) = &wf.cycle {
        let t = &c.think;
        detail = format!("目标：{}；取舍：{}；依据：{}。\n", t.goal, t.tradeoff,
            t.wiki.page.as_deref().or(t.wiki.gap.as_deref()).unwrap_or("待核"));
        if let Some(alert) = &c.escalation {
            if e.state == "blocked" { detail.push_str(&format!("{}\n", alert.message)); }
        }
        if work {
            detail.push_str(&format!("问题：{}；方法：{}；变化：{}。\n", c.retry.issue, c.retry.method,
                c.retry.change.as_deref().unwrap_or("沿用本单约定")));
        }
        if let Some(act) = &c.act {
            detail.push_str(&format!("回执：{}；实测：{}；偏差：{}；建议：{}。\n",
                act.note,act.evidence,act.deviation,act.suggestion));
        }
    }
    let action = if work {
        if let Some(c) = &mut wf.cycle { c.remember_author(seat, &Flags::new())?; }
        e.accepted_at_ms = Some(dispatch::now_ms());
        let receipt = if wf.cycle.is_some() { " --evidence '实测或失败证据' --deviation '偏差' --suggestion '建议'" } else { "" };
        format!("执行后用 tao-agent dispatch submit {} --round {round} --note '结果'{receipt}；卡住改用 block。",e.id)
    } else if e.state == "optimize" {
        format!("待复盘，未销号。tao-agent dispatch optimize {} --round {round} --judgment '原判断核对' --action '行动核对' --kind add|correct|supplement|simplify|retire|reuse|unverified --note '改进内容或复用、待核依据'。只选一类，不另投。",e.id)
    } else if e.state == "blocked" && wf.cycle.as_ref().is_some_and(|c| c.escalation.is_some()) {
        format!("先整理三轮证据报 J，不自动发信。用 tao-agent dispatch stop {} --round {round} --note '停试与未验证依据'，再复盘。",e.id)
    } else if e.state == "blocked" && wf.cycle.is_some() {
        format!("不可通过。核实后用 tao-agent dispatch return {} --round {round} --note '补做要求'，停试用 stop 并保留未验证。",e.id)
    } else {
        format!("核实证据后用 tao-agent dispatch approve {} --round {round} --note '验收依据'；需补做改用 return，blocked 不得通过。",e.id)
    };
    let text = format!("[协作单 {} 第{round}轮 来自 {sender} 状态 {}] {}\n{} {}\n{detail}{action}",
        e.id,e.state,e.title,wf.note,e.receipt_path.as_deref().unwrap_or(""));
    wf.pending = false;
    e.notes.push(format!("{} {seat} 收到 #{round}",dispatch::now_ms()));
    dispatch::save(file, &reg)?;
    let helper = matches!(seats::parse_seat_id(seat), Some((_, SeatClass::Footman, _)));
    Ok(Some((work && helper && round == 1, text)))
}

// Skip unchanged snapshots. After consuming one notification recheck for other completions.
#[derive(Default)]
pub struct Feed {
    stamp: Option<std::time::SystemTime>,
    next_scan: u64,
    started: bool,
}

// A replacement engine cannot know which side effects of the interrupted turn ran.
// Return control to the owner rather than replaying the body automatically.
fn maintain(file: &Path, seat: &str, startup: bool, now: u64) -> Result<(), String> {
    let interrupted = |e: &Entry| startup && e.to == seat && e.accepted_at_ms.is_some()
        && matches!(e.state.as_str(), STATE_START | STATE_TIMEOUT);
    let due = |e: &Entry| e.team.is_some() && (interrupted(e) || (e.from == seat
        && e.state == STATE_START && now.saturating_sub(e.created_at_ms) >= e.timeout_min.saturating_mul(60000)));
    if !dispatch::load(file)?.dispatches.iter().any(due) { return Ok(()); }
    let _lock = dispatch::writer(file)?;
    let mut reg = dispatch::load(file)?;
    for e in reg.dispatches.iter_mut().filter(|e| due(e)) {
        if interrupted(e) {
            e.state = "blocked".into();
            let wf = e.team.as_mut().unwrap();
            wf.pending = true;
            wf.alert = false;
            wf.note = "执行进程在交回前重启，需核对已执行部分再补做，禁止直接重放。".into();
            e.notes.push(format!("{now} {seat} interrupted #{}",e.requeues+1));
        } else {
            dispatch::scan_timeouts(std::slice::from_mut(e), now);
        }
    }
    dispatch::save(file, &reg)
}

impl Feed {
    pub fn next(&mut self, file: &Path, seat: &str) -> Result<Option<(bool, String)>, String> {
        let stamp = match std::fs::metadata(file) {
            Ok(m) => m.modified().ok(),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {self.started = true; return Ok(None);}
            Err(e) => return Err(e.to_string()),
        };
        let now = dispatch::now_ms();
        if now >= self.next_scan {
            maintain(file,seat,!self.started,now)?;
            self.started = true;
            self.next_scan = now.saturating_add(5000);
        } else if stamp.is_some() && self.stamp == stamp { return Ok(None); }
        let notification = take(file,seat)?;
        self.stamp = if notification.is_some() { None } else { stamp };
        Ok(notification)
    }
}

#[cfg(test)]
mod tests;
