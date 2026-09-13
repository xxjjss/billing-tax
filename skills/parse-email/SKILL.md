---
name: parse-email
description: Parse a saved email JSON (输出自 read-gmail/read-yahoo) to判断邮件类型：账单/receipt 提取字段到 billing-tax.csv、收入打款通知提取字段到 income.csv (mode A 工作模式)，或处理输出路径下 questions.md 中的用户回复 (mode B 学习模式)。Use when given an email json to classify, an email 解析 task, or a request to 学习经验/处理问答。
---

# parse-email

处理已保存的 email JSON，判断它的类型：
- **账单 / receipt** → 解码附件、分析内容并提取字段写入 `billing-tax.csv`；
- **收入打款通知** → 用与 receipt 相同的 schema 提取字段写入 `income.csv`；
- 无法判断 → 沉淀问题等用户回答，并从回答中总结经验（`experience.md`）。

## 调用形式

- **Mode A（工作模式）**：`parse-email <input-email.json> <output-path>`
- **Mode B（学习模式）**：`parse-email --learn <output-path>`

`<output-path>` 用于存放 `billing-tax.csv`、`income.csv`、`questions.md`、
`experience.md` 与解码后的附件目录 `attachments/`。

**日志**：每个主要步骤用 `write-log` 记录（logger 名 `parse-email`）：
`python3 scripts/write-log.py parse-email <message>`。

---

## Mode A - 工作模式

### Step 0. 检查是否已处理

1. 将 `<input-email.json>` 转换为规范化全路径。
2. 如果 `<output-path>/billing-tax.csv` 或 `<output-path>/income.csv` 存在，读取
   CSV 的 `source` 列，精确匹配该 JSON 文件的规范化全路径。
3. 如果任一 CSV 已有匹配记录：
   - 写日志：`文件已处理，跳过: <input-email.json 全路径>`；
   - 提醒用户：`<input-email.json>` 已经处理过；如需重新处理，请先从对应 CSV
     删除该文件的记录行，然后再次执行；
   - 立即结束，不执行后续步骤。

### Step 1. 开始处理

1. 确认 `<input-email.json>` 存在，且是合法 email JSON（有 `date`、`sender`、
   `subject`、`body`、`attachments` 字段）。
2. **阅读 `<output-path>/experience.md`（若存在）**，结合既有经验辅助
   接下来的类型判断与字段提取。
3. 写日志：`开始处理 <input-email.json 全路径>`

### Step 2. 判断邮件类型（账单 / 收入打款 / 无法判断）

**账单 / receipt 依据**：

- 主题/正文出现商家、金额、订单号、发票、行礼单/行程单、水电气等关键词；
- 附件中有 `receipt.pdf` / 行程单 / 发票图片等；
- 正文结构像订单确认、付款收据、utility 账单。

**收入打款通知依据**：

- 主题/正文出现"已向你发放款项 / payout / income / 您的款项"等关键词，
  且收款方是邮件收件人（本系统用户）；
- 正文结构像平台（如 airbnb、银行、paypal 等）给用户打款 / 到账通知；
- 通常含收款编号、到账日期，金额为正向收入（也可能含退款等扣减项）。

**应跳过（不记入任何 CSV）**：按 Step 1 读取的 `experience.md` 中"跳过"规则判断，
命中则写日志 `跳过非交易邮件: <input-email.json>` 后立即结束。

**若无法判断**：

1. 仍无法判断 → 在 `<output-path>/questions.md` 追加一个问题
   （文件不存在则创建），格式如下，每条后留一个以 `[Response]:` 开头的空行
   供用户回答：

   ```markdown
   ## Question {序号}
   - email: {input-email.json 全路径}
   - reason: {简要说明无法判断的理由}
   [Response]:
   ```

2. 写日志：`无法判断，已记录问题: <input-email.json>`，然后结束。

**无法归类为账单，判断为收入打款通知** → 跳到 `Step 5. 收入打款通知`。

### Step 3. 判断为账单时 - 解码并分析

1. 写日志：`文件判断为账单类型: <input-email.json>`
2. 如有附件，则解码附件到 `<output-path>/attachments`：

   ```bash
   python3 scripts/decode-attachment.py <input-email.json> -o <output-path>/attachments
   ```

3. 阅读邮件正文与主题；
4. 用 Read 工具阅读解码出的每个附件（PDF 或图片直接读取）；
5. 阅读 `$APP_FOLDER/schema/receipt.schema.yaml`，理解各字段定义与约束。

### Step 4. 提取字段并写入 billing-tax.csv

1. 一条邮件可能对应多笔记录（多张行程单、多张发票），每笔一行；
2. 表头固定为：

   ```csv
   charge_type,charge_subtype,amount,merchant,order_date,settle_date,other_cost,address,source,attachments,note
   ```

3. **必须用 `append-csv` 进程安全地追加每一行**（文件不存在会自动先写表头）：

   ```bash
   python3 scripts/append-csv.py <output-path>/billing-tax.csv \
     <charge_type> <charge_subtype> <amount> <merchant> <order_date> \
     <settle_date> <other_cost> <address> <source> <attachments> <note>
   ```

   字段值按表头顺序用空格分隔；含空格的值请放在引号中。脚本会自动做 CSV 转义，
   并对已存在的相同 `source` 跳过（返回 2 并打印 `already exists, skipped`）。

4. **严禁**对 `<output-path>/billing-tax.csv` 使用 write / edit 工具、`cat >
   file` 或整文件重写——那会覆盖其他进程已写入的行。追加只准走上面的
   `append-csv` 脚本。

5. 字段规则（对齐 `$APP_FOLDER/schema/receipt.schema.yaml`）：
   - `charge_type` / `charge_subtype` 取 schema 枚举值，无法归类填 `其他`；
   - `amount` 为数字；**退货/退款按账单记账，金额记为负值**
     （如网购退货、退款明细），并在 `note` 中注明是退款及原因、关联订单号；
     非美元或点数等写在 `other_cost`；
   - `source` 填 `<input-email.json>` 全路径；
   - `attachments` 填解码出的附件路径，多个用 `;` 分隔；
   - `settle_date` 按 schema 规则（网购=送达日、机票=首飞日、酒店=check-in、
     utility=due date）推断，推断不出则留空；
   - 缺失字段留空。
6. 写日志：`写billing-tax.csv成功: {charge_type}/{charge_subtype}:{amount} {merchant}`

### Step 5. 判断为收入打款通知时 - 解码并写入 income.csv

1. 写日志：`文件判断为收入打款通知: <input-email.json>`
2. 若邮件含附件，先解码附件到 `<output-path>/attachments`：

   ```bash
   python3 scripts/decode-attachment.py <input-email.json> -o <output-path>/attachments
   ```

3. 阅读邮件正文与主题；
4. 用 Read 工具阅读解码出的每个附件（PDF 或图片直接读取）；
5. 阅读 `$APP_FOLDER/schema/receipt.schema.yaml`，理解各字段定义与约束。
   字段使用与 receipt 相同的 schema 与列结构。

### Step 6. 提取字段并写入 income.csv

1. 一条邮件可能对应多笔收入（多笔订单/多笔到账），每笔一行；
2. 表头与 `billing-tax.csv` 一致：

   ```csv
   charge_type,charge_subtype,amount,merchant,order_date,settle_date,other_cost,address,source,attachments,note
   ```

3. **必须用 `append-csv` 进程安全地追加每一行**（文件不存在会自动先写表头）：

   ```bash
   python3 scripts/append-csv.py <output-path>/income.csv \
     <charge_type> <charge_subtype> <amount> <merchant> <order_date> \
     <settle_date> <other_cost> <address> <source> <attachments> <note>
   ```

   规则同 Step 4：字段按表头顺序、含空格加引号、脚本自动转义并跳过相同
   `source`（返回 2）。

4. **严禁**对 `<output-path>/income.csv` 使用 write / edit 工具、
   `cat > file` 或整文件重写；追加只准走 `append-csv` 脚本。

5. 字段规则（对齐 `$APP_FOLDER/schema/receipt.schema.yaml`，语义按收入理解）：
   - 收入通常不属于 schema 的房产/购物/旅行枚举，`charge_type` / `charge_subtype`
     填 `其他`；若收入本身可归入某枚举（如平台返现、退款之外的补贴），按枚举填；
   - **房产短租收入（如 airbnb 房东到账）归入 `房产` / `出租`**；
   - `amount` 为收入净额（正数），非美元或点数等写在 `other_cost`；
   - `merchant` 填收入来源平台/机构（如 airbnb、paypal）；
   - `source` 填 `<input-email.json>` 全路径；
   - `attachments` 填解码出的附件路径，多个用 `;` 分隔；
   - `order_date` 填打款/到账通知日期；
   - `settle_date` 据邮件给出的预计到账日期填，无则留空；
   - `note` 记录明细：收入构成（每笔正项）、订单号、入住/服务日期等；
   - **退款/退货/手续费等扣减项不在收入中记录**，按账单口径写入
     `billing-tax.csv`（`amount` 为该扣减的负值），当收入净额已被扣减时，
     收入侧记扣减后的净额，扣减明细放入备注；
   - 缺失字段留空。
6. 写日志：`写 income.csv 成功: {charge_type}/{charge_subtype}:{amount} {merchant}`

---

## Mode B - 学习模式

### Step 1

读取 `<output-path>/questions.md`（不存在则写日志
`questions.md 不存在` 并结束）。

### Step 2

对每一个已经回答的 question（其 `[Response]:` 后跟有内容）：

1. **若用户判断该邮件是账单 / receipt** → 执行 Mode A 的 Step 3-4
   （解码、分析、写 `billing-tax.csv`）；
2. **若用户判断该邮件是收入打款通知** → 执行 Mode A 的 Step 5-6
   （解码、分析、写 `income.csv`）；
3. **总结经验**：从用户回答中提炼“这类邮件如何识别、上次误判原因是什么、
   下次遇到应看哪些字段”，追加到 `<output-path>/experience.md`：

   ```markdown
   ## {日期} - Question {序号}
   - email: {路径}
   - 结论: {用户判断}
   - 经验: {从本次学到的识别/提取要点}
   ```

4. **从 questions.md 中删除**这条已处理的 question 及其 `[Response]`；
5. 写日志：`已处理并学习 Question {序号}`。

### Step 3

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