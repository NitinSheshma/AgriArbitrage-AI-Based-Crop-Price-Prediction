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
import ipaddress
import json
import logging
import mimetypes
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import timedelta
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, parse_qs, urlparse

from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BASE_DIR    = Path(__file__).resolve().parent
RESULTS_DIR = BASE_DIR / "results"
DATA_DIR    = BASE_DIR / "data"
RAW_DIR     = DATA_DIR / "raw"
load_dotenv(BASE_DIR / ".env")

_SESSION_COOKIE_NAME = "agri_session"
_SESSION_DURATION = timedelta(days=5)
_firebase_admin_lock = threading.Lock()


def _firebase_admin_modules():
    try:
        import firebase_admin
        from firebase_admin import auth, credentials
        from google.auth.exceptions import DefaultCredentialsError
    except ImportError as error:
        raise RuntimeError(
            "Firebase Admin is unavailable. Install project requirements and restart the dashboard."
        ) from error

    project_id = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
    if not project_id:
        raise RuntimeError("Set FIREBASE_PROJECT_ID in the project .env file.")

    with _firebase_admin_lock:
        try:
            app = firebase_admin.get_app()
        except ValueError:
            credential_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
            if credential_path:
                service_account = Path(credential_path).expanduser()
                if not service_account.is_file():
                    raise RuntimeError(
                        "GOOGLE_APPLICATION_CREDENTIALS must point to an existing service-account JSON file."
                    )
                try:
                    credential = credentials.Certificate(str(service_account))
                except ValueError as error:
                    raise RuntimeError(
                        "GOOGLE_APPLICATION_CREDENTIALS is not a valid Firebase service-account file."
                    ) from error
            else:
                try:
                    credential = credentials.ApplicationDefault()
                except DefaultCredentialsError as error:
                    raise RuntimeError(
                        "Set GOOGLE_APPLICATION_CREDENTIALS to a Firebase service-account JSON file "
                        "or configure Google Application Default Credentials."
                    ) from error
            try:
                app = firebase_admin.initialize_app(
                    credential,
                    {"projectId": project_id},
                )
            except DefaultCredentialsError as error:
                raise RuntimeError(
                    "Google Application Default Credentials could not be loaded."
                ) from error
            except ValueError as error:
                raise RuntimeError(
                    "Firebase Admin could not initialize. Check FIREBASE_PROJECT_ID and server credentials."
                ) from error

        if app.project_id and app.project_id != project_id:
            raise RuntimeError(
                "The Firebase Admin credentials do not match FIREBASE_PROJECT_ID."
            )

    return firebase_admin, auth


def _firebase_client_config():
    project_id = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
    return {
        "apiKey": os.environ.get("FIREBASE_API_KEY", "").strip(),
        "authDomain": os.environ.get(
            "FIREBASE_AUTH_DOMAIN", f"{project_id}.firebaseapp.com" if project_id else ""
        ).strip(),
        "projectId": project_id,
        "appId": os.environ.get("FIREBASE_APP_ID", "").strip(),
    }


_WATCHLIST_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_market_watchlist (
    uid TEXT NOT NULL,
    crop TEXT NOT NULL,
    mandi TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (uid, crop, mandi)
)
"""


def _watchlist_connection():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATA_DIR / "user_watchlists.sqlite3", timeout=5)
    try:
        connection.execute(_WATCHLIST_SCHEMA)
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def _watchlist_rows(uid):
    try:
        with closing(_watchlist_connection()) as connection:
            with connection:
                rows = connection.execute(
                    "SELECT crop, mandi FROM user_market_watchlist WHERE uid = ? "
                    "ORDER BY created_at DESC, rowid DESC",
                    (uid,),
                ).fetchall()
    except sqlite3.Error as error:
        raise RuntimeError("The saved market watchlist could not be read.") from error
    return [{"crop": crop, "mandi": mandi} for crop, mandi in rows]


def _update_watchlist(uid, action, crop, mandi):
    try:
        with closing(_watchlist_connection()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if action == "save":
                    existing = connection.execute(
                        "SELECT 1 FROM user_market_watchlist WHERE uid = ? AND crop = ? AND mandi = ?",
                        (uid, crop, mandi),
                    ).fetchone()
                    count = connection.execute(
                        "SELECT COUNT(*) FROM user_market_watchlist WHERE uid = ?", (uid,)
                    ).fetchone()[0]
                    if existing is None and count >= 20:
                        raise ValueError("A watchlist can contain up to 20 crop-market pairs.")
                    connection.execute(
                        "INSERT OR IGNORE INTO user_market_watchlist (uid, crop, mandi) VALUES (?, ?, ?)",
                        (uid, crop, mandi),
                    )
                elif action == "remove":
                    connection.execute(
                        "DELETE FROM user_market_watchlist WHERE uid = ? AND crop = ? AND mandi = ?",
                        (uid, crop, mandi),
                    )
                else:
                    raise ValueError("Choose whether to save or remove a market.")
    except sqlite3.Error as error:
        raise RuntimeError("The saved market watchlist could not be updated.") from error
    return _watchlist_rows(uid)


def login_html(server_error=""):
    config = json.dumps(_firebase_client_config()).replace("<", "\\u003c")
    error = json.dumps(server_error).replace("<", "\\u003c")
    return _LOGIN_PAGE.replace("__FIREBASE_CONFIG__", config).replace(
        "__SERVER_AUTH_ERROR__", error
    )


_LOGIN_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Sign in | AgriArbitrage</title>
  <style>
    * { box-sizing: border-box; }
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
      background: linear-gradient(135deg, #edf5ee, #dcebdd); color: #1a2e22;
      font: 15px "Segoe UI", Arial, sans-serif; }
    .card { width: min(100%, 470px); padding: 32px; border-radius: 18px; background: #fff;
      box-shadow: 0 12px 40px rgba(20, 60, 30, .14); }
    h1 { margin: 0 0 8px; color: #1b6b3a; font-size: 26px; }
    .intro, .help { color: #627568; line-height: 1.5; }
    .intro { margin: 0 0 24px; }
    .field { display: grid; gap: 7px; margin: 14px 0; font-weight: 600; }
    input { width: 100%; padding: 12px; border: 1px solid #cbd9ce; border-radius: 8px;
      font: inherit; }
    button { width: 100%; margin-top: 10px; padding: 12px 14px; border: 0; border-radius: 8px;
      background: #1b6b3a; color: white; font: inherit; font-weight: 700; cursor: pointer; }
    button.secondary { background: #fff; color: #1b6b3a; border: 1px solid #1b6b3a; }
    button:disabled { opacity: .55; cursor: not-allowed; }
    .divider { display: flex; align-items: center; gap: 12px; margin: 20px 0;
      color: #829087; font-size: 13px; }
    .divider::before, .divider::after { content: ""; height: 1px; flex: 1; background: #e1e9e3; }
    .help { margin: 18px 0 0; font-size: 12px; }
    #login-status { display: none; margin-top: 16px; padding: 11px 12px; border-radius: 8px;
      background: #edf5ee; color: #1a5730; line-height: 1.45; overflow-wrap: anywhere; }
    #login-status.error { display: block; background: #fff0ee; color: #a5281b; }
    #login-status.visible { display: block; }
    #recaptcha-container { margin-top: 12px; overflow-x: auto; }
    #otp-section[hidden] { display: none; }
    @media (max-width: 520px) { .card { padding: 24px 20px; } }
  </style>
</head>
<body>
  <main class="card">
    <h1>🌾 AgriArbitrage</h1>
    <p class="intro">Sign in to view your crop-market dashboard.</p>
    <button id="google-button" class="secondary" type="button">Continue with Google</button>
    <div class="divider">or use email</div>
    <form id="email-form">
      <label class="field">Email
        <input id="email" type="email" autocomplete="email" required>
      </label>
      <label class="field">Password
        <input id="password" type="password" autocomplete="current-password" minlength="6" required>
      </label>
      <button id="email-signin" type="submit">Sign in with email</button>
      <button id="email-signup" class="secondary" type="button">Create an account</button>
    </form>
    <div class="divider">or verify your phone</div>
    <label class="field">Phone number (include country code)
      <input id="phone" type="tel" autocomplete="tel" placeholder="+14155552671">
    </label>
    <div id="recaptcha-container"></div>
    <button id="send-code" class="secondary" type="button">Send verification code</button>
    <div id="otp-section" hidden>
      <label class="field">Verification code
        <input id="otp-code" type="text" inputmode="numeric" autocomplete="one-time-code">
      </label>
      <button id="verify-code" type="button">Verify and sign in</button>
    </div>
    <div id="login-status" role="status" aria-live="polite"></div>
    <p class="help">Phone sign-in may create your account the first time you verify your number.
      Google and phone sign-in are provided by Firebase Authentication.</p>
  </main>
  <script type="module">
    const config = __FIREBASE_CONFIG__;
    const serverError = __SERVER_AUTH_ERROR__;
    const status = document.getElementById('login-status');
    function showStatus(message, isError = false) {
      status.textContent = message;
      status.className = isError ? 'error' : 'visible';
    }
    if (serverError) showStatus(serverError, true);

    if (!config.apiKey || !config.authDomain || !config.projectId || !config.appId) {
      showStatus('Firebase web settings are missing. Add FIREBASE_API_KEY, FIREBASE_AUTH_DOMAIN, FIREBASE_PROJECT_ID, and FIREBASE_APP_ID to .env, then restart.', true);
      document.querySelectorAll('button').forEach(button => button.disabled = true);
    } else {
      try {
        const appSdk = await import('https://www.gstatic.com/firebasejs/10.12.2/firebase-app.js');
        const authSdk = await import('https://www.gstatic.com/firebasejs/10.12.2/firebase-auth.js');
        const app = appSdk.initializeApp(config);
        const auth = authSdk.getAuth(app);
        if (new URLSearchParams(location.search).get('signed_out') === '1') {
          await authSdk.signOut(auth);
          history.replaceState(null, '', '/login');
          showStatus('You have been signed out.', false);
        }
        const googleProvider = new authSdk.GoogleAuthProvider();
        let recaptchaVerifier = null;
        let confirmation = null;

        async function createDashboardSession(user) {
          const idToken = await user.getIdToken(true);
          const response = await fetch('/api/session', {
            method: 'POST',
            headers: { 'Authorization': `Bearer ${idToken}` }
          });
          if (!response.ok) {
            const result = await response.json().catch(() => ({}));
            throw new Error(result.error || 'Could not start a dashboard session.');
          }
          location.replace('/');
        }

        document.getElementById('google-button').addEventListener('click', async () => {
          try {
            const result = await authSdk.signInWithPopup(auth, googleProvider);
            await createDashboardSession(result.user);
          } catch (error) {
            showStatus(error.message || 'Google sign-in failed.', true);
          }
        });

        document.getElementById('email-form').addEventListener('submit', async event => {
          event.preventDefault();
          try {
            const result = await authSdk.signInWithEmailAndPassword(
              auth, document.getElementById('email').value.trim(),
              document.getElementById('password').value
            );
            await createDashboardSession(result.user);
          } catch (error) {
            showStatus(error.message || 'Email sign-in failed.', true);
          }
        });

        document.getElementById('email-signup').addEventListener('click', async () => {
          try {
            const result = await authSdk.createUserWithEmailAndPassword(
              auth, document.getElementById('email').value.trim(),
              document.getElementById('password').value
            );
            await createDashboardSession(result.user);
          } catch (error) {
            showStatus(error.message || 'Account creation failed.', true);
          }
        });

        document.getElementById('send-code').addEventListener('click', async () => {
          try {
            const phone = document.getElementById('phone').value.trim();
            if (!phone) throw new Error('Enter a phone number with its country code.');
            if (!recaptchaVerifier) {
              recaptchaVerifier = new authSdk.RecaptchaVerifier(
                auth, 'recaptcha-container', { size: 'normal' }
              );
            }
            confirmation = await authSdk.signInWithPhoneNumber(auth, phone, recaptchaVerifier);
            document.getElementById('otp-section').hidden = false;
            showStatus('Verification code sent. Check your phone.');
          } catch (error) {
            if (recaptchaVerifier) {
              await recaptchaVerifier.clear();
              recaptchaVerifier = null;
            }
            showStatus(error.message || 'Could not send the verification code.', true);
          }
        });

        document.getElementById('verify-code').addEventListener('click', async () => {
          try {
            if (!confirmation) throw new Error('Request a verification code first.');
            const result = await confirmation.confirm(
              document.getElementById('otp-code').value.trim()
            );
            await createDashboardSession(result.user);
          } catch (error) {
            showStatus(error.message || 'Phone verification failed.', true);
          }
        });
      } catch (error) {
        showStatus(`Firebase sign-in could not load: ${error.message || error}`, true);
      }
    }
  </script>
</body>
</html>"""

# ── Lazy-load chat engine (safe if groq not installed yet) ───────────────────
try:
    from chat_engine import CHAT_LANGUAGES, run_chat
    CHAT_ENABLED = True
except ImportError as _ce:
    logging.warning(f"chat_engine import failed: {_ce}")
    CHAT_ENABLED = False
    CHAT_LANGUAGES = {"en": "English", "pa": "Punjabi", "hi": "Hindi", "mr": "Marathi", "bn": "Bengali", "ta": "Tamil"}
    def run_chat(message, history, client_ip="", language="en"):
        return {"reply": "Chat engine not available. Check chat_engine.py and dependencies.", "tools_used": []}


def read_csv(name, folder=None):
    folder = folder or RESULTS_DIR
    path   = folder / name
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _live_price_payload():
    rows = read_csv("agmarknet_raw.csv", RAW_DIR)
    rows = [
        row for row in rows
        if row.get("date") and row.get("price")
        and row.get("data_source", "").strip().lower() == "real"
    ]
    latest_by_crop = {}
    for row in rows:
        crop = row.get("crop", "")
        if crop not in latest_by_crop or row["date"] > latest_by_crop[crop]:
            latest_by_crop[crop] = row["date"]
    latest_rows = [
        row for row in rows
        if row.get("date") == latest_by_crop.get(row.get("crop", ""))
    ]
    latest_rows.sort(key=lambda row: (row.get("crop", ""), row.get("mandi", "")))
    history = sorted(rows, key=lambda row: row["date"])[-5000:]
    return {
        "available": bool(latest_rows),
        "latest_date": max(latest_by_crop.values(), default=""),
        "displayed_observations": len(latest_rows),
        "records": latest_rows,
        "history": history,
    }


_LIVE_REFRESH_COOLDOWN_SECONDS = 60
_live_refresh_lock = threading.Lock()
_last_live_refresh_at = 0.0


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
    .header-right label { color: white; font-size: 12px; }
    .refresh-badge { font-size: 11px; opacity: .7; color: white; }
    .language-select { background: rgba(255,255,255,.15); border: 1px solid rgba(255,255,255,.3);
                       color: white; padding: 6px 8px; border-radius: 8px; cursor: pointer; font-size: 13px; }
    .language-select option { color: #1a2e22; background: white; }
    .theme-btn {
      background: rgba(255,255,255,.15); border: 1px solid rgba(255,255,255,.3);
      color: white; padding: 6px 14px; border-radius: 20px; cursor: pointer; font-size: 13px;
    }
    .theme-btn:hover { background: rgba(255,255,255,.25); }
    .logout-btn {
      background: rgba(255,255,255,.15); border: 1px solid rgba(255,255,255,.3);
      color: white; padding: 6px 14px; border-radius: 20px; cursor: pointer; font-size: 13px;
    }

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
    .watchlist-card h2 { margin: 0 0 5px; padding: 0; border: 0; }
    .watchlist-card p { margin: 0 0 12px; color: var(--muted); font-size: 13px; }
    .watchlist-controls { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; }
    .watchlist-controls label { display: grid; gap: 5px; color: var(--muted); font-size: 12px; }
    .watchlist-controls select { min-width: 150px; padding: 8px; border: 1px solid var(--border);
      border-radius: 7px; background: var(--bg); color: var(--text); }
    .watchlist-controls button, .watchlist-item button { padding: 8px 12px; border: 0;
      border-radius: 7px; background: var(--green2); color: white; cursor: pointer; }
    #watchlist-status { display: block; min-height: 18px; margin: 8px 0 0; }
    #watchlist-items { display: flex; flex-wrap: wrap; gap: 8px; }
    .watchlist-item { display: inline-flex; align-items: center; gap: 8px; padding: 6px 8px;
      border: 1px solid var(--border); border-radius: 20px; background: var(--bg); font-size: 13px; }
    .watchlist-item button { padding: 3px 8px; background: transparent; color: var(--accent); }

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
    .recommendation-overview { border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin-bottom: 16px; background: var(--bg); }
    .recommendation-lead { font-size: 16px; line-height: 1.6; margin-bottom: 14px; }
    .recommendation-stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }
    .recommendation-stat { padding: 12px; border: 1px solid var(--border); border-radius: 9px; background: var(--surface); }
    .recommendation-stat label { display: block; color: var(--muted); font-size: 11px; text-transform: uppercase; font-weight: 600; margin-bottom: 5px; }
    .recommendation-stat strong { font-size: 17px; color: var(--green2); }
    .recommendation-stat input { width: 100%; max-width: 130px; padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); color: var(--text); }
    .price-outlook-card { margin-bottom: 16px; }
    .price-outlook-card canvas { height: 260px; max-height: none; }
    .recommendation-details-grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 16px; margin-bottom: 18px; }
    .recommendation-detail { min-width: 0; border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
    .recommendation-detail h3 { font-size: 15px; margin-bottom: 10px; }
    .recommendation-note { color: var(--muted); font-size: 12px; line-height: 1.5; margin-top: 8px; }
    .recommendation-detail table { font-size: 12px; }
    .recommendation-detail th, .recommendation-detail td { padding: 8px 7px; }
    .live-kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 16px; }
    .live-model-status { color: var(--muted); background: var(--bg); border: 1px solid var(--border); border-radius: 10px; padding: 14px; margin-top: 16px; line-height: 1.6; }
    .saved-analysis-note { margin: 0 0 18px; padding: 12px 14px; border-left: 4px solid var(--accent);
      border-radius: 6px; background: var(--bg); color: var(--muted); font-size: 13px; line-height: 1.5; }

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
    .status-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
    .refresh-live-btn { background: var(--green2); color: white; border: 0; border-radius: 8px; padding: 8px 12px; cursor: pointer; font-size: 12px; font-weight: 600; }
    .refresh-live-btn:disabled { opacity: .6; cursor: wait; }
    .refresh-live-status { color: var(--muted); font-size: 12px; }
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
      .recommendation-details-grid { grid-template-columns: 1fr; }
      .recommendation-stats { grid-template-columns: repeat(2, 1fr); }
      .live-kpi-grid { grid-template-columns: repeat(2, 1fr); }
    }
  </style>
</head>
<body>
  <header>
    <div>
      <h1 data-i18n="dashboardTitle">🌾 AgriArbitrage AI Dashboard</h1>
      <p data-i18n="dashboardSubtitle">Real Indian mandi price forecasting & profit optimization | v2.0</p>
    </div>
    <div class="header-right">
      <span class="refresh-badge" id="refresh-timer">Auto-refresh in 60s</span>
      <label for="language-select" data-i18n="languageLabel">Language</label>
      <select id="language-select" class="language-select" aria-label="Language">
        <option value="en">English</option>
        <option value="pa">ਪੰਜਾਬੀ</option>
        <option value="hi">हिन्दी</option>
        <option value="mr">मराठी</option>
        <option value="bn">বাংলা</option>
        <option value="ta">தமிழ்</option>
      </select>
      <button id="theme-button" class="theme-btn" onclick="toggleTheme()" data-i18n="darkMode">🌙 Dark Mode</button>
      <button class="logout-btn" onclick="logoutDashboard()">Sign out</button>
    </div>
  </header>

  <main>
    <!-- Data Source & Last Updated Strip -->
    <div class="status-strip">
      <div>
        <strong data-i18n="dataSource">Data source:</strong> <span id="data-source-badge">Loading...</span>
        <span style="margin:0 10px;color:var(--border);">|</span>
        <strong data-i18n="lastUpdated">Last updated:</strong> <span id="last-updated-text">–</span>
      </div>
      <div style="color:var(--muted);">
        <span data-i18n="records">Records:</span> <strong id="kpi-rows">–</strong>
      </div>
      <div class="status-actions">
        <button id="refresh-live-button" class="refresh-live-btn" type="button" onclick="refreshLivePrices()" data-i18n="refreshLive">Refresh Agmarknet</button>
        <span id="refresh-live-status" class="refresh-live-status" role="status" aria-live="polite"></span>
      </div>
    </div>

    <section id="live-market-panel" style="display:none;">
      <h2 data-i18n="liveTitle">Latest Agmarknet Observations</h2>
      <p id="live-market-note" style="font-size:13px;color:var(--muted);margin-bottom:12px;"></p>
      <div id="live-market-table" class="table-wrap"></div>
    </section>

    <section id="live-analytics-panel" style="display:none;">
      <h2>Agmarknet market charts</h2>
      <div class="live-kpi-grid">
        <div class="kpi"><label>Real observations</label><value id="live-kpi-observations">–</value></div>
        <div class="kpi"><label>Observation dates</label><value id="live-kpi-dates">–</value></div>
        <div class="kpi"><label>Crops covered</label><value id="live-kpi-crops">–</value></div>
        <div class="kpi"><label>Markets covered</label><value id="live-kpi-markets">–</value></div>
      </div>
      <div class="charts-2col">
        <div class="chart-card"><h3>Latest observed prices by crop and mandi (Rs/quintal)</h3><canvas id="chart-live-latest"></canvas></div>
        <div class="chart-card"><h3>Observed daily price trends by crop (Rs/quintal)</h3><canvas id="chart-live-history"></canvas></div>
      </div>
      <div id="live-model-status" class="live-model-status"></div>
    </section>

    <div id="analytics-dashboard" style="display:none;">
    <div id="saved-analysis-note" class="saved-analysis-note" style="display:none;">
      Previous pipeline results are shown below separately from live Agmarknet observations; saved charts and metrics may use historical or fallback data.
    </div>
    <!-- KPI Cards -->
    <div class="kpi-grid">
      <div class="kpi"><label data-i18n="kpiRmse">Tuned Model RMSE</label><value id="kpi-rmse">–</value><sub data-i18n="perQuintal">Rs/quintal</sub></div>
      <div class="kpi"><label data-i18n="kpiMape">MAPE</label><value id="kpi-mape">–</value><sub data-i18n="meanAbsPercent">mean abs % error</sub></div>
      <div class="kpi"><label data-i18n="kpiProfit">Average Profit / qtl</label><value id="kpi-profit">–</value><sub data-i18n="perQuintal">Rs per quintal</sub></div>
      <div class="kpi"><label data-i18n="kpiAccuracy">Mandi Pick Accuracy</label><value id="kpi-accuracy">–</value><sub data-i18n="vsOracle">vs oracle</sub></div>
      <div class="kpi"><label data-i18n="kpiSeries">Series Analyzed</label><value id="kpi-pairs">–</value><sub data-i18n="cropMandiPairs">crop-mandi pairs</sub></div>
    </div>

    <!-- 6-Module Navigation -->
    <nav class="module-nav">
      <a class="module-pill" href="#sec-prediction" data-i18n="navPrediction">1. Crop Price Prediction</a>
      <a class="module-pill" href="#sec-comparison" data-i18n="navComparison">2. Multi-Mandi Comparison</a>
      <a class="module-pill" href="#sec-recommendation" data-i18n="navRecommendation">3. Best Mandi Recommendation</a>
      <a class="module-pill" href="#sec-best-time" data-i18n="navBestTime">4. Best Time to Sell</a>
      <a class="module-pill" href="#sec-profit" data-i18n="navProfit">5. Net Profit Calculation</a>
      <a class="module-pill" href="#sec-weather" data-i18n="navWeather">6. Weather Integration</a>
    </nav>

    <!-- Filters -->
    <div class="filters">
      <label data-i18n="filterCrop">🌾 Crop:</label>
      <select id="filter-crop" onchange="applyFilters()">
        <option value="ALL" data-i18n="allCrops">All Crops</option>
      </select>
      <label data-i18n="filterMandi">🏪 Mandi:</label>
      <select id="filter-mandi" onchange="applyFilters()">
        <option value="ALL" data-i18n="allMandis">All Mandis</option>
      </select>
      <label data-i18n="filterStage">📊 Stage:</label>
      <select id="filter-stage" onchange="applyFilters()">
        <option value="tuned" data-i18n="stageTuned">Tuned</option>
        <option value="default" data-i18n="stageDefault">Default</option>
        <option value="baseline" data-i18n="stageBaseline">Baseline</option>
        <option value="ALL" data-i18n="stageAll">All Stages</option>
      </select>
    </div>

    <section class="watchlist-card" aria-labelledby="watchlist-heading">
      <h2 id="watchlist-heading">My crop &amp; mandi watchlist</h2>
      <p>Save up to 20 crop-market pairs to this account for quick reference on future visits.</p>
      <div class="watchlist-controls">
        <label>Crop
          <select id="watchlist-crop"><option value="">Choose a crop</option></select>
        </label>
        <label>Mandi
          <select id="watchlist-mandi"><option value="">Choose a mandi</option></select>
        </label>
        <button type="button" onclick="saveWatchlistPair()">Save market</button>
      </div>
      <p id="watchlist-status" role="status" aria-live="polite"></p>
      <div id="watchlist-items"></div>
    </section>

    <!-- Module 1: Crop Price Prediction -->
    <section id="sec-prediction">
      <h2 id="heading-prediction" data-i18n="navPrediction">1. Crop Price Prediction</h2>
      <div class="charts-2col" style="margin-bottom:16px;">
        <div class="chart-card"><h3 data-i18n="rmseChart">RMSE by Model &amp; Stage</h3><canvas id="chart-rmse"></canvas></div>
        <div class="chart-card"><h3 data-i18n="r2Chart">R² Score by Model</h3><canvas id="chart-r2"></canvas></div>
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
      <h2 data-i18n="navComparison">2. Multi-Mandi Comparison</h2>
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
      <h2 data-i18n="navRecommendation">3. Best Mandi Recommendation</h2>
      <div id="recommendation-summary" class="recommendation-overview" aria-live="polite">
        <p style="color:var(--muted);">Loading recommendation…</p>
      </div>
      <div class="chart-card price-outlook-card">
        <h3>Price outlook</h3>
        <canvas id="chart-price-outlook" aria-label="Recent mandi prices and three-day forecast"></canvas>
        <p id="price-outlook-note" class="recommendation-note">Forecast values are model outputs, not guaranteed prices.</p>
      </div>
      <div class="recommendation-details-grid">
        <div class="recommendation-detail">
          <h3>Nearby mandi comparison</h3>
          <div id="nearby-mandi-comparison" class="table-wrap"></div>
          <p class="recommendation-note">Profits are calculated per quintal using the project’s transport, market-fee, loading, spoilage, and holding-cost assumptions. The lowest route is a modeled alternative, not a probability-based worst case.</p>
        </div>
        <div class="recommendation-detail">
          <h3>Where the money goes</h3>
          <div id="money-breakdown" class="table-wrap"></div>
          <p class="recommendation-note">Change the batch quantity above to scale revenue, costs, and estimated net profit.</p>
        </div>
      </div>
      <div class="charts-2col" style="margin-bottom:16px;">
        <div class="chart-card"><h3 data-i18n="profitChart">Avg Profit by Crop &amp; Strategy</h3><canvas id="chart-profit"></canvas></div>
        <div class="chart-card"><h3 data-i18n="accuracyChart">Pick Accuracy by Crop (%)</h3><canvas id="chart-accuracy"></canvas></div>
      </div>
      <div id="recommendations" class="table-wrap"></div>
    </section>

    <!-- Module 4: Best Time to Sell -->
    <section id="sec-best-time">
      <h2 data-i18n="navBestTime">4. Best Time to Sell</h2>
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
      <h2 data-i18n="navProfit">5. Net Profit Calculation</h2>
      <div class="calc-grid" style="margin-bottom:18px;">
        <div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
            <div class="form-group">
              <label data-i18n="cropLabel">Crop</label>
              <select id="calc-crop">
                <option>Potato</option><option>Onion</option><option>Tomato</option><option>Wheat</option>
              </select>
            </div>
            <div class="form-group">
              <label data-i18n="buyPrice">Buy Price (Rs/qtl)</label>
              <input type="number" id="calc-buy" value="1800" min="0">
            </div>
            <div class="form-group">
              <label data-i18n="sellPrice">Sell Price (Rs/qtl)</label>
              <input type="number" id="calc-sell" value="2200" min="0">
            </div>
            <div class="form-group">
              <label data-i18n="distanceKm">Distance (km)</label>
              <input type="number" id="calc-distance" value="450" min="0">
            </div>
            <div class="form-group">
              <label data-i18n="holdDays">Extra Hold Days</label>
              <input type="number" id="calc-days" value="1" min="0">
            </div>
            <div class="form-group" style="justify-content:flex-end;padding-top:20px;">
              <button class="calc-btn" onclick="calculateProfit()" data-i18n="calculateProfit">Calculate Profit</button>
            </div>
          </div>
        </div>
        <div class="calc-result" id="calc-output">
          <span data-i18n="calcPlaceholder">Enter values and click Calculate to see profit breakdown.</span>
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
      <h2 data-i18n="navWeather">6. Weather Integration</h2>
      <p style="font-size:13px;color:var(--muted);margin-bottom:12px;">
        <span data-i18n="weatherDescription">Historical &amp; 7-day forecast temperature, rainfall, and humidity sourced from Open-Meteo API and merged into price forecasting features.</span>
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
      <h2 data-i18n="generatedCharts">📈 Generated Charts</h2>
      <div class="graph-grid" id="graph-grid"></div>
    </section>

    <!-- Result Tables -->
    <section>
      <h2 data-i18n="resultTables">📋 Result Tables</h2>
      <div class="tabs">
        <button class="tab-btn active" data-table="table_model_comparison.csv" data-i18n="tabModel">Model Comparison</button>
        <button class="tab-btn" data-table="table_model_comparison_by_horizon.csv" data-i18n="tabHorizon">By Horizon (1/3/7d)</button>
        <button class="tab-btn" data-table="table_multi_mandi_comparison.csv" data-i18n="tabMandiCompare">Multi-Mandi Comparison</button>
        <button class="tab-btn" data-table="arbitrage_recommendation_latest.csv" data-i18n="tabRecommendations">Recommendations</button>
        <button class="tab-btn" data-table="table_best_time_to_sell.csv" data-i18n="navBestTime">Best Time to Sell</button>
        <button class="tab-btn" data-table="table_profit_breakdown.csv" data-i18n="tabProfit">Profit Breakdown</button>
        <button class="tab-btn" data-table="table_weather_summary.csv" data-i18n="tabWeather">Weather Summary</button>
        <button class="tab-btn" data-table="table_arbitrage_backtest.csv" data-i18n="tabBacktest">Arbitrage Backtest</button>
        <button class="tab-btn" data-table="table_parameters.csv" data-i18n="tabParameters">Best Parameters</button>
        <button class="tab-btn" data-table="model_results_all.csv" data-i18n="tabAllResults">All Results</button>
      </div>
      <div id="datatable" class="table-wrap"></div>
    </section>

    <!-- Progress Summary -->
    <section>
      <h2 data-i18n="progressSummary">📝 Progress Summary</h2>
      <pre id="summary">Loading...</pre>
    </section>

    <!-- Downloads -->
    <section>
      <h2 data-i18n="downloads">⬇️ Downloads</h2>
      <div class="downloads" id="downloads"></div>
    </section>
    </div>
  </main>

  <script>
  // ── Theme ───────────────────────────────────────────────────────────────────
  function toggleTheme() {
    const html = document.documentElement;
    const isDark = html.getAttribute('data-theme') === 'dark';
    html.setAttribute('data-theme', isDark ? 'light' : 'dark');
    document.getElementById('theme-button').textContent = tr(isDark ? 'darkMode' : 'lightMode');
  }

  async function logoutDashboard() {
    try {
      const response = await fetch('/api/logout', {method: 'POST'});
      if (!response.ok) throw new Error('Sign out failed. Please try again.');
      location.replace('/login?signed_out=1');
    } catch (error) {
      alert(error.message || 'Sign out failed. Please try again.');
    }
  }

  // ── Helpers ─────────────────────────────────────────────────────────────────
  function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  const UI_TEXT = {
    en: {
      dashboardTitle:'🌾 AgriArbitrage AI Dashboard', dashboardSubtitle:'Real Indian mandi price forecasting & profit optimization | v2.0',
      languageLabel:'Language', darkMode:'🌙 Dark Mode', lightMode:'☀️ Light Mode', dataSource:'Data source:', lastUpdated:'Last updated:', records:'Records:',
      liveTitle:'Latest Agmarknet Observations', liveNote:'{count} real Agmarknet observations. Reported prices are not forecasts. Refresh: python main.py --refresh-live',
      liveBadge:'Agmarknet observations', refreshLive:'Refresh Agmarknet', realBadge:'Real Agmarknet data', syntheticBadge:'Synthetic fallback data',
      cropPotato:'Potato', cropOnion:'Onion', cropTomato:'Tomato', cropWheat:'Wheat',
      kpiRmse:'Tuned Model RMSE', perQuintal:'Rs/quintal', kpiMape:'MAPE', meanAbsPercent:'mean abs % error',
      kpiProfit:'Average Profit / qtl', kpiAccuracy:'Mandi Pick Accuracy', vsOracle:'vs oracle', kpiSeries:'Series Analyzed', cropMandiPairs:'crop-mandi pairs',
      navPrediction:'1. Crop Price Prediction', navComparison:'2. Multi-Mandi Comparison', navRecommendation:'3. Best Mandi Recommendation',
      navBestTime:'4. Best Time to Sell', navProfit:'5. Net Profit Calculation', navWeather:'6. Weather Integration',
      filterCrop:'🌾 Crop:', allCrops:'All Crops', filterMandi:'🏪 Mandi:', allMandis:'All Mandis', filterStage:'📊 Stage:',
      stageTuned:'Tuned', stageDefault:'Default', stageBaseline:'Baseline', stageAll:'All Stages',
      rmseChart:'RMSE by Model & Stage', r2Chart:'R² Score by Model', profitChart:'Avg Profit by Crop & Strategy', accuracyChart:'Pick Accuracy by Crop (%)',
      cropLabel:'Crop', buyPrice:'Buy Price (Rs/qtl)', sellPrice:'Sell Price (Rs/qtl)', distanceKm:'Distance (km)', holdDays:'Extra Hold Days',
      calculateProfit:'Calculate Profit', calcPlaceholder:'Enter values and click Calculate to see profit breakdown.',
      weatherDescription:'Historical & 7-day forecast temperature, rainfall, and humidity from Open-Meteo API, used in price forecasting features.',
      generatedCharts:'📈 Generated Charts', resultTables:'📋 Result Tables', tabModel:'Model Comparison', tabHorizon:'By Horizon (1/3/7d)',
      tabMandiCompare:'Multi-Mandi Comparison', tabRecommendations:'Recommendations', tabBestTime:'Best Time to Sell',
      tabProfit:'Profit Breakdown', tabWeather:'Weather Summary', tabBacktest:'Arbitrage Backtest', tabParameters:'Best Parameters',
      tabAllResults:'All Results', progressSummary:'📝 Progress Summary', downloads:'⬇️ Downloads',
      chatTitle:'🤖 AgriBot Assistant', chatSubtitle:'Ask about prices, profits & where to sell',
      chatSuggestion1:'Where should I sell my potato from Amritsar?',
      chatSuggestion2:'Is it profitable to sell tomato in Delhi at 2200 if I bought at 1800?',
      chatSuggestion3:'How reliable are your predictions?', chatPlaceholder:'Ask about crops, prices, profits…',
      chatWelcome:'👋 Namaste! I am AgriBot.\n\nAsk me about crop prices, mandi choices, or profit calculations.',
      chatBasedOn:'📊 Based on: ', networkError:'⚠️ Network error. Please check the server is running.',
      noData:'No data available.', refreshCountdown:'Auto-refresh in {seconds}s',
      graphActual:'1. Actual vs Predicted Prices', graphTuning:'1. Tuning: Before vs After',
      graphMulti:'2. Multi-Mandi Comparison', graphBestTime:'4. Best Time to Sell',
      graphProfit:'5. Net Profit Calculation', graphWeather:'6. Weather Feature Importance',
      graphTrends:'Price Trends by Crop', graphDistribution:'Price Distribution by Mandi',
      chartRmseAxis:'RMSE (Rs/qtl)', chartR2Axis:'R² Score', chartProfitAxis:'Avg Profit (Rs/qtl)',
      strategyAi:'AI Strategy', strategyDelhi:'Always Delhi', strategyOracle:'Oracle',
      netProfit:'Net Profit', sellBuy:'Sell - Buy', freight:'Freight', mandiFee:'Mandi Fee', loading:'Loading / Unloading',
      shrinkage:'Shrinkage', holding:'Holding'
    },
    pa: {
      dashboardTitle:'🌾 ਐਗਰੀਆਰਬਿਟ੍ਰਾਜ਼ AI ਡੈਸ਼ਬੋਰਡ', dashboardSubtitle:'ਭਾਰਤੀ ਮੰਡੀਆਂ ਦੇ ਭਾਅ ਅਤੇ ਮੁਨਾਫ਼ੇ ਦਾ ਵਿਸ਼ਲੇਸ਼ਣ | v2.0',
      languageLabel:'ਭਾਸ਼ਾ', darkMode:'🌙 ਡਾਰਕ ਮੋਡ', lightMode:'☀️ ਲਾਈਟ ਮੋਡ', dataSource:'ਡਾਟਾ ਸਰੋਤ:', lastUpdated:'ਆਖ਼ਰੀ ਅੱਪਡੇਟ:', records:'ਰਿਕਾਰਡ:',
      liveTitle:'ਤਾਜ਼ਾ Agmarknet ਭਾਅ', liveNote:'{count} ਅਸਲ Agmarknet ਭਾਅ। ਇਹ ਦਰਜ ਕੀਤੇ ਭਾਅ ਹਨ, ਅਨੁਮਾਨ ਨਹੀਂ। ਅੱਪਡੇਟ: python main.py --refresh-live',
      liveBadge:'Agmarknet ਦੇ ਭਾਅ', refreshLive:'Agmarknet ਤਾਜ਼ਾ ਕਰੋ', realBadge:'ਅਸਲ Agmarknet ਡਾਟਾ', syntheticBadge:'ਨਮੂਨਾ ਡਾਟਾ',
      cropPotato:'ਆਲੂ', cropOnion:'ਪਿਆਜ਼', cropTomato:'ਟਮਾਟਰ', cropWheat:'ਕਣਕ',
      kpiRmse:'ਮਾਡਲ RMSE', perQuintal:'ਰੁਪਏ/ਕੁਇੰਟਲ', kpiMape:'MAPE', meanAbsPercent:'ਔਸਤ ਗਲਤੀ %',
      kpiProfit:'ਔਸਤ ਮੁਨਾਫ਼ਾ / ਕੁਇੰਟਲ', kpiAccuracy:'ਮੰਡੀ ਚੋਣ ਦੀ ਸਹੀਤਾ', vsOracle:'ਸਭ ਤੋਂ ਵਧੀਆ ਨਾਲ ਤੁਲਨਾ', kpiSeries:'ਵਿਸ਼ਲੇਸ਼ਿਤ ਲੜੀਆਂ', cropMandiPairs:'ਫ਼ਸਲ-ਮੰਡੀ ਜੋੜੇ',
      navPrediction:'1. ਫ਼ਸਲ ਭਾਅ ਅਨੁਮਾਨ', navComparison:'2. ਕਈ ਮੰਡੀਆਂ ਦੀ ਤੁਲਨਾ', navRecommendation:'3. ਵਧੀਆ ਮੰਡੀ ਦੀ ਸਿਫ਼ਾਰਸ਼',
      navBestTime:'4. ਵੇਚਣ ਦਾ ਵਧੀਆ ਸਮਾਂ', navProfit:'5. ਸ਼ੁੱਧ ਮੁਨਾਫ਼ਾ ਗਣਨਾ', navWeather:'6. ਮੌਸਮ ਜਾਣਕਾਰੀ',
      filterCrop:'🌾 ਫ਼ਸਲ:', allCrops:'ਸਾਰੀਆਂ ਫ਼ਸਲਾਂ', filterMandi:'🏪 ਮੰਡੀ:', allMandis:'ਸਾਰੀਆਂ ਮੰਡੀਆਂ', filterStage:'📊 ਪੜਾਅ:',
      stageTuned:'ਅਨੁਕੂਲਿਤ', stageDefault:'ਮੂਲ', stageBaseline:'ਅਧਾਰ', stageAll:'ਸਾਰੇ ਪੜਾਅ',
      rmseChart:'ਮਾਡਲ ਅਤੇ ਪੜਾਅ ਅਨੁਸਾਰ RMSE', r2Chart:'ਮਾਡਲ ਅਨੁਸਾਰ R² ਸਕੋਰ', profitChart:'ਫ਼ਸਲ ਅਤੇ ਤਰੀਕੇ ਅਨੁਸਾਰ ਔਸਤ ਮੁਨਾਫ਼ਾ', accuracyChart:'ਫ਼ਸਲ ਅਨੁਸਾਰ ਚੋਣ ਸਹੀਤਾ (%)',
      cropLabel:'ਫ਼ਸਲ', buyPrice:'ਖਰੀਦ ਭਾਅ (ਰੁਪਏ/ਕੁਇੰਟਲ)', sellPrice:'ਵਿਕਰੀ ਭਾਅ (ਰੁਪਏ/ਕੁਇੰਟਲ)', distanceKm:'ਦੂਰੀ (ਕਿਮੀ)', holdDays:'ਵਾਧੂ ਰੱਖਣ ਦੇ ਦਿਨ',
      calculateProfit:'ਮੁਨਾਫ਼ਾ ਗਿਣੋ', calcPlaceholder:'ਮੁਨਾਫ਼ੇ ਦਾ ਹਿਸਾਬ ਦੇਖਣ ਲਈ ਮੁੱਲ ਭਰੋ ਅਤੇ ਗਿਣੋ ਦਬਾਓ।',
      weatherDescription:'Open-Meteo ਤੋਂ ਇਤਿਹਾਸਕ ਅਤੇ 7 ਦਿਨਾਂ ਦਾ ਤਾਪਮਾਨ, ਮੀਂਹ ਅਤੇ ਨਮੀ ਦਾ ਡਾਟਾ।',
      generatedCharts:'📈 ਬਣਾਏ ਗਏ ਗ੍ਰਾਫ਼', resultTables:'📋 ਨਤੀਜਾ ਸਾਰਣੀਆਂ', tabModel:'ਮਾਡਲ ਤੁਲਨਾ', tabHorizon:'ਸਮੇਂ ਅਨੁਸਾਰ (1/3/7 ਦਿਨ)',
      tabMandiCompare:'ਮੰਡੀ ਤੁਲਨਾ', tabRecommendations:'ਸਿਫ਼ਾਰਸ਼ਾਂ', tabBestTime:'ਵੇਚਣ ਦਾ ਵਧੀਆ ਸਮਾਂ',
      tabProfit:'ਮੁਨਾਫ਼ੇ ਦਾ ਵੇਰਵਾ', tabWeather:'ਮੌਸਮ ਸਾਰ', tabBacktest:'ਪਿਛਲਾ ਟੈਸਟ', tabParameters:'ਵਧੀਆ ਪੈਰਾਮੀਟਰ',
      tabAllResults:'ਸਾਰੇ ਨਤੀਜੇ', progressSummary:'📝 ਤਰੱਕੀ ਸਾਰ', downloads:'⬇️ ਡਾਊਨਲੋਡ',
      chatTitle:'🤖 ਐਗਰੀਬੋਟ ਸਹਾਇਕ', chatSubtitle:'ਭਾਅ, ਮੁਨਾਫ਼ੇ ਅਤੇ ਵਿਕਰੀ ਬਾਰੇ ਪੁੱਛੋ',
      chatSuggestion1:'ਅੰਮ੍ਰਿਤਸਰ ਤੋਂ ਆਲੂ ਕਿੱਥੇ ਵੇਚਾਂ?', chatSuggestion2:'ਜੇ ਟਮਾਟਰ 1800 ਵਿੱਚ ਖਰੀਦਿਆ ਤਾਂ ਦਿੱਲੀ ਵਿੱਚ 2200 ਤੇ ਵੇਚਣਾ ਫ਼ਾਇਦੇਮੰਦ ਹੈ?',
      chatSuggestion3:'ਤੁਹਾਡੇ ਅਨੁਮਾਨ ਕਿੰਨੇ ਭਰੋਸੇਯੋਗ ਹਨ?', chatPlaceholder:'ਫ਼ਸਲ, ਭਾਅ ਜਾਂ ਮੁਨਾਫ਼ੇ ਬਾਰੇ ਪੁੱਛੋ…',
      chatWelcome:'👋 ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਮੈਂ ਐਗਰੀਬੋਟ ਹਾਂ।\n\nਫ਼ਸਲ ਦੇ ਭਾਅ, ਮੰਡੀ ਜਾਂ ਮੁਨਾਫ਼ੇ ਬਾਰੇ ਪੁੱਛੋ।',
      chatBasedOn:'📊 ਆਧਾਰ: ', networkError:'⚠️ ਨੈੱਟਵਰਕ ਸਮੱਸਿਆ। ਸਰਵਰ ਚੱਲ ਰਿਹਾ ਹੈ ਜਾਂਚੋ।',
      noData:'ਕੋਈ ਡਾਟਾ ਉਪਲਬਧ ਨਹੀਂ।', refreshCountdown:'{seconds} ਸਕਿੰਟ ਵਿੱਚ ਆਟੋ-ਅੱਪਡੇਟ',
      graphActual:'1. ਅਸਲ ਅਤੇ ਅਨੁਮਾਨਿਤ ਭਾਅ', graphTuning:'1. ਟਿਊਨਿੰਗ: ਪਹਿਲਾਂ ਅਤੇ ਬਾਅਦ',
      graphMulti:'2. ਮੰਡੀ ਤੁਲਨਾ', graphBestTime:'4. ਵੇਚਣ ਦਾ ਵਧੀਆ ਸਮਾਂ',
      graphProfit:'5. ਸ਼ੁੱਧ ਮੁਨਾਫ਼ਾ', graphWeather:'6. ਮੌਸਮ ਦਾ ਅਸਰ',
      graphTrends:'ਫ਼ਸਲ ਅਨੁਸਾਰ ਭਾਅ ਰੁਝਾਨ', graphDistribution:'ਮੰਡੀ ਅਨੁਸਾਰ ਭਾਅ ਵੰਡ',
      chartRmseAxis:'RMSE (ਰੁਪਏ/ਕੁਇੰਟਲ)', chartR2Axis:'R² ਸਕੋਰ', chartProfitAxis:'ਔਸਤ ਮੁਨਾਫ਼ਾ (ਰੁਪਏ/ਕੁਇੰਟਲ)',
      strategyAi:'AI ਤਰੀਕਾ', strategyDelhi:'ਹਮੇਸ਼ਾ ਦਿੱਲੀ', strategyOracle:'ਸਭ ਤੋਂ ਵਧੀਆ',
      netProfit:'ਸ਼ੁੱਧ ਮੁਨਾਫ਼ਾ', sellBuy:'ਵਿਕਰੀ - ਖਰੀਦ', freight:'ਢੁਆਈ', mandiFee:'ਮੰਡੀ ਫ਼ੀਸ', loading:'ਚੜ੍ਹਾਈ / ਉਤਾਰਾਈ',
      shrinkage:'ਘਟਤ', holding:'ਰੱਖਣ ਦਾ ਖਰਚ'
    },
    hi: {
      dashboardTitle:'🌾 एग्रीआर्बिट्राज AI डैशबोर्ड', dashboardSubtitle:'भारतीय मंडी भाव और लाभ का विश्लेषण | v2.0',
      languageLabel:'भाषा', darkMode:'🌙 डार्क मोड', lightMode:'☀️ लाइट मोड', dataSource:'डेटा स्रोत:', lastUpdated:'अंतिम अपडेट:', records:'रिकॉर्ड:',
      liveTitle:'नवीनतम Agmarknet भाव', liveNote:'{count} वास्तविक Agmarknet भाव। ये दर्ज किए गए भाव हैं, पूर्वानुमान नहीं। अपडेट: python main.py --refresh-live',
      liveBadge:'Agmarknet के भाव', refreshLive:'Agmarknet ताज़ा करें', realBadge:'वास्तविक Agmarknet डेटा', syntheticBadge:'नमूना डेटा',
      cropPotato:'आलू', cropOnion:'प्याज', cropTomato:'टमाटर', cropWheat:'गेहूँ',
      kpiRmse:'मॉडल RMSE', perQuintal:'रु./क्विंटल', kpiMape:'MAPE', meanAbsPercent:'औसत त्रुटि %',
      kpiProfit:'औसत लाभ / क्विंटल', kpiAccuracy:'मंडी चयन सटीकता', vsOracle:'सर्वोत्तम से तुलना', kpiSeries:'विश्लेषित श्रृंखलाएँ', cropMandiPairs:'फसल-मंडी जोड़े',
      navPrediction:'1. फसल भाव पूर्वानुमान', navComparison:'2. मंडी तुलना', navRecommendation:'3. सर्वोत्तम मंडी सुझाव',
      navBestTime:'4. बेचने का सही समय', navProfit:'5. शुद्ध लाभ गणना', navWeather:'6. मौसम जानकारी',
      filterCrop:'🌾 फसल:', allCrops:'सभी फसलें', filterMandi:'🏪 मंडी:', allMandis:'सभी मंडियाँ', filterStage:'📊 चरण:',
      stageTuned:'अनुकूलित', stageDefault:'डिफ़ॉल्ट', stageBaseline:'आधार', stageAll:'सभी चरण',
      rmseChart:'मॉडल और चरण के अनुसार RMSE', r2Chart:'मॉडल के अनुसार R² स्कोर', profitChart:'फसल और रणनीति के अनुसार औसत लाभ', accuracyChart:'फसल के अनुसार चयन सटीकता (%)',
      cropLabel:'फसल', buyPrice:'खरीद मूल्य (रु./क्विंटल)', sellPrice:'बिक्री मूल्य (रु./क्विंटल)', distanceKm:'दूरी (किमी)', holdDays:'अतिरिक्त रखने के दिन',
      calculateProfit:'लाभ की गणना करें', calcPlaceholder:'लाभ विवरण देखने के लिए मान भरें और गणना करें।',
      weatherDescription:'Open-Meteo API से ऐतिहासिक और 7-दिन का तापमान, वर्षा व नमी डेटा।',
      generatedCharts:'📈 बनाए गए चार्ट', resultTables:'📋 परिणाम तालिकाएँ', tabModel:'मॉडल तुलना', tabHorizon:'समय अवधि (1/3/7 दिन)',
      tabMandiCompare:'मंडी तुलना', tabRecommendations:'सुझाव', tabBestTime:'बेचने का सही समय',
      tabProfit:'लाभ विवरण', tabWeather:'मौसम सारांश', tabBacktest:'बैकटेस्ट', tabParameters:'सर्वोत्तम पैरामीटर',
      tabAllResults:'सभी परिणाम', progressSummary:'📝 प्रगति सारांश', downloads:'⬇️ डाउनलोड',
      chatTitle:'🤖 एग्रीबॉट सहायक', chatSubtitle:'भाव, लाभ और बिक्री के बारे में पूछें',
      chatSuggestion1:'अमृतसर से आलू कहाँ बेचूँ?', chatSuggestion2:'अगर टमाटर 1800 में खरीदा तो दिल्ली में 2200 पर बेचना लाभदायक है?',
      chatSuggestion3:'आपके पूर्वानुमान कितने भरोसेमंद हैं?', chatPlaceholder:'फसल, भाव या लाभ के बारे में पूछें…',
      chatWelcome:'👋 नमस्ते! मैं एग्रीबॉट हूँ।\n\nफसल के भाव, मंडी या लाभ के बारे में पूछें।',
      chatBasedOn:'📊 आधार: ', networkError:'⚠️ नेटवर्क समस्या। जाँचें कि सर्वर चल रहा है।',
      noData:'कोई डेटा उपलब्ध नहीं।', refreshCountdown:'{seconds} सेकंड में ऑटो-रिफ्रेश',
      graphActual:'1. वास्तविक बनाम अनुमानित भाव', graphTuning:'1. ट्यूनिंग: पहले और बाद में',
      graphMulti:'2. मंडी तुलना', graphBestTime:'4. बेचने का सही समय',
      graphProfit:'5. शुद्ध लाभ', graphWeather:'6. मौसम का महत्व',
      graphTrends:'फसल के अनुसार भाव का रुझान', graphDistribution:'मंडी के अनुसार भाव वितरण',
      chartRmseAxis:'RMSE (रु./क्विंटल)', chartR2Axis:'R² स्कोर', chartProfitAxis:'औसत लाभ (रु./क्विंटल)',
      strategyAi:'AI रणनीति', strategyDelhi:'हमेशा दिल्ली', strategyOracle:'सर्वोत्तम',
      netProfit:'शुद्ध लाभ', sellBuy:'बिक्री - खरीद', freight:'परिवहन', mandiFee:'मंडी शुल्क', loading:'लोडिंग / अनलोडिंग',
      shrinkage:'कमी / नुकसान', holding:'भंडारण'
    },
    mr: {
      dashboardTitle:'🌾 अॅग्रीआर्बिट्राज AI डॅशबोर्ड', dashboardSubtitle:'भारतीय बाजारभाव आणि नफ्याचे विश्लेषण | v2.0',
      languageLabel:'भाषा', darkMode:'🌙 डार्क मोड', lightMode:'☀️ लाईट मोड', dataSource:'डेटा स्रोत:', lastUpdated:'शेवटचे अपडेट:', records:'नोंदी:',
      liveTitle:'नवीनतम Agmarknet बाजारभाव', liveNote:'{count} वास्तविक Agmarknet नोंदी. हे नोंदवलेले भाव आहेत, अंदाज नाहीत. अपडेट: python main.py --refresh-live',
      liveBadge:'Agmarknet बाजारभाव', refreshLive:'Agmarknet रिफ्रेश करा', realBadge:'वास्तविक Agmarknet डेटा', syntheticBadge:'नमुना डेटा',
      cropPotato:'बटाटा', cropOnion:'कांदा', cropTomato:'टोमॅटो', cropWheat:'गहू',
      kpiRmse:'मॉडेल RMSE', perQuintal:'रु./क्विंटल', kpiMape:'MAPE', meanAbsPercent:'सरासरी त्रुटी %',
      kpiProfit:'सरासरी नफा / क्विंटल', kpiAccuracy:'मंडी निवड अचूकता', vsOracle:'सर्वोत्तमाशी तुलना', kpiSeries:'विश्लेषित मालिका', cropMandiPairs:'पीक-मंडी जोड्या',
      navPrediction:'1. पीक भाव अंदाज', navComparison:'2. अनेक मंड्यांची तुलना', navRecommendation:'3. सर्वोत्तम मंडी शिफारस',
      navBestTime:'4. विक्रीची योग्य वेळ', navProfit:'5. निव्वळ नफा गणना', navWeather:'6. हवामान माहिती',
      filterCrop:'🌾 पीक:', allCrops:'सर्व पिके', filterMandi:'🏪 मंडी:', allMandis:'सर्व मंड्या', filterStage:'📊 टप्पा:',
      stageTuned:'अनुकूलित', stageDefault:'मूळ', stageBaseline:'आधार', stageAll:'सर्व टप्पे',
      rmseChart:'मॉडेल व टप्प्यानुसार RMSE', r2Chart:'मॉडेलनुसार R² गुण', profitChart:'पीक व धोरणानुसार सरासरी नफा', accuracyChart:'पिकानुसार निवड अचूकता (%)',
      cropLabel:'पीक', buyPrice:'खरेदी किंमत (रु./क्विंटल)', sellPrice:'विक्री किंमत (रु./क्विंटल)', distanceKm:'अंतर (किमी)', holdDays:'अतिरिक्त साठवण दिवस',
      calculateProfit:'नफा मोजा', calcPlaceholder:'नफ्याचा तपशील पाहण्यासाठी मूल्ये भरा आणि मोजा.',
      weatherDescription:'Open-Meteo API मधील ऐतिहासिक व 7-दिवसांचे तापमान, पाऊस आणि आर्द्रता.',
      generatedCharts:'📈 तयार केलेले आलेख', resultTables:'📋 निकाल तक्ते', tabModel:'मॉडेल तुलना', tabHorizon:'कालावधीनुसार (1/3/7 दिवस)',
      tabMandiCompare:'मंडी तुलना', tabRecommendations:'शिफारसी', tabBestTime:'विक्रीची योग्य वेळ',
      tabProfit:'नफा तपशील', tabWeather:'हवामान सारांश', tabBacktest:'बॅकटेस्ट', tabParameters:'सर्वोत्तम पॅरामीटर्स',
      tabAllResults:'सर्व निकाल', progressSummary:'📝 प्रगती सारांश', downloads:'⬇️ डाउनलोड',
      chatTitle:'🤖 अॅग्रीबॉट सहाय्यक', chatSubtitle:'भाव, नफा आणि विक्रीबद्दल विचारा',
      chatSuggestion1:'अमृतसरमधील बटाटे कुठे विकू?', chatSuggestion2:'टोमॅटो 1800 ला घेतला तर दिल्लीला 2200 ला विकणे फायदेशीर आहे का?',
      chatSuggestion3:'तुमचे अंदाज किती विश्वासार्ह आहेत?', chatPlaceholder:'पीक, भाव किंवा नफ्याबद्दल विचारा…',
      chatWelcome:'👋 नमस्कार! मी अॅग्रीबॉट आहे.\n\nपीकभाव, मंडी किंवा नफ्याबद्दल विचारा.',
      chatBasedOn:'📊 आधारित: ', networkError:'⚠️ नेटवर्क समस्या. सर्व्हर सुरू आहे का ते तपासा.',
      noData:'माहिती उपलब्ध नाही.', refreshCountdown:'{seconds} सेकंदांत स्वयंचलित अपडेट',
      graphActual:'1. वास्तविक आणि अंदाजित भाव', graphTuning:'1. ट्यूनिंग: आधी आणि नंतर',
      graphMulti:'2. मंडी तुलना', graphBestTime:'4. विक्रीची योग्य वेळ',
      graphProfit:'5. निव्वळ नफा', graphWeather:'6. हवामानाचा प्रभाव',
      graphTrends:'पिकानुसार भावाचा कल', graphDistribution:'मंडीनुसार भाव वितरण',
      chartRmseAxis:'RMSE (रु./क्विंटल)', chartR2Axis:'R² गुण', chartProfitAxis:'सरासरी नफा (रु./क्विंटल)',
      strategyAi:'AI धोरण', strategyDelhi:'नेहमी दिल्ली', strategyOracle:'सर्वोत्तम',
      netProfit:'निव्वळ नफा', sellBuy:'विक्री - खरेदी', freight:'वाहतूक', mandiFee:'मंडी शुल्क', loading:'चढवणे / उतरवणे',
      shrinkage:'घट / नुकसान', holding:'साठवण'
    },
    bn: {
      dashboardTitle:'🌾 এগ্রি-আরবিট্রাজ AI ড্যাশবোর্ড', dashboardSubtitle:'ভারতীয় মাণ্ডির দাম ও লাভ বিশ্লেষণ | v2.0',
      languageLabel:'ভাষা', darkMode:'🌙 ডার্ক মোড', lightMode:'☀️ লাইট মোড', dataSource:'ডেটার উৎস:', lastUpdated:'সর্বশেষ আপডেট:', records:'রেকর্ড:',
      liveTitle:'সর্বশেষ Agmarknet দাম', liveNote:'{count}টি আসল Agmarknet পর্যবেক্ষণ। এগুলি নথিভুক্ত দাম, পূর্বাভাস নয়। আপডেট: python main.py --refresh-live',
      liveBadge:'Agmarknet বাজারদর', refreshLive:'Agmarknet রিফ্রেশ করুন', realBadge:'আসল Agmarknet ডেটা', syntheticBadge:'নমুনা ডেটা',
      cropPotato:'আলু', cropOnion:'পেঁয়াজ', cropTomato:'টমেটো', cropWheat:'গম',
      kpiRmse:'মডেল RMSE', perQuintal:'রুপি/কুইন্টাল', kpiMape:'MAPE', meanAbsPercent:'গড় ত্রুটি %',
      kpiProfit:'গড় লাভ / কুইন্টাল', kpiAccuracy:'মাণ্ডি নির্বাচন নির্ভুলতা', vsOracle:'সেরাটির সঙ্গে তুলনা', kpiSeries:'বিশ্লেষিত সিরিজ', cropMandiPairs:'ফসল-মাণ্ডি জোড়া',
      navPrediction:'1. ফসলের দাম পূর্বাভাস', navComparison:'2. একাধিক মাণ্ডির তুলনা', navRecommendation:'3. সেরা মাণ্ডির সুপারিশ',
      navBestTime:'4. বিক্রির সেরা সময়', navProfit:'5. নিট লাভ গণনা', navWeather:'6. আবহাওয়ার তথ্য',
      filterCrop:'🌾 ফসল:', allCrops:'সব ফসল', filterMandi:'🏪 মাণ্ডি:', allMandis:'সব মাণ্ডি', filterStage:'📊 ধাপ:',
      stageTuned:'টিউন করা', stageDefault:'ডিফল্ট', stageBaseline:'ভিত্তি', stageAll:'সব ধাপ',
      rmseChart:'মডেল ও ধাপ অনুযায়ী RMSE', r2Chart:'মডেল অনুযায়ী R² স্কোর', profitChart:'ফসল ও কৌশল অনুযায়ী গড় লাভ', accuracyChart:'ফসল অনুযায়ী নির্বাচন নির্ভুলতা (%)',
      cropLabel:'ফসল', buyPrice:'কেনার দাম (রুপি/কুইন্টাল)', sellPrice:'বিক্রির দাম (রুপি/কুইন্টাল)', distanceKm:'দূরত্ব (কিমি)', holdDays:'অতিরিক্ত রাখার দিন',
      calculateProfit:'লাভ গণনা করুন', calcPlaceholder:'লাভের হিসাব দেখতে মান দিন এবং গণনা করুন।',
      weatherDescription:'Open-Meteo API থেকে ঐতিহাসিক ও ৭ দিনের তাপমাত্রা, বৃষ্টি এবং আর্দ্রতা।',
      generatedCharts:'📈 তৈরি চার্ট', resultTables:'📋 ফলাফলের টেবিল', tabModel:'মডেলের তুলনা', tabHorizon:'সময়সীমা (1/3/7 দিন)',
      tabMandiCompare:'মাণ্ডির তুলনা', tabRecommendations:'সুপারিশ', tabBestTime:'বিক্রির সেরা সময়',
      tabProfit:'লাভের বিবরণ', tabWeather:'আবহাওয়ার সারাংশ', tabBacktest:'ব্যাকটেস্ট', tabParameters:'সেরা প্যারামিটার',
      tabAllResults:'সব ফলাফল', progressSummary:'📝 অগ্রগতির সারাংশ', downloads:'⬇️ ডাউনলোড',
      chatTitle:'🤖 এগ্রিবট সহায়ক', chatSubtitle:'দাম, লাভ ও কোথায় বিক্রি করবেন জিজ্ঞাসা করুন',
      chatSuggestion1:'অমৃতসর থেকে আলু কোথায় বিক্রি করব?', chatSuggestion2:'1800-তে টমেটো কিনে দিল্লিতে 2200-তে বিক্রি লাভজনক হবে?',
      chatSuggestion3:'আপনার পূর্বাভাস কতটা নির্ভরযোগ্য?', chatPlaceholder:'ফসল, দাম বা লাভ সম্পর্কে জিজ্ঞাসা করুন…',
      chatWelcome:'👋 নমস্কার! আমি এগ্রিবট।\n\nফসলের দাম, মাণ্ডি বা লাভ সম্পর্কে জিজ্ঞাসা করুন।',
      chatBasedOn:'📊 ভিত্তি: ', networkError:'⚠️ নেটওয়ার্ক সমস্যা। সার্ভার চলছে কি না দেখুন।',
      noData:'কোনো ডেটা নেই।', refreshCountdown:'{seconds} সেকেন্ডে স্বয়ংক্রিয় আপডেট',
      graphActual:'1. আসল ও পূর্বাভাসিত দাম', graphTuning:'1. টিউনিং: আগে ও পরে',
      graphMulti:'2. মাণ্ডির তুলনা', graphBestTime:'4. বিক্রির সেরা সময়',
      graphProfit:'5. নিট লাভ', graphWeather:'6. আবহাওয়ার প্রভাব',
      graphTrends:'ফসল অনুযায়ী দামের প্রবণতা', graphDistribution:'মাণ্ডি অনুযায়ী দামের বণ্টন',
      chartRmseAxis:'RMSE (রুপি/কুইন্টাল)', chartR2Axis:'R² স্কোর', chartProfitAxis:'গড় লাভ (রুপি/কুইন্টাল)',
      strategyAi:'AI কৌশল', strategyDelhi:'সবসময় দিল্লি', strategyOracle:'সেরা',
      netProfit:'নিট লাভ', sellBuy:'বিক্রি - কেনা', freight:'পরিবহন', mandiFee:'মাণ্ডি ফি', loading:'লোডিং / আনলোডিং',
      shrinkage:'ক্ষয়', holding:'সংরক্ষণ'
    },
    ta: {
      dashboardTitle:'🌾 அக்ரி-ஆர்பிட்ராஜ் AI பலகை', dashboardSubtitle:'இந்திய மண்டி விலை மற்றும் லாப பகுப்பாய்வு | v2.0',
      languageLabel:'மொழி', darkMode:'🌙 இருண்ட பயன்முறை', lightMode:'☀️ ஒளி பயன்முறை', dataSource:'தரவு மூலம்:', lastUpdated:'கடைசியாக புதுப்பித்தது:', records:'பதிவுகள்:',
      liveTitle:'சமீபத்திய Agmarknet விலைகள்', liveNote:'{count} உண்மையான Agmarknet பதிவுகள். இவை பதிவான விலைகள்; கணிப்புகள் அல்ல. புதுப்பிக்க: python main.py --refresh-live',
      liveBadge:'Agmarknet விலைகள்', refreshLive:'Agmarknet புதுப்பிக்கவும்', realBadge:'உண்மையான Agmarknet தரவு', syntheticBadge:'மாதிரி தரவு',
      cropPotato:'உருளைக்கிழங்கு', cropOnion:'வெங்காயம்', cropTomato:'தக்காளி', cropWheat:'கோதுமை',
      kpiRmse:'மாடல் RMSE', perQuintal:'ரூ./குவிண்டால்', kpiMape:'MAPE', meanAbsPercent:'சராசரி பிழை %',
      kpiProfit:'சராசரி லாபம் / குவிண்டால்', kpiAccuracy:'மண்டி தேர்வு துல்லியம்', vsOracle:'சிறந்ததுடன் ஒப்பீடு', kpiSeries:'பகுப்பாய்வு தொடர்கள்', cropMandiPairs:'பயிர்-மண்டி இணைகள்',
      navPrediction:'1. பயிர் விலை கணிப்பு', navComparison:'2. பல மண்டி ஒப்பீடு', navRecommendation:'3. சிறந்த மண்டி பரிந்துரை',
      navBestTime:'4. விற்கச் சிறந்த நேரம்', navProfit:'5. நிகர லாபக் கணக்கு', navWeather:'6. வானிலை தகவல்',
      filterCrop:'🌾 பயிர்:', allCrops:'அனைத்து பயிர்கள்', filterMandi:'🏪 மண்டி:', allMandis:'அனைத்து மண்டிகள்', filterStage:'📊 நிலை:',
      stageTuned:'சீரமைக்கப்பட்டது', stageDefault:'இயல்புநிலை', stageBaseline:'அடிப்படை', stageAll:'அனைத்து நிலைகள்',
      rmseChart:'மாடல் மற்றும் நிலைப்படி RMSE', r2Chart:'மாடல்படி R² மதிப்பு', profitChart:'பயிர் மற்றும் முறையின்படி சராசரி லாபம்', accuracyChart:'பயிர்படி தேர்வு துல்லியம் (%)',
      cropLabel:'பயிர்', buyPrice:'வாங்கும் விலை (ரூ./குவிண்டால்)', sellPrice:'விற்கும் விலை (ரூ./குவிண்டால்)', distanceKm:'தூரம் (கிமீ)', holdDays:'கூடுதல் சேமிப்பு நாட்கள்',
      calculateProfit:'லாபத்தைக் கணக்கிடு', calcPlaceholder:'லாப விவரத்தைக் காண மதிப்புகளை உள்ளிட்டு கணக்கிடு என்பதை அழுத்தவும்.',
      weatherDescription:'Open-Meteo API-யிலிருந்து வரலாற்று மற்றும் 7 நாள் வெப்பநிலை, மழை, ஈரப்பதம்.',
      generatedCharts:'📈 உருவாக்கிய வரைபடங்கள்', resultTables:'📋 முடிவு அட்டவணைகள்', tabModel:'மாடல் ஒப்பீடு', tabHorizon:'கால அளவு (1/3/7 நாட்கள்)',
      tabMandiCompare:'மண்டி ஒப்பீடு', tabRecommendations:'பரிந்துரைகள்', tabBestTime:'விற்கச் சிறந்த நேரம்',
      tabProfit:'லாப விவரம்', tabWeather:'வானிலை சுருக்கம்', tabBacktest:'பின்னோட்டச் சோதனை', tabParameters:'சிறந்த அளவுருக்கள்',
      tabAllResults:'அனைத்து முடிவுகள்', progressSummary:'📝 முன்னேற்றச் சுருக்கம்', downloads:'⬇️ பதிவிறக்கங்கள்',
      chatTitle:'🤖 அக்ரிபாட் உதவியாளர்', chatSubtitle:'விலை, லாபம், விற்பனை இடம் பற்றி கேளுங்கள்',
      chatSuggestion1:'அமிர்தசரஸிலிருந்து உருளைக்கிழங்கை எங்கே விற்கலாம்?', chatSuggestion2:'தக்காளியை 1800-க்கு வாங்கி டெல்லியில் 2200-க்கு விற்பது லாபமா?',
      chatSuggestion3:'உங்கள் கணிப்புகள் எவ்வளவு நம்பகமானவை?', chatPlaceholder:'பயிர், விலை அல்லது லாபம் பற்றி கேளுங்கள்…',
      chatWelcome:'👋 வணக்கம்! நான் அக்ரிபாட்.\n\nபயிர் விலை, மண்டி அல்லது லாபம் பற்றி கேளுங்கள்.',
      chatBasedOn:'📊 அடிப்படை: ', networkError:'⚠️ நெட்வொர்க் சிக்கல். சேவையகம் இயங்குகிறதா எனச் சரிபார்க்கவும்.',
      noData:'தரவு இல்லை.', refreshCountdown:'{seconds} விநாடிகளில் தானியங்கு புதுப்பிப்பு',
      graphActual:'1. உண்மை மற்றும் கணிக்கப்பட்ட விலைகள்', graphTuning:'1. சீரமைப்பு: முன் மற்றும் பின்',
      graphMulti:'2. மண்டி ஒப்பீடு', graphBestTime:'4. விற்கச் சிறந்த நேரம்',
      graphProfit:'5. நிகர லாபம்', graphWeather:'6. வானிலை அம்ச முக்கியத்துவம்',
      graphTrends:'பயிர்படி விலை போக்கு', graphDistribution:'மண்டிபடி விலைப் பகிர்வு',
      chartRmseAxis:'RMSE (ரூ./குவிண்டால்)', chartR2Axis:'R² மதிப்பு', chartProfitAxis:'சராசரி லாபம் (ரூ./குவிண்டால்)',
      strategyAi:'AI முறை', strategyDelhi:'எப்போதும் டெல்லி', strategyOracle:'சிறந்தது',
      netProfit:'நிகர லாபம்', sellBuy:'விற்பனை - கொள்முதல்', freight:'போக்குவரத்து', mandiFee:'மண்டி கட்டணம்', loading:'ஏற்றுதல் / இறக்குதல்',
      shrinkage:'இழப்பு', holding:'சேமிப்பு'
    }
  };
  let selectedLanguage = 'en';
  function tr(key) {
    return (UI_TEXT[selectedLanguage] && UI_TEXT[selectedLanguage][key]) || UI_TEXT.en[key] || key;
  }
  function applyLanguage(language) {
    selectedLanguage = Object.prototype.hasOwnProperty.call(UI_TEXT, language) ? language : 'en';
    document.documentElement.lang = selectedLanguage === 'en' ? 'en' : selectedLanguage + '-IN';
    document.querySelectorAll('[data-i18n]').forEach(el => { el.textContent = tr(el.dataset.i18n); });
    document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
      el.placeholder = tr(el.dataset.i18nPlaceholder);
    });
    document.querySelectorAll('[data-i18n-title]').forEach(el => {
      el.title = tr(el.dataset.i18nTitle);
    });
    document.querySelectorAll('#filter-crop option:not([data-i18n]), #calc-crop option').forEach(el => {
      el.textContent = UI_TEXT[selectedLanguage]['crop' + el.value] || el.value;
    });
    document.title = tr('dashboardTitle').replace(/^🌾\s*/, '');
    const theme = document.documentElement.getAttribute('data-theme') === 'dark';
    document.getElementById('theme-button').textContent = tr(theme ? 'lightMode' : 'darkMode');
    document.getElementById('refresh-timer').textContent = tr('refreshCountdown').replace('{seconds}', '60');
    document.getElementById('language-select').value = selectedLanguage;
    document.getElementById('language-select').setAttribute('aria-label', tr('languageLabel'));
    document.getElementById('data-source-badge').textContent =
      document.getElementById('live-market-panel').style.display === 'block' ? tr('liveBadge') : document.getElementById('data-source-badge').textContent;
    localStorage.setItem('agri-language', selectedLanguage);
  }
  document.getElementById('language-select').addEventListener('change', event => {
    applyLanguage(event.target.value);
    loadAll();
  });
  applyLanguage(localStorage.getItem('agri-language') || 'en');

  function renderTable(rows) {
    if (!rows.length) return `<p style="color:var(--muted);padding:12px;">${esc(tr('noData'))}</p>`;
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
  let liveModeActive = false;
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
          label: ({tuned: tr('stageTuned'), default: tr('stageDefault'), baseline: tr('stageBaseline')})[s] || s,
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
               title: { display: true, text: tr('chartRmseAxis'), color: 'var(--muted)' } }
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
          label: tr('chartR2Axis'),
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
               title: { display: true, text: tr('chartR2Axis'), color: 'var(--muted)' } }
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
          { label: tr('strategyAi'), data: rows.map(r => parseFloat(r.profit_ai)), backgroundColor: '#2e7d32cc', borderColor: '#2e7d32', borderWidth: 1 },
          { label: tr('strategyDelhi'), data: rows.map(r => parseFloat(r.profit_always_delhi)), backgroundColor: '#1565c0cc', borderColor: '#1565c0', borderWidth: 1 },
          { label: tr('strategyOracle'), data: rows.map(r => parseFloat(r.profit_oracle)), backgroundColor: '#6a1b9acc', borderColor: '#6a1b9a', borderWidth: 1 },
        ]
      },
      options: {
        responsive: true, maintainAspectRatio: true,
        plugins: { legend: { labels: { color: 'var(--text)' } } },
        scales: {
          x: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' } },
          y: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' },
               title: { display: true, text: tr('chartProfitAxis'), color: 'var(--muted)' } }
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

  function buildPriceOutlook(route, history) {
    destroyChart('priceOutlook');
    const note = document.getElementById('price-outlook-note');
    const buyHistory = history.buy || [];
    const sellHistory = history.sell || [];
    if (!buyHistory.length && !sellHistory.length) {
      note.textContent = 'No historical prices are available for this crop and route.';
      return;
    }

    const buyComparison = allComparisonRows.find(r => r.crop === route.crop && r.mandi === route.buy_at);
    const sellComparison = allComparisonRows.find(r => r.crop === route.crop && r.mandi === route.sell_at);
    const buyDates = buyHistory.map(r => r.date);
    const sellDates = sellHistory.map(r => r.date);
    const latestBuyDate = buyDates[buyDates.length - 1] || '';
    const latestSellDate = sellDates[sellDates.length - 1] || '';
    const forecastDate = date => {
      if (!date) return '';
      const value = new Date(`${date}T00:00:00Z`);
      value.setUTCDate(value.getUTCDate() + 3);
      return value.toISOString().slice(0, 10);
    };
    const buyForecastDate = forecastDate(latestBuyDate);
    const sellForecastDate = forecastDate(latestSellDate);
    const labels = [...new Set([
      ...buyDates, ...sellDates, buyForecastDate, sellForecastDate
    ].filter(Boolean))].sort();
    const pricesByDate = rows => Object.fromEntries(rows.map(r => [r.date, Number(r.price)]));
    const buyPrices = pricesByDate(buyHistory);
    const sellPrices = pricesByDate(sellHistory);
    const ctx = document.getElementById('chart-price-outlook').getContext('2d');
    charts.priceOutlook = new Chart(ctx, {
      type: 'line',
      data: {
        labels,
        datasets: [
          {
            label: `${route.buy_at} history`,
            data: labels.map(date => buyPrices[date] ?? null),
            borderColor: '#1565c0',
            backgroundColor: '#1565c0',
            pointRadius: 1,
            borderWidth: 2,
            tension: 0.2,
          },
          {
            label: `${route.sell_at} history`,
            data: labels.map(date => sellPrices[date] ?? null),
            borderColor: '#e64a19',
            backgroundColor: '#e64a19',
            pointRadius: 1,
            borderWidth: 2,
            tension: 0.2,
          },
          {
            label: `${route.buy_at} 3-day forecast`,
            data: labels.map(date => date === latestBuyDate
              ? Number(buyComparison && buyComparison.current_price)
              : date === buyForecastDate ? Number(buyComparison && buyComparison.forecast_price) : null),
            borderColor: '#1565c0',
            pointRadius: 3,
            borderWidth: 2,
            borderDash: [6, 4],
            spanGaps: true,
          },
          {
            label: `${route.sell_at} 3-day forecast`,
            data: labels.map(date => date === latestSellDate
              ? Number(sellComparison && sellComparison.current_price)
              : date === sellForecastDate ? Number(route.forecast_price) : null),
            borderColor: '#e64a19',
            pointRadius: 3,
            borderWidth: 2,
            borderDash: [6, 4],
            spanGaps: true,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: { legend: { labels: { color: 'var(--text)' } } },
        scales: {
          x: { ticks: { color: 'var(--muted)', maxTicksLimit: 8 }, grid: { color: 'var(--border)' } },
          y: {
            ticks: { color: 'var(--muted)', callback: value => `Rs ${Number(value).toLocaleString('en-IN')}` },
            grid: { color: 'var(--border)' },
            title: { display: true, text: 'Price (Rs/quintal)', color: 'var(--muted)' },
          },
        },
      },
    });
    note.textContent = 'Recent observed prices are solid lines; dashed lines connect the latest observation to the model’s three-day forecast. No probability range is implied.';
  }

  // ── Graphs grid ─────────────────────────────────────────────────────────────
  const GRAPH_FILES = [
    ['graph_actual_vs_predicted.png',    'graphActual'],
    ['graph_tuning_before_after.png',    'graphTuning'],
    ['graph_multi_mandi_comparison.png', 'graphMulti'],
    ['graph_best_time_to_sell.png',      'graphBestTime'],
    ['graph_arbitrage_profit.png',       'graphProfit'],
    ['graph_weather_importance.png',     'graphWeather'],
    ['graph_price_trends.png',           'graphTrends'],
    ['graph_mandi_comparison.png',       'graphDistribution'],
  ];
  function buildGraphGrid() {
    const grid = document.getElementById('graph-grid');
    grid.innerHTML = GRAPH_FILES.map(([file, titleKey]) => {
      const title = tr(titleKey);
      return `<div class="graph-box">
        <a href="/results/${file}" target="_blank"><img src="/results/${file}" alt="${title}" onerror="this.closest('.graph-box').style.display='none'"></a>
        <a href="/results/${file}" target="_blank">${title}</a>
      </div>`
    }).join('');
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
        ${tr('netProfit')}: <strong>${profit >= 0 ? '+' : ''}Rs ${profit.toFixed(1)}/qtl</strong>
      </div>
      <table style="font-size:13px;width:100%;">
        <tr><td>${tr('sellBuy')}</td><td><b>+Rs ${(sell-buy).toFixed(1)}</b></td></tr>
        <tr><td>${tr('freight')} (${dist} km × Rs 0.22)</td><td style="color:#c62828;">-Rs ${freight.toFixed(1)}</td></tr>
        <tr><td>${tr('mandiFee')} (2%)</td><td style="color:#c62828;">-Rs ${mandiFee.toFixed(1)}</td></tr>
        <tr><td>${tr('loading')}</td><td style="color:#c62828;">-Rs ${loading.toFixed(1)}</td></tr>
        <tr><td>${tr('shrinkage')} (${(p.shrink*100).toFixed(1)}%)</td><td style="color:#c62828;">-Rs ${shrinkage.toFixed(1)}</td></tr>
        <tr><td>${tr('holding')} (${days} × Rs ${p.store})</td><td style="color:#c62828;">-Rs ${holding.toFixed(1)}</td></tr>
      </table>`;
  }

  // ── Filters & State ─────────────────────────────────────────────────────────
  let allModelRows = [], allComparisonRows = [], allRecRows = [], allBestTimeRows = [], allProfitRows = [];
  let selectedRecommendation = null;
  let selectedRouteRows = [];
  let outlookRequestId = 0;

  function formatMoney(value) {
    const amount = Number(value);
    if (!Number.isFinite(amount)) return '–';
    return `${amount < 0 ? '-' : ''}Rs ${Math.abs(amount).toLocaleString('en-IN', {maximumFractionDigits: 1})}`;
  }

  function selectedBatchQuantity() {
    const input = document.getElementById('recommendation-quantity');
    if (!input) return 1;
    const quantity = Number(input && input.value);
    return Number.isFinite(quantity) && quantity > 0 ? quantity : 0;
  }

  function refreshRecommendationCards() {
    if (!selectedRecommendation) return;
    const quantity = selectedBatchQuantity();
    const bestProfit = Number(selectedRecommendation.net_profit_per_qtl);
    const nearest = selectedRouteRows
      .filter(row => row.sell_at !== selectedRecommendation.sell_at)
      .sort((a, b) => Number(a.distance_km) - Number(b.distance_km))[0];
    const lowest = selectedRouteRows.reduce((min, row) =>
      Number(row.net_profit_per_qtl) < Number(min.net_profit_per_qtl) ? row : min,
    selectedRouteRows[0] || selectedRecommendation);
    const nearestDelta = nearest
      ? bestProfit - Number(nearest.net_profit_per_qtl)
      : null;
    const bestTime = allBestTimeRows.find(row =>
      row.crop === selectedRecommendation.crop &&
      row.buy_at === selectedRecommendation.buy_at &&
      row.best_sell_mandi === selectedRecommendation.sell_at);
    const isRecommended = String(selectedRecommendation.recommended).toLowerCase() === 'true';

    const summary = document.getElementById('recommendation-summary');
    if (!document.getElementById('recommendation-quantity')) {
      summary.innerHTML = `
        <p id="recommendation-lead" class="recommendation-lead"></p>
        <div class="recommendation-stats">
          <div class="recommendation-stat"><label id="route-status-label"></label><strong id="recommended-mandi-value"></strong></div>
          <div class="recommendation-stat"><label>Quantity (quintals)</label><input id="recommendation-quantity" type="number" min="0.1" step="1" value="1" oninput="refreshRecommendationCards()" aria-label="Batch quantity in quintals"></div>
          <div class="recommendation-stat"><label>Estimated net profit / qtl</label><strong id="profit-per-qtl-value"></strong></div>
          <div class="recommendation-stat"><label>Estimated batch net profit</label><strong id="batch-profit-value"></strong></div>
          <div class="recommendation-stat"><label>Compared with nearest alternative</label><strong id="nearest-profit-value"></strong></div>
          <div class="recommendation-stat"><label>Distance</label><strong id="recommended-distance-value"></strong></div>
          <div class="recommendation-stat"><label>Lowest modeled route</label><strong id="lowest-route-value"></strong></div>
          <div class="recommendation-stat"><label>Best sell timing</label><strong id="recommended-timing-value"></strong></div>
        </div>`;
    }
    document.getElementById('recommendation-lead').innerHTML =
      `${esc(selectedRecommendation.crop)}: ${isRecommended ? 'the highest-ranked modeled route' : 'the route selected by the current filters'} is ${esc(selectedRecommendation.buy_at)} to ${esc(selectedRecommendation.sell_at)}. Forecast sale price: <strong>${formatMoney(selectedRecommendation.forecast_price)}/qtl</strong>.`;
    document.getElementById('route-status-label').textContent = isRecommended ? 'Recommended mandi' : 'Selected mandi';
    document.getElementById('recommended-mandi-value').textContent = selectedRecommendation.sell_at;
    document.getElementById('profit-per-qtl-value').textContent = formatMoney(bestProfit);
    document.getElementById('recommended-distance-value').textContent = `${selectedRecommendation.distance_km} km`;
    document.getElementById('recommended-timing-value').textContent = bestTime
      ? `${bestTime.advice} (${bestTime.best_sell_date})`
      : '3-day forecast';
    document.getElementById('batch-profit-value').textContent = formatMoney(bestProfit * quantity);
    document.getElementById('nearest-profit-value').textContent =
      nearestDelta === null ? '–' : formatMoney(nearestDelta * quantity);
    document.getElementById('lowest-route-value').textContent =
      formatMoney(Number(lowest.net_profit_per_qtl) * quantity);

    const routes = [...selectedRouteRows].sort((a, b) =>
      Number(a.distance_km) - Number(b.distance_km));
    const routeHeaders = ['Mandi', 'Distance', 'Best day', 'Forecast price / qtl', 'Net profit / qtl', 'Batch profit'];
    const routeRows = routes.map(row => {
      const timing = allBestTimeRows.find(time =>
        time.crop === row.crop && time.buy_at === row.buy_at && time.best_sell_mandi === row.sell_at);
      const isBest = row.sell_at === selectedRecommendation.sell_at;
      return `<tr>
        <td>${esc(row.sell_at)}${isBest ? ' <span class="badge">Best</span>' : ''}</td>
        <td>${esc(row.distance_km)} km</td>
        <td>${timing ? `${esc(timing.best_sell_date)} (${esc(timing.days_ahead)}d)` : '3-day forecast'}</td>
        <td>${formatMoney(row.forecast_price)}</td>
        <td>${formatMoney(row.net_profit_per_qtl)}</td>
        <td>${formatMoney(Number(row.net_profit_per_qtl) * quantity)}</td>
      </tr>`;
    });
    document.getElementById('nearby-mandi-comparison').innerHTML = routes.length
      ? `<table><thead><tr>${routeHeaders.map(header => `<th>${header}</th>`).join('')}</tr></thead><tbody>${routeRows.join('')}</tbody></table>`
      : `<p style="color:var(--muted);padding:12px;">No route comparison is available.</p>`;

    const breakdown = allProfitRows.find(row =>
      row.crop === selectedRecommendation.crop &&
      row.buy_at === selectedRecommendation.buy_at &&
      row.sell_at === selectedRecommendation.sell_at);
    if (!breakdown) {
      document.getElementById('money-breakdown').innerHTML =
        `<p style="color:var(--muted);padding:12px;">No cost breakdown is available for this route.</p>`;
      return;
    }
    const costRows = [
      ['Sale revenue', Number(breakdown.forecast_sell_price)],
      ['Produce purchase', -Number(breakdown.buy_price)],
      ['Transport', -Number(breakdown.freight_cost)],
      ['Market fee & commission', -Number(breakdown.mandi_fee)],
      ['Loading / unloading', -Number(breakdown.loading_unloading_cost)],
      ['Spoilage loss', -Number(breakdown.shrinkage_loss)],
      ['Holding / storage', -Number(breakdown.holding_cost)],
    ];
    const costTable = costRows.map(([label, amount]) =>
      `<tr><td>${label}</td><td>${formatMoney(Number(amount))}</td><td>${formatMoney(Number(amount) * quantity)}</td></tr>`);
    costTable.push(`<tr><th>Estimated net profit</th><th>${formatMoney(breakdown.net_profit_per_qtl)}</th><th>${formatMoney(Number(breakdown.net_profit_per_qtl) * quantity)}</th></tr>`);
    document.getElementById('money-breakdown').innerHTML = `
      <table><thead><tr><th>Item (per quintal)</th><th>Per qtl</th><th>Batch total</th></tr></thead>
      <tbody>${costTable.join('')}</tbody></table>`;
  }

  function updateRecommendationDashboard() {
    const crop = document.getElementById('filter-crop').value;
    const mandi = document.getElementById('filter-mandi').value;
    let candidates = allRecRows.filter(row =>
      (crop === 'ALL' || row.crop === crop) &&
      (mandi === 'ALL' || row.buy_at === mandi || row.sell_at === mandi));
    if (mandi !== 'ALL' && candidates.some(row => row.buy_at === mandi)) {
      candidates = candidates.filter(row => row.buy_at === mandi);
    } else if (mandi !== 'ALL' && candidates.some(row => row.sell_at === mandi)) {
      candidates = candidates.filter(row => row.sell_at === mandi);
    }
    candidates.sort((a, b) => Number(b.net_profit_per_qtl) - Number(a.net_profit_per_qtl));
    selectedRecommendation = candidates[0] || null;
    if (!selectedRecommendation) {
      document.getElementById('recommendation-summary').innerHTML =
        `<p style="color:var(--muted);">${esc(tr('noData'))}</p>`;
      document.getElementById('nearby-mandi-comparison').innerHTML = '';
      document.getElementById('money-breakdown').innerHTML = '';
      destroyChart('priceOutlook');
      document.getElementById('price-outlook-note').textContent = 'No recommendation is available for the selected filters.';
      return;
    }

    selectedRouteRows = allRecRows.filter(row =>
      row.crop === selectedRecommendation.crop && row.buy_at === selectedRecommendation.buy_at);
    refreshRecommendationCards();

    const requestId = ++outlookRequestId;
    const query = new URLSearchParams({
      crop: selectedRecommendation.crop,
      buy: selectedRecommendation.buy_at,
      sell: selectedRecommendation.sell_at,
    });
    fetch(`/api/price-history?${query}`)
      .then(response => {
        if (!response.ok) throw new Error(`Price history request failed (${response.status})`);
        return response.json();
      })
      .then(history => {
        if (requestId === outlookRequestId) buildPriceOutlook(selectedRecommendation, history);
      })
      .catch(error => {
        if (requestId !== outlookRequestId) return;
        destroyChart('priceOutlook');
        document.getElementById('price-outlook-note').textContent = 'Price outlook could not be loaded.';
        console.error(error);
      });
  }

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
      crops.forEach(c => { const o = document.createElement('option'); o.value = c; o.textContent = UI_TEXT[selectedLanguage]['crop' + c] || c; cropSel.appendChild(o); });
    }
    if (mandiSel.options.length <= 1) {
      const mandis = [...new Set(comparisonRows.map(r => r.mandi).filter(Boolean))];
      mandis.forEach(m => { const o = document.createElement('option'); o.value = m; o.textContent = m; mandiSel.appendChild(o); });
    }
    if (!liveModeActive) {
      populateWatchlistOptions(
        Array.from(cropSel.options).slice(1).map(option => option.value),
        Array.from(mandiSel.options).slice(1).map(option => option.value)
      );
    }
  }

  function populateWatchlistOptions(crops, mandis) {
    const fill = (id, values, placeholder) => {
      const select = document.getElementById(id);
      const selected = select.value;
      select.replaceChildren(new Option(placeholder, ''));
      [...new Set(values)].sort().forEach(value => select.add(new Option(value, value)));
      if (values.includes(selected)) select.value = selected;
    };
    fill('watchlist-crop', crops, 'Choose a crop');
    fill('watchlist-mandi', mandis, 'Choose a mandi');
  }

  function renderWatchlist(items) {
    const container = document.getElementById('watchlist-items');
    container.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('span');
      empty.className = 'help';
      empty.textContent = 'No saved markets yet.';
      container.appendChild(empty);
      return;
    }
    items.forEach(item => {
      const entry = document.createElement('div');
      entry.className = 'watchlist-item';
      const label = document.createElement('span');
      label.textContent = `${item.crop} — ${item.mandi}`;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = 'Remove';
      remove.setAttribute('aria-label', `Remove ${item.crop} at ${item.mandi}`);
      remove.addEventListener('click', () => updateWatchlistPair('remove', item.crop, item.mandi));
      entry.append(label, remove);
      container.appendChild(entry);
    });
  }

  async function loadWatchlist() {
    try {
      const response = await fetch('/api/watchlist');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not load saved markets.');
      renderWatchlist(result.items || []);
    } catch (error) {
      document.getElementById('watchlist-status').textContent = error.message;
    }
  }

  async function updateWatchlistPair(action, crop, mandi) {
    const status = document.getElementById('watchlist-status');
    try {
      const response = await fetch('/api/watchlist', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({action, crop, mandi})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not update saved markets.');
      renderWatchlist(result.items || []);
      status.textContent = action === 'save' ? 'Market saved to your account.' : 'Market removed.';
    } catch (error) {
      status.textContent = error.message;
    }
  }

  function saveWatchlistPair() {
    const crop = document.getElementById('watchlist-crop').value;
    const mandi = document.getElementById('watchlist-mandi').value;
    if (!crop || !mandi) {
      document.getElementById('watchlist-status').textContent = 'Choose both a crop and a mandi.';
      return;
    }
    updateWatchlistPair('save', crop, mandi);
  }

  function renderLiveAnalytics(live) {
    const records = live.records || [];
    const history = live.history || records;
    const dates = [...new Set(history.map(row => row.date).filter(Boolean))].sort();
    const crops = [...new Set(history.map(row => row.crop).filter(Boolean))].sort();
    const mandis = [...new Set(history.map(row => row.mandi).filter(Boolean))].sort();
    populateWatchlistOptions(crops, mandis);
    document.getElementById('live-kpi-observations').textContent = history.length.toLocaleString('en-IN');
    document.getElementById('live-kpi-dates').textContent = dates.length.toLocaleString('en-IN');
    document.getElementById('live-kpi-crops').textContent = crops.length.toLocaleString('en-IN');
    document.getElementById('live-kpi-markets').textContent = mandis.length.toLocaleString('en-IN');

    destroyChart('liveLatest');
    const latestRows = records.slice(0, 60);
    charts.liveLatest = new Chart(document.getElementById('chart-live-latest').getContext('2d'), {
      type: 'bar',
      data: {
        labels: latestRows.map(row => `${row.crop} — ${row.mandi}${row.market ? ` (${row.market})` : ''}`),
        datasets: [{
          label: 'Observed modal price',
          data: latestRows.map(row => Number(row.price)),
          backgroundColor: latestRows.map((_, index) => COLORS[index % COLORS.length] + 'cc'),
          borderColor: latestRows.map((_, index) => COLORS[index % COLORS.length]),
          borderWidth: 1,
        }],
      },
      options: {
        responsive: true,
        plugins: { legend: { labels: { color: 'var(--text)' } } },
        scales: {
          x: { ticks: { color: 'var(--muted)', maxRotation: 55, minRotation: 35 }, grid: { color: 'var(--border)' } },
          y: { beginAtZero: true, ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' } },
        },
      },
    });

    const grouped = new Map();
    for (const row of history) {
      const price = Number(row.price);
      if (!row.date || !row.crop || !Number.isFinite(price)) continue;
      const key = `${row.date}|${row.crop}`;
      const entry = grouped.get(key) || {sum: 0, count: 0};
      entry.sum += price;
      entry.count += 1;
      grouped.set(key, entry);
    }
    const observedCrops = [...new Set([...grouped.keys()].map(key => key.split('|')[1]))].sort();
    destroyChart('liveHistory');
    charts.liveHistory = new Chart(document.getElementById('chart-live-history').getContext('2d'), {
      type: 'line',
      data: {
        labels: dates,
        datasets: observedCrops.map((crop, index) => ({
          label: crop,
          data: dates.map(date => {
            const entry = grouped.get(`${date}|${crop}`);
            return entry ? Number((entry.sum / entry.count).toFixed(2)) : null;
          }),
          borderColor: COLORS[index % COLORS.length],
          backgroundColor: COLORS[index % COLORS.length],
          pointRadius: 4,
          borderWidth: 2,
          spanGaps: false,
          tension: 0.2,
        })),
      },
      options: {
        responsive: true,
        plugins: { legend: { labels: { color: 'var(--text)' } } },
        scales: {
          x: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' } },
          y: { ticks: { color: 'var(--muted)' }, grid: { color: 'var(--border)' } },
        },
      },
    });

    const latestDate = live.latest_date || 'unknown date';
    const parsedDate = Date.parse(`${latestDate}T00:00:00Z`);
    const ageDays = Number.isFinite(parsedDate)
      ? Math.max(0, Math.floor((Date.now() - parsedDate) / 86400000))
      : null;
    const freshness = ageDays !== null && ageDays > 2
      ? ` The latest fetched observation is ${ageDays} days old; use Refresh Agmarknet to fetch again.`
      : '';
    document.getElementById('live-market-note').textContent =
      `${live.displayed_observations || records.length} real Agmarknet observations are shown; latest observation date: ${latestDate}.${freshness}`;

    document.getElementById('live-model-status').textContent =
      `These charts use fetched Agmarknet observations only (${dates.length} distinct date(s), latest: ${latestDate}). Saved model and analysis charts are displayed separately below and are not live-feed results.`;
  }

  function showLiveDashboard(live) {
    liveModeActive = true;
    document.getElementById('data-source-badge').textContent = 'Agmarknet observations';
    document.getElementById('data-source-badge').style.color = '#2e7d32';
    document.getElementById('data-source-badge').style.fontWeight = '700';
    document.getElementById('last-updated-text').textContent = live.latest_date || '–';
    document.getElementById('kpi-rows').textContent = live.displayed_observations || '0';
    document.getElementById('live-market-panel').style.display = 'block';
    document.getElementById('live-analytics-panel').style.display = 'block';
    document.getElementById('analytics-dashboard').style.display = 'block';
    document.getElementById('saved-analysis-note').style.display = 'block';
    document.getElementById('live-market-table').innerHTML = renderTable(live.records || []);
    renderLiveAnalytics(live);
  }

  async function refreshLivePrices() {
    const button = document.getElementById('refresh-live-button');
    const status = document.getElementById('refresh-live-status');
    button.disabled = true;
    button.textContent = 'Fetching Agmarknet…';
    status.textContent = 'Requesting latest real observations. This may take a minute.';
    try {
      const response = await fetch('/api/refresh-live', {method: 'POST'});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `Refresh failed (${response.status})`);
      showLiveDashboard(result);
      status.textContent = `Updated from Agmarknet. Latest observation: ${result.latest_date}; ${result.displayed_observations} records.`;
    } catch (error) {
      status.textContent = `Refresh failed: ${error.message}`;
      console.error(error);
    } finally {
      button.disabled = false;
      button.textContent = tr('refreshLive');
    }
  }

  function applyFilters() {
    buildRmseChart(allModelRows);
    buildR2Chart(allModelRows);
    updateRecommendationDashboard();
    document.getElementById('table-comparison').innerHTML = renderTable(filterRowsBySelection(allComparisonRows, 'crop', ['mandi']));
    document.getElementById('recommendations').innerHTML = renderTable(filterRowsBySelection(allRecRows, 'crop', ['buy_at','sell_at']));
    document.getElementById('table-best-time').innerHTML = renderTable(filterRowsBySelection(allBestTimeRows, 'crop', ['buy_at','best_sell_mandi']));
    document.getElementById('table-profit-breakdown').innerHTML = renderTable(filterRowsBySelection(allProfitRows, 'crop', ['buy_at','sell_at']));
  }

  // ── Load all data ───────────────────────────────────────────────────────────
  async function loadAll() {
    const liveResponse = await fetch('/api/live-prices');
    const live = await liveResponse.json();
    if (live.available) {
      showLiveDashboard(live);
    } else {
      liveModeActive = false;
      document.getElementById('live-market-panel').style.display = 'none';
      document.getElementById('live-analytics-panel').style.display = 'none';
      document.getElementById('analytics-dashboard').style.display = 'block';
      document.getElementById('saved-analysis-note').style.display = 'none';
    }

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
      if (!liveModeActive) {
        document.getElementById('kpi-rows').textContent = d.total_rows || '–';
        const badge = document.getElementById('data-source-badge');
        const isReal = (d.data_source || '').toLowerCase() === 'real';
        if (badge) {
          badge.textContent = isReal ? tr('realBadge') : tr('syntheticBadge');
          badge.style.color = isReal ? '#2e7d32' : '#e65100';
          badge.style.fontWeight = '700';
        }
        const lu = document.getElementById('last-updated-text');
        if (lu) lu.textContent = d.last_updated || '–';
      }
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
    allBestTimeRows = await fetch('/api/csv/table_best_time_to_sell.csv').then(r => r.json());
    document.getElementById('table-best-time').innerHTML = renderTable(allBestTimeRows);

    // Module 5: Net Profit Breakdown
    allProfitRows = await fetch('/api/csv/table_profit_breakdown.csv').then(r => r.json());
    document.getElementById('table-profit-breakdown').innerHTML = renderTable(allProfitRows);
    updateRecommendationDashboard();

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
  loadWatchlist();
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
  <button id="chat-fab" onclick="toggleChat()" title="Ask AgriBot" data-i18n-title="chatTitle">
    🌾
    <span class="badge" id="chat-badge">1</span>
  </button>

  <!-- Chat panel -->
  <div id="chat-panel">
    <div id="chat-header">
      <div>
        <div class="title" data-i18n="chatTitle">🤖 AgriBot Assistant</div>
        <div class="subtitle" data-i18n="chatSubtitle">Ask about prices, profits & where to sell</div>
      </div>
      <button id="chat-close" onclick="toggleChat()">✕</button>
    </div>

    <div id="chat-suggestions">
      <button class="suggestion-btn" onclick="sendSuggestion(this)" data-i18n="chatSuggestion1">Where should I sell my potato from Amritsar?</button>
      <button class="suggestion-btn" onclick="sendSuggestion(this)" data-i18n="chatSuggestion2">Is it profitable to sell tomato in Delhi at 2200 if I bought at 1800?</button>
      <button class="suggestion-btn" onclick="sendSuggestion(this)" data-i18n="chatSuggestion3">How reliable are your predictions?</button>
    </div>

    <div id="chat-messages"></div>
    <div id="chat-char-count">0 / 500</div>

    <div id="chat-input-row">
      <textarea id="chat-input" rows="1" placeholder="Ask about crops, prices, profits…" data-i18n-placeholder="chatPlaceholder"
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
      appendMsg('assistant', tr('chatWelcome'), []);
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
      tl.textContent = tr('chatBasedOn') + [...new Set(toolsUsed)].join(', ');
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
          history: chatHistory.slice(-11, -1),   // last 10 (excluding the one just added)
          language: selectedLanguage
        })
      });
      const data = await res.json();
      hideTyping();
      appendMsg('assistant', data.reply || 'Sorry, I could not get a response.', data.tools_used || []);
    } catch (err) {
      hideTyping();
      appendMsg('assistant', tr('networkError'), []);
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
    if (el) el.textContent = tr('refreshCountdown').replace('{seconds}', _cd);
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
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _session_claims(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        session_cookie = cookie.get(_SESSION_COOKIE_NAME)
        if session_cookie is None or not session_cookie.value:
            return None

        firebase_admin, auth = _firebase_admin_modules()
        try:
            return auth.verify_session_cookie(session_cookie.value, check_revoked=True)
        except auth.InvalidSessionCookieError:
            return None
        except firebase_admin.exceptions.FirebaseError as error:
            raise RuntimeError("Firebase could not validate the session. Please try again.") from error

    def _require_authenticated(self):
        try:
            claims = self._session_claims()
        except RuntimeError as error:
            self.send_json({"error": str(error)}, status=503)
            return False
        if claims is None:
            self.send_json({"error": "Sign in to access this resource."}, status=401)
            return False
        uid = claims.get("uid")
        if not isinstance(uid, str) or not uid:
            self.send_json({"error": "The Firebase session does not include a user identity."}, status=401)
            return False
        self.authenticated_uid = uid
        return True

    def _origin_matches_host(self):
        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        return not origin or urlparse(origin).netloc.casefold() == host.casefold()

    def _secure_cookie(self):
        return (
            self.headers.get("Origin", "").lower().startswith("https://")
            or self.headers.get("X-Forwarded-Proto", "").lower() == "https"
        )

    def do_HEAD(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path in ("/", "/login"):
            try:
                claims = self._session_claims()
            except RuntimeError:
                claims = None
            body = (page_html() if path == "/" and claims else login_html()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return

        try:
            claims = self._session_claims()
        except RuntimeError:
            self.send_response(503)
            self.end_headers()
            return
        if claims is None:
            self.send_response(401)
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
            try:
                claims = self._session_claims()
                body = (page_html() if claims else login_html()).encode("utf-8")
            except RuntimeError as error:
                body = login_html(str(error)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/login":
            body = login_html().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if not self._require_authenticated():
            return

        if path == "/api/watchlist":
            try:
                self.send_json({"items": _watchlist_rows(self.authenticated_uid)})
            except RuntimeError as error:
                self.send_json({"error": str(error)}, status=503)
            return

        if path.startswith("/api/csv/"):
            name = Path(path[len("/api/csv/"):]).name
            self.send_json(read_csv(name))
            return

        if path == "/api/live-prices":
            self.send_json(_live_price_payload())
            return

        if path == "/api/price-history":
            query = parse_qs(parsed.query)
            crop = query.get("crop", [""])[0]
            buy_mandi = query.get("buy", [""])[0]
            sell_mandi = query.get("sell", [""])[0]
            histories = {"buy": [], "sell": []}
            dataset = RESULTS_DIR / "dataset_used.csv"
            if not dataset.exists():
                dataset = DATA_DIR / "processed" / "prices_all.csv"
            if not dataset.exists():
                dataset = DATA_DIR / "mandi_prices.csv"

            if crop and buy_mandi and sell_mandi and dataset.is_file():
                mandi_keys = {buy_mandi: "buy", sell_mandi: "sell"}
                with dataset.open("r", encoding="utf-8", newline="") as source:
                    for row in csv.DictReader(source):
                        if row.get("crop") != crop or row.get("mandi") not in mandi_keys:
                            continue
                        try:
                            price = float(row.get("price", ""))
                        except (TypeError, ValueError):
                            continue
                        histories[mandi_keys[row["mandi"]]].append({
                            "date": row.get("date", ""),
                            "price": price,
                        })

            for key in histories:
                histories[key] = sorted(
                    (row for row in histories[key] if row["date"]),
                    key=lambda row: row["date"],
                )[-45:]
            self.send_json(histories)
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

        if path == "/api/session":
            if not self._origin_matches_host():
                self.send_json({"error": "Cross-origin sign-in requests are not allowed."}, status=403)
                return

            authorization = self.headers.get("Authorization", "")
            scheme, separator, id_token = authorization.partition(" ")
            if not separator or scheme.casefold() != "bearer" or not id_token.strip():
                self.send_json({"error": "A Firebase sign-in token is required."}, status=401)
                return

            try:
                firebase_admin, auth = _firebase_admin_modules()
            except RuntimeError as error:
                self.send_json({"error": str(error)}, status=503)
                return

            try:
                auth.verify_id_token(id_token.strip(), check_revoked=True)
                session_cookie = auth.create_session_cookie(
                    id_token.strip(), expires_in=_SESSION_DURATION
                )
            except auth.InvalidIdTokenError:
                self.send_json({"error": "Firebase sign-in token is invalid or expired."}, status=401)
                return
            except firebase_admin.exceptions.FirebaseError as error:
                logging.error("Firebase session creation failed: %s", error)
                self.send_json(
                    {"error": "Firebase could not create a session. Check the server credentials and try again."},
                    status=503,
                )
                return

            cookie_header = (
                f"{_SESSION_COOKIE_NAME}={session_cookie}; Path=/; Max-Age={int(_SESSION_DURATION.total_seconds())}; "
                "HttpOnly; SameSite=Strict"
            )
            if self._secure_cookie():
                cookie_header += "; Secure"
            self.send_response(204)
            self.send_header("Set-Cookie", cookie_header)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if path == "/api/logout":
            if not self._origin_matches_host():
                self.send_json({"error": "Cross-origin sign-out requests are not allowed."}, status=403)
                return
            cookie_header = (
                f"{_SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; "
                "HttpOnly; SameSite=Strict"
            )
            if self._secure_cookie():
                cookie_header += "; Secure"
            self.send_response(204)
            self.send_header("Set-Cookie", cookie_header)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if not self._require_authenticated():
            return

        if path == "/api/watchlist":
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length < 0 or length > 8192:
                    self.send_json({"error": "Watchlist request is too large."}, status=413)
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self.send_json({"error": "Invalid watchlist request body."}, status=400)
                return

            if not isinstance(body, dict):
                self.send_json({"error": "Invalid watchlist request body."}, status=400)
                return
            action = body.get("action")
            crop = body.get("crop")
            mandi = body.get("mandi")
            if (
                action not in ("save", "remove")
                or not isinstance(crop, str)
                or not isinstance(mandi, str)
                or not crop.strip()
                or not mandi.strip()
                or len(crop.strip()) > 80
                or len(mandi.strip()) > 80
            ):
                self.send_json(
                    {"error": "Provide a valid action, crop, and mandi (up to 80 characters each)."},
                    status=400,
                )
                return
            try:
                items = _update_watchlist(
                    self.authenticated_uid, action, crop.strip(), mandi.strip()
                )
            except ValueError as error:
                self.send_json({"error": str(error)}, status=400)
                return
            except RuntimeError as error:
                self.send_json({"error": str(error)}, status=503)
                return
            self.send_json({"items": items})
            return

        if path == "/api/refresh-live":
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                self.send_json({"error": "Agmarknet refresh is available only from this computer."}, status=403)
                return

            if not self._origin_matches_host():
                self.send_json({"error": "Cross-origin refresh requests are not allowed."}, status=403)
                return

            global _last_live_refresh_at
            with _live_refresh_lock:
                now = time.monotonic()
                remaining = _LIVE_REFRESH_COOLDOWN_SECONDS - (now - _last_live_refresh_at)
                if remaining > 0:
                    self.send_json({
                        "error": f"Please wait {int(remaining) + 1} seconds before refreshing again."
                    }, status=429)
                    return
                _last_live_refresh_at = now

            try:
                from data_loader import refresh_live_prices
                refresh_live_prices()
            except RuntimeError as error:
                logging.warning("Agmarknet refresh failed: %s", error)
                self.send_json({"error": str(error)}, status=503)
                return

            live = _live_price_payload()
            if not live["available"]:
                self.send_json({
                    "error": "Agmarknet refresh completed, but no usable real observations were saved."
                }, status=502)
                return
            self.send_json(live)
            return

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
            language = body.get("language", "en")
            if not isinstance(language, str) or language not in CHAT_LANGUAGES:
                language = "en"

            # Get caller IP for rate limiting
            client_ip = self.headers.get("X-Forwarded-For", self.client_address[0])

            try:
                result = run_chat(message, history, client_ip, language)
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
    server = ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    print(f"🌾 AgriArbitrage Dashboard v2.0 → http://localhost:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        server.server_close()
