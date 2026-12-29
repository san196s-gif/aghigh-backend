// Anti-clutter operations shell: one layout, role-scoped navigation from the backend, <=4 KPIs, one primary CTA per card.
const TOKEN_KEY = 'aghighgold.ops.token';
const DENSITY_KEY = 'aghighgold.ops.density';

const SECTION_TITLES = {
  catalog: 'کاتالوگ',
  orders: 'سفارش‌ها',
  inventory: 'انبار و گردش',
  trade_pricing: 'قیمت همکاری',
  geo: 'نقشه و شبکه',
  sales_analytics: 'تحلیل فروش',
  financial_analytics: 'تحلیل مالی و وزنی',
  crm: 'ارتباط با مشتری',
  support: 'پشتیبانی',
  marketing: 'بازاریابی',
  content: 'محتوا',
  approvals: 'تأییدهای چندمرحله‌ای',
  audit: 'گزارش ممیزی',
  users: 'کاربران',
  api_keys: 'کلیدهای API',
  backup: 'پشتیبان‌گیری',
  settings: 'تنظیمات',
  virtual_try_on: 'پروتز مجازی',
  catalog_shares: 'کاتالوگ‌های اشتراکی',
  product_management: 'مدیریت محصولات (توسعه‌دهنده)',
  roles: 'نقش‌ها',
  roles_management: 'نقش‌ها',
};

const FAMILY_TITLES = {
  customer: 'مشتری', retail: 'خرده‌فروشی', agent: 'نمایندگی', wholesale: 'عمده‌فروشی', factory: 'کارخانه',
  finance: 'مالی', marketing: 'بازاریابی', crm: 'ارتباط با مشتری', technology: 'فناوری', executive: 'مدیریتی',
};

const app = document.getElementById('ops-app');
const loginView = app.querySelector('[data-login-view]');
const shellView = app.querySelector('[data-shell-view]');
const loginForm = app.querySelector('[data-login-form]');
const loginError = app.querySelector('[data-login-error]');
const kpiStrip = app.querySelector('[data-kpi-strip]');
const navEl = app.querySelector('[data-nav]');
const panelTitle = app.querySelector('[data-panel-title]');
const panelBody = app.querySelector('[data-panel-body]');
const statusEl = app.querySelector('[data-ops-status]');
const densityBtn = app.querySelector('[data-density-toggle]');
const groupByEl = app.querySelector('[data-group-by]');
const advancedDrawer = app.querySelector('[data-advanced-drawer]');

let token = sessionStorage.getItem(TOKEN_KEY) || '';
let currentUser = null;
let portal = null;
let activeSection = null;

function setState(state) { app.dataset.state = state; }

function persistToken(value) {
  token = value || '';
  if (token) sessionStorage.setItem(TOKEN_KEY, token);
  else sessionStorage.removeItem(TOKEN_KEY);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (options.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  const res = await fetch(path, { ...options, headers });
  let body = null;
  try { body = await res.json(); } catch { /* ignore */ }
  if (!res.ok) {
    const err = new Error((body && body.message) || `HTTP ${res.status}`);
    err.status = res.status;
    err.code = body && body.code;
    throw err;
  }
  return body;
}

function showLogin(message = '') {
  setState('login');
  shellView.hidden = true;
  loginView.hidden = false;
  loginError.hidden = !message;
  loginError.textContent = message;
}

function showShell() {
  setState('ready');
  loginView.hidden = true;
  shellView.hidden = false;
}

function renderKpis(portalData) {
  kpiStrip.innerHTML = '';
  (portalData.kpis || []).slice(0, 4).forEach((kpi) => {
    const card = document.createElement('article');
    card.className = 'kpi-card';
    card.dataset.kpi = kpi.key;
    const label = document.createElement('span');
    label.className = 'kpi-card__label';
    label.textContent = kpi.label;
    const value = document.createElement('strong');
    value.className = 'kpi-card__value';
    value.textContent = String(kpi.value);
    card.append(label, value);
    kpiStrip.append(card);
  });
  if (!(portalData.kpis || []).length) {
    const empty = document.createElement('p');
    empty.className = 'ops-empty';
    empty.textContent = 'شاخص عددی برای این نقش ثبت نشده است.';
    kpiStrip.append(empty);
  }
}

function renderNav(portalData) {
  navEl.innerHTML = '';
  (portalData.sections || []).forEach((section) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'ops-nav__item';
    btn.dataset.navItem = section;
    btn.textContent = SECTION_TITLES[section] || section;
    btn.addEventListener('click', () => openSection(section));
    navEl.append(btn);
  });
}

function table(headers, rows) {
  const wrap = document.createElement('div');
  wrap.className = 'ops-table-wrap';
  const el = document.createElement('table');
  el.className = 'ops-table';
  if (localStorage.getItem(DENSITY_KEY) === '1') el.classList.add('is-dense');
  const thead = document.createElement('thead');
  const hr = document.createElement('tr');
  headers.forEach((h) => { const th = document.createElement('th'); th.textContent = h; hr.append(th); });
  thead.append(hr);
  const tbody = document.createElement('tbody');
  rows.forEach((row) => {
    const tr = document.createElement('tr');
    row.forEach((cell) => { const td = document.createElement('td'); td.textContent = cell === null || cell === undefined ? '—' : String(cell); tr.append(td); });
    tbody.append(tr);
  });
  el.append(thead, tbody);
  wrap.append(el);
  return wrap;
}

function emptyState(text) {
  const p = document.createElement('p');
  p.className = 'ops-empty';
  p.textContent = text;
  return p;
}

async function loadSection(section) {
  const groupBy = groupByEl.value || 'sku';
  switch (section) {
    case 'orders': {
      const data = await api('/api/v1/commerce/orders');
      return { headers: ['کد', 'نوع', 'وضعیت', 'مبلغ (تومان)', 'مسیر'], rows: data.orders.map((o) => [o.code, o.orderType, o.status, o.totalIRT, (o.routeChain || []).map((s) => `${s.stage}:${s.status}`).join(' ← ')]) };
    }
    case 'inventory': {
      const data = await api('/api/v1/commerce/inventory');
      const rows = [];
      data.products.forEach((p) => Object.entries(p.balances).forEach(([branch, qty]) => rows.push([p.productId, branch, qty])));
      return { headers: ['کد محصول', 'شعبه', 'موجودی'], rows };
    }
    case 'catalog': {
      const data = await api('/api/v1/public/products?page_size=50');
      return { headers: ['نام', 'کد', 'وزن (گرم)', 'مجموعه', 'وضعیت داده'], rows: data.items.map((p) => [p.name, p.code, p.weightG, p.collection, p.hasDataIssue ? 'ناقص' : 'کامل']) };
    }
    case 'support':
    case 'crm': {
      const data = await api('/api/v1/crm/tickets');
      return { headers: ['شناسه', 'موضوع', 'وضعیت', 'اولویت'], rows: data.tickets.map((t) => [t.id, t.subject, t.status, t.priority]) };
    }
    case 'geo': {
      const data = await api('/api/v1/enterprise/geo/summary');
      return { headers: ['شاخص', 'مقدار'], rows: [['تعداد نقاط', data.totalNodes], ['ترکیب', JSON.stringify(data.byKind)], ['بدون مختصات', data.nodesMissingCoordinates.join('، ') || '—']] };
    }
    case 'sales_analytics': {
      const data = await api(`/api/v1/enterprise/analytics/sales?group_by=${encodeURIComponent(groupBy)}`);
      if (!data.dataAvailable) return { html: emptyState(`تاریخچه سفارش واقعی وجود ندارد (${data.reason || 'NO_DATA'}).`) };
      const headers = ['گروه', 'سفارش', 'تعداد'];
      if (data.includesWeightAndValue) headers.push('وزن (گرم)', 'ارزش (تومان)');
      const rows = data.groups.map((g) => {
        const row = [g.key, g.orders, g.quantity];
        if (data.includesWeightAndValue) row.push(g.weightG, g.valueIRT);
        return row;
      });
      const wrap = document.createElement('div');
      wrap.append(table(headers, rows));
      if (!data.includesWeightAndValue) wrap.append(emptyState('وزن و ارزش مالی برای این نقش حذف شده است.'));
      return { node: wrap };
    }
    case 'financial_analytics': {
      const data = await api('/api/v1/enterprise/analytics/financial');
      if (!data.dataAvailable) return { html: emptyState(`تاریخچه سفارش واقعی وجود ندارد (${data.reason || 'NO_DATA'}).`) };
      return { headers: ['شاخص', 'مقدار'], rows: [['تعداد سفارش', data.orderCount], ['ارزش کل (تومان)', data.totalValueIRT], ['وزن کل (گرم)', data.totalWeightG]] };
    }
    case 'approvals': {
      const data = await api('/api/v1/admin/approvals');
      return { headers: ['شناسه', 'نوع', 'وضعیت', 'مرحله'], rows: data.approvals.map((a) => [a.id, a.kind, a.status, `${a.currentStep + 1}/${a.steps.length}`]) };
    }
    case 'audit': {
      const data = await api('/api/v1/admin/audit?limit=20');
      return { headers: ['شناسه', 'عملیات', 'منبع', 'نقش'], rows: data.entries.map((e) => [e.id, e.action, e.resource, e.actorRole || '—']) };
    }
    case 'api_keys': {
      const data = await api('/api/v1/enterprise/api-keys');
      return { headers: ['نام', 'پیشوند', 'سهمیه در دقیقه', 'فعال'], rows: data.keys.map((k) => [k.name, k.prefix, k.quotaPerMinute, k.enabled ? 'بله' : 'خیر']) };
    }
    case 'backup': {
      const data = await api('/api/v1/enterprise/backups');
      return { headers: ['شناسه', 'زمان', 'حجم', 'بازیابی تأییدشده'], rows: data.backups.map((b) => [b.backupId, b.createdAt, b.sizeBytes, b.restoreVerified ? 'بله' : 'خیر']) };
    }
    case 'trade_pricing': {
      const quote = await api('/api/v1/commerce/pricing/wholesale?product_id=55351');
      return { headers: ['محصول', 'وزن (گرم)', 'مبلغ (تومان)', 'منبع نرخ'], rows: [[quote.productId, quote.quote.weightG, quote.quote.totalIRT, quote.quote.rateSource]] };
    }
    case 'virtual_try_on': {
      const policy = await api('/api/v1/vto/policy');
      return { headers: ['سیاست', 'مقدار'], rows: [['خصوصی برای هر کاربر', policy.privatePerUser ? 'بله' : 'خیر'], ['حذف خودکار (ساعت)', policy.retentionHours], ['حالت رندر', policy.renderMode], ['وضعیت کالیبراسیون', policy.calibrationStatus]] };
    }
    case 'users': {
      const data = await api('/api/v1/admin/users');
      return { headers: ['شناسه', 'ایمیل', 'نقش', 'وضعیت'], rows: data.users.map((u) => [u.id, u.email || u.mobile || '—', u.role, u.status]) };
    }
    case 'settings': {
      const data = await api('/api/v1/enterprise/settings');
      return { headers: ['تنظیم', 'مقدار'], rows: [['محیط', data.env], ['پرچم‌های فعال', JSON.stringify(data.featureFlags)], ['نرخ طلا', JSON.stringify(data.goldFixture)]] };
    }
    case 'product_management': {
      const data = await api('/api/v1/commerce/products');
      const wrap = document.createElement('div');
      wrap.append(table(['شناسه', 'نام', 'کد', 'وزن (گرم)', 'مجموعه'], data.products.map((p) => [p.id, p.name, p.code, p.weightG, p.collection])));
      const label = document.createElement('p');
      label.className = 'ops-muted';
      label.textContent = 'ویرایش مستقیم JSON محصولات (فقط برای توسعه‌دهنده). پس از ذخیره، سایت فرانت‌اند نیاز به build مجدد دارد.';
      wrap.append(label);
      const ta = document.createElement('textarea');
      ta.value = JSON.stringify(data.products, null, 2);
      ta.rows = 14;
      ta.style.width = '100%';
      ta.style.fontFamily = 'monospace';
      wrap.append(ta);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ops-btn ops-btn--primary';
      btn.textContent = 'ذخیره JSON';
      btn.addEventListener('click', async () => {
        try {
          const parsed = JSON.parse(ta.value);
          await api('/api/v1/commerce/products', { method: 'PUT', body: JSON.stringify(parsed) });
          statusEl.textContent = 'محصولات ذخیره شد.';
          await openSection('product_management');
        } catch (err) {
          statusEl.textContent = err.message || 'خطا در ذخیره.';
        }
      });
      wrap.append(btn);
      return { node: wrap };
    }
    default: {
      return { html: emptyState('این بخش از طریق API پلتفرم آماده است؛ داده‌های نمایشی ساخته نمی‌شود.') };
    }
  }
}

async function openSection(section) {
  activeSection = section;
  navEl.querySelectorAll('.ops-nav__item').forEach((btn) => {
    if (btn.dataset.navItem === section) btn.setAttribute('aria-current', 'page');
    else btn.removeAttribute('aria-current');
  });
  panelTitle.textContent = SECTION_TITLES[section] || section;
  panelBody.replaceChildren(emptyState('در حال بارگذاری…'));
  statusEl.textContent = '';
  try {
    const result = await loadSection(section);
    panelBody.replaceChildren();
    if (result.node) panelBody.append(result.node);
    else if (result.html) panelBody.append(result.html);
    else if (!result.rows.length) panelBody.append(emptyState('رکوردی ثبت نشده است.'));
    else panelBody.append(table(result.headers, result.rows));
  } catch (err) {
    panelBody.replaceChildren(emptyState(err.status === 403 ? 'این نقش به این بخش دسترسی ندارد.' : `خطا در دریافت داده: ${err.message}`));
  }
}

async function initShell() {
  const me = await api('/api/v1/auth/me');
  if (!me.authenticated) { showLogin(); return; }
  currentUser = me.user;
  portal = await api(`/api/v1/commerce/portal/${encodeURIComponent(currentUser.role)}`);
  showShell();
  app.querySelector('[data-role-title]').textContent = portal.title || currentUser.role;
  app.querySelector('[data-role-family]').textContent = `خانوادهٔ ${FAMILY_TITLES[portal.family] || portal.family || '—'}`;
  renderKpis(portal);
  renderNav(portal);
  statusEl.textContent = `نقش: ${currentUser.role} • بخش‌های مجاز: ${portal.sections.length}`;
  if (portal.sections.length) await openSection(portal.sections.find((s) => s === 'orders') || portal.sections[0]);
}

loginForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  loginError.hidden = true;
  const email = app.querySelector('[data-login-email]').value.trim();
  const password = app.querySelector('[data-login-password]').value;
  const submit = app.querySelector('[data-login-submit]');
  submit.disabled = true;
  try {
    const res = await api('/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ identifier: email, password }) });
    persistToken(res.token);
    await initShell();
  } catch (err) {
    showLogin(err.message || 'ورود ناموفق بود.');
  } finally {
    submit.disabled = false;
  }
});

app.querySelector('[data-logout]').addEventListener('click', () => {
  persistToken('');
  currentUser = null;
  portal = null;
  showLogin();
});

app.querySelector('[data-refresh]').addEventListener('click', () => { if (activeSection) openSection(activeSection); });

densityBtn.addEventListener('click', () => {
  const next = densityBtn.getAttribute('aria-pressed') !== 'true';
  densityBtn.setAttribute('aria-pressed', String(next));
  localStorage.setItem(DENSITY_KEY, next ? '1' : '0');
  document.querySelectorAll('.ops-table').forEach((t) => t.classList.toggle('is-dense', next));
});

app.querySelector('[data-single-cta]').addEventListener('click', () => { if (activeSection) openSection(activeSection); });
groupByEl.addEventListener('change', () => { if (activeSection === 'sales_analytics') openSection(activeSection); });

if (advancedDrawer) advancedDrawer.open = false;

(async function boot() {
  if (localStorage.getItem(DENSITY_KEY) === '1') densityBtn.setAttribute('aria-pressed', 'true');
  if (!token) { showLogin(); return; }
  try {
    await initShell();
  } catch {
    persistToken('');
    showLogin();
  }
})();
