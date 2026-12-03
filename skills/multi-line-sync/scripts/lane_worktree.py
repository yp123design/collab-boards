#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多任务线工作区隔离工具（git worktree 一键管理）

彻底解决多条 AI 任务线并行开发时的「工作区抢占」「.git/index.lock 撞车」与「半成品互相破坏编译」。
每条线拥有独立目录、独立暂存区、独立分支 lane/<线名>，共享同一份 .git 对象库（秒建、零冗余）。

用法：
  python lane_worktree.py create --lane A线                # 基于当前分支创建 ../<repo>-lane-A线
  python lane_worktree.py create --lane B线 --base main    # 基于 main 创建
  python lane_worktree.py list                             # 查看所有工作区
  python lane_worktree.py remove --lane A线                # 合并收尾后清理工作区
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path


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


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(
            args=["git", *args],
            returncode=127,
            stdout="",
            stderr="系统未安装 git 或 git 不在 PATH 中，请先安装 Git 后再使用 worktree 隔离功能。",
        )


def sanitize_slug(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "-", name).strip("-") or "lane"


def branch_exists(repo: Path, branch: str) -> bool:
    r = run_git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    return r.returncode == 0


def cmd_create(repo: Path, lane: str, base: str, target_dir: str) -> int:
    slug = sanitize_slug(lane)
    branch = f"lane/{slug}"
    wt_path = Path(target_dir).resolve() if target_dir else (repo.parent / f"{repo.name}-lane-{slug}")

    if wt_path.exists():
        print(f"[已存在] 工作区目录已存在：{wt_path}")
        print(f"提示：直接在 Antigravity 打开该目录即可开展 {lane} 开发。")
        return 0

    if branch_exists(repo, branch):
        r = run_git(repo, "worktree", "add", str(wt_path), branch)
    else:
        cmd = ["worktree", "add", "-b", branch, str(wt_path)]
        if base:
            cmd.append(base)
        r = run_git(repo, *cmd)

    if r.returncode != 0:
        print(f"[失败] 创建 worktree 失败：\n{r.stderr.strip()}", file=sys.stderr)
        return r.returncode

    print(f"[完成] 已为「{lane}」创建独立工作区！")
    print(f"  目录：{wt_path}")
    print(f"  分支：{branch}")
    print()
    print("使用方式：")
    print(f"  1. 新开一个 AI 会话，将工作区指向：{wt_path}")
    print(f"  2. 钩子会自动从分支名 `{branch}` 识别当前线为 `{slug}`，无需手动配置")
    print(f"  3. 收工合并顺序建议：基础被依赖线先合入主干，依赖方 rebase 主干联调后再合入")
    return 0


def cmd_list(repo: Path) -> int:
    r = run_git(repo, "worktree", "list")
    if r.returncode != 0:
        print(r.stderr.strip(), file=sys.stderr)
        return r.returncode
    print(r.stdout.strip())
    return 0


def cmd_remove(repo: Path, lane: str, force: bool, delete_branch: bool) -> int:
    slug = sanitize_slug(lane)
    branch = f"lane/{slug}"
    wt_path = repo.parent / f"{repo.name}-lane-{slug}"

    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(wt_path))
    r = run_git(repo, *args)
    if r.returncode != 0:
        print(f"[失败] 移除工作区失败：\n{r.stderr.strip()}", file=sys.stderr)
        return r.returncode
    print(f"[完成] 已移除工作区：{wt_path}")

    if delete_branch and branch_exists(repo, branch):
        flag = "-D" if force else "-d"
        rb = run_git(repo, "branch", flag, branch)
        if rb.returncode == 0:
            print(f"[完成] 已删除分支：{branch}")
        else:
            print(f"[提示] 分支未删除（可能尚未合并）：{rb.stderr.strip()}", file=sys.stderr)
    return 0


def main() -> None:
    configure_stdio()
    ap = argparse.ArgumentParser(description="多任务线 git worktree 一键管理")
    ap.add_argument("--repo", help="主仓库路径（默认自动向上找 .git）")
    sub = ap.add_subparsers(dest="action", required=True)

    p_create = sub.add_parser("create", help="为指定任务线创建独立 worktree 工作区")
    p_create.add_argument("--lane", required=True, help="任务线名，如 A线 / frontend")
    p_create.add_argument("--base", default="", help="基于哪个分支/提交创建（默认当前 HEAD）")
    p_create.add_argument("--dir", default="", help="自定义工作区目录路径")

    sub.add_parser("list", help="列出当前所有 worktree 工作区")

    p_rm = sub.add_parser("remove", help="移除任务线工作区")
    p_rm.add_argument("--lane", required=True, help="任务线名")
    p_rm.add_argument("--force", action="store_true", help="强制移除（含未提交改动）")
    p_rm.add_argument("--delete-branch", action="store_true", help="同时删除对应 lane/* 分支")

    args = ap.parse_args()
    repo = find_repo_root(Path(args.repo) if args.repo else Path.cwd())
    if not (repo / ".git").exists():
        print(f"[错误] {repo} 不是 git 仓库，无法创建 worktree。", file=sys.stderr)
        sys.exit(1)

    if args.action == "create":
        sys.exit(cmd_create(repo, args.lane, args.base, args.dir))
    elif args.action == "list":
        sys.exit(cmd_list(repo))
    elif args.action == "remove":
        sys.exit(cmd_remove(repo, args.lane, args.force, args.delete_branch))


if __name__ == "__main__":
    main()
