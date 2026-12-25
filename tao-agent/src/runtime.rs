//! 运行时装配与清场（T-RUST-9）：座位→人格→技能的自动装配、系统提示词重建、
//! `/clear`／新单/换手共用的「清场开新会话」例程。
//!
//! 清场口径（J 2026-12-14 定）：清历史同时**新开一个会话文件**（UUID 命名，
//! 与 claude 同源约定），旧文件原样留档；清场后按**当前绑定表**重装技能并
//! 重建系统提示词——绑定表一变，相关席位下次启动或下次清场后按新绑定生效。

use crate::cli::Config;
use crate::jsonlog::JsonlLog;
use crate::msg::BusInbox;
use crate::seats;
use crate::session::Session;
use crate::skill::SkillLoader;
use crate::wiki::Wiki;
use serde_json::json;
use std::path::PathBuf;

/// 一次装配的结果：技能清单＋人格文＋身份行。
pub struct SeatAssembly {
    pub skills: SkillLoader,
    /// 人格文全文（None＝无）
    pub persona: Option<String>,
    /// 「本席座位/绑定人格/显示名」一行（None＝未启用座位绑定）
    pub identity: Option<String>,
}

/// 按 cfg 装配座位：--tao-seat 有 → 读当前绑定表合并两类技能＋人格；
/// 无 → 沿用 --skills-dir 单目录（向后兼容）。绑定文件读不到不炸（回退并提示）。
pub fn assemble_seat(cfg: &Config) -> SeatAssembly {
    let fallback = |warn: Option<&str>| -> SeatAssembly {
        if let Some(w) = warn {
            eprintln!("[tao-agent] {}", w);
        }
        let skills = match &cfg.skills_dir {
            Some(d) => SkillLoader::load(d),
            None => SkillLoader {
                entries: Vec::new(),
            },
        };
        SeatAssembly {
            skills,
            persona: None,
            identity: None,
        }
    };
    let Some(seat_id) = &cfg.tao_seat else {
        return fallback(None);
    };
    let path = cfg
        .seats_file
        .clone()
        .or_else(seats::default_path)
        .unwrap_or_else(|| PathBuf::from(seats::DEFAULT_SEATS_FILE));
    let doc = match seats::load(&path) {
        Ok(d) => d,
        Err(e) => {
            return fallback(Some(&format!(
                "座位绑定文件不可用（{}），按 --skills-dir 单目录装配",
                e
            )))
        }
    };
    if !seats::seat_declared(&doc, seat_id) {
        return fallback(Some(&format!(
            "座位 {} 不在绑定表编制内，按 --skills-dir 单目录装配",
            seat_id
        )));
    }
    let base = cfg
        .skills_dir
        .clone()
        .unwrap_or_else(|| PathBuf::from(seats::SKILLS_BASE));
    let dirs = seats::assemble_dirs_in(&base, &doc, seat_id);
    let skills = SkillLoader::load_many(&dirs);
    let (mut persona, mut identity) = (None, None);
    if let Some(b) = seats::binding_for(&doc, seat_id) {
        persona = seats::persona_text(&b.persona);
        let mut line = format!("本席座位：{}（编制内座位，永不变）", seat_id);
        if !b.person.is_empty() {
            line.push_str(&format!("；绑定人格：{}", b.person));
        }
        if !b.display_name.is_empty() {
            line.push_str(&format!("；显示名：{}", b.display_name));
        }
        if b.skills_dir.is_empty() {
            line.push_str("；人格技能：无");
        } else {
            line.push_str(&format!("；人格技能目录：{}", b.skills_dir));
        }
        identity = Some(line);
    }
    SeatAssembly {
        skills,
        persona,
        identity,
    }
}

/// 系统提示词（在 Phase 1 版本上叠加：座位身份行＋人格文＋工作目录 Tao.md）。
#[allow(clippy::too_many_arguments)]
pub fn build_system_prompt(
    cfg: &Config,
    skills: &SkillLoader,
    mcp_tools: usize,
    wiki: Option<&Wiki>,
    inbox: Option<&BusInbox>,
    identity: Option<&str>,
    persona: Option<&str>,
    tao_md: Option<&str>,
) -> String {
    let cwd = std::env::current_dir()
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_else(|_| "未知".to_string());
    let mut s = format!(
        "你是 Tao 的智能助手，运行在自主研发的 Rust 引擎 tao-agent 上。\n\
         本席当前请求的模型：{}。被问到身份时区分席位、引擎和模型，以当前配置为准，不沿用历史对话里的旧说法，也不根据接口格式推断产品或厂商归属。\n\
         当前工作目录：{}\n\
         思考深度档位：{}\n\
         权限模式：{}（记录口径）\n",
        crate::api::ApiClient::wire_model(&cfg.model),
        cwd,
        cfg.effort.as_str(),
        cfg.permission_mode
    );
    s.push_str(
        "\n## Tao — Think Act Optimize\n\
         Think（第一性原理）：从用户真正要的结果、不可变约束和验收依据出发。查本实例 Wiki 的相关经验，核实适用条件，辨明哪些假设失效、哪些步骤可以省掉。删减的是无效工作，不是数据、权限边界或必要验收。\n\
         Act（行动）：执行任务有了可行思路，就在授权和分工范围内亲办或派出能检验关键假设的最小行动，观察实际结果再调整。记录证据、偏差和失败，不用计划代替行动、不用尝试代替成功。仅讨论时不擅自执行。\n\
         Optimize（通过 Wiki 改进）：每项任务都对照预期和实绩，复盘判断与行动，明确下次保留、停用或改变什么。失败、卡住、直办同样复盘。执行席把依据和建议交回；任务负责人核证去重，有新增或纠错才投本库收件箱，无新增则在原任务留复用结论。资料不足标待核，不冒充已验证。\n",
    );
    if let Some(id) = identity {
        s.push_str(id);
        s.push('\n');
    }
    if let Some(p) = persona {
        s.push_str(&format!(
            "\n## 人格（随绑定走）\n\n以下是本座位绑定人格的设定全文，照它行事：\n\n{}\n",
            p
        ));
    }
    if let (Some(seat), Some(_)) = (&cfg.seat, inbox) {
        s.push_str(&format!(
            "本席位名：{}。席位间消息总线已启用：其他席位发来的消息会以 \
             <tao:message from=\"席位\">内容</tao:message> 注入对话（回执无需反复确认）；\
             你也可以用 Bash 跑 `tao-msg msg send --from {} <目标席位> <内容>` 向其他席位发消息，\
             用 `tao-msg msg list` 查看自己的收件箱。纯讨论不造单。执行任务先用 tao-agent dispatch，正式协作不另发消息，不用旧 register/close 绕过。只记目标、证据和简明取舍，不记录私密推理。\n\
             默认派单：`tao-agent dispatch assign 单号 --to 本组:footman1 --title '任务与验收线' --goal '真实目标' --tradeoff '必要条件与省略项' --page notes/适用页.md`。本组换成本席冒号前的组名，跨队只派对方队长。也可用 --query 关键词 代替 --page，确无命中或库不可用才加 --gap '实际缺口'；旧依据未变可在本单退回时复用。\n\
             队长例外亲办用 direct 代替 assign，去掉 --to，加 --reason '具体原因' --complexity simple 或 complex；复杂项另加 --reviewer 非作者队长，禁止自验。两类都须按通知 submit 或 block，填 --round 轮次 --note 结果 --evidence 实测或失败证据 --deviation 偏差 --suggestion 建议；超时或中断先核对副作用，不重放。\n\
             验收人核证后 approve 或 return，不得换席自验。新单可加 --issue 问题键 --method 方法键，退回默认沿用；确实换问题或方法须另给 --change 实质差异。同问题三败停止同法重试，整理证据报 J，不自动发外信；卡住停试由发单人 stop，都带 --round 轮次 --note 依据。通过或停试只到待复盘；原发单人用 optimize 单号 --round 轮次 --judgment 判断复盘 --action 行动复盘 --kind 类型 --note 建议或依据。新增、修正、补充、简化、停用分别选 add/correct/supplement/simplify/retire，自动向本库 raw 去重投递，不另投；有效复用选 reuse，证据不足标 unverified。`tao-agent dispatch show 单号` 查详情，`tao-agent dispatch overview` 看未结单。自动唤醒，不轮询。\n",
            seat, seat
        ));
    }
    if let Some(w) = wiki {
        s.push_str(&format!(
            "本地知识库已接入（根目录 {}）：WikiSearch 关键词检索 notes/、WikiRead 读页、\
             WikiRawPut 往 raw/ 收件箱投带 frontmatter 的草稿；动手前先查在册，\
             收尾由任务负责人把经核实的新增经验或勘误投 raw/，不重复投稿；普通席不直写 notes/。\n",
            w.root.display()
        ));
    }
    if let Some(tm) = tao_md {
        // UX20-1：工作目录 Tao.md 段（加载时已标注来源；缺失不加段，读取失败带诊断）
        s.push_str(tm);
    }
    if let Some(w) = cfg.compact_window {
        s.push_str(&format!(
            "上下文窗口预算：{} tokens（超过 80% 会自动摘要压缩历史对话）。\n",
            w
        ));
    }
    s.push_str(&format!(
        "上下文换手线：{} tokens 进准备区（安全空档自动 存档→新会话→加载断点续上），\
         {} 优先换，超过 {} 只提醒不打断；换手不走压缩。\n",
        seats::handover_cfg_for(None, None).prep_tokens,
        seats::handover_cfg_for(None, None).priority_tokens,
        seats::handover_cfg_for(None, None).remind_tokens,
    ));
    if mcp_tools > 0 {
        s.push_str(&format!(
            "已接入 {} 个 MCP 远端工具（名字形如 mcp__<server>__<tool>），可直接调用。\n",
            mcp_tools
        ));
    }
    s.push_str(
        "\n守则：改动文件前先 Read；用 Edit 做精确小改动；命令超时默认 120 秒；\
         需要用户拍板时用 AskUserQuestion；回答用户用中文短句，先结论后细节。\n",
    );
    s.push_str(&skills.catalog_prompt());
    s
}

/// 换手／清场例程的共享环境（引用型，测试手工构造）。
pub struct RotationCtx<'a> {
    pub skills: &'a mut SkillLoader,
    pub mcp_tools: usize,
    pub wiki: Option<&'a Wiki>,
    pub inbox: Option<&'a BusInbox>,
    /// 断点存档目录（生产＝save::resolve_save_dir()；测试显式给）
    pub save_dir: PathBuf,
    /// Tao.md 所在目录覆盖（UX20-1；生产＝None 读进程 cwd 本层；测试注入，避免改全局 cwd）
    pub tao_md_dir: Option<PathBuf>,
}

/// 清场开新会话：轮换会话文件（旧文件原样留档）→ 按当前绑定表重装技能 →
/// 重建系统提示词 → 清空会话。返回新会话文件路径。
#[allow(clippy::too_many_arguments)]
pub fn perform_rotation(
    cfg: &mut Config,
    session: &mut Session,
    log: &mut JsonlLog,
    ctx: &mut RotationCtx,
    reason: &str,
) -> Result<PathBuf, String> {
    rotate_with_breakpoint(cfg, session, log, ctx, reason, None)
}

pub fn rotate_with_breakpoint(
    cfg: &mut Config,
    session: &mut Session,
    log: &mut JsonlLog,
    ctx: &mut RotationCtx,
    reason: &str,
    pending_bp: Option<&str>,
) -> Result<PathBuf, String> {
    let old_file = cfg.session_file.clone();
    let new_file = crate::util::rotate_session_path(&old_file);
    let mut next = JsonlLog::new(&new_file)
        .map_err(|e| format!("新会话日志创建失败 {}: {}", new_file.display(), e))?;
    next.durable(json!({
        "type": "clear",
        "timestamp": crate::util::iso8601_now(),
        "reason": reason,
        "prev_file": old_file.to_string_lossy(),
        "new_file": new_file.to_string_lossy(),
        "pending_bp": pending_bp,
    })).map_err(|e| format!("新会话写入失败: {e}"))?;
    if let Some(cursor) = &log.cursor {
        cursor.publish(&new_file).map_err(|e| format!("新会话登记失败: {e}"))?;
    }
    next.cursor = log.cursor.take();
    *log = next;
    // 按当前绑定表重装（绑定表一变，下次清场生效）
    let asm = assemble_seat(cfg);
    *ctx.skills = asm.skills;
    // UX20-1：每次重建系统提示词都重读一次工作目录 Tao.md
    let tao_md = crate::tao_md::prompt_section_for(ctx.tao_md_dir.as_deref());
    session.clear();
    session.system = build_system_prompt(
        cfg,
        ctx.skills,
        ctx.mcp_tools,
        ctx.wiki,
        ctx.inbox,
        asm.identity.as_deref(),
        asm.persona.as_deref(),
        tao_md.as_deref(),
    );
    // 回写会话指针（引擎班）：此后 cfg.session_file 就是当前会话文件——下一次清场的「前文件」是它
    // （指回一条链，不再每个新文件都指回根文件），/save 与换手存档记的会话文件也是它。
    cfg.session_file = new_file.clone();
    Ok(new_file)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg_with(session_file: PathBuf, tao_seat: Option<&str>) -> Config {
        Config {
            model: "m".to_string(),
            effort: crate::cli::Effort::Max,
            permission_mode: "default".to_string(),
            skills_dir: None,
            mcp_config: None,
            session_file,
            prompt: None,
            base_url: "http://127.0.0.1:1".to_string(),
            api_key: "k".to_string(),
            compact_window: None,
            load_history: false,
            interactive: false,
            seat: Some("cap1:footman".to_string()),
            bus_dir: None,
            cron_file: None,
            wiki_dir: None,
            tao_seat: tao_seat.map(String::from),
            seats_file: None,
            dispatch_file: None,
        }
    }

    #[test]
    fn test_assemble_without_tao_seat_uses_skills_dir() {
        let cfg = cfg_with(PathBuf::from("/tmp/x.jsonl"), None);
        let asm = assemble_seat(&cfg);
        assert!(asm.identity.is_none());
        assert!(asm.persona.is_none());
    }

    #[test]
    fn test_clear_rotation_new_file_keeps_old_and_reassembles() {
        let dir = std::env::temp_dir().join(format!("tao-rt-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        // 自制绑定表＋技能目录：改绑后清场应换技能清单
        let base = dir.join("skills");
        std::fs::create_dir_all(base.join("captain")).unwrap();
        std::fs::create_dir_all(base.join("footman")).unwrap();
        std::fs::create_dir_all(base.join("cap1")).unwrap();
        std::fs::write(
            base.join("captain").join("SKILL.md"),
            "---\nname: captain\ndescription: 队长纪律\n---\nx",
        )
        .unwrap();
        std::fs::write(
            base.join("footman").join("SKILL.md"),
            "---\nname: footman\ndescription: 帮手纪律\n---\nx",
        )
        .unwrap();
        std::fs::write(
            base.join("cap1").join("SKILL.md"),
            "---\nname: cap1\ndescription: 队长专长\n---\nx",
        )
        .unwrap();
        let seats_file = dir.join("tao-seats.json");
        let mut doc = seats::default_doc();
        seats::set_binding(
            &mut doc,
            "cap1:cap1",
            Some("cap1"),
            Some(base.join("cap1").to_str().unwrap()),
            None,
            None,
        )
        .unwrap();
        seats::save(&seats_file, &doc).unwrap();

        let sf = dir.join("s.jsonl");
        let mut cfg = cfg_with(sf.clone(), Some("cap1:cap1"));
        cfg.skills_dir = Some(base.clone());
        cfg.seats_file = Some(seats_file.clone());
        let mut log = JsonlLog::new(&sf).unwrap();
        let mut skills = SkillLoader {
            entries: Vec::new(),
        };
        {
            // 初始装配：队长位＝captain（职能）＋cap1（人格技能）；desktop-browser 目录没建不算
            let asm = assemble_seat(&cfg);
            let names: Vec<&str> = asm.skills.entries.iter().map(|e| e.name.as_str()).collect();
            assert!(names.contains(&"captain") && names.contains(&"cap1"), "names: {:?}", names);
            assert_eq!(asm.skills.entries.len(), 2, "names: {:?}", names);
        }
        let mut session = Session::new("旧系统提示".to_string());
        session.push_user_text("上一单内容");
        log.log_user(&serde_json::json!([{ "type": "text", "text": "上一单内容" }]));
        {
            let mut ctx = RotationCtx {
                skills: &mut skills,
                mcp_tools: 0,
                wiki: None,
                inbox: None,
                save_dir: dir.clone(),
                tao_md_dir: None,
            };
            let new_file =
                perform_rotation(&mut cfg, &mut session, &mut log, &mut ctx, "test /clear")
                    .unwrap();
            // ① 新开会话文件、旧文件原样留档
            assert!(sf.exists(), "旧文件保留");
            assert_ne!(new_file, sf);
            assert!(new_file.exists());
            let old_log = std::fs::read_to_string(&sf).unwrap();
            let new_log = std::fs::read_to_string(&new_file).unwrap();
            assert!(old_log.contains("上一单内容"), "旧文件留有历史");
            assert!(new_log.contains("\"clear\""), "新文件记清场事件");
            assert!(new_log.contains("test /clear"));
            // ② 会话清空、系统提示词重建
            assert!(session.messages.is_empty());
            assert!(session.system.contains("本席座位：cap1:cap1"));
            assert!(session.system.contains("绑定人格：cap1"));
            // ③ 按绑定重装：队长位有 cap1 技能，没有 footman 纪律
            let names: Vec<&str> = ctx.skills.entries.iter().map(|e| e.name.as_str()).collect();
            assert!(names.contains(&"cap1"), "names: {:?}", names);
            assert!(names.contains(&"captain"), "职能技能跟座位：{:?}", names);
            assert!(!names.contains(&"footman"), "footman 纪律不该装给 cap：{:?}", names);
        }
        // 改绑：cap1 人调去帮手位 → 清场后队长位没了 cap1 技能
        let mut doc = seats::load(&seats_file).unwrap();
        seats::set_binding(&mut doc, "cap1:footman1", Some("cap1"), Some(base.join("cap1").to_str().unwrap()), None, None).unwrap();
        seats::set_binding(&mut doc, "cap1:cap1", Some(""), Some(""), None, None).unwrap();
        seats::save(&seats_file, &doc).unwrap();
        {
            let mut ctx = RotationCtx {
                skills: &mut skills,
                mcp_tools: 0,
                wiki: None,
                inbox: None,
                save_dir: dir.clone(),
                tao_md_dir: None,
            };
            perform_rotation(&mut cfg, &mut session, &mut log, &mut ctx, "改绑后清场").unwrap();
            let names: Vec<&str> = ctx.skills.entries.iter().map(|e| e.name.as_str()).collect();
            assert!(!names.contains(&"cap1"), "改绑后队长位不再带 cap1 技能：{:?}", names);
            assert!(names.contains(&"captain"), "职能仍在：{:?}", names);
        }
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_build_system_prompt_contains_identity_and_persona() {
        let dir = std::env::temp_dir().join(format!("tao-rt-sp-{}", std::process::id()));
        std::fs::create_dir_all(dir.join("人格")).unwrap();
        std::fs::write(dir.join("人格").join("PERSONALITY.md"), "你是测试人格。").unwrap();
        let mut doc = seats::default_doc();
        seats::set_binding(
            &mut doc,
            "cap1:cap1",
            None,
            None,
            Some(dir.join("人格").to_str().unwrap()),
            Some("显示名X"),
            )
            .unwrap();
        let seats_file = dir.join("seats.json");
        seats::save(&seats_file, &doc).unwrap();
        let mut cfg = cfg_with(dir.join("s.jsonl"), Some("cap1:cap1"));
        cfg.seats_file = Some(seats_file);
        let asm = assemble_seat(&cfg);
        let skills = SkillLoader { entries: Vec::new() };
        let sys = build_system_prompt(
            &cfg,
            &skills,
            0,
            None,
            None,
            asm.identity.as_deref(),
            asm.persona.as_deref(),
            None,
        );
        assert!(sys.contains("本席座位：cap1:cap1"));
        assert!(sys.contains("显示名：显示名X"));
        assert!(sys.contains("你是测试人格"));
        assert!(sys.contains("450000"), "换手线进系统提示词: {}", sys);
        assert!(!sys.contains("Tao.md"), "未给段时不应出现 Tao.md: {}", sys);
        std::fs::remove_dir_all(&dir).ok();
    }

    // ── UX20-1：工作目录 Tao.md 进系统提示词，恰一次；缺失不加段 ──
    #[test]
    fn test_build_system_prompt_carries_tao_md_once() {
        let dir = std::env::temp_dir().join(format!("tao-rt-sp2-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let mut cfg = cfg_with(dir.join("s.jsonl"), None);
        cfg.seat = None;
        let skills = SkillLoader { entries: Vec::new() };
        let section = "## Tao.md（当前工作目录说明，来自 ./Tao.md，自动加载）\n\nTaoMd标记内容UX20\n";
        let sys = build_system_prompt(&cfg, &skills, 0, None, None, None, None, Some(section));
        assert_eq!(
            sys.matches("TaoMd标记内容UX20").count(),
            1,
            "Tao.md 段恰出现一次: {}",
            sys
        );
        assert!(sys.contains("来自 ./Tao.md"), "标注来自该文件: {}", sys);
        let sys_none = build_system_prompt(&cfg, &skills, 0, None, None, None, None, None);
        assert!(!sys_none.contains("Tao.md"), "缺失不加段: {}", sys_none);
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_rotation_rebuild_reads_tao_md_from_injected_dir() {
        let dir = std::env::temp_dir().join(format!("tao-rt-tmd-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let ws = dir.join("ws");
        std::fs::create_dir_all(&ws).unwrap();
        std::fs::write(ws.join(crate::tao_md::TAO_MD_NAME), "工作目录说明TaoMd标记UX20\n").unwrap();
        let root = dir.join("root.jsonl");
        let mut cfg = cfg_with(root.clone(), None);
        let mut log = JsonlLog::new(&root).unwrap();
        let mut session = Session::new("旧系统提示".to_string());
        let mut skills = SkillLoader {
            entries: Vec::new(),
        };
        let mut ctx = RotationCtx {
            skills: &mut skills,
            mcp_tools: 0,
            wiki: None,
            inbox: None,
            save_dir: dir.clone(),
            tao_md_dir: Some(ws.clone()),
        };
        perform_rotation(&mut cfg, &mut session, &mut log, &mut ctx, "UX20-1 重建")
            .unwrap();
        assert_eq!(
            session.system.matches("工作目录说明TaoMd标记UX20").count(),
            1,
            "换手重建后 Tao.md 文本进最终 system 恰一次: {}",
            session.system
        );
        assert!(session.system.contains("## Tao.md（当前工作目录说明，来自 ./Tao.md"));
        // 重建再走一次（/clear 第二次）仍恰一次、读到的是同一文件
        perform_rotation(&mut cfg, &mut session, &mut log, &mut ctx, "UX20-1 二次重建")
            .unwrap();
        assert_eq!(
            session.system.matches("工作目录说明TaoMd标记UX20").count(),
            1,
            "二次重建不重复: {}",
            session.system
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    // ── 引擎班：清场后回写会话指针，指回是一条链 ──
    fn first_json(path: &std::path::Path) -> serde_json::Value {
        let text = std::fs::read_to_string(path).unwrap();
        text.lines().find(|l| !l.trim().is_empty()).and_then(|l| serde_json::from_str(l).ok()).unwrap()
    }

    #[test]
    fn test_rotation_writes_back_session_pointer_and_chain_is_linear() {
        let dir = std::env::temp_dir().join(format!("tao-rt-ptr-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let root = dir.join("root.jsonl");
        let mut cfg = cfg_with(root.clone(), None);
        let mut log = JsonlLog::new(&root).unwrap();
        let mut session = Session::new("旧系统提示".to_string());
        let mut skills = SkillLoader {
            entries: Vec::new(),
        };
        let mut files = vec![root.clone()];
        {
            let mut ctx = RotationCtx {
                skills: &mut skills,
                mcp_tools: 0,
                wiki: None,
                inbox: None,
                save_dir: dir.clone(),
                tao_md_dir: None,
            };
            for k in 1..=3 {
                let new_file = perform_rotation(&mut cfg, &mut session, &mut log, &mut ctx, "test 指针")
                    .unwrap();
                assert_ne!(new_file, root, "第 {} 次：新文件不是根文件", k);
                assert_eq!(
                    cfg.session_file, new_file,
                    "第 {} 次清场后会话指针应指向新文件（实际 {}）",
                    k,
                    cfg.session_file.display()
                );
                files.push(new_file);
            }
        }
        assert_eq!(cfg.session_file, files[3], "连清三次后指针指向最后一个文件");
        // 指回是一条链：每个新文件指回「上一个当前文件」，不是都指回根文件（星形）
        for i in 1..files.len() {
            let head = first_json(&files[i]);
            assert_eq!(head["type"], "clear", "第 {} 个新文件头一条应是清场记录", i);
            let prev = PathBuf::from(head["prev_file"].as_str().unwrap_or(""));
            assert_eq!(
                prev,
                files[i - 1],
                "第 {} 个新文件应指回上一个当前文件（链），实际指回 {}",
                i,
                prev.display()
            );
            assert_eq!(
                head["new_file"].as_str().unwrap_or(""),
                files[i].to_string_lossy(),
                "清场记录里的新文件应是它自己"
            );
        }
        std::fs::remove_dir_all(&dir).ok();
    }
}
