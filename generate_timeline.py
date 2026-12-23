#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""根据 config.json 生成买入到清仓时间线 SVG。"""

import json
import math
import os
from datetime import date
# ai coding: 使用十进制计算并四舍五入盈亏幅度 2026/12/17: 16:01
from decimal import Decimal, ROUND_HALF_UP
from html import escape

# ai coding: 为时间线资源增加内容哈希、原子写入和可选图像编码支持 2026/12/21: 09:29
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile

# ai coding: HTML 时间线按上海日期计算未清仓持有区间 2026/11/06: 18:24
from datetime import datetime
from zoneinfo import ZoneInfo


PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(PROJECT_DIR, "config.json")
TITLE = "买入到清仓时间线"
AS_OF_DATE = None
COLOR_BY_RETURN = True
# ai coding: 将股票名改为在线段中点上方居中显示 2026/10/09: 15:50
NAME_POSITION = "bar_center"
COLOR_SCALE_HALF = 0.6
COLORS = {
    "background": "#fbfbf8",
    "title": "#252525",
    "subtitle": "#626a73",
    "grid": "#ddd7ce",
    "line": "#2f9e67",
    "buy": "#3976af",
    "sell": "#d67b2c",
    "open": "#8b9096",
}


def parse_date(value):
    return date.fromisoformat(value) if value else None


def load_config(path=CONFIG_PATH):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def _lerp_color(start, end, amount):
    rgb = tuple(round(start[i] + (end[i] - start[i]) * amount) for i in range(3))
    return "#{:02x}{:02x}{:02x}".format(*rgb)


# ai coding: 兼容 SVG 导出也统一深红盈利深绿亏损零值灰色 2026/11/06: 18:31
def annualized_color(value, half):
    return "#9f2d36" if value > 0 else "#236449" if value < 0 else "#656565"


def compute_row(trade, settings, as_of):
    buy = parse_date(trade["buy_date"])
    sell = parse_date(trade.get("sell_date"))
    row = {"name": trade["name"], "buy": buy, "sell": sell, "open": sell is None}
    if sell:
        held_years = (sell - buy).days / 365.25
        annualized = trade.get("annualized")
        if annualized is None:
            annualized = (
                (1 + trade["profit"] / trade["buy_amount"]) ** (1 / held_years) - 1
                if held_years > 0
                else 0
            )
        row["annualized"] = annualized
        row["label"] = (
            f"{held_years:.2f}年｜利润{trade['profit']}万｜年化{annualized * 100:.0f}%"
            if settings["show_amount"]
            else f"{held_years:.2f}年｜年化{annualized * 100:.0f}%"
        )
    else:
        row["end_point"] = as_of
        # status = "已回本" if trade.get("broke_even") else "未回本"
        status = "～" if trade.get("broke_even") else "-～"
        row["label"] = (
            f"未清仓｜{status}｜仓位{trade['position_pct']}%"
            if settings["show_amount"] and trade.get("position_pct") is not None
            else f"未清仓｜{status}"
        )
    return row


def legend_svg(x_left, y_top, width, height, half, text_color):
    parts = ["<g>"]
    steps = 40
    span = half * 2.2
    for index in range(steps):
        start = index / steps
        end = (index + 1) / steps
        value = -span + ((start + end) / 2) * 2 * span
        x = x_left + start * width
        parts.append(
            f'<rect x="{x:.2f}" y="{y_top}" width="{(end - start) * width:.2f}" '
            f'height="{height}" fill="{annualized_color(value, half)}"/>'
        )
    for tick in (-100, -50, 0, 50, 100, 150):
        value = tick / 100
        if -span <= value <= span:
            x = x_left + (value + span) / (2 * span) * width
            parts.append(
                f'<line x1="{x:.2f}" y1="{y_top}" x2="{x:.2f}" y2="{y_top + height}" '
                'stroke="#fff" stroke-width="1" opacity=".6"/>'
            )
            parts.append(
                f'<text x="{x:.2f}" y="{y_top + height + 16}" font-size="11" '
                f'fill="{text_color}" text-anchor="middle">{tick}%</text>'
            )
    parts.append(
        f'<text x="{x_left}" y="{y_top - 6}" font-size="11" '
        f'fill="{text_color}">年化收益率</text></g>'
    )
    return "".join(parts)


def build_svg(config):
    settings = config.get("timeline", {})
    trades = settings.get("trades", [])
    if not trades:
        return ""
    as_of = parse_date(AS_OF_DATE) or date.today()
    rows = [compute_row(trade, settings, as_of) for trade in trades]
    colors = COLORS
    layout = settings["layout"]
    name_position = NAME_POSITION
    plot_start = (
        layout["plot_x_start_left"]
        if name_position == "left"
        else layout["plot_x_start_bar_center"]
    )
    plot_end = layout["plot_x_end"]

    all_dates = []
    for row in rows:
        all_dates.extend([row["buy"], row["sell"] or row["end_point"]])
    min_year = min(value.year for value in all_dates)
    max_year = max(value.year for value in all_dates) + 1
    date_start = date(min_year, 1, 1)
    date_end = date(max_year, 1, 1)
    pixels_per_day = (plot_end - plot_start) / (date_end - date_start).days

    def x_of(value):
        return plot_start + (value - date_start).days * pixels_per_day

    height = layout["row_start_y"] + layout["row_height"] * len(rows) + 70
    width = plot_end + 220
    title = escape(TITLE)
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{title}">',
        f'<rect width="100%" height="100%" fill="{colors["background"]}"/>',
        '<style>text{font-family:"Inter","Noto Sans SC","PingFang SC",'
        '"Microsoft YaHei",Arial,sans-serif;}</style>',
        f'<text x="{layout["left_margin"]}" y="58" font-size="28" font-weight="700" '
        f'fill="{colors["title"]}">{title}</text>',
    ]
    if COLOR_BY_RETURN:
        subtitle = (
            f"蓝点：买入；橙点：清仓；灰线：未清仓，截至 {as_of.isoformat()}；"
            "柱色：年化收益率（红高绿低）。"
        )
        svg.append(
            legend_svg(
                width - 260,
                40,
                220,
                12,
                COLOR_SCALE_HALF,
                colors["subtitle"],
            )
        )
    else:
        subtitle = f"蓝点：买入；橙点：清仓；灰线：未清仓，截至 {as_of.isoformat()}。"
    svg.append(
        f'<text x="{layout["left_margin"]}" y="88" font-size="15" '
        f'fill="{colors["subtitle"]}">{escape(subtitle)}</text>'
    )

    for year in range(min_year, max_year + 1):
        x = x_of(date(year, 1, 1))
        svg.extend(
            [
                f'<line x1="{x:.2f}" y1="115" x2="{x:.2f}" y2="{height - 45}" '
                f'stroke="{colors["grid"]}" opacity=".65" stroke-dasharray="3 5"/>',
                f'<text x="{x:.2f}" y="{height - 20}" font-size="13" '
                f'fill="{colors["subtitle"]}" text-anchor="middle">{year}</text>',
            ]
        )

    row_y = layout["row_start_y"]
    for row in rows:
        if name_position == "left":
            svg.append(
                f'<text x="{layout["left_margin"]}" y="{row_y + 5}" font-size="16" '
                f'font-weight="700" fill="{colors["title"]}">{escape(row["name"])}</text>'
            )
        x_buy = x_of(row["buy"])
        x_end = x_of(row["sell"] or row["end_point"])
        if row["open"]:
            svg.extend(
                [
                    f'<line x1="{x_buy:.2f}" y1="{row_y}" x2="{x_end:.2f}" y2="{row_y}" '
                    f'stroke="{colors["open"]}" stroke-width="9" opacity=".9"/>',
                    f'<polygon points="{x_end:.2f},{row_y - 8} {x_end - 7.6:.2f},{row_y + 6} '
                    f'{x_end + 7.6:.2f},{row_y + 6}" fill="{colors["open"]}" '
                    'stroke="#fff" stroke-width="2"/>',
                ]
            )
        else:
            bar_color = (
                annualized_color(row["annualized"], COLOR_SCALE_HALF)
                if COLOR_BY_RETURN
                else colors["line"]
            )
            svg.extend(
                [
                    f'<line x1="{x_buy:.2f}" y1="{row_y}" x2="{x_end:.2f}" y2="{row_y}" '
                    f'stroke="{bar_color}" stroke-width="9" opacity=".95"/>',
                    f'<circle cx="{x_end:.2f}" cy="{row_y}" r="8" fill="{colors["sell"]}" '
                    'stroke="#fff" stroke-width="2"/>',
                ]
            )
        svg.append(
            f'<circle cx="{x_buy:.2f}" cy="{row_y}" r="8" fill="{colors["buy"]}" '
            'stroke="#fff" stroke-width="2"/>'
        )
        if name_position == "bar_center":
            svg.append(
                f'<text x="{(x_buy + x_end) / 2:.2f}" y="{row_y - 14}" font-size="15" '
                f'font-weight="700" fill="{colors["title"]}" text-anchor="middle">'
                f'{escape(row["name"])}</text>'
            )
        # ai coding: SVG 导出的盈亏年化文字也与对应线段使用统一深红深绿 2026/11/06: 18:31
        label_color = annualized_color(row["annualized"], COLOR_SCALE_HALF) if not row["open"] else colors["subtitle"]
        label_x = min(x_end + layout["right_label_pad"], width - 260)
        svg.append(
            f'<text x="{label_x:.2f}" y="{row_y + 5}" font-size="14" '
            f'fill="{label_color}">{escape(row["label"])}</text>'
        )
        row_y += layout["row_height"]
    svg.append("</svg>")
    return "\n".join(svg)


def generate_timeline_svg(config=None, write_file=True):
    config = config or load_config()
    svg = build_svg(config)
    if svg and write_file:
        filename = os.path.basename(config["timeline"].get("output_file", "timeline.svg"))
        with open(os.path.join(PROJECT_DIR, filename), "w", encoding="utf-8") as file:
            file.write(svg)
    return svg


# ai coding: 原子更新生成资源并清理本模块拥有的旧哈希文件 2026/12/21: 09:29
def write_asset(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp_path = Path(file.name)
        try:
            file.write(data)
            file.close()
            temp_path.chmod(0o644)
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def clean_assets(directory, pattern, active):
    if directory.is_dir():
        for path in directory.iterdir():
            if re.fullmatch(pattern, path.name) and path.name not in active:
                path.unlink(missing_ok=True)


# ai coding: 生成可缓存的 WebP 缩略图与高清图并复用已编码资源 2026/12/21: 09:29
PICTURE_NAME = r"trade-[0-9a-f]{16}(?:-thumb)?\.webp"


def trade_picture_source(picture, asset_dir):
    if not isinstance(picture, str) or not picture.strip():
        return None
    path = Path(PROJECT_DIR) / os.path.expanduser(picture)
    try:
        image_data = path.read_bytes()
    except (OSError, ValueError):
        return None
    if not image_data:
        return None
    digest = sha256(b"webp:240q75:1600q78:v1\0" + image_data).hexdigest()[:16]
    full = asset_dir / f"trade-{digest}.webp"
    thumb = asset_dir / f"trade-{digest}-thumb.webp"
    pending = [(target, size, quality) for target, size, quality in
               ((full, 1600, 78), (thumb, 240, 75)) if not target.is_file()]
    if pending:
        try:
            from PIL import Image, ImageOps
        except ImportError:
            # ai coding: 无 Pillow 时使用 FFmpeg 缩放和 cwebp 编码，兼容未编入 libwebp 的 FFmpeg 2026/12/21: 09:37
            ffmpeg, cwebp = shutil.which("ffmpeg"), shutil.which("cwebp")
            if not ffmpeg or not cwebp:
                raise RuntimeError("生成交易图需要支持 WebP 的 Pillow，或 ffmpeg 与 cwebp") from None
            for target, size, quality in pending:
                scale = f"scale='min({size},iw)':'min({size},ih)':force_original_aspect_ratio=decrease"
                resized = subprocess.run(
                    [ffmpeg, "-v", "error", "-i", str(path), "-vf", scale, "-frames:v", "1",
                     "-c:v", "png", "-f", "image2pipe", "pipe:1"], capture_output=True,
                )
                if resized.returncode or not resized.stdout:
                    return None
                result = subprocess.run(
                    [cwebp, "-quiet", "-q", str(quality), "-o", "-", "--", "-"],
                    input=resized.stdout, capture_output=True,
                )
                if result.returncode or not result.stdout:
                    return None
                write_asset(target, result.stdout)
        else:
            try:
                with Image.open(BytesIO(image_data)) as source:
                    image = ImageOps.exif_transpose(source)
                    image = image.convert("RGBA" if "A" in image.getbands() or
                                          "transparency" in image.info else "RGB")
                    for target, size, quality in pending:
                        resized = image.copy()
                        resized.thumbnail((size, size), Image.Resampling.LANCZOS)
                        output = BytesIO()
                        resized.save(output, "WEBP", quality=quality, method=4)
                        write_asset(target, output.getvalue())
            except (OSError, ValueError, Image.DecompressionBombError):
                return None
    return {"thumb": thumb.name, "full": full.name}


# ai coding: 时间线生成时收集当前报告引用的交易图文件 2026/12/21: 09:29
def generate_timeline_html(config, asset_dir=None, active_assets=None):
    if asset_dir is None:
        asset_dir = Path(PROJECT_DIR) / "public" / "img"
    settings = config.get("timeline", {})
    trades = settings.get("trades", [])
    if not trades:
        return ""
    as_of = parse_date(AS_OF_DATE) or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    computed = [compute_row(trade, settings, as_of) for trade in trades]
    min_year = min(row["buy"].year for row in computed)
    max_year = max((row["sell"] or as_of).year for row in computed) + 1
    # ai coding: 分别读取桌面和移动端同屏年数并保留旧的共用年数和像素设置 2026/11/23: 17:11
    year_count = max_year - min_year
    years_per_view = settings.get("years_per_view")
    if isinstance(years_per_view, dict):
        desktop_years = years_per_view.get("desktop")
        mobile_years = years_per_view.get("mobile")
    else:
        desktop_years = mobile_years = years_per_view
    if type(desktop_years) is not int or desktop_years < 1:
        desktop_years = 4
    if type(mobile_years) is not int or mobile_years < 1:
        mobile_years = desktop_years
    width_style = (
        f"--ht-year-count:{year_count};"
        f"--ht-desktop-years:{desktop_years};--ht-mobile-years:{mobile_years}"
    )
    year_width = settings.get("year_width")
    if (
        "years_per_view" not in settings
        and isinstance(year_width, (int, float))
        and not isinstance(year_width, bool)
        and year_width > 0
        and math.isfinite(year_width)
    ):
        width_style = f"--ht-time-width:{year_count * year_width:g}px"

    rows, html = [], [
        f'<div id="holdingTimeline" class="holding-timeline" style="{width_style}">',
        '<div class="ht-scroll"><div class="ht-canvas">',
        '<div class="ht-axis">',
    ]

    def year_position(value):
        year_start = date(value.year, 1, 1)
        year_end = date(value.year + 1, 1, 1)
        return value.year - min_year + (value - year_start).days / (year_end - year_start).days

    for year in range(min_year, max_year + 1):
        left = (year - min_year) / year_count * 100
        html.append(f'<span style="left:{left:.4f}%">{year}</span>')
    html.append('</div><div class="ht-lanes">')
    for index, (trade, row) in enumerate(zip(trades, computed)):
        endpoint = row["sell"] or as_of
        # ai coding: 起止点按自然年内比例定位保证闰年与平年每年显示同等宽度 2026/11/06: 19:51
        left = year_position(row["buy"]) / year_count * 100
        width = (year_position(endpoint) - year_position(row["buy"])) / year_count * 100
        profit = trade.get("profit", 0)
        tone = "neutral" if row["open"] or profit == 0 else "profit" if profit > 0 else "loss"
        annual = row.get("annualized")
        # ai coding: 时间线利润独立包裹供金额开关隐藏持有时间和年化百分比保留 2026/11/07: 14:12
        years = f'{(endpoint - row["buy"]).days / 365.25:.2f}年'
        parts = row["label"].split("｜")
        if row["open"]:
            parts = [years] + parts
        numeric_html = "".join(
            (f'<span class="money-value">{escape((" / " if index else "") + part.replace("利润", "").replace("年化", ""))}</span>'
             if part.startswith("利润") else escape((" / " if index else "") + part.replace("年化", "")))
            for index, part in enumerate(parts)
        )
        name = escape(row["name"])
        interval = f'{row["buy"].isoformat()} → {endpoint.isoformat()}'
        # ai coding: 为标的详情汇总投入资金、按利润计算的盈亏幅度以及回撤和仓位 2026/12/17: 16:01
        buy_amount = trade.get("buy_amount")
        trade_profit = trade.get("profit")
        extra_metrics = {}
        if settings["show_amount"] and buy_amount is not None:
            extra_metrics["投入资金"] = f"{buy_amount}万"
        if not row["open"] and trade_profit is not None and buy_amount is not None and buy_amount > 0:
            rate = Decimal(str(trade_profit)) * 100 / Decimal(str(buy_amount))
            rate = rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            extra_metrics["盈亏幅度"] = f"{rate:+.2f}%" if rate else "0.00%"
        extra_metrics.update({
            label: f"{trade[key]:{format_spec}}%"
            for key, label, format_spec in (
                ("average_drawdown", "平均回撤", ".2f"),
                ("max_drawdown", "最大回撤", ".2f"),
                ("max_position", "最大仓位", "g"),
            )
            if trade.get(key) is not None
        })
        # ai coding: 为详情提供年化收益率、缩略图和按需加载的大图文件名 2026/12/21: 09:29
        picture = trade_picture_source(trade.get("bspic"), asset_dir)
        if picture and active_assets is not None:
            active_assets.update(picture.values())
        rows.append({"name": row["name"], "interval": interval,
                     "parts": row["label"].split("｜"), "open": row["open"],
                     "tone": tone, "years": years, "annualized": annual,
                     "extraMetrics": extra_metrics, "picture": picture})
        public_parts = [p for p in row["label"].split("｜") if not p.startswith("利润") and not p.startswith("仓位")]
        aria_public = escape(f'{row["name"]} {interval} {"｜".join(public_parts)}', quote=True)
        aria_private = escape(f'{row["name"]} {interval} {row["label"]}', quote=True)
        html.append(
            f'<button type="button" class="ht-row ht-{tone}" data-holding="{index}" '
            f'aria-pressed="{str(index == 0).lower()}" aria-label="{aria_public}" '
            f'data-aria-public="{aria_public}" data-aria-private="{aria_private}" '
            f'style="--ht-start:{left:.4f}%;--ht-span:{width:.4f}%">'
            f'<span class="ht-name">{name}</span><span class="ht-track">'
            f'<i class="ht-line {"ht-open" if row["open"] else ""}"></i>'
            f'<span class="ht-annual">{numeric_html}</span></span></button>'
        )
    # ai coding: 在时间线详情后加入复用的交易图放大弹窗 2026/12/17: 16:13
    html.append(
        '</div></div></div>'
        '<input class="ht-scrollbar" type="range" min="0" step="any" value="0" aria-label="时间线横向滚动" hidden>'
        '<div class="ht-detail" aria-live="polite"></div>'
    )
    if any(row["picture"] for row in rows):
        html.append(
            '<dialog class="ht-picture-dialog" aria-label="买卖交易图">'
            '<form method="dialog"><button type="submit" aria-label="关闭买卖交易图" autofocus>×</button></form>'
            '<img alt=""></dialog>'
        )
    html.append('</div>')
    # ai coding: 紧凑序列化时间线读数和资源文件名 2026/12/21: 09:29
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    html.append(f'<script type="application/json" id="holdingTimelineData">{payload}</script>')
    html.append(r'''<script>
// ai coding: 点击标的更新底部完整配置数据并让收益数值沿用对应线段颜色 2026/11/06: 18:24
(() => {
  const root = document.getElementById('holdingTimeline');
  const rows = JSON.parse(document.getElementById('holdingTimelineData').textContent);
  const detail = root.querySelector('.ht-detail');
  // ai coding: 允许点击弹窗外侧关闭交易图 2026/12/17: 16:13
  const pictureDialog = root.querySelector('.ht-picture-dialog');
  pictureDialog?.addEventListener('click', event => {
    if (event.target === pictureDialog) pictureDialog.close();
  });
  // ai coding: 将年化百分比统一格式化为两位有效数字 2026/12/17: 16:08
  const annualFormat = new Intl.NumberFormat('zh-CN', {
    style: 'percent', minimumSignificantDigits: 2, maximumSignificantDigits: 2, useGrouping: false,
  });
  // ai coding: 预览图片按视口或导出需求加载，切换标的时丢弃旧缩略图 2026/12/21: 09:36
  let previewReady = !('IntersectionObserver' in window);
  let thumbnail = null;
  root.addEventListener('timelineexport', () => {
    const image = detail.querySelector('.ht-picture-preview img');
    if (image) {
      image.loading = 'eager';
      thumbnail?.();
    }
  });
  if (!previewReady) {
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      previewReady = true;
      thumbnail?.();
      observer.disconnect();
    }, { rootMargin: '160px' });
    observer.observe(detail);
  }
  let initialized = false;
  function select(index, animate = false) {
    thumbnail = null;
    const row = rows[index];
    root.querySelectorAll('.ht-row').forEach(button => {
      button.setAttribute('aria-pressed', String(Number(button.dataset.holding) === index));
    });
    detail.replaceChildren();
    const header = document.createElement('div');
    header.className = 'ht-detail-head';
    const name = document.createElement('b');
    name.textContent = row.name;
    const dates = document.createElement('span');
    dates.textContent = row.interval;
    // ai coding: 按指定顺序展示八项指标，年化取两位有效数字，未清仓状态在标题显示 2026/12/17: 16:08
    header.append(name, dates);
    // ai coding: 时间线接近视口后加载当前缩略图，打开弹窗时才请求高清图 2026/12/21: 09:29
    if (row.picture) {
      const preview = document.createElement('button');
      preview.type = 'button';
      preview.className = 'ht-picture-preview';
      preview.setAttribute('aria-label', '放大' + row.name + '买卖交易图');
      const image = document.createElement('img');
      image.alt = '';
      image.addEventListener('error', () => preview.remove(), { once: true });
      image.loading = 'lazy';
      image.decoding = 'async';
      thumbnail = () => {
        if (!image.hasAttribute('src')) image.src = portfolioAssetUrl('img/' + row.picture.thumb);
      };
      if (previewReady) thumbnail();
      preview.append(image);
      preview.addEventListener('click', () => {
        const fullImage = pictureDialog.querySelector('img');
        fullImage.alt = row.name + '买卖交易图';
        fullImage.src = portfolioAssetUrl('img/' + row.picture.full);
        pictureDialog.showModal();
      });
      header.append(preview);
    }
    if (row.open) {
      const status = document.createElement('span');
      status.textContent = row.parts.join(' · ');
      header.append(status);
    }
    const metrics = document.createElement('div');
    metrics.className = 'ht-metrics';
    const showMoney = document.body.dataset.moneyVisible === 'true';
    const profit = row.parts.find(part => part.startsWith('利润'))?.slice(2);
    const annual = row.annualized == null ? null : annualFormat.format(row.annualized);
    const values = [
      ['持有', row.years],
      ['投入资金', showMoney ? row.extraMetrics['投入资金'] : null],
      ['利润', showMoney ? profit : null],
      ['盈亏幅度', row.extraMetrics['盈亏幅度']],
      ['平均回撤', row.extraMetrics['平均回撤']],
      ['最大回撤', row.extraMetrics['最大回撤']],
      ['最大仓位', row.extraMetrics['最大仓位']],
      ['年化', annual],
    ];
    for (const [labelText, valueText] of values) {
      const metric = document.createElement('div');
      metric.className = 'ht-metric';
      const label = document.createElement('span');
      label.textContent = labelText;
      const value = document.createElement('strong');
      value.textContent = valueText ?? '—';
      if (valueText != null && ['利润', '盈亏幅度', '年化'].includes(labelText)) value.className = 'ht-' + row.tone;
      metric.append(label, value);
      metrics.append(metric);
    }
    detail.append(header, metrics);
    if (animate && initialized && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      detail.classList.remove('is-entering');
      void detail.offsetWidth;
      detail.classList.add('is-entering');
    }
  }
  root.addEventListener('click', event => {
    const button = event.target.closest('.ht-row');
    if (button) select(Number(button.dataset.holding), true);
  });
  select(0, false);
  initialized = true;
  if (typeof applyTickerLinkage === 'function') applyTickerLinkage();
  const syncAriaLabels = () => {
    const showMoney = document.body.dataset.moneyVisible === 'true';
    root.querySelectorAll('.ht-row').forEach(button => {
      const label = showMoney ? button.dataset.ariaPrivate : button.dataset.ariaPublic;
      if (label) button.setAttribute('aria-label', label);
    });
  };
  syncAriaLabels();
  // ai coding: 金额开关切换时重绘当前选中标的利润读数并同步无障碍标签 2026/12/23: 16:46
  document.addEventListener('moneyvisibilitychange', () => {
    syncAriaLabels();
    const current = root.querySelector('.ht-row[aria-pressed="true"]');
    select(current ? Number(current.dataset.holding) : 0);
  });
  // ai coding: 双向同步时间线横向滚动和底部可拖动的滑块 2026/11/23: 17:08
  const scroller = root.querySelector('.ht-scroll');
  const scrollbar = root.querySelector('.ht-scrollbar');
  scrollbar.addEventListener('input', () => { scroller.scrollLeft = scrollbar.valueAsNumber; });
  scroller.addEventListener('scroll', () => { scrollbar.valueAsNumber = scroller.scrollLeft; }, { passive: true });

  // ai coding: 批量读取轨道和标签尺寸后统一写入位置，避免反复回流 2026/12/21: 09:29
  const updateLayout = () => {
    const labels = Array.from(root.querySelectorAll('.ht-row'), button => {
      const track = button.querySelector('.ht-track');
      const label = button.querySelector('.ht-annual');
      const width = track.clientWidth;
      const endpoint = (parseFloat(button.style.getPropertyValue('--ht-start')) + parseFloat(button.style.getPropertyValue('--ht-span'))) / 100 * width;
      return [label, Math.max(0, endpoint - label.offsetWidth)];
    });
    const viewportWidth = scroller.clientWidth;
    const contentWidth = scroller.scrollWidth;
    const scrollLeft = scroller.scrollLeft;
    labels.forEach(([label, left]) => {
      label.style.transform = 'none';
      label.style.left = left + 'px';
    });
    scrollbar.hidden = contentWidth <= viewportWidth;
    scrollbar.max = contentWidth - viewportWidth;
    scrollbar.valueAsNumber = scrollLeft;
    if (!scrollbar.hidden) {
      const thumbWidth = Math.max(24, viewportWidth * viewportWidth / contentWidth);
      scrollbar.style.setProperty('--ht-scroll-thumb', thumbWidth + 'px');
    }
  };
  document.addEventListener('moneyvisibilitychange', updateLayout);
  const resizeObserver = new ResizeObserver(updateLayout);
  resizeObserver.observe(scroller);
  resizeObserver.observe(scroller.querySelector('.ht-canvas'));
})();
</script>''')
    return "\n".join(html)


def main():
    config = load_config()
    svg = generate_timeline_svg(config)
    if not svg:
        raise SystemExit("config.json 中没有配置 timeline.trades")
    print(f"[OK] 已生成: {config['timeline'].get('output_file', 'timeline.svg')}")


if __name__ == "__main__":
    main()
