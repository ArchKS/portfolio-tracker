# -*- coding: utf-8 -*-
"""
持仓快照生成器 — 基于外部行情 API
用法：
  python snapshot_live.py <csv_file> <prices_json>
csv_file: 腾讯文档导出的持仓表
prices_json: {"code": price, ...} 来自 westock-mcp data_quote
"""
import csv, json, sys, os, re, tempfile
from datetime import datetime, timezone, timedelta

DEFAULT_CURRENCIES = {"CN": "CNY", "HK": "HKD", "US": "USD"}


def _fmt_price_raw(value):
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def compact_snapshot(snapshot):
    """精简快照记录：去除固定常数、空值、全零区域及重复的 *_raw 字段，保留对账原始数据。"""
    out = {"date": snapshot["date"]}
    for key in ("snapshot_time", "source", "doc_date", "exchange_rates"):
        val = snapshot.get(key)
        if val is not None and val != {} and val != "":
            out[key] = val

    summary = snapshot.get("summary") or {}
    compact_summary = {}
    for key in (
        "holdings_pos_curr_pct", "holdings_roi", "holdings_invested",
        "holdings_current", "holdings_pnl", "holdings_dividends",
        "year_start", "salary_surplus", "base", "total_pnl", "total_roi",
        "carry_base", "doc_base", "doc_total_pnl", "doc_total_roi",
    ):
        val = summary.get(key)
        if val is None or (key == "holdings_dividends" and val == 0):
            continue
        compact_summary[key] = val
    regions = {
        region: values
        for region, values in (summary.get("regions") or {}).items()
        if isinstance(values, dict) and any((values.get(f) or 0) != 0 for f in ("invested", "current", "pnl"))
    }
    if regions:
        compact_summary["regions"] = regions
    out["summary"] = compact_summary

    compact_holdings = []
    for holding in snapshot.get("holdings") or []:
        item = {}
        market = holding.get("market")
        if market is not None:
            item["market"] = market
        currency = holding.get("currency")
        if currency is not None and currency != DEFAULT_CURRENCIES.get(market):
            item["currency"] = currency
        for key in ("name", "code"):
            if holding.get(key) is not None:
                item[key] = holding[key]
        for raw_key, num_key in (("cost_price_raw", "cost_price"), ("current_price_raw", "current_price")):
            raw_val, num_val = holding.get(raw_key), holding.get(num_key)
            if num_val is not None:
                item[num_key] = num_val
            if raw_val is not None and raw_val != _fmt_price_raw(num_val):
                item[raw_key] = raw_val
        for key in ("quantity", "invested", "current", "pnl", "roi", "pos_curr_pct"):
            val = holding.get(key)
            if val is not None:
                item[key] = val
        dividends = holding.get("dividends")
        if dividends is not None and dividends != 0:
            item["dividends"] = dividends
        compact_holdings.append(item)
    out["holdings"] = compact_holdings
    return out


def expand_snapshot(record):
    """将精简 JSONL 快照（或旧版完整 JSON）补齐为报告生成器读取的标准结构。"""
    out = dict(record)
    summary = dict(record.get("summary") or {})
    summary.setdefault("holdings_dividends", 0)
    summary.setdefault("regions", {})
    out["summary"] = summary

    expanded_holdings = []
    for holding in record.get("holdings") or []:
        item = dict(holding)
        market = item.get("market")
        if "currency" not in item and market in DEFAULT_CURRENCIES:
            item["currency"] = DEFAULT_CURRENCIES[market]
        for raw_key, num_key in (("cost_price_raw", "cost_price"), ("current_price_raw", "current_price")):
            if raw_key not in item and item.get(num_key) is not None:
                item[raw_key] = _fmt_price_raw(item[num_key])
        expanded_holdings.append(item)
    out["holdings"] = expanded_holdings
    return out


def upsert_snapshot_jsonl(out_dir, snapshot):
    """按年份原子写入 YYYY.jsonl：同日覆盖旧行，新日期按升序追加。"""
    os.makedirs(out_dir, exist_ok=True)
    year = snapshot["date"][:4]
    out_file = os.path.join(out_dir, f"{year}.jsonl")
    records = {}
    if os.path.exists(out_file):
        with open(out_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                item = json.loads(line)
                records[item["date"]] = compact_snapshot(item)
    records[snapshot["date"]] = compact_snapshot(snapshot)
    ordered = [
        json.dumps(records[day], ensure_ascii=False, separators=(",", ":"))
        for day in sorted(records)
    ]
    fd, tmp_path = tempfile.mkstemp(dir=out_dir, prefix=f".{year}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(ordered) + "\n")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_file)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
    return out_file

def parse_amount(val, nd=2):
    if not val or not val.strip(): return None
    s = val.strip().replace("¥","").replace("HK$","").replace("$","").replace(",","")
    m = 1.0
    if "万" in s: s = s.replace("万","").strip(); m = 10000
    elif "亿" in s: s = s.replace("亿","").strip(); m = 1e8
    try: return round(float(s) * m, nd)
    except: return None

def parse_percent(val):
    if not val or not val.strip(): return None
    try: return round(float(val.strip().replace("%","").replace(",","")), 4)
    except: return None

def parse_qty(val):
    if not val or not val.strip(): return None
    try: return int(float(val.strip().replace(",","")))
    except: return None

def parse_holdings(csv_text):
    """Returns (holdings_list, summary_dict, meta)"""
    reader = csv.reader(csv_text.splitlines())
    rows = list(reader)

    header_idx = None
    for i, r in enumerate(rows):
        if any("公司名称" in c for c in r):
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("CSV 缺少表头")

    # exchange rates
    rates = {}
    for i in range(0, header_idx):
        line = ",".join(rows[i])
        for m in re.finditer(r"(US|HK|RMB)\s*>\s*RMB[,\s]*([\d.]+)", line):
            rates[m.group(1)] = float(m.group(2))

    # date
    doc_date = None
    for i in range(header_idx-1, max(header_idx-5,-1), -1):
        if i < 0: break
        for c in rows[i]:
            m = re.search(r"(\d{4})/(\d{1,2})/(\d{1,2})", c)
            if m:
                doc_date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
                break
        if doc_date: break

    positions = []
    summary = {}
    regions = {}
    past_total = False

    LABELS = {"年初":"year_start","工资结余":"salary_surplus","新增投入":"salary_surplus","基数":"base",
              "收益":"total_pnl","收益率":"total_roi"}

    for i in range(header_idx+1, len(rows)):
        row = rows[i]
        orig_len = len(row)  # before padding — needed to right-align short rows
        while len(row) < 14: row.append("")
        market = row[1].strip()
        name = row[2].strip()
        code = row[3].strip() if len(row) > 3 else ""
        col8 = row[8].strip() if len(row) > 8 else ""

        # Totals row — column alignment varies with doc export: long rows left-align at
        # col5/6/7, short rows put data at col2/3/4. Prefer col5/6/7; fall back to the
        # first three numeric cells so the mapping is format-agnostic.
        if not past_total and ("总计" in name or "总计" in market):
            d_inv = parse_amount(row[5])
            d_cur = parse_amount(row[6])
            d_div = parse_amount(row[7]) if len(row) > 7 else None
            if d_inv is None or d_cur is None:
                nums = [v for v in (parse_amount(c) for c in row) if v is not None]
                d_inv = nums[0] if len(nums) > 0 else None
                d_cur = nums[1] if len(nums) > 1 else None
                d_div = nums[2] if len(nums) > 2 else None
            summary["doc_invested"] = d_inv
            summary["doc_current"] = d_cur
            summary["doc_dividends"] = d_div
            past_total = True
            continue

        # Summary area
        if past_total:
            if col8 in ("整体","国内","境外") and (parse_amount(row[9]) is not None or parse_amount(row[10]) is not None):
                regions[col8] = {
                    "invested": parse_amount(row[9]),
                    "current": parse_amount(row[10]),
                    "pnl": parse_amount(row[11]) if len(row) > 11 else None,
                }
            if market in LABELS:
                key = LABELS[market]
                if key == "total_roi":
                    val = parse_percent(row[2])
                    if val is not None: val = round(val * 100, 2)
                else:
                    val = parse_amount(row[2])
                    if val is None: val = parse_percent(row[2])
                summary[key] = val
                # also check for 境外 region on same row
                c8 = row[8].strip() if len(row) > 8 else ""
                if c8 in ("整体","国内","境外"):
                    regions[c8] = {
                        "invested": parse_amount(row[9]),
                        "current": parse_amount(row[10]),
                        "pnl": parse_amount(row[11]) if len(row) > 11 else None,
                    }
                continue
            if "LC26" in market or "信用卡" in name: break
            continue

        # Position rows
        if not name: continue
        if name in ("现金","年初","工资结余","基数","收益","收益率","EXP:"): continue
        if name.startswith("ps：") or name.startswith("信用卡"): continue

        # Fix short rows: e.g. SMMT Call has only 5 cols, data shifted left
        if code and not re.match(r'^\d{4,6}\.(SH|SZ|HK)$', code) and not re.match(r'^[A-Z]+\.US$', code):
            # Not a valid stock code → pad so the row's LAST value aligns with 当前 (col11)
            # Handles both [名称,投入,当前] and [名称,pos/curr,投入,当前] short rows
            pad_needed = 11 - (orig_len - 1)
            if pad_needed > 0:
                row = row[:3] + [''] * pad_needed + row[3:]
            while len(row) < 14: row.append("")
            code = row[3].strip() if len(row) > 3 else ""
            name = row[2].strip() if len(row) > 2 else ""

        # code is in col[3]; everything shifted right by 1
        cost_raw = row[4].strip() or None
        qty = parse_qty(row[9])
        invested = parse_amount(row[10])
        dividends = parse_amount(row[12]) if len(row) > 12 else None

        positions.append({
            "market": market or None,
            "name": name,
            "code": code if code else None,
            "cost_raw": cost_raw,
            "cost": parse_amount(row[4], 4),
            "qty": qty,
            "invested": invested,
            "dividends": dividends,
        })

    summary["regions"] = regions
    meta = {"doc_date": doc_date, "exchange_rates": rates}
    return positions, summary, meta


def build_snapshot(positions, summary, prices):
    """Compute current values from live prices, generate full snapshot dict"""
    rates = summary.get("exchange_rates", {})
    usd_rate = rates.get("US", 6.78)
    hkd_rate = rates.get("HK", 0.86)

    holdings = []
    total_inv = 0
    total_cur = 0

    for p in positions:
        code = p["code"]
        mkt = p["market"]
        qty = p["qty"] or 0
        inv = p["invested"] or 0

        # Live price
        live_price = prices.get(code) if code else None
        fx = 1 if mkt == "CN" else (hkd_rate if mkt == "HK" else usd_rate)

        if live_price and qty:
            cur = round(qty * live_price * fx, 2)
        else:
            cur = inv  # fallback to invested

        pnl = round(cur - inv, 2)
        # 收益率直接用现价和成本价计算（纯股价涨幅，不受汇率/数量影响）
        if live_price and p["cost"]:
            roi = round((live_price - p["cost"]) / p["cost"] * 100, 4)
        else:
            roi = None

        holdings.append({
            "market": mkt,
            "currency": {"CN":"CNY","HK":"HKD","US":"USD"}.get(mkt),
            "name": p["name"],
            "code": code,
            "cost_price_raw": p["cost_raw"],
            "current_price_raw": str(live_price) if live_price else None,
            "cost_price": p["cost"],
            "current_price": live_price,
            "quantity": qty,
            "invested": inv,
            "current": cur,
            "pnl": pnl,
            "roi": roi,
            "dividends": p["dividends"],
            "pos_cost_pct": None,
            "pos_curr_pct": None,
        })
        total_inv += inv
        total_cur += cur

    # Use 整体 (overall, incl. cash adjustment) as denominator to match document's pos/cost & pos/curr
    doc_regions = summary.get("regions", {})
    overall_inv = doc_regions.get("整体", {}).get("invested") or total_inv
    # Live overall current = live stock current + fixed cash difference from document
    doc_overall_cur = doc_regions.get("整体", {}).get("current") or total_cur
    doc_stock_cur = summary.get("doc_current") or total_cur
    cash_diff = round(doc_overall_cur - doc_stock_cur, 2)  # fixed cash adjustment
    overall_cur = round(total_cur + cash_diff, 2)  # live overall current

    # pos percentages
    for h in holdings:
        h["pos_cost_pct"] = round(h["invested"]/overall_inv*100, 4) if overall_inv else None
        h["pos_curr_pct"] = round(h["current"]/overall_cur*100, 4) if overall_cur else None

    pnl = round(total_cur - total_inv, 2)
    roi = round(pnl / total_inv * 100, 4) if total_inv else None

    # Regions
    cn_inv = sum(h["invested"] for h in holdings if h["market"]=="CN")
    cn_cur = sum(h["current"] for h in holdings if h["market"]=="CN")
    ov_inv = sum(h["invested"] for h in holdings if h["market"] in ("HK","US"))
    ov_cur = sum(h["current"] for h in holdings if h["market"] in ("HK","US"))

    regions_calc = {
        "整体": {"invested": overall_inv, "current": overall_cur, "pnl": round(overall_cur - overall_inv, 2)},
        "国内": {"invested": cn_inv,
                 "current": round(cn_cur + cash_diff*(cn_cur/total_cur if total_cur else 1), 2),
                 "pnl": round(cn_cur - cn_inv + cash_diff*(cn_cur/total_cur if total_cur else 1), 2)},
        "境外": {"invested": ov_inv,
                 "current": round(ov_cur + cash_diff*(ov_cur/total_cur if total_cur else 1), 2),
                 "pnl": round(ov_cur - ov_inv + cash_diff*(ov_cur/total_cur if total_cur else 1), 2)},
    }

    # Self-calculated total P&L and ROI (not from document)
    base = summary.get("base")
    total_pnl = round(overall_cur - base, 2) if base else None
    total_roi = round(total_pnl / base * 100, 2) if (base and total_pnl is not None) else None

    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz)
    # ai coding: 北京时间 09:00 前抓取的是隔夜美股及前一交易日收盘行情，归属前一日避免跨日/跨年误记 2027/01/01: 10:55
    snap_date = (now - timedelta(days=1)).date() if now.hour < 9 else now.date()

    # ai coding: 跨年结转基数——文档「年初」仍是上一年数值时（如 2027 元旦文档未更新），以上年末整体市值
    # 作为新年基数，使当年 total_pnl/total_roi 从年初起算；文档口径保留在 doc_base/doc_total_pnl/doc_total_roi
    # 与 carry_base，供页面「年初至今/自期初」双口径展示 2027/01/01: 11:40
    carry_base = None
    doc_base = base
    doc_total_pnl, doc_total_roi = total_pnl, total_roi
    snap_year = snap_date.year
    year_start_val = summary.get("year_start")
    salary_val = summary.get("salary_surplus") or 0
    if base and year_start_val is not None:
        prev_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "portfolio_snapshots", f"{snap_year - 1}.jsonl")
        prev_year_end_cur = None
        if os.path.exists(prev_path):
            try:
                with open(prev_path, "r", encoding="utf-8") as f:
                    prev_records = [json.loads(l) for l in f if l.strip()]
                prev_year_snaps = [r for r in prev_records
                                   if r.get("date", "").startswith(f"{snap_year - 1}-")]
                if prev_year_snaps:
                    last_prev = prev_year_snaps[-1]
                    prev_year_end_cur = (last_prev.get("summary", {}).get("regions", {})
                                         .get("整体", {}).get("current"))
                    prev_salary = last_prev.get("summary", {}).get("salary_surplus") or 0
                    prev_year_start = last_prev.get("summary", {}).get("year_start")
                    # 判据：文档「年初」与上年末快照一致（文档尚未跨年更新）、新增投入未变（新年无新投入）、
                    # 基数 == 年初+新增投入（全额口径）或 年初+新增投入/2（旧口径）
                    base_ok = (abs(base - (year_start_val + salary_val)) < 1
                               or abs(base - (year_start_val + salary_val / 2)) < 1)
                    if (prev_year_end_cur and base_ok
                            and prev_year_start is not None
                            and abs(prev_year_start - year_start_val) < 1
                            and abs(prev_salary - salary_val) < 1):
                        carry_base = round(prev_year_end_cur, 2)
            except (OSError, ValueError):
                carry_base = None

    return {
        "date": snap_date.isoformat(),
        "snapshot_time": now.strftime("%Y-%m-%d %H:%M:%S +08:00"),
        "source": "westock-mcp 实时行情",
        "file_id": "fGemVXqsvRGM",
        "doc_date": summary.get("doc_date") or meta.get("doc_date"),
        "exchange_rates": {k:v for k,v in rates.items() if k in ("US","HK")} or None,
        "summary": {
            "holdings_pos_cost_pct": round(total_inv/overall_inv*100,4) if overall_inv else None,
            "holdings_pos_curr_pct": round(total_cur / overall_cur * 100, 2) if overall_cur else None,
            "holdings_roi": roi,
            "holdings_invested": total_inv,
            "holdings_current": total_cur,
            "holdings_pnl": pnl,
            "holdings_dividends": sum(h["dividends"] or 0 for h in holdings),
            "year_start": summary.get("year_start"),
            "salary_surplus": summary.get("salary_surplus"),
            "base": base,
            "total_pnl": total_pnl,
            "total_roi": total_roi,
            "carry_base": carry_base,
            "doc_base": doc_base if carry_base else None,
            "doc_total_pnl": doc_total_pnl if carry_base else None,
            "doc_total_roi": doc_total_roi if carry_base else None,
            "regions": regions_calc,
        },
        "holdings": holdings,
    }


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python snapshot_live.py <csv_file> <prices_json>")
        sys.exit(1)

    with open(sys.argv[1], "r", encoding="utf-8") as f:
        csv_text = f.read()
    with open(sys.argv[2], "r", encoding="utf-8") as f:
        prices = json.load(f)

    positions, summary, meta = parse_holdings(csv_text)
    # 汇率由 parse_holdings 放入 meta；build_snapshot 从 summary 读取，需先转存
    summary["exchange_rates"] = meta.get("exchange_rates") or summary.pop("exchange_rates", None)
    snapshot = build_snapshot(positions, summary, prices)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    out_dir = os.path.join(script_dir, "portfolio_snapshots")
    out_file = upsert_snapshot_jsonl(out_dir, snapshot)

    print(f"[OK] {out_file}")
    h = snapshot["holdings"]
    s = snapshot["summary"]
    print(f"     持仓: {len(h)}只 | 投入: {s['holdings_invested']/10000:.1f}万 | 当前: {s['holdings_current']/10000:.1f}万")
    print(f"     收益: {s['holdings_pnl']/10000:+.1f}万 ({s['holdings_roi']:+.2f}%)")