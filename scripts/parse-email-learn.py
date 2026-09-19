#!/usr/bin/env python3
"""Check questions.md and run the parse-email-learn skill when it has answers.

The skill is invoked the same way process-email.py invokes parse-email: by
shelling out to the opencode CLI, which discovers skills from
{app-folder}/.opencode/skills.
"""

import shutil
import subprocess
import sys
from pathlib import Path

# Scripts run from {app-folder}/bin; the app-folder root is where
# .opencode/skills and config.yaml live, so opencode runs from there.
SCRIPT_DIR = Path(__file__).resolve().parent
APP_FOLDER = SCRIPT_DIR.parent


def find_opencode():
    """Locate the opencode binary (PATH first, then the default install dir)."""
    which = shutil.which("opencode")
    if which:
        return which
    default = Path.home() / ".opencode/bin/opencode"
    if default.is_file():
        return str(default)
    return None


def call_skill(output_folder):
    """Invoke the parse-email-learn skill headlessly via `opencode run`."""
    opencode = find_opencode()
    if not opencode:
        print("未找到 opencode 可执行文件")
        return 1
    prompt = f"parse-email-learn {output_folder}"
    proc = subprocess.run(
        # set a timeout 2 minutes
        ["gtimeout", "120", "opencode", "run", "--auto", prompt],
        cwd=str(APP_FOLDER),
    )
    return proc.returncode


def has_answered_question(lines):
    """Return whether any `[Response]:` marker is followed by non-empty content.

    Content counts when it appears after the marker on the same line, or on a
    following line before the next `[Response]:` / `##` heading.
    """
    marker = "[Response]:"
    for index, line in enumerate(lines):
        position = line.find(marker)
        if position == -1:
            continue
        if line[position + len(marker):].strip():
            return True
        for following in lines[index + 1:]:
            stripped = following.strip()
            if stripped.startswith(marker) or stripped.startswith("##"):
                break
            if stripped:
                return True
    return False


def main(argv=None):
    """Check for questions.md and call parse-email-learn skill if it has answered questions."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print(f"用法: {Path(sys.argv[0]).name} <output-folder>")
        return 2
    output_folder = Path(args[0]).expanduser()
    questions_path = output_folder / "questions.md"

    # Check if questions.md exists
    if not questions_path.exists():
        print(f"questions.md 不存在: {questions_path}")
        return 0

    try:
        with open(questions_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception as e:
        print(f"读取 questions.md 文件失败: {e}")
        return 1

    # Only proceed when a [Response]: marker is followed by non-empty content.
    if not has_answered_question(lines):
        print(f"questions.md 无已回答的问题: {questions_path}")
        return 0

    print(f"questions.md 存在已回答的问题: {questions_path}")
    print("正在调用 parse-email-learn 技能...")

    result = call_skill(str(output_folder))
    if result == 0:
        print("parse-email-learn 技能执行完成")
    else:
        print(f"parse-email-learn 技能退出码 {result}")
    return result


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
