//! 内置本地知识库（T-RUST-7）：WikiSearch / WikiRead / WikiRawPut 三工具的后端。
//!
//! 根目录默认 /share/llmwiki（--wiki-dir 覆盖）。检索只扫 `notes/`（关键词全命中
//! ＝AND，按命中数排序）；读页允许根目录内任意路径（防越界）；投递往 `raw/`
//! 收件箱写带 frontmatter 的草稿（type/date/source/title/tags），同名自动缀 -2/-3。

use std::path::{Path, PathBuf};

mod evidence;
pub use evidence::{change_key, Evidence};

struct SearchHit {
    path: PathBuf,
    score: usize,
    title: String,
    snippet: String,
    revision: String,
}

/// 默认知识库根目录（容器内挂载点）。
pub const DEFAULT_WIKI_DIR: &str = "/share/llmwiki";

const MAX_FILE_BYTES: u64 = 512 * 1024;
const MAX_SEARCH_FILES: usize = 2000;
const MAX_RESULTS: usize = 20;

pub struct Wiki {
    pub root: PathBuf,
}

impl Wiki {
    /// 显式 --wiki-dir 总是启用（缺失在调用时报错）；否则默认目录存在才启用。
    pub fn resolve(explicit: Option<&Path>) -> Option<Wiki> {
        match explicit {
            Some(p) => Some(Wiki { root: p.to_path_buf() }),
            None => {
                let d = Path::new(DEFAULT_WIKI_DIR);
                if d.is_dir() {
                    Some(Wiki { root: d.to_path_buf() })
                } else {
                    None
                }
            }
        }
    }

    /// 路径解析：相对路径按根目录拼；解析后必须仍在根目录内（防 `..`／绝对路径越界）。
    fn resolve_in_root(&self, sub: &str) -> Result<PathBuf, String> {
        let p = Path::new(sub);
        let joined = if p.is_absolute() {
            p.to_path_buf()
        } else {
            self.root.join(p)
        };
        // 词法清理（不要求文件存在，先拦 .. 越界）
        let mut stack: Vec<std::ffi::OsString> = Vec::new();
        for c in joined.components() {
            use std::path::Component;
            match c {
                Component::ParentDir => {
                    if stack.pop().is_none() {
                        return Err(format!("路径越界（超出知识库根目录）: {}", sub));
                    }
                }
                Component::CurDir => {}
                other => stack.push(other.as_os_str().to_os_string()),
            }
        }
        let cleaned: PathBuf = stack.iter().collect();
        let root_abs = std::fs::canonicalize(&self.root)
            .map_err(|e| format!("知识库根目录不可用 {}: {}", self.root.display(), e))?;
        let target = if cleaned.is_absolute() {
            cleaned
        } else {
            root_abs.join(cleaned)
        };
        let target_abs = std::fs::canonicalize(&target)
            .map_err(|_| format!("页面不存在: {}", sub))?;
        if !target_abs.starts_with(&root_abs) {
            return Err(format!("路径越界（超出知识库根目录）: {}", sub));
        }
        Ok(target_abs)
    }

    // Tool output and dispatch evidence must describe the same search, not parse each other's prose.
    fn search_hits(&self, query: &str) -> Result<Vec<SearchHit>, String> {
        let kws: Vec<String> = query
            .split_whitespace()
            .map(|s| s.to_lowercase())
            .collect();
        if kws.is_empty() {
            return Err("缺少检索关键词（query）".to_string());
        }
        let notes = self.root.join("notes");
        if !notes.is_dir() || notes.is_symlink() {
            return Err(format!("知识库 notes 目录不可用: {}", notes.display()));
        }
        let mut files = Vec::new();
        collect_md(&notes, 0, &mut files);
        files.truncate(MAX_SEARCH_FILES);
        let mut hits = Vec::new();
        for f in files {
            let Ok(content) = std::fs::read_to_string(&f) else {
                continue;
            };
            let lower = content.to_lowercase();
            let mut total = 0usize;
            let mut first_pos: Option<usize> = None;
            let mut all = true;
            for kw in &kws {
                let count = lower.matches(kw.as_str()).count();
                if count == 0 {
                    all = false;
                    break;
                }
                total += count;
                if first_pos.is_none() {
                    if let Some(pos) = lower.find(kw.as_str()) {
                        first_pos = Some(pos);
                    }
                }
            }
            if !all {
                continue;
            }
            let title = content
                .lines()
                .find(|l| l.trim_start().starts_with("# "))
                .map(|l| l.trim_start_matches('#').trim().to_string())
                .unwrap_or_else(|| {
                    f.file_stem()
                        .map(|s| s.to_string_lossy().to_string())
                        .unwrap_or_default()
                });
            let snippet = first_pos
                .map(|pos| {
                    // 防止切在多字节字符中间
                    let mut s = pos.min(content.len()).saturating_sub(30);
                    while s > 0 && !content.is_char_boundary(s) {
                        s -= 1;
                    }
                    let mut e = (pos + 70).min(content.len());
                    while e < content.len() && !content.is_char_boundary(e) {
                        e += 1;
                    }
                    content[s..e].replace('\n', " ")
                })
                .unwrap_or_default();
            hits.push(SearchHit {
                path: f, score: total, title, snippet,
                revision: evidence::revision(content.as_bytes()),
            });
        }
        hits.sort_by(|a, b| b.score.cmp(&a.score).then(a.path.cmp(&b.path)));
        Ok(hits)
    }

    /// WikiSearch：关键词全命中（AND，大小写不敏感），按总命中数排序取前 20。
    pub fn search(&self, query: &str) -> Result<String, String> {
        let mut hits = self.search_hits(query)?;
        if hits.is_empty() {
            return Ok(format!("（无命中：{}）", query));
        }
        let total = hits.len();
        hits.truncate(MAX_RESULTS);
        let mut out = format!("{} 个命中（关键词「{}」，AND 全命中）\n", total, query);
        for SearchHit { path: f, score, title, snippet, .. } in &hits {
            let rel = f
                .strip_prefix(&self.root)
                .map(|p| p.to_string_lossy().to_string())
                .unwrap_or_else(|_| f.to_string_lossy().to_string());
            out.push_str(&format!(
                "- {}（{}）{}｜{}…\n",
                rel,
                score,
                title,
                snippet
            ));
        }
        if total > MAX_RESULTS {
            out.push_str(&format!("…[共 {} 个，只列前 {}]\n", total, MAX_RESULTS));
        }
        Ok(out)
    }

    /// WikiRead：读根目录内页面（相对或绝对均可，越界拒绝）；缺 .md 后缀自动补试。
    pub fn read_page(&self, sub: &str) -> Result<String, String> {
        if sub.trim().is_empty() {
            return Err("缺少页面路径（path）".to_string());
        }
        let target = match self.resolve_in_root(sub) {
            Ok(p) => p,
            Err(e) => {
                // 无后缀时补试 .md
                if !sub.ends_with(".md") {
                    let with_md = format!("{}.md", sub);
                    if let Ok(p2) = self.resolve_in_root(&with_md) {
                        return self.read_file(p2, sub);
                    }
                }
                return Err(e);
            }
        };
        if target.is_dir() {
            return Err(format!("{} 是目录，不是页面", sub));
        }
        self.read_file(target, sub)
    }

    fn read_file(&self, path: PathBuf, orig: &str) -> Result<String, String> {
        let meta = std::fs::metadata(&path).map_err(|e| format!("读页失败 {}: {}", orig, e))?;
        if meta.len() > MAX_FILE_BYTES {
            return Err(format!(
                "页面 {} 字节，超过单次读上限 {}；请改用 Read 工具分页读",
                meta.len(),
                MAX_FILE_BYTES
            ));
        }
        let content = std::fs::read_to_string(&path)
            .map_err(|e| format!("读页失败 {}: {}", orig, e))?;
        let shown: String = if content.chars().count() > 60_000 {
            let t: String = content.chars().take(60_000).collect();
            format!("{}\n…[已截断至 6 万字符，原 {} 字符]", t, content.chars().count())
        } else {
            content
        };
        Ok(format!("（{}）\n{}", path.display(), shown))
    }

    /// WikiRawPut：往 raw/ 收件箱投一条带 frontmatter 的草稿；同名自动缀 -2/-3。
    pub fn raw_put(
        &self,
        content: &str,
        title: Option<&str>,
        filename: Option<&str>,
        doc_type: &str,
        tags: &[String],
    ) -> Result<String, String> {
        if content.trim().is_empty() {
            return Err("草稿内容为空（content）".to_string());
        }
        let raw_dir = self.root.join("raw");
        std::fs::create_dir_all(&raw_dir)
            .map_err(|e| format!("建 raw 目录失败 {}: {}", raw_dir.display(), e))?;

        // 文件名：显式给的一律再消毒（去路径成分）；默认 YYYYMMDD-<标题或 tao>.md
        let base = match filename {
            Some(f) => {
                let stem = Path::new(f)
                    .file_name()
                    .map(|s| s.to_string_lossy().to_string())
                    .ok_or("文件名非法")?;
                if stem.starts_with('.') {
                    return Err("文件名不许以点开头".to_string());
                }
                stem
            }
            None => {
                let slug = title
                    .map(|t| slugify(t))
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| "tao".to_string());
                format!("{}-{}", crate::util::tag_now()[..8].to_string(), slug)
            }
        };
        let base = if base.ends_with(".md") {
            base
        } else {
            format!("{}.md", base)
        };

        let mut fm = String::from("---\n");
        fm.push_str(&format!("type: {}\n", doc_type));
        if let Some(t) = title {
            fm.push_str(&format!("title: {}\n", t));
        }
        fm.push_str(&format!("date: {}\n", crate::util::iso8601_now()));
        fm.push_str("source: tao-agent\n");
        if !tags.is_empty() {
            fm.push_str(&format!("tags: [{}]\n", tags.join(", ")));
        }
        fm.push_str("---\n\n");
        let body = format!("{}{}\n", fm, content);

        // 同名自动缀 -2、-3…
        let mut target = raw_dir.join(&base);
        let stem = base.trim_end_matches(".md").to_string();
        let mut n = 2;
        while target.exists() {
            target = raw_dir.join(format!("{}-{}.md", stem, n));
            n += 1;
        }
        std::fs::write(&target, &body)
            .map_err(|e| format!("写草稿失败 {}: {}", target.display(), e))?;
        Ok(format!(
            "已投递知识库收件箱 {}（{} 字节，{} 行）",
            target.display(),
            body.len(),
            body.lines().count()
        ))
    }
}

/// 文件名 slug：字母数字、连字符、下划线与常用 CJK 保留，其余压成 -。
fn slugify(s: &str) -> String {
    let mut out = String::new();
    for c in s.chars() {
        if c.is_ascii_alphanumeric() || c == '-' || c == '_' || ('\u{4E00}'..='\u{9FFF}').contains(&c) {
            out.push(c);
        } else if !out.ends_with('-') {
            out.push('-');
        }
    }
    out.trim_matches('-').to_string()
}

/// 递归收集 notes 下的 .md 文件（限深 4 层）。
fn collect_md(dir: &Path, depth: usize, out: &mut Vec<PathBuf>) {
    if depth > 4 || out.len() >= MAX_SEARCH_FILES {
        return;
    }
    let Ok(rd) = std::fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<PathBuf> = rd.filter_map(|e| e.ok()).map(|e| e.path()).collect();
    entries.sort();
    for p in entries {
        if out.len() >= MAX_SEARCH_FILES { break; }
        if p.is_symlink() { continue; }
        if p.is_dir() {
            collect_md(&p, depth + 1, out);
        } else if p.is_file() && p.extension().map(|e| e == "md").unwrap_or(false) {
            out.push(p);
        }
    }
}

// ---------- 工具执行入口（tools.rs 分发到这里） ----------

pub fn wiki_search(input: &serde_json::Value, wiki: &Wiki) -> Result<String, String> {
    let q = input
        .get("query")
        .and_then(|v| v.as_str())
        .ok_or("缺少字符串参数 query")?;
    wiki.search(q)
}

pub fn wiki_read(input: &serde_json::Value, wiki: &Wiki) -> Result<String, String> {
    let p = input
        .get("path")
        .and_then(|v| v.as_str())
        .ok_or("缺少字符串参数 path")?;
    wiki.read_page(p)
}

pub fn wiki_raw_put(input: &serde_json::Value, wiki: &Wiki) -> Result<String, String> {
    if matches!(std::env::var("TAO_AGENT_SEAT").ok().as_deref().and_then(crate::seats::parse_seat_id),
        Some((_, crate::seats::SeatClass::Footman, _))) {
        return Err("执行席把证据和建议交回，由任务负责人复盘投递".into());
    }
    let content = input
        .get("content")
        .and_then(|v| v.as_str())
        .ok_or("缺少字符串参数 content")?;
    let title = input.get("title").and_then(|v| v.as_str());
    let filename = input.get("filename").and_then(|v| v.as_str());
    let doc_type = input
        .get("type")
        .and_then(|v| v.as_str())
        .unwrap_or("note");
    let tags: Vec<String> = match input.get("tags") {
        Some(serde_json::Value::Array(a)) => a
            .iter()
            .filter_map(|v| v.as_str().map(|s| s.to_string()))
            .collect(),
        Some(serde_json::Value::String(s)) => s
            .split([',', '，'])
            .map(|t| t.trim().to_string())
            .filter(|t| !t.is_empty())
            .collect(),
        _ => Vec::new(),
    };
    wiki.raw_put(content, title, filename, doc_type, &tags)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn mkwiki(tag: &str) -> (PathBuf, Wiki) {
        let root = std::env::temp_dir().join(format!("tao-wiki-{}-{}", tag, std::process::id()));
        std::fs::create_dir_all(root.join("notes")).unwrap();
        std::fs::create_dir_all(root.join("raw")).unwrap();
        std::fs::write(
            root.join("notes/水电费单.md"),
            "# 水电费单流程\n\n每月抄水电表，费用走报销单。附注：水电 抄表 周期。\n",
        )
        .unwrap();
        std::fs::create_dir_all(root.join("notes/sub")).unwrap();
        std::fs::write(
            root.join("notes/sub/报销.md"),
            "# 报销流程\n\n报销要贴发票。与水电无关的内容不写。\n",
        )
        .unwrap();
        std::fs::write(root.join("notes/游戏页.md"), "# 游戏\n\n与工作无关。\n").unwrap();
        let w = Wiki { root: root.clone() };
        (root, w)
    }

    #[test]
    fn test_search_and_logic_and_ranking() {
        let (root, w) = mkwiki("s");
        // AND 全命中：两词都只在水电费单页 → 唯一命中
        let r = w.search("水电 抄表").unwrap();
        assert!(r.contains("水电费单.md"), "got: {}", r);
        assert!(!r.contains("报销.md"));
        assert!(r.contains("个命中"));
        // 大小写不敏感
        let r = w.search("报销").unwrap();
        assert!(r.contains("报销.md"));
        // 零命中
        let r = w.search("不存在的词组").unwrap();
        assert!(r.contains("无命中"));
        // 空关键词报错
        assert!(w.search("   ").is_err());
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn test_read_page_and_traversal_guard() {
        let (root, w) = mkwiki("r");
        let r = w.read_page("notes/水电费单.md").unwrap();
        assert!(r.contains("水电费单流程"));
        // 缺 .md 后缀自动补试
        let r = w.read_page("notes/sub/报销").unwrap();
        assert!(r.contains("报销流程"));
        // 越界拒绝：.. 逃出根目录
        std::fs::write(root.parent().unwrap().join("outside.txt"), "secret").unwrap();
        let e = w.read_page("../outside.txt").unwrap_err();
        assert!(e.contains("越界") || e.contains("不存在"), "got: {}", e);
        // 绝对路径在根外
        let e = w.read_page("/etc/passwd").unwrap_err();
        assert!(e.contains("越界") || e.contains("不存在"), "got: {}", e);
        // 目录拒绝
        assert!(w.read_page("notes").is_err());
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn test_raw_put_frontmatter_and_uniquify() {
        let (root, w) = mkwiki("p");
        let r = w
            .raw_put(
                "今天踩到一个坑。",
                Some("坑：缓存失效"),
                Some("20261213-坑"),
                "note",
                &["坑".to_string(), "缓存".to_string()],
            )
            .unwrap();
        assert!(r.contains("已投递"));
        let p = root.join("raw/20261213-坑.md");
        let text = std::fs::read_to_string(&p).unwrap();
        assert!(text.starts_with("---\n"));
        assert!(text.contains("type: note"));
        assert!(text.contains("title: 坑：缓存失效"));
        assert!(text.contains("date: 20"));
        assert!(text.contains("source: tao-agent"));
        assert!(text.contains("tags: [坑, 缓存]"));
        assert!(text.contains("今天踩到一个坑。"));
        // 同名再投 → 自动 -2
        w.raw_put("第二条", Some("坑：缓存失效"), Some("20261213-坑"), "note", &[])
            .unwrap();
        assert!(root.join("raw/20261213-坑-2.md").exists());
        // 文件名带路径成分 → 只取文件名部分（不逃目录）
        w.raw_put("第三条", None, Some("../../evil.md"), "note", &[]).unwrap();
        assert!(root.join("raw/evil.md").exists());
        assert!(!root.parent().unwrap().join("evil.md").exists());
        // 空内容拒绝
        assert!(w.raw_put("  ", None, None, "note", &[]).is_err());
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn test_tool_entry_dispatch() {
        let (root, w) = mkwiki("d");
        let r = wiki_search(&json!({"query": "报销"}), &w).unwrap();
        assert!(r.contains("报销.md"));
        let r = wiki_read(&json!({"path": "notes/游戏页"}), &w).unwrap();
        assert!(r.contains("与工作无关"));
        let r = wiki_raw_put(
            &json!({"content": "草稿", "title": "某标题", "tags": "a,b"}),
            &w,
        )
        .unwrap();
        assert!(r.contains("已投递"));
        let r = wiki_search(&json!({}), &w).unwrap_err();
        assert!(r.contains("query"));
        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn test_slugify() {
        assert_eq!(slugify("坑：缓存 失效!"), "坑-缓存-失效");
        assert_eq!(slugify("abc-def_1"), "abc-def_1");
        assert_eq!(slugify("///"), "");
    }

    #[test]
    fn test_default_wiki_dir_pinned_to_share_llmwiki() {
        // T-RUST-8 钉死：三工具默认根目录必须指沙箱知识库 /share/llmwiki
        //（notes 检索、raw 投递、_meta/ 脚本同库），改错地方这把锁先红。
        assert_eq!(DEFAULT_WIKI_DIR, "/share/llmwiki");
    }
}
