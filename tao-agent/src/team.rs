//! One ledger transaction per transition. A notice is part of the entry, not a second send.
use crate::dispatch::{self, Entry, STATE_START, STATE_TIMEOUT};
use crate::seats::{self, SeatClass};
use serde::{Deserialize, Serialize};
use std::{collections::HashMap, path::Path};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Workflow {
    pending: bool,
    note: String,
    #[serde(default)]
    pub alert: bool,
}

pub fn reserved(e: &Entry) -> bool {
    e.team.is_some() && e.state != "approved"
}

fn route_allowed(from: &str, to: &str) -> bool {
    if from == to { return false; }
    if matches!(seats::parse_seat_id(to), Some((_, SeatClass::Cap, _))) {
        return matches!(seats::parse_seat_id(from), Some((_, SeatClass::Cap, _)))
            || std::env::var("TAO_SUPERVISOR_SEAT").as_deref() == Ok(from);
    }
    matches!((seats::parse_seat_id(from), seats::parse_seat_id(to)),
        (Some((a, SeatClass::Cap, _)), Some((b, SeatClass::Footman, _))) if a == b)
}

pub fn command(file: &Path, flags: &HashMap<String, String>, args: &[String]) -> Result<String,String> {
    let op = args[0].as_str();
    if op == "overview" {
        let reg = dispatch::load(file)?;
        let mut lines = Vec::new();
        for e in reg.dispatches.iter().filter(|e| reserved(e)) {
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
    let mut reg = dispatch::load(file)?;
    if op == "show" {
        let e = reg.dispatches.iter().find(|e| e.id == *id).ok_or("查无单号")?;
        return serde_json::to_string_pretty(e).map_err(|e| e.to_string());
    }
    let arg = |k: &str| flags.get(k).map(|s| s.trim()).filter(|s| !s.is_empty()).ok_or_else(||format!("缺少 --{k}"));
    let caller = std::env::var("TAO_AGENT_SEAT").ok();
    let actor = match caller.as_deref() {
        Some(a) if flags.get("from").is_some_and(|v| v != a) => return Err("不得代其他席位操作".into()),
        Some(a) => a,
        None => arg("from")?,
    };
    let now = dispatch::now_ms();
    if op == "assign" {
        let to = arg("to")?;
        let title = arg("title")?;
        if !route_allowed(actor, to) { return Err("只允许队长派本组执行席、跨组找队长，或从指定监督席派给队长".into()); }
        let table = flags.get("seats-file").map(String::as_str).unwrap_or(seats::DEFAULT_SEATS_FILE);
        let doc = seats::load(Path::new(table))?;
        for seat in [actor,to] {
            if !seats::seat_declared(&doc,seat) || seats::binding_for(&doc,seat).is_none() {
                return Err(format!("席位未绑定：{seat}"));
            }
        }
        if reg.dispatches.iter().any(|e| e.id == *id) {return Err("重复单号".into());}
        if reg.dispatches.iter().any(|e| reserved(e) && e.from==to && e.to==actor) {
            return Err("存在反向在途委托，不能互派等待".into());
        }
        if reg.dispatches.iter().any(|e| e.to==to && (reserved(e) || matches!(e.state.as_str(),STATE_START|STATE_TIMEOUT))) {
            return Err(format!("{to} 已有在办或待验收工单"));
        }
        let timeout_min = match flags.get("timeout-min") {
            Some(t) => t.parse::<u64>().ok().filter(|n| *n>0).ok_or("上限须为正整数分钟")?,
            None => dispatch::DEFAULT_TIMEOUT_MIN,
        };
        reg.dispatches.push(Entry { id:id.clone(),from:actor.into(),to:to.into(),title:title.into(),
            receipt_path:None,state:STATE_START.into(),created_at_ms:now,receipt_at_ms:None,
            timeout_min,requeues:0,notes:vec![format!("{now} {actor} assign")],accepted_at_ms:None,
            team:Some(Workflow{pending:true,alert:false,note:String::new()}) });
    } else {
        let e = reg.dispatches.iter_mut().find(|e| e.id == *id).ok_or("查无单号")?;
        let round = arg("round")?.parse::<u32>().map_err(|_|"轮次无效")?;
        if round != e.requeues + 1 {return Err("轮次已变化，请查看最新工单".into());}
        let note = arg("note")?;
        let wf = e.team.as_mut().ok_or("非协作单")?;
        match op {
            "submit"|"block" if actor==e.to && e.accepted_at_ms.is_some() && matches!(e.state.as_str(),STATE_START|STATE_TIMEOUT) => {
                e.state=if op=="block" {"blocked"} else {"review"}.into();
                e.receipt_at_ms=Some(now);
                e.receipt_path=flags.get("receipt-path").cloned();
                wf.pending=true;
            }
            "approve" if actor==e.from && e.state=="review" => {
                e.state="approved".into(); wf.pending=false;
            }
            "return" if actor==e.from && matches!(e.state.as_str(),"review"|"blocked"|STATE_TIMEOUT) => {
                e.requeues += 1;
                e.state=STATE_START.into(); e.created_at_ms=now;
                e.accepted_at_ms=None; e.receipt_at_ms=None; e.receipt_path=None; wf.pending=true;
            }
            _ => return Err(format!("{actor} 不能在 {} 状态执行 {op}",e.state)),
        }
        wf.alert=false;
        wf.note=note.into();
        e.notes.push(format!("{now} {actor} {op} #{round}: {note} {}", e.receipt_path.as_deref().unwrap_or("")));
    }
    dispatch::save(file,&reg)?;
    let e=reg.dispatches.iter().find(|e| e.id==*id).unwrap();
    Ok(format!("{} {}→{} 状态={} 轮次={}",id,e.from,e.to,e.state,e.requeues+1))
}

fn addressed(e:&Entry,seat:&str)->bool {
    if e.team.as_ref().is_some_and(|w|w.alert) && e.from==seat {return true;}
    e.team.as_ref().is_some_and(|w|w.pending) && match e.state.as_str(){
        STATE_START|STATE_TIMEOUT => e.to==seat,
        "review"|"blocked" => e.from==seat,
        _=>false,
    }
}

/// Only called between model turns. Repeat the address check under the same lock as the CLI.
pub fn take(file:&Path,seat:&str)->Result<Option<(bool,String)>,String>{
    if !dispatch::load(file)?.dispatches.iter().any(|e|addressed(e,seat)){return Ok(None);}
    let _lock=dispatch::writer(file)?;
    let mut reg=dispatch::load(file)?;
    let Some(e)=reg.dispatches.iter_mut().find(|e|addressed(e,seat)) else{return Ok(None)};
    let wf=e.team.as_mut().unwrap();
    if wf.alert && e.from==seat {
        wf.alert=false;
        let text = format!("[超时提醒 {}] {} 第{}轮未交回。先查实际进度，不自动重派或销号。",e.id,e.to,e.requeues+1);
        dispatch::save(file,&reg)?;
        return Ok(Some((false,text)));
    }
    let round=e.requeues+1;
    let work=e.to==seat;
    let sender=if work {&e.from} else {&e.to};
    let action=if work {
        e.accepted_at_ms=Some(dispatch::now_ms());
        format!("执行后用 tao-agent dispatch submit {} --round {round} --note '结果和证据'；卡住改用 block。",e.id)
    } else {
        format!("核实证据后用 tao-agent dispatch approve {} --round {round} --note '验收依据'；需补做改用 return，blocked 不得通过。",e.id)
    };
    let text=format!("[协作单 {} 第{round}轮 来自 {sender} 状态 {}] {}\n{} {}\n{}",e.id,e.state,e.title,wf.note,e.receipt_path.as_deref().unwrap_or(""),action);
    wf.pending=false;
    e.notes.push(format!("{} {seat} 收到 #{round}",dispatch::now_ms()));
    dispatch::save(file,&reg)?;
    let helper = matches!(seats::parse_seat_id(seat),Some((_,SeatClass::Footman,_)));
    Ok(Some((work && helper && round==1,text)))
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
fn maintain(file:&Path, seat:&str, startup:bool, now:u64) -> Result<(),String> {
    let due = |e:&Entry| e.team.is_some() && (
        (startup && e.to==seat && e.accepted_at_ms.is_some() && matches!(e.state.as_str(),STATE_START|STATE_TIMEOUT)) ||
        (e.from==seat && e.state==STATE_START && now.saturating_sub(e.created_at_ms)>=e.timeout_min.saturating_mul(60000)));
    if !dispatch::load(file)?.dispatches.iter().any(due){return Ok(())}
    let _lock=dispatch::writer(file)?;
    let mut reg=dispatch::load(file)?;
    for e in reg.dispatches.iter_mut().filter(|e| due(e)) {
        if e.to==seat {
            e.state="blocked".into();
            let wf=e.team.as_mut().unwrap();
            wf.pending=true; wf.alert=false;
            wf.note="执行进程在交回前重启，需核对已执行部分再补做，禁止直接重放。".into();
            e.notes.push(format!("{now} {seat} interrupted #{}",e.requeues+1));
        } else {
            dispatch::scan_timeouts(std::slice::from_mut(e), now);
        }
    }
    dispatch::save(file,&reg)
}
impl Feed {
    pub fn next(&mut self, file:&Path, seat:&str)->Result<Option<(bool,String)>, String>{
        let stamp=match std::fs::metadata(file){
            Ok(m)=>m.modified().ok(),
            Err(e) if e.kind()==std::io::ErrorKind::NotFound=>{self.started=true; return Ok(None)},
            Err(e)=>return Err(e.to_string()),
        };
        let now=dispatch::now_ms();
        if now>=self.next_scan {
            maintain(file,seat,!self.started,now)?;
            self.started=true;
            self.next_scan=now.saturating_add(5000);
        } else if stamp.is_some() && self.stamp==stamp {return Ok(None)}
        let notification=take(file,seat)?;
        self.stamp=if notification.is_some(){None}else{stamp};
        Ok(notification)
    }
}

#[cfg(test)]
mod tests;
