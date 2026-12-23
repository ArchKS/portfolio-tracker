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
const cell = make('button', 'cal-cell');
cell.type = 'button';
cell.dataset.date = date;
cell.disabled = !value;
cell.append(make('span', 'day-num', label));
if (value) {
const text = metric === 'amt' ? formatCalendarAmount(value.amt) : formatRate(value.pct, 1);
cell.append(make('span', 'day-value ' + colorClass(value[metric]), text));
}
cell.setAttribute('aria-label', date + (value ? (moneyVisible ? `，盈亏${value.amt}元` : '') + `，收益率${formatRate(value.pct)}` : '，无记录'));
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