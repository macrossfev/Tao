//! 内置工具：Bash / Read / Write / Edit / Glob / Skill / Cron 三件 /
//! AskUserQuestion ＋ MCP 远端工具分发。

use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// 工具执行上下文：各子系统句柄＋提问卡输入源＋会话日志。
pub struct ToolContext<'a> {
    pub skills: Option<&'a crate::skill::SkillLoader>,
    pub scheduler: Option<&'a crate::cron::Scheduler>,
    pub mcp: Option<&'a mut crate::mcp::McpManager>,
    pub wiki: Option<&'a crate::wiki::Wiki>,
    pub log: &'a crate::jsonlog::JsonlLog,
    /// 提问卡的答案来源（真实模式=stdin，测试=闭包喂答案）。参数是渲染好的问题文本。
    pub ask_input: &'a mut dyn FnMut(&str) -> String,
    /// DEV-TAO-4：Read 读到本地图片时暂存的图片内容块（session 层取走拼进
    /// tool_result 块数组，模型真看到图）。execute 返回后由调用方取走清空。
    pub pending_images: Vec<Value>,
}

/// 单个工具的声明（拼进 API 请求 tools 数组）。
pub struct ToolDef {
    pub name: &'static str,
    pub description: &'static str,
    pub input_schema: Value,
}

impl ToolDef {
    pub fn to_json(&self) -> Value {
        json!({
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        })
    }
}

/// 内置工具声明。`include_skill` 为真时附上 Skill 工具。
pub fn builtin_tools(include_skill: bool) -> Vec<ToolDef> {
    let mut defs = vec![
        ToolDef {
            name: "AskUserQuestion",
            description: "向用户提问并等待回答。questions 数组（标准口径）每项 {header, question, multiSelect, options:[{label,description}]}；也兼容顶层 question/options 简写。用户可回选项编号（多选用逗号分隔）或自由文本；问题会在终端展示并等待用户输入。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "questions": {"type": "array", "description": "问题数组（标准口径）", "items": {
                        "type": "object", "properties": {
                            "header": {"type": "string"},
                            "question": {"type": "string"},
                            "multiSelect": {"type": "boolean"},
                            "options": {"type": "array", "items": {
                                "type": "object", "properties": {
                                    "label": {"type": "string"},
                                    "description": {"type": "string"}
                                }, "required": ["label"]
                            }}
                        }, "required": ["question"]
                    }},
                    "question": {"type": "string", "description": "完整的问题（简写兼容）"},
                    "options": {"type": "array", "description": "选项数组（简写兼容）", "items": {
                        "type": "object", "properties": {
                            "label": {"type": "string"},
                            "description": {"type": "string"}
                        }, "required": ["label"]
                    }},
                    "multiSelect": {"type": "boolean", "description": "允许多选（简写兼容）"}
                }
            }),
        },
        ToolDef {
            name: "CronCreate",
            description: "创建定时任务：type=once 用 delay_ms 延时触发一次；type=interval 用 interval_ms 周期触发（最小 100ms）。本席空闲时注入 message，错过多个周期只补一次，异常暂停待核对。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["once", "interval"]},
                    "delay_ms": {"type": "number", "description": "once：延时毫秒"},
                    "interval_ms": {"type": "number", "description": "interval：周期毫秒"},
                    "message": {"type": "string", "description": "触发时注入的消息"}
                },
                "required": ["type", "message"]
            }),
        },
        ToolDef {
            name: "CronList",
            description: "列出当前全部定时任务（id、类型、周期、消息）。",
            input_schema: json!({"type": "object", "properties": {}}),
        },
        ToolDef {
            name: "CronDelete",
            description: "按 id 删除一个定时任务。",
            input_schema: json!({
                "type": "object",
                "properties": {"id": {"type": "number"}},
                "required": ["id"]
            }),
        },
        ToolDef {
            name: "Bash",
            description: "在持久工作目录的 shell 里执行 bash 命令，返回 stdout/stderr 与退出码。可选 timeout 毫秒（默认 120000，上限 600000）。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的命令"},
                    "timeout": {"type": "number", "description": "超时毫秒数（可选）"},
                    "run_in_background": {"type": "boolean", "description": "后台执行并立即返回任务号，用 TaskOutput 查询"},
                    "description": {"type": "string", "description": "这条命令做什么（可选）"}
                },
                "required": ["command"]
            }),
        },
        ToolDef {
            name: "TaskOutput",
            description: "查看本席后台命令的状态、退出码和输出；省略 task_id 列出本席任务。结果不明禁止直接重跑。",
            input_schema: json!({"type":"object","properties":{"task_id":{"type":"string"}}}),
        },
        ToolDef {
            name: "Read",
            description: "读本地文件，返回带行号内容（cat -n 风格）；图片文件（png/jpg/jpeg/gif/webp/bmp）按图片内容块附给模型，过大的先自动压缩。offset 为起始行（1 起），limit 为行数（默认 2000，图片不适用）。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "文件绝对路径"},
                    "offset": {"type": "number", "description": "起始行号（可选）"},
                    "limit": {"type": "number", "description": "读取行数上限（可选）"}
                },
                "required": ["file_path"]
            }),
        },
        ToolDef {
            name: "Write",
            description: "写文件（整文件覆盖；父目录不存在会自动创建）。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "content": {"type": "string"}
                },
                "required": ["file_path", "content"]
            }),
        },
        ToolDef {
            name: "Edit",
            description: "对文件做精确字符串替换。old_string 必须在文件中唯一（除非 replace_all=true）。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "replace_all": {"type": "boolean", "description": "替换全部匹配（可选）"}
                },
                "required": ["file_path", "old_string", "new_string"]
            }),
        },
        ToolDef {
            name: "Glob",
            description: "按通配符模式列文件（支持 ** / * / ?）。path 为搜索根目录（默认当前目录）。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "搜索根目录（可选）"}
                },
                "required": ["pattern"]
            }),
        },
    ];
    if include_skill {
        defs.push(ToolDef {
            name: "Skill",
            description: "按名字读取一个 Skill 的完整 SKILL.md 内容（可用技能清单见系统提示词）。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "技能名（frontmatter 的 name）"}
                },
                "required": ["name"]
            }),
        });
    }
    defs
}

/// 本地知识库三工具声明（T-RUST-7）。接线了 --wiki-dir／默认库时附上。
pub fn wiki_tools() -> Vec<ToolDef> {
    vec![
        ToolDef {
            name: "WikiSearch",
            description: "本地知识库关键词检索（只扫 notes/，多词全命中＝AND，按命中数排序，最多 20 条）。动手前先查在册是通则。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "关键词，多个用空格分开（AND 逻辑）"}
                },
                "required": ["query"]
            }),
        },
        ToolDef {
            name: "WikiRead",
            description: "读知识库一个页面（notes/ 或全库任意路径，越界拒绝；缺 .md 后缀自动补试）。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对知识库根目录的路径，如 notes/某页.md"}
                },
                "required": ["path"]
            }),
        },
        ToolDef {
            name: "WikiRawPut",
            description: "往知识库 raw/ 收件箱投一条带 frontmatter 的草稿（type/date/source/tags 自动补，同名自动缀 -2）。经验、坑、规程先落收件箱，不直写 notes/。",
            input_schema: json!({
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "草稿正文（markdown）"},
                    "title": {"type": "string", "description": "标题（可选，进 frontmatter 与文件名）"},
                    "filename": {"type": "string", "description": "文件名（可选，默认 YYYYMMDD-标题.md）"},
                    "type": {"type": "string", "description": "条目类型（可选，默认 note）"},
                    "tags": {"type": ["string", "array"], "description": "标签（逗号分隔字符串或数组，可选）"}
                },
                "required": ["content"]
            }),
        },
    ]
}

/// 执行一个工具调用。Ok=成功结果文本；Err=失败描述（作为 is_error 的 tool_result 回传）。
pub fn execute(name: &str, input: &Value, ctx: &mut ToolContext) -> Result<String, String> {
    match name {
        "Bash" if input["run_in_background"].as_bool() == Some(true) => {
            let timeout = get_u64(input, "timeout").unwrap_or(BASH_DEFAULT_TIMEOUT_MS).min(BASH_MAX_TIMEOUT_MS);
            crate::jobs::start(ctx.log, get_str(input, "command")?, timeout).map_err(|e| e.to_string())
        }
        "TaskOutput" => crate::jobs::query(ctx.log, input["task_id"].as_str().unwrap_or("")).map_err(|e| e.to_string()),
        "Bash" => bash(input),
        "Read" => read(input, ctx),
        "Write" => write(input),
        "Edit" => edit(input),
        "Glob" => glob_files(input),
        "Skill" => match ctx.skills {
            Some(s) => s.read_skill(input),
            None => Err("Skill 工具未启用：未提供 --skills-dir".to_string()),
        },
        "CronCreate" => match ctx.scheduler {
            Some(s) => crate::cron::cron_create(input, s),
            None => Err("定时器未启用".to_string()),
        },
        "CronList" => match ctx.scheduler {
            Some(s) => crate::cron::cron_list(input, s),
            None => Err("定时器未启用".to_string()),
        },
        "CronDelete" => match ctx.scheduler {
            Some(s) => crate::cron::cron_delete(input, s),
            None => Err("定时器未启用".to_string()),
        },
        "WikiSearch" => match ctx.wiki {
            Some(w) => crate::wiki::wiki_search(input, w),
            None => Err(format!(
                "知识库未启用：默认 {} 不存在且未提供 --wiki-dir",
                crate::wiki::DEFAULT_WIKI_DIR
            )),
        },
        "WikiRead" => match ctx.wiki {
            Some(w) => crate::wiki::wiki_read(input, w),
            None => Err(format!(
                "知识库未启用：默认 {} 不存在且未提供 --wiki-dir",
                crate::wiki::DEFAULT_WIKI_DIR
            )),
        },
        "WikiRawPut" => match ctx.wiki {
            Some(w) => crate::wiki::wiki_raw_put(input, w),
            None => Err(format!(
                "知识库未启用：默认 {} 不存在且未提供 --wiki-dir",
                crate::wiki::DEFAULT_WIKI_DIR
            )),
        },
        "AskUserQuestion" => ask_user(input, ctx),
        other if other.starts_with(crate::mcp::MCP_TOOL_PREFIX) => match ctx.mcp.as_mut() {
            Some(m) => m.call(other, input),
            None => Err(format!("MCP 未启用（无 --mcp-config），无法调用 {}", other)),
        },
        other => Err(format!("未知工具: {}", other)),
    }
}

// ---------- AskUserQuestion ----------

fn ask_user(input: &Value, ctx: &mut ToolContext) -> Result<String, String> {
    // questions 数组（claude 标准口径）优先；回落顶层 question/options 简写
    let q0 = input
        .get("questions")
        .and_then(|v| v.as_array())
        .and_then(|a| a.first());
    let (question, options, multi) = match q0 {
        Some(q) => (
            q.get("question")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
            q.get("options")
                .and_then(|v| v.as_array())
                .cloned()
                .unwrap_or_default(),
            q.get("multiSelect")
                .and_then(|v| v.as_bool())
                .unwrap_or(false),
        ),
        None => (
            get_str(input, "question")?.to_string(),
            input
                .get("options")
                .and_then(|v| v.as_array())
                .cloned()
                .unwrap_or_default(),
            input
                .get("multiSelect")
                .and_then(|v| v.as_bool())
                .unwrap_or(false),
        ),
    };
    if question.trim().is_empty() {
        return Err("缺少问题文本（question 或 questions[0].question）".to_string());
    }

    // 结构化提问事件：stdout 展示 + JSONL 留痕
    let mut render = format!("❓ [提问卡] {}\n", question);
    for (i, o) in options.iter().enumerate() {
        let label = o.get("label").and_then(|l| l.as_str()).unwrap_or("");
        let desc = o.get("description").and_then(|d| d.as_str()).unwrap_or("");
        render.push_str(&format!(
            "  {}. {}{}\n",
            i + 1,
            label,
            if desc.is_empty() {
                String::new()
            } else {
                format!("（{}）", desc)
            }
        ));
    }
    if options.is_empty() {
        render.push_str("请直接输入回答：");
    } else {
        render.push_str(if multi {
            "回复编号（逗号分隔可多选）或直接输入文字："
        } else {
            "回复编号或直接输入文字："
        });
    }
    ctx.log.write(json!({
        "type": "ask_user",
        "timestamp": crate::util::iso8601_now(),
        "message": {"question": question, "options": options, "multiSelect": multi},
    }));
    let answer = (ctx.ask_input)(&render);
    // 引擎班 ENG-2：答案来源回空串＝没作答（等答案时这一轮被停下，或标准输入关了）。
    // 记一条带 unanswered 的 answer 事件、回 Err：工具结果带错标，页面把这张提问卡记成
    // 「没答」、不再算待答；run_turn 下一步开头照旧查到中断标志，走「⛔ 本轮已停下」收尾。
    if answer.is_empty() {
        ctx.log.write(json!({
            "type": "answer",
            "timestamp": crate::util::iso8601_now(),
            "message": {"raw": "", "resolved": "", "unanswered": true},
        }));
        return Err("用户没有作答，这一轮已停下".to_string());
    }
    let resolved = if options.is_empty() {
        answer.clone()
    } else {
        resolve_answer(&answer, &options, multi)
    };
    ctx.log.write(json!({
        "type": "answer",
        "timestamp": crate::util::iso8601_now(),
        "message": {"raw": answer, "resolved": resolved},
    }));
    Ok(resolved)
}

/// 编号答案 → 选项文本；含非编号成分时按自由文本原样返回。
fn resolve_answer(answer: &str, opts: &[Value], multi: bool) -> String {
    let picks: Vec<&str> = answer
        .split([',', '，', ' '])
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .collect();
    if picks.is_empty() {
        return answer.to_string();
    }
    let mut labels = Vec::new();
    for p in &picks {
        match p.parse::<usize>() {
            Ok(n) if (1..=opts.len()).contains(&n) => labels.push(
                opts[n - 1]
                    .get("label")
                    .and_then(|l| l.as_str())
                    .unwrap_or(p)
                    .to_string(),
            ),
            _ => return answer.to_string(),
        }
    }
    if multi {
        // ASK-1：多选按选项顺序用「, 」拼——对齐原版提问卡的记录口径（toolUseResult.answers
        // 里就是「甲, 乙」；页面作答的核对与提问量尺都按这个口径比）。原先用「、」。
        labels.join(", ")
    } else if labels.len() == 1 {
        labels.remove(0)
    } else {
        answer.to_string()
    }
}

fn get_str<'a>(input: &'a Value, key: &str) -> Result<&'a str, String> {
    input
        .get(key)
        .and_then(|v| v.as_str())
        .ok_or_else(|| format!("缺少字符串参数 {}", key))
}

fn get_u64(input: &Value, key: &str) -> Option<u64> {
    input.get(key).and_then(|v| v.as_u64())
}

// ---------- Bash ----------

const BASH_DEFAULT_TIMEOUT_MS: u64 = 120_000;
const BASH_MAX_TIMEOUT_MS: u64 = 600_000;
const MAX_OUTPUT: usize = 30_000;

fn truncate(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        return s.to_string();
    }
    let cut: String = s.chars().take(max).collect();
    format!("{}\n…[输出截断，原长 {} 字符]", cut, s.chars().count())
}

fn bash(input: &Value) -> Result<String, String> {
    let command = get_str(input, "command")?;
    let timeout_ms = get_u64(input, "timeout")
        .unwrap_or(BASH_DEFAULT_TIMEOUT_MS)
        .min(BASH_MAX_TIMEOUT_MS);

    let tmp = std::env::temp_dir();
    let uniq = format!(
        "tao-bash-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos()
    );
    let out_path = tmp.join(format!("{}.out", uniq));
    let err_path = tmp.join(format!("{}.err", uniq));

    let out_file = std::fs::File::create(&out_path)
        .map_err(|e| format!("创建临时输出文件失败: {}", e))?;
    let err_file = std::fs::File::create(&err_path)
        .map_err(|e| format!("创建临时错误文件失败: {}", e))?;

    let started = Instant::now();
    let mut child = Command::new("bash")
        .arg("-c")
        .arg(command)
        .stdin(Stdio::null())
        .stdout(Stdio::from(out_file))
        .stderr(Stdio::from(err_file))
        .spawn()
        .map_err(|e| format!("spawn 失败: {}", e))?;

    let deadline = Duration::from_millis(timeout_ms);
    let status;
    let mut timed_out = false;
    loop {
        match child.try_wait() {
            Ok(Some(st)) => {
                status = Some(st);
                break;
            }
            Ok(None) => {
                if started.elapsed() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    timed_out = true;
                    status = None;
                    break;
                }
                std::thread::sleep(Duration::from_millis(30));
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("等待进程失败: {}", e));
            }
        }
    }

    let stdout_s = std::fs::read_to_string(&out_path).unwrap_or_default();
    let stderr_s = std::fs::read_to_string(&err_path).unwrap_or_default();
    let _ = std::fs::remove_file(&out_path);
    let _ = std::fs::remove_file(&err_path);

    let mut text = String::new();
    if timed_out {
        text.push_str(&format!(
            "<超时：{}ms 后被终止，未产生退出码>\n",
            timeout_ms
        ));
    } else if let Some(st) = status {
        if !st.success() {
            text.push_str(&format!("<退出码 {}>\n", st.code().unwrap_or(-1)));
        }
    }
    if !stdout_s.trim().is_empty() {
        text.push_str(&truncate(&stdout_s, MAX_OUTPUT));
    }
    if !stderr_s.trim().is_empty() {
        if !text.is_empty() {
            text.push('\n');
        }
        text.push_str(&format!("[stderr]\n{}", &truncate(&stderr_s, MAX_OUTPUT)));
    }
    if text.trim().is_empty() {
        text = format!("(无输出，退出码 {})", status.and_then(|s| s.code()).unwrap_or(0));
    }
    Ok(text)
}

// ---------- Read ----------

const READ_MAX_BYTES: u64 = 256 * 1024;
const READ_DEFAULT_LIMIT: u64 = 2000;
const READ_MAX_LINE_CHARS: usize = 2000;
/// DEV-TAO-4：本地图片原始体积超过这个值先压缩再传（约 4MB）。
const IMAGE_MAX_BYTES: usize = 4 * 1024 * 1024;
/// 压缩后的最长边（Anthropic 视觉推荐尺寸量级，省 token 也稳）。
const IMAGE_LONG_SIDE: u32 = 1568;

/// 图片类型表：扩展名 → (media_type, 魔数前缀)。扩展名＋魔数双确认。
fn image_kind(ext: &str, head: &[u8]) -> Option<&'static str> {
    let starts = |p: &[u8]| head.starts_with(p);
    match ext.to_ascii_lowercase().as_str() {
        "png" if starts(b"\x89PNG") => Some("image/png"),
        "jpg" | "jpeg" if starts(b"\xff\xd8\xff") => Some("image/jpeg"),
        "gif" if starts(b"GIF8") => Some("image/gif"),
        "webp" if starts(b"RIFF") && head.len() >= 12 && &head[8..12] == b"WEBP" => Some("image/webp"),
        // API 口不收 bmp：一律转码 PNG（read_image 里处理）
        "bmp" if starts(b"BM") => Some("image/bmp-convert"),
        _ => None,
    }
}

/// 读本地图片：小图原样 base64（jpg/png/gif/webp）；过大或 bmp 先解码→
/// 最长边压缩→JPEG/PNG 重编码。图片块暂存 ctx.pending_images，返回文本摘要。
fn read_image(path: &str, media: &str, ctx: &mut ToolContext) -> Result<String, String> {
    let bytes = std::fs::read(path).map_err(|e| format!("读图片失败 {}: {}", path, e))?;
    let mut final_bytes = bytes;
    let mut final_media = media.to_string();
    let mut note = String::new();
    let needs_convert = media == "image/bmp-convert"
        || final_bytes.len() > IMAGE_MAX_BYTES
        || final_bytes.len() > 3_500_000;
    if needs_convert {
        let img = image::load_from_memory(&final_bytes)
            .map_err(|e| format!("图片解码失败（{}）：{}——换一张小一点的图", path, e))?;
        let (w, h) = (img.width(), img.height());
        let resized = if w > IMAGE_LONG_SIDE || h > IMAGE_LONG_SIDE {
            img.resize(
                IMAGE_LONG_SIDE,
                IMAGE_LONG_SIDE,
                image::imageops::FilterType::Triangle,
            )
        } else {
            img
        };
        let fmt = if media == "image/bmp-convert" { image::ImageFormat::Png } else { image::ImageFormat::Jpeg };
        let mut cur = std::io::Cursor::new(Vec::new());
        resized
            .write_to(&mut cur, fmt)
            .map_err(|e| format!("图片压缩失败: {}", e))?;
        note = format!(
            "（原图 {}×{} {}KB，超限已压缩为 {}KB {}）",
            w,
            h,
            final_bytes.len() / 1024,
            cur.get_ref().len() / 1024,
            if fmt == image::ImageFormat::Png { "PNG" } else { "JPEG" }
        );
        final_media = if fmt == image::ImageFormat::Png { "image/png" } else { "image/jpeg" }.to_string();
        final_bytes = cur.into_inner();
    }
    let b64 = crate::util::base64_encode(&final_bytes);
    ctx.pending_images.push(serde_json::json!({
        "type": "image",
        "source": { "type": "base64", "media_type": final_media, "data": b64 },
    }));
    Ok(format!(
        "[本地图片已读取并附给模型：{}，{}KB{}]（图的内容请直接看附带的图片块）",
        path,
        final_bytes.len() / 1024,
        note
    ))
}

fn read(input: &Value, ctx: &mut ToolContext) -> Result<String, String> {
    let path = get_str(input, "file_path")?;
    let offset = get_u64(input, "offset").unwrap_or(1).max(1);
    let limit = get_u64(input, "limit").unwrap_or(READ_DEFAULT_LIMIT);

    let meta = std::fs::metadata(path).map_err(|_| format!("文件不存在: {}", path))?;
    if meta.is_dir() {
        return Err(format!("{} 是目录，不是文件", path));
    }
    // DEV-TAO-4：图片走内容块（扩展名＋魔数双确认；binary 文本读必然失败的老路不走）
    let ext = path.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
    if let Some(media) = std::fs::File::open(path)
        .ok()
        .and_then(|mut f| {
            use std::io::Read;
            let mut head = [0u8; 16];
            let n = f.read(&mut head).unwrap_or(0);
            image_kind(&ext, &head[..n])
        })
    {
        return read_image(path, media, ctx);
    }
    if meta.len() > READ_MAX_BYTES && get_u64(input, "limit").is_none() {
        return Err(format!(
            "文件内容 {} 字节，超过上限 {}；用 limit 参数指定读取行数",
            meta.len(),
            READ_MAX_BYTES
        ));
    }
    let content =
        std::fs::read_to_string(path).map_err(|e| format!("读文件失败 {}: {}", path, e))?;

    let mut out = String::new();
    let mut count = 0u64;
    for (i, line) in content.lines().enumerate() {
        let lineno = (i + 1) as u64;
        if lineno < offset {
            continue;
        }
        if count >= limit {
            out.push_str(&format!(
                "…[已达 limit {} 行，文件共 {} 行]\n",
                limit,
                content.lines().count()
            ));
            break;
        }
        let shown: String = if line.chars().count() > READ_MAX_LINE_CHARS {
            let s: String = line.chars().take(READ_MAX_LINE_CHARS).collect();
            format!("{}…[行截断]", s)
        } else {
            line.to_string()
        };
        out.push_str(&format!("{:>6}\t{}\n", lineno, shown));
        count += 1;
    }
    if out.is_empty() {
        return Err(format!(
            "行范围 [{}, {}) 超出文件行数（共 {} 行）",
            offset,
            offset + limit,
            content.lines().count()
        ));
    }
    Ok(out)
}

// ---------- Write ----------

fn write(input: &Value) -> Result<String, String> {
    let path = get_str(input, "file_path")?;
    let content = get_str(input, "content")?;
    let p = PathBuf::from(path);
    if let Some(parent) = p.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .map_err(|e| format!("创建父目录失败: {}", e))?;
        }
    }
    std::fs::write(&p, content).map_err(|e| format!("写文件失败: {}", e))?;
    let lines = content.lines().count();
    Ok(format!("已写入 {}（{} 行，{} 字节）", path, lines, content.len()))
}

// ---------- Edit ----------

fn edit(input: &Value) -> Result<String, String> {
    let path = get_str(input, "file_path")?;
    let old = get_str(input, "old_string")?;
    let new = get_str(input, "new_string")?;
    let replace_all = input.get("replace_all").and_then(|v| v.as_bool()).unwrap_or(false);

    if old == new {
        return Err("old_string 与 new_string 相同，无需替换".to_string());
    }
    let content =
        std::fs::read_to_string(path).map_err(|e| format!("读文件失败 {}: {}", path, e))?;
    let occurrences = content.matches(old).count();
    if occurrences == 0 {
        return Err("old_string 在文件中未找到（须精确匹配）".to_string());
    }
    if occurrences > 1 && !replace_all {
        return Err(format!(
            "old_string 出现 {} 次，需唯一；改用唯一更长的上下文或 replace_all=true",
            occurrences
        ));
    }
    let updated = if replace_all {
        content.replace(old, new)
    } else {
        content.replacen(old, new, 1)
    };
    std::fs::write(path, &updated).map_err(|e| format!("写回失败: {}", e))?;
    Ok(format!(
        "已编辑 {}（替换 {} 处）",
        path,
        if replace_all { occurrences } else { 1 }
    ))
}

// ---------- Glob ----------

fn glob_files(input: &Value) -> Result<String, String> {
    let pattern = get_str(input, "pattern")?;
    let base = input
        .get("path")
        .and_then(|v| v.as_str())
        .unwrap_or(".");
    let full = if Path::new(pattern).is_absolute() {
        pattern.to_string()
    } else {
        Path::new(base)
            .join(pattern)
            .to_string_lossy()
            .to_string()
    };
    let mut paths: Vec<String> = glob::glob(&full)
        .map_err(|e| format!("非法 glob 模式 {}: {}", full, e))?
        .filter_map(|e| e.ok())
        .map(|p| p.to_string_lossy().to_string())
        .collect();
    paths.sort();
    if paths.is_empty() {
        return Ok(format!("（无匹配: {}）", full));
    }
    let total = paths.len();
    paths.truncate(100);
    let mut out = format!("{} 个匹配（模式 {}）\n", total, full);
    for p in &paths {
        out.push_str(&p);
        out.push('\n');
    }
    if total > 100 {
        out.push_str(&format!("…[共 {} 个，已截断至 100]\n", total));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn tmpdir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("tao-tools-{}-{}", tag, std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn test_bash_exit_code_and_output() {
        let r = bash(&json!({"command": "echo hello; echo oops >&2; exit 3"})).unwrap();
        assert!(r.contains("<退出码 3>"), "got: {}", r);
        assert!(r.contains("hello"));
        assert!(r.contains("[stderr]"));
        assert!(r.contains("oops"));
    }

    #[test]
    fn test_bash_timeout() {
        let t0 = Instant::now();
        let r = bash(&json!({"command": "sleep 5", "timeout": 300})).unwrap();
        let elapsed = t0.elapsed();
        assert!(r.contains("超时"), "got: {}", r);
        assert!(elapsed >= Duration::from_millis(280));
        assert!(elapsed < Duration::from_secs(3), "超时必须真的杀掉进程");
    }

    #[test]
    fn test_bash_empty_output() {
        let r = bash(&json!({"command": "true"})).unwrap();
        assert!(r.contains("(无输出"));
    }

    #[test]
    fn test_read_write_lineno_offset_limit() {
        let dir = tmpdir("rw");
        let p = dir.join("sample.txt");
        let body: String = (1..=15).map(|i| format!("line-{}\n", i)).collect();
        std::fs::write(&p, &body).unwrap();

        // 全读带行号
        let log = crate::jsonlog::JsonlLog::new(&dir.join("s.jsonl")).unwrap();
        let mut no_answer = |_q: &str| String::new();
        let mut ctx = test_ctx(&log, &mut no_answer);
        let r = read(&json!({"file_path": p.to_string_lossy()}), &mut ctx).unwrap();
        assert!(r.contains("     1\tline-1\n"));
        assert!(r.contains("    15\tline-15\n"));

        // offset/limit
        let mut ctx = test_ctx(&log, &mut no_answer);
        let r = read(&json!({"file_path": p.to_string_lossy(), "offset": 3, "limit": 2}), &mut ctx).unwrap();
        assert!(r.contains("     3\tline-3\n"));
        assert!(r.contains("     4\tline-4\n"));
        assert!(!r.contains("line-5\n"));
        assert!(r.contains("已达 limit 2 行"));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_read_image_attaches_block() {
        // DEV-TAO-4：PNG 走图片块——pending_images 收到 base64 块，返回文本摘要；
        // 魔数不符的 .png 假图按原文本路报错，不被扩展名骗过
        let dir = tmpdir("rw-img");
        let p = dir.join("dot.png");
        // 3x2 红色 PNG（Python 生成、编译期嵌入的最小合法图）
        let png: &[u8] = &[137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82,0,0,0,3,0,0,0,2,8,2,0,0,0,18,22,241,77,0,0,0,16,73,68,65,84,120,156,99,248,207,192,0,65,12,112,22,0,65,210,5,251,135,240,185,72,0,0,0,0,73,69,78,68,174,66,96,130];
        std::fs::write(&p, png).unwrap();
        let log = crate::jsonlog::JsonlLog::new(&dir.join("s.jsonl")).unwrap();
        let mut no_answer = |_q: &str| String::new();
        let mut ctx = test_ctx(&log, &mut no_answer);
        let r = read(&json!({"file_path": p.to_string_lossy()}), &mut ctx).unwrap();
        assert!(r.contains("已读取并附给模型"), "got: {}", r);
        assert_eq!(ctx.pending_images.len(), 1);
        let img = &ctx.pending_images[0];
        assert_eq!(img["type"], "image");
        assert_eq!(img["source"]["media_type"], "image/png");
        assert!(!img["source"]["data"].as_str().unwrap().is_empty());
        // 假 png（扩展名撒谎）：魔数不符 → 不当图片，走文本路读（合法 UTF-8 照常出文本）
        let fake = dir.join("fake.png");
        std::fs::write(&fake, b"not a png at all\nsecond line\n").unwrap();
        let mut ctx2 = test_ctx(&log, &mut no_answer);
        let r2 = read(&json!({"file_path": fake.to_string_lossy()}), &mut ctx2).unwrap();
        assert!(r2.contains("not a png at all"), "按文本读出原文: {}", r2);
        assert!(ctx2.pending_images.is_empty(), "魔数不符绝不附图片块");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_read_missing_file() {
        let dir2 = tmpdir("rw-miss");
        let log2 = crate::jsonlog::JsonlLog::new(&dir2.join("s.jsonl")).unwrap();
        let mut no_answer2 = |_q: &str| String::new();
        let mut ctx2 = test_ctx(&log2, &mut no_answer2);
        let e = read(&json!({"file_path": "/nonexistent/xx.txt"}), &mut ctx2).unwrap_err();
        assert!(e.contains("文件不存在"));
    }

    #[test]
    fn test_edit_requires_unique() {
        let dir = tmpdir("ed");
        let p = dir.join("f.txt");
        std::fs::write(&p, "alpha beta alpha\n").unwrap();

        // 多处命中且未 replace_all → 报错
        let e = edit(&json!({
            "file_path": p.to_string_lossy(),
            "old_string": "alpha",
            "new_string": "z"
        })).unwrap_err();
        assert!(e.contains("出现 2 次"), "got: {}", e);

        // 仍唯一化：用更长的上下文
        let r = edit(&json!({
            "file_path": p.to_string_lossy(),
            "old_string": "alpha beta",
            "new_string": "zeta beta"
        })).unwrap();
        assert!(r.contains("替换 1 处"));
        let now = std::fs::read_to_string(&p).unwrap();
        assert_eq!(now, "zeta beta alpha\n");

        // replace_all
        edit(&json!({
            "file_path": p.to_string_lossy(),
            "old_string": "beta",
            "new_string": "B",
            "replace_all": true
        })).unwrap();
        assert_eq!(std::fs::read_to_string(&p).unwrap(), "zeta B alpha\n");

        // 未找到
        let e = edit(&json!({
            "file_path": p.to_string_lossy(),
            "old_string": "nope",
            "new_string": "x"
        })).unwrap_err();
        assert!(e.contains("未找到"));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_glob_pattern() {
        let dir = tmpdir("gl");
        std::fs::create_dir_all(dir.join("sub")).unwrap();
        std::fs::write(dir.join("a.rs"), "").unwrap();
        std::fs::write(dir.join("sub/b.rs"), "").unwrap();
        std::fs::write(dir.join("c.txt"), "").unwrap();

        let r = glob_files(&json!({"pattern": "**/*.rs", "path": dir.to_string_lossy()})).unwrap();
        assert!(r.contains("a.rs"));
        assert!(r.contains("sub/b.rs"));
        assert!(!r.contains("c.txt"));

        let r = glob_files(&json!({"pattern": "*.zzz", "path": dir.to_string_lossy()})).unwrap();
        assert!(r.contains("无匹配"));
        std::fs::remove_dir_all(&dir).ok();
    }

    fn test_ctx<'a>(
        log: &'a crate::jsonlog::JsonlLog,
        ask: &'a mut dyn FnMut(&str) -> String,
    ) -> ToolContext<'a> {
        ToolContext {
            skills: None,
            scheduler: None,
            mcp: None,
            wiki: None,
            log,
            ask_input: ask,
            pending_images: Vec::new(),
        }
    }

    #[test]
    fn test_wiki_dispatch_gates_and_call() {
        let dir = std::env::temp_dir().join(format!("tao-tools-wiki-{}", std::process::id()));
        std::fs::create_dir_all(&dir).ok();
        let log = crate::jsonlog::JsonlLog::new(&dir.join("s.jsonl")).unwrap();
        let mut no_answer = |_q: &str| String::new();
        // 未接线：三工具都报未启用
        let mut ctx = test_ctx(&log, &mut no_answer);
        let e = execute("WikiSearch", &json!({"query": "x"}), &mut ctx).unwrap_err();
        assert!(e.contains("知识库未启用"));
        let mut ctx = test_ctx(&log, &mut no_answer);
        assert!(execute("WikiRead", &json!({"path": "x"}), &mut ctx)
            .unwrap_err()
            .contains("知识库未启用"));
        let mut ctx = test_ctx(&log, &mut no_answer);
        assert!(execute("WikiRawPut", &json!({"content": "x"}), &mut ctx)
            .unwrap_err()
            .contains("知识库未启用"));

        // 接线临时库：检索＋投箱真跑通
        let root = dir.join("wiki");
        std::fs::create_dir_all(root.join("notes")).unwrap();
        std::fs::write(root.join("notes/页.md"), "# 页\n\n里面有缓存两个字。\n").unwrap();
        let wiki = crate::wiki::Wiki { root };
        let mut ctx = ToolContext {
            skills: None,
            scheduler: None,
            mcp: None,
            wiki: Some(&wiki),
            log: &log,
            ask_input: &mut no_answer,
            pending_images: Vec::new(),
        };
        let r = execute("WikiSearch", &json!({"query": "缓存"}), &mut ctx).unwrap();
        assert!(r.contains("页.md"));
        let r = execute(
            "WikiRawPut",
            &json!({"content": "草稿内容", "title": "草稿"}),
            &mut ctx,
        )
        .unwrap();
        assert!(r.contains("已投递"));
        let defs = wiki_tools();
        assert_eq!(defs.len(), 3);
        assert!(defs.iter().all(|d| ["WikiSearch", "WikiRead", "WikiRawPut"].contains(&d.name)));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_execute_dispatch() {
        let dir = std::env::temp_dir().join(format!("tao-tools-ctx-{}", std::process::id()));
        std::fs::create_dir_all(&dir).ok();
        let log = crate::jsonlog::JsonlLog::new(&dir.join("s.jsonl")).unwrap();
        let mut no_answer = |_q: &str| String::new();
        let mut ctx = test_ctx(&log, &mut no_answer);
        let r = execute("Nope", &json!({}), &mut ctx).unwrap_err();
        assert!(r.contains("未知工具"));
        let e = execute("Skill", &json!({"name":"x"}), &mut ctx).unwrap_err();
        assert!(e.contains("未启用"));
        let e = execute("CronList", &json!({}), &mut ctx).unwrap_err();
        assert!(e.contains("未启用"));
        let e = execute("mcp__x__y", &json!({}), &mut ctx).unwrap_err();
        assert!(e.contains("MCP 未启用"));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_ask_user_flow() {
        let dir = std::env::temp_dir().join(format!("tao-tools-ask-{}", std::process::id()));
        std::fs::create_dir_all(&dir).ok();
        let log = crate::jsonlog::JsonlLog::new(&dir.join("s.jsonl")).unwrap();
        let seen = std::sync::Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
        let seen2 = std::sync::Arc::clone(&seen);
        let mut answers = |_q: &str| -> String {
            seen2.lock().unwrap().push(_q.to_string());
            "2".to_string()
        };
        let mut ctx = test_ctx(&log, &mut answers);
        let input = json!({
            "question": "走哪条路？",
            "options": [
                {"label": "山路", "description": "远但风景好"},
                {"label": "高速", "description": "快"}
            ]
        });
        let r = execute("AskUserQuestion", &input, &mut ctx).unwrap();
        assert_eq!(r, "高速");
        // stdout 渲染文本被抓到
        let seenv = seen.lock().unwrap();
        assert!(seenv[0].contains("❓ [提问卡] 走哪条路？"));
        assert!(seenv[0].contains("1. 山路（远但风景好）"));
        assert!(seenv[0].contains("2. 高速（快）"));
        drop(seenv);
        // JSONL 事件：ask_user + answer
        let content = std::fs::read_to_string(dir.join("s.jsonl")).unwrap();
        let types: Vec<String> = content
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap()["type"].as_str().unwrap().to_string())
            .collect();
        assert_eq!(types, vec!["ask_user", "answer"]);
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_ask_user_questions_format() {
        // claude 标准口径：questions 数组（后端画卡按 input.questions 搬运）
        let dir = std::env::temp_dir().join(format!("tao-tools-ask3-{}", std::process::id()));
        std::fs::create_dir_all(&dir).ok();
        let log = crate::jsonlog::JsonlLog::new(&dir.join("s.jsonl")).unwrap();
        let mut answer = |_q: &str| "东路".to_string();
        let mut ctx = test_ctx(&log, &mut answer);
        let input = json!({
            "questions": [
                {"header": "路线", "question": "走哪条路？", "multiSelect": false,
                 "options": [{"label": "东路", "description": "看日出"}, {"label": "西路"}]}
            ]
        });
        let r = execute("AskUserQuestion", &input, &mut ctx).unwrap();
        assert_eq!(r, "东路");
        // 空问题文本报错
        let mut ctx2 = test_ctx(&log, &mut answer);
        let e = execute("AskUserQuestion", &json!({"questions": [{"header": "h"}]}), &mut ctx2)
            .unwrap_err();
        assert!(e.contains("缺少问题文本"));
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn test_ask_user_free_text_and_multi() {
        let opts = json!([
            {"label": "A"}, {"label": "B"}, {"label": "C"}
        ]);
        // 多选编号
        let r = resolve_answer("1, 3", opts.as_array().unwrap(), true);
        assert_eq!(r, "A, C");
        // 单选编号
        assert_eq!(resolve_answer("2", opts.as_array().unwrap(), false), "B");
        // 自由文本原样
        assert_eq!(resolve_answer("都不要，走水路", opts.as_array().unwrap(), false), "都不要，走水路");
        // 越界编号 → 原样
        assert_eq!(resolve_answer("9", opts.as_array().unwrap(), false), "9");
        // 空回答
        assert_eq!(resolve_answer("", opts.as_array().unwrap(), false), "");
    }

    #[test]
    fn test_truncate() {
        let long = "x".repeat(40_000);
        let t = truncate(&long, 30_000);
        assert!(t.contains("输出截断"));
        assert!(t.chars().count() < 40_000 + 40);
    }

    // ── 引擎班 ENG-2：提问没等到答案（答案来源回空串）＝没作答 ──
    #[test]
    fn test_ask_user_unanswered_is_error() {
        let dir = std::env::temp_dir().join(format!("tao-tools-ask-unanswered-{}", std::process::id()));
        std::fs::create_dir_all(&dir).ok();
        let log = crate::jsonlog::JsonlLog::new(&dir.join("s.jsonl")).unwrap();
        let mut no_answer = |_q: &str| String::new();
        let with_opts = json!({
            "question": "走哪条路？",
            "options": [{"label": "山路"}, {"label": "高速"}]
        });
        let mut ctx = test_ctx(&log, &mut no_answer);
        let e = execute("AskUserQuestion", &with_opts, &mut ctx).unwrap_err();
        assert!(e.contains("用户没有作答"), "got: {:?}", e);
        // 没有选项的简写问法一样
        let mut ctx = test_ctx(&log, &mut no_answer);
        let e = execute("AskUserQuestion", &json!({"question": "叫什么？"}), &mut ctx).unwrap_err();
        assert!(e.contains("用户没有作答"), "got: {:?}", e);
        // 记录：每问一条 ask_user、紧跟一条 unanswered 的 answer 事件（页面据此把卡记成「没答」）
        let content = std::fs::read_to_string(dir.join("s.jsonl")).unwrap();
        let recs: Vec<Value> = content
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap())
            .collect();
        assert_eq!(recs.len(), 4, "got: {}", content);
        for pair in recs.chunks(2) {
            assert_eq!(pair[0]["type"], "ask_user");
            assert_eq!(pair[1]["type"], "answer");
            assert_eq!(pair[1]["message"]["unanswered"], true);
            assert_eq!(pair[1]["message"]["resolved"], "");
        }
        std::fs::remove_dir_all(&dir).ok();
    }
}
