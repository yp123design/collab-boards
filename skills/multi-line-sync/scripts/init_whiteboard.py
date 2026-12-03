#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多任务线协同白板 v3.0 —— 一键初始化（一主一图 + 零双写）

仅在开启多线并行（≥2 条线）时使用。在目标项目根创建极简协同结构：
  SHARED/OWNERSHIP.md    模块归属与占用地图（唯一需要人确认的地盘表）
  SHARED/INBOX/          各线跨线收件箱（钩子 0 Token 自动写入 [待复核] 与 [变更请求 CR]）
  SHARED/REPORTS/        按需一键生成的体检对账报告与《模块功能说明书》

注意：v3.0 采用「单一事实源」，AI 收工只需写 `决策看板.md`，不再维护重复的 `CHANGES.md`。

用法：
  python init_whiteboard.py --repo /abs/path/to/project
  python init_whiteboard.py --repo X --lane-names "A线,B线,C线"
  python init_whiteboard.py --repo X --no-scan --commit
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

SKILL_SCRIPTS = Path(__file__).resolve().parent

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "env",
    "dist", "build", "out", "target", ".next", ".nuxt", "coverage",
    "vendor", "third_party", ".idea", ".vscode",
    ".gemini", ".agents", ".agent", ".claude", ".codex", ".workbuddy",
}
CODE_EXT = {
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
    ".py", ".go", ".java", ".kt", ".rb", ".php", ".cs", ".c", ".cpp", ".h",
    ".css", ".scss", ".less", ".html", ".sql", ".sh",
}

OWNERSHIP_TMPL = """# OWNERSHIP.md — 模块归属与先后协同地图（v3.0）

> **跨线唯一地盘表**：归属线对名下模块拥有**最终架构拍板权**（永远不拼“谁先提交谁做数”）。
> **零双写原则**：日常改动的背景、原因与细节统一写在根目录 `决策看板.md`，不再重复手抄 `CHANGES.md`。

## 先后协同铁律（钩子自动盯梢，0 Token）

1. **对方正在改（`进行中` 或 30 分钟内热锁）**：**禁直改** → 往 `SHARED/INBOX/<对方线>.md` 提 `[变更请求 CR]`（只写接口契约），本线先 Mock 推进，等对方统一实现后联调。
2. **对方空闲 + 兼容小修**：允许最小侵入直改 → `PostToolUse` 钩子自动路由进对方 `INBOX` 标 `[待复核]`，并在更新 `决策看板.md` 后自动回填原因；对方下次开工复核吸纳。
3. **对方空闲 + 大改核心架构**：不替对方重写 → 同样走 `[变更请求 CR]`。
4. **防工作区抢占**：多线高强度并行推荐用 `python scripts/lane_worktree.py create --lane <线名>` 开独立目录；单目录模式下钩子已硬禁 `git add .` / `-A`。

---

## 一、任务线注册表

<!-- LANES-TABLE -->
| 线名 | 看板字母 | 脚本前缀 | 承包目标 | 收件箱 |
|---|---|---|---|---|
{lanes}

> 看板字母与根目录 `决策看板.md` 对齐（A 线用 A1/A1.1，B 线用 B1/B1.1）。

---

## 二、模块承包表（钩子按「路径范围」自动匹配归属）

<!-- OWNERSHIP-TABLE -->
| 模块 | 路径范围 | 归属线 | 状态 | 备注 |
|---|---|---|---|---|
{modules}

> 路径范围用反引号包住目录或文件（目录以 `/` 结尾，如 `` `src/auth/` ``；多路径逗号分隔）。
> 状态仅用四个：`空闲` / `进行中` / `阻塞` / `已交付`。留空归属线 = `待认领`。

---

## 三、高风险公共文件（多线共享，改动前需确认影响面）

| 文件 | 为什么危险 |
|---|---|
{risks}
"""

INBOX_TMPL = """# {lane} · 跨线协同收件箱

> 本文件由 `collab-boards` 钩子自动维护（0 Token）。
> - `[待复核]`：其他线趁本线空闲对本线模块做的兼容小修，本线复核后改为 `[已吸纳]`（或按本线架构重整，保留对方接口/测试）。
> - `[变更请求 CR]`：其他线向本线提出的跨线能力需求（含接口契约），本线实现后改为 `[已交付]` 并通知对方 `[CR已交付]`。
> - `[CR已交付]`：本线之前发出的 CR 已被对方落地，去 Mock 联调后改为 `[已联调]`。

## 未处理事项

<!-- 钩子与 CR 会自动追加到下方 -->
"""


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "未命名线"


def find_repo_root(start: Path) -> Path:
    p = start.resolve()
    if (p / ".git").exists():
        return p
    for parent in p.parents:
        if (parent / ".git").exists():
            return parent
    return p


def has_code_files(d: Path) -> bool:
    for p in d.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in CODE_EXT:
            continue
        try:
            rel = p.relative_to(d)
        except ValueError:
            continue
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts[:-1]):
            continue
        return True
    return False


def scan_modules(root: Path, board_dir: str) -> list[tuple[str, str]]:
    """扫描项目结构，返回 [(模块名, 路径范围markdown)]。"""
    mods: list[tuple[str, str]] = []

    root_files = [
        p.name for p in sorted(root.iterdir())
        if p.is_file() and p.suffix.lower() in CODE_EXT
    ]
    if root_files:
        pat = ", ".join(f"`{f}`" for f in root_files[:4])
        mods.append(("根目录入口", pat))

    for d in sorted([x for x in root.iterdir() if x.is_dir()]):
        if d.name in SKIP_DIRS or d.name.startswith(".") or d.name == board_dir:
            continue
        subs = sorted([
            s for s in d.iterdir()
            if s.is_dir() and s.name not in SKIP_DIRS and not s.name.startswith(".")
        ])
        targets = subs if subs else [d]
        for t in targets:
            if not has_code_files(t):
                continue
            rel_dir = t.relative_to(root).as_posix() + "/"
            label = d.name if t == d else f"{d.name}/{t.name}"
            mods.append((label, f"`{rel_dir}`"))
    return mods[:30]


def render_ownership(root: Path, board_dir: str, lane_names: list[str], do_scan: bool) -> str:
    default_lanes = lane_names or ["A线", "B线"]
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    prefixes = ["core-", "ui-", "api-", "data-", "ops-"]
    lane_rows = []
    for idx, name in enumerate(default_lanes):
        letter = letters[idx] if idx < len(letters) else f"L{idx + 1}"
        pref = prefixes[idx] if idx < len(prefixes) else f"l{idx + 1}-"
        inbox_rel = f"INBOX/{sanitize_filename(name)}.md"
        lane_rows.append(f"| {name} | {letter} | `{pref}` | 待填 | [{inbox_rel}]({inbox_rel}) |")

    if do_scan:
        mods = scan_modules(root, board_dir)
        mod_rows = [f"| {name} | {pat} | — | 空闲 | |" for name, pat in mods]
        if not mod_rows:
            mod_rows = ["| （暂无代码文件） | `src/` | — | 空闲 | 请按实际目录补充 |"]
    else:
        mod_rows = ["| （示例模块） | `src/example/` | — | 空闲 | 请按实际目录补充 |"]

    risk_candidates = []
    for name in (
        "index.html", "main.js", "main.ts", "App.vue", "App.tsx",
        "app.css", "style.css", "styles.css", "global.css",
        "constants.py", "config.py", "schema.sql", "package.json",
    ):
        if (root / name).exists():
            risk_candidates.append(f"| `{name}` | 全局入口或公共配置，改动影响多条线 |")
    for sub in ("src", "app", "lib", "src/styles", "src/utils"):
        p = root / sub
        if p.is_dir():
            for name in ("index.html", "main.js", "main.ts", "app.css", "utils.py", "util.js", "config.js"):
                if (p / name).exists():
                    risk_candidates.append(f"| `{sub}/{name}` | 被多模块引用的公共文件 |")
    if not risk_candidates:
        risk_candidates = ["| 待填 | 全局入口、公共样式、数据字典等共享文件 |"]

    return OWNERSHIP_TMPL.format(
        lanes="\n".join(lane_rows),
        modules="\n".join(mod_rows),
        risks="\n".join(dict.fromkeys(risk_candidates)),
    )


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main() -> None:
    configure_stdio()
    ap = argparse.ArgumentParser(description="多任务线协同白板 v3.0 一键初始化")
    ap.add_argument("--repo", help="项目根目录，默认当前目录")
    ap.add_argument("--board-dir", default="SHARED", help="白板目录名，默认 SHARED")
    ap.add_argument("--lane-names", default="", help="任务线名，逗号分隔，如 A线,B线")
    ap.add_argument("--no-scan", action="store_true", help="跳过项目结构扫描，只给空模板")
    ap.add_argument("--force", action="store_true", help="白板已存在也覆盖（默认跳过）")
    ap.add_argument("--no-copy-script", action="store_true", help="不复制工具脚本到项目 scripts/")
    ap.add_argument("--commit", action="store_true", help="建完直接 git 提交")
    args = ap.parse_args()

    root = Path(args.repo).resolve() if args.repo else Path.cwd().resolve()
    if not root.is_dir():
        print(f"[错误] 目录不存在：{root}", file=sys.stderr)
        sys.exit(1)

    repo = find_repo_root(root)
    if not (repo / ".git").exists():
        print(f"[提示] {repo} 里没找到 .git —— 仍会建白板，但 worktree 与 git 对账需要 git 仓库。")

    board = root / args.board_dir
    own_path = board / "OWNERSHIP.md"
    if own_path.exists() and not args.force:
        print(f"[跳过] {own_path} 已存在。如需覆盖请加 --force。")
        sys.exit(0)

    lane_names = [n.strip() for n in args.lane_names.split(",") if n.strip()] or ["A线", "B线"]
    (board / "INBOX").mkdir(parents=True, exist_ok=True)
    (board / "REPORTS").mkdir(parents=True, exist_ok=True)

    own_path.write_text(
        render_ownership(root, args.board_dir, lane_names, not args.no_scan),
        encoding="utf-8",
        newline="\n",
    )
    created_inboxes = []
    for lane in lane_names:
        ib = board / "INBOX" / f"{sanitize_filename(lane)}.md"
        if not ib.exists() or args.force:
            ib.write_text(INBOX_TMPL.format(lane=lane), encoding="utf-8", newline="\n")
            created_inboxes.append(ib)

    print(f"[完成] 项目根：{root}")
    print(f"[完成] 地盘表：{own_path}")
    print(f"[完成] 收件箱：{board / 'INBOX'}（已初始化 {', '.join(lane_names)}）")
    print(f"[完成] 报告目录：{board / 'REPORTS'}")

    copied = []
    if not args.no_copy_script:
        dst_dir = root / "scripts"
        dst_dir.mkdir(parents=True, exist_ok=True)
        for name in ("lane_worktree.py", "export_spec.py", "daily_sync_report.py"):
            src = SKILL_SCRIPTS / name
            if src.exists():
                dst = dst_dir / name
                shutil.copy2(src, dst)
                copied.append(f"scripts/{name}")
                print(f"[完成] 脚本：{dst}")

    if args.commit and (repo / ".git").exists():
        files = [f"{args.board_dir}/OWNERSHIP.md"] + [
            f"{args.board_dir}/INBOX/{p.name}" for p in created_inboxes
        ] + copied
        subprocess.run(["git", "-C", str(root), "add"] + files, check=False)
        subprocess.run(
            ["git", "-C", str(root), "commit", "-m", "[基础设施] 初始化多任务线协同白板 v3.0"],
            check=False,
        )
        print("[完成] 已提交到 git")

    print()
    print("下一步：")
    print(f"  1. 打开 {own_path}，把每个目录/模块分给对应归属线")
    print("  2. 需要物理隔离工作区时运行：python scripts/lane_worktree.py create --lane A线")
    print("  3. 阶段交付导出说明书：python scripts/export_spec.py --all")


if __name__ == "__main__":
    main()
