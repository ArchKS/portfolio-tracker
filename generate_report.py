# -*- coding: utf-8 -*-
"""
持仓收益分析报告生成器
读取 portfolio_snapshots/ 下按年归档的 YYYY.jsonl 快照（兼容旧版 *.json），生成 HTML 报告及按需加载的本地资源。

用法:
  python generate_report.py
"""

import json
import os
import glob
import sys
# ai coding: 校验归并快照的资产数值排除无效值 2026/11/07: 13:19
import math
from datetime import datetime, timedelta, timezone
# ai coding: 增加静态月份布局、导出内嵌图片编码与资源哈希支持 2026/12/21: 09:37
from base64 import b64encode
import calendar
import re
from contextlib import contextmanager
from hashlib import sha256
from html import escape
from pathlib import Path

# ai coding: 共用时间线的资源发布和限定范围的旧文件清理 2026/12/21: 09:32
from generate_timeline import PICTURE_NAME, clean_assets, generate_timeline_html, write_asset
from snapshot_live import expand_snapshot


# ── 数据处理 ──────────────────────────────────────────────

# ai coding: 数据入口按交易日归并周末至周五保留抓取日期时间并取同日最后有效快照 2026/11/07: 13:19
def normalize_snapshots(snapshots):
    grouped = {}
    for snapshot in snapshots:
        capture_date = snapshot.get("capture_date") or snapshot["date"]
        captured_day = datetime.strptime(capture_date, "%Y-%m-%d").date()
        trade_day = captured_day - timedelta(days=max(0, captured_day.weekday() - 4))
        value = snapshot.get("summary", {}).get("holdings_current")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            continue
        timestamp = snapshot.get("snapshot_time")
        try:
            captured_at = datetime.fromisoformat(timestamp) if timestamp else None
        except (ValueError, TypeError):
            captured_at = None
        if captured_at is None:
            captured_at = datetime.combine(captured_day, datetime.min.time(), tzinfo=timezone(timedelta(hours=8)))
        elif captured_at.tzinfo is None:
            captured_at = captured_at.replace(tzinfo=timezone(timedelta(hours=8)))
        normalized = dict(snapshot, date=trade_day.isoformat(), trade_date=trade_day.isoformat(), capture_date=capture_date)
        previous = grouped.get(normalized["date"])
        if previous is None or captured_at >= previous[0]:
            grouped[normalized["date"]] = (captured_at, normalized)
    return [grouped[day][1] for day in sorted(grouped)]


def load_snapshots(snap_dir):
    """读取按年归档的 *.jsonl（及兼容旧版 *.json）快照并统一归并为工作日序列。"""
    snapshots = []
    for path in sorted(glob.glob(os.path.join(snap_dir, "*.jsonl"))):
        with open(path, "r", encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if line:
                    snapshots.append(expand_snapshot(json.loads(line)))
    for path in sorted(glob.glob(os.path.join(snap_dir, "*.json"))):
        with open(path, "r", encoding="utf-8") as fp:
            snapshots.append(expand_snapshot(json.load(fp)))
    return normalize_snapshots(snapshots)


def calculate_drawdown(values):
    """从资产价值序列计算回撤"""
    if not values:
        return [], 0
    peak = values[0]
    drawdowns = []
    for v in values:
        if v > peak:
            peak = v
        dd = (v - peak) / peak * 100 if peak > 0 else 0
        drawdowns.append(round(dd, 2))
    max_dd = min(drawdowns) if drawdowns else 0
    return drawdowns, round(max_dd, 2)


# ai coding: 持仓展示与统计统一剔除数量为零的标的 2026/11/27: 15:11
def holdings_for_report(snapshot):
    return [holding for holding in snapshot.get("holdings", []) if holding.get("quantity") != 0]


def calculate_stats(snapshots):
    """计算统计指标"""
    if not snapshots:
        return {}

    latest = snapshots[-1]
    # ai coding: 按可展示持仓计算标的数量与收益极值 2026/11/27: 15:11
    holdings = holdings_for_report(latest)
    summary = latest.get("summary", {})

    # 持仓级统计
    rois = [h for h in holdings if h.get("roi") is not None]
    pnls = [h for h in holdings if h.get("pnl") is not None]

    stats = {
        "snapshot_count": len(snapshots),
        "latest_date": latest.get("date", ""),
        "holdings_count": len(holdings),
    }

    if rois:
        best = max(rois, key=lambda h: h["roi"])
        worst = min(rois, key=lambda h: h["roi"])
        stats["max_roi_name"] = best["name"]
        stats["max_roi"] = best["roi"]
        stats["min_roi_name"] = worst["name"]
        stats["min_roi"] = worst["roi"]

    if pnls:
        best_p = max(pnls, key=lambda h: h["pnl"])
        worst_p = min(pnls, key=lambda h: h["pnl"])
        stats["max_pnl_name"] = best_p["name"]
        stats["max_pnl"] = best_p["pnl"]
        stats["min_pnl_name"] = worst_p["name"]
        stats["min_pnl"] = worst_p["pnl"]

    # 时间序列统计（需要多个快照）
    if len(snapshots) > 1:
        # 资产曲线统一使用"整体"region的current（与图表中的「资产」系列一致）
        # ai coding: 缺失整体市值时沿用区间统计的零值回退 2026/12/21: 09:32
        values = [overall_current(s) or 0 for s in snapshots]
        drawdowns, max_dd = calculate_drawdown(values)
        stats["max_drawdown"] = max_dd

        daily_returns = []
        for i in range(1, len(values)):
            if values[i - 1] > 0:
                dr = (values[i] - values[i - 1]) / values[i - 1] * 100
                daily_returns.append(round(dr, 2))
        if daily_returns:
            stats["max_daily_return"] = max(daily_returns)
            stats["min_daily_return"] = min(daily_returns)
            stats["avg_daily_return"] = round(sum(daily_returns) / len(daily_returns), 2)

        # 连续盈亏
        streak_pos = 0
        streak_neg = 0
        max_streak_pos = 0
        max_streak_neg = 0
        for dr in daily_returns:
            if dr > 0:
                streak_pos += 1
                streak_neg = 0
                max_streak_pos = max(max_streak_pos, streak_pos)
            elif dr < 0:
                streak_neg += 1
                streak_pos = 0
                max_streak_neg = max(max_streak_neg, streak_neg)
        stats["max_streak_pos"] = max_streak_pos
        stats["max_streak_neg"] = max_streak_neg

    return stats


# ── 格式化工具 ────────────────────────────────────────────

def fmt_wan(val):
    # ai coding: 静态金额格式与客户端原有一位小数上限对齐 2026/12/21: 09:34
    """格式化为万元"""
    if val is None:
        return "—"
    wan = val / 10000
    if abs(wan) >= 1:
        return f"{wan:,.1f}".rstrip("0").rstrip(".") + "万"
    return f"{val:,.0f}"


# ── HTML 生成 (Swiss Modernism 2.0) ───────────────────────

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="__PAGE_THEME__">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="description" content="个人投资组合每日快照与收益追踪报告">
<title>PORTFOLIO</title>
<link rel="icon" href="data:,">
<!-- ai coding: 直接使用本机字体和内联组件，避免浏览器隐式请求图标 2026/12/21: 09:36 -->
<style>
/* Hallmark · shape: app screen · genre: modern-minimal · theme: terrazzo (off-white, dealt 3/3) · redesign: full · data: real · v2.0.0 */
/* Hallmark · critique: replaces soft warm-gray rounded cards and muted red/green with Terrazzo 0px ink-ruled ledger plates, hard offset shadows, ink-band overview, and restrained Swiss red/pine teal · waives: 48 (dynamic allocation HSL swatches & SVG previews) */
:root{
  --paper:#f4f1ea;
  --paper-2:#eae5db;
  --paper-3:#d7d1c5;
  --plate:#fdfdfb;
  --paper-hover:#eeebe3;
  --paper-row-hover:#f5f2eb;
  --paper-active:#f4e3db;
  --surface-elevated:#fdfdfb;
  --surface-control:#fdfdfb;
  --ink:#191715;
  --ink-2:#35312d;
  --ink-3:#68635c;
  --ink-meta:#68635c;
  --ink-disabled:#9a958d;
  --ink-rule-on-dark:#3a3530;
  --ink-muted-on-dark:#b8b2a8;
  --rule:#d3cdc1;
  --rule-hair:1px;
  --rule-bar:2px;
  --rule-strong:#191715;
  --grid-line:#e6e1d5;
  --grid-zero:#8b8579;
  --cal-rule:#d3cdc1;
  --cal-pill:#191715;
  --accent:#9e3f1a;
  --accent-soft:#f5e6de;
  --accent-on-ink:#f08960;
  --accent-ink:#fdfdfb;
  --focus-ring:#9e3f1a;
  --profit:#d62828;
  --loss:#0f766e;
  --profit-on-ink:#ff7272;
  --loss-on-ink:#4fd1c5;
  --asset-line:#475569;
  --ht-neutral-color:#5c5852;
  --shadow-card:8px 8px 0 var(--paper-3);
  --shadow-card-hover:8px 8px 0 var(--ink);
  --shadow-card-sm:5px 5px 0 var(--paper-3);
  --shadow-popover:6px 6px 0 var(--ink);
  --shadow-pill:none;
  --backdrop-dim:rgba(25,23,21,.45);
  --backdrop-dark:rgba(25,23,21,.84);
  --font-sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Segoe UI",Roboto,sans-serif;
  --font-head:var(--font-sans);
  --font-outlier:ui-monospace,"SF Mono","JetBrains Mono",Menlo,Consolas,monospace;
  /* Themeable structure tokens (default: terrazzo) */
  --bg-image:none;
  --bg-size:auto;
  --page-pad-extra-r:10px;
  --page-pad-extra-b:12px;
  --page-pad-extra-r-m:6px;
  --page-pad-extra-b-m:8px;
  --card-radius:0px;
  --ctrl-radius:0px;
  --marker-radius:0px;
  --card-border:var(--rule-bar) solid var(--ink);
  --card-border-top:var(--card-border);
  --card-shadow:var(--shadow-card);
  --card-pad-y:20px;
  --card-pad-y-m:16px;
  --card-gap:26px;
  --card-gap-m:20px;
  --head-border:var(--rule-bar) solid var(--ink);
  --head-gap:12px;
  --head-pad-b:12px;
  --head-mb:18px;
  --idx-border:1px solid var(--accent);
  --idx-pad:2px 6px;
  --overview-bg:var(--ink);
  --overview-ink:var(--plate);
  --overview-muted:var(--ink-muted-on-dark);
  --overview-rule:var(--ink-rule-on-dark);
  --overview-accent:var(--accent-on-ink);
  --overview-profit:var(--profit-on-ink);
  --overview-loss:var(--loss-on-ink);
  --overview-border:var(--card-border);
  --overview-shadow:var(--card-shadow);
  --ctrl-border:var(--rule-bar) solid var(--ink);
  --ctrl-divider:1px solid var(--ink);
  --ctrl-shadow:var(--shadow-card-sm);
  --ctrl-active-bg:var(--ink);
  --ctrl-active-ink:var(--plate);
  --cal-cell-border-r:1px solid var(--rule);
  --cal-cell-border-b:1px solid var(--rule);
  --cal-grid-top:var(--rule-bar) solid var(--ink);
  --cal-grid-left:1px solid var(--rule);
  --cal-active-shadow:inset 0 0 0 2px var(--ink);
  --alloc-bar-border:var(--rule-bar) solid var(--ink);
  --alloc-seg-gap:0px;
  --alloc-group-border:var(--rule-bar) solid var(--ink);
  --table-head-rule:var(--rule-bar) solid var(--ink);
  --table-top-rule:var(--rule-bar) solid var(--ink);
  --table-row-rule:1px solid var(--rule);
  --rank-zero:var(--ink);
  --rank-row-rule:1px solid var(--rule);
  --ht-row-rule:1px solid var(--rule);
  --ht-detail-rule:var(--rule-bar) solid var(--ink);
  --ht-pic-border:1px solid var(--ink);
  --dialog-border:var(--rule-bar) solid var(--ink);
  --dialog-shadow:var(--shadow-popover);
  --chart-square:1;
  --dur-micro:120ms;
  --dur-short:200ms;
  --dur-long:320ms;
  --ease-out:cubic-bezier(0.22,1,0.36,1);
  --ease-in:cubic-bezier(0.4,0,1,1);
  --ease-in-out:cubic-bezier(0.65,0,0.35,1);
  --pad:28px;
}

/* ── Theme 1 (original preserved): warm_gray ── */
:root[data-theme="warm_gray"]{
  --paper:#fcfbf8;--paper-2:#f4f3ef;--paper-3:#e6e1d8;--plate:#fcfbf8;
  --paper-hover:#f5f4f0;--paper-row-hover:#f8f7f3;--paper-active:#efede7;
  --surface-elevated:#fffefb;--surface-control:#f4f3ef;
  --ink:#111111;--ink-2:#5b5b5b;--ink-3:#9a9a9a;--ink-meta:#737373;--ink-disabled:#9aa3a5;
  --rule:#e4e4e4;--rule-strong:#111111;--grid-line:#eae8e4;--grid-zero:#c9c3b8;--cal-rule:#edf0ee;
  --accent:#e4002b;--accent-soft:#f5f5f3;--accent-ink:#fcfbf8;--focus-ring:#e4002b;
  --profit:#9f2d36;--loss:#236449;--asset-line:#5b5b5b;--ht-neutral-color:#656565;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:12px;--ctrl-radius:6px;--marker-radius:50%;
  --card-border:1px solid #e6e1d8;--card-border-top:var(--card-border);--card-shadow:none;
  --card-gap:20px;--card-gap-m:16px;
  --head-border:0;--idx-border:0;--idx-pad:0;
  --overview-bg:var(--plate);--overview-ink:var(--ink);--overview-muted:var(--ink-3);
  --overview-rule:transparent;--overview-accent:var(--accent);
  --overview-profit:var(--profit);--overview-loss:var(--loss);
  --overview-border:var(--card-border);--overview-shadow:none;
  --ctrl-border:0;--ctrl-divider:0;--ctrl-shadow:none;
  --ctrl-active-bg:#ffffff;--ctrl-active-ink:var(--ink);
  --cal-cell-border-r:0;--cal-cell-border-b:0;--cal-grid-top:0;--cal-grid-left:0;
  --cal-active-shadow:inset 0 0 0 1px var(--ink);
  --alloc-bar-border:0;--alloc-seg-gap:5px;--alloc-group-border:0;
  --table-head-rule:1px solid var(--rule);--table-top-rule:0;
  --rank-zero:var(--rule);--rank-row-rule:0;--ht-row-rule:0;
  --ht-detail-rule:1px solid var(--rule);--ht-pic-border:1px solid var(--rule);
  --dialog-border:1px solid var(--rule);--dialog-shadow:0 6px 24px rgba(17,17,17,.08);
  --shadow-popover:0 6px 24px rgba(17,17,17,.08);--shadow-pill:0 1px 2px rgba(17,17,17,.08);
  --chart-square:0;
}

/* ── Legacy alias: soft_shadow ── */
:root[data-theme="soft_shadow"]{
  --paper:#f6f6f4;--paper-2:#efefe9;--paper-3:#e2e2dc;--plate:#ffffff;
  --paper-hover:#f5f5f3;--paper-row-hover:#fafafa;--paper-active:#efefe9;
  --surface-elevated:#ffffff;--surface-control:#f4f4f2;
  --ink:#111111;--ink-2:#5b5b5b;--ink-3:#8a8a8a;--ink-meta:#737373;--ink-disabled:#9aa3a5;
  --rule:#e6e6e4;--rule-strong:#111111;--grid-line:#ececea;--grid-zero:#c8c8c4;--cal-rule:#ededeb;
  --accent:#e4002b;--accent-soft:#f3f3f1;--accent-ink:#ffffff;--focus-ring:#e4002b;
  --profit:#9f2d36;--loss:#236449;--asset-line:#5b5b5b;--ht-neutral-color:#656565;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:12px;--ctrl-radius:6px;--marker-radius:50%;
  --card-border:1px solid #eeeeec;--card-border-top:var(--card-border);--card-shadow:0 3px 14px rgba(30,35,30,.055);
  --card-gap:20px;--card-gap-m:16px;
  --head-border:0;--idx-border:0;--idx-pad:0;
  --overview-bg:var(--plate);--overview-ink:var(--ink);--overview-muted:var(--ink-3);
  --overview-rule:transparent;--overview-accent:var(--accent);
  --overview-profit:var(--profit);--overview-loss:var(--loss);
  --overview-border:var(--card-border);--overview-shadow:var(--card-shadow);
  --ctrl-border:0;--ctrl-divider:0;--ctrl-shadow:none;
  --ctrl-active-bg:#ffffff;--ctrl-active-ink:var(--ink);
  --cal-cell-border-r:0;--cal-cell-border-b:0;--cal-grid-top:0;--cal-grid-left:0;
  --cal-active-shadow:inset 0 0 0 1px var(--ink);
  --alloc-bar-border:0;--alloc-seg-gap:5px;--alloc-group-border:0;
  --table-head-rule:1px solid var(--rule);--table-top-rule:0;
  --rank-zero:var(--rule);--rank-row-rule:0;--ht-row-rule:0;
  --ht-detail-rule:1px solid var(--rule);--ht-pic-border:1px solid var(--rule);
  --dialog-border:1px solid var(--rule);--dialog-shadow:0 6px 24px rgba(17,17,17,.08);
  --shadow-popover:0 6px 24px rgba(17,17,17,.08);--shadow-pill:0 1px 2px rgba(17,17,17,.08);
  --chart-square:0;
}

/* ── Legacy alias: plain ── */
:root[data-theme="plain"]{
  --paper:#ffffff;--paper-2:#f5f5f5;--paper-3:#e5e5e5;--plate:#ffffff;
  --paper-hover:#f5f5f5;--paper-row-hover:#fafafa;--paper-active:#efefef;
  --surface-elevated:#ffffff;--surface-control:#f4f4f4;
  --ink:#111111;--ink-2:#555555;--ink-3:#888888;--ink-meta:#737373;--ink-disabled:#a0a0a0;
  --rule:#e4e4e4;--rule-strong:#111111;--grid-line:#ececec;--grid-zero:#c4c4c4;--cal-rule:#eeeeee;
  --accent:#e4002b;--accent-soft:#f5f5f5;--accent-ink:#ffffff;--focus-ring:#e4002b;
  --profit:#9f2d36;--loss:#236449;--asset-line:#5b5b5b;--ht-neutral-color:#656565;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:0px;--ctrl-radius:4px;--marker-radius:50%;
  --card-border:0;--card-border-top:0;--card-shadow:none;
  --card-gap:32px;--card-gap-m:24px;
  --head-border:0;--idx-border:0;--idx-pad:0;
  --overview-bg:var(--plate);--overview-ink:var(--ink);--overview-muted:var(--ink-3);
  --overview-rule:transparent;--overview-accent:var(--accent);
  --overview-profit:var(--profit);--overview-loss:var(--loss);
  --overview-border:0;--overview-shadow:none;
  --ctrl-border:0;--ctrl-divider:0;--ctrl-shadow:none;
  --ctrl-active-bg:#e8e8e8;--ctrl-active-ink:var(--ink);
  --cal-cell-border-r:0;--cal-cell-border-b:0;--cal-grid-top:0;--cal-grid-left:0;
  --cal-active-shadow:inset 0 0 0 1px var(--ink);
  --alloc-bar-border:0;--alloc-seg-gap:5px;--alloc-group-border:0;
  --table-head-rule:2px solid var(--ink);--table-top-rule:0;
  --rank-zero:var(--rule);--rank-row-rule:0;--ht-row-rule:0;
  --ht-detail-rule:1px solid var(--rule);--ht-pic-border:1px solid var(--rule);
  --dialog-border:1px solid var(--rule);--dialog-shadow:0 6px 24px rgba(17,17,17,.08);
  --chart-square:0;
}

/* ── New Theme 1: grid (瑞士群青 · 极简无框平色块) ── */
:root[data-theme="grid"]{
  --paper:#f6f8fc;--paper-2:#ebeff7;--paper-3:#d7dfee;--plate:#f6f8fc;
  --paper-hover:#e8edf6;--paper-row-hover:#edf1f9;--paper-active:#dbeafe;
  --surface-elevated:#ffffff;--surface-control:#ffffff;
  --ink:#101726;--ink-2:#2c364b;--ink-3:#5a657d;--ink-meta:#5a657d;--ink-disabled:#94a0b8;
  --rule:#cfd7e6;--rule-strong:#101726;--grid-line:#dfe5f0;--grid-zero:#64748b;--cal-rule:#cfd7e6;
  --accent:#1d4ed8;--accent-soft:#dbeafe;--accent-on-ink:#bfdbfe;--accent-ink:#ffffff;--focus-ring:#1d4ed8;
  --profit:#e11d48;--loss:#0d9488;--profit-on-ink:#fecdd3;--loss-on-ink:#99f6e4;--asset-line:#334155;--ht-neutral-color:#475569;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:0px;--ctrl-radius:0px;--marker-radius:0px;
  --card-border:0;--card-border-top:2px solid var(--ink);--card-shadow:none;
  --card-pad-y:24px;--card-pad-y-m:18px;--card-gap:32px;--card-gap-m:24px;
  --head-border:0;--idx-border:0;--idx-pad:2px 8px;
  --overview-bg:#1d4ed8;--overview-ink:#f8faff;--overview-muted:#dbeafe;
  --overview-rule:rgba(248,250,255,.28);--overview-accent:#ffffff;
  --overview-profit:#fecdd3;--overview-loss:#99f6e4;
  --overview-border:0;--overview-shadow:none;
  --ctrl-border:0;--ctrl-divider:1px solid var(--rule);--ctrl-shadow:none;
  --ctrl-active-bg:#1d4ed8;--ctrl-active-ink:#ffffff;
  --cal-cell-border-r:1px solid var(--rule);--cal-cell-border-b:1px solid var(--rule);
  --cal-grid-top:2px solid var(--ink);--cal-grid-left:0;
  --cal-active-shadow:inset 0 0 0 2px #1d4ed8;
  --alloc-bar-border:0;--alloc-seg-gap:2px;--alloc-group-border:2px solid var(--plate);
  --table-head-rule:2px solid var(--ink);--table-top-rule:0;
  --rank-zero:var(--ink);--rank-row-rule:1px solid var(--rule);--ht-row-rule:1px solid var(--rule);
  --ht-detail-rule:2px solid var(--ink);--ht-pic-border:1px solid var(--ink);
  --dialog-border:2px solid var(--ink);--dialog-shadow:none;--shadow-popover:0 12px 32px rgba(16,23,38,.18);
  --chart-square:1;
}
:root[data-theme="grid"] .section-head .idx{background:var(--accent);color:var(--accent-ink);}
:root[data-theme="grid"] #section-overview .section-head .idx{background:var(--overview-ink);color:var(--overview-bg);}

/* ── New Theme 2: terminal (暗黑荧光绿等宽交易终端) ── */
:root[data-theme="terminal"]{
  --paper:#0b100d;--paper-2:#121a15;--paper-3:#1b261f;--plate:#101712;
  --paper-hover:#17221b;--paper-row-hover:#141e17;--paper-active:#193524;
  --surface-elevated:#141c17;--surface-control:#0e1410;
  --ink:#def5e5;--ink-2:#b4d6bf;--ink-3:#7ea38a;--ink-meta:#7ea38a;--ink-disabled:#455d4c;
  --ink-rule-on-dark:#24352a;--ink-muted-on-dark:#7ea38a;
  --rule:#24352a;--rule-strong:#4ade80;--grid-line:#1a271f;--grid-zero:#476b53;--cal-rule:#24352a;
  --accent:#4ade80;--accent-soft:#193524;--accent-on-ink:#4ade80;--accent-ink:#0b100d;--focus-ring:#4ade80;--chart-pill-bg:#4ade80;--chart-pill-ink:#0b100d;
  --profit:#ff7b7b;--loss:#4ade80;--profit-on-ink:#ff7b7b;--loss-on-ink:#4ade80;--asset-line:#94b8a0;--ht-neutral-color:#8fb098;
  --font-sans:var(--font-outlier);--font-head:var(--font-outlier);
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:0px;--ctrl-radius:0px;--marker-radius:0px;
  --card-border:1px solid #2b4032;--card-border-top:1px solid #4ade80;--card-shadow:none;
  --card-gap:18px;--card-gap-m:14px;
  --head-border:1px solid #2b4032;--idx-border:1px solid #4ade80;--idx-pad:2px 6px;
  --overview-bg:#0d1610;--overview-ink:#def5e5;--overview-muted:#7ea38a;
  --overview-rule:#2b4032;--overview-accent:#4ade80;
  --overview-profit:#ff7b7b;--overview-loss:#4ade80;
  --overview-border:1px solid #4ade80;--overview-shadow:none;
  --ctrl-border:1px solid #4ade80;--ctrl-divider:1px solid #2b4032;--ctrl-shadow:none;
  --ctrl-active-bg:#4ade80;--ctrl-active-ink:#0b100d;
  --cal-cell-border-r:1px solid #1f2f24;--cal-cell-border-b:1px solid #1f2f24;
  --cal-grid-top:1px solid #4ade80;--cal-grid-left:1px solid #1f2f24;
  --cal-active-shadow:inset 0 0 0 1px #4ade80;
  --alloc-bar-border:1px solid #2b4032;--alloc-seg-gap:0px;--alloc-group-border:1px solid #0b100d;
  --table-head-rule:1px solid #4ade80;--table-top-rule:1px solid #2b4032;
  --rank-zero:#476b53;--rank-row-rule:1px solid #1b2820;--ht-row-rule:1px solid #1b2820;
  --ht-detail-rule:1px solid #4ade80;--ht-pic-border:1px solid #4ade80;
  --dialog-border:1px solid #4ade80;--dialog-shadow:none;--shadow-popover:none;
  --backdrop-dim:rgba(5,9,6,.72);--backdrop-dark:rgba(5,9,6,.9);
  --chart-square:1;
}

/* ── New Theme 3: noir_gold (黑金私行 · 深曜石炭黑 + 香槟金) ── */
:root[data-theme="noir_gold"]{
  --paper:#100f12;--paper-2:#17151a;--paper-3:#242129;--plate:#161519;
  --paper-hover:#1f1d24;--paper-row-hover:#1b1920;--paper-active:#2c2519;
  --surface-elevated:#1e1c22;--surface-control:#121115;
  --ink:#f3efe6;--ink-2:#cec7b8;--ink-3:#9b9384;--ink-meta:#9b9384;--ink-disabled:#554f45;
  --ink-rule-on-dark:#3a3225;--ink-muted-on-dark:#9b9384;
  --rule:#2e2a25;--rule-strong:#c9a25e;--grid-line:#222026;--grid-zero:#6e624d;--cal-rule:#2e2a25;
  --accent:#d4af66;--accent-soft:#2c2519;--accent-on-ink:#d4af66;--accent-ink:#121014;--focus-ring:#d4af66;--chart-pill-bg:#d4af66;--chart-pill-ink:#121014;
  --profit:#f87171;--loss:#34d399;--profit-on-ink:#f87171;--loss-on-ink:#34d399;--asset-line:#b5ae9e;--ht-neutral-color:#a59c8b;
  --font-head:"Songti SC","STSong","Noto Serif SC",Georgia,"Times New Roman",serif;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:2px;--ctrl-radius:2px;--marker-radius:50%;
  --card-border:1px solid #3d3528;--card-border-top:1px solid #c9a25e;--card-shadow:0 8px 28px rgba(0,0,0,.38);
  --card-gap:22px;--card-gap-m:18px;
  --head-border:1px solid #332c22;--idx-border:0;--idx-pad:0;
  --overview-bg:linear-gradient(135deg,#1b1815 0%,#121115 100%);--overview-ink:#f3efe6;--overview-muted:#a89f8f;
  --overview-rule:#463b29;--overview-accent:#d4af66;
  --overview-profit:#f87171;--overview-loss:#34d399;
  --overview-border:1px solid #c9a25e;--overview-shadow:0 12px 36px rgba(0,0,0,.45);
  --ctrl-border:1px solid #4e422e;--ctrl-divider:1px solid #2e2922;--ctrl-shadow:none;
  --ctrl-active-bg:#c9a25e;--ctrl-active-ink:#121014;
  --cal-cell-border-r:1px solid #24211e;--cal-cell-border-b:1px solid #24211e;
  --cal-grid-top:1px solid #c9a25e;--cal-grid-left:1px solid #24211e;
  --cal-active-shadow:inset 0 0 0 1px #d4af66;
  --alloc-bar-border:1px solid #3d3528;--alloc-seg-gap:2px;--alloc-group-border:1px solid #161519;
  --table-head-rule:1px solid #c9a25e;--table-top-rule:1px solid #332c22;
  --rank-zero:#5c503c;--rank-row-rule:1px solid #262328;--ht-row-rule:1px solid #262328;
  --ht-detail-rule:1px solid #c9a25e;--ht-pic-border:1px solid #c9a25e;
  --dialog-border:1px solid #c9a25e;--dialog-shadow:0 16px 48px rgba(0,0,0,.65);--shadow-popover:0 12px 32px rgba(0,0,0,.55);
  --backdrop-dim:rgba(0,0,0,.68);--backdrop-dark:rgba(0,0,0,.88);
  --chart-square:0;
}

/* ── New Theme 4: newsprint (金融大报 · 古典双横线衬线铅字) ── */
:root[data-theme="newsprint"]{
  --paper:#efece2;--paper-2:#e5e1d5;--paper-3:#d6d0c0;--plate:#efece2;
  --paper-hover:#e5e0d3;--paper-row-hover:#e9e5d9;--paper-active:#e6d8cc;
  --surface-elevated:#f7f5ee;--surface-control:#efece2;
  --ink:#1b1815;--ink-2:#38322c;--ink-3:#686056;--ink-meta:#686056;--ink-disabled:#9a9184;
  --rule:#c9c1b0;--rule-strong:#1b1815;--grid-line:#dad3c3;--grid-zero:#7c7262;--cal-rule:#c9c1b0;
  --accent:#8c2d19;--accent-soft:#e8dad2;--accent-on-ink:#8c2d19;--accent-ink:#f7f5ee;--focus-ring:#8c2d19;
  --profit:#b91c1c;--loss:#166534;--asset-line:#44403c;--ht-neutral-color:#57534e;
  --font-head:"Songti SC","STSong","Noto Serif SC",Georgia,"Times New Roman",serif;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:0px;--ctrl-radius:0px;--marker-radius:50%;
  --card-border:0;--card-border-top:4px double var(--ink);--card-shadow:none;
  --card-pad-y:20px;--card-pad-y-m:16px;--card-gap:22px;--card-gap-m:18px;
  --head-border:1px solid var(--ink);--idx-border:0;--idx-pad:0;
  --overview-bg:var(--plate);--overview-ink:var(--ink);--overview-muted:var(--ink-3);
  --overview-rule:var(--rule);--overview-accent:var(--accent);
  --overview-profit:var(--profit);--overview-loss:var(--loss);
  --overview-border:0;--overview-shadow:none;
  --ctrl-border:1px solid var(--ink);--ctrl-divider:1px solid var(--rule);--ctrl-shadow:none;
  --ctrl-active-bg:var(--ink);--ctrl-active-ink:var(--plate);
  --cal-cell-border-r:1px solid var(--rule);--cal-cell-border-b:1px solid var(--rule);
  --cal-grid-top:2px solid var(--ink);--cal-grid-left:0;
  --cal-active-shadow:inset 0 0 0 2px var(--accent);
  --alloc-bar-border:1px solid var(--ink);--alloc-seg-gap:0px;--alloc-group-border:1px solid var(--ink);
  --table-head-rule:2px solid var(--ink);--table-top-rule:1px solid var(--ink);
  --rank-zero:var(--ink);--rank-row-rule:1px solid var(--rule);--ht-row-rule:1px solid var(--rule);
  --ht-detail-rule:3px double var(--ink);--ht-pic-border:1px solid var(--ink);
  --dialog-border:4px double var(--ink);--dialog-shadow:none;--shadow-popover:0 8px 20px rgba(27,24,21,.18);
  --chart-square:0;
}
:root[data-theme="newsprint"] #section-overview{border-top:4px double var(--ink);border-bottom:2px solid var(--ink);}

/* ── New Theme 5: blueprint (深靛蓝图 · 工程坐标纸制图风) ── */
:root[data-theme="blueprint"]{
  --paper:#0a2240;--paper-2:#0f2e54;--paper-3:#163d6e;--plate:#0e2a4d;
  --paper-hover:#153864;--paper-row-hover:#12325b;--paper-active:#19497d;
  --surface-elevated:#11335c;--surface-control:#0c2544;
  --ink:#ebf4ff;--ink-2:#c2d9f2;--ink-3:#8cb1d9;--ink-meta:#8cb1d9;--ink-disabled:#4d739e;
  --ink-rule-on-dark:rgba(194,217,242,.26);--ink-muted-on-dark:#8cb1d9;
  --rule:rgba(194,217,242,.26);--rule-strong:#7dd3fc;--grid-line:rgba(194,217,242,.15);--grid-zero:rgba(125,211,252,.65);--cal-rule:rgba(194,217,242,.24);
  --accent:#38bdf8;--accent-soft:#19497d;--accent-on-ink:#7dd3fc;--accent-ink:#071930;--focus-ring:#7dd3fc;--chart-pill-bg:#38bdf8;--chart-pill-ink:#071930;
  --profit:#ff8c82;--loss:#5eead4;--profit-on-ink:#ff8c82;--loss-on-ink:#5eead4;--asset-line:#b8d4f2;--ht-neutral-color:#93b8e0;
  --font-sans:var(--font-outlier);--font-head:var(--font-outlier);
  --bg-image:linear-gradient(rgba(194,217,242,.06) 1px,transparent 1px),linear-gradient(90deg,rgba(194,217,242,.06) 1px,transparent 1px);
  --bg-size:28px 28px;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:0px;--ctrl-radius:0px;--marker-radius:0px;
  --card-border:1px solid rgba(194,217,242,.42);--card-border-top:2px solid #7dd3fc;--card-shadow:none;
  --card-gap:20px;--card-gap-m:16px;
  --head-border:1px dashed rgba(194,217,242,.42);--idx-border:1px solid #7dd3fc;--idx-pad:2px 6px;
  --overview-bg:#0d305c;--overview-ink:#ebf4ff;--overview-muted:#8cb1d9;
  --overview-rule:rgba(194,217,242,.32);--overview-accent:#7dd3fc;
  --overview-profit:#ff8c82;--overview-loss:#5eead4;
  --overview-border:2px solid #7dd3fc;--overview-shadow:none;
  --ctrl-border:1px solid #7dd3fc;--ctrl-divider:1px solid rgba(194,217,242,.35);--ctrl-shadow:none;
  --ctrl-active-bg:#38bdf8;--ctrl-active-ink:#071930;
  --cal-cell-border-r:1px dashed rgba(194,217,242,.22);--cal-cell-border-b:1px dashed rgba(194,217,242,.22);
  --cal-grid-top:1px solid #7dd3fc;--cal-grid-left:1px dashed rgba(194,217,242,.22);
  --cal-active-shadow:inset 0 0 0 2px #38bdf8;
  --alloc-bar-border:1px solid rgba(194,217,242,.55);--alloc-seg-gap:1px;--alloc-group-border:1px solid #7dd3fc;
  --table-head-rule:1px solid #7dd3fc;--table-top-rule:1px solid rgba(194,217,242,.35);
  --rank-zero:#7dd3fc;--rank-row-rule:1px dashed rgba(194,217,242,.22);--ht-row-rule:1px dashed rgba(194,217,242,.22);
  --ht-detail-rule:1px solid #7dd3fc;--ht-pic-border:1px solid #7dd3fc;
  --dialog-border:2px solid #7dd3fc;--dialog-shadow:none;--shadow-popover:none;
  --backdrop-dim:rgba(4,12,24,.7);--backdrop-dark:rgba(4,12,24,.88);
  --chart-square:1;
}

/* ── New Theme 6: cobalt (切角键帽 · 钴蓝点阵精密仪表) ── */
:root[data-theme="cobalt"]{
  --paper:#f7f9fc;--paper-2:#edf2f8;--paper-3:#e0e6f0;--plate:#fbfcfe;
  --paper-hover:#eaf0f8;--paper-row-hover:#f1f5fb;--paper-active:#e3ebff;
  --surface-elevated:#ffffff;--surface-control:#e0e6f0;
  --ink:#172033;--ink-2:#354156;--ink-3:#5a677d;--ink-meta:#5a677d;--ink-disabled:#97a2b5;
  --ink-rule-on-dark:#2f3a52;--ink-muted-on-dark:#a4b1c7;
  --rule:#dce3ee;--rule-strong:#b8c4d9;--grid-line:#e6ecf5;--grid-zero:#7d8ba3;--cal-rule:#dce3ee;
  --accent:#2463eb;--accent-soft:#e8efff;--accent-on-ink:#7da5ff;--accent-ink:#f8faff;--focus-ring:#2463eb;
  --accent-edge:#1c41a3;--key-face:#fdfeff;--key-edge:#b9c5d8;
  --chart-pill-bg:#182032;--chart-pill-ink:#f2f5fa;
  --profit:#c82538;--loss:#0f766e;--profit-on-ink:#ff7c88;--loss-on-ink:#4fd1c5;--asset-line:#4d5c73;--ht-neutral-color:#5a677d;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:10px;--ctrl-radius:6px;--marker-radius:0px;
  --card-border:1px solid #d5deeb;--card-border-top:1px solid #d5deeb;
  --card-shadow:0 1px 2px rgba(23,32,51,.06),0 8px 20px -16px rgba(23,32,51,.18);
  --card-gap:22px;--card-gap-m:18px;
  --head-border:1px solid #dce3ee;--idx-border:0;--idx-pad:2px 7px;
  --overview-bg:#fbfcfe;--overview-ink:#172033;--overview-muted:#5a677d;
  --overview-rule:#dce3ee;--overview-accent:#f2f5fa;
  --overview-profit:#c82538;--overview-loss:#0f766e;
  --overview-border:1px solid #c9d5e8;--overview-shadow:0 1px 2px rgba(23,32,51,.07),0 10px 24px -16px rgba(36,99,235,.22);
  --ctrl-border:1px solid #c4d0e2;--ctrl-divider:0;--ctrl-shadow:inset 0 1px 2px rgba(23,32,51,.08);
  --ctrl-active-bg:#2463eb;--ctrl-active-ink:#f8faff;
  --cal-cell-border-r:1px solid #e3e9f2;--cal-cell-border-b:1px solid #e3e9f2;
  --cal-grid-top:1px solid #b8c4d9;--cal-grid-left:1px solid #e3e9f2;
  --cal-active-shadow:inset 0 0 0 2px #2463eb;
  --alloc-bar-border:1px solid #b8c4d9;--alloc-seg-gap:2px;--alloc-group-border:1px solid #d5deeb;
  --table-head-rule:2px solid #182032;--table-top-rule:1px solid #d5deeb;
  --rank-zero:#182032;--rank-row-rule:1px solid #e6ecf5;--ht-row-rule:1px solid #e6ecf5;
  --ht-detail-rule:1px solid #2463eb;--ht-pic-border:1px solid #b8c4d9;
  --dialog-border:1px solid #b8c4d9;--dialog-shadow:0 12px 32px rgba(23,32,51,.14);--shadow-popover:0 10px 28px rgba(23,32,51,.14);
  --chart-square:1;
}
:root[data-theme="cobalt"] .section{border-radius:16px 4px 16px 4px;}
@supports(corner-shape:bevel){
  :root[data-theme="cobalt"] .section{corner-shape:bevel round bevel round;}
  :root[data-theme="cobalt"] .section-head .idx,:root[data-theme="cobalt"] .line-legend button{corner-shape:bevel round bevel round;}
}
:root[data-theme="cobalt"] #section-overview{
  border-left:3px solid var(--accent)!important;
  background-image:radial-gradient(rgba(36,99,235,.16) 1px,transparent 1px)!important;
  background-size:12px 12px!important;
  background-color:var(--plate)!important;
}
:root[data-theme="cobalt"] .section-head{position:relative;}
:root[data-theme="cobalt"] .section-head::after{content:"";position:absolute;left:0;bottom:-1px;width:44px;height:2px;background:var(--accent);}
:root[data-theme="cobalt"] .section-head .idx,
:root[data-theme="cobalt"] #section-overview .section-head .idx{background:#182032;color:#f2f5fa;border-radius:6px 2px 6px 2px;font-weight:600;}
:root[data-theme="cobalt"] .line-range-group,
:root[data-theme="cobalt"] .cal-toggles{padding:3px;gap:4px;border-radius:8px;background:var(--paper-3);}
:root[data-theme="cobalt"] .line-range-pill,
:root[data-theme="cobalt"] .cal-toggle-pill{top:3px;bottom:3px;border-radius:5px;box-shadow:0 2px 0 0 var(--accent-edge),0 4px 8px -4px rgba(30,66,163,.45),inset 0 1px 0 rgba(255,255,255,.25);}
:root[data-theme="cobalt"] .line-range-btn,
:root[data-theme="cobalt"] .cal-btn,
:root[data-theme="cobalt"] .cal-metric-btn{border-radius:5px;}
:root[data-theme="cobalt"] .line-legend button,
:root[data-theme="cobalt"] .line-reset-btn,
:root[data-theme="cobalt"] .save-btn{
  background:var(--key-face);border:1px solid var(--rule-strong);border-radius:8px 3px 8px 3px;
  box-shadow:0 3px 0 0 var(--key-edge),0 5px 8px -4px rgba(23,32,51,.2),inset 0 1px 0 rgba(255,255,255,.9);
  transition:transform var(--dur-micro) var(--ease-out),box-shadow var(--dur-micro) var(--ease-out),background-color var(--dur-micro) var(--ease-out);
}
:root[data-theme="cobalt"] .line-legend button:hover,
:root[data-theme="cobalt"] .line-reset-btn:hover,
:root[data-theme="cobalt"] .save-btn:hover{transform:translateY(-1px);background:#ffffff;color:var(--ink);}
:root[data-theme="cobalt"] .line-legend button:active,
:root[data-theme="cobalt"] .line-reset-btn:active,
:root[data-theme="cobalt"] .save-btn:active{transform:translateY(2px);box-shadow:inset 0 1px 2px rgba(23,32,51,.16);}
:root[data-theme="cobalt"] .line-legend button[aria-pressed="false"]{box-shadow:none;background:var(--paper-2);}

/* ── New Theme 7: furrow (田野手账 · 方格笔记本与模压橘标) ── */
:root[data-theme="furrow"]{
  --paper:#f4f0e7;--paper-2:#ece7db;--paper-3:#e0d9ca;--plate:#fdfcf9;
  --paper-hover:#efeae0;--paper-row-hover:#f7f4ed;--paper-active:#fae8d6;
  --surface-elevated:#fdfcf9;--surface-control:#ebe5d8;
  --ink:#1b1916;--ink-2:#38332d;--ink-3:#625a50;--ink-meta:#625a50;--ink-disabled:#9a9286;
  --ink-rule-on-dark:#3a352f;--ink-muted-on-dark:#b8b0a3;
  --rule:#ded7c8;--rule-strong:#1b1916;--grid-line:#ebe5d9;--grid-zero:#8c8376;--cal-rule:#e3dccf;
  --accent:#eb7e24;--accent-soft:#fae8d6;--accent-on-ink:#eb7e24;--accent-ink:#1b1916;--focus-ring:#c85f0e;
  --accent-edge:#b95c10;--profit:#b83724;--loss:#287349;--profit-on-ink:#b83724;--loss-on-ink:#287349;--asset-line:#554f47;--ht-neutral-color:#625a50;
  --chart-pill-bg:#1b1916;--chart-pill-ink:#fdfcf9;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:10px;--ctrl-radius:6px;--marker-radius:50%;
  --card-border:0;--card-border-top:0;
  --card-shadow:0 1px 2px rgba(27,25,22,.08),0 14px 28px -18px rgba(27,25,22,.28);
  --card-gap:22px;--card-gap-m:18px;
  --head-border:1px solid #1b1916;--idx-border:1px solid #c56212;--idx-pad:2px 7px;
  --overview-bg:#fdfcf9;--overview-ink:#1b1916;--overview-muted:#5c544b;
  --overview-rule:rgba(27,25,22,.16);--overview-accent:#1b1916;
  --overview-profit:#b83724;--overview-loss:#287349;
  --overview-border:1px solid #1b1916;
  --overview-shadow:inset 0 6px 0 0 #eb7e24,0 1px 1px rgba(27,25,22,.1),0 20px 36px -18px rgba(27,25,22,.34);
  --ctrl-border:1px solid #cfc7b6;--ctrl-divider:0;--ctrl-shadow:inset 0 1px 0 rgba(255,255,255,.7),0 1px 2px rgba(27,25,22,.08);
  --ctrl-active-bg:#eb7e24;--ctrl-active-ink:#1b1916;
  --cal-cell-border-r:1px solid #e5dfd2;--cal-cell-border-b:1px solid #e5dfd2;
  --cal-grid-top:1px solid #1b1916;--cal-grid-left:1px solid #e5dfd2;
  --cal-active-shadow:inset 0 0 0 2px #eb7e24;
  --alloc-bar-border:1px solid rgba(27,25,22,.22);--alloc-seg-gap:2px;--alloc-group-border:1px solid #ded7c8;
  --table-head-rule:2px solid #1b1916;--table-top-rule:1px solid #ded7c8;
  --rank-zero:#1b1916;--rank-row-rule:1px solid #e7e1d5;--ht-row-rule:1px solid #e7e1d5;
  --ht-detail-rule:1px solid #1b1916;--ht-pic-border:1px solid #1b1916;
  --dialog-border:1px solid #1b1916;--dialog-shadow:0 18px 40px rgba(27,25,22,.2);--shadow-popover:0 12px 28px rgba(27,25,22,.18);
  --chart-square:0;
}
:root[data-theme="furrow"] #section-overview{
  border-radius:14px;
  padding-top:26px!important;
  background-color:var(--plate)!important;
  background-image:linear-gradient(rgba(27,25,22,.045) 1px,transparent 1px),linear-gradient(90deg,rgba(27,25,22,.045) 1px,transparent 1px)!important;
  background-size:10px 10px!important;
}
:root[data-theme="furrow"] .section-head .idx,
:root[data-theme="furrow"] #section-overview .section-head .idx{
  background:var(--accent);color:var(--accent-ink);border-color:var(--accent-edge);
  border-radius:4px;font-weight:700;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.32);
}
:root[data-theme="furrow"] .page-toc-list a:hover,
:root[data-theme="furrow"] .page-toc-list a:focus-visible,
:root[data-theme="furrow"] .rank-row[data-selected="true"]>span:first-child{color:var(--ink);}
:root[data-theme="furrow"] .line-range-group,
:root[data-theme="furrow"] .cal-toggles{padding:2px;gap:2px;background:var(--paper-2);border-radius:7px;}
:root[data-theme="furrow"] .line-range-pill,
:root[data-theme="furrow"] .cal-toggle-pill{
  top:2px;bottom:2px;border-radius:5px;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.35),inset 0 -1px 0 rgba(27,25,22,.18);
}
:root[data-theme="furrow"] .line-legend button,
:root[data-theme="furrow"] .line-reset-btn,
:root[data-theme="furrow"] .save-btn{
  border-radius:6px;background:var(--plate);border:1px solid #cfc7b6;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.8),inset 0 -1px 0 rgba(27,25,22,.08),0 1px 2px rgba(27,25,22,.08);
}
:root[data-theme="furrow"] .line-legend button:hover,
:root[data-theme="furrow"] .line-reset-btn:hover,
:root[data-theme="furrow"] .save-btn:hover{background:var(--accent-soft);color:var(--ink);border-color:var(--accent-edge);}

/* ── New Theme 8: pure_ledger (机构年报 · 零框顶线与下划线标签) ── */
:root[data-theme="pure_ledger"]{
  --paper:#ffffff;--paper-2:#f5f6f8;--paper-3:#e9ecf0;--plate:#ffffff;
  --paper-hover:#f5f6f8;--paper-row-hover:#f8f9fb;--paper-active:#eff6ff;
  --surface-elevated:#ffffff;--surface-control:transparent;
  --ink:#111111;--ink-2:#3c424c;--ink-3:#667085;--ink-meta:#667085;--ink-disabled:#98a2b3;
  --rule:#e5e7eb;--rule-strong:#111111;--grid-line:#eef0f3;--grid-zero:#b8c0cc;--cal-rule:#eceef2;
  --accent:#1d4ed8;--accent-soft:#eff6ff;--accent-on-ink:#1d4ed8;--accent-ink:#ffffff;--focus-ring:#1d4ed8;
  --profit:#b91c1c;--loss:#15803d;--asset-line:#4b5563;--ht-neutral-color:#667085;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:0px;--ctrl-radius:0px;--marker-radius:50%;
  --card-border:0;--card-border-top:2px solid #111111;--card-shadow:none;
  --card-gap:40px;--card-gap-m:28px;
  --head-border:0;--head-mb:16px;--idx-border:0;--idx-pad:0;
  --overview-bg:#ffffff;--overview-ink:#111111;--overview-muted:#667085;
  --overview-rule:#e5e7eb;--overview-accent:#1d4ed8;
  --overview-profit:#b91c1c;--overview-loss:#15803d;
  --overview-border:0;--overview-shadow:none;
  --ctrl-border:0;--ctrl-divider:0;--ctrl-shadow:none;
  --ctrl-active-bg:#1d4ed8;--ctrl-active-ink:#1d4ed8;
  --cal-cell-border-r:0;--cal-cell-border-b:1px solid #eceef2;--cal-grid-top:2px solid #111111;--cal-grid-left:0;
  --cal-active-shadow:inset 0 -2px 0 0 #1d4ed8;
  --alloc-bar-border:0;--alloc-seg-gap:4px;--alloc-group-border:0;
  --table-head-rule:2px solid #111111;--table-top-rule:0;
  --rank-zero:#d1d5db;--rank-row-rule:1px solid #f0f2f5;--ht-row-rule:1px solid #eceef2;
  --ht-detail-rule:1px solid #1d4ed8;--ht-pic-border:1px solid #d1d5db;
  --dialog-border:1px solid #d1d5db;--dialog-shadow:0 12px 32px rgba(17,17,17,.1);--shadow-popover:0 8px 24px rgba(17,17,17,.08);
  --chart-square:0;
}
:root[data-theme="pure_ledger"] .section,
:root[data-theme="pure_ledger"] #section-overview{
  padding-left:0!important;padding-right:0!important;
  border-top:2px solid #111111!important;
  padding-top:18px!important;
}
:root[data-theme="pure_ledger"] .section-head{padding-bottom:6px;align-items:baseline;}
:root[data-theme="pure_ledger"] .section-head .idx{font-size:13px;font-weight:700;letter-spacing:.02em;}
:root[data-theme="pure_ledger"] .section-head h2{font-size:21px;letter-spacing:-.03em;}
:root[data-theme="pure_ledger"] #section-overview .cell .val{font-size:34px;font-weight:600;letter-spacing:-.04em;}
:root[data-theme="pure_ledger"] .line-range-group,
:root[data-theme="pure_ledger"] .cal-toggles{border-bottom:1px solid #e5e7eb;background:transparent;}
:root[data-theme="pure_ledger"] .line-range-pill,
:root[data-theme="pure_ledger"] .cal-toggle-pill{top:auto;bottom:-1px;height:2px;border-radius:0;background:var(--accent);}
:root[data-theme="pure_ledger"] .line-range-btn[aria-pressed="true"],
:root[data-theme="pure_ledger"] .cal-toggles.has-pill .cal-btn.active,
:root[data-theme="pure_ledger"] .cal-toggles.has-pill .cal-metric-btn.active{color:var(--accent);background:transparent;}
:root[data-theme="pure_ledger"] .line-legend button{border:0;border-bottom:2px solid transparent;padding:4px 8px;background:transparent;}
:root[data-theme="pure_ledger"] .line-legend button:hover{background:var(--paper-2);border-bottom-color:var(--rule-strong);}
:root[data-theme="pure_ledger"] .line-legend button[aria-pressed="true"]{border-bottom-color:var(--ink);}
:root[data-theme="pure_ledger"] .line-reset-btn{border:0;border-bottom:1px solid var(--ink);padding:4px 2px;background:transparent;}
:root[data-theme="pure_ledger"] .line-reset-btn:hover{background:transparent;color:var(--accent);border-bottom-color:var(--accent);}

/* ── New Theme 9: sticker_pop (贴纸波普 · 无外框炭黑底 + 撞色斜贴纸) ── */
:root[data-theme="sticker_pop"]{
  --paper:#1f1f1f;--paper-2:#292929;--paper-3:#363636;--plate:#252525;
  --paper-hover:#2e2e2e;--paper-row-hover:#2a2a2a;--paper-active:#3d2f38;
  --surface-elevated:#2c2c2c;--surface-control:#ffffff;
  --ink:#e5e0d5;--ink-2:#c7c1b6;--ink-3:#9c968b;--ink-meta:#9c968b;--ink-disabled:#66625c;
  --ink-rule-on-dark:#363636;--ink-muted-on-dark:#9c968b;
  --rule:#353535;--rule-strong:#54504a;--grid-line:#303030;--grid-zero:#706b62;--cal-rule:#333333;
  --accent:#ffa8d6;--accent-soft:#3d2f38;--accent-on-ink:#ffa8d6;--accent-ink:#161616;--focus-ring:#ffa8d6;
  --chart-pill-bg:#ffa8d6;--chart-pill-ink:#161616;
  --sticker-putty:#d7d2c6;--sticker-coral:#ff6442;--sticker-pink:#ffa8d6;--sticker-mint:#6ef08d;--sticker-blue:#5b8eff;--sticker-ink:#161616;
  --sticker-bar-bg:#ffffff;--sticker-bar-ink:#191919;--sticker-bar-muted:#555555;--sticker-bar-border:0;
  --sticker-bar-chip-bg:#191919;--sticker-bar-chip-ink:#ffffff;--sticker-bar-icon-border:#191919;
  --sticker-toggle-bg:#ffffff;--sticker-toggle-border:0;--sticker-toggle-ink:#191919;--sticker-toggle-active-bg:#191919;--sticker-toggle-active-ink:#ffffff;
  --sticker-reset-bg:#ffffff;--sticker-reset-ink:#191919;--sticker-reset-border:0;
  --sticker-leg-bg:#2c2c2c;--sticker-leg-border:#444444;--sticker-leg-ink:#e5e0d5;--sticker-leg-on-bg:#191919;--sticker-leg-on-border:#d7d2c6;--sticker-leg-on-ink:#ffffff;
  --sticker-nav-bg:#2c2c2c;--sticker-nav-border:#444444;--sticker-nav-ink:#e5e0d5;
  --profit:#ff6442;--loss:#6ef08d;--profit-on-ink:#ff6442;--loss-on-ink:#6ef08d;--asset-line:#d7d2c6;--ht-neutral-color:#9c968b;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:8px;--ctrl-radius:5px;--marker-radius:0px;
  --card-border:1px solid #333333;--card-border-top:1px solid #333333;--card-shadow:none;
  --card-gap:22px;--card-gap-m:18px;
  --head-border:1px solid #353535;--idx-border:0;--idx-pad:3px 9px;
  --overview-bg:transparent;--overview-ink:#e5e0d5;--overview-muted:#555555;
  --overview-rule:#2f2f2f;--overview-accent:#191919;
  --overview-profit:#161616;--overview-loss:#161616;
  --overview-border:0;--overview-shadow:none;
  --ctrl-border:1px solid #161616;--ctrl-divider:0;--ctrl-shadow:none;
  --ctrl-active-bg:#191919;--ctrl-active-ink:#ffffff;
  --cal-cell-border-r:1px solid #323232;--cal-cell-border-b:1px solid #323232;
  --cal-grid-top:1px solid #484848;--cal-grid-left:1px solid #323232;
  --cal-active-shadow:inset 0 0 0 2px #ffa8d6;
  --alloc-bar-border:1px solid #161616;--alloc-seg-gap:2px;--alloc-group-border:1px solid #353535;
  --table-head-rule:1px solid #54504a;--table-top-rule:1px solid #353535;
  --rank-zero:#5c5852;--rank-row-rule:1px solid #323232;--ht-row-rule:1px solid #323232;
  --ht-detail-rule:1px solid #ffa8d6;--ht-pic-border:0;
  --dialog-border:1px solid #54504a;--dialog-shadow:0 16px 40px rgba(0,0,0,.48);--shadow-popover:0 12px 32px rgba(0,0,0,.48);
  --backdrop-dim:rgba(20,20,20,.68);--backdrop-dark:rgba(12,12,12,.88);
  --chart-square:1;
}

/* ── New Theme 10: sticker_light (贴纸波普 · 纯白底 + 浅色顶条 + 撞色斜贴纸) ── */
:root[data-theme="sticker_light"]{
  --paper:#ffffff;--paper-2:#f4f3ef;--paper-3:#e7e5df;--plate:#fafafa;
  --paper-hover:#f1f0ec;--paper-row-hover:#f5f4f0;--paper-active:#f5f5f3;
  --surface-elevated:#ffffff;--surface-control:#ffffff;
  --ink:#191919;--ink-2:#3c3b38;--ink-3:#686660;--ink-meta:#686660;--ink-disabled:#9a9790;
  --ink-rule-on-dark:#3a3a3a;--ink-muted-on-dark:#b8b4ac;
  --rule:#e4e2dc;--rule-strong:#191919;--grid-line:#eceae4;--grid-zero:#b0aca4;--cal-rule:#e8e6e0;
  --accent:#ffa8d6;--accent-soft:#f5f5f3;--accent-on-ink:#ffa8d6;--accent-ink:#161616;--focus-ring:#191919;
  --chart-pill-bg:#191919;--chart-pill-ink:#ffa8d6;
  --sticker-putty:#d7d2c6;--sticker-coral:#ff6442;--sticker-pink:#ffa8d6;--sticker-mint:#6ef08d;--sticker-blue:#5b8eff;--sticker-ink:#161616;
  --sticker-bar-bg:#fafafa;--sticker-bar-ink:#191919;--sticker-bar-muted:#686660;--sticker-bar-border:1px solid #e4e2dc;
  --sticker-bar-chip-bg:#ffa8d6;--sticker-bar-chip-ink:#161616;--sticker-bar-icon-border:#d4d2cc;
  --sticker-toggle-bg:#ffffff;--sticker-toggle-border:1px solid #191919;--sticker-toggle-ink:#191919;--sticker-toggle-active-bg:#191919;--sticker-toggle-active-ink:#ffffff;
  --sticker-reset-bg:#ffffff;--sticker-reset-ink:#191919;--sticker-reset-border:1px solid #191919;
  --sticker-leg-bg:#ffffff;--sticker-leg-border:#d4d2cc;--sticker-leg-ink:#191919;--sticker-leg-on-bg:#191919;--sticker-leg-on-border:#191919;--sticker-leg-on-ink:#ffffff;
  --sticker-nav-bg:#ffffff;--sticker-nav-border:#191919;--sticker-nav-ink:#191919;
  --profit:#d94022;--loss:#137a45;--profit-on-ink:#d94022;--loss-on-ink:#137a45;--asset-line:#4b4a46;--ht-neutral-color:#686660;
  --page-pad-extra-r:0px;--page-pad-extra-b:0px;--page-pad-extra-r-m:0px;--page-pad-extra-b-m:0px;
  --card-radius:8px;--ctrl-radius:5px;--marker-radius:0px;
  --card-border:1px solid #e4e2dc;--card-border-top:1px solid #e4e2dc;--card-shadow:none;
  --card-gap:22px;--card-gap-m:18px;
  --head-border:1px solid #e4e2dc;--idx-border:0;--idx-pad:3px 9px;
  --overview-bg:transparent;--overview-ink:#191919;--overview-muted:#686660;
  --overview-rule:#e4e2dc;--overview-accent:#161616;
  --overview-profit:#161616;--overview-loss:#161616;
  --overview-border:0;--overview-shadow:none;
  --ctrl-border:1px solid #191919;--ctrl-divider:0;--ctrl-shadow:none;
  --ctrl-active-bg:#191919;--ctrl-active-ink:#ffffff;
  --cal-cell-border-r:1px solid #eceae4;--cal-cell-border-b:1px solid #eceae4;
  --cal-grid-top:1px solid #191919;--cal-grid-left:1px solid #eceae4;
  --cal-active-shadow:inset 0 0 0 2px #191919;
  --alloc-bar-border:1px solid #191919;--alloc-seg-gap:2px;--alloc-group-border:1px solid #e4e2dc;
  --table-head-rule:1px solid #191919;--table-top-rule:1px solid #e4e2dc;
  --rank-zero:#191919;--rank-row-rule:1px solid #eceae4;--ht-row-rule:1px solid #eceae4;
  --ht-detail-rule:1px solid #191919;--ht-pic-border:0;
  --dialog-border:1px solid #191919;--dialog-shadow:0 12px 32px rgba(25,25,25,.12);--shadow-popover:0 10px 26px rgba(25,25,25,.12);
  --backdrop-dim:rgba(25,25,25,.42);--backdrop-dark:rgba(16,16,16,.84);
  --chart-square:1;
}

/* ── Shared Sticker Structural Rules (sticker_pop & sticker_light) ── */
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #page{overflow:visible;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview{
  padding:0!important;background:transparent!important;border:0!important;box-shadow:none!important;overflow:visible!important;
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #page>#section-overview>.section-head{
  margin-left:0;margin-right:0;
  background:var(--sticker-bar-bg);color:var(--sticker-bar-ink);border:var(--sticker-bar-border);border-radius:6px;
  padding:8px 12px;margin-bottom:20px;flex-wrap:nowrap;
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #page>#section-overview>:not(.section-head){
  margin-inline:0;width:100%;
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .section-head h2{color:var(--sticker-bar-ink);font-weight:700;letter-spacing:-.02em;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .section-head .idx{
  background:var(--sticker-bar-chip-bg);color:var(--sticker-bar-chip-ink);border-radius:4px;transform:none;padding:3px 9px;
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .report-timestamp{color:var(--sticker-bar-muted);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .page-toc-toggle{
  background:var(--sticker-bar-bg);color:var(--sticker-bar-ink);border:1px solid var(--sticker-bar-icon-border);border-radius:4px;width:32px;height:32px;
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .page-toc-toggle:hover{background:var(--sticker-bar-chip-bg);color:var(--sticker-bar-chip-ink);border-color:var(--sticker-bar-chip-bg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .strip{
  padding:6px 0 12px;gap:14px;
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell+.cell,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(even){
  border:0!important;padding:14px 16px!important;border-radius:6px;
  color:var(--sticker-ink);
  transition:transform var(--dur-short) var(--ease-out);
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(1){background:var(--sticker-putty);transform:rotate(-1.4deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(2){background:var(--sticker-coral);transform:rotate(1.2deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(3){background:var(--sticker-pink);transform:rotate(-1deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(4){background:var(--sticker-mint);transform:rotate(1.5deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:hover{transform:rotate(0deg) translateY(-2px);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell .num{color:rgba(22,22,22,.72);font-weight:600;font-size:12px;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell .val,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell .val.up,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell .val.down{color:var(--sticker-ink)!important;font-weight:700;letter-spacing:-.035em;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section-head .idx{
  color:var(--sticker-ink);border-radius:5px;font-weight:700;display:inline-block;
  transform:rotate(-2deg);transition:transform var(--dur-micro) var(--ease-out);
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section-head:hover .idx{transform:rotate(0deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="summary"] .section-head .idx{background:var(--sticker-blue);transform:rotate(-2deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="position"] .section-head .idx{background:var(--sticker-mint);transform:rotate(1.8deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="allocation"] .section-head .idx{background:var(--sticker-pink);transform:rotate(-1.6deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="ranking"] .section-head .idx{background:var(--sticker-coral);transform:rotate(2deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="calendar"] .section-head .idx{background:var(--sticker-putty);transform:rotate(-1.5deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="holdings"] .section-head .idx{background:var(--sticker-blue);transform:rotate(1.4deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="timeline"] .section-head .idx{background:var(--sticker-pink);transform:rotate(-2deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="annual_returns"] .section-head .idx{background:var(--sticker-blue);transform:rotate(1.6deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="drawdown"] .section-head .idx{background:var(--sticker-coral);transform:rotate(-1.6deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="stats"] .section-head .idx{background:var(--sticker-putty);transform:rotate(1.5deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section[data-section="closed"] .section-head .idx{background:var(--sticker-pink);transform:rotate(-1.4deg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-range-group,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-toggles{
  background:var(--sticker-toggle-bg);border:var(--sticker-toggle-border);border-radius:6px;padding:3px;gap:2px;
}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-range-pill,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-toggle-pill{top:3px;bottom:3px;border-radius:4px;background:var(--sticker-toggle-active-bg);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-range-btn,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-btn,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-metric-btn{color:var(--sticker-toggle-ink);border-radius:4px;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-range-btn:hover,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-btn:hover,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-metric-btn:hover{color:var(--sticker-toggle-ink);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-btn.active,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-metric-btn.active,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-btn.active:hover,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-metric-btn.active:hover,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-range-btn[aria-pressed="true"],
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-range-btn[aria-pressed="true"]:hover,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-toggles.has-pill .cal-btn.active,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-toggles.has-pill .cal-metric-btn.active{color:var(--sticker-toggle-active-ink);background:transparent;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-toggles:not(.has-pill) .cal-btn.active,
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-toggles:not(.has-pill) .cal-metric-btn.active{background:var(--sticker-toggle-active-bg);color:var(--sticker-toggle-active-ink);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-reset-btn{background:var(--sticker-reset-bg);color:var(--sticker-reset-ink);border:var(--sticker-reset-border);border-radius:5px;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-reset-btn:hover{background:var(--sticker-pink);color:#161616;border-color:var(--sticker-pink);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-legend button{background:var(--sticker-leg-bg);border-color:var(--sticker-leg-border);color:var(--sticker-leg-ink);border-radius:5px;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .line-legend button[aria-pressed="true"]{background:var(--sticker-leg-on-bg);border-color:var(--sticker-leg-on-border);color:var(--sticker-leg-on-ink);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .ht-pic-btn{background:var(--sticker-putty);color:var(--sticker-ink);border-radius:4px;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-nav-btn{background:var(--sticker-nav-bg);border:1px solid var(--sticker-nav-border);color:var(--sticker-nav-ink);border-radius:5px;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .cal-nav-btn:hover{background:var(--sticker-pink);color:#161616;border-color:var(--sticker-pink);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #page>.section:not(#section-overview)>.section-head{padding-bottom:8px;margin-bottom:0;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #page>.section:not(#section-overview)>:not(.section-head){padding-top:8px;margin-top:0;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #page>.section:not(#section-overview):is([data-section="holdings"],[data-section="annual_returns"])>.section-head{border-bottom:0;padding-bottom:0;margin-bottom:8px;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #page>.section:not(#section-overview):is([data-section="holdings"],[data-section="annual_returns"])>:not(.section-head){padding-top:0;margin-top:0;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .bar{border-radius:6px;overflow:hidden;border:1px solid var(--sticker-ink);gap:0;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-segments{border-right:2px solid var(--sticker-ink);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-segments:last-child{border-right:0;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .swatch{border-radius:3px;border:1px solid rgba(22,22,22,.22);}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-segments .segment:nth-of-type(5n+1),
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-list .entry:nth-of-type(5n+1) .swatch{background:var(--sticker-putty)!important;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-segments .segment:nth-of-type(5n+2),
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-list .entry:nth-of-type(5n+2) .swatch{background:var(--sticker-coral)!important;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-segments .segment:nth-of-type(5n+3),
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-list .entry:nth-of-type(5n+3) .swatch{background:var(--sticker-pink)!important;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-segments .segment:nth-of-type(5n+4),
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-list .entry:nth-of-type(5n+4) .swatch{background:var(--sticker-mint)!important;}
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-segments .segment:nth-of-type(5n+5),
:root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #portfolioAllocation .market-list .entry:nth-of-type(5n+5) .swatch{background:var(--sticker-blue)!important;}
:root[data-theme="sticker_pop"] .rank-row[data-selected="true"]>span:first-child{color:var(--sticker-pink);}
:root[data-theme="sticker_light"] .rank-row[data-selected="true"]>span:first-child{color:#191919;}
:root[data-theme="sticker_light"] #portfolioAllocation .entry[aria-pressed="true"] .name{color:#191919;}
:root[data-theme="sticker_light"] .section-head .idx,
:root[data-theme="sticker_light"] #section-overview .section-head .idx{display:none;}
:root[data-theme="sticker_light"] .ht-row[aria-pressed="true"],
:root[data-theme="sticker_light"] .ht-row[data-linked="true"],
:root[data-theme="sticker_light"] .ht-scroll .ht-row[aria-pressed="true"] .ht-name,
:root[data-theme="sticker_light"] .ht-scroll .ht-row[data-linked="true"] .ht-name{background:#f5f5f3!important;color:var(--ink)!important;text-decoration:none;}
:root[data-theme="sticker_light"] .ht-row:hover,
:root[data-theme="sticker_light"] .ht-scroll .ht-row:hover .ht-name{background:#f5f5f3;}
:root[data-theme="sticker_light"] #holdingsTable tbody tr:hover,
:root[data-theme="sticker_light"] #holdingsTable tbody tr:hover td.name{background:#f5f5f3;}
:root[data-theme="sticker_light"] .page-toc-list a:hover,
:root[data-theme="sticker_light"] .page-toc-list a:focus-visible{color:#191919;}
@media(max-width:600px){
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview>.section-head{padding:7px 9px;gap:6px;margin-bottom:14px;flex-wrap:nowrap;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .section-head .idx{flex-shrink:0;padding:2px 6px;font-size:11px;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .section-head h2{font-size:15px;white-space:nowrap;flex-shrink:0;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .report-timestamp{font-size:9.5px;min-width:0;overflow:hidden;text-overflow:ellipsis;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .page-toc{flex-shrink:0;gap:3px;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .page-toc-toggle{width:28px;height:28px;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .strip{padding:4px 0 10px;gap:12px 10px;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(1){transform:rotate(-.9deg);}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(2){transform:rotate(.8deg);}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(3){transform:rotate(-.7deg);}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell:nth-child(4){transform:rotate(.9deg);}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell .val{font-size:22px;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #annualReturnsTable{font-size:10px;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #annualReturnsTable th,
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #annualReturnsTable td{padding-left:2px;padding-right:2px;}
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .table-scroll{padding-right:2px;}
}
@media(prefers-reduced-motion:reduce){
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) #section-overview .cell,
  :root:is([data-theme="sticker_pop"],[data-theme="sticker_light"]) .section-head .idx{transition:none;}
}
*{margin:0;padding:0;box-sizing:border-box;}
html,body{background-color:var(--paper);background-image:var(--bg-image);background-size:var(--bg-size);}
html,body{width:100%;overflow-x:hidden;overscroll-behavior-x:none;}
@supports(overflow:clip){html,body{overflow-x:clip;}}
:where(a,button,input,select,summary,[tabindex]):focus-visible{outline:2px solid var(--focus-ring);outline-offset:2px;}
::selection{background:var(--accent-soft);color:var(--ink);}
.table-scroll,.timeline-card{overscroll-behavior-x:contain;max-width:100%;}
.chart-card{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;}
body{
  font-family:var(--font-sans);
  color:var(--ink);
  line-height:1.5;
  font-feature-settings:"tnum" 1;
  -webkit-font-smoothing:antialiased;
  padding:var(--pad);
  max-width:__DESKTOP_PAGE_WIDTH__px;
  margin:0 auto;
  touch-action:manipulation;
}
.up{color:var(--profit);}
.down{color:var(--loss);}

/* ── Masthead & Controls ── */
.masthead{margin-bottom:24px;}
.save-btn{border:var(--ctrl-border);background:var(--plate);color:var(--ink);padding:8px 14px;border-radius:var(--ctrl-radius);font-size:12px;font-weight:600;font-family:inherit;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.save-btn:hover{background:var(--ink);color:var(--plate);}
.save-btn:active{transform:translateY(1px);}

/* ── Section Ledger Plates ── */
.section{margin-bottom:var(--card-gap);min-width:0;max-width:100%;}
#page{width:100%;max-width:100%;min-width:0;overflow-x:clip;padding:0 var(--page-pad-extra-r) var(--page-pad-extra-b) 0;}
#page>.section:not(.section-export-mode){overflow-x:clip;}
.section-head{display:flex;align-items:center;gap:var(--head-gap);padding-bottom:var(--head-pad-b);margin-bottom:var(--head-mb);border-bottom:var(--head-border);}
.section-head .idx{font-family:var(--font-outlier);font-size:12px;font-weight:700;color:var(--accent);font-variant-numeric:tabular-nums;padding:var(--idx-pad);border:var(--idx-border);line-height:1.2;}
.section-head h2{font-family:var(--font-head);font-size:19px;font-weight:700;letter-spacing:-.025em;line-height:1.1;text-wrap:balance;}

/* ── Overview Band (token-driven across all themes) ── */
#section-overview{background:var(--overview-bg)!important;color:var(--overview-ink)!important;border:var(--overview-border)!important;box-shadow:var(--overview-shadow)!important;--profit:var(--overview-profit);--loss:var(--overview-loss);}
#section-overview>.section-head{border-bottom-color:var(--overview-rule);}
#section-overview .section-head .idx{color:var(--overview-accent);border-color:var(--overview-accent);}
#section-overview .section-head h2{color:var(--overview-ink);}
#section-overview .report-timestamp{color:var(--overview-muted);}
#section-overview .page-toc-toggle{color:var(--overview-ink);border:1px solid transparent;}
#section-overview .page-toc-toggle:hover{background:rgba(127,127,127,.18);border-color:var(--overview-rule);color:var(--overview-ink);}
#section-overview .cell .num{color:var(--overview-muted);}
#section-overview .cell .val{color:var(--overview-ink);}
#section-overview .cell .val.up{color:var(--overview-profit);}
#section-overview .cell .val.down{color:var(--overview-loss);}
#section-overview .cell+.cell{border-left:1px solid var(--overview-rule);padding-left:20px;}

/* ── TOC & Dialog ── */
.page-toc{position:relative;margin-left:auto;align-self:center;display:flex;align-items:center;gap:4px;}
body:not([data-money-visible="true"]) .money-value{display:none!important;}
.money-dialog{margin:auto;padding:24px;border:var(--dialog-border);border-radius:var(--card-radius);background:var(--plate);color:var(--ink);width:min(320px,calc(100% - 32px));box-shadow:var(--dialog-shadow);}
.money-dialog::backdrop{background:var(--backdrop-dim);}
.money-dialog form{display:grid;gap:12px;}
.money-dialog label{font-size:13px;font-weight:600;}
.money-dialog input{width:100%;font:inherit;font-size:16px;padding:10px;border:var(--rule-hair) solid var(--rule-strong);border-radius:var(--ctrl-radius);background:var(--plate);color:var(--ink);}
.money-dialog button{font:inherit;padding:10px 18px;border:var(--ctrl-border);border-radius:var(--ctrl-radius);background:var(--ink);color:var(--plate);font-weight:600;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.money-dialog button:hover{background:var(--ink-2);}
.money-dialog button:active{transform:translateY(1px);}
.money-dialog-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:4px;}
.money-dialog-actions button{min-height:42px;}
.money-dialog-actions button[type="button"]{background:var(--plate);color:var(--ink);}
.money-dialog-actions button[type="button"]:hover{background:var(--paper-hover);}
.page-toc-toggle{display:flex;align-items:center;justify-content:center;width:36px;height:36px;background:transparent;border:0;color:var(--ink-2);cursor:pointer;border-radius:var(--ctrl-radius);transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.page-toc-toggle svg{width:19px;height:19px;}
.page-toc-toggle:hover{background:var(--paper-hover);color:var(--ink);}
.page-toc-toggle:active{transform:translateY(1px);}
.page-toc-list{position:absolute;right:0;top:calc(100% + 10px);z-index:20;width:220px;max-width:calc(100vw - 64px);padding:4px;background:var(--surface-elevated);border:var(--dialog-border);border-radius:var(--ctrl-radius);box-shadow:var(--shadow-popover);transform-origin:top right;animation:panel-enter var(--dur-short) var(--ease-out);}
.page-toc-list[hidden]{display:none!important;}
.page-toc-list a{display:block;padding:9px 12px;color:var(--ink);font-size:13px;font-weight:500;text-decoration:none;border-radius:var(--ctrl-radius);transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.page-toc-list a:hover,.page-toc-list a:focus-visible{background:var(--accent-soft);color:var(--accent);}
@keyframes panel-enter{from{opacity:0;transform:translateY(-4px);}to{opacity:1;transform:translateY(0);}}
@keyframes fade-rise{from{opacity:0;transform:translateY(4px);}to{opacity:1;transform:translateY(0);}}
.section-export-mode .page-toc{display:none;}
.section-download-btn{width:28px;height:28px;display:inline-flex;align-items:center;justify-content:center;align-self:center;padding:0;border:1px solid var(--rule);border-radius:0;background:var(--plate);color:var(--ink-2);cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out),border-color var(--dur-micro) var(--ease-out);}
.section-download-btn:hover{background:var(--ink);border-color:var(--ink);color:var(--plate);}
.section-download-btn:active{transform:translateY(1px);}
.section-download-btn:focus-visible{outline:2px solid var(--focus-ring);outline-offset:2px;}
.section-download-btn:disabled{cursor:wait;}
.section-download-btn svg{width:15px;height:15px;display:block;}
.section.section-export-mode{max-width:none!important;background:var(--plate);box-shadow:none!important;}
.section.section-export-mode .section-head{flex-wrap:nowrap;gap:12px;}
.section.section-export-mode .section-head h2{font-size:19px;}
.section.section-export-mode .table-scroll,.section.section-export-mode .ht-scroll{overflow:visible!important;}
.section.section-export-mode .ht-name{position:static;}
.section.section-export-mode .line-ranges{display:none!important;}
.section:is([data-section="holdings"],[data-section="timeline"]) .section-head h2{touch-action:manipulation;user-select:none;-webkit-user-select:none;}
.section.section-export-mode table{width:100%;font-size:13px;}
.section.section-export-mode thead th{padding:12px 16px;font-size:11px;}
.section.section-export-mode tbody td{padding:11px 16px;}
.section.section-export-mode .chart-card{padding:24px;min-width:0;max-width:100%;}
.report-timestamp{font-family:var(--font-outlier);font-size:11px;color:var(--ink-meta);white-space:nowrap;}
.date-filter{display:grid;grid-template-columns:max-content max-content auto;align-items:center;gap:12px;margin-top:20px;}
.date-filter label{display:flex;align-items:center;gap:8px;min-width:0;font-size:12px;font-weight:500;color:var(--ink-2);white-space:nowrap;}
.date-filter input{font:inherit;border:0;color:var(--ink);min-width:0;}
.date-filter-status{grid-column:1/-1;grid-row:2;width:100%;color:var(--loss);font-size:12px;}
.date-filter-status:empty{display:none;}
.date-filter .save-btn{grid-column:3;grid-row:1;justify-self:start;white-space:nowrap;}
.strip,.stat-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px;}
.cell,.stat{min-width:0;}
.cell .num,.stat .l{font-size:11px;font-weight:500;color:var(--ink-3);}
.cell .val{font-size:30px;font-weight:700;letter-spacing:-.035em;margin-top:6px;font-variant-numeric:tabular-nums;line-height:1.1;}
.stat .v{font-size:21px;line-height:1.3;margin-top:6px;font-weight:700;overflow-wrap:anywhere;}
.stat .n{font-size:12px;color:var(--ink-2);line-height:1.5;margin-top:4px;overflow-wrap:anywhere;}

/* ── Chart card ── */
.chart-card{padding:20px 24px;min-width:0;max-width:100%;background:transparent;}
.section[data-section="summary"] > .chart-card,
.section[data-section="drawdown"] > .chart-card,
.section[data-section="position"] > .chart-card,
.section[data-section="ranking"] > .chart-card,
.section[data-section="closed"] > .chart-card{width:100%;padding-left:0;padding-right:0;}
.chart-canvas-wrap{position:relative;}
.line-plot{height:410px;}
.section[data-section="summary"] .line-plot{height:630px;}

/* ── Timeline (Architectural Square Bars) ── */
.timeline-card{background:var(--plate);overflow:visible;min-width:0;max-width:100%;}
.holding-timeline{--ht-profit:var(--profit);--ht-loss:var(--loss);--ht-neutral:var(--ht-neutral-color);}
.holding-timeline{
  --ht-axis-inset:126px;
  --ht-years-per-view:var(--ht-desktop-years);
  --ht-time-width:calc(max(0px, 100% - var(--ht-axis-inset)) * var(--ht-year-count) / var(--ht-years-per-view));
}
.ht-scroll{width:100%;overflow-x:auto;overscroll-behavior-x:contain;-webkit-overflow-scrolling:touch;scrollbar-width:none;}
.ht-scroll::-webkit-scrollbar{display:none;}
.ht-canvas{width:calc(var(--ht-export-time-width, var(--ht-time-width)) + var(--ht-axis-inset));}
.ht-scroll .ht-name{position:sticky;left:0;margin-bottom:5px;z-index:2;background:var(--plate);transition:background-color var(--dur-short) var(--ease-out),color var(--dur-short) var(--ease-out);}
.ht-scroll .ht-row:hover .ht-name{background:var(--paper-row-hover);}
.ht-scroll .ht-row[aria-pressed="true"] .ht-name,.ht-scroll .ht-row[data-linked="true"] .ht-name{background:var(--accent-soft)!important;color:var(--accent);}
@media(max-width:480px){.holding-timeline{--ht-axis-inset:110px;--ht-years-per-view:var(--ht-mobile-years);}}
.ht-scrollbar{display:block;width:100%;height:18px;-webkit-appearance:none;appearance:none;background:transparent;cursor:pointer;}
.ht-scrollbar[hidden],.section-export-mode .ht-scrollbar{display:none;}
.ht-scrollbar::-webkit-slider-runnable-track{height:4px;border-radius:0;background:var(--paper-2);border:1px solid var(--rule);}
.ht-scrollbar::-moz-range-track{height:4px;border-radius:0;background:var(--paper-2);border:1px solid var(--rule);}
.ht-scrollbar::-webkit-slider-thumb{-webkit-appearance:none;appearance:none;width:var(--ht-scroll-thumb);height:6px;margin-top:-2px;border:0;border-radius:0;background:var(--ink);}
.ht-scrollbar::-moz-range-thumb{width:var(--ht-scroll-thumb);height:6px;border:0;border-radius:0;background:var(--ink);}
.ht-profit{--ht-tone:var(--ht-profit);}
.ht-loss{--ht-tone:var(--ht-loss);}
.ht-neutral{--ht-tone:var(--ht-neutral);}
.ht-axis{position:relative;height:28px;margin-left:106px;margin-right:20px;color:var(--ink-3);font-family:var(--font-outlier);font-size:11px;}
.ht-axis span{position:absolute;transform:translateX(-50%);}
.ht-axis span:first-child{transform:none;}
.ht-axis span:last-child{transform:translateX(-100%);}
.ht-row{display:grid;grid-template-columns:74px minmax(0,1fr);gap:12px;align-items:center;width:100%;height:60px;border:0;border-bottom:var(--ht-row-rule);background:none;padding:0;text-align:left;font:inherit;cursor:pointer;border-radius:var(--ctrl-radius);transition:background-color var(--dur-short) var(--ease-out),opacity var(--dur-short) var(--ease-out);}
.ht-row:last-child{border-bottom:0;}
.ht-row:hover{background:var(--paper-row-hover);}
.ht-row[aria-pressed="true"]{background:var(--accent-soft);}
.ht-row[data-linked="true"]{background:var(--accent-soft);}
.ht-row[data-linked="true"] .ht-name{color:var(--accent);font-weight:700;text-decoration:underline;text-underline-offset:4px;text-decoration-thickness:2px;}
.ht-row[data-linked="true"] .ht-line::before,.ht-row[data-linked="true"] .ht-line::after{transform:scale(1.25);}
.ht-row[data-linked="dim"]{opacity:.36;}
.ht-name{font-size:13px;font-weight:600;color:var(--ink);white-space:nowrap;}
.ht-track{position:relative;height:56px;margin:0 20px;}
.ht-line{position:absolute;left:var(--ht-start);width:var(--ht-span);height:2px;top:37px;background:var(--ht-tone);}
.ht-line::before,.ht-line::after{content:"";position:absolute;top:-3px;width:8px;height:8px;border-radius:var(--marker-radius);background:var(--ht-tone);transition:transform var(--dur-short) var(--ease-out);}
.ht-line::before{left:0;}
.ht-line::after{right:0;}
.ht-row[aria-pressed="true"] .ht-line::before,.ht-row[aria-pressed="true"] .ht-line::after{transform:scale(1.25);}
.ht-line.ht-open::after{background:var(--plate);box-shadow:inset 0 0 0 2px var(--ht-tone);}
.ht-annual{position:absolute;left:calc(var(--ht-start) + var(--ht-span));top:14px;transform:translateX(-50%);color:var(--ht-tone);font-family:var(--font-outlier);font-size:12px;font-weight:600;white-space:nowrap;font-variant-numeric:tabular-nums;}
.ht-detail{margin-top:18px;padding-top:18px;border-top:var(--ht-detail-rule);min-height:120px;}
.ht-detail.is-entering{animation:fade-rise var(--dur-short) var(--ease-out);}
.ht-detail-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;font-size:12px;color:var(--ink-3);font-variant-numeric:tabular-nums;}
.ht-detail-head b{font-weight:700;font-size:18px;color:var(--ink);}
/* ai coding: 设置时间线备注的间距和字号并支持窄屏折行 2026/12/29: 11:34 */
.ht-detail-note{margin:6px 0 0;font-size:13px;line-height:1.5;color:var(--ink-2);white-space:pre-wrap;overflow-wrap:anywhere;}
.ht-picture-preview{display:inline-flex;align-items:center;justify-content:center;width:28px;height:24px;padding:2px;border:none;background:var(--plate);color:var(--ink);cursor:pointer;border-radius:var(--ctrl-radius);transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.ht-picture-preview:hover{background:var(--ink);color:var(--plate);}
.ht-picture-preview:active{transform:translateY(1px);}
.ht-picture-preview svg{display:block;width:20px;height:20px;}
.ht-picture-dialog{margin:auto;max-width:calc(100vw - 24px);max-height:calc(100dvh - 24px);padding:0;border:var(--dialog-border);border-radius:var(--card-radius);background:var(--plate);color:var(--ink);box-shadow:var(--dialog-shadow);animation:panel-enter var(--dur-short) var(--ease-out);}
.ht-picture-dialog::backdrop{background:var(--backdrop-dark);}
.ht-picture-dialog img{display:block;max-width:100%;max-height:calc(100dvh - 24px);object-fit:contain;margin-inline:auto;}
.ht-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:16px;}
.ht-metric{border-left:1px solid var(--rule);padding-left:12px;}
.ht-metric:nth-child(4n+1){border-left:0;padding-left:0;}
.ht-metric span{display:block;font-size:11px;font-weight:500;color:var(--ink-3);}
.ht-metric strong{display:block;font-family:var(--font-outlier);font-weight:700;font-size:19px;margin-top:4px;color:var(--ink);font-variant-numeric:tabular-nums;}
.ht-metric strong.ht-profit,.ht-metric strong.ht-loss{color:var(--ht-tone);}
@media(max-width:480px){.ht-row{grid-template-columns:62px minmax(0,1fr);gap:8px;padding:0 8px;}.ht-axis{margin-left:90px;}.ht-track{margin-inline:10px;}.ht-name,.ht-annual{font-size:12px;}.ht-metrics{column-gap:8px;}.ht-metric{padding-left:8px;}.ht-metric strong{font-size:clamp(12px,3.8vw,17px);}.ht-detail-head{font-size:11px;}}
.timeline-empty{padding:32px;color:var(--ink-3);font-size:13px;}

/* ── Specification Tables ── */
.table-box{border:0;border-top:var(--table-top-rule);padding:0;min-width:0;max-width:100%;}
.table-scroll{overflow-x:auto;width:100%;max-width:100%;min-width:0;}
table{width:100%;border-collapse:collapse;font-size:13px;}
thead th{text-align:center;padding:11px 16px;font-size:11px;color:var(--ink-3);border-bottom:var(--table-head-rule);font-weight:600;white-space:nowrap;}
thead th:first-child,tbody td:first-child{text-align:left;}
thead th:nth-child(2),tbody td.name{text-align:left;}
tbody td{padding:11px 16px;border-bottom:var(--table-row-rule);text-align:center;font-variant-numeric:tabular-nums;white-space:nowrap;}
tbody td:first-child{font-family:var(--font-outlier);font-size:12px;color:var(--ink-3);}
tbody tr{transition:background-color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out);}
tbody tr:hover{background:var(--accent-soft);}
td.name{font-weight:600;text-align:left;}
tbody tr.summary-row{font-weight:700;background:var(--paper-row-hover);}
tbody tr.summary-row td{border-top:var(--table-head-rule);border-bottom:0;}
.section[data-section="holdings"] .table-box{width:100%;padding:0;}
.section[data-section="holdings"] .table-scroll{width:100%;}
#holdingsTable{width:100%;}
#holdingsTable thead th{border-bottom:var(--table-head-rule);}
#holdingsTable tbody td{border-bottom:var(--table-row-rule);}
#holdingsTable tbody tr.summary-row td{border-top:var(--table-head-rule);border-bottom:0;}
#annualReturnsTable{width:100%;border-top:var(--table-top-rule);}
#annualReturnsTable thead th{border-bottom:var(--table-head-rule);font-size:12px;}
#annualReturnsTable tbody td{border-bottom:var(--table-row-rule);}
#annualReturnsTable tfoot td{border-top:var(--table-head-rule);border-bottom:0;}
.section[data-section="annual_returns"] > .chart-card{width:100%;padding-left:0;padding-right:0;}
#annualReturnsTable th,#annualReturnsTable td{white-space:nowrap!important;overflow-wrap:normal;word-break:normal;}
@media(max-width:480px){#annualReturnsTable{table-layout:auto;font-size:11px;}#annualReturnsTable thead th{font-size:11px;}#annualReturnsTable th,#annualReturnsTable td{padding-left:3px;padding-right:3px;}#annualReturnsTable tfoot td{padding-left:3px!important;padding-right:3px!important;}}

/* ── Calendar (Square Specification Grid) ── */
.cal-controls{display:flex;align-items:center;justify-content:flex-end;gap:8px;margin-left:auto;margin-bottom:0;flex-wrap:nowrap;flex-shrink:0;}
.section[data-section="calendar"]>.section-head{flex-wrap:nowrap;}
.section[data-section="calendar"]>.section-head h2{white-space:nowrap;flex-shrink:0;}
.section[data-section="calendar"] .cal-btn,.section[data-section="calendar"] .cal-metric-btn{padding:5px 11px;min-height:28px;white-space:nowrap;}
.cal-toggles{position:relative;display:inline-flex;gap:0;padding:0;border:var(--ctrl-border);border-radius:var(--ctrl-radius);background:var(--surface-control);}
.cal-toggle-pill{position:absolute;top:0;bottom:0;left:0;width:44px;border-radius:var(--ctrl-radius);background:var(--ctrl-active-bg);box-shadow:var(--shadow-pill);pointer-events:none;transform-origin:left center;transition:transform var(--dur-short) var(--ease-out);}
.cal-btn,.cal-metric-btn{position:relative;z-index:1;border:0;border-right:var(--ctrl-divider);border-radius:var(--ctrl-radius);background:transparent;padding:7px 14px;font-size:12px;font-weight:500;font-family:inherit;color:var(--ink-2);cursor:pointer;transition:color var(--dur-short) var(--ease-out),background-color var(--dur-micro) var(--ease-out);}
.cal-btn:last-child,.cal-metric-btn:last-child{border-right:0;}
.cal-btn:hover,.cal-metric-btn:hover{color:var(--ink);}
.cal-btn:active,.cal-metric-btn:active{transform:translateY(1px);}
.cal-btn.active,.cal-metric-btn.active{background:var(--ctrl-active-bg);color:var(--ctrl-active-ink);font-weight:600;}
.cal-toggles.has-pill .cal-btn.active,.cal-toggles.has-pill .cal-metric-btn.active{background:transparent;color:var(--ctrl-active-ink);}
.cal-nav{display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;}
.cal-nav-btn{background:var(--plate);border:var(--ht-pic-border);border-radius:var(--ctrl-radius);width:36px;height:36px;padding:0;font-size:18px;color:var(--ink);cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.cal-nav-btn:hover{background:var(--ink);color:var(--plate);}
.cal-nav-btn:active{transform:translateY(1px);}
.cal-title{font-family:var(--font-outlier);font-size:16px;font-weight:700;font-variant-numeric:tabular-nums;}
.cal-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:0;border-top:var(--cal-grid-top);border-left:var(--cal-grid-left);will-change:transform,opacity;}
.cal-grid.month{grid-template-columns:repeat(3,minmax(0,1fr));gap:0;}
.cal-cell{height:64px;min-width:0;padding:8px 4px;display:flex;flex-direction:column;align-items:center;justify-content:space-between;background:transparent;border:0;border-right:var(--cal-cell-border-r);border-bottom:var(--cal-cell-border-b);color:var(--ink);font-family:inherit;box-sizing:border-box;border-radius:var(--ctrl-radius);transition:background-color var(--dur-micro) var(--ease-out);}
.cal-cell[data-date]{cursor:pointer;}
.cal-cell[data-date]:not(:disabled):hover{background:var(--paper-row-hover);}
.cal-cell[data-date]:not(:disabled):active{background:var(--accent-soft);}
.cal-cell:disabled{color:var(--ink-disabled);cursor:default;}
.cal-cell .day-num{font-family:var(--font-outlier);font-size:11px;font-weight:500;}
.cal-cell .day-value{font-family:var(--font-outlier);font-size:12px;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap;}
.cal-cell[aria-pressed="true"]{background:var(--accent-soft);outline:none;border-radius:var(--ctrl-radius);}
.cal-cell:focus-visible{outline:2px solid var(--focus-ring);outline-offset:-2px;}
.cal-cell.weekday{border-right:var(--cal-cell-border-r);border-bottom:var(--cal-cell-border-b);background:var(--paper-row-hover);height:auto;padding:8px 0;font-size:11px;font-weight:600;color:var(--ink-2);display:block;text-align:center;}
.cal-grid.month .cal-cell{height:88px;padding:16px 8px;}
.cal-grid.month .day-num,.cal-grid.month .day-value{font-size:13px;}
.cal-detail{display:flex;align-items:baseline;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-top:14px;border-top:var(--ht-detail-rule);font-family:var(--font-outlier);font-size:12px;}
.cal-detail.is-entering{animation:fade-rise var(--dur-short) var(--ease-out);}
.cal-detail-date{color:var(--ink-3);font-variant-numeric:tabular-nums;}
.cal-detail-values{display:flex;gap:18px;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap;}
/* ai coding: 按参考图绘制工作表字形、网格和留白，并用视口中心定位弹窗 2026/12/25: 11:03 */
dialog.cal-snapshot-dialog{
  position:fixed;inset:50% auto auto 50%;transform:translate(-50%,-50%);margin:0;padding:0;
  width:min(1033px,calc(100vw - 32px));max-width:none;
  max-height:calc(100dvh - 32px);overflow:hidden;border:0;border-radius:0;
  background:#fff;color:#000;color-scheme:light;
}
.cal-snapshot-dialog[open]{display:flex;flex-direction:column;}
.cal-snapshot-dialog::backdrop{background:var(--backdrop-dim);}
.cal-snapshot-scroll{min-height:0;overflow:auto;overscroll-behavior:contain;}
.cal-snapshot-scroll:focus-visible{outline-offset:-3px;}
/* ai coding: 将保存图标固定在弹窗右下角，并在视口外渲染白底导出副本 2026/12/25: 11:08 */
.cal-snapshot-save{position:absolute;right:0;bottom:0;width:36px;height:36px;border:none;;background:#fff;color:#000;}
.cal-snapshot-save:disabled{opacity:.45;}
.cal-snapshot-export{position:fixed;top:0;left:0;transform:translateX(-100%);pointer-events:none;}
/* ai coding: 将快照工作表和导出图片的字号缩小 1 像素 2026/12/25: 11:19 */
.cal-snapshot-sheet{box-sizing:content-box;width:1024.5px;padding:11px 3px 11.5px 5.5px;background:#fff;color:#000;font:400 12.5px/1 "PingFang SC",Arial,"Microsoft YaHei",sans-serif;}
.cal-snapshot-sheet table{table-layout:fixed;font:inherit;}
.cal-snapshot-sheet table :is(th,td){padding:0 4px;border:0;color:inherit;text-align:center;white-space:nowrap;font:inherit;font-variant-numeric:normal;}
.cal-snapshot-sheet tbody tr:hover{background:transparent;}
.cal-snapshot-cols col:nth-child(1){width:76px;}
.cal-snapshot-cols col:nth-child(2){width:144px;}
.cal-snapshot-cols col:nth-child(3){width:76.5px;}
.cal-snapshot-cols col:nth-child(4){width:104px;}
.cal-snapshot-cols col:nth-child(5){width:119px;}
.cal-snapshot-cols col:nth-child(6){width:81px;}
.cal-snapshot-cols col:nth-child(7){width:85px;}
.cal-snapshot-cols col:nth-child(8){width:75px;}
.cal-snapshot-cols col:nth-child(9){width:97.5px;}
.cal-snapshot-cols col:nth-child(10){width:81px;}
.cal-snapshot-cols col:nth-child(11){width:85.5px;}
.cal-snapshot-sheet .cal-snapshot-positions :is(th,td){border:1px solid #000;}
.cal-snapshot-positions tr{height:28.8px;}
.cal-snapshot-positions tr.cal-snapshot-date{height:29px;}
.cal-snapshot-positions tr.cal-snapshot-head{height:25px;background:#f2f2f2;}
.cal-snapshot-positions .cal-snapshot-head th:nth-child(-n+2),
.cal-snapshot-positions :is(tbody,tfoot) tr > :nth-child(-n+3){text-align:left;}
.cal-snapshot-positions :is(tbody,tfoot) tr > :nth-child(n+8){text-align:right;}
.cal-snapshot-positions tbody tr > :nth-child(9){padding-right:7.5px;}
.cal-snapshot-summary:not(:empty){display:grid;grid-template-columns:760.5px 264px;align-items:start;margin-top:25px;}
.cal-snapshot-totals{display:grid;gap:25px;align-items:start;}
.cal-snapshot-cash,.cal-snapshot-annual{border:1px solid #000;}
.cal-snapshot-cash{border-right:0;}
.cal-snapshot-cash tr{height:24.75px;}
.cal-snapshot-annual tr{height:25.1px;}
.cal-snapshot-annual-block{position:relative;width:220px;}
.cal-snapshot-annual col:first-child{width:76px;}
.cal-snapshot-sheet .cal-snapshot-annual th{text-align:right;}
.cal-snapshot-contribution{position:absolute;top:25.25px;left:calc(100% + 7px);line-height:25.25px;white-space:nowrap;}
.cal-snapshot-regions col:nth-child(1){width:97.5px;}
.cal-snapshot-regions col:nth-child(2){width:81px;}
.cal-snapshot-regions tr{height:50.25px;}
.cal-snapshot-sheet .cal-snapshot-regions th{border:1px solid #000;}
.cal-snapshot-sheet .cal-snapshot-regions td{padding:0;}
.cal-snapshot-regions td:nth-child(2){color:#d8d8d8;}
.cal-snapshot-regions td:nth-child(3){background:#8bdefa;}
.cal-snapshot-regions td > div{height:25px;line-height:25px;}
/* ai coding: 导出时仅绘制每条相邻单元格共用的边线一次 2026/12/25: 11:11 */
.cal-snapshot-export .cal-snapshot-positions :is(th,td){border-top:0;border-left:0;}
.cal-snapshot-export .cal-snapshot-positions .cal-snapshot-date td{border-top:1px solid #000;}
.cal-snapshot-export .cal-snapshot-positions tr > :first-child{border-left:1px solid #000;}
.cal-snapshot-export .cal-snapshot-regions tr + tr th{border-top:0;}
@media(max-width:600px){
  dialog.cal-snapshot-dialog{width:calc(100vw - 16px);max-height:calc(100dvh - 16px);}
}
@media(max-width:600px){
  .cal-controls{gap:6px;}
  .section[data-section="calendar"]>.section-head{gap:6px;flex-wrap:nowrap;}
  .section[data-section="calendar"] .cal-btn,.section[data-section="calendar"] .cal-metric-btn{padding:4px 8px;min-height:28px;font-size:11px;}
  .cal-nav-btn{width:42px;height:42px;}
  .cal-cell{height:60px;}
  .cal-cell .day-value{font-size:11px;}
  .cal-grid.month .cal-cell{height:84px;}
  .cal-grid.month .day-value{font-size:12px;}
  .cal-detail-values{gap:12px;}
}

@media (max-width:880px){
  .line-plot{height:330px;}
  .section[data-section="summary"] .line-plot{height:510px;}
}
@media (max-width:600px){
  :root{--pad:10px;--shadow-card:var(--shadow-card-sm);}
  body{padding:4px;max-width:__MOBILE_PAGE_WIDTH__px;}
  #page{padding:0 var(--page-pad-extra-r-m) var(--page-pad-extra-b-m) 0;}
  .masthead{padding-bottom:12px;margin-bottom:20px;}
  .section{margin-bottom:var(--card-gap-m);}
  .section-head{gap:8px;padding-bottom:8px;margin-bottom:10px;flex-wrap:wrap;}
  .section-head h2{font-size:16px;}
  .cell{padding:8px 4px;}
  .cell .val{font-size:24px;margin-top:4px;white-space:nowrap;}
  #section-overview .cell+.cell{border-left:0;padding-left:4px;}
  #section-overview .cell:nth-child(even){border-left:1px solid var(--overview-rule);padding-left:14px;}
  .chart-card{padding:12px;}
  .line-plot{height:225px;}
  .section[data-section="summary"] .line-plot{height:360px;}
  table{font-size:11px;}
  thead th{padding:8px;font-size:10px;text-align:center;}
  tbody td{padding:8px;text-align:center;}
  .section[data-section="summary"] .chart-card,
  .section[data-section="drawdown"] .chart-card,
  .section[data-section="position"] .chart-card{margin-left:0;margin-right:0;width:100%;padding:8px 0 0;}
  .table-scroll thead th:nth-child(2){position:sticky;left:0;z-index:2;background:var(--plate);}
  .table-scroll tbody td.name{position:sticky;left:0;z-index:1;background:var(--plate);}
  .table-scroll tbody tr.summary-row td.name{background:var(--paper-row-hover);}
  .table-scroll tbody tr:hover td.name{background:var(--accent-soft);}
}
.section:is([data-section="summary"],[data-section="drawdown"],[data-section="position"]) .section-head{padding-bottom:10px;margin-bottom:0;}
.section:is([data-section="summary"],[data-section="drawdown"],[data-section="position"]) > .chart-card{padding-top:12px;}

@media(max-width:600px){
  .date-filter{gap:6px;margin-top:16px;}
  .date-filter label{gap:3px;font-size:10px;}
  .save-btn{font-size:10px;}
  .stat .v{font-size:20px;}
  .strip,.stat-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:16px 12px;}
  .section[data-section="overview"],.section[data-section="stats"]{margin-bottom:24px;}
  .section[data-section="overview"] .section-head,.section[data-section="stats"] .section-head{margin-bottom:14px;}
}

.date-input-shell{position:relative;display:inline-flex;align-items:center;justify-content:center;width:108px;height:36px;background:var(--plate);border:1px solid var(--ink);border-radius:0;flex:none;font-family:var(--font-outlier);font-size:12px;font-variant-numeric:tabular-nums;transition:background-color var(--dur-micro) var(--ease-out);}
.date-input-shell:hover{background:var(--paper-row-hover);}
.date-filter .date-input-shell input{position:absolute;inset:0;width:100%;height:100%;opacity:0;padding:0;cursor:pointer;}
.date-input-shell:focus-within{outline:2px solid var(--focus-ring);outline-offset:2px;}
@media(max-width:600px){.date-input-shell{width:86px;font-size:10px;}}

/* ── Allocation (Sharp Ruled Strip) ── */
#portfolioAllocation{background:var(--plate);color:var(--ink);padding:8px 0;font-family:var(--font-sans);box-sizing:border-box;}
#portfolioAllocation .market-labels,#portfolioAllocation .bar{display:flex;gap:var(--alloc-seg-gap);}
#portfolioAllocation .market-label{min-width:0;font-size:12px;font-weight:600;line-height:1.4;margin-bottom:8px;padding-right:8px;}
#portfolioAllocation .market-label span{display:block;font-family:var(--font-outlier);font-size:11px;font-weight:500;color:var(--ink-3);font-variant-numeric:tabular-nums;}
#portfolioAllocation .bar{height:34px;margin-bottom:24px;border:var(--alloc-bar-border);}
#portfolioAllocation .market-segments{display:flex;min-width:0;border-right:var(--alloc-group-border);}
#portfolioAllocation .market-segments:last-child{border-right:0;}
#portfolioAllocation .segment{min-width:0;box-sizing:border-box;border-right:1px solid var(--plate);border-radius:0;cursor:pointer;transition:opacity var(--dur-short) var(--ease-out);}
#portfolioAllocation .segment:last-child{border-right:0;}
#portfolioAllocation .segment.active{box-shadow:inset 0 0 0 2px var(--ink);}
#portfolioAllocation .segment.dim{opacity:.28;}
#portfolioAllocation .segment:hover{opacity:.88;}
#portfolioAllocation .legend{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px 36px;}
#portfolioAllocation .market-list{display:grid;align-content:start;gap:0;}
#portfolioAllocation .entry{display:grid;grid-template-columns:10px minmax(0,1fr) 56px;align-items:center;gap:10px;min-height:42px;padding:4px 8px;margin-inline:-8px;width:calc(100% + 16px);border-radius:var(--ctrl-radius);background:transparent;border:0;border-bottom:var(--ht-row-rule);text-align:left;font:12px var(--font-sans);color:var(--ink);box-sizing:border-box;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out);}
#portfolioAllocation .entry:last-child{border-bottom:0;}
#portfolioAllocation .entry:hover{background:var(--accent-soft);}
#portfolioAllocation .entry:active{transform:translateY(1px);}
#portfolioAllocation .entry.dim{opacity:.38;}
#portfolioAllocation .swatch{width:10px;height:10px;border-radius:var(--marker-radius);}
#portfolioAllocation .name{font-weight:500;line-height:1.4;overflow-wrap:anywhere;}
#portfolioAllocation .pct{font-family:var(--font-outlier);font-weight:600;text-align:right;font-variant-numeric:tabular-nums;}
#portfolioAllocation .entry[aria-pressed=true]{background:var(--accent-soft);}
#portfolioAllocation .entry[aria-pressed=true] .name{color:var(--accent);font-weight:700;text-decoration:underline;text-underline-offset:4px;text-decoration-thickness:2px;}
#portfolioAllocation .market-list-head{font-size:11px;font-weight:700;color:var(--ink-3);padding-bottom:6px;border-bottom:var(--head-border);margin-bottom:0;}
@media(max-width:460px){#portfolioAllocation{padding:4px 0;}#portfolioAllocation .bar{height:28px;}#portfolioAllocation .legend{grid-template-columns:minmax(0,1fr);gap:20px;}}

/* ── Unified Token-Driven Section Cards ── */
#page > .section{background:var(--plate);border:var(--card-border);border-top:var(--card-border-top);border-radius:var(--card-radius);box-shadow:var(--card-shadow);padding:var(--card-pad-y) 0;margin-bottom:var(--card-gap);min-width:0;}
#page > .section > .section-head{margin-left:20px;margin-right:20px;}
#page .chart-card{background:transparent;}
@media(max-width:480px){
  #page > .section{padding-top:var(--card-pad-y-m);padding-bottom:var(--card-pad-y-m);margin-bottom:var(--card-gap-m);}
  #page > .section > .section-head{margin-left:14px;margin-right:14px;}
}

/* ── Dual-layer Canvas Line Charts, External Range Switcher & Square Ranking ── */
#page>.section{margin-inline:var(--section-out,0px);width:calc(100% - 2 * var(--section-out,0px))}
#page>.section>:not(.section-head){margin-inline:var(--section-in,0px);width:calc(100% - 2 * var(--section-in,0px))}
body[data-money-visible="true"] .money-mask,[hidden]{display:none!important;}
.line-host{display:grid;grid-template:"reading legend" minmax(28px,auto) "plot plot" auto / minmax(0,1fr) auto;row-gap:6px;}
.line-reading{grid-area:reading;align-self:center;display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;font-size:12px;color:var(--ink);font-variant-numeric:tabular-nums;min-width:0;min-height:22px;transition:color var(--dur-micro) var(--ease-out);}
.line-reading-date{font-family:var(--font-outlier);color:var(--ink-3);font-size:11px;}
.line-reading-item{display:inline-flex;align-items:baseline;gap:6px;white-space:nowrap;}
.line-reading-swatch{width:7px;height:7px;border-radius:var(--marker-radius);display:inline-block;transform:translateY(-1px);flex:none;}
.line-reading-name{color:var(--ink-2);font-size:11px;font-weight:500;}
.line-reading-val{font-family:var(--font-outlier);font-weight:700;color:var(--ink);}
.line-reading-delta{font-family:var(--font-outlier);font-size:11px;font-weight:600;}
.line-reading-delta.up{color:var(--profit);}
.line-reading-delta.down{color:var(--loss);}
.line-reading-badge{font-size:10px;font-weight:600;color:var(--ctrl-active-ink);background:var(--ctrl-active-bg);padding:2px 6px;border-radius:var(--ctrl-radius);}
.line-reading-hint{font-size:10px;color:var(--ink-3);}
.line-legend{grid-area:legend;display:flex;align-items:center;justify-content:flex-end;gap:4px;}
.line-legend button{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--rule);border-radius:var(--ctrl-radius);background:var(--plate);color:var(--ink);font:inherit;font-size:11px;font-weight:500;padding:4px 9px;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),border-color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out);}
.line-legend button:hover{background:var(--paper-row-hover);border-color:var(--ink);}
.line-legend button:active{transform:translateY(1px);}
.line-legend button::before{content:"";width:10px;height:3px;border-radius:0;background:var(--line);transition:opacity var(--dur-short) var(--ease-out);}
.line-legend button[aria-pressed="false"]{opacity:.42;border-style:dashed;}
.line-plot{grid-area:plot;position:relative;min-width:0;min-height:0;touch-action:pan-y;cursor:crosshair;border-radius:var(--ctrl-radius);}
.line-plot:focus-visible{outline-offset:4px;}
.line-plot canvas,.line-plot svg{display:block;width:100%;height:100%;}
.line-plot .line-layer-overlay{position:absolute;inset:0;pointer-events:none;}
.line-plot svg{height:calc(100% - 24px);}
.line-dates{position:absolute;bottom:15px;inset-inline:0;display:flex;justify-content:space-between;font-family:var(--font-outlier);font-size:10px;color:var(--ink-3);font-variant-numeric:tabular-nums;}

/* ── External Joined Timeframe Controls ── */
.line-ranges{display:flex;align-items:center;justify-content:flex-end;gap:12px;margin:2px var(--ranges-out,0px) 16px;width:calc(100% - 2 * var(--ranges-out,0px));}
.line-range-group{position:relative;display:inline-flex;align-items:stretch;gap:0;padding:0;border:var(--ctrl-border);border-radius:var(--ctrl-radius);background:var(--surface-control);box-shadow:var(--ctrl-shadow);}
.line-range-pill{position:absolute;top:0;bottom:0;left:0;width:44px;border-radius:var(--ctrl-radius);background:var(--ctrl-active-bg);box-shadow:var(--shadow-pill);pointer-events:none;transform-origin:left center;transition:transform var(--dur-short) var(--ease-out);}
.line-range-btn{position:relative;z-index:1;border:0;border-right:var(--ctrl-divider);border-radius:var(--ctrl-radius);background:transparent;color:var(--ink-2);font:inherit;font-size:11px;font-weight:600;padding:6px 12px;min-height:30px;cursor:pointer;white-space:nowrap;transition:color var(--dur-short) var(--ease-out);}
.line-range-btn:last-child{border-right:0;}
.line-range-btn:hover{color:var(--ink);}
.line-range-btn:active{transform:translateY(1px);}
.line-range-btn:disabled{opacity:.36;cursor:not-allowed;}
.line-range-btn:disabled:hover{color:var(--ink-2);}
.line-range-btn:disabled:active{transform:none;}
.line-range-btn[aria-pressed="true"]{color:var(--ctrl-active-ink);font-weight:700;}
.line-range-meta{font-family:var(--font-outlier);font-size:11px;color:var(--ink-3);font-variant-numeric:tabular-nums;white-space:nowrap;}
.line-reset-btn{border:var(--ht-pic-border);border-radius:var(--ctrl-radius);background:var(--plate);color:var(--ink);font:inherit;font-size:11px;font-weight:600;padding:5px 10px;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.line-reset-btn:hover{background:var(--ink);color:var(--plate);}
.line-reset-btn:active{transform:translateY(1px);}

/* ── Profit Ranking ── */
.rank-row,.closed-row{display:grid;align-items:center;grid-template-columns:minmax(96px,172px) minmax(0,1fr) minmax(62px,96px);min-height:44px;font-size:12px;gap:8px;padding-inline:8px;margin-inline:-8px;width:calc(100% + 16px);border-radius:var(--ctrl-radius);border-bottom:var(--rank-row-rule);transition:background-color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out);}
.rank-row:last-child,.closed-row:last-child{border-bottom:0;}
.rank-row[data-ticker]{cursor:pointer;}
.rank-row[data-ticker]:hover,.closed-row:hover{background:var(--accent-soft);}
.rank-row[data-ticker]:active{transform:translateY(1px);}
.rank-row[data-selected="true"]{background:var(--accent-soft);}
.rank-row[data-selected="true"]>span:first-child{color:var(--accent);font-weight:700;}
.rank-row[data-dim="true"]{opacity:.34;}
.rank-row>span:last-child,.closed-row>span:not(:first-child){font-family:var(--font-outlier);font-weight:600;text-align:right;font-variant-numeric:tabular-nums;}
.rank-row>span:first-child,.closed-row>span:first-child{color:var(--ink);font-weight:500;overflow-wrap:anywhere;}
.rank-plot{height:100%;position:relative;background:linear-gradient(var(--rank-zero),var(--rank-zero)) center/1px 100% no-repeat;}
.rank-line,.closed-bar{position:absolute;inset:50% auto auto 0;color:var(--ink-3);}
.rank-line::before,.rank-line::after,.closed-bar::before{position:absolute;content:"";background:currentColor;transform:translateY(-50%);transition:transform var(--dur-short) var(--ease-out);}
.rank-line,.closed-bar{right:0;}
.rank-line.up,.closed-row.up .closed-bar{color:var(--profit);}
.rank-line.down,.closed-row.down .closed-bar{color:var(--loss);}
.rank-line::before,.closed-bar::before{left:var(--left);width:var(--span);height:2px;}
.rank-line::after{left:var(--end);width:8px;height:8px;border-radius:var(--marker-radius);transform:translate(-50%,-50%);}
.rank-row[data-selected="true"] .rank-line::after{transform:translate(-50%,-50%) scale(1.35);}
.closed-bar::before{height:12px;}
.rank-axis{color:var(--ink-3);font-family:var(--font-outlier);font-size:10px;padding-top:10px;border-bottom:0;cursor:default;}
.rank-axis>div{display:grid;grid-template-columns:1fr auto 1fr;}
.rank-axis>div span:nth-child(3){text-align:right;}
.rank-axis>div span:last-child{grid-column:1/-1;text-align:center;margin-top:5px;font-family:var(--font-sans);}
#annualReturnsTable tfoot td{padding:10px 8px;text-align:center;font-weight:700;}
#annualReturnsTable tfoot td:first-child{padding:11px 16px;text-align:left;}
#annualReturnsTable :is(tbody,tfoot) td:last-child,#annualReturnsTable tbody .up,#annualReturnsTable tbody .down{font-weight:700;}
#annualReturnsTable th:first-child,#annualReturnsTable tbody td:first-child{text-align:left;}
@media(max-width:600px){
  .line-host{grid-template:"reading" minmax(28px,auto) "plot" auto "legend" auto / minmax(0,1fr);}
  .line-reading{font-size:11px;gap:2px 8px;}
  .line-legend{justify-content:center;flex-wrap:wrap;}
  .line-legend button{padding:6px 10px;min-height:36px;}
  /* ai coding: 为移动端五个时间选项及缩放重置预留空间 2026/12/31: 17:12 */
  .line-ranges{flex-wrap:wrap;gap:6px;}
  .line-range-btn{padding:6px 9px;min-height:34px;}
  .line-range-meta{display:none;}
  .rank-row,.closed-row{grid-template-columns:minmax(84px,30%) minmax(0,1fr) minmax(52px,20%);margin-inline:0;width:100%;padding-inline:4px;}
  #portfolioAllocation .entry{margin-inline:0;width:100%;padding-inline:4px;}
}
@media(prefers-reduced-motion:reduce){
  *,*::before,*::after{animation-duration:.01ms!important;animation-iteration-count:1!important;transition-duration:.01ms!important;scroll-behavior:auto!important;}
}
__COMPONENT_STYLES__
</style>
</head>
<body>
<!-- ai coding: 金额解锁密码窗口右下角提供取消与确定按钮 2026/11/07: 14:20 -->
<dialog class="money-dialog" id="moneyDialog"><form id="moneyForm"><label for="moneyPassword">密码</label><input id="moneyPassword" type="password" autocomplete="current-password" required><div class="money-dialog-actions"><button type="button" id="moneyCancel">取消</button><button type="submit">确定</button></div></form></dialog>

<!-- ai coding: 生成时写入主题避免首屏样式切换闪动 2026/11/06: 19:16 -->
<div id="page" data-theme="__PAGE_THEME__">
<!-- ai coding: 日期栏关闭时在编译模板阶段移除整个页眉 2026/12/21: 09:36 -->
<!-- date-filter -->
<div class="masthead">
  <!-- ai coding: 删除页眉重复英文标题只保留报告名称 2026/11/06: 16:22 -->
  <!-- ai coding: 日期选择叠加固定年月日文本保留系统日期选择器 2026/11/06: 16:42 -->
  <!-- ai coding: 生成期写入日期上下限并按配置移除整栏 2026/12/21: 09:32 -->
  <div class="date-filter">
    <label>开始 <span class="date-input-shell"><span id="dateStartDisplay" aria-hidden="true">__DATE_START__</span><input id="dateStart" type="date" value="__DATE_START__" max="__DATE_END__" required></span></label>
    <label>结束 <span class="date-input-shell"><span id="dateEndDisplay" aria-hidden="true">__DATE_END__</span><input id="dateEnd" type="date" value="__DATE_END__" max="__DATE_END__" required></span></label>
    <span class="date-filter-status" id="dateFilterStatus" role="status" aria-live="polite"></span>
  <button type="button" class="save-btn">保存图片</button>
  </div>
</div>
<!-- /date-filter -->

<!-- ai coding: 以模板标记界定章节，按配置直接生成最终顺序 2026/12/21: 09:36 -->
<!-- sections -->
<!-- section:overview -->
<div class="section" data-section="overview">
  <div class="section-head">
    <span class="idx">01</span>
    <h2>概览</h2>
    <!-- ai coding: 在概览标题右侧常显更新日期和时分 2026/11/26: 21:29 -->
    <time class="report-timestamp" datetime="__GENERATED_AT_ISO__">更新于 __GENERATED_AT__</time>
    <!-- ai coding: 概览标题右侧目录图标点击展开当前可见章节 2026/11/06: 20:05 -->
    <div class="page-toc">
      <!-- ai coding: 目录旁金额眼睛开关默认关闭打开需密码验证 2026/11/07: 14:10 -->
      <button type="button" class="page-toc-toggle" id="moneyToggle" aria-label="显示金额" aria-pressed="false"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/><path id="moneyEyeSlash" d="m3 3 18 18"/></svg></button>
      <button type="button" class="page-toc-toggle" id="pageTocToggle" aria-label="页面目录" aria-expanded="false" aria-controls="pageTocList"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M9 6h12M9 12h12M9 18h12M3 6h1M3 12h1M3 18h1"/></svg></button>
      <nav class="page-toc-list" id="pageTocList" aria-label="页面目录" hidden></nav>
    </div>
  </div>
  <!-- ai coding: 首屏直接输出默认金额遮罩的概览读数 2026/12/21: 09:32 -->
  <div class="strip" id="strip">__OVERVIEW__</div>
</div>

<!-- section:summary -->
<div class="section" data-section="summary">
  <div class="section-head">
    <span class="idx">02</span>
    <!-- ai coding: 综合折线图标题改为资产与收益走势 2026/11/06: 18:37 -->
    <h2>资产与收益走势</h2>
  </div>
  <div class="chart-card">
    <div class="chart-canvas-wrap">
      <!-- ai coding: 在原生折线容器上预绘静态走势图 2026/12/21: 09:32 -->
      <div id="chartMaster" class="line-host">__SUMMARY_PREVIEW__</div>
    </div>
  </div>
</div>

<!-- section:drawdown -->
<div class="section" data-section="drawdown">
  <div class="section-head">
    <span class="idx">03</span>
    <h2>回撤分析</h2>
  </div>
  <div class="chart-card">
    <div class="chart-canvas-wrap">
      <!-- ai coding: 预绘回撤原生折线 2026/12/21: 09:32 -->
      <div id="chartDrawdown" class="line-host">__DRAWDOWN_PREVIEW__</div>
    </div>
  </div>
</div>

<!-- section:position -->
<div class="section" data-section="position">
  <div class="section-head">
    <span class="idx">04</span>
    <h2>仓位率</h2>
  </div>
  <div class="chart-card">
    <div class="chart-canvas-wrap">
      <!-- ai coding: 预绘仓位率原生折线 2026/12/21: 09:32 -->
      <div id="chartPosition" class="line-host">__POSITION_PREVIEW__</div>
    </div>
  </div>
</div>

<!-- section:allocation -->
<div class="section" data-section="allocation">
  <div class="section-head">
    <span class="idx">05</span>
    <h2>结构分布</h2>
  </div>
  <!-- ai coding: 在构建期生成市场分组与沿用稳定配色的标的列表 2026/12/21: 09:32 -->
  <div id="portfolioAllocation" class="allocation-strip">__ALLOCATION__</div>
</div>

<!-- section:ranking -->
<div class="section" data-section="ranking">
  <div class="section-head">
    <span class="idx">06</span>
    <h2>持仓收益排行</h2>
  </div>
  <!-- ai coding: 排行使用静态 HTML 细线与圆点，金额可随账户开关显示 2026/12/21: 09:32 -->
  <div class="chart-card" id="chartRanking">__RANKING__</div>
</div>

<!-- section:stats -->
<div class="section" data-section="stats">
  <div class="section-head">
    <span class="idx">07</span>
    <h2>统计摘要</h2>
  </div>
  <!-- ai coding: 构建期渲染启用的统计摘要 2026/12/21: 09:32 -->
  <div class="stat-grid" id="statsGrid">__STATS_GRID__</div>
</div>

<!-- section:holdings -->
<div class="section" data-section="holdings">
  <div class="section-head">
    <span class="idx">08</span>
    <h2>持仓明细</h2>
  </div>
  <div class="table-box">
    <div class="table-scroll">
      <table id="holdingsTable">
        <thead>
          <tr>
            <th>市场</th>
            <th>公司名称</th>
            <th>成本价</th>
            <th>当前价</th>
            <th>数量</th>
            <th>投入</th>
            <th>当前</th>
            <th>收益</th>
            <th>收益率</th>
            <th>仓位</th>
          </tr>
        </thead>
        <!-- ai coding: 构建期写入持仓与现金行 2026/12/21: 09:32 -->
        <tbody id="holdingsBody">__HOLDINGS__</tbody>
      </table>
    </div>
  </div>
</div>
<!-- section:timeline -->
<div class="section" data-section="timeline">
  <div class="section-head">
    <span class="idx">09</span>
    <!-- ai coding: 时间线章节标题简化为时间线目录同步读取新标题 2026/11/06: 20:06 -->
    <h2>时间线</h2>
  </div>
  <!-- ai coding: 在报告中直接渲染 HTML 持仓时间线 2026/11/06: 18:24 -->
  <div class="timeline-card">__TIMELINE_HTML__</div>
</div>

<!-- section:calendar -->
<div class="section" data-section="calendar">
  <div class="section-head">
    <span class="idx">10</span>
    <h2>盈亏日历</h2>
    <!-- ai coding: 首帧输出收益率遮罩态和当前月历，交互按需切换 2026/12/21: 09:32 -->
    <div class="cal-controls">
      <div class="cal-toggles" role="group" aria-label="日月视图">
        <button type="button" class="cal-btn active" data-view="day" aria-pressed="true">日</button>
        <button type="button" class="cal-btn" data-view="month" aria-pressed="false">月</button>
      </div>
      <div class="cal-toggles" role="group" aria-label="盈亏指标">
        <button type="button" class="cal-metric-btn" data-metric="amt" aria-pressed="false">盈亏金额</button>
        <button type="button" class="cal-metric-btn active" data-metric="pct" aria-pressed="true">收益率</button>
      </div>
    </div>
  </div>
  <div class="cal-nav">
    <button type="button" class="cal-nav-btn" id="calPrev" aria-label="上一期">‹</button>
    <span class="cal-title" id="calTitle">__CALENDAR_TITLE__</span>
    <button type="button" class="cal-nav-btn" id="calNext" aria-label="下一期">›</button>
  </div>
  <div class="cal-grid day" id="calGrid">__CALENDAR_GRID__</div>
  <div class="cal-detail" id="calDetail" aria-live="polite">__CALENDAR_DETAIL__</div>
</div>
<!-- ai coding: 将无关闭按钮的工作表移出日历卡片，避免卡片边距影响弹窗 2026/12/25: 11:00 -->
<dialog class="cal-snapshot-dialog" id="calSnapshotDialog" aria-labelledby="calSnapshotDate">
  <div class="cal-snapshot-scroll" id="calSnapshotContent" role="region" aria-label="持仓快照" tabindex="0" autofocus>
    <div class="cal-snapshot-sheet">
      <table class="cal-snapshot-positions" id="calSnapshotPositions" aria-label="持仓明细">
        <colgroup class="cal-snapshot-cols"><col><col><col><col><col><col><col><col><col><col><col></colgroup>
        <thead>
          <tr class="cal-snapshot-date"><td colspan="2"><time id="calSnapshotDate"></time></td><td></td><td colspan="5"></td><td colspan="3"></td></tr>
          <tr class="cal-snapshot-head"><th scope="col">市场</th><th scope="col">公司名称</th><th scope="col">代码</th><th scope="col">成本价</th><th scope="col">当前价</th><th scope="col">pos/cost</th><th scope="col">pos/curr</th><th scope="col">盈亏%</th><th scope="col">持有数量</th><th scope="col">投入</th><th scope="col">当前</th></tr>
        </thead>
        <tbody></tbody>
        <tfoot></tfoot>
      </table>
      <div class="cal-snapshot-summary" id="calSnapshotSummary"></div>
    </div>
  </div>
  <!-- ai coding: 将右下角保存按钮的箭头替换为图片图标 2026/12/25: 14:40 -->
  <button id="calSnapshotSave" class="section-download-btn cal-snapshot-save" type="button" aria-label="保存为图片" disabled>
    <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
      <rect x="3" y="3" width="18" height="18" rx="2"/>
      <circle cx="8.5" cy="8.5" r="1.5"/>
      <path d="m21 15-5-5L5 21"/>
    </svg>
  </button>
</dialog>

<!-- section:closed -->
<!-- ai coding: 清仓展示使用本地横条并按金额状态切换收益率 2026/12/21: 09:32 -->
<div class="section" data-section="closed"__CLOSED_HIDDEN__>
  <div class="section-head">
    <span class="idx">11</span>
    <h2>清仓盈亏</h2>
  </div>
  <div class="chart-card" id="chartClosed">__CLOSED_ROWS__</div>
</div>

<!-- section:annual_returns -->
<div class="section" data-section="annual_returns">
  <div class="section-head">
    <span class="idx">12</span>
    <h2>年化收益率</h2>
  </div>
  <div class="chart-card">
    <!-- ai coding: 直接渲染年化、累计净值和基准对比并保留横向滚动 2026/12/21: 09:32 -->
    <div class="table-scroll">
    <table class="holdings-table" id="annualReturnsTable">
      <thead>
        <tr>
          <th style="text-align:left">年份</th>
          <th style="text-align:center">累计净值</th>
          <th style="text-align:center">收益率</th>__ANNUAL_HEAD__
        </tr>
      </thead>
      <tbody id="annualReturnsBody">__ANNUAL_BODY__</tbody>
      <tfoot id="annualReturnsFoot">__ANNUAL_FOOT__</tfoot>
    </table>
    </div>
  </div>
</div>
<!-- /sections -->
</div>
<script>
const rawData = __DATA__;
const pageConfig = __CONFIG__;
// ai coding: 同源资源兼容部署网关和本地报告路径 2026/12/21: 09:32
function portfolioAssetUrl(path) {
  const page = new URL(location.href);
  const prefix = page.pathname.endsWith('/report.html') ? './public/' : './';
  const asset = new URL(prefix + path, page);
  const sharecode = page.searchParams.get('sharecode');
  if (sharecode) asset.searchParams.set('sharecode', sharecode);
  return asset.href;
}

// ai coding: 在本地计算金额密码的 SHA-256 和上海日期的单块 MD5 2026/12/21: 09:32
function sha256(text) {
  const bytes = new TextEncoder().encode(text);
  const padded = new Uint8Array(Math.ceil((bytes.length + 9) / 64) * 64);
  padded.set(bytes);
  padded[bytes.length] = 128;
  const view = new DataView(padded.buffer);
  view.setBigUint64(padded.length - 8, BigInt(bytes.length) * 8n);
  const state = new Int32Array(8);
  const constants = new Int32Array(64);
  for (let i = 0, prime = 2; i < 64; prime++) {
    let divisor = 2;
    while (divisor * divisor <= prime && prime % divisor) divisor++;
    if (divisor * divisor <= prime) continue;
    if (i < 8) state[i] = Math.sqrt(prime) * 2 ** 32;
    constants[i++] = Math.cbrt(prime) * 2 ** 32;
  }
  const rotr = (value, bits) => value >>> bits | value << (32 - bits);
  const words = new Int32Array(64);
  for (let offset = 0; offset < padded.length; offset += 64) {
    for (let i = 0; i < 16; i++) words[i] = view.getInt32(offset + i * 4);
    for (let i = 16; i < 64; i++) {
      const x = words[i - 15], y = words[i - 2];
      words[i] = words[i - 16] + (rotr(x, 7) ^ rotr(x, 18) ^ x >>> 3)
        + words[i - 7] + (rotr(y, 17) ^ rotr(y, 19) ^ y >>> 10);
    }
    let [a, b, c, d, e, f, g, h] = state;
    for (let i = 0; i < 64; i++) {
      const t1 = h + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + (e & f ^ ~e & g) + constants[i] + words[i];
      const t2 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + (a & b ^ a & c ^ b & c);
      h = g; g = f; f = e; e = (d + t1) | 0;
      d = c; c = b; b = a; a = (t1 + t2) | 0;
    }
    [a, b, c, d, e, f, g, h].forEach((word, i) => { state[i] += word; });
  }
  return Array.from(state, word => (word >>> 0).toString(16).padStart(8, '0')).join('');
}

function md5Day(asciiDate) {
  const words = new Int32Array(16);
  for (let i = 0; i < asciiDate.length; i++) words[i >> 2] |= asciiDate.charCodeAt(i) << (i % 4 * 8);
  words[asciiDate.length >> 2] |= 128 << (asciiDate.length % 4 * 8);
  words[14] = asciiDate.length * 8;
  const initial = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476];
  const shifts = [7, 12, 17, 22, 5, 9, 14, 20, 4, 11, 16, 23, 6, 10, 15, 21];
  let [a, b, c, d] = initial;
  for (let i = 0; i < 64; i++) {
    let mix, word;
    if (i < 16) { mix = b & c | ~b & d; word = i; }
    else if (i < 32) { mix = d & b | ~d & c; word = (5 * i + 1) % 16; }
    else if (i < 48) { mix = b ^ c ^ d; word = (3 * i + 5) % 16; }
    else { mix = c ^ (b | ~d); word = 7 * i % 16; }
    const value = a + mix + Math.floor(Math.abs(Math.sin(i + 1)) * 2 ** 32) + words[word];
    const shift = shifts[(i >> 4) * 4 + i % 4];
    a = d; d = c; c = b; b = (b + (value << shift | value >>> (32 - shift))) | 0;
  }
  return [a, b, c, d].map((word, i) => {
    const value = word + initial[i];
    return [0, 8, 16, 24].map(shift => ((value >>> shift) & 255).toString(16).padStart(2, '0')).join('');
  }).join('');
}
// ai coding: 金额默认关闭永久授权持久保存开关状态临时授权按上海日期过期 2026/11/07: 14:10
const moneyStorageKey = 'portfolio-money-access-v1';
const moneyDay = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
let moneyAccess = {};
try { moneyAccess = JSON.parse(localStorage.getItem(moneyStorageKey) || '{}') || {}; } catch {}
// ai coding: URL 和密码表单复用本地哈希校验，保留永久与按日授权 2026/12/21: 09:32
function verifyMoneyKey(key) {
  if (typeof key !== 'string' || !key.length) return null;
  if (sha256(key) === 'd8716d587c9be371a239ec5191a5b5b9cc04ef962d68601465ff304d3e8b9839') return { kind: 'permanent', visible: true };
  const day = moneyDay();
  if (key.trim().toLowerCase() === md5Day(day.replaceAll('-', '.') + 'Z')) return { kind: 'daily', date: day, visible: true };
  return null;
}
const urlMoneyAccess = verifyMoneyKey(new URLSearchParams(location.search).get('key'));
if (urlMoneyAccess) {
  moneyAccess = moneyAccess.kind === 'permanent' ? { kind: 'permanent', visible: true } : urlMoneyAccess;
  try { localStorage.setItem(moneyStorageKey, JSON.stringify(moneyAccess)); } catch {}
}
const validMoneyAccess = () => moneyAccess.kind === 'permanent' || (moneyAccess.kind === 'daily' && moneyAccess.date === moneyDay());
let moneyVisible = validMoneyAccess() && moneyAccess.visible === true;
document.body.dataset.moneyVisible = String(moneyVisible);
const moneyToggle = document.getElementById('moneyToggle');
function saveMoneyAccess() { try { localStorage.setItem(moneyStorageKey, JSON.stringify(moneyAccess)); } catch {} }
function syncMoneyToggle() {
  document.body.dataset.moneyVisible = String(moneyVisible);
  moneyToggle?.setAttribute('aria-pressed', String(moneyVisible));
  moneyToggle?.setAttribute('aria-label', moneyVisible ? '隐藏金额' : '显示金额');
  const slash = document.getElementById('moneyEyeSlash');
  if (slash) slash.style.display = moneyVisible ? 'none' : '';
}
// ai coding: 只在金额状态变化时刷新视图，避免时间线初始化后重绘 2026/12/21: 09:32
function changeMoneyVisibility(visible) {
  const changed = moneyVisible !== visible;
  moneyVisible = visible;
  moneyAccess.visible = visible;
  saveMoneyAccess(); syncMoneyToggle();
  if (changed) {
    refreshVisibility();
    document.dispatchEvent(new Event('moneyvisibilitychange'));
  }
}
syncMoneyToggle();
// ai coding: 永久密码持久授权每日密码按上海日期加Z的完整三十二位MD5仅授权当天 2026/11/07: 14:16
const moneyDialog = document.getElementById('moneyDialog');
const moneyPassword = document.getElementById('moneyPassword');
moneyToggle?.addEventListener('click', () => {
  if (moneyVisible) { changeMoneyVisibility(false); return; }
  if (validMoneyAccess()) { changeMoneyVisibility(true); return; }
  moneyPassword.value = ''; moneyPassword.setCustomValidity('');
  moneyDialog.showModal(); moneyPassword.focus();
});
moneyPassword?.addEventListener('input', () => moneyPassword.setCustomValidity(''));
// ai coding: 取消关闭密码窗口并清空输入不改变金额可见状态 2026/11/07: 14:20
document.getElementById('moneyCancel')?.addEventListener('click', () => {
  moneyDialog.close(); moneyPassword.value = ''; moneyPassword.setCustomValidity(''); moneyToggle.focus();
});
// ai coding: 密码窗口使用与URL相同校验规则避免两种入口授权口径不同 2026/11/07: 14:23
document.getElementById('moneyForm')?.addEventListener('submit', event => {
  event.preventDefault();
  const access = verifyMoneyKey(moneyPassword.value);
  if (!access) { moneyPassword.setCustomValidity('密码不正确'); moneyPassword.reportValidity(); return; }
  moneyAccess = access;
  moneyDialog.close(); moneyPassword.value = ''; changeMoneyVisibility(true);
});
// ai coding: 上海零点定时失效临时授权后台恢复时复核永久授权保持有效 2026/11/07: 14:15
function expireMoneyAccess() {
  if (moneyAccess.kind === 'daily' && moneyAccess.date !== moneyDay()) {
    moneyAccess = {}; changeMoneyVisibility(false);
  }
}
function scheduleMoneyExpiry() {
  const nextMidnight = Date.parse(moneyDay() + 'T00:00:00+08:00') + 86400000;
  setTimeout(() => { expireMoneyAccess(); scheduleMoneyExpiry(); }, Math.max(1, nextMidnight - Date.now()));
}
scheduleMoneyExpiry();
document.addEventListener('visibilitychange', () => { if (!document.hidden) expireMoneyAccess(); });
window.addEventListener('focus', expireMoneyAccess);
// ai coding: 目录按当前可见模块顺序生成链接支持跳转外部点击和Escape关闭 2026/11/06: 20:05
const pageTocToggle = document.getElementById('pageTocToggle');
const pageTocList = document.getElementById('pageTocList');
function closePageToc() {
  if (!pageTocList) return;
  pageTocList.hidden = true;
  pageTocToggle.setAttribute('aria-expanded', 'false');
}
pageTocToggle?.addEventListener('click', () => {
  if (!pageTocList.hidden) { closePageToc(); return; }
  pageTocList.replaceChildren();
  document.querySelectorAll('#page > .section[data-section]').forEach(section => {
    const title = section.querySelector('.section-head h2');
    if (!title || section.hidden) return;
    const link = document.createElement('a');
    link.href = '#' + section.id;
    link.textContent = title.textContent.trim();
    link.addEventListener('click', event => {
      event.preventDefault();
      closePageToc();
      section.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
    });
    pageTocList.appendChild(link);
  });
  pageTocList.hidden = false;
  pageTocToggle.setAttribute('aria-expanded', 'true');
});
document.addEventListener('click', event => {
  if (!event.target.closest('.page-toc')) closePageToc();
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && pageTocList && !pageTocList.hidden) { closePageToc(); pageTocToggle.focus(); }
});
// ai coding: 维护当前快照区间，并将金额状态同步到交互模块 2026/12/21: 09:32
const data = rawData.columns;
let rangeFirst = rawData.first;
let rangeLast = rawData.last;
let latestDate = data.d[rangeLast];
const rootCs = getComputedStyle(document.documentElement);
const readRootToken = (name, fallback) => rootCs.getPropertyValue(name).trim() || fallback;
const PROFIT = readRootToken('--profit', '#d62828');
const LOSS = readRootToken('--loss', '#0f766e');
const INK = readRootToken('--ink', '#191715');
const ASSET = readRootToken('--asset-line', '#475569');
const fmtPct = v => v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(2) + '%';
const colorClass = v => v == null ? '' : (v > 0 ? 'up' : v < 0 ? 'down' : '');

function refreshVisibility() {
  lineCharts.forEach(chart => chart.refresh());
  if (updateCalendar) updateCalendar('money');
}

// @section allocation
// ai coding: 跨模块联动状态：结构条、标的列表、排行、持仓明细与时间线共享选中与悬停态 2026/12/23: 16:36
let selectedTicker = null;
let hoveredTicker = null;
function applyTickerLinkage() {
  const active = hoveredTicker || selectedTicker;
  const allocRoot = document.getElementById('portfolioAllocation');
  if (allocRoot) {
    allocRoot.querySelectorAll('.segment').forEach(segment => {
      const match = !!active && segment.dataset.name === active;
      segment.classList.toggle('active', match);
      segment.classList.toggle('dim', !!active && !match);
    });
    allocRoot.querySelectorAll('.entry').forEach(button => {
      const match = !!active && button.dataset.name === active;
      button.setAttribute('aria-pressed', String(!!selectedTicker && button.dataset.name === selectedTicker));
      button.classList.toggle('dim', !!active && !match);
    });
  }
  const rankRoot = document.getElementById('chartRanking');
  if (rankRoot) {
    rankRoot.querySelectorAll('.rank-row[data-ticker]').forEach(row => {
      const match = !!active && row.dataset.ticker === active;
      row.dataset.selected = match ? 'true' : 'false';
      row.dataset.dim = active && !match ? 'true' : 'false';
      row.setAttribute('aria-pressed', String(!!selectedTicker && row.dataset.ticker === selectedTicker));
    });
  }
  const timeline = document.getElementById('holdingTimeline');
  if (timeline) {
    let anyMatch = false;
    timeline.querySelectorAll('.ht-row').forEach(row => {
      const rowName = row.querySelector('.ht-name')?.textContent?.trim() || '';
      const match = !!active && (rowName === active || rowName.startsWith(active) || active.startsWith(rowName));
      if (match) anyMatch = true;
    });
    timeline.querySelectorAll('.ht-row').forEach(row => {
      const rowName = row.querySelector('.ht-name')?.textContent?.trim() || '';
      const match = !!active && (rowName === active || rowName.startsWith(active) || active.startsWith(rowName));
      if (!anyMatch) delete row.dataset.linked;
      else row.dataset.linked = match ? 'true' : 'dim';
    });
  }
}
function toggleTicker(name) {
  if (!name) return;
  selectedTicker = selectedTicker === name ? null : name;
  applyTickerLinkage();
}
function setHoverTicker(name) {
  if (window.matchMedia?.('(hover: none)').matches) return;
  if (hoveredTicker === name) return;
  hoveredTicker = name || null;
  applyTickerLinkage();
}
document.getElementById('portfolioAllocation')?.addEventListener('click', event => {
  const target = event.target.closest('.entry, .segment');
  if (target?.dataset.name) toggleTicker(target.dataset.name);
});
document.getElementById('portfolioAllocation')?.addEventListener('keydown', event => {
  const segment = event.target.closest('.segment');
  if (!segment || (event.key !== 'Enter' && event.key !== ' ')) return;
  event.preventDefault();
  toggleTicker(segment.dataset.name);
});
document.getElementById('portfolioAllocation')?.addEventListener('pointerover', event => {
  const target = event.target.closest('.entry, .segment');
  if (target?.dataset.name) setHoverTicker(target.dataset.name);
});
document.getElementById('portfolioAllocation')?.addEventListener('pointerleave', () => setHoverTicker(null));
document.getElementById('chartRanking')?.addEventListener('click', event => {
  const row = event.target.closest('.rank-row[data-ticker]');
  if (row) toggleTicker(row.dataset.ticker);
});
document.getElementById('chartRanking')?.addEventListener('keydown', event => {
  const row = event.target.closest('.rank-row[data-ticker]');
  if (!row || (event.key !== 'Enter' && event.key !== ' ')) return;
  event.preventDefault();
  toggleTicker(row.dataset.ticker);
});
document.getElementById('chartRanking')?.addEventListener('pointerover', event => {
  const row = event.target.closest('.rank-row[data-ticker]');
  if (row) setHoverTicker(row.dataset.ticker);
});
document.getElementById('chartRanking')?.addEventListener('pointerleave', () => setHoverTicker(null));
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && (selectedTicker || hoveredTicker)) { selectedTicker = null; hoveredTicker = null; applyTickerLinkage(); }
});
// @endsection

const lineCharts = new Map();
// @section line_charts
// ai coding: 折线合并年末单点与日度快照，共享年初至今默认窗口 2026/12/31: 17:12
const prefersReducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const yearEnds = rawData.yearEnds || [];
// ai coding: 按日期顺序归并年末锚点与历年快照，支持任意跨年截图穿插 2026/12/31: 20:50
const chartTimeline = [
  ...yearEnds.map(point => ({ d: point.d, yearEnd: point, snapIdx: -1 })),
  ...data.d.map((d, snapIdx) => ({ d, yearEnd: null, snapIdx })),
].sort((a, b) => a.d.localeCompare(b.d));
const snapToChart = new Array(data.d.length);
chartTimeline.forEach((entry, ci) => {
  if (entry.snapIdx >= 0) snapToChart[entry.snapIdx] = ci;
});
const chartDates = chartTimeline.map(entry => entry.d);
const dayNums = chartDates.map(s => Date.parse(s + 'T00:00:00Z') / 86400000);
const chartValues = (key, values) => chartTimeline.map(entry =>
  entry.snapIdx >= 0 ? (values[entry.snapIdx] ?? null) : (entry.yearEnd[key] ?? null)
);
// ai coding: 跨年全部视图按自然年串联累计收益与复利收益率，形成连续曲线 2026/12/31: 17:26
const buildCumulativePnl = values => {
  let completed = 0, prevYear = null, lastInYear = 0;
  return values.map((v, i) => {
    const year = chartDates[i].slice(0, 4);
    if (prevYear !== null && year !== prevYear) {
      completed += lastInYear;
      lastInYear = 0;
    }
    prevYear = year;
    if (!Number.isFinite(v)) return null;
    lastInYear = v;
    return Number((completed + v).toFixed(2));
  });
};
const buildCumulativeRoi = values => {
  let completedNav = 1, prevYear = null, lastInYear = 0;
  return values.map((v, i) => {
    const year = chartDates[i].slice(0, 4);
    if (prevYear !== null && year !== prevYear) {
      completedNav *= 1 + lastInYear / 100;
      lastInYear = 0;
    }
    prevYear = year;
    if (!Number.isFinite(v)) return null;
    lastInYear = v;
    return Number(((completedNav * (1 + v / 100) - 1) * 100).toFixed(2));
  });
};
let syncedHover = null;
const reportYear = rawData.reportYear || Number(data.d[rawData.last].slice(0, 4));
const hasReportYearData = data.d.some(d => d.startsWith(String(reportYear) + '-'));
const defaultRangePreset = hasReportYearData ? 'ytd' : data.d[rawData.last].slice(0, 4);
let activeRangePreset = defaultRangePreset;
const syncChartCursor = (sourceHost, index) => {
  syncedHover = index == null ? null : { sourceHost, index };
  lineCharts.forEach((entry, host) => {
    if (host !== sourceHost) entry.syncCursor?.(index);
  });
};
const syncChartWindow = preset => {
  activeRangePreset = preset;
  syncedHover = null;
  lineCharts.forEach(entry => entry.applyPreset(preset));
};
function parseRgbTriplet(cssColor) {
  const m = String(cssColor || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?/);
  if (!m) return [252, 251, 248];
  if (m[4] !== undefined && Number(m[4]) === 0) return [252, 251, 248];
  return [Number(m[1]), Number(m[2]), Number(m[3])];
}
function hexToRgb(hex) {
  const clean = String(hex || '').trim().replace('#', '');
  if (clean.length === 3) return [parseInt(clean[0]+clean[0],16), parseInt(clean[1]+clean[1],16), parseInt(clean[2]+clean[2],16)];
  if (clean.length !== 6) return [17, 17, 17];
  return [parseInt(clean.slice(0,2),16), parseInt(clean.slice(2,4),16), parseInt(clean.slice(4,6),16)];
}
function positionPill(group, pill, activeBtn, instant = false) {
  if (!group || !pill || !activeBtn) return;
  const gRect = group.getBoundingClientRect();
  const bRect = activeBtn.getBoundingClientRect();
  if (!bRect.width) return;
  const borderLeft = parseFloat(getComputedStyle(group).borderLeftWidth) || 0;
  const dx = bRect.left - gRect.left - borderLeft;
  const sx = bRect.width / 44;
  if (instant) {
    pill.style.transition = 'none';
    pill.style.transform = `translateX(${dx.toFixed(2)}px) scaleX(${sx.toFixed(4)})`;
    void pill.offsetWidth;
    pill.style.transition = '';
  } else {
    pill.style.transform = `translateX(${dx.toFixed(2)}px) scaleX(${sx.toFixed(4)})`;
  }
}
function mountLineChart(host, lines, options) {
  const plot = host.querySelector('.line-plot');
  const reading = host.querySelector('.line-reading');
  const legend = host.querySelector('.line-legend');
  let rangesBar = options.ranges ? document.getElementById('chartRangesBar') : null;
  const baseCanvas = document.createElement('canvas');
  const overlayCanvas = document.createElement('canvas');
  baseCanvas.className = 'line-layer-base';
  overlayCanvas.className = 'line-layer-overlay';
  const baseCtx = baseCanvas.getContext('2d');
  const ovCtx = overlayCanvas.getContext('2d');
  if (!baseCtx || !ovCtx) return;
  baseCanvas.setAttribute('aria-hidden', 'true');
  overlayCanvas.setAttribute('aria-hidden', 'true');
  plot.replaceChildren(baseCanvas, overlayCanvas);

  // ai coding: 区分报告区间、全部可用区间以及当前预设起止位置 2027/01/01: 10:55
  let periodStart, periodEnd, fullStart, fullEnd, presetLow, presetHigh;
  let start, end, low, high, animLow, animHigh;
  let index, cursorActive = false, externalIndex = null;
  let width = 0, height = 0, dpr = 1;
  let zoomWidth = 0;
  let targetScales = [[0, 1], [0, 1]];
  let currScales = [[0, 1], [0, 1]];
  let shown = [], seriesAlpha = lines.map(() => 0);
  let drag = null, brush = null, touch = null, timer = 0;
  let animX = null, animY = null, animAlpha = 0, lastFrameTime = 0, rafId = 0;
  let baseDirty = true, lastReadoutKey = '';
  let bgRgb = [253, 253, 251], paperColor = '#fdfdfb', inkColor = '#191715', ink2Color = '#35312d', ink3Color = '#68635c', inkMetaColor = '#68635c', gridLineColor = '#e6e1d5', gridZeroColor = '#8b8579', ruleColor = '#d3cdc1', profitColor = '#d62828', lossColor = '#0f766e', pillBg = '#191715', pillFg = '#fdfdfb', fontSans = 'system-ui, sans-serif', fontMono = 'ui-monospace, monospace', squareMarkers = true;
  let rangeGroup = null, rangePill = null, rangeMeta = null, resetBtn = null, presetButtons = [];

  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  // ai coding: 跨年视图合并历年累计曲线并在日期读数中显示年份 2026/12/31: 17:26
  const spansYears = () => chartDates[low].slice(0, 4) !== chartDates[high].slice(0, 4);
  const isCumulative = () => start != null && end != null && chartDates[start].slice(0, 4) !== chartDates[end].slice(0, 4);
  const seriesValues = line => (isCumulative() && line.allValues) ? line.allValues : line.values;
  const seriesName = line => (isCumulative() && line.allName) ? line.allName : line.name;
  const seriesDelta = (line, v0, v1) => {
    if (line.compound) {
      const base = 1 + v0 / 100;
      if (base > 0) return ((1 + v1 / 100) / base - 1) * 100;
    }
    return v1 - v0;
  };
  const dateLabel = date => spansYears() ? date : date.slice(5).replace('-', '/');
  const padTop = 20, padBottom = 34;
  const plotLeft = () => 2;
  const plotRight = () => Math.max(4, width - 2);
  const plotWidth = () => Math.max(1, plotRight() - plotLeft());
  const dataInset = 8;
  const dataLeft = () => Math.min(plotRight(), plotLeft() + dataInset);
  const dataRight = () => Math.max(dataLeft(), plotRight() - dataInset);
  const dataWidth = () => Math.max(1, dataRight() - dataLeft());
  const plotBottom = () => Math.max(padTop + 20, height - padBottom);
  const dayAt = frac => {
    const f = clamp(frac, 0, dayNums.length - 1);
    const i0 = Math.floor(f), i1 = Math.min(dayNums.length - 1, i0 + 1);
    return dayNums[i0] + (dayNums[i1] - dayNums[i0]) * (f - i0);
  };
  const px = i => {
    if (animHigh <= animLow) return width / 2;
    const ld = dayAt(animLow), rd = dayAt(animHigh);
    const span = Math.max(0.001, rd - ld);
    return dataLeft() + (dayAt(i) - ld) / span * dataWidth();
  };
  const py = (value, axis = 0) => {
    const [min, max] = currScales[axis];
    return padTop + (max - value) / Math.max(1e-9, max - min) * (plotBottom() - padTop);
  };
  const indexAt = x => {
    if (low === high) return low;
    let lo = low, hi = high;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (px(mid) < x) lo = mid;
      else hi = mid;
    }
    return Math.abs(px(lo) - x) <= Math.abs(px(hi) - x) ? lo : hi;
  };
  const fmtValue = (value, line) => (line.unit === '%' && value > 0 && options.signed ? '+' : '') + value.toFixed(2) + line.unit;
  const fmtDelta = (value, unit) => (value > 0 ? '+' : '') + value.toFixed(2) + unit;
  const defaultIndex = () => {
    if (!options.area) return high;
    const vals = seriesValues(lines[0]);
    let min = Infinity, result = high;
    for (let i = low; i <= high; i++) {
      if (Number.isFinite(vals[i]) && vals[i] < min) { min = vals[i]; result = i; }
    }
    return result;
  };
  function readThemeTokens() {
    const cs = getComputedStyle(document.documentElement);
    paperColor = cs.getPropertyValue('--plate').trim() || paperColor;
    inkColor = cs.getPropertyValue('--ink').trim() || inkColor;
    ink2Color = cs.getPropertyValue('--ink-2').trim() || ink2Color;
    ink3Color = cs.getPropertyValue('--ink-3').trim() || ink3Color;
    inkMetaColor = cs.getPropertyValue('--ink-meta').trim() || inkMetaColor;
    gridLineColor = cs.getPropertyValue('--grid-line').trim() || gridLineColor;
    gridZeroColor = cs.getPropertyValue('--grid-zero').trim() || gridZeroColor;
    ruleColor = cs.getPropertyValue('--rule').trim() || ruleColor;
    profitColor = cs.getPropertyValue('--profit').trim() || profitColor;
    lossColor = cs.getPropertyValue('--loss').trim() || lossColor;
    pillBg = cs.getPropertyValue('--chart-pill-bg').trim() || inkColor;
    pillFg = cs.getPropertyValue('--chart-pill-ink').trim() || paperColor;
    fontSans = cs.getPropertyValue('--font-sans').trim() || fontSans;
    fontMono = cs.getPropertyValue('--font-outlier').trim() || fontMono;
    squareMarkers = (cs.getPropertyValue('--chart-square').trim() || '1') !== '0';
    const section = host.closest('.section') || document.body;
    const rawBg = getComputedStyle(section).backgroundColor;
    const parsed = parseRgbTriplet(rawBg);
    bgRgb = rawBg && rawBg !== 'transparent' && !rawBg.endsWith(', 0)') ? parsed : hexToRgb(paperColor);
  }
  // ai coding: 列出快捷时间窗及 2026 起历年独立按钮，当年暂无快照时禁用年初至今 2027/01/01: 10:55
  function computePresets() {
    const endDay = dayNums[periodEnd];
    const endYear = chartDates[periodEnd].slice(0, 4);
    const findFrom = minDay => {
      for (let i = periodStart; i <= periodEnd; i++) if (dayNums[i] >= minDay) return i;
      return periodEnd;
    };
    const defs = [
      { id: '1m', label: '1月', start: periodStart, end: periodEnd, first: findFrom(endDay - 31), last: periodEnd },
      { id: '3m', label: '3月', start: periodStart, end: periodEnd, first: findFrom(endDay - 92), last: periodEnd },
      { id: '6m', label: '6月', start: periodStart, end: periodEnd, first: findFrom(endDay - 183), last: periodEnd },
      {
        id: 'ytd',
        label: '年初至今',
        start: periodStart,
        end: periodEnd,
        first: findFrom(Date.parse(endYear + '-01-01T00:00:00Z') / 86400000),
        last: periodEnd,
        disabled: isDefaultReportRange() && !hasReportYearData,
      },
    ];
    if (isDefaultReportRange()) {
      const yearBounds = new Map();
      for (let i = 0; i < data.d.length; i++) {
        const y = Number(data.d[i].slice(0, 4));
        if (y < 2026 || y >= reportYear) continue;
        const ci = snapToChart[i];
        if (!yearBounds.has(y)) yearBounds.set(y, { first: ci, last: ci });
        else yearBounds.get(y).last = ci;
      }
      for (const [y, b] of [...yearBounds.entries()].sort((a, b) => a[0] - b[0])) {
        defs.push({ id: String(y), label: String(y), start: b.first, end: b.last, first: b.first, last: b.last });
      }
    }
    defs.push({ id: 'all', label: '全部', start: fullStart, end: fullEnd, first: fullStart, last: fullEnd });
    return defs;
  }
  function syncRangeUi(instant = false) {
    if (!rangesBar) return;
    const isPresetWindow = low === presetLow && high === presetHigh;
    if (resetBtn) resetBtn.hidden = isPresetWindow && !brush;
    const showYear = spansYears() || chartDates[low].slice(0, 4) !== String(reportYear);
    const metaFmt = date => showYear ? date : date.slice(5).replace('-', '/');
    if (rangeMeta) rangeMeta.textContent = `${metaFmt(chartDates[low])} – ${metaFmt(chartDates[high])} · ${high - low + 1}点`;
    let activeBtn = null;
    presetButtons.forEach(btn => {
      const pressed = !btn.disabled && isPresetWindow && btn.dataset.preset === activeRangePreset;
      btn.setAttribute('aria-pressed', String(pressed));
      if (pressed) activeBtn = btn;
    });
    rangePill.hidden = !activeBtn;
    positionPill(rangeGroup, rangePill, activeBtn, instant);
  }
  function buildRangesBar() {
    if (!options.ranges) return;
    if (!rangesBar) {
      const targetSection = host.closest('.section');
      rangesBar = document.createElement('div');
      rangesBar.className = 'line-ranges';
      rangesBar.id = 'chartRangesBar';
      if (targetSection) {
        const outMargin = getComputedStyle(targetSection).getPropertyValue('--section-out').trim();
        if (outMargin) rangesBar.style.setProperty('--ranges-out', outMargin);
        targetSection.before(rangesBar);
      } else {
        host.before(rangesBar);
      }
    }
    const defs = computePresets();
    rangeGroup = document.createElement('div');
    rangeGroup.className = 'line-range-group';
    rangeGroup.setAttribute('role', 'group');
    rangeGroup.setAttribute('aria-label', '时间范围');
    rangePill = document.createElement('i');
    rangePill.className = 'line-range-pill';
    rangePill.setAttribute('aria-hidden', 'true');
    rangeGroup.append(rangePill);
    // ai coding: 切换预设同步至所有折线，无数据当年禁用年初至今 2027/01/01: 10:55
    presetButtons = defs.map(def => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'line-range-btn';
      btn.dataset.preset = def.id;
      btn.textContent = def.label;
      if (def.disabled) {
        btn.disabled = true;
        btn.title = `${reportYear}年暂无快照数据`;
      }
      btn.setAttribute('aria-pressed', String(!def.disabled && def.id === activeRangePreset));
      btn.onclick = () => { if (!btn.disabled) syncChartWindow(def.id); };
      rangeGroup.append(btn);
      return btn;
    });
    const right = document.createElement('div');
    right.style.cssText = 'display:flex;align-items:center;gap:8px;min-width:0;';
    resetBtn = document.createElement('button');
    resetBtn.type = 'button';
    resetBtn.className = 'line-reset-btn';
    resetBtn.textContent = '重置视图';
    resetBtn.hidden = true;
    resetBtn.onclick = () => syncChartWindow(activeRangePreset);
    rangeMeta = document.createElement('span');
    rangeMeta.className = 'line-range-meta';
    right.append(rangeMeta, resetBtn);
    rangesBar.replaceChildren(right, rangeGroup);
    requestAnimationFrame(() => syncRangeUi(true));
  }
  function computeTargetScales() {
    const active = lines.flatMap((line, i) => {
      if (!shown[i] && seriesAlpha[i] < 0.02) return [];
      const vals = seriesValues(line);
      let min = Infinity, max = -Infinity;
      for (let p = low; p <= high; p++) {
        const v = vals[p];
        if (!Number.isFinite(v)) continue;
        if (v < min) min = v;
        if (v > max) max = v;
      }
      return min === Infinity ? [] : [{ line, i, min, max }];
    });
    return [0, 1].map(axis => {
      const group = active.filter(item => (item.line.axis || 0) === axis);
      if (!group.length) return [0, 1];
      let min = Math.min(...group.map(item => item.min));
      let max = Math.max(...group.map(item => item.max));
      if (options.area && axis === 0) {
        max = Math.max(0, max);
        const span = Math.max(1, max - min);
        return [min - span * 0.12, max + span * 0.04];
      }
      if (options.smartPadding) {
        const span = max - min;
        const pad = Math.max(span * 0.16, 1.5);
        return [min - pad, max + pad];
      }
      const span = max - min || Math.abs(max) || 1;
      const pad = span * 0.12;
      return [min - pad, max + pad];
    });
  }
  function snapScales() {
    targetScales = computeTargetScales();
    currScales = targetScales.map(s => [...s]);
  }
  // ai coding: 按预设起止边界切换当年、指定自然年或跨年全部窗口 2027/01/01: 10:55
  function setPresetWindow(preset) {
    const defs = computePresets();
    const match = defs.find(def => def.id === preset && !def.disabled)
      || defs.find(def => !def.disabled)
      || defs[defs.length - 1];
    activeRangePreset = match.id;
    start = match.start;
    end = match.end;
    low = presetLow = match.first;
    high = presetHigh = match.last;
    options.setRange?.(start, end);
    options.onWindowChange?.(low, high, start, end);
    zoomWidth = Math.max(1, high - low);
    index = defaultIndex();
    cursorActive = false;
    externalIndex = null;
    brush = null;
  }
  function changeRange(first, last, earliest) {
    periodStart = first;
    periodEnd = last;
    fullStart = earliest;
    fullEnd = last;
    setPresetWindow(activeRangePreset);
    animLow = low;
    animHigh = high;
    animAlpha = 0;
    shown = lines.map(line => !line.money || moneyVisible ?
      (moneyVisible ? line.enabled !== false : !line.money) : false);
    seriesAlpha = shown.map(flag => flag ? 1 : 0);
    legend.replaceChildren(...lines.flatMap((line, i) => {
      if ((line.money && !moneyVisible) || options.area) return [];
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = line.name;
      button.style.setProperty('--line', line.color);
      button.setAttribute('aria-pressed', String(shown[i]));
      button.onclick = () => {
        shown[i] = !shown[i];
        button.setAttribute('aria-pressed', String(shown[i]));
        targetScales = computeTargetScales();
        if (prefersReducedMotion()) {
          seriesAlpha[i] = shown[i] ? 1 : 0;
          currScales = targetScales.map(s => [...s]);
        }
        baseDirty = true;
        kick();
      };
      return [button];
    }));
    buildRangesBar();
    snapScales();
    baseDirty = true;
    lastReadoutKey = '';
    readThemeTokens();
    renderNow();
  }
  // ai coding: 复用同一窗口计算处理按钮切换 2026/12/31: 17:12
  function applyPreset(preset) {
    if (start == null) return;
    setPresetWindow(preset);
    if (prefersReducedMotion()) {
      animLow = low;
      animHigh = high;
    }
    targetScales = computeTargetScales();
    if (prefersReducedMotion()) currScales = targetScales.map(s => [...s]);
    baseDirty = true;
    lastReadoutKey = '';
    syncRangeUi();
    kick();
  }
  function syncCursor(nextIndex) {
    externalIndex = nextIndex == null ? null : clamp(nextIndex, low, high);
    if (externalIndex != null) index = externalIndex;
    kick();
  }
  function measureAndDraw(flush = false) {
    const { clientWidth, clientHeight } = plot;
    if (!clientWidth || !clientHeight) return;
    const nextDpr = Math.min(window.devicePixelRatio || 1, 3);
    if (flush) {
      cursorActive = false;
      externalIndex = null;
      animAlpha = 0;
      animLow = low;
      animHigh = high;
      snapScales();
    }
    if (clientWidth === width && clientHeight === height && nextDpr === dpr && !flush) return;
    width = clientWidth;
    height = clientHeight;
    dpr = nextDpr;
    baseCanvas.width = Math.round(width * dpr);
    baseCanvas.height = Math.round(height * dpr);
    overlayCanvas.width = Math.round(width * dpr);
    overlayCanvas.height = Math.round(height * dpr);
    baseCtx.setTransform(baseCanvas.width / width, 0, 0, baseCanvas.height / height, 0, 0);
    ovCtx.setTransform(overlayCanvas.width / width, 0, 0, overlayCanvas.height / height, 0, 0);
    readThemeTokens();
    baseDirty = true;
    syncRangeUi(true);
    renderNow();
  }
  function visibleRecords() {
    const lo = Math.max(start, Math.floor(animLow));
    const hi = Math.min(end, Math.ceil(animHigh));
    return lines.flatMap((line, i) => {
      const alpha = seriesAlpha[i];
      if (!shown[i] && alpha < 0.02) return [];
      const vals = seriesValues(line);
      let min = null, max = null;
      for (let p = lo; p <= hi; p++) {
        const v = vals[p];
        if (!Number.isFinite(v)) continue;
        if (min == null || v < vals[min]) min = p;
        if (max == null || v > vals[max]) max = p;
      }
      return min == null ? [] : [{ line, i, min, max, alpha }];
    });
  }
  function drawBase(records) {
    const ctx = baseCtx;
    ctx.clearRect(0, 0, width, height);
    if (!width || start == null) return;
    const mobile = window.innerWidth <= 600;
    const bottom = plotBottom();
    const pLeft = plotLeft(), pRight = plotRight();
    const primaryRecords = records.filter(r => r.alpha > 0.02);
    const activeAxes = new Set(primaryRecords.map(r => r.line.axis || 0));
    const singleAxis = activeAxes.size === 1 ? [...activeAxes][0] : 0;
    const [zMin, zMax] = currScales[singleAxis];
    const hasZero = zMin < 0 && zMax > 0;
    const zeroY = hasZero ? py(0, singleAxis) : null;

    ctx.font = `10px ${fontSans}`;
    ctx.lineWidth = 1;
    // Gridlines (1px solid, quiet)
    const ticks = options.grid ? 4 : 3;
    ctx.strokeStyle = gridLineColor;
    ctx.beginPath();
    for (let i = 0; i <= ticks; i++) {
      const y = Math.round(padTop + (bottom - padTop) * i / ticks) + 0.5;
      if (zeroY != null && Math.abs(y - zeroY) < 18) continue;
      ctx.moveTo(pLeft, y);
      ctx.lineTo(pRight, y);
    }
    ctx.stroke();

    // Axis ticks on desktop
    if (!mobile && primaryRecords.length) {
      for (let i = 0; i <= ticks; i++) {
        const y = Math.round(padTop + (bottom - padTop) * i / ticks) + 0.5;
        if (zeroY != null && Math.abs(y - zeroY) < 18) continue;
        for (const axis of [0, 1]) {
          const rec = primaryRecords.find(r => (r.line.axis || 0) === axis);
          if (!rec) continue;
          const [min, max] = currScales[axis];
          const v = max - (max - min) * i / ticks;
          ctx.textAlign = axis ? 'right' : 'left';
          ctx.fillStyle = inkMetaColor;
          ctx.fillText((Math.abs(v) < 0.05 ? '0' : v.toFixed(1)) + rec.line.unit, axis ? pRight - 2 : pLeft + 2, y - 4);
        }
      }
    }

    // Zero baseline anchor
    if (zeroY != null) {
      const y = Math.round(zeroY) + 0.5;
      ctx.strokeStyle = gridZeroColor;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pLeft, y);
      ctx.lineTo(pRight, y);
      ctx.stroke();
      const rec = primaryRecords.find(r => (r.line.axis || 0) === singleAxis);
      if (rec && !mobile) {
        ctx.textAlign = singleAxis ? 'right' : 'left';
        ctx.fillStyle = ink2Color;
        ctx.fillText('0' + rec.line.unit, singleAxis ? pRight - 2 : pLeft + 2, y - 4);
      }
    }

    // Honest truncated-axis note for non-zero-based position chart
    if (options.smartPadding && primaryRecords.length === 1) {
      const [sMin, sMax] = currScales[primaryRecords[0].line.axis || 0];
      if (sMin > 1) {
        ctx.textAlign = mobile ? 'left' : 'right';
        ctx.fillStyle = ink3Color;
        ctx.fillText(`纵轴 ${Math.floor(sMin)}%–${Math.ceil(sMax)}%`, mobile ? pLeft + 2 : pRight - 2, padTop - 7);
      }
    }

    // Bottom X hairline
    ctx.strokeStyle = ruleColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pLeft, Math.round(bottom) + 0.5);
    ctx.lineTo(pRight, Math.round(bottom) + 0.5);
    ctx.stroke();

    // ai coding: 跨年图使用年份刻度，短区间保留月日且去除重复刻度 2026/12/31: 17:12
    const labelCount = Math.min(high - low, Math.max(1, Math.floor(width / (mobile ? 82 : 120))));
    const ld = dayAt(animLow), rd = dayAt(animHigh);
    const ticksByLabel = new Map();
    if (spansYears()) {
      for (let p = low; p <= high; p++) {
        ticksByLabel.set(chartDates[p].slice(0, 4), p);
      }
    } else {
      for (let i = 0; i <= labelCount; i++) {
        const targetDay = ld + (rd - ld) * (i / Math.max(1, labelCount));
        let best = low, bestDist = Infinity;
        for (let p = low; p <= high; p++) {
          const distance = Math.abs(dayNums[p] - targetDay);
          if (distance < bestDist) { bestDist = distance; best = p; }
        }
        ticksByLabel.set(dateLabel(chartDates[best]), best);
      }
    }
    ctx.fillStyle = inkMetaColor;
    ctx.textAlign = 'left';
    let labelRight = -8;
    for (const [label, p] of ticksByLabel) {
      const x = px(p);
      if (x < pLeft - 1 || x > pRight + 1) continue;
      const textWidth = ctx.measureText(label).width;
      const left = clamp(x - textWidth / 2, pLeft, pRight - textWidth);
      if (left < labelRight + 8) continue;
      ctx.fillText(label, left, bottom + 17);
      labelRight = left + textWidth;
    }

    // ai coding: 跨年全部视图连续连接年末锚点与日度快照（超过10天自动虚线桥接） 2026/12/31: 17:26
    const singleVisible = primaryRecords.length === 1;
    const drawLo = Math.max(start, Math.floor(animLow) - 1);
    const drawHi = Math.min(end, Math.ceil(animHigh) + 1);
    ctx.save();
    ctx.beginPath();
    ctx.rect(pLeft, padTop - 4, plotWidth(), bottom - padTop + 8);
    ctx.clip();

    for (const rec of primaryRecords) {
      const { line, alpha } = rec;
      const vals = seriesValues(line);
      const axis = line.axis || 0;
      const [lr, lg, lb] = hexToRgb(line.color);

      // Single-series fade-fill (sanctioned gentle gradient)
      if (singleVisible || options.area) {
        let firstX = null, lastX = null;
        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.beginPath();
        for (let p = drawLo; p <= drawHi; p++) {
          const v = vals[p];
          if (!Number.isFinite(v)) continue;
          const x = px(p), y = py(v, axis);
          if (firstX == null) { firstX = x; ctx.moveTo(x, y); }
          else ctx.lineTo(x, y);
          lastX = x;
        }
        if (firstX != null) {
          if (options.area) {
            ctx.lineTo(lastX, padTop);
            ctx.lineTo(firstX, padTop);
            ctx.closePath();
            const grad = ctx.createLinearGradient(0, padTop, 0, bottom);
            grad.addColorStop(0, `rgba(${lr},${lg},${lb},0.02)`);
            grad.addColorStop(1, `rgba(${lr},${lg},${lb},0.22)`);
            ctx.fillStyle = grad;
          } else {
            ctx.lineTo(lastX, bottom);
            ctx.lineTo(firstX, bottom);
            ctx.closePath();
            const grad = ctx.createLinearGradient(0, padTop, 0, bottom);
            grad.addColorStop(0, `rgba(${lr},${lg},${lb},0.13)`);
            grad.addColorStop(1, `rgba(${lr},${lg},${lb},0.005)`);
            ctx.fillStyle = grad;
          }
          ctx.fill();
        }
        ctx.restore();
      }

      // Stroke with honest dashed bridges over snapshot gaps > 10 days
      ctx.save();
      ctx.strokeStyle = line.color;
      ctx.lineWidth = mobile ? 1.6 : 2;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      let prevP = null;
      for (let p = drawLo; p <= drawHi; p++) {
        const v = vals[p];
        if (!Number.isFinite(v)) continue;
        if (prevP != null) {
          const isGap = dayNums[p] - dayNums[prevP] > 10;
          ctx.globalAlpha = isGap ? alpha * 0.48 : alpha;
          ctx.setLineDash(isGap ? [3, 3] : []);
          ctx.beginPath();
          ctx.moveTo(px(prevP), py(vals[prevP], axis));
          ctx.lineTo(px(p), py(v, axis));
          ctx.stroke();
        }
        prevP = p;
      }
      ctx.setLineDash([]);
      ctx.restore();
    }
    ctx.restore();

    // ai coding: 每年12月31日强制标为亮红点，其余稀疏历史节点保留主题色标记 2026/12/31: 22:22
    const yearEndDotColor = '#ff2a2a';
    const isDec31 = p => chartDates[p]?.endsWith('-12-31');
    const allMarkers = [];
    const yearEndMarkers = [];
    const extremeGroups = [];
    for (const rec of primaryRecords) {
      if (rec.alpha < 0.35) continue;
      const { line, min, max, alpha } = rec;
      const vals = seriesValues(line);
      const axis = line.axis || 0;
      const visLo = Math.max(start, Math.floor(animLow));
      const visHi = Math.min(end, Math.ceil(animHigh));
      const validPs = [];
      for (let p = visLo; p <= visHi; p++) {
        if (Number.isFinite(vals[p])) validPs.push(p);
      }
      for (let k = 0; k < validPs.length; k++) {
        const p = validPs[k];
        if (p === min || p === max) continue;
        const dec31 = isDec31(p);
        if (!dec31) {
          if (!isCumulative() || chartDates[p] >= '2026-01-01') continue;
          const prevGap = k > 0 ? dayNums[p] - dayNums[validPs[k - 1]] : Infinity;
          const nextGap = k + 1 < validPs.length ? dayNums[validPs[k + 1]] - dayNums[p] : Infinity;
          if (prevGap <= 10 || nextGap <= 10) continue;
        }
        const x = px(p);
        if (x < pLeft - 2 || x > pRight + 2) continue;
        yearEndMarkers.push({ x, y: py(vals[p], axis), color: line.color, alpha, yearEnd: dec31 });
      }
      const pts = min === max ? [{ p: max, isMax: true }] : [{ p: max, isMax: true }, { p: min, isMax: false }];
      for (const { p, isMax } of pts) {
        const x = px(p);
        if (x < pLeft - 2 || x > pRight + 2) continue;
        const y = py(vals[p], axis);
        allMarkers.push({ p, isMax, x, y, color: line.color, alpha, text: fmtValue(vals[p], line), yearEnd: isDec31(p) });
      }
    }
    const sortedMarkers = [...allMarkers].sort((a, b) => (b.isMax - a.isMax) || (a.x - b.x) || (a.y - b.y));
    for (const m of sortedMarkers) {
      const grp = extremeGroups.find(g =>
        g.isMax === m.isMax && (
          (g.items.some(it => it.p === m.p) && Math.abs(m.y - g.anchorY) <= 48) ||
          (Math.abs(m.x - g.anchorX) <= 22 && Math.abs(m.y - g.anchorY) <= 44)
        )
      );
      if (grp) {
        grp.items.push(m);
        grp.anchorX = grp.items.reduce((s, it) => s + it.x, 0) / grp.items.length;
        grp.anchorY = grp.items.reduce((s, it) => s + it.y, 0) / grp.items.length;
        grp.topMarkerY = Math.min(...grp.items.map(it => it.y));
        grp.botMarkerY = Math.max(...grp.items.map(it => it.y));
      } else {
        extremeGroups.push({
          isMax: m.isMax,
          items: [m],
          anchorX: m.x,
          anchorY: m.y,
          topMarkerY: m.y,
          botMarkerY: m.y,
        });
      }
    }
    // Sort merged rows top-to-bottom for visual correspondence; place larger groups first
    for (const g of extremeGroups) g.items.sort((a, b) => a.y - b.y);
    extremeGroups.sort((a, b) => (b.items.length - a.items.length) || (b.isMax - a.isMax) || (a.anchorX - b.anchorX));

    // ai coding: 合并极值与年末标记，统一用于避让和绘制 2026/12/31: 17:12
    const markers = [...allMarkers, ...yearEndMarkers];
    const overlapArea = (ax, ay, aw, ah, bx, by, bw, bh) => {
      const ox = Math.min(ax + aw, bx + bw) - Math.max(ax, bx);
      const oy = Math.min(ay + ah, by + bh) - Math.max(ay, by);
      return ox > 0 && oy > 0 ? ox * oy : 0;
    };
    const placedBoxes = [];
    const cardsToDraw = [];
    ctx.font = `600 10px ${fontMono}`;
    for (const g of extremeGroups) {
      const maxTw = Math.max(...g.items.map(it => ctx.measureText(it.text).width));
      const boxW = Math.ceil(maxTw + 15);
      const rowH = g.items.length > 1 ? 13 : 14;
      const padY = g.items.length > 1 ? 3 : 1;
      const boxH = g.items.length * rowH + padY * 2;
      const xMin = pLeft + 1;
      const xMax = Math.max(xMin, pRight - boxW - 1);
      const minY = padTop - 2;
      const maxY = Math.max(minY, bottom - boxH - 2);
      const aboveY = g.topMarkerY - boxH - 7;
      const belowY = g.botMarkerY + 7;
      const fitsAbove = aboveY >= minY && aboveY <= maxY;
      const fitsBelow = belowY >= minY && belowY <= maxY;
      const primaryYs = [];
      if (g.isMax) {
        if (fitsAbove) primaryYs.push(aboveY);
        if (fitsBelow) primaryYs.push(belowY);
      } else {
        if (fitsBelow) primaryYs.push(belowY);
        if (fitsAbove) primaryYs.push(aboveY);
      }
      const steppedYs = [];
      const nearTop = g.anchorY < (padTop + bottom) / 2;
      const step = boxH + 4;
      if (nearTop) {
        for (let sy = Math.max(minY, belowY); sy <= maxY; sy += step) steppedYs.push(sy);
      } else {
        for (let sy = Math.min(maxY, aboveY); sy >= minY; sy -= step) steppedYs.push(sy);
      }
      steppedYs.push(clamp(g.isMax ? aboveY : belowY, minY, maxY));

      const sideSign = g.anchorX > (pLeft + pRight) / 2 ? -1 : 1;
      const xOffsets = [0, sideSign * (boxW * 0.6 + 8), -sideSign * (boxW * 0.6 + 8), sideSign * (boxW + 10), -sideSign * (boxW + 10)];
      const candidates = [];
      for (const y of primaryYs) candidates.push({ x: clamp(g.anchorX - boxW / 2, xMin, xMax), y, dx: 0 });
      for (const dx of xOffsets.slice(1)) {
        for (const y of primaryYs) candidates.push({ x: clamp(g.anchorX + dx - boxW / 2, xMin, xMax), y, dx });
      }
      for (const y of steppedYs) {
        candidates.push({ x: clamp(g.anchorX - boxW / 2, xMin, xMax), y, dx: 0 });
        for (const dx of xOffsets.slice(1, 3)) {
          candidates.push({ x: clamp(g.anchorX + dx - boxW / 2, xMin, xMax), y, dx });
        }
      }

      let best = { x: clamp(g.anchorX - boxW / 2, xMin, xMax), y: clamp(g.isMax ? aboveY : belowY, minY, maxY) };
      let bestScore = Infinity;
      for (const c of candidates) {
        let hitBox = 0;
        for (const b of placedBoxes) hitBox += overlapArea(c.x - 2, c.y - 2, boxW + 4, boxH + 4, b.x, b.y, b.w, b.h);
        let hitDot = 0;
        // ai coding: 排布极值读数时避开年末点 2026/12/31: 17:12
        for (const m of markers) hitDot += overlapArea(c.x - 1, c.y - 1, boxW + 2, boxH + 2, m.x - 5.5, m.y - 5.5, 11, 11);
        const dist = Math.hypot(c.x + boxW / 2 - g.anchorX, (c.y + boxH / 2) - g.anchorY);
        const score = hitBox * 20 + hitDot * 4 + dist * 0.01;
        if (hitBox === 0 && hitDot === 0) {
          best = c;
          break;
        }
        if (score < bestScore) {
          bestScore = score;
          best = c;
        }
      }
      placedBoxes.push({ x: best.x, y: best.y, w: boxW, h: boxH });
      cardsToDraw.push({ g, bx: best.x, by: best.y, boxW, boxH, rowH, padY });
    }

    // Leader lines (when card was nudged or stepped away from its anchor)
    for (const card of cardsToDraw) {
      const { g, bx, by, boxW, boxH } = card;
      const alpha = Math.max(...g.items.map(it => it.alpha));
      const ay = by >= g.botMarkerY ? g.botMarkerY : by + boxH <= g.topMarkerY ? g.topMarkerY : g.anchorY;
      const ex = clamp(g.anchorX, bx, bx + boxW);
      const ey = clamp(ay, by, by + boxH);
      if (Math.hypot(ex - g.anchorX, ey - ay) <= 10) continue;
      ctx.save();
      ctx.globalAlpha = alpha * 0.65;
      ctx.strokeStyle = ruleColor;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(g.anchorX, ay);
      ctx.lineTo(ex, ey);
      ctx.stroke();
      ctx.restore();
    }

    // ai coding: 每年12月31日以亮红方块置于顶层绘制，其余节点沿用主题标记 2026/12/31: 22:29
    const drawMarker = m => {
      ctx.save();
      ctx.globalAlpha = m.alpha;
      ctx.fillStyle = paperColor;
      if (m.yearEnd) {
        ctx.fillRect(m.x - 5, m.y - 5, 10, 10);
        ctx.fillStyle = yearEndDotColor;
        ctx.fillRect(m.x - 3.5, m.y - 3.5, 7, 7);
      } else if (squareMarkers) {
        ctx.fillRect(m.x - 4.5, m.y - 4.5, 9, 9);
        ctx.fillStyle = m.color;
        ctx.fillRect(m.x - 3, m.y - 3, 6, 6);
      } else {
        ctx.beginPath(); ctx.arc(m.x, m.y, 4.4, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = m.color;
        ctx.beginPath(); ctx.arc(m.x, m.y, 2.8, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
    };
    for (const m of markers) if (!m.yearEnd) drawMarker(m);
    for (const m of markers) if (m.yearEnd) drawMarker(m);

    // Ink-ruled single/merged min/max tag cards
    for (const card of cardsToDraw) {
      const { g, bx, by, boxW, boxH, rowH, padY } = card;
      const cardAlpha = Math.max(...g.items.map(it => it.alpha));
      ctx.save();
      ctx.globalAlpha = cardAlpha;
      ctx.fillStyle = paperColor;
      ctx.fillRect(bx, by, boxW, boxH);
      ctx.strokeStyle = ruleColor;
      ctx.lineWidth = 1;
      ctx.strokeRect(Math.round(bx) + 0.5, Math.round(by) + 0.5, Math.round(boxW) - 1, Math.round(boxH) - 1);
      ctx.font = `600 10px ${fontMono}`;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      for (let idx = 0; idx < g.items.length; idx++) {
        const it = g.items[idx];
        const ry = by + padY + idx * rowH + rowH / 2;
        ctx.globalAlpha = it.alpha;
        ctx.fillStyle = it.color;
        ctx.fillRect(bx + 4, ry - 2.5, 5, 5);
        ctx.fillStyle = inkColor;
        ctx.fillText(it.text, bx + 11.5, ry + 0.5);
      }
      ctx.textBaseline = 'alphabetic';
      ctx.restore();
    }
  }
  function drawPill(ctx, text, cx, y, bg, fg, align = 'center') {
    ctx.font = `600 10px ${fontMono}`;
    const tw = ctx.measureText(text).width;
    const pw = tw + 10, ph = 16;
    const pxLeft = align === 'left' ? cx : align === 'right' ? cx - pw : cx - pw / 2;
    const bx = clamp(pxLeft, plotLeft(), Math.max(plotLeft(), plotRight() - pw));
    const by = clamp(y, 1, height - ph - 1);
    ctx.fillStyle = bg;
    ctx.fillRect(bx, by, pw, ph);
    ctx.fillStyle = fg;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, bx + 5, by + ph / 2 + 0.5);
    ctx.textBaseline = 'alphabetic';
    return { x: bx, w: pw };
  }
  function drawOverlay(records) {
    const ctx = ovCtx;
    ctx.clearRect(0, 0, width, height);
    if (!width || start == null) return;
    const bottom = plotBottom();
    const pLeft = plotLeft(), pRight = plotRight();
    const visible = records.filter(r => r.alpha > 0.15);
    const [ir, ig, ib] = hexToRgb(inkColor);

    // Brush range selection overlay
    if (brush) {
      const lo = Math.min(brush.a, brush.b), hi = Math.max(brush.a, brush.b);
      const x1 = clamp(px(lo), pLeft, pRight);
      const x2 = clamp(px(hi), pLeft, pRight);
      // Dim outside
      ctx.fillStyle = `rgba(${bgRgb[0]},${bgRgb[1]},${bgRgb[2]},0.58)`;
      if (x1 > pLeft) ctx.fillRect(pLeft, padTop - 2, x1 - pLeft, bottom - padTop + 4);
      if (x2 < pRight) ctx.fillRect(x2, padTop - 2, pRight - x2, bottom - padTop + 4);
      // Inner subtle band
      ctx.fillStyle = `rgba(${ir},${ig},${ib},0.045)`;
      ctx.fillRect(x1, padTop, Math.max(1, x2 - x1), bottom - padTop);
      // Edge hairlines
      ctx.strokeStyle = `rgba(${ir},${ig},${ib},0.35)`;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(x1) + 0.5, padTop); ctx.lineTo(Math.round(x1) + 0.5, bottom);
      ctx.moveTo(Math.round(x2) + 0.5, padTop); ctx.lineTo(Math.round(x2) + 0.5, bottom);
      ctx.stroke();
      // Endpoint dots
      for (const { line, alpha } of visible) {
        const vals = seriesValues(line);
        const axis = line.axis || 0;
        const [lr, lg, lb] = hexToRgb(line.color);
        for (const p of [lo, hi]) {
          const v = vals[p];
          if (!Number.isFinite(v)) continue;
          const dx = px(p), dy = py(v, axis);
          ctx.fillStyle = `rgba(${lr},${lg},${lb},${0.18 * alpha})`;
          if (squareMarkers) {
            ctx.fillRect(dx - 8, dy - 8, 16, 16);
            ctx.fillStyle = paperColor;
            ctx.fillRect(dx - 5, dy - 5, 10, 10);
            ctx.fillStyle = line.color;
            ctx.fillRect(dx - 3.2, dy - 3.2, 6.4, 6.4);
          } else {
            ctx.beginPath(); ctx.arc(dx, dy, 9, 0, Math.PI * 2); ctx.fill();
            ctx.fillStyle = paperColor;
            ctx.beginPath(); ctx.arc(dx, dy, 4.8, 0, Math.PI * 2); ctx.fill();
            ctx.fillStyle = line.color;
            ctx.beginPath(); ctx.arc(dx, dy, 3.2, 0, Math.PI * 2); ctx.fill();
          }
        }
      }
      // Opaque backdrop over X-axis tick band so brush date pills never collide with underlying ticks
      ctx.fillStyle = `rgb(${bgRgb[0]},${bgRgb[1]},${bgRgb[2]})`;
      ctx.fillRect(0, bottom + 1, width, Math.max(0, height - bottom - 1));
      // Endpoint date pills
      // ai coding: 区间对比胶囊使用含年末点的日期轴 2026/12/31: 17:12
      const b1 = drawPill(ctx, dateLabel(chartDates[lo]), x1, bottom + 3, pillBg, pillFg, 'center');
      if (hi !== lo) {
        const targetCx = Math.max(x2, b1.x + b1.w + 26);
        drawPill(ctx, dateLabel(chartDates[hi]), targetCx, bottom + 3, pillBg, pillFg, 'center');
      }
      return;
    }

    if (animAlpha < 0.015 || animX == null) return;
    const cx = clamp(animX, pLeft, pRight);
    const activeIdx = clamp(index, low, high);

    // Active vs future soft veil
    ctx.fillStyle = `rgba(${bgRgb[0]},${bgRgb[1]},${bgRgb[2]},${(0.56 * animAlpha).toFixed(3)})`;
    if (cx < pRight) ctx.fillRect(cx, padTop - 2, pRight - cx, bottom - padTop + 4);

    // Vertical hairline (solid 1px, crisp instrument feel)
    ctx.strokeStyle = `rgba(${ir},${ig},${ib},${(0.28 * animAlpha).toFixed(3)})`;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(Math.round(cx) + 0.5, padTop);
    ctx.lineTo(Math.round(cx) + 0.5, bottom);
    ctx.stroke();

    // Horizontal snapped crosshair + Y pill (single visible series only)
    if (visible.length === 1) {
      const { line } = visible[0];
      const axis = line.axis || 0;
      const v = seriesValues(line)[activeIdx];
      if (Number.isFinite(v)) {
        const sy = animY != null ? animY : py(v, axis);
        ctx.strokeStyle = `rgba(${ir},${ig},${ib},${(0.18 * animAlpha).toFixed(3)})`;
        ctx.beginPath();
        ctx.moveTo(pLeft, Math.round(sy) + 0.5);
        ctx.lineTo(pRight, Math.round(sy) + 0.5);
        ctx.stroke();
        ctx.save();
        ctx.globalAlpha = Math.min(1, animAlpha * 1.6);
        drawPill(ctx, fmtValue(v, line), axis ? pRight - 2 : pLeft + 2, sy - 8, pillBg, pillFg, axis ? 'right' : 'left');
        ctx.restore();
      }
    }

    // 3-layer magnetic dot per visible series
    const activeDec31 = chartDates[activeIdx]?.endsWith('-12-31');
    for (const { line, alpha } of visible) {
      const v = seriesValues(line)[activeIdx];
      if (!Number.isFinite(v)) continue;
      const axis = line.axis || 0;
      const dy = py(v, axis);
      const dotColor = activeDec31 ? '#ff2a2a' : line.color;
      const [lr, lg, lb] = hexToRgb(dotColor);
      const scale = 0.88 + 0.12 * animAlpha;
      const hs = 9 * scale, ps = 5 * scale, cs = 3.2 * scale;
      ctx.fillStyle = `rgba(${lr},${lg},${lb},${(0.18 * animAlpha * alpha).toFixed(3)})`;
      if (squareMarkers || activeDec31) {
        ctx.fillRect(cx - hs, dy - hs, hs * 2, hs * 2);
        ctx.fillStyle = paperColor;
        ctx.globalAlpha = animAlpha * alpha;
        ctx.fillRect(cx - ps, dy - ps, ps * 2, ps * 2);
        ctx.strokeStyle = inkColor;
        ctx.lineWidth = 1;
        ctx.strokeRect(cx - ps, dy - ps, ps * 2, ps * 2);
        ctx.fillStyle = dotColor;
        ctx.fillRect(cx - cs, dy - cs, cs * 2, cs * 2);
      } else {
        ctx.beginPath(); ctx.arc(cx, dy, 10.5 * scale, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = paperColor;
        ctx.globalAlpha = animAlpha * alpha;
        ctx.beginPath(); ctx.arc(cx, dy, 5.4 * scale, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = dotColor;
        ctx.beginPath(); ctx.arc(cx, dy, 3.6 * scale, 0, Math.PI * 2); ctx.fill();
      }
      ctx.globalAlpha = 1;
    }

    // X-axis date pill with clean opaque backdrop band so it never collides with ticks
    ctx.save();
    ctx.fillStyle = `rgba(${bgRgb[0]},${bgRgb[1]},${bgRgb[2]},${Math.min(1, animAlpha * 1.6).toFixed(3)})`;
    ctx.fillRect(0, bottom + 1, width, Math.max(0, height - bottom - 1));
    ctx.globalAlpha = Math.min(1, animAlpha * 1.6);
    // ai coding: 光标定位年末点时显示完整日期 2026/12/31: 17:12
    drawPill(ctx, dateLabel(chartDates[activeIdx]), cx, bottom + 3, pillBg, pillFg, 'center');
    ctx.restore();
  }
  // ai coding: 跨年全部视图直接读取合并后的累计曲线与复利区间变化 2026/12/31: 17:26
  function updateReadout(records) {
    const visible = records.filter(r => r.alpha > 0.15);
    const cumulative = isCumulative();
    const makeEl = (tag, cls, text) => {
      const el = document.createElement(tag);
      if (cls) el.className = cls;
      if (text !== undefined) el.textContent = text;
      return el;
    };
    if (brush) {
      const lo = Math.min(brush.a, brush.b), hi = Math.max(brush.a, brush.b);
      const key = `B:${lo}:${hi}:${brush.pinned}:${cumulative}:${visible.map(r => r.i).join(',')}:${moneyVisible}`;
      if (key === lastReadoutKey) return;
      lastReadoutKey = key;
      const nodes = [makeEl('span', 'line-reading-date', `${dateLabel(chartDates[lo])} → ${dateLabel(chartDates[hi])}`)];
      for (const { line } of visible) {
        const vals = seriesValues(line);
        const v0 = vals[lo], v1 = vals[hi];
        const item = makeEl('span', 'line-reading-item');
        const sw = makeEl('i', 'line-reading-swatch');
        sw.style.background = line.color;
        item.append(sw, makeEl('span', 'line-reading-name', seriesName(line)));
        if (!Number.isFinite(v0) || !Number.isFinite(v1)) {
          item.append(makeEl('span', 'line-reading-val', '—'));
        } else {
          const delta = seriesDelta(line, v0, v1);
          item.append(makeEl('span', 'line-reading-delta ' + colorClass(delta), fmtDelta(delta, line.unit)));
        }
        nodes.push(item);
      }
      if (options.ranges && data.o) {
        let allSnaps = true;
        for (let p = lo; p <= hi; p++) {
          if (chartTimeline[p].snapIdx < 0) { allSnaps = false; break; }
        }
        if (allSnaps) {
          let peak = 0, maxDd = 0;
          for (let p = lo; p <= hi; p++) {
            const cur = data.o[chartTimeline[p].snapIdx] || 0;
            if (cur > peak) peak = cur;
            if (peak > 0) maxDd = Math.min(maxDd, (cur - peak) / peak * 100);
          }
          const ddItem = makeEl('span', 'line-reading-item');
          ddItem.append(makeEl('span', 'line-reading-name', '区间回撤'), makeEl('span', 'line-reading-delta down', maxDd.toFixed(2) + '%'));
          nodes.push(ddItem);
        }
      }
      if (brush.pinned) nodes.push(makeEl('span', 'line-reading-badge', '点击清除'));
      reading.replaceChildren(...nodes);
      return;
    }

    const activeIdx = clamp(index, low, high);
    const key = `P:${activeIdx}:${low}:${cumulative}:${visible.map(r => r.i).join(',')}:${moneyVisible}:${cursorActive || externalIndex != null}`;
    if (key === lastReadoutKey) return;
    lastReadoutKey = key;
    const nodes = [makeEl('span', 'line-reading-date', chartDates[activeIdx])];
    for (const { line } of visible) {
      const vals = seriesValues(line);
      const v = vals[activeIdx];
      const item = makeEl('span', 'line-reading-item');
      const sw = makeEl('i', 'line-reading-swatch');
      sw.style.background = line.color;
      if (!Number.isFinite(v)) {
        item.append(sw, makeEl('span', 'line-reading-name', seriesName(line)), makeEl('span', 'line-reading-val', '—'));
        nodes.push(item);
        continue;
      }
      item.append(sw, makeEl('span', 'line-reading-name', seriesName(line)), makeEl('span', 'line-reading-val', fmtValue(v, line)));
      const hideOriginDelta = cumulative && line.allValues && low === 0;
      if (!hideOriginDelta && activeIdx > low && Number.isFinite(vals[low]) && visible.length <= 2) {
        const dFromStart = seriesDelta(line, vals[low], v);
        if (Math.abs(dFromStart) >= 0.005) {
          const deltaLabel = options.area ? '' : `Δ${fmtDelta(dFromStart, line.unit)}`;
          if (deltaLabel) item.append(makeEl('span', 'line-reading-delta ' + colorClass(dFromStart), deltaLabel));
        }
      }
      nodes.push(item);
    }
    if (!cursorActive && externalIndex == null && options.ranges && !window.matchMedia?.('(hover: none)').matches) {
      nodes.push(makeEl('span', 'line-reading-hint', '拖拽对比区间'));
    }
    reading.replaceChildren(...nodes);
  }
  function renderNow() {
    if (!width || start == null) return;
    const records = visibleRecords();
    if (baseDirty) {
      drawBase(records);
      baseDirty = false;
    }
    drawOverlay(records);
    updateReadout(records);
  }
  function stepFrame(now) {
    rafId = 0;
    const dt = lastFrameTime ? clamp(now - lastFrameTime, 8, 50) : 16.67;
    lastFrameTime = now;
    const reduce = prefersReducedMotion();
    const kWindow = reduce ? 1 : 1 - Math.pow(0.72, dt / 16.67);
    const kCursor = reduce ? 1 : 1 - Math.pow(0.55, dt / 16.67);
    const kAlpha = reduce ? 1 : 1 - Math.pow(0.68, dt / 16.67);
    let moving = false;

    if (Math.abs(low - animLow) > 0.01 || Math.abs(high - animHigh) > 0.01) {
      animLow += (low - animLow) * kWindow;
      animHigh += (high - animHigh) * kWindow;
      baseDirty = true;
      moving = true;
    } else if (animLow !== low || animHigh !== high) {
      animLow = low; animHigh = high; baseDirty = true;
    }

    for (let i = 0; i < lines.length; i++) {
      const target = shown[i] ? 1 : 0;
      if (Math.abs(target - seriesAlpha[i]) > 0.01) {
        seriesAlpha[i] += (target - seriesAlpha[i]) * kWindow;
        baseDirty = true;
        moving = true;
      } else if (seriesAlpha[i] !== target) {
        seriesAlpha[i] = target; baseDirty = true;
      }
    }

    for (let axis = 0; axis < 2; axis++) {
      for (let slot = 0; slot < 2; slot++) {
        const diff = targetScales[axis][slot] - currScales[axis][slot];
        const eps = Math.max(1e-4, Math.abs(targetScales[axis][slot]) * 0.0005);
        if (Math.abs(diff) > eps) {
          currScales[axis][slot] += diff * kWindow;
          baseDirty = true;
          moving = true;
        } else if (diff !== 0) {
          currScales[axis][slot] = targetScales[axis][slot];
          baseDirty = true;
        }
      }
    }

    const wantActive = !brush && (cursorActive || externalIndex != null);
    const targetAlpha = wantActive ? 1 : 0;
    if (Math.abs(targetAlpha - animAlpha) > 0.01) {
      animAlpha += (targetAlpha - animAlpha) * kAlpha;
      moving = true;
    } else if (animAlpha !== targetAlpha) {
      animAlpha = targetAlpha;
    }

    if (wantActive || animAlpha > 0.01) {
      const targetX = px(clamp(index, low, high));
      if (animX == null || reduce || animAlpha < 0.05) {
        animX = targetX;
      } else if (Math.abs(targetX - animX) > 0.5) {
        animX += (targetX - animX) * kCursor;
        moving = true;
      } else {
        animX = targetX;
      }
      const vis = lines.flatMap((line, i) => (shown[i] || seriesAlpha[i] > 0.15) ? [line] : []);
      if (vis.length === 1) {
        const v = seriesValues(vis[0])[clamp(index, low, high)];
        if (Number.isFinite(v)) {
          const targetY = py(v, vis[0].axis || 0);
          if (animY == null || reduce || animAlpha < 0.05) animY = targetY;
          else if (Math.abs(targetY - animY) > 0.5) {
            animY += (targetY - animY) * kCursor;
            moving = true;
          } else animY = targetY;
        }
      } else {
        animY = null;
      }
    }

    renderNow();
    if (moving) rafId = requestAnimationFrame(stepFrame);
    else lastFrameTime = 0;
  }
  function kick() {
    if (!rafId) rafId = requestAnimationFrame(stepFrame);
  }
  function scrub(x, buzz = false) {
    const next = indexAt(x);
    if (buzz && next !== index) navigator.vibrate?.(8);
    index = next;
    cursorActive = true;
    syncChartCursor(host, next);
    kick();
  }
  // ai coding: 手动缩放只改变当前窗口，保留重置使用的预设 2026/12/31: 17:12
  function windowAt(nextLow, span) {
    const last = end - span;
    low = clamp(Math.round(nextLow), start, last);
    high = low + span;
    index = clamp(index, low, high);
    if (prefersReducedMotion()) { animLow = low; animHigh = high; }
    targetScales = computeTargetScales();
    if (prefersReducedMotion()) currScales = targetScales.map(s => [...s]);
    baseDirty = true;
    options.onWindowChange?.(low, high, start, end);
    syncRangeUi();
    kick();
  }
  function zoom(span, anchor, fraction) {
    zoomWidth = clamp(span, Math.min(2, end - start), end - start);
    const next = Math.round(zoomWidth);
    windowAt(anchor - next * fraction, next);
  }

  plot.addEventListener('pointerdown', event => {
    if (event.pointerType !== 'mouse' || event.button !== 0) return;
    plot.focus({ preventScroll: true });
    const bounds = plot.getBoundingClientRect();
    const x = event.clientX - bounds.left;
    const isZoomed = low > start || high < end;
    drag = {
      startX: event.clientX,
      x,
      low,
      mode: (isZoomed && !event.shiftKey) ? 'pan' : 'pending-brush',
      anchorIndex: indexAt(x),
      moved: false,
    };
    plot.setPointerCapture(event.pointerId);
  });
  plot.addEventListener('pointermove', event => {
    if (event.pointerType !== 'mouse') return;
    const bounds = plot.getBoundingClientRect();
    const x = event.clientX - bounds.left;
    if (drag) {
      const dx = event.clientX - drag.startX;
      if (Math.abs(dx) >= 5) drag.moved = true;
      if (drag.mode === 'pan' && drag.moved) {
        const span = high - low;
        const deltaIdx = -dx / Math.max(1, dataWidth()) * Math.max(1, span);
        windowAt(drag.low + deltaIdx, span);
        return;
      }
      if (drag.mode === 'pending-brush' && drag.moved) {
        drag.mode = 'brush';
        cursorActive = false;
        syncChartCursor(host, null);
      }
      if (drag.mode === 'brush') {
        brush = { a: drag.anchorIndex, b: indexAt(x), pinned: false };
        syncRangeUi();
        kick();
        return;
      }
    }
    if (!brush?.pinned) scrub(x);
  });
  plot.addEventListener('pointerup', event => {
    if (event.pointerType !== 'mouse' || !drag) return;
    const prev = drag;
    drag = null;
    if (prev.mode === 'brush' && brush) {
      if (brush.a === brush.b) brush = null;
      else brush.pinned = true;
      syncRangeUi();
      kick();
      return;
    }
    if (!prev.moved) {
      if (brush) { brush = null; syncRangeUi(); }
      scrub(prev.x);
    }
  });
  plot.addEventListener('lostpointercapture', () => { drag = null; });
  plot.addEventListener('pointerleave', () => {
    if (!touch && !drag) {
      cursorActive = false;
      syncChartCursor(host, null);
      kick();
    }
  });
  // ai coding: 双击重置到用户最后选择的时间预设 2026/12/31: 17:12
  plot.addEventListener('dblclick', () => {
    if (brush || low !== presetLow || high !== presetHigh) {
      syncChartWindow(activeRangePreset);
    }
  });
  plot.addEventListener('keydown', event => {
    if (event.key === 'Escape' && (brush || cursorActive)) {
      brush = null;
      cursorActive = false;
      syncChartCursor(host, null);
      syncRangeUi();
      kick();
      return;
    }
    if (event.altKey || event.ctrlKey || event.metaKey ||
        (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight')) return;
    event.preventDefault();
    const jump = event.shiftKey ? 5 : 1;
    index = clamp(index + (event.key === 'ArrowLeft' ? -jump : jump), low, high);
    cursorActive = true;
    brush = null;
    syncChartCursor(host, index);
    kick();
  });
  plot.addEventListener('wheel', event => {
    if (!(event.ctrlKey || event.metaKey) || start === end) return;
    event.preventDefault();
    const bounds = plot.getBoundingClientRect();
    const fraction = clamp((event.clientX - bounds.left) / Math.max(1, width), 0, 1);
    zoom(zoomWidth * Math.exp(clamp(event.deltaY, -100, 100) * 0.009), low + (high - low) * fraction, fraction);
  }, { passive: false });

  const contact = finger => {
    const bounds = plot.getBoundingClientRect();
    return { x: finger.clientX - bounds.left, y: finger.clientY - bounds.top };
  };
  const pinch = fingers => {
    const a = contact(fingers[0]), b = contact(fingers[1]);
    return { fraction: clamp((a.x + b.x) / 2 / Math.max(1, width), 0, 1), distance: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
  };
  plot.addEventListener('touchstart', event => {
    clearTimeout(timer);
    if (event.touches.length === 2) {
      const gesture = pinch(event.touches);
      touch = { ...gesture, anchor: low + (high - low) * gesture.fraction, span: Math.max(1, high - low) };
      cursorActive = false;
      syncChartCursor(host, null);
      return;
    }
    if (event.touches.length !== 1) return;
    const pt = contact(event.touches[0]);
    touch = { ...pt, low };
    timer = setTimeout(() => {
      if (!touch) return;
      touch.mode = 'scrub';
      brush = null;
      scrub(touch.x, true);
    }, 120);
  }, { passive: true });
  plot.addEventListener('touchmove', event => {
    if (!touch) return;
    if (event.touches.length === 2 && touch.distance) {
      if (event.cancelable) event.preventDefault();
      const gesture = pinch(event.touches);
      zoom(touch.span * touch.distance / gesture.distance, touch.anchor, gesture.fraction);
      return;
    }
    if (event.touches.length !== 1 || touch.distance) return;
    const { x, y } = contact(event.touches[0]);
    const dx = x - touch.x, dy = y - touch.y;
    if (!touch.mode && Math.max(Math.abs(dx), Math.abs(dy)) >= 6) {
      clearTimeout(timer);
      touch.mode = Math.abs(dx) > Math.abs(dy) ? 'pan' : 'scroll';
    }
    if (touch.mode !== 'pan' && touch.mode !== 'scrub') return;
    if (event.cancelable) event.preventDefault();
    if (touch.mode === 'pan' && high - low < end - start) windowAt(touch.low - dx * (high - low) / Math.max(1, width), high - low);
    else scrub(x, true);
  }, { passive: false });
  function release() {
    clearTimeout(timer);
    touch = null;
    cursorActive = false;
    syncChartCursor(host, null);
    kick();
  }
  plot.addEventListener('touchend', release);
  plot.addEventListener('touchcancel', release);
  const resize = new ResizeObserver(() => measureAndDraw());
  resize.observe(plot);
  return { changeRange, measureAndDraw, syncCursor, applyPreset };
}

// ai coding: 延迟挂载的折线使用共享预设，默认报告下全部从最早年末点开始 2026/12/31: 17:12
const isDefaultReportRange = () => rangeFirst === rawData.first && rangeLast === rawData.last;
function registerLine(id, lines, options = {}) {
  const host = document.getElementById(id);
  if (!host) return;
  let chart;
  function refresh() {
    const first = snapToChart[rangeFirst];
    const last = snapToChart[rangeLast];
    chart?.changeRange(first, last, isDefaultReportRange() ? 0 : first);
  }
  function ensure() {
    if (!chart) {
      chart = mountLineChart(host, lines, options);
      if (chart) {
        refresh();
        chart.measureAndDraw();
        if (syncedHover && syncedHover.sourceHost !== host) chart.syncCursor(syncedHover.index);
      }
    }
    return chart;
  }
  lineCharts.set(host, {
    ensure,
    refresh,
    syncCursor: index => chart?.syncCursor(index),
    applyPreset: preset => chart?.applyPreset(preset),
  });
  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { ensure(); observer.disconnect(); }
    }, { rootMargin: '200px' });
    observer.observe(host);
  } else ensure();
}

// @endsection

// ai coding: 按启用项使用列式数据初始化折线，回撤在切换范围时重算 2026/12/21: 09:32
function rangeDrawdowns(first, last) {
  let peak = 0;
  return data.o.slice(first, last + 1).map(value => {
    const current = value || 0;
    peak = Math.max(current, peak);
    return peak ? (current - peak) / peak * 100 : 0;
  });
}
let updateCalendar = null;
// @section summary
// ai coding: 资产采用净资产口径；跨年全部视图合并历年累计收益与复利收益率，并联动更新概览指标 2027/01/01: 10:59
const perWan = values => values.map(value => value == null ? null : Number((value / 10000).toFixed(2)));
const assetRaw = chartValues('a', data.o.map((value, i) => value ?? data.a[i]));
const pnlSeries = chartValues('p', data.p);
const cumPnlSeries = buildCumulativePnl(pnlSeries);
const roiSeries = chartValues('r', data.r);
const cumRoiSeries = buildCumulativeRoi(roiSeries);
function fmtWan(val) {
  if (!Number.isFinite(val)) return '—';
  const wan = val / 10000;
  if (Math.abs(wan) >= 1) {
    return wan.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 }).replace(/\.0$/, '') + '万';
  }
  return Math.round(val).toLocaleString('en-US');
}
function setOverviewMoney(id, text, cls = '') {
  const el = document.getElementById(id);
  if (!el) return;
  el.className = 'val ' + cls;
  if (text === '—') {
    el.textContent = '—';
    return;
  }
  const mv = el.querySelector('.money-value');
  if (mv) mv.textContent = text;
  else el.innerHTML = `<span class="money-value">${text}</span><span class="money-mask">—</span>`;
}
function updateOverview(low, high, start, end) {
  if (!document.getElementById('strip')) return;
  const cumulative = chartDates[start].slice(0, 4) !== chartDates[end].slice(0, 4);
  const startsAtYear = low === 0 || chartDates[low - 1].slice(0, 4) !== chartDates[low].slice(0, 4);
  const pArr = cumulative ? cumPnlSeries : pnlSeries;
  const rArr = cumulative ? cumRoiSeries : roiSeries;
  const pHi = pArr[high], pLo = pArr[low];
  const rHi = rArr[high], rLo = rArr[low];
  const useOriginTotal = cumulative ? (low === 0) : startsAtYear;
  const pnlWan = useOriginTotal ? pHi : (Number.isFinite(pHi) && Number.isFinite(pLo) ? pHi - pLo : pHi);
  let roiVal = rHi;
  if (!useOriginTotal) {
    if (Number.isFinite(rHi) && Number.isFinite(rLo) && (1 + rLo / 100) > 0) {
      roiVal = ((1 + rHi / 100) / (1 + rLo / 100) - 1) * 100;
    } else if (Number.isFinite(rHi) && Number.isFinite(rLo)) {
      roiVal = rHi - rLo;
    }
  }
  let peak = 0, maxDd = 0;
  for (let i = low; i <= high; i++) {
    const cur = assetRaw[i] || 0;
    if (cur > peak) peak = cur;
    if (peak > 0) maxDd = Math.min(maxDd, (cur - peak) / peak * 100);
  }
  setOverviewMoney('overviewAssets', fmtWan(assetRaw[high]), '');
  setOverviewMoney('overviewPnl', Number.isFinite(pnlWan) ? fmtWan(pnlWan * 10000) : '—', colorClass(pnlWan));
  const roiEl = document.getElementById('overviewRoi');
  if (roiEl) {
    roiEl.textContent = fmtPct(roiVal);
    roiEl.className = 'val ' + colorClass(roiVal);
  }
  const ddEl = document.getElementById('overviewDrawdown');
  if (ddEl) ddEl.textContent = high > low ? maxDd.toFixed(2) + '%' : '—';
}
registerLine('chartMaster', [
  { name: '资产', values: perWan(assetRaw), unit: '万', color: ASSET, money: true, enabled: pageConfig.summary_series.asset },
  { name: '收益', allName: '累计收益', values: pnlSeries, allValues: cumPnlSeries, unit: '万', color: PROFIT, money: true, enabled: pageConfig.summary_series.pnl },
  { name: '收益率', allName: '累计收益率', values: roiSeries, allValues: cumRoiSeries, unit: '%', color: LOSS, axis: 1, compound: true, enabled: pageConfig.summary_series.roi }
], { grid: true, ranges: true, signed: true, onWindowChange: updateOverview });
// @endsection
// @section drawdown
// ai coding: 回撤沿合并后的净资产序列计算，跨年全部与当年视图无缝一致 2026/12/31: 17:26
const drawdownValues = [];
const drawdownAssets = chartValues('a', data.o);
function refreshDrawdowns(first, last) {
  drawdownValues.length = 0;
  let peak = 0;
  for (let i = first; i <= last; i++) {
    const current = drawdownAssets[i] || 0;
    peak = Math.max(current, peak);
    drawdownValues[i] = peak ? (current - peak) / peak * 100 : 0;
  }
}
registerLine('chartDrawdown', [{ name: '回撤', values: drawdownValues, unit: '%', color: INK }],
  { area: true, setRange: refreshDrawdowns });
// @endsection
// @section position
// ai coding: 仓位图加入历史年末仓位率 2026/12/31: 17:12
registerLine('chartPosition', [{ name: '仓位', values: chartValues('w', data.w), unit: '%', color: INK }], { smartPadding: true });
// @endsection
// @section closed_range
// ai coding: 日期切换时按区间计算清仓表现并更新原生横条 2026/12/21: 09:32
function renderClosed(snapshots, first, last) {
  const host = document.getElementById('chartClosed');
  if (!host) return;
  const current = new Set(snapshots[last].map(holding => holding[0]));
  const positions = new Map();
  for (let i = first; i <= last; i++) {
    for (const [name, invested, value, cost, price] of snapshots[i]) {
      if (current.has(name)) continue;
      if (!positions.has(name)) positions.set(name, { name, invested: invested || 0, value: value || 0, cost, price });
      else {
        const position = positions.get(name);
        if (value != null) position.value = value;
        if (price != null) position.price = price;
      }
    }
  }
  const rows = [...positions.values()].map(row => {
    const pnl = row.value - row.invested;
    const roi = row.cost && row.price ? (row.price - row.cost) / row.cost * 100 :
      row.invested ? pnl / row.invested * 100 : 0;
    return { name: row.name, pnl, roi };
  }).sort((a, b) => a.pnl - b.pnl);
  const maxPnl = Math.max(1, ...rows.map(row => Math.abs(row.pnl)));
  const maxRoi = Math.max(1, ...rows.map(row => Math.abs(row.roi)));
  host.closest('.section').hidden = !rows.length;
  host.replaceChildren(...rows.map(({ name, pnl, roi }) => {
    const row = document.createElement('div');
    row.className = 'closed-row ' + colorClass(pnl);
    const title = document.createElement('span');
    title.textContent = name;
    row.append(title);
    for (const [value, max, unit, mask] of [[pnl, maxPnl, '万', 'money-value'], [roi, maxRoi, '%', 'money-mask']]) {
      const plot = document.createElement('div');
      plot.className = 'rank-plot ' + mask;
      const line = document.createElement('i');
      line.className = 'closed-bar';
      line.style.setProperty('--left', (value < 0 ? 50 - Math.abs(value) / max * 50 : 50) + '%');
      line.style.setProperty('--span', Math.abs(value) / max * 50 + '%');
      const reading = document.createElement('span');
      reading.className = mask;
      reading.textContent = unit === '万' ? (value / 10000).toFixed(2) + unit : fmtPct(value);
      plot.append(line);
      row.append(plot, reading);
    }
    return row;
  }));
}
// @endsection
// @section date_filter
// ai coding: 按需加载历史片段，保留无数据时的上次有效范围并避免异步切换覆盖新选择 2026/12/21: 09:32
const dateStart = document.getElementById('dateStart');
const dateEnd = document.getElementById('dateEnd');
const dateFilterStatus = document.getElementById('dateFilterStatus');
if (dateStart && dateEnd) {
  let historyPromise;
  let request = 0;
  function loadHistory() {
    if (historyPromise) return historyPromise;
    historyPromise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = portfolioAssetUrl('data/' + rawData.history);
      script.onload = () => {
        const content = window.portfolioHistory;
        delete window.portfolioHistory;
        script.remove();
        if (content) resolve(content);
        else reject(new Error('历史数据格式无效'));
      };
      script.onerror = () => { script.remove(); reject(new Error('历史数据加载失败')); };
      document.head.append(script);
    }).catch(error => { historyPromise = null; throw error; });
    return historyPromise;
  }
  async function applyDateRange() {
    const current = ++request;
    dateFilterStatus.textContent = '';
    const startDate = dateStart.value, endDate = dateEnd.value;
    if (!dateStart.validity.valid || !dateEnd.validity.valid || startDate > endDate) {
      dateFilterStatus.textContent = '请选择有效的起止日期。';
      return;
    }
    const first = data.d.findIndex(date => date >= startDate && date <= endDate);
    if (first < 0) {
      dateFilterStatus.textContent = '所选区间没有快照。';
      return;
    }
    let last = first;
    while (last + 1 < data.d.length && data.d[last + 1] <= endDate) last++;
    if (rangeFirst === first && rangeLast === last) return;
    let history;
    try {
      history = await loadHistory();
    } catch (error) {
      if (current === request) dateFilterStatus.textContent = error.message;
      return;
    }
    if (current !== request) return;
    rangeFirst = first;
    rangeLast = last;
    latestDate = data.d[last];
    for (const [id, html] of Object.entries(history.fragments[last])) {
      document.getElementById(id).innerHTML = html;
    }
    if (typeof applyTickerLinkage === 'function') applyTickerLinkage();
    // @section stats
    const returns = [];
    for (let i = first + 1; i <= last; i++) {
      if (data.o[i - 1] > 0) {
        returns.push(Number((((data.o[i] || 0) - data.o[i - 1]) / data.o[i - 1] * 100).toFixed(2)));
      }
    }
    document.querySelectorAll('[data-range-stat]').forEach(element => {
      const stat = element.dataset.rangeStat;
      const value = returns.length ? (stat === 'max' ? Math.max(...returns) : Math.min(...returns)) : null;
      element.hidden = value == null;
      element.querySelector('.v').textContent = fmtPct(value);
      element.querySelector('.v').className = 'v ' + colorClass(value);
    });
    const drawdown = document.querySelector('[data-stat-drawdown]');
    drawdown.hidden = last === first;
    drawdown.querySelector('.v').textContent = Math.min(...rangeDrawdowns(first, last)).toFixed(2) + '%';
    // @endsection
    // @section overview
    document.getElementById('overviewDrawdown').textContent = last > first ? Math.min(...rangeDrawdowns(first, last)).toFixed(2) + '%' : '—';
    // @endsection
    // @section closed
    renderClosed(history.closed, first, last);
    // @endsection
    // ai coding: 手动筛选后全部指向所选区间，恢复默认区间时用年初至今 2026/12/31: 17:12
    if (typeof isDefaultReportRange === 'function') {
      activeRangePreset = isDefaultReportRange() ? defaultRangePreset : 'all';
      syncedHover = null;
      lineCharts.forEach(chart => chart.refresh());
    }
    // @section calendar
    if (updateCalendar) updateCalendar('range');
    else loadFeature('calendar').catch(() => {});
    // @endsection
  }
  [dateStart, dateEnd].forEach(input => input.addEventListener('change', () => {
    document.getElementById(input.id + 'Display').textContent = input.value;
    applyDateRange();
  }));
}
// @endsection
</script>
<script>
// ai coding: 到达对应模块才加载交互脚本，截图仅在用户操作时加载 2026/12/21: 09:33
const featureLoads = new Map();
function loadFeature(name) {
  const previous = featureLoads.get(name);
  if (previous) return previous;
  const loading = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = portfolioAssetUrl('assets/' + rawData.features[name]);
    script.onload = () => { script.remove(); resolve(); };
    script.onerror = () => { script.remove(); reject(new Error('功能加载失败，请重试。')); };
    document.head.append(script);
  }).catch(error => { featureLoads.delete(name); throw error; });
  featureLoads.set(name, loading);
  return loading;
}
// ai coding: 保留模块首次加载期间的日期双击和回车，并定位重绘后的日期格 2026/12/25: 10:49
function observeFeature(section, name) {
  let ready = false;
  const ensure = () => loadFeature(name).then(() => { ready = true; });
  const deferButtonAction = event => {
    const button = event.target.closest('button');
    if (ready || !button || button.classList.contains('section-download-btn')) return;
    const isSnapshotAction = event.type !== 'click';
    if (isSnapshotAction && !button.matches('[aria-haspopup="dialog"]')) return;
    if (event.type === 'keydown' && event.key !== 'Enter') return;
    event.preventDefault();
    event.stopImmediatePropagation();
    ensure().then(() => {
      const date = name === 'calendar' && button.dataset.date;
      const target = button.isConnected ? button : date && section.querySelector(`button[data-date="${date}"]`);
      if (!target || target.disabled) return;
      if (isSnapshotAction) target.dispatchEvent(new event.constructor(event.type, event));
      else target.click();
    }).catch(error => alert(error.message));
  };
  section.addEventListener('click', deferButtonAction, true);
  if (name === 'calendar') {
    section.addEventListener('dblclick', deferButtonAction, true);
    section.addEventListener('keydown', deferButtonAction, true);
  }
  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      observer.disconnect();
      ensure().catch(() => {});
    }, { rootMargin: '220px' });
    observer.observe(section);
  } else ensure().catch(() => {});
}
// @section calendar
observeFeature(document.getElementById('section-calendar'), 'calendar');
// @endsection
// @section timeline
const timelineRoot = document.getElementById('holdingTimeline');
if (timelineRoot) observeFeature(timelineRoot, 'timeline');
// @endsection
function downloadSection(section) {
  loadFeature('export').then(() => saveSectionImage(section)).catch(error => alert(error.message));
}
document.querySelector('.save-btn')?.addEventListener('click', () => {
  loadFeature('export').then(() => saveReportImage()).catch(error => alert(error.message));
});
// ai coding: 仅持仓明细和时间线标题支持桌面双击手机双点及键盘下载不显示下载图标 2026/11/07: 13:57
document.querySelectorAll('.section-head h2').forEach(title => {
  const section = title.closest('.section');
  if (['holdings', 'timeline'].includes(section.dataset.section)) {
    title.setAttribute('role', 'button');
    title.tabIndex = 0;
    title.setAttribute('aria-label', title.textContent.trim() + '，双击下载图片');
    title.addEventListener('dblclick', event => { event.preventDefault(); downloadSection(section); });
    title.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); downloadSection(section); }
    });
    let lastTap = null;
    title.addEventListener('touchend', event => {
      if (event.touches.length || event.changedTouches.length !== 1) { lastTap = null; return; }
      const touch = event.changedTouches[0], now = Date.now();
      if (lastTap && now - lastTap.time < 350 && Math.hypot(touch.clientX - lastTap.x, touch.clientY - lastTap.y) < 24) {
        event.preventDefault(); lastTap = null; downloadSection(section);
      } else lastTap = { time: now, x: touch.clientX, y: touch.clientY };
    }, { passive: false });
    return;
  }
  if (pageConfig.section_download_buttons === false) return;
  const downloadButton = document.createElement('button');
  downloadButton.type = 'button';
  downloadButton.className = 'section-download-btn';
  downloadButton.setAttribute('aria-label', '下载' + title.textContent.trim() + '图片');
  downloadButton.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m0 0 5-5m-5 5-5-5M5 21h14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  title.insertAdjacentElement('afterend', downloadButton);

  downloadButton.addEventListener('click', event => {
    event.preventDefault();
    downloadSection(section);
  });
});
</script>
</body>
</html>
"""


# ai coding: 交互代码按模块独立发布，正文保留可直接浏览的默认状态 2026/12/21: 09:33
CALENDAR_SCRIPT = r"""// ai coding: 记录区间内有快照的日期，并保留原有日月盈亏计算 2026/12/25: 10:46
(() => {
  const calGrid = document.getElementById('calGrid');
  const calTitle = document.getElementById('calTitle');
  const calDetail = document.getElementById('calDetail');
  const calendarSection = calGrid.closest('.section');
  let view = 'day', metric = moneyVisible ? 'amt' : 'pct';
  let year, month, selected, pnlMap, monthMap, snapshotDays;
  const key = (y, m, d) => `${y}-${String(m + 1).padStart(2, '0')}` + (d ? `-${String(d).padStart(2, '0')}` : '');
  const moneyFormat = new Intl.NumberFormat('zh-CN', {
    minimumSignificantDigits: 2, maximumSignificantDigits: 2, useGrouping: false,
  });
  function reset() {
    pnlMap = {};
    monthMap = {};
    snapshotDays = new Set(data.d.slice(rangeFirst, rangeLast + 1));
    const lastOfMonth = {};
    for (let i = rangeFirst; i <= rangeLast; i++) {
      const day = data.d[i], monthKey = day.slice(0, 7);
      lastOfMonth[monthKey] = data.o[i];
      if (i === rangeFirst || !(data.a[i - 1] > 0) || data.a[i] == null) continue;
      const delta = data.a[i] - data.a[i - 1], amt = Math.round(delta);
      pnlMap[day] = { amt, pct: delta / data.a[i - 1] * 100 };
      (monthMap[monthKey] ||= { amt: 0, pct: null }).amt += amt;
    }
    for (const [date, value] of Object.entries(monthMap)) {
      const total = lastOfMonth[date];
      value.pct = total > 0 ? value.amt / total * 100 : null;
    }
    year = Number(latestDate.slice(0, 4));
    month = Number(latestDate.slice(5, 7)) - 1;
    selected = latestDate;
  }
  function formatCalendarAmount(value) {
    const useWan = Math.abs(value) >= 10000;
    const number = useWan ? value / 10000 : value;
    const formatted = value === 0 ? '0' : moneyFormat.format(number);
    return (value > 0 ? '+' : '') + formatted + (useWan ? '万' : '');
  }
  // ai coding: 格内收益率保留一位小数避免窄屏溢出详情保留两位小数 2026/11/06: 17:31
  const formatRate = (value, precision = 2) => value == null ? '—' : (value > 0 ? '+' : '') + value.toFixed(precision) + '%';
  const make = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };
  // ai coding: 绘制快照参考色阶，并输出截图组件可解析的 RGB 颜色 2026/12/25: 11:08
  const snapshotDialog = document.getElementById('calSnapshotDialog');
  const snapshotDate = document.getElementById('calSnapshotDate');
  const snapshotContent = document.getElementById('calSnapshotContent');
  const snapshotPositions = document.getElementById('calSnapshotPositions');
  const snapshotSummary = document.getElementById('calSnapshotSummary');
  const snapshotMoneyColumns = new Set([3, 4, 8, 9, 10]);
  const snapshotColors = [
    [0, [152, 215, 183]], [0.00105, [152, 213, 182]], [0.01215, [154, 213, 182]], [0.06613, [159, 211, 181]],
    [0.07488, [159, 210, 178]], [0.07846, [160, 210, 178]], [0.15541, [167, 205, 176]], [1, [255, 156, 154]],
  ];
  function snapshotColor(rate, minRate, maxRate) {
    const fraction = (rate - minRate) / (maxRate - minRate || 1);
    const upper = Math.max(1, snapshotColors.findIndex(([stop]) => stop >= fraction));
    const [low, lowColor] = snapshotColors[upper - 1];
    const [high, highColor] = snapshotColors[upper];
    const progress = (fraction - low) / (high - low);
    const channels = lowColor.map((channel, index) => Math.round(channel + (highColor[index] - channel) * progress));
    return `rgb(${channels.join(', ')})`;
  }
  function snapshotCell(text, { tag = 'td', masked = false } = {}) {
    const cell = make(tag);
    if (tag === 'th') cell.scope = 'row';
    if (masked && text !== '—') {
      cell.append(make('span', 'money-value', text), make('span', 'money-mask', '—'));
    } else cell.textContent = text;
    return cell;
  }
  function snapshotTable(label, className, columnCount, columnClass = '') {
    const table = make('table', className);
    table.setAttribute('aria-label', label);
    const columns = make('colgroup', columnClass);
    columns.append(...Array.from({ length: columnCount }, () => make('col')));
    table.append(columns);
    table.createTBody();
    return table;
  }
  function renderSnapshot(snapshot) {
    const rates = snapshot.holdings.map(holding => holding[7]).filter(Number.isFinite);
    const minRate = Math.min(...rates), maxRate = Math.max(...rates);
    for (const holding of snapshot.holdings) {
      const row = snapshotPositions.tBodies[0].insertRow();
      holding.forEach((value, index) => {
        if (index === 7) {
          const cell = snapshotCell(value == null ? '—' : value.toFixed(1).replace('-', '−') + '%');
          if (value != null) cell.style.background = snapshotColor(value, minRate, maxRate);
          row.append(cell);
        } else row.append(snapshotCell(value, { tag: index === 1 ? 'th' : 'td', masked: snapshotMoneyColumns.has(index) }));
      });
    }
    const total = snapshotPositions.tFoot.insertRow();
    total.append(snapshotCell(''), snapshotCell('总计', { tag: 'th' }));
    for (let index = 0; index < 7; index++) total.append(snapshotCell(''));
    for (const value of snapshot.totals) total.append(snapshotCell(value, { masked: true }));

    const cash = snapshotTable('现金', 'cal-snapshot-cash', 8, 'cal-snapshot-cols');
    const cashLabel = snapshotCell('现金', { tag: 'th' });
    cashLabel.rowSpan = 2;
    cashLabel.scope = 'rowgroup';
    const cashHead = cash.tBodies[0].insertRow();
    cashHead.append(cashLabel);
    for (const title of ['银行', '', 'A股', '境外', '信用卡', '分期剩余', '合计']) {
      const cell = make('th', '', title);
      cell.scope = 'col';
      cashHead.append(cell);
    }
    cash.tBodies[0].insertRow().append(...Array.from({ length: 6 }, () => snapshotCell('')),
      snapshotCell(snapshot.cash, { masked: true }));

    const annual = snapshotTable('年度汇总', 'cal-snapshot-annual', 2);
    ['年初', '新增投入', '基数', '收益', '收益率'].forEach((name, index) => {
      annual.tBodies[0].insertRow().append(snapshotCell(name, { tag: 'th' }),
        snapshotCell(snapshot.annual[index], { masked: name !== '收益率' }));
    });
    const annualBlock = make('div', 'cal-snapshot-annual-block');
    annualBlock.append(annual);
    if (snapshot.salarySurplus) annualBlock.append(make('span', 'cal-snapshot-contribution', '(工资结余)'));
    const totals = make('div', 'cal-snapshot-totals');
    totals.append(cash, annualBlock);

    const regions = snapshotTable('区域汇总（投入、当前）', 'cal-snapshot-regions', 3);
    for (const [name, invested, current, investedPct, currentPct] of snapshot.regions) {
      const row = regions.tBodies[0].insertRow();
      row.append(snapshotCell(name, { tag: 'th' }));
      for (const [amount, percent] of [[invested, investedPct], [current, currentPct]]) {
        row.insertCell().append(snapshotCell(amount, { tag: 'div', masked: true }), make('div', '', percent));
      }
    }
    snapshotSummary.replaceChildren(totals, regions);
  }
  // ai coding: 复用 PNG 导出并固定点击时的完整工作表、日期和金额显示状态 2026/12/25: 11:08
  const snapshotSave = document.getElementById('calSnapshotSave');
  let savingSnapshot = false;
  function syncSnapshotSave() {
    snapshotSave.disabled = savingSnapshot || !snapshotPositions.tFoot.rows.length;
  }
  snapshotSave.addEventListener('click', async () => {
    if (snapshotSave.disabled) return;
    const filename = 'portfolio_snapshot_' + snapshotDate.dateTime + '.png';
    const sheet = snapshotContent.firstElementChild.cloneNode(true);
    sheet.classList.add('cal-snapshot-export');
    sheet.setAttribute('aria-hidden', 'true');
    sheet.querySelectorAll('[id]').forEach(element => element.removeAttribute('id'));
    sheet.querySelectorAll(moneyVisible ? '.money-mask' : '.money-value').forEach(element => element.remove());
    sheet.querySelectorAll('.money-mask,.money-value').forEach(element => element.removeAttribute('class'));
    savingSnapshot = true;
    syncSnapshotSave();
    document.body.append(sheet);
    try {
      await loadFeature('export');
      await downloadElementAsPng(sheet, filename);
    } catch (error) {
      alert(error.message);
    } finally {
      sheet.remove();
      savingSnapshot = false;
      syncSnapshotSave();
    }
  });
  // ai coding: 打开快照时重置保存状态，工作表载入完成后才启用导出 2026/12/25: 11:08
  async function openSnapshot(date) {
    if (snapshotDialog.open) return;
    snapshotDate.dateTime = date;
    snapshotDate.textContent = date.replaceAll('-', '/');
    snapshotPositions.tBodies[0].replaceChildren();
    snapshotPositions.tFoot.replaceChildren();
    snapshotSummary.replaceChildren();
    syncSnapshotSave();
    snapshotContent.setAttribute('aria-busy', 'true');
    snapshotDialog.showModal();
    snapshotContent.scrollTo(0, 0);
    try {
      await loadFeature('calendar-snapshots');
      if (!snapshotDialog.open || snapshotDate.dateTime !== date) return;
      renderSnapshot(window.portfolioCalendarSnapshots[date]);
    } catch {
      if (!snapshotDialog.open || snapshotDate.dateTime !== date) return;
      const error = make('p', '', '快照加载失败');
      error.setAttribute('role', 'alert');
      snapshotSummary.replaceChildren(error);
    }
    snapshotContent.removeAttribute('aria-busy');
    syncSnapshotSave();
  }
  // ai coding: 在弹窗外按下并点击空白时关闭，避免拖选表内文字时误关 2026/12/25: 10:57
  function onSnapshotBackdrop(event) {
    if (event.target !== snapshotDialog) return false;
    const { left, right, top, bottom } = snapshotDialog.getBoundingClientRect();
    return event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom;
  }
  let pressedBackdrop = false;
  snapshotDialog.addEventListener('pointerdown', event => { pressedBackdrop = onSnapshotBackdrop(event); });
  snapshotDialog.addEventListener('click', event => {
    if (pressedBackdrop && onSnapshotBackdrop(event)) snapshotDialog.close();
    pressedBackdrop = false;
  });
  const activeMap = () => view === 'day' ? pnlMap : monthMap;
  function triggerEnter(element) {
    if (!element || prefersReducedMotion()) return;
    element.classList.remove('is-entering');
    void element.offsetWidth;
    element.classList.add('is-entering');
  }
  const togglePills = [];
  calendarSection.querySelectorAll('.cal-toggles').forEach(group => {
    const pill = document.createElement('i');
    pill.className = 'cal-toggle-pill';
    pill.setAttribute('aria-hidden', 'true');
    group.prepend(pill);
    group.classList.add('has-pill');
    togglePills.push([group, pill]);
  });
  function syncTogglePills(instant = false) {
    togglePills.forEach(([group, pill]) => {
      const active = group.querySelector('button.active');
      if (active && typeof positionPill === 'function') positionPill(group, pill, active, instant);
    });
  }
  function animateGrid(direction) {
    if (!direction || prefersReducedMotion() || !calGrid.animate) return;
    const offset = direction > 0 ? 18 : -18;
    calGrid.animate(
      [
        { opacity: 0.2, transform: `translateX(${offset}px)` },
        { opacity: 1, transform: 'translateX(0)' }
      ],
      { duration: 220, easing: 'cubic-bezier(0.22,1,0.36,1)' }
    );
  }
  function renderDetail(animate = false) {
    const value = activeMap()[selected];
    calDetail.replaceChildren(make('span', 'cal-detail-date', selected));
    const values = make('span', 'cal-detail-values');
    const amount = moneyVisible && value ? (value.amt > 0 ? '+' : '') + Math.round(value.amt).toLocaleString('zh-CN') + '元' : '—';
    values.append(make('span', value ? colorClass(value.amt) : '', amount), make('span', value ? colorClass(value.pct) : '', value ? formatRate(value.pct) : '—'));
    calDetail.append(values);
    calGrid.querySelectorAll('[data-date]').forEach(element => element.setAttribute('aria-pressed', String(!element.disabled && element.dataset.date === selected)));
    if (animate) triggerEnter(calDetail);
  }
  function render(direction = 0) {
    calTitle.textContent = view === 'day' ? `${year}年${month + 1}月` : `${year}年`;
    calGrid.className = 'cal-grid ' + view;
    calGrid.style.transform = '';
    calGrid.replaceChildren();
    calendarSection.querySelectorAll('.cal-btn').forEach(button => {
      const active = button.dataset.view === view;
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    calendarSection.querySelectorAll('.cal-metric-btn').forEach(button => {
      const active = button.dataset.metric === metric;
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    syncTogglePills();
    // ai coding: 有持仓快照的日格可打开明细，缺档和月视图沿用原有状态 2026/12/25: 10:46
    const append = (date, label) => {
      const value = activeMap()[date];
      const hasSnapshot = view === 'day' && snapshotDays.has(date);
      const cell = make('button', 'cal-cell');
      cell.type = 'button';
      cell.dataset.date = date;
      cell.disabled = !value && !hasSnapshot;
      if (hasSnapshot) cell.setAttribute('aria-haspopup', 'dialog');
      cell.append(make('span', 'day-num', label));
      if (value) {
        const text = metric === 'amt' ? formatCalendarAmount(value.amt) : formatRate(value.pct, 1);
        cell.append(make('span', 'day-value ' + colorClass(value[metric]), text));
      }
      cell.setAttribute('aria-label', date + (value ? (moneyVisible ? `，盈亏${value.amt}元` : '') + `，收益率${formatRate(value.pct)}` : hasSnapshot ? '' : '，无记录'));
      calGrid.append(cell);
    };
    if (view === 'day') {
      // ai coding: 移除周六周日表头与日期格按首个工作日对齐并补齐五列行 2026/11/06: 19:49
      ['一', '二', '三', '四', '五'].forEach(day => calGrid.append(make('div', 'cal-cell weekday', day)));
      const days = new Date(year, month + 1, 0).getDate();
      const workingDays = Array.from({ length: days }, (_, index) => index + 1).filter(day => {
        const weekday = new Date(year, month, day).getDay();
        return weekday >= 1 && weekday <= 5;
      });
      const offset = new Date(year, month, workingDays[0]).getDay() - 1;
      for (let index = 0; index < offset; index++) calGrid.append(make('div', 'cal-cell'));
      workingDays.forEach(day => append(key(year, month, day), String(day)));
      while (calGrid.children.length % 5) calGrid.append(make('div', 'cal-cell'));
    } else {
      for (let currentMonth = 0; currentMonth < 12; currentMonth++) append(key(year, currentMonth), `${currentMonth + 1}月`);
    }
    renderDetail(direction !== 0);
    animateGrid(direction);
  }
  // ai coding: 翻月后优先选中本月最后一份持仓快照 2026/12/25: 10:46
  function selectVisibleDate() {
    const prefix = view === 'day' ? key(year, month) : String(year);
    const dates = view === 'day' ? [...snapshotDays] : Object.keys(monthMap).sort();
    const available = dates.filter(date => date.startsWith(prefix));
    selected = available[available.length - 1] || (view === 'day' ? key(year, month, 1) : key(year, month));
  }
  document.getElementById('calPrev').onclick = () => navigate(-1);
  document.getElementById('calNext').onclick = () => navigate(1);
  function navigate(delta) {
    if (view === 'month') year += delta;
    else {
      month += delta;
      if (month < 0) { month = 11; year--; }
      if (month > 11) { month = 0; year++; }
    }
    selectVisibleDate(); render(delta);
  }
  // ai coding: 日历单指横滑翻月月视图翻年锁定方向保留纵向滚动并增加跟手阻尼位移 2026/12/23: 16:36
  let calendarSwipe = null;
  let suppressCalendarClickUntil = 0;
  calGrid.addEventListener('touchstart', event => {
    calendarSwipe = event.touches.length === 1 ? { x: event.touches[0].clientX, y: event.touches[0].clientY, dx: 0, direction: null } : null;
  }, { passive: true });
  calGrid.addEventListener('touchmove', event => {
    if (!calendarSwipe || event.touches.length !== 1) { calendarSwipe = null; calGrid.style.transform = ''; return; }
    const dx = event.touches[0].clientX - calendarSwipe.x;
    const dy = event.touches[0].clientY - calendarSwipe.y;
    if (!calendarSwipe.direction && Math.max(Math.abs(dx), Math.abs(dy)) >= 8) {
      calendarSwipe.direction = Math.abs(dx) > Math.abs(dy) * 1.2 ? 'horizontal' : 'vertical';
    }
    calendarSwipe.dx = dx;
    if (calendarSwipe.direction === 'horizontal') {
      suppressCalendarClickUntil = Date.now() + 400;
      if (!prefersReducedMotion()) {
        const damped = Math.max(-36, Math.min(36, dx * 0.28));
        calGrid.style.transform = `translateX(${damped.toFixed(1)}px)`;
      }
      if (event.cancelable) event.preventDefault();
    }
  }, { passive: false });
  calGrid.addEventListener('touchend', event => {
    if (!calendarSwipe) return;
    const swipe = calendarSwipe;
    calendarSwipe = null;
    if (event.touches.length || swipe.direction !== 'horizontal') { calGrid.style.transform = ''; return; }
    const dx = event.changedTouches[0] ? event.changedTouches[0].clientX - swipe.x : swipe.dx;
    if (Math.abs(dx) >= 48) {
      calGrid.style.transform = '';
      navigate(dx < 0 ? 1 : -1);
    } else if (!prefersReducedMotion() && calGrid.animate) {
      const from = calGrid.style.transform || 'translateX(0)';
      calGrid.style.transform = '';
      calGrid.animate([{ transform: from }, { transform: 'translateX(0)' }], { duration: 180, easing: 'cubic-bezier(0.22,1,0.36,1)' });
    } else {
      calGrid.style.transform = '';
    }
  }, { passive: true });
  calGrid.addEventListener('touchcancel', () => { calendarSwipe = null; calGrid.style.transform = ''; }, { passive: true });
  calGrid.addEventListener('click', event => {
    if (Date.now() < suppressCalendarClickUntil) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  calendarSection.querySelectorAll('.cal-btn').forEach(button => button.onclick = () => {
    if (view === button.dataset.view) return;
    view = button.dataset.view; selectVisibleDate(); render(view === 'month' ? 1 : -1);
  });
  calendarSection.querySelectorAll('.cal-metric-btn').forEach(button => button.onclick = () => {
    if (metric === button.dataset.metric) return;
    metric = button.dataset.metric; render(0);
    if (!prefersReducedMotion() && calGrid.animate) {
      calGrid.animate([{ opacity: 0.45 }, { opacity: 1 }], { duration: 180, easing: 'cubic-bezier(0.22,1,0.36,1)' });
    }
  });
  calGrid.addEventListener('click', event => {
    const cell = event.target.closest('button[data-date]');
    if (cell && !cell.disabled) { selected = cell.dataset.date; renderDetail(true); }
  });
  // ai coding: 通过双击或回车打开日格快照，保留单击选择与触屏横滑翻页 2026/12/25: 10:46
  function activateSnapshot(event) {
    const cell = event.target.closest('button[aria-haspopup="dialog"]');
    if (!cell || cell.disabled || Date.now() < suppressCalendarClickUntil) return;
    event.preventDefault();
    if (selected !== cell.dataset.date) {
      selected = cell.dataset.date;
      renderDetail(true);
    }
    openSnapshot(selected);
  }
  calGrid.addEventListener('dblclick', activateSnapshot);
  calGrid.addEventListener('keydown', event => {
    if (event.key === 'Enter') activateSnapshot(event);
  });
  reset();
  if (moneyVisible || rangeFirst !== rawData.first || rangeLast !== rawData.last) render(0);
  else requestAnimationFrame(() => syncTogglePills(true));
  if ('ResizeObserver' in window) {
    new ResizeObserver(() => syncTogglePills(true)).observe(calendarSection);
  }
  updateCalendar = reason => {
    if (reason === 'range') {
      view = 'day';
      reset();
    }
    metric = moneyVisible ? 'amt' : 'pct';
    render(0);
  };
})();
"""

EXPORT_SCRIPT = r"""// ai coding: 首次请求截图时才载入导出库，加载失败后允许重试 2026/12/21: 09:32
let exportLibrary;
function loadExportLibrary() {
  if (window.html2canvas) return Promise.resolve(window.html2canvas);
  exportLibrary ||= new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = 'https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js';
    script.onload = () => window.html2canvas ? resolve(window.html2canvas) : reject(new Error('图片导出组件未初始化'));
    script.onerror = () => { script.remove(); reject(new Error('图片导出组件加载失败')); };
    document.head.append(script);
  }).catch(error => { exportLibrary = null; throw error; });
  return exportLibrary;
}
async function downloadElementAsPng(element, filename, horizontalPadding = 0, verticalPadding = 0){
  const capture = await loadExportLibrary();
  const children = [...element.querySelectorAll('.section[data-section="calendar"], #holdingTimeline')];
  await Promise.all(children.map(child => loadFeature(child.id === 'holdingTimeline' ? 'timeline' : 'calendar')));
  if (element.id === 'section-timeline' || element.id === 'page') {
    document.getElementById('holdingTimeline')?.dispatchEvent(new Event('timelineexport'));
  }
  resizeSectionCharts(element);
  const renderScale = 2;
  const canvas = await capture(element, {
    scale: renderScale,
    useCORS: true,
    backgroundColor: getComputedStyle(document.documentElement).getPropertyValue('--plate').trim() || '#fdfdfb',
    // ai coding: 截图副本解除祖先横向裁切并展开时间线避免滚动区域外内容丢失 2026/11/07: 14:01
    windowWidth: Math.max(document.documentElement.clientWidth, element.scrollWidth),
    async onclone(clonedDocument, clonedElement) {
      // ai coding: 将截图副本移回克隆视口，以完整捕获窄屏下的工作表 2026/12/25: 11:08
      if (element.classList.contains('cal-snapshot-export')) clonedElement.style.transform = 'none';
      // ai coding: 本地文件导出使用导出模块自带的缩略图，避免 file 源污染画布 2026/12/21: 09:37
      if (location.protocol === 'file:') {
        const previews = [...clonedElement.querySelectorAll('.ht-picture-preview img[src]')];
        for (const image of previews) {
          const filename = new URL(image.src).pathname.split('/').pop();
          if (exportThumbnails[filename]) {
            image.src = 'data:image/webp;base64,' + exportThumbnails[filename];
            await image.decode().catch(() => {});
          }
        }
      }
      if (!element.classList.contains('section-export-mode')) return;
      for (let ancestor = clonedElement.parentElement; ancestor; ancestor = ancestor.parentElement) {
        ancestor.style.setProperty('overflow', 'visible', 'important');
        ancestor.style.setProperty('overflow-x', 'visible', 'important');
        ancestor.style.setProperty('overflow-y', 'visible', 'important');
        ancestor.style.setProperty('max-width', 'none', 'important');
        ancestor.style.setProperty('min-width', element.offsetWidth + 'px', 'important');
      }
      clonedElement.querySelectorAll('.ht-scroll,.table-scroll').forEach(scroller => {
        scroller.style.setProperty('overflow', 'visible', 'important');
        scroller.scrollLeft = 0;
        scroller.scrollTop = 0;
      });
      clonedElement.querySelectorAll('.ht-name').forEach(name => name.style.setProperty('position', 'static', 'important'));
    }
  });
  let outputCanvas = canvas;
  if (horizontalPadding > 0 || verticalPadding > 0) {
    const horizontalPaddingPx = horizontalPadding * renderScale;
    const verticalPaddingPx = verticalPadding * renderScale;
    outputCanvas = document.createElement('canvas');
    outputCanvas.width = canvas.width + horizontalPaddingPx * 2;
    outputCanvas.height = canvas.height + verticalPaddingPx * 2;
    const context = outputCanvas.getContext('2d');
    context.fillStyle = '#ffffff';
    context.fillRect(0, 0, outputCanvas.width, outputCanvas.height);
    context.drawImage(canvas, horizontalPaddingPx, verticalPaddingPx);
  }
  const link = document.createElement('a');
  link.download = filename;
  link.href = outputCanvas.toDataURL('image/png');
  link.click();
}

function waitForExportLayout(){
  return new Promise(resolve => {
    requestAnimationFrame(() => requestAnimationFrame(resolve));
  });
}

// ai coding: 截图前同步准备尚未滚动到的原生图表 2026/12/21: 09:32
function resizeSectionCharts(section) {
  lineCharts.forEach((chart, host) => {
    if (section.contains(host)) chart.ensure()?.measureAndDraw(true);
  });
}

async function saveReportImage(){
  const btn = document.querySelector('.save-btn');
  btn.textContent = '保存中…';
  btn.disabled = true;
  try {
    await downloadElementAsPng(
      document.getElementById('page'),
      'portfolio_' + (latestDate || 'report') + '.png',
      24,
      48
    );
  } catch (error) {
    alert(error.message);
  } finally {
    btn.textContent = '保存图片';
    btn.disabled = false;
  }
}

// ai coding: 复用整容器导出流程展开滚动内容保存后恢复布局滚动位置并阻止重复下载 2026/11/07: 13:57
const exportingSections = new WeakSet();
async function saveSectionImage(section) {
  if (!section || exportingSections.has(section)) return;
  exportingSections.add(section);
  const originalCursor = document.body.style.cursor;
  const originalWidth = section.style.width;
  const scrollers = Array.from(section.querySelectorAll('.table-scroll,.ht-scroll'));
  const scrollPositions = scrollers.map(element => [element, element.scrollLeft, element.scrollTop]);
  const buttons = Array.from(section.querySelectorAll('.section-download-btn'));
  const measureWidth = () => Math.ceil(Math.max(1120, section.scrollWidth, ...scrollers.map(element => element.scrollWidth + section.offsetWidth - element.clientWidth)));
  try {
    buttons.forEach(button => { button.disabled = true; button.style.visibility = 'hidden'; });
    document.body.style.cursor = 'wait';
    // ai coding: 展开时间线导出前固定当前绘图区宽度避免轨道随章节反复拉长 2026/11/23: 17:03
    const track = section.querySelector('.ht-track');
    if (track) section.style.setProperty('--ht-export-time-width', track.getBoundingClientRect().width + 'px');
    const width = measureWidth();
    section.classList.add('section-export-mode');
    section.style.width = width + 'px';
    scrollers.forEach(element => { element.scrollLeft = 0; element.scrollTop = 0; });
    await waitForExportLayout();
    section.style.width = measureWidth() + 'px';
    resizeSectionCharts(section);
    await waitForExportLayout();
    // ai coding: 持仓明细与时间线导出图片上下各增加六像素留白 2026/11/07: 14:00
    const verticalPadding = ['holdings', 'timeline'].includes(section.dataset.section) ? 6 : 0;
    await downloadElementAsPng(section, 'portfolio_' + section.dataset.section + '_' + (latestDate || 'report') + '.png', 16, verticalPadding);
  } catch (error) {
    alert(error.message);
  } finally {
    section.classList.remove('section-export-mode');
    // ai coding: 导出结束恢复时间线按容器比例缩放 2026/11/23: 17:03
    section.style.removeProperty('--ht-export-time-width');
    section.style.width = originalWidth;
    resizeSectionCharts(section);
    await waitForExportLayout();
    scrollPositions.forEach(([element, left, top]) => { element.scrollLeft = left; element.scrollTop = top; });
    document.body.style.cursor = originalCursor;
    buttons.forEach(button => { button.style.visibility = ''; button.disabled = false; });
    exportingSections.delete(section);
  }
}
"""


# ai coding: 集中生成金额遮罩与静态概览、持仓、结构和排行模块 2026/12/21: 09:32
REGION_NAMES = {"HK": "港股", "US": "美股", "CN": "A股"}
REGION_TONES = {"HK": (174, 34, 30, 8), "US": (214, 18, 28, 9), "CN": (24, 30, 36, 8)}


def escaped(value):
    return escape(str(value))


def money_text(value):
    if value == "—":
        return value
    return f'<span class="money-value">{escaped(value)}</span><span class="money-mask">—</span>'


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def tone(value):
    return "up" if number(value) and value > 0 else "down" if number(value) and value < 0 else ""


def report_rate(value, precision=2):
    if not number(value):
        return "—"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.{precision}f}%"


def overall_current(snapshot):
    return snapshot["summary"].get("regions", {}).get("整体", {}).get("current")


def overview_html(snapshot, max_dd):
    summary = snapshot["summary"]
    assets = overall_current(snapshot)
    pnl, roi = summary.get("total_pnl"), summary.get("total_roi")
    # ai coding: 跨年首日（文档年初尚未更新）静态概览与默认「年初至今」窗口一致，按结转基数展示当年收益；
    # 自期初累计口径保留在 title 提示 2027/01/01: 12:20
    carry = summary.get("carry_base")
    if number(carry) and number(assets):
        ytd_pnl = round(assets - carry, 2)
        ytd_roi = round(ytd_pnl / carry * 100, 2)
        pnl_title = f' title="自期初累计：{fmt_wan(summary.get("total_pnl"))}（{report_rate(summary.get("total_roi"))}）"'
        roi_title = pnl_title
        pnl, roi = ytd_pnl, ytd_roi
    else:
        pnl_title = roi_title = ""
    return "".join(
        f'<div class="cell"><div class="num">{name}</div><div class="val {color}"{attr}>{value}</div></div>'
        for name, value, color, attr in (
            ("持仓总资产", money_text(fmt_wan(assets if assets is not None else summary.get("holdings_current"))), "", ' id="overviewAssets"'),
            ("区间收益", money_text(fmt_wan(pnl)), tone(pnl), ' id="overviewPnl"' + pnl_title),
            ("区间收益率", report_rate(roi), tone(roi), ' id="overviewRoi"' + roi_title),
            ("最大回撤", f"{max_dd:.2f}%" if max_dd is not None else "—", "down", ' id="overviewDrawdown"'),
        )
    )


def holdings_html(snapshot, holdings):
    total = sum(h.get("current") or 0 for h in holdings)
    rows = []
    for h in sorted(holdings, key=lambda h: h.get("current") or 0, reverse=True):
        amount = h.get("current") or 0
        quantity = h.get("quantity")
        display_quantity = f"{quantity:,.3f}".rstrip("0").rstrip(".") if number(quantity) else "—"
        is_note = quantity is None and h.get("current_price_raw") is None
        rows.append(
            f'<tr data-ticker="{escaped(h["name"])}"><td>{escaped(h.get("market") or "—")}</td><td class="name">{escaped(h["name"])}</td>'
            f'<td>{money_text("—" if is_note else h.get("cost_price_raw") or "—")}</td>'
            f'<td>{money_text(h.get("current_price_raw") or "—")}</td>'
            f'<td>{money_text(display_quantity)}</td>'
            f'<td>{money_text(fmt_wan(h.get("invested")))}</td><td>{money_text(fmt_wan(h.get("current")))}</td>'
            f'<td class="{tone(h.get("pnl"))}">{money_text(fmt_wan(h.get("pnl")))}</td>'
            f'<td class="{tone(h.get("roi"))}">{report_rate(h.get("roi"))}</td>'
            f'<td>{f"{amount / total * 100:.1f}%" if total > 0 and amount else "—"}</td></tr>'
        )
    assets = overall_current(snapshot) or 0
    cash = assets - sum(h.get("current") or 0 for h in snapshot.get("holdings", []))
    cash_html = money_text(fmt_wan(cash))
    rows.append(
        '<tr class="summary-row"><td>—</td><td class="name">现金</td><td>—</td><td>—</td><td>—</td>'
        f'<td>{cash_html}</td><td>{cash_html}</td><td>—</td><td>—</td>'
        f'<td>{f"{cash / assets * 100:.1f}%" if assets else "—"}</td></tr>'
    )
    return "".join(rows)


def allocation_color_order(snapshots):
    order = {}
    for snapshot in reversed(snapshots):
        for h in sorted(holdings_for_report(snapshot), key=lambda h: h.get("current") or 0, reverse=True):
            market = h.get("market") or "其他"
            order.setdefault(market, {}).setdefault(h["name"], None)
    return {market: list(names) for market, names in order.items()}


def allocation_html(holdings, order):
    groups = {}
    for h in sorted(holdings, key=lambda h: h.get("current") or 0, reverse=True):
        if number(h.get("current")) and h["current"] > 0:
            groups.setdefault(h.get("market") or "其他", []).append(h)
    sizes = {market: sum(h["current"] for h in rows) for market, rows in groups.items()}
    total = sum(sizes.values())
    labels, bars, legends = [], [], []
    for market in sorted(groups, key=sizes.get, reverse=True):
        share = sizes[market] / total * 100
        label = escaped(REGION_NAMES.get(market, market))
        labels.append(f'<div class="market-label" style="flex:{share:.5f}">{label}<span>{share:.1f}%</span></div>')
        hue, saturation, light, step = REGION_TONES.get(market, (200, 10, 44, 7))
        market_bars, entries = [], []
        for row in groups[market]:
            name = escaped(row["name"])
            part = row["current"] / total * 100
            level = min(85, light + order[market].index(row["name"]) * step)
            color = f"hsl({hue} {saturation}% {level}%)"
            market_bars.append(
                f'<i class="segment" role="button" tabindex="0" data-name="{name}" '
                f'aria-label="{name}，{label}，占总持仓{part:.2f}%" '
                f'style="flex:{row["current"]};background:{color}"></i>'
            )
            entries.append(
                f'<button class="entry" type="button" data-name="{name}" aria-pressed="false" '
                f'aria-label="{name}，{label}，占总持仓{part:.2f}%"><i class="swatch" style="background:{color}"></i>'
                f'<span class="name">{name}</span><span class="pct">{part:.1f}%</span></button>'
            )
        bars.append(f'<div class="market-segments" style="flex:{share:.5f}">{"".join(market_bars)}</div>')
        legends.append(f'<div class="market-list"><div class="market-list-head">{label}</div>{"".join(entries)}</div>')
    return (f'<div class="market-labels">{"".join(labels)}</div>'
            f'<div class="bar" role="img" aria-label="各市场及标的占总持仓比例">{"".join(bars)}</div>'
            f'<div class="legend">{"".join(legends)}</div>')


def ranking_html(holdings):
    ranked = []
    for h in holdings:
        pnl, weight = h.get("pnl"), h.get("pos_curr_pct")
        if number(pnl):
            ranked.append((h, pnl / weight if number(weight) and weight > 0 else None))
    ranked.sort(key=lambda item: (item[1] is None, -(item[1] or 0), -item[0]["pnl"]))
    target = max((abs(value or 0) / 10000 for _, value in ranked), default=0.0001) * 1.1
    target = max(target, 0.0001)
    base = 10 ** math.floor(math.log10(target / 3))
    step = min((1, 2, 3, 5, 10), key=lambda n: abs(n - target / 3 / base)) * base
    limit = math.ceil(target / step) * step
    rows = []
    for h, value in ranked:
        line = ""
        if value is not None:
            end = 50 + value / 10000 / limit * 50
            line = (f'<i class="rank-line money-value {tone(h["pnl"])}" '
                    f'style="--left:{min(50, end):.3f}%;--span:{abs(end - 50):.3f}%;--end:{end:.3f}%"></i>')
        rows.append(
            f'<div class="rank-row" role="button" tabindex="0" aria-pressed="false" data-ticker="{escaped(h["name"])}">'
            f'<span>{escaped(h["name"])}</span><div class="rank-plot">{line}</div>'
            f'<span>{money_text(f"{h["pnl"] / 10000:+.2f}万" if h["pnl"] else "0.00万")}</span></div>'
        )
    if ranked:
        rows.append(f'<div class="rank-row money-value rank-axis"><span></span><div><span>{-limit:g}万</span><span>0</span><span>{limit:g}万</span>'
                    '<span>每1%仓位盈亏（万元）</span></div><span></span></div>')
    return "".join(rows)


# ai coding: 静态月历允许打开区间内有快照的日期，包括尚无比较收益的首日 2026/12/25: 10:46
def initial_calendar(snapshots):
    selected = datetime.fromisoformat(snapshots[-1]["date"]).date()
    snapshot_days = {snapshot["date"] for snapshot in snapshots}
    daily = {}
    for previous, snapshot in zip(snapshots, snapshots[1:]):
        old, new = previous["summary"]["holdings_current"], snapshot["summary"]["holdings_current"]
        if old > 0:
            daily[snapshot["date"]] = (new - old) / old * 100
    year, month = selected.year, selected.month
    grid = [f'<div class="cal-cell weekday">{day}</div>' for day in "一二三四五"]
    for week in calendar.Calendar().monthdatescalendar(year, month):
        for day in week[:5]:
            if day.month != month:
                grid.append('<div class="cal-cell"></div>')
                continue
            key = day.isoformat()
            rate = daily.get(key)
            has_snapshot = key in snapshot_days
            detail = f"，收益率{report_rate(rate)}" if rate is not None else "" if has_snapshot else "，无记录"
            value = f'<span class="day-value {tone(rate)}">{report_rate(rate, 1)}</span>' if rate is not None else ""
            interaction = ' aria-haspopup="dialog"' if has_snapshot else ' disabled'
            pressed = str(day == selected and has_snapshot).lower()
            grid.append(f'<button class="cal-cell" type="button" data-date="{key}" aria-pressed="{pressed}"'
                        f'{interaction} aria-label="{key}{detail}"><span class="day-num">{day.day}</span>{value}</button>')
    rate = daily.get(selected.isoformat())
    return {
        "__CALENDAR_TITLE__": f"{year}年{month}月",
        "__CALENDAR_GRID__": "".join(grid),
        "__CALENDAR_DETAIL__": f'<span class="cal-detail-date">{selected}</span><span class="cal-detail-values">'
                               f'<span>—</span><span class="{tone(rate)}">{report_rate(rate)}</span></span>',
    }


def annual_markup(stats):
    annual = stats["annual_returns"]
    benchmarks = stats.get("benchmarks", {}) if annual else {}
    header = "".join(f'<th style="text-align:center">{escaped(name)}</th>' for name in benchmarks)
    values = [{entry["year"]: entry["return"] for entry in b["data"]} for b in benchmarks.values()]

    def rate_cell(value):
        color = "up" if value is not None and value >= 0 else tone(value)
        text = ("+0.00%" if value == 0 else report_rate(value))
        return f'<td class="{color}">{text}</td>'

    nav, rows = 1.0, []
    for entry in annual:
        year, rate = entry["year"], entry["return"]
        nav *= 1 + rate / 100
        suffix = " (YTD)" if entry["type"] == "current" else ""
        row = f"<tr><td>{year}{suffix}</td><td>{nav:.4f}</td>{rate_cell(rate)}"
        rows.append(row + "".join(rate_cell(series.get(year)) for series in values) + "</tr>")
    cagr = stats.get("annual_cagr")
    foot = "" if cagr is None else (
        f'<tr><td>整体</td><td>{stats.get("annual_cumulative_nav", 0):.4f}</td>{rate_cell(cagr)}'
        + "".join(rate_cell(b["cagr"]) for b in benchmarks.values()) + "</tr>"
    )
    return {"__ANNUAL_HEAD__": header, "__ANNUAL_BODY__": "".join(rows), "__ANNUAL_FOOT__": foot}


# ai coding: 预绘默认曲线（真实时间轴 + 0轴基准 + 渐隐填充），与客户端画布无缝衔接 2026/12/23: 16:36
def line_preview(dates, values, title, label, color, padding=None, grid=False, area=False, smart_padding=False, grid_color="#e6e1d5", zero_color="#8b8579"):
    points = [(i, value) for i, value in enumerate(values) if number(value)]
    reading = dates[-1]
    marks = ""
    extra = ""
    day_nums = [datetime.fromisoformat(d).toordinal() for d in dates]
    d0 = day_nums[0] if day_nums else 0
    d_span = max(1, (day_nums[-1] - d0) if day_nums else 1)
    if points:
        minimum = min(points, key=lambda point: point[1])
        maximum = max(points, key=lambda point: point[1])
        low, high = minimum[1], maximum[1]
        if area:
            high = max(0, high)
            span = max(1, high - low)
            y_min, y_max = low - span * 0.12, high + span * 0.04
        elif smart_padding:
            span = high - low
            pad = max(span * 0.16, 1.5)
            y_min, y_max = low - pad, high + pad
        else:
            pad = padding or (high - low or abs(high) or 1) * 0.12
            y_min, y_max = low - pad, high + pad
        coords, segments, previous = [], [], -2
        for index, value in points:
            x = (day_nums[index] - d0) * 400 / d_span if len(values) > 1 else 200
            y = 6 + (y_max - value) / max(1e-9, y_max - y_min) * 86
            coords.append((x, y))
            segments.append(f'{"M" if index != previous + 1 else "L"}{x:.1f},{y:.1f}')
            previous = index
        path_d = "".join(segments)
        grad_id = "grad-" + re.sub(r'[^a-zA-Z0-9]+', '', color) + ("-a" if area else "-l")
        if area:
            fill_d = f'{path_d}L{coords[-1][0]:.1f},6L{coords[0][0]:.1f},6Z'
            grad = (f'<defs><linearGradient id="{grad_id}" x1="0" y1="0" x2="0" y2="1">'
                    f'<stop offset="0%" stop-color="{color}" stop-opacity="0.02"/>'
                    f'<stop offset="100%" stop-color="{color}" stop-opacity="0.22"/></linearGradient></defs>')
        else:
            fill_d = f'{path_d}L{coords[-1][0]:.1f},92L{coords[0][0]:.1f},92Z'
            grad = (f'<defs><linearGradient id="{grad_id}" x1="0" y1="0" x2="0" y2="1">'
                    f'<stop offset="0%" stop-color="{color}" stop-opacity="0.13"/>'
                    f'<stop offset="100%" stop-color="{color}" stop-opacity="0.005"/></linearGradient></defs>')
        if y_min < 0 < y_max:
            zero_y = 6 + (y_max - 0) / max(1e-9, y_max - y_min) * 86
            extra += f'<line x1="0" y1="{zero_y:.1f}" x2="400" y2="{zero_y:.1f}" stroke="{zero_color}" vector-effect="non-scaling-stroke"/>'
        marks = (f'{grad}{extra}<path d="{fill_d}" fill="url(#{grad_id})"/>'
                 f'<path d="{path_d}" fill="none" stroke="{color}" vector-effect="non-scaling-stroke" '
                 f'stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>')
        read_index = minimum[0] if area else len(values) - 1
        reading_date = dates[read_index]
        val_txt = f"{values[read_index]:+.2f}%" if (not area and not smart_padding and number(values[read_index]) and values[read_index] > 0) else (f"{values[read_index]:.2f}%" if number(values[read_index]) else "")
        reading_html = (f'<span class="line-reading-date">{reading_date}</span>'
                        f'<span class="line-reading-item"><i class="line-reading-swatch" style="background:{color}"></i>'
                        f'<span class="line-reading-name">{label}</span>'
                        f'<span class="line-reading-val">{val_txt}</span></span>')
    else:
        reading_html = f'<span class="line-reading-date">{reading}</span>'
    if grid:
        marks = f'<path d="M0 6H400M0 28H400M0 49H400M0 71H400M0 92H400" stroke="{grid_color}" vector-effect="non-scaling-stroke"/>' + marks
    legend = '' if area else f'<button type="button" aria-pressed="true" style="--line:{color}">{label}</button>'
    return (
        f'<div class="line-reading">{reading_html}</div><div class="line-legend">{legend}</div>'
        f'<div class="line-plot" tabindex="0" role="group" aria-label="{title}">'
        f'<svg aria-hidden="true" viewBox="0 0 400 100" preserveAspectRatio="none">{marks}</svg>'
        f'<span class="line-dates"><span>{dates[0][5:].replace("-", "/")}</span><span>{dates[-1][5:].replace("-", "/")}</span></span>'
        '</div>'
    )


# ai coding: 由配置编译章节顺序、可见性和左右边距 2026/12/21: 09:32
def component_styles(config, sections):
    def valid(value):
        return number(value) and value >= 0

    ratios = config.get("component_margin_ratio") or {}
    if not isinstance(ratios, dict):
        ratios = {}
    inner, outer = ratios.get("inner"), ratios.get("outer")
    if valid(inner) and valid(outer) and max(inner, outer):
        scale = max(inner, outer)
        ratio = (inner / scale) / (inner / scale + outer / scale)
    else:
        ratio = 0.4
    margins = config.get("component_margins") or {}
    if not isinstance(margins, dict):
        margins = {}
    groups = {}
    for name in sections:
        value = margins.get(name)
        groups.setdefault(value if valid(value) else 0, []).append(f"#section-{name}")
    styles = []
    for margin, selectors in groups.items():
        styles.append(f'{",".join(selectors)}{{--section-in:{margin * ratio:g}px;--section-out:{margin * (1 - ratio):g}px;}}')
    if config.get("date_filter") is not False and valid(margins.get("date_filter")):
        margin = margins["date_filter"]
        styles.append(f'.date-filter{{margin-inline:{margin:g}px;width:calc(100% - {2 * margin:g}px)}}')
    return "".join(styles)


def section_template(config):
    header, rest = HTML_TEMPLATE.split("<!-- sections -->", 1)
    content, footer = rest.split("<!-- /sections -->", 1)
    fragments = re.split(r'^<!-- section:([a-z_]+) -->\n', content, flags=re.M)
    sections = dict(zip(fragments[1::2], fragments[2::2]))
    switches = config.get("sections", {})
    if not isinstance(switches, dict):
        switches = {}
    order = dict.fromkeys([*switches, *sections])
    enabled = [name for name in order if name in sections and switches.get(name, True)]
    output = [header]
    if config.get("date_filter") is False:
        output[0] = re.sub(r'<!-- date-filter -->.*?<!-- /date-filter -->', '', header, flags=re.S)
    elif not config.get("save_button", True):
        output[0] = re.sub(r'  <button class="save-btn"[^\n]+\n', '', header)
    if "overview" not in enabled:
        output[0] = re.sub(r'<dialog class="money-dialog".*?</dialog>', '', output[0])
        output[0] = output[0].replace('<body>', '<body>\n<time hidden datetime="__GENERATED_AT_ISO__">__GENERATED_AT__</time>')
    for index, name in enumerate(enabled, 1):
        fragment = sections[name].replace('class="section"', f'class="section" id="section-{name}"', 1)
        output.append(re.sub(r'<span class="idx">\d+</span>', f'<span class="idx">{index:02d}</span>', fragment, count=1))
    output.append(footer)
    return "".join(output), enabled


# ai coding: 内联数据使用紧凑列式编码并防止数据终止脚本标签 2026/12/21: 09:32
def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")


def report_columns(snapshots, enabled):
    summaries = [s["summary"] for s in snapshots]
    columns = {"d": [s["date"] for s in snapshots]}
    fields = {"a": "holdings_current", "p": "total_pnl", "r": "total_roi", "w": "holdings_pos_curr_pct"}
    used = set()
    if "summary" in enabled:
        used.update("apr")
    if "position" in enabled:
        used.add("w")
    if "calendar" in enabled:
        used.add("a")
    for short, field in fields.items():
        if short in used:
            columns[short] = [summary[field] if number(summary.get(field)) else None for summary in summaries]
    # ai coding: 收益/收益率曲线改为「自然年内」口径：以每年年初整体市值为基数（跨年结转 carry_base 优先，
    # 否则取该年首条快照整体市值），避免前端跨年复利时把上年全年收益重复计入 2027/01/01: 12:10
    if "p" in columns or "r" in columns:
        year_basis = {}
        for snap in snapshots:
            yr = snap["date"][:4]
            cur = overall_current(snap)
            if not number(cur):
                continue
            carry = snap.get("summary", {}).get("carry_base")
            if yr not in year_basis:
                year_basis[yr] = carry if number(carry) else cur
            elif number(carry):
                year_basis[yr] = carry
        if "p" in columns:
            columns["p"] = [
                round((overall_current(s) - year_basis[s["date"][:4]]) / 10000, 2)
                if number(overall_current(s)) and s["date"][:4] in year_basis else None
                for s in snapshots
            ]
        if "r" in columns:
            columns["r"] = [
                round((overall_current(s) / year_basis[s["date"][:4]] - 1) * 100, 2)
                if number(overall_current(s)) and year_basis.get(s["date"][:4]) else None
                for s in snapshots
            ]
    # ai coding: 为资产走势提供与概览相同的净资产列 2026/12/31: 17:12
    if any(name in enabled for name in ("summary", "overview", "calendar", "drawdown", "stats")):
        columns["o"] = [overall_current(s) if number(overall_current(s)) else None for s in snapshots]
    # ai coding: 收益曲线只存绘图所需精度，单独保留最新原始盈亏供部署校验 2026/12/21: 09:36
    latest_pnl = summaries[-1].get("total_pnl")
    columns["total_pnl"] = latest_pnl if number(latest_pnl) else None
    return columns


# ai coding: 读取尚未有完整快照的年末汇总，仅供走势图补齐跨年节点 2026/12/31: 20:50
def chart_year_ends(config, existing_dates):
    history = config.get("chart_year_ends")
    if not isinstance(history, dict):
        return []
    points = []
    for date, totals in sorted(history.items()):
        if date in existing_dates or not re.fullmatch(r"[0-9]{4}-12-31", date) or not isinstance(totals, dict):
            continue
        point = {"d": date}
        for column, field in (("a", "net_assets"), ("p", "investment_pnl"), ("r", "roi"), ("w", "position")):
            value = totals.get(field)
            if number(value):
                point[column] = round(value / 10000, 2) if column == "p" else value
        if len(point) > 1:
            points.append(point)
    return points


# ai coding: 生成静态统计摘要与清仓横条，可选历史只保留计算所需字段 2026/12/21: 09:32
def stats_markup(snapshot, stats):
    def stat(label, value, cls="", name=None, attrs=""):
        caption = f'<div class="n">{escaped(name)}</div>' if name else ""
        return f'<div class="stat"{attrs}><div class="l">{label}</div><div class="v {cls}">{value}</div>{caption}</div>'

    output = [stat("持仓数量", f'{stats["holdings_count"]} 只')]
    drawdown = stats.get("max_drawdown")
    output.append(stat("最大回撤", report_rate(drawdown), "down", attrs=' data-stat-drawdown' + (" hidden" if drawdown is None else "")))
    for label, key, side in (("最大日收益", "max_daily_return", "max"), ("最大日亏损", "min_daily_return", "min")):
        value = stats.get(key)
        output.append(stat(label, report_rate(value), tone(value), attrs=f' data-range-stat="{side}"' + (" hidden" if value is None else "")))
    for label, key in (("最大收益率", "max_roi"), ("最小收益率", "min_roi"),
                       ("最大收益额", "max_pnl"), ("最大亏损额", "min_pnl")):
        value = stats.get(key)
        if value is not None:
            text = report_rate(value) if key.endswith("roi") else money_text(fmt_wan(value))
            output.append(stat(label, text, tone(value), stats.get(key + "_name")))
    summary = snapshot["summary"]
    pnl, roi = summary.get("holdings_pnl"), summary.get("holdings_roi")
    output.append(stat("持仓收益率", report_rate(roi), tone(roi)))
    output.append(stat("持仓收益", money_text(fmt_wan(pnl)), tone(pnl)))
    return "".join(output)


def closed_holdings(snapshots):
    keys = ("name", "invested", "current", "cost_price", "current_price")
    return [[tuple(h.get(key) for key in keys) for h in holdings_for_report(s)] for s in snapshots]


def closed_markup(snapshots):
    current = {row[0] for row in snapshots[-1]}
    positions = {}
    for snapshot in snapshots:
        for name, invested, value, cost, price in snapshot:
            if name in current:
                continue
            initial = positions.setdefault(name, [invested or 0, value or 0, cost, price])
            if value is not None:
                initial[1] = value
            if price is not None:
                initial[3] = price
    data = []
    for name, (invested, value, cost_price, last_price) in positions.items():
        pnl = value - invested
        roi = ((last_price - cost_price) / cost_price * 100 if cost_price and last_price else
               pnl / invested * 100 if invested else 0)
        data.append((name, pnl, roi))
    limit_pnl = max(1, max((abs(pnl) for _, pnl, _ in data), default=0))
    limit_roi = max(1, max((abs(roi) for _, _, roi in data), default=0))
    rows = []
    for name, pnl, roi in sorted(data, key=lambda row: row[1]):
        plots = []
        for value, limit, text, cls in ((pnl, limit_pnl, f"{pnl / 10000:.2f}万", "money-value"),
                                        (roi, limit_roi, report_rate(roi), "money-mask")):
            width = abs(value) / limit * 50
            left = 50 - width if value < 0 else 50
            plots.append(f'<div class="rank-plot {cls}"><i class="closed-bar" style="--left:{left:.3f}%;--span:{width:.3f}%"></i></div>'
                         f'<span class="{cls}">{text}</span>')
        rows.append(f'<div class="closed-row {tone(pnl)}"><span>{escaped(name)}</span>{"".join(plots)}</div>')
    return "".join(rows)


def position_fragments(snapshot, stats, sections, color_order):
    holdings = holdings_for_report(snapshot)
    fragments = {}
    if "overview" in sections:
        fragments["strip"] = overview_html(snapshot, stats.get("max_drawdown"))
    if "holdings" in sections:
        fragments["holdingsBody"] = holdings_html(snapshot, holdings)
    if "allocation" in sections:
        fragments["portfolioAllocation"] = allocation_html(holdings, color_order)
    if "ranking" in sections:
        fragments["chartRanking"] = ranking_html(holdings)
    if "stats" in sections:
        fragments["statsGrid"] = stats_markup(snapshot, stats)
    return fragments


# ai coding: 按参考工作表的格式显示历史快照，并由市场归属重算区域汇总 2026/12/25: 11:13
def calendar_snapshot(snapshot):
    summary = snapshot["summary"]
    regions = summary.get("regions") or {}
    overall = regions.get("整体", {})
    invested, current = summary.get("holdings_invested"), summary.get("holdings_current")
    overall_invested, overall_value = overall.get("invested"), overall.get("current")
    currencies = {"HKD": "HK$", "USD": "$", "CNY": "¥"}
    market_suffixes = {"HK": {"HK"}, "US": {"US"}, "CN": {"SH", "SZ", "BJ"}}

    def decimal(value, precision, suffix="", missing="—"):
        if not number(value):
            return missing
        return f"{value:.{precision}f}{suffix}".replace("-", "−")

    def money(value, suffix="万"):
        return decimal(value / 10000 if number(value) else None, 1, suffix)

    def price(holding, field, precision):
        prefix = currencies.get(holding.get("currency"), "")
        raw = holding.get(field + "_raw")
        text = str(raw).strip() if raw is not None else ""
        if not text:
            value = holding.get(field)
            return prefix + decimal(value, precision) if number(value) else "—"
        match = re.fullmatch(r"(HK\$|US\$|[\$¥￥])?([−+-]?\d[\d,]*(?:\.\d+)?)(万)?", text)
        if not match:
            return text
        explicit_currency, digits, unit = match.groups()
        value = float(digits.replace(",", "").replace("−", "-"))
        return (explicit_currency or prefix) + decimal(value, precision, unit or "")

    def share(rate, amount, total, precision=1, missing="—"):
        if not number(rate) and number(amount) and number(total) and total:
            rate = amount / total * 100
        return decimal(rate, precision, "%", missing)

    # ai coding: 汇总 US 持仓至境外，所有其他市场持仓至国内 2026/12/25: 11:13
    regional_holdings = {"国内": [0, 0], "境外": [0, 0]}
    holdings = []
    for holding in snapshot.get("holdings", []):
        quantity = holding.get("quantity")
        cost, value = holding.get("invested"), holding.get("current")
        if quantity == 0 and not (cost or value):
            continue
        roi = holding.get("roi")
        market = holding.get("market")
        region = "境外" if str(market or "").strip().upper() == "US" else "国内"
        regional_holdings[region][0] += cost if number(cost) else 0
        regional_holdings[region][1] += value if number(value) else 0
        code = str(holding.get("code") or "—")
        symbol, _, suffix = code.rpartition(".")
        if symbol and suffix.upper() in market_suffixes.get(market, ()):
            code = symbol
        holdings.append([
            market or "—", holding.get("name") or "—", code,
            price(holding, "cost_price", 1), price(holding, "current_price", 2),
            share(holding.get("pos_cost_pct"), cost, overall_invested),
            share(holding.get("pos_curr_pct"), value, overall_value),
            roi if number(roi) else None,
            decimal(quantity, 3).rstrip("0").rstrip("."),
            money(cost), money(value),
        ])

    cash = overall_value - current if number(overall_value) and number(current) else None
    start, added, base = (summary.get(field) for field in ("year_start", "salary_surplus", "base"))
    salary_surplus = number(added)
    if not salary_surplus and number(start) and number(base):
        added = base - start
    # ai coding: 按对应持仓金额分摊整体差额，并以各区域资产为分母补齐仓位率 2026/12/25: 11:13
    def allocate_total(domestic, overseas, total):
        subtotal = domestic + overseas
        if not number(total) or subtotal == 0:
            return domestic, overseas
        domestic_total = round(total * (domestic / subtotal), 2)
        return domestic_total, round(total - domestic_total, 2)

    domestic, overseas = regional_holdings.values()
    invested_by_region = allocate_total(domestic[0], overseas[0], overall_invested)
    current_by_region = allocate_total(domestic[1], overseas[1], overall_value)
    region_rows = [[
        "整体", money(overall_invested), money(overall_value),
        share(summary.get("holdings_pos_cost_pct"), invested, overall_invested, 0),
        share(summary.get("holdings_pos_curr_pct"), current, overall_value, 0),
    ]]
    for index, (name, (cost, value)) in enumerate(regional_holdings.items()):
        region_invested, region_value = invested_by_region[index], current_by_region[index]
        region_rows.append([
            name, money(region_invested), money(region_value),
            share(None, cost, region_invested, 0, "0%" if cost == 0 else "—"),
            share(None, value, region_value, 0, "0%" if value == 0 else "—"),
        ])

    return {
        "holdings": holdings,
        "totals": [money(invested), money(current)],
        "cash": money(cash, ""),
        "annual": [money(start), money(added), money(base), money(summary.get("total_pnl")),
                   decimal(summary.get("total_roi"), 2, "%")],
        "salarySurplus": salary_surplus,
        "regions": region_rows,
    }


# ai coding: 可选日期筛选首次改动时才载入历史，供 HTTP 与本地文件共用 2026/12/21: 09:32
HISTORY_NAME = r"portfolio-history-[0-9a-f]{16}\.js"


def write_history(snapshots, enabled, color_order, directory):
    history = {"fragments": [position_fragments(s, calculate_stats([s]) if "stats" in enabled else {},
                                                enabled, color_order) for s in snapshots]}
    if "closed" in enabled:
        history["closed"] = closed_holdings(snapshots)
    # ai coding: 复用哈希资源写入逻辑保存日期筛选历史 2026/12/25: 10:47
    return write_hashed_script(directory, "history", "window.portfolioHistory=" + compact_json(history) + ";")


# ai coding: 按内容哈希发布交互和日历快照资源，并清理旧版本 2026/12/25: 10:47
FEATURE_NAME = r"portfolio-(?:calendar(?:-snapshots)?|timeline|export)-[0-9a-f]{16}\.js"


def write_feature(directory, name, source):
    return write_hashed_script(directory, name, optimize_template(source, ()).strip())


def write_hashed_script(directory, name, source):
    content = source.encode()
    filename = f"portfolio-{name}-{sha256(content).hexdigest()[:16]}.js"
    if not (directory / filename).is_file():
        write_asset(directory / filename, content)
    return filename


# ai coding: 紧凑输出模板并剔除未启用模块涉及的脚本 2026/12/21: 09:32
def optimize_template(template, enabled):
    section = re.compile(r'^ *// @section ([a-z_]+)\n((?:(?!^ *// @section ).)*?)^ *// @endsection\n', re.M | re.S)
    while section.search(template):
        template = section.sub(lambda match: match[2] if match[1] in enabled else "", template)
    template = re.sub(r'<!--.*?-->', '', template, flags=re.S)
    hallmark_comments = re.findall(r'/\* Hallmark[^*]*\*/', template)
    template = re.sub(r'/\*.*?\*/', '', template, flags=re.S)
    template = re.sub(r'^\s*//[^\n]*\n', '', template, flags=re.M)
    template = re.sub(r'[ \t]+(?=\n)', '', template)
    template = re.sub(r'\n[ \t]*', '\n', template)
    stamp = ('\n'.join(hallmark_comments) + '\n') if hallmark_comments else ''
    return re.sub(r'<style>(.*?)</style>', lambda match: '<style>' + stamp + match[1].replace('\n', '') + '</style>',
                  template, flags=re.S)


# ai coding: 时间线隐藏最近已归零且尚未记录清仓日期的交易 2026/11/27: 15:11
def filter_timeline_trades(trades, snapshots):
    last_positions = {}
    for snapshot in snapshots:
        for holding in snapshot.get("holdings", []):
            quantity = holding.get("quantity")
            if quantity is not None:
                last_positions[holding["name"]] = (snapshot["date"], quantity)

    zero_dates = {name: date for name, (date, quantity) in last_positions.items() if quantity == 0}
    return [
        trade for trade in trades
        if trade.get("sell_date") or zero_dates.get(trade["name"], "") < trade["buy_date"]
    ]


# ai coding: 串行发布报告及资源，在并行运行时避免清理其他生成进程引用的文件 2026/12/21: 09:36
@contextmanager
def report_output_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:
        yield
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def generate_report(snapshots, stats):
    """生成 HTML 报告。"""
    project = Path(__file__).resolve().parent
    public_dir = project / "public"
    with report_output_lock(public_dir):
        return build_report(snapshots, stats, project, public_dir)


# ai coding: 读取配置并在构建期筛选、排序和渲染已启用模块 2026/12/21: 09:36
def build_report(snapshots, stats, project, public_dir):
    try:
        config = json.loads((project / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {"sections": {}, "save_button": True}
    template, enabled = section_template(config)
    generated_at = datetime.now(timezone(timedelta(hours=8)))
    report_day = generated_at.date().isoformat()
    year_start = f"{generated_at.year}-01-01"
    indices = [index for index, snapshot in enumerate(snapshots) if year_start <= snapshot["date"] <= report_day]
    # ai coding: 当年暂无快照时，以最近有数据的年份作为默认年初至今 2026/12/31: 17:12
    if not indices:
        indices = [index for index, snapshot in enumerate(snapshots) if snapshot["date"] <= report_day]
        if not indices:
            indices = list(range(len(snapshots)))
        latest_year = snapshots[indices[-1]]["date"][:4]
        indices = [index for index in indices if snapshots[index]["date"].startswith(latest_year)]
        year_start = f"{latest_year}-01-01"
        report_day = max(report_day, snapshots[indices[-1]]["date"])
    first, last = indices[0], indices[-1]
    visible = snapshots[first:last + 1]
    latest = visible[-1]
    visible_stats = calculate_stats(visible) if any(name in enabled for name in ("overview", "stats")) else {}
    colors = allocation_color_order(snapshots) if "allocation" in enabled else {}
    fragments = position_fragments(latest, visible_stats, enabled, colors)

    active_images = set()
    timeline_html, timeline_script = "", ""
    if "timeline" in enabled:
        timeline = config.setdefault("timeline", {})
        if timeline.get("trades"):
            timeline["trades"] = filter_timeline_trades(timeline["trades"], snapshots)
        timeline_html = generate_timeline_html(config, public_dir / "img", active_images)
        if '<script>' in timeline_html:
            timeline_html, script = timeline_html.split('<script>', 1)
            timeline_script = script.removesuffix('</script>')

    # ai coding: 为已启用的日历生成独立快照资源，双击日期时按需载入 2026/12/25: 10:47
    features = {}
    feature_dir = public_dir / "assets"
    if timeline_script:
        features["timeline"] = write_feature(feature_dir, "timeline", timeline_script)
    if "calendar" in enabled:
        features["calendar"] = write_feature(feature_dir, "calendar", CALENDAR_SCRIPT)
        details = {snapshot["date"]: calendar_snapshot(snapshot) for snapshot in snapshots}
        source = "window.portfolioCalendarSnapshots=" + compact_json(details) + ";"
        features["calendar-snapshots"] = write_hashed_script(feature_dir, "calendar-snapshots", source)
    show_dates = config.get("date_filter") is not False
    # ai coding: 日历单独启用时也发布保存快照所需的 PNG 导出模块 2026/12/25: 11:08
    if ((show_dates and config.get("save_button", True)) or
            any(name in enabled for name in ("holdings", "timeline", "calendar")) or
            (enabled and config.get("section_download_buttons", True))):
        # ai coding: 缩略图副本仅随截图功能加载，兼容直接打开本地报告导出 PNG 2026/12/21: 09:37
        thumbs = {name: b64encode((public_dir / "img" / name).read_bytes()).decode("ascii")
                  for name in sorted(active_images) if name.endswith("-thumb.webp")}
        export_source = f"const exportThumbnails={compact_json(thumbs)};\n" + EXPORT_SCRIPT
        features["export"] = write_feature(feature_dir, "export", export_source)
    raw_data = {"columns": report_columns(snapshots, enabled), "first": first, "last": last, "features": features}
    # ai coding: 单独下发图表年末数据，避免混入日度快照、日期筛选或日历 2026/12/31: 17:12
    has_line_charts = any(name in enabled for name in ("summary", "position", "drawdown"))
    if has_line_charts:
        raw_data["yearEnds"] = chart_year_ends(config, {s["date"] for s in snapshots})
        raw_data["reportYear"] = generated_at.year
    active_history = set()
    if show_dates:
        name = write_history(snapshots, enabled, colors, public_dir / "data")
        raw_data["history"] = name
        active_history.add(name)

    # ai coding: 只为启用的年化模块计算表格与基准数据 2026/12/21: 09:32
    if "annual_returns" in enabled:
        # Calculate annual returns: historical (from config) + completed/current snapshot years (2026+) + overall CAGR
        annual_data = []
        history = config.get("annual_returns_history", {})
        history_years = {int(y) for y in history}
        cumulative_nav = 1.0  # 累计净值
        first_year = None
        for year, ret in sorted(history.items()):
            annual_data.append({"year": int(year), "return": round(ret, 2), "type": "history"})
            cumulative_nav *= (1 + ret / 100)
            if first_year is None:
                first_year = int(year)
        # ai coding: 自动保留 2026 起已完成自然年及当年收益，跨年后不再丢失上一年或错标 YTD 2027/01/01: 10:55
        # ai coding: 自然年收益按「年末整体市值 / 年初整体市值」计算：年初取 config chart_year_ends 上年末
        # 净资产（或该年首条快照的整体市值），年末取该年最后一条快照；当年 YTD 同理。文档 total_roi 是
        # 「自期初累计」口径，不能直接当自然年收益，否则跨年时会把全年收益重复计入 2027/01/01: 12:00
        year_end_assets = {}
        for date_key, totals in (config.get("chart_year_ends") or {}).items():
            if isinstance(totals, dict) and number(totals.get("net_assets")):
                year_end_assets[date_key[:4]] = totals["net_assets"]
        first_by_year, last_by_year = {}, {}
        for snap in snapshots:
            d_str = snap.get("date", "")
            if len(d_str) >= 4 and int(d_str[:4]) >= 2026:
                yr = int(d_str[:4])
                cur = overall_current(snap)
                if number(cur):
                    if yr not in first_by_year:
                        first_by_year[yr] = cur
                    last_by_year[yr] = (d_str, cur, snap)
        latest_snap = snapshots[-1] if snapshots else {}
        snap_date = latest_snap.get("date", "")
        for yr in sorted(last_by_year):
            if yr in history_years:
                continue
            yr_date, yr_cur, yr_snap = last_by_year[yr]
            is_ytd = yr == generated_at.year and not yr_date.endswith("-12-31")
            carry = yr_snap.get("summary", {}).get("carry_base")
            start_asset = carry or year_end_assets.get(str(yr - 1)) or first_by_year.get(yr)
            if start_asset:
                yr_roi = (yr_cur / start_asset - 1) * 100
            else:
                yr_roi = yr_snap.get("summary", {}).get("total_roi") or 0.0
            if abs(yr_roi) < 0.005:
                yr_roi = 0.0
            annual_data.append({"year": yr, "return": round(yr_roi, 2), "type": "current" if is_ytd else "history"})
            cumulative_nav *= (1 + yr_roi / 100)
            if first_year is None:
                first_year = yr
        if first_year is not None and snap_date:
            try:
                d = datetime.strptime(snap_date, "%Y-%m-%d")
                from_start = datetime(first_year, 1, 1)
                total_days = (d - from_start).days
                if total_days > 0:
                    years = total_days / 365.0
                    cagr = cumulative_nav ** (1.0 / years) - 1
                    stats["annual_cagr"] = round(cagr * 100, 2)
                    stats["annual_cumulative_nav"] = round(cumulative_nav, 4)
                    stats["annual_years"] = round(years, 2)
            except:
                pass
        stats["annual_returns"] = annual_data

        # Benchmark indices (沪深300, 纳斯达克, etc.)
        benchmarks_cfg = config.get("annual_returns_benchmarks", {})
        if benchmarks_cfg.get("show") and benchmarks_cfg.get("indices"):
            # Try to load current year YTD from temp file (fetched by pipeline)
            bench_ytd = {}
            bench_path = project / ".tmp_benchmarks.json"
            if os.path.exists(bench_path):
                try:
                    with open(bench_path, "r", encoding="utf-8") as f:
                        bench_ytd = json.load(f)
                except:
                    pass

            snap_year = int(snap_date[:4]) if snap_date else generated_at.year
            benchmark_data = {}
            for name, idx_cfg in benchmarks_cfg["indices"].items():
                idx_history = idx_cfg.get("history", {})
                idx_annual = []
                idx_nav = 1.0
                idx_first_year = None
                for yr, ret in sorted(idx_history.items()):
                    idx_annual.append({"year": int(yr), "return": round(ret, 2)})
                    idx_nav *= (1 + ret / 100)
                    if idx_first_year is None:
                        idx_first_year = int(yr)
                # Append live YTD only when snap_year is not already fixed in config history
                # ai coding: 跨年首日实时行情仍是上年收盘（chg_ytd 属上年），仅当行情年份 == 快照年份才追加，
                # 避免把上年 YTD 重复计入新年 2027/01/01: 12:05
                ytd = bench_ytd.get(name)
                bench_year = bench_ytd.get("_year")
                if (ytd is not None and str(snap_year) not in idx_history
                        and (bench_year is None or bench_year == snap_year)):
                    idx_annual.append({"year": snap_year, "return": round(ytd, 2)})
                    idx_nav *= (1 + ytd / 100)
                # CAGR
                idx_cagr = None
                if idx_first_year is not None and snap_date:
                    try:
                        d2 = datetime.strptime(snap_date, "%Y-%m-%d")
                        total_days2 = (d2 - datetime(idx_first_year, 1, 1)).days
                        if total_days2 > 0:
                            years2 = total_days2 / 365.0
                            idx_cagr = round((idx_nav ** (1.0 / years2) - 1) * 100, 2)
                    except:
                        pass
                benchmark_data[name] = {
                    "data": idx_annual,
                    "cagr": idx_cagr,
                    "cum_nav": round(idx_nav, 4),
                }
            stats["benchmarks"] = benchmark_data

    # ai coding: 分别校验桌面与移动端页面宽度并为无效配置保留默认值 2026/12/01: 09:07
    page_widths = {"desktop": 780, "mobile": 600}
    configured_widths = config.get("page_width")
    if isinstance(configured_widths, dict):
        for device in page_widths:
            width = configured_widths.get(device)
            if type(width) is int and width > 0:
                page_widths[device] = width

    # ai coding: 注入静态正文与压缩数据，复用同一字节内容原子更新报告及网页入口 2026/12/21: 09:32
    THEME_PREVIEW_PALETTES = {
        "terrazzo": {"roi": "#0f766e", "ink": "#191715", "grid": "#e6e1d5", "zero": "#8b8579"},
        "warm_gray": {"roi": "#236449", "ink": "#111111", "grid": "#eae8e4", "zero": "#c9c3b8"},
        "soft_shadow": {"roi": "#236449", "ink": "#111111", "grid": "#ececea", "zero": "#c8c8c4"},
        "plain": {"roi": "#236449", "ink": "#111111", "grid": "#ececec", "zero": "#c4c4c4"},
        "grid": {"roi": "#0d9488", "ink": "#101726", "grid": "#dfe5f0", "zero": "#64748b"},
        "terminal": {"roi": "#4ade80", "ink": "#def5e5", "grid": "#1a271f", "zero": "#476b53"},
        "noir_gold": {"roi": "#34d399", "ink": "#f3efe6", "grid": "#222026", "zero": "#6e624d"},
        "newsprint": {"roi": "#166534", "ink": "#1b1815", "grid": "#dad3c3", "zero": "#7c7262"},
        "blueprint": {"roi": "#5eead4", "ink": "#ebf4ff", "grid": "rgba(194,217,242,.15)", "zero": "rgba(125,211,252,.65)"},
        "cobalt": {"roi": "#0f766e", "ink": "#172033", "grid": "#e6ecf5", "zero": "#7d8ba3"},
        "furrow": {"roi": "#287349", "ink": "#1b1916", "grid": "#ebe5d9", "zero": "#8c8376"},
        "pure_ledger": {"roi": "#15803d", "ink": "#111111", "grid": "#eef0f3", "zero": "#b8c0cc"},
        "sticker_pop": {"roi": "#6ef08d", "ink": "#e5e0d5", "grid": "#303030", "zero": "#706b62"},
        "sticker_light": {"roi": "#137a45", "ink": "#191919", "grid": "#eceae4", "zero": "#b0aca4"},
    }
    active_theme = config["theme"] if config.get("theme") in THEME_PREVIEW_PALETTES else "terrazzo"
    tp = THEME_PREVIEW_PALETTES[active_theme]
    summary_config = config.get("summary_series") or {}
    if not isinstance(summary_config, dict):
        summary_config = {}
    summary_defaults = {"asset": False, "pnl": False, "roi": True}
    summary_defaults.update({key: value for key, value in summary_config.items()
                             if key in summary_defaults and type(value) is bool})
    substitutions = {
        "__DESKTOP_PAGE_WIDTH__": page_widths["desktop"],
        "__MOBILE_PAGE_WIDTH__": page_widths["mobile"],
        "__COMPONENT_STYLES__": component_styles(config, enabled),
        "__DATA__": compact_json(raw_data),
        "__CONFIG__": compact_json({
            "section_download_buttons": config.get("section_download_buttons", True),
            "summary_series": summary_defaults,
        }),
        "__DATE_START__": year_start,
        "__DATE_END__": report_day,
        "__PAGE_THEME__": active_theme,
        "__TIMELINE_HTML__": timeline_html,
        "__GENERATED_AT__": generated_at.strftime("%Y-%m-%d %H:%M"),
        "__GENERATED_AT_ISO__": generated_at.isoformat(timespec="minutes"),
    }
    for key, id_ in (("OVERVIEW", "strip"), ("ALLOCATION", "portfolioAllocation"), ("RANKING", "chartRanking"),
                     ("HOLDINGS", "holdingsBody"), ("STATS_GRID", "statsGrid")):
        substitutions[f"__{key}__"] = fragments.get(id_, "")
    dates = raw_data["columns"]["d"][first:last + 1]
    if "summary" in enabled:
        substitutions["__SUMMARY_PREVIEW__"] = line_preview(dates, raw_data["columns"]["r"][first:last + 1],
                                                          "资产与收益走势", "收益率", tp["roi"], grid=True,
                                                          grid_color=tp["grid"], zero_color=tp["zero"])
    if "position" in enabled:
        substitutions["__POSITION_PREVIEW__"] = line_preview(dates, raw_data["columns"]["w"][first:last + 1],
                                                           "仓位率", "仓位", tp["ink"], smart_padding=True,
                                                           grid_color=tp["grid"], zero_color=tp["zero"])
    if "drawdown" in enabled:
        values = [overall_current(snapshot) or 0 for snapshot in visible]
        drawdowns, _ = calculate_drawdown(values)
        substitutions["__DRAWDOWN_PREVIEW__"] = line_preview(dates, drawdowns, "回撤分析", "回撤", tp["ink"], area=True,
                                                             grid_color=tp["grid"], zero_color=tp["zero"])
    if "calendar" in enabled:
        substitutions.update(initial_calendar(visible))
    if "annual_returns" in enabled:
        substitutions.update(annual_markup(stats))
    if "closed" in enabled:
        rows = closed_markup(closed_holdings(visible))
        substitutions.update(__CLOSED_ROWS__=rows, __CLOSED_HIDDEN__="" if rows else " hidden")

    switches = [*enabled, *(["date_filter"] if show_dates else [])]
    if show_dates and "closed" in enabled:
        switches.append("closed_range")
    # ai coding: 按同一条件启用折线脚本与年末数据 2026/12/31: 17:12
    if has_line_charts:
        switches.append("line_charts")
    html = re.sub(r"__[A-Z_]+__", lambda match: str(substitutions[match[0]]), optimize_template(template, switches))
    output_file = project / "report.html"
    content = html.encode("utf-8")
    write_asset(output_file, content)
    write_asset(public_dir / "index.html", content)
    clean_assets(public_dir / "img", PICTURE_NAME, active_images)
    clean_assets(public_dir / "data", HISTORY_NAME, active_history)
    clean_assets(feature_dir, FEATURE_NAME, set(features.values()))
    return str(output_file)


# ── 主入口 ────────────────────────────────────────────────

def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    snap_dir = os.path.join(script_dir, "portfolio_snapshots")

    if not os.path.exists(snap_dir):
        print("Error: portfolio_snapshots/ 目录不存在", file=sys.stderr)
        sys.exit(1)

    snapshots = load_snapshots(snap_dir)
    if not snapshots:
        print("Error: 没有找到快照文件", file=sys.stderr)
        sys.exit(1)

    stats = calculate_stats(snapshots)
    output_file = generate_report(snapshots, stats)
    # ai coding: 网页入口已由生成器直接写入，无需重新读取报告 2026/12/21: 09:32
    public_file = os.path.join(script_dir, "public", "index.html")

    print(f"[OK] 报告已生成: {output_file}")
    # ai coding: 显示已同步的网页入口便于确认配置已写入实际页面 2026/11/06: 19:01
    print(f"     网页入口已同步: {public_file}")
    print(f"     快照数量: {len(snapshots)}")
    print(f"     最新日期: {stats.get('latest_date', 'N/A')}")
    print(f"     持仓数量: {stats.get('holdings_count', 0)}")


if __name__ == "__main__":
    main()
