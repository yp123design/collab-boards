#!/usr/bin/env python3
"""
Collab Boards v3.0 Unified Lifecycle Hooks for Antigravity.

Single Source of Truth architecture:
  - AI writes ONLY 决策看板.md (0 double-writing to CHANGES.md).
  - Multi-line coordination (SHARED/OWNERSHIP.md + SHARED/INBOX/<lane>.md) is
    enforced and routed automatically with 0 LLM tokens via lifecycle hooks:
      1. SessionStart : Merged hot-layer injection (决策看板热层 + unread INBOX
                        [待复核]/[变更请求 CR] + others' active [进行中] modules).
      2. PreToolUse   : Hard-denies `git add .` / `-A` / `git commit -a` in
                        multi-line repos; guards cross-lane active locks and
                        guides A -> B Change Request (CR) workflow.
      3. PostToolUse  : 0-token objective fact capture into plugin hidden dir
                        (.decision-trace/); refreshes 30m module lease; auto-routes
                        cross-lane edits to SHARED/INBOX/<owner>.md ([待复核]) and
                        backfills the distilled summary when 决策看板.md updates.
      4. Stop         : Safety-net only when project files changed without
                        updating 决策看板.md (0 extra turns when updated proactively).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

STATUS_RE = re.compile(r"\[(进行中|待做|完成|否决)\]")
WRITE_TOOLS = {
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}
IGNORE_PREFIXES = (".git/", "node_modules/", ".venv/", "venv/", "__pycache__/", "dist/", "build/")
DANGEROUS_GIT_RE = re.compile(
    r"(?:^|[;&|]\s*)git\s+(?:-[Cc]\s+\S+\s+)*(?:"
    r"add\s+(?:[^\n;|&]*\s)?(?:--all\b|-A\b|\.(?:\s|$|[;&|]))"
    r"|commit\s+(?:[^\n;|&]*\s)?(?:--all\b|-(?:[a-zA-Z]*a[a-zA-Z]*)\b)"
    r")",
    re.IGNORECASE,
)
LEASE_TTL_SECONDS = 30 * 60  # 30 minutes auto-expiry to prevent deadlocks


def emit(obj: dict[str, Any]) -> None:
    """Write pure-ASCII-escaped UTF-8 JSON to stdout (safe on all Windows codepages)."""
    sys.stdout.write(json.dumps(obj, ensure_ascii=True))
    sys.stdout.flush()


def read_payload() -> dict[str, Any]:
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
    if not raw:
        return {}
    return json.loads(raw)


def get_workspace_root(payload: dict[str, Any]) -> Path | None:
    ws_paths = payload.get("workspacePaths") or []
    for p in ws_paths:
        if p:
            candidate = Path(p)
            if candidate.exists() and candidate.is_dir():
                return candidate.resolve()
    cwd = payload.get("cwd")
    if cwd:
        candidate = Path(cwd)
        if candidate.exists() and candidate.is_dir():
            return candidate.resolve()
    return None


def get_trace_root() -> Path:
    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        root = Path(plugin_data) / ".decision-trace"
    else:
        root = Path(__file__).resolve().parent.parent / ".decision-trace"
    root.mkdir(parents=True, exist_ok=True)
    return root


def workspace_key(ws_root: Path) -> str:
    # Share lease/trace namespace across git worktrees of the same repo!
    repo_anchor = ws_root
    git_entry = ws_root / ".git"
    if git_entry.is_file():
        try:
            txt = git_entry.read_text(encoding="utf-8", errors="replace").strip()
            if txt.lower().startswith("gitdir:"):
                gdir = Path(txt.split(":", 1)[1].strip())
                if not gdir.is_absolute():
                    gdir = (ws_root / gdir).resolve()
                # .git/worktrees/<name> -> parent.parent is common .git dir
                if gdir.parent.name == "worktrees":
                    repo_anchor = gdir.parent.parent.parent.resolve()
        except Exception:
            pass
    norm = str(repo_anchor).lower() if os.name == "nt" else str(repo_anchor)
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", repo_anchor.name).strip("_") or "workspace"
    return f"{slug[:24]}-{digest}"


def get_workspace_trace_dir(ws_root: Path) -> Path:
    base = get_trace_root() / workspace_key(ws_root)
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_session_paths(ws_root: Path, conversation_id: str) -> tuple[Path, Path]:
    safe_conv = re.sub(r"[^a-zA-Z0-9_-]+", "_", conversation_id or "default")[:64]
    base = get_workspace_trace_dir(ws_root)
    sessions_dir = base / "sessions"
    state_dir = base / "turn_state"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    return sessions_dir / f"{safe_conv}.jsonl", state_dir / f"{safe_conv}.json"


def find_active_board(ws_root: Path) -> Path | None:
    candidates: list[Path] = []
    for p in ws_root.glob("决策看板*.md"):
        if p.is_file():
            candidates.append(p)
    try:
        for child in ws_root.iterdir():
            if child.is_dir() and not child.name.startswith("."):
                for p in child.glob("决策看板*.md"):
                    if p.is_file():
                        candidates.append(p)
    except OSError:
        pass
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def find_shared_dir(ws_root: Path) -> Path | None:
    d = ws_root / "SHARED"
    if d.is_dir():
        return d
    return None


def is_board_file(path: Path) -> bool:
    return path.name.startswith("决策看板") and path.name.endswith(".md")


def extract_status(line: str) -> str | None:
    m = STATUS_RE.search(line)
    return m.group(1) if m else None


# ---------------------------------------------------------------- Ownership & Leases

def parse_ownership_table(shared_dir: Path | None) -> list[dict[str, Any]]:
    """Parse SHARED/OWNERSHIP.md module table (supports both v3.0 and legacy v1.0 columns)."""
    if not shared_dir:
        return []
    own_file = shared_dir / "OWNERSHIP.md"
    if not own_file.exists():
        return []
    text = own_file.read_text(encoding="utf-8", errors="replace")

    modules: list[dict[str, Any]] = []
    in_mod_section = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## "):
            in_mod_section = ("模块承包表" in s) or ("二、" in s)
            continue
        if not in_mod_section or not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 4:
            continue
        mod_name, paths_cell, owner, status = cells[0], cells[1], cells[2], cells[3]
        if mod_name in ("模块", "线名", "文件") or set(mod_name) <= set("-: "):
            continue
        if owner in ("—", "-", "", "待认领", "待填"):
            owner = ""
        # Extract path tokens from backticks or comma/Chinese-comma separated items
        backticks = re.findall(r"`([^`]+)`", paths_cell)
        raw_patterns = backticks if backticks else [p.strip() for p in re.split(r"[,，、;；]+", paths_cell) if p.strip()]
        patterns: list[str] = []
        for pat in raw_patterns:
            cleaned = pat.strip().strip("./")
            if cleaned and not cleaned.startswith("等") and "暂无" not in cleaned and "请" not in cleaned:
                patterns.append(cleaned)
        # Legacy v1.0 compatibility: module name itself may be a directory path like "src/auth"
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
    return modules


def match_file_owner(rel_posix: str, modules: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Find the most specific matching module record for a workspace-relative path."""
    rel_norm = rel_posix.strip().lstrip("./")
    best: tuple[int, dict[str, Any]] | None = None
    for m in modules:
        for pat in m["patterns"]:
            p = pat.lstrip("./")
            matched = False
            if p.endswith("/"):
                matched = rel_norm.startswith(p)
            elif p.endswith("/*"):
                matched = rel_norm.startswith(p[:-1])
            else:
                matched = (rel_norm == p) or rel_norm.startswith(p + "/")
            if matched:
                score = len(p)
                if best is None or score > best[0]:
                    best = (score, m)
    return best[1] if best else None


def detect_branch_lane(ws_root: Path) -> str:
    """Detect lane name from git branch like lane/A线 or lane/frontend."""
    try:
        git_path = ws_root / ".git"
        head_file = None
        if git_path.is_dir():
            head_file = git_path / "HEAD"
        elif git_path.is_file():
            txt = git_path.read_text(encoding="utf-8", errors="replace").strip()
            if txt.lower().startswith("gitdir:"):
                gdir = Path(txt.split(":", 1)[1].strip())
                if not gdir.is_absolute():
                    gdir = (ws_root / gdir).resolve()
                head_file = gdir / "HEAD"
        if head_file and head_file.exists():
            ref = head_file.read_text(encoding="utf-8", errors="replace").strip()
            m = re.search(r"refs/heads/lane/(.+)$", ref)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return ""


def load_leases(ws_root: Path) -> dict[str, Any]:
    lease_file = get_workspace_trace_dir(ws_root) / "leases.json"
    now = time.time()
    data: dict[str, Any] = {}
    if lease_file.exists():
        try:
            raw = json.loads(lease_file.read_text(encoding="utf-8"))
            # Prune expired leases
            data = {k: v for k, v in raw.items() if now - float(v.get("ts", 0)) < LEASE_TTL_SECONDS}
        except Exception:
            data = {}
    return data


def save_leases(ws_root: Path, leases: dict[str, Any]) -> None:
    lease_file = get_workspace_trace_dir(ws_root) / "leases.json"
    lease_file.write_text(json.dumps(leases, ensure_ascii=False, indent=2), encoding="utf-8")


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "未命名线"


def ensure_inbox_file(shared_dir: Path, lane: str) -> Path:
    inbox_dir = shared_dir / "INBOX"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    p = inbox_dir / f"{sanitize_filename(lane)}.md"
    if not p.exists():
        header = (
            f"# {lane} · 跨线协同收件箱\n\n"
            "> 本文件由 `collab-boards` 钩子自动维护（0 Token）。\n"
            "> - `[待复核]`：其他线趁本线空闲对本线模块做的兼容小修，本线复核后可改为 `[已吸纳]` 或按本线架构重整。\n"
            "> - `[变更请求 CR]`：其他线向本线提出的跨线能力需求（含接口契约），本线实现后改为 `[已交付]`。\n"
            "> - `[CR已交付]`：本线之前发出的 CR 已被对方实现，可去 Mock 联调后改为 `[已联调]`。\n\n"
            "## 未处理事项\n\n"
        )
        p.write_text(header, encoding="utf-8", newline="\n")
    return p


def append_inbox_cross_edit(
    shared_dir: Path,
    owner_lane: str,
    actor_lane: str,
    rel_path: str,
    conv_id: str,
    module_name: str,
) -> Path:
    inbox_path = ensure_inbox_file(shared_dir, owner_lane)
    text = inbox_path.read_text(encoding="utf-8", errors="replace")
    marker = f"锚点：`{conv_id}`"
    # Deduplicate same (conv_id, file) pending review item
    for line in text.splitlines():
        if "[待复核]" in line and f"`{rel_path}`" in line and marker in line:
            return inbox_path
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    entry = (
        f"- [待复核] {now_str} | 执行方：{actor_lane} | 模块：{module_name} | 文件：`{rel_path}` | {marker}\n"
        f"  - 改动说明：（待 {actor_lane} 更新决策看板后自动回填）\n"
    )
    if not text.endswith("\n"):
        text += "\n"
    inbox_path.write_text(text + entry, encoding="utf-8", newline="\n")
    return inbox_path


def extract_latest_decision_summary(board_path: Path) -> str:
    """Extract the most recently appended decision entry title + 决策/原因 line for INBOX backfill."""
    try:
        text = board_path.read_text(encoding="utf-8", errors="replace")
        entries = re.split(r"(?m)^(?=###\s+)", text)
        valid = [e.strip() for e in entries if e.strip().startswith("### ")]
        if not valid:
            return ""
        last = valid[-1]
        lines = [ln.strip() for ln in last.splitlines() if ln.strip()]
        title = lines[0].lstrip("#").strip()
        detail = ""
        for ln in lines[1:]:
            if ln.startswith(("- 决策：", "- 决策:", "- 原因与细节：", "- 原因与细节:", "- 结果：", "- 结果:")):
                detail = ln.lstrip("- ").strip()
                break
        return f"{title}（{detail}）" if detail else title
    except Exception:
        return ""


def backfill_inbox_summaries(shared_dir: Path, conv_id: str, summary: str) -> None:
    if not summary:
        return
    inbox_dir = shared_dir / "INBOX"
    if not inbox_dir.is_dir():
        return
    marker = f"锚点：`{conv_id}`"
    for p in inbox_dir.glob("*.md"):
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            changed = False
            for i, ln in enumerate(lines):
                if marker in ln and i + 1 < len(lines) and "更新决策看板后自动回填" in lines[i + 1]:
                    lines[i + 1] = f"  - 改动说明：{summary}"
                    changed = True
            if changed:
                p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        except Exception:
            pass


def collect_unread_inbox_digest(shared_dir: Path | None, lane: str) -> str:
    if not shared_dir:
        return ""
    inbox_dir = shared_dir / "INBOX"
    if not inbox_dir.is_dir():
        return ""
    targets = [inbox_dir / f"{sanitize_filename(lane)}.md"] if lane else sorted(inbox_dir.glob("*.md"))
    items: list[str] = []
    for p in targets:
        if not p.exists():
            continue
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        cur_block: list[str] = []
        capturing = False
        for ln in lines:
            if re.match(r"^\s*-\s*\[(待复核|变更请求\s*CR|CR已交付|待知晓)\]", ln):
                if cur_block:
                    items.append("\n".join(cur_block))
                cur_block = [f"({p.stem}) {ln.strip()}"]
                capturing = True
            elif capturing and (ln.startswith("  ") or ln.startswith("\t")):
                cur_block.append(ln.rstrip())
            else:
                if cur_block:
                    items.append("\n".join(cur_block))
                    cur_block = []
                capturing = False
        if cur_block:
            items.append("\n".join(cur_block))
    if not items:
        return ""
    return "## 跨线收件箱未处理项（需优先知晓/复核）\n" + "\n".join(items[-10:])


# ---------------------------------------------------------------- Hot Digest

def compress_todo_tree(section_text: str, max_full_lines: int = 35) -> str:
    lines = [ln.rstrip() for ln in section_text.splitlines()]
    bullet_lines = [ln for ln in lines if re.match(r"^\s*[-*]\s+", ln)]
    if len(bullet_lines) <= max_full_lines:
        return "\n".join(lines).strip()

    kept: list[str] = []
    folded_done = 0
    for idx, ln in enumerate(lines):
        if not re.match(r"^\s*[-*]\s+", ln):
            if ln.strip() and not ln.strip().startswith(">"):
                kept.append(ln)
            continue
        status = extract_status(ln)
        indent = len(ln) - len(ln.lstrip(" "))
        has_active_child = False
        for nxt in lines[idx + 1 :]:
            if not re.match(r"^\s*[-*]\s+", nxt):
                continue
            nxt_indent = len(nxt) - len(nxt.lstrip(" "))
            if nxt_indent <= indent:
                break
            if extract_status(nxt) in ("进行中", "待做", "否决"):
                has_active_child = True
                break
        if status == "完成" and not has_active_child:
            folded_done += 1
        else:
            kept.append(ln)

    if folded_done:
        kept.append(f"- （已折叠 {folded_done} 条纯 [完成] 叶子任务，完整树见看板文件）")
    return "\n".join(kept).strip()


def build_hot_digest(
    board_path: Path | None,
    shared_dir: Path | None,
    ws_root: Path,
    conversation_id: str,
    trace_file: Path,
    branch_lane: str,
) -> str:
    out: list[str] = []

    if board_path and board_path.exists():
        text = board_path.read_text(encoding="utf-8", errors="replace")
        rel_board = board_path.relative_to(ws_root).as_posix()
        parts = re.split(r"(?m)^(?=##\s+)", text)
        header_lines: list[str] = []
        sections: list[tuple[str, str]] = []

        for part in parts:
            stripped = part.strip()
            if not stripped:
                continue
            if stripped.startswith("## "):
                first_nl = stripped.find("\n")
                if first_nl == -1:
                    sections.append((stripped, ""))
                else:
                    sections.append((stripped[:first_nl].strip(), stripped[first_nl + 1 :].strip()))
            else:
                header_lines = [ln for ln in stripped.splitlines() if ln.strip()][:4]

        out.append(f"[决策看板 & 协同白板热层自动注入 · {rel_board}]")
        if header_lines:
            out.append("\n".join(header_lines))

        done_count = 0
        todo_archive_count = 0
        in_progress_entries: list[str] = []
        rejected_entries: list[str] = []

        for title, body in sections:
            if "任务线" in title or "主要网页索引" in title or title.startswith("## 〇"):
                clean_lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith(">")]
                clean_body = "\n".join(clean_lines).strip()
                if clean_body:
                    out.append(f"{title}\n{clean_body}")
            elif "待办步骤树" in title or title.startswith("## ①"):
                compressed = compress_todo_tree(body)
                if compressed:
                    out.append(f"{title}\n{compressed}")
            elif "决策档案" in title or title.startswith("## ②"):
                entries = re.split(r"(?m)^(?=###\s+)", body)
                for entry in entries:
                    entry_s = entry.strip()
                    if not entry_s.startswith("### "):
                        continue
                    status = extract_status(entry_s.splitlines()[0])
                    if status == "进行中":
                        in_progress_entries.append(entry_s)
                    elif status == "否决":
                        rejected_entries.append(entry_s)
                    elif status == "完成":
                        done_count += 1
                    elif status == "待做":
                        todo_archive_count += 1
                    else:
                        in_progress_entries.append(entry_s)

        if in_progress_entries:
            out.append("## ② 当前 [进行中] 档案（热层）\n" + "\n\n".join(in_progress_entries[-6:]))
        if rejected_entries:
            out.append("## ② 最近 [否决] 方案（避坑热层）\n" + "\n\n".join(rejected_entries[-8:]))

        out.append(
            f"> 冷层说明：已有 {done_count} 条 [完成] 历史详档（及 {todo_archive_count} 条 [待做] 草案）留在冷层 `{rel_board}`，"
            "**同会话后续轮次无需重复 read_file 全文**；仅在 debug 回溯具体编号时按需局部读取。"
        )
    else:
        out.append("[多线协同白板热层自动注入]")

    # Multi-line hot layer: unread INBOX + others' active modules (compact)
    if shared_dir:
        inbox_digest = collect_unread_inbox_digest(shared_dir, branch_lane)
        if inbox_digest:
            out.append(inbox_digest)

        modules = parse_ownership_table(shared_dir)
        active_mods = [m for m in modules if "进行中" in m["status"] and m["owner"]]
        if active_mods:
            lines = ["## 多线红线（他人正在进行中的模块，禁直改，需走 CR 契约）"]
            for m in active_mods[:10]:
                lines.append(f"- `{m['module']}` ({m['raw_paths']}) — 归属：**{m['owner']}** [进行中]")
            out.append("\n".join(lines))

    lane_hint = f" · 当前分支识别线：`{branch_lane}`" if branch_lane else ""
    out.append(
        f"> 本会话轨迹锚点：`conversation://{conversation_id}` · 动作日志 `{trace_file.as_posix()}`{lane_hint}\n"
        "> 单一事实源规范：收工只需更新 `决策看板.md`（状态置前：`- [完成] A1.1 ...` / `### [完成] A1.1 ...`），无需再手抄 `CHANGES.md`；跨线小修由钩子自动路由进对方 `SHARED/INBOX/`。"
    )
    return "\n\n".join(out)


# ---------------------------------------------------------------- State Helpers

def load_turn_state(state_file: Path) -> dict[str, Any]:
    if state_file.exists():
        try:
            return json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "lane": "",
        "files_changed": [],
        "html_files": [],
        "cross_edits": [],
        "errors": [],
        "board_updated_step": None,
        "last_work_step": None,
        "min_work_step": None,
        "last_reminded_step": None,
    }


def save_turn_state(state_file: Path, state: dict[str, Any]) -> None:
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def rel_if_inside(ws_root: Path, raw_path: str) -> tuple[Path, str] | None:
    if not raw_path:
        return None
    try:
        p = Path(raw_path)
        if not p.is_absolute():
            p = (ws_root / p).resolve()
        else:
            p = p.resolve()
        rel = p.relative_to(ws_root).as_posix()
        return p, rel
    except Exception:
        return None


def extract_tool_path(args: dict[str, Any]) -> str:
    return str(
        args.get("Path")
        or args.get("path")
        or args.get("TargetFile")
        or args.get("target_file")
        or args.get("file_path")
        or ""
    )


# ---------------------------------------------------------------- Event Handlers

def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    ws_root = get_workspace_root(payload)
    if not ws_root:
        return {}
    board = find_active_board(ws_root)
    shared = find_shared_dir(ws_root)
    if not board and not shared:
        return {}
    conv_id = str(payload.get("conversationId") or "")
    trace_file, state_file = get_session_paths(ws_root, conv_id)
    branch_lane = detect_branch_lane(ws_root)
    if branch_lane:
        state = load_turn_state(state_file)
        if not state.get("lane"):
            state["lane"] = branch_lane
            save_turn_state(state_file, state)
    digest = build_hot_digest(board, shared, ws_root, conv_id, trace_file, branch_lane)
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": digest,
                }
            }
        ]
    }


def handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    ws_root = get_workspace_root(payload)
    if not ws_root:
        return {"decision": "allow"}
    shared = find_shared_dir(ws_root)
    if not shared:
        return {"decision": "allow"}

    tool_call = payload.get("toolCall") or {}
    tool_name = str(tool_call.get("name") or "").lower()
    args = tool_call.get("args") or {}
    conv_id = str(payload.get("conversationId") or "")

    # 1. Hard-block dangerous batch git add/commit in multi-line workspaces
    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        if DANGEROUS_GIT_RE.search(cmd):
            return {
                "decision": "deny",
                "reason": (
                    "⛔ [collab-boards 多线门禁] 严禁在多任务线共享仓库执行 `git add .` / `git add -A` / `git commit -a`（会把其他线的半成品一并提交）。"
                    "请改为显式列出自己修改的文件：`git add <file1> <file2>`，或使用 `lane_worktree.py` 开启独立工作区。"
                ),
            }
        return {"decision": "allow"}

    # 2. Guard cross-lane active ownership & live leases before file edits
    if tool_name in WRITE_TOOLS:
        resolved = rel_if_inside(ws_root, extract_tool_path(args))
        if not resolved:
            return {"decision": "allow"}
        abs_p, rel = resolved
        if is_board_file(abs_p) or rel.upper().startswith("SHARED/") or rel.startswith(IGNORE_PREFIXES):
            return {"decision": "allow"}

        _, state_file = get_session_paths(ws_root, conv_id)
        state = load_turn_state(state_file)
        current_lane = state.get("lane") or detect_branch_lane(ws_root)

        # Check live cross-session file/module lease first (catches concurrent edits even without lane names)
        leases = load_leases(ws_root)
        modules = parse_ownership_table(shared)
        mod = match_file_owner(rel, modules)
        lease_key = f"mod:{mod['module']}" if mod else f"file:{rel}"
        active_lease = leases.get(lease_key)
        if active_lease and active_lease.get("conv_id") != conv_id:
            mins = max(1, int((time.time() - float(active_lease.get("ts", time.time()))) / 60))
            holder = active_lease.get("lane") or f"另一会话({str(active_lease.get('conv_id', ''))[:8]})"
            owner_str = mod["owner"] if (mod and mod["owner"]) else holder
            return {
                "decision": "ask",
                "reason": (
                    f"⛔ [跨线热锁拦截] `{rel}` 正在被 **{holder}** 活跃修改（{mins} 分钟前刚编辑）。\n"
                    f"为避免“谁先提交谁做数”和架构覆盖，建议：**不要直接改**，改为向 `SHARED/INBOX/{sanitize_filename(owner_str)}.md` "
                    "提交一条 `[变更请求 CR]`（写清需要的接口契约），本线先用 Mock 推进；如确需强制修改请确认放行。"
                ),
            }

        # Check OWNERSHIP.md active [进行中] module owned by another lane
        if mod and mod["owner"] and current_lane and mod["owner"] != current_lane and "进行中" in mod["status"]:
            return {
                "decision": "ask",
                "reason": (
                    f"⛔ [归属权门禁] `{rel}` 归属 **{mod['owner']}** 且在 `SHARED/OWNERSHIP.md` 中处于 `进行中`（当前线：{current_lane}）。\n"
                    f"归属线拥有该模块架构拍板权。建议向 `SHARED/INBOX/{sanitize_filename(mod['owner'])}.md` 提 `[变更请求 CR]` 并用 Mock 解耦推进；"
                    "若已与对方对齐且确需直接修改，请确认放行。"
                ),
            }

    return {"decision": "allow"}


def handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    ws_root = get_workspace_root(payload)
    if not ws_root:
        return {}

    tool_call = payload.get("toolCall") or {}
    tool_name = str(tool_call.get("name") or "").lower()
    args = tool_call.get("args") or {}
    step_idx = payload.get("stepIdx")
    error = str(payload.get("error") or "").strip()
    conv_id = str(payload.get("conversationId") or "")
    now = datetime.now().isoformat(timespec="seconds")

    trace_file, state_file = get_session_paths(ws_root, conv_id)
    state = load_turn_state(state_file)
    shared = find_shared_dir(ws_root)

    record: dict[str, Any] = {"ts": now, "stepIdx": step_idx, "tool": tool_name}

    if tool_name in WRITE_TOOLS:
        resolved = rel_if_inside(ws_root, extract_tool_path(args))
        if not resolved:
            return {}
        abs_p, rel = resolved
        record["relPath"] = rel
        if error:
            record["error"] = error[:300]

        with trace_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        if is_board_file(abs_p):
            state["board_updated_step"] = step_idx
            # Backfill distilled decision summary into any cross-lane INBOX items created by this session
            if shared:
                summary = extract_latest_decision_summary(abs_p)
                backfill_inbox_summaries(shared, conv_id, summary)
            state["files_changed"] = []
            state["html_files"] = []
            state["cross_edits"] = []
            state["errors"] = []
            state["min_work_step"] = None
            save_turn_state(state_file, state)
            return {}

        if rel.startswith(IGNORE_PREFIXES) or rel.upper().startswith("SHARED/"):
            return {}

        if rel not in state["files_changed"]:
            state["files_changed"].append(rel)
        if abs_p.suffix.lower() in (".html", ".htm") and rel not in state["html_files"]:
            state["html_files"].append(rel)
        if isinstance(step_idx, int):
            state["last_work_step"] = step_idx
            if state["min_work_step"] is None or step_idx < state["min_work_step"]:
                state["min_work_step"] = step_idx

        # Multi-line ownership check: bind lane lazily, refresh active lease, auto-route cross-lane edit to INBOX
        if shared:
            modules = parse_ownership_table(shared)
            mod = match_file_owner(rel, modules)
            current_lane = state.get("lane") or detect_branch_lane(ws_root)

            # Lazy bind session to the first owned module it edits (when no other session holds its lease)
            leases = load_leases(ws_root)
            if mod and mod["owner"] and not current_lane:
                existing = leases.get(f"mod:{mod['module']}")
                if not existing or existing.get("conv_id") == conv_id:
                    current_lane = mod["owner"]
                    state["lane"] = current_lane

            # Acquire/refresh 30-min lease for own module (or raw file if unowned)
            lease_key = f"mod:{mod['module']}" if mod else f"file:{rel}"
            if not mod or not mod["owner"] or mod["owner"] == current_lane:
                leases[lease_key] = {
                    "conv_id": conv_id,
                    "lane": current_lane,
                    "file": rel,
                    "ts": time.time(),
                }
                save_leases(ws_root, leases)

            # Cross-lane edit detected! Auto-route to owner's SHARED/INBOX/<owner>.md
            if mod and mod["owner"] and current_lane and mod["owner"] != current_lane:
                append_inbox_cross_edit(
                    shared_dir=shared,
                    owner_lane=mod["owner"],
                    actor_lane=current_lane,
                    rel_path=rel,
                    conv_id=conv_id,
                    module_name=mod["module"],
                )
                ce = {"file": rel, "owner": mod["owner"], "module": mod["module"]}
                if ce not in state["cross_edits"]:
                    state["cross_edits"].append(ce)

        save_turn_state(state_file, state)
        return {}

    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "").strip()
        record["command"] = cmd[:240]
        if error:
            record["error"] = error[:300]
        with trace_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        if error:
            state["errors"].append({"stepIdx": step_idx, "command": cmd[:120], "error": error[:180]})
            state["errors"] = state["errors"][-8:]
            save_turn_state(state_file, state)
        return {}

    return {}


def handle_stop(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("terminationReason") != "NO_TOOL_CALL":
        return {}
    if payload.get("continuationActive"):
        return {}

    ws_root = get_workspace_root(payload)
    if not ws_root:
        return {}

    board = find_active_board(ws_root)
    if not board:
        return {}

    conv_id = str(payload.get("conversationId") or "")
    trace_file, state_file = get_session_paths(ws_root, conv_id)
    state = load_turn_state(state_file)

    last_work_step = state.get("last_work_step")
    board_updated_step = state.get("board_updated_step")
    last_reminded_step = state.get("last_reminded_step")
    files_changed: list[str] = state.get("files_changed") or []

    if last_work_step is None or not files_changed:
        return {}
    if board_updated_step is not None and board_updated_step >= last_work_step:
        return {}
    if last_reminded_step == last_work_step:
        return {}

    state["last_reminded_step"] = last_work_step
    save_turn_state(state_file, state)

    rel_board = board.relative_to(ws_root).as_posix()

    def link_from_board(rel_from_ws: str) -> str:
        try:
            rel_to_board = Path(os.path.relpath(ws_root / rel_from_ws, board.parent)).as_posix()
        except Exception:
            rel_to_board = rel_from_ws
        return f"[{rel_to_board}]({rel_to_board})"

    file_links = "、".join(link_from_board(p) for p in files_changed[:20])
    if len(files_changed) > 20:
        file_links += f" 等共 {len(files_changed)} 个文件"

    html_files: list[str] = state.get("html_files") or []
    cross_edits: list[dict[str, str]] = state.get("cross_edits") or []
    errors: list[dict[str, Any]] = state.get("errors") or []
    min_step = state.get("min_work_step")
    step_span = f"step {min_step}-{last_work_step}" if min_step is not None else f"step {last_work_step}"
    trace_posix = trace_file.as_posix()

    lines = [
        f"【决策看板防漏兜底】本轮已修改项目文件，但尚未更新 `{rel_board}`（单一事实源：只需写这一处，无需再手抄 CHANGES.md）。",
        "以下是钩子自动采集的客观事实骨架，请你趁上下文完整自提炼「背景 / 决策 / 原因与细节 / 被否方案 / 边界」并写入看板：",
        f"- 改动文件：{file_links}",
    ]
    if html_files:
        html_links = "、".join(link_from_board(p) for p in html_files)
        lines.append(f"- 涉及网页：{html_links}（若是面向人使用的正式交付页，请顺手登记到「〇 主要网页索引」；临时/实验页不登记）")
    if cross_edits:
        ce_txt = "、".join(f"`{c['file']}`（归属 {c['owner']}）" for c in cross_edits)
        lines.append(f"- 跨线协改已自动路由：{ce_txt} → 已写入对方 `SHARED/INBOX/` 标 `[待复核]`，更新完看板后改动说明会自动回填进去")
    if errors:
        err_summary = "; ".join(f"`{e.get('command', '')}` -> {e.get('error', '')}" for e in errors[-3:])
        lines.append(f"- 过程报错信号：{err_summary}（如有踩坑或被否尝试，请顺手提炼进「原因与细节」或「被否方案」）")

    lines.extend(
        [
            f"- 现场锚点（直接贴入档案的「现场」行）：`[会话记录](conversation://{conv_id}) · {trace_posix} ({step_span})`",
            "- 格式要求：状态标记一律置前（`- [完成] A1.1 ...` 与 `### [完成] A1.1 ...`），更新完看板即可结束本轮。",
        ]
    )

    return {"decision": "continue", "reason": "\n".join(lines)}


def main() -> None:
    try:
        payload = read_payload()
        event = str(payload.get("hookEventName") or "")
        if event == "SessionStart":
            emit(handle_session_start(payload))
        elif event == "PreToolUse":
            emit(handle_pre_tool_use(payload))
        elif event == "PostToolUse":
            emit(handle_post_tool_use(payload))
        elif event == "Stop":
            emit(handle_stop(payload))
        else:
            emit({})
    except Exception:
        # Never block or crash the agent loop due to unexpected hook errors
        emit({})


if __name__ == "__main__":
    main()
