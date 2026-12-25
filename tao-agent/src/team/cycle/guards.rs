//! A retry is identified by the problem and the attempted method, not by the order's age.
use super::{arg, bound, fact, Cycle, Flags, SeatsDoc};
use crate::seats;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Retry {
    pub issue: String,
    pub method: String,
    pub change: Option<String>,
}

impl Default for Retry {
    fn default() -> Self {
        Self { issue: "main".into(), method: "default".into(), change: None }
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Escalation {
    pub issue: String,
    pub rounds: Vec<u32>,
    pub message: String,
    pub reason: String,
}

impl Retry {
    pub fn parse(flags: &Flags, previous: Option<&Self>) -> Result<Self, String> {
        let mut next = previous.cloned().unwrap_or_default();
        next.change = None;
        for (key, value) in [("issue", &mut next.issue), ("method", &mut next.method)] {
            if flags.contains_key(key) {
                let id = arg(flags, key)?.split_whitespace().collect::<String>().to_lowercase();
                if id.len() > 160 || !id.chars().any(char::is_alphanumeric) {
                    return Err(format!("--{key} 需要可辨识的短标识"));
                }
                *value = id;
            }
        }
        if previous.is_some_and(|old| old.issue != next.issue || old.method != next.method) {
            let change = fact(flags, "change")?;
            if matches!(change.as_str(), "重试" | "同法重试" | "原方法" | "未变化" | "无变化" | "再试一次") {
                return Err("--change 需说明新问题或新方法的实质差异".into());
            }
            next.change = Some(change);
        } else if flags.contains_key("change") {
            return Err("--change 仅用于 return 明确更换下一轮 --issue 或 --method".into());
        }
        Ok(next)
    }
}

pub(super) fn seats_path(flags: &Flags) -> Result<PathBuf, String> {
    let path = flags.get("seats-file").map(String::as_str).unwrap_or(seats::DEFAULT_SEATS_FILE);
    std::fs::canonicalize(path).map_err(|e| format!("无法确认绑定表：{e}"))
}

fn person<'a>(doc: &'a SeatsDoc, seat: &str) -> Option<&'a str> {
    seats::binding_for(doc, seat).map(|b| b.person.trim()).filter(|p| !p.is_empty())
}

impl Cycle {
    // Only called for a block or rejection/return. A timeout or interrupted round without
    // an actual receipt has no Act and is not evidence of failure. Count each round once.
    fn failures(&self, issue: &str) -> Vec<(u32, &str)> {
        self.history.iter().filter(|h| h.retry.issue == issue && h.act.is_some())
            .map(|h| (h.round, h.retry.method.as_str()))
            .chain(self.act.iter().filter(|_| self.retry.issue == issue)
                .map(|a| (a.round, self.retry.method.as_str())))
            .collect()
    }

    pub fn mark_failure(&mut self, reason: &str) -> bool {
        let rounds: Vec<_> = self.failures(&self.retry.issue).iter().map(|f| f.0).collect();
        if rounds.len() < 3 { return false; }
        let message = format!("问题 {} 已至少三次失败（第 {:?} 轮），停止同法重试，整理证据报 J；用 stop 停试后 optimize 复盘，未验证标 unverified。",
            self.retry.issue, rounds);
        self.escalation = Some(Escalation { issue: self.retry.issue.clone(), rounds, message, reason: reason.into() });
        true
    }

    pub(super) fn next_retry(&self, flags: &Flags) -> Result<Retry, String> {
        let next = Retry::parse(flags, Some(&self.retry))?;
        let failed = self.failures(&next.issue);
        if failed.len() >= 3 && failed.iter().any(|(_, method)| *method == next.method) {
            return Err(format!("问题 {} 已三次失败，不得再用已失败的方法 {}。整理证据报 J；stop 停试后用 optimize 复盘。",
                next.issue, next.method));
        }
        Ok(next)
    }

    fn bindings(&self, flags: &Flags) -> Result<SeatsDoc, String> {
        let path = match &self.seats_file {
            Some(path) if flags.contains_key("seats-file") && &seats_path(flags)? != path => {
                return Err("无法用其他绑定表替代本单绑定表".into());
            }
            Some(path) => path.clone(),
            None => seats_path(flags)?, // early loop records predate seats_file
        };
        seats::load(&path)
    }

    pub(super) fn capture(&mut self, doc: &SeatsDoc, executor: &str) {
        if let Some(person) = person(doc, executor) {
            if !self.author_people.iter().any(|known| known == person) {
                self.author_people.push(person.to_owned());
            }
        }
    }

    // Keep the people observed at assignment, acceptance and submission even if the two
    // seats have entirely swapped bindings by the time the approval command arrives.
    pub fn remember_author(&mut self, executor: &str, flags: &Flags) -> Result<(), String> {
        if self.seats_file.is_none() && !flags.contains_key("seats-file") { return Ok(()); }
        let doc = self.bindings(flags)?;
        bound(&doc, executor)?;
        self.capture(&doc, executor);
        Ok(())
    }

    pub(super) fn independent(&self, doc: &SeatsDoc, executor: &str) -> Result<(), String> {
        bound(doc, executor)?;
        bound(doc, &self.reviewer)?;
        if self.mode == "direct" && self.complexity == "simple" && self.reviewer == executor {
            return Ok(());
        }
        let conflict = person(doc, &self.reviewer).is_some_and(|reviewer| {
            person(doc, executor) == Some(reviewer) || self.author_people.iter().any(|p| p == reviewer)
        });
        if self.reviewer == executor || conflict {
            return Err("验收人与当前或原作者相同，不能独立通过".into());
        }
        Ok(())
    }

    pub(super) fn check_approval(&self, flags: &Flags) -> Result<(), String> {
        let executor = &self.act.as_ref().ok_or("本轮未交回执")?.actor;
        self.independent(&self.bindings(flags)?, executor)
    }
}
