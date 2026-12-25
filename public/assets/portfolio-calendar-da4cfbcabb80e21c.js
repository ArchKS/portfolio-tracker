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
const formatRate = (value, precision = 2) => value == null ? '—' : (value > 0 ? '+' : '') + value.toFixed(precision) + '%';
const make = (tag, className, text) => {
const element = document.createElement(tag);
if (className) element.className = className;
if (text !== undefined) element.textContent = text;
return element;
};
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