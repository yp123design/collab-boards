#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按模块归属导出《功能与变更说明书》（v3.0 核心产物 · 0 Token）

解决核心痛点：
  当 A 线顺手改了 B 线的代码（或向 B 线提了 CR 需求），传统按“提交人/执行线”拉清单会把 A 的改动漏掉。
  本脚本按 `SHARED/OWNERSHIP.md` 的【模块归属】反查，自动聚合：
    1. 本线主改（决策看板档案 + git 提交，命中本线归属文件）
    2. 跨线协改（来自 SHARED/INBOX/<本线>.md + 其他线在决策看板/git 中触及本线文件的记录，明确标注「由 X 线协改」）
    3. 变更请求（CR）与未决复核项提醒

用法：
  python export_spec.py --lane B线                 # 仅导出 B 线功能说明书
  python export_spec.py --all                      # 为 OWNERSHIP.md 中所有归属线各导出一份
  python export_spec.py --repo /path --lane B线 --stdout
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

STATUS_RE = re.compile(r"\[(进行中|待做|完成|否决)\]")
LANE_COMMIT_RE = re.compile(r"^\s*\[(?P<lane>[^\]]+)\]\s*(?P<msg>.*)$")


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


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


def read_text(p: Path) -> str:
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8", errors="replace")


def find_active_board(repo: Path) -> Path | None:
    candidates = [p for p in repo.glob("决策看板*.md") if p.is_file()]
    for child in repo.iterdir():
        if child.is_dir() and not child.name.startswith("."):
            candidates.extend(p for p in child.glob("决策看板*.md") if p.is_file())
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def parse_ownership(shared: Path) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """返回 (看板字母->线名映射, 模块列表)。"""
    text = read_text(shared / "OWNERSHIP.md")
    letter_to_lane: dict[str, str] = {}
    modules: list[dict[str, Any]] = []
    section = ""

    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## "):
            if "任务线" in s or "一、" in s:
                section = "lanes"
            elif "模块承包表" in s or "二、" in s:
                section = "modules"
            else:
                section = ""
            continue
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 4 or set(cells[0]) <= set("-: "):
            continue
        if section == "lanes" and cells[0] != "线名":
            lane_name, letter = cells[0], cells[1]
            if letter and len(letter) <= 3 and letter != "待填":
                letter_to_lane[letter.upper()] = lane_name
        elif section == "modules" and cells[0] != "模块":
            mod_name, paths_cell, owner, status = cells[0], cells[1], cells[2], cells[3]
            if owner in ("—", "-", "", "待认领", "待填"):
                owner = ""
            backticks = re.findall(r"`([^`]+)`", paths_cell)
            raw_pats = backticks if backticks else [x.strip() for x in re.split(r"[,，、;；]+", paths_cell) if x.strip()]
            patterns = [
                p.strip().strip("./")
                for p in raw_pats
                if p.strip() and not p.strip().startswith("等") and "暂无" not in p
            ]
            if "/" in mod_name and mod_name not in patterns:
                patterns.append(mod_name.strip().strip("./"))
            modules.append(
                {
                    "module": mod_name,
                    "patterns": patterns,
                    "owner": owner,
                    "status": status,
                    "raw_paths": paths_cell,
                }
            )
    return letter_to_lane, modules


def match_owner(rel_path: str, modules: list[dict[str, Any]]) -> dict[str, Any] | None:
    rel_norm = rel_path.strip().lstrip("./")
    best = None
    for m in modules:
        for pat in m["patterns"]:
            p = pat.lstrip("./")
            hit = rel_norm.startswith(p) if p.endswith("/") else (rel_norm == p or rel_norm.startswith(p + "/"))
            if hit and (best is None or len(p) > best[0]):
                best = (len(p), m)
    return best[1] if best else None


def parse_decision_board(board: Path | None, repo: Path, letter_to_lane: dict[str, str]) -> list[dict[str, Any]]:
    if not board or not board.exists():
        return []
    text = read_text(board)
    entries = []
    # Also read board's own 任务线登记表 as fallback letter->lane mapping
    in_reg = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## "):
            in_reg = "任务线登记" in s
            continue
        if in_reg and s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) >= 2 and cells[0] != "线" and not (set(cells[0]) <= set("-: ")):
                if cells[1].upper() not in letter_to_lane and len(cells[1]) <= 3:
                    letter_to_lane[cells[1].upper()] = cells[0]

    raw_blocks = re.split(r"(?m)^(?=###\s+)", text)
    for blk in raw_blocks:
        blk_s = blk.strip()
        if not blk_s.startswith("### "):
            continue
        lines = blk_s.splitlines()
        heading = lines[0].lstrip("#").strip()
        status_m = STATUS_RE.search(heading)
        status = status_m.group(1) if status_m else ""
        # Extract code like A1.1 / B2
        id_m = re.search(r"\b([A-Z])(\d+(?:\.\d+)*)\b", heading)
        letter = id_m.group(1) if id_m else ""
        actor_lane = letter_to_lane.get(letter, f"{letter}线" if letter else "未标线")

        fields: dict[str, str] = {}
        files: list[str] = []
        for ln in lines[1:]:
            m = re.match(r"^-\s*([^：:]+)[：:]\s*(.+)$", ln.strip())
            if not m:
                continue
            k, v = m.group(1).strip(), m.group(2).strip()
            fields[k] = v
            if k == "文件":
                # Extract markdown links [label](target) or backtick paths
                links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", v)
                if links:
                    for target in links:
                        if target.startswith(("http://", "https://", "conversation://")):
                            continue
                        try:
                            rel = (board.parent / target).resolve().relative_to(repo.resolve()).as_posix()
                            files.append(rel)
                        except Exception:
                            files.append(target)
                else:
                    for tok in re.findall(r"`([^`]+)`", v):
                        files.append(tok)

        entries.append(
            {
                "heading": heading,
                "status": status,
                "actor_lane": actor_lane,
                "letter": letter,
                "fields": fields,
                "files": files,
            }
        )
    return entries


def parse_inbox(shared: Path, lane: str) -> list[dict[str, str]]:
    p = shared / "INBOX" / f"{sanitize_filename(lane)}.md"
    if not p.exists():
        return []
    items: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for ln in read_text(p).splitlines():
        m = re.match(r"^\s*-\s*\[([^\]]+)\]\s*(.+)$", ln)
        if m:
            if cur:
                items.append(cur)
            cur = {"tag": m.group(1).strip(), "head": m.group(2).strip(), "notes": ""}
        elif cur and (ln.startswith("  ") or ln.startswith("\t")):
            cur["notes"] += ("\n" if cur["notes"] else "") + ln.strip()
    if cur:
        items.append(cur)
    return items


def parse_git_commits(repo: Path, days: int) -> list[dict[str, Any]]:
    if not (repo / ".git").exists():
        return []
    args = [
        "git", "-c", "core.quotepath=false", "-C", str(repo),
        "log", "--pretty=format:%h\x01%ad\x01%s", "--date=format:%Y-%m-%d %H:%M", "--name-only",
    ]
    if days > 0:
        args.append(f"--since={days} days ago")
    try:
        r = subprocess.run(args, capture_output=True, check=False)
    except FileNotFoundError:
        return []
    raw = r.stdout.decode("utf-8", errors="replace")
    commits: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in raw.splitlines():
        if "\x01" in line:
            h, dt, subj = line.split("\x01", 2)
            m = LANE_COMMIT_RE.match(subj)
            cur = {
                "hash": h,
                "date": dt,
                "actor": m.group("lane").strip() if m else "未标线",
                "msg": m.group("msg").strip() if m else subj.strip(),
                "files": [],
            }
            commits.append(cur)
        elif line.strip() and cur is not None:
            cur["files"].append(line.strip())
    return commits


def build_lane_spec(
    lane: str,
    repo: Path,
    shared: Path,
    modules: list[dict[str, Any]],
    board_entries: list[dict[str, Any]],
    commits: list[dict[str, Any]],
) -> str:
    owned_mods = [m for m in modules if m["owner"] == lane]
    inbox_items = parse_inbox(shared, lane)

    own_decisions: list[dict[str, Any]] = []
    cross_decisions: list[tuple[dict[str, Any], list[str]]] = []

    for e in board_entries:
        hit_files = [f for f in e["files"] if (match_owner(f, owned_mods) is not None)]
        if e["actor_lane"] == lane:
            own_decisions.append(e)
        elif hit_files:
            # Another lane's decision touched THIS lane's owned files!
            cross_decisions.append((e, hit_files))

    own_commits: list[tuple[dict[str, Any], list[str]]] = []
    cross_commits: list[tuple[dict[str, Any], list[str]]] = []
    for c in commits:
        hit_files = [f for f in c["files"] if (match_owner(f, owned_mods) is not None)]
        if not hit_files:
            continue
        if c["actor"] == lane:
            own_commits.append((c, hit_files))
        else:
            cross_commits.append((c, hit_files))

    pending_inbox = [it for it in inbox_items if it["tag"] in ("待复核", "变更请求 CR", "CR已交付", "待知晓")]
    handled_inbox = [it for it in inbox_items if it not in pending_inbox]

    today = datetime.now().strftime("%Y-%m-%d %H:%M")
    L: list[str] = []
    L.append(f"# 《{lane}》模块功能与变更说明书")
    L.append("")
    L.append(f"> 生成时间：{today} · 聚合依据：`SHARED/OWNERSHIP.md`（按模块归属反查，自动汇总本线自改 + 跨线协改，零遗漏）")
    L.append("")

    # 一、归属范围
    L.append("## 一、本线归属模块范围")
    L.append("")
    if owned_mods:
        L.append("| 模块 | 路径范围 | 当前状态 | 备注 |")
        L.append("|---|---|---|---|")
        for m in owned_mods:
            L.append(f"| {m['module']} | {m['raw_paths']} | {m['status']} | |")
    else:
        L.append("_尚未在 `SHARED/OWNERSHIP.md` 分配具体路径范围。_")
    L.append("")

    # 二、本线主改功能与决策详情
    L.append("## 二、本线主改功能与决策详档")
    L.append("")
    if own_decisions:
        for e in own_decisions:
            L.append(f"### {e['heading']}")
            for k in ("日期", "背景", "决策", "原因与细节", "被否方案", "否决原因", "替代", "结果", "边界", "文件"):
                if k in e["fields"]:
                    L.append(f"- **{k}**：{e['fields'][k]}")
            L.append("")
    else:
        L.append("_决策看板中暂无本线独立条目。_")
        L.append("")

    # 三、跨线协改汇总（关键！B 线说明书完整体现 A/C 线的改动）
    L.append("## 三、跨线协改与协同需求记录（他人动过本线模块）")
    L.append("")
    L.append("> 以下改动由其他任务线触发或实施，但直接影响本线名下代码，已按归属自动归并进本说明书：")
    L.append("")

    has_cross = False
    if cross_decisions:
        has_cross = True
        L.append("### 3.1 来自其他线决策档案的跨线修改")
        L.append("")
        for e, hit_files in cross_decisions:
            L.append(f"- **[{e['actor_lane']} 协改]** {e['heading']}")
            L.append(f"  - 涉及本线文件：{', '.join(f'`{f}`' for f in hit_files)}")
            for k in ("背景", "决策", "原因与细节", "结果", "边界"):
                if k in e["fields"]:
                    L.append(f"  - {k}：{e['fields'][k]}")
        L.append("")

    if inbox_items:
        has_cross = True
        L.append("### 3.2 跨线收件箱（协改复核 & CR 契约）")
        L.append("")
        for it in pending_inbox + handled_inbox:
            L.append(f"- **[{it['tag']}]** {it['head']}")
            if it["notes"]:
                for nline in it["notes"].splitlines():
                    L.append(f"  {nline}")
        L.append("")

    if cross_commits:
        has_cross = True
        L.append("### 3.3 Git 历史中非本线触及本线文件的提交")
        L.append("")
        L.append("| 时间 | 执行线 | Commit | 说明 | 涉及本线文件 |")
        L.append("|---|---|---|---|---|")
        for c, hit_files in cross_commits[:30]:
            f_str = ", ".join(f"`{f}`" for f in hit_files[:4])
            if len(hit_files) > 4:
                f_str += f" 等{len(hit_files)}个"
            L.append(f"| {c['date']} | {c['actor']} | `{c['hash']}` | {c['msg']} | {f_str} |")
        L.append("")

    if not has_cross:
        L.append("_暂无其他任务线修改本线模块代码的记录。_")
        L.append("")

    # 四、本线 Git 变更清单
    L.append("## 四、本线 Git 提交记录")
    L.append("")
    if own_commits:
        L.append("| 时间 | Commit | 说明 | 涉及本线文件 |")
        L.append("|---|---|---|---|")
        for c, hit_files in own_commits[:30]:
            f_str = ", ".join(f"`{f}`" for f in hit_files[:4])
            L.append(f"| {c['date']} | `{c['hash']}` | {c['msg']} | {f_str} |")
    else:
        L.append("_区间内暂无本线标签提交。_")
    L.append("")

    # 五、交付前待核对提醒
    if pending_inbox:
        L.append("## 五、交付前待核对项（⚠️ 未闭合）")
        L.append("")
        L.append(f"本线收件箱仍有 **{len(pending_inbox)}** 条未处理事项（`[待复核]` / `[变更请求 CR]`），建议在正式交付前逐条确认：")
        L.append("")
        for it in pending_inbox:
            L.append(f"- [{it['tag']}] {it['head']}")
        L.append("")

    return "\n".join(L)


def main() -> None:
    configure_stdio()
    ap = argparse.ArgumentParser(description="按模块归属导出《功能与变更说明书》")
    ap.add_argument("--repo", help="项目根目录（默认自动向上找 .git）")
    ap.add_argument("--board-dir", default="SHARED", help="白板目录名，默认 SHARED")
    ap.add_argument("--lane", default="", help="导出哪条线的说明书，如 B线")
    ap.add_argument("--all", action="store_true", help="为 OWNERSHIP.md 中所有归属线各导出一份")
    ap.add_argument("--days", type=int, default=30, help="回溯多少天 git 提交（0 表示全部，默认 30）")
    ap.add_argument("--stdout", action="store_true", help="同时打印到标准输出")
    args = ap.parse_args()

    repo = find_repo_root(Path(args.repo) if args.repo else Path.cwd())
    shared = repo / args.board_dir
    if not (shared / "OWNERSHIP.md").exists():
        print(f"[错误] 未找到 {shared / 'OWNERSHIP.md'}，请先初始化多线白板。", file=sys.stderr)
        sys.exit(1)

    letter_to_lane, modules = parse_ownership(shared)
    board = find_active_board(repo)
    board_entries = parse_decision_board(board, repo, letter_to_lane)
    commits = parse_git_commits(repo, args.days)

    lanes: list[str] = []
    if args.lane:
        lanes = [args.lane.strip()]
    elif args.all:
        seen = set()
        for m in modules:
            if m["owner"] and m["owner"] not in seen:
                seen.add(m["owner"])
                lanes.append(m["owner"])
        if not lanes:
            lanes = list(dict.fromkeys(letter_to_lane.values()))
    else:
        print("[错误] 请指定 --lane <线名> 或 --all", file=sys.stderr)
        sys.exit(1)

    out_dir = shared / "REPORTS"
    out_dir.mkdir(parents=True, exist_ok=True)
    day_str = datetime.now().strftime("%Y-%m-%d")

    for lane in lanes:
        spec = build_lane_spec(lane, repo, shared, modules, board_entries, commits)
        out_path = out_dir / f"功能说明书-{sanitize_filename(lane)}-{day_str}.md"
        out_path.write_text(spec, encoding="utf-8", newline="\n")
        print(f"[完成] 已导出《{lane}》功能说明书：{out_path}")
        if args.stdout:
            print()
            print(spec)


if __name__ == "__main__":
    main()
