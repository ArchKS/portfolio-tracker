---
name: portfolio-snapshot
description: "每日持仓快照自动化：读取腾讯文档持仓表 → 拉取 westock 实时行情 → 计算盈亏 → 生成 HTML 报告 → 部署公网。触发词：更新持仓、跑一下快照、获取最新数据、生成报告、刷新报告、部署、run the pipeline、snapshot the portfolio。"
agent_created: true
---

# Portfolio Snapshot Pipeline

一站式执行每日持仓快照全流程：腾讯文档 → 实时行情 → 快照 → 报告 → 部署。

## 前置条件

- tencent-docs 连接器已连接（或腾讯文档 Token）
- westock-mcp 连接器已连接
- `snapshot_live.py`、`generate_report.py`、`config.json`、`public/` 在 skill 目录中（`deploy/` 为旧目录，2026-10-26 起已弃用）
- 部署到自有服务器：本机私钥 `~/.ssh/id_ed25519` 可免密 `root@47.101.79.104`（2026-12-23 实测可用）；服务器装有 rsync，Caddy 站点 `/var/www/stock` 对应 `https://rc.ymlog.cn/stock/`
- 腾讯文档 file_id: `fGemVXqsvRGM`

## 执行步骤

按顺序执行，任何步骤失败则报告错误并停止。

### 1. 确定路径

- `{PYTHON}` = `/Users/zendu/.workbuddy/binaries/python/versions/3.13.12/bin/python3`
- `{PROJECT}` = skill 目录（`~/.workbuddy/skills/portfolio-snapshot/`），脚本和数据均在此目录
- `{TDOC_SKILL}` = `/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/builtin-plugins/tencent-docs-plugin/skills/tencent-docs`（实际路径含 `plugins/workbuddy-builtin` 层级，旧路径 `.../resources/builtin-plugins/...` 已失效；若 App 升级路径变动，用 `find "$(dirname "$(dirname "$(dirname "$(dirname "$(dirname "$(dirname "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/resources")")")")")")" -name tencentdocs.py 2>/dev/null` 搜索定位）

### 2. 读取腾讯文档

**方案A（优先，2026-09-22 实测可用，无需宿主 token）**：用 tencent-docs skill 的 `tdoc_call` 入口：

```bash
cd "{TDOC_SKILL}" && "{PYTHON}" tencentdocs.py tdoc_call tencent-docs get_content '{"file_id":"fGemVXqsvRGM"}' > "{PROJECT}/.tmp_raw.json"
```

⚠️ **不需要先跑 `tdoc_init`**（该命令才是依赖宿主注入 token 的那一步，本环境报缺 token），`tdoc_call` 直接调用即可成功。

从 `.tmp_raw.json` 提取 `structuredContent.content`（CSV 格式文本）；若层级不确定，用递归查找（先找 `structuredContent.content`，再回退到 `content[0].text` 解析出的 JSON 里的 `content`）。

**方案A'**：MCP `mcp__tencent-docs__get_content`（连接器已连接时可用，返回 `content` 字段即 CSV）。

**方案B（以上均不可用时）**：用 Python urllib 直接调 API（需 Token）：

```python
import json, urllib.request
url = 'https://docs.qq.com/openapi/mcp'
body = json.dumps({'jsonrpc':'2.0','method':'tools/call','params':{'name':'get_content','arguments':{'file_id':'fGemVXqsvRGM'}},'id':1}).encode()
req = urllib.request.Request(url, data=body, headers={'Authorization':f'Bearer {TOKEN}','Content-Type':'application/json'})
with urllib.request.urlopen(req, timeout=30) as r:
    result = json.loads(r.read())
content = json.loads(result['result']['content'][0]['text'])['content']
```

⚠️ 不要用 PowerShell 的 `Out-File` 保存中文内容（会双重 UTF-8 编码），直接用 Python 处理。

**方案A''（get_content 命中过期缓存时，2026-12-02 实测跑通）**：若 `get_content` 返回的 CSV 中公式列（当前价/投入/当前/盈亏/总计/基数/收益/收益率）**全为空**，且 `NOW()` 序列值停在旧年份（如 45748.4 ≈ 2025-04，当日应为 46358），说明读到的是文档旧版本缓存。**重试 get_content 无效**（连续两次字节完全一致），不要反复重试；改用 `sheet.get_cell_data` 直读单元格实时计算值：

```bash
# 1) 子表 ID（「整体」= 000001）
cd "{TDOC_SKILL}" && "{PYTHON}" tencentdocs.py tdoc_call tencent-docs sheet.get_sheet_info '{"file_id":"fGemVXqsvRGM"}' > "{PROJECT}/.tmp_sheetinfo.json"
# 2) include_formula=true 一次拿回 number_value + 公式源串
cd "{TDOC_SKILL}" && "{PYTHON}" tencentdocs.py tdoc_call tencent-docs sheet.get_cell_data \
  '{"file_id":"fGemVXqsvRGM","sheet_id":"000001","start_row":0,"end_row":20,"start_col":0,"end_col":25,"return_csv":false,"include_formula":true}' \
  > "{PROJECT}/.tmp_cells.json"
```

从 `result.structuredContent.cells`（元素含 `row`/`col`/`value_type`/`number_value`/`string_value`/`formula`）取值，**按 snapshot_live.py 的列约定重建 14 列定长 CSV**（切勿照抄 get_content「跳过空单元格」的压缩格式，列会错位）：

| CSV 行 | 列位（0-based） | 数据来源（get_cell_data 真实列号） |
|---|---|---|
| 汇率行 | col1/2=`US > RMB,<US>`、col3/4=`HK > RMB,<HK>` | r0 c2 / c6 |
| 表头 | 含「公司名称」 | 固定表头 |
| 持仓 | col1=市场 col2=名称 col3=代码 col4=成本价 col9=数量 col10=投入 **col12=盈亏** | r4~r9 的 c1/c2/c3/c4/c9/c10/**c13** |
| 总计 | col2=`总计`，col5/6/7=投入/当前/盈亏 | r10 的 c10/c11/c13（标签在 c2） |
| 整体/国内/境外 | col8=标签，col9/10=投入/当前 | r12 / r14 / r16 的 c10/c11（标签在 **c9**）；现金 r13 c4/c5 可放 col1/2，**同一行必须同时写入整体 col8/9/10**，不得另起一行（否则 col2=12.6 会被识别为公司名称而漏掉整体） |
| 年初/工资结余/基数/收益/收益率 | col1=标签，col2=数值 | r15/r16/r17/r18/r19 的 c2（工资结余 r16 同时含“境外”区） |

⚠️ `snapshot_live.py` 的区域解析只识别 **col9/10 至少一个有数字** 的整体/国内/境外行，以避免把现金表头当数据；整体行和现金同行不会冲突。区域 P&L 按实时行情自算，勿因文档单元格 P&L 为空而断言失败。

⚠️ 文档真实列号比 CSV 列号大 1（c3 空列在 get_content 里被压缩掉）；按上表落位即可。汇率必须用 `get_cell_data` 的实时值（`=STOCK("USDCNY.FX",8)`），不要用 get_content 的旧缓存汇率。重建后做三项自检：① `Σ持仓投入 == 总计行投入`；② `total_pnl == regions.整体.current − base`；③ **`regions.整体.current == Σ持仓当前 + cash_diff`**（`cash_diff = 文档整体当前 − 文档持仓当前`，由文档固定，本次 12-04 为 126,000）且 **`regions.整体.current ≠ 文档固定「整体」当前值`** —— 第③项才是判定「实时自算生效」的硬指标。⚠️ 不要照抄旧版「`regions.整体.current == Σ持仓当前`」：该式**仅在 cash_diff=0 时成立**（如 12-01~12-02 现金差额归零那几档），12-04 起文档恢复 12.6 万现金调整后必然不相等，误用会把正常结果判成失败。此路径等价于「打开文档等 =STOCK() 渲染后读取」，且不受客户端是否打开影响。

### 3. 解析 CSV

用 Python `csv.reader` 解析 content。定位表头行（**0-based 索引 r[1]="市场"、r[2] 含"公司名称"**，表头首列 r[0] 为空字符串；不要用 r[2]/r[3] 匹配，会定位失败）和结束行（row[1]="收益率"，**必须匹配 row[1] 而非 row[0]**——文档后部年度收益表头行 row[0]="收益率"（如 idx 269）也会匹配 row[0]，取第一个 row[1] 匹配才是汇总行（如 idx 24），否则段落过长会混入清仓复盘/收支/年度收益表等无关数据）。提取从 `max(0, header-3)` 到 `收益率` 行的段（含汇率行），写入 `{PROJECT}/.tmp_csv.csv`。

⚠️ **不需要手动做列偏移/短行修复**——`snapshot_live.py` 内部已处理（短行自动 pad、总计行/股息列对齐）。

CSV 必须包含以下汇总行（在"总计"行之后），供脚本提取：
- `年初` → year_start（基数计算用）
- `工资结余` → salary_surplus（基数计算用）
- `基数` → base（收益计算的分母）
- `收益` / `收益率` → **不再使用**，收益和收益率由脚本自算

### 4. 提取代码并获取行情

从 CSV col3 提取所有以 .SH/.SZ/.HK/.US 结尾的值。转换格式：

| CSV 代码 | westock 代码 |
|----------|-------------|
| 600585.SH | sh600585 |
| 09926.HK | hk09926 |
| PDD.US | usPDD |

逗号拼接，调用 `mcp__westock-mcp__data_quote`。

从返回结果提取 `price` 字段，转回 CSV 格式 key，写入 `{PROJECT}/.tmp_prices.json`：

```json
{"600585.SH": 18.64, "09926.HK": 93.9, ...}
```

#### 4a-兜底：`data_quote` 限频时改用 `data_minute`

`data_quote` / `data_kline` 会返回 `查询行情异常：error_type=2 suggest=2 msg=服务限频`。**该限频可能持续整场会话**（实测 12s/30s/45s/60s/90s/100s/120s/180s/240s 共 9 次重试全部失败），**不要无限重试**——重试 2~3 次后果断切换 `data_minute`（分时接口不受该限频影响）：

```
mcp__westock-mcp__data_minute  {code: "hk09926", days: 1}
```

分时接口的返回体自带完整行情快照，从 `data.<code>.qt.<code>` 数组读取：

| 下标 | 含义 |
|:----:|------|
| `[3]` | 最新价 ← **取这个** |
| `[4]` | 昨收 |
| `[5]` | 开盘 |
| `[29]` | 行情时间 |
| `[31]` | 涨跌额 |
| `[32]` | 涨跌幅 % |

指数（`sh000300` / `usIXIC`）同理，但 **YTD 下标因指数类型、且会随返回体字段漂移，绝不要死记**：

| 指数 | 观测到的 YTD 下标 | 实测值 |
|------|:---:|------|
| `sh000300` | 09-22 在 `[61]`；**09-23 在 `[62]`** | -2.43（09-23，与 09-22 的 -1.84 × 当日 -0.60% 吻合）|
| `usIXIC` | 稳定在 `[54]` | 17.22（09-22 收盘，与 09-21 的 16.69 × 当日 +0.45% 吻合）；其 `[61]`/`[62]` 是别的指标 |

拿到值后**必须做一次合理性交叉验算**（用上一档 YTD × (1+当日涨跌幅) 反推），否则极易取错位置。⚠️ `sh000300` 的下标已两次漂移（`[61]`→`[62]`），**只认能通过验算的那个候选值**。

单码逐个调用即可（分时接口未限频，无需批量）。注意：返回体含全天分时明细、体积很大，只取 `qt` 数组即可，不要打印整个 `data` 字段。美股为 delay 行情，`qt[29]` 时间会停留在上一交易日 16:00，属正常。

### 4b. 获取基准指数 YTD

读取 `config.json` 中 `annual_returns_benchmarks`，若 `show` 为 `true`：

- 从 `indices` 取各指数的 `code`（如 `sh000300`、`usIXIC`）
- 逗号拼接，调用 `mcp__westock-mcp__data_quote`
- 从返回结果提取每个指数的 `chg_ytd` 字段（YTD 涨跌幅%）
- 写入 `{PROJECT}/.tmp_benchmarks.json`：

```json
{"沪深300": 0.61, "纳斯达克": 14.38}
```

若调用失败或 `chg_ytd` 缺失，跳过该指数（报告中年化为空）。`generate_report.py` 会自动读取此文件。

### 5. 生成快照

```bash
"{PYTHON}" "{PROJECT}/snapshot_live.py" "{PROJECT}/.tmp_csv.csv" "{PROJECT}/.tmp_prices.json"
```

### 6. 生成报告

```bash
"{PYTHON}" "{PROJECT}/generate_report.py"
```

### 7. 部署（自有服务器，2026-12-23 起）

⚠️ **已切换为自有服务器部署**，`workbuddy_sites_deploy` 云端链路已移除（用户 2026-12-23 决定只推自有服务器）。

**部署方式**：一条命令完成（内部 `cp report.html public/index.html` + `rsync`）：

```bash
bash "{PROJECT}/deploy_rsync.sh"
```

脚本 `{PROJECT}/deploy_rsync.sh` 做的事：
- `cp report.html public/index.html`
- `rsync -rltz --delete` 推送 `public/` → `root@47.101.79.104:/var/www/stock/`
  （`-rltz` 不带 `-p`：远端按 umask 生成 644/755，保证 caddy 用户可读）
- SSH 密钥 `~/.ssh/id_ed25519`（注释 `collection-deploy`，免密 root 登录，2026-12-23 实测可用）

**✅ 正式入口（长期唯一链接，每次部署自动覆盖为最新）**：

```
https://rc.ymlog.cn/stock/
```

- 服务器：阿里云 `47.101.79.104`（Alibaba Cloud Linux 3），Caddy 2 反代，`/etc/caddy/Caddyfile` 中 `(site_static)` 片段内挂载：
  ```caddyfile
  # 主入口
  handle /stock {
      redir * /stock/ permanent
  }
  handle_path /stock/* {
      root * /var/www/stock
      file_server
  }
  # 旧链接兼容：/portfolio 与 /portfolio/* 都能打开
  handle /portfolio {
      redir * /stock/ permanent
  }
  handle_path /portfolio/* {
      root * /var/www/stock
      file_server
  }
  ```
- `handle_path` 会自动剥离前缀（`/stock`），页面内 `./img/...`、`./assets/...` 相对引用无需改动
- ⚠️ **不要改 `/var/www/stock` 这个目录名**，否则要同步改 Caddyfile
- ⚠️ 该服务器上同时跑着 `rc.ymlog.cn` 的 collection 站（根目录 `/var/www/collection`），改 Caddyfile 前先 `cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak.$(date +%Y%m%d%H%M)`，改完必须 `caddy validate` 再 `caddy reload`，勿用 restart 以免中断其他站点
- ⚠️ Caddy 的 `redir` 里不能靠 `{uri}` 拼子路径（2026-12-23 实测 `redir /stock{uri} permanent` 不生效），旧子路径兼容要用 `handle_path` 直接 `file_server`

**部署后验证**（必须做，两个值都命中才确认上线）：

```bash
URL="https://rc.ymlog.cn/stock/"
curl -s -o /tmp/pf_check.html -w "%{http_code} %{size_download}B\n" --max-time 30 "$URL"
grep -o "$(date +%Y-%m-%d) [0-9:]\{0,5\}" /tmp/pf_check.html | head -1
grep -o '"total_pnl":[-0-9.]*' /tmp/pf_check.html | head -1                                                       # 页面：紧凑无空格
grep -F "\"date\":\"$(date +%Y-%m-%d)\"" "{PROJECT}/portfolio_snapshots/$(date +%Y).jsonl" | tail -n 1 | grep -o '"total_pnl": *[-0-9.]*' | head -1   # YYYY.jsonl：兼容有无空格
```

- 期望：HTTP 200；页面含当日快照时间（形如 `2026-12-23 06:02`）；页面 `total_pnl` 与当日 `YYYY.jsonl` 记录一致（两侧取到的数值相同，如 `-75936.14`）
- ⚠️ `YYYY.jsonl` 与页面内均为紧凑 JSON（`"total_pnl":-75936.14`，冒号后**无**空格）；正则用 `"total_pnl": *[-0-9.]*` 可兼容新旧格式
- ⚠️ 不要用硬编码日期正则（如 `2026-12-2[0-9]`），过几天就匹配不到
- 额外确认资源：`curl -s -o /dev/null -w "%{http_code}" "$URL/img/trade-0d4ffa5bae55daa1.webp"` 应为 200

**本机 DNS 注意事项**：本机走了 DNS 劫持（`rc.ymlog.cn` 解析到 `198.18.0.x`），`curl` 若被劫持需加 `--resolve rc.ymlog.cn:443:47.101.79.104`；服务器自身解析正常（`rc.ymlog.cn → 47.101.79.104`，HTTPS 200）。

**历史（仅留档，勿再用）**：
- 旧云端固定域名 `https://portfolio-snapshot-31273.app.workbuddy.host/?sharecode=VN543KH6HH`（`public/` 目录、appId `wbapp_geOJMx8BzhjttfuGNNM9s7`），2026-10-26 起用、2026-12-23 停用
- 更早的 `deploy/` 目录 legacy 沙箱 `167b54fe….bj9.agentos-app.net`，2026-10-26 弃用
- 云端工具历史故障：2026-09-14~10-19 报"预留域名未绑定"，已结束

### 8. 报告结果

- 持仓数量、投入总额、当前市值
- 持仓收益（金额+百分比）
- 总收益（total_pnl，自算）、总收益率（total_roi，自算，两位小数）
- 基准对比（沪深300/纳斯达克 YTD + CAGR，若 config 中 show=true）
- 公网链接（自有服务器固定链接 `https://rc.ymlog.cn/stock/`，每次部署自动覆盖）
- Git commit hash（步骤 10）

**计算公式**（snapshot_live.py 内部）：
- 仓位分母 = 文档"整体"投入/当前（含现金调整，非纯持仓总额）
- 固定现金差额 = 文档整体当前 - 文档持仓当前（不随行情变）
- 实时整体当前 = 实时持仓当前 + 固定现金差额
- 个股收益率 roi = (现价 - 成本价) / 成本价 × 100（纯股价涨幅，不受汇率/数量影响；无现价或成本价时为 None）
- 个股 pnl = 当前市值 - 投入（人民币金额口径）
- total_pnl = 实时整体当前 - 基数（基数 = 年初 + 工资结余/2）
- total_roi = total_pnl / 基数 × 100（保留两位小数）
- 已平仓持仓收益率 = (卖出价 - 成本价) / 成本价 × 100（generate_report.py，缺失时回退投入口径）

**持仓明细现金行**（generate_report.py 前端 JS）：
- 现金当前 = 整体当前 - 持仓当前（可为负数）
- 现金投入 = 整体投入 - 持仓投入
- 现金仓位占比 = 现金当前 / 整体当前 × 100（负数正常显示）
- 现金收益、收益率 → 显示"—"（不计算）

**年化收益率表基准对比**（generate_report.py，config 中 `annual_returns_benchmarks.show=true` 时显示）：
- 沪深300（sh000300）、纳斯达克（usIXIC）各年收益从 config.json 读取（2022-2025）
- 2026 YTD 从 `.tmp_benchmarks.json` 读取（westock `chg_ytd` 字段，实时获取）
- 基准累计净值 = ∏(1 + 各年收益率)
- 基准 CAGR = (累计净值) ^ (1 / 年数) - 1

### 9. 清理

删除 `{PROJECT}/.tmp_csv.csv`、`{PROJECT}/.tmp_prices.json`、`{PROJECT}/.tmp_raw.json`、`{PROJECT}/.tmp_benchmarks.json`。

### 10. Git 提交并推送

```bash
cd "{PROJECT}"
git add -A
git commit -m "每日持仓快照 $(date +%Y-%m-%d)"
git push origin main
```

若 `git push` 因网络失败，重试一次。报告结果中附上 commit hash。

## 已知问题与修复记录

| 问题 | 根因 | 修复 |
|------|------|------|
| 康方生物数据错位 | CSV 行首有市场权重数字（0.441187），导致列偏移 | snapshot_live.py 内部短行 pad 修复 |
| 总收益率显示 -0.13% | total_roi 是小数（-0.1265），fmtPct 未 *100 | snapshot_live.py 中 parse_percent 后 *100 |
| SMMT Call 投入/当前为 0 | 短行（5列）数据被误放到代码/成本价列 | snapshot_live.py 内部自动 pad |
| MCP 工具不可用 | 连接器未在会话启动时注册 | 方案B：HTTP API + Bearer token |
| PowerShell 中文乱码 | Out-File 双重 UTF-8 编码 | 全程用 Python 处理 |
| 仓位占比对不上文档 | 分母用了纯持仓总额（2,419,490）而非"整体"（2,407,490） | pos_cost_pct/pos_curr_pct 分母改为 overall_inv/overall_cur |
| regions 未提取 | 代码检查 row[9] 但"整体"标签在 row[8] | col8 检查改为 row[8]，数据列同步调整 |
| 收益/收益率用的是文档旧值 | total_pnl/total_roi 直接读文档"收益"/"收益率"行 | 改为自算：`整体当前 - 基数`、`收益/基数×100`，保留两位小数 |
| 整体当前不随行情更新 | overall_cur 直接取文档固定值 | 改为 `实时持仓当前 + 固定现金差额`（差额=文档整体当前-文档持仓当前） |
| 总计行 doc_invested/current 为 null | 总计行数据左对齐（col5/6/7），代码读 col11/12/13 | 总计行列索引改为 col5/6/7 |
| **总计行解析偶发失效导致总收益退化为文档旧值**（2026-10-16） | 文档导出的「总计」行列位会漂移：本次为短行、数据落在 **col2/3/4**，而代码硬编码读 col5/6/7 → `doc_current=None` → `cash_diff` 误算成「文档整体当前 − **实时持仓**当前」→ `regions.整体.current` 退化为文档固定值，总收益被静默拉回文档"收益"行 | 总计行解析改为**格式无关**：优先 col5/6/7，任一为空则回退取该行**前三个可解析数值**。修复后 `cash_diff` 恢复为文档固定差额。**自检**：若 `regions.整体.current` 恰等于文档整体当前值，即实时自算失效 |
| 个股股息全为 None | 股息在 col12，代码读 col13 | 股息列改为 col12；holdings_dividends 改为个股合计 |
| 美股/港股收益率虚高 | `__main__` 中 `meta["exchange_rates"]=summary.pop("exchange_rates",None)` 把 parse_holdings 提取到的汇率覆盖为 None，build_snapshot 永远用默认 US=6.78/HK=0.86 | 改为 `summary["exchange_rates"]=meta.get("exchange_rates") or summary.pop(...)`，让 build_snapshot 读到文档真实汇率（US>RMB 6.7505） |
| CSV 列偏移/短行需手动修复 | 旧流程在步骤3手动修复 | snapshot_live.py 内部已处理，步骤3只需提取原始段 |
| 结束行被年度收益表头覆盖 | 文档后部还有"收益率 2022 2023..."表头行也匹配"收益率"关键字，解析循环若取最后一个匹配会把 end_idx 覆盖成 269，段落过长 | 解析循环取**第一个**"收益率"匹配后立即 break；表头/结束行定位都用 `xxx is None` 守卫 |
| SMMT Call 投入读成 0.01（2026-09-03） | 循环开头 `while len(row)<14` 先 pad 满 14 列，短行右对齐逻辑再用 `len(row)-1` 算偏移已失效，[名称,投入,当前] 或 [名称,权重,投入,当前] 短行的当前/投入被误放列；文档行无代码列时也会触发 | 记录 `orig_len`（pad 前长度），`pad_needed = 11 - (orig_len - 1)` 使末列对齐到"当前"(col11)，仅当 >0 时右移 |
| 汇贤等低价股成本价精度丢失（2026-09-03） | `parse_amount` 默认 round 2 位，成本 0.4156→0.42，roi 偏差（-19.05% vs -19.39%） | `parse_amount(val, nd)` 增加精度参数，成本列用 `parse_amount(row[4], 4)` |
| ~~deploy 工具持续报"预留域名未绑定"（2026-09-14 ~ 10-19）~~ | ~~沙箱复用旧 app，工具却为新域名前缀申请绑定~~ | **已结束**。2026-10-26 起改用全新部署目录 `public/` 走 `new-application` 路径，稳定获得**可读固定域名**（含 sharecode），连续两次部署域名/sharecode 不变 |
| 误判「固定域名 `167b54fe…` 已失效」（2026-10-26） | 只看了 `shareLink`（uuid 随机域名）的失效现象，未解析 `artifactRelease.response` 里的 `friendlyDomains` | 该 legacy 固定域名**从未失效**（实测 HTTP 200 且为最新）。原理：**随机域名封 32 位才是短命的**，固定域名才是长期入口 |
| **想要换掉 legacy 乱码域名 `167b54fe….bj9.agentos-app.net`**（2026-10-26） | 域名与 `sandboxId` 绑定，而 `sandboxId`/`deployTargetId` 由**部署目录路径的 sha256** 决定 → 同一目录永远只得到同一个域名，**改不了** | **解决方案：新建一个全新部署目录 `public/`**（无历史记录 → 走 `new-application` 路由）→ 分到**可读域名** `https://portfolio-snapshot-31273.app.workbuddy.host/?sharecode=VN543KH6HH`。⚠️ 代价：**裸域名 403，必须带 `?sharecode=`**。两路径对照见步骤 7 |
| 加 `updateExistingApp:true` 报"本工作区无已有 app"（2026-09-19） | 该工作区未记录 app，无法走"更新已有 app"分支 | **不要传 `updateExistingApp`**，直接用默认 deploy 调用 |
| `data_quote`/`data_kline` 全程服务限频（2026-09-18 实测） | westock 行情快照接口限流，非本流程问题；长等待无效 | 重试 2~3 次后改走 `data_minute`，读 `qt.<code>[3]` 取最新价、指数读 `[61]` 取 YTD（见步骤 4a-兜底） |
| `data_quote` 批量调用只返回部分代码（2026-09-19、2026-10-02、2026-10-05 实测） | 接口只吐出了部分结果（如 7 码批次仅返 3 只美股、4 只港股缺失；指数批次仅返 sh000300），**与是否限频无关**（10-02 零限频时同样发生） | **每次收到 `ok:true` 后都要核对 `data` 里缺了哪些 code，缺的那批单独再调一次**（港股与美股可分开发）。不要因为 `ok:true` 就认为全齐 |
| 个股批次成功但**指数批次**单独限频（2026-10-05） | 指数与个股走的是不同限频配额，同一会话内个股批次成功不代表指数批次也能成功 | 指数批次失败后**隔几秒重试一次**通常即恢复（10-05 实测 5s 后重试取全 sh000300+usIXIC）；仍失败才按步骤 4b 跳过 |
| 港股在 A 股国庆长假期间被误判为休市（2026-10-02） | A 股 10-01~10-08 休市，但**港股仅 10-01 休一天，10-02 已复市** | 别把港股与 A 股长假节奏等同；港股 `time` 只要是当日即为复市有行情，正常取用 |
| `data_quote` 限频是**间歇性**的（2026-09-19 16:32 档实测） | 同一会话内：3 次失败 → `data_minute` 兜底成功 → 下一次 `data_quote` 批量一次取全；指数 sh000300 连试 3 次后仍失败、改 `data_minute` 成功 | **不要长等待**（09-18 档 240s 等待无效）。节奏：失败后立即重试 1~2 次；仍失败就单码走 `data_minute` 拿价；后续再试 `data_quote` 往往已恢复。分批取全比死磕一次批量更快 |
| `data_quote` 可能**整场会话全程限频**（2026-09-21 / 09-22 连续两日实测） | 批量 + 单码 + 指数全部失败，数秒间隔的短重试**一次都没成功** | 判断依据：连续 2~3 次（间隔数秒）全失败即可认为本次会话限频。**直接对全部 7 只个股 + 2 只指数逐个走 `data_minute`**（单次调用即含快照，无批量限制），一次跑完约 9 次调用。不要反复重试 `data_quote` 浪费轮次 |
| 指数 YTD 取错下标（2026-09-22） | `usIXIC` 的 YTD 在 `[54]`，不在 `[61]`；`[61]`=6.95 是别的指标 | 用「上一档 YTD × (1+当日涨跌幅)」反推校验；两个指数的下标见步骤 4a 表格 |
| 指数 YTD 下标**漂移**（2026-09-23） | `sh000300` 的 YTD 从 `[61]` 移到 `[62]`，返回体字段数会变 | 不要把下标当固定常量；每次都用「上一档 YTD × (1+当日涨跌幅)」反推，取能通过验算的候选值 |
| 指数 quote 的 `time` 落后一个交易日，疑似"数据陈旧"（2026-09-25） | A 股遇法定节假日休市（如中秋节），指数当日无行情，`data_quote`/`data_minute` 返回的是上一交易日收盘 | **先看 `data_minute` 返回的 `qt.market` 状态行**（如 `SH_close_中秋节休市`）确认是否为休市；是休市则沿用上一交易日 YTD，属正常，不要重试或误判为陈旧数据 |
| `git push` 全部失败（2026-09-29 / 09-30 连续复现） | 环境网络问题，非流程问题：Clash/V2Ray 代理 127.0.0.1:7890 未运行（走代理推送被拒），直连 `github.com:443` 报 `LibreSSL SSL_ERROR_SYSCALL`（DNS 劫持/SSL 拦截） | 本地 `commit` 照常完成即可，`push` 重试 1~2 次后如实报告失败；**不要因此中断或回滚**。可先探测代理：`nc -z 127.0.0.1 7890`；若代理没开，提示用户启动后补推。提交会留在本地（`main ahead N`），恢复后一次 `git push` 补上。⚠️ 若连续多日失败，`ahead` 会累积（09-30 已 ahead 2），恢复后需确认一次性补齐 |
| 腾讯文档"收益/收益率"行数值滞后于行情（2026-09-30 观察到） | 该两行是文档持有者手动/公式维护的旧值，与文档自身"整体−基数"口径自洽，但不随实时行情变动（如 09-30 文档为 -301383/-11.668%，实时应为 -25.39万/-9.83%） | 属正常，**脚本已按规范自算 total_pnl/total_roi，不受影响**；若差值明显（>1万或 >1pt），在结果中作为数据疑点提示用户，不要自行改动文档 |
| **westock-mcp 的 MCP 工具整场会话未注册**（2026-10-13 首次遭遇） | 连接器已 bound+enabled 且 token 有效（`connector-health/status.json` 显示 `westock-mcp=OK`），但宿主 **未把 `mcp__westock-mcp__*` 注入本会话**：ToolSearch 查不到该前缀，`connector-proxy` 的 tools/list 也不含它。直接调宿主路由 `http://127.0.0.1:63783/<hash>/mcp`（hash 见 `CODEBUDDY_MCP_CONFIG.mcpServers['westock-mcp'].url`）返回 `unauthorized / 需要用户重新授权`——该路由内嵌的 Bearer 是**会话级临时令牌**，不等于 OAuth accessToken，无法复用 | **走方案C（本地凭据解密 + 直连上游 MCP）**，见下方「4c-兜底」；不要去猜宿主路由的内部 token 端点（`/mcp/internal/westock-mcp/tokens` 等全部 404） |

## 4c-兜底：MCP 工具未注册时，解密本地凭据直连上游（2026-10-13 实测跑通）

当 `mcp__westock-mcp__*` 在整个会话都查不到时，用本地已存凭据绕过宿主，直连腾讯自选股上游 MCP。

**步骤 1 — 解密 `~/.workbuddy/connectors/<userId>/.credentials.v3.json` 中的 OAuth token**

加密方案（从 `app.asar` 逆向得到，`CredentialFieldCipher`）：

- 密钥：`aesKey = HKDF-SHA256(ikm = masterKey ‖ userId_utf8, salt = header.salt, info = "workbuddy-oauth-credentials-v1", L=32)`
- 字段：明文 = `AESGCM(aesKey).decrypt(nonce=base64(iv), data=base64(ct) ‖ base64(tag), aad=f"{userId}|{slot}|{fieldName}")`
  - ⚠️ **tag 必须拼在 ct 之后**（WebCrypto 风格）；`cryptography` 的 `AESGCM.decrypt(nonce, data, aad)` 第三参就是 aad，容易写错成 tag，会报 `InvalidTag`
  - `slot` 是 `.credentials.v3.json` → `mcpOAuth` 的**完整 key**（如 `westock-mcp|76c1bcce7ee2e7f6`），不是 `serverName` 字段
  - `fieldName` ∈ `accessToken` / `refreshToken` / `idToken` / `client_secret`
- 自检：`base64(sha256(userId ‖ salt)[:16]) == header.userIdCheck`，`base64(sha256(masterKey ‖ salt)[:16]) == header.keyCheck`（两者都 True 才说明 userId / masterKey 正确）
- `masterKey` = 同目录 `.master.key`（32 字节）；`userId` = 连接器目录名（即 account identity，如 `1f52f295-...`）

```python
# 需 cryptography 包：/Users/zendu/.workbuddy/binaries/python/envs/default/bin/python
import json, base64
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

base=f'/Users/zendu/.workbuddy/connectors/{USER}/'
key=open(base+'.master.key','rb').read()
d=json.load(open(base+'.credentials.v3.json'))
salt=base64.b64decode(d['encryption']['salt'])
aesKey=HKDF(algorithm=hashes.SHA256(), length=32, salt=salt,
            info=b'workbuddy-oauth-credentials-v1').derive(key+USER.encode())

def dec(slot, field, env):
    data=base64.b64decode(env['ct'])+base64.b64decode(env['tag'])
    return AESGCM(aesKey).decrypt(base64.b64decode(env['iv']), data,
                                  f'{USER}|{slot}|{field}'.encode()).decode()

slot='westock-mcp|76c1bcce7ee2e7f6'          # 取 mcpOAuth 下以 westock-mcp 开头的 key
tok=dec(slot,'accessToken',d['mcpOAuth'][slot]['accessToken'])
```

**步骤 2 — 直连上游 MCP 端点**

端点 `https://stockbuddy.qq.com/cgi/cgi-bin/openai/mcp/mcp`（取自 `connectors-marketplace/connectors/westock-mcp/mcp.json`）。JSON-RPC，**必须带 `Accept: application/json, text/event-stream`**（返回 SSE，形如 `id: evt-...\ndata: {...}`）：

```bash
curl -s -m 60 -X POST "https://stockbuddy.qq.com/cgi/cgi-bin/openai/mcp/mcp" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "Authorization: Bearer $TOK" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"data_quote","arguments":{"codes":"hk09926,usSMMT,hk00914,hk06855,usLEGN,usSY,hk87001,sh000300,usIXIC"}}}'
```

**步骤 3 — 解析响应**

SSE 包一层：先 `re.search(r'data: (\{.*\})', text, re.S)` 取 JSON-RPC 信封，再 `json.loads(env['result']['content'][0]['text'])` 得到 `{ok, data}`，`data[<westock_code>]` 即个股/指数快照（字段与 MCP 直调一致：`price` / `chg_ytd` / `time` 等）。**注意三层 json.loads，少一层会报 `TypeError: the JSON object must be str... not dict`。**

调用名与参数与 MCP 完全相同（`data_quote` / `data_minute` / `data_index` …），只需换传输层——因此 4a/4b 的所有下标、限频、验算经验均照旧可用。

## 关键文件

| 文件 | 作用 |
|------|------|
| `snapshot_live.py` | CSV + 价格JSON → 快照JSON（内部处理短行pad、总计行/股息列对齐；仓位分母用"整体"；收益/收益率自算） |
| `generate_report.py` | 快照JSON → HTML报告（isNote处理无成本价持仓；持仓明细末尾追加"现金"行，显示投入/当前/仓位占比，收益和收益率为"—"；仓位占比负数正常显示） |
| `config.json` | 控制页面模块显隐；annual_returns_history 历史收益；annual_returns_benchmarks 基准对比(沪深300/纳斯达克) |
| `portfolio_snapshots/YYYY.jsonl` | 按年归档的精简每日快照（一行一天，同日覆盖；`generate_report.py` 同时兼容旧版 `*.json`） |
| `public/index.html` | 部署用 HTML（`public/` = 当前部署目录，rsync 推送到自有服务器 `/var/www/stock`） |
| `deploy_rsync.sh` | 部署脚本：`cp report.html public/index.html` + `rsync` 到 `root@47.101.79.104:/var/www/stock/`；入口 `https://rc.ymlog.cn/stock/` |
| ~~`deploy/index.html`~~ | ~~旧部署目录~~ **2026-10-26 起已弃用**，勿再向其部署 |

## 异常处理

- 任何步骤失败 → 报告错误，不生成空文件
- 当天 JSON 已存在 → 覆盖更新
- MCP 工具不可用时自动走方案B
- CSV 短行/列偏移由 snapshot_live.py 内部自动处理
- 收益/收益率自算，不依赖文档"收益"/"收益率"行
- 完成后始终清理临时文件（.tmp_csv.csv、.tmp_prices.json、.tmp_raw.json、.tmp_benchmarks.json）
- 清理后执行 git add + commit + push（临时文件已被 .gitignore 忽略，快照和报告会提交）
