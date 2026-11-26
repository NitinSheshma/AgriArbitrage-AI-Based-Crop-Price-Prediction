"""
AgriArbitrage Enhanced Dashboard v2.0  +  AI Chat Assistant
=============================================================
Run: python dashboard.py
Opens at: http://localhost:8000

Features:
- Dark / light theme toggle
- Interactive Chart.js charts
- Crop & mandi filters
- Auto-refresh every 60 seconds (chat panel is preserved)
- More graphs (price trends, mandi comparison)
- Responsive mobile layout
- Profit calculator
- AI Chat Assistant (Groq via POST /api/chat)
"""
import csv
import json
import logging
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, parse_qs, urlparse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BASE_DIR    = Path(__file__).resolve().parent
RESULTS_DIR = BASE_DIR / "results"
DATA_DIR    = BASE_DIR / "data"

# ── Lazy-load chat engine (safe if groq not installed yet) ───────────────────
try:
    from chat_engine import run_chat
    CHAT_ENABLED = True
except ImportError as _ce:
    logging.warning(f"chat_engine import failed: {_ce}")
    CHAT_ENABLED = False
    def run_chat(message, history, client_ip=""):
        return {"reply": "Chat engine not available. Check chat_engine.py and dependencies.", "tools_used": []}


def read_csv(name, folder=None):
    folder = folder or RESULTS_DIR
    path   = folder / name
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def page_html():
    return r"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>AgriArbitrage AI Dashboard</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
  <style>
    :root {
      --bg: #f0f4f1; --surface: #fff; --border: #d4e0d8;
      --text: #1a2e22; --muted: #6b8070; --green: #1b6b3a;
      --green2: #2e7d32; --accent: #e65100; --header-bg: linear-gradient(135deg,#1a3d26,#2e7d32);
      --card-shadow: 0 2px 12px rgba(0,0,0,.08); --badge-green: #2e7d32; --badge-text: white;
    }
    [data-theme="dark"] {
      --bg: #0d1f14; --surface: #152010; --border: #2a4030;
      --text: #c8e6c9; --muted: #81c784; --green: #66bb6a;
      --green2: #4caf50; --accent: #ff8a65; --header-bg: linear-gradient(135deg,#0a1a0e,#1b5e20);
      --card-shadow: 0 2px 12px rgba(0,0,0,.4); --badge-green: #4caf50; --badge-text: #0d1f14;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; transition: background .2s, color .2s; }
    body { font-family: 'Segoe UI', Arial, sans-serif; background: var(--bg); color: var(--text); }

    header {
      background: var(--header-bg); color: white;
      padding: 20px 5%; display: flex; justify-content: space-between; align-items: center;
      position: sticky; top: 0; z-index: 100; box-shadow: 0 2px 8px rgba(0,0,0,.3);
    }
    header h1 { font-size: 26px; font-weight: 700; }
    header p { opacity: .8; font-size: 13px; margin-top: 3px; }
    .header-right { display: flex; align-items: center; gap: 12px; }
    .refresh-badge { font-size: 11px; opacity: .7; color: white; }
    .theme-btn {
      background: rgba(255,255,255,.15); border: 1px solid rgba(255,255,255,.3);
      color: white; padding: 6px 14px; border-radius: 20px; cursor: pointer; font-size: 13px;
    }
    .theme-btn:hover { background: rgba(255,255,255,.25); }

    main { max-width: 1400px; margin: auto; padding: 20px; }

    /* KPI Cards */
    .kpi-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 20px; }
    .kpi { background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
           padding: 16px; box-shadow: var(--card-shadow); }
    .kpi label { color: var(--muted); font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: .5px; }
    .kpi value { display: block; font-size: 26px; font-weight: 700; color: var(--green2); margin-top: 4px; }
    .kpi sub { font-size: 12px; color: var(--muted); }

    /* Filters */
    .filters { background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
               padding: 14px 18px; margin-bottom: 18px; display: flex; gap: 16px; flex-wrap: wrap; align-items: center; }
    .filters label { font-size: 13px; color: var(--muted); font-weight: 600; }
    .filters select { background: var(--bg); color: var(--text); border: 1px solid var(--border);
                      border-radius: 8px; padding: 6px 10px; font-size: 13px; cursor: pointer; }

    /* Sections */
    section { background: var(--surface); border: 1px solid var(--border); border-radius: 14px;
              margin-bottom: 20px; padding: 20px; box-shadow: var(--card-shadow); }
    section h2 { font-size: 18px; font-weight: 700; color: var(--text); margin-bottom: 16px;
                 padding-bottom: 10px; border-bottom: 2px solid var(--border); }

    /* Charts grid */
    .charts-2col { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
    .charts-3col { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
    .chart-card { border: 1px solid var(--border); border-radius: 10px; padding: 14px; background: var(--surface); }
    .chart-card h3 { font-size: 13px; color: var(--muted); margin-bottom: 10px; font-weight: 600; }
    .chart-card canvas { max-height: 240px; }

    /* Static graphs */
    .graph-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
    .graph-box { border: 1px solid var(--border); border-radius: 10px; overflow: hidden; }
    .graph-box img { width: 100%; height: 220px; object-fit: contain; background: var(--surface); cursor: zoom-in; }
    .graph-box a { display: block; text-align: center; padding: 8px; font-size: 12px;
                   color: var(--green); font-weight: 600; text-decoration: none; }

    /* Tables */
    .table-wrap { overflow: auto; max-height: 480px; }
    table { border-collapse: collapse; width: 100%; font-size: 13px; }
    th { background: var(--bg); color: var(--muted); text-align: left; position: sticky; top: 0; font-size: 11px; text-transform: uppercase; letter-spacing: .4px; }
    th, td { border-bottom: 1px solid var(--border); padding: 9px 10px; }
    tr:hover td { background: var(--bg); }
    .badge { color: white; background: var(--badge-green); border-radius: 20px; padding: 3px 10px; font-size: 11px; font-weight: 700; }
    .badge-red { background: #c62828; }

    /* Tabs */
    .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
    .tab-btn { border: 1px solid var(--border); background: var(--bg); color: var(--muted);
               border-radius: 20px; padding: 6px 14px; cursor: pointer; font-size: 13px; }
    .tab-btn.active { background: var(--green2); border-color: var(--green2); color: white; font-weight: 600; }

    /* Progress */
    pre { background: #0d2616; color: #a5d6a7; padding: 16px; border-radius: 10px;
          white-space: pre-wrap; font-size: 12px; line-height: 1.6; }

    /* Downloads */
    .downloads { display: flex; gap: 10px; flex-wrap: wrap; }
    .dl-link { text-decoration: none; border: 1px solid var(--border); border-radius: 8px;
               padding: 8px 14px; color: var(--green); font-size: 13px; background: var(--bg); }
    .dl-link:hover { background: var(--green2); color: white; border-color: var(--green2); }

    /* Profit Calculator */
    .calc-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
    .form-group { display: flex; flex-direction: column; gap: 6px; }
    .form-group label { font-size: 12px; color: var(--muted); font-weight: 600; text-transform: uppercase; }
    .form-group input, .form-group select { background: var(--bg); color: var(--text); border: 1px solid var(--border);
                                            border-radius: 8px; padding: 8px 12px; font-size: 14px; }
    .calc-btn { background: var(--green2); color: white; border: none; padding: 10px 24px;
                border-radius: 8px; cursor: pointer; font-size: 14px; font-weight: 600; }
    .calc-result { margin-top: 14px; padding: 14px; background: var(--bg); border-radius: 10px;
                   border: 1px solid var(--border); font-size: 15px; font-weight: 600; }

    /* Status & Demo Notice Strip */
    .status-strip { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
                    background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
                    padding: 10px 16px; margin-bottom: 14px; font-size: 13px; }
    .demo-banner { background: #fff8e1; color: #795548; border: 1px solid #ffe082; border-radius: 10px;
                   padding: 10px 16px; margin-bottom: 16px; font-size: 13px; display: flex; justify-content: space-between; align-items: center; }
    [data-theme="dark"] .demo-banner { background: #2c2410; color: #ffe082; border-color: #6d4c00; }
    .module-nav { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
    .module-pill { text-decoration: none; font-size: 12px; font-weight: 600; color: var(--green);
                   background: var(--surface); border: 1px solid var(--border); border-radius: 20px; padding: 6px 13px; }
    .module-pill:hover { background: var(--green2); color: white; border-color: var(--green2); }
    .mod-split { display: grid; grid-template-columns: 1.2fr 1fr; gap: 16px; align-items: start; }
    .mod-img-box { border: 1px solid var(--border); border-radius: 10px; overflow: hidden; background: var(--surface); }
    .mod-img-box img { width: 100%; height: auto; max-height: 320px; object-fit: contain; display: block; }
    .mod-img-box a { display: block; text-align: center; padding: 6px; font-size: 12px; color: var(--green); text-decoration: none; font-weight: 600; }
    @media (max-width: 900px) { .mod-split { grid-template-columns: 1fr; } }

    @media (max-width: 900px) {
      .kpi-grid { grid-template-columns: repeat(2, 1fr); }
      .charts-2col, .charts-3col, .graph-grid { grid-template-columns: 1fr; }
      .calc-grid { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>🌾 AgriArbitrage AI Dashboard</h1>
      <p>Real Indian mandi price forecasting & profit optimization | v2.0</p>
    </div>
    <div class="header-right">
      <span class="refresh-badge" id="refresh-timer">Auto-refresh in 60s</span>
      <button class="theme-btn" onclick="toggleTheme()">🌙 Dark Mode</button>
    </div>
  </header>

  <main>
    <!-- Data Source & Last Updated Strip -->
    <div class="status-strip">
      <div>
        <strong>Data source:</strong> <span id="data-source-badge">Loading...</span>
        <span style="margin:0 10px;color:var(--border);">|</span>
        <strong>Last updated:</strong> <span id="last-updated-text">–</span>
      </div>
      <div style="color:var(--muted);">
        Records: <strong id="kpi-rows">–</strong>
      </div>
    </div>

    <!-- Demo Data Notice (automatically hidden when data_source === 'real') -->
    <div class="demo-banner" id="demo-notice" style="display:none;">
      <span>⚠️ <strong>Demo data notice:</strong> Running on calibrated synthetic fallback data (add <code>DATA_GOV_API_KEY</code> in <code>.env</code> and run <code>python main.py --refresh</code> for live Agmarknet prices).</span>
    </div>

    <!-- KPI Cards -->
    <div class="kpi-grid">
      <div class="kpi"><label>Tuned Model RMSE</label><value id="kpi-rmse">–</value><sub>Rs/quintal</sub></div>
      <div class="kpi"><label>MAPE</label><value id="kpi-mape">–</value><sub>mean abs % error</sub></div>
      <div class="kpi"><label>Average Profit / qtl</label><value id="kpi-profit">–</value><sub>Rs per quintal</sub></div>
      <div class="kpi"><label>Mandi Pick Accuracy</label><value id="kpi-accuracy">–</value><sub>vs oracle</sub></div>
      <div class="kpi"><label>Series Analyzed</label><value id="kpi-pairs">–</value><sub>crop-mandi pairs</sub></div>
    </div>

    <!-- 6-Module Navigation -->
    <nav class="module-nav">
      <a class="module-pill" href="#sec-prediction">1. Crop Price Prediction</a>
      <a class="module-pill" href="#sec-comparison">2. Multi-Mandi Comparison</a>
      <a class="module-pill" href="#sec-recommendation">3. Best Mandi Recommendation</a>
      <a class="module-pill" href="#sec-best-time">4. Best Time to Sell</a>
      <a class="module-pill" href="#sec-profit">5. Net Profit Calculation</a>
      <a class="module-pill" href="#sec-weather">6. Weather Integration</a>
    </nav>

    <!-- Filters -->
    <div class="filters">
      <label>🌾 Crop:</label>
      <select id="filter-crop" onchange="applyFilters()">
        <option value="ALL">All Crops</option>
      </select>
      <label>🏪 Mandi:</label>
      <select id="filter-mandi" onchange="applyFilters()">
        <option value="ALL">All Mandis</option>
      </select>
      <label>📊 Stage:</label>
      <select id="filter-stage" onchange="applyFilters()">
        <option value="tuned">Tuned</option>
        <option value="default">Default</option>
        <option value="baseline">Baseline</option>
        <option value="ALL">All Stages</option>
      </select>
    </div>

    <!-- Module 1: Crop Price Prediction -->
    <section id="sec-prediction">
      <h2>1. Crop Price Prediction</h2>
      <div class="charts-2col" style="margin-bottom:16px;">
        <div class="chart-card"><h3>RMSE by Model &amp; Stage</h3><canvas id="chart-rmse"></canvas></div>
        <div class="chart-card"><h3>R² Score by Model</h3><canvas id="chart-r2"></canvas></div>
      </div>
      <div class="mod-split">
        <div id="table-prediction" class="table-wrap"></div>
        <div class="mod-img-box">
          <a href="/results/graph_actual_vs_predicted.png" target="_blank">
            <img src="/results/graph_actual_vs_predicted.png" alt="Actual vs Predicted" onerror="this.style.display='none'">
          </a>
          <a href="/results/graph_actual_vs_predicted.png" target="_blank">Actual vs Predicted (1, 3, 7 Days Horizon)</a>
        </div>
      </div>
    </section>

    <!-- Module 2: Multi-Mandi Comparison -->
    <section id="sec-comparison">
      <h2>2. Multi-Mandi Comparison</h2>
      <div class="mod-split">
        <div id="table-comparison" class="table-wrap"></div>
        <div class="mod-img-box">
          <a href="/results/graph_multi_mandi_comparison.png" target="_blank">
            <img src="/results/graph_multi_mandi_comparison.png" alt="Multi-Mandi Comparison" onerror="this.style.display='none'">
          </a>
          <a href="/results/graph_multi_mandi_comparison.png" target="_blank">Current vs Forecast Across Buy &amp; Sell Mandis</a>
        </div>
      </div>
    </section>

    <!-- Module 3: Best Mandi Recommendation -->
    <section id="sec-recommendation">
      <h2>3. Best Mandi Recommendation</h2>
      <div class="charts-2col" style="margin-bottom:16px;">
        <div class="chart-card"><h3>Avg Profit by Crop &amp; Strategy</h3><canvas id="chart-profit"></canvas></div>
        <div class="chart-card"><h3>Pick Accuracy by Crop (%)</h3><canvas id="chart-accuracy"></canvas></div>
      </div>
      <div id="recommendations" class="table-wrap"></div>
    </section>

    <!-- Module 4: Best Time to Sell -->
    <section id="sec-best-time">
      <h2>4. Best Time to Sell</h2>
      <div class="mod-split">
        <div id="table-best-time" class="table-wrap"></div>
        <div class="mod-img-box">
          <a href="/results/graph_best_time_to_sell.png" target="_blank">
            <img src="/results/graph_best_time_to_sell.png" alt="Best Time to Sell" onerror="this.style.display='none'">
          </a>
          <a href="/results/graph_best_time_to_sell.png" target="_blank">7-Day Expected Net Profit Timing Curve</a>
        </div>
      </div>
    </section>

    <!-- Module 5: Net Profit Calculation -->
    <section id="sec-profit">
      <h2>5. Net Profit Calculation</h2>
      <div class="calc-grid" style="margin-bottom:18px;">
        <div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
            <div class="form-group">
              <label>Crop</label>
              <select id="calc-crop">
                <option>Potato</option><option>Onion</option><option>Tomato</option><option>Wheat</option>
              </select>
            </div>
            <div class="form-group">
              <label>Buy Price (Rs/qtl)</label>
              <input type="number" id="calc-buy" value="1800" min="0">
            </div>
            <div class="form-group">
              <label>Sell Price (Rs/qtl)</label>
              <input type="number" id="calc-sell" value="2200" min="0">
            </div>
            <div class="form-group">
              <label>Distance (km)</label>
              <input type="number" id="calc-distance" value="450" min="0">
            </div>
            <div class="form-group">
              <label>Extra Hold Days</label>
              <input type="number" id="calc-days" value="1" min="0">
            </div>
            <div class="form-group" style="justify-content:flex-end;padding-top:20px;">
              <button class="calc-btn" onclick="calculateProfit()">Calculate Profit</button>
            </div>
          </div>
        </div>
        <div class="calc-result" id="calc-output">
          Enter values and click Calculate to see profit breakdown.
        </div>
      </div>
      <div class="mod-split">
        <div id="table-profit-breakdown" class="table-wrap"></div>
        <div class="mod-img-box">
          <a href="/results/graph_arbitrage_profit.png" target="_blank">
            <img src="/results/graph_arbitrage_profit.png" alt="Net Profit Calculation" onerror="this.style.display='none'">
          </a>
          <a href="/results/graph_arbitrage_profit.png" target="_blank">Net Profit Across Top Routes</a>
        </div>
      </div>
    </section>

    <!-- Module 6: Weather Integration -->
    <section id="sec-weather">
      <h2>6. Weather Integration</h2>
      <p style="font-size:13px;color:var(--muted);margin-bottom:12px;">
        Historical &amp; 7-day forecast temperature, rainfall, and humidity sourced from <strong>Open-Meteo API</strong> and merged into price forecasting features.
      </p>
      <div class="mod-split">
        <div id="table-weather" class="table-wrap"></div>
        <div class="mod-img-box">
          <a href="/results/graph_weather_importance.png" target="_blank">
            <img src="/results/graph_weather_importance.png" alt="Weather Feature Importance" onerror="this.style.display='none'">
          </a>
          <a href="/results/graph_weather_importance.png" target="_blank">Weather Feature Importance in ML Models</a>
        </div>
      </div>
    </section>

    <!-- Static Graphs -->
    <section>
      <h2>📈 Generated Charts</h2>
      <div class="graph-grid" id="graph-grid"></div>
    </section>

    <!-- Result Tables -->
    <section>
      <h2>📋 Result Tables</h2>
      <div class="tabs">
        <button class="tab-btn active" data-table="table_model_comparison.csv">Model Comparison</button>
        <button class="tab-btn" data-table="table_model_comparison_by_horizon.csv">By Horizon (1/3/7d)</button>
        <button class="tab-btn" data-table="table_multi_mandi_comparison.csv">Multi-Mandi Comparison</button>
        <button class="tab-btn" data-table="arbitrage_recommendation_latest.csv">Recommendations</button>
        <button class="tab-btn" data-table="table_best_time_to_sell.csv">Best Time to Sell</button>
        <button class="tab-btn" data-table="table_profit_breakdown.csv">Profit Breakdown</button>
        <button class="tab-btn" data-table="table_weather_summary.csv">Weather Summary</button>
        <button class="tab-btn" data-table="table_arbitrage_backtest.csv">Arbitrage Backtest</button>
        <button class="tab-btn" data-table="table_parameters.csv">Best Parameters</button>
        <button class="tab-btn" data-table="model_results_all.csv">All Results</button>
      </div>
      <div id="datatable" class="table-wrap"></div>
    </section>

    <!-- Progress Summary -->
    <section>
      <h2>📝 Progress Summary</h2>
      <pre id="summary">Loading...</pre>
    </section>

    <!-- Downloads -->
    <section>
      <h2>⬇️ Downloads</h2>
      <div class="downloads" id="downloads"></div>
    </section>
  </main>

  <script>
  // ── Theme ───────────────────────────────────────────────────────────────────
  function toggleTheme() {
    const html = document.documentElement;
    const isDark = html.getAttribute('data-theme') === 'dark';
    html.setAttribute('data-theme', isDark ? 'light' : 'dark');
    document.querySelector('.theme-btn').textContent = isDark ? '🌙 Dark Mode' : '☀️ Light Mode';
  }

  // ── Helpers ─────────────────────────────────────────────────────────────────
  function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function renderTable(rows) {
    if (!rows.length) return '<p style="color:var(--muted);padding:12px;">No data available.</p>';
    const cols = Object.keys(rows[0]);
    let h = '<table><thead><tr>' + cols.map(c => `<th>${esc(c)}</th>`).join('') + '</tr></thead><tbody>';
    for (const row of rows) {
      h += '<tr>' + cols.map(c => {
        const v = row[c] ?? '';
        if (c === 'recommended' && String(v).toLowerCase() === 'true')
          return '<td><span class="badge">✓ Best</span></td>';
        const num = parseFloat(v);
        if (!isNaN(num) && (c.includes('profit') || c === 'net_profit_per_qtl')) {
          const cls = num >= 0 ? '' : ' badge-red';
          return `<td><span class="badge${cls}">${num >= 0 ? '+' : ''}${num.toFixed(1)}</span></td>`;
        }
        return `<td>${esc(v)}</td>`;
      }).join('') + '</tr>';
    }
    return h + '</tbody></table>';
  }

  // ── Charts ──────────────────────────────────────────────────────────────────
  const charts = {};
  function destroyChart(id) { if (charts[id]) { charts[id].destroy(); delete charts[id]; } }

  const COLORS = ['#2e7d32','#1565c0','#e65100','#6a1b9a','#00838f','#f57f17','#ad1457','#4e342e'];

  function buildRmseChart(rows) {
    destroyChart('rmse');
    const stage = document.getElementById('filter-stage').value;
    const filtered = rows.filter(r => stage === 'ALL' || r.stage === stage);
    const models = [...new Set(filtered.map(r => r.model))];
    const stages = [...new Set(filtered.map(r => r.stage))].filter(s => stage === 'ALL' ? true : s === stage);
    const ctx = document.getElementById('chart-rmse').getContext('2d');
    charts['rmse'] = new Chart(ctx, {
      type: 'bar',
      data: {
        labels: models,
        datasets: stages.map((s, i) => ({
          label: s,
          data: models.map(m => {
            const r = filtered.find(x => x.model === m && x.stage === s);
            return r ? parseFloat(r.RMSE) : null;
          }),
          backgroundColor: COLORS[i] + 'cc',
          borderColor: COLORS[i],
          borderWidth: 1,
        }))
      },
      options: {
        responsive: true, maintainAspectRatio: true,
        plugins: { legend: { labels: { color: 'var(--text)' } } },
        scales: {
          x: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' } },
          y: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' },
               title: { display: true, text: 'RMSE (Rs/qtl)', color: 'var(--muted)' } }
        }
      }
    });
  }

  function buildR2Chart(rows) {
    destroyChart('r2');
    const stage = document.getElementById('filter-stage').value;
    const filtered = rows.filter(r => stage === 'ALL' ? r.stage === 'tuned' : r.stage === stage);
    const models = [...new Set(filtered.map(r => r.model))];
    const ctx = document.getElementById('chart-r2').getContext('2d');
    charts['r2'] = new Chart(ctx, {
      type: 'bar',
      data: {
        labels: models,
        datasets: [{
          label: 'R² Score',
          data: models.map(m => { const r = filtered.find(x => x.model === m); return r ? parseFloat(r.R2) : null; }),
          backgroundColor: models.map((_, i) => COLORS[i % COLORS.length] + 'cc'),
          borderColor: models.map((_, i) => COLORS[i % COLORS.length]),
          borderWidth: 1,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: true,
        plugins: { legend: { display: false } },
        scales: {
          x: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' } },
          y: { min: 0, max: 1, ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' },
               title: { display: true, text: 'R² Score', color: 'var(--muted)' } }
        }
      }
    });
  }

  function buildProfitChart(rows) {
    destroyChart('profit');
    destroyChart('accuracy');
    const crops = rows.map(r => r.crop || r['']);
    const ctx1 = document.getElementById('chart-profit').getContext('2d');
    charts['profit'] = new Chart(ctx1, {
      type: 'bar',
      data: {
        labels: crops,
        datasets: [
          { label: 'AI Strategy', data: rows.map(r => parseFloat(r.profit_ai)), backgroundColor: '#2e7d32cc', borderColor: '#2e7d32', borderWidth: 1 },
          { label: 'Always Delhi', data: rows.map(r => parseFloat(r.profit_always_delhi)), backgroundColor: '#1565c0cc', borderColor: '#1565c0', borderWidth: 1 },
          { label: 'Oracle', data: rows.map(r => parseFloat(r.profit_oracle)), backgroundColor: '#6a1b9acc', borderColor: '#6a1b9a', borderWidth: 1 },
        ]
      },
      options: {
        responsive: true, maintainAspectRatio: true,
        plugins: { legend: { labels: { color: 'var(--text)' } } },
        scales: {
          x: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' } },
          y: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' },
               title: { display: true, text: 'Avg Profit (Rs/qtl)', color: 'var(--muted)' } }
        }
      }
    });
    const ctx2 = document.getElementById('chart-accuracy').getContext('2d');
    charts['accuracy'] = new Chart(ctx2, {
      type: 'doughnut',
      data: {
        labels: crops,
        datasets: [{ data: rows.map(r => parseFloat(r['pick_accuracy_%'] || 0)), backgroundColor: COLORS }]
      },
      options: {
        responsive: true, maintainAspectRatio: true,
        plugins: {
          legend: { labels: { color: 'var(--text)' } },
          tooltip: { callbacks: { label: ctx => `${ctx.label}: ${ctx.raw}%` } }
        }
      }
    });
  }

  // ── Graphs grid ─────────────────────────────────────────────────────────────
  const GRAPH_FILES = [
    ['graph_actual_vs_predicted.png',    '1. Actual vs Predicted Prices'],
    ['graph_tuning_before_after.png',    '1. Tuning: Before vs After'],
    ['graph_multi_mandi_comparison.png', '2. Multi-Mandi Comparison'],
    ['graph_best_time_to_sell.png',      '4. Best Time to Sell'],
    ['graph_arbitrage_profit.png',       '5. Net Profit Calculation'],
    ['graph_weather_importance.png',     '6. Weather Feature Importance'],
    ['graph_price_trends.png',           'Price Trends by Crop'],
    ['graph_mandi_comparison.png',       'Price Distribution by Mandi'],
  ];
  function buildGraphGrid() {
    const grid = document.getElementById('graph-grid');
    grid.innerHTML = GRAPH_FILES.map(([file, title]) =>
      `<div class="graph-box">
        <a href="/results/${file}" target="_blank"><img src="/results/${file}" alt="${title}" onerror="this.closest('.graph-box').style.display='none'"></a>
        <a href="/results/${file}" target="_blank">${title}</a>
      </div>`
    ).join('');
  }

  // ── Profit Calculator (Module 5 formula) ────────────────────────────────────
  const CROP_PARAMS = {
    'Potato': {shrink: 0.005, store: 2.5},
    'Onion':  {shrink: 0.010, store: 3.5},
    'Tomato': {shrink: 0.025, store: 7.0},
    'Wheat':  {shrink: 0.002, store: 1.5},
  };
  function calculateProfit() {
    const crop = document.getElementById('calc-crop').value;
    const buy  = parseFloat(document.getElementById('calc-buy').value) || 0;
    const sell = parseFloat(document.getElementById('calc-sell').value) || 0;
    const dist = parseFloat(document.getElementById('calc-distance').value) || 0;
    const days = Math.max(0, parseFloat(document.getElementById('calc-days').value) || 0);
    const p = CROP_PARAMS[crop] || {shrink: 0.005, store: 2.5};
    const freight   = dist * 0.22;
    const mandiFee  = sell * 0.02;
    const loading   = 15.0;
    const shrinkage = sell * p.shrink;
    const holding   = p.store * days;
    const profit    = (sell - buy) - freight - mandiFee - loading - shrinkage - holding;
    const color = profit >= 0 ? '#2e7d32' : '#c62828';
    document.getElementById('calc-output').innerHTML = `
      <div style="margin-bottom:10px;font-size:18px;color:${color};">
        Net Profit: <strong>${profit >= 0 ? '+' : ''}Rs ${profit.toFixed(1)}/qtl</strong>
      </div>
      <table style="font-size:13px;width:100%;">
        <tr><td>Sell - Buy</td><td><b>+Rs ${(sell-buy).toFixed(1)}</b></td></tr>
        <tr><td>Freight (${dist} km × Rs 0.22)</td><td style="color:#c62828;">-Rs ${freight.toFixed(1)}</td></tr>
        <tr><td>Mandi Fee (2%)</td><td style="color:#c62828;">-Rs ${mandiFee.toFixed(1)}</td></tr>
        <tr><td>Loading / Unloading</td><td style="color:#c62828;">-Rs ${loading.toFixed(1)}</td></tr>
        <tr><td>Shrinkage (${(p.shrink*100).toFixed(1)}%)</td><td style="color:#c62828;">-Rs ${shrinkage.toFixed(1)}</td></tr>
        <tr><td>Holding (${days} days × Rs ${p.store})</td><td style="color:#c62828;">-Rs ${holding.toFixed(1)}</td></tr>
      </table>`;
  }

  // ── Filters & State ─────────────────────────────────────────────────────────
  let allModelRows = [], allComparisonRows = [], allRecRows = [], allBestTimeRows = [], allProfitRows = [];

  function filterRowsBySelection(rows, cropCol='crop', mandiCols=['mandi','buy_at','sell_at','best_sell_mandi']) {
    const fc = document.getElementById('filter-crop').value;
    const fm = document.getElementById('filter-mandi').value;
    return rows.filter(r => {
      if (fc !== 'ALL' && (r[cropCol] || '') !== fc) return false;
      if (fm !== 'ALL') {
        const hasMandi = mandiCols.some(col => (r[col] || '') === fm);
        if (!hasMandi) return false;
      }
      return true;
    });
  }

  function populateFilters(comparisonRows, backtestRows) {
    const cropSel  = document.getElementById('filter-crop');
    const mandiSel = document.getElementById('filter-mandi');
    if (cropSel.options.length <= 1) {
      const crops = [...new Set([...comparisonRows.map(r => r.crop), ...backtestRows.map(r => r.crop || r[''])].filter(c => c && c !== 'ALL'))];
      crops.forEach(c => { const o = document.createElement('option'); o.value = c; o.textContent = c; cropSel.appendChild(o); });
    }
    if (mandiSel.options.length <= 1) {
      const mandis = [...new Set(comparisonRows.map(r => r.mandi).filter(Boolean))];
      mandis.forEach(m => { const o = document.createElement('option'); o.value = m; o.textContent = m; mandiSel.appendChild(o); });
    }
  }

  function applyFilters() {
    buildRmseChart(allModelRows);
    buildR2Chart(allModelRows);
    document.getElementById('table-comparison').innerHTML = renderTable(filterRowsBySelection(allComparisonRows, 'crop', ['mandi']));
    document.getElementById('recommendations').innerHTML = renderTable(filterRowsBySelection(allRecRows, 'crop', ['buy_at','sell_at']));
    document.getElementById('table-best-time').innerHTML = renderTable(filterRowsBySelection(allBestTimeRows, 'crop', ['buy_at','best_sell_mandi']));
    document.getElementById('table-profit-breakdown').innerHTML = renderTable(filterRowsBySelection(allProfitRows, 'crop', ['buy_at','sell_at']));
  }

  // ── Load all data ───────────────────────────────────────────────────────────
  async function loadAll() {
    // Summary & Status Banner
    fetch('/api/summary').then(r => r.json()).then(d => {
      document.getElementById('summary').textContent   = d.text || 'Run main.py first.';
      document.getElementById('kpi-rmse').textContent  = (d.best_rmse && d.best_rmse !== '–') ? d.best_rmse : '–';

      const mape = (d.best_mape ?? '').toString().trim().replace(/%+$/, '');
      document.getElementById('kpi-mape').textContent = (mape && mape !== '–' && mape.toLowerCase() !== 'nan')
        ? mape + '%' : '–';

      const prof = (d.avg_profit ?? '').toString().trim();
      document.getElementById('kpi-profit').textContent = (prof && prof !== '–' && prof.toLowerCase() !== 'nan')
        ? (prof.startsWith('Rs') ? prof : 'Rs ' + prof) : '–';

      const acc = (d.pick_accuracy ?? '').toString().trim().replace(/%+$/, '');
      document.getElementById('kpi-accuracy').textContent = (acc && acc !== '–' && acc.toLowerCase() !== 'nan')
        ? acc + '%' : '–';

      document.getElementById('kpi-pairs').textContent = d.pairs || '–';
      document.getElementById('kpi-rows').textContent  = d.total_rows || '–';

      const badge = document.getElementById('data-source-badge');
      const notice = document.getElementById('demo-notice');
      const isReal = (d.data_source || '').toLowerCase() === 'real';
      if (badge) {
        badge.textContent = isReal ? '🟢 Real Data (data.gov.in Agmarknet)' : '🟡 Synthetic Fallback Data';
        badge.style.color = isReal ? '#2e7d32' : '#e65100';
        badge.style.fontWeight = '700';
      }
      if (notice) {
        notice.style.display = isReal ? 'none' : 'flex';
      }
      const lu = document.getElementById('last-updated-text');
      if (lu) lu.textContent = d.last_updated || '–';
    });

    // Module 1: Model comparison
    const modelRows = await fetch('/api/csv/table_model_comparison.csv').then(r => r.json());
    allModelRows = modelRows;
    buildRmseChart(modelRows);
    buildR2Chart(modelRows);
    document.getElementById('table-prediction').innerHTML = renderTable(modelRows);
    document.getElementById('datatable').innerHTML = renderTable(modelRows);

    // Module 2: Multi-Mandi Comparison
    const compRows = await fetch('/api/csv/table_multi_mandi_comparison.csv').then(r => r.json());
    allComparisonRows = compRows;
    document.getElementById('table-comparison').innerHTML = renderTable(compRows);

    // Module 3: Backtest & Recommendations
    const backtestRows = await fetch('/api/csv/table_arbitrage_backtest.csv').then(r => r.json());
    buildProfitChart(backtestRows.filter(r => (r.crop || r['']) !== 'ALL'));
    populateFilters(compRows, backtestRows);

    const recRows = await fetch('/api/csv/arbitrage_recommendation_latest.csv').then(r => r.json());
    allRecRows = recRows;
    document.getElementById('recommendations').innerHTML = renderTable(recRows);

    // Module 4: Best Time to Sell
    fetch('/api/csv/table_best_time_to_sell.csv').then(r => r.json()).then(rows => {
      allBestTimeRows = rows;
      document.getElementById('table-best-time').innerHTML = renderTable(rows);
    });

    // Module 5: Net Profit Breakdown
    fetch('/api/csv/table_profit_breakdown.csv').then(r => r.json()).then(rows => {
      allProfitRows = rows;
      document.getElementById('table-profit-breakdown').innerHTML = renderTable(rows);
    });

    // Module 6: Weather Summary
    fetch('/api/csv/table_weather_summary.csv').then(r => r.json()).then(rows => {
      document.getElementById('table-weather').innerHTML = renderTable(rows);
    });

    // Downloads
    fetch('/api/files').then(r => r.json()).then(files => {
      document.getElementById('downloads').innerHTML = files.map(f =>
        `<a class="dl-link" href="/results/${encodeURIComponent(f)}" download>${f}</a>`
      ).join('');
    });

    buildGraphGrid();
  }

  // Tab buttons
  document.querySelectorAll('.tab-btn[data-table]').forEach(btn => {
    btn.onclick = () => {
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      fetch('/api/csv/' + encodeURIComponent(btn.dataset.table)).then(r => r.json()).then(rows => {
        document.getElementById('datatable').innerHTML = renderTable(rows);
      });
    };
  });

  loadAll();
  </script>

  <!-- ═══════════════════════════════════════════════════════════════════════
       AGRIBOT CHAT ASSISTANT
       ════════════════════════════════════════════════════════════════════ -->
  <style>
    /* ── Floating button ───────────────────────────────────────────────────── */
    #chat-fab {
      position: fixed; bottom: 28px; right: 28px; z-index: 9000;
      width: 58px; height: 58px; border-radius: 50%;
      background: var(--green2); color: white; font-size: 26px;
      border: none; cursor: pointer; box-shadow: 0 4px 18px rgba(0,0,0,.35);
      display: flex; align-items: center; justify-content: center;
      transition: transform .15s, box-shadow .15s;
    }
    #chat-fab:hover { transform: scale(1.1); box-shadow: 0 6px 24px rgba(0,0,0,.4); }
    #chat-fab .badge {
      position: absolute; top: -4px; right: -4px; width: 18px; height: 18px;
      background: #e53935; border-radius: 50%; font-size: 10px;
      display: none; align-items: center; justify-content: center;
    }

    /* ── Panel ─────────────────────────────────────────────────────────────── */
    #chat-panel {
      position: fixed; bottom: 100px; right: 28px; z-index: 9000;
      width: 370px; max-width: calc(100vw - 40px);
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 18px; box-shadow: 0 8px 32px rgba(0,0,0,.22);
      display: none; flex-direction: column; overflow: hidden;
      font-family: 'Segoe UI', Arial, sans-serif;
    }
    #chat-panel.open { display: flex; }

    /* Header */
    #chat-header {
      background: var(--header-bg); color: white;
      padding: 14px 16px; display: flex; justify-content: space-between; align-items: center;
    }
    #chat-header .title { font-weight: 700; font-size: 15px; }
    #chat-header .subtitle { font-size: 11px; opacity: .75; margin-top: 2px; }
    #chat-close {
      background: rgba(255,255,255,.18); border: none; color: white;
      border-radius: 8px; padding: 4px 10px; cursor: pointer; font-size: 15px;
    }

    /* Suggestions */
    #chat-suggestions {
      padding: 10px 12px 0; display: flex; flex-wrap: wrap; gap: 6px;
    }
    .suggestion-btn {
      background: var(--bg); border: 1px solid var(--border); color: var(--green);
      border-radius: 20px; padding: 5px 11px; font-size: 12px; cursor: pointer;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
    }
    .suggestion-btn:hover { background: var(--green2); color: white; border-color: var(--green2); }

    /* Messages */
    #chat-messages {
      flex: 1; overflow-y: auto; padding: 12px; display: flex;
      flex-direction: column; gap: 10px; max-height: 320px; min-height: 180px;
    }
    .msg { max-width: 86%; display: flex; flex-direction: column; gap: 2px; }
    .msg.user { align-self: flex-end; align-items: flex-end; }
    .msg.assistant { align-self: flex-start; align-items: flex-start; }
    .bubble {
      padding: 10px 13px; border-radius: 14px; font-size: 13.5px;
      line-height: 1.55; word-break: break-word;
    }
    .msg.user    .bubble { background: var(--green2); color: white; border-bottom-right-radius: 4px; }
    .msg.assistant .bubble {
      background: var(--bg); color: var(--text);
      border: 1px solid var(--border); border-bottom-left-radius: 4px;
    }
    .tools-line {
      font-size: 11px; color: var(--muted); padding: 0 4px;
    }

    /* Typing indicator */
    .typing-bubble { display: flex; gap: 4px; align-items: center; padding: 10px 14px; }
    .typing-dot {
      width: 7px; height: 7px; background: var(--muted); border-radius: 50%;
      animation: bounce 1.1s infinite;
    }
    .typing-dot:nth-child(2) { animation-delay: .18s; }
    .typing-dot:nth-child(3) { animation-delay: .36s; }
    @keyframes bounce { 0%,80%,100% { transform: translateY(0); } 40% { transform: translateY(-7px); } }

    /* Input area */
    #chat-input-row {
      display: flex; gap: 8px; padding: 10px 12px;
      border-top: 1px solid var(--border); background: var(--surface);
    }
    #chat-input {
      flex: 1; border: 1px solid var(--border); border-radius: 10px;
      padding: 8px 12px; font-size: 13px; resize: none; background: var(--bg);
      color: var(--text); font-family: inherit; outline: none;
      max-height: 90px; overflow-y: auto;
    }
    #chat-input:focus { border-color: var(--green2); }
    #chat-send {
      background: var(--green2); color: white; border: none;
      border-radius: 10px; padding: 0 14px; font-size: 18px;
      cursor: pointer; flex-shrink: 0;
    }
    #chat-send:hover { background: var(--green); }
    #chat-send:disabled { opacity: .4; cursor: not-allowed; }
    #chat-char-count { font-size: 10px; color: var(--muted); padding: 0 4px 6px; text-align: right; }
  </style>

  <!-- Floating button -->
  <button id="chat-fab" onclick="toggleChat()" title="Ask AgriBot">
    🌾
    <span class="badge" id="chat-badge">1</span>
  </button>

  <!-- Chat panel -->
  <div id="chat-panel">
    <div id="chat-header">
      <div>
        <div class="title">🤖 AgriBot Assistant</div>
        <div class="subtitle">Ask about prices, profits & where to sell</div>
      </div>
      <button id="chat-close" onclick="toggleChat()">✕</button>
    </div>

    <div id="chat-suggestions">
      <button class="suggestion-btn" onclick="sendSuggestion(this)">Where should I sell my potato from Amritsar?</button>
      <button class="suggestion-btn" onclick="sendSuggestion(this)">Is it profitable to sell tomato in Delhi at 2200 if I bought at 1800?</button>
      <button class="suggestion-btn" onclick="sendSuggestion(this)">How reliable are your predictions?</button>
    </div>

    <div id="chat-messages"></div>
    <div id="chat-char-count">0 / 500</div>

    <div id="chat-input-row">
      <textarea id="chat-input" rows="1" placeholder="Ask about crops, prices, profits…"
        maxlength="500" onkeydown="chatKeyDown(event)" oninput="updateCharCount()"></textarea>
      <button id="chat-send" onclick="sendChat()">➤</button>
    </div>
  </div>

  <script>
  // ── State ───────────────────────────────────────────────────────────────────
  let chatHistory = [];
  let chatOpen    = false;
  let chatBusy    = false;

  // ── Toggle panel ────────────────────────────────────────────────────────────
  function toggleChat() {
    chatOpen = !chatOpen;
    document.getElementById('chat-panel').classList.toggle('open', chatOpen);
    document.getElementById('chat-fab').textContent = chatOpen ? '✕' : '🌾';
    document.getElementById('chat-badge').style.display = 'none';
    if (chatOpen && chatHistory.length === 0) {
      appendMsg('assistant',
        '👋 Namaste! I am AgriBot.\n\nAsk me where to sell your crop, check a profit calculation, or see forecast prices.\n\nAll my numbers come directly from your ML models — I never make them up.',
        []);
    }
    if (chatOpen) setTimeout(() => document.getElementById('chat-input').focus(), 100);
  }

  // ── Char counter ─────────────────────────────────────────────────────────────
  function updateCharCount() {
    const len = document.getElementById('chat-input').value.length;
    document.getElementById('chat-char-count').textContent = len + ' / 500';
  }

  // ── Enter to send (Shift+Enter = newline) ────────────────────────────────────
  function chatKeyDown(e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendChat(); }
  }

  // ── Suggestion pill ──────────────────────────────────────────────────────────
  function sendSuggestion(btn) {
    document.getElementById('chat-input').value = btn.textContent.trim();
    updateCharCount();
    sendChat();
  }

  // ── Append a message bubble ──────────────────────────────────────────────────
  function appendMsg(role, text, toolsUsed) {
    const box = document.getElementById('chat-messages');
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + role;

    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    // Simple markdown-like: newlines → <br>, **bold**
    bubble.innerHTML = text
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      .replace(/\*\*(.*?)\*\*/g,'<strong>$1</strong>')
      .replace(/\n/g,'<br>');
    wrap.appendChild(bubble);

    if (toolsUsed && toolsUsed.length) {
      const tl = document.createElement('div');
      tl.className = 'tools-line';
      tl.textContent = '📊 Based on: ' + [...new Set(toolsUsed)].join(', ');
      wrap.appendChild(tl);
    }
    box.appendChild(wrap);
    box.scrollTop = box.scrollHeight;
    chatHistory.push({role, content: text});
  }

  // ── Typing indicator ─────────────────────────────────────────────────────────
  function showTyping() {
    const box = document.getElementById('chat-messages');
    const wrap = document.createElement('div');
    wrap.className = 'msg assistant'; wrap.id = 'typing-indicator';
    const bubble = document.createElement('div');
    bubble.className = 'bubble typing-bubble';
    bubble.innerHTML = '<div class="typing-dot"></div><div class="typing-dot"></div><div class="typing-dot"></div>';
    wrap.appendChild(bubble);
    box.appendChild(wrap);
    box.scrollTop = box.scrollHeight;
  }
  function hideTyping() {
    const el = document.getElementById('typing-indicator');
    if (el) el.remove();
  }

  // ── Send ─────────────────────────────────────────────────────────────────────
  async function sendChat() {
    if (chatBusy) return;
    const input = document.getElementById('chat-input');
    const msg   = input.value.trim();
    if (!msg) return;

    // Open panel if closed (e.g. triggered by suggestion)
    if (!chatOpen) toggleChat();

    input.value = '';
    updateCharCount();
    appendMsg('user', msg, []);
    chatBusy = true;
    document.getElementById('chat-send').disabled = true;
    showTyping();

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          message: msg,
          history: chatHistory.slice(-11, -1)   // last 10 (excluding the one just added)
        })
      });
      const data = await res.json();
      hideTyping();
      appendMsg('assistant', data.reply || 'Sorry, I could not get a response.', data.tools_used || []);
    } catch (err) {
      hideTyping();
      appendMsg('assistant', '⚠️ Network error. Please check the server is running.', []);
    } finally {
      chatBusy = false;
      document.getElementById('chat-send').disabled = false;
      input.focus();
    }
  }

  // ── Auto-refresh: skip if chat is open (preserves conversation) ─────────────
  const _origCountdown = 60;
  let _cd = _origCountdown;
  const _timer = setInterval(() => {
    _cd--;
    const el = document.getElementById('refresh-timer');
    if (el) el.textContent = `Auto-refresh in ${_cd}s`;
    if (_cd <= 0) {
      if (!chatOpen) {
        location.reload();
      } else {
        // Chat is open: silently reload data in background, don't disrupt chat
        _cd = _origCountdown;
        loadAll();   // defined in the main script above
      }
    }
  }, 1000);
  </script>
</body>
</html>"""


class DashboardHandler(BaseHTTPRequestHandler):
    def send_json(self, value, status=200):
        body = json.dumps(value, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/":
            body = page_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return

        if path.startswith("/results/"):
            name = Path(path[len("/results/"):]).name
            file_path = RESULTS_DIR / name
            if file_path.is_file():
                ct = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(file_path.stat().st_size))
                self.end_headers()
                return

        self.send_error(404)

    def do_GET(self):
        parsed = urlparse(self.path)
        path   = unquote(parsed.path)

        if path == "/":
            body = page_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path.startswith("/api/csv/"):
            name = Path(path[len("/api/csv/"):]).name
            self.send_json(read_csv(name))
            return

        if path == "/api/files":
            files = sorted(item.name for item in RESULTS_DIR.iterdir() if item.is_file()) \
                    if RESULTS_DIR.exists() else []
            self.send_json(files)
            return

        if path == "/api/summary":
            text = ""
            sp = RESULTS_DIR / "progress_summary.txt"
            if sp.exists():
                text = sp.read_text(encoding="utf-8")
            backtest   = read_csv("table_arbitrage_backtest.csv")
            all_row    = next((r for r in backtest if (r.get("crop") or r.get("") or "").strip() == "ALL"), {})

            def clean_metric(val):
                if val is None:
                    return ""
                s = str(val).strip()
                if s.lower() in ("nan", "null", "none"):
                    return ""
                return s

            avg_profit = clean_metric(all_row.get("profit_ai", ""))
            pick_acc   = clean_metric(all_row.get("pick_accuracy_%", "")).rstrip("%")

            # Fallback to progress_summary.txt if CSV didn't yield values
            if not avg_profit and text:
                import re
                m = re.search(r"AI strategy avg profit Rs\s*([0-9.]+)", text)
                if m:
                    avg_profit = m.group(1)
            if not pick_acc and text:
                import re
                m = re.search(r"Pick accuracy.*?:\s*([0-9.]+)", text)
                if m:
                    pick_acc = m.group(1)

            comparison = read_csv("table_model_comparison.csv")
            tuned      = [r for r in comparison if r.get("stage") == "tuned"]
            best       = min(tuned, key=lambda r: float(r.get("RMSE", "9999"))) if tuned else {}

            # Data source & Last updated
            data_source = "synthetic"
            last_updated = ""
            if text:
                import re
                m_src = re.search(r"Data source\s*:\s*([a-zA-Z]+)", text)
                if m_src:
                    data_source = m_src.group(1).strip().lower()
                m_upd = re.search(r"Last updated\s*:\s*(.+)", text)
                if m_upd:
                    last_updated = m_upd.group(1).strip()

            if not last_updated and sp.exists():
                from datetime import datetime
                last_updated = datetime.fromtimestamp(sp.stat().st_mtime).strftime("%Y-%m-%d %H:%M")

            # Count pairs
            all_results = read_csv("model_results_all.csv")
            pairs = len(set(r.get("key", "") for r in all_results if r.get("stage") == "tuned"))
            # Row count from processed real/fallback dataset first, then legacy CSV
            dataset = DATA_DIR / "processed" / "prices_all.csv"
            if not dataset.exists():
                dataset = DATA_DIR / "mandi_prices.csv"
            total_rows = ""
            if dataset.exists():
                try:
                    with dataset.open(encoding="utf-8") as f:
                        total_rows = f"{max(0, sum(1 for _ in f) - 1):,}"
                except Exception:
                    pass
            self.send_json({
                "text":          text,
                "data_source":   data_source,
                "last_updated":  last_updated,
                "best_rmse":     clean_metric(best.get("RMSE", "")),
                "best_mape":     clean_metric(best.get("MAPE", "")),
                "avg_profit":    avg_profit,
                "pick_accuracy": pick_acc,
                "pairs":         str(pairs) if pairs else "",
                "total_rows":    total_rows,
            })
            return

        if path.startswith("/results/"):
            name      = Path(path[len("/results/"):]).name
            file_path = RESULTS_DIR / name
            if not file_path.is_file():
                self.send_error(404)
                return
            body = file_path.read_bytes()
            ct   = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path   = unquote(parsed.path)

        if path == "/api/chat":
            # Read body
            try:
                length = int(self.headers.get("Content-Length", 0))
                raw    = self.rfile.read(length)
                body   = json.loads(raw.decode("utf-8"))
            except Exception:
                self.send_json({"reply": "Invalid request body.", "tools_used": []}, status=400)
                return

            message = str(body.get("message", "")).strip()[:500]
            history = body.get("history", [])
            if not isinstance(history, list):
                history = []

            # Get caller IP for rate limiting
            client_ip = self.headers.get("X-Forwarded-For", self.client_address[0])

            try:
                result = run_chat(message, history, client_ip)
            except Exception as e:
                logging.error(f"/api/chat error: {e}")
                result = {"reply": "Sorry, something went wrong. Please try again.", "tools_used": []}

            self.send_json(result)
            return

        self.send_error(405, "Method Not Allowed")

    def log_message(self, fmt, *args):
        return


if __name__ == "__main__":
    port = 8000
    server = ThreadingHTTPServer(("0.0.0.0", port), DashboardHandler)
    print(f"🌾 AgriArbitrage Dashboard v2.0 → http://localhost:{port}")
    server.serve_forever()
