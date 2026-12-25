//! Dispatches keep references and revisions, never a transcript or a copy of a Wiki page.
use super::{Wiki, MAX_FILE_BYTES};
use ring::digest::{digest, SHA256};
use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{self, Write};
use std::path::{Component, Path};

pub(super) fn revision(bytes: &[u8]) -> String {
    digest(&SHA256, bytes).as_ref().iter().map(|b| format!("{b:02x}")).collect()
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Evidence {
    pub status: String,
    pub query: Option<String>,
    pub page: Option<String>,
    pub hits: usize,
    pub revision: Option<String>,
    pub gap: Option<String>,
    pub checked_at_ms: u64,
}

impl Wiki {
    fn page_revision(&self, page: &str) -> Result<String, String> {
        let path = Path::new(page);
        if !path.starts_with("notes") || !page.ends_with(".md")
            || path.components().any(|c| !matches!(c, Component::Normal(_)))
        {
            return Err("依据必须是本库 notes/ 下的相对 .md 页".into());
        }
        let file = self.resolve_in_root(page)?;
        if file != self.root.join(path) || !file.is_file() {
            return Err("引用页必须是本库 notes/ 原文件".into());
        }
        let size = file.metadata().map_err(|e| e.to_string())?.len();
        if size > MAX_FILE_BYTES { return Err("引用页超出单页读取上限".into()); }
        let text = fs::read_to_string(file).map_err(|e| e.to_string())?;
        if text.trim().is_empty() { return Err("不能引用空页".into()); }
        Ok(revision(text.as_bytes()))
    }

    pub fn evidence(&self, page: Option<&str>, query: Option<&str>, gap: Option<&str>)
        -> Result<Evidence, String>
    {
        let mut result = Evidence {
            status: String::new(), query: query.map(String::from), page: page.map(String::from),
            hits: 0, revision: None, gap: None, checked_at_ms: crate::dispatch::now_ms(),
        };
        match (page, query) {
            (Some(path), None) => {
                result.revision = Some(self.page_revision(path)?);
                result.status = "read".into();
            }
            (None, Some(q)) if !q.trim().is_empty() => match self.search_hits(q) {
                Ok(hits) => {
                    result.hits = hits.len();
                    if let Some(first) = hits.first() {
                        result.status = "search".into();
                        result.page = Some(first.path.strip_prefix(&self.root)
                            .map_err(|_| "检索命中超出本库")?.to_string_lossy().into_owned());
                        result.revision = Some(first.revision.clone());
                    } else {
                        // The search is bounded: no match is not a claim about every Wiki page.
                        result.status = "no_match".into();
                    }
                }
                Err(_) => result.status = "unavailable".into(),
            },
            _ => return Err("必须二选一：--page notes/…md 或 --query 关键词".into()),
        }
        if result.revision.is_none() {
            result.gap = Some(gap.ok_or("本次检索无命中或库不可用；须用 --gap 写实际缺口")?.into());
        } else if gap.is_some() {
            return Err("已找到依据，不可填查无；改用 --page 指明适用页或调整检索词".into());
        }
        Ok(result)
    }

    /// Reuse only this order's previously observed revision. No new search or cross-order token.
    pub fn revalidate(&self, evidence: &Evidence) -> Result<(), String> {
        let page = evidence.page.as_deref().ok_or("缺口不能当成有效依据复用")?;
        let current = self.page_revision(page)?;
        if evidence.revision.as_deref() != Some(&current) {
            return Err("引用页已变，不能按旧依据复用".into());
        }
        Ok(())
    }

    /// A retry after the raw write and before the ledger rename must not produce a -2 draft.
    /// Publish a complete file without replacing an existing entry, including one from another writer.
    pub fn put_change(&self, key: &str, content: &str) -> Result<(String, bool), String> {
        let raw = self.root.join("raw");
        match fs::create_dir(&raw) {
            Err(e) if e.kind() != io::ErrorKind::AlreadyExists => return Err(format!("创建收件箱失败：{e}")),
            _ => {}
        }
        if !raw.is_dir() || raw.is_symlink() || raw.canonicalize().ok().as_ref() != Some(&raw) {
            return Err("raw 不是本库的真实收件箱目录".into());
        }
        let rel = format!("raw/tao-optimize-{key}.md");
        let target = self.root.join(&rel);
        let header = format!("---\ntype: note\nstatus: draft\nsource: tao-agent\nchange: {key}\n");
        let draft = format!("{header}date: {}\nbody_sha256: {}\n---\n\n{content}",
            crate::util::iso8601_now(), revision(content.as_bytes()));
        let tmp = raw.join(format!(".tao-{}-{}-{key}", std::process::id(), crate::dispatch::now_ms()));
        let mut file = fs::OpenOptions::new().create_new(true).write(true).open(&tmp)
            .map_err(|e| format!("创建草稿失败：{e}"))?;
        let write = file.write_all(draft.as_bytes()).and_then(|_| file.sync_all());
        let published = write.and_then(|_| fs::hard_link(&tmp, &target));
        let _ = fs::remove_file(&tmp);
        let duplicate = match published {
            Ok(()) => false,
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => true,
            Err(e) => return Err(format!("投递草稿失败：{e}")),
        };
        if target.is_symlink() || !target.is_file() { return Err("草稿目标异常".into()); }
        let saved = fs::read_to_string(&target).map_err(|e| format!("草稿回读失败：{e}"))?;
        let intact = saved.strip_prefix(&header).and_then(|s| s.split_once("\n---\n\n"))
            .is_some_and(|(meta, body)| meta.ends_with(&format!("\nbody_sha256: {}", revision(body.as_bytes()))));
        if !intact || (!duplicate && saved != draft) {
            return Err("草稿同名冲突或回读不符，未确认投递".into());
        }
        Ok((rel, duplicate))
    }
}

pub fn change_key(note: &str) -> String {
    let normalized = note.split_whitespace().collect::<Vec<_>>().join(" ");
    revision(normalized.as_bytes())
}
