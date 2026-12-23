---
version: alpha
name: Tao
description: 终端、任务与角色三种桌面入口，共用工作空间。
colors:
  bg: "#ffffff"
  bg-sunken: "#f5f6f7"
  bg-raised: "#ffffff"
  fg: "#202327"
  fg-muted: "#565e68"
  border: "#dfe2e6"
  accent: "#23272c"
  primary: "{colors.accent}"
  on-accent: "#ffffff"
  code-bg: "#191d23"
  code-sidebar: "#14181e"
  code-raised: "#222831"
  code-text: "#e2e7ef"
  code-muted: "#a7b2c1"
  code-accent: "#94bfff"
  code-border: "#353e4a"
  multi-bg: "#090a0d"
  multi-panel: "#12151b"
  multi-accent: "#ff8585"
  multi-line: "#52262b"
  bridge-rail: "#182332"
  bridge-surface: "#f4f6f9"
  bridge-ink: "#172436"
  bridge-muted: "#516177"
  bridge-action: "#ae392d"
  bridge-coral: "#ff997c"
  bridge-blush: "#ffede7"
typography:
  display: { fontFamily: "PingFang SC", fontSize: 28px, fontWeight: 600, lineHeight: 1.15, letterSpacing: -0.01em }
  heading: { fontFamily: "PingFang SC", fontSize: 20px, fontWeight: 600, lineHeight: 1.25 }
  title: { fontFamily: "PingFang SC", fontSize: 16px, fontWeight: 600, lineHeight: 1.3 }
  prose: { fontFamily: "PingFang SC", fontSize: 16px, fontWeight: 400, lineHeight: 1.6 }
  body: { fontFamily: "PingFang SC", fontSize: 14px, fontWeight: 400, lineHeight: 1.5, fontFeature: '"tnum" 1' }
  action: { fontFamily: "PingFang SC", fontSize: 14px, fontWeight: 500, lineHeight: 1.3 }
  label: { fontFamily: "PingFang SC", fontSize: 12px, fontWeight: 500, lineHeight: 1.3 }
  metric: { fontFamily: "PingFang SC", fontSize: 24px, fontWeight: 600, lineHeight: 1.1, fontFeature: '"tnum" 1' }
  mono: { fontFamily: "ui-monospace", fontSize: 13px, fontWeight: 400, lineHeight: 1.5 }
rounded: { sm: 6px, md: 10px, lg: 14px, full: 9999px }
spacing: { 1: 4px, 2: 8px, 3: 12px, 4: 16px, 5: 20px, 6: 24px, 8: 32px, 10: 40px, 12: 48px, 16: 64px }
components:
  page: { backgroundColor: "{colors.bg}", textColor: "{colors.fg}", typography: "{typography.body}" }
  sidebar: { backgroundColor: "{colors.bg-sunken}", textColor: "{colors.fg-muted}", width: 264px }
  terminal: { backgroundColor: "{colors.code-sidebar}", textColor: "{colors.code-text}", typography: "{typography.mono}" }
---

## 桌面布局

- 编程台：参照 Herdr terminal，等宽字、36ch 空间栏、编号标签和带席位名的终端边框。首屏直接键入，邻格按需打开；常用操作置于底部，不叠加聊天输入区。
- 对话台：参照 Codex，白色画布、264px 浅灰项目栏、可检索的任务历史，最大 800px 的正文与输入区对齐。优先显示任务标题，不展示终端遥测。
- 多元台：星舰小队默认双区。深蓝色人员区容纳当前角色、任务入口和可切换的名单；明亮工作区放对话、团队进度、任务与成果。轨道和珊瑚色圆盘构成人物背景。对话正文 16px、栏宽上限 800px、消息头像 40px，署名与时间 12px；输入区显示收件人。目录默认收起，点文件展开，不卸载目录。自定义套包保留原有字体、颜色、面板方向与消息布局。来源仅限 Tao 本实例。

顶栏三选一，服务端保持 simple / pro 存储兼容，多元台使用 simple + tao-multi。切换保留当前席位、草稿、附件和回看；不改引擎。加载、未连接、无文件和错误均有文字提示。桌面优先，移动端不在本轮范围。

## 多元台套包

多元台是固定入口。tao.multi v1 提供面板位置与宽度、明暗和字体、语义颜色、头像与状态映射、消息表情、三种对话排列、称呼和回复风格。角色口吻只经显式动作写入可编辑草稿，不修改席位或自动发送。默认套包星舰小队使用 ntd-web 的原图和分列对话。
