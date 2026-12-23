//! Skill 加载器：扫描 `--skills-dir` 下 `*/SKILL.md`，解析 frontmatter 的
//! `name` / `description`，拼系统提示词清单；`Skill` 工具按名读取完整内容。

use serde_json::Value;
use std::path::{Path, PathBuf};

pub struct SkillEntry {
    pub name: String,
    pub description: String,
    pub path: PathBuf,
    /// 装配来源目录（/skills 只读视图与 seats skills 干跑都亮它）
    pub source: PathBuf,
}

pub struct SkillLoader {
    pub entries: Vec<SkillEntry>,
}

impl SkillLoader {
    /// 扫描 skills 根目录下的每个一级子目录里的 SKILL.md。
    pub fn load(dir: &Path) -> SkillLoader {
        SkillLoader::load_many(&[dir.to_path_buf()])
    }

    /// 多目录合并装配（T-RUST-9 两类技能：职能目录在前＝同名技能职能优先；
    /// 目录不存在＝跳过，不报错）。给的目录两种形都认：
    /// ①容器形（目录下若干 `<技能名>/SKILL.md`）；②技能形（目录本身就是技能，
    /// `SKILL.md` 直接在里面——tao-skills 的 captain/footman 即此形）。
    pub fn load_many(dirs: &[PathBuf]) -> SkillLoader {
        let mut entries: Vec<SkillEntry> = Vec::new();
        let mut seen: Vec<String> = Vec::new();
        // 读一个「技能目录」并按需收录（同名先到先得）
        fn take_skill(
            d: &Path,
            source: &Path,
            entries: &mut Vec<SkillEntry>,
            seen: &mut Vec<String>,
        ) {
            let skill_md = d.join("SKILL.md");
            let Ok(content) = std::fs::read_to_string(&skill_md) else {
                return;
            };
            let (name, description) = parse_frontmatter(&content);
            let name = name.unwrap_or_else(|| {
                d.file_name()
                    .map(|s| s.to_string_lossy().to_string())
                    .unwrap_or_else(|| "unknown".to_string())
            });
            if seen.contains(&name) {
                return;
            }
            seen.push(name.clone());
            entries.push(SkillEntry {
                name,
                description: description.unwrap_or_default(),
                path: skill_md,
                source: source.to_path_buf(),
            });
        }
        for dir in dirs {
            let Ok(rd) = std::fs::read_dir(dir) else {
                continue;
            };
            let mut subdirs: Vec<PathBuf> = rd
                .filter_map(|e| e.ok())
                .map(|e| e.path())
                .filter(|p| p.is_dir())
                .collect();
            subdirs.sort();
            for d in subdirs {
                take_skill(&d, dir, &mut entries, &mut seen);
            }
            // ②技能形：目录本身就是技能
            take_skill(dir, dir, &mut entries, &mut seen);
        }
        SkillLoader { entries }
    }

    /// 系统提示词里的可用技能清单段。
    pub fn catalog_prompt(&self) -> String {
        if self.entries.is_empty() {
            return String::new();
        }
        let mut out = String::from("\n## 可用 Skills\n\n需要某个技能的完整做法时，用 Skill 工具按名读取：\n");
        for e in &self.entries {
            out.push_str(&format!("- **{}**: {}\n", e.name, e.description));
        }
        out
    }

    /// `/skills` 只读视图：名字＋来源目录尾段＋一句话描述。
    pub fn list_prompt(&self) -> String {
        if self.entries.is_empty() {
            return "（当前没有装配任何技能）\n".to_string();
        }
        let mut out = format!("当前装配 {} 项技能（职能＋人格两类合并；同名职能优先）：\n", self.entries.len());
        for e in &self.entries {
            let src = e
                .source
                .file_name()
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_else(|| e.source.to_string_lossy().to_string());
            let brief: String = e.description.chars().take(60).collect();
            out.push_str(&format!("- {}（{}）：{}\n", e.name, src, brief));
        }
        out
    }

    /// Skill 工具执行入口：按名返回完整 SKILL.md。
    pub fn read_skill(&self, input: &Value) -> Result<String, String> {
        let name = input
            .get("name")
            .and_then(|v| v.as_str())
            .ok_or("缺少字符串参数 name")?;
        let e = self
            .entries
            .iter()
            .find(|e| e.name == name)
            .ok_or_else(|| {
                format!(
                    "未找到技能 {}；可用: {}",
                    name,
                    self.entries
                        .iter()
                        .map(|e| e.name.as_str())
                        .collect::<Vec<_>>()
                        .join(", ")
                )
            })?;
        std::fs::read_to_string(&e.path).map_err(|err| format!("读 {} 失败: {}", e.path.display(), err))
    }
}

/// 解析 `---` frontmatter 中的 `name:` / `description:` 行。
pub fn parse_frontmatter(content: &str) -> (Option<String>, Option<String>) {
    let mut name = None;
    let mut description = None;
    let Some(rest) = content.strip_prefix("---") else {
        return (None, None);
    };
    let Some(end) = rest.find("\n---") else {
        return (None, None);
    };
    for line in rest[..end].lines() {
        let t = line.trim();
        if let Some(v) = t.strip_prefix("name:") {
            name = Some(v.trim().trim_matches(['"', '\'']).to_string());
        } else if let Some(v) = t.strip_prefix("description:") {
            description = Some(v.trim().trim_matches(['"', '\'']).to_string());
        }
    }
    (name, description)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_frontmatter() {
        let md = "---\nname: my-skill\ndescription: 做某事的规程\n---\n\n# 正文\n照此办理。\n";
        let (n, d) = parse_frontmatter(md);
        assert_eq!(n.as_deref(), Some("my-skill"));
        assert_eq!(d.as_deref(), Some("做某事的规程"));
    }

    #[test]
    fn test_parse_frontmatter_missing() {
        let (n, d) = parse_frontmatter("# 无 frontmatter\n正文");
        assert!(n.is_none());
        assert!(d.is_none());
        let (n, d) = parse_frontmatter("---\n无结束符");
        assert!(n.is_none());
        assert!(d.is_none());
        // 带引号值
        let md = "---\nname: \"quoted\"\ndescription: 'sq'\n---\nx";
        let (n, d) = parse_frontmatter(md);
        assert_eq!(n.as_deref(), Some("quoted"));
        assert_eq!(d.as_deref(), Some("sq"));
    }

    #[test]
    fn test_load_and_read_skill() {
        let dir = std::env::temp_dir().join(format!("tao-skill-{}", std::process::id()));
        let sd = dir.join("demo");
        std::fs::create_dir_all(&sd).unwrap();
        std::fs::write(
            sd.join("SKILL.md"),
            "---\nname: demo\ndescription: 演示技能\n---\n# Demo\n第一步、第二步。\n",
        )
        .unwrap();

        let loader = SkillLoader::load(&dir);
        assert_eq!(loader.entries.len(), 1);
        assert_eq!(loader.entries[0].name, "demo");
        assert_eq!(loader.entries[0].description, "演示技能");
        assert_eq!(loader.entries[0].source, dir);

        let cat = loader.catalog_prompt();
        assert!(cat.contains("## 可用 Skills"));
        assert!(cat.contains("**demo**: 演示技能"));

        // 通过 Skill 工具入口读
        let full = loader.read_skill(&serde_json::json!({"name": "demo"})).unwrap();
        assert!(full.contains("第一步、第二步"));
        let e = loader.read_skill(&serde_json::json!({"name": "nope"})).unwrap_err();
        assert!(e.contains("未找到技能 nope"));
        assert!(e.contains("demo"));

        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_load_empty_dir_falls_back() {
        let dir = std::env::temp_dir().join(format!("tao-skill2-{}", std::process::id()));
        let sd = dir.join("unnamed");
        std::fs::create_dir_all(&sd).unwrap();
        // 无 frontmatter 的 SKILL.md：名字兜底为目录名
        std::fs::write(sd.join("SKILL.md"), "# 正文无元数据\n").unwrap();
        let loader = SkillLoader::load(&dir);
        assert_eq!(loader.entries.len(), 1);
        assert_eq!(loader.entries[0].name, "unnamed");
        // 不存在的目录 → 空
        let loader = SkillLoader::load(Path::new("/nonexistent-skills"));
        assert!(loader.entries.is_empty());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_load_many_merges_and_dedupes_function_first() {
        let tag = std::process::id();
        let d1 = std::env::temp_dir().join(format!("tao-skillm1-{}", tag));
        let d2 = std::env::temp_dir().join(format!("tao-skillm2-{}", tag));
        std::fs::create_dir_all(d1.join("captain")).unwrap();
        std::fs::create_dir_all(d2.join("captain")).unwrap();
        std::fs::create_dir_all(d2.join("cap1")).unwrap();
        std::fs::write(
            d1.join("captain").join("SKILL.md"),
            "---\nname: captain\ndescription: 职能版队长纪律\n---\n正文",
        )
        .unwrap();
        std::fs::write(
            d2.join("captain").join("SKILL.md"),
            "---\nname: captain\ndescription: 人格版队长纪律\n---\n正文",
        )
        .unwrap();
        std::fs::write(
            d2.join("cap1").join("SKILL.md"),
            "---\nname: cap1\ndescription: 队长专长\n---\n正文",
        )
        .unwrap();

        let loader = SkillLoader::load_many(&[d1.clone(), d2.clone()]);
        assert_eq!(loader.entries.len(), 2, "同名 captain 去重，只留职能版");
        assert_eq!(loader.entries[0].name, "captain");
        assert_eq!(loader.entries[0].description, "职能版队长纪律");
        assert_eq!(loader.entries[0].source, d1, "职能在前");
        assert_eq!(loader.entries[1].name, "cap1");
        assert_eq!(loader.entries[1].source, d2);

        // /skills 只读视图带来源
        let ls = loader.list_prompt();
        assert!(ls.contains("2 项技能"), "got: {}", ls);
        assert!(ls.contains("captain"));
        assert!(ls.contains("cap1"));
        // 不存在的目录静默跳过
        let loader = SkillLoader::load_many(&[
            PathBuf::from("/nonexistent-a"),
            PathBuf::from("/nonexistent-b"),
        ]);
        assert!(loader.entries.is_empty());
        assert!(loader.list_prompt().starts_with("（当前没有装配任何技能）"));

        std::fs::remove_dir_all(&d1).ok();
        std::fs::remove_dir_all(&d2).ok();
    }
}
