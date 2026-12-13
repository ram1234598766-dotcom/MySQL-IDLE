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

from sql_formatter import format_sql
from database_dashboard import collect_database_dashboard
from query_intelligence import (
    MAX_SCHEMA_TABLES, MAX_SCHEMA_COLUMNS, MAX_SCHEMA_INDEX_ROWS,
    QueryIntelligenceError, build_explain_sql, build_schema_snapshot,
    summarize_explain_json,
)
from feature_governor import FeatureGovernor
from password_auth import is_password_record, verify_password

import pymysql

class RequestBodyTooLarge(ValueError):
    """Raised when an HTTP request declares a body beyond the accepted limit."""


class ResultTooLarge(ValueError):
    """Raised before a streamed CSV can exhaust the user's disk."""


class _LimitedTextWriter:
    """Text sink that rejects an oversized CSV row before it reaches disk."""

    def __init__(self, stream, max_bytes):
        self.stream = stream
        self.max_bytes = max(0, int(max_bytes))
        self.bytes_written = 0

    def write(self, text):
        encoded_size = len(text.encode("utf-8"))
        if self.bytes_written + encoded_size > self.max_bytes:
            raise ResultTooLarge
        written = self.stream.write(text)
        self.bytes_written += encoded_size
        return written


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


MOBILE_HTML = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#101827"><meta name="color-scheme" content="dark">
<title>MySQL IDLE Mobile</title>
<style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#111a2b;--line:#2a3850;--text:#edf3ff;--muted:#9eacc3;--accent:#61a8ff;--good:#66d9a7;--bad:#ff8f98}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1000px 500px at 20% -10%,#1e3556 0%,var(--bg) 60%);color:var(--text);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;min-height:100vh}button,input,textarea{touch-action:manipulation}button{min-height:44px}input,textarea{min-height:44px}button:focus-visible,a:focus-visible,input:focus-visible,textarea:focus-visible{outline:3px solid #8ac4ff;outline-offset:2px}@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;animation:none!important;transition:none!important}}
header{padding:18px 16px 12px;border-bottom:1px solid var(--line);position:sticky;top:0;background:#0b1020ed;backdrop-filter:blur(12px);z-index:3}header .sub{color:var(--muted);font-size:12px}h1{font-size:20px;margin:0;letter-spacing:.2px}.wrap{width:min(1100px,100%);margin:auto;padding:16px;display:grid;gap:14px}.panel{background:linear-gradient(180deg,#141f32,#101827);border:1px solid var(--line);border-radius:16px;padding:16px;box-shadow:0 12px 32px #0002}.panel h2{font-size:16px;margin:0 0 12px}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.field{display:flex;flex-direction:column;gap:5px;min-width:0}.field.wide{grid-column:1/-1}label{font-size:12px;color:var(--muted)}input,textarea,select{font:inherit;color:var(--text);background:#09111f;border:1px solid #34445e;border-radius:10px;padding:11px;width:100%;min-width:0;outline:none}input:focus,textarea:focus{border-color:var(--accent);box-shadow:0 0 0 2px #61a8ff22}textarea{font:13px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;min-height:170px;resize:vertical;tab-size:4}.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}button,.button{border:1px solid #3a4d69;border-radius:10px;padding:10px 14px;background:#192841;color:var(--text);font:600 14px system-ui;cursor:pointer;text-decoration:none}button.primary{background:#1d65c1;border-color:#2b81e9}button.danger{color:#ffc2c7;border-color:#78414d}button:disabled{opacity:.5;cursor:wait}.hint,.muted{color:var(--muted);font-size:12px}.status{padding:10px 12px;border-radius:10px;background:#15243a;color:var(--muted);white-space:pre-wrap;overflow-wrap:anywhere}.status.good{color:var(--good)}.status.bad{color:var(--bad)}.hidden{display:none!important}.rowhead{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}.table-wrap{overflow:auto;max-height:55vh;border:1px solid var(--line);border-radius:10px;margin-top:12px}table{border-collapse:separate;border-spacing:0;width:max-content;min-width:100%;font:12px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace}th,td{padding:8px 10px;border-bottom:1px solid #27364b;border-right:1px solid #27364b;text-align:left;vertical-align:top;max-width:340px;overflow-wrap:anywhere;white-space:pre-wrap}th{position:sticky;top:0;background:#1b2a40;color:#cfe3ff}td{background:#101a2a}tr:nth-child(even) td{background:#131f31}.null{color:#8190a8;font-style:italic}.metrics{display:flex;gap:12px;flex-wrap:wrap;color:var(--muted);font-size:12px}.metrics strong{color:var(--text)}footer{padding:0 16px 24px;color:var(--muted);font-size:11px;text-align:center}.badge{border:1px solid #36506f;border-radius:20px;padding:3px 8px;font-size:11px;color:#bddaff}.brand{display:flex;align-items:center;gap:10px;min-width:0}.brand-logo{width:42px;height:42px;flex:none}.secret-control{display:flex;align-items:stretch;gap:6px}.secret-control input{flex:1;min-width:0}.secret-control button{flex:none;min-width:66px;padding:8px 12px}
.dashboard{grid-column:1/-1}.dashboard-cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}.dashboard-card{min-width:0;border:1px solid var(--line);border-radius:12px;padding:12px;background:#0c1627}.dashboard-card .value{font-size:19px;font-weight:750;letter-spacing:-.3px;overflow-wrap:anywhere}.dashboard-card .caption{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.5px}.dashboard-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:12px}.dashboard-info{padding:12px;border:1px solid var(--line);border-radius:12px;min-width:0}.dashboard-info h3{font-size:13px;margin:0 0 8px}.dashboard-line{font-size:12px;color:var(--muted);padding:4px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}.dashboard-line:last-child{border-bottom:0}.dashboard-bar-row{display:grid;grid-template-columns:minmax(75px,110px) minmax(0,1fr) auto;align-items:center;gap:8px;margin:8px 0;font-size:11px}.dashboard-bar{height:8px;border-radius:20px;background:#1d65c1;min-width:2px}.dashboard-bar-track{height:8px;background:#24334b;border-radius:20px;overflow:hidden}.dashboard-table{width:100%;min-width:640px}.dashboard-table td,.dashboard-table th{white-space:nowrap}
@media(min-width:850px){.wrap{grid-template-columns:340px minmax(0,1fr);align-items:start}.editor{grid-column:2;grid-row:1/3}.connection{grid-column:1;grid-row:1}.result{grid-column:1/-1}.dashboard{grid-column:1/-1}.grid{grid-template-columns:1fr 1fr}.field.wide{grid-column:1/-1}}
@media(max-width:420px){.wrap{padding:10px}.panel{padding:12px}.grid{grid-template-columns:1fr 1fr}.field.wide{grid-column:1/-1}header{padding:14px 12px 10px}}
</style><style>
/* Mobile workspace refinements: clearer hierarchy, touch-friendly controls and theme choice. */
header{padding:16px max(16px,env(safe-area-inset-left)) 12px}
.wrap{gap:16px;padding-bottom:max(18px,env(safe-area-inset-bottom))}
.panel{border-radius:18px;padding:18px;box-shadow:0 16px 38px #0003}
.panel h2{font-size:17px;letter-spacing:.1px}
.actions button,.actions select{min-height:46px}
button,.button{transition:background-color .16s ease,border-color .16s ease,transform .16s ease}
button:active{transform:translateY(1px)}
textarea{min-height:220px;line-height:1.65}
.field input,.field select{min-height:48px}
.header-actions{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap}
#themeToggle{min-height:36px;padding:7px 10px;font-size:12px}
.result-tools{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;margin-top:12px}
.result-tools input{min-height:42px}
.copy-cell{cursor:pointer}
.copy-cell:active{background:#28476b!important}
#editorMeta,#resultFilterCount{font-size:11px;color:var(--muted)}
.editor-toolbar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-top:7px}
@media(min-width:850px){.panel{padding:20px}.editor textarea{min-height:360px}.result{grid-column:1/-1}}
@media(max-width:520px){.header-actions{width:100%;justify-content:space-between}.result-tools{grid-template-columns:1fr}.result-tools button{width:100%}.panel{padding:14px}.actions button{flex:1 1 auto}}
:root[data-theme="light"]{color-scheme:light;--bg:#eef3f9;--panel:#ffffff;--line:#d5deea;--text:#17243a;--muted:#52647e;--accent:#2563eb;--good:#087a50;--bad:#b42318}
:root[data-theme="light"] body{background:linear-gradient(180deg,#e7effa,#f7f9fc 280px);color:var(--text)}
:root[data-theme="light"] header{background:#f7f9fceb}
:root[data-theme="light"] .panel{background:#fff;border-color:#d9e2ef;box-shadow:0 12px 28px #19365a12}
:root[data-theme="light"] input,:root[data-theme="light"] textarea,:root[data-theme="light"] select{background:#f8fafc;color:#17243a;border-color:#cbd6e4}
:root[data-theme="light"] button,:root[data-theme="light"] .button{background:#edf3fb;color:#1d3658;border-color:#c9d7e8}
:root[data-theme="light"] button.primary{background:#2563eb;color:#fff;border-color:#2563eb}
:root[data-theme="light"] button.danger{color:#b42318;border-color:#efb8be}
:root[data-theme="light"] .status{background:#edf3fb;color:#435873}
:root[data-theme="light"] .status.good{color:#087a50}
:root[data-theme="light"] .status.bad{color:#b42318}
:root[data-theme="light"] th{background:#e7eef8;color:#203a5d}
:root[data-theme="light"] td{background:#fff;border-color:#e3eaf3}
:root[data-theme="light"] tr:nth-child(even) td{background:#f7f9fc}
:root[data-theme="light"] .table-wrap{border-color:#d7e1ed}
:root[data-theme="light"] .badge{color:#28507f;border-color:#bdd0e6}
:root[data-theme="light"] .copy-cell:active{background:#e2edfc!important}
:root[data-theme="light"] .dashboard-card,:root[data-theme="light"] .dashboard-info{background:#fff;border-color:#d9e2ef}
:root[data-theme="light"] .dashboard-bar-track{background:#e5edf8}
</style></head><body>
<header><div class="rowhead"><div class="brand"><svg class="brand-logo" viewBox="0 0 48 48" role="img" aria-label="MySQL IDLE logo"><rect x="1" y="1" width="46" height="46" rx="11" fill="#0f172a"/><path d="M12 15 21 24 12 33 16.5 37.5 30 24 16.5 10.5Z" fill="#22d3ee"/><rect x="27" y="30" width="10" height="4" rx="1.5" fill="#2563eb"/></svg><div><h1>MySQL IDLE <span class="badge">Android companion</span></h1><div class="sub">Responsive SQL workspace · session-only credentials</div></div></div><div class="header-actions"><button id="themeToggle" type="button" aria-label="Switch to light theme">Light theme</button><div id="connectionBadge" class="badge">Not connected</div></div></div></header>
<main class="wrap">
<section id="pairPanel" class="panel"><h2>Unlock and pair with desktop</h2><p class="muted">Enter the same MySQL IDLE master password you set on Windows and the temporary code shown in Tools → Android / Mobile Companion. The Windows desktop rejects a wrong password. Compare the SHA-256 certificate fingerprint before connecting and keep both devices on the same trusted private network.</p><div class="field"><label for="masterPassword">MySQL IDLE master password</label><div class="secret-control"><input id="masterPassword" type="password" autocomplete="current-password" aria-describedby="masterPasswordHint"><button id="masterPasswordToggle" type="button" aria-label="Show master password" aria-pressed="false">Show</button></div><span id="masterPasswordHint" class="hint">This must match the password configured on the Windows desktop. It is checked over HTTPS and is not saved on Android.</span></div><div class="field" style="margin-top:12px"><label for="pairCode">Temporary pairing code</label><input id="pairCode" inputmode="numeric" pattern="[0-9]{10}" maxlength="10" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="10-digit code from desktop"></div><div class="actions"><button class="primary" id="pairBtn">Unlock and pair</button></div><div id="pairStatus" class="status" style="margin-top:12px">Both the master password and pairing code are required.</div></section>
<section id="connectionPanel" class="panel connection hidden"><div class="rowhead"><h2>MySQL connection</h2><button id="disconnectBtn" class="danger">Disconnect</button></div><div class="grid"><div class="field"><label for="host">Host (as seen by desktop)</label><input id="host" value="localhost" autocomplete="off"></div><div class="field"><label for="port">Port</label><input id="port" value="3306" inputmode="numeric"></div><div class="field"><label for="user">Username</label><input id="user" autocomplete="username"></div><div class="field"><label for="password">Password (not saved)</label><div class="secret-control"><input id="password" type="password" autocomplete="current-password" aria-describedby="passwordHint"><button id="passwordToggle" type="button" aria-label="Show password" aria-pressed="false">Show</button></div><span id="passwordHint" class="hint">Hidden by default and cleared after a successful connection.</span></div><div class="field wide"><label><input id="tlsVerify" type="checkbox" checked style="width:auto;margin-right:8px"> Require verified TLS to MySQL (recommended)</label><span class="hint">The MySQL server must present a certificate trusted by the desktop system or the CA file below.</span></div><div class="field wide"><label for="tlsCa">MySQL CA certificate path on desktop (optional)</label><input id="tlsCa" autocomplete="off" spellcheck="false" placeholder="C:\\certs\\mysql-ca.pem"><span class="hint">This path is read on the desktop computer, not on the phone.</span></div><div class="field wide"><label for="database">Database (optional)</label><input id="database" autocomplete="off"></div><div class="field wide"><label><input id="autocommit" type="checkbox" checked style="width:auto;margin-right:8px"> Auto-commit each statement</label></div></div><div class="actions"><button class="primary" id="connectBtn">Connect to MySQL</button></div><div class="hint">The desktop computer connects to MySQL. For a local database on that computer, use localhost.</div><div id="dbStatus" class="status" style="margin-top:10px">Not connected</div></section>
<section id="dashboardPanel" class="panel dashboard hidden"><div class="rowhead"><h2>Database Dashboard</h2><div class="actions" style="margin-top:0"><button id="dashboardExportBtn" type="button" disabled>Export Top 10 CSV</button><button id="dashboardRefreshBtn" type="button" disabled>Refresh</button></div></div><div id="dashboardStatus" class="status" style="margin-top:8px">Refresh to load live database metadata.</div><div id="dashboardCards" class="dashboard-cards"></div><div class="dashboard-grid"><div class="dashboard-info"><h3>Server health</h3><div id="dashboardServer" class="muted">No dashboard snapshot loaded.</div></div><div class="dashboard-info"><h3>Storage engines</h3><div id="dashboardEngines" class="muted">No engine details loaded.</div></div></div><div class="dashboard-info" style="margin-top:12px"><h3>Largest tables by storage</h3><div id="dashboardBars"></div></div><div id="dashboardTables" class="table-wrap"><div class="muted" style="padding:12px">No table metadata loaded.</div></div><p class="hint" style="margin:8px 0 0">Row counts and table storage values are estimates from information_schema. Server counters are cumulative since startup. This dashboard issues read-only metadata queries.</p></section>
<section id="editorPanel" class="panel editor hidden"><div class="rowhead"><h2>SQL editor</h2><span class="hint">Ctrl/⌘ + Enter to run</span></div><textarea id="sql" autocapitalize="off" autocomplete="off" spellcheck="false" aria-label="SQL editor" placeholder="SELECT VERSION();"></textarea><div class="editor-toolbar"><span id="editorMeta">0 lines · 0 characters</span><div class="actions" style="margin-top:0"><button id="openSqlFileBtn" type="button">Open SQL file</button><button id="copySqlBtn" type="button" disabled>Copy SQL</button></div></div><input id="sqlFileInput" type="file" accept=".sql,.txt,text/plain" hidden aria-label="Choose SQL script file"><div class="actions"><button id="runBtn" class="primary" disabled>Run SQL</button><button id="formatBtn" disabled>Format SQL</button><button id="explainBtn" disabled>Explain plan</button><button id="dashboardBtn" disabled>Dashboard</button><button id="schemaBtn" disabled>Schema Explorer</button><button id="clearBtn">Clear</button><button id="historyBackBtn" disabled>Previous</button><button id="historyForwardBtn" disabled>Next</button><span id="historyCount" class="hint">0/50 queries in memory</span><button id="commitBtn" disabled>Commit</button><button id="rollbackBtn" disabled>Rollback</button></div><div class="actions"><select id="templateSelect" aria-label="SQL template"><option value="">Quick SQL template…</option><option value="SELECT VERSION();">Server version</option><option value="SELECT DATABASE();">Current database</option><option value="SHOW DATABASES;">List databases</option><option value="SHOW TABLES;">List tables</option><option value="SELECT NOW();">Current server time</option><option value="SELECT * FROM your_table LIMIT 100;">Preview 100 rows</option><option value="SELECT COUNT(*) AS total_rows FROM your_table;">Count rows</option><option value="SELECT * FROM your_table WHERE id = 1;">Filter by ID</option><option value="SELECT a.*, b.* FROM table_a a LEFT JOIN table_b b ON b.id = a.id LIMIT 100;">LEFT JOIN</option><option value="CREATE TABLE example (id BIGINT PRIMARY KEY AUTO_INCREMENT, name VARCHAR(120) NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);">Create table</option><option value="INSERT INTO your_table (column_name) VALUES ('value');">Insert row</option></select><button id="insertTemplateBtn">Insert template</button></div>
<div class="snippet-panel" style="margin-top:12px;padding:12px;border:1px solid var(--line);border-radius:12px">
  <div class="rowhead"><h3 style="font-size:14px;margin:0">Saved SQL snippets</h3><span class="hint">Up to 25</span></div>
  <div class="field" style="margin-top:9px"><label for="snippetName">Snippet name</label><input id="snippetName" maxlength="48" autocomplete="off" placeholder="e.g. Daily sales summary"></div>
  <div class="field" style="margin-top:8px"><label for="savedSnippetSelect">Saved on this device</label><select id="savedSnippetSelect" aria-label="Saved SQL snippets"></select></div>
  <div class="actions"><button id="saveSnippetBtn" type="button">Save snippet</button><button id="loadSnippetBtn" type="button" disabled>Load into editor</button><button id="deleteSnippetBtn" type="button" disabled>Delete</button></div>
  <div id="snippetStatus" class="hint" role="status" aria-live="polite" style="margin-top:6px">Saved locally only. Snippets are plain text; do not include passwords, tokens or secrets.</div>
</div>
<div id="queryStatus" class="status" style="margin-top:12px">Ready.</div></section>
<section id="schemaPanel" class="panel hidden"><div class="rowhead"><h2>Schema Explorer</h2><button id="schemaRefreshBtn">Refresh</button></div><div id="schemaStatus" class="status" style="margin-top:8px">Choose a table to inspect its columns and indexes.</div><div class="field" style="margin-top:10px"><label for="schemaTableSelect">Tables in current database</label><select id="schemaTableSelect"></select></div><div id="schemaColumns" class="table-wrap"><div class="muted" style="padding:12px">No table selected.</div></div><h3 style="font-size:14px;margin:12px 0 6px">Indexes</h3><div id="schemaIndexes" class="table-wrap"><div class="muted" style="padding:12px">No indexes loaded.</div></div></section>
<section id="resultPanel" class="panel result hidden"><div class="rowhead"><h2>Query results</h2><div class="actions" style="margin-top:0"><button id="copyResultsBtn" disabled>Copy preview</button><button id="exportBtn" disabled>Export full CSV</button></div></div><div id="metrics" class="metrics"></div><div class="result-tools"><input id="resultFilter" type="search" placeholder="Filter visible result rows…" aria-label="Filter query result preview" disabled><span id="resultFilterCount" class="hint">Preview only</span></div><div id="resultTable" class="table-wrap" role="region" aria-label="Query results" tabindex="0"><div class="muted" style="padding:12px">Run a query to see results. Tap any preview cell to copy its value.</div></div></section>
</main><footer>HTTPS is certificate-pinned between the app and desktop. Use a trusted private network; never expose this service to the public internet.</footer>
<script>
(()=>{'use strict';
const $=id=>document.getElementById(id);let sessionToken='';sessionStorage.removeItem('mysqlIdleMobileSession');let lastResult=false;let connected=false;let queryRunning=false;const queryHistory=[];let historyIndex=0;let historyDraft='';let schemaCache=null;let resultColumns=[];let resultRows=[];let dashboardSnapshot=null;
function status(id,msg,kind=''){const el=$(id);el.textContent=msg;el.className='status'+(kind?' '+kind:'');}
const MAX_SAVED_SQL_SNIPPETS=25,MAX_SQL_SNIPPET_CHARS=50000,MAX_SQL_SNIPPET_NAME=48;
function readSavedSqlSnippets(){
 try{
  const raw=localStorage.getItem('mysqlIdleSavedSqlSnippets');
  if(!raw)return [];
  const parsed=JSON.parse(raw);
  if(!Array.isArray(parsed))return [];
  const clean=[],seen=new Set();
  for(const item of parsed){
   if(!item||typeof item.name!=='string'||typeof item.sql!=='string')continue;
   const name=item.name.trim(),key=name.toLocaleLowerCase();
   if(!name||name.length>MAX_SQL_SNIPPET_NAME||!item.sql.trim()||item.sql.length>MAX_SQL_SNIPPET_CHARS||seen.has(key))continue;
   seen.add(key);clean.push({name,sql:item.sql});
   if(clean.length>=MAX_SAVED_SQL_SNIPPETS)break;
  }
  return clean;
 }catch{return []}
}
let savedSqlSnippets=readSavedSqlSnippets();
function snippetStatus(message,error=false){
 const el=$('snippetStatus');el.textContent=message;el.style.color=error?'var(--bad)':'var(--muted)';
}
function updateSnippetActions(){
 const selected=$('savedSnippetSelect').value;
 const exists=savedSqlSnippets.some(item=>item.name===selected);
 $('loadSnippetBtn').disabled=!exists||queryRunning;
 $('deleteSnippetBtn').disabled=!exists||queryRunning;
 $('saveSnippetBtn').disabled=queryRunning;
}
function renderSavedSqlSnippets(selectedName=''){
 const select=$('savedSnippetSelect');select.replaceChildren();
 const placeholder=document.createElement('option');placeholder.value='';
 placeholder.textContent=savedSqlSnippets.length?'Choose a saved snippet…':'No saved snippets yet';
 select.append(placeholder);
 savedSqlSnippets.forEach(item=>{
  const option=document.createElement('option');option.value=item.name;option.textContent=item.name;select.append(option);
 });
 if(selectedName&&savedSqlSnippets.some(item=>item.name===selectedName))select.value=selectedName;
 updateSnippetActions();
}
function persistSavedSqlSnippets(next){
 try{localStorage.setItem('mysqlIdleSavedSqlSnippets',JSON.stringify(next));savedSqlSnippets=next;return true}
 catch{snippetStatus('Could not save snippets to this device. Check available app storage.',true);return false}
}
function saveCurrentSnippet(){
 const name=$('snippetName').value.trim(),sql=$('sql').value;
 if(!name){snippetStatus('Enter a name for this snippet.',true);$('snippetName').focus();return}
 if(name.length>MAX_SQL_SNIPPET_NAME){snippetStatus('Snippet names are limited to 48 characters.',true);return}
 if(!sql.trim()){snippetStatus('Enter SQL before saving a snippet.',true);$('sql').focus();return}
 if(sql.length>MAX_SQL_SNIPPET_CHARS){snippetStatus('Snippets are limited to 50,000 characters.',true);return}
 const index=savedSqlSnippets.findIndex(item=>item.name.toLocaleLowerCase()===name.toLocaleLowerCase());
 if(index>=0&&!confirm('A snippet with this name already exists. Replace it?'))return;
 if(index<0&&savedSqlSnippets.length>=MAX_SAVED_SQL_SNIPPETS){snippetStatus('The 25-snippet limit is reached. Delete one before saving another.',true);return}
 const next=savedSqlSnippets.slice(),saved={name,sql};
 if(index>=0)next[index]=saved;else next.push(saved);
 if(!persistSavedSqlSnippets(next))return;
 renderSavedSqlSnippets(name);snippetStatus('Snippet saved locally. It has not been sent to the desktop or executed.');
}
function loadSelectedSnippet(){
 const item=savedSqlSnippets.find(entry=>entry.name===$('savedSnippetSelect').value);
 if(!item){snippetStatus('Choose a saved snippet first.',true);return}
 if($('sql').value.trim()&&$('sql').value!==item.sql&&!confirm('Replace the current SQL editor contents with this snippet?'))return;
 $('sql').value=item.sql;$('snippetName').value=item.name;updateEditorMeta();$('sql').focus();
 snippetStatus('Snippet loaded into the editor. Review it before running; it was not executed.');
}
function deleteSelectedSnippet(){
 const name=$('savedSnippetSelect').value;
 if(!savedSqlSnippets.some(item=>item.name===name)){snippetStatus('Choose a saved snippet first.',true);return}
 if(!confirm('Delete the saved snippet "'+name+'"?'))return;
 const next=savedSqlSnippets.filter(item=>item.name!==name);
 if(!persistSavedSqlSnippets(next))return;
 $('snippetName').value='';renderSavedSqlSnippets();snippetStatus('Saved snippet deleted from this device.');
}
function applyTheme(theme){const value=theme==='light'?'light':'dark';document.documentElement.dataset.theme=value;$('themeToggle').textContent=value==='dark'?'Light theme':'Dark theme';$('themeToggle').setAttribute('aria-label',value==='dark'?'Switch to light theme':'Switch to dark theme');document.querySelector('meta[name="theme-color"]')?.setAttribute('content',value==='dark'?'#101827':'#eef3f9');}
function copyText(value,successMessage){const text=String(value??'');const fallback=()=>{const helper=document.createElement('textarea');helper.value=text;helper.setAttribute('readonly','');helper.style.position='fixed';helper.style.opacity='0';document.body.append(helper);helper.select();const copied=document.execCommand('copy');helper.remove();if(!copied)throw new Error('Clipboard access is unavailable on this device.');};return (async()=>{try{if(navigator.clipboard?.writeText)await navigator.clipboard.writeText(text);else fallback();status('queryStatus',successMessage||'Copied to clipboard.','good');}catch(e){try{fallback();status('queryStatus',successMessage||'Copied to clipboard.','good');}catch{status('queryStatus',e.message||'Could not copy to clipboard.','bad');}}})();}
function updateEditorMeta(){const value=$('sql').value;const lines=value.length?value.split(/\r\n|\r|\n/).length:0;$('editorMeta').textContent=lines+' line'+(lines===1?'':'s')+' · '+value.length+' characters';$('copySqlBtn').disabled=!sessionToken||!value.trim()||queryRunning;}
function updateActionStates(){$('runBtn').disabled=!connected||queryRunning;$('formatBtn').disabled=!sessionToken||queryRunning;$('explainBtn').disabled=!connected||queryRunning;$('dashboardBtn').disabled=!connected||queryRunning;$('dashboardRefreshBtn').disabled=!connected||queryRunning;$('dashboardExportBtn').disabled=!connected||queryRunning||!dashboardSnapshot;$('schemaBtn').disabled=!connected||queryRunning;$('schemaRefreshBtn').disabled=!connected||queryRunning;$('commitBtn').disabled=!connected||queryRunning;$('rollbackBtn').disabled=!connected||queryRunning;$('connectBtn').disabled=queryRunning;$('exportBtn').disabled=!lastResult||queryRunning;$('copyResultsBtn').disabled=!lastResult||queryRunning||!resultRows.length;$('resultFilter').disabled=!lastResult||queryRunning;updateEditorMeta();}
$('themeToggle').onclick=()=>{const next=document.documentElement.dataset.theme==='dark'?'light':'dark';applyTheme(next);try{localStorage.setItem('mysqlIdleMobileTheme',next)}catch{}};
try{applyTheme(localStorage.getItem('mysqlIdleMobileTheme')||'dark')}catch{applyTheme('dark')}
$('saveSnippetBtn').onclick=saveCurrentSnippet;
$('loadSnippetBtn').onclick=loadSelectedSnippet;
$('deleteSnippetBtn').onclick=deleteSelectedSnippet;
$('savedSnippetSelect').addEventListener('change',()=>{
 const name=$('savedSnippetSelect').value;
 if(name)$('snippetName').value=name;
 updateSnippetActions();
});
renderSavedSqlSnippets();
$('sql').addEventListener('input',updateEditorMeta);
$('copySqlBtn').onclick=()=>copyText($('sql').value,'SQL copied to clipboard.');
$('openSqlFileBtn').onclick=()=>$('sqlFileInput').click();
$('sqlFileInput').addEventListener('change',event=>{const file=event.target.files&&event.target.files[0];event.target.value='';if(!file)return;if(!/\.(sql|txt)$/i.test(file.name)){status('queryStatus','Choose a .sql or .txt script file.','bad');return}if(file.size>2*1024*1024){status('queryStatus','Script file exceeds the 2 MiB import limit.','bad');return}const reader=new FileReader();reader.onload=()=>{if(typeof reader.result!=='string'){status('queryStatus','Could not read this text file.','bad');return}$('sql').value=reader.result;updateEditorMeta();status('queryStatus','Loaded '+file.name+' into the editor. Review the SQL before running it.','good')};reader.onerror=()=>status('queryStatus','Could not read the selected script file.','bad');reader.readAsText(file,'UTF-8')});
$('resultFilter').addEventListener('input',filterResultPreview);
$('copyResultsBtn').onclick=()=>{const clean=value=>String(value??'NULL').replace(/[\t\r\n]+/g,' ');const query=$('resultFilter').value.trim().toLocaleLowerCase();const rows=resultRows.filter(row=>!query||row.some(value=>String(value??'NULL').toLocaleLowerCase().includes(query)));const text=[resultColumns.map(clean).join('\t'),...rows.map(row=>row.map(clean).join('\t'))].join('\n');copyText(text,'Visible preview copied as tab-separated text.')};
function setConnectedState(value){connected=!!value;updateActionStates();}
function clearSession(){sessionToken='';sessionStorage.removeItem('mysqlIdleMobileSession');setConnectedState(false);lastResult=false;schemaCache=null;dashboardSnapshot=null;clearQueryHistory();$('sql').value='';updateActionStates();showApp(false);}
function showApp(show){$('pairPanel').classList.toggle('hidden',show);$('connectionPanel').classList.toggle('hidden',!show);$('editorPanel').classList.toggle('hidden',!show);$('resultPanel').classList.toggle('hidden',!show);if(!show){$('schemaPanel').classList.add('hidden');$('dashboardPanel').classList.add('hidden')}}
function updateHistoryControls(){const total=queryHistory.length;$('historyBackBtn').disabled=!total||historyIndex<=0;$('historyForwardBtn').disabled=!total||historyIndex>=total;$('historyCount').textContent=total+'/50 queries in memory';}
function rememberQuery(sql){if(queryHistory[queryHistory.length-1]!==sql){queryHistory.push(sql);if(queryHistory.length>50)queryHistory.shift();}historyIndex=queryHistory.length;historyDraft='';updateHistoryControls();}
function moveHistory(direction){if(!queryHistory.length)return;const input=$('sql');if(historyIndex===queryHistory.length)historyDraft=input.value;const next=Math.max(0,Math.min(queryHistory.length,historyIndex+direction));if(next===historyIndex)return;historyIndex=next;input.value=historyIndex===queryHistory.length?historyDraft:queryHistory[historyIndex];input.focus();input.setSelectionRange(input.value.length,input.value.length);updateHistoryControls();updateEditorMeta();}
function clearQueryHistory(){queryHistory.length=0;historyIndex=0;historyDraft='';updateHistoryControls();}
async function api(path,data,method='POST'){const headers={};if(method!=='GET')headers['Content-Type']='application/json';if(sessionToken)headers.Authorization='Bearer '+sessionToken;const response=await fetch(path,{method,headers,body:method==='GET'?undefined:JSON.stringify(data||{})});let json={};try{json=await response.json()}catch{}if(response.status===401){const message=json.error||'Pairing expired. Pair again.';clearSession();throw Object.assign(new Error(message),{httpStatus:401,endpoint:path})}if(!response.ok||json.ok===false)throw Object.assign(new Error(json.error||('Request failed ('+response.status+')')),json,{httpStatus:response.status,endpoint:path});return json;}
async function readSessionState(){try{return await api('/api/state',{},'GET')}catch(e){if(e.httpStatus===404||e.httpStatus===405){try{return await api('/api/status',{},'GET')}catch(f){if(f.httpStatus===404||f.httpStatus===405)throw new Error('The desktop companion does not expose its session-state API. Update MySQL IDLE on Windows, restart the desktop app, then start the mobile companion again.');throw f}}throw e}}
$('passwordToggle').onclick=()=>{const reveal=$('password').type==='password';$('password').type=reveal?'text':'password';$('passwordToggle').textContent=reveal?'Hide':'Show';$('passwordToggle').setAttribute('aria-pressed',String(reveal));$('passwordToggle').setAttribute('aria-label',reveal?'Hide password':'Show password');};
$('masterPasswordToggle').onclick=()=>{const reveal=$('masterPassword').type==='password';$('masterPassword').type=reveal?'text':'password';$('masterPasswordToggle').textContent=reveal?'Hide':'Show';$('masterPasswordToggle').setAttribute('aria-pressed',String(reveal));$('masterPasswordToggle').setAttribute('aria-label',reveal?'Hide master password':'Show master password');};
$('pairBtn').onclick=async()=>{const btn=$('pairBtn');btn.disabled=true;try{const r=await fetch('/api/pair',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:$('pairCode').value.trim(),masterPassword:$('masterPassword').value})});const j=await r.json();if(!r.ok||!j.ok)throw new Error(j.error||'Pairing failed');sessionToken=j.token;const state=await readSessionState();$('masterPassword').value='';$('pairCode').value='';showApp(true);setConnectedState(!!state.connected);status('dbStatus',state.connected?'Connected to '+(state.serverVersion||'MySQL'):'Not connected',state.connected?'good':'');$('connectionBadge').textContent=state.connected?'Connected · '+(state.database||'no database'):'Unlocked · not connected';status('pairStatus','Master password verified. Device paired.','good');updateActionStates();}catch(e){sessionToken='';$('masterPassword').value='';status('pairStatus',e.message,'bad');showApp(false);updateActionStates()}finally{btn.disabled=false}};
$('connectBtn').onclick=async()=>{const b=$('connectBtn');b.disabled=true;status('dbStatus','Connecting…');try{const r=await api('/api/connect',{host:$('host').value.trim(),port:$('port').value.trim(),user:$('user').value,password:$('password').value,database:$('database').value.trim(),autocommit:$('autocommit').checked,tlsVerify:$('tlsVerify').checked,sslCa:$('tlsCa').value.trim()});setConnectedState(true);lastResult=false;$('resultPanel').classList.add('hidden');$('resultTable').textContent='Run a query to see results.';status('dbStatus','Connected to '+r.serverVersion,'good');$('connectionBadge').textContent='Connected · '+(r.database||'no database');$('password').value='';updateActionStates();}catch(e){status('dbStatus',e.message+(connected?' The previous connection is still active.':''),'bad');}finally{b.disabled=false;updateActionStates()}};
async function governedQuery(sql){try{return await api('/api/query',{sql})}catch(e){if(!e.approval_required||!e.approvalToken)throw e;const promptText='Feature Governance flagged '+(e.category||'high-impact')+' SQL ('+(e.risk||'high')+' risk).\n\n'+(e.reason||'This statement may cause significant changes.')+'\n\nApprove this exact statement once?';if(!window.confirm(promptText))throw new Error('Cancelled by Feature Governance.');return api('/api/query',{sql,approvalToken:e.approvalToken})}}
$('explainBtn').onclick=async()=>{const sql=$('sql').value.trim();if(!sql){status('queryStatus','Enter a SELECT statement to explain first.');return}queryRunning=true;lastResult=false;updateActionStates();status('queryStatus','Generating estimated query plan…');try{const r=await api('/api/explain',{sql});const p=r.analysis||{},summary=p.summary||{};const rows=(p.tables||[]).map(t=>[t.table,t.access_type,t.key||'—',(t.rows??'—'),(t.filtered??'—')]);$('resultPanel').classList.remove('hidden');$('metrics').replaceChildren();[['Tables',summary.table_count||0],['Scans',summary.full_scan_count||0],['Est. rows',summary.estimated_rows||0],['Plan time',(r.elapsed||0).toFixed(3)+' s']].forEach(([k,v])=>{const span=document.createElement('span'),strong=document.createElement('strong');strong.textContent=k+': ';span.append(strong,document.createTextNode(String(v)));$('metrics').append(span)});renderTable(['Table','Access','Index','Est. rows','Filtered %'],rows);const warnings=p.warnings||[];status('queryStatus','Estimated plan ready; SELECT was not executed.'+(warnings.length?' '+warnings.join(' '):' No common scan/sort warning detected.'),warnings.length?'bad':'good')}catch(e){status('queryStatus',e.message,'bad')}finally{queryRunning=false;updateActionStates()}};
function formatDashboardBytes(value){let amount=Math.max(0,Number(value)||0);const units=['B','KB','MB','GB','TB'];let index=0;while(amount>=1024&&index<units.length-1){amount/=1024;index++}return (index===0?Math.round(amount):amount.toFixed(1))+' '+units[index]}
function dashboardCard(label,value){const card=document.createElement('div');card.className='dashboard-card';const caption=document.createElement('div');caption.className='caption';caption.textContent=label;const metric=document.createElement('div');metric.className='value';metric.textContent=String(value);card.append(caption,metric);return card}
function renderDashboard(snapshot){dashboardSnapshot=snapshot;const summary=snapshot.summary||{},server=snapshot.server||{},statusData=snapshot.status||{};const cards=$('dashboardCards');cards.replaceChildren();[['Tables',summary.tables||0],['Views',summary.views||0],['Estimated rows',Number(summary.estimated_rows||0).toLocaleString()],['Data size',formatDashboardBytes(summary.data_bytes)],['Index size',formatDashboardBytes(summary.index_bytes)],['Total storage',formatDashboardBytes(summary.total_bytes)]].forEach(([label,value])=>cards.append(dashboardCard(label,value)));const serverBox=$('dashboardServer');serverBox.replaceChildren();const serverLines=[['Version',server.version||'—'],['Endpoint',(server.host||'—')+':'+(server.port||'—')],['Mode',server.read_only?'READ ONLY':'WRITABLE'],['Character set',(server.character_set||'—')+' · '+(server.collation||'—')],['Uptime',Number(statusData.uptime_seconds||0).toLocaleString()+' seconds'],['Connections',(statusData.threads_connected||0)+' / '+(server.max_connections||0)+' ('+Number(statusData.connection_utilization_pct||0).toFixed(1)+'%)'],['Questions since startup',Number(statusData.questions||0).toLocaleString()],['Slow queries',Number(statusData.slow_queries||0).toLocaleString()],['Average questions/sec',Number(statusData.average_questions_per_second||0).toFixed(2)]];serverLines.forEach(([label,value])=>{const line=document.createElement('div');line.className='dashboard-line';line.textContent=label+': '+value;serverBox.append(line)});const engineBox=$('dashboardEngines');engineBox.replaceChildren();(snapshot.engines||[]).forEach(item=>{const line=document.createElement('div');line.className='dashboard-line';line.textContent=(item.engine||'Unknown')+' · '+Number(item.tables||0).toLocaleString()+' table(s) · ~'+Number(item.estimated_rows||0).toLocaleString()+' row(s)';engineBox.append(line)});if(!engineBox.childElementCount)engineBox.textContent='No base-table engines reported.';const bars=$('dashboardBars');bars.replaceChildren();const top=(snapshot.largest_tables||[]).slice(0,8),max=Math.max(1,...top.map(item=>Number(item.total_bytes)||0));top.forEach(item=>{const row=document.createElement('div');row.className='dashboard-bar-row';const name=document.createElement('span');name.textContent=item.name;const track=document.createElement('div');track.className='dashboard-bar-track';const bar=document.createElement('div');bar.className='dashboard-bar';bar.style.width=Math.max(1,(Number(item.total_bytes)||0)/max*100)+'%';track.append(bar);const size=document.createElement('span');size.textContent=formatDashboardBytes(item.total_bytes);row.append(name,track,size);bars.append(row)});if(!top.length)bars.textContent='No table-size metadata available.';const tableWrap=$('dashboardTables');tableWrap.replaceChildren();if(top.length){const table=document.createElement('table');table.className='dashboard-table';const thead=document.createElement('thead'),headRow=document.createElement('tr');['Table','Engine','Estimated rows','Data','Indexes','Total','Action'].forEach(label=>{const th=document.createElement('th');th.scope='col';th.textContent=label;headRow.append(th)});thead.append(headRow);table.append(thead);const body=document.createElement('tbody');top.forEach(item=>{const row=document.createElement('tr');[item.name,item.engine||'—',Number(item.estimated_rows||0).toLocaleString(),formatDashboardBytes(item.data_bytes),formatDashboardBytes(item.index_bytes),formatDashboardBytes(item.total_bytes)].forEach(value=>{const cell=document.createElement('td');cell.textContent=String(value);row.append(cell)});const actionCell=document.createElement('td'),previewButton=document.createElement('button');previewButton.type='button';previewButton.textContent='Preview SQL';previewButton.addEventListener('click',()=>{const tick=String.fromCharCode(96),quoteIdentifier=value=>tick+String(value).split(tick).join(tick+tick)+tick;$('sql').value='SELECT * FROM '+quoteIdentifier(snapshot.database)+'.'+quoteIdentifier(item.name)+' LIMIT 100;';updateEditorMeta();$('editorPanel').classList.remove('hidden');$('sql').focus();status('dashboardStatus','Preview SQL inserted into the editor. Review it before running; it has not been executed.','good')});actionCell.append(previewButton);row.append(actionCell);body.append(row)});table.append(body);tableWrap.append(table)}else{tableWrap.textContent='No base tables were reported.'}status('dashboardStatus','Database '+snapshot.database+' · snapshot '+(snapshot.captured_at||'time unavailable')+' · read-only metadata refresh','good');}
async function loadDashboard(){if(!connected)return;status('dashboardStatus','Refreshing read-only database metadata…');$('dashboardPanel').classList.remove('hidden');updateActionStates();try{const snapshot=await api('/api/dashboard',{},'GET');renderDashboard(snapshot)}catch(e){status('dashboardStatus',e.message,'bad')}finally{updateActionStates()}}
function dashboardCsvCell(value){let text=String(value??'');if(/^\s*[=+\-@]/.test(text))text="'"+text;return '"'+text.replace(/"/g,'""')+'"'}
function exportDashboardCsv(){if(!dashboardSnapshot){status('dashboardStatus','Refresh the dashboard before exporting.');return}const columns=['Database','Table','Engine','Estimated rows (approx.)','Data bytes','Index bytes','Total bytes','Created at','Updated at'];const rows=[columns,...(dashboardSnapshot.largest_tables||[]).slice(0,10).map(item=>[dashboardSnapshot.database,item.name,item.engine,item.estimated_rows,item.data_bytes,item.index_bytes,item.total_bytes,item.created_at,item.updated_at])];const body='\uFEFF'+rows.map(row=>row.map(dashboardCsvCell).join(',')).join('\r\n');const blob=new Blob([body],{type:'text/csv;charset=utf-8'});const url=URL.createObjectURL(blob),anchor=document.createElement('a');const slug=String(dashboardSnapshot.database||'database').replace(/[^a-z0-9_-]+/gi,'_').slice(0,48)||'database';anchor.href=url;anchor.download='mysql-idle-dashboard-'+slug+'-top-tables.csv';document.body.append(anchor);anchor.click();anchor.remove();window.setTimeout(()=>URL.revokeObjectURL(url),1000);status('dashboardStatus','Top-table CSV exported. Spreadsheet formula-like text cells are neutralized.','good')}
$('dashboardExportBtn').onclick=exportDashboardCsv;
$('dashboardBtn').onclick=()=>{const panel=$('dashboardPanel');if(panel.classList.contains('hidden'))loadDashboard();else panel.classList.add('hidden')};$('dashboardRefreshBtn').onclick=loadDashboard;
function renderSchema(snapshot){schemaCache=snapshot;const select=$('schemaTableSelect');select.replaceChildren();(snapshot.tables||[]).forEach(t=>{const option=document.createElement('option');option.value=t.name;option.textContent=t.name;select.append(option)});$('schemaPanel').classList.remove('hidden');status('schemaStatus',snapshot.database+': '+(snapshot.tables||[]).length+' table(s)'+(snapshot.truncated?' · metadata result is capped':''),'good');select.onchange=renderSchemaDetails;if(select.options.length){select.selectedIndex=0;renderSchemaDetails()}else{renderTable(['Column','Type','Nullable','Key','Default','Extra'],[],'schemaColumns');renderTable(['Index','Unique','Columns','Type'],[],'schemaIndexes')}}
function renderSchemaDetails(){if(!schemaCache)return;const name=$('schemaTableSelect').value;const columns=(schemaCache.columns||{})[name]||[];const indexes=(schemaCache.indexes||{})[name]||[];renderTable(['Column','Type','Nullable','Key','Default','Extra'],columns.map(c=>[c.name,c.type,c.nullable,c.key,c.default,c.extra]),'schemaColumns');renderTable(['Index','Unique','Columns','Type'],indexes.map(i=>[i.name,i.unique?'Yes':'No',(i.columns||[]).join(', '),i.type]),'schemaIndexes')}
async function loadSchema(){if(!connected)return;const b=$('schemaBtn');b.disabled=true;status('schemaStatus','Loading tables, columns and indexes…');try{const r=await api('/api/schema',{},'GET');renderSchema(r)}catch(e){status('schemaStatus',e.message,'bad')}finally{updateActionStates()}}
$('schemaBtn').onclick=()=>{if($('schemaPanel').classList.contains('hidden'))loadSchema();else $('schemaPanel').classList.add('hidden')};$('schemaRefreshBtn').onclick=loadSchema;
$('formatBtn').onclick=async()=>{const sql=$('sql').value;if(!sql.trim()){status('queryStatus','Enter SQL to format first.');return}const btn=$('formatBtn');btn.disabled=true;status('queryStatus','Formatting SQL…');try{const r=await api('/api/format',{sql});$('sql').value=r.formatted;updateEditorMeta();$('sql').focus();status('queryStatus','SQL formatted. Review it before running.','good')}catch(e){status('queryStatus',e.message,'bad')}finally{updateActionStates()}};
 $('runBtn').onclick=async()=>{const sql=$('sql').value.trim();if(!sql){status('queryStatus','Enter a SQL statement first.');return}rememberQuery(sql);queryRunning=true;updateActionStates();lastResult=false;updateActionStates();status('queryStatus','Running query…');$('metrics').replaceChildren();$('resultFilter').value='';$('resultFilterCount').textContent='Preview only';resultColumns=[];resultRows=[];$('resultTable').textContent='Query running…';$('resultPanel').classList.remove('hidden');try{const r=await governedQuery(sql);status('queryStatus',r.message||'Query completed.','good');if(r.database!==undefined)$('connectionBadge').textContent='Connected · '+(r.database||'no database');$('metrics').replaceChildren();[['Rows',r.rowCount],['Time',r.elapsed.toFixed(3)+' s'],['Mode',r.hasResult?'result set':'statement']].forEach(([k,v])=>{const span=document.createElement('span');const strong=document.createElement('strong');strong.textContent=k+': ';span.append(strong,document.createTextNode(String(v)));$('metrics').append(span)});renderTable(r.columns||[],r.preview||[]);lastResult=!!r.hasResult;if(lastResult)filterResultPreview();$('resultPanel').classList.remove('hidden');if(r.truncated||r.truncatedColumns){const notes=[];if(r.truncated)notes.push(`first ${r.preview.length} rows of ${r.rowCount}`);if(r.truncatedColumns)notes.push(`first ${r.columns.length} of ${r.totalColumns} columns`);status('queryStatus',`Preview limited to ${notes.join(' and ')}. Export contains the complete result.`,'good');}}catch(e){status('queryStatus',e.message,'bad')}finally{queryRunning=false;updateActionStates()}};
function renderTable(columns,rows,targetId='resultTable',cachePreview=true){const wrap=$(targetId);wrap.replaceChildren();if(targetId==='resultTable'&&cachePreview){resultColumns=columns.slice();resultRows=rows.slice()}if(!columns.length){wrap.textContent='Statement completed without a result set.';return}const table=document.createElement('table'),thead=document.createElement('thead'),hr=document.createElement('tr');columns.forEach(c=>{const th=document.createElement('th');th.scope='col';th.textContent=c;hr.append(th)});thead.append(hr);table.append(thead);const body=document.createElement('tbody');rows.forEach(row=>{const tr=document.createElement('tr');row.forEach(v=>{const td=document.createElement('td');if(v===null){td.textContent='NULL';td.className='null'}else td.textContent=String(v);if(targetId==='resultTable'){td.classList.add('copy-cell');td.title='Tap to copy this cell';td.addEventListener('click',()=>copyText(v===null?'NULL':String(v),'Cell value copied.'))}tr.append(td)});body.append(tr)});table.append(body);wrap.append(table);if(!rows.length){const p=document.createElement('div');p.className='muted';p.style.padding='12px';p.textContent='Empty result set.';wrap.append(p)}}
function filterResultPreview(){const query=$('resultFilter').value.trim().toLocaleLowerCase();const filtered=query?resultRows.filter(row=>row.some(value=>String(value??'NULL').toLocaleLowerCase().includes(query))):resultRows;renderTable(resultColumns,filtered,'resultTable',false);$('resultFilterCount').textContent='Showing '+filtered.length+' of '+resultRows.length+' preview rows';if(query&&!filtered.length)$('resultTable').textContent='No preview rows match this filter.'}
$('exportBtn').onclick=async()=>{try{const response=await fetch('/api/export',{headers:{Authorization:'Bearer '+sessionToken}});if(response.status===401){clearSession();throw new Error('Pairing expired. Pair again.')}if(!response.ok){let message='Export unavailable ('+response.status+').';try{const body=await response.json();message=body.error||message}catch{}throw new Error(message)}const blob=await response.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='mysql_idle_result.csv';document.body.append(a);a.click();a.remove();window.setTimeout(()=>URL.revokeObjectURL(url),1000)}catch(e){status('queryStatus',e.message,'bad')}};
async function txn(action){try{const r=await api('/api/transaction',{action});status('queryStatus',r.message,'good')}catch(e){status('queryStatus',e.message,'bad')}}
$('commitBtn').onclick=()=>txn('commit');$('rollbackBtn').onclick=()=>txn('rollback');
$('disconnectBtn').onclick=async()=>{try{await api('/api/disconnect',{});setConnectedState(false);status('dbStatus','Disconnected');$('connectionBadge').textContent='Paired · not connected';lastResult=false;resultColumns=[];resultRows=[];$('resultFilter').value='';schemaCache=null;dashboardSnapshot=null;$('schemaPanel').classList.add('hidden');$('dashboardPanel').classList.add('hidden');$('dashboardCards').replaceChildren();$('dashboardTables').replaceChildren();$('dashboardBars').replaceChildren();clearQueryHistory();$('sql').value='';updateActionStates();$('resultPanel').classList.add('hidden')}catch(e){status('dbStatus',e.message,'bad')}};
$('clearBtn').onclick=()=>{$('sql').value='';historyIndex=queryHistory.length;historyDraft='';updateHistoryControls();updateEditorMeta();$('sql').focus()};$('historyBackBtn').onclick=()=>moveHistory(-1);$('historyForwardBtn').onclick=()=>moveHistory(1);$('insertTemplateBtn').onclick=()=>{const value=$('templateSelect').value;if(!value){status('queryStatus','Choose a template first.');return}const input=$('sql');input.value=(input.value.trim()?input.value+'\n':'')+value;input.focus();input.setSelectionRange(input.value.length,input.value.length);updateEditorMeta();status('queryStatus','Template inserted. Review it before running.','good')};$('sql').addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();$('runBtn').click()}});
updateHistoryControls();updateEditorMeta();if(sessionToken){readSessionState().then(r=>{showApp(true);setConnectedState(!!r.connected);if(r.connected){$('connectionBadge').textContent='Connected · '+(r.database||'no database');status('dbStatus','Connected to '+(r.serverVersion||'MySQL'),'good')}else{$('connectionBadge').textContent='Paired · not connected'}updateActionStates()}).catch(e=>{clearSession();status('pairStatus',e.message,'bad')})}else{showApp(false);updateActionStates()}
})();</script></body></html>'''


def _json_default(value):
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat(sep=" ") if isinstance(value, _dt.datetime) else value.isoformat()
    return str(value)


def _csv_value(value):
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return _json_default(value)
    return value


def _spreadsheet_safe_csv_value(value):
    """Escape untrusted text that spreadsheet applications may treat as formulas."""
    normalized = _csv_value(value)
    if isinstance(normalized, str) and normalized.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + normalized
    return normalized


def _preview_value(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    text = _json_default(value)
    if len(text) > MAX_PREVIEW_CELL_CHARS:
        return text[:MAX_PREVIEW_CELL_CHARS - 3] + "..."
    return text


def _local_ip():
    """Choose a private LAN IPv4 address; never advertise or bind a public IP."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # UDP connect selects a route; it does not send application data.
        sock.connect(("192.0.2.1", 9))
        candidate = ipaddress.ip_address(sock.getsockname()[0])
        if candidate.version == 4 and candidate.is_private and not candidate.is_loopback and not candidate.is_link_local:
            return str(candidate)
    except (OSError, ValueError):
        pass
    finally:
        sock.close()
    return "127.0.0.1"


def _create_tls_identity(directory, bind_host):
    """Create a short-lived self-signed TLS certificate whose pin is shown to the user."""
    now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "MySQL IDLE Mobile Companion"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "MySQL IDLE"),
    ])
    san_names = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    bind_ip = ipaddress.ip_address(bind_host)
    if bind_ip not in [entry.value for entry in san_names if isinstance(entry, x509.IPAddress)]:
        san_names.append(x509.IPAddress(bind_ip))
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(minutes=5))
        .not_valid_after(now + _dt.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName(san_names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = Path(directory) / "mobile-companion-cert.pem"
    key_path = Path(directory) / "mobile-companion-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    if os.name != "nt":
        os.chmod(cert_path, 0o600)
        os.chmod(key_path, 0o600)
    fingerprint = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
    fingerprint = ":".join(fingerprint[i:i + 2] for i in range(0, len(fingerprint), 2))
    return cert_path, key_path, fingerprint


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Bound worker threads so a burst of clients cannot exhaust desktop resources."""
    daemon_threads = True
    block_on_close = False
    request_queue_size = 16

    def __init__(self, server_address, request_handler):
        self._request_slots = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
        self.tls_context = None
        super().__init__(server_address, request_handler)

    def process_request(self, request, client_address):
        # Acquire capacity before TLS negotiation. Over-capacity clients are
        # closed immediately so handshakes cannot accumulate on the accept loop.
        if not self._request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        secure_request = None
        try:
            if self.tls_context is None:
                raise RuntimeError("TLS context is not configured.")
            secure_request = self.tls_context.wrap_socket(
                request, server_side=True, do_handshake_on_connect=False
            )
            secure_request.settimeout(15)
            super().process_request(secure_request, client_address)
        except Exception:
            try:
                self.shutdown_request(secure_request or request)
            except OSError:
                pass
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            try:
                request.do_handshake()
            except (ssl.SSLError, OSError):
                self.shutdown_request(request)
                return
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


class _MobileSession:
    def __init__(self, client_ip=None):
        self.client_ip = client_ip
        self.created = time.monotonic()
        self.last_active = self.created
        self.lock = threading.RLock()
        self.conn = None
        self.current_db = None
        self.server_version = ""
        self.last_result_path = None
        self.last_result_columns = None
        # Challenges are random, session-bound, single-use, and short-lived.
        self.pending_approvals = {}

    def touch(self):
        self.last_active = time.monotonic()

    def close(self):
        with self.lock:
            if self.conn is not None:
                try:
                    self.conn.close()
                except Exception:
                    pass
            self.conn = None
            self.current_db = None
            result_path, self.last_result_path = self.last_result_path, None
            self.last_result_columns = None
            self.pending_approvals.clear()
            if result_path:
                try:
                    os.unlink(result_path)
                except OSError:
                    pass


class MobileCompanionServer:
    """Start/stop the mobile companion. Public-LAN access is never automatic."""

    def __init__(self, port=8765, bind_host=None, governor=None, password_record=None):
        if not is_password_record(password_record):
            raise ValueError("Set a master password in the Windows MySQL IDLE app before enabling the Android companion.")
        self.password_record = dict(password_record)
        if bind_host is None:
            bind_host = _local_ip()
            if bind_host == "127.0.0.1":
                raise RuntimeError("No private LAN IPv4 address was found. Connect to a trusted private network, then enable the mobile companion.")
        try:
            bind_address = ipaddress.ip_address(str(bind_host))
        except ValueError as exc:
            raise ValueError("The mobile companion must bind to a private numeric IPv4 address.") from exc
        if bind_address.version != 4 or bind_address.is_unspecified or not (bind_address.is_private or bind_address.is_loopback):
            raise ValueError("For safety, the mobile companion will not bind to a wildcard or public IP address.")
        self.pairing_code = f"{secrets.randbelow(10**10):010d}"
        self.sessions = {}
        self.sessions_lock = threading.RLock()
        self.attempts = {}
        self.attempts_lock = threading.Lock()
        self.temp_dir = tempfile.TemporaryDirectory(prefix="mysql_idle_mobile_")
        try:
            (Path(self.temp_dir.name) / ".owner_pid").write_text(str(os.getpid()), encoding="ascii")
        except OSError:
            pass
        self._running = False
        self._serve_thread = None
        self.port_requested = int(port)
        self.bind_host = str(bind_host)
        self.governor = governor or FeatureGovernor()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "MySQLIDLEMobile/1"
            sys_version = ""

            def setup(self):
                super().setup()
                self.connection.settimeout(15)

            def log_message(self, fmt, *args):
                # Never write client IPs, pairing data, SQL, or request metadata to console.
                return

            def _headers(self, content_type="application/json; charset=utf-8", length=None, script_nonce=None):
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("Pragma", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), usb=()")
                script_policy = f"'nonce-{script_nonce}'" if script_nonce else "'none'"
                csp = (
                    "default-src 'self'; "
                    f"script-src {script_policy}; "
                    "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
                    "object-src 'none'; frame-src 'none'; worker-src 'none'; "
                    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
                )
                self.send_header("Content-Security-Policy", csp)
                if length is not None:
                    self.send_header("Content-Length", str(length))

            def _send_bytes(self, status, data, content_type="application/json; charset=utf-8", extra_headers=None, script_nonce=None):
                self.send_response(status)
                self._headers(content_type, len(data), script_nonce=script_nonce)
                for name, value in (extra_headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _json(self, status, obj):
                body = json.dumps(obj, ensure_ascii=False, default=_json_default, separators=(",", ":")).encode("utf-8")
                self._send_bytes(status, body)

            def _host_allowed(self):
                host_header = self.headers.get("Host", "")
                try:
                    parsed = urlparse("//" + host_header)
                    host = (parsed.hostname or "").lower()
                    port = parsed.port
                except ValueError:
                    return False
                if (
                    not host
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.path
                    or parsed.query
                    or parsed.fragment
                ):
                    return False
                return port == owner.httpd.server_address[1] and host in owner.allowed_hosts

            def _origin_allowed(self):
                origin = self.headers.get("Origin")
                if not origin:
                    return True
                try:
                    parsed = urlparse(origin)
                    host = (parsed.hostname or "").lower()
                    port = parsed.port
                except ValueError:
                    return False
                local_port = owner.httpd.server_address[1]
                return (
                    parsed.scheme == "https"
                    and parsed.username is None
                    and parsed.password is None
                    and parsed.path in ("", "/")
                    and not parsed.query
                    and not parsed.fragment
                    and port == local_port
                    and host in owner.allowed_hosts
                )

            def _read_json(self):
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise ValueError("Invalid Content-Length.") from exc
                if length < 0:
                    raise ValueError("Invalid Content-Length.")
                if length > MAX_BODY_BYTES:
                    raise RequestBodyTooLarge(
                        f"Request body exceeds the {MAX_BODY_BYTES // 1024} KiB limit."
                    )
                raw = self.rfile.read(length) if length else b"{}"
                obj = json.loads(raw.decode("utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError("Request must be a JSON object.")
                return obj

            def _session(self, required=True):
                auth = self.headers.get("Authorization", "")
                token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                if not token:
                    if required:
                        raise PermissionError("Pair this device first.")
                    return None
                with owner.sessions_lock:
                    session = owner.sessions.get(token)
                    if session and time.monotonic() - session.last_active > IDLE_TIMEOUT_SECONDS:
                        owner.sessions.pop(token, None)
                        session.close()
                        session = None
                    if session and session.client_ip:
                        # Pairing establishes a short-lived bearer session for one LAN client.
                        # A copied token from another device/IP must not be reusable.
                        request_ip = str(self.client_address[0])
                        if not secrets.compare_digest(str(session.client_ip), request_ip):
                            session = None
                    if session:
                        session.touch()
                    elif required:
                        raise PermissionError("Mobile session expired or belongs to another device. Pair this device again.")
                    return session

            def _state(self, session):
                """Return a stable session-state response for mobile clients."""
                with session.lock:
                    self._json(200, {
                        "ok": True,
                        "apiVersion": 1,
                        "connected": session.conn is not None,
                        "database": session.current_db or "",
                        "serverVersion": session.server_version,
                    })

            def do_GET(self):
                if not self._host_allowed():
                    self._json(403, {"ok": False, "error": "Unrecognized Host header."})
                    return
                path = urlparse(self.path).path
                if path == "/api/health":
                    self._json(200, {
                        "ok": True,
                        "service": "mysql-idle-mobile-companion",
                        "apiVersion": 1,
                    })
                elif path == "/":
                    nonce = secrets.token_urlsafe(18)
                    html = MOBILE_HTML.replace("<script>", f'<script nonce="{nonce}">', 1)
                    body = html.encode("utf-8")
                    self._send_bytes(200, body, "text/html; charset=utf-8", script_nonce=nonce)
                elif path == "/api/dashboard":
                    try:
                        self._dashboard(self._session())
                    except PermissionError as exc:
                        self._json(401, {"ok": False, "error": str(exc)})
                elif path == "/api/schema":
                    try:
                        s = self._session()
                        self._schema(s)
                    except PermissionError as exc:
                        self._json(401, {"ok": False, "error": str(exc)})
                elif path in {"/api/state", "/api/status"}:
                    try:
                        self._state(self._session())
                    except PermissionError as exc:
                        self._json(401, {"ok": False, "error": str(exc)})
                elif path == "/api/export":
                    try:
                        s = self._session()
                        with s.lock:
                            p = s.last_result_path
                            if not p or not os.path.isfile(p):
                                self._json(404, {"ok": False, "error": "No CSV result is available."})
                                return
                            self.send_response(200)
                            self._headers("text/csv; charset=utf-8", os.path.getsize(p))
                            self.send_header("Content-Disposition", 'attachment; filename="mysql_idle_result.csv"')
                            self.end_headers()
                            with open(p, "rb") as fh:
                                while True:
                                    chunk = fh.read(128 * 1024)
                                    if not chunk:
                                        break
                                    self.wfile.write(chunk)
                    except PermissionError as exc:
                        self._json(401, {"ok": False, "error": str(exc)})
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                else:
                    self._json(404, {"ok": False, "error": "Not found."})

            def do_POST(self):
                if not self._host_allowed() or not self._origin_allowed():
                    self._json(403, {"ok": False, "error": "Request origin rejected."})
                    return
                path = urlparse(self.path).path
                content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type != "application/json":
                    self._json(415, {"ok": False, "error": "Content-Type must be application/json."})
                    return
                try:
                    data = self._read_json()
                except RequestBodyTooLarge as exc:
                    self._json(413, {"ok": False, "error": str(exc)})
                    return
                except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    self._json(400, {"ok": False, "error": str(exc) or "Invalid JSON."})
                    return
                if path == "/api/pair":
                    self._pair(data)
                    return
                try:
                    session = self._session()
                except PermissionError as exc:
                    self._json(401, {"ok": False, "error": str(exc)})
                    return
                if path in {"/api/state", "/api/status"}:
                    self._state(session)
                elif path == "/api/connect":
                    self._connect(session, data)
                elif path == "/api/query":
                    self._query(session, data)
                elif path == "/api/format":
                    self._format_sql(session, data)
                elif path == "/api/explain":
                    self._explain(session, data)
                elif path == "/api/transaction":
                    self._transaction(session, data)
                elif path == "/api/disconnect":
                    session.close()
                    self._json(200, {"ok": True, "message": "Disconnected."})
                else:
                    self._json(404, {"ok": False, "error": "Not found."})

            def _pair(self, data):
                if not owner._running:
                    self._json(503, {"ok": False, "error": "Mobile companion is stopped."})
                    return
                ip = self.client_address[0]
                now = time.monotonic()
                with owner.attempts_lock:
                    if ip not in owner.attempts and len(owner.attempts) >= 256:
                        owner.attempts.pop(next(iter(owner.attempts)))
                    failures, blocked_until = owner.attempts.get(ip, (0, 0.0))
                    if now < blocked_until:
                        self._json(429, {"ok": False, "error": "Too many pairing attempts. Try again in one minute."})
                        return
                code = str(data.get("code", ""))
                master_password = data.get("masterPassword", "")
                code_valid = secrets.compare_digest(code, owner.pairing_code)
                password_valid = verify_password(master_password, owner.password_record)
                if not (code_valid and password_valid):
                    with owner.attempts_lock:
                        failures, _ = owner.attempts.get(ip, (0, 0.0))
                        failures += 1
                        owner.attempts[ip] = (failures, now + PAIR_LOCKOUT_SECONDS if failures >= MAX_PAIR_FAILURES else 0.0)
                    self._json(401, {"ok": False, "error": "Invalid master password or pairing code."})
                    return
                with owner.sessions_lock:
                    owner._purge_expired_sessions()
                    # A reload on the same phone must re-authenticate. Retire that
                    # phone's previous in-memory token so repeated logins do not fill
                    # the bounded session table.
                    for old_token, old_session in list(owner.sessions.items()):
                        if old_session.client_ip == ip:
                            owner.sessions.pop(old_token, None)
                            old_session.close()
                    if len(owner.sessions) >= MAX_SESSIONS:
                        self._json(429, {"ok": False, "error": "Maximum paired devices reached. Restart the companion to reset pairing."})
                        return
                    token = secrets.token_urlsafe(32)
                    owner.sessions[token] = _MobileSession(client_ip=ip)
                with owner.attempts_lock:
                    owner.attempts.pop(ip, None)
                self._json(200, {"ok": True, "token": token})

            def _connect(self, session, data):
                host = str(data.get("host", "localhost")).strip()[:255] or "localhost"
                user = str(data.get("user", "")).strip()[:128]
                password = str(data.get("password", ""))
                database = str(data.get("database", "")).strip()[:255] or None
                try:
                    port = int(data.get("port", 3306))
                    if not 1 <= port <= 65535:
                        raise ValueError
                    if not user:
                        raise ValueError("Username is required.")
                except ValueError as exc:
                    self._json(400, {"ok": False, "error": str(exc) if str(exc) else "Port must be 1–65535."})
                    return
                ssl_ca = str(data.get("sslCa", "")).strip()[:1024]
                tls_verify = bool(data.get("tlsVerify", True))
                if ssl_ca and not os.path.isfile(ssl_ca):
                    self._json(400, {"ok": False, "error": "The MySQL CA certificate file was not found on the desktop."})
                    return
                connection_options = {
                    "host": host, "port": port, "user": user, "password": password,
                    "database": database, "charset": "utf8mb4", "autocommit": bool(data.get("autocommit", True)),
                    "connect_timeout": 8, "read_timeout": 90, "write_timeout": 15,
                }
                if tls_verify:
                    connection_options.update(ssl_verify_cert=True, ssl_verify_identity=True)
                if ssl_ca:
                    connection_options["ssl_ca"] = ssl_ca
                try:
                    conn = pymysql.connect(**connection_options)
                    version = str(conn.get_server_info())
                except Exception as exc:
                    self._json(400, {"ok": False, "error": _database_error(exc)})
                    return
                with session.lock:
                    old = session.conn
                    old_result = session.last_result_path
                    session.conn = conn
                    session.current_db = database
                    session.server_version = version
                    session.last_result_path = None
                    session.last_result_columns = None
                    if old_result:
                        try:
                            os.unlink(old_result)
                        except OSError:
                            pass
                    if old is not None:
                        try:
                            old.close()
                        except Exception:
                            pass
                self._json(200, {"ok": True, "serverVersion": version, "database": database or ""})

            def _format_sql(self, session, data):
                """Format paired-device SQL without requiring a live database connection."""
                sql = data.get("sql")
                if not isinstance(sql, str) or not sql.strip():
                    self._json(400, {"ok": False, "error": "Enter SQL to format."})
                    return
                if len(sql.encode("utf-8")) > MAX_SQL_BYTES:
                    self._json(413, {"ok": False, "error": "SQL statement exceeds the 256 KiB limit."})
                    return
                self._json(200, {"ok": True, "formatted": format_sql(sql)})

            def _dashboard(self, session):
                """Return read-only server and active-database metadata for the paired dashboard."""
                with session.lock:
                    if session.conn is None:
                        self._json(400, {"ok": False, "error": "Connect to MySQL first."})
                        return
                    if not session.current_db:
                        self._json(400, {"ok": False, "error": "Select a database first, then refresh the dashboard."})
                        return
                    try:
                        snapshot = collect_database_dashboard(session.conn, session.current_db)
                        self._json(200, {"ok": True, **snapshot})
                    except Exception as exc:
                        self._json(400, {"ok": False, "error": _database_error(exc)})

            def _schema(self, session):
                """Return a bounded schema snapshot for the active database only."""
                with session.lock:
                    if session.conn is None:
                        self._json(400, {"ok": False, "error": "Connect to MySQL first."})
                        return
                    database = session.current_db
                    if not database:
                        self._json(400, {"ok": False, "error": "Select a database first, then refresh the schema."})
                        return
                    try:
                        with session.conn.cursor() as cur:
                            cur.execute(
                                "SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_ROWS "
                                "FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s "
                                "ORDER BY TABLE_NAME LIMIT %s",
                                (database, MAX_SCHEMA_TABLES + 1),
                            )
                            tables = cur.fetchall()
                            cur.execute(
                                "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, "
                                "COLUMN_KEY, COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS "
                                "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME, ORDINAL_POSITION LIMIT %s",
                                (database, MAX_SCHEMA_COLUMNS + 1),
                            )
                            columns = cur.fetchall()
                            cur.execute(
                                "SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, "
                                "COLUMN_NAME, INDEX_TYPE FROM information_schema.STATISTICS "
                                "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX LIMIT %s",
                                (database, MAX_SCHEMA_INDEX_ROWS + 1),
                            )
                            indexes = cur.fetchall()
                        snapshot = build_schema_snapshot(database, tables, columns, indexes)
                        self._json(200, {"ok": True, **snapshot})
                    except Exception as exc:
                        self._json(400, {"ok": False, "error": _database_error(exc)})

            def _explain(self, session, data):
                """Return an estimated plan for a single SELECT; never execute the SELECT."""
                try:
                    explain_sql = build_explain_sql(data.get("sql"))
                except QueryIntelligenceError as exc:
                    self._json(400, {"ok": False, "error": str(exc)})
                    return
                started = time.perf_counter()
                with session.lock:
                    if session.conn is None:
                        self._json(400, {"ok": False, "error": "Connect to MySQL first."})
                        return
                    try:
                        with session.conn.cursor() as cur:
                            cur.execute(explain_sql)
                            row = cur.fetchone()
                        if not row:
                            raise QueryIntelligenceError("The server returned an empty EXPLAIN plan.")
                        analysis = summarize_explain_json(row[0])
                        elapsed = time.perf_counter() - started
                        self._json(200, {
                            "ok": True, "analysis": analysis, "elapsed": elapsed,
                            "message": "Estimated query plan generated; the SELECT was not executed.",
                        })
                    except Exception as exc:
                        self._json(400, {"ok": False, "error": _database_error(exc)})

            def _query(self, session, data):
                sql = data.get("sql")
                if not isinstance(sql, str) or not sql.strip():
                    self._json(400, {"ok": False, "error": "Enter a SQL statement."})
                    return
                if len(sql.encode("utf-8")) > MAX_SQL_BYTES:
                    self._json(413, {"ok": False, "error": "SQL statement exceeds the 256 KiB limit."})
                    return

                # Govern before touching the DB cursor. A challenge is tied to this
                # session and exact SQL digest, expires quickly, and can be used once.
                assessment = owner.governor.inspect_sql(sql)
                if assessment["decision"] == "block":
                    owner.governor.record_decision(sql, "block", str(assessment["reason"]),
                                                   str(assessment["category"]), str(assessment["risk"]))
                    self._json(403, {"ok": False, "error": str(assessment["reason"]),
                                     "governance_blocked": True, "risk": assessment["risk"]})
                    return

                approved = False
                if assessment["decision"] == "confirm":
                    approval_token = str(data.get("approvalToken", "")).strip()[:128]
                    digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
                    now = time.monotonic()
                    challenge_token = None
                    with session.lock:
                        session.pending_approvals = {
                            token: item for token, item in session.pending_approvals.items()
                            if item[1] > now
                        }
                        if not approval_token:
                            # Bound challenge memory even for a noisy paired client.
                            while len(session.pending_approvals) >= 16:
                                session.pending_approvals.pop(next(iter(session.pending_approvals)))
                            challenge_token = secrets.token_urlsafe(32)
                            session.pending_approvals[challenge_token] = (
                                digest, now + 45.0
                            )
                        else:
                            issued = session.pending_approvals.pop(approval_token, None)
                            approved = bool(
                                issued and issued[1] > now and
                                secrets.compare_digest(issued[0], digest)
                            )
                    if challenge_token:
                        reason = str(assessment["reason"])
                        owner.governor.record_decision(
                            sql, "confirmation_required", reason,
                            str(assessment["category"]), str(assessment["risk"]),
                        )
                        self._json(409, {
                            "ok": False,
                            "error": "High-impact SQL requires explicit approval.",
                            "approval_required": True,
                            "approvalToken": challenge_token,
                            "reason": reason,
                            "category": assessment["category"],
                            "risk": assessment["risk"],
                        })
                        return
                    if not approved:
                        owner.governor.record_decision(
                            sql, "approval_rejected", "Invalid, expired, or mismatched one-time approval.",
                            str(assessment["category"]), str(assessment["risk"]),
                        )
                        self._json(403, {
                            "ok": False,
                            "error": "Approval expired or did not match this exact statement. Run it again to request a fresh approval.",
                            "governance_blocked": True,
                        })
                        return

                policy = owner.governor.check_sql(sql, externally_approved=approved)
                if policy["decision"] != "allow":
                    self._json(403, {"ok": False, "error": str(policy["reason"]),
                                     "governance_blocked": True, "risk": policy["risk"]})
                    return

                started = time.perf_counter()
                with session.lock:
                    if session.conn is None:
                        self._json(400, {"ok": False, "error": "Connect to MySQL first."})
                        return
                    previous = session.last_result_path
                    session.last_result_path = None
                    session.last_result_columns = None
                    if previous:
                        try:
                            os.unlink(previous)
                        except OSError:
                            pass
                    try:
                        with session.conn.cursor(pymysql.cursors.SSCursor) as cur:
                            cur.execute(sql)
                            if cur.description:
                                all_columns = [str(item[0]) for item in cur.description]
                                columns = all_columns[:MAX_PREVIEW_COLUMNS]
                                fd, path = tempfile.mkstemp(prefix="mobile_result_", suffix=".csv", dir=owner.temp_dir.name)
                                os.close(fd)
                                count = 0
                                preview = []
                                try:
                                    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                                        # utf-8-sig adds a three-byte BOM; reserve it inside the export cap.
                                        bounded_output = _LimitedTextWriter(fh, MAX_RESULT_BYTES - 3)
                                        writer = csv.writer(bounded_output)
                                        writer.writerow([_spreadsheet_safe_csv_value(value) for value in all_columns])
                                        while True:
                                            batch = cur.fetchmany(FETCH_BATCH_SIZE)
                                            if not batch:
                                                break
                                            for row in batch:
                                                writer.writerow([_spreadsheet_safe_csv_value(v) for v in row])
                                                if count < MAX_PREVIEW_ROWS:
                                                    preview.append([_preview_value(v) for v in row[:MAX_PREVIEW_COLUMNS]])
                                                count += 1
                                except Exception:
                                    try:
                                        os.unlink(path)
                                    except OSError:
                                        pass
                                    raise
                                session.last_result_path = path
                                session.last_result_columns = columns
                                elapsed = time.perf_counter() - started
                                self._json(200, {"ok": True, "hasResult": True, "columns": columns,
                                    "totalColumns": len(all_columns), "truncatedColumns": len(all_columns) > len(columns),
                                    "preview": preview, "rowCount": count, "database": session.current_db or "",
                                    "truncated": count > len(preview),
                                    "elapsed": elapsed, "message": f"{count} row(s) in {elapsed:.3f} sec."})
                            else:
                                affected = cur.rowcount
                                stripped = sql.strip().rstrip(";").strip()
                                if stripped.upper().startswith("USE "):
                                    # Ask the active connection for the actual current database.
                                    with session.conn.cursor() as meta:
                                        meta.execute("SELECT DATABASE()")
                                        value = meta.fetchone()
                                        session.current_db = value[0] if value else None
                                elapsed = time.perf_counter() - started
                                self._json(200, {"ok": True, "hasResult": False, "columns": [], "preview": [],
                                    "rowCount": max(0, affected), "database": session.current_db or "",
                                    "truncated": False, "elapsed": elapsed,
                                    "message": f"Statement completed; {affected} row(s) affected in {elapsed:.3f} sec."})
                    except ResultTooLarge:
                        self._json(413, {
                            "ok": False,
                            "error": f"Result exceeds the {MAX_RESULT_BYTES // (1024 * 1024)} MiB export limit. Add a LIMIT clause or export a smaller result.",
                        })
                    except Exception as exc:
                        self._json(400, {"ok": False, "error": _database_error(exc)})

            def _transaction(self, session, data):
                action = str(data.get("action", "")).lower()
                if action not in {"commit", "rollback"}:
                    self._json(400, {"ok": False, "error": "Action must be commit or rollback."})
                    return
                with session.lock:
                    if session.conn is None:
                        self._json(400, {"ok": False, "error": "Connect to MySQL first."})
                        return
                    if action == "commit" and owner.governor.read_only:
                        message = "Read-only policy blocks COMMIT because it could persist pending changes. Roll back, or disable read-only mode if this commit is intentional."
                        owner.governor.record_decision("COMMIT", "block", message, "transaction", "high")
                        self._json(403, {"ok": False, "error": message, "governance_blocked": True})
                        return
                    try:
                        getattr(session.conn, action)()
                        self._json(200, {"ok": True, "message": action.capitalize() + " completed."})
                    except Exception as exc:
                        self._json(400, {"ok": False, "error": _database_error(exc)})

        try:
            self.httpd = _BoundedThreadingHTTPServer((self.bind_host, self.port_requested), Handler)
        except OSError:
            # Avoid a dead end if another app already uses the default port.
            self.httpd = _BoundedThreadingHTTPServer((self.bind_host, 0), Handler)
        cert_path, key_path, self.certificate_fingerprint = _create_tls_identity(
            self.temp_dir.name, self.bind_host
        )
        tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
        tls_context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        self.httpd.tls_context = tls_context
        self.port = self.httpd.server_address[1]
        self.url = f"https://{self.bind_host}:{self.port}/"
        self.allowed_hosts = {"localhost", "127.0.0.1", self.bind_host.lower()}
        self._running = False
        self._closed = False

    def _purge_expired_sessions(self):
        now = time.monotonic()
        expired = [token for token, s in self.sessions.items() if now - s.last_active > IDLE_TIMEOUT_SECONDS]
        for token in expired:
            session = self.sessions.pop(token, None)
            if session:
                session.close()

    def start(self):
        if not self.governor.feature_enabled("mobile_companion"):
            raise RuntimeError("Feature Governance has disabled the mobile companion.")
        if self._closed:
            raise RuntimeError("This mobile companion has already been stopped.")
        if self._running:
            return
        self._running = True
        self._serve_thread = threading.Thread(target=self.httpd.serve_forever, name="mysql-idle-mobile-http", daemon=True)
        self._serve_thread.start()

    def stop(self):
        if self._closed:
            return
        was_running = self._running
        self._running = False
        try:
            if was_running:
                self.httpd.shutdown()
        finally:
            self.httpd.server_close()
            with self.sessions_lock:
                for session in self.sessions.values():
                    session.close()
                self.sessions.clear()
            self.pairing_code = ""
            with self.attempts_lock:
                self.attempts.clear()
            try:
                self.temp_dir.cleanup()
            except OSError:
                pass
            self._closed = True

    @property
    def running(self):
        return self._running


def _database_error(exc):
    args = getattr(exc, "args", ())
    if len(args) >= 2 and isinstance(args[0], int):
        return f"MySQL error {args[0]}: {args[1]}"
    return str(exc)[:1000] or exc.__class__.__name__
