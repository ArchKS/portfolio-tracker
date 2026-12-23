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
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="description" content="个人投资组合每日快照与收益追踪报告">
<title>PORTFOLIO</title>
<link rel="icon" href="data:,">
<!-- ai coding: 直接使用本机字体和内联组件，避免浏览器隐式请求图标 2026/12/21: 09:36 -->
<style>
:root{
  --paper:#fcfbf8;
  --paper-hover:#f5f4f0;
  --paper-row-hover:#f8f7f3;
  --paper-active:#efede7;
  --surface-elevated:#fffefb;
  --surface-control:#f4f3ef;
  --ink:#111111;
  --ink-2:#5b5b5b;
  --ink-3:#9a9a9a;
  --ink-meta:#737373;
  --ink-disabled:#9aa3a5;
  --rule:#e4e4e4;
  --rule-strong:#111111;
  --grid-line:#eae8e4;
  --grid-zero:#c9c3b8;
  --cal-rule:#edf0ee;
  --cal-pill:#eef1ef;
  --accent:#e4002b;      /* Swiss red */
  --focus-ring:#e4002b;
  /* ai coding: 所有盈亏文字与图表统一使用深红盈利深绿亏损 2026/11/06: 18:31 */
  --profit:#9f2d36;
  --loss:#236449;
  --ht-neutral-color:#656565;
  --shadow-popover:0 6px 24px rgba(17,17,17,.08);
  --shadow-pill:0 1px 2px rgba(17,17,17,.08);
  --backdrop-dim:rgba(17,17,17,.22);
  --backdrop-dark:rgba(17,17,17,.74);
  --font-sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Segoe UI",Roboto,sans-serif;
  --dur-micro:120ms;
  --dur-short:220ms;
  --dur-long:360ms;
  --ease-out:cubic-bezier(0.22,1,0.36,1);
  --ease-in:cubic-bezier(0.4,0,1,1);
  --ease-in-out:cubic-bezier(0.65,0,0.35,1);
  --pad:28px;
}
*{margin:0;padding:0;box-sizing:border-box;}
html,body{background:var(--paper);}
/* ai coding: 限制页面宽度并裁切横向溢出防止苹果手机整页左右滑动 2026/11/06: 16:41 */
html,body{width:100%;overflow-x:hidden;overscroll-behavior-x:none;}
@supports(overflow:clip){html,body{overflow-x:clip;}}
/* ai coding: 统一瞬显键盘焦点环，保证所有交互控件具备清晰焦点反馈 2026/12/23: 16:36 */
:where(a,button,input,select,summary,[tabindex]):focus-visible{outline:2px solid var(--focus-ring);outline-offset:2px;}
/* ai coding: 表格和时间线保留内部横向滚动并阻止滚动传递到整页 2026/11/06: 16:41 */
.table-scroll,.timeline-card{overscroll-behavior-x:contain;max-width:100%;}
.chart-card{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;}
/* ai coding: 原生系统字体直接绘制首屏中英文 2026/12/21: 09:34 */
body{
  font-family:var(--font-sans);
  color:var(--ink);
  line-height:1.5;
  font-feature-settings:"tnum" 1;
  -webkit-font-smoothing:antialiased;
  padding:var(--pad);
  /* ai coding: 从配置读取桌面网页最大宽度 2026/12/01: 09:07 */
  max-width:__DESKTOP_PAGE_WIDTH__px;
  margin:0 auto;
  touch-action:manipulation;
}
.up{color:var(--profit);}
.down{color:var(--loss);}

/* ai coding: 合并页眉与保存按钮的基础规则 2026/12/21: 09:32 */
.masthead{margin-bottom:28px;}
.save-btn{border:0;background:transparent;color:var(--ink-2);padding:8px 6px;border-radius:6px;font-size:12px;font-weight:600;font-family:inherit;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.save-btn:hover{background:var(--paper-hover);color:var(--ink);}
.save-btn:active{transform:translateY(1px);}

/* ── Section ── */
.section{margin-bottom:44px;min-width:0;max-width:100%;}
#page{width:100%;max-width:100%;min-width:0;overflow-x:clip;}
#page>.section:not(.section-export-mode){overflow-x:clip;}
/* ai coding: 移除章节标题下方的装饰分隔线 2026/10/09: 15:56 */
.section-head{display:flex;align-items:baseline;gap:14px;padding-bottom:10px;margin-bottom:20px;}
.section-head .idx{font-size:13px;font-weight:700;color:var(--accent);font-variant-numeric:tabular-nums;}
.section-head h2{font-size:21px;font-weight:700;letter-spacing:-.01em;text-wrap:balance;}
/* ai coding: 概览右侧目录与金额开关水平排列并在图片导出时隐藏 2026/11/07: 14:10 */
.page-toc{position:relative;margin-left:auto;align-self:center;display:flex;align-items:center;gap:2px;}
/* ai coding: 增加金额可见开关和密码输入窗口默认隐藏金额片段 2026/11/07: 14:10 */
body:not([data-money-visible="true"]) .money-value{display:none!important;}
.money-dialog{margin:auto;padding:20px;border:0;border-radius:12px;background:var(--paper);color:var(--ink);width:min(320px,calc(100% - 32px));box-shadow:var(--shadow-popover);}
.money-dialog::backdrop{background:var(--backdrop-dim);}
.money-dialog form{display:grid;gap:12px;}
.money-dialog label{font-size:14px;}
.money-dialog input{width:100%;font:inherit;font-size:16px;padding:10px;border:1px solid var(--rule);border-radius:6px;background:var(--surface-elevated);color:var(--ink);}
.money-dialog button{font:inherit;padding:10px;border:0;border-radius:6px;background:var(--ink);color:var(--paper);cursor:pointer;transition:opacity var(--dur-micro) var(--ease-out),background-color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.money-dialog button:hover{opacity:.88;}
.money-dialog button:active{transform:translateY(1px);}
/* ai coding: 密码窗口操作按钮改为右下角取消与确定 2026/11/07: 14:20 */
.money-dialog-actions{display:flex;justify-content:flex-end;gap:8px;}
.money-dialog-actions button{padding:9px 18px;min-height:44px;}
.money-dialog-actions button[type="button"]{background:transparent;color:var(--ink-2);}
.money-dialog-actions button[type="button"]:hover{background:var(--paper-hover);opacity:1;color:var(--ink);}
.page-toc-toggle{display:flex;align-items:center;justify-content:center;width:36px;height:36px;background:transparent;border:0;color:var(--ink-2);cursor:pointer;border-radius:6px;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.page-toc-toggle svg{width:20px;height:20px;}
.page-toc-toggle:hover{background:var(--paper-hover);color:var(--ink);}
.page-toc-toggle:active{transform:translateY(1px);}
.page-toc-list{position:absolute;right:0;top:calc(100% + 8px);z-index:20;width:220px;max-width:calc(100vw - 64px);padding:6px;background:var(--surface-elevated);border:1px solid var(--rule);border-radius:10px;box-shadow:var(--shadow-popover);transform-origin:top right;animation:panel-enter var(--dur-short) var(--ease-out);}
.page-toc-list[hidden]{display:none!important;}
.page-toc-list a{display:block;padding:9px 12px;color:var(--ink);font-size:13px;text-decoration:none;border-radius:5px;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out);}
.page-toc-list a:hover,.page-toc-list a:focus-visible{background:var(--paper-hover);}
@keyframes panel-enter{from{opacity:0;transform:translateY(-4px) scale(.98);}to{opacity:1;transform:translateY(0) scale(1);}}
@keyframes fade-rise{from{opacity:0;transform:translateY(4px);}to{opacity:1;transform:translateY(0);}}
.section-export-mode .page-toc{display:none;}
.section-download-btn{width:26px;height:26px;display:inline-flex;align-items:center;justify-content:center;align-self:center;padding:0;border:0;border-radius:4px;background:transparent;color:var(--ink-3);cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.section-download-btn:hover{background:var(--paper-hover);color:var(--ink);}
.section-download-btn:active{transform:translateY(1px);}
.section-download-btn:focus-visible{outline:2px solid var(--focus-ring);outline-offset:2px;}
.section-download-btn:disabled{cursor:wait;}
.section-download-btn svg{width:16px;height:16px;display:block;}
.section.section-export-mode{max-width:none!important;background:var(--surface-elevated);}
.section.section-export-mode .section-head{flex-wrap:nowrap;gap:14px;}
.section.section-export-mode .section-head h2{font-size:21px;}
.section.section-export-mode .table-scroll{overflow:visible!important;}
/* ai coding: 时间线导出展开完整横向区域并取消固定姓名避免截断截图 2026/11/07: 13:57 */
.section.section-export-mode .ht-scroll{overflow:visible!important;}
.section.section-export-mode .ht-name{position:static;}
.section.section-export-mode .line-ranges{display:none!important;}
.section:is([data-section="holdings"],[data-section="timeline"]) .section-head h2{touch-action:manipulation;user-select:none;-webkit-user-select:none;}
.section.section-export-mode table{width:100%;font-size:13px;}
.section.section-export-mode thead th{padding:12px 16px;font-size:11px;}
.section.section-export-mode tbody td{padding:11px 16px;}
.section.section-export-mode .chart-card{padding:24px;min-width:0;max-width:100%;}
/* ai coding: 将概览标题旁的更新日期设为浅灰小字 2026/11/26: 21:28 */
.report-timestamp{font-size:11px;color:var(--ink-meta);white-space:nowrap;}
/* ai coding: 合并日期筛选、概览和统计的重复规则 2026/12/21: 09:32 */
.date-filter{display:grid;grid-template-columns:max-content max-content auto;align-items:center;gap:12px;margin-top:20px;}
.date-filter label{display:flex;align-items:center;gap:8px;min-width:0;font-size:12px;color:var(--ink-3);white-space:nowrap;}
.date-filter input{font:inherit;border:0;color:var(--ink);min-width:0;}
.date-filter-status{grid-column:1/-1;grid-row:2;width:100%;color:var(--loss);}
.date-filter-status:empty{display:none;}
.date-filter .save-btn{grid-column:3;grid-row:1;justify-self:start;white-space:nowrap;}
.strip,.stat-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:24px 20px;}
.cell,.stat{min-width:0;}
.cell .num,.stat .l{font-size:11px;color:var(--ink-3);}
.cell .val{font-size:28px;font-weight:650;letter-spacing:-.02em;margin-top:8px;font-variant-numeric:tabular-nums;line-height:1.2;}
.stat .v{font-size:21px;line-height:1.3;margin-top:8px;font-weight:600;overflow-wrap:anywhere;}
.stat .n{font-size:12px;color:var(--ink-2);line-height:1.5;margin-top:5px;overflow-wrap:anywhere;}

/* ── Chart card ── */
/* ai coding: 仅移除图表容器边框而不修改图表内部线条 2026/10/09: 15:56 */
.chart-card{padding:24px;min-width:0;max-width:100%;}
/* ai coding: 非饼图容器铺满内容区宽度并移除左右内边距，保留饼图和表格原布局 2026/10/09: 16:08 */
.section[data-section="summary"] > .chart-card,
.section[data-section="drawdown"] > .chart-card,
.section[data-section="position"] > .chart-card,
.section[data-section="ranking"] > .chart-card,
.section[data-section="closed"] > .chart-card{width:100%;padding-left:0;padding-right:0;}
.chart-canvas-wrap{position:relative;}
/* ai coding: 将折线高度直接赋给绘图区，避免时间窗与图例挤压曲线高度 2026/12/23: 17:12 */
.line-plot{height:410px;}
.section[data-section="summary"] .line-plot{height:630px;}
/* ai coding: 时间线与全局盈亏颜色共享变量保留单行端点数字和底部信息 2026/11/06: 18:31 */
.timeline-card{background:var(--paper);overflow:visible;min-width:0;max-width:100%;}
.holding-timeline{--ht-profit:var(--profit);--ht-loss:var(--loss);--ht-neutral:var(--ht-neutral-color);}
/* ai coding: 按桌面和移动端设置同屏年数并保留时间线内部横向滚动 2026/11/23: 17:11 */
.holding-timeline{
  --ht-axis-inset:126px;
  --ht-years-per-view:var(--ht-desktop-years);
  --ht-time-width:calc(max(0px, 100% - var(--ht-axis-inset)) * var(--ht-year-count) / var(--ht-years-per-view));
}
.ht-scroll{width:100%;overflow-x:auto;overscroll-behavior-x:contain;-webkit-overflow-scrolling:touch;scrollbar-width:none;}
.ht-scroll::-webkit-scrollbar{display:none;}
.ht-canvas{width:calc(var(--ht-export-time-width, var(--ht-time-width)) + var(--ht-axis-inset));}
.ht-scroll .ht-name{position:sticky;left:0;margin-bottom:5px;z-index:2;background:var(--paper);transition:background-color var(--dur-short) var(--ease-out),color var(--dur-short) var(--ease-out);}
.ht-scroll .ht-row:hover .ht-name{background:var(--paper-hover);}
.ht-scroll .ht-row[aria-pressed="true"] .ht-name{background:var(--paper-active)!important;}
@media(max-width:480px){.holding-timeline{--ht-axis-inset:110px;--ht-years-per-view:var(--ht-mobile-years);}}
/* ai coding: 在时间线底部绘制可拖动的细滚动条并在章节导出时隐藏 2026/11/23: 17:08 */
.ht-scrollbar{display:block;width:100%;height:20px;-webkit-appearance:none;appearance:none;background:transparent;cursor:pointer;}
.ht-scrollbar[hidden],.section-export-mode .ht-scrollbar{display:none;}
.ht-scrollbar::-webkit-slider-runnable-track{height:4px;border-radius:999px;background:var(--rule);}
.ht-scrollbar::-moz-range-track{height:4px;border-radius:999px;background:var(--rule);}
.ht-scrollbar::-webkit-slider-thumb{-webkit-appearance:none;appearance:none;width:var(--ht-scroll-thumb);height:4px;border:0;border-radius:999px;background:var(--ink-3);}
.ht-scrollbar::-moz-range-thumb{width:var(--ht-scroll-thumb);height:4px;border:0;border-radius:999px;background:var(--ink-3);}
.ht-profit{--ht-tone:var(--ht-profit);}
.ht-loss{--ht-tone:var(--ht-loss);}
.ht-neutral{--ht-tone:var(--ht-neutral);}
.ht-axis{position:relative;height:28px;margin-left:106px;margin-right:20px;color:var(--ink-2);font-size:12px;}
.ht-axis span{position:absolute;transform:translateX(-50%);}
.ht-axis span:first-child{transform:none;}
.ht-axis span:last-child{transform:translateX(-100%);}
.ht-row{display:grid;grid-template-columns:74px minmax(0,1fr);gap:12px;align-items:center;width:100%;height:60px;border:0;background:none;padding:0;text-align:left;font:inherit;cursor:pointer;border-radius:6px;transition:background-color var(--dur-short) var(--ease-out),opacity var(--dur-short) var(--ease-out);}
.ht-row:hover{background:var(--paper-hover);}
.ht-row[aria-pressed="true"]{background:var(--paper-active);}
.ht-row[data-linked="true"]{background:var(--paper-hover);}
.ht-row[data-linked="true"] .ht-name{color:var(--ink);font-weight:600;text-decoration:underline;text-underline-offset:4px;text-decoration-color:var(--accent);}
.ht-row[data-linked="true"] .ht-line::before,.ht-row[data-linked="true"] .ht-line::after{transform:scale(1.25);}
.ht-row[data-linked="dim"]{opacity:.42;}
.ht-name{font-size:13px;font-weight:500;color:var(--ink);white-space:nowrap;}
.ht-track{position:relative;height:56px;margin:0 20px;}
.ht-line{position:absolute;left:var(--ht-start);width:var(--ht-span);height:2px;top:37px;background:var(--ht-tone);}
.ht-line::before,.ht-line::after{content:"";position:absolute;top:-3px;width:8px;height:8px;border-radius:50%;background:var(--ht-tone);transition:transform var(--dur-short) var(--ease-out);}
.ht-line::before{left:0;}
.ht-line::after{right:0;}
.ht-row[aria-pressed="true"] .ht-line::before,.ht-row[aria-pressed="true"] .ht-line::after{transform:scale(1.25);}
.ht-line.ht-open::after{background:var(--paper);outline:1px solid var(--ht-tone);}
.ht-annual{position:absolute;left:calc(var(--ht-start) + var(--ht-span));top:14px;transform:translateX(-50%);color:var(--ht-tone);font-size:13px;font-weight:500;white-space:nowrap;font-variant-numeric:tabular-nums;}
.ht-detail{margin-top:18px;padding-top:18px;border-top:1px solid var(--rule);min-height:120px;}
.ht-detail.is-entering{animation:fade-rise var(--dur-short) var(--ease-out);}
.ht-detail-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;font-size:12px;color:var(--ink-2);font-variant-numeric:tabular-nums;}
.ht-detail-head b{font-weight:500;font-size:18px;color:var(--ink);}
/* ai coding: 将交易图缩略图对齐详情标题，弹窗内完整展示原图 2026/12/17: 16:13 */
.ht-picture-preview{display:grid;place-items:center;width:clamp(56px,20vw,104px);height:36px;padding:0;border:none;background:var(--paper);overflow:hidden;cursor:zoom-in;border-radius:8px;transition:transform var(--dur-short) var(--ease-out);}
.ht-picture-preview:hover{transform:scale(1.04);}
.ht-picture-preview:active{transform:scale(.98);}
.ht-picture-preview img{display:block;width:100%;height:34px;border-radius:8px;}
.ht-picture-dialog{margin:auto;max-width:calc(100vw - 24px);max-height:calc(100dvh - 24px);padding:0;border:0;border-radius:6px;background:var(--paper);color:var(--ink);animation:panel-enter var(--dur-short) var(--ease-out);}
.ht-picture-dialog::backdrop{background:var(--backdrop-dark);}
.ht-picture-dialog form{display:flex;justify-content:flex-end;}
.ht-picture-dialog button{width:44px;height:44px;padding:0;border:0;background:transparent;color:inherit;font-size:26px;cursor:pointer;transition:opacity var(--dur-micro) var(--ease-out);}
.ht-picture-dialog button:hover{opacity:.7;}
.ht-picture-dialog img{display:block;max-width:100%;max-height:calc(100dvh - 68px);object-fit:contain;margin-inline:auto;}
/* ai coding: 将时间线详情的八个指标等宽排列为四列两行 2026/12/17: 16:04 */
.ht-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:16px;}
.ht-metric span{display:block;font-size:12px;color:var(--ink-2);}
.ht-metric strong{display:block;font-weight:500;font-size:20px;margin-top:5px;color:var(--ink);font-variant-numeric:tabular-nums;}
.ht-metric strong.ht-profit,.ht-metric strong.ht-loss{color:var(--ht-tone);}
/* ai coding: 手机端保留线段与刻度对齐并缩小指标间距和字号以容纳四列 2026/12/17: 16:04 */
@media(max-width:480px){.ht-row{grid-template-columns:62px minmax(0,1fr);gap:8px;padding: 0 10px;}.ht-axis{margin-left:90px;}.ht-track{margin-inline:10px;}.ht-name,.ht-annual{font-size:12px;}.ht-metrics{column-gap:8px;}.ht-metric strong{font-size:clamp(12px,3.8vw,18px);}.ht-detail-head{font-size:11px;}}
.timeline-empty{padding:32px;color:var(--ink-3);font-size:13px;}

/* ── Stats grid ── */
/* ai coding: 移除统计摘要外框和网格分隔线 2026/10/09: 15:56 */

/* ── Table ── */
/* ai coding: 恢复原表格容器的浅灰细外框 2026/10/09: 16:07 */
.table-box{border:1px solid var(--rule);padding:0;min-width:0;max-width:100%;}
.table-scroll{overflow-x:auto;width:100%;max-width:100%;min-width:0;}
/* ai coding: 恢复原表格布局并移除单元格竖向网格线 2026/10/09: 16:07 */
table{width:100%;border-collapse:collapse;font-size:13px;}
/* ai coding: 恢复表头下方原有的两像素深色横线 2026/10/09: 16:07 */
thead th{text-align:center;padding:12px 20px;font-size:11px;color:var(--ink-2);border-bottom:2px solid var(--rule-strong);font-weight:600;white-space:nowrap;}
thead th:first-child,tbody td:first-child{text-align:left;}
thead th:nth-child(2),tbody td.name{text-align:left;}
/* ai coding: 恢复数据行之间原有的浅灰细横线 2026/10/09: 16:07 */
tbody td{padding:11px 16px;border-bottom:1px solid var(--rule);text-align:center;font-variant-numeric:tabular-nums;white-space:nowrap;}
tbody tr{transition:background-color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out);}
tbody tr:hover{background:var(--paper-row-hover);}
#holdingsTable tbody tr[data-ticker]{cursor:pointer;}
#holdingsTable tbody tr[data-selected="true"]{background:var(--paper-active);}
#holdingsTable tbody tr[data-selected="true"] td.name{background:var(--paper-active);font-weight:600;}
#holdingsTable tbody tr[data-dim="true"]{opacity:.45;}
td.name{font-weight:500;text-align:left;}
tbody tr.summary-row{font-weight:600;background:var(--paper-row-hover);}
/* ai coding: 恢复现金合计行上方原有的深色横线 2026/10/09: 16:07 */
tbody tr.summary-row td{border-top:2px solid var(--rule-strong);}
/* ai coding: 持仓明细容器和表格铺满可用宽度移除外框仅保留表头合计细线 2026/11/06: 18:30 */
.section[data-section="holdings"] .table-box{border:0;width:100%;padding:0;}
.section[data-section="holdings"] .table-scroll{width:100%;}
#holdingsTable{width:100%;}
#holdingsTable thead th{border-bottom:1px solid var(--rule);}
#holdingsTable tbody td{border:0;}
#holdingsTable tbody tr.summary-row td{border-top:1px solid var(--rule);}
/* ai coding: 年化收益率表格沿用持仓明细的细线风格仅保留表头与汇总分隔 2026/11/06: 18:27 */
/* ai coding: 年化收益率表头统一十二像素覆盖移动端与导出表头字号 2026/11/06: 19:33 */
#annualReturnsTable thead th{border-bottom:1px solid var(--rule);font-size:12px;}
#annualReturnsTable tbody td{border:0;}
#annualReturnsTable tfoot td{border-top:1px solid var(--rule);}
/* ai coding: 年化表格所有单元格禁止换行手机使用自动列宽并在表格内部横向滚动 2026/11/06: 20:01 */
.section[data-section="annual_returns"] > .chart-card{width:100%;padding-left:0;padding-right:0;}
#annualReturnsTable{width:100%;}
#annualReturnsTable th,#annualReturnsTable td{white-space:nowrap!important;overflow-wrap:normal;word-break:normal;}
@media(max-width:480px){#annualReturnsTable{table-layout:auto;font-size:12px;}#annualReturnsTable th,#annualReturnsTable td{padding-left:4px;padding-right:4px;}#annualReturnsTable tfoot td{padding-left:4px!important;padding-right:4px!important;}}

/* ai coding: 盈亏日历应用留白细线布局保留日月与金额收益率独立切换并增加滑块指示与切月反馈 2026/12/23: 16:36 */
.cal-controls{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:20px;flex-wrap:wrap;}
.cal-toggles{position:relative;display:inline-flex;gap:2px;padding:2px;border-radius:6px;background:var(--surface-control);}
.cal-toggle-pill{position:absolute;top:2px;bottom:2px;left:2px;width:44px;border-radius:4px;background:var(--surface-elevated);box-shadow:var(--shadow-pill);pointer-events:none;transform-origin:left center;transition:transform var(--dur-short) var(--ease-out);}
.cal-btn,.cal-metric-btn{position:relative;z-index:1;border:0;border-radius:4px;background:transparent;padding:7px 12px;font-size:12px;font-family:inherit;color:var(--ink-3);cursor:pointer;transition:color var(--dur-short) var(--ease-out),background-color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.cal-btn:hover,.cal-metric-btn:hover{color:var(--ink);}
.cal-btn:active,.cal-metric-btn:active{transform:translateY(1px);}
.cal-btn.active,.cal-metric-btn.active{background:var(--cal-pill);color:var(--ink);font-weight:500;}
.cal-toggles.has-pill .cal-btn.active,.cal-toggles.has-pill .cal-metric-btn.active{background:transparent;}
.cal-nav{display:flex;align-items:center;justify-content:space-between;margin-bottom:22px;}
.cal-nav-btn{background:transparent;border:0;border-radius:6px;width:40px;height:40px;padding:0;font-size:20px;color:var(--ink-3);cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.cal-nav-btn:hover{background:var(--paper-hover);color:var(--ink);}
.cal-nav-btn:active{transform:scale(.94);}
.cal-title{font-size:18px;font-weight:500;font-variant-numeric:tabular-nums;}
/* ai coding: 日历日视图改为周一至周五五列月视图保持原布局 2026/11/06: 19:49 */
.cal-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:0;will-change:transform,opacity;}
.cal-grid.month{grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;}
.cal-cell{height:62px;min-width:0;padding:9px 2px;display:flex;flex-direction:column;align-items:center;justify-content:space-between;background:transparent;border:0;border-top:1px solid var(--cal-rule);color:var(--ink);font-family:inherit;box-sizing:border-box;border-radius:4px;transition:background-color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.cal-cell[data-date]{cursor:pointer;}
.cal-cell[data-date]:not(:disabled):hover{background:var(--paper-hover);}
.cal-cell[data-date]:not(:disabled):active{transform:scale(.97);}
.cal-cell:disabled{color:var(--ink-disabled);cursor:default;}
.cal-cell .day-num{font-size:12px;font-weight:400;}
.cal-cell .day-value{font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap;}
.cal-cell[aria-pressed="true"]{background:var(--paper-active);outline:1px solid var(--ink);outline-offset:-1px;border-radius:4px;}
.cal-cell:focus-visible{outline:2px solid var(--focus-ring);outline-offset:-2px;}
.cal-cell.weekday{border:0;height:auto;padding:0 0 12px;font-size:11px;color:var(--ink-3);display:block;text-align:center;}
.cal-grid.month .cal-cell{height:88px;padding:16px 8px;}
.cal-grid.month .day-num,.cal-grid.month .day-value{font-size:14px;}
/* ai coding: 日期详情同时展示完整整数盈亏金额和两位小数收益率 2026/11/06: 17:30 */
.cal-detail{display:flex;align-items:baseline;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-top:16px;border-top:1px solid var(--cal-rule);font-size:12px;}
.cal-detail.is-entering{animation:fade-rise var(--dur-short) var(--ease-out);}
.cal-detail-date{color:var(--ink-3);font-variant-numeric:tabular-nums;}
.cal-detail-values{display:flex;gap:18px;font-variant-numeric:tabular-nums;white-space:nowrap;}
@media(max-width:600px){
  .cal-controls{gap:8px;}
  .cal-btn,.cal-metric-btn{padding:10px 9px;min-height:44px;}
  .cal-nav-btn{width:44px;height:44px;}
  .cal-cell{height:60px;}
  .cal-cell .day-value{font-size:11px;}
  .cal-grid.month .cal-cell{height:84px;}
  .cal-grid.month .day-value{font-size:13px;}
  .cal-detail-values{gap:12px;}
}

@media (max-width:880px){
  .line-plot{height:330px;}
.section[data-section="summary"] .line-plot{height:510px;}
}
@media (max-width:600px){
  :root{--pad:10px;}
  /* ai coding: 在移动端断点内应用单独配置的网页最大宽度 2026/12/01: 09:07 */
  body{padding:3px;max-width:__MOBILE_PAGE_WIDTH__px;}
  /* ai coding: 移动端页眉保持无边框布局 2026/10/09: 15:56 */
  .masthead{padding-bottom:12px;margin-bottom:24px;}
  /* ai coding: 移动端模块间距统一并收紧标题与图表留白 2026/11/06: 15:44 */
  .section{margin-bottom:24px;}
  .section-head{gap:8px;padding-bottom:8px;margin-bottom:4px;flex-wrap:wrap;}
  .section-head h2{font-size:16px;}
  /* ai coding: 保留移动概览实际生效的字体与内距 2026/12/21: 09:33 */
  .cell{padding:9px 4px;}
  .cell .val{font-size:26px;margin-top:6px;white-space:nowrap;}
  .chart-card{padding:14px;}
  /* ai coding: 移动端保留原绘图区高度，不受时间窗与图例栏压缩 2026/12/23: 17:12 */
  .line-plot{height:225px;}
.section[data-section="summary"] .line-plot{height:360px;}
  /* ai coding: 移动端统计摘要保留三列并移除全部分隔线 2026/10/09: 15:56 */
  table{font-size:11px;}
  thead th{padding:8px;font-size:9px;text-align:center;}
  tbody td{padding:8px;text-align:center;}
  /* ai coding: 移动折线图取消负边距由组件配置统一控制左右间距 2026/11/06: 19:02 */
  .section[data-section="summary"] .chart-card,
  .section[data-section="drawdown"] .chart-card,
  .section[data-section="position"] .chart-card{margin-left:0;margin-right:0;width:100%;padding:8px 0 0;}
  /* ai coding: 持仓明细表公司名称列在移动端横向滚动时吸附固定，覆盖左侧市场列 2026/11/06: 15:17 */
  .table-scroll thead th:nth-child(2){position:sticky;left:0;z-index:2;background:var(--paper);}
  .table-scroll tbody td.name{position:sticky;left:0;z-index:1;background:var(--paper);}
  .table-scroll tbody tr:hover td.name,.table-scroll tbody tr.summary-row td.name{background:var(--paper-row-hover);}
  .table-scroll tbody tr[data-selected="true"] td.name{background:var(--paper-active);}
}
/* ai coding: 三个折线图统一标题读数和绘图区间距各保留十二像素 2026/11/06: 16:40 */
.section:is([data-section="summary"],[data-section="drawdown"],[data-section="position"]) .section-head{padding-bottom:0;margin-bottom:0;}
.section:is([data-section="summary"],[data-section="drawdown"],[data-section="position"]) > .chart-card{padding-top:12px;}

/* ai coding: 保留移动端日期控件和概览统计的响应式尺寸 2026/12/21: 09:32 */
@media(max-width:600px){
  .date-filter{gap:6px;margin-top:16px;}
  .date-filter label{gap:3px;font-size:10px;}
  .save-btn{font-size:10px;}
  .stat .v{font-size:20px;}
  .strip,.stat-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:22px 24px;}
  .section[data-section="overview"],.section[data-section="stats"]{margin-bottom:32px;}
  .section[data-section="overview"] .section-head,.section[data-section="stats"] .section-head{margin-bottom:18px;}
}

/* ai coding: 日期控件缩窄并用固定格式文本覆盖系统本地化日期显示 2026/11/06: 16:42 */
.date-input-shell{position:relative;display:inline-flex;align-items:center;justify-content:center;width:108px;height:36px;background:var(--surface-control);border-radius:6px;flex:none;font-size:12px;font-variant-numeric:tabular-nums;transition:background-color var(--dur-micro) var(--ease-out);}
.date-input-shell:hover{background:var(--paper-active);}
.date-filter .date-input-shell input{position:absolute;inset:0;width:100%;height:100%;opacity:0;padding:0;cursor:pointer;}
.date-input-shell:focus-within{outline:2px solid var(--focus-ring);outline-offset:2px;}
@media(max-width:600px){.date-input-shell{width:86px;font-size:10px;}}

/* ai coding: 市场分组比例条和标的列表响应手机尺寸并支持选中关联色段 2026/11/06: 17:09 */

#portfolioAllocation{--alloc-ink:light-dark(#202a2d,#e8eff1);--alloc-muted:light-dark(#7e898d,#a1afb6);background:var(--paper);color:var(--alloc-ink);padding:12px 0;font-family:var(--font-sans);box-sizing:border-box;}
#portfolioAllocation .market-labels,#portfolioAllocation .bar{display:flex;gap:5px;}#portfolioAllocation .market-label{min-width:0;font-size:12px;line-height:1.5;margin-bottom:10px;}#portfolioAllocation .market-label span{display:block;color:var(--alloc-muted);font-variant-numeric:tabular-nums;}
#portfolioAllocation .bar{height:32px;margin-bottom:28px;}#portfolioAllocation .market-segments{display:flex;min-width:0;border-radius:3px;overflow:hidden;}#portfolioAllocation .segment{min-width:0;box-sizing:border-box;border-right:1px solid var(--paper);cursor:pointer;transition:opacity var(--dur-short) var(--ease-out),transform var(--dur-short) var(--ease-out);}#portfolioAllocation .segment:last-child{border-right:0;}#portfolioAllocation .segment.active{box-shadow:inset 0 0 0 2px var(--alloc-ink);}#portfolioAllocation .segment.dim{opacity:.32;}#portfolioAllocation .segment:hover{opacity:.92;}
#portfolioAllocation .legend{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 36px;}#portfolioAllocation .market-list{display:grid;align-content:start;gap:2px;}#portfolioAllocation .entry{display:grid;grid-template-columns:8px minmax(0,1fr) 54px;align-items:center;gap:10px;min-height:44px;padding:4px 8px;margin-inline:-8px;width:calc(100% + 16px);border-radius:6px;background:transparent;border:0;text-align:left;font:12px var(--font-sans);color:var(--alloc-ink);box-sizing:border-box;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out),transform var(--dur-micro) var(--ease-out);}#portfolioAllocation .entry:hover{background:var(--paper-hover);}#portfolioAllocation .entry:active{transform:translateY(1px);}#portfolioAllocation .entry.dim{opacity:.42;}#portfolioAllocation .swatch{width:8px;height:8px;border-radius:2px;transition:transform var(--dur-short) var(--ease-out);}#portfolioAllocation .entry[aria-pressed=true] .swatch{transform:scale(1.25);}#portfolioAllocation .name{line-height:1.5;overflow-wrap:anywhere;}#portfolioAllocation .pct{text-align:right;font-variant-numeric:tabular-nums;}#portfolioAllocation .entry[aria-pressed=true]{background:var(--paper-active);}#portfolioAllocation .entry[aria-pressed=true] .name{text-decoration:underline;text-underline-offset:5px;}#portfolioAllocation .market-list-head{font-size:11px;color:var(--alloc-muted);margin-bottom:6px;}
@media(max-width:460px){#portfolioAllocation{padding:8px 0;}#portfolioAllocation .bar{height:28px;}#portfolioAllocation .legend{grid-template-columns:minmax(0,1fr);gap:20px;}}

/* ai coding: 增加白底柔影和暖灰卡片主题且横向不加内边距避免重复组件边距 2026/11/06: 19:16 */
#page[data-theme="soft_shadow"],#page[data-theme="warm_gray"]{--module-fill:#fff;--module-border:#eeeeec;--module-shadow:0 3px 14px rgba(30,35,30,.055);}
#page[data-theme="warm_gray"]{--module-fill:#fcfbf8;--module-border:#e6e1d8;--module-shadow:none;}
#page:is([data-theme="soft_shadow"],[data-theme="warm_gray"]) > .section{background:var(--module-fill);border:1px solid var(--module-border);border-radius:12px;box-shadow:var(--module-shadow);padding:20px 0;margin-bottom:20px;min-width:0;}
#page:is([data-theme="soft_shadow"],[data-theme="warm_gray"]) > .section > .section-head{margin-left:18px;margin-right:18px;}
#page:is([data-theme="soft_shadow"],[data-theme="warm_gray"]) .chart-card{background:transparent;}
@media(max-width:480px){
  #page:is([data-theme="soft_shadow"],[data-theme="warm_gray"]) > .section{padding-top:18px;padding-bottom:18px;}
  #page:is([data-theme="soft_shadow"],[data-theme="warm_gray"]) > .section > .section-head{margin-left:12px;margin-right:12px;}
}
/* ai coding: 为双层原生折线、时间窗切换条与横向排行联动设置布局与反馈 2026/12/23: 16:36 */
#page>.section{margin-inline:var(--section-out,0px);width:calc(100% - 2 * var(--section-out,0px))}
#page>.section>:not(.section-head){margin-inline:var(--section-in,0px);width:calc(100% - 2 * var(--section-in,0px))}
body[data-money-visible="true"] .money-mask,[hidden]{display:none!important;}
.line-host{display:grid;grid-template:"reading legend" minmax(28px,auto) "plot plot" auto / minmax(0,1fr) auto;row-gap:6px;}
.line-reading{grid-area:reading;align-self:center;display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;font-size:12px;color:var(--ink);font-variant-numeric:tabular-nums;min-width:0;min-height:22px;transition:color var(--dur-micro) var(--ease-out);}
.line-reading-date{color:var(--ink-2);font-size:11px;}
.line-reading-item{display:inline-flex;align-items:baseline;gap:5px;white-space:nowrap;}
.line-reading-swatch{width:6px;height:6px;border-radius:50%;display:inline-block;transform:translateY(-1px);flex:none;}
.line-reading-name{color:var(--ink-2);font-size:11px;}
.line-reading-val{font-weight:600;color:var(--ink);}
.line-reading-delta{font-size:11px;font-weight:500;}
.line-reading-delta.up{color:var(--profit);}
.line-reading-delta.down{color:var(--loss);}
.line-reading-badge{font-size:10px;color:var(--ink-2);background:var(--surface-control);padding:1px 6px;border-radius:4px;}
.line-reading-hint{font-size:10px;color:var(--ink-3);}
.line-legend{grid-area:legend;display:flex;align-items:center;justify-content:flex-end;gap:4px;}
.line-legend button{display:inline-flex;align-items:center;gap:5px;border:0;border-radius:6px;background:transparent;color:var(--ink-2);font:inherit;font-size:11px;padding:5px 8px;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.line-legend button:hover{background:var(--paper-hover);color:var(--ink);}
.line-legend button:active{transform:translateY(1px);}
.line-legend button::before{content:"";width:12px;height:2px;border-radius:1px;background:var(--line);transition:opacity var(--dur-short) var(--ease-out);}
.line-legend button[aria-pressed="false"]{opacity:.42;}
.line-plot{grid-area:plot;position:relative;min-width:0;min-height:0;touch-action:pan-y;cursor:crosshair;border-radius:4px;}
.line-plot:focus-visible{outline-offset:4px;}
.line-plot canvas,.line-plot svg{display:block;width:100%;height:100%;}
.line-plot .line-layer-overlay{position:absolute;inset:0;pointer-events:none;}
.line-plot svg{height:calc(100% - 24px);}
.line-dates{position:absolute;bottom:15px;inset-inline:0;display:flex;justify-content:space-between;font-size:10px;color:var(--ink-2);font-variant-numeric:tabular-nums;}
.line-ranges{display:flex;align-items:center;justify-content:flex-end;gap:10px;margin:4px var(--ranges-out,0px) 12px;width:calc(100% - 2 * var(--ranges-out,0px));padding-inline:2px;}
.line-range-group{position:relative;display:inline-flex;align-items:center;gap:2px;padding:2px;border-radius:6px;background:var(--surface-control);}
.line-range-pill{position:absolute;top:2px;bottom:2px;left:2px;width:44px;border-radius:4px;background:var(--surface-elevated);box-shadow:var(--shadow-pill);pointer-events:none;transform-origin:left center;transition:transform var(--dur-short) var(--ease-out);}
.line-range-btn{position:relative;z-index:1;border:0;border-radius:4px;background:transparent;color:var(--ink-3);font:inherit;font-size:11px;padding:4px 9px;min-height:26px;cursor:pointer;white-space:nowrap;transition:color var(--dur-short) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.line-range-btn:hover{color:var(--ink);}
.line-range-btn:active{transform:translateY(1px);}
.line-range-btn[aria-pressed="true"]{color:var(--ink);font-weight:600;}
.line-range-meta{font-size:10px;color:var(--ink-3);font-variant-numeric:tabular-nums;white-space:nowrap;}
.line-reset-btn{border:0;border-radius:4px;background:transparent;color:var(--ink-2);font:inherit;font-size:11px;padding:4px 8px;cursor:pointer;transition:background-color var(--dur-micro) var(--ease-out),color var(--dur-micro) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.line-reset-btn:hover{background:var(--paper-hover);color:var(--ink);}
.line-reset-btn:active{transform:translateY(1px);}
.rank-row,.closed-row{display:grid;align-items:center;grid-template-columns:minmax(96px,172px) minmax(0,1fr) minmax(62px,96px);min-height:44px;font-size:12px;gap:8px;padding-inline:8px;margin-inline:-8px;width:calc(100% + 16px);border-radius:6px;transition:background-color var(--dur-micro) var(--ease-out),opacity var(--dur-short) var(--ease-out),transform var(--dur-micro) var(--ease-out);}
.rank-row[data-ticker]{cursor:pointer;}
.rank-row[data-ticker]:hover,.closed-row:hover{background:var(--paper-hover);}
.rank-row[data-ticker]:active{transform:translateY(1px);}
.rank-row[data-selected="true"]{background:var(--paper-active);}
.rank-row[data-selected="true"]>span:first-child{color:var(--ink);font-weight:600;}
.rank-row[data-dim="true"]{opacity:.36;}
.rank-row>span:last-child,.closed-row>span:not(:first-child){text-align:right;font-variant-numeric:tabular-nums;}
.rank-row>span:first-child,.closed-row>span:first-child{color:var(--ink-2);overflow-wrap:anywhere;}
.rank-plot{height:100%;position:relative;background:linear-gradient(var(--rule),var(--rule)) center/1px 100% no-repeat;}
.rank-line,.closed-bar{position:absolute;inset:50% auto auto 0;color:var(--ink-3);}
.rank-line::before,.rank-line::after,.closed-bar::before{position:absolute;content:"";background:currentColor;transform:translateY(-50%);transition:transform var(--dur-short) var(--ease-out);}
.rank-line,.closed-bar{right:0;}
.rank-line.up,.closed-row.up .closed-bar{color:var(--profit);}
.rank-line.down,.closed-row.down .closed-bar{color:var(--loss);}
.rank-line::before,.closed-bar::before{left:var(--left);width:var(--span);height:1.5px;}
.rank-line::after{left:var(--end);width:7px;height:7px;border-radius:50%;transform:translate(-50%,-50%);}
.rank-row[data-selected="true"] .rank-line::after{transform:translate(-50%,-50%) scale(1.38);}
.closed-bar::before{height:12px;}
.rank-axis{color:var(--ink-2);font-size:10px;padding-top:8px;cursor:default;}
.rank-axis>div{display:grid;grid-template-columns:1fr auto 1fr;}
.rank-axis>div span:nth-child(3){text-align:right;}
.rank-axis>div span:last-child{grid-column:1/-1;text-align:center;margin-top:5px;}
#annualReturnsTable tfoot td{padding:8px;text-align:center;font-weight:700;}
#annualReturnsTable tfoot td:first-child{padding:11px 16px;text-align:left;}
#annualReturnsTable :is(tbody,tfoot) td:last-child,#annualReturnsTable tbody .up,#annualReturnsTable tbody .down{font-weight:600;}
#annualReturnsTable th:first-child,#annualReturnsTable tbody td:first-child{text-align:left;}
@media(max-width:600px){
  .line-host{grid-template:"reading" minmax(28px,auto) "plot" auto "legend" auto / minmax(0,1fr);}
  .line-reading{font-size:11px;gap:2px 8px;}
  .line-legend{justify-content:center;flex-wrap:wrap;}
  .line-legend button{padding:6px 10px;min-height:36px;}
  .line-range-btn{padding:6px 10px;min-height:32px;}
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
  </div>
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
  <div class="cal-nav">
    <button type="button" class="cal-nav-btn" id="calPrev" aria-label="上一期">‹</button>
    <span class="cal-title" id="calTitle">__CALENDAR_TITLE__</span>
    <button type="button" class="cal-nav-btn" id="calNext" aria-label="下一期">›</button>
  </div>
  <div class="cal-grid day" id="calGrid">__CALENDAR_GRID__</div>
  <div class="cal-detail" id="calDetail" aria-live="polite">__CALENDAR_DETAIL__</div>
</div>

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
const PROFIT = '#9f2d36';
const LOSS = '#236449';
const INK = '#111111';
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
  const holdingsBody = document.getElementById('holdingsBody');
  if (holdingsBody) {
    holdingsBody.querySelectorAll('tr[data-ticker]').forEach(row => {
      const match = !!active && row.dataset.ticker === active;
      row.dataset.selected = match ? 'true' : 'false';
      row.dataset.dim = active && !match ? 'true' : 'false';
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
document.getElementById('holdingsBody')?.addEventListener('click', event => {
  const row = event.target.closest('tr[data-ticker]');
  if (row) toggleTicker(row.dataset.ticker);
});
document.getElementById('holdingsBody')?.addEventListener('pointerover', event => {
  const row = event.target.closest('tr[data-ticker]');
  if (row) setHoverTicker(row.dataset.ticker);
});
document.getElementById('holdingsBody')?.addEventListener('pointerleave', () => setHoverTicker(null));
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && (selectedTicker || hoveredTicker)) { selectedTicker = null; hoveredTicker = null; applyTickerLinkage(); }
});
// @endsection

const lineCharts = new Map();
// @section line_charts
// ai coding: 双层原生画布折线引擎：真实时间轴、断档虚线、0轴锚点、渐隐填充、磁吸光标、区间对比、快捷时间窗与多图联动 2026/12/23: 16:36
const prefersReducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const dayNums = data.d.map(s => Date.parse(s + 'T00:00:00Z') / 86400000);
let syncedHover = null;
let activeRangePreset = 'all';
const syncChartCursor = (sourceHost, index) => {
  syncedHover = index == null ? null : { sourceHost, index };
  lineCharts.forEach((entry, host) => {
    if (host !== sourceHost) entry.syncCursor?.(index);
  });
};
const syncChartWindow = (preset, sourceHost) => {
  activeRangePreset = preset;
  lineCharts.forEach(entry => {
    entry.applyPreset?.(preset, sourceHost);
  });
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
function positionPill(group, pill, activeBtn) {
  if (!group || !pill || !activeBtn) return;
  const gRect = group.getBoundingClientRect();
  const bRect = activeBtn.getBoundingClientRect();
  if (!bRect.width) return;
  const dx = bRect.left - gRect.left - 2;
  const sx = bRect.width / 44;
  pill.style.transform = `translateX(${dx.toFixed(2)}px) scaleX(${sx.toFixed(4)})`;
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
  let bgRgb = [252, 251, 248], paperColor = '#fcfbf8', inkColor = '#111111', ink2Color = '#5b5b5b', ink3Color = '#9a9a9a', inkMetaColor = '#737373', gridLineColor = '#eae8e4', gridZeroColor = '#c9c3b8', ruleColor = '#e4e4e4', profitColor = '#9f2d36', lossColor = '#236449', fontSans = 'system-ui, sans-serif';
  let rangeGroup = null, rangePill = null, rangeMeta = null, resetBtn = null, presetButtons = [];

  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const dateLabel = date => date.slice(5).replace('-', '/');
  const padTop = 20, padBottom = 34;
  const plotLeft = () => 2;
  const plotRight = () => Math.max(4, width - 2);
  const plotWidth = () => Math.max(1, plotRight() - plotLeft());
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
    return plotLeft() + (dayAt(i) - ld) / span * plotWidth();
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
    let min = Infinity, result = high;
    for (let i = low; i <= high; i++) {
      if (Number.isFinite(lines[0].values[i]) && lines[0].values[i] < min) { min = lines[0].values[i]; result = i; }
    }
    return result;
  };
  function readThemeTokens() {
    const cs = getComputedStyle(document.documentElement);
    paperColor = cs.getPropertyValue('--paper').trim() || paperColor;
    inkColor = cs.getPropertyValue('--ink').trim() || inkColor;
    ink2Color = cs.getPropertyValue('--ink-2').trim() || ink2Color;
    ink3Color = cs.getPropertyValue('--ink-3').trim() || ink3Color;
    inkMetaColor = cs.getPropertyValue('--ink-meta').trim() || inkMetaColor;
    gridLineColor = cs.getPropertyValue('--grid-line').trim() || gridLineColor;
    gridZeroColor = cs.getPropertyValue('--grid-zero').trim() || gridZeroColor;
    ruleColor = cs.getPropertyValue('--rule').trim() || ruleColor;
    profitColor = cs.getPropertyValue('--profit').trim() || profitColor;
    lossColor = cs.getPropertyValue('--loss').trim() || lossColor;
    fontSans = cs.getPropertyValue('--font-sans').trim() || fontSans;
    const section = host.closest('.section') || document.body;
    const rawBg = getComputedStyle(section).backgroundColor;
    const parsed = parseRgbTriplet(rawBg);
    bgRgb = rawBg && rawBg !== 'transparent' && !rawBg.endsWith(', 0)') ? parsed : hexToRgb(paperColor);
  }
  function computePresets() {
    if (start == null || end == null || end <= start) return [];
    const endDay = dayNums[end];
    const endYear = data.d[end].slice(0, 4);
    const findFrom = minDay => {
      for (let i = start; i <= end; i++) if (dayNums[i] >= minDay) return i;
      return start;
    };
    const defs = [
      { id: '1m', label: '1月', first: findFrom(endDay - 31) },
      { id: '3m', label: '3月', first: findFrom(endDay - 92) },
      { id: '6m', label: '6月', first: findFrom(endDay - 183) },
    ];
    if (data.d[start].slice(0, 4) !== endYear) {
      const ytd = data.d.findIndex((d, i) => i >= start && i <= end && d.startsWith(endYear));
      if (ytd > start) defs.push({ id: 'ytd', label: '今年', first: ytd });
    }
    defs.push({ id: 'all', label: '全部', first: start });
    return defs;
  }
  function syncRangeUi() {
    if (!rangesBar) return;
    const isZoomed = low > start || high < end;
    if (resetBtn) resetBtn.hidden = !isZoomed && !brush;
    if (rangeMeta) rangeMeta.textContent = `${dateLabel(data.d[low])} – ${dateLabel(data.d[high])} · ${high - low + 1}点`;
    let activeBtn = null;
    presetButtons.forEach(btn => {
      const pressed = btn.dataset.preset === activeRangePreset;
      btn.setAttribute('aria-pressed', String(pressed));
      if (pressed) activeBtn = btn;
    });
    positionPill(rangeGroup, rangePill, activeBtn);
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
    presetButtons = defs.map(def => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'line-range-btn';
      btn.dataset.preset = def.id;
      btn.textContent = def.label;
      btn.setAttribute('aria-pressed', String(def.id === activeRangePreset));
      btn.onclick = () => {
        brush = null;
        syncChartWindow(def.id, host);
      };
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
    resetBtn.onclick = () => {
      brush = null;
      syncChartWindow('all', host);
    };
    rangeMeta = document.createElement('span');
    rangeMeta.className = 'line-range-meta';
    right.append(rangeMeta, resetBtn);
    rangesBar.replaceChildren(right, rangeGroup);
    requestAnimationFrame(syncRangeUi);
  }
  function computeTargetScales() {
    const active = lines.flatMap((line, i) => {
      if (!shown[i] && seriesAlpha[i] < 0.02) return [];
      let min = Infinity, max = -Infinity;
      for (let p = low; p <= high; p++) {
        const v = line.values[p];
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
  function changeRange(first, last) {
    start = low = animLow = first;
    end = high = animHigh = last;
    zoomWidth = Math.max(1, end - start);
    activeRangePreset = 'all';
    index = defaultIndex();
    cursorActive = false;
    externalIndex = null;
    brush = null;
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
  function applyPreset(preset) {
    if (start == null) return;
    const defs = computePresets();
    const match = defs.find(d => d.id === preset) || defs[defs.length - 1];
    if (!match) return;
    low = match.first;
    high = end;
    zoomWidth = Math.max(1, high - low);
    index = defaultIndex();
    brush = null;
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
    syncRangeUi();
    renderNow();
  }
  function visibleRecords() {
    const lo = Math.max(start, Math.floor(animLow));
    const hi = Math.min(end, Math.ceil(animHigh));
    return lines.flatMap((line, i) => {
      const alpha = seriesAlpha[i];
      if (!shown[i] && alpha < 0.02) return [];
      let min = null, max = null;
      for (let p = lo; p <= hi; p++) {
        const v = line.values[p];
        if (!Number.isFinite(v)) continue;
        if (min == null || v < line.values[min]) min = p;
        if (max == null || v > line.values[max]) max = p;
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

    // X date labels along calendar time
    const labelCount = Math.min(high - low, Math.max(1, Math.floor(width / (mobile ? 82 : 120))));
    const ld = dayAt(animLow), rd = dayAt(animHigh);
    ctx.fillStyle = inkMetaColor;
    for (let i = 0; i <= labelCount; i++) {
      const targetDay = ld + (rd - ld) * (i / labelCount);
      let best = low, bestDist = Infinity;
      for (let p = low; p <= high; p++) {
        const d = Math.abs(dayNums[p] - targetDay);
        if (d < bestDist) { bestDist = d; best = p; }
      }
      const x = px(best);
      ctx.textAlign = x < 24 ? 'left' : x > width - 24 ? 'right' : 'center';
      ctx.fillText(dateLabel(data.d[best]), x, bottom + 17);
    }

    // Series area + strokes
    const singleVisible = primaryRecords.length === 1;
    const drawLo = Math.max(start, Math.floor(animLow) - 1);
    const drawHi = Math.min(end, Math.ceil(animHigh) + 1);
    ctx.save();
    ctx.beginPath();
    ctx.rect(pLeft, padTop - 4, plotWidth(), bottom - padTop + 8);
    ctx.clip();

    for (const rec of primaryRecords) {
      const { line, alpha } = rec;
      const axis = line.axis || 0;
      const [lr, lg, lb] = hexToRgb(line.color);

      // Single-series fade-fill (sanctioned gentle gradient)
      if (singleVisible || options.area) {
        let firstX = null, lastX = null;
        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.beginPath();
        for (let p = drawLo; p <= drawHi; p++) {
          const v = line.values[p];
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
        const v = line.values[p];
        if (!Number.isFinite(v)) { prevP = null; continue; }
        if (prevP != null) {
          const isGap = dayNums[p] - dayNums[prevP] > 10;
          ctx.globalAlpha = isGap ? alpha * 0.48 : alpha;
          ctx.setLineDash(isGap ? [3, 3] : []);
          ctx.beginPath();
          ctx.moveTo(px(prevP), py(line.values[prevP], axis));
          ctx.lineTo(px(p), py(v, axis));
          ctx.stroke();
        }
        prevP = p;
      }
      ctx.setLineDash([]);
      ctx.restore();
    }
    ctx.restore();

    // Min/max annotated points (ink text + colored swatch dot, never dyed text)
    const placedBoxes = [];
    for (const rec of primaryRecords) {
      if (rec.alpha < 0.35) continue;
      const { line, min, max, alpha } = rec;
      const axis = line.axis || 0;
      const pts = min === max ? [{ p: max, isMax: true }] : [{ p: max, isMax: true }, { p: min, isMax: false }];
      for (const { p, isMax } of pts) {
        const x = px(p);
        if (x < pLeft - 2 || x > pRight + 2) continue;
        const y = py(line.values[p], axis);
        ctx.save();
        ctx.globalAlpha = alpha;
        // Dot with paper ring
        ctx.fillStyle = paperColor;
        ctx.beginPath(); ctx.arc(x, y, 4.4, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = line.color;
        ctx.beginPath(); ctx.arc(x, y, 2.8, 0, Math.PI * 2); ctx.fill();

        // Swatch + ink label capsule with simple collision avoidance
        const text = fmtValue(line.values[p], line);
        ctx.font = `10px ${fontSans}`;
        const tw = ctx.measureText(text).width;
        const boxW = tw + 14;
        const boxH = 15;
        const bx = clamp(x - boxW / 2, pLeft + 1, Math.max(pLeft + 1, pRight - boxW - 1));
        let by = isMax ? y - boxH - 6 : y + 6;
        by = clamp(by, padTop - 2, bottom - boxH - 2);
        for (let attempt = 0; attempt < 4; attempt++) {
          const hit = placedBoxes.some(b => bx < b.x + b.w + 2 && bx + boxW + 2 > b.x && by < b.y + b.h + 1 && by + boxH + 1 > b.y);
          if (!hit) break;
          by = clamp(by + (isMax ? -(boxH + 2) : (boxH + 2)), padTop - 2, bottom - boxH - 2);
        }
        placedBoxes.push({ x: bx, y: by, w: boxW, h: boxH });
        ctx.fillStyle = `rgba(${bgRgb[0]},${bgRgb[1]},${bgRgb[2]},0.9)`;
        roundRect(ctx, bx, by, boxW, boxH, 3);
        ctx.fill();
        ctx.fillStyle = line.color;
        ctx.beginPath(); ctx.arc(bx + 5, by + boxH / 2, 2.2, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = inkColor;
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.fillText(text, bx + 10, by + boxH / 2 + 0.5);
        ctx.textBaseline = 'alphabetic';
        ctx.restore();
      }
    }
  }
  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + w - r, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + r);
    ctx.lineTo(x + w, y + h - r);
    ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
    ctx.lineTo(x + r, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - r);
    ctx.lineTo(x, y + r);
    ctx.quadraticCurveTo(x, y, x + r, y);
    ctx.closePath();
  }
  function drawPill(ctx, text, cx, y, bg, fg, align = 'center') {
    ctx.font = `10px ${fontSans}`;
    const tw = ctx.measureText(text).width;
    const pw = tw + 10, ph = 16;
    const pxLeft = align === 'left' ? cx : align === 'right' ? cx - pw : cx - pw / 2;
    const bx = clamp(pxLeft, plotLeft(), Math.max(plotLeft(), plotRight() - pw));
    const by = clamp(y, 1, height - ph - 1);
    ctx.fillStyle = bg;
    roundRect(ctx, bx, by, pw, ph, 4);
    ctx.fill();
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
        const axis = line.axis || 0;
        const [lr, lg, lb] = hexToRgb(line.color);
        for (const p of [lo, hi]) {
          const v = line.values[p];
          if (!Number.isFinite(v)) continue;
          const dx = px(p), dy = py(v, axis);
          ctx.fillStyle = `rgba(${lr},${lg},${lb},${0.16 * alpha})`;
          ctx.beginPath(); ctx.arc(dx, dy, 9, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = paperColor;
          ctx.beginPath(); ctx.arc(dx, dy, 4.8, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = line.color;
          ctx.beginPath(); ctx.arc(dx, dy, 3.2, 0, Math.PI * 2); ctx.fill();
        }
      }
      // Opaque backdrop over X-axis tick band so brush date pills never collide with underlying ticks
      ctx.fillStyle = `rgb(${bgRgb[0]},${bgRgb[1]},${bgRgb[2]})`;
      ctx.fillRect(0, bottom + 1, width, Math.max(0, height - bottom - 1));
      // Endpoint date pills
      const b1 = drawPill(ctx, dateLabel(data.d[lo]), x1, bottom + 3, inkColor, paperColor, 'center');
      if (hi !== lo) {
        const targetCx = Math.max(x2, b1.x + b1.w + 26);
        drawPill(ctx, dateLabel(data.d[hi]), targetCx, bottom + 3, inkColor, paperColor, 'center');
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
      const v = line.values[activeIdx];
      if (Number.isFinite(v)) {
        const sy = animY != null ? animY : py(v, axis);
        ctx.strokeStyle = `rgba(${ir},${ig},${ib},${(0.18 * animAlpha).toFixed(3)})`;
        ctx.beginPath();
        ctx.moveTo(pLeft, Math.round(sy) + 0.5);
        ctx.lineTo(pRight, Math.round(sy) + 0.5);
        ctx.stroke();
        ctx.save();
        ctx.globalAlpha = animAlpha;
        drawPill(ctx, fmtValue(v, line), axis ? pRight - 2 : pLeft + 2, sy - 8, inkColor, paperColor, axis ? 'right' : 'left');
        ctx.restore();
      }
    }

    // 3-layer magnetic dot per visible series
    for (const { line, alpha } of visible) {
      const v = line.values[activeIdx];
      if (!Number.isFinite(v)) continue;
      const axis = line.axis || 0;
      const dy = py(v, axis);
      const [lr, lg, lb] = hexToRgb(line.color);
      const scale = 0.85 + 0.15 * animAlpha;
      ctx.fillStyle = `rgba(${lr},${lg},${lb},${(0.16 * animAlpha * alpha).toFixed(3)})`;
      ctx.beginPath(); ctx.arc(cx, dy, 10.5 * scale, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = paperColor;
      ctx.globalAlpha = animAlpha * alpha;
      ctx.beginPath(); ctx.arc(cx, dy, 5.2 * scale, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = line.color;
      ctx.beginPath(); ctx.arc(cx, dy, 3.3 * scale, 0, Math.PI * 2); ctx.fill();
      ctx.globalAlpha = 1;
    }

    // X-axis date pill with clean opaque backdrop band so it never collides with ticks
    ctx.save();
    ctx.fillStyle = `rgba(${bgRgb[0]},${bgRgb[1]},${bgRgb[2]},${Math.min(1, animAlpha * 1.4).toFixed(3)})`;
    ctx.fillRect(0, bottom + 1, width, Math.max(0, height - bottom - 1));
    ctx.globalAlpha = animAlpha;
    drawPill(ctx, dateLabel(data.d[activeIdx]), cx, bottom + 3, inkColor, paperColor, 'center');
    ctx.restore();
  }
  function updateReadout(records) {
    const visible = records.filter(r => r.alpha > 0.15);
    const makeEl = (tag, cls, text) => {
      const el = document.createElement(tag);
      if (cls) el.className = cls;
      if (text !== undefined) el.textContent = text;
      return el;
    };
    if (brush) {
      const lo = Math.min(brush.a, brush.b), hi = Math.max(brush.a, brush.b);
      const key = `B:${lo}:${hi}:${brush.pinned}:${visible.map(r => r.i).join(',')}:${moneyVisible}`;
      if (key === lastReadoutKey) return;
      lastReadoutKey = key;
      const nodes = [makeEl('span', 'line-reading-date', `${data.d[lo].slice(5)} → ${data.d[hi].slice(5)}`)];
      for (const { line } of visible) {
        const v0 = line.values[lo], v1 = line.values[hi];
        if (!Number.isFinite(v0) || !Number.isFinite(v1)) continue;
        const delta = v1 - v0;
        const item = makeEl('span', 'line-reading-item');
        const sw = makeEl('i', 'line-reading-swatch');
        sw.style.background = line.color;
        item.append(sw, makeEl('span', 'line-reading-name', line.name));
        item.append(makeEl('span', 'line-reading-delta ' + colorClass(delta), fmtDelta(delta, line.unit)));
        nodes.push(item);
      }
      if (options.ranges && data.o) {
        let peak = 0, maxDd = 0;
        for (let p = lo; p <= hi; p++) {
          const cur = data.o[p] || 0;
          if (cur > peak) peak = cur;
          if (peak > 0) maxDd = Math.min(maxDd, (cur - peak) / peak * 100);
        }
        const ddItem = makeEl('span', 'line-reading-item');
        ddItem.append(makeEl('span', 'line-reading-name', '区间回撤'), makeEl('span', 'line-reading-delta down', maxDd.toFixed(2) + '%'));
        nodes.push(ddItem);
      }
      if (brush.pinned) nodes.push(makeEl('span', 'line-reading-badge', '点击清除'));
      reading.replaceChildren(...nodes);
      return;
    }

    const activeIdx = clamp(index, low, high);
    const key = `P:${activeIdx}:${low}:${visible.map(r => r.i).join(',')}:${moneyVisible}:${cursorActive || externalIndex != null}`;
    if (key === lastReadoutKey) return;
    lastReadoutKey = key;
    const nodes = [makeEl('span', 'line-reading-date', data.d[activeIdx])];
    for (const { line } of visible) {
      const v = line.values[activeIdx];
      if (!Number.isFinite(v)) continue;
      const item = makeEl('span', 'line-reading-item');
      const sw = makeEl('i', 'line-reading-swatch');
      sw.style.background = line.color;
      item.append(sw, makeEl('span', 'line-reading-name', line.name), makeEl('span', 'line-reading-val', fmtValue(v, line)));
      if (activeIdx > low && Number.isFinite(line.values[low]) && visible.length <= 2) {
        const dFromStart = v - line.values[low];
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
        const v = vis[0].values[clamp(index, low, high)];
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
  function windowAt(nextLow, span) {
    const last = end - span;
    low = clamp(Math.round(nextLow), start, last);
    high = low + span;
    index = clamp(index, low, high);
    activeRangePreset = '';
    if (prefersReducedMotion()) { animLow = low; animHigh = high; }
    targetScales = computeTargetScales();
    if (prefersReducedMotion()) currScales = targetScales.map(s => [...s]);
    baseDirty = true;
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
        const deltaIdx = -dx / Math.max(1, plotWidth()) * Math.max(1, span);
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
  plot.addEventListener('dblclick', () => {
    if (brush || low > start || high < end) {
      brush = null;
      syncChartWindow('all', host);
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

// ai coding: 折线接近视口才启用交互，支持共享光标、快捷时间窗与导出同步 2026/12/23: 16:36
function registerLine(id, lines, options = {}) {
  const host = document.getElementById(id);
  if (!host) return;
  let chart;
  function ensure() {
    if (!chart) {
      chart = mountLineChart(host, lines, options);
      if (chart) {
        chart.changeRange(rangeFirst, rangeLast);
        if (activeRangePreset && activeRangePreset !== 'all') chart.applyPreset(activeRangePreset);
        chart.measureAndDraw();
        if (syncedHover && syncedHover.sourceHost !== host) chart.syncCursor(syncedHover.index);
      }
    }
    return chart;
  }
  lineCharts.set(host, {
    ensure,
    refresh: () => chart?.changeRange(rangeFirst, rangeLast),
    syncCursor: index => chart?.syncCursor(index),
    applyPreset: (preset, sourceHost) => { if (chart && (sourceHost || true)) chart.applyPreset(preset); },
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
const perWan = values => values.map(value => value == null ? null : Number((value / 10000).toFixed(2)));
registerLine('chartMaster', [
  { name: '资产', values: perWan(data.a), unit: '万', color: '#5b5b5b', money: true, enabled: pageConfig.summary_series.asset },
  { name: '收益', values: data.p, unit: '万', color: PROFIT, money: true, enabled: pageConfig.summary_series.pnl },
  { name: '收益率', values: data.r, unit: '%', color: LOSS, axis: 1, enabled: pageConfig.summary_series.roi }
], { grid: true, ranges: true, signed: true });
// @endsection
// @section drawdown
const drawdownValues = [];
function refreshDrawdowns(first, last) {
  rangeDrawdowns(first, last).forEach((value, index) => { drawdownValues[first + index] = value; });
}
refreshDrawdowns(rangeFirst, rangeLast);
registerLine('chartDrawdown', [{ name: '回撤', values: drawdownValues, unit: '%', color: INK }], { area: true });
// @endsection
// @section position
registerLine('chartPosition', [{ name: '仓位', values: data.w, unit: '%', color: INK }], { smartPadding: true });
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
    // @section drawdown
    refreshDrawdowns(first, last);
    // @endsection
    lineCharts.forEach(chart => chart.refresh());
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
function observeFeature(section, name) {
  let ready = false;
  const ensure = () => loadFeature(name).then(() => { ready = true; });
  section.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (ready || !button || button.classList.contains('section-download-btn')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    ensure().then(() => { if (button.isConnected) button.click(); }).catch(error => alert(error.message));
  }, true);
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
CALENDAR_SCRIPT = r"""// ai coding: 保留静态默认月份，按列计算日月数据并仅在交互或范围改变时刷新 2026/12/21: 09:32
(() => {
  const calGrid = document.getElementById('calGrid');
  const calTitle = document.getElementById('calTitle');
  const calDetail = document.getElementById('calDetail');
  const calendarSection = calGrid.closest('.section');
  let view = 'day', metric = moneyVisible ? 'amt' : 'pct';
  let year, month, selected, pnlMap, monthMap;
  const key = (y, m, d) => `${y}-${String(m + 1).padStart(2, '0')}` + (d ? `-${String(d).padStart(2, '0')}` : '');
  const moneyFormat = new Intl.NumberFormat('zh-CN', {
    minimumSignificantDigits: 2, maximumSignificantDigits: 2, useGrouping: false,
  });
  function reset() {
    pnlMap = {};
    monthMap = {};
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
    if (!pnlMap[selected]) selectVisibleDate();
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
  function syncTogglePills() {
    togglePills.forEach(([group, pill]) => {
      const active = group.querySelector('button.active');
      if (active && typeof positionPill === 'function') positionPill(group, pill, active);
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
    const append = (date, label) => {
      const value = activeMap()[date];
      const cell = make('button', 'cal-cell');
      cell.type = 'button';
      cell.dataset.date = date;
      cell.disabled = !value;
      cell.append(make('span', 'day-num', label));
      if (value) {
        const text = metric === 'amt' ? formatCalendarAmount(value.amt) : formatRate(value.pct, 1);
        cell.append(make('span', 'day-value ' + colorClass(value[metric]), text));
      }
      // ai coding: 日历无障碍读数在金额关闭时仅报告收益率 2026/11/07: 14:12
      cell.setAttribute('aria-label', date + (value ? (moneyVisible ? `，盈亏${value.amt}元` : '') + `，收益率${formatRate(value.pct)}` : '，无记录'));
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
  function selectVisibleDate() {
    const prefix = view === 'day' ? key(year, month) : String(year);
    const available = Object.keys(activeMap()).filter(date => date.startsWith(prefix)).sort();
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
  reset();
  if (moneyVisible || rangeFirst !== rawData.first || rangeLast !== rawData.last) render(0);
  else requestAnimationFrame(syncTogglePills);
  if ('ResizeObserver' in window) {
    new ResizeObserver(syncTogglePills).observe(calendarSection);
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
    backgroundColor: '#ffffff',
    // ai coding: 截图副本解除祖先横向裁切并展开时间线避免滚动区域外内容丢失 2026/11/07: 14:01
    windowWidth: Math.max(document.documentElement.clientWidth, element.scrollWidth),
    async onclone(clonedDocument, clonedElement) {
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
REGION_TONES = {"HK": (161, 21, 47, 7), "US": (205, 12, 36, 8), "CN": (36, 12, 42, 7)}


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
    return "".join(
        f'<div class="cell"><div class="num">{name}</div><div class="val {color}"{attr}>{value}</div></div>'
        for name, value, color, attr in (
            ("持仓总资产", money_text(fmt_wan(assets if assets is not None else summary.get("holdings_current"))), "", ""),
            ("区间收益", money_text(fmt_wan(pnl)), tone(pnl), ""),
            ("区间收益率", report_rate(roi), tone(roi), ""),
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


# ai coding: 生成盈亏日历默认月份与年化表的首帧内容 2026/12/21: 09:32
def initial_calendar(snapshots):
    selected = datetime.fromisoformat(snapshots[-1]["date"]).date()
    daily = {}
    for previous, snapshot in zip(snapshots, snapshots[1:]):
        old, new = previous["summary"]["holdings_current"], snapshot["summary"]["holdings_current"]
        if old > 0:
            daily[snapshot["date"]] = (new - old) / old * 100
    if selected.isoformat() not in daily:
        dates = [key for key in daily if key.startswith(selected.isoformat()[:7])]
        selected = datetime.fromisoformat(dates[-1]).date() if dates else selected.replace(day=1)
    year, month = selected.year, selected.month
    grid = [f'<div class="cal-cell weekday">{day}</div>' for day in "一二三四五"]
    for week in calendar.Calendar().monthdatescalendar(year, month):
        for day in week[:5]:
            if day.month != month:
                grid.append('<div class="cal-cell"></div>')
                continue
            key = day.isoformat()
            rate = daily.get(key)
            detail = f"，收益率{report_rate(rate)}" if rate is not None else "，无记录"
            value = f'<span class="day-value {tone(rate)}">{report_rate(rate, 1)}</span>' if rate is not None else ""
            disabled = ' disabled' if rate is None else ''
            pressed = str(day == selected and rate is not None).lower()
            grid.append(f'<button class="cal-cell" type="button" data-date="{key}" aria-pressed="{pressed}"'
                        f'{disabled} aria-label="{key}{detail}"><span class="day-num">{day.day}</span>{value}</button>')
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
def line_preview(dates, values, title, label, color, padding=None, grid=False, area=False, smart_padding=False):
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
            extra += f'<line x1="0" y1="{zero_y:.1f}" x2="400" y2="{zero_y:.1f}" stroke="#c9c3b8" vector-effect="non-scaling-stroke"/>'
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
        marks = '<path d="M0 6H400M0 28H400M0 49H400M0 71H400M0 92H400" stroke="#eae8e4" vector-effect="non-scaling-stroke"/>' + marks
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
    if any(name in enabled for name in ("overview", "calendar", "drawdown", "stats")):
        columns["o"] = [overall_current(s) if number(overall_current(s)) else None for s in snapshots]
    # ai coding: 收益曲线只存绘图所需精度，单独保留最新原始盈亏供部署校验 2026/12/21: 09:36
    if "p" in columns:
        columns["p"] = [round(value / 10000, 2) if value is not None else None for value in columns["p"]]
    latest_pnl = summaries[-1].get("total_pnl")
    columns["total_pnl"] = latest_pnl if number(latest_pnl) else None
    return columns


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


# ai coding: 可选日期筛选首次改动时才载入历史，供 HTTP 与本地文件共用 2026/12/21: 09:32
HISTORY_NAME = r"portfolio-history-[0-9a-f]{16}\.js"


def write_history(snapshots, enabled, color_order, directory):
    history = {"fragments": [position_fragments(s, calculate_stats([s]) if "stats" in enabled else {},
                                                enabled, color_order) for s in snapshots]}
    if "closed" in enabled:
        history["closed"] = closed_holdings(snapshots)
    content = ("window.portfolioHistory=" + compact_json(history) + ";").encode()
    name = f"portfolio-history-{sha256(content).hexdigest()[:16]}.js"
    if not (directory / name).is_file():
        write_asset(directory / name, content)
    return name


# ai coding: 按脚本内容命名交互资源，保持缓存可复用 2026/12/21: 09:33
FEATURE_NAME = r"portfolio-(?:calendar|timeline|export)-[0-9a-f]{16}\.js"


def write_feature(directory, name, source):
    content = optimize_template(source, ()).strip().encode()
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
    template = re.sub(r'/\*.*?\*/', '', template, flags=re.S)
    template = re.sub(r'^\s*//[^\n]*\n', '', template, flags=re.M)
    template = re.sub(r'[ \t]+(?=\n)', '', template)
    template = re.sub(r'\n[ \t]*', '\n', template)
    return re.sub(r'<style>(.*?)</style>', lambda match: '<style>' + match[1].replace('\n', '') + '</style>',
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
    if not indices:
        indices = [index for index, snapshot in enumerate(snapshots) if snapshot["date"] <= report_day]
        if not indices:
            indices = list(range(len(snapshots)))
        year_start = snapshots[indices[0]]["date"]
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

    # ai coding: 生成同源按需交互资源，禁用的日期筛选与模块不写入对应代码 2026/12/21: 09:33
    features = {}
    feature_dir = public_dir / "assets"
    if timeline_script:
        features["timeline"] = write_feature(feature_dir, "timeline", timeline_script)
    if "calendar" in enabled:
        features["calendar"] = write_feature(feature_dir, "calendar", CALENDAR_SCRIPT)
    show_dates = config.get("date_filter") is not False
    if ((show_dates and config.get("save_button", True)) or
            any(name in enabled for name in ("holdings", "timeline")) or
            (enabled and config.get("section_download_buttons", True))):
        # ai coding: 缩略图副本仅随截图功能加载，兼容直接打开本地报告导出 PNG 2026/12/21: 09:37
        thumbs = {name: b64encode((public_dir / "img" / name).read_bytes()).decode("ascii")
                  for name in sorted(active_images) if name.endswith("-thumb.webp")}
        export_source = f"const exportThumbnails={compact_json(thumbs)};\n" + EXPORT_SCRIPT
        features["export"] = write_feature(feature_dir, "export", export_source)
    raw_data = {"columns": report_columns(snapshots, enabled), "first": first, "last": last, "features": features}
    active_history = set()
    if show_dates:
        name = write_history(snapshots, enabled, colors, public_dir / "data")
        raw_data["history"] = name
        active_history.add(name)

    # ai coding: 只为启用的年化模块计算表格与基准数据 2026/12/21: 09:32
    if "annual_returns" in enabled:
        # Calculate annual returns: historical (from config) + current year YTD (no annualization) + overall CAGR
        annual_data = []
        history = config.get("annual_returns_history", {})
        cumulative_nav = 1.0  # 累计净值
        first_year = None
        for year, ret in sorted(history.items()):
            annual_data.append({"year": int(year), "return": round(ret, 2), "type": "history"})
            cumulative_nav *= (1 + ret / 100)
            if first_year is None:
                first_year = int(year)
        latest_snap = snapshots[-1] if snapshots else {}
        latest_summary = latest_snap.get("summary", {})
        total_roi = latest_summary.get("total_roi")
        snap_date = latest_snap.get("date", "")
        if total_roi is not None and snap_date:
            try:
                d = datetime.strptime(snap_date, "%Y-%m-%d")
                annual_data.append({"year": d.year, "return": round(total_roi, 2), "type": "current"})
                cumulative_nav *= (1 + total_roi / 100)
                # CAGR: from first_year Jan 1 to snapshot date
                if first_year is not None:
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
            # Try to load 2026 YTD from temp file (fetched by pipeline)
            bench_ytd = {}
            bench_path = project / ".tmp_benchmarks.json"
            if os.path.exists(bench_path):
                try:
                    with open(bench_path, "r", encoding="utf-8") as f:
                        bench_ytd = json.load(f)
                except:
                    pass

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
                # 2026 YTD (from fetched data)
                ytd = bench_ytd.get(name)
                if ytd is not None:
                    idx_annual.append({"year": 2026, "return": round(ytd, 2)})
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
        "__PAGE_THEME__": config["theme"] if config.get("theme") in ("soft_shadow", "warm_gray", "plain") else "plain",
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
                                                          "资产与收益走势", "收益率", "#236449", grid=True)
    if "position" in enabled:
        substitutions["__POSITION_PREVIEW__"] = line_preview(dates, raw_data["columns"]["w"][first:last + 1],
                                                           "仓位率", "仓位", "#111111", smart_padding=True)
    if "drawdown" in enabled:
        values = [overall_current(snapshot) or 0 for snapshot in visible]
        drawdowns, _ = calculate_drawdown(values)
        substitutions["__DRAWDOWN_PREVIEW__"] = line_preview(dates, drawdowns, "回撤分析", "回撤", "#111111", area=True)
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
    if any(name in enabled for name in ("summary", "position", "drawdown")):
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
