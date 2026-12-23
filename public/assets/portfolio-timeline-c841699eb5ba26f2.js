(() => {
const root = document.getElementById('holdingTimeline');
const rows = JSON.parse(document.getElementById('holdingTimelineData').textContent);
const detail = root.querySelector('.ht-detail');
const pictureDialog = root.querySelector('.ht-picture-dialog');
pictureDialog?.addEventListener('click', event => {
if (event.target === pictureDialog) pictureDialog.close();
});
const annualFormat = new Intl.NumberFormat('zh-CN', {
style: 'percent', minimumSignificantDigits: 2, maximumSignificantDigits: 2, useGrouping: false,
});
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
header.append(name, dates);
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
document.addEventListener('moneyvisibilitychange', () => {
syncAriaLabels();
const current = root.querySelector('.ht-row[aria-pressed="true"]');
select(current ? Number(current.dataset.holding) : 0);
});
const scroller = root.querySelector('.ht-scroll');
const scrollbar = root.querySelector('.ht-scrollbar');
scrollbar.addEventListener('input', () => { scroller.scrollLeft = scrollbar.valueAsNumber; });
scroller.addEventListener('scroll', () => { scrollbar.valueAsNumber = scroller.scrollLeft; }, { passive: true });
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