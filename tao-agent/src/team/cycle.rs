//! Evidence lives on the existing locked dispatch entry. A missing cycle means a pre-loop order.
use super::{arg, bound, is_cap, optional, Flags};
use crate::dispatch::{self, Entry, Registry};
use crate::seats::SeatsDoc;
use crate::wiki::{self, Evidence, Wiki};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

mod guards;
use guards::{Escalation, Retry};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Cycle {
    pub mode: String,
    reason: Option<String>,
    complexity: String,
    pub reviewer: String,
    #[serde(default)]
    seats_file: Option<PathBuf>,
    #[serde(default)]
    author_people: Vec<String>,
    #[serde(default)]
    pub retry: Retry,
    #[serde(default)]
    pub escalation: Option<Escalation>,
    wiki_root: PathBuf,
    pub think: Think,
    pub act: Option<Act>,
    pub review: Option<Review>,
    pub optimize: Option<Optimization>,
    history: Vec<Attempt>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Think {
    pub goal: String,
    pub tradeoff: String,
    pub wiki: Evidence,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Act {
    actor: String,
    round: u32,
    at_ms: u64,
    blocked: bool,
    pub note: String,
    pub evidence: String,
    pub deviation: String,
    pub suggestion: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Review {
    actor: String,
    round: u32,
    at_ms: u64,
    verdict: String,
    note: String,
    self_check: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct Attempt {
    round: u32,
    #[serde(default)]
    retry: Retry,
    #[serde(default)]
    escalation: Option<Escalation>,
    think: Think,
    act: Option<Act>,
    status: String,
    last_note: String,
    receipt_path: Option<String>,
    review: Review,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Optimization {
    actor: String,
    round: u32,
    at_ms: u64,
    judgment: String,
    action: String,
    kind: String,
    note: String,
    raw_path: Option<String>,
    duplicate: bool,
    raw_error: Option<String>,
}

// Reject missing/stock answers. Applicability and the quality of a test remain the reviewer's job.
fn fact(flags: &Flags, k: &str) -> Result<String, String> {
    let text = arg(flags, k)?;
    let words: String = text.chars().filter(|c| c.is_alphanumeric()).collect();
    if words.chars().count() < 2 || words.chars().all(|c| words.starts_with(c))
        || matches!(words.to_lowercase().as_str(),
            "na"|"none"|"null"|"todo"|"tbd"|"ok"|"done"|"test"|"无"|"暂无"|"无新增"|"同上"|
            "略"|"待补"|"待定"|"待核"|"不适用"|"已查"|"已查库"|"已验证"|"已完成"|"按流程"|
            "复用"|"有效"|"通过"|"查无"|"无命中"|"无结果"|"未验证"|"无建议"|"无偏差")
    {
        return Err(format!("--{k} 需提供具体事实，不能用占位词"));
    }
    Ok(text.to_string())
}

fn wiki_for(flags: &Flags) -> Result<Wiki, String> {
    let dir = optional(flags, "wiki-dir").unwrap_or(wiki::DEFAULT_WIKI_DIR);
    let path = std::path::absolute(dir).map_err(|e| e.to_string())?;
    let root = match path.canonicalize() {
        Ok(root) => root,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => path,
        Err(e) => return Err(format!("知识库路径异常：{e}")),
    };
    Ok(Wiki { root })
}

fn lookup(wiki: &Wiki, flags: &Flags) -> Result<Evidence, String> {
    let gap = flags.contains_key("gap").then(|| fact(flags, "gap")).transpose()?;
    let query = optional(flags, "query");
    if query.is_some_and(|s| !s.chars().any(char::is_alphanumeric)
        || matches!(s.to_lowercase().as_str(), "na"|"n/a"|"none"|"todo"|"无"|"无命中"|"查无")) {
        return Err("--query 需写实际关键词".into());
    }
    wiki.evidence(optional(flags, "page"), query, gap.as_deref())
}

impl Cycle {
    pub fn start(flags: &Flags, actor: &str, doc: &SeatsDoc, direct: bool) -> Result<Self, String> {
        let (reason, complexity, reviewer) = if direct {
            if !is_cap(actor) || flags.contains_key("to") {
                return Err("亲办限队长本人，不可指定接单席".into());
            }
            let reason = fact(flags, "reason")?;
            let complexity = arg(flags, "complexity")?;
            let reviewer = match complexity {
                "simple" => optional(flags, "reviewer").unwrap_or(actor),
                "complex" => arg(flags, "reviewer")?,
                _ => return Err("亲办须标明 --complexity simple|complex".into()),
            };
            if !is_cap(reviewer) || (reviewer == actor && complexity != "simple") {
                return Err("复杂亲办须指定非作者队长验收".into());
            }
            (Some(reason), complexity, reviewer)
        } else {
            if flags.contains_key("reviewer") || flags.contains_key("reason") {
                return Err("派单由发单席验收，亲办请使用 direct".into());
            }
            let level = optional(flags, "complexity").unwrap_or("complex");
            if !matches!(level, "simple"|"complex") { return Err("复杂度无效".into()); }
            (None, level, actor)
        };
        let wiki = wiki_for(flags)?;
        let think = Think {
            goal: fact(flags, "goal")?, tradeoff: fact(flags, "tradeoff")?,
            wiki: lookup(&wiki, flags)?,
        };
        let executor = if direct { actor } else { arg(flags, "to")? };
        let mut cycle = Self {
            seats_file: Some(guards::seats_path(flags)?), author_people: Vec::new(),
            retry: Retry::parse(flags, None)?, escalation: None,
            mode: if direct { "direct" } else { "assign" }.into(),
            reason, complexity: complexity.into(), reviewer: reviewer.into(), wiki_root: wiki.root,
            think, act: None, review: None, optimize: None, history: Vec::new(),
        };
        cycle.capture(doc, executor);
        cycle.independent(doc, executor)?;
        Ok(cycle)
    }

    // CLI invocations outside a running engine can omit --wiki-dir on subsequent transitions.
    // A different explicitly configured instance, or a retargeted symlink, is never equivalent.
    fn wiki(&self, flags: &Flags) -> Result<Wiki, String> {
        if (flags.contains_key("wiki-dir") && wiki_for(flags)?.root != self.wiki_root)
            || self.wiki_root.canonicalize().is_ok_and(|p| p != self.wiki_root)
        {
            return Err("工单与当前 Wiki 不属于同一实例".into());
        }
        Ok(Wiki { root: self.wiki_root.clone() })
    }

    pub fn record_act(&mut self, actor: &str, flags: &Flags, round: u32, blocked: bool) -> Result<(), String> {
        self.remember_author(actor, flags)?;
        self.act = Some(Act {
            actor: actor.into(), round, at_ms: dispatch::now_ms(), blocked,
            note: arg(flags, "note")?.into(), evidence: fact(flags, "evidence")?,
            deviation: arg(flags, "deviation")?.into(), suggestion: arg(flags, "suggestion")?.into(),
        });
        Ok(())
    }

    pub fn verdict(&mut self, actor: &str, flags: &Flags, round: u32, op: &str) -> Result<(), String> {
        let self_check = op == "approve" && self.act.as_ref().is_some_and(|a| a.actor == actor);
        if op == "approve" && (actor != self.reviewer || (self_check && self.complexity != "simple")
            || !self.act.as_ref().is_some_and(|a| a.round == round && !a.blocked))
        {
            return Err("本轮无可通过回执或验收人不符合要求".into());
        }
        if op == "approve" { self.check_approval(flags)?; }
        self.review = Some(Review {
            actor: actor.into(), round, at_ms: dispatch::now_ms(), verdict: op.into(),
            note: fact(flags, "note")?, self_check,
        });
        Ok(())
    }

    pub fn retry(&mut self, flags: &Flags, status: &str, last_note: &str, path: Option<String>)
        -> Result<(), String>
    {
        let wiki = self.wiki(flags)?;
        let next_retry = self.next_retry(flags)?;
        let mut next = self.think.clone();
        if ["query", "page", "gap"].iter().any(|k| flags.contains_key(*k)) {
            next.wiki = lookup(&wiki, flags)?;
            next.tradeoff = fact(flags, "tradeoff")?;
        } else {
            wiki.revalidate(&next.wiki).map_err(|e| format!("{e}；须补 --page 或 --query 及 --tradeoff"))?;
            next.wiki.checked_at_ms = dispatch::now_ms();
            if flags.contains_key("tradeoff") { next.tradeoff = fact(flags, "tradeoff")?; }
        }
        let review = self.review.take().ok_or("缺少退回依据")?;
        self.history.push(Attempt {
            retry: std::mem::replace(&mut self.retry, next_retry),
            escalation: self.escalation.take(),
            round: review.round, think: std::mem::replace(&mut self.think, next),
            act: self.act.take(), status: status.into(), last_note: last_note.into(),
            receipt_path: path, review,
        });
        Ok(())
    }

    fn prepare(&self, flags: &Flags, actor: &str, round: u32) -> Result<Optimization, String> {
        let review = self.review.as_ref().filter(|v| v.round == round).ok_or("本轮未验收或停试")?;
        let kind = arg(flags, "kind")?;
        let item = Optimization {
            actor: actor.into(), round, at_ms: dispatch::now_ms(), kind: kind.into(),
            judgment: fact(flags, "judgment")?, action: fact(flags, "action")?, note: fact(flags, "note")?,
            raw_path: None, duplicate: false, raw_error: None,
        };
        if item.judgment == item.action { return Err("请分别复盘原判断和行动结果".into()); }
        let wiki = self.wiki(flags)?;
        match kind {
            "reuse" if review.verdict == "approve" => wiki.revalidate(&self.think.wiki)?,
            "reuse" => return Err("停试不能记为有效复用".into()),
            "unverified" => {},
            "add" | "correct" | "supplement" | "simplify" | "retire" => {
                if self.act.is_none() { return Err("无实测回执，结论只能标待核".into()); }
            }
            _ => return Err("--kind 须为 add|correct|supplement|simplify|retire|reuse|unverified".into()),
        }
        if let Some(held) = &self.optimize {
            if held.kind != item.kind || held.note != item.note || held.judgment != item.judgment || held.action != item.action {
                return Err("已有待投建议，修复收件箱后请原样重试，不可改判绕过投递".into());
            }
            return Ok(held.clone());
        }
        Ok(item)
    }

    fn draft(&self, id: &str, item: &Optimization) -> String {
        let basis = &self.think.wiki;
        let act = self.act.as_ref().expect("prepared change has an act");
        let review = self.review.as_ref().expect("prepared change has a verdict");
        format!("# Tao 改进建议（{}，待分拣）\n\n{}\n\n来源：{} 第{}轮，负责人 {}\n\n目标：{}\n\n依据：{}；检索：{}；缺口：{}\n\n原取舍：{}\n\n实测：{}；偏差：{}\n\n验收或停试：{} / {}\n\n判断复盘：{}\n\n行动复盘：{}\n",
            item.kind, item.note, id, item.round, item.actor, self.think.goal,
            basis.page.as_deref().unwrap_or("无适用页"), basis.query.as_deref().unwrap_or("指定页"),
            basis.gap.as_deref().unwrap_or("无"), self.think.tradeoff, act.evidence, act.deviation,
            review.verdict, review.note, item.judgment, item.action)
    }
}

fn cycle(e: &Entry) -> &Cycle {
    e.team.as_ref().unwrap().cycle.as_ref().unwrap()
}

/// Called under the dispatch sidecar lock. Persist intent before publishing; retrying the same
/// command after a crash either finds the verified draft or publishes it exactly once.
pub fn finish(file: &Path, reg: &mut Registry, idx: usize, flags: &Flags, actor: &str) -> Result<(), String> {
    let e = &reg.dispatches[idx];
    if e.from != actor || e.state != "optimize" || e.team.as_ref().and_then(|w| w.cycle.as_ref()).is_none() {
        return Err("仅原发单席可复盘本轮已验收或已停试的新单".into());
    }
    let c = cycle(e);
    let mut item = c.prepare(flags, actor, e.requeues + 1)?;
    let stopped = c.review.as_ref().unwrap().verdict == "stop";
    if !matches!(item.kind.as_str(), "reuse" | "unverified") {
        let key = wiki::change_key(&item.note);
        // A previously delivered draft may already have been moved by triage. Do not repost it.
        let prior = reg.dispatches.iter().filter_map(|d| d.team.as_ref()?.cycle.as_ref())
            .filter(|other| other.wiki_root == c.wiki_root)
            .filter_map(|other| other.optimize.as_ref())
            .find_map(|old| old.raw_path.as_ref().filter(|_| wiki::change_key(&old.note) == key).cloned());
        if let Some(path) = prior {
            item.raw_path = Some(path);
            item.duplicate = true;
            item.raw_error = None;
        } else {
            let wiki = c.wiki(flags)?;
            let draft = c.draft(&e.id, &item);
            let wf = reg.dispatches[idx].team.as_mut().unwrap();
            wf.pending = false;
            wf.cycle.as_mut().unwrap().optimize = Some(item.clone());
            dispatch::save(file, reg)?;
            match wiki.put_change(&key, &draft) {
                Ok((path, duplicate)) => {
                    item.raw_path = Some(path);
                    item.duplicate = duplicate;
                    item.raw_error = None;
                }
                Err(err) => {
                    item.raw_error = Some(err.clone());
                    reg.dispatches[idx].team.as_mut().unwrap().cycle.as_mut().unwrap().optimize = Some(item);
                    dispatch::save(file, reg)?;
                    return Err(format!("{err}；仍待复盘，未销号"));
                }
            }
        }
    }
    let e = &mut reg.dispatches[idx];
    e.state = if stopped { "failed" } else if item.kind == "unverified" { "unverified" } else { "approved" }.into();
    e.notes.push(format!("{} {actor} optimize #{}: {}", dispatch::now_ms(), item.round, item.kind));
    let wf = e.team.as_mut().unwrap();
    wf.pending = false;
    wf.note = item.note.clone();
    wf.cycle.as_mut().unwrap().optimize = Some(item);
    Ok(())
}
