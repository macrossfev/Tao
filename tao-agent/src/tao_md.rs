//! Tao.md（工作目录说明）加载：UX20-1。
//!
//! 只读给定目录本层的 Tao.md，不递归父目录，不依赖任何 Claude 专属加载行为；
//! 存在但读不了时给清楚诊断，不假装已加载；缺失维持现状（不加段）。

use std::path::{Path, PathBuf};

pub const TAO_MD_NAME: &str = "Tao.md";

/// Tao.md 载入结果：Missing＝维持现状；Loaded＝文件原文；Failed＝存在但读不了（诊断）。
#[derive(Debug)]
pub enum TaoMdLoad {
    Missing,
    Loaded(String),
    Failed(String),
}

pub fn load(dir: &Path) -> TaoMdLoad {
    let path = dir.join(TAO_MD_NAME);
    let meta = match std::fs::metadata(&path) {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return TaoMdLoad::Missing,
        Err(e) => {
            return TaoMdLoad::Failed(format!(
                "{} 元信息不可读：{}，未加载",
                path.display(),
                e
            ))
        }
    };
    if !meta.is_file() {
        return TaoMdLoad::Failed(format!(
            "{} 存在但不是常规文件，未加载",
            path.display()
        ));
    }
    match std::fs::read(&path) {
        Ok(bytes) => match String::from_utf8(bytes) {
            Ok(text) => TaoMdLoad::Loaded(text),
            Err(_) => TaoMdLoad::Failed(format!(
                "{} 不是有效的 UTF-8 文本，未加载",
                path.display()
            )),
        },
        Err(e) => TaoMdLoad::Failed(format!("{} 读取失败：{}，未加载", path.display(), e)),
    }
}

/// 组装进系统提示词的段：Loaded 明确标注来自 Tao.md；Failed 给清楚诊断；
/// Missing 返回 None（维持现状，不加段）。
pub fn prompt_section(load: &TaoMdLoad) -> Option<String> {
    match load {
        TaoMdLoad::Missing => None,
        TaoMdLoad::Loaded(text) => Some(format!(
            "\n## Tao.md（当前工作目录说明，来自 ./{}，自动加载）\n\n{}\n",
            TAO_MD_NAME,
            text.trim_end()
        )),
        TaoMdLoad::Failed(reason) => {
            Some(format!("\n[Tao.md 读取失败：{}——本段未加载，不要假装已读]\n", reason))
        }
    }
}

/// Failed 时的 stderr 诊断行（不含文件正文）；Missing/Loaded 返回 None。
pub fn stderr_diagnostic(load: &TaoMdLoad) -> Option<String> {
    match load {
        TaoMdLoad::Failed(reason) => Some(format!("[tao_md] {}", reason)),
        _ => None,
    }
}

/// 生产入口：dir 给 None 时读进程当前工作目录（只读本层，不递归父目录）。
pub fn prompt_section_for(dir: Option<&Path>) -> Option<String> {
    let d = match dir {
        Some(d) => d.to_path_buf(),
        None => std::env::current_dir().ok()?,
    };
    let ld = load(&d);
    if let Some(line) = stderr_diagnostic(&ld) {
        // UX20-1：读取失败同时落 stderr，人不看模型 system 也看得到确定诊断
        eprintln!("{}", line);
    }
    prompt_section(&ld)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tempdir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("tao-taomd-{}-{}", tag, std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn test_missing_stays_quiet() {
        let dir = tempdir("missing");
        match load(&dir) {
            TaoMdLoad::Missing => {}
            other => panic!("空目录应 Missing，实际 {:?}", other),
        }
        assert!(prompt_section(&TaoMdLoad::Missing).is_none(), "缺失不加段");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_loaded_text_marked_from_file() {
        let dir = tempdir("loaded");
        std::fs::write(dir.join(TAO_MD_NAME), "工作目录说明内容UX20\n").unwrap();
        match load(&dir) {
            TaoMdLoad::Loaded(text) => {
                assert!(text.contains("工作目录说明内容UX20"));
                let sec = prompt_section(&TaoMdLoad::Loaded(text)).unwrap();
                assert!(sec.contains("## Tao.md（当前工作目录说明，来自 ./Tao.md"), "段头标注来自该文件: {}", sec);
                assert!(sec.contains("工作目录说明内容UX20"));
            }
            other => panic!("应 Loaded，实际 {:?}", other),
        }
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_directory_target_fails_loudly() {
        let dir = tempdir("isdir");
        std::fs::create_dir_all(dir.join(TAO_MD_NAME)).unwrap();
        match load(&dir) {
            TaoMdLoad::Failed(reason) => {
                assert!(reason.contains("不是常规文件"), "诊断要说明原因: {}", reason);
                let sec = prompt_section(&TaoMdLoad::Failed(reason)).unwrap();
                assert!(sec.contains("[Tao.md 读取失败"), "诊断进提示词: {}", sec);
            }
            other => panic!("目录目标应 Failed，实际 {:?}", other),
        }
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_non_utf8_fails_loudly() {
        let dir = tempdir("nonutf8");
        std::fs::write(dir.join(TAO_MD_NAME), b"\xff\xfe\xfa").unwrap();
        match load(&dir) {
            TaoMdLoad::Failed(reason) => {
                assert!(reason.contains("UTF-8"), "诊断要提 UTF-8: {}", reason);
                // UX20-1：Failed 有 stderr 诊断行（含路径原因，不含正文）；Missing/Loaded 无
                let line = stderr_diagnostic(&load(&dir)).unwrap();
                assert!(line.starts_with("[tao_md] "));
                assert!(line.contains(TAO_MD_NAME));
                assert!(!line.contains("父目录的说明"));
                assert!(stderr_diagnostic(&TaoMdLoad::Missing).is_none());
                assert!(stderr_diagnostic(&TaoMdLoad::Loaded("x".into())).is_none());
            }
            other => panic!("非 UTF-8 应 Failed，实际 {:?}", other),
        }
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_only_cwd_level_no_parent_recursion() {
        let parent = tempdir("parent");
        std::fs::write(parent.join(TAO_MD_NAME), "父目录的说明\n").unwrap();
        let child = parent.join("child");
        std::fs::create_dir_all(&child).unwrap();
        match load(&child) {
            TaoMdLoad::Missing => {}
            other => panic!("子目录不应递归读父层，实际 {:?}", other),
        }
        std::fs::remove_dir_all(&parent).ok();
    }
}
