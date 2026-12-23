//! 座位与绑定（T-RUST-9）：`/app/data/tao-seats.json`。
//!
//! 座位按组别编号、**永不变**——组名 `cap<N>`（队长组：队长位恰好一个
//! `cap1`；帮手位 `footman1/footman2…` 不限数，旧写法裸 `footman` 仍认）、
//! `solo<N>`（单人组：单人位恰好一个 `solo1`）、`Resident`（常驻组：常驻位
//! 用职能名当座位号 `wiki`／`vnc`／`mechanics`，按表里的编制数判）。
//! 座位与「人」（cap1、mechanics 等人格）之间是可改的绑定表：
//! `{seat, person, skills_dir, persona, display_name, handover}`；换皮肤只换
//! 显示名（display_name），不动座位。座位 id 写法 `<组>:<座位>`（冒号分隔，
//! 与 herdr pane id 同风格，消息总线/登记簿两边的席位名都直接用它，如
//! `cap1:cap1`、`cap1:footman1`、`Resident:wiki`）。
//!
//! 增组与增单人按规则认：组名 `cap<N>`／`solo<N>` 不必手补座位表——队长位
//! 恰一个、帮手位不限数、单人位恰一个，表里没有这个组、没有绑定条目也认；
//! `Resident` 仍按表。
//!
//! 技能两类分开装配（启动或清场时按「我是哪个座位→绑定了哪个人」合并）：
//! ① 工位职能技能（跟座位走）：cap→captain 纪律，footman→footman 纪律，
//!    所有座位都带 desktop-browser 通用技能；
//! ② 人格技能（跟人走）：绑定表的 skills_dir（cap1 调到别的座位就跟到那个座位）。
//! 上下文换手线（第四件）也在本文件定义默认值：450k 准备 / 500k 优先 /
//! 550k 仅提醒；每个座位可用 handover 字段覆盖。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

/// 默认座位绑定文件（容器内；宿主/测试用 --seats-file 指定）。
pub const DEFAULT_SEATS_FILE: &str = "/app/data/tao-seats.json";
/// 技能基目录（工位职能技能按类别挂在它下面）。
pub const SKILLS_BASE: &str = "/app/tao-skills";

// ---------- 数据结构 ----------

/// 上下文换手线（可按座位覆盖；默认＝J 2026-12-14 定的四条线）。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HandoverCfg {
    #[serde(default = "default_true")]
    pub enabled: bool,
    /// 进入准备区（等安全空档就换）
    pub prep_tokens: u64,
    /// 优先换手线
    pub priority_tokens: u64,
    /// 超过仍未换只提醒一句、不打断
    pub remind_tokens: u64,
}
fn default_true() -> bool {
    true
}
impl Default for HandoverCfg {
    fn default() -> Self {
        HandoverCfg {
            enabled: true,
            prep_tokens: 450_000,
            priority_tokens: 500_000,
            remind_tokens: 550_000,
        }
    }
}

/// 一个座位的绑定（全部字段可改；seat 本身永不变）。
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct SeatBinding {
    pub seat: String,
    /// 绑定的人格名（cap1 / mechanics / wiki…；空＝无主座位，如 footman）
    #[serde(default)]
    pub person: String,
    /// 人格技能目录（跟人走；空＝该人格没有专属技能）
    #[serde(default)]
    pub skills_dir: String,
    /// 人格文件或目录（目录则取其中 PERSONALITY.md；空＝无人格文）
    #[serde(default)]
    pub persona: String,
    /// 显示名（换皮肤只改这里）
    #[serde(default)]
    pub display_name: String,
    /// 换手线覆盖（None＝用默认线）
    #[serde(default)]
    pub handover: Option<HandoverCfg>,
}

/// 一组的座位编制（数量永不变；扩编=改这里+重出绑定，属结构性变更）。
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct GroupSpec {
    #[serde(default)]
    pub cap: u32,
    /// 帮手位数：0..n（DEV-TAO-3 起带编号 footman1/footman2…——同组多帮手各领
    /// 各的座位号，消息总线收件箱按座位号分开；裸 footman 仍认作合法写法）
    #[serde(default)]
    pub footman: u32,
    #[serde(default)]
    pub solo: u32,
    #[serde(default)]
    pub warden: u32,
}

/// 座位绑定文档。
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SeatsDoc {
    pub version: u32,
    #[serde(default)]
    pub groups: BTreeMap<String, GroupSpec>,
    #[serde(default)]
    pub bindings: Vec<SeatBinding>,
}

// ---------- 座位 id 语法 ----------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SeatClass {
    Cap,
    Footman,
    Solo,
    Warden,
}

impl SeatClass {
    pub fn as_str(&self) -> &'static str {
        match self {
            SeatClass::Cap => "cap",
            SeatClass::Footman => "footman",
            SeatClass::Solo => "solo",
            SeatClass::Warden => "warden",
        }
    }
    /// 工位职能技能目录名（跟座位走的那部分；DEV-TAO-4：warden→wiki——
    /// Wiki 三工具使用规程按常驻职能装配，wiki 管理员/分拣等专属技能走人格绑定）。
    pub fn function_dir(&self) -> Option<&'static str> {
        match self {
            SeatClass::Cap => Some("captain"),
            SeatClass::Footman => Some("footman"),
            SeatClass::Warden => Some("wiki"),
            SeatClass::Solo => None,
        }
    }
}

/// 解析座位 id `<组>:<座位>` → (组, 类别, 序号)。裸 footman 无序号（0，旧写法）；
/// 帮手位自 DEV-TAO-3 起带编号 footman1/footman2…（同组多帮手唯一座位号）；
/// 常驻位用职能名当座位号：`wiki`=1、`vnc`=2、`mechanics`=3（warden 类别词
/// 本身保留，旧文件里的 `warden<N>` 写法仍解析）。
pub fn parse_seat_id(seat_id: &str) -> Option<(String, SeatClass, u32)> {
    let (group, tail) = seat_id.split_once(':')?;
    if group.is_empty() || tail.is_empty() {
        return None;
    }
    if tail == "footman" {
        return Some((group.to_string(), SeatClass::Footman, 0));
    }
    // 常驻位职能名座位号（J 2026-12-17 定：wiki／vnc／mechanics）
    if let Some(n) = match tail {
        "wiki" => Some(1),
        "vnc" => Some(2),
        "mechanics" => Some(3),
        _ => None,
    } {
        return Some((group.to_string(), SeatClass::Warden, n));
    }
    for (prefix, class) in [
        ("cap", SeatClass::Cap),
        ("footman", SeatClass::Footman),
        ("solo", SeatClass::Solo),
        ("warden", SeatClass::Warden),
    ] {
        if let Some(n) = tail.strip_prefix(prefix) {
            if n.is_empty() || !n.chars().all(|c| c.is_ascii_digit()) {
                return None;
            }
            let num: u32 = n.parse().ok()?;
            if num == 0 {
                return None;
            }
            return Some((group.to_string(), class, num));
        }
    }
    None
}

/// 组名规则（J 2026-12-17 定）：组名形如 `cap<N>`（N 是 ≥1 的整数）＝队长组
/// （队长位恰 1 个、帮手位不限数），形如 `solo<N>`＝单人组（单人位恰 1 个）。
/// 返回 Some(true)=cap 组、Some(false)=solo 组、None=非规则组（按表）。
/// 这两类组按规则认编制，不要求座位表里有这个组，也不要求有绑定条目。
fn group_rule(group: &str) -> Option<bool> {
    let digits_ok = |n: &str| {
        !n.is_empty()
            && n.chars().all(|c| c.is_ascii_digit())
            && n.parse::<u32>().map(|v| v >= 1).unwrap_or(false)
    };
    if let Some(n) = group.strip_prefix("cap") {
        if digits_ok(n) {
            return Some(true);
        }
    }
    if let Some(n) = group.strip_prefix("solo") {
        if digits_ok(n) {
            return Some(false);
        }
    }
    None
}

/// 座位 id 是否在本编制内。组名合规则（cap<N>／solo<N>）的组按命名规则判，
/// 不要求表里有这个组；其余组按表（组存在、类别序号 ≤ 编制数）。
pub fn seat_declared(doc: &SeatsDoc, seat_id: &str) -> bool {
    let Some((group, class, n)) = parse_seat_id(seat_id) else {
        return false;
    };
    match group_rule(&group) {
        // cap 组：队长位恰 1 个（cap1）、帮手位不限数（裸 footman 旧写法也认）
        Some(true) => {
            return match class {
                SeatClass::Cap => n == 1,
                SeatClass::Footman => true,
                _ => false,
            };
        }
        // solo 组：单人位恰 1 个（solo1）
        Some(false) => return class == SeatClass::Solo && n == 1,
        None => {}
    }
    let Some(spec) = doc.groups.get(&group) else {
        return false;
    };
    let limit = match class {
        SeatClass::Cap => spec.cap,
        SeatClass::Footman => spec.footman,
        SeatClass::Solo => spec.solo,
        SeatClass::Warden => spec.warden,
    };
    if class == SeatClass::Footman {
        // 裸 footman（n=0 旧写法）＝组里有帮手位就合法；footmanN 按编号对编制
        return if n == 0 { limit >= 1 } else { n <= limit };
    }
    n >= 1 && n <= limit
}

// ---------- 读写 ----------

pub fn load(path: &Path) -> Result<SeatsDoc, String> {
    let text = std::fs::read_to_string(path)
        .map_err(|e| format!("读座位绑定文件 {} 失败: {}", path.display(), e))?;
    let v: Value = serde_json::from_str(&text)
        .map_err(|e| format!("座位绑定文件 {} 不是合法 JSON（{}）", path.display(), e))?;
    let doc: SeatsDoc = serde_json::from_value(v)
        .map_err(|e| format!("座位绑定文件 {} 结构不符（{}）", path.display(), e))?;
    Ok(doc)
}

pub fn save(path: &Path, doc: &SeatsDoc) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .map_err(|e| format!("建目录 {} 失败: {}", parent.display(), e))?;
        }
    }
    let body = serde_json::to_string_pretty(doc).map_err(|e| format!("序列化失败: {}", e))?;
    let tmp = path.with_extension(format!("tmp-{}", std::process::id()));
    std::fs::write(&tmp, body).map_err(|e| format!("写临时文件失败: {}", e))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("落名失败: {}", e))?;
    Ok(())
}

/// 默认路径：显式值 > /app/data/tao-seats.json（父目录存在才用）> None。
pub fn default_path() -> Option<PathBuf> {
    let def = Path::new(DEFAULT_SEATS_FILE);
    if def.parent().map(|p| p.is_dir()).unwrap_or(false) {
        Some(def.to_path_buf())
    } else {
        None
    }
}

/// 出厂默认编制（J 2026-12-17 定的名字与编号规则）：
/// 组 `cap1`（队长位 1 个＋帮手位 2 个）、`solo1`（单人位 1 个）、
/// `Resident`（常驻位 3 个：wiki／vnc／mechanics，常驻位用职能名当座位号）。
pub fn default_doc() -> SeatsDoc {
    let mut groups = BTreeMap::new();
    groups.insert(
        "cap1".to_string(),
        GroupSpec {
            cap: 1,
            footman: 2,
            solo: 0,
            warden: 0,
        },
    );
    groups.insert(
        "solo1".to_string(),
        GroupSpec {
            cap: 0,
            footman: 0,
            solo: 1,
            warden: 0,
        },
    );
    groups.insert(
        "Resident".to_string(),
        GroupSpec {
            cap: 0,
            footman: 0,
            solo: 0,
            warden: 3,
        },
    );
    let b = |seat: &str, person: &str, skills_dir: &str, display_name: &str| SeatBinding {
        seat: seat.to_string(),
        person: person.to_string(),
        skills_dir: skills_dir.to_string(),
        persona: String::new(),
        display_name: display_name.to_string(),
        handover: None,
    };
    // 人格随技能包走：绑定表 persona 字段出厂为空，不指向任何目录。
    // DEV-TAO-4（五）：人格技能随镜像打包在 tao-skills/persona/<人>/，绑定表
    // skills_dir 指到它——「cap1 的技能跟着 cap1 走」从座位号成立变成真装上。
    let ps = |name: &str| format!("/app/tao-skills/persona/{}", name);
    SeatsDoc {
        version: 2,
        bindings: vec![
            b("cap1:cap1", "cap1", &ps("cap1"), "cap1"),
            b("cap1:footman1", "", "", ""),
            b("cap1:footman2", "", "", ""),
            b("solo1:solo1", "", "", ""),
            b("Resident:wiki", "wiki", &ps("wiki"), "wiki"),
            b("Resident:vnc", "vnc", "", "vnc"),
            b("Resident:mechanics", "mechanics", &ps("mechanics"), "mechanics"),
        ],
        groups,
    }
}

/// 从 studio 的 seats.json＋workspaces.json 出发构建默认文档（结构文件缺失时
/// 退回内置默认）。`init` 子命令用；幂等——文件已存在时不覆盖（除非 force）。
pub fn build_init_doc(studio_seats: Option<&Value>, workspaces: Option<&Value>) -> SeatsDoc {
    // 现阶段：内置默认已对齐 studio 三组现状；studio 结构里多出的组/席位
    // 由管理员按需手补（座位编制是结构性决定，不自动扩张）。
    let _ = (studio_seats, workspaces);
    default_doc()
}

// ---------- 绑定操作 ----------

pub fn binding_for<'a>(doc: &'a SeatsDoc, seat_id: &str) -> Option<&'a SeatBinding> {
    doc.bindings.iter().find(|b| b.seat == seat_id)
}

/// 改绑（或首次绑定）：座位必须已在编制里声明且已有绑定条目——座位永不变，
/// 绑定表只许改字段，不许增删座位。返回改前的绑定快照。
pub fn set_binding(
    doc: &mut SeatsDoc,
    seat_id: &str,
    person: Option<&str>,
    skills_dir: Option<&str>,
    persona: Option<&str>,
    display_name: Option<&str>,
) -> Result<SeatBinding, String> {
    if !seat_declared(doc, seat_id) {
        return Err(format!(
            "座位 {} 不在编制内（座位永不变，扩编属结构性变更；查 groups）",
            seat_id
        ));
    }
    let Some(b) = doc.bindings.iter_mut().find(|b| b.seat == seat_id) else {
        return Err(format!("座位 {} 没有绑定条目（先 init 生成）", seat_id));
    };
    let before = b.clone();
    if let Some(v) = person {
        b.person = v.to_string();
    }
    if let Some(v) = skills_dir {
        b.skills_dir = v.to_string();
    }
    if let Some(v) = persona {
        b.persona = v.to_string();
    }
    if let Some(v) = display_name {
        b.display_name = v.to_string();
    }
    Ok(before)
}

/// 按角色＋组名（大小写不敏感）解析本进程的座位 id（无提示版，测试与兼容入口；
/// 生产路径走 resolve_seat_id_hinted）。
/// captain→该组第一个 cap 席；footman→<组>:footman1（DEV-TAO-3 起编号，旧绑定
/// 文件只有裸 footman 时照回裸写法）；solo/resident→第一个 solo/常驻席
/// （Resident 按 wiki、vnc、mechanics 的顺序取表里有的第一个）。
#[cfg_attr(not(test), allow(dead_code))]
pub fn resolve_seat_id(doc: &SeatsDoc, role: &str, group_tail: &str) -> Option<String> {
    resolve_seat_id_hinted(doc, role, group_tail, "")
}

/// 带「座位标签提示」的解析（DEV-TAO-3）：同组同类多席（如 cap1 组的
/// footman1/footman2）靠提示各领各的——提示取 studio 席位标签（footman2 这类，
/// 大小写不敏感）。组名合规则（cap<N>／solo<N>）的组一律按规则解析：在不在
/// 表里都一样，不看编制数、不看绑定条目——队长位回 `<组>:cap1`、单人位回
/// `<组>:solo1`，帮手位提示形如 footman<N>（N≥1 整数）点 `<组>:footman<N>`、
/// 没提示或形状不对回 `<组>:footman1`；规则组没有常驻位。组的类别与座的类别
/// 对不上（solo 组问队长位或帮手位、cap 组问单人位）解析不到。其余组（Resident、
/// 旧座位文件里的组名）按表解析：常驻席提示写职能名（wiki／vnc／mechanics）
/// 直接点到 Resident:<职能名>，没提示按 wiki、vnc、mechanics 的顺序取表里
/// 第一个；旧绑定文件只有裸 footman／带编号常驻座位的兼容路保留。
pub fn resolve_seat_id_hinted(
    doc: &SeatsDoc,
    role: &str,
    group_tail: &str,
    hint: &str,
) -> Option<String> {
    let role = role.trim().to_ascii_lowercase();
    let tail = group_tail.trim().to_ascii_lowercase();
    if tail.is_empty() {
        return None;
    }
    let class = match role.as_str() {
        "captain" | "cap" => SeatClass::Cap,
        "footman" => SeatClass::Footman,
        "solo" => SeatClass::Solo,
        "resident" | "warden" => SeatClass::Warden,
        _ => return None,
    };
    // 规则组（组名形如 cap<N>／solo<N>）一律按规则解析：在不在表里都一样，
    // 不看编制数、不看绑定条目（表里的 cap1 与表外的 cap2 同一套答法）。
    if let Some(is_cap_group) = group_rule(&tail) {
        // 表里有这个组就用表里的键名（大小写照表），没有用输入的小写写法
        let group = doc
            .groups
            .keys()
            .find(|g| g.to_ascii_lowercase() == tail)
            .cloned()
            .unwrap_or(tail);
        let h = hint.trim().to_ascii_lowercase();
        // 组的类别与座的类别必须对得上：cap 组只有队长位与帮手位，solo 组只有单人位
        return match (is_cap_group, class) {
            // 队长位恰 1 个，不管提示
            (true, SeatClass::Cap) => Some(format!("{}:cap1", group)),
            // 帮手位不限数：提示 footman<N> 点自己，否则回第一个
            (true, SeatClass::Footman) => {
                let numbered = h
                    .strip_prefix("footman")
                    .filter(|n| !n.is_empty() && n.chars().all(|c| c.is_ascii_digit()))
                    .and_then(|n| n.parse::<u32>().ok())
                    .filter(|num| *num >= 1);
                Some(match numbered {
                    Some(num) => format!("{}:footman{}", group, num),
                    None => format!("{}:footman1", group),
                })
            }
            // 单人位恰 1 个，不管提示
            (false, SeatClass::Solo) => Some(format!("{}:solo1", group)),
            // cap 组没有单人位、常驻位；solo 组没有队长位、帮手位、常驻位
            _ => None,
        };
    }
    // 其余组：表里大小写不敏感找，不在表里解析不到
    let group = doc
        .groups
        .keys()
        .find(|g| g.to_ascii_lowercase() == tail)?
        .clone();
    let spec = doc.groups.get(&group);
    let count = match class {
        SeatClass::Cap => spec.map(|s| s.cap).unwrap_or(0),
        SeatClass::Footman => spec.map(|s| s.footman).unwrap_or(0),
        SeatClass::Solo => spec.map(|s| s.solo).unwrap_or(0),
        SeatClass::Warden => spec.map(|s| s.warden).unwrap_or(0),
    };
    if count == 0 {
        return None;
    }
    let prefix = class.as_str();
    let has_binding = |seat: &str| doc.bindings.iter().any(|b| b.seat == seat);
    // 提示（如 warden2）：与类别前缀＋编号对上、在编制内且有这条绑定 → 点它
    let h = hint.trim().to_ascii_lowercase();
    if let Some(n) = h.strip_prefix(prefix) {
        if let Ok(num) = n.parse::<u32>() {
            if num >= 1 {
                let cand = format!("{}:{}{}", group, prefix, num);
                if seat_declared(doc, &cand) && has_binding(&cand) {
                    return Some(cand);
                }
            }
        }
    }
    // 常驻席标签提示直接写职能名（wiki／vnc／mechanics）→ 点到 Resident:<职能名>
    if class == SeatClass::Warden && matches!(h.as_str(), "wiki" | "vnc" | "mechanics") {
        let cand = format!("{}:{}", group, h);
        if has_binding(&cand) {
            return Some(cand);
        }
    }
    // 提示对不上编号时按「人格／显示名」匹配（DEV-TAO-3：常驻席标签写职能名
    // wiki/vnc——绑定表里 person/display_name 写着谁，提示就用谁）。
    if !h.is_empty() {
        let cand = doc
            .bindings
            .iter()
            .find(|b| {
                b.seat.starts_with(&format!("{}:", group))
                    && parse_seat_id(&b.seat).map(|(g, c, _)| g == *group && c == class).unwrap_or(false)
                    && (b.person.to_ascii_lowercase() == h || b.display_name.to_ascii_lowercase() == h)
            })
            .map(|b| b.seat.clone());
        if let Some(seat_id) = cand {
            return Some(seat_id);
        }
    }
    if class == SeatClass::Warden {
        // 常驻位用职能名当座位号：按 wiki、vnc、mechanics 的顺序取表里有的第一个
        if let Some(f) = ["wiki", "vnc", "mechanics"]
            .iter()
            .map(|f| format!("{}:{}", group, f))
            .find(|cand| has_binding(cand))
        {
            return Some(f);
        }
        // 旧绑定文件还是带编号的常驻座位 → 照旧按序取（兼容旧文件）
        return (1..=count)
            .map(|n| format!("{}:{}{}", group, prefix, n))
            .find(|id| has_binding(id));
    }
    (1..=count)
        .map(|n| format!("{}:{}{}", group, prefix, n))
        .find(|id| has_binding(id))
        // 编制内没有带编号的绑定条目（旧绑定文件只有裸 footman）→ 回裸写法
        .or_else(|| {
            if class == SeatClass::Footman && has_binding(&format!("{}:footman", group)) {
                Some(format!("{}:footman", group))
            } else {
                None
            }
        })
}

// ---------- 技能装配（两类合并） ----------

/// 工位职能技能目录（跟座位走）：cap→captain、footman→footman，
/// 所有座位都带 desktop-browser 通用技能；目录不存在的不算。
pub fn function_skill_dirs_in(base: &Path, seat_id: &str) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Some((_, class, _)) = parse_seat_id(seat_id) {
        if let Some(dir) = class.function_dir() {
            let p = base.join(dir);
            if p.is_dir() {
                out.push(p);
            }
        }
    }
    let common = base.join("desktop-browser");
    if common.is_dir() {
        out.push(common);
    }
    out
}

/// 合并装配目录：①职能技能 ②绑定人 skills_dir（去重，保序；职能在前＝同名
/// 技能职能优先）。绑定的 skills_dir 支持冒号分隔多目录（DEV-TAO-4）；目录
/// 不存在时跳过（不报错——人格技能可后补）。
pub fn assemble_dirs_in(base: &Path, doc: &SeatsDoc, seat_id: &str) -> Vec<PathBuf> {
    let mut out = function_skill_dirs_in(base, seat_id);
    if let Some(b) = binding_for(doc, seat_id) {
        for part in b.skills_dir.split(':') {
            if part.trim().is_empty() {
                continue;
            }
            let p = PathBuf::from(part);
            if p.is_dir() && !out.contains(&p) {
                out.push(p);
            }
        }
    }
    out
}

/// 人格文读取：persona 指文件→直接读；指目录→读其中 PERSONALITY.md；
/// 都不成立→None。上限 8000 字符（系统提示词不无限膨胀）。
pub fn persona_text(persona: &str) -> Option<String> {
    if persona.trim().is_empty() {
        return None;
    }
    let p = Path::new(persona);
    let file = if p.is_file() {
        p.to_path_buf()
    } else if p.is_dir() {
        let f = p.join("PERSONALITY.md");
        if f.is_file() {
            f
        } else {
            return None;
        }
    } else {
        return None;
    };
    let text = std::fs::read_to_string(&file).ok()?;
    let t: String = text.chars().take(8000).collect();
    Some(t)
}

/// 换手线取值：绑定覆盖 > 默认。
pub fn handover_cfg_for(doc: Option<&SeatsDoc>, seat_id: Option<&str>) -> HandoverCfg {
    if let (Some(doc), Some(seat)) = (doc, seat_id) {
        if let Some(b) = binding_for(doc, seat) {
            if let Some(h) = &b.handover {
                return h.clone();
            }
        }
    }
    HandoverCfg::default()
}

// ---------- seats 子命令（不依赖 API key） ----------

pub const SEATS_USAGE: &str = "tao-agent seats — 座位编制与绑定（不依赖 API key）

用法:
  seats init [--force] [--seats-file <文件>]          生成座位绑定文件（已存在不覆盖）
  seats list [--seats-file <文件>]                    列出编制与绑定
  seats bind <座位> [--person 人] [--skills-dir 目录]
            [--persona 文件] [--display-name 名]
            [--seats-file <文件>]                     改绑（座位本身不变）
  seats resolve --role <角色> --group-tail <组名尾段>
            [--hint <座位标签>] [--seats-file <文件>]  解析本进程座位 id
            （--hint 取 studio 席位标签如 footman2：同组同类多席各领各的）
  seats skills <座位> [--seats-file <文件>]           干跑：列出装配的技能（清单）
座位 id 写法：<组>:<座位>，如 cap1:cap1 / cap1:footman1 / Resident:wiki。";

/// `seats` 子命令入口。退出码 0=成功、2=用法错误、1=执行失败。
pub fn cli_main(args: &[String]) -> i32 {
    let (flags, rest) = crate::dispatch::split_flags(args);
    let file: PathBuf = flags
        .get("seats-file")
        .map(PathBuf::from)
        .or_else(|| default_path())
        .unwrap_or_else(|| PathBuf::from(DEFAULT_SEATS_FILE));
    let sub = rest.first().map(|s| s.as_str()).unwrap_or("");
    match sub {
        "init" => cmd_init(&file, flags.contains_key("force")),
        "list" => cmd_list(&file),
        "bind" => match rest.get(1) {
            Some(seat) => cmd_bind(&file, seat, &flags),
            None => {
                eprintln!("bind 需要座位参数");
                eprintln!("{}", SEATS_USAGE);
                2
            }
        },
        "resolve" => cmd_resolve(&file, &flags),
        "skills" => match rest.get(1) {
            Some(seat) => cmd_skills(&file, seat),
            None => {
                eprintln!("skills 需要座位参数");
                eprintln!("{}", SEATS_USAGE);
                2
            }
        },
        _ => {
            eprintln!("{}", SEATS_USAGE);
            2
        }
    }
}

fn load_or_complain(file: &Path) -> Result<SeatsDoc, String> {
    load(file).map_err(|e| {
        format!(
            "{}（可用 `tao-agent seats init --seats-file {}` 生成）",
            e,
            file.display()
        )
    })
}

fn cmd_init(file: &Path, force: bool) -> i32 {
    if file.exists() && !force {
        println!("已存在 {}，不覆盖（要重建加 --force）", file.display());
        return 0;
    }
    let doc = build_init_doc(None, None);
    match save(file, &doc) {
        Ok(()) => {
            println!(
                "已生成 {}（{} 组、{} 个座位绑定）",
                file.display(),
                doc.groups.len(),
                doc.bindings.len()
            );
            0
        }
        Err(e) => {
            eprintln!("{}", e);
            1
        }
    }
}

fn cmd_list(file: &Path) -> i32 {
    let doc = match load_or_complain(file) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    for (g, spec) in &doc.groups {
        println!(
            "组 {}：cap{} footman{} solo{} warden{}",
            g, spec.cap, spec.footman, spec.solo, spec.warden
        );
    }
    for b in &doc.bindings {
        println!(
            "- {} person={} skills_dir={} persona={} display={}",
            b.seat,
            if b.person.is_empty() { "（空）" } else { &b.person },
            if b.skills_dir.is_empty() { "（空）" } else { &b.skills_dir },
            if b.persona.is_empty() { "（空）" } else { &b.persona },
            if b.display_name.is_empty() { "（空）" } else { &b.display_name },
        );
    }
    0
}

fn cmd_bind(file: &Path, seat: &str, flags: &std::collections::HashMap<String, String>) -> i32 {
    let mut doc = match load_or_complain(file) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    let get = |k: &str| flags.get(k).map(|s| s.as_str());
    match set_binding(
        &mut doc,
        seat,
        get("person"),
        get("skills-dir"),
        get("persona"),
        get("display-name"),
    ) {
        Ok(before) => {
            if let Err(e) = save(file, &doc) {
                eprintln!("{}", e);
                return 1;
            }
            let nb = binding_for(&doc, seat).unwrap();
            println!(
                "已改绑 {}：person「{}→{}」skills_dir「{}→{}」display「{}→{}」（相关席位下次启动或清场后按新绑定重装）",
                seat,
                before.person,
                nb.person,
                if before.skills_dir.is_empty() { "空" } else { &before.skills_dir },
                if nb.skills_dir.is_empty() { "空" } else { &nb.skills_dir },
                before.display_name,
                nb.display_name,
            );
            0
        }
        Err(e) => {
            eprintln!("{}", e);
            1
        }
    }
}

fn cmd_resolve(file: &Path, flags: &std::collections::HashMap<String, String>) -> i32 {
    let doc = match load_or_complain(file) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    let role = match flags.get("role") {
        Some(r) => r,
        None => {
            eprintln!("resolve 需要 --role（captain|footman|solo|resident）");
            return 2;
        }
    };
    let tail = match flags.get("group-tail") {
        Some(t) => t,
        None => {
            eprintln!("resolve 需要 --group-tail（工作目录尾段，如 cap1）");
            return 2;
        }
    };
    match resolve_seat_id_hinted(&doc, role, tail, flags.get("hint").map(|s| s.as_str()).unwrap_or("")) {
        Some(id) => {
            println!("{}", id);
            0
        }
        None => {
            eprintln!("解析不到座位（role={} tail={}）：查绑定表编制", role, tail);
            1
        }
    }
}

fn cmd_skills(file: &Path, seat: &str) -> i32 {
    let doc = match load_or_complain(file) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{}", e);
            return 1;
        }
    };
    if !seat_declared(&doc, seat) {
        eprintln!("座位 {} 不在编制内", seat);
        return 1;
    }
    let dirs = assemble_dirs_in(Path::new(SKILLS_BASE), &doc, seat);
    if dirs.is_empty() {
        println!("（{}：没有可装配的技能目录）", seat);
        return 0;
    }
    println!("{} 装配目录：", seat);
    for d in &dirs {
        println!("- {}", d.display());
    }
    let loader = crate::skill::SkillLoader::load_many(&dirs);
    println!("技能清单（{} 项）：", loader.entries.len());
    for e in &loader.entries {
        println!("- {}: {}", e.name, e.description);
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn doc() -> SeatsDoc {
        default_doc()
    }

    fn tmpfile(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("tao-seats-{}-{}", tag, std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        d.join("tao-seats.json")
    }

    #[test]
    fn test_parse_seat_id() {
        assert_eq!(
            parse_seat_id("cap1:cap1"),
            Some(("cap1".into(), SeatClass::Cap, 1))
        );
        assert_eq!(
            parse_seat_id("cap1:footman"),
            Some(("cap1".into(), SeatClass::Footman, 0))
        );
        assert_eq!(
            parse_seat_id("cap1:footman2"),
            Some(("cap1".into(), SeatClass::Footman, 2))
        );
        // 常驻位用职能名当座位号：wiki=1、vnc=2、mechanics=3
        assert_eq!(
            parse_seat_id("Resident:wiki"),
            Some(("Resident".into(), SeatClass::Warden, 1))
        );
        assert_eq!(
            parse_seat_id("Resident:vnc"),
            Some(("Resident".into(), SeatClass::Warden, 2))
        );
        assert_eq!(
            parse_seat_id("Resident:mechanics"),
            Some(("Resident".into(), SeatClass::Warden, 3))
        );
        assert_eq!(parse_seat_id("cap1:cap"), None, "缺序号");
        assert_eq!(parse_seat_id("cap1:cap0"), None, "序号 0 非法");
        assert_eq!(parse_seat_id("cap1:footman0"), None, "帮手序号 0 非法");
        assert_eq!(parse_seat_id(":cap1"), None);
        assert_eq!(parse_seat_id("cap1:"), None);
        assert_eq!(parse_seat_id("cap1:bogus1"), None);
        assert_eq!(parse_seat_id("没有冒号"), None);
    }

    #[test]
    fn test_seat_declared() {
        let d = doc();
        assert!(seat_declared(&d, "cap1:cap1"));
        assert!(!seat_declared(&d, "cap1:cap2"), "cap 组队长位恰 1 个");
        assert!(seat_declared(&d, "cap1:footman"), "裸写法：有帮手位就合法");
        assert!(seat_declared(&d, "cap1:footman1"));
        assert!(seat_declared(&d, "cap1:footman2"));
        assert!(seat_declared(&d, "cap1:footman3"), "cap 组帮手不限数（表里写 2 也不管）");
        assert!(seat_declared(&d, "solo1:solo1"));
        assert!(!seat_declared(&d, "solo1:solo2"), "solo 组单人位恰 1 个");
        assert!(!seat_declared(&d, "solo1:footman"), "solo 组没有帮手位");
        assert!(seat_declared(&d, "Resident:wiki"));
        assert!(seat_declared(&d, "Resident:vnc"));
        assert!(seat_declared(&d, "Resident:mechanics"));
        assert!(!seat_declared(&d, "Resident:solo1"), "Resident 没 solo");
        assert!(!seat_declared(&d, "Nope:cap1"));
    }

    #[test]
    fn test_rule_groups_declared_without_table_entry() {
        let d = doc();
        // 增组与增单人按规则认：表里没有这个组、没有绑定条目也判合法
        assert!(seat_declared(&d, "cap2:cap1"), "cap2 组队长位恰 1 个");
        assert!(seat_declared(&d, "cap2:footman3"), "cap 组帮手不限数");
        assert!(seat_declared(&d, "cap1:footman3"), "cap1 在表里也按规则：帮手不限数");
        assert!(seat_declared(&d, "solo2:solo1"), "solo2 组单人位恰 1 个");
        // 越出规则的不合法
        assert!(!seat_declared(&d, "cap2:cap2"), "队长位只有一个");
        assert!(!seat_declared(&d, "solo1:solo2"), "单人位只有一个");
        assert!(!seat_declared(&d, "cap2:solo1"), "cap 组没有单人位");
        assert!(!seat_declared(&d, "solo2:footman1"), "solo 组没有帮手位");
        assert!(!seat_declared(&d, "Audrey:cap1"), "旧组名不合规则又不在表里，不认");
    }

    #[test]
    fn test_load_save_roundtrip_and_missing() {
        let p = tmpfile("rt");
        assert!(load(&p).is_err(), "不存在的文件应报错");
        let d = doc();
        save(&p, &d).unwrap();
        let d2 = load(&p).unwrap();
        assert_eq!(d2.version, 2);
        assert_eq!(d2.bindings.len(), d.bindings.len());
        assert_eq!(d2.groups.get("cap1").unwrap().cap, 1);
        // 原子写不留临时文件
        assert!(!p.with_extension(format!("tmp-{}", std::process::id())).exists());
        std::fs::remove_dir_all(p.parent().unwrap()).ok();
    }

    #[test]
    fn test_set_binding_rebind_changes_assembly() {
        let mut d = doc();
        // 改绑前：footman1 没有人格技能
        let base = Path::new("/nonexistent-tao-skills");
        assert!(assemble_dirs_in(base, &d, "cap1:footman1").is_empty());
        // cap1 从队长位调到帮手位：先给队长位绑一个真实存在的技能目录
        let dir = std::env::temp_dir().join(format!("tao-seats-ask-{}", std::process::id()));
        let sd = dir.join("cap1-special");
        std::fs::create_dir_all(&sd).unwrap();
        set_binding(&mut d, "cap1:cap1", None, Some(sd.to_str().unwrap()), None, None).unwrap();
        set_binding(&mut d, "cap1:footman1", Some("cap1"), Some(sd.to_str().unwrap()), None, None).unwrap();
        set_binding(&mut d, "cap1:cap1", Some(""), Some(""), None, None).unwrap();
        let dirs2 = assemble_dirs_in(base, &d, "cap1:footman1");
        assert!(dirs2.contains(&sd), "footman1 应跟人拿到 cap1 技能");
        assert!(assemble_dirs_in(base, &d, "cap1:cap1").is_empty(), "队长位已空绑");
        // 改绑不存在的座位 → 拒
        assert!(set_binding(&mut d, "cap1:cap9", Some("x"), None, None, None).is_err());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_resolve_seat_id() {
        let d = doc();
        assert_eq!(resolve_seat_id(&d, "captain", "cap1").as_deref(), Some("cap1:cap1"));
        assert_eq!(resolve_seat_id(&d, "footman", "cap1").as_deref(), Some("cap1:footman1"));
        assert_eq!(resolve_seat_id(&d, "solo", "solo1").as_deref(), Some("solo1:solo1"));
        // 常驻席无提示：按 wiki、vnc、mechanics 的顺序取表里有的第一个
        assert_eq!(resolve_seat_id(&d, "resident", "resident").as_deref(), Some("Resident:wiki"));
        // 增组按规则认：cap2 不在表里也解析得到
        assert_eq!(resolve_seat_id(&d, "captain", "cap2").as_deref(), Some("cap2:cap1"));
        assert_eq!(resolve_seat_id(&d, "captain", "nope"), None);
        assert_eq!(resolve_seat_id(&d, "bogus", "cap1"), None);
    }

    #[test]
    fn test_resolve_seat_id_hinted() {
        let d = doc();
        // 提示精确点座：同组两个帮手各领各的（DEV-TAO-3 核心诉求）
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "footman2").as_deref(),
            Some("cap1:footman2")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "FOOTMAN1").as_deref(),
            Some("cap1:footman1")
        );
        // 无提示按序取第一个
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "").as_deref(),
            Some("cap1:footman1")
        );
        // 规则组在表里也一律按规则：提示 footman3／footman9 各点到自己
        //（不看编制数、不看绑定条目）
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "footman3").as_deref(),
            Some("cap1:footman3")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "footman9").as_deref(),
            Some("cap1:footman9")
        );
        // 队长位不管提示，恒回 cap1
        assert_eq!(
            resolve_seat_id_hinted(&d, "captain", "cap1", "cap2").as_deref(),
            Some("cap1:cap1")
        );
        // 常驻席：标签提示写职能名 → 直接点到 Resident:<职能名>
        assert_eq!(
            resolve_seat_id_hinted(&d, "resident", "resident", "vnc").as_deref(),
            Some("Resident:vnc")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "resident", "resident", "wiki").as_deref(),
            Some("Resident:wiki")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "resident", "resident", "mechanics").as_deref(),
            Some("Resident:mechanics")
        );
        // 无提示按 wiki、vnc、mechanics 的顺序取表里第一个
        assert_eq!(
            resolve_seat_id_hinted(&d, "resident", "resident", "").as_deref(),
            Some("Resident:wiki")
        );
        // 标签大小写不敏感：按显示名匹配
        assert_eq!(
            resolve_seat_id_hinted(&d, "resident", "resident", "Wiki").as_deref(),
            Some("Resident:wiki")
        );
        // 增组与增单人：不在表里也解析（队长位/单人位恰 1 个、帮手不限数）
        assert_eq!(
            resolve_seat_id_hinted(&d, "captain", "cap2", "").as_deref(),
            Some("cap2:cap1")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "captain", "cap2", "cap2").as_deref(),
            Some("cap2:cap1")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap2", "footman3").as_deref(),
            Some("cap2:footman3")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "solo", "solo2", "").as_deref(),
            Some("solo2:solo1")
        );
        // 无主座位提示对不上 → 仍按序取第一个
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "随便什么").as_deref(),
            Some("cap1:footman1")
        );
        // 旧绑定文件（非规则组的旧组名、只有裸 footman、无编号）→ 回裸写法不丢座位
        let mut legacy = SeatsDoc { version: 1, ..Default::default() };
        legacy.groups.insert(
            "Audrey".to_string(),
            GroupSpec { cap: 0, footman: 1, solo: 0, warden: 0 },
        );
        legacy.bindings.push(SeatBinding { seat: "Audrey:footman".to_string(), ..Default::default() });
        assert_eq!(
            resolve_seat_id_hinted(&legacy, "footman", "audrey", "footman1").as_deref(),
            Some("Audrey:footman")
        );
        // 旧绑定文件（常驻还是带编号座位、没有职能名座位）→ 照旧按序取
        let mut legacy_res = doc();
        legacy_res.bindings.retain(|b| !b.seat.starts_with("Resident:"));
        legacy_res.bindings.push(SeatBinding { seat: "Resident:warden1".to_string(), ..Default::default() });
        assert_eq!(
            resolve_seat_id_hinted(&legacy_res, "resident", "resident", "").as_deref(),
            Some("Resident:warden1")
        );
    }

    #[test]
    fn test_resolve_rule_group_ignores_table_and_bindings() {
        // 规则组（cap<N>／solo<N>）的解析不看编制数、不看绑定条目：
        // cap1 帮手编制改成 1、footman2 的绑定删掉，提示 footman2 仍点到自己
        let mut d = doc();
        d.groups.get_mut("cap1").unwrap().footman = 1;
        d.bindings.retain(|b| b.seat != "cap1:footman2");
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "footman2").as_deref(),
            Some("cap1:footman2")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "footman", "cap1", "footman9").as_deref(),
            Some("cap1:footman9")
        );
        assert_eq!(
            resolve_seat_id_hinted(&d, "captain", "cap1", "cap2").as_deref(),
            Some("cap1:cap1")
        );
    }

    #[test]
    fn test_default_doc_display_names_and_persona_empty() {
        // 出厂七条绑定的显示名逐条钉住（vnc 的显示名曾经被误删成空）；persona 一律为空
        let d = default_doc();
        let got: Vec<(&str, &str, &str)> = d
            .bindings
            .iter()
            .map(|b| (b.seat.as_str(), b.display_name.as_str(), b.persona.as_str()))
            .collect();
        assert_eq!(
            got,
            vec![
                ("cap1:cap1", "cap1", ""),
                ("cap1:footman1", "", ""),
                ("cap1:footman2", "", ""),
                ("solo1:solo1", "", ""),
                ("Resident:wiki", "wiki", ""),
                ("Resident:vnc", "vnc", ""),
                ("Resident:mechanics", "mechanics", ""),
            ]
        );
    }

    #[test]
    fn test_rule_group_class_must_match_group_kind() {
        let d = default_doc();
        // solo 组没有队长位、帮手位、常驻位
        for (role, tail, hint) in [
            ("captain", "solo1", ""), ("captain", "solo2", "cap1"),
            ("footman", "solo1", ""), ("footman", "solo1", "footman1"), ("footman", "solo3", "footman2"),
            ("resident", "solo1", ""),
        ] {
            assert_eq!(resolve_seat_id_hinted(&d, role, tail, hint), None,
                       "solo 组不该答出座位：{} {} {:?}", role, tail, hint);
        }
        // cap 组没有单人位、常驻位
        for (role, tail, hint) in [
            ("solo", "cap1", ""), ("solo", "cap2", "solo1"),
            ("resident", "cap1", ""),
        ] {
            assert_eq!(resolve_seat_id_hinted(&d, role, tail, hint), None,
                       "cap 组不该答出座位：{} {} {:?}", role, tail, hint);
        }
        // 该答的照答
        assert_eq!(resolve_seat_id_hinted(&d, "captain", "cap2", "").as_deref(), Some("cap2:cap1"));
        assert_eq!(resolve_seat_id_hinted(&d, "solo", "solo2", "").as_deref(), Some("solo2:solo1"));
    }

    #[test]
    fn test_rule_group_answers_are_always_declared() {
        let d = default_doc();
        for tail in ["cap1", "cap2", "cap10", "solo1", "solo2"] {
            for role in ["captain", "cap", "footman", "solo", "resident", "warden"] {
                for hint in ["", "cap1", "footman1", "footman3", "solo1", "随便什么"] {
                    if let Some(id) = resolve_seat_id_hinted(&d, role, tail, hint) {
                        assert!(seat_declared(&d, &id),
                                "答出的座位 {} 必须］数（{} {} {:?}）", id, role, tail, hint);
                    }
                }
            }
        }
    }

    #[test]
    fn test_function_dirs_and_common() {
        let base = std::env::temp_dir().join(format!("tao-seats-fn-{}", std::process::id()));
        std::fs::create_dir_all(base.join("captain")).unwrap();
        std::fs::create_dir_all(base.join("footman")).unwrap();
        std::fs::create_dir_all(base.join("wiki")).unwrap();
        std::fs::create_dir_all(base.join("desktop-browser")).unwrap();
        let cap = function_skill_dirs_in(&base, "cap1:cap1");
        assert_eq!(cap.len(), 2, "cap＝captain＋desktop-browser：{:?}", cap);
        assert!(cap[0].ends_with("captain"));
        let fm = function_skill_dirs_in(&base, "cap1:footman");
        assert_eq!(fm.len(), 2);
        assert!(fm[0].ends_with("footman"));
        let wd = function_skill_dirs_in(&base, "Resident:wiki");
        assert_eq!(wd.len(), 2, "warden＝wiki 职能＋通用（DEV-TAO-4 起带职能目录）");
        assert!(wd[0].ends_with("wiki"));
        assert!(wd[1].ends_with("desktop-browser"));
        // 不存在的职能目录（solo）也不炸
        assert_eq!(function_skill_dirs_in(&base, "solo1:solo1").len(), 1);
        std::fs::remove_dir_all(&base).ok();
    }

    #[test]
    fn test_persona_text_file_and_dir() {
        let dir = std::env::temp_dir().join(format!("tao-seats-pe-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("PERSONALITY.md"), "你是测试人格。").unwrap();
        let got = persona_text(dir.to_str().unwrap()).unwrap();
        assert!(got.starts_with("你是测试人格"));
        assert!(persona_text(dir.join("直接文件.md").to_str().unwrap()).is_none());
        std::fs::write(dir.join("单文件.md"), "文件式人格").unwrap();
        assert_eq!(
            persona_text(dir.join("单文件.md").to_str().unwrap()).as_deref(),
            Some("文件式人格")
        );
        assert!(persona_text("").is_none());
        assert!(persona_text(dir.join("不存在").to_str().unwrap()).is_none());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_handover_cfg_default_and_override() {
        assert_eq!(HandoverCfg::default().prep_tokens, 450_000);
        assert_eq!(HandoverCfg::default().priority_tokens, 500_000);
        assert_eq!(HandoverCfg::default().remind_tokens, 550_000);
        assert!(HandoverCfg::default().enabled);
        // 无文档 → 默认
        assert_eq!(handover_cfg_for(None, Some("cap1:cap1")), HandoverCfg::default());
        // 座位覆盖生效
        let mut d = doc();
        d.bindings[1].handover = Some(HandoverCfg {
            enabled: false,
            prep_tokens: 10,
            priority_tokens: 20,
            remind_tokens: 30,
        });
        let h = handover_cfg_for(Some(&d), Some("cap1:footman1"));
        assert!(!h.enabled);
        assert_eq!(h.prep_tokens, 10);
        // 没覆盖的座位仍是默认
        assert_eq!(
            handover_cfg_for(Some(&d), Some("cap1:cap1")).prep_tokens,
            450_000
        );
    }

    #[test]
    fn test_cli_init_list_bind_resolve_roundtrip() {
        let p = tmpfile("cli");
        let f = p.to_string_lossy().to_string();
        let mk = |a: &[&str]| -> Vec<String> { a.iter().map(|s| s.to_string()).collect() };
        // init → 0；再 init 不覆盖 → 0
        assert_eq!(cli_main(&mk(&["init", "--seats-file", &f])), 0);
        let before = std::fs::read_to_string(&p).unwrap();
        assert_eq!(cli_main(&mk(&["init", "--seats-file", &f])), 0);
        assert_eq!(std::fs::read_to_string(&p).unwrap(), before);
        // bind 改绑 → 0；查无座位 → 1
        assert_eq!(
            cli_main(&mk(&["bind", "cap1:footman1", "--person", "cap1", "--seats-file", &f])),
            0
        );
        assert_eq!(
            cli_main(&mk(&["bind", "cap1:cap9", "--person", "x", "--seats-file", &f])),
            1
        );
        let d = load(&p).unwrap();
        assert_eq!(binding_for(&d, "cap1:footman1").unwrap().person, "cap1");
        // resolve：改绑后再 resolve captain 仍是 cap1:cap1（resolve 只认编制不认占用）
        assert_eq!(
            cli_main(&mk(&["resolve", "--role", "captain", "--group-tail", "cap1", "--seats-file", &f])),
            0
        );
        assert_eq!(
            cli_main(&mk(&["resolve", "--role", "captain", "--group-tail", "zzz", "--seats-file", &f])),
            1
        );
        // resolve --hint：帮手位按提示点编号（DEV-TAO-3）
        assert_eq!(
            cli_main(&mk(&["resolve", "--role", "footman", "--group-tail", "cap1", "--hint", "footman2", "--seats-file", &f])),
            0
        );
        // list → 0
        assert_eq!(cli_main(&mk(&["list", "--seats-file", &f])), 0);
        std::fs::remove_dir_all(p.parent().unwrap()).ok();
    }
}
