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