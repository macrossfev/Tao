---
name: wiki-triage
description: 知识库分拣规程（wiki 席用）——把 /share/llmwiki/raw/ 收件箱条目提升进 notes/、原件归档 raw/done/、跑 _meta/commit.sh 提交；判不了的条目留在 raw/ 并记录原因
---

# wiki-triage — 知识库分拣规程（wiki 席用）

知识库根 `/share/llmwiki`（`--wiki-dir` 可换根）。raw/ 是唯一收件入口，
notes/ 是可检索的知识页——本规程把前者提升进后者，不产生新知只做归位。

## 什么时候用

- 用户说「分拣」「查收件箱」「整理wiki」时，wiki 席按本规程办；用户没叫就不自己开班。
- 在册优先：先 WikiRead `_meta/sop-分拣.md`，只采纳适用于本实例的规则。

## 分拣步骤（逐条处理 raw/*.md，跳过 done/ 与子目录草稿区）

1. **读条目**：读 `raw/<文件>`，看 frontmatter 的 type（note／procedure／progress）
   与正文四样：症状→原因→解法→证据。
2. **判定去留**：先核本实例工具、角色和前提，旧环境步骤仅作史料，不移植授权。界面步骤必须限定本实例 VNC；未验证、含登录材料、绑定固定机器或绕行桌面的内容不得提升成现行规程。
   - 四样齐且可复用 → **提升**：新建 `notes/YYYY-MM-DD-<标题>.md`，文首一两句概述，
     正文保留事实与出处（证据路径原样带上）；type: procedure 按「场景／步骤／坑」组织；
     已有同主题页时不硬改，提升为补记页并在文首注明「与〈页名〉并读」。
   - 进度类 → 并入对应项目的 progress 页（没有就新建 `notes/` 项目页再追加）。
   - 判不了（缺证据、语义不清、一次性）→ **不提升**，留在 raw/，文末补一行
     `<!-- 分拣：<日期> 未提升：<原因一句> -->`。
3. **归档**：已提升的原件 `mv raw/<文件> raw/done/`（done 里同名则原件名前缀加
   提升日期再 mv，不覆盖历史件）。
4. **提交**：`bash /share/llmwiki/_meta/commit.sh`（存在就跑，输出留一句）；
   脚本不在但 wiki 是 git 仓库 → `git -C /share/llmwiki add notes raw && git -C /share/llmwiki commit -m "triage: <日期> 提升 N 条"`；
   两者皆无 → 跳过提交，末尾记一句「未提交：无 commit.sh 且非 git 仓库」。

## 铁律

- notes/ 只写分拣产物；不动 `_meta/`、不动 `raw/done/` 里的历史件、不删 raw/ 原件。
- 一次分拣清空收件箱：每条都要有结论（提升／留档），不留「看了没动」的条目。
- 做完报数：提升 N 条、留档 M 条、提交与否；报数本身不写进 wiki。
- 拿不准的宁可留档不硬提——notes/ 的错页比 raw/ 的压箱更贵。
