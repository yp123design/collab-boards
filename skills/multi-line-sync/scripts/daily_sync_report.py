#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多任务线按需体检对账脚本（v3.0 · 兼容 v1.0 CHANGES.md）

升级变化：
  - 不再强绑“每晚汇总”，可在任意阶段按需运行（也可挂 /schedule 定时跑）。
  - 自动适配 v3.0（决策看板 + OWNERSHIP.md + INBOX/ + git）与旧版 v1.0（CHANGES.md）。
  - 核心区分「受控跨线协改（已在对方 INBOX 登记）」vs「未同步的真实撞车告警」，减少假阳性噪音。

用法：
  python daily_sync_report.py                        # 默认对账最近 2 天
  python daily_sync_report.py --repo /abs/path --days 7 --stdout
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

UNLABELED = "未标线名"
INFLIGHT = "未完成"
LANE_RE = re.compile(r"^\s*\[(?P<lane>[^\]]+)\]\s*(?P<msg>.*)$")


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def find_repo_root(start: Path) -> Path:
    p = start.resolve()
    if (p / ".git").exists():
        return p
    for parent in p.parents:
        if (parent / ".git").exists():
            return parent
    return p


def git(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "core.quotepath=false", "-C", str(repo), *args]
    try:
        out = subprocess.run(cmd, capture_output=True, check=False)
    except FileNotFoundError:
        return ""
    return out.stdout.decode("utf-8", errors="replace")


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def parse_commits(repo: Path, day_start: str, day_end: str) -> list[dict[str, Any]]:
    if not (repo / ".git").exists():
        return []
    raw = git(
        repo,
        "log",
        f"--since={day_start} 00:00:00",
        f"--until={day_end} 00:00:00",
        "--pretty=format:%h\x01%ad\x01%s",
        "--date=format:%H:%M",
        "--name-only",
    )
    commits: list[dict[str, Any]] = []
    cur = None
    for line in raw.splitlines():
        if "\x01" in line:
            h, t, subj = line.split("\x01", 2)
            m = LANE_RE.match(subj)
            cur = {
                "hash": h,
                "time": t,
                "lane": m.group("lane").strip() if m else UNLABELED,
                "msg": m.group("msg").strip() if m else subj.strip(),
                "files": [],
            }
            commits.append(cur)
        elif line.strip() and cur is not None:
            cur["files"].append(line.strip())
    return commits


def parse_ownership(shared: Path) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    text = read_text(shared / "OWNERSHIP.md")
    unclaimed, in_progress, blocked = [], [], []
    in_mod = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## "):
            in_mod = ("模块承包表" in s) or ("二、" in s)
            continue
        if not in_mod or not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 4 or cells[0] == "模块" or set(cells[0]) <= set("-: "):
            continue
        mod, paths, lane, status = cells[0], cells[1], cells[2], cells[3]
        if lane in ("—", "-", "", "待认领", "待填"):
            unclaimed.append((mod, paths))
        if "进行中" in status:
            in_progress.append((mod, paths, lane))
        if "阻塞" in status:
            blocked.append((mod, paths, lane))
    return unclaimed, in_progress, blocked


def parse_all_inboxes(shared: Path) -> tuple[list[dict[str, str]], set[str]]:
    """返回 (未处理收件箱条目列表, 已受控跨线同步的文件集合)。"""
    inbox_dir = shared / "INBOX"
    pending: list[dict[str, str]] = []
    synced_files: set[str] = set()
    if not inbox_dir.is_dir():
        return pending, synced_files
    for p in sorted(inbox_dir.glob("*.md")):
        owner_lane = p.stem
        for ln in read_text(p).splitlines():
            m = re.match(r"^\s*-\s*\[([^\]]+)\]\s*(.+)$", ln)
            if not m:
                continue
            tag, body = m.group(1).strip(), m.group(2).strip()
            for fm in re.findall(r"文件[：:]\s*`([^`]+)`", body):
                synced_files.add(fm)
            if tag in ("待复核", "变更请求 CR", "CR已交付", "待知晓"):
                pending.append({"owner": owner_lane, "tag": tag, "body": body})
    return pending, synced_files


def status_files(repo: Path, kind: str) -> list[str]:
    if not (repo / ".git").exists():
        return []
    out = []
    for line in git(repo, "status", "--porcelain").splitlines():
        if kind == "untracked" and line.startswith("??"):
            out.append(line[3:].strip().strip('"'))
        elif kind == "modified" and line[:2].strip() == "M":
            out.append(line[3:].strip().strip('"'))
    return out


def build_report(repo: Path, shared: Path, day: str, days: int) -> str:
    day_date = datetime.strptime(day, "%Y-%m-%d")
    start = (day_date - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    end = (day_date + timedelta(days=1)).strftime("%Y-%m-%d")

    commits = parse_commits(repo, start, end)
    unclaimed, in_progress, blocked = parse_ownership(shared)
    pending_inbox, synced_cross_files = parse_all_inboxes(shared)
    untracked = status_files(repo, "untracked")
    modified = status_files(repo, "modified")

    file_lanes: dict[str, set[str]] = defaultdict(set)
    for c in commits:
        for f in c["files"]:
            if not f.startswith("SHARED/") and not f.startswith("决策看板"):
                file_lanes[f].add(c["lane"])
    for f in modified:
        if not f.startswith("SHARED/") and not f.startswith("决策看板"):
            file_lanes[f].add(INFLIGHT)

    conflicts, controlled_cross, inflight_hits = {}, {}, {}
    for f, lanes in file_lanes.items():
        if len(lanes) < 2:
            continue
        named = {l for l in lanes if l not in (UNLABELED, INFLIGHT)}
        if len(named) > 1:
            if f in synced_cross_files:
                controlled_cross[f] = named
            else:
                conflicts[f] = named
        elif named and INFLIGHT in lanes:
            inflight_hits[f] = lanes

    L: list[str] = []
    L.append(f"# 多任务线体检对账报告 · {day}" + (f"（最近 {days} 天）" if days > 1 else ""))
    L.append("")
    L.append(f"> 生成时间：{datetime.now():%Y-%m-%d %H:%M} · 按需运行（如需出某线完整功能说明书请跑 `export_spec.py`）")
    L.append("")

    L.append(f"## 一、区间概况（{start} ~ {day}）")
    L.append("")
    L.append("| 指标 | 数值 |")
    L.append("|---|---|")
    L.append(f"| git 提交数 | {len(commits)} |")
    L.append(f"| 未处理跨线收件箱（`[待复核]`/`[变更请求 CR]`） | {len(pending_inbox)} |")
    L.append(f"| 受控跨线协改（已进收件箱） | {len(controlled_cross)} |")
    L.append(f"| ⚠️ 未同步的真实撞车 | {len(conflicts)} |")
    L.append(f"| ⚠️ 与未提交改动撞车 | {len(inflight_hits)} |")
    L.append(f"| 无人认领模块 | {len(unclaimed)} |")
    L.append(f"| 未提交 / 未跟踪文件 | {len(modified)} / {len(untracked)} |")
    L.append("")

    L.append("## 二、待闭合跨线收件箱（先后协同清单）")
    L.append("")
    if pending_inbox:
        L.append("| 归属线 | 类型 | 详情 |")
        L.append("|---|---|---|")
        for it in pending_inbox:
            L.append(f"| {it['owner']} | `[{it['tag']}]` | {it['body']} |")
    else:
        L.append("_各线收件箱均已清空，无积压的 `[待复核]` 或 `[变更请求 CR]`。_")
    L.append("")

    L.append("## 三、冲突与撞车检测")
    L.append("")
    if conflicts:
        L.append("### ⚠️ 未同步的真实撞车（多线改动同一文件且未进对方收件箱）")
        L.append("")
        L.append("| 文件 | 涉及线 |")
        L.append("|---|---|")
        for f, ls in sorted(conflicts.items()):
            L.append(f"| `{f}` | {'、'.join(sorted(ls))} |")
        L.append("")
    else:
        L.append("- 未同步的真实撞车：无")
        L.append("")

    if controlled_cross:
        L.append("### ✅ 受控跨线协改（已自动路由至归属线收件箱）")
        L.append("")
        for f, ls in sorted(controlled_cross.items()):
            L.append(f"- `{f}`（涉及：{'、'.join(sorted(ls))}）")
        L.append("")

    if inflight_hits:
        L.append("### ⚠️ 已提交 vs 当前工作区未提交撞车")
        L.append("")
        for f, ls in sorted(inflight_hits.items()):
            L.append(f"- `{f}`（{'、'.join(sorted(ls))}）")
        L.append("")

    L.append("## 四、模块认领与状态（防功能缺失）")
    L.append("")
    if unclaimed:
        L.append(f"### 无人认领（{len(unclaimed)} 个）")
        for m, p in unclaimed:
            L.append(f"- **{m}**（{p}）")
        L.append("")
    if in_progress:
        L.append("### 进行中（热保护模块）")
        for m, p, l in in_progress:
            L.append(f"- **{m}**（{p}）— 归属：{l}")
        L.append("")
    if blocked:
        L.append("### 阻塞中")
        for m, p, l in blocked:
            L.append(f"- **{m}**（{p}）— 归属：{l}")
        L.append("")
    if not (unclaimed or in_progress or blocked):
        L.append("_所有模块均已明确认领且无阻塞。_")
        L.append("")

    L.append("## 五、Git 提交明细")
    L.append("")
    if commits:
        L.append("| 时间 | 线名 | hash | 说明 | 文件数 |")
        L.append("|---|---|---|---|---|")
        for c in commits:
            L.append(f"| {c['time']} | {c['lane']} | `{c['hash']}` | {c['msg']} | {len(c['files'])} |")
    else:
        L.append("_区间内暂无提交。_")
    L.append("")

    return "\n".join(L)


def main() -> None:
    configure_stdio()
    ap = argparse.ArgumentParser(description="多任务线按需体检对账（v3.0）")
    ap.add_argument("--repo", help="项目根目录，默认自动向上找 .git")
    ap.add_argument("--board-dir", default="SHARED", help="白板目录名，默认 SHARED")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="报告日期")
    ap.add_argument("--days", type=int, default=2, help="往前合并天数，默认 2")
    ap.add_argument("--stdout", action="store_true", help="同时打印到屏幕")
    args = ap.parse_args()

    repo = find_repo_root(Path(args.repo) if args.repo else Path.cwd())
    shared = repo / args.board_dir
    out_dir = shared / ("REPORTS" if (shared / "REPORTS").exists() or not (shared / "DAILY").exists() else "DAILY")
    out_dir.mkdir(parents=True, exist_ok=True)

    report = build_report(repo, shared, args.date, args.days)
    out = out_dir / f"体检对账-{args.date}.md"
    out.write_text(report, encoding="utf-8", newline="\n")
    print(f"[完成] 体检对账报告已写入：{out}")
    if args.stdout:
        print()
        print(report)


if __name__ == "__main__":
    main()
