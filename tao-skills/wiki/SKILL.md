---
name: wiki
description: 本地知识库使用规程——动手前 WikiSearch 查在册（一词起查、AND 全命中）、照在册规程办、收尾经验 WikiRawPut 投 raw/ 收件箱；不直写 notes/
---

# wiki — 本地知识库使用规程

知识库在 `/share/llmwiki`（`--wiki-dir` 可换根）。三工具：
**WikiSearch**（关键词检索，只扫 notes/）、**WikiRead**（读任意页面）、
**WikiRawPut**（往 raw/ 收件箱投带 frontmatter 的草稿）。
知识库自带的检索脚本 `_meta/query.sh`（多词 AND，与 WikiSearch 同语义）
也可用 Bash 直跑；脚本不在就用 WikiSearch，两者结果都认。

## 读侧通则（动手前）

1. **班前必查**：新类型／跨域／踩异常／默认规程没覆盖的任务，动手前先查在册。
2. **查词口诀**：一词起查、先宽后窄；多词用空格分开＝AND 全命中；AND 零命中就
   砍词换说法，换两三种再认输——查不到 ≠ 不在库。
3. **命中规程**（type: procedure）照规程办；命中指针便签跟指针走。
4. **照在册规程走不通**：先复核关键词与姿势；确认方子过时／有错，收尾时落勘误
   （哪页哪条、什么症状），不硬照旧方子抓药。
5. **报人前先查障碍**：走到「报人／blocked」前，先拿障碍关键词查一遍在册——
   命中新解法照新解法办；查不到再报，报时附一句「已查在册无解（关键词：…）」。
6. 凭记忆答在册事实，禁止；同一项目例行班不重复查。

## 写侧通则（收尾时）

1. **收口必过入库闸**：值得留的经验、根因、坑一律投 raw/ 收件箱；无可落就记一句
   「本轮无可入库」，不硬凑。
2. **多类产物拆多条**：坑→`type: note`、规程→`type: procedure`、项目进度→项目
   progress 条目，不混装一条。
3. **可复用坑的入库线**＝症状→原因→解法→证据四样齐；进度数字不收。
4. **绝不直写 notes/**：raw/ 是唯一入口，由 wiki 分拣班提升；WikiRawPut 自动补
   frontmatter（type/date/source/tags），content 写正文即可，title／tags 尽量给。

## 示例

- 查：`WikiSearch {"query": "容器 下载 并发"}` → 逐条 `WikiRead` 命中页 → 照办。
- 投：`WikiRawPut {"content": "症状…根因…解法…证据…", "title": "坑：xxx", "type": "note", "tags": ["容器", "下载"]}`
