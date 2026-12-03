---
name: multi-line-sync
description: "多任务线协同白板 v3.0（一图 + 自动收件箱 + 先后协同 CR/复核 + 零双写 + worktree 物理隔离 + 按模块导出功能说明书）。解决并行开发的四大顽疾：工作区抢占、Git 提交撞车、跨线改完架构偏离（谁先提交谁做数）、出功能说明书漏掉跨线改动。触发词：多任务线、并行开发、多条线、协同改代码、改重复、功能缺失、撞车、工作区抢占、跨线修改、变更请求、CR、功能说明书、共享白板、白板、worktree。"
version: 3.0.0
---

# 多任务线协同白板（Multi-Line Sync · v3.0）

## 一句话定位

与 [decision-board](../decision-board/SKILL.md) 构成**“一主一图 + 零双写”**体系：
- **决策看板（纵轴）**：唯一需要 AI 手写的语义记录（为什么做、决策、原因与细节、边界、文件、网页）。
- **协同白板（横轴，本技能）**：**仅在 ≥2 条线并行时启用**，只管三件事——**划清归属地盘、强制先后协同、0 遗漏导出模块说明书**，其余全靠本地钩子和脚本（0 Token）自动跑，**彻底废除手工双写 `CHANGES.md`**。

## 核心结构（极简上手）

```text
<项目根>/
  决策看板.md               ← 唯一手写源（AI 收工只写这里）
  SHARED/                   ← 开启多线并行时创建
    OWNERSHIP.md            ← 唯一需要人确认的地盘表（模块/路径范围 -> 归属线 + 状态）
    INBOX/                  ← 钩子自动维护（0 Token）：各线跨线协改 [待复核] & [变更请求 CR]
      A线.md
      B线.md
    REPORTS/                ← 按需一键生成（0 Token）：体检对账 / 按模块归属导出的《功能说明书》
```

## 核心铁律：归属线 = 唯一拍板权（不拼“谁先提交谁做数”）

当 **A 线** 需要改动 `OWNERSHIP.md` 中归属 **B 线** 的模块代码时，按**状态 + 改动体量**分三条道：

| 场景 | A 线动作 | 钩子/白板自动协同 |
|---|---|---|
| **1. B 线正在改**（`进行中` 或 30 分钟内热锁） | **禁止直改**（`PreToolUse` 硬拦截） | A 往 `SHARED/INBOX/B线.md` 提一条 5 行 **`[变更请求 CR]`**（只写接口契约），A 先用 Mock 推进；B 按自己架构统一实现后改 `[已交付]` 并通知 A 联调 |
| **2. B 线空闲 + 兼容小修**（小 Bug/加可选字段） | 允许最小侵入直改 | `PostToolUse` 自动写入 `SHARED/INBOX/B线.md` 标 **`[待复核]`**，A 更新 `决策看板.md` 后自动回填原因；B 开工时 `SessionStart` 弹窗提醒复核，认可改 `[已吸纳]` |
| **3. B 线空闲 + 大改核心架构** | **不替 B 重写**，走 **`[变更请求 CR]`** | 同场景 1：契约解耦 + B 线统一收口 |

### CR 变更请求极简写法（写入目标线 `SHARED/INBOX/<归属线>.md`）

```markdown
- [变更请求 CR] 2026-12-03 14:30 | 发起方：A线 | 目标模块：认证权限 (`src/auth/`)
  - 契约需求：希望 `verifyToken(token)` 返回对象新增可选字段 `roleScope: string[]`（默认 `[]`，向后兼容）
  - 原因与关联：导出接口需按角色过滤（关联决策 A1.2）；A 线已先用本地 Mock 推进，完成后请通知联调
```

## 快速开始

### 1. 开启多线并行（一次性）

```bash
python "<插件目录>/skills/multi-line-sync/scripts/init_whiteboard.py" --repo "<项目根>" --lane-names "A线,B线"
```

自动扫描目录生成 `SHARED/OWNERSHIP.md`、初始化各线 `SHARED/INBOX/*.md`、并复制工具脚本到 `<项目根>/scripts/`。

### 2. 彻底防工作区抢占（推荐：独立 `git worktree`）

```bash
# 为 A 线和 B 线各开独立目录与分支（共享 .git，秒建不占双倍空间）
python scripts/lane_worktree.py create --lane A线
python scripts/lane_worktree.py create --lane B线
python scripts/lane_worktree.py list
# 合并收尾后清理：
python scripts/lane_worktree.py remove --lane A线 --delete-branch
```

- 独立目录彻底消除 `.git/index.lock` 撞车与半成品互相破坏编译；
- 钩子会自动从 `lane/<线名>` 分支识别当前线名；
- **合并顺序建议**：基础被依赖线先合入主干，依赖线 `rebase` 主干联调后再合入。

> 若临时在单目录并行，插件内置 `PreToolUse` 钩子已自动**硬禁止 `git add .` / `git add -A` / `git commit -a`**，并对跨线热锁文件实时拦截确认。

### 3. 日常推进（零双写）

- **开工**：`SessionStart` 钩子自动把「决策看板热层 + 本线 `INBOX` 未读 `[待复核]`/`[变更请求 CR]` + 他人正在 `进行中` 的模块红线」合一注入（省 Token，同会话不重复读）。
- **收工**：**只更新 `决策看板.md`** + 显式 `git add <自己文件>` + `git commit -m "[线名] 说明"`。
  - 若本轮小修了别人名下文件，`PostToolUse` 已自动写进对方 `INBOX`，并在你更新 `决策看板.md` 后自动回填改动说明。

### 4. 按模块导出《功能与变更说明书》（0 遗漏跨线改动）

```bash
# 仅导出 B 线（自动合并 B 线主改 + A/C 线对 B 线文件的跨线协改 + 决策详档 + git）
python scripts/export_spec.py --lane B线

# 为所有归属线各导出一份
python scripts/export_spec.py --all
```

产物输出到 `SHARED/REPORTS/功能说明书-<线名>-YYYY-MM-DD.md`。

### 5. 按需体检对账（原“每晚汇总”升级版）

```bash
python scripts/daily_sync_report.py --days 2 --stdout
```

不再强绑每晚执行，随时可跑（也可自行配 `/schedule` 每晚跑）。自动区分「受控跨线协改」与「未同步的真实撞车」，并汇总未闭环的 `INBOX` 项和无人认领模块。
