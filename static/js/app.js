function fillPrompt(t) {
  const e = document.getElementById('assistantPrompt');
  if (e) e.value = t;
}

function readJSON(el, key, fallback) {
  if (!el) return fallback;
  const v = el.dataset[key];
  if (!v) return fallback;
  try { return JSON.parse(v); } catch (e) { return fallback; }
}

const chart = document.getElementById('dashChart');
if (chart && window.Chart) {
  new Chart(chart, {
    type: 'line',
    data: {
      labels: readJSON(chart, 'labels', []),
      datasets: [
        { label: 'درآمد', data: readJSON(chart, 'income', []), borderColor: '#32e2b2', backgroundColor: 'rgba(50,226,178,.10)', fill: true, tension: .4 },
        { label: 'هزینه', data: readJSON(chart, 'expense', []), borderColor: '#9e69ff', backgroundColor: 'rgba(158,105,255,.10)', fill: true, tension: .4 }
      ]
    },
    options: {
      responsive: true,
      plugins: { legend: { labels: { color: '#aab5d5' } } },
      scales: {
        x: { ticks: { color: '#8d9abb' }, grid: { color: 'rgba(255,255,255,.04)' } },
        y: { ticks: { color: '#8d9abb' }, grid: { color: 'rgba(255,255,255,.05)' } }
      }
    }
  });
}

const nw = document.getElementById('nwChart');
if (nw && window.Chart) {
  new Chart(nw, {
    type: 'line',
    data: {
      labels: readJSON(nw, 'labels', []),
      datasets: [{
        label: 'خالص ارزش دارایی',
        data: readJSON(nw, 'values', []),
        borderColor: '#32d9ef',
        backgroundColor: 'rgba(50,217,239,.12)',
        fill: true, tension: .4
      }]
    },
    options: {
      responsive: true,
      plugins: { legend: { labels: { color: '#aab5d5' } } },
      scales: {
        x: { ticks: { color: '#8d9abb' }, grid: { color: 'rgba(255,255,255,.04)' } },
        y: { ticks: { color: '#8d9abb' }, grid: { color: 'rgba(255,255,255,.05)' } }
      }
    }
  });
}

const report = document.getElementById('reportChart');
if (report && window.Chart) {
  new Chart(report, {
    type: 'bar',
    data: {
      labels: ['درآمد','هزینه'],
      datasets: [{ data: [Number(report.dataset.income || 0), Number(report.dataset.expense || 0)], backgroundColor: ['#32e2b2','#ff679e'], borderRadius: 8 }]
    },
    options: {
      plugins: { legend: { display: false } },
      scales: { x: { ticks: { color: '#aab5d5' } }, y: { ticks: { color: '#aab5d5' } } }
    }
  });
}

const cat = document.getElementById('categoryChart');
if (cat && window.Chart) {
  new Chart(cat, {
    type: 'doughnut',
    data: {
      labels: JSON.parse(cat.dataset.labels || '[]'),
      datasets: [{ data: JSON.parse(cat.dataset.values || '[]'), backgroundColor: ['#8e58ff','#32d9ef','#ff679e','#ffcf72','#32e2b2','#638aff'], borderWidth: 0 }]
    },
    options: { plugins: { legend: { position: 'bottom', labels: { color: '#aab5d5' } } } }
  });
}

setTimeout(() => document.querySelector('.toast')?.remove(), 4200);

/* Navigation, authentication and transaction form interactions */
(() => {
  const menuToggle = document.querySelector('.mobile-menu-toggle');
  const backdrop = document.querySelector('[data-sidebar-close]');
  const closeMenu = () => {
    document.body.classList.remove('nav-open');
    menuToggle?.setAttribute('aria-expanded', 'false');
  };
  menuToggle?.addEventListener('click', () => {
    const open = document.body.classList.toggle('nav-open');
    menuToggle.setAttribute('aria-expanded', String(open));
  });
  backdrop?.addEventListener('click', closeMenu);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeMenu();
  });
  document.querySelectorAll('.sidebar nav a').forEach((link) => {
    link.addEventListener('click', closeMenu);
  });

  const setAuthTab = (name) => {
    document.querySelectorAll('[data-auth-panel]').forEach((panel) => {
      panel.hidden = panel.dataset.authPanel !== name;
    });
    document.querySelectorAll('[data-auth-tab]').forEach((tab) => {
      const active = tab.dataset.authTab === name;
      tab.classList.toggle('active', active);
      tab.setAttribute('aria-selected', String(active));
    });
  };
  document.querySelectorAll('[data-auth-tab]').forEach((tab) => {
    tab.addEventListener('click', () => setAuthTab(tab.dataset.authTab));
  });
  document.querySelectorAll('.password-toggle').forEach((button) => {
    button.addEventListener('click', () => {
      const input = button.parentElement?.querySelector('input');
      if (!input) return;
      const showing = input.type === 'text';
      input.type = showing ? 'password' : 'text';
      button.textContent = showing ? 'نمایش' : 'پنهان';
      button.setAttribute('aria-label', showing ? 'نمایش رمز عبور' : 'پنهان کردن رمز عبور');
    });
  });

  document.querySelectorAll('form').forEach((form) => {
    const kind = form.querySelector('.transaction-kind');
    const category = form.querySelector('.category-select');
    if (!kind || !category) return;
    const syncCategories = () => {
      const options = Array.from(category.options);
      let firstAvailable = null;
      options.forEach((option) => {
        const compatible = option.dataset.kind === kind.value;
        option.hidden = !compatible;
        option.disabled = !compatible;
        if (compatible && !firstAvailable) firstAvailable = option;
      });
      if (category.selectedOptions[0]?.disabled && firstAvailable) {
        category.value = firstAvailable.value;
      }
    };
    kind.addEventListener('change', syncCategories);
    syncCategories();
  });

  document.querySelectorAll('input[type="date"]').forEach((field) => {
    if (!field.value && field.dataset.defaultToday === 'true') {
      field.value = new Date().toISOString().slice(0, 10);
    }
  });
})();

const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
if (csrfToken) {
  document.querySelectorAll('form[method="post"], form[method="POST"]').forEach((form) => {
    if (!form.querySelector('input[name="csrf_token"]')) {
      const field = document.createElement('input');
      field.type = 'hidden';
      field.name = 'csrf_token';
      field.value = csrfToken;
      form.appendChild(field);
    }
  });
}

document.querySelector('.privacy-toggle')?.addEventListener('click', (event) => {
  const hidden = document.body.classList.toggle('money-hidden');
  event.currentTarget.setAttribute('aria-pressed', String(hidden));
  event.currentTarget.textContent = hidden ? '◎ نمایش اعداد' : '◉ مخفی‌کردن اعداد';
});
