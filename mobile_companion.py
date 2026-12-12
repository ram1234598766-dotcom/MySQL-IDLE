"""Authenticated, LAN-only HTTPS companion for MySQL IDLE.

The desktop app starts this TLS-protected service only after the user explicitly
enables it. The short-lived certificate and pairing secret are never persisted.
"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import ipaddress
import json
import os
import secrets
import socket
import ssl
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from feature_governor import FeatureGovernor
from password_auth import is_password_record, verify_password

import pymysql

APP_NAME = "MySQL IDLE Mobile"
IDLE_TIMEOUT_SECONDS = 30 * 60
MAX_SESSIONS = 5
MAX_BODY_BYTES = 512 * 1024
MAX_SQL_BYTES = 256 * 1024
MAX_RESULT_BYTES = 512 * 1024 * 1024
MAX_CONCURRENT_REQUESTS = 24
FETCH_BATCH_SIZE = 64
MAX_PREVIEW_ROWS = 150
MAX_PREVIEW_COLUMNS = 60
MAX_PREVIEW_CELL_CHARS = 200
PAIR_LOCKOUT_SECONDS = 60
MAX_PAIR_FAILURES = 8

# ---------------------------------------------------------------------------
# HTML template – kept as a module-level string for simplicity.
# ---------------------------------------------------------------------------

MOBILE_HTML = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#101827">
<meta name="color-scheme" content="dark">
<title>MySQL IDLE Mobile</title>
<style>
:root{
  color-scheme: dark;
  --bg: #0b1020;
  --panel: #111a2b;
  --line: #2a3850;
  --text: #edf3ff;
  --muted: #9eacc3;
  --accent: #61a8ff;
  --good: #66d9a7;
  --bad: #ff8f98;
  --danger: #78414d;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  background:
    radial-gradient(1000px 500px at 20% -10%, #1e3556 0%, var(--bg) 60%),
    var(--bg);
  color: var(--text);
  font: 15px/1.5 system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  touch-action: none;
}
button,
input,
textarea { touch-action: manipulation; }
button { min-height: 44px; }
input,
textarea { min-height: 44px; }
button:focus-visible,
a:focus-visible,
input:focus-visible,
textarea:focus-visible {
  outline: 3px solid var(--accent);
  outline-offset: 2px;
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    scroll-behavior: auto !important;
    animation: none !important;
    transition: none !important;
  }
}
header {
  padding: 18px 16px 12px;
  border-bottom: 1px solid var(--line);
  position: sticky;
  top: 0;
  background: #0b1020ed;
  backdrop-filter: blur(12px);
  z-index: 3;
}
header .sub { color: var(--muted); font-size: 12px; }
header .rowhead { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
h1 { font-size: 20px; margin: 0; letter-spacing: .2px; }
.wrap {
  width: min(1100px, 100%);
  margin: auto;
  padding: 16px;
  display: grid;
  gap: 14px;
}
.panel {
  background: linear-gradient(180deg, #141f32, var(--panel));
  border: 1px solid var(--line);
  border-radius: 16px;
  padding: 16px;
  box-shadow: 0 12px 32px rgba(0, 0, 0, .2);
}
.panel h2 { font-size: 16px; margin: 0 0 12px; }
.grid { display: grid; gap: 10px; }
.field { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.field.wide { grid-column: 1 / -1; }
label { font-size: 12px; color: var(--muted); }
input,
textarea,
select {
  font: inherit;
  color: var(--text);
  background: #09111f;
  border: 1px solid #34445e;
  border-radius: 10px;
  padding: 10px 12px;
  width: 100%;
  min-width: 0;
  outline: none;
}
input:focus,
textarea:focus { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent); }
textarea {
  font: 13px/1.55 ui-monospace, SFMono-Regular, Consolas, monospace;
  min-height: 170px;
  resize: vertical;
  tab-size: 4;
}
.actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px; }
button,
.button {
  border: 1px solid #3a4d69;
  border-radius: 10px;
  padding: 10px 14px;
  background: #192841;
  color: var(--text);
  font: 600 14px system-ui;
  cursor: pointer;
  text-decoration: none;
}
button.primary { background: #1d65c1; border-color: #2b81e9; }
button.danger { color: #ffc2c7; border-color: var(--danger); }
button:disabled { opacity: .5; cursor: wait; }
.hint,
.muted { color: var(--muted); font-size: 12px; }
.status {
  padding: 10px 12px;
  border-radius: 10px;
  background: #15243a;
  color: var(--muted);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.status.good { color: var(--good); }
.status.bad { color: var(--bad); }
.hidden { display: none !important; }
.rowhead { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.table-wrap {
  overflow: auto;
  max-height: 55vh;
  border: 1px solid var(--line);
  border-radius: 10px;
  margin-top: 12px;
}
table { border-collapse: separate; border-spacing: 0; width: max-content; min-width: 100%; font: 12px/1.4 ui-monospace, SFMono-Regular, Consolas, monospace; }
th,
td { padding: 8px 10px; border-bottom: 1px solid #27364b; border-right: 1px solid #27364b; text-align: left; vertical-align: top; max-width: 340px; overflow-wrap: anywhere; white-space: pre-wrap; }
th { position: sticky; top: 0; background: #1b2a40; color: #cfe3ff; }
td { background: #101a2a; }
tr:nth-child(even) td { background: #131f31; }
.null { color: #8190a8; font-style: italic; }
.metrics { display: flex; gap: 12px; flex-wrap: wrap; color: var(--muted); font-size: 12px; }
.metrics strong { color: var(--text); }
footer {
  padding: 0 16px 24px;
  color: var(--muted);
  font-size: 11px;
  text-align: center;
}
.badge { border: 1px solid #36506f; border-radius: 20px; padding: 3px 8px; font-size: 11px; color: #bddaff; }
.brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
.brand-logo { width: 42px; height: 42px; flex: none; }
.secret-control { display: flex; align-items: stretch; gap: 6px; }
.secret-control input { flex: 1; min-width: 0; }
.secret-control button { flex: none; min-width: 66px; padding: 8px 12px; }
@media (min-width: 850px) {
  .wrap { grid-template-columns: 340px minmax(0, 1fr); align-items: start; }
  .editor { grid-column: 2; grid-row: 1 / 3; }
  .connection { grid-column: 1; grid-row: 1; }
  .result { grid-column: 1 / -1; }
  .grid { grid-template-columns: 1fr 1fr; }
  .field.wide { grid-column: 1 / -1; }
}
@media (max-width: 420px) {
  .wrap { padding: 10px; }
  .panel { padding: 12px; }
  .grid { grid-template-columns: 1fr 1fr; }
  .field.wide { grid-column: 1 / -1; }
  header { padding: 14px 12px 10px; }
}
</style>
</head>
<body>
<header>
<div class="rowhead">
  <div class="brand">
    <svg class="brand-logo" viewBox="0 0 48 48" role="img" aria-label="MySQL IDLE logo">
      <rect x="1" y="1" width="46" height="46" rx="11" fill="#0f172a"/>
      <path d="M12 15 21 24 12 33 16.5 37.5 30 24 16.5 10.5Z" fill="#22d3ee"/>
      <rect x="27" y="30" width="10" height="4" rx="1.5" fill="#2563eb"/>
    </svg>
    <div>
      <h1>MySQL IDLE <span class="badge">Android companion</span></h1>
      <div class="sub">Responsive SQL workspace · session-only credentials</div>
    </div>
  </div>
  <div id="connectionBadge" class="badge">Not connected</div>
</div>
</header>

<main class="wrap">
<section id="pairPanel" class="panel">
  <h2>Unlock and pair with desktop</h2>
  <p class="muted">
    Enter the same MySQL IDLE master password you set on Windows and the temporary code shown in
    Tools → Android / Mobile Companion. The Windows desktop rejects a wrong password. Compare the
    SHA-256 certificate fingerprint before connecting and keep both devices on the same trusted
    private network.
  </p>
  <div class="field">
    <label for="masterPassword">MySQL IDLE master password</label>
    <div class="secret-control">
      <input id="masterPassword" type="password"
             autocomplete="current-password"
             aria-describedby="masterPasswordHint">
      <button id="masterPasswordToggle"
              type="button"
              aria-label="Show master password"
              aria-pressed="false">Show</button>
    </div>
    <span id="masterPasswordHint" class="hint">
      This must match the password configured on the Windows desktop. It is checked over HTTPS
      and is not saved on Android.
    </span>
  </div>
  <div class="field" style="margin-top: 12px">
    <label for="pairCode">Temporary pairing code</label>
    <input id="pairCode"
           inputmode="numeric"
           pattern="[0-9]{10}"
           maxlength="10"
           autocomplete="off"
           autocapitalize="none"
           spellcheck="false"
           placeholder="10-digit code from desktop">
  </div>
  <div class="actions">
    <button class="primary" id="pairBtn">Unlock and pair</button>
  </div>
  <div id="pairStatus" class="status" style="margin-top: 12px">
    Both the master password and pairing code are required.
  </div>
</section>

<section id="connectionPanel" class="panel connection hidden">
  <div class="rowhead">
    <h2>MySQL connection</h2>
    <button id="disconnectBtn" class="danger">Disconnect</button>
  </div>
  <div class="grid">
    <div class="field">
      <label for="host">Host (as seen by desktop)</label>
      <input id="host" value="localhost" autocomplete="off">
    </div>
    <div class="field">
      <label for="port">Port</label>
      <input id="port" value="3306" inputmode="numeric">
    </div>
    <div class="field">
      <label for="user">Username</label>
      <input id="user" autocomplete="username">
    </div>
    <div class="field">
      <label for="password">Password (not saved)</label>
      <div class="secret-control">
        <input id="password" type="password"
               autocomplete="current-password"
               aria-describedby="passwordHint">
        <button id="passwordToggle"
                type="button"
                aria-label="Show password"
                aria-pressed="false">Show</button>
      </div>
      <span id="passwordHint" class="hint">
        Hidden by default and cleared after a successful connection.
      </span>
    </div>
    <div class="field wide">
      <label>
        <input id="tlsVerify" type="checkbox" checked
               style="width: auto; margin-right: 8px">
        Require verified TLS to MySQL (recommended)
      </label>
      <span class="hint">
        The MySQL server must present a certificate trusted by the desktop system or the CA file
        below.
      </span>
    </div>
    <div class="field wide">
      <label for="tlsCa">MySQL CA certificate path on desktop (optional)</label>
      <input id="tlsCa"
             autocomplete="off"
             spellcheck="false"
             placeholder="C:\certs\mysql-ca.pem">
      <span class="hint">
        This path is read on the desktop computer, not on the phone.
      </span>
    </div>
    <div class="field wide">
      <label><input id="database" autocomplete="off"></label>
      <label><input id="autocommit" type="checkbox" checked
               style="width: auto; margin-right: 8px">
        Auto-commit each statement
      </label>
    </div>
    <div class="actions">
      <button class="primary" id="connectBtn">Connect to MySQL</button>
    </div>
    <div class="hint">
      The desktop computer connects to MySQL. For a local database on that computer, use localhost.
    </div>
    <div id="dbStatus" class="status" style="margin-top: 10px">Not connected</div>
  </div>
</section>

<section id="editorPanel" class="panel editor hidden">
  <div class="rowhead">
    <h2>SQL editor</h2>
    <span class="hint">Ctrl/⌘ + Enter to run</span>
  </div>
  <textarea id="sql"
             autocapitalize="off"
             autocomplete="off"
             spellcheck="false"
             aria-label="SQL editor"
             placeholder="SELECT VERSION();"></textarea>
  <div class="actions">
    <button id="runBtn" class="primary" disabled>Run SQL</button>
    <button id="clearBtn">Clear</button>
    <button id="historyBackBtn" disabled>Previous</button>
    <button id="historyForwardBtn" disabled>Next</button>
    <span id="historyCount" class="hint">0/50 queries in memory</span>
    <button id="commitBtn" disabled>Commit</button>
    <button id="rollbackBtn" disabled>Rollback</button>
  </div>
  <div class="actions">
    <select id="templateSelect" aria-label="SQL template">
      <option value="">Quick SQL template…</option>
      <option value="SELECT VERSION();">Server version</option>
      <option value="SELECT DATABASE();">Current database</option>
      <option value="SHOW DATABASES;">List databases</option>
      <option value="SHOW TABLES;">List tables</option>
      <option value="SELECT NOW();">Current server time</option>
    </select>
    <button id="insertTemplateBtn">Insert template</button>
  </div>
  <div id="queryStatus" class="status" style="margin-top: 12px">Ready.</div>
</section>

<section id="resultPanel" class="panel result hidden">
  <div class="rowhead">
    <h2>Result</h2>
    <button id="exportBtn" disabled>Export complete CSV</button>
  </div>
  <div id="metrics" class="metrics"></div>
  <div id="resultTable"
       class="table-wrap"
       role="region"
       aria-label="Query results"
       tabindex="0">
    <div class="muted" style="padding: 12px">Run a query to see results.</div>
  </div>
</section>
</main>

<footer>
  HTTPS is certificate-pinned between the app and desktop.
  Use a trusted private network; never expose this service to the public internet.
</footer>

<script>
(() => {'use strict';
const $ = id => document.getElementById(id);
let sessionToken = '';
sessionStorage.removeItem('mysqlIdleMobileSession');
let lastResult = false;
let connected = false;
let queryRunning = false;
let historyIndex = 0;
let historyDraft = '';
const queryHistory = [];

function status(id, msg, kind = '') {
  const el = $(id);
  el.textContent = msg;
  el.className = 'status ' + (kind ? kind : '');
}

function updateActionStates() {
  const d = !connected || queryRunning;
  $('runBtn').disabled = d;
  $('commitBtn').disabled = d;
  $('rollbackBtn').disabled = d;
  $('connectBtn').disabled = queryRunning;
  $('exportBtn').disabled = !lastResult || queryRunning;
}

function setConnectedState(value) {
  connected = !!value;
  updateActionStates();
}

function clearSession() {
  sessionToken = '';
  sessionStorage.removeItem('mysqlIdleMobileSession');
  setConnectedState(false);
  lastResult = false;
  clearQueryHistory();
  $('sql').value = '';
  updateActionStates();
  showApp(false);
}

function showApp(show) {
  $('pairPanel').classList.toggle('hidden', show);
  $('connectionPanel').classList.toggle('hidden', !show);
  $('editorPanel').classList.toggle('hidden', !show);
  $('resultPanel').classList.toggle('hidden', !show);
}

function updateHistoryControls() {
  const total = queryHistory.length;
  $('historyBackBtn').disabled = !total || historyIndex <= 0;
  $('historyForwardBtn').disabled = !total || historyIndex >= total;
  $('historyCount').textContent = total + '/50 queries in memory';
}

function rememberQuery(sql) {
  if (queryHistory[queryHistory.length - 1] !== sql) {
    queryHistory.push(sql);
    if (queryHistory.length > 50) queryHistory.shift();
  }
  historyIndex = queryHistory.length;
  historyDraft = '';
  updateHistoryControls();
}

function moveHistory(direction) {
  if (!queryHistory.length) return;
  const input = $('sql');
  if (historyIndex === queryHistory.length) historyDraft = input.value;
  const next = Math.max(0, Math.min(queryHistory.length, historyIndex + direction));
  if (next === historyIndex) return;
  historyIndex = next;
  input.value = historyIndex === queryHistory.length ? historyDraft : queryHistory[historyIndex];
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
  updateHistoryControls();
}

function clearQueryHistory() {
  queryHistory.length = 0;
  historyIndex = 0;
  historyDraft = '';
  updateHistoryControls();
}

async function api(path, data, method = 'POST') {
  const headers = {};
  if (method !== 'GET') headers['Content-Type'] = 'application/json';
  if (sessionToken) headers.Authorization = 'Bearer ' + sessionToken;
  const response = await fetch(path, { method, headers,
    body: method === 'GET' ? undefined : JSON.stringify(data || {}) });
  let json = {};
  try { json = await response.json() } catch {}
  if (response.status === 401) {
    const message = json.error || 'Pairing expired. Pair again.';
    clearSession();
    throw new Error(message);
  }
  if (!response.ok || json.ok === false) {
    const message = json.error || ('Request failed (' + response.status + ')');
    throw Object.assign(new Error(message), json);
  }
  return json;
}

$('passwordToggle').onclick = () => {
  const reveal = $('password').type === 'password';
  $('password').type = reveal ? 'text' : 'password';
  $('passwordToggle').textContent = reveal ? 'Hide' : 'Show';
  $('passwordToggle').setAttribute('aria-pressed', String(reveal));
  $('passwordToggle').setAttribute('aria-label',
    reveal ? 'Hide password' : 'Show password');
};

$('masterPasswordToggle').onclick = () => {
  const reveal = $('masterPassword').type === 'password';
  $('masterPassword').type = reveal ? 'text' : 'password';
  $('masterPasswordToggle').textContent = reveal ? 'Hide' : 'Show';
  $('masterPasswordToggle').setAttribute('aria-pressed', String(reveal));
  $('masterPasswordToggle').setAttribute('aria-label',
    reveal ? 'Hide master password' : 'Show master password');
};

$('pairBtn').onclick = async () => {
  const btn = $('pairBtn');
  btn.disabled = true;
  try {
    const r = await fetch('/api/pair', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: $('pairCode').value.trim(),
                           masterPassword: $('masterPassword').value })
    });
    const j = await r.json();
    if (!r.ok || !j.ok) throw new Error(j.error || 'Pairing failed');
    sessionToken = j.token;
    $('masterPassword').value = '';
    $('pairCode').value = '';
    showApp(true);
    status('dbStatus', 'Not connected');
    $('connectionBadge').textContent = 'Unlocked · not connected';
    status('pairStatus', 'Master password verified. Device paired.', 'good');
  } catch (e) {
    $('masterPassword').value = '';
    status('pairStatus', e.message, 'bad');
  } finally {
    btn.disabled = false;
  }
};

$('connectBtn').onclick = async () => {
  const b = $('connectBtn');
  b.disabled = true;
  try {
    const r = await api('/api/connect', {
      host: $('host').value.trim(),
      port: $('port').value.trim(),
      user: $('user').value,
      password: $('password').value,
      database: $('database').value.trim(),
      autocommit: $('autocommit').checked,
      tlsVerify: $('tlsVerify').checked,
      sslCa: $('tlsCa').value.trim()
    });
    setConnectedState(true);
    lastResult = false;
    $('resultPanel').classList.add('hidden');
    $('resultTable').textContent = 'Run a query to see results.';
    status('dbStatus', 'Connected to ' + r.serverVersion, 'good');
    $('connectionBadge').textContent = 'Connected · ' + (r.database || 'no database');
    $('password').value = '';
    updateActionStates();
  } catch (e) {
    status('dbStatus', e.message + (connected ? ' The previous connection is still active.' : ''), 'bad');
  } finally {
    b.disabled = false;
    updateActionStates();
  }
};

async function governedQuery(sql) {
  try {
    return await api('/api/query', { sql });
  } catch (e) {
    if (!e.approval_required || !e.approvalToken) throw e;
    const promptText = 'Feature Governance flagged ' + (e.category || 'high-impact') +
      ' SQL (' + (e.risk || 'high') + ' risk).\n\n' +
      (e.reason || 'This statement may cause significant changes.') + '\n\n' +
      'Approve this exact statement once?';
    if (!window.confirm(promptText)) throw new Error('Cancelled by Feature Governance.');
    return api('/api/query', { sql, approvalToken: e.approvalToken });
  }
}

$('runBtn').onclick = async () => {
  const sql = $('sql').value.trim();
  if (!sql) {
    status('queryStatus', 'Enter a SQL statement first.');
    return;
  }
  rememberQuery(sql);
  queryRunning = true;
  updateActionStates();
  lastResult = false;
  updateActionStates();
  status('queryStatus', 'Running query…');
  $('metrics').replaceChildren();
  $('resultTable').textContent = 'Query running…';
  $('resultPanel').classList.remove('hidden');
  try {
    const r = await governedQuery(sql);
    status('queryStatus', r.message || 'Query completed.', 'good');
    if (r.database !== undefined) $('connectionBadge').textContent =
      'Connected · ' + (r.database || 'no database');
    $('metrics').replaceChildren();
    [['Rows', r.rowCount], ['Time', r.elapsed.toFixed(3) + ' s'], ['Mode', r.hasResult ? 'result set' : 'statement']]
      .forEach(([k, v]) => {
        const span = document.createElement('span');
        const strong = document.createElement('strong');
        strong.textContent = k + ': ';
        span.append(strong, document.createTextNode(String(v)));
        $('metrics').append(span);
      });
    renderTable(r.columns || [], r.preview || []);
    lastResult = !!r.hasResult;
    $('resultPanel').classList.remove('hidden');
    if (r.truncated || r.truncatedColumns) {
      const notes = [];
      if (r.truncated) notes.push('first ' + r.preview.length + ' rows of ' + r.rowCount);
      if (r.truncatedColumns) notes.push('first ' + r.columns.length + ' of ' + r.totalColumns + ' columns');
      status('queryStatus', 'Preview limited to ' + notes.join(' and ') + '. Export contains the complete result.', 'good');
    }
  } catch (e) {
    status('queryStatus', e.message, 'bad');
  } finally {
    queryRunning = false;
    updateActionStates();
  }
};

function renderTable(columns, rows) {
  const wrap = $('resultTable');
  wrap.replaceChildren();
  if (!columns.length) {
    wrap.textContent = 'Statement completed without a result set.';
    return;
  }
  const table = document.createElement('table');
  thead = document.createElement('thead');
  hr = document.createElement('tr');
  columns.forEach(c => {
    const th = document.createElement('th');
    th.scope = 'col';
    th.textContent = c;
    hr.append(th);
  });
  thead.append(hr);
  table.append(thead);

  const body = document.createElement('tbody');
  rows.forEach(row => {
    const tr = document.createElement('tr');
    row.forEach(v => {
      const td = document.createElement('td');
      if (v === null) {
        td.textContent = 'NULL';
        td.className = 'null';
      } else {
        td.textContent = String(v);
      }
      tr.append(td);
    });
    body.append(tr);
  });
  table.append(body);
  wrap.append(table);
  if (!rows.length) {
    const p = document.createElement('div');
    p.className = 'muted';
    p.style.padding = '12px';
    p.textContent = 'Empty result set.';
    wrap.append(p);
  }
}

$('exportBtn').onclick = async () => {
  try {
    const response = await fetch('/api/export', {
      headers: { Authorization: 'Bearer ' + sessionToken }
    });
    if (response.status === 401) {
      clearSession();
      throw new Error('Pairing expired. Pair again.');
    }
    if (!response.ok) {
      let message = 'Export unavailable (' + response.status + ')';
      try { const body = await response.json(); message = body.error || message } catch {}
      throw new Error(message);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'mysql_idle_result.csv';
    document.body.append(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) {
    status('queryStatus', e.message, 'bad');
  }
};

async function txn(action) {
  try {
    const r = await api('/api/transaction', { action });
    status('queryStatus', r.message, 'good');
  } catch (e) {
    status('queryStatus', e.message, 'bad');
  }
}

$('commitBtn').onclick = () => txn('commit');
$('rollbackBtn').onclick = () => txn('rollback');

$('disconnectBtn').onclick = async () => {
  try {
    await api('/api/disconnect', {});
    setConnectedState(false);
    status('dbStatus', 'Disconnected');
    $('connectionBadge').textContent = 'Paired · not connected';
    lastResult = false;
    clearQueryHistory();
    $('sql').value = '';
    updateActionStates();
    $('resultPanel').classList.add('hidden');
  } catch (e) {
    status('dbStatus', e.message, 'bad');
  }
};

})();
</script>
</body>
</html>'''