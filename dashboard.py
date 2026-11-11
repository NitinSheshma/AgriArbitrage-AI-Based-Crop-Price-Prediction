import csv
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote


BASE_DIR = Path(__file__).resolve().parent
RESULTS_DIR = BASE_DIR / "results"


def read_csv(name):
    path = RESULTS_DIR / name
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def page_html():
    return r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>AgriArbitrage Dashboard</title>
  <style>
    :root { --green:#167a4a; --dark:#143c2a; --paper:#f5f7f4; --line:#dce5df; }
    * { box-sizing:border-box; }
    body { margin:0; font-family:Segoe UI,Arial,sans-serif; background:var(--paper); color:#183126; }
    header { background:linear-gradient(135deg,#123d29,#1c8051); color:white; padding:28px 5%; }
    header h1 { margin:0 0 6px; font-size:32px; }
    header p { margin:0; opacity:.85; }
    main { max-width:1250px; margin:auto; padding:24px; }
    .notice { background:#fff8d9; border-left:4px solid #e7b93b; padding:12px 16px; border-radius:8px; margin-bottom:20px; }
    .cards { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:14px; margin-bottom:24px; }
    .card { background:white; border:1px solid var(--line); border-radius:12px; padding:18px; box-shadow:0 3px 12px rgba(20,60,42,.06); }
    .card span { color:#718078; font-size:13px; }
    .card strong { display:block; margin-top:6px; font-size:24px; color:var(--green); }
    section { background:white; border:1px solid var(--line); border-radius:12px; margin-bottom:22px; padding:18px; overflow:hidden; }
    h2 { margin:0 0 14px; font-size:21px; }
    .graphs { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:14px; }
    .graph { border:1px solid var(--line); border-radius:10px; overflow:hidden; }
    .graph img { width:100%; height:260px; object-fit:contain; background:white; cursor:zoom-in; }
    .graph a { display:block; text-decoration:none; color:var(--dark); font-weight:600; padding:10px; text-align:center; }
    table { border-collapse:collapse; width:100%; font-size:14px; }
    th { background:#edf4ef; color:#315744; text-align:left; }
    th,td { border-bottom:1px solid var(--line); padding:9px 10px; }
    tr:hover td { background:#f8fbf9; }
    .table-wrap { overflow:auto; max-height:520px; }
    .tabs { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px; }
    button { border:1px solid var(--line); background:white; color:var(--dark); border-radius:8px; padding:8px 12px; cursor:pointer; }
    button.active { background:var(--green); border-color:var(--green); color:white; }
    pre { background:#173728; color:#edf8f1; padding:16px; border-radius:8px; white-space:pre-wrap; }
    .downloads { display:flex; gap:10px; flex-wrap:wrap; }
    .downloads a { text-decoration:none; border:1px solid var(--line); border-radius:8px; padding:8px 12px; color:var(--green); }
    .yes { color:white!important; background:var(--green); border-radius:12px; padding:3px 8px; }
    @media (max-width:900px) { .cards { grid-template-columns:repeat(2,1fr); } .graphs { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <header>
    <h1>AgriArbitrage AI Dashboard</h1>
    <p>Crop price forecasting, model comparison, and mandi arbitrage recommendations</p>
  </header>
  <main>
    <div class="notice"><strong>Demo data notice:</strong> The current results use synthetic data until real mandi data is configured.</div>
    <div class="cards">
      <div class="card"><span>Tuned model RMSE</span><strong id="rmse">Loading...</strong></div>
      <div class="card"><span>AI average profit</span><strong id="profit">Loading...</strong></div>
      <div class="card"><span>Mandi pick accuracy</span><strong id="accuracy">Loading...</strong></div>
      <div class="card"><span>Series analyzed</span><strong>9</strong></div>
    </div>

    <section>
      <h2>Graphs</h2>
      <div class="graphs">
        <div class="graph"><img src="/results/graph_tuning_before_after.png" alt="Tuning comparison"><a href="/results/graph_tuning_before_after.png" target="_blank">Tuning: before vs after</a></div>
        <div class="graph"><img src="/results/graph_actual_vs_predicted.png" alt="Actual vs predicted"><a href="/results/graph_actual_vs_predicted.png" target="_blank">Actual vs predicted</a></div>
        <div class="graph"><img src="/results/graph_arbitrage_profit.png" alt="Arbitrage profit"><a href="/results/graph_arbitrage_profit.png" target="_blank">Arbitrage profit comparison</a></div>
      </div>
    </section>

    <section>
      <h2>Latest Recommendations</h2>
      <div id="recommendations" class="table-wrap"></div>
    </section>

    <section>
      <h2>Result Tables</h2>
      <div class="tabs">
        <button class="active" data-table="table_model_comparison.csv">Model comparison</button>
        <button data-table="table_arbitrage_backtest.csv">Arbitrage backtest</button>
        <button data-table="table_parameters.csv">Best parameters</button>
        <button data-table="model_results_all.csv">All model results</button>
      </div>
      <div id="datatable" class="table-wrap"></div>
    </section>

    <section>
      <h2>Progress Summary</h2>
      <pre id="summary">Loading...</pre>
    </section>

    <section>
      <h2>Downloads</h2>
      <div class="downloads" id="downloads"></div>
    </section>
  </main>
  <script>
    function escapeHtml(value) {
      return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }
    function renderTable(rows) {
      if (!rows.length) return '<p>No data available.</p>';
      const cols = Object.keys(rows[0]);
      let html = '<table><thead><tr>' + cols.map(c => `<th>${escapeHtml(c)}</th>`).join('') + '</tr></thead><tbody>';
      for (const row of rows) {
        html += '<tr>' + cols.map(c => {
          const value = row[c] ?? '';
          return `<td>${c === 'recommended' && value.toLowerCase() === 'true' ? '<span class="yes">Recommended</span>' : escapeHtml(value)}</td>`;
        }).join('') + '</tr>';
      }
      return html + '</tbody></table>';
    }
    async function loadTable(name) {
      const response = await fetch('/api/csv/' + encodeURIComponent(name));
      const rows = await response.json();
      document.getElementById('datatable').innerHTML = renderTable(rows);
    }
    document.querySelectorAll('button[data-table]').forEach(button => {
      button.onclick = () => {
        document.querySelectorAll('button[data-table]').forEach(b => b.classList.remove('active'));
        button.classList.add('active');
        loadTable(button.dataset.table);
      };
    });
    fetch('/api/summary').then(r => r.json()).then(data => {
      document.getElementById('summary').textContent = data.text || 'No summary available.';
      document.getElementById('rmse').textContent = data.best_rmse ? data.best_rmse : 'N/A';
      document.getElementById('profit').textContent = data.avg_profit ? 'Rs ' + data.avg_profit + '/qtl' : 'N/A';
      document.getElementById('accuracy').textContent = data.pick_accuracy ? data.pick_accuracy + '%' : 'N/A';
    });
    fetch('/api/csv/arbitrage_recommendation_latest.csv').then(r => r.json()).then(rows => {
      document.getElementById('recommendations').innerHTML = renderTable(rows);
    });
    loadTable('table_model_comparison.csv');
    fetch('/api/files').then(r => r.json()).then(files => {
      document.getElementById('downloads').innerHTML = files.map(file =>
        `<a href="/results/${encodeURIComponent(file)}" download>${escapeHtml(file)}</a>`
      ).join('');
    });
  </script>
</body>
</html>"""


class DashboardHandler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.do_GET_silent()

    def do_GET_silent(self):
        path = unquote(self.path.split("?", 1)[0])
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
                body = file_path.read_bytes()
                content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return
        self.send_error(404)

    def send_json(self, value, status=200):
        body = json.dumps(value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = unquote(self.path.split("?", 1)[0])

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
            files = sorted(item.name for item in RESULTS_DIR.iterdir() if item.is_file()) if RESULTS_DIR.exists() else []
            self.send_json(files)
            return

        if path == "/api/summary":
            text = ""
            summary_path = RESULTS_DIR / "progress_summary.txt"
            if summary_path.exists():
                text = summary_path.read_text(encoding="utf-8")
            backtest = read_csv("table_arbitrage_backtest.csv")
            all_row = next((row for row in backtest if row.get("crop") == "ALL"), {})
            comparison = read_csv("table_model_comparison.csv")
            tuned = [row for row in comparison if row.get("stage") == "tuned" and row.get("model")]
            best = min(tuned, key=lambda row: float(row.get("RMSE", "999999"))) if tuned else {}
            self.send_json({
                "text": text,
                "best_rmse": str(best.get("RMSE", "")),
                "avg_profit": str(all_row.get("profit_ai", "")),
                "pick_accuracy": str(all_row.get("pick_accuracy_%", "")),
            })
            return

        if path.startswith("/results/"):
            name = Path(path[len("/results/"):]).name
            file_path = RESULTS_DIR / name
            if not file_path.is_file():
                self.send_error(404, "Result file not found")
                return
            content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            body = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_error(404, "Page not found")

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8000), DashboardHandler)
    print("AgriArbitrage dashboard running at http://localhost:8000")
    server.serve_forever()
