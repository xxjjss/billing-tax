---
name: parse-email-learn
description: Process unanswered email classification questions from questions.md to learn from user responses. Use when you have email classification questions awaiting user answers that need to be processed to improve the classification system.
---

# parse-email-learn

处理 output 路径下的 unanswered email classification questions，学习并分类已回答的邮件。

## 使用方式

- **parse-email-learn <output-path>**

`<output-path>` 用于存放 `questions.md`、`experience.md`、
`billing-tax.csv` 与 `income.csv`。

**日志**：每个主要步骤用 `write-log` 记录（logger 名 `parse-email`）：
`python3 scripts/write-log.py parse-email <message>`。

---

## Step 1

读取 `<output-path>/questions.md`。

## Step 2

对每一个已经回答的 question（其 `[Response]:` 后跟有内容）：

1. **若用户判断该邮件是账单 / receipt** → 执行工作模式的 Step 3-4
   （解码、分析、写 `billing-tax.csv`）；
2. **若用户判断该邮件是收入打款通知** → 执行工作模式的 Step 5-6
   （解码、分析、写 `income.csv`）；
3. **总结经验**：从用户回答中提炼"这类邮件如何识别、上次误判原因是什么、
   下次遇到应看哪些字段"，追加到 `<output-path>/experience.md`：

   ```markdown
   ## {日期} - Question {序号}
   - email: {路径}
   - 结论: {用户判断}
   - 经验: {从本次学到的识别/提取要点}
   ```

4. **从 questions.md 中删除**这条已学习过的 question 及其 `[Response]`；
5. 写日志：`已处理并学习 Question {序号}`。

## Step 3

若没有任何已回答的问题 → 写日志
`questions.md 无待处理回复`，结束。

---

## 约定

- 写日志统一：`python3 scripts/write-log.py parse-email <message>`
  （若把安装后的 `write-log` 加进了 PATH，可直接 `write-log parse-email <message>`）。
- 所有问题与经验只写进 `<output-path>` 下的三个文件，不改动源 email JSON。
- `billing-tax.csv` 与 `income.csv` 使用 UTF-8；追加一律通过
  `scripts/append-csv.py`（内部有 flock 进程锁 + CSV 转义 + 表头自动创建 +
  相同 `source` 去重），多条流水并行解析也不会丢行或覆盖，且禁止重复表头。