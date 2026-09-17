#!/usr/bin/env bash
# install.sh - 安装 billing-tax 应用到 app-folder(来自 config.yaml.template)
#
# 所做工作:
#   1. 读取 config.yaml.template 中的 app-folder 并创建应用目录
#   2. 应用目录下创建/合并 config.yaml(template 新增字段追加到已有配置，
#      含已存在顶层 key 下新增的二级 key，如 model.available)
#   3. 复制 scripts/ 到 {app-folder}/bin,并检查 PATH
#   4. 复制 config_loader / logging_helper / config.yaml.template 等组件到 app-folder
#   5. 物化 agents/ + skills/ 到 $APP_FOLDER/.opencode/,让 opencode 自动发现
#      并同步 opencode.jsonc 的 skills.paths 注册到 .opencode/skills
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE="$REPO_DIR/config.yaml.template"

#--------------------------------------------------------------
# 1. 读取 app-folder
#--------------------------------------------------------------
read_app_folder() {
  local line value
  line="$(sed -n 's/^app-folder:[[:space:]]*//p' "$TEMPLATE" | head -n 1)"
  value="${line%%#*}"        # 去掉行内注释
  value="${value//\"/}"      # 去掉双引号
  value="${value//\'/}"      # 去掉单引号
  value="$(printf '%s' "$value" | sed 's/[[:space:]]*$//')"  # 去掉末尾空白
  value="${value/#\~/$HOME}" # 展开 ~
  printf '%s' "$value"
}

APP_FOLDER="$(read_app_folder)"
if [[ -z "$APP_FOLDER" ]]; then
  echo "error: 无法从 $TEMPLATE 读取 app-folder" >&2
  exit 1
fi
BIN_DIR="$APP_FOLDER/bin"

echo "==> 应用目录: $APP_FOLDER"
mkdir -p "$BIN_DIR"

#--------------------------------------------------------------
# 2. 应用目录 config.yaml 创建/合并
#--------------------------------------------------------------
APP_CONFIG="$APP_FOLDER/config.yaml"

# 将 src 中 dst 缺失的顶层 key 块(含其缩进子块)追加到 dst
append_missing_top_level() {
  local src="$1" dst="$2"
  local dst_keys key block
  dst_keys="$({ grep -E '^[^[:space:]#].*:' "$dst" || true; } | sed -E 's/^([^:]*):.*/\1/')"
  while IFS= read -r key; do
    if [[ -z "$key" ]] || printf '%s\n' "$dst_keys" | grep -qxF "$key"; then
      continue
    fi
    block="$(awk -v key="$key" '
      function is_top(l) { return (l ~ /^[^[:space:]#]/ && l ~ /:/) }
      {
        if (on) {
          if (is_top($0) && $0 !~ "^" key "[[:space:]]*:") exit
          print
        } else if ($0 ~ "^" key "[[:space:]]*:") { on = 1; print }
      }' "$src")"
    if [[ -n "$block" ]]; then
      printf '\n%s\n' "$block" >> "$dst"
      echo "  config.yaml 已追加新字段: $key"
    fi
    done < <(grep -E '^[^[:space:]#].*:' "$src" | sed -E 's/^([^:]*):.*/\1/')
}

# 将 src 中、dst 已存在顶层 key 之下缺失的二级 key 块追加到 dst 对应块末尾
# (顶层合并补不上这种，如 model 之下新增的 available)。只处理二级，
# 更深层级的新增请手动合并。
append_missing_nested() {
  local src="$1" dst="$2"
  python3 - "$src" "$dst" <<'PY'
import re
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
TOP = re.compile(r"^[^ \t#][^:]*:")

def split_top(lines):
    for i, line in enumerate(lines):
        if TOP.match(line):
            yield line.split(":", 1)[0].strip(), i

def top_block_end(lines, start):
    for i in range(start + 1, len(lines)):
        if TOP.match(lines[i]):
            return i
    return len(lines)

def children(lines, start, end):
    """Direct-child key -> (line_index, indent), list-aware."""
    result = {}
    list_indent = None
    for i in range(start + 1, end):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        nospace = line.lstrip(" \t")
        if list_indent is not None and indent > list_indent:
            continue
        list_indent = None
        if nospace.startswith("- "):
            list_indent = indent
            continue
        if indent > 0 and ":" in nospace:
            key = nospace.split(":", 1)[0].strip()
            if key and key not in result:
                result[key] = (i, indent)
    return result

def child_block(lines, end, idx, indent):
    block = [lines[idx]]
    for i in range(idx + 1, end):
        line = lines[i]
        if TOP.match(line):
            break
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            block.append(line)
            continue
        cur = len(line) - len(line.lstrip(" \t"))
        if cur <= indent:
            break
        block.append(line)
    return block

src_lines = open(src_path, encoding="utf-8").read().splitlines(keepends=True)
dst_lines = open(dst_path, encoding="utf-8").read().splitlines(keepends=True)

src_tops = dict(split_top(src_lines))
dst_tops = dict(split_top(dst_lines))

added = []
for key, s_start in src_tops.items():
    if key not in dst_tops:
        continue
    s_end = top_block_end(src_lines, s_start)
    d_start = dst_tops[key]
    d_end = top_block_end(dst_lines, d_start)
    src_kids = children(src_lines, s_start, s_end)
    dst_kids = children(dst_lines, d_start, d_end)
    missing = [k for k in src_kids if k not in dst_kids]
    if not missing:
        continue
    chunk = []
    for k in missing:
        idx, indent = src_kids[k]
        chunk.extend(child_block(src_lines, s_end, idx, indent))
        added.append(f"{key}.{k}")
    while chunk and not chunk[-1].strip():
        chunk.pop()
    block = ["\n"] + chunk
    if not block[-1].endswith("\n"):
        block[-1] = block[-1] + "\n"
    dst_lines[d_end:d_end] = block
    dst_tops = dict(split_top(dst_lines))

if added:
    open(dst_path, "w", encoding="utf-8").write("".join(dst_lines))
    for item in added:
        print(f"  config.yaml 已追加新字段: {item}")
PY
}

if [[ ! -f "$APP_CONFIG" ]]; then
  cp "$TEMPLATE" "$APP_CONFIG"
  echo "==> 已创建 $APP_CONFIG (复制自 config.yaml.template)"
else
  echo "==> 合并配置字段 -> $APP_CONFIG"
  append_missing_top_level "$TEMPLATE" "$APP_CONFIG"
  echo "==> 合并嵌套配置字段 -> $APP_CONFIG"
  append_missing_nested "$TEMPLATE" "$APP_CONFIG"
fi

#--------------------------------------------------------------
# 3. 复制 scripts/ 到 bin,检查 PATH
#--------------------------------------------------------------
echo "==> 复制脚本到 $BIN_DIR"
cp "$REPO_DIR"/scripts/*.py "$BIN_DIR"/
cp -R "$REPO_DIR/scripts/schemas" "$BIN_DIR/schemas" 2>/dev/null || true
cp "$REPO_DIR/scripts/start-processing-email" "$BIN_DIR/start-processing-email"
chmod +x "$BIN_DIR/start-processing-email"
if [[ ! -f "$BIN_DIR/processing-email.date" ]]; then
  cp "$REPO_DIR/scripts/processing-email.date" "$BIN_DIR/processing-email.date"
  echo "  已创建 processing-email.date"
fi

JOB_SCHEDULER_SOURCE="$REPO_DIR/scripts/job-scheduler/job-scheduler.py"
cp "$JOB_SCHEDULER_SOURCE" "$BIN_DIR/job-scheduler.py"
chmod +x "$BIN_DIR/job-scheduler.py"
ln -sf job-scheduler.py "$BIN_DIR/job-scheduler"
echo "  已安装 job-scheduler 命令"

if [[ "$(uname -s)" == "Darwin" ]]; then
  LAUNCHD_LABEL="com.billing-tax.job-scheduler"
  LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
  LAUNCHD_PLIST="$LAUNCH_AGENTS_DIR/$LAUNCHD_LABEL.plist"
  LAUNCHD_DOMAIN="gui/$(id -u)"
  JOB_SCHEDULER_PYTHON="$HOME/.venv/bin/python"
  if [[ ! -x "$JOB_SCHEDULER_PYTHON" ]]; then
    JOB_SCHEDULER_PYTHON="$(command -v python3)"
  fi
  mkdir -p "$LAUNCH_AGENTS_DIR"
  cat > "$LAUNCHD_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LAUNCHD_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$JOB_SCHEDULER_PYTHON</string>
    <string>$BIN_DIR/job-scheduler.py</string>
    <string>run</string>
    <string>--foreground</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$APP_FOLDER</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
</dict>
</plist>
EOF
  launchctl bootout "$LAUNCHD_DOMAIN/$LAUNCHD_LABEL" 2>/dev/null || true
  OLD_SCHEDULER_PATTERN="$BIN_DIR/job-scheduler.py run --foreground"
  if pgrep -f "$OLD_SCHEDULER_PATTERN" >/dev/null 2>&1; then
    echo "  正在停止已有 job-scheduler 实例"
    pkill -TERM -f "$OLD_SCHEDULER_PATTERN" 2>/dev/null || true
    for _ in {1..20}; do
      pgrep -f "$OLD_SCHEDULER_PATTERN" >/dev/null 2>&1 || break
      sleep 0.25
    done
    pkill -KILL -f "$OLD_SCHEDULER_PATTERN" 2>/dev/null || true
  fi
  launchctl bootstrap "$LAUNCHD_DOMAIN" "$LAUNCHD_PLIST"
  echo "  已注册 LaunchAgent: $LAUNCHD_LABEL"
fi

case ":${PATH}:" in
  *":${BIN_DIR}:"*) echo "  PATH 已包含 $BIN_DIR";;
  *)
    echo "  提示: $BIN_DIR 不在系统 PATH 中。请添加后命令行可直接运行脚本,例如:"
    echo "      export PATH=\"$BIN_DIR:\$PATH\""
    ;;
esac

#--------------------------------------------------------------
# 4. 复制根目录组件(config 与 log helper)到 app-folder
#--------------------------------------------------------------
echo "==> 复制组件到 $APP_FOLDER"
cp "$REPO_DIR/config_loader.py" "$REPO_DIR/logging_helper.py" "$APP_FOLDER"/
mkdir -p "$APP_FOLDER/schema"
cp "$REPO_DIR/schema/receipt.schema.yaml" "$APP_FOLDER/schema/receipt.schema.yaml"

#--------------------------------------------------------------
# 5. 物化 agents/skills 到 $APP_FOLDER/.opencode/,供 opencode 自动发现
#--------------------------------------------------------------
OP_AGENTS="$APP_FOLDER/.opencode/agents"
OP_SKILLS="$APP_FOLDER/.opencode/skills"
echo "==> 同步 opencode 组件到 $APP_FOLDER/.opencode/"
mkdir -p "$OP_AGENTS" "$OP_SKILLS"

cp "$REPO_DIR"/agents/*.md "$OP_AGENTS"/ 2>/dev/null || true
for skill_dir in "$REPO_DIR"/skills/*/; do
  [[ -d "$skill_dir" ]] || continue
  name="$(basename "$skill_dir")"
  mkdir -p "$OP_SKILLS/$name"
  cp -R "$skill_dir". "$OP_SKILLS/$name"/
  if [[ -d "$REPO_DIR/scripts" ]]; then
    rm -rf "$OP_SKILLS/$name/scripts"
    cp -R "$REPO_DIR/scripts" "$OP_SKILLS/$name/scripts"
  fi
done

# 注册:同步 opencode.jsonc 的 skills.paths 指向物化后的 .opencode/skills,
# 避免与源 skills/ 重复注册
JSONC="$REPO_DIR/opencode.jsonc"
if grep -q '"paths"[[:space:]]*:[[:space:]]*\["skills"\]' "$JSONC"; then
  sed -i.bak -E 's#("paths"[[:space:]]*:[[:space:]]*\[)["'\''"]skills["'\''"](\])#\1".opencode/skills"\2#' "$JSONC"
  rm -f "$JSONC.bak"
  echo "  已更新 $JSONC: skills.paths -> .opencode/skills"
fi

#--------------------------------------------------------------
echo ""
echo "==> 安装完成"
echo "    应用目录 : $APP_FOLDER"
echo "    config   : $APP_CONFIG"
echo "    bin      : $BIN_DIR"
echo "    组件     : $APP_FOLDER/{config_loader.py,logging_helper.py}"
echo "    schema   : $APP_FOLDER/schema/receipt.schema.yaml"
echo "    opencode : $OP_AGENTS, $OP_SKILLS"
echo ""
echo "下一步建议:"
echo "  1) 把 $BIN_DIR 加入 PATH(如未自动加入)"
echo "  2) 重启 opencode,使新注册的 agents/skills 生效"