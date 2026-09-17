# billing-tax

个人账单和报税系统：读取账单 → AI 判断/分类 → 生成报税文件。

## 架构

账单原始文件（CSV 导出、PDF、文本抄录）先被规范化为结构化记录，再由 AI 判断每个条目的税务分类，最终生成可供计税/申报的导出文档。

```
原始账单 (CSV / PDF / 文本)
   │  scripts/ingest_bill.py  · bill-ingestion skill · bill-reader agent
   ▼
bill/v1 规范化账单 (out/bills/*.json)
   │  scripts/classify.py     · tax-classification skill · tax-analyzer agent
   ▼
税务分类结果 (out/classified.json)   ← 低置信度/异常项需人工复核
   │  scripts/generate_tax_docs.py · tax-doc-generation skill · tax-doc-preparer agent
   ▼
报税导出文件 (out/tax_export.csv)
```

## 目录结构

| 路径 | 作用 |
| --- | --- |
| `scripts/` | 确定性的数据管线（规范化、规则分类、导出），纯标准库 Python |
| `scripts/schemas/` | `bill/v1` 数据形状 + 税务分类规则 `tax_rules.json` |
| `agents/` | AI agent 定义（bill-reader / tax-analyzer / tax-doc-preparer） |
| `skills/` | 三个阶段的开源技能（bill-ingestion / tax-classification / tax-doc-generation） |
| `opencode.jsonc` | 统一的 opencode 配置模版（根目录） |
| `out/` | 生成产物（已 gitignore） |

## 使用

```bash
# 0. 安装到 app-folder(读取 config.yaml.template,生成/合并 config.yaml,
#    复制脚本到 bin、组件到 app-folder,并把 agents/skills 注册到 .opencode/)
./install.sh

# 1. 摄取账单（原始 CSV / 文本）
python3 scripts/ingest_bill.py bills/example.csv --vendor "ACME"

# 2. 规则基线分类
python3 scripts/classify.py

# 3. 生成报税导出
python3 scripts/generate_tax_docs.py
```

完整流程建议在 opencode 中驱动：先跑 `bill-ingestion` skill 摄取，用
`tax-classification` skill + `tax-analyzer` agent 做 AI 判断（低置信度项
人工复核），最后用 `tax-doc-generation` skill 产出并核对导出。

## opencode 配置

- 配置模版：根目录 `opencode.jsonc`；`skills.paths` 指向 `.opencode/skills`，
  agent 会自动获得管线文档上下文。
- **agents/skills 加载**：opencode 自动加载 `.opencode/agents` 与
  `.opencode/skills`。运行 `./install.sh` 会将 `agents/*.md` 与
  `skills/*/SKILL.md` 物化到 `.opencode/`（该目录已 gitignore）。

- 修改 config 后需重启 opencode 生效。

## 目录约定

- 账单原始文件放 `bills/`（可选，如涉及隐私可 gitignore）。
- 生成产物统一写入 `out/`，不回提交。
- `scripts/` 纯标准库、可复现；AI 判断用于规则之外的歧义与复核。

## 路线图

- [ ] PDF/图片直接解析（接入开源 OCR/PDF 解析）
- [ ] 按不同司法辖区/申报表单生成对应输出
- [ ] 人工复核工作流（低置信度项与异常项的确认界面）