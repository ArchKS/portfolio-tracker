# -*- coding: utf-8 -*-
"""
持仓收益分析报告生成器
读取 portfolio_snapshots/ 下所有 JSON 快照，生成 HTML 报告及按需加载的本地资源。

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
    """读取原始快照并统一归并为工作日序列。"""
    files = sorted(glob.glob(os.path.join(snap_dir, "*.json")))
    snapshots = []
    for f in files:
        with open(f, "r", encoding="utf-8") as fp:
            snapshots.append(json.load(fp))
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
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>PORTFOLIO</title>
<link rel="icon" href="data:,">
<!-- ai coding: 直接使用本机字体和内联组件，避免浏览器隐式请求图标 2026/12/21: 09:36 -->
<style>
:root{
  --paper:#fcfbf8;
  --ink:#111111;
  --ink-2:#5b5b5b;
  --ink-3:#9a9a9a;
  --rule:#e4e4e4;
  --rule-strong:#111111;
  --accent:#e4002b;      /* Swiss red */
  /* ai coding: 所有盈亏文字与图表统一使用深红盈利深绿亏损 2026/11/06: 18:31 */
  --profit:#9f2d36;
  --loss:#236449;
  --pad:28px;
}
*{margin:0;padding:0;box-sizing:border-box;}
html,body{background:var(--paper);}
/* ai coding: 限制页面宽度并裁切横向溢出防止苹果手机整页左右滑动 2026/11/06: 16:41 */
html,body{width:100%;overflow-x:hidden;overscroll-behavior-x:none;}
@supports(overflow:clip){html,body{overflow-x:clip;}}
/* ai coding: 表格和时间线保留内部横向滚动并阻止滚动传递到整页 2026/11/06: 16:41 */
.table-scroll,.timeline-card{overscroll-behavior-x:contain;max-width:100%;}
.chart-card{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;}
/* ai coding: 原生系统字体直接绘制首屏中英文 2026/12/21: 09:34 */
body{
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Segoe UI",Roboto,sans-serif;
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
.save-btn{border:0;background:transparent;color:var(--ink-2);padding:8px 0;font-size:12px;font-weight:600;font-family:inherit;cursor:pointer;}

/* ── Section ── */
.section{margin-bottom:44px;}
/* ai coding: 移除章节标题下方的装饰分隔线 2026/10/09: 15:56 */
.section-head{display:flex;align-items:baseline;gap:14px;padding-bottom:10px;margin-bottom:20px;}
.section-head .idx{font-size:13px;font-weight:700;color:var(--accent);letter-spacing:.04em;}
.section-head h2{font-size:21px;font-weight:700;letter-spacing:-.01em;}
/* ai coding: 概览右侧目录与金额开关水平排列并在图片导出时隐藏 2026/11/07: 14:10 */
.page-toc{position:relative;margin-left:auto;align-self:center;display:flex;align-items:center;gap:2px;}
/* ai coding: 增加金额可见开关和密码输入窗口默认隐藏金额片段 2026/11/07: 14:10 */
body:not([data-money-visible="true"]) .money-value{display:none!important;}
.money-dialog{margin:auto;padding:20px;border:1px solid var(--rule);border-radius:12px;background:var(--paper);color:var(--ink);width:min(320px,calc(100% - 32px));}
.money-dialog::backdrop{background:rgba(0,0,0,.2);}
.money-dialog form{display:grid;gap:12px;}
.money-dialog label{font-size:14px;}
.money-dialog input{width:100%;font:inherit;font-size:16px;padding:10px;border:1px solid var(--rule);border-radius:6px;}
.money-dialog button{font:inherit;padding:10px;border:0;border-radius:6px;background:var(--ink);color:var(--paper);}
/* ai coding: 密码窗口操作按钮改为右下角取消与确定 2026/11/07: 14:20 */
.money-dialog-actions{display:flex;justify-content:flex-end;gap:8px;}
.money-dialog-actions button{padding:9px 18px;min-height:44px;}
.money-dialog-actions button[type="button"]{background:transparent;color:var(--ink-2);}
.page-toc-toggle{display:flex;align-items:center;justify-content:center;width:36px;height:36px;background:transparent;border:0;color:var(--ink-2);cursor:pointer;border-radius:6px;}
.page-toc-toggle svg{width:20px;height:20px;}
.page-toc-toggle:hover{background:#f5f5f3;}
.page-toc-list{position:absolute;right:0;top:calc(100% + 8px);z-index:20;width:220px;max-width:calc(100vw - 64px);padding:6px;background:#fff;border:1px solid var(--rule);border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.08);}
.page-toc-list a{display:block;padding:9px 12px;color:var(--ink);font-size:13px;text-decoration:none;border-radius:5px;}
.page-toc-list a:hover,.page-toc-list a:focus-visible{background:#f5f5f3;}
.section-export-mode .page-toc{display:none;}
.section-download-btn{width:26px;height:26px;display:inline-flex;align-items:center;justify-content:center;align-self:center;padding:0;border:0;border-radius:4px;background:transparent;color:var(--ink-3);cursor:pointer;}
.section-download-btn:hover{background:#f1f1f1;color:var(--ink);}
.section-download-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px;}
.section-download-btn:disabled{cursor:wait;}
.section-download-btn svg{width:16px;height:16px;display:block;}
.section.section-export-mode{max-width:none!important;background:#fff;}
.section.section-export-mode .section-head{flex-wrap:nowrap;gap:14px;}
.section.section-export-mode .section-head h2{font-size:21px;}
.section.section-export-mode .table-scroll{overflow:visible!important;}
/* ai coding: 时间线导出展开完整横向区域并取消固定姓名避免截断截图 2026/11/07: 13:57 */
.section.section-export-mode .ht-scroll{overflow:visible!important;}
.section.section-export-mode .ht-name{position:static;}
.section:is([data-section="holdings"],[data-section="timeline"]) .section-head h2{touch-action:manipulation;user-select:none;-webkit-user-select:none;}
.section.section-export-mode table{width:100%;font-size:13px;}
.section.section-export-mode thead th{padding:12px 16px;font-size:11px;}
.section.section-export-mode tbody td{padding:11px 16px;}
.section.section-export-mode .chart-card{padding:24px;}
/* ai coding: 将概览标题旁的更新日期设为浅灰小字 2026/11/26: 21:28 */
.report-timestamp{font-size:11px;color:#737373;white-space:nowrap;}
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
.chart-card{padding:24px;}
/* ai coding: 非饼图容器铺满内容区宽度并移除左右内边距，保留饼图和表格原布局 2026/10/09: 16:08 */
.section[data-section="summary"] > .chart-card,
.section[data-section="drawdown"] > .chart-card,
.section[data-section="position"] > .chart-card,
.section[data-section="ranking"] > .chart-card,
.section[data-section="closed"] > .chart-card{width:100%;padding-left:0;padding-right:0;}
.chart-canvas-wrap{position:relative;height:440px;}
/* ai coding: 资产收益收益率图表高度提高为原来的一点五倍 2026/11/06: 15:46 */
.section[data-section="summary"] .chart-canvas-wrap{height:660px;}
/* ai coding: 时间线与全局盈亏颜色共享变量保留单行端点数字和底部信息 2026/11/06: 18:31 */
.timeline-card{background:var(--paper);overflow:visible;}
.holding-timeline{--ht-profit:var(--profit);--ht-loss:var(--loss);--ht-neutral:#656565;}
/* ai coding: 按桌面和移动端设置同屏年数并保留时间线内部横向滚动 2026/11/23: 17:11 */
.holding-timeline{
  --ht-axis-inset:126px;
  --ht-years-per-view:var(--ht-desktop-years);
  --ht-time-width:calc(max(0px, 100% - var(--ht-axis-inset)) * var(--ht-year-count) / var(--ht-years-per-view));
}
.ht-scroll{width:100%;overflow-x:auto;overscroll-behavior-x:contain;-webkit-overflow-scrolling:touch;scrollbar-width:none;}
.ht-scroll::-webkit-scrollbar{display:none;}
.ht-canvas{width:calc(var(--ht-export-time-width, var(--ht-time-width)) + var(--ht-axis-inset));}
.ht-scroll .ht-name{position:sticky;left:0;margin-bottom: 5px;z-index:2;background:var(--paper);}
.ht-scroll .ht-row[aria-pressed="true"] .ht-name{background:#f5f5f3 !important;}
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
.ht-row{display:grid;grid-template-columns:74px minmax(0,1fr);gap:12px;align-items:center;width:100%;height:60px;border:0;background:none;padding:0;text-align:left;font:inherit;cursor:pointer;}
.ht-row[aria-pressed="true"]{background:#f5f5f3;}
.ht-name{font-size:13px;font-weight:500;color:var(--ink);white-space:nowrap;}
.ht-track{position:relative;height:56px;margin:0 20px;}
.ht-line{position:absolute;left:var(--ht-start);width:var(--ht-span);height:2px;top:37px;background:var(--ht-tone);}
.ht-line::before,.ht-line::after{content:"";position:absolute;top:-3px;width:8px;height:8px;border-radius:50%;background:var(--ht-tone);}
.ht-line::before{left:0;}
.ht-line::after{right:0;}
.ht-line.ht-open::after{background:var(--paper);outline:1px solid var(--ht-tone);}
.ht-annual{position:absolute;left:calc(var(--ht-start) + var(--ht-span));top:14px;transform:translateX(-50%);color:var(--ht-tone);font-size:13px;font-weight:500;white-space:nowrap;font-variant-numeric:tabular-nums;}
.ht-detail{margin-top:18px;padding-top:18px;border-top:1px solid var(--rule);min-height:120px;}
.ht-detail-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;font-size:12px;color:var(--ink-2);font-variant-numeric:tabular-nums;}
.ht-detail-head b{font-weight:500;font-size:18px;color:var(--ink);}
/* ai coding: 将交易图缩略图对齐详情标题，弹窗内完整展示原图 2026/12/17: 16:13 */
.ht-picture-preview{display:grid;place-items:center;width:clamp(56px,20vw,104px);height:36px;padding:0;border:none;background:var(--paper);overflow:hidden;cursor:zoom-in;}
.ht-picture-preview img{display:block;width:100%;height:34px;border-radius:8px;}
.ht-picture-dialog{margin:auto;max-width:calc(100vw - 24px);max-height:calc(100dvh - 24px);padding:0;border:0;border-radius:6px;background:var(--paper);color:var(--ink);}
.ht-picture-dialog::backdrop{background:rgba(0,0,0,.72);}
.ht-picture-dialog form{display:flex;justify-content:flex-end;}
.ht-picture-dialog button{width:44px;height:44px;padding:0;border:0;background:transparent;color:inherit;font-size:26px;cursor:pointer;}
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
.table-box{border:1px solid var(--rule);padding:0;}
.table-scroll{overflow-x:auto;}
/* ai coding: 恢复原表格布局并移除单元格竖向网格线 2026/10/09: 16:07 */
table{width:100%;border-collapse:collapse;font-size:13px;}
/* ai coding: 恢复表头下方原有的两像素深色横线 2026/10/09: 16:07 */
thead th{text-align:center;padding:12px 20px;font-size:11px;letter-spacing:.07em;text-transform:uppercase;color:var(--ink-2);border-bottom:2px solid var(--rule-strong);font-weight:600;white-space:nowrap;}
thead th:first-child,tbody td:first-child{text-align:left;}
thead th:nth-child(2),tbody td.name{text-align:left;}
/* ai coding: 恢复数据行之间原有的浅灰细横线 2026/10/09: 16:07 */
tbody td{padding:11px 16px;border-bottom:1px solid var(--rule);text-align:center;font-variant-numeric:tabular-nums;white-space:nowrap;}
tbody tr:hover{background:#fafafa;}
td.name{font-weight:500;text-align:left;}
tbody tr.summary-row{font-weight:600;background:#fafafa;}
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

/* ai coding: 盈亏日历应用留白细线布局保留日月与金额收益率独立切换 2026/11/06: 17:30 */
.cal-controls{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:20px;flex-wrap:wrap;}
.cal-toggles{display:flex;gap:4px;}
.cal-btn,.cal-metric-btn{border:0;border-radius:4px;background:transparent;padding:8px 12px;font-size:12px;font-family:inherit;color:var(--ink-3);cursor:pointer;}
.cal-btn.active,.cal-metric-btn.active{background:#f0f3f1;color:var(--ink);}
.cal-nav{display:flex;align-items:center;justify-content:space-between;margin-bottom:22px;}
.cal-nav-btn{background:transparent;border:0;width:40px;height:40px;padding:0;font-size:20px;color:var(--ink-3);cursor:pointer;}
.cal-title{font-size:18px;font-weight:500;}
/* ai coding: 日历日视图改为周一至周五五列月视图保持原布局 2026/11/06: 19:49 */
.cal-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:0;}
.cal-grid.month{grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;}
.cal-cell{height:62px;min-width:0;padding:9px 2px;display:flex;flex-direction:column;align-items:center;justify-content:space-between;background:transparent;border:0;border-top:1px solid #edf0ee;color:var(--ink);font-family:inherit;box-sizing:border-box;}
.cal-cell[data-date]{cursor:pointer;}
.cal-cell:disabled{color:#9aa3a5;cursor:default;}
.cal-cell .day-num{font-size:12px;font-weight:400;}
.cal-cell .day-value{font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap;}
.cal-cell[aria-pressed="true"]{outline:1px solid var(--ink);outline-offset:-1px;border-radius:3px;}
.cal-cell.weekday{border:0;height:auto;padding:0 0 12px;font-size:11px;color:var(--ink-3);display:block;text-align:center;}
.cal-grid.month .cal-cell{height:88px;padding:16px 8px;}
.cal-grid.month .day-num,.cal-grid.month .day-value{font-size:14px;}
/* ai coding: 日期详情同时展示完整整数盈亏金额和两位小数收益率 2026/11/06: 17:30 */
.cal-detail{display:flex;align-items:baseline;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-top:16px;border-top:1px solid #edf0ee;font-size:12px;}
.cal-detail-date{color:var(--ink-3);}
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
  .chart-canvas-wrap{height:360px;}
/* ai coding: 资产收益收益率图表高度提高为原来的一点五倍 2026/11/06: 15:46 */
.section[data-section="summary"] .chart-canvas-wrap{height:540px;}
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
  /* ai coding: 移动端两个饼图改为并排两列并保持原始比例 2026/08/30: 08:52 */
  /* ai coding: 折线图增加读数区后保持足够绘图区高度 2026/11/06: 15:44 */
  .chart-canvas-wrap{height:270px;}
/* ai coding: 资产收益收益率图表高度提高为原来的一点五倍 2026/11/06: 15:46 */
.section[data-section="summary"] .chart-canvas-wrap{height:405px;}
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
  .table-scroll tbody td.name{position:sticky;left:0;z-index:1;background:#fcfbf8}
  .table-scroll tbody tr:hover td.name,.table-scroll tbody tr.summary-row td.name{background:var(--paper);}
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
.date-input-shell{position:relative;display:inline-flex;align-items:center;justify-content:center;width:108px;height:36px;background:#f6f6f6;border-radius:6px;flex:none;font-size:12px;font-variant-numeric:tabular-nums;}
.date-filter .date-input-shell input{position:absolute;inset:0;width:100%;height:100%;opacity:0;padding:0;cursor:pointer;}
.date-input-shell:focus-within{outline:2px solid var(--accent);outline-offset:2px;}
@media(max-width:600px){.date-input-shell{width:86px;font-size:10px;}}

/* ai coding: 市场分组比例条和标的列表响应手机尺寸并支持选中关联色段 2026/11/06: 17:09 */

#portfolioAllocation{--ink:light-dark(#202a2d,#e8eff1);--muted:light-dark(#7e898d,#a1afb6);background:var(--paper);color:var(--ink);padding:12px 0;font-family:-apple-system,BlinkMacSystemFont,sans-serif;box-sizing:border-box;}
#portfolioAllocation .market-labels,#portfolioAllocation .bar{display:flex;gap:5px;}#portfolioAllocation .market-label{min-width:0;font-size:12px;line-height:1.5;margin-bottom:10px;}#portfolioAllocation .market-label span{display:block;color:var(--muted);font-variant-numeric:tabular-nums;}
#portfolioAllocation .bar{height:32px;margin-bottom:28px;}#portfolioAllocation .market-segments{display:flex;min-width:0;}#portfolioAllocation .segment{min-width:0;box-sizing:border-box;border-right:1px solid var(--paper);transition:opacity .18s;}#portfolioAllocation .segment:last-child{border-right:0;}#portfolioAllocation .segment.active{box-shadow:inset 0 0 0 2px var(--ink);}#portfolioAllocation .segment.dim{opacity:.4;}
#portfolioAllocation .legend{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 36px;}#portfolioAllocation .market-list{display:grid;align-content:start;gap:2px;}#portfolioAllocation .entry{width:100%;display:grid;grid-template-columns:8px minmax(0,1fr) 54px;align-items:center;gap:10px;min-height:44px;padding:4px 0;background:transparent;border:0;text-align:left;font:12px -apple-system,BlinkMacSystemFont,sans-serif;color:var(--ink);box-sizing:border-box;}#portfolioAllocation .swatch{width:8px;height:8px;border-radius:1px;}#portfolioAllocation .name{line-height:1.5;overflow-wrap:anywhere;}#portfolioAllocation .pct{text-align:right;font-variant-numeric:tabular-nums;}#portfolioAllocation .entry[aria-pressed=true] .name{text-decoration:underline;text-underline-offset:5px;}#portfolioAllocation .market-list-head{font-size:11px;color:var(--muted);margin-bottom:6px;}
@media(max-width:460px){#portfolioAllocation{padding:8px 0;}#portfolioAllocation .bar{height:28px;}#portfolioAllocation .legend{grid-template-columns:minmax(0,1fr);gap:20px;}}
@media(prefers-reduced-motion:reduce){#portfolioAllocation .segment{transition:none;}}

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
/* ai coding: 为原生折线和横向排行设置布局，按金额状态切换已预渲染内容 2026/12/21: 09:34 */
#page>.section{margin-inline:var(--section-out,0px);width:calc(100% - 2 * var(--section-out,0px))}
#page>.section>:not(.section-head){margin-inline:var(--section-in,0px);width:calc(100% - 2 * var(--section-in,0px))}
body[data-money-visible="true"] .money-mask,[hidden]{display:none!important;}
.line-host{height:100%;display:grid;grid-template:"reading legend" minmax(24px,auto) "plot plot" 1fr / 1fr auto;}
.line-reading{grid-area:reading;align-self:center;font-size:11px;font-variant-numeric:tabular-nums;}
.line-legend{grid-area:legend;display:flex;align-items:center;justify-content:flex-end;gap:4px;}
.line-legend button{display:inline-flex;align-items:center;gap:4px;border:0;background:transparent;color:var(--ink-2);font:inherit;font-size:11px;padding:4px 6px;cursor:pointer;}
.line-legend button::before{content:"";width:14px;height:2px;background:var(--line);}
.line-legend button[aria-pressed="false"]{opacity:.48;}
.line-plot{grid-area:plot;position:relative;min-width:0;min-height:0;touch-action:pan-y;cursor:crosshair;}
.line-plot canvas,.line-plot svg{display:block;width:100%;height:100%;}
.line-plot svg{height:calc(100% - 24px);}
.line-dates{position:absolute;bottom:15px;inset-inline:0;display:flex;justify-content:space-between;font-size:10px;color:var(--ink-2);}
.rank-row,.closed-row{display:grid;align-items:center;grid-template-columns:minmax(96px,172px) minmax(0,1fr) minmax(62px,96px);min-height:44px;font-size:12px;gap:8px;}
.rank-row>span:last-child,.closed-row>span:not(:first-child){text-align:right;font-variant-numeric:tabular-nums;}
.rank-row>span:first-child,.closed-row>span:first-child{color:var(--ink-2);overflow-wrap:anywhere;}
.rank-plot{height:100%;position:relative;background:linear-gradient(var(--rule),var(--rule)) center/1px 100% no-repeat;}
.rank-line,.closed-bar{position:absolute;inset:50% auto auto 0;color:var(--ink-3);}
.rank-line::before,.rank-line::after,.closed-bar::before{position:absolute;content:"";background:currentColor;transform:translateY(-50%);}
.rank-line,.closed-bar{right:0;}
.rank-line.up,.closed-row.up .closed-bar{color:var(--profit);}
.rank-line.down,.closed-row.down .closed-bar{color:var(--loss);}
.rank-line::before,.closed-bar::before{left:var(--left);width:var(--span);height:1.5px;}
.rank-line::after{left:var(--end);width:7px;height:7px;border-radius:50%;transform:translate(-50%,-50%);}
.closed-bar::before{height:12px;}
.rank-axis{color:var(--ink-2);font-size:10px;padding-top:8px;}
.rank-axis>div{display:grid;grid-template-columns:1fr auto 1fr;}
.rank-axis>div span:nth-child(3){text-align:right;}
.rank-axis>div span:last-child{grid-column:1/-1;text-align:center;margin-top:5px;}
#annualReturnsTable tfoot td{padding:8px;text-align:center;font-weight:700;}
#annualReturnsTable tfoot td:first-child{padding:11px 16px;text-align:left;}
#annualReturnsTable :is(tbody,tfoot) td:last-child,#annualReturnsTable tbody .up,#annualReturnsTable tbody .down{font-weight:600;}
#annualReturnsTable th:first-child,#annualReturnsTable tbody td:first-child{text-align:left;}
@media(max-width:600px){
  .line-host{grid-template:"reading" 24px "plot" 1fr "legend" auto / 1fr;}
  .line-reading{font-size:clamp(8px,2.5vw,11px);}
  .line-legend{justify-content:center;}
  .line-legend button{padding-block:6px;}
  .rank-row,.closed-row{grid-template-columns:minmax(84px,30%) minmax(0,1fr) minmax(52px,20%);}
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
// ai coding: 通过事件委托保持静态结构分布和切换日期后的色段联动 2026/12/21: 09:32
document.getElementById('portfolioAllocation')?.addEventListener('click', event => {
  const entry = event.target.closest('.entry');
  if (!entry) return;
  const root = event.currentTarget;
  const name = entry.getAttribute('aria-pressed') === 'true' ? null : entry.dataset.name;
  root.querySelectorAll('.segment').forEach(segment => {
    segment.classList.toggle('active', name === segment.dataset.name);
    segment.classList.toggle('dim', !!name && name !== segment.dataset.name);
  });
  root.querySelectorAll('.entry').forEach(button =>
    button.setAttribute('aria-pressed', String(name === button.dataset.name)));
});
// @endsection

const lineCharts = new Map();
// @section line_charts
// ai coding: 使用原生画布绘制折线、固定读数和吸附十字光标，并支持拖动缩放 2026/12/21: 09:32
function mountLineChart(host, lines, options) {
  const plot = host.querySelector('.line-plot');
  const reading = host.querySelector('.line-reading');
  const legend = host.querySelector('.line-legend');
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  canvas.setAttribute('aria-hidden', 'true');
  plot.replaceChildren(canvas);
  let start, end, low, high, index, cursor, width, height, zoomWidth, scales;
  let shown = [];
  let drag = null;
  let touch = null;
  let timer;
  let frame;
  const dateLabel = date => date.slice(5).replace('-', '/');
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const step = () => Math.max(1, high - low);
  const px = i => high === low ? width / 2 : (i - low) / step() * (width - 2) + 1;
  const py = (value, axis) => {
    const [min, max] = scales[axis];
    return 18 + (max - value) / (max - min) * (height - 54);
  };
  const indexAt = x => clamp(Math.round(low + x / Math.max(1, width) * (high - low)), low, high);
  const label = (value, line) => value.toFixed(2) + line.unit;
  const defaultIndex = () => {
    if (!options.area) return high;
    let min = Infinity, result = high;
    for (let i = low; i <= high; i++) {
      if (lines[0].values[i] < min) { min = lines[0].values[i]; result = i; }
    }
    return result;
  };
  function changeRange(first, last) {
    start = low = first;
    end = high = last;
    zoomWidth = end - start;
    index = defaultIndex();
    cursor = null;
    shown = lines.map(line => !line.money || moneyVisible ?
      (moneyVisible ? line.enabled !== false : !line.money) : false);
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
        schedule();
      };
      return [button];
    }));
    draw();
  }
  function measureAndDraw() {
    const { clientWidth, clientHeight } = plot;
    if (!clientWidth || !clientHeight || (clientWidth === width && clientHeight === height)) return;
    width = clientWidth;
    height = clientHeight;
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    ctx.setTransform(canvas.width / width, 0, 0, canvas.height / height, 0, 0);
    draw();
  }
  function draw() {
    if (!width || start == null) return;
    ctx.clearRect(0, 0, width, height);
    const mobile = window.innerWidth <= 600;
    const records = lines.flatMap((line, i) => {
      if (!shown[i]) return [];
      let min, max;
      for (let point = low; point <= high; point++) {
        const value = line.values[point];
        if (!Number.isFinite(value)) continue;
        if (min == null || value < line.values[min]) min = point;
        if (max == null || value > line.values[max]) max = point;
      }
      return min == null ? [] : [{ line, min, max, lane: i }];
    });
    scales = [0, 1].map(axis => {
      const ranges = records.filter(({line}) => (line.axis || 0) === axis);
      const min = ranges.length ? Math.min(...ranges.map(({line, min}) => line.values[min])) : 0;
      const max = ranges.length ? Math.max(...ranges.map(({line, max}) => line.values[max])) : 1;
      const padding = options.padding || (max - min || Math.abs(max) || 1) * .08;
      return [min - padding, max + padding];
    });
    ctx.font = '10px system-ui, sans-serif';
    ctx.lineWidth = 1;
    const bottom = height - 36;
    if (options.grid) {
      ctx.strokeStyle = '#eae8e4';
      ctx.beginPath();
      for (let i = 0; i <= 4; i++) {
        const y = Math.round(18 + (bottom - 18) * i / 4) + .5;
        ctx.moveTo(0, y); ctx.lineTo(width, y);
        if (!mobile) {
          for (const axis of [0, 1]) {
            const record = records.find(({line}) => (line.axis || 0) === axis);
            if (!record) continue;
            const [min, max] = scales[axis];
            ctx.textAlign = axis ? 'right' : 'left';
            ctx.fillStyle = '#737373';
            ctx.fillText(Number((max - (max - min) * i / 4).toFixed(1)) + record.line.unit,
              axis ? width - 4 : 4, y - 3);
          }
        }
      }
      ctx.stroke();
    } else if (!mobile && records.length) {
      ctx.fillStyle = '#737373';
      ctx.textAlign = 'left';
      for (let tick = 0; tick <= 4; tick++) {
        const [min, max] = scales[0];
        ctx.fillText(Number((max - (max - min) * tick / 4).toFixed(1)) + '%',
          4, 15 + (bottom - 18) * tick / 4);
      }
    }
    ctx.strokeStyle = '#e4e4e4';
    ctx.beginPath(); ctx.moveTo(0, bottom + .5); ctx.lineTo(width, bottom + .5); ctx.stroke();
    const count = Math.min(high - low, Math.max(1, Math.floor(width / (mobile ? 85 : 120))));
    for (let i = 0; i <= count; i++) {
      const point = low + (count ? Math.round(i / count * (high - low)) : 0);
      ctx.textAlign = px(point) < 20 ? 'left' : px(point) > width - 20 ? 'right' : 'center';
      ctx.fillStyle = '#737373';
      ctx.fillText(dateLabel(data.d[point]), px(point), bottom + 16);
    }
    for (const { line, min, max, lane } of records) {
      const axis = line.axis || 0;
      let connected = false;
      ctx.strokeStyle = line.color;
      ctx.lineWidth = mobile ? 1.3 : 2;
      ctx.beginPath();
      for (let point = low; point <= high; point++) {
        const value = line.values[point];
        if (!Number.isFinite(value)) { connected = false; continue; }
        const x = px(point), y = py(value, axis);
        if (connected) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
        connected = true;
      }
      ctx.stroke();
      if (options.area && connected) {
        ctx.lineTo(px(high), 18); ctx.lineTo(px(low), 18); ctx.closePath();
        const gradient = ctx.createLinearGradient(0, 18, 0, bottom);
        gradient.addColorStop(0, 'rgba(0,0,0,.02)');
        gradient.addColorStop(1, 'rgba(0,0,0,.32)');
        ctx.fillStyle = gradient;
        ctx.fill();
      }
      for (const point of min === max ? [max] : [max, min]) {
        const x = px(point), y = py(line.values[point], axis);
        ctx.fillStyle = line.color;
        ctx.beginPath(); ctx.arc(x, y, 2.6, 0, Math.PI * 2); ctx.fill();
        const value = label(line.values[point], line);
        const offset = (options.grid ? lane * 10 : 0);
        const textY = clamp(point === max ? y - 6 - offset : y + 13 + offset, 12, bottom + 1);
        ctx.textAlign = 'left';
        const textWidth = ctx.measureText(value).width;
        const textX = clamp(x - textWidth / 2, 2, Math.max(2, width - textWidth - 2));
        ctx.fillStyle = '#fcfbf8';
        ctx.fillRect(textX - 1, textY - 9, textWidth + 2, 12);
        ctx.fillStyle = line.color;
        ctx.fillText(value, textX, textY);
      }
    }
    if (cursor) {
      const x = px(index);
      ctx.lineWidth = 1;
      ctx.strokeStyle = '#9a9a9a';
      ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(x, 18); ctx.lineTo(x, bottom);
      ctx.moveTo(0, cursor.y); ctx.lineTo(width, cursor.y); ctx.stroke();
      ctx.setLineDash([]);
      for (const { line } of records) {
        const value = line.values[index];
        if (!Number.isFinite(value)) continue;
        ctx.fillStyle = line.color;
        ctx.beginPath(); ctx.arc(x, py(value, line.axis || 0), 3.5, 0, Math.PI * 2); ctx.fill();
      }
    }
    const readout = [data.d[index], ...records.flatMap(({line}) => {
      const value = line.values[index];
      return Number.isFinite(value) ? [line.name + ' ' + label(value, line)] : [];
    })].join('　');
    if (reading.textContent !== readout) reading.textContent = readout;
  }
  function schedule() {
    if (frame) return;
    frame = requestAnimationFrame(() => { frame = 0; draw(); });
  }
  function scrub(x, y, buzz = false) {
    const next = indexAt(x);
    if (buzz && next !== index) navigator.vibrate?.(8);
    index = next;
    cursor = { y: clamp(y, 18, height - 36) };
    schedule();
  }
  function windowAt(nextLow, span) {
    const last = end - span;
    low = clamp(Math.round(nextLow), start, last);
    high = low + span;
    index = clamp(index, low, high);
    schedule();
  }
  function zoom(span, anchor, fraction) {
    zoomWidth = clamp(span, Math.min(1, end - start), end - start);
    const next = Math.round(zoomWidth);
    windowAt(anchor - next * fraction, next);
  }
  plot.addEventListener('pointerdown', event => {
    if (event.pointerType !== 'mouse' || event.button !== 0) return;
    plot.focus({ preventScroll: true });
    drag = { x: event.clientX, low };
    plot.setPointerCapture(event.pointerId);
    scrub(event.offsetX, event.offsetY);
  });
  plot.addEventListener('pointermove', event => {
    if (event.pointerType !== 'mouse') return;
    if (drag && high - low < end - start) windowAt(drag.low - (event.clientX - drag.x) / width * step(), high - low);
    scrub(event.offsetX, event.offsetY);
  });
  plot.addEventListener('lostpointercapture', () => { drag = null; });
  plot.addEventListener('pointerleave', () => { if (!touch) { cursor = null; schedule(); } });
  plot.addEventListener('keydown', event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight')) return;
    event.preventDefault();
    index = clamp(index + (event.key === 'ArrowLeft' ? -1 : 1), low, high);
    cursor = { y: height / 2 };
    schedule();
  });
  plot.addEventListener('wheel', event => {
    if (!event.ctrlKey || start === end) return;
    event.preventDefault();
    const fraction = clamp(event.offsetX / width, 0, 1);
    zoom(zoomWidth * Math.exp(clamp(event.deltaY, -100, 100) * .009), low + step() * fraction, fraction);
  }, { passive: false });
  const contact = finger => {
    const bounds = plot.getBoundingClientRect();
    return { x: finger.clientX - bounds.left, y: finger.clientY - bounds.top };
  };
  const pinch = fingers => {
    const a = contact(fingers[0]), b = contact(fingers[1]);
    return { fraction: clamp((a.x + b.x) / 2 / width, 0, 1), distance: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
  };
  plot.addEventListener('touchstart', event => {
    clearTimeout(timer);
    if (event.touches.length === 2) {
      const gesture = pinch(event.touches);
      touch = { ...gesture, anchor: low + step() * gesture.fraction, span: step() };
      cursor = null;
      return;
    }
    if (event.touches.length !== 1) return;
    touch = { ...contact(event.touches[0]), low };
    timer = setTimeout(() => {
      if (!touch) return;
      touch.mode = 'scrub';
      scrub(touch.x, touch.y, true);
    }, 260);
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
    if (!touch.mode && Math.max(Math.abs(dx), Math.abs(dy)) >= 8) {
      clearTimeout(timer);
      touch.mode = Math.abs(dx) > Math.abs(dy) ? 'pan' : 'scroll';
    }
    if (touch.mode !== 'pan' && touch.mode !== 'scrub') return;
    if (event.cancelable) event.preventDefault();
    if (touch.mode === 'pan' && high - low < end - start) windowAt(touch.low - dx * step() / width, high - low);
    else scrub(x, y, true);
  }, { passive: false });
  function release() {
    clearTimeout(timer);
    touch = null;
    cursor = null;
    schedule();
  }
  plot.addEventListener('touchend', release);
  plot.addEventListener('touchcancel', release);
  const resize = new ResizeObserver(measureAndDraw);
  resize.observe(plot);
  return { changeRange, measureAndDraw };
}

// ai coding: 折线接近视口才启用交互，导出时可同步初始化 2026/12/21: 09:32
function registerLine(id, lines, options = {}) {
  const host = document.getElementById(id);
  if (!host) return;
  let chart;
  function ensure() {
    if (!chart) {
      chart = mountLineChart(host, lines, options);
      if (chart) {
        chart.changeRange(rangeFirst, rangeLast);
        chart.measureAndDraw();
      }
    }
    return chart;
  }
  lineCharts.set(host, { ensure, refresh: () => chart?.changeRange(rangeFirst, rangeLast) });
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
], { grid: true });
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
registerLine('chartPosition', [{ name: '仓位', values: data.w, unit: '%', color: INK }], { padding: 10 });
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
  function renderDetail() {
    const value = activeMap()[selected];
    calDetail.replaceChildren(make('span', 'cal-detail-date', selected));
    const values = make('span', 'cal-detail-values');
    const amount = moneyVisible && value ? (value.amt > 0 ? '+' : '') + Math.round(value.amt).toLocaleString('zh-CN') + '元' : '—';
    values.append(make('span', value ? colorClass(value.amt) : '', amount), make('span', value ? colorClass(value.pct) : '', value ? formatRate(value.pct) : '—'));
    calDetail.append(values);
    calGrid.querySelectorAll('[data-date]').forEach(element => element.setAttribute('aria-pressed', String(!element.disabled && element.dataset.date === selected)));
  }
  function render() {
    calTitle.textContent = view === 'day' ? `${year}年${month + 1}月` : `${year}年`;
    calGrid.className = 'cal-grid ' + view;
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
    renderDetail();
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
    selectVisibleDate(); render();
  }
  // ai coding: 日历单指横滑翻月月视图翻年锁定方向保留纵向滚动并阻止滑动后的误点击 2026/11/06: 19:32
  let calendarSwipe = null;
  let suppressCalendarClickUntil = 0;
  calGrid.addEventListener('touchstart', event => {
    calendarSwipe = event.touches.length === 1 ? { x: event.touches[0].clientX, y: event.touches[0].clientY, dx: 0, direction: null } : null;
  }, { passive: true });
  calGrid.addEventListener('touchmove', event => {
    if (!calendarSwipe || event.touches.length !== 1) { calendarSwipe = null; return; }
    const dx = event.touches[0].clientX - calendarSwipe.x;
    const dy = event.touches[0].clientY - calendarSwipe.y;
    if (!calendarSwipe.direction && Math.max(Math.abs(dx), Math.abs(dy)) >= 8) {
      calendarSwipe.direction = Math.abs(dx) > Math.abs(dy) * 1.2 ? 'horizontal' : 'vertical';
    }
    calendarSwipe.dx = dx;
    if (calendarSwipe.direction === 'horizontal') {
      suppressCalendarClickUntil = Date.now() + 400;
      if (event.cancelable) event.preventDefault();
    }
  }, { passive: false });
  calGrid.addEventListener('touchend', event => {
    if (!calendarSwipe) return;
    const swipe = calendarSwipe;
    calendarSwipe = null;
    if (event.touches.length || swipe.direction !== 'horizontal') return;
    const dx = event.changedTouches[0] ? event.changedTouches[0].clientX - swipe.x : swipe.dx;
    if (Math.abs(dx) >= 48) navigate(dx < 0 ? 1 : -1);
  }, { passive: true });
  calGrid.addEventListener('touchcancel', () => { calendarSwipe = null; }, { passive: true });
  calGrid.addEventListener('click', event => {
    if (Date.now() < suppressCalendarClickUntil) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  calendarSection.querySelectorAll('.cal-btn').forEach(button => button.onclick = () => {
    view = button.dataset.view; selectVisibleDate(); render();
  });
  calendarSection.querySelectorAll('.cal-metric-btn').forEach(button => button.onclick = () => { metric = button.dataset.metric; render(); });
  calGrid.addEventListener('click', event => {
    const cell = event.target.closest('button[data-date]');
    if (cell && !cell.disabled) { selected = cell.dataset.date; renderDetail(); }
  });
  reset();
  if (moneyVisible || rangeFirst !== rawData.first || rangeLast !== rawData.last) render();
  updateCalendar = reason => {
    if (reason === 'range') {
      view = 'day';
      reset();
    }
    metric = moneyVisible ? 'amt' : 'pct';
    render();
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
    if (section.contains(host)) chart.ensure()?.measureAndDraw();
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
            f'<tr><td>{escaped(h.get("market") or "—")}</td><td class="name">{escaped(h["name"])}</td>'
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
            market_bars.append(f'<i class="segment" data-name="{name}" style="flex:{row["current"]};background:{color}"></i>')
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
        rows.append(f'<div class="rank-row"><span>{escaped(h["name"])}</span><div class="rank-plot">{line}</div>'
                    f'<span>{money_text(f"{h["pnl"] / 10000:+.2f}万" if h["pnl"] else "0.00万")}</span></div>')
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


# ai coding: 预绘默认曲线并在整页正文保留可直接使用的读数和图例 2026/12/21: 09:32
def line_preview(dates, values, title, label, color, padding=None, grid=False, area=False):
    points = [(i, value) for i, value in enumerate(values) if number(value)]
    reading = dates[-1]
    marks = ""
    if points:
        minimum = min(points, key=lambda point: point[1])
        maximum = max(points, key=lambda point: point[1])
        low, high = minimum[1], maximum[1]
        pad = padding or (high - low or abs(high) or 1) * .08
        segments, previous = [], -2
        for index, value in points:
            x = index * 400 / (len(values) - 1) if len(values) > 1 else 200
            y = 6 + (high + pad - value) / (high - low + 2 * pad) * 86
            segments.append(f'{"M" if index != previous + 1 else "L"}{x:.1f},{y:.1f}')
            previous = index
        marks = f'<path d="{"".join(segments)}" fill="none" stroke="{color}" vector-effect="non-scaling-stroke" stroke-width="1.4"/>'
        read_index = minimum[0] if area else len(values) - 1
        reading = dates[read_index]
        if number(values[read_index]):
            reading += f"　{label} {values[read_index]:.2f}%"
    if grid:
        marks = '<path d="M0 6H400M0 28H400M0 49H400M0 71H400M0 92H400" stroke="#eae8e4" vector-effect="non-scaling-stroke"/>' + marks
    legend = '' if area else f'<button type="button" aria-pressed="true" style="--line:{color}">{label}</button>'
    return (
        f'<div class="line-reading">{reading}</div><div class="line-legend">{legend}</div>'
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
                                                           "仓位率", "仓位", "#111111", padding=10)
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
