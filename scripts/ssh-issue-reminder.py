#!/usr/bin/env python3
"""Read-only GitHub and backup reminders for interactive SSH logins; no persistent cache."""

import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID


CONFIG = Path.home() / ".config/personal-ops/ssh-issue-reminder.json"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
LOG_TAIL_BYTES = 65536
LOG_LINE = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)")


def read_settings(path):
    with path.open(encoding="utf-8") as stream:
        settings = json.loads(stream.read(65537))
    if not isinstance(settings, dict) or type(settings.get("enabled")) is not bool:
        raise ValueError("invalid settings")
    if not settings["enabled"]:
        return settings
    UUID(settings["activate_after_boot"])
    issues = settings["issues"]
    if not isinstance(issues, list) or not 1 <= len(issues) <= 8:
        raise ValueError("invalid issue list")
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("invalid issue")
        repo, number, label = issue["repo"], issue["number"], issue["label"]
        if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("invalid repository")
        if type(number) is not int or not 1 <= number <= 1_000_000_000:
            raise ValueError("invalid number")
        if not isinstance(label, str) or not 1 <= len(label) <= 160 or not label.isprintable():
            raise ValueError("invalid label")
    backups = settings.get("backups", [])
    if not isinstance(backups, list) or len(backups) > 8:
        raise ValueError("invalid backup list")
    for backup in backups:
        if not isinstance(backup, dict):
            raise ValueError("invalid backup")
        for key in ("label", "log", "success"):
            value = backup[key]
            if not isinstance(value, str) or not 1 <= len(value) <= 160 or not value.isprintable():
                raise ValueError("invalid backup text")
        if not backup["log"].startswith("/"):
            raise ValueError("invalid backup log")
        if type(backup["max_age_hours"]) is not int or not 1 <= backup["max_age_hours"] <= 720:
            raise ValueError("invalid backup age")
    return settings


def backup_problem(backup):
    """Return what is wrong with a daily backup, or None when its last success is recent."""
    try:
        with open(backup["log"], "rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - LOG_TAIL_BYTES))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return "로그를 읽을 수 없습니다."
    for line in reversed(lines):
        match = LOG_LINE.fullmatch(line)
        if not match or not match[2].startswith(backup["success"]):
            continue
        try:
            last = datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        # A success dated in the future proves nothing, so it warns as well.
        if timedelta(0) <= datetime.now() - last <= timedelta(hours=backup["max_age_hours"]):
            return None
        return (f"마지막 성공 {last:%Y-%m-%d %H:%M}, "
                f"최근 {backup['max_age_hours']}시간 안에 성공한 기록이 없습니다.")
    return "성공 기록이 없습니다."


def show_backup_problems(backups, output):
    problems = [(backup, backup_problem(backup)) for backup in backups]
    problems = [(backup, problem) for backup, problem in problems if problem]
    if not problems:
        return
    print("\n[백업 알림]", file=output)
    for backup, problem in problems:
        print(f"- {backup['label']}: {problem}", file=output)
        print(f"  로그: {backup['log']}", file=output)


def issue_state(issue):
    env = os.environ.copy()
    env.update(GH_HOST="github.com", GH_PROMPT_DISABLED="1", GH_PAGER="cat", NO_COLOR="1")
    env.pop("GH_DEBUG", None)
    env.pop("GH_FORCE_TTY", None)
    try:
        result = subprocess.run(
            ["/usr/bin/gh", "issue", "view", str(issue["number"]),
             "--repo", "github.com/" + issue["repo"], "--json", "state"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
            check=False,
            env=env,
        )
        if result.returncode == 0:
            payload = json.loads(result.stdout)
            if isinstance(payload, dict) and payload.get("state") in ("OPEN", "CLOSED"):
                return payload["state"]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return "UNKNOWN"


def show_reminders(config_path, boot_id_path, output, *, preview=False):
    try:
        settings = read_settings(config_path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        print("\n[SSH 작업 알림] 설정 확인 불가: 알림 설정 파일을 확인하세요.\n", file=output)
        return
    if not settings["enabled"]:
        return
    # First, because it is local: slow GitHub queries can use up the login hook's time limit.
    show_backup_problems(settings.get("backups", []), output)
    if not preview:
        try:
            boot_id = UUID(boot_id_path.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            print("\n[SSH 작업 알림] 부팅 정보 확인 불가: 작업 상태를 직접 확인하세요.\n", file=output)
            return
        if boot_id == UUID(settings["activate_after_boot"]):
            return

    issues = settings["issues"]
    with ThreadPoolExecutor(max_workers=len(issues)) as pool:
        states = list(pool.map(issue_state, issues))
    pending = [(issue, state) for issue, state in zip(issues, states) if state != "CLOSED"]
    if not pending:
        return
    print("\n[SSH 미완료 작업 알림]", file=output)
    for issue, state in pending:
        status = "미완료" if state == "OPEN" else "상태 확인 불가 (네트워크/gh 인증 확인 필요)"
        print(f"- [{status}] {issue['label']}", file=output)
        print(f"  https://github.com/{issue['repo']}/issues/{issue['number']}", file=output)
    print("다른 작업 종료 후 승인된 절차로 진행하세요. 이 알림은 작업을 실행하지 않습니다.\n", file=output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="Check now without SSH/reboot gating")
    args = parser.parse_args()
    if not args.preview and not (
        os.environ.get("SSH_CONNECTION") and os.environ.get("SSH_TTY")
        and sys.stdin.isatty() and sys.stdout.isatty()
    ):
        return 0
    show_reminders(CONFIG, BOOT_ID, sys.stdout, preview=args.preview)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
