# tao-skills 技能目录对应关系

两类技能分开装配（`tao-agent` 启动或 /clear 时按「座位 → 绑定人」合并，
同名技能职能优先）。座位绑定表：`/app/data/tao-seats.json`
（`tao-agent seats list` 看全文）。

## ① 工位职能技能（跟座位类别走）

| 目录 | 装配给 | 内容 |
|---|---|---|
| `captain/` | 队长位（`cap<N>:cap1`） | 队长纪律（派单、验收、报人循环） |
| `footman/` | 帮手位（`cap<N>:footman<M>`） | footman 执行纪律（照单、回执四节、卡住上报） |
| `wiki/` | 常驻位（Resident 组各席） | tao 内建 Wiki 三工具（WikiSearch/Read/RawPut）使用规程 |
| `desktop-browser/` | 全体座位 | 桌面与浏览器操作通用技能 |

## ② 人格技能（跟「人」走，绑定表 skills_dir 指到）

| 目录 | 绑定到 | 内容 |
|---|---|---|
| `persona/cap1/` | person=cap1 的座位（现 `cap1:cap1`） | 队长席身份与队长循环 |
| `persona/mechanics/` | person=mechanics 的座位（现 `Resident:mechanics`） | 维护席身份＋六阶段修理工法（`METHOD.md`） |
| `persona/wiki/` | person=wiki 的座位（现 `Resident:wiki`） | 知识库席身份（技能名 `wiki-seat`）＋ `wiki-triage/`（分拣规程，wiki 专属） |

- 人格随技能包走：绑定表 `persona` 字段出厂为空，不指向任何目录。
- `skills_dir` 支持冒号分隔多目录（如 `…persona/wiki:…别的`），目录不存在自动跳过。
- 改绑后下次启动或清场生效：`tao-agent seats bind <座位> --person <人>
  --skills-dir <目录>`；装配干跑 `tao-agent seats skills <座位>`；席内 `/skills` 查看。
- 随包文本只写产品口径：不出现宿主机的路径、外部系统的名字，也不带班内出处的日期与人名。
