# 决策看板 & 协同白板（Collab Boards · v3.0 融合版）

面向长对话开发与多 AI 任务线并行的 **「一主一图 + 零双写 + 钩子自动协同」** 上下文管理插件。

## 核心架构（渐进上手，Token 极省）

- **Level 1（单线项目，0 额外负担）**：只需根目录一份 **`决策看板.md`**（唯一手写入口）。
  - **冷热分层省 Token**：`SessionStart` 只向新会话注入热层（网页索引 + 待办树 + `[进行中]`/`[否决]` 档案），已 `[完成]` 详档留在冷层按需下钻；同会话不重复读全文。
  - **状态一律置前**：`- [完成] A1.1 ...` / `### [完成] A1.1 ...`，天然左对齐、大纲侧栏一眼可见。
  - **过程自动采事实**：`PostToolUse`（0 Token）把改过的文件、`.html` 网页与报错命令录进**插件隐藏目录**（`.decision-trace/`，不污染仓库）；漏更看板时 `Stop` 钩子递事实骨架给本模型自提炼兜底。
- **Level 2（多线并行，只加 1 张地图）**：新增 **`SHARED/OWNERSHIP.md`**（模块路径 → 归属线），**彻底废除手工双写 `CHANGES.md`**。
  - **先后协同与归属拍板权**：`PreToolUse` 硬拦截 `git add .` / `-A` 与跨线活跃热锁（30 分钟自动租约），引导大改/热锁场景走 **`[变更请求 CR]` + Mock 解耦**；空闲小修由 `PostToolUse` 自动路由至对方 **`SHARED/INBOX/<归属线>.md`** 标 `[待复核]`，并在更新 `决策看板.md` 后自动回填原因。
  - **物理隔离工作区**：内置 `lane_worktree.py` 一键开关 `git worktree`，彻底消除工作区抢占与 `.git/index.lock` 撞车。
  - **按归属导出《功能说明书》**：内置 `export_spec.py` 按模块归属反查，自动把「B 线主改 + A/C 线跨线协改 + 决策详档 + git 提交」合进 B 线说明书，零遗漏。

## 插件文件清单

- `hooks.json` & `scripts/board_hooks.py` — 原生四事件生命周期引擎（`SessionStart` / `PreToolUse` / `PostToolUse` / `Stop`，零第三方依赖）
- `skills/decision-board/SKILL.md` — 决策看板 v3.0 规范
- `skills/multi-line-sync/SKILL.md` — 多任务线协同白板 v3.0 规范
- `skills/multi-line-sync/scripts/init_whiteboard.py` — 初始化 `SHARED/OWNERSHIP.md` + `INBOX/` + `REPORTS/`
- `skills/multi-line-sync/scripts/lane_worktree.py` — 一键 `git worktree` 独立工作区管理
- `skills/multi-line-sync/scripts/export_spec.py` — 按模块归属导出《功能与变更说明书》
- `skills/multi-line-sync/scripts/daily_sync_report.py` — 按需体检对账报告（区分受控跨线协改 vs 真实撞车）
- `rules/AGENTS.md` — 自动加载的两级启动铁律
