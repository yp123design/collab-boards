<div align="center">

<img src="assets/logo.svg" width="72" height="72" alt="Collab Boards Logo" />

# 决策看板 & 协同白板（Collab Boards · v3.0）

**面向 AI 长对话开发与多任务线并行的「冷热分层上下文记忆 + 自动化协同白板」插件**

*单一事实源 · 零双写省 Token · 生命周期钩子硬门禁 · 归属拍板权与跨线自动路由*

[![Version](https://img.shields.io/badge/version-3.0.0-10b981?style=flat-square)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue?style=flat-square)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/Python-零第三方依赖-f59e0b?style=flat-square)](#)

**[English](README.md) | [简体中文](README_CN.md)**

</div>

---

## 一眼看懂核心架构

> **AI 收工永远只写一次 `决策看板.md`；其余防撞车、热锁、跨线收件箱路由与说明书归并，全部由本地钩子/脚本以 0 Token 自动完成。**

```mermaid
flowchart TD
    subgraph L1["Level 1 · 单一事实源（AI 唯一手写入口）"]
        DB["决策看板.md（状态一律置前）"]
        HOT["热层：网页索引 + 待办树 + 进行中 / 否决墓地"]
        COLD["冷层：已完成历史详档（平时不灌上下文，按需下钻）"]
        DB --> HOT
        DB --> COLD
    end

    subgraph HOOKS["原生生命周期钩子（0 LLM Token）"]
        SS["SessionStart：新会话合并注入热层 + 未读收件箱 + 红线"]
        PRE["PreToolUse：硬禁 git add . / -A + 拦截跨线热锁"]
        POST["PostToolUse：静默录轨迹至隐藏目录 + 跨线自动路由 INBOX"]
        STOP["Stop 兜底：仅在改代码漏更看板时递事实骨架触发自提炼"]
    end

    subgraph L2["Level 2 · 多线协同白板（仅 >= 2 条线并行时启用）"]
        OWN["SHARED/OWNERSHIP.md（模块路径 -> 归属线拍板权）"]
        INBOX["SHARED/INBOX/线名.md（自动待复核 & CR 变更请求）"]
        WT["lane_worktree.py（一键独立 git worktree 防工作区抢占）"]
        SPEC["export_spec.py（按模块归属导出含跨线协改的功能说明书）"]
    end

    HOT --> SS
    INBOX --> SS
    OWN --> SS
    OWN --> PRE
    POST --> INBOX
    POST --> STOP
    DB --> SPEC
    INBOX --> SPEC
    OWN --> SPEC
```

---

## 痛点对比：为什么不用传统 Memory Bank？

| 真实开发痛点 | 传统 Memory Bank / 纯提示词规则 | Collab Boards v3.0 融合版 |
|---|---|---|
| **开局上下文臃肿费 Token** | 每次开工把 5~6 份历史 Markdown 全文塞进上下文，越做越贵还稀释注意力 | **冷热分层**：`SessionStart` 只注入热层（网页索引 + 待办树 + 进行中 + 否决项），`[完成]` 详档留冷层按需下钻（**中长期省 60%~80% 输入 Token**，同会话不复读） |
| **事后凭记忆手抄漏文件** | AI 干完活凭印象回忆改了哪、容易漏路径或“事后美化”掉踩坑细节 | **`PostToolUse` 0 Token 自动采客观事实**（存插件隐藏目录不污染仓库）；漏更时 `Stop` 递精确事实骨架给**当前同一模型**趁热自提炼 |
| **双板重复手写负担重** | 每轮收工先写决策板，再抄 `CHANGES.md`，再改 `OWNERSHIP.md` | **单一事实源（零双写）**：AI 收工**只写 `决策看板.md`**；跨线小修自动路由进对方 `INBOX` 并在更新看板后自动回填原因 |
| **工作区抢占 & Git 撞车** | 多窗口共用目录互卡 `.git/index.lock`，一不小心 `git add .` 把别人半成品交了 | **`PreToolUse` 代码级硬拦截 `git add .` / `-A` / `commit -a`** + 内置 **`lane_worktree.py`** 一键开独立目录物理隔离 |
| **跨线“谁先提交谁做数”** | A 线先改了 B 线代码并提交，B 线回来发现架构已被改歪 | **归属线 = 唯一拍板权**：对方 `进行中` / 30 分钟热锁或大改架构 → **禁直改，走 `[变更请求 CR]` + Mock 解耦**；空闲小修 → 直改自动进对方 `INBOX` 标 `[待复核]` |
| **出功能说明书漏掉跨线改动** | 按“谁提交的”拉清单，A 线顺手帮改的 B 线代码彻底漏记 | **`export_spec.py` 按模块归属反查聚合**，B 线说明书自动合并「B 线主改 + A/C 线跨线协改 + 决策详档 + git 记录」 |

---

## 先后协同机制（彻底告别“谁先交谁做主”）

```mermaid
flowchart LR
    REQ["A 线需要改动 B 线归属模块"] --> CHECK{"B 线是否热锁/进行中，或需大改核心架构？"}
    CHECK -- "是（热锁 / 大改）" --> CR["向 INBOX/B线.md 提 5 行 CR 契约"]
    CR --> MOCK["A 线不干等：按契约先 Mock 推进"]
    CR --> IMPL["B 线按自身架构统一实现"]
    IMPL --> SYNC["通知 A 线去 Mock 联调"]
    CHECK -- "否（B 空闲 + 兼容小修）" --> PATCH["A 线最小侵入直改"]
    PATCH --> AUTO["PostToolUse 自动写入 INBOX/B线 标待复核"]
    AUTO --> REV["B 线开工自动弹窗提醒复核吸纳"]
```

---

## 渐进式上手（最低心智负担）

- **Level 1 · 单人单线开发（0 额外负担）**：只需要项目根目录一份 **`决策看板.md`**。状态标记一律置前（`- [完成] A1.1 ...` / `### [完成] A1.1 ...`），无需空格对齐，编辑器大纲侧栏一眼扫清进度。
- **Level 2 · 多线并行 / 团队协作（只加 1 张图）**：初始化 **`SHARED/OWNERSHIP.md`** 划清目录归属，钩子自动接管热锁门禁、跨线 `INBOX` 路由与说明回填；高强度并行可配 `lane_worktree.py` 物理隔离目录。
- **Level 3 · 交付验收（按需一键跑）**：运行 `export_spec.py --all` 导出各模块完整《功能与变更说明书》，或运行 `daily_sync_report.py` 做阶段冲突体检。

---

## 快速安装与使用

### 1. 作为 Antigravity 插件安装（开箱启用全套钩子 + 技能 + 规则）

将本仓库克隆或复制到 Antigravity 插件目录，新开会话即可自动生效：

- **Windows**：`%USERPROFILE%\.gemini\config\plugins\collab-boards`
- **macOS / Linux**：`~/.gemini/config/plugins/collab-boards`

> **使用 Claude Code / Cursor？** 两个核心技能（`skills/decision-board/SKILL.md`、`skills/multi-line-sync/SKILL.md`）均采用通用 `SKILL.md` 规范，`skills/multi-line-sync/scripts/` 下全部 Python 脚本均为**零第三方依赖**，可直接独立运行（Python 3.10+）。

### 2. 常用脚本命令

```bash
# 开启多线并行（初始化 SHARED/OWNERSHIP.md + INBOX/ + REPORTS/）
python skills/multi-line-sync/scripts/init_whiteboard.py --repo /path/to/project --lane-names "A线,B线"

# 一键为各任务线创建独立 git worktree 目录（根治工作区抢占）
python scripts/lane_worktree.py create --lane A线
python scripts/lane_worktree.py create --lane B线

# 按模块归属一键导出《功能与变更说明书》（自动包含他人跨线协改）
python scripts/export_spec.py --lane B线
python scripts/export_spec.py --all

# 按需体检对账（自动区分受控跨线协改 vs 未同步真实撞车）
python scripts/daily_sync_report.py --days 2 --stdout
```

---

## 仓库目录结构

```text
collab-boards/
├── plugin.json                         # 插件清单（v3.0.0）
├── hooks.json                          # SessionStart / PreToolUse / PostToolUse / Stop 钩子配置
├── scripts/
│   └── board_hooks.py                  # 四事件统一钩子引擎（零第三方依赖）
├── rules/
│   └── AGENTS.md                       # 渐进式两级启动铁律
└── skills/
    ├── decision-board/
    │   └── SKILL.md                    # 决策看板 v3.0 规范与模板
    └── multi-line-sync/
        ├── SKILL.md                    # 多任务线协同白板 v3.0 规范与 CR 协议
        └── scripts/
            ├── init_whiteboard.py      # 一键初始化 SHARED/OWNERSHIP.md + INBOX/ + REPORTS/
            ├── lane_worktree.py        # 一键 git worktree 独立工作区管理
            ├── export_spec.py          # 按模块归属导出《功能与变更说明书》
            └── daily_sync_report.py    # 按需多线体检对账报告
```

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源，欢迎 Star、Issue 与 PR！
