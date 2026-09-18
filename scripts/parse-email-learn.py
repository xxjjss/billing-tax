#!/usr/bin/env python3
"""Check for questions.md and call parse-email-learn skill if file exists and is not empty."""

import sys
from pathlib import Path

# Allow the script to use the shared helper and logger from the repository root.
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))

def main(argv=None):
    """Check for questions.md and call parse-email-learn skill if file exists and is not empty."""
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

    # Check if questions.md is not empty (has non-zero length and non-empty characters)
    if questions_path.stat().st_size == 0:
        print(f"questions.md 文件为空: {questions_path}")
        return 0

    try:
        with open(questions_path, "r", encoding="utf-8") as f:
            content = f.read()
            if not content.strip():
                print(f"questions.md 文件内容为空: {questions_path}")
                return 0
    except Exception as e:
        print(f"读取 questions.md 文件失败: {e}")
        return 1

    # If file exists and is not empty, call parse-email-learn skill
    print(f"questions.md 文件存在且不为空: {questions_path}")
    print("正在调用 parse-email-learn 技能...")

    try:
        # Call the parse-email-learn skill (lazy import: provided by runtime)
        from skill import skill

        result = skill("parse-email-learn", str(output_folder))
        print(f"parse-email-learn 技能执行完成: {result}")
        return 0
    except Exception as e:
        print(f"调用 parse-email-learn 技能失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))