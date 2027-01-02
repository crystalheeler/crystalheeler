"""The JavaScript of AnyCam's page.

One raw string, so braces, backslashes and quotes are all literal.
camera_discovery.build_html() fills the triple-underscore placeholders with
str.replace(). Moved out of camera_discovery.py in 3.0.0-rc1.0 (build
plan E1, stage 1); the script is unchanged.
"""

PAGE_SCRIPT = r"""
const BASE = '___BASE___';
const PAGE_VERSION = '___VERSION___';   // 5.0.0-rc13: AnyCam's version when this page was loaded
const CFG_UNRESTRICTED_BROWSER = ___UNRESTRICTED___;
const STORAGE_UNRESTRICTED = ___UNRESTRICTED___;
const COG_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
  + ' stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/>'
  + '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33'
  + ' 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06'
  + 'a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09'
  + 'A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68'
  + ' 1.65 1.65 0 0 0 10 3.17V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06'
  + 'a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09'
  + 'a1.65 1.65 0 0 0-1.51 1z"/></svg>';
const INFO_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
  + ' stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9.5"/>'
  + '<line x1="12" y1="11" x2="12" y2="16.5"/><circle cx="12" cy="7.6" r="0.6" fill="currentColor"/></svg>';
const PROTO_ICONS = {RTSP:'📹',ONVIF:'🔭',MJPEG:'🖼️',HLS:'📡',RTMP:'📺',WebRTC:'🔗','WS-RTSP':'🔌',HTTP:'🌐',DVR:'💾'};
const PROTO_CLR   = {
  RTSP:['1e3a5f','79b8ff'],ONVIF:['2d1e4a','c09eff'],MJPEG:['1e3a30','79ffcd'],
  HLS:['3a2e1e','ffb879'],RTMP:['3a1e1e','ff7979'],WebRTC:['1e2d3a','79d4ff'],
  'WS-RTSP':['2d3a1e','b8ff79'],HTTP:['2a2a2a','aaaaaa'],DVR:['3a1e3a','ff79ff']
};
const DPORT = {RTSP:554,ONVIF:80,MJPEG:80,HLS:80,RTMP:1935,WebRTC:443,'WS-RTSP':8554};

let cameras=[], pollT=null, pscanT=null, renameId=null, _paused=false;

// 4.4.0 (D10): ?embed=<camera id> shows that one card alone, for the AnyCam card on a
// Home Assistant dashboard: the login prompt as AnyCam shows it. A login can change
// the camera's id, so the card is also kept by its address and channel.
const EMBED_ID = new URLSearchParams(location.search).get('embed') || '';
let _embedMatch = null;
if (EMBED_ID) document.documentElement.classList.add('embed');

function embedFilter(list) {
  if (!EMBED_ID) return list;
  const hit = list.find(c => c.id === EMBED_ID);
  if (hit) _embedMatch = {ip: hit.ip, channel: String(hit.channel || '')};
  return list.filter(c => c.id === EMBED_ID
    || (_embedMatch && c.ip === _embedMatch.ip && String(c.channel || '') === _embedMatch.channel));
}

/* ── View switching ────────────────────────────────────────────────────────── */
function switchView(v) {
  document.querySelectorAll('.view').forEach(el => el.classList.remove('active'));
  const viewMap = {cameras: 'cameras-view', pscan: 'pscan-view', add: 'add-view', storage: 'storage-view'};
  document.getElementById(viewMap[v] || 'cameras-view').classList.add('active');
  document.getElementById('pscan-btn').classList.toggle('active', v === 'pscan');
  // 4.1.0 (D7): Back to Cameras in the status bar on every menu
  const back = document.getElementById('status-back');
  if (back) back.style.display = (viewMap[v] && v !== 'cameras') ? '' : 'none';
  document.getElementById('add-btn').classList.toggle('active', v === 'add');
  document.getElementById('storage-btn').classList.toggle('active', v === 'storage');
  if (v === 'storage') loadStorage();
  if (v === 'pscan') {
    loadArpHosts();
    fetch(BASE + '/api/pscan/status').then(r => r.json()).then(s => {
      if (s.running) {
        psSetRunning(true);
        document.getElementById('ps-prog-track').style.display = '';
        _paused = s.paused || false;
        document.getElementById('ps-pause').textContent = _paused ? '▶ Resume' : '⏸ Pause';
        pollPscan();
      } else if (s.results && s.results.length) {
        // Restore completed results
        renderPorts(s.results);
        const msgEl = document.getElementById('pscan-msg');
        if (s.message) msgEl.textContent = s.message;
      }
    });
  }
}

/* ── Camera scan ───────────────────────────────────────────────────────────── */
// 4.1.0 (D6): Rescan Entire System, in the Scans menu. The menu stays open
// until the scan finds its first new camera, then shows the cameras.
let _rescanWatch = false;

async function startScan(fromMenu) {
  if (!fromMenu && !document.getElementById('cameras-view').classList.contains('active'))
    switchView('cameras');
  _rescanWatch = !!fromMenu;
  const broad = document.getElementById('broad-sweep').checked;
  const r = await fetch(BASE + '/api/scan', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({broad_sweep: broad})
  });
  if (!r.ok) { const d = await r.json(); alert('Scan error: ' + (d.error || r.status)); return; }
  document.getElementById('scan-btn').disabled = true;
  document.getElementById('progress-track').style.display = '';
  document.getElementById('status-bar').classList.add('scanning');
  pollScan();
}

async function pollScan() {
  clearTimeout(pollT);
  try {
    const s = await (await fetch(BASE + '/api/scan/status')).json();
    document.getElementById('status-msg').textContent = s.message;
    document.getElementById('progress-fill').style.width = s.progress + '%';
    const badge = document.getElementById('stage-badge');
    if (s.stage && s.stage > 0) {
      badge.textContent = s.stage_label || ('Stage ' + s.stage);
      badge.style.display = '';
    } else {
      badge.style.display = 'none';
    }
    // ETA countdown — server provides eta in seconds remaining
    // We adjust client-side for time since last poll to keep it smooth
    const timerEl = document.getElementById('scan-timer');
    if (s.running) {
      const serverEta    = s.eta || 0;
      const serverElap   = s.elapsed || 0;
      const clientElap   = s.started_at ? (Date.now()/1000) - s.started_at : serverElap;
      const secondsGone  = Math.max(0, clientElap - serverElap);
      const etaAdj       = Math.max(0, Math.round(serverEta - secondsGone));
      const etaM = Math.floor(etaAdj / 60), etaSec = etaAdj % 60;
      timerEl.textContent = 'estimated ' + etaM + ':' + String(etaSec).padStart(2, '0') + ' remaining';
      timerEl.style.display = '';
    } else if (s.elapsed) {
      const m = Math.floor(s.elapsed / 60), sec = Math.round(s.elapsed) % 60;
      timerEl.textContent = 'Completed in ' + m + ':' + String(sec).padStart(2, '0');
      timerEl.style.display = '';
    } else {
      timerEl.style.display = 'none';
    }
    _updateCancelBtn(s.running);
    if (_rescanWatch && s.running && (s.new_cameras || 0) > 0) {
      _rescanWatch = false;
      if (document.getElementById('pscan-view').classList.contains('active')) {
        switchView('cameras');
        showToast('New camera found: its card appears when the scan finishes');
      }
    }
    if (s.running) {
      pollT = setTimeout(pollScan, 1500);
    } else {
      _rescanWatch = false;
      document.getElementById('scan-btn').disabled = false;
      document.getElementById('status-bar').classList.remove('scanning');
      document.getElementById('progress-track').style.display = 'none';
      badge.style.display = 'none';
      if (s.progress >= 100) await loadCameras();
    }
  } catch(e) {
    pollT = setTimeout(pollScan, 3000);
  }
}

async function loadCameras() {
  try {
    cameras = embedFilter(await (await fetch(BASE + '/api/cameras')).json());
    await syncMotion(false);   // 2.6.5: cards start with the server's motion state
    renderGrid();
  } catch(e) {
    console.error('loadCameras error:', e);
  }
}

/* ── Snapshot polling ──────────────────────────────────────────────────────── */
/* Instead of one long-lived multipart/x-mixed-replace stream (which HA's
   nginx ingress terminates after a short time), we poll /snapshot/{id}?t=...
   every 125ms.  Each request is a normal fast HTTP round-trip.
   Debug info is logged to the browser console (open DevTools → Console). */
const _snapTimers  = {};   // camId → setTimeout handle
const _snapErrors  = {};   // camId → consecutive error count
const _snapErrSince = {};  // camId → time of the first error in the run
// 2.6.5 (B14): the server answers 503 while a camera's stream is still
// starting, so errors alone do not mean the stream failed. The H.264 camera
// with keyframes far apart took up to 28 s to its first frame (2026-09-29 log),
// and one 30 s read timeout plus a retry takes about 60 s. Say "Stream
// unavailable" only after 90 s of errors.
const SNAP_UNAVAILABLE_MS = 90000;

// 3.7.3 (B42): the add-on holds a request that names the picture the card
// shows (?after=N, its X-Frame-Count) until it has a newer one, up to 2 s.
// So a card asks once per new picture: about once a second for an
// HTTP-polled DVR channel, not 8 times. Pictures arrive with fetch, as
// blobs; a stopped run (stopSnap, a newer startSnap) drops its answer.
const _snapGen   = {};   // camId → run number
const _snapShown = {};   // camId → {n, url}: the picture on the card
const SNAP_NEXT_MS = 50;       // after a picture; the add-on does the waiting
const SNAP_NEXT_NO_COUNT_MS = 125;   // an answer without X-Frame-Count

function startSnap(camId) {
  stopSnap(camId);
  _snapErrors[camId] = 0;
  const gen = _snapGen[camId];
  const next = ms => { if (_snapGen[camId] === gen) _snapTimers[camId] = setTimeout(poll, ms); };
  const failed = display => {
    _snapErrors[camId] = (_snapErrors[camId] || 0) + 1;
    const errs = _snapErrors[camId];
    console.warn('[AnyCam] snapshot error #' + errs + ' for ' + camId);
    if (!_snapErrSince[camId]) _snapErrSince[camId] = Date.now();
    const unavailable = Date.now() - _snapErrSince[camId] >= SNAP_UNAVAILABLE_MS;
    if (errs >= 3) {
      // After 3 consecutive errors, show the placeholder
      display.style.display = 'none';
      const ph = document.getElementById('ph-' + camId);
      if (ph) {
        ph.querySelector('span').textContent =
          unavailable ? 'Stream unavailable' : 'Loading feed, please wait…';
        ph.style.display = 'flex';
      }
    }
    // Back off: 500ms for first few errors, 2s after 5 errors
    next(errs > 5 ? 2000 : 500);
  };
  const poll = async () => {
    const display = document.querySelector('[data-snap="' + camId + '"]');
    if (!display) { stopSnap(camId); return; }   // card was removed
    const shown = _snapShown[camId] || {n: -1, url: ''};
    // A redrawn card has a new, empty image: ask for a picture at once.
    const onCard = shown.url && display.src === shown.url;
    let r = null, blob = null, n = NaN;
    try {
      r = await fetch(BASE + '/snapshot/' + camId + '?after=' + (onCard ? shown.n : -1)
                      + '&t=' + Date.now());
      if (_snapGen[camId] !== gen) return;
      if (r.ok && r.status === 200) {
        n = parseInt(r.headers.get('X-Frame-Count'), 10);
        if (onCard && n === shown.n) { next(SNAP_NEXT_MS); return; }   // nothing newer yet
        blob = await r.blob();
      }
    } catch (e) {}
    if (_snapGen[camId] !== gen) return;
    if (!blob) { failed(display); return; }
    const url = URL.createObjectURL(blob);
    display.onload = () => {
      if (_snapGen[camId] !== gen) return;
      _snapErrors[camId] = 0;
      delete _snapErrSince[camId];
      if (shown.url && shown.url !== url) URL.revokeObjectURL(shown.url);
      _snapShown[camId] = {n: Number.isNaN(n) ? -1 : n, url};
      // Show img, hide placeholder
      display.style.display = '';
      const ph = document.getElementById('ph-' + camId);
      if (ph) ph.style.display = 'none';
      next(Number.isNaN(n) ? SNAP_NEXT_NO_COUNT_MS : SNAP_NEXT_MS);
    };
    display.onerror = () => {
      URL.revokeObjectURL(url);
      if (_snapGen[camId] === gen) failed(display);
    };
    display.src = url;
  };
  poll();   // start immediately
}

function stopSnap(camId) {
  _snapGen[camId] = (_snapGen[camId] || 0) + 1;
  if (_snapTimers[camId]) { clearTimeout(_snapTimers[camId]); delete _snapTimers[camId]; }
}

/* ── Scan cancel ───────────────────────────────────────────────────────────── */
async function cancelScan() {
  await fetch(BASE + '/api/scan/cancel', {method: 'POST'}).catch(() => {});
}


/* ── Open HA addon log page ─────────────────────────────────────────────────── */
async function openHALog() { await _openAppPage('logs'); }

// 5.0.0-rc9 (C49): the cog menu's way to the Configuration tab
async function openGlobalSettings() {
  closeCamSettings();
  await _openAppPage('config');
}

async function _openAppPage(tab) {
  // Navigate the top-level HA window (not this ingress iframe) to one of the add-on's pages.
  // 3.0.1 (B26): the add-on's ID differs between a copy in /addons and a copy
  // from an add-on store, so ask the add-on for it.
  let slug = 'local_camera_discovery';
  try {
    const r = await (await fetch(BASE + '/api/self')).json();
    if (r && r.slug) slug = r.slug;
  } catch (e) {}
  const path = '/config/app/' + encodeURIComponent(slug) + '/' + tab;
  // 3.8.2 (B66): navigate inside the HA frontend, as its own menus do
  // (frontend src/common/navigate.ts: pushState on the main window, with the
  // page it came from for the back button, then a location-changed event),
  // so the log opens in place. A full page load of the HA window made the
  // Home Assistant app open the phone's browser, which asked for a login.
  if (_haNavigate(path)) return;
  window.top.location.href = window.top.location.origin + path;
}

function _haNavigate(path) {
  try {
    const top = window.top;
    if (!top || top === window || top.location.origin !== window.location.origin) return false;
    const from = top.location.pathname + top.location.search;
    top.history.pushState({from}, '', path);
    top.dispatchEvent(new CustomEvent('location-changed',
                                      {detail: {replace: false}, bubbles: true, composed: true}));
    return true;
  } catch (e) {
    return false;           // another origin, or no HA frontend: the caller loads the page
  }
}

/* ── Camera page opener (Firefox addon or direct) ────────────────────────────── */
// Firefox addon slug — if installed, its ingress is at /api/hassio_ingress/...
// We detect it by trying the supervisor addon info endpoint via a known pattern.
// Since we don't have hassio_api, we probe the Firefox ingress panel URL.
const FIREFOX_SLUG = 'firefox';
let _firefoxIngress = null;   // cached ingress path once found

async function _detectFirefox() {
  // Try the HA frontend addon page to see if firefox panel exists
  try {
    const r = await fetch(window.location.origin + '/hassio/addon/' + FIREFOX_SLUG, {
      method: 'GET', redirect: 'follow',
    });
    // If we get a 200 (the HA page rendered), Firefox is installed
    return r.ok || r.status === 200;
  } catch(e) {
    return false;
  }
}

async function openCameraPage(ip) {
  const cameraUrl = 'http://' + ip;
  // Always show the modal with options
  _showBrowserModal(ip, cameraUrl);
}

async function _showBrowserModal(ip, cameraUrl) {
  document.getElementById('browser-modal')?.remove();
  const firefoxInstalled = await _detectFirefox();
  const modal = document.createElement('div');
  modal.id = 'browser-modal';
  modal.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.7);z-index:9500;display:flex;align-items:center;justify-content:center';
  const ffLabel = firefoxInstalled ? '🦊 Open in Firefox' : '🦊 Get Firefox for HA';
  const inner = document.createElement('div');
  inner.style.cssText = 'background:var(--card-bg);border:1px solid var(--border);border-radius:12px;padding:28px 32px;max-width:420px;width:90%;text-align:center';
  inner.innerHTML = '<div style="font-size:1.5rem;margin-bottom:10px">🌐</div>'
    + '<div style="font-weight:600;margin-bottom:6px">Open Camera Page</div>'
    + '<div style="font-size:.82rem;color:var(--text-dim);margin-bottom:20px">' + esc(cameraUrl) + '</div>'
    + '<div style="display:flex;flex-direction:column;gap:10px">'
    + '<a class="btn btn-primary" id="bmNewTab" href="' + esc(cameraUrl) + '" target="_blank" rel="noopener">↗ Open in New Tab</a>'
    + '<button class="btn btn-secondary" id="bmFirefox">' + ffLabel + '</button>'
    + '<button class="btn btn-ghost" id="bmCancel">Cancel</button>'
    + '</div>';
  modal.appendChild(inner);
  document.body.appendChild(modal);
  const close = () => modal.remove();
  modal.querySelector('#bmNewTab').addEventListener('click', close);
  modal.querySelector('#bmCancel').addEventListener('click', close);
  modal.querySelector('#bmFirefox').addEventListener('click', () => {
    close();
    if (firefoxInstalled) _openInFirefox(ip);
    else _promptGetFirefox();
  });
  modal.addEventListener('click', e => { if (e.target === modal) close(); });
}

function _openInFirefox(ip) {
  // Navigate to the Firefox HA addon panel — user can then type the camera IP
  // (we cannot inject a URL into Firefox via ingress directly)
  const ffUrl = window.location.origin + '/hassio/ingress/' + FIREFOX_SLUG;
  const win = window.open(ffUrl, '_blank');
  // Show a toast telling the user to navigate to the IP
  setTimeout(() => showToast('Firefox opened — navigate to http://' + ip), 600);
}

function _promptGetFirefox() {
  document.getElementById('browser-modal')?.remove();
  const modal = document.createElement('div');
  modal.id = 'browser-modal';
  modal.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.7);z-index:9500;display:flex;align-items:center;justify-content:center';
  const inner = document.createElement('div');
  inner.style.cssText = 'background:var(--card-bg);border:1px solid var(--border);border-radius:12px;padding:28px 32px;max-width:420px;width:90%;text-align:center';
  inner.innerHTML = '<div style="font-size:1.5rem;margin-bottom:10px">🦊</div>'
    + '<div style="font-weight:600;margin-bottom:8px">Firefox not installed</div>'
    + '<div style="font-size:.82rem;color:var(--text-dim);margin-bottom:20px">'
    + 'The Firefox add-on lets you browse camera pages inside Home Assistant. '
    + 'Add the repository from mincka/ha-addons and install Firefox.</div>'
    + '<div style="display:flex;gap:10px;justify-content:center">'
    + '<a class="btn btn-primary" id="ffGetIt" href="' + window.location.origin + '/hassio/store" target="_blank">Go Get It</a>'
    + '<button class="btn btn-ghost" id="ffCancel">Cancel</button>'
    + '</div>';
  modal.appendChild(inner);
  document.body.appendChild(modal);
  const close = () => modal.remove();
  modal.querySelector('#ffGetIt').addEventListener('click', close);
  modal.querySelector('#ffCancel').addEventListener('click', close);
  modal.addEventListener('click', e => { if (e.target === modal) close(); });
}



/* ── Status dot ────────────────────────────────────────────────────────────── */
let _lastLogTime = 0;
async function pollStatusDot() {
  try {
    const d   = await (await fetch(BASE + '/api/logs?since=' + _lastLogTime)).json();
    noticeUpdate(d.version);
    const icon = document.getElementById('status-cam-icon');
    if (!icon) return;
    if (d.status === 'error') {
      icon.style.stroke = '#e53935';   // red — errors
    } else if (d.status === 'warning') {
      icon.style.stroke = '#f9c700';   // yellow — warnings
    } else {
      icon.style.stroke = '#43a047';   // green — all clear
    }
    if (d.entries && d.entries.length) {
      _lastLogTime = d.entries[d.entries.length - 1].t;
    }
  } catch(e) {}
}
setInterval(pollStatusDot, 5000);

/* 5.0.0-rc13: AnyCam was updated while this page was open, so the page still runs the old
 * version. It loads again by itself, or offers it while a recording, a live view, a window or another tab is open. */
function noticeUpdate(version) {
  if (!version || version === PAGE_VERSION) return;
  const open = ['pl-overlay', 'focus-overlay'].some(id => {
    const w = document.getElementById(id);
    return w && w.style.display !== 'none';
  }) || document.querySelector('.modal-backdrop.open, .view.active:not(#cameras-view)');
  let tried = version;                 // once for each version, never in a circle
  try { tried = sessionStorage.getItem('anycam-reloaded'); sessionStorage.setItem('anycam-reloaded', open ? tried || '' : version); }
  catch (e) { /* no storage: only the button */ }
  if (!open && tried !== version) { location.reload(); return; }
  document.getElementById('update-bar').style.display = '';
}
pollStatusDot();

/* ── Cancel button visibility ─────────────────────────────────────────────── */
/* Show the cancel button while scan is running */
const _origPollScan = typeof pollScan !== 'undefined' ? pollScan : null;
function _updateCancelBtn(running) {
  const btn = document.getElementById('scan-cancel-btn');
  if (btn) btn.style.display = running ? '' : 'none';
  _setEmptyText(running);
}

// 3.0.0-rc1.4 (B21): while a scan runs, the empty page says "No Cameras
// Found Yet". "Click Scan Network" shows only when no scan is running, for
// example after every camera is removed.
function _setEmptyText(scanning) {
  const idle = document.getElementById('empty-idle');
  const busy = document.getElementById('empty-scanning');
  if (idle) idle.style.display = scanning ? 'none' : '';
  if (busy) busy.style.display = scanning ? '' : 'none';
}

/* ── Log view ──────────────────────────────────────────────────────────────── */

/* ── Storage navigation state ─────────────────────────────────────────────── */
let _storHistory  = [null];   // null = root, string = folder name
let _storHistIdx  = 0;
let _storCurrent  = null;     // null = root view, string = folder name

function _storNavTo(folder) {
  // Trim forward history when navigating to a new place
  _storHistory = _storHistory.slice(0, _storHistIdx + 1);
  _storHistory.push(folder);
  _storHistIdx = _storHistory.length - 1;
  _storCurrent = folder;
  _renderStorageView();
}

function storNavBack() {
  if (_storHistIdx <= 0) return;
  _storHistIdx--;
  _storCurrent = _storHistory[_storHistIdx];
  _renderStorageView();
}

function storNavUp() {
  if (_storCurrent === null) return;   // already at root (ceiling)
  if (STORAGE_UNRESTRICTED) {
    // In unrestricted mode _storCurrent is a full path string
    const parts = _storCurrent.replace(/\/+$/, '').split('/');
    parts.pop();
    const parent = parts.join('/') || '/';
    _storNavTo(parent === '/' ? null : parent);
  } else {
    // Scoped mode: null = /media/anycam root, string = a camera's folder. 5.0.0
    // (C48): that folder can hold "Raw detections", one level deeper.
    const at = _storCurrent.lastIndexOf('/');
    _storNavTo(at > 0 ? _storCurrent.slice(0, at) : null);
  }
}

/* Sort state */
let _storSortKey = 'name', _storSortAsc = true;

function storSort(key) {
  if (_storSortKey === key) _storSortAsc = !_storSortAsc;
  else { _storSortKey = key; _storSortAsc = key === 'name'; }
  // Update header arrows
  ['name','date','type','size'].forEach(k => {
    const el = document.getElementById('sorth-' + k);
    if (!el) return;
    const base = k.charAt(0).toUpperCase() + k.slice(1);
    const labels = {name:'Name',date:'Date Modified',type:'Type',size:'Size'};
    el.innerHTML = labels[k] + (k === _storSortKey ? (' ' + (_storSortAsc ? '&#x25B2;' : '&#x25BC;')) : '');
  });
  _renderStorageView();
}

function _updateNavButtons() {
  const back    = document.getElementById('stor-back-btn');
  const up      = document.getElementById('stor-up-btn');
  const sep     = document.getElementById('stor-path-sep');
  const folderEl= document.getElementById('stor-path-folder');
  if (!back) return;
  back.disabled = _storHistIdx <= 0;
  up.disabled   = _storCurrent === null;
  if (sep && folderEl) {
    if (_storCurrent === null) {
      sep.style.display    = 'none';
      folderEl.textContent = '';
    } else {
      sep.style.display    = 'inline';
      // In unrestricted mode show only the last path component
      folderEl.textContent = STORAGE_UNRESTRICTED
        ? (_storCurrent.replace(/\/+$/, '').split('/').filter(Boolean).pop() || '/')
        : _storCurrent;
    }
  }
}

/* ── Editable path bar ────────────────────────────────────────────────────── */
function _pathBarEdit() {
  const bc = document.getElementById('stor-breadcrumb');
  if (!bc || bc.querySelector('#stor-path-input')) return;  // already editing
  // Compute the current full display path
  const root = STORAGE_UNRESTRICTED ? '/' : '/media/anycam';
  let fullPath = root;
  if (_storCurrent !== null) {
    fullPath = STORAGE_UNRESTRICTED ? _storCurrent : (root + '/' + _storCurrent);
  }
  // Replace breadcrumb contents with an input
  bc.innerHTML = '';
  const inp = document.createElement('input');
  inp.id = 'stor-path-input';
  inp.value = fullPath;
  inp.style.cssText = 'width:100%;border:none;outline:none;font-size:.82rem;color:#111;background:transparent;padding:0';
  bc.appendChild(inp);
  inp.focus();
  // Place cursor at end
  inp.setSelectionRange(inp.value.length, inp.value.length);

  function _commit() {
    const val = inp.value.trim().replace(/\/+$/, '') || '/';
    _pathBarCommit(val);
  }
  inp.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); _commit(); }
    if (e.key === 'Escape') { _renderBreadcrumb(); }
  });
  inp.addEventListener('blur', _commit);
}

function _pathBarCommit(path) {
  // Validate the path against known data
  if (!_storageData) { _renderBreadcrumb(); return; }
  const root = STORAGE_UNRESTRICTED ? '/' : '/media/anycam';
  const rootNorm = root.replace(/\/+$/, '');
  const pathNorm = path.replace(/\/+$/, '') || '/';

  if (pathNorm === rootNorm || pathNorm === '/media/anycam' || pathNorm === '/') {
    // Navigating to the root ceiling
    _storNavTo(null);
    return;
  }

  if (STORAGE_UNRESTRICTED) {
    // Accept any path string in unrestricted mode — server will validate
    _storNavTo(pathNorm);
    return;
  }

  // Scoped mode: path must be /media/anycam or /media/anycam/<folder>
  if (!pathNorm.startsWith(rootNorm + '/')) {
    alert('Folder not found: ' + path + '\n\nBrowser is scoped to ' + root);
    _renderBreadcrumb();
    return;
  }
  const sub = pathNorm.slice(rootNorm.length + 1);
  const folders = (_storageData.folders || []).map(f => f.folder || f.name);
  if (!folders.includes(sub)) {
    alert('Folder not found: ' + path);
    _renderBreadcrumb();
    return;
  }
  _storNavTo(sub);
}

function _renderBreadcrumb() {
  const bc = document.getElementById('stor-breadcrumb');
  if (!bc) return;
  const rootLabel = STORAGE_UNRESTRICTED ? '/' : '/media/anycam';
  bc.innerHTML =
    '<span id="stor-path-root" onclick="_storNavTo(null)"'
    + ' style="cursor:pointer;padding:2px 6px;border-radius:3px;color:#0066cc"'
    + ' title="' + rootLabel + '">' + rootLabel + '</span>'
    + '<span id="stor-path-sep" style="display:none;color:#888;padding:0 2px">&rsaquo;</span>'
    + '<span id="stor-path-folder" style="font-weight:600;color:#111;padding:2px 4px"></span>';
  // Re-apply click-to-edit on the whole bar
  bc.onclick = e => { if (!e.target.closest('#stor-path-root')) _pathBarEdit(); };
  _updateNavButtons();
}


function renderStorage(d) {
  const disk = d.disk || {};
  const pct  = disk.pct_used || 0;
  const lbl  = document.getElementById('disk-label');
  const fill = document.getElementById('disk-bar-fill');
  // C37: the warning and full limits, and a stop, on the bar's label
  const warn = disk.warn_pct || 0, full = disk.full_pct || 0;
  let limits = '';
  if (full) {
    limits = ' · warning at ' + warn + '%, ' + (disk.full_action === 'stop' ? 'stop' : 'overwrite')
           + ' at ' + full + '%';
  }
  if (disk.recording_stopped) limits += ' · RECORDING STOPPED: the disk is full';
  if (lbl) {
    lbl.textContent = pct + '% used — ' + (disk.free_gb || 0) + ' GB free of '
                    + (disk.total_gb || 0) + ' GB' + limits;
    lbl.style.color = disk.recording_stopped ? 'var(--red)' : '';
  }
  if (fill) {
    fill.style.width      = Math.min(pct, 100) + '%';
    const hot = full || 90, warm = warn || 70;
    fill.style.background = pct >= hot ? 'var(--red)' : pct >= warm ? 'var(--orange)' : 'var(--primary)';
  }
  loadDiag();
  _storHistory = [null]; _storHistIdx = 0; _storCurrent = null;
  _renderBreadcrumb();
  _renderStorageView();
}

function _sortRows(rows) {
  return rows.slice().sort((a, b) => {
    let av, bv;
    if (_storSortKey === 'name')      { av = a.name.toLowerCase(); bv = b.name.toLowerCase(); }
    else if (_storSortKey === 'date') { av = a.mtime || 0;         bv = b.mtime || 0; }
    else if (_storSortKey === 'size') { av = a.size_mb || 0;        bv = b.size_mb || 0; }
    else if (_storSortKey === 'type') { av = a._type || '';         bv = b._type || ''; }
    else { av = ''; bv = ''; }
    if (av < bv) return _storSortAsc ? -1 :  1;
    if (av > bv) return _storSortAsc ?  1 : -1;
    return 0;
  });
}

function _renderStorageView() {
  // Refresh breadcrumb text (don't interrupt if user is actively editing)
  if (!document.getElementById('stor-path-input')) _renderBreadcrumb();
  _updateNavButtons();
  const list = document.getElementById('storage-list');
  if (!list || !_storageData) return;
  const folders = _storageData.folders || [];

  if (_storCurrent === null) {
    // Root: show all camera folders as rows
    if (!folders.length) {
      list.innerHTML = '<div class="stor-empty-msg">📁<br><br>No recordings yet.<br>'
        + 'Enable motion detection on a camera card to start recording.</div>';
      return;
    }
    // Annotate for sorting
    const rows = folders.filter(f => !f.parent).map(f => ({
      name: f.folder, _type: 'Folder', size_mb: f.size_mb, mtime: 0,
      count: f.count, _isFolder: true
    }));
    const folderFrag = document.createDocumentFragment();
    _sortRows(rows).forEach(f => {
      const row = document.createElement('div');
      row.className = 'stor-row stor-row-folder';
      row.innerHTML = '<div class="stor-row-name">'
        + '<span style="font-size:1rem;flex-shrink:0;margin-right:4px">📁</span>'
        + '<span class="stor-row-name-text editable">' + esc(f.name) + '</span></div>'
        + '<div class="stor-row-date"></div>'
        + '<div class="stor-row-type">File folder</div>'
        + '<div class="stor-row-size"></div>'
        + '<div class="stor-row-acts"><span style="font-size:.72rem;color:#888">'
        + f.count + ' clip' + (f.count !== 1 ? 's' : '') + '</span></div>';
      // Single-click anywhere on row → navigate into folder
      // Double-click on name → rename
      let _folderClickTimer = null;
      row.addEventListener('click', e => {
        if (e.detail === 2) return;   // let dblclick handle it
        clearTimeout(_folderClickTimer);
        _folderClickTimer = setTimeout(() => _storNavTo(f.name), 200);
      });
      row.querySelector('.stor-row-name-text').addEventListener('dblclick', e => {
        clearTimeout(_folderClickTimer);
        storRenameFolder(f.name);
      });
      row.style.cursor = 'pointer';
      row.addEventListener('dragover', e => e.preventDefault());
      row.addEventListener('drop',     e => storDrop(e, f.name));
      folderFrag.appendChild(row);
    });
    list.innerHTML = '';
    list.appendChild(folderFrag);
  } else {
    // Folder view: show files
    const folder = folders.find(f => f.folder === _storCurrent);
    const files  = folder ? folder.files : [];
    const inside = folders.filter(f => f.parent === _storCurrent);      // 5.0.0 (C48)
    if (!files.length && !inside.length) {
      list.innerHTML = '<div class="stor-empty-msg">🎬<br><br>No recordings in this folder.</div>';
      return;
    }
    const rows = files.map(f => ({
      ...f, _type: f.name.endsWith('.mp4') ? 'MP4 Video' : f.name.endsWith('.mkv') ? 'MKV Video' : 'File',
      _isFolder: false
    }));
    const fileFrag = document.createDocumentFragment();
    inside.forEach(f => {
      const row = document.createElement('div');
      row.className = 'stor-row stor-row-folder';
      row.style.cursor = 'pointer';
      row.title = 'Recordings of motion in which the AI found nothing you chose';
      row.innerHTML = '<div class="stor-row-name">'
        + '<span style="font-size:1rem;flex-shrink:0;margin-right:4px">📁</span>'
        + '<span class="stor-row-name-text">' + esc(f.folder.split('/').pop()) + '</span></div>'
        + '<div class="stor-row-date"></div><div class="stor-row-type">File folder</div>'
        + '<div class="stor-row-size"></div>'
        + '<div class="stor-row-acts"><span style="font-size:.72rem;color:#888">'
        + f.count + ' clip' + (f.count !== 1 ? 's' : '') + '</span></div>';
      row.addEventListener('click', () => _storNavTo(f.folder));
      row.addEventListener('dragover', e => e.preventDefault());
      row.addEventListener('drop',     e => storDrop(e, f.folder));
      fileFrag.appendChild(row);
    });
    const sorted = _sortRows(rows);
    const videos = sorted.filter(f => plIsVideo(f.name)).map(f => _storCurrent + '/' + f.name);
    sorted.forEach(f => {
      const path = _storCurrent + '/' + f.name;
      const dt   = f.mtime ? new Date(f.mtime * 1000).toLocaleString() : '';
      const sz   = f.size_mb ? f.size_mb + ' MB' : '';
      const row  = document.createElement('div');
      row.className = 'stor-row';
      row.draggable = true;
      row.innerHTML = '<div class="stor-row-name">' + (plIsVideo(f.name)
          ? '<button class="stor-play" title="Play" aria-label="Play ' + esc(f.name) + '">'
            + '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 3v14l12-7z"/></svg></button>'
          : '<span>🎬</span>')
        + '<span class="stor-row-name-text editable">' + esc(f.name) + '</span>'
        + (f.zone ? '<span class="stor-zone" title="Zones, the first started it: ' + esc(f.zone) + '">'
                    + esc(f.zone) + '</span>' : '')   // 3.4.0 (answer 15)
        + '</div>'
        + '<div class="stor-row-date">' + dt + '</div>'
        + '<div class="stor-row-type">' + esc(f._type) + '</div>'
        + '<div class="stor-row-size">' + sz + '</div>'
        + '<div class="stor-row-acts">'
        + '<a class="stor-dl" href="' + BASE + '/api/storage/download?path='
        + encodeURIComponent(path) + '" download title="Download" style="font-size:.9rem;text-decoration:none">⬇</a>'
        + '&nbsp;<span class="stor-del" title="Delete" style="cursor:pointer;font-size:.9rem;color:#c00">🗑</span>'
        + '</div>';
      const play = row.querySelector('.stor-play');        // 5.0.0-rc10 (C51)
      if (play) play.addEventListener('click', () => playerOpen(path, videos));
      // Single-click on name → download; double-click → rename
      const fileNameEl = row.querySelector('.stor-row-name-text');
      let _fileClickTimer = null;
      fileNameEl.addEventListener('click', e => {
        if (e.detail === 2) return;
        clearTimeout(_fileClickTimer);
        _fileClickTimer = setTimeout(() => {
          const a = document.createElement('a');
          a.href = BASE + '/api/storage/download?path=' + encodeURIComponent(path);
          a.download = f.name;
          a.click();
        }, 200);
      });
      fileNameEl.addEventListener('dblclick', e => {
        clearTimeout(_fileClickTimer);
        storRenameFile(path, f.name);
      });
      fileNameEl.style.cursor = 'pointer';
      row.querySelector('.stor-del').addEventListener('click', () => storDeleteFile(path));
      row.addEventListener('dragstart', e => storDragStart(e, path, _storCurrent));
      fileFrag.appendChild(row);
    });
    list.innerHTML = '';
    list.appendChild(fileFrag);
  }
}

/* Called after renderGrid() to start polling for all visible snap cameras */
function initSnaps() {
  document.querySelectorAll('[data-snap]').forEach(img => {
    // Click-to-focus: open enhanced view on click
    img.style.cursor = 'pointer';
    img.onclick = () => openFocus(img.dataset.snap);
    // 2.6.6: live first; snapshots when the card cannot play live.
    // 3.2.0 (C6): never snapshots for a WebRTC or WS-RTSP camera.
    if (!cardLiveAttach(img.dataset.snap) && !img.dataset.nosnap) startSnap(img.dataset.snap);
  });
}

/* ── Motion detection state (mirrored from server) ──────────────────────── */
const _motionEnabled = {};   // camId → bool
const _recording     = {};   // camId → bool
const _recLabels     = {};   // 5.0.0-rc4 (C45): camId → what the AI recognized so far, "Person, Animal"

async function toggleMotion(camId) {
  try {
    // 2.6.5: ask for the opposite of what the button shows, not a blind flip.
    const r = await fetch(BASE + '/api/cameras/' + camId + '/motion', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({enabled: !_motionEnabled[camId]}),
    });
    const d = await r.json();
    _motionEnabled[camId] = d.motion_enabled;
    _recording[camId]     = d.recording || false;
    // Rebuild just this card
    const cam = cameras.find(c => c.id === camId);
    if (cam) updateCard(cam);
  } catch(e) { console.error('toggleMotion error:', e); }
}

/* Mirror the server's motion state for every camera: at page load and every
 * 3 s. 2.6.5: one request for all cameras. Before, the page asked only about
 * cameras it already believed armed, so after a page load it never learned
 * that a camera was armed, and another device's change never showed. */
const _reducedDet = {};   // 4.0.0 (C32): camera id -> judged from still pictures

// 4.1.2 (C34): a camera that is recording has a red pulsing border, on its
// card and around Enhanced View, so it shows from across the room. A border
// is decoration: a missing element never stops the motion poll.
function _cardRecMark(camId, on) {
  try {
    const c = document.querySelector('[data-id="' + CSS.escape(camId) + '"]');
    if (c && c.classList) c.classList.toggle('card-rec', !!on);
  } catch (e) {}
}
// Enhanced View's border follows the camera it shows (the motion poll, every 3 s)
function _focusRecMark() {
  try {
    const f = document.getElementById('focus-overlay');
    if (f && f.classList) f.classList.toggle('card-rec', !!(_focusCamId && _recording[_focusCamId]));
  } catch (e) {}
}

async function syncMotion(redraw) {
  try {
    const all = await (await fetch(BASE + '/api/motion')).json();
    cameras.forEach(cam => {
      const m  = all[cam.id] || {};
      const on = !!m.enabled, rec = !!m.recording;
      _recZone[cam.id] = m.zone || null;    // 3.4.0 (answer 16)
      _cardRecMark(cam.id, rec);              // 4.1.2 (C34)
      const red = !!m.reduced;               // 4.0.0 (C32, answer 14)
      const seen = (m.labels || []).map(l => l[0].toUpperCase() + l.slice(1)).join(', ');
      if (seen !== (_recLabels[cam.id] || '') || on !== !!_motionEnabled[cam.id] || rec !== !!_recording[cam.id] || red !== !!_reducedDet[cam.id]) {
        _motionEnabled[cam.id] = on;
        _recording[cam.id]     = rec;
        _reducedDet[cam.id]    = red;
        _recLabels[cam.id]     = seen;
        if (redraw) updateCard(cam);
      }
    });
    _focusRecMark();                          // 4.1.2 (C34)
    if (_zoneShow) _zoneDraw();
  } catch(e) {}
}
setInterval(() => syncMotion(true), 3000);

/* ── The connection light ───────────────────────────────────────────────────
 * 5.0.0-rc16 (C53): the full connection from this device to the camera, nothing
 * about video. Two parts, added up: this device to AnyCam (every 2 s the page
 * sends a number over its own WebSocket and AnyCam sends it back), and AnyCam to
 * the camera (AnyCam pings it every 2 s: anycam_link.py). Of each part the typical
 * (median) time of the last 10 s counts. Green: under 50 ms in all, nothing lost.
 * Yellow: 50 to 500 ms, or an answer on either part that had not come after 2 s.
 * Red: over 500 ms, or no answer for 5 s on either part. A tap shows both times.
 * A page in the background does not measure. */
const CONN_PING_MS = 2000, CONN_WINDOW_MS = 10000, CONN_SLOW_MS = 50, CONN_BAD_MS = 500;
const CONN_SILENT_MS = 5000, CONN_LOST_MS = 2000;
const CONN_LABEL = {green: 'Connection good', yellow: 'Connection unsteady', red: 'Connection bad',
                    grey: 'Connection not measured'};
const _conn = {ws: null, opened: 0, n: 0, pings: [], since: null, answered: null};     // pings: {n, at, ms}

const _camLink = {};               // camId -> AnyCam's part: {ms, lost, of, silent}

function connDevice(now) {           // this device's part, in the same form
  const c = _conn;
  if (c.since === null) return {};
  const silent = now - (c.answered === null ? c.since : c.answered);
  const pings = c.pings.filter(p => now - p.at <= CONN_WINDOW_MS && (p.ms !== null || now - p.at > CONN_LOST_MS));
  const good = pings.filter(p => p.ms !== null).map(p => p.ms).sort((a, b) => a - b);
  const mid = good.length >> 1;
  return {ms: !good.length ? null : good.length % 2 ? good[mid] : (good[mid - 1] + good[mid]) / 2,
          lost: pings.filter(p => p.ms === null || p.ms > CONN_LOST_MS).length, of: pings.length,
          silent: silent >= CONN_SILENT_MS ? Math.round(silent / 1000) : 0};
}
function connLook(camId, now) {
  const parts = [['This device to AnyCam', connDevice(now)], ['AnyCam to the camera', _camLink[camId] || {}]];
  for (const [name, p] of parts)
    if (p.silent) return {state: 'red', why: name + ': no answer for ' + p.silent + ' s'};
  if (parts.some(([, p]) => p.ms === undefined || p.ms === null)) return {state: 'grey', why: 'Measuring'};
  const shown = p => Math.max(1, Math.round(p.ms));
  const [dev, cam] = parts.map(([, p]) => p), ms = dev.ms + cam.ms;
  return {state: ms > CONN_BAD_MS ? 'red' : ms >= CONN_SLOW_MS || dev.lost || cam.lost ? 'yellow' : 'green',
          why: (shown(dev) + shown(cam)) + ' ms in all. ' + parts.map(([name, p]) => name + ': ' + shown(p) + ' ms'
             + (p.lost ? ' (' + p.lost + ' of the last ' + p.of + ' answers lost or late)' : '')).join('. ')};
}
function _connSend() {
  const c = _conn, now = performance.now();
  c.pings = c.pings.filter(p => now - p.at <= CONN_WINDOW_MS);
  if (c.since === null) c.since = now;
  const p = {n: String(++c.n), at: now, ms: null};
  c.pings.push(p);
  try { c.ws.send(p.n); } catch (e) {}
}
function _connDrop() {
  const old = _conn.ws;
  _conn.ws = null;
  try { if (old) old.close(); } catch (e) {}
}
function _connOpen() {
  const c = _conn;
  let ws;
  try { ws = new WebSocket(_wsURL('/api/link')); } catch (e) { return; }
  c.ws = ws;
  c.opened = performance.now();
  ws.onopen = () => { if (c.ws === ws) _connSend(); };
  ws.onmessage = e => {
    const now = performance.now(), p = c.pings.find(x => x.n === e.data && x.ms === null);
    if (c.ws !== ws || !p) return;
    p.ms = now - p.at;
    c.answered = now;
    connPaint();
  };
  ws.onclose = () => { if (c.ws === ws) c.ws = null; };
}
function connTick() {
  if (document.hidden) return;
  const c = _conn, now = performance.now();
  if (c.since === null) c.since = now;
  // one that says nothing any more is opened again
  if (c.ws && now - Math.max(c.opened, c.answered || 0) > 2 * CONN_SILENT_MS) _connDrop();
  if (!c.ws) _connOpen();
  else if (c.ws.readyState === 1) _connSend();
  connPaint();
}
function connReset() {        // back from the background: what was measured before is old
  _connDrop();
  _conn.pings = [];
  _conn.since = _conn.answered = null;
  if (!document.hidden) connTick();
}
function connPaint() {
  const now = performance.now();
  document.querySelectorAll('[data-conn]').forEach(el => {
    const f = connLook(el.dataset.conn || _focusCamId, now);          // Enhanced View's has no id of its own
    el.className = el.className.replace(/\bfl-\w+/g, '').trim() + ' fl-' + f.state;
    el.title = CONN_LABEL[f.state] + ': ' + f.why;
    el.setAttribute('aria-label', CONN_LABEL[f.state]);
  });
}
function connWhy(camId) {
  const f = connLook(camId, performance.now());
  showToast(CONN_LABEL[f.state] + ': ' + f.why, f.state === 'red');
}
setInterval(connTick, CONN_PING_MS);
setTimeout(connTick, 0);
document.addEventListener('visibilitychange', connReset);

/* The dot beside the camera's name: setup problems first; then the connection. */
function statusDotHTML(cam) {
  const c = dotClass(cam);
  if (c !== 'dot-ready') return '<div class="status-dot ' + c + '"></div>';
  const f = connLook(cam.id, performance.now());
  return '<div class="status-dot feed-dot fl-' + f.state + '" data-conn="' + esc(cam.id) + '" role="button"'
       + ' aria-label="' + esc(CONN_LABEL[f.state]) + '" title="' + esc(CONN_LABEL[f.state] + ': ' + f.why) + '"'
       + ' onclick="event.stopPropagation();connWhy(' + jsArg(cam.id) + ')"></div>';
}

/* ── The strip on the card (5.0.0-rc16) ─────────────────────────────────── */
const FEED_POLL_MS = 2000;
const _feedStrip = {};             // camId -> {text, why} or null
/* The strip along the bottom of the card's picture: a stream that is stuck, or no sound. */
function feedStripHTML(cam) {
  const s = cam.status === 'ready' ? _feedStrip[cam.id] : null;
  return '<button class="feed-strip" data-strip="' + esc(cam.id) + '"' + (s ? '' : ' style="display:none"')
       + ' onclick="event.stopPropagation();feedStripWhy(' + jsArg(cam.id) + ')">' + (s ? esc('⚠ ' + s.text) : '') + '</button>';
}
function _stripPaint(el, camId) {
  const s = _feedStrip[camId];
  el.style.display = s ? '' : 'none';
  el.textContent = s ? '⚠ ' + s.text : '';
}
function feedStripWhy(camId) {
  const s = _feedStrip[camId];
  if (s) showToast(s.text + '. ' + s.why);
}
function connFocusShow() {
  connPaint();
  for (const id of ['focus-feed-light', 'focus-feed-label']) {
    const el = document.getElementById(id);
    if (el) el.style.display = _focusCamId ? '' : 'none';
  }
}
async function syncFeed() {
  try {
    const all = await (await fetch(BASE + '/api/feed')).json();
    Object.keys(all || {}).forEach(id => { _feedStrip[id] = all[id].strip; _camLink[id] = all[id].link; });
  } catch (e) { return; }
  document.querySelectorAll('[data-strip]').forEach(el => {
    try { _stripPaint(el, el.dataset.strip); } catch (e) {}
  });
  connFocusShow();
}
setInterval(syncFeed, FEED_POLL_MS);

/* ── 4.7.0 (C41): the keyframe interval, in Enhanced View ────────────────
 * The add-on reads go2rtc's copy of the stream Enhanced View plays until it
 * has seen 4 keyframes (at most 40 s), and keeps the answer 10 minutes. */
const KF_POLL_MS = 2000;
function _kfShow(text) {
  const el = document.getElementById('focus-kf');
  if (!el) return;
  el.textContent = text ? 'Detected Keyframe Interval: ' + text : '';
  el.style.display = text ? '' : 'none';
}
async function _kfAsk(g) {
  if (_go2rtc !== g || !g.stream) return;
  let d = null;
  try {
    const r = await fetch(BASE + '/api/keyframes?src=' + encodeURIComponent(g.stream));
    d = r.ok ? await r.json() : null;
  } catch (e) {}
  if (_go2rtc !== g) return;
  if (!d) { _kfShow(''); return; }
  // 4.7.0-rc4: live. The add-on measures while this view keeps asking and
  // updates the reading at every keyframe; it stops soon after the view closes.
  _kfShow(d.state === 'measuring' ? 'measuring…' : (d.text || ''));
  g.kfTid = setTimeout(() => _kfAsk(g), KF_POLL_MS);
}
function _kfStart(g) {
  if (!g || g.kfFor === g.stream) return;
  g.kfFor = g.stream;
  clearTimeout(g.kfTid);
  _kfAsk(g);
}

/* ── Camera settings: the cog menu (2.6.6) ───────────────────────────────
 * One camera's motion and recording settings. The sensitivity slider runs
 * from 1 (left, least sensitive) to 100 (right, most sensitive) and shows
 * its value as it moves. A mark on it and on each zone's slider is a live
 * reading: the lowest setting that would have recorded the biggest movement
 * of the last minute or two. Read-only while the Configuration tab's global
 * recording settings are on.
 * 5.0.0-rc9 (C49): framed sections, their explanations behind an (i) button.
 * With zones the slider is the part outside them, and it is hidden while the
 * camera detects in zones only. */
const CS_TAB = ' (See App Settings Config Tab)';   // a value that comes from there
const CS_INFO = ['m', 'z', 'i', 'r', 'f'];

function csInfo(key) {
  for (const k of CS_INFO) {
    if (key !== null && k !== key) continue;
    const box = document.getElementById('cs-h-' + k), btn = document.getElementById('cs-i-' + k);
    const show = key !== null && box.style.display === 'none';
    box.style.display = show ? '' : 'none';
    btn.setAttribute('aria-expanded', String(show));
  }
}

let _csCamId = null;
let _csTimer = null;

async function openCamSettings(camId) {
  const cam = cameras.find(c => c.id === camId);
  _csCamId = camId;
  _csTurnsFill({on: false});
  document.getElementById('cs-title').textContent = 'Settings: ' + (cam ? displayName(cam) : camId);
  document.getElementById('cs-error').textContent = '';
  csInfo(null);
  document.getElementById('cam-settings-modal').classList.add('open');
  await _csLoad(true);
  _csFeedLoad(camId);                 // 4.7.0 (C40)
  _csIgnLoad(camId);                  // 5.0.0 (C52)
  clearInterval(_csTimer);
  _csTimer = setInterval(() => _csLoad(false), 3000);
}

function closeCamSettings() {
  clearInterval(_csTimer);
  _csTimer = null;
  _csCamId = null;
  document.getElementById('cam-settings-modal').classList.remove('open');
  document.getElementById('cs-ask-modal').classList.remove('open');
}

// fill: true sets every field; false refreshes only the live reading, so
// a poll never overwrites what the user is typing.
async function _csLoad(fill) {
  const camId = _csCamId;
  if (!camId) return;
  let d;
  try {
    d = await (await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/motion/settings')).json();
  } catch (e) { return; }
  if (camId !== _csCamId || !d || !d.settings) return;
  if (fill) _csFill(d);
  _csPeak(d);
  _csTurnsLoad(camId);
}

/* 5.0.0-rc16: a camera that turns. Saved when it changes, like Ignored. */
let _csTurns = false;
let _csTurnsBusy = false;

function _csTurnsFill(d) {
  _csTurns = !!d.on;
  document.getElementById('cs-turns').checked = _csTurns;
  document.getElementById('cs-turns-note').textContent = d.note || '';
  for (const id of ['cs-turns-z', 'cs-turns-i']) document.getElementById(id).style.display = _csTurns ? '' : 'none';
  if (_csZones) _csLevelRow();
}

async function _csTurnsLoad(camId) {
  try {
    const r = await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/ptz');
    const d = await r.json();
    if (r.ok && camId === _csCamId && !_csTurnsBusy) _csTurnsFill(d);
  } catch (e) { /* the next poll asks again */ }
}

async function csTurnsSave() {
  const camId = _csCamId, box = document.getElementById('cs-turns'), err = document.getElementById('cs-error');
  if (!camId) return;
  _csTurnsBusy = true;
  err.textContent = '';
  try {
    const r = await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/ptz',
                          {method: 'POST', headers: {'Content-Type': 'application/json'},
                           body: JSON.stringify({on: box.checked})});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
    if (camId === _csCamId) _csTurnsFill(d);
  } catch (e) {
    if (camId === _csCamId) { box.checked = _csTurns; err.textContent = 'Not saved: ' + e.message; }
  }
  _csTurnsBusy = false;
}

function _csFill(d) {
  const st = d.settings;
  const off = !!d.global;
  const sel = document.getElementById('cs-clip');
  sel.innerHTML = d.clip_choices.map(c => '<option value="' + esc(c) + '">'
    + esc(c + (off && c === st.clip ? CS_TAB : '')) + '</option>').join('');
  document.getElementById('cs-level').value    = st.level;
  document.getElementById('cs-cooldown').value = st.cooldown;
  document.getElementById('cs-tail').value     = st.tail;
  sel.value                                    = st.clip;
  document.getElementById('cs-path').value     = st.path;
  const engSel = document.getElementById('cs-engine');                      // 4.0.0 (C32)
  if (engSel) { engSel.value = st.engine || 'classic'; csEngineShow(); }
  csLevelShow();
  _csGlobal = off;
  ['cs-level', 'cs-cooldown', 'cs-tail', 'cs-clip', 'cs-path', 'cs-save', 'cs-reset']
    .forEach(id => { document.getElementById(id).disabled = off; });
  document.getElementById('cs-global').style.display = off ? '' : 'none';
  document.getElementById('cs-cog').classList.toggle('cog-locked', off);
  _csZonesFill(d, off);
}

/* 5.0.0 (C52): what is ignored on this camera. Remove and Undo work at once. */
let _csIgn = null;                 // {camera, items, gone: {id: item}, show}

async function _csIgnLoad(camId) {
  _csIgn = {camera: camId, items: [], gone: {}, show: false};
  _csIgnRender();
  try {
    const d = await (await fetch(BASE + '/api/ignored?camera=' + encodeURIComponent(camId))).json();
    if (camId !== _csCamId || !d.items) return;
    _csIgn.items = d.items;
    _csIgnRender();
  } catch (e) { document.getElementById('cs-error').textContent = 'Could not load what is ignored: ' + e; }
}

// "Porch-20261231-101500" -> "10:15 AM recording, 12/31"
function ignFrom(rec) {
  const m = /-\d{4}(\d\d)(\d\d)-(\d\d)(\d\d)\d\d$/.exec(rec || '');
  if (!m) return '';
  return 'From the ' + (m[3] % 12 || 12) + ':' + m[4] + (m[3] < 12 ? ' AM' : ' PM') + ' recording, ' + +m[1] + '/' + +m[2];
}

function _csIgnRender() {
  const g = _csIgn, here = g.items.filter(i => !g.gone[i.id]), show = document.getElementById('cs-ign-show');
  const pic = document.getElementById('cs-ign-pic'), cap = k => ignName(k)[0].toUpperCase() + ignName(k).slice(1);
  if (!here.length) g.show = false;
  show.style.display = here.length ? '' : 'none';
  show.textContent = g.show ? 'Hide picture' : 'Show on picture';
  show.setAttribute('aria-expanded', String(g.show));
  document.getElementById('cs-ign').innerHTML = g.items.map(i => g.gone[i.id]
    ? '<div class="ign"><span></span><span>' + esc(cap(i.kind)) + ' counts here again.</span>'
      + '<button class="btn btn-ghost btn-sm" onclick="csIgnSet(' + jsArg(i.id) + ',true)">Undo</button></div>'
    : '<div class="ign">' + (i.pic ? '<img alt="" src="' + esc(i.pic) + '">' : '<i></i>') + '<span>'
      + (g.show ? here.indexOf(i) + 1 + '. ' : '') + esc(cap(i.kind)) + '<small>' + esc(ignFrom(i.rec)) + '</small></span>'
      + '<button class="btn btn-ghost btn-sm" onclick="csIgnSet(' + jsArg(i.id) + ',false)">Remove</button></div>').join('')
    || '<div class="cs-help">Nothing is ignored. To ignore something, play a recording and click the wrong box.</div>';
  pic.style.display = g.show ? '' : 'none';
  if (g.show && !pic.querySelector('img')) {
    pic.innerHTML = '<img alt="The camera now" src="' + BASE + '/snapshot/' + encodeURIComponent(g.camera) + '?t=' + Date.now() + '"><div></div>';
  } else if (!g.show) pic.innerHTML = '';
  if (g.show) {
    pic.querySelector('div').innerHTML = here.map((i, n) => '<i style="left:' + i.box[0] * 100 + '%;top:' + i.box[1] * 100
      + '%;width:' + (i.box[2] - i.box[0]) * 100 + '%;height:' + (i.box[3] - i.box[1]) * 100 + '%"><span>' + (n + 1) + '</span></i>').join('');
  }
}

function csIgnShow() { _csIgn.show = !_csIgn.show; _csIgnRender(); }

async function csIgnSet(id, back) {
  const g = _csIgn;
  document.getElementById('cs-error').textContent = '';
  try {
    if (back) await ignAsk('POST', {camera: g.camera, back: id});
    else await ignAsk('DELETE', {camera: g.camera, id});
    if (back) delete g.gone[id]; else g.gone[id] = true;
  } catch (e) { document.getElementById('cs-error').textContent = 'Not saved: ' + e.message; }
  if (g === _csIgn) _csIgnRender();
}

/* 4.7.0 (C40): the feed-lost alert. Saved when it changes, also while the
 * Configuration tab's global recording settings are on (it is not one of them). */
async function _csFeedLoad(camId) {
  const sel = document.getElementById('cs-feed');
  if (!sel) return;
  let d;
  try {
    d = await (await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/feed')).json();
  } catch (e) { return; }
  if (camId !== _csCamId || !d || !d.choices) return;
  sel.innerHTML = d.choices.map(c => '<option value="' + esc(c.value) + '">' + esc(c.label) + '</option>').join('');
  sel.value = d.alert;
  document.getElementById('cs-feed-notify').textContent = d.push
    ? 'Also sent as a push notification to every phone and tablet with the Home Assistant app.'
    : 'To get it on your phone too, turn on Push Notifications under Feed Lost Alert in the Configuration tab.';
}
async function csFeedSave() {
  const camId = _csCamId, sel = document.getElementById('cs-feed');
  if (!camId || !sel) return;
  const err = document.getElementById('cs-error');
  try {
    const r = await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/feed',
                          {method: 'POST', headers: {'Content-Type': 'application/json'},
                           body: JSON.stringify({alert: sel.value})});
    const d = await r.json();
    if (!r.ok) { err.textContent = d.error || 'Could not save'; return; }
    showToast('Feed lost alert saved');
  } catch (e) { err.textContent = 'Could not save: ' + e; }
}

/* 4.0.0 (C32): the engine. Each camera keeps its own choice, also in global mode,
 * where Save is off: there the choice is saved at once. */
let _csGlobal = false;

async function csEngineGlobalSave() {
  const camId = _csCamId;
  if (!camId || !_csGlobal) return;
  const err = document.getElementById('cs-error');
  try {
    const r = await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/motion/settings',
                          {method: 'POST', headers: {'Content-Type': 'application/json'},
                           body: JSON.stringify({engine: document.getElementById('cs-engine').value})});
    const d = await r.json();
    if (!r.ok) { err.textContent = d.error || 'Could not save'; return; }
    showToast('Motion engine saved');
  } catch (e) { err.textContent = 'Could not save: ' + e; }
}

function csEngineShow() {
  const sel = document.getElementById('cs-engine'), help = document.getElementById('cs-engine-help');
  if (!sel || !help) return;
  const objects = sel.value === 'objects';
  help.textContent = objects
    ? 'Sensitivity sets the smallest object that records: more sensitive records smaller objects. '
      + 'An object records once it has moved over 3 pictures; while it records it is followed into '
      + 'other zones. At night a small, solid object that is only brighter or only darker counts as an insect.'
    : 'Sensitivity sets how much of a zone, or of the picture, must change.';
}

function csLevelShow() {
  document.getElementById('cs-level-val').textContent = document.getElementById('cs-level').value;
}

// Puts a slider's mark at a level (lo to 100), or hides it.
function _csMark(mark, level, lo, title) {
  const show = level !== null && level !== undefined && level <= 100;
  mark.style.display = show ? '' : 'none';
  mark.title = show ? title : '';
  if (show) mark.style.left = ((level - lo) / (100 - lo) * 100) + '%';
  return show;
}

function _csPeak(d) {
  const txt  = document.getElementById('cs-peak');
  const zp   = document.getElementById('cs-zone-peaks');
  const mark = document.getElementById('cs-peak-mark');
  const mode = document.getElementById('cs-mode');
  // 2.6.7: night boost. The slider keeps what the user set; at night the
  // camera works at that setting plus the boost.
  mode.textContent = !d.armed ? '' : d.night ? 'Night mode (IR): +' + d.night_boost : 'Day mode';
  mode.classList.toggle('cs-night', !!d.night);
  if (d.night_boost) document.getElementById('cs-boost').textContent = d.night_boost;
  const note = document.getElementById('cs-night-note');
  note.textContent = d.night_note || '';
  note.style.display = d.night_note ? '' : 'none';
  // 4.0.0 (C32, answer 14): judged from still pictures
  const dg = document.getElementById('cs-degraded');
  if (dg) dg.style.display = d.detector === 'snapshots' ? '' : 'none';
  // 3.4.0 (answer 14): with zones, each zone's largest change and the one outside them
  const zoned = _csHasZones();
  const peaks = d.armed ? (zoned ? d.zone_peaks || [] : [{name: null, level: d.peak_level}]) : [];
  const why = p => (p.name === null ? (zoned ? 'Outside zones: ' : '') : p.name + ': ')
    + 'biggest recent movement, records at ' + p.level + ' or higher';
  let shown = 0, seen = 0;
  const put = (el, p, lo) => {
    if (p && p.level !== null && p.level !== undefined) seen++;
    if (_csMark(el, p ? p.level : null, lo, p ? why(p) : '')) shown++;
  };
  const outside = zoned && _csZones.zones_only ? null : peaks.find(p => p.name === null);
  put(mark, outside, 1);
  document.querySelectorAll('[data-cszmark]').forEach(el => {
    const z = _csZones && _csZones.zones[+el.dataset.cszmark];
    put(el, z && peaks.find(p => p.name === z.name), 0);
  });
  const line = zoned ? zp : txt;
  (zoned ? txt : zp).textContent = '';
  line.classList.toggle('cog-key', shown > 0);
  line.textContent = !d.armed ? 'Arm this camera (Record button) to see how strongly movement registers.'
    : shown ? 'Biggest recent movement: records at this mark or higher'
    : seen ? 'Recent movement was too small to record, even at 100.'
    : 'No movement seen yet. Walk past the camera to test.';
}

async function saveCamSettings() {
  const camId = _csCamId;
  if (!camId) return;
  const engSel = document.getElementById('cs-engine');
  const engine = engSel ? engSel.value : 'classic';
  const body = {
    level:    parseInt(document.getElementById('cs-level').value, 10),
    cooldown: parseInt(document.getElementById('cs-cooldown').value, 10),
    tail:     parseInt(document.getElementById('cs-tail').value, 10),
    clip:     document.getElementById('cs-clip').value,
    path:     document.getElementById('cs-path').value.trim(),
    engine,
  };
  const err = document.getElementById('cs-error');
  try {
    const r = await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/motion/settings',
                          {method: 'POST', headers: {'Content-Type': 'application/json'},
                           body: JSON.stringify(body)});
    const d = await r.json();
    if (!r.ok) { err.textContent = d.error || 'Could not save'; return; }
    if (!(await _csZonesSave(camId))) return;      // 3.4.0
  } catch (e) { err.textContent = 'Could not save: ' + e; return; }
  closeCamSettings();
  showToast('Settings saved');
}

/* ── 3.4.0 (C17): the camera's zones in its settings (answers 5, 14, 21) ── */
let _csZones = null;   // {zones, zones_only, changed} as loaded for this panel

function _csZonesFill(d, off) {
  _csZones = {zones: (d.zones || []).map(z => ({name: z.name, points: z.points, level: z.level,
                                                closed: !!z.closed})),
              zones_only: !!d.zones_only, changed: false};
  const box = document.getElementById('cs-zones');
  box.innerHTML = _csZones.zones.length ? _csZones.zones.map((z, i) => {
    const name = esc(z.name) + (z.closed ? '' : ' (open)');
    return '<div class="cog-r cog-lk"><span title="' + name + '">' + name + '</span><div class="cog-sl">'
      + '<input type="range" min="0" max="100" value="' + z.level + '"' + (off ? ' disabled' : '')
      + ' aria-label="' + name + '" oninput="csZoneLevel(' + i + ',this.value)">'
      + '<div class="cog-track"><div class="cs-peak-mark" data-cszmark="' + i + '" style="display:none"></div></div></div>'
      + '<span class="cs-val" data-cszlev="' + i + '">' + (z.level ? z.level : 'Off') + '</span></div>';
  }).join('') : '<div class="cs-help">No zones</div>';
  document.getElementById('cs-zones-edit').textContent = _csZones.zones.length ? 'Edit zones' : 'Add zones';
  // Requirement 12: the switch shows once the camera has a zone
  document.getElementById('cs-zones-only-row').style.display = _csHasZones() ? '' : 'none';
  const only = document.getElementById('cs-zones-only');
  only.checked = _csZones.zones_only;
  only.disabled = off;
  _csLevelRow();
}

// A camera is judged by zones once one of them is closed (anycam_zones.has_zones).
function _csHasZones() {
  return !_csTurns && !!_csZones && _csZones.zones.some(z => z.closed);
}

// 5.0.0-rc9 (C49): the camera's own sensitivity counts outside the zones; with
// detection in zones only there is nothing left for it to set.
function _csLevelRow() {
  const zoned = _csHasZones();
  document.getElementById('cs-level-name').textContent = zoned ? 'Outside zones' : 'Sensitivity';
  document.getElementById('cs-level-row').style.display = zoned && _csZones.zones_only ? 'none' : '';
}

function csZoneLevel(i, v) {
  if (!_csZones || !_csZones.zones[i]) return;
  _csZones.zones[i].level = parseInt(v, 10) || 0;
  _csZones.changed = true;
  const lab = document.querySelector('[data-cszlev="' + i + '"]');
  if (lab) lab.textContent = _csZones.zones[i].level ? _csZones.zones[i].level : 'Off';
}

function csZonesOnly() {
  if (!_csZones) return;
  _csZones.zones_only = document.getElementById('cs-zones-only').checked;
  _csZones.changed = true;
  _csLevelRow();
}

async function _csZonesSave(camId) {
  if (!_csZones || !_csZones.changed) return true;
  const r = await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/motion/zones', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({zones: _csZones.zones, zones_only: _csZones.zones_only})});
  if (r.ok) return true;
  const d = await r.json().catch(() => ({}));
  document.getElementById('cs-error').textContent = d.error || 'Could not save the zones';
  return false;
}

// Answer 21: "Edit zones" opens Enhanced View directly in zone editing.
async function csEditZones() {
  const camId = _csCamId;
  if (!camId) return;
  closeCamSettings();
  await openFocus(camId);
  if (_focusCamId === camId) zoneEditOpen();
}

/* ── 3.6.0 (C14): recording upload ──────────────────────────────────────
 * One form for the global destination (Storage tab) and for one camera
 * (its settings). The password is never sent back to the page: an empty
 * password field keeps the saved one.
 */
let _upCam = null;          // the camera the form is for; null = global
let _upData = null;         // the last answer from /api/upload/settings
const UP_PORTS = {sftp: 22, ftps: 21, ftp: 21};

function _upURL(path) {
  return BASE + path + (_upCam ? '?camera_id=' + encodeURIComponent(_upCam) : '');
}

async function openUpload(camId) {
  _upCam = camId || null;
  if (_csCamId) closeCamSettings();
  const cam = _upCam && cameras.find(c => c.id === _upCam);
  // 3.7.0-rc2.0 (C24): the page calls it Remote Storage
  document.getElementById('up-title').textContent = _upCam
    ? 'Remote Storage — ' + (cam ? displayName(cam) : _upCam) : 'Remote Storage: global destination';
  document.getElementById('up-error').textContent = '';
  document.getElementById('up-status').textContent = '';
  document.getElementById('upload-modal').classList.add('open');
  try { _upData = await (await fetch(_upURL('/api/upload/settings'))).json(); }
  catch (e) { document.getElementById('up-error').textContent = 'Could not load: ' + e; return; }
  _upFill();
}

/* ── 3.8.3 (C27): save and restore the motion and zone settings ───────────
 * The add-on keeps a copy after every change; the Save button downloads one.
 * Restore names a folder, never a file: the add-on finds each camera's newest
 * copy. A folder on this device is read here and its copies sent along.
 */
const RS_SEND_MAX = 20;            // copies sent from this device, newest first
const RS_SEND_CHARS = 900000;      // under the add-on's 1 MB request limit
let _rsFound = null;               // the last list, {cameras: [...]}
let _rsSource = null;              // the request body that found it

// B96: AnyCam's own log, up to 7 days, as one file
function downloadLog() {
  const a = document.createElement('a');
  a.href = BASE + '/api/logfile';
  a.download = '';
  a.click();
}

// B96: the Diagnostics switch: DEBUG lines for 24 h, without a restart
let _diag = null;
function _diagRender() {
  const b = document.getElementById('diag-btn');
  if (!b || !_diag) return;
  if (_diag.config_on) {
    b.textContent = '\u{1F527} Diagnostics: on (Configuration tab)';
    b.disabled = true;
    b.title = "Log Debug is on in the add-on's Configuration tab";
    return;
  }
  b.disabled = false;
  if (_diag.until) {
    const t = new Date(_diag.until * 1000);
    b.textContent = '\u{1F527} Diagnostics: on until '
                  + t.toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'});
    b.title = 'Click to turn the detailed DEBUG lines off now';
  } else {
    b.textContent = '\u{1F527} Diagnostics: off';
    b.title = 'Click to log detailed DEBUG lines for ' + (_diag.hours || 24) + ' hours';
  }
}
async function loadDiag() {
  try {
    _diag = await (await fetch(BASE + '/api/diagnostics')).json();
  } catch (e) { return; }
  _diagRender();
}
async function toggleDiag() {
  if (!_diag || _diag.config_on) return;
  try {
    const r = await fetch(BASE + '/api/diagnostics', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({on: !_diag.until})});
    _diag = await r.json();
  } catch (e) { return; }
  _diagRender();
}

function downloadMotionCopy() {
  const a = document.createElement('a');
  a.href = BASE + '/api/motion/copy';
  a.download = '';
  a.click();
}

function _rsCanPickFolder() {
  return 'webkitdirectory' in document.createElement('input');
}

function openRestore() {
  const dev = document.getElementById('rs-device-opt');
  dev.textContent = _rsCanPickFolder() ? 'A folder on this device' : 'A folder on this device (not in this browser)';
  document.getElementById('rs-source').value = 'default';
  document.getElementById('restore-modal').classList.add('open');
  rsSourceShow();
  rsFind();
}

function closeRestore() {
  document.getElementById('restore-modal').classList.remove('open');
  _rsFound = _rsSource = null;
}

function rsSourceShow() {
  const src = document.getElementById('rs-source').value;
  const canPick = _rsCanPickFolder();
  document.getElementById('rs-pi-row').style.display = src === 'pi' ? '' : 'none';
  document.getElementById('rs-device-row').style.display = src === 'device' && canPick ? '' : 'none';
  document.getElementById('rs-device-note').style.display = src === 'device' && !canPick ? '' : 'none';
  document.getElementById('rs-find').style.display = src === 'device' ? 'none' : '';
  _rsShow(null);
}

// The copies in the picked folder, newest first, as {name, text}.
async function _rsDeviceCopies(files) {
  const picked = [...files].filter(f => /^anycam-motion-.*\.json$/.test(f.name))
    .sort((a, b) => (a.name < b.name ? 1 : a.name > b.name ? -1 : 0)).slice(0, RS_SEND_MAX);
  const out = [];
  let chars = 0;
  for (const f of picked) {
    const text = await f.text();
    if (chars + text.length > RS_SEND_CHARS) break;
    chars += text.length;
    out.push({name: f.name, text});
  }
  return out;
}

async function rsFind() {
  const src = document.getElementById('rs-source').value;
  const err = document.getElementById('rs-error');
  err.textContent = '';
  const body = {source: src};
  if (src === 'pi') {
    body.folder = document.getElementById('rs-pi').value.trim();
    if (!body.folder) { _rsShow(null); return; }
  } else if (src === 'device') {
    const files = document.getElementById('rs-device').files || [];
    if (!files.length) { _rsShow(null); return; }
    body.copies = await _rsDeviceCopies(files);
  }
  document.getElementById('rs-where').textContent = 'Looking…';
  try {
    const r = await fetch(BASE + '/api/motion/restore', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
    _rsSource = body;
    _rsShow(d);
  } catch (e) {
    _rsShow(null);
    err.textContent = 'Could not look there: ' + (e.message || e);
  }
}

function _rsWhen(iso) {
  return iso ? iso.replace('T', ' ') : '';
}

function _rsShow(d) {
  _rsFound = d;
  const list = document.getElementById('rs-list');
  const where = document.getElementById('rs-where');
  if (!d) {
    list.innerHTML = '';
    where.textContent = '';
    document.getElementById('rs-apply').disabled = true;
    return;
  }
  const n = d.cameras.filter(c => c.found).length;
  where.textContent = d.copies + (d.copies === 1 ? ' copy' : ' copies') + ' in ' + d.where
    + ': saved settings for ' + n + ' of ' + d.cameras.length + ' camera(s).';
  list.innerHTML = d.cameras.map(c => {
    if (!c.found) {
      return '<label class="rs-row rs-none"><input type="checkbox" disabled>'
        + '<span class="rs-text">' + esc(c.name) + '<span class="rs-when">no saved settings</span></span></label>';
    }
    const what = [c.custom ? 'settings' : 'default settings',
                  c.zones ? c.zones + (c.zones === 1 ? ' zone' : ' zones') : 'no zones',
                  c.armed ? 'armed' : 'not armed'].join(' · ');
    return '<label class="rs-row"><input type="checkbox" data-id="' + esc(c.id) + '" checked onchange="rsCount()">'
      + '<span class="rs-text">' + esc(c.name)
      + '<span class="rs-when">saved ' + esc(_rsWhen(c.saved)) + ' · ' + what + '</span>'
      + (c.by === 'mac' ? '<span class="rs-when">found by MAC address: the camera\'s address changed</span>' : '')
      + (c.aspect_changed ? '<span class="rs-warn">The picture shape changed since then: check the zones after the restore.</span>' : '')
      + '</span></label>';
  }).join('');
  rsCount();
}

function _rsChosen() {
  return [...document.querySelectorAll('#rs-list input[data-id]:checked')].map(i => i.dataset.id);
}

function rsCount() {
  const k = _rsChosen().length;
  const b = document.getElementById('rs-apply');
  b.disabled = !k;
  b.textContent = k ? 'Restore ' + k + (k === 1 ? ' camera' : ' cameras') : 'Restore';
}

function rsAll(on) {
  document.querySelectorAll('#rs-list input[data-id]').forEach(i => { i.checked = on; });
  rsCount();
}

async function rsApply() {
  const ids = _rsChosen();
  if (!ids.length || !_rsSource) return;
  const err = document.getElementById('rs-error');
  err.textContent = '';
  document.getElementById('rs-apply').disabled = true;
  try {
    const r = await fetch(BASE + '/api/motion/restore', {method: 'POST',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({..._rsSource, apply: ids})});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
    const bad = Object.keys(d.problems || {}).length;
    showToast('Restored ' + d.restored.length + (d.restored.length === 1 ? ' camera' : ' cameras')
      + (bad ? ' (' + bad + ' with problems: see the log)' : ''), !!bad);
    closeRestore();
    loadCameras();
  } catch (e) {
    err.textContent = 'Restore failed: ' + (e.message || e);
    rsCount();
  }
}

function closeUpload() {
  _upCam = null;
  document.getElementById('upload-modal').classList.remove('open');
}

function _upFill() {
  const d = _upData || {};
  const camEntry = d.camera;
  const t = camEntry ? (camEntry.target || null) : d.global;
  document.getElementById('up-mode-row').style.display = camEntry ? '' : 'none';
  document.getElementById('up-remove').style.display = (!camEntry && d.global) ? '' : 'none';
  if (camEntry) document.getElementById('up-mode').value = camEntry.mode || 'global';
  document.getElementById('up-proto').value = (t && t.protocol) || 'sftp';
  document.getElementById('up-host').value  = (t && t.host) || '';
  document.getElementById('up-port').value  = (t && t.port) || UP_PORTS[(t && t.protocol) || 'sftp'];
  document.getElementById('up-user').value  = (t && t.username) || '';
  document.getElementById('up-pass').value  = '';
  document.getElementById('up-pass').placeholder = (t && t.has_password) ? 'saved; type to change' : '';
  document.getElementById('up-path').value  = (t && t.path) || '/anycam';
  document.getElementById('up-delete').checked = !t || t.delete_local !== false;
  const g = d.global;
  document.getElementById('up-global-note').textContent = g
    ? 'Global destination: ' + g.protocol.toUpperCase() + ' ' + g.host + g.path
    : 'No global destination is set (Storage tab, Remote Storage).';
  const st = d.status || {};
  document.getElementById('up-status').textContent = (d.queue ? d.queue + ' recording(s) waiting to upload. ' : '')
    + (st.last_error ? 'Last error: ' + st.last_error : '');
  upModeShow();
}

function upModeShow() {
  const own = !_upCam || document.getElementById('up-mode').value === 'own';
  document.getElementById('up-fields').style.display = own ? '' : 'none';
  document.getElementById('up-global-note').style.display = (_upCam && !own) ? '' : 'none';
  upProtoPort(false);
}

function upProtoPort(setPort) {
  const p = document.getElementById('up-proto').value;
  if (setPort !== false) document.getElementById('up-port').value = UP_PORTS[p];
  document.getElementById('up-ftp-warn').style.display = p === 'ftp' ? '' : 'none';
}

function _upTarget() {
  return {protocol: document.getElementById('up-proto').value,
          host: document.getElementById('up-host').value.trim(),
          port: parseInt(document.getElementById('up-port').value, 10),
          username: document.getElementById('up-user').value.trim(),
          password: document.getElementById('up-pass').value,
          path: document.getElementById('up-path').value.trim(),
          delete_local: document.getElementById('up-delete').checked};
}

async function _upPost(path, body) {
  const r = await fetch(_upURL(path), {method: 'POST', headers: {'Content-Type': 'application/json'},
                                       body: JSON.stringify(body)});
  return [r.ok, await r.json().catch(() => ({}))];
}

async function saveUpload() {
  const err = document.getElementById('up-error');
  const body = _upCam ? {mode: document.getElementById('up-mode').value, target: _upTarget()} : _upTarget();
  try {
    const [ok, d] = await _upPost('/api/upload/settings', body);
    if (!ok) { err.textContent = d.error || 'Could not save'; return false; }
    _upData = d;
  } catch (e) { err.textContent = 'Could not save: ' + e; return false; }
  closeUpload();
  showToast('Remote Storage settings saved');
  return true;
}

async function removeUpload() {
  try {
    const [ok, d] = await _upPost('/api/upload/settings', {off: true});
    if (!ok) { document.getElementById('up-error').textContent = d.error || 'Could not remove'; return; }
  } catch (e) { return; }
  closeUpload();
  showToast('Global Remote Storage destination removed');
}

// Save first, so the test uses what is on the form.
async function testUpload() {
  const st = document.getElementById('up-status'), err = document.getElementById('up-error');
  err.textContent = '';
  const body = _upCam ? {mode: document.getElementById('up-mode').value, target: _upTarget()} : _upTarget();
  const [ok, d] = await _upPost('/api/upload/settings', body).catch(e => [false, {error: String(e)}]);
  if (!ok) { err.textContent = d.error || 'Could not save'; return; }
  _upData = d;
  document.getElementById('up-pass').value = '';
  document.getElementById('up-pass').placeholder = 'saved; type to change';
  st.textContent = 'Testing…';
  const [, t] = await _upPost('/api/upload/test', {}).catch(e => [false, {ok: false, error: String(e)}]);
  st.textContent = t.ok ? 'Test file uploaded: ' + t.remote : '';
  if (!t.ok) err.textContent = 'Test failed: ' + (t.error || 'no answer');
}

// 5.0.0-rc9 (C49): Defaults asks first; it also sets the feed lost alert back.
function csResetAsk(show) {
  const box = document.getElementById('cs-ask-modal');
  if (show && _csCamId) {
    const cam = cameras.find(c => c.id === _csCamId);
    document.getElementById('cs-ask-text').textContent = (cam ? displayName(cam) : _csCamId)
      + ": the motion engine, sensitivity, recording settings and feed lost alert go back to their defaults. "
      + 'The zones stay as they are.';
    box.classList.add('open');
    document.getElementById('cs-ask-no').focus();
  } else {
    box.classList.remove('open');
  }
}

async function resetCamSettings() {
  csResetAsk(false);
  const camId = _csCamId;
  if (!camId) return;
  const err = document.getElementById('cs-error');
  const url = BASE + '/api/cameras/' + encodeURIComponent(camId);
  try {
    const r = await fetch(url + '/motion/settings', {method: 'DELETE'});
    const d = await r.json();
    if (!r.ok) { err.textContent = d.error || 'Could not reset'; return; }
    if (camId === _csCamId) { _csFill(d); _csPeak(d); }
    const f = await fetch(url + '/feed', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                          body: JSON.stringify({alert: 'global'})});
    if (!f.ok) { err.textContent = 'Could not reset the feed lost alert'; return; }
    await _csFeedLoad(camId);
  } catch (e) { err.textContent = 'Could not reset: ' + e; return; }
  showToast('Settings are back to their defaults');
}

/* ── go2rtc live view (2.6.3, Tier 2) ──────────────────────────────────────
 * Enhanced View plays through the bundled
 * go2rtc: WebRTC or MSE, passed through with no decode on the Pi; an
 * MJPEG camera as pictures (4.6.0). Basic quality (_startFocusBasic, the
 * card's pictures) is the fallback.
 *
 * AnyCamVideo subclasses go2rtc's VideoRTC, the extension pattern go2rtc
 * documents in www/video-stream.js; www/video-rtc.js itself is vendored
 * unmodified. VideoRTC runs MSE and WebRTC in parallel, plays MSE first,
 * and switches to WebRTC only when WebRTC wins its codec comparison.
 *
 * VideoRTC never gives up: on a dead socket it reconnects every 15 s,
 * forever. That is right once a stream has played. Before that it is
 * wrong — an unplayable codec, or a proxy that kills the socket, would
 * look exactly like the freeze-and-resume symptom this work exists to
 * remove. So until the first frame this code decides, and falls back to
 * Basic quality after GO2RTC_FIRST_FRAME_MS with no video, after two
 * unexpected socket closes, or once every attempted mode has errored.
 * After the first frame it never falls back on its own.
 *
 * 2.6.5: 30 s, up from 12 s. A player cannot draw until the stream's first
 * keyframe. An H.264 camera with keyframes far apart took 19 to 28 s to its
 * first frame on every connection in the 2026-09-29 log, so 12 s always
 * failed there.
 *
 * 3.7.2 (B40): 15 s. That camera was the Oak-D add-on, whose encoder set
 * no keyframe interval. A camera on normal settings sends a keyframe every
 * 1 to 2 s; Hikvision's H.264+/H.265+ every 8 to 12 s. 15 s covers those
 * plus the connection. A timeout names the camera settings to change
 * (SMART_CODEC_HELP), on screen and in the add-on log.
 */
const GO2RTC_FIRST_FRAME_MS = 15000;

// 3.7.3 (B41): has the browser decoded a picture? The size alone is not
// enough: MSE gives it before any frame decodes (the Oak-D card in LibreWolf:
// width 1280, readyState 1, 0 frames, black for good), and Firefox fires
// 'playing' with no frame (Enhanced View: "Live (MSE): … · 0 fps").
function _videoHasFrame(v) {
  if (v && v.anycamJpeg) return v.anycamJpeg.frames > 0;   // 4.6.0 (C21): MJPEG pictures
  if (!v || !(v.videoWidth > 0)) return false;
  const q = (typeof v.getVideoPlaybackQuality === 'function') ? v.getVideoPlaybackQuality() : null;
  const frames = q ? q.totalVideoFrames : (v.webkitDecodedFrameCount || 0);
  return frames > 0 || v.readyState >= 2;
}
const SMART_CODEC_HELP = 'If this camera uses H.264+, H.265+ or Smart Codec, turn it off, '
                       + 'or set its I-frame interval equal to its frame rate.';
// 4.2.0 (B83): why no video came, so the advice names the right place. The
// codec advice only when video arrived without heavy loss. Before, a network
// that lost a quarter of its packets was blamed on the camera (2026-10-24).
const NETWORK_HELP = 'The network between this device and the add-on is slow or losing data.';
// 4.3.1 (B97): go2rtc sent no answer, so it had no video from the camera yet.
const CAMERA_BUSY_HELP = 'The camera did not answer the add-on in time. It may be busy with another '
                       + 'connection, or limit how often it is opened.';
const NO_VIDEO_HELP = 'Either the network between this device and the add-on is slow or losing data, '
                    + 'or the camera sends full pictures too rarely. ' + SMART_CODEC_HELP;
async function _noVideoCause(el) {
  // 4.3.1 (B97): no answer from go2rtc: the camera, not the network
  try { if (el && el.pc && el.pc.remoteDescription === null) return 'the camera did not answer'; } catch (e) {}
  let rtp = null;
  try {
    if (el && el.pc && typeof el.pc.getStats === 'function')
      (await el.pc.getStats()).forEach(r => {
        if (r.type === 'inbound-rtp' && (r.kind || r.mediaType) === 'video') rtp = r;
      });
  } catch (e) {}
  if (rtp && (rtp.packetsReceived || 0) > 0) {
    const got = rtp.packetsReceived, lost = Math.max(0, rtp.packetsLost || 0);
    const share = lost / (got + lost);
    return share >= QUALITY_LOSS ? Math.round(share * 100) + '% of packets lost'
                                   : 'video arrived, no picture';
  }
  try { if (el && el.video && el.video.buffered.length) return 'video arrived, no picture'; } catch (e) {}
  return 'no video arrived';
}
function _noVideoHelp(reason) {
  if (/no picture\)$/.test(reason)) return SMART_CODEC_HELP;
  if (/packets lost\)$/.test(reason)) return NETWORK_HELP;
  if (/did not answer\)$/.test(reason)) return CAMERA_BUSY_HELP;
  return NO_VIDEO_HELP;
}

// 3.7.5-rc1.0 (B47, general): the browser could not read the camera's
// stream description (Chrome: "Invalid video decoder config", "Unrecognized
// video codec profile", "stream parsing failed"). The add-on then passes
// that camera through an ffmpeg copy, which rebuilds the description, and
// live view tries again once. Any brand; the add-on keeps the choice.
const DESCRIPTION_ERROR_RE = /decoder config|codec profile|parsing failed|append_failed|could not parse|demuxer_error/i;
async function _liveRepair(camId, reason) {
  try {
    const r = await fetch(BASE + '/api/live_repair', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({camera_id: camId, reason})});
    const d = await r.json();
    return !!(d && d.switched);
  } catch (e) { return false; }
}

// 3.7.2 (B40): tell the add-on log when live view gives up.
function _liveFailReport(camId, where, reason) {
  try {
    fetch(BASE + '/api/live_fail', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({camera_id: camId, where, reason})})
      .catch(() => {});
  } catch (e) {}
}
// 3.8.2 (B62): why WebRTC did or did not connect, for the add-on log: the
// outcome, the network routes (ICE candidates) each side offered, and how the
// pairs of them fared. One report per camera, place and outcome per page load.
const WEBRTC_DIAG_MS = 10000;
const _liveDiagSent = new Set();
function _webrtcDiagSummary(stats, outcome, ms) {
  const cand = {}, local = [], remote = [], pairs = {};
  let selected = '';
  const fmt = c => !c ? '?' : (c.candidateType || '?') + '/' + (c.protocol || '?') + ' '
    + (c.address || c.ip || '?') + (c.port ? ':' + c.port : '') + (c.networkType ? ' ' + c.networkType : '');
  stats.forEach(r => { if (r.type === 'local-candidate' || r.type === 'remote-candidate') cand[r.id] = r; });
  stats.forEach(r => {
    if (r.type === 'local-candidate') local.push(fmt(r));
    else if (r.type === 'remote-candidate') remote.push(fmt(r));
    else if (r.type === 'candidate-pair') {
      pairs[r.state] = (pairs[r.state] || 0) + 1;
      if (r.nominated && r.state === 'succeeded')
        selected = fmt(cand[r.localCandidateId]) + ' -> ' + fmt(cand[r.remoteCandidateId]);
    }
  });
  return {outcome: String(outcome), ms: Math.round(ms), local: local.slice(0, 12),
          remote: remote.slice(0, 12), pairs, selected};
}
// 3.9.0 (B62): how the video plays, PLAY_DIAG_MS after it starts: pictures
// decoded and dropped, freezes, lost packets, size and rate. The phone froze
// with WebRTC connected in 0.3 s (2026-10-24), and the log had no playback
// numbers. At most one report per camera and place every PLAY_DIAG_EVERY_MS.
const PLAY_DIAG_MS = 20000;
const PLAY_DIAG_EVERY_MS = 5 * 60 * 1000;
const _playDiagSent = new Map();
function _playbackSummary(stats, video, ms) {
  const sec = Math.max(ms / 1000, 0.001);
  let rtp = null;
  if (stats) stats.forEach(r => { if (r.type === 'inbound-rtp' && (r.kind || r.mediaType) === 'video') rtp = r; });
  const n = x => (typeof x === 'number' && isFinite(x)) ? x : null;
  if (rtp) {
    return {kind: 'playback', mode: 'WebRTC', seconds: Math.round(sec),
            width: n(rtp.frameWidth), height: n(rtp.frameHeight), fps: n(rtp.framesPerSecond),
            received: n(rtp.framesReceived), decoded: n(rtp.framesDecoded), dropped: n(rtp.framesDropped),
            freezes: n(rtp.freezeCount), freeze_s: n(rtp.totalFreezesDuration),
            packets: n(rtp.packetsReceived), lost: n(rtp.packetsLost),
            jitter_ms: rtp.jitter != null ? Math.round(rtp.jitter * 1000) : null,
            kbps: rtp.bytesReceived != null ? Math.round(rtp.bytesReceived * 8 / sec / 1000) : null};
  }
  const q = video && typeof video.getVideoPlaybackQuality === 'function' ? video.getVideoPlaybackQuality() : null;
  let behind = null;
  try { if (video && video.buffered.length) behind = video.buffered.end(video.buffered.length - 1) - video.currentTime; } catch (e) {}
  return {kind: 'playback', mode: 'MSE', seconds: Math.round(sec),
          width: video ? n(video.videoWidth) : null, height: video ? n(video.videoHeight) : null,
          decoded: q ? n(q.totalVideoFrames) : null, dropped: q ? n(q.droppedVideoFrames) : null,
          behind_s: behind != null ? Math.round(behind * 10) / 10 : null};
}
/* 4.5.0 (C37): automatic quality, per camera, on this device.
 * The camera's own streams are the levels, best first: High, Medium, Low.
 * Enhanced View starts on the best one this browser plays. Once a second
 * it judges the video; a second is poor when no new picture came (from a
 * camera that sends 3 or more a second), the rate fell under 40% of its
 * usual, 5% of the packets were lost, WebRTC froze, a quarter of the
 * pictures were dropped, the player was reconnecting, or MSE fell behind
 * and jumped. QUALITY_DOWN_POOR poor seconds in QUALITY_WINDOW_S step down
 * one level, so a short drop-out changes nothing. After QUALITY_UP_AFTER_S
 * with at most QUALITY_UP_POOR poor seconds it tries the level above; when
 * that level fails again within QUALITY_HOLD_S, the wait doubles, up to
 * QUALITY_UP_MAX_S. The Quality menu picks a level by hand, per camera,
 * kept in this browser. No decoding on the Pi: each level is a camera
 * stream passed through go2rtc. Replaces 4.1.2's Live menu (C35, C36); the
 * player still uses MSE by itself when WebRTC cannot connect.
 */
const QUALITY_KEY = 'anycam-quality';
const QUALITY_WINDOW_S = 15;
const QUALITY_DOWN_POOR = 10;
const QUALITY_UP_AFTER_S = 60;
const QUALITY_UP_POOR = 2;
const QUALITY_UP_MAX_S = 600;
const QUALITY_HOLD_S = 600;
const QUALITY_REMEMBER_MS = 10 * 60 * 1000;   // a new open starts where the last one ended
const QUALITY_LOSS = 0.05;          // lost / (received + lost) packets in one second
const QUALITY_DROPPED = 0.25;       // dropped / decoded pictures in one second
const QUALITY_SLOW = 0.4;           // under this share of the usual rate
const QUALITY_MIN_FPS = 3;          // a slower camera is not judged by its rate
const LIVE_BEHIND_MAX_S = 2.0;      // MSE: further behind than this jumps to live
const LIVE_MODE = 'webrtc,mse';
// 4.6.1 (B112): with no known codec, MJPEG as the player's own last try
function _liveModeFor(codec) {
  return String(codec || '').trim() ? LIVE_MODE : LIVE_MODE + ',mjpeg';
}     // VideoRTC: WebRTC, MSE when WebRTC cannot connect
// 4.6.0 (C21): plain words; the owner found "Basic quality, converted" meaningless
const SNAPSHOT_NOTE = " Showing the add-on's snapshots of this camera instead.";
// 4.7.2 (B117): added when Enhanced View keeps trying (_liveAgainStart)
const LIVE_AGAIN_NOTE = ' Live video comes back by itself as soon as it can.';
const _qualityMemo = {};            // camId -> {pos, wait, at}: this page's last automatic level

function _qualityChoices() {
  try {
    const o = JSON.parse(localStorage.getItem(QUALITY_KEY) || '{}');
    return (o && typeof o === 'object') ? o : {};
  } catch (e) { return {}; }
}
// 'auto', or the profile index chosen by hand on this device
function qualityChoice(camId) {
  const v = _qualityChoices()[camId];
  return (Number.isInteger(v) && v >= 0) ? v : 'auto';
}
function _qualityStore(camId, v) {
  try {
    const o = _qualityChoices();
    if (v === 'auto') delete o[camId]; else o[camId] = v;
    localStorage.setItem(QUALITY_KEY, JSON.stringify(o));
  } catch (e) {}
}
function _qualityPlayable(lv) {
  const c = String((lv && lv.codec) || '').toLowerCase();
  return !(_isH265(c) && !_browserPlaysH265());
}
// The levels this browser plays, best first, with their names.
function _qualityLevels(levels) {
  const ok = (Array.isArray(levels) ? levels : []).filter(_qualityPlayable);
  const n = ok.length;
  return ok.map((lv, i) => Object.assign({}, lv, {
    name: n === 1 ? 'Full' : i === 0 ? 'High' : i === n - 1 ? 'Low'
        : (n === 3 ? 'Medium' : 'Medium ' + i),
  }));
}
function _qualityLabel(lv) {
  if (!lv) return '';
  return lv.name + (lv.width && lv.height ? ' · ' + lv.width + 'x' + lv.height : '');
}
function _qualityState(levels, pos, wait) {
  return {levels, pos, wait: wait || QUALITY_UP_AFTER_S, skip: {}, back: null, upHeld: null,
          poor: [], why: [], ref: 0, dropped: null, total: null, jumps: 0, net: '', rtp: null};
}
// The level the automatic choice moves to now, or -1 to stay.
function _qualityStep(q) {
  const sum = n => q.poor.slice(-n).reduce((a, b) => a + b, 0);
  const free = p => p >= 0 && p < q.levels.length && !q.skip[p];
  if (q.poor.length >= QUALITY_WINDOW_S && sum(QUALITY_WINDOW_S) >= QUALITY_DOWN_POOR) {
    for (let p = q.pos + 1; p < q.levels.length; p++) if (free(p)) return p;
    return -1;
  }
  if (q.poor.length >= q.wait && sum(q.wait) <= QUALITY_UP_POOR) {
    for (let p = q.pos - 1; p >= 0; p--) if (free(p)) return p;
  }
  return -1;
}
// What made the last QUALITY_WINDOW_S seconds poor, for the log.
function _qualityWhy(q) {
  const n = {};
  q.why.slice(-QUALITY_WINDOW_S).forEach(w => w.forEach(k => { n[k] = (n[k] || 0) + 1; }));
  const poor = q.poor.slice(-QUALITY_WINDOW_S).reduce((a, b) => a + b, 0);
  return poor + ' of the last ' + QUALITY_WINDOW_S + ' s were poor ('
       + (Object.keys(n).map(k => k + ' ' + n[k] + ' s').join(', ') || 'no cause') + ')';
}
// WebRTC: lost packets and freezes since the last read, for the next second.
function _qualityNet(g) {
  const el = g.el, q = g.q;
  if (g.mode !== 'WebRTC' || !el.pc || typeof el.pc.getStats !== 'function') return;
  el.pc.getStats().then(st => {
    let r = null;
    st.forEach(x => { if (x.type === 'inbound-rtp' && (x.kind || x.mediaType) === 'video') r = x; });
    if (!r || _go2rtc !== g) return;
    const got = r.packetsReceived || 0, lost = Math.max(0, r.packetsLost || 0), fr = r.freezeCount || 0;
    if (q.rtp) {
      const dg = got - q.rtp.got, dl = lost - q.rtp.lost;
      if (dg + dl > 0 && dl / (dg + dl) >= QUALITY_LOSS) q.net = 'lost packets';
      else if (fr > q.rtp.fr) q.net = 'froze';
    }
    q.rtp = {got, lost, fr};
  }).catch(() => {});
}
// Once a second, from _go2rtcStats: judge the second, then maybe move.
function _qualitySample(g) {
  const q = g.q;
  if (!q || !g.played || document.hidden) return;
  const v = g.el.video;
  const why = [];
  if (g.mode === 'reconnecting') why.push('reconnecting');
  if (g.fps !== null) {
    q.ref = Math.max(q.ref * 0.995, g.fps);
    if (q.ref >= QUALITY_MIN_FPS && g.fps === 0) why.push('no new picture');
    else if (q.ref >= QUALITY_MIN_FPS && g.fps < q.ref * QUALITY_SLOW) why.push('slow');
  }
  const pq = (v && typeof v.getVideoPlaybackQuality === 'function') ? v.getVideoPlaybackQuality() : null;
  if (pq) {
    if (q.total !== null) {
      const dd = pq.droppedVideoFrames - q.dropped, td = pq.totalVideoFrames - q.total;
      if (td > 0 && dd >= 0 && dd / td >= QUALITY_DROPPED) why.push('dropped pictures');
    }
    q.dropped = pq.droppedVideoFrames;
    q.total = pq.totalVideoFrames;
  }
  const jumps = g.el._edgeJumps || 0;
  if (jumps > q.jumps) why.push('fell behind');
  q.jumps = jumps;
  if (q.net) why.push(q.net);
  q.net = '';
  q.poor.push(why.length ? 1 : 0);
  q.why.push(why);
  if (q.poor.length > QUALITY_UP_MAX_S) { q.poor.shift(); q.why.shift(); }
  if (q.upHeld !== null && ++q.upHeld >= QUALITY_HOLD_S) { q.wait = QUALITY_UP_AFTER_S; q.upHeld = null; }
  _qualityNet(g);
  if (qualityChoice(g.camId) !== 'auto' || g.switching) return;
  const to = _qualityStep(q);
  if (to < 0) return;
  if (to > q.pos) {
    // A level reached by stepping up that fails again soon: wait longer next time.
    if (q.upHeld !== null) q.wait = Math.min(q.wait * 2, QUALITY_UP_MAX_S);
    _qualityGo(g, to, true, _qualityWhy(q), false);
  } else {
    _qualityGo(g, to, true, 'steady for ' + q.wait + ' s, trying the better stream', true);
  }
}
function _qualityReport(camId, from, to, auto, why) {
  try {
    fetch(BASE + '/api/live_diag', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({camera_id: camId, where: 'enhanced view',
                            diag: {kind: 'quality', from: from ? _qualityLabel(from) : '',
                                   to: _qualityLabel(to), auto: !!auto, why: String(why || '')}})})
      .catch(() => {});
  } catch (e) {}
}
// Move Enhanced View to another level: a new player on that stream, with
// the last picture shown until the new stream's first one.
async function _qualityGo(g, pos, auto, why, up) {
  const q = g.q, lv = q && q.levels[pos];
  if (!lv || g.switching) return;
  g.switching = true;
  const info = await _go2rtcStreamInfo(g.camId, lv.profile);
  g.switching = false;
  if (_go2rtc !== g || g.session !== _focusSession) return;
  if (!info || !info.ok) {
    q.skip[pos] = true;
    console.info('[AnyCam] quality ' + _qualityLabel(lv) + ' not available for ' + g.camId + ': '
                 + ((info && info.reason) || 'no answer'));
    if (!auto) showToast(_qualityLabel(lv) + ' is not available now: ' + ((info && info.reason) || 'no answer'), true);
    _qualityMenu();
    return;
  }
  _qualityReport(g.camId, q.levels[q.pos], lv, auto, why);
  const next = _qualityState(q.levels, pos, q.wait);
  next.skip = q.skip;
  next.back = q.pos;
  next.upHeld = up ? 0 : null;
  _qualityMemo[g.camId] = {pos, wait: next.wait, at: Date.now()};
  try { g.el._keepPicture(); next.poster = g.el.video && g.el.video.poster; } catch (e) {}
  const camId = g.camId, cam = g.cam, session = g.session;
  _go2rtcUnmount();
  _go2rtcMount(camId, cam, info, session, false, next);
  _focusLoadingNote((auto ? 'Automatic: ' : '') + 'switching to ' + _qualityLabel(lv) + '…');
}
// A level that gave no first picture after a switch: back to the level
// before, and skip this one for the rest of the visit. False on the first
// level of an open, which goes to Basic quality as before.
function _qualityBack(g, reason) {
  const q = g.q;
  if (!q || q.back === null || q.back === q.pos || !q.levels[q.back]) return false;
  // 4.7.2 (B117): that level gave no picture either (the camera is away). Until
  // 4.7.1 the two took turns, several players a second.
  if (q.skip[q.back]) return false;
  console.warn('[AnyCam] ' + _qualityLabel(q.levels[q.pos]) + ' gave no picture for ' + g.camId
               + ' (' + reason + ') — back to ' + _qualityLabel(q.levels[q.back]));
  q.skip[q.pos] = true;
  const back = q.back;
  q.back = null;
  _qualityGo(g, back, qualityChoice(g.camId) === 'auto',
             _qualityLabel(q.levels[q.pos]) + ' gave no picture: ' + reason, false)
    // 4.7.2 (B117): that level is not available either (go2rtc restarting):
    // this player has no watchdog left, so give up on it here.
    .then(() => { if (_go2rtc === g && !g.played) _go2rtcFail(g.session, reason, false); });
  return true;
}
function _qualityMenu() {
  const box = document.getElementById('focus-quality-box');
  const sel = document.getElementById('focus-quality');
  if (!box || !sel) return;
  const g = _go2rtc, q = g && g.q;
  if (!q) { box.style.display = 'none'; return; }
  box.style.display = '';
  const choice = qualityChoice(g.camId);
  const cur = q.levels[q.pos];
  const opts = [['auto', 'Automatic' + (choice === 'auto' && cur ? ' (' + cur.name + ')' : '')]]
    .concat(q.levels.map((lv, i) => [String(lv.profile), _qualityLabel(lv) + (q.skip[i] ? ' (no picture)' : '')]));
  const html = opts.map(o => '<option value="' + o[0] + '">' + esc(o[1]) + '</option>').join('');
  if (sel.dataset.html !== html) { sel.innerHTML = html; sel.dataset.html = html; }
  sel.value = choice === 'auto' ? 'auto' : String(choice);
}
function qualitySet(v) {
  const g = _go2rtc, q = g && g.q;
  if (!q) return;
  const choice = v === 'auto' ? 'auto' : parseInt(v, 10);
  const pos = choice === 'auto' ? 0 : q.levels.findIndex(lv => lv.profile === choice);
  if (pos < 0) return;
  if (choice === 'auto') { q.wait = QUALITY_UP_AFTER_S; q.skip = {}; }
  else delete q.skip[pos];
  _qualityStore(g.camId, choice);
  showToast('Quality for this camera on this device: '
            + (choice === 'auto' ? 'Automatic' : _qualityLabel(q.levels[pos])));
  if (pos !== q.pos) _qualityGo(g, pos, false, choice === 'auto' ? 'Automatic chosen: best stream first'
                                                                 : 'chosen in the Quality menu', false);
  _qualityMenu();
}
function _livePlayReport(camId, where, diag) {
  if (!diag) return;
  const key = camId + '|' + where, now = Date.now();
  if (now - (_playDiagSent.get(key) || 0) < PLAY_DIAG_EVERY_MS) return;
  _playDiagSent.set(key, now);
  try {
    fetch(BASE + '/api/live_diag', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({camera_id: camId, where, diag})})
      .catch(() => {});
  } catch (e) {}
}
function _liveDiagReport(camId, where, diag) {
  if (!diag) return;
  const key = camId + '|' + where + '|' + diag.outcome;
  if (_liveDiagSent.has(key)) return;
  _liveDiagSent.add(key);
  try {
    fetch(BASE + '/api/live_diag', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                    body: JSON.stringify({camera_id: camId, where, diag})})
      .catch(() => {});
  } catch (e) {}
}
const FOCUS_BLANK_POSTER = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
let _go2rtc          = null;   // live session state; see _go2rtcMount
let _go2rtcWatchdog  = null;
let _go2rtcStatsTid  = null;
let _go2rtcPlayer    = null;   // Promise<boolean>: player module loaded
let _focusEngine     = null;   // 'go2rtc' | 'basic' | null
let _focusSession    = 0;      // bumped on every open and close
// Cameras whose browser cannot play the stream, camId -> reason. Only a
// codec or mode error is remembered: it fails the same way on every open
// and would show the same red message each time. A timeout or a dropped
// connection is not remembered (2.6.5): the HA app keeps this page open
// for days, and in 2.6.3 one slow start kept a camera on the old JPEG view
// until the page was reloaded.
const _go2rtcDeclined = {};

function _go2rtcLoadPlayer() {
  if (_go2rtcPlayer) return _go2rtcPlayer;
  if (!('customElements' in window) || !('WebSocket' in window)) {
    _go2rtcPlayer = Promise.resolve(false);
    return _go2rtcPlayer;
  }
  _go2rtcPlayer = import(BASE + '/go2rtc/video-rtc.js').then(mod => {
    if (!customElements.get('anycam-video')) {
      class AnyCamVideo extends mod.VideoRTC {
        constructor() {
          super();
          // 4.2.0 (B92): no STUN server. The player's default asks public
          // servers (Cloudflare, Google), and the video then went over the internet.
          this.pcConfig = Object.assign({}, this.pcConfig, {iceServers: []});
        }
        oninit() {
          super.oninit();
          // Surveillance view: no scrub bar, and muted so autoplay is never blocked.
          this.video.controls = false;
          this.video.muted    = true;
          // 2.6.5: an empty poster. Without one, Android WebView (the HA
          // app) draws a large gray play icon until the first frame.
          this.video.poster   = this.anycamPoster || FOCUS_BLANK_POSTER;   // 4.5.0 (C37): a switch keeps the picture
          this.video.addEventListener('playing', () => { this._emit('playing'); this._playDiagLater(); });
          // 3.7.5-rc1.0 (B47): the browser's own reason when it cannot use the stream
          this.video.addEventListener('error', () => {
            const e = this.video.error;
            this._emit('decode', e ? (e.message || ('media error ' + e.code)) : '');
          });
        }
        // 3.7.2 (B39): keep the last picture as the poster while the stream
        // starts again, instead of about 2 s of black. The video drops its
        // picture when ondisconnect clears it or onopen gives it a new source.
        _keepPicture() {
          const v = this.video;
          if (!v || !v.videoWidth || !v.videoHeight) return;
          try {
            const c = document.createElement('canvas');
            const k = Math.min(1, 1280 / v.videoWidth);
            c.width  = Math.round(v.videoWidth * k);
            c.height = Math.round(v.videoHeight * k);
            c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
            v.poster = c.toDataURL('image/jpeg', 0.8);
          } catch (e) {}
        }
        ondisconnect() {
          clearInterval(this._edgeTid);         // 4.1.2 (C35)
          this._keepPicture();
          return super.ondisconnect();
        }
        onopen() {
          this._keepPicture();
          const modes = super.onopen();
          this.onmessage['anycam'] = msg => {
            if (msg.type === 'error') this._emit('error', String(msg.value || ''));
            else if (msg.type === 'mse') this._emit('mode', 'MSE');
          };
          this._emit('open', modes);
          return modes;
        }
        // 4.6.0 (C21): an MJPEG camera plays through go2rtc as pictures, each
        // set as the video's poster. Count them and read their size, since the
        // video element itself never has a frame.
        onmjpeg() {
          super.onmjpeg();
          const show = this.ondata, v = this.video;
          const j = v.anycamJpeg = {frames: 0, w: 0, h: 0};
          this.ondata = data => {
            show(data);
            j.frames++;
            if (j.frames === 1 || j.frames % 50 === 0) {
              const im = new Image();
              im.onload = () => { j.w = im.naturalWidth; j.h = im.naturalHeight; };
              im.src = v.poster;
            }
            if (j.frames === 1) this._emit('playing');
          };
          this._emit('mode', 'MJPEG');
        }
        // 3.7.1 (B27): a page hidden for less than LIVE_HIDDEN_GRACE_MS keeps
        // its streams, so coming back from another program shows live video at
        // once, not ~2 s of black while each stream starts again. Off screen
        // and Enhanced View's pause keep VideoRTC's own 5 s.
        disconnectedCallback() {
          this.DISCONNECT_TIMEOUT = document.hidden ? LIVE_HIDDEN_GRACE_MS : 5000;
          return super.disconnectedCallback();
        }
        onclose() {
          // VideoRTC closes the socket on purpose after a WebRTC handoff, and
          // marks wsState CLOSED first. Report only closes it did not intend.
          if (this.wsState !== WebSocket.CLOSED) this._emit('close');
          return super.onclose();
        }
        onpcvideo(video2) {
          super.onpcvideo(video2);
          if (this.pcState !== WebSocket.CLOSED) this._emit('mode', 'WebRTC');
        }
        // 3.8.2 (B62): report why WebRTC did or did not connect. VideoRTC closes
        // a failed connection itself, after which getStats may refuse, so the
        // stats are also read every 2 s and on each ICE change, and the last
        // ones are used then.
        onwebrtc() {
          super.onwebrtc();
          const pc = this.pc;
          if (!pc || typeof pc.getStats !== 'function') return;
          const t0 = Date.now();
          let last = null, done = false;
          const snap = () => pc.getStats().then(st => { last = st; }).catch(() => {});
          const tick = setInterval(snap, 2000);
          const report = outcome => {
            if (done) return;
            done = true;
            clearInterval(tick);
            const send = st => { if (st) this._emit('webrtc-diag', _webrtcDiagSummary(st, outcome, Date.now() - t0)); };
            pc.getStats().then(send).catch(() => send(last));
          };
          pc.addEventListener('iceconnectionstatechange', snap);
          pc.addEventListener('icegatheringstatechange', snap);
          pc.addEventListener('connectionstatechange', () => {
            if (pc.connectionState === 'connected') report('connected');
            else if (pc.connectionState === 'failed') report('failed');
          });
          setTimeout(() => report('not connected after ' + (WEBRTC_DIAG_MS / 1000) + ' s ('
                                  + pc.connectionState + ')'), WEBRTC_DIAG_MS);
        }
        // 3.9.0 (B81): a card stays paused while Enhanced View is open. Enhanced
        // View pauses the cards, but VideoRTC starts a paused player again by
        // itself when the page becomes visible, the player comes back into view,
        // or its reconnect timer fires; on a phone the cards then played beside
        // Enhanced View (2026-10-24, 10:10:26 and 10:46:31).
        onconnect() {
          if (typeof this.anycamHold === 'function' && this.anycamHold()) return false;
          return super.onconnect();
        }
        // 4.1.2 (C35): MSE jumps to the live edge when it falls behind. go2rtc's
        // player speeds up to close a gap and keeps at most 5 s; over a slow
        // link that showed as fast-forward, then late again
        onmse() {
          super.onmse();
          clearInterval(this._edgeTid);
          this._edgeTid = setInterval(() => {
            const v = this.video;
            try {
              if (!v || !v.buffered.length || v.paused) return;
              const end = v.buffered.end(v.buffered.length - 1);
              if (end - v.currentTime > LIVE_BEHIND_MAX_S) {
                v.currentTime = end - 0.3;
                this._edgeJumps = (this._edgeJumps || 0) + 1;   // 4.5.0 (C37): a poor second
              }
            } catch (e) {}
          }, 1000);
        }
        // 3.9.0 (B62): the playback numbers, once the video has played a while
        _playDiagLater() {
          clearTimeout(this._playTid);
          const t0 = Date.now();
          this._playTid = setTimeout(() => {
            if (!this.isConnected) return;
            // 4.2.0 (B90): a player whose connection has closed (card off screen,
            // Enhanced View open) has nothing to report. Before, it showed as
            // "MSE, 0x0, decoded 0" although its WebRTC had played.
            if (this.pcState === WebSocket.CLOSED && this.wsState === WebSocket.CLOSED) return;
            const send = st => this._emit('play-diag', _playbackSummary(st, this.video, Date.now() - t0));
            if (this.pc && this.pcState === WebSocket.OPEN && typeof this.pc.getStats === 'function') {
              this.pc.getStats().then(send).catch(() => send(null));
            } else {
              send(null);
            }
          }, PLAY_DIAG_MS);
        }
        _emit(kind, value) {
          if (typeof this.onanycam === 'function') this.onanycam(kind, value);
        }
      }
      customElements.define('anycam-video', AnyCamVideo);
    }
    return true;
  }).catch(err => {
    console.warn('[AnyCam] live view player did not load — Basic quality only:', err);
    return false;
  });
  return _go2rtcPlayer;
}

// Ask the server for a go2rtc stream for one camera profile.
/* ── 3.0.1 (C10): H.265 and the browser ─────────────────────────────────
 * Chrome and Edge play H.265. Firefox plays it only on Windows, through
 * Windows itself, which needs Microsoft's "HEVC Video Extensions" and a
 * graphics chip that decodes H.265. A page cannot install a codec. So the
 * page asks the browser first: when it cannot play H.265, Enhanced View
 * plays the camera's own H.264 stream if it has one, cards skip H.265
 * streams, and otherwise the user gets a plain message.
 */
let _h265Support = null;
function _browserPlaysH265() {
  if (_h265Support !== null) return _h265Support;
  let ok = false;
  try {
    const MS = window.ManagedMediaSource || window.MediaSource;
    ok = !!(MS && MS.isTypeSupported
            && (MS.isTypeSupported('video/mp4; codecs="hvc1.1.6.L153.B0"')
                || MS.isTypeSupported('video/mp4; codecs="hev1.1.6.L153.B0"')));
  } catch (e) {}
  _h265Support = ok;
  return ok;
}

function _isH265(codec) {
  const c = String(codec || '').toLowerCase();
  return c === 'hevc' || c === 'h265';
}

function _h264ProfileIdx(cam) {
  const ps = (cam && cam.stream_profiles) || [];
  for (let i = 0; i < ps.length; i++) {
    if (String(ps[i].stream_codec || '').toLowerCase() === 'h264') return i;
  }
  return -1;
}

function _h265Help() {
  const ua = navigator.userAgent || '';
  if (/Windows/.test(ua) && /Firefox\//.test(ua))
    return 'This browser cannot play H.265 video. Install "HEVC Video Extensions" from the '
         + 'Microsoft Store, or use Chrome or Edge.';
  return 'This browser cannot play H.265 video. Use Chrome or Edge.';
}

// go2rtc's error text, for a person. The original stays in the console.
function _readableLiveError(reason) {
  const r = String(reason || '');
  if (/codecs not matched/i.test(r)) {
    // 4.4.8 (B111): go2rtc writes "codecs not matched: <camera's codecs> =>
    // <browser's codecs>". Only the camera's side says what the camera sends;
    // the browser's side lists H265 in Chrome, which made an MJPEG camera
    // read as H.265.
    const cam = r.split(/codecs not matched/i)[1].split('=>')[0];
    if (/H26?5|hevc/i.test(cam)) return 'this browser cannot play H.265 video';
    if (/JPEG/i.test(cam)) return "go2rtc could not pass this camera's MJPEG stream through";
    return "this browser cannot play this camera's video format";
  }
  if (/ICE|webrtc\/offer|webrtc\/answer/i.test(r)) return 'the live connection could not be set up';
  if (/^no video within|^no new picture|^connection closed|^no answer|^go2rtc/i.test(r)) return r;
  return 'the live stream did not start';
}

async function _go2rtcStreamInfo(camId, profIdx) {
  try {
    const r = await fetch(BASE + '/api/go2rtc/focus/' + encodeURIComponent(camId)
                          + '?profile=' + profIdx);
    return await r.json();
  } catch (e) {
    return {ok: false, reason: 'no answer from the addon', retry: true};
  }
}

// Try to open Enhanced View on go2rtc. Returns true when this call handled
// the session (playing, or the session was closed meanwhile); false means
// the caller should use Basic quality.
// again (4.7.2, B117): the state of _liveAgainStart when this is one of its
// tries, behind the snapshots: no messages, and again.stop is set when a
// later try cannot do better.
async function _go2rtcTryFocus(camId, cam, session, again) {
  const never = () => { _liveNever = session; if (again) again.stop = true; return false; };
  if (_go2rtcDeclined[camId]) return never();
  if (!(await _go2rtcLoadPlayer())) return never();
  if (session !== _focusSession) return true;
  let info = await _go2rtcStreamInfo(camId, 0);
  if (session !== _focusSession) return true;
  if (!info || !info.ok) {
    console.info('[AnyCam] live view not used for ' + camId + ': '
                 + ((info && info.reason) || 'no answer'));
    if (again) again.reason = (info && info.reason) || 'no answer';
    return info && !info.retry ? never() : false;
  }
  // 4.5.0 (C37): the camera's streams as quality levels. 3.0.1 (C10): an
  // H.265 stream in a browser that cannot play H.265 is no level here.
  // Without the add-on's list (an older add-on), the camera's own profiles.
  const own = ((cam && cam.stream_profiles) || []).map((p, i) => ({
    profile: i, codec: String(p.stream_codec || '').toLowerCase(),
    width: p.stream_width, height: p.stream_height}));
  const levels = _qualityLevels(info.levels || (own.length ? own
    : [{profile: 0, codec: info.codec, width: cam.stream_width, height: cam.stream_height}]));
  const codec0 = info.codec;
  let q = null;
  if (!levels.length) {
    if (_isH265(info.codec) && !_browserPlaysH265()) {
      console.info('[AnyCam] live view not used for ' + camId + ': H.265 not playable here');
      if (!again) showToast(_h265Help() + SNAPSHOT_NOTE, true);
      return never();
    }
    // No level this browser plays: profile 0 as before; it fails, then Basic quality
  } else {
    const choice = qualityChoice(camId), memo = _qualityMemo[camId];
    let pos = 0;
    if (choice !== 'auto') pos = Math.max(0, levels.findIndex(lv => lv.profile === choice));
    else if (memo && Date.now() - memo.at < QUALITY_REMEMBER_MS && memo.pos < levels.length) pos = memo.pos;
    q = _qualityState(levels, pos, choice === 'auto' && memo ? memo.wait : 0);
    if (levels[pos].profile !== 0) {
      info = await _go2rtcStreamInfo(camId, levels[pos].profile);
      if (session !== _focusSession) return true;
      if (!info || !info.ok) {
        if (again) again.reason = (info && info.reason) || 'no answer';
        return false;
      }
    }
    if (!again && levels[0].profile !== 0 && _isH265(codec0) && !_browserPlaysH265())
      showToast("This browser cannot play H.265 video, so Enhanced View plays the camera's H.264 stream.", false);
    if (!again) _qualityReport(camId, null, levels[pos], choice === 'auto',
                   choice === 'auto' ? (pos ? 'opened on the level it last stepped down to' : 'opened on the best stream')
                                     : 'opened on the level chosen in the Quality menu');
  }
  if (again) {
    _go2rtcMount(camId, cam, info, session, false, q, again);
    return true;
  }
  _focusCamId  = camId;
  _focusEngine = 'go2rtc';
  _focusLeaveStop();        // 4.7.4 (B118)
  _focusKeep(camId);
  await fetch(BASE + '/snap/focus/' + camId + '?engine=go2rtc',
              {method: 'POST'}).catch(() => {});
  if (session !== _focusSession) return true;
  _go2rtcMount(camId, cam, info, session, false, q);
  return true;
}

// rtcOnly (3.7.3, B45): the second try, WebRTC and video only.
// q (4.5.0, C37): the quality state, or null for a camera with no level.
// again (4.7.2, B117): a try behind the snapshots, which stay in view until
// the first picture (_liveAgainShow).
function _go2rtcMount(camId, cam, info, session, rtcOnly, q, again) {
  const img  = document.getElementById('focus-img');
  const wrap = document.getElementById('focus-video');
  if (!again) img.style.display = 'none';
  wrap.innerHTML     = '';
  _liveAgainHide(wrap, !!again);
  wrap.style.display = 'block';
  const el = document.createElement('anycam-video');
  if (q && q.poster) el.anycamPoster = q.poster;     // 4.5.0 (C37): the last picture
  // 4.6.0 (C21): an MJPEG stream goes to the browser as pictures, not decoded on the Pi
  const lvCodec = (q && q.levels[q.pos] && q.levels[q.pos].codec) || info.codec || cam.stream_codec || '';
  const jpeg = /jpe?g/i.test(String(lvCodec));
  // 4.6.1 (B112): a stream whose codec AnyCam does not know (an ESP32 board
  // whose stored codec was cleared) may be MJPEG: VideoRTC tries mjpeg when
  // MSE says the codecs do not match.
  el.mode  = jpeg ? 'mjpeg' : rtcOnly ? 'webrtc' : _liveModeFor(lvCodec);
  el.media = (rtcOnly || jpeg) ? 'video' : 'video,audio';    // 3.2.0 (C5): sound too; it starts muted
  _go2rtc = {
    el, camId, cam, session, rtcOnly: !!rtcOnly,
    stream: info.stream,
    codec: String(info.codec || cam.stream_codec || '').toUpperCase(),
    played: false, closes: 0, modes: [], errs: {},
    mode: 'connecting', lastFrames: 0, fps: null,
    q: q || null, switching: false, again: again || null, still: 0, moved: false,
  };
  el.onanycam = (kind, value) => _go2rtcEvent(session, kind, value);
  wrap.appendChild(el);
  el.src = BASE + '/go2rtc/ws?src=' + encodeURIComponent(info.stream);
  clearTimeout(_go2rtcWatchdog);
  const watchdog = () => {
    // A hidden tab pauses VideoRTC by design; do not blame the stream for it.
    if (document.hidden) { _go2rtcWatchdog = setTimeout(watchdog, GO2RTC_FIRST_FRAME_MS); return; }
    if (_go2rtcRetryWebRTC(session)) return;
    // 4.2.0 (B83): the cause goes into the reason, for the advice and the add-on log
    _noVideoCause(el).then(cause => _go2rtcFail(
      session, 'no video within ' + (GO2RTC_FIRST_FRAME_MS / 1000) + ' s (' + cause + ')', false));
  };
  _go2rtcWatchdog = setTimeout(watchdog, GO2RTC_FIRST_FRAME_MS);
  clearInterval(_go2rtcStatsTid);
  _go2rtcStatsTid = setInterval(() => _go2rtcStats(session), 1000);
  if (!again) _focusLoading(true);
  _go2rtcUpdateInfo();
}

// 3.7.3 (B45): Firefox played the Lorex H.265 channels over WebRTC in the
// cards (video only) but not over MSE, which VideoRTC picks when Enhanced
// View asks for sound too. With no picture in GO2RTC_FIRST_FRAME_MS, try
// once more over WebRTC with video only, before Basic quality.
function _go2rtcRetryWebRTC(session) {
  const g = _go2rtc;
  // 3.7.4 (B46): only when MSE received the stream. With no stream at all
  // (the camera failed), a WebRTC try fails too and only delays the
  // Basic quality (the Microseven, 2026-10-06: 4 s for nothing).
  if (!g || g.session !== session || g.rtcOnly || g.mode !== 'MSE'
      || !g.modes.includes('webrtc')) return false;
  console.info('[AnyCam] no picture in Enhanced View for ' + g.camId + ' — trying WebRTC, video only');
  _liveFailReport(g.camId, 'enhanced view retry',
                  'no video within ' + (GO2RTC_FIRST_FRAME_MS / 1000) + ' s over MSE');
  const camId = g.camId, cam = g.cam, info = {stream: g.stream, codec: g.codec}, q = g.q,
        again = g.again;
  _go2rtcUnmount();
  _go2rtcMount(camId, cam, info, session, true, q, again);
  return true;
}

// 4.7.2 (B117): the error among errs (mode -> text) that comes back on every
// try, or ''. go2rtc also sends an error for every mode while the camera is
// away ("streams: producer reconnecting"); until 4.7.1 that was remembered as
// a codec error, and the camera had no live video until the page was reloaded.
function _liveRepeats(errs) {
  return Object.values(errs).find(e => /codecs? not (matched|supported)/i.test(String(e))) || '';
}

function _go2rtcEvent(session, kind, value) {
  const g = _go2rtc;
  if (!g || g.session !== session) return;
  if (kind === 'playing') {
    if (_videoHasFrame(g.el.video)) _go2rtcPlayed(g);   // else the 1 s check decides
  } else if (kind === 'open') {
    g.modes = Array.isArray(value) ? value : [];
  } else if (kind === 'mode') {
    g.mode = value;
    _go2rtcUpdateInfo();
  } else if (kind === 'webrtc-diag') {
    _liveDiagReport(g.camId, 'enhanced view', value);      // 3.8.2 (B62)
  } else if (kind === 'play-diag') {
    _livePlayReport(g.camId, 'enhanced view', value);      // 3.9.0 (B62)
  } else if (kind === 'decode') {
    console.warn('[AnyCam] live view: the browser cannot use the stream: ' + value);
    if (g.played || g.repairTried || !DESCRIPTION_ERROR_RE.test(value || '')) return;
    g.repairTried = true;
    const camId = g.camId, cam = g.cam;
    _liveRepair(camId, value).then(switched => {
      if (!switched || !_go2rtc || _go2rtc.session !== session) return;
      // 4.7.2 (B117): behind the snapshots, the next try uses the repaired stream
      if (_go2rtc.again) { _go2rtcFail(session, 'switching to an ffmpeg copy of the stream', false); return; }
      _go2rtcUnmount();
      _go2rtcTryFocus(camId, cam, session).then(ok => {
        if (!ok && session === _focusSession) _focusBasic(camId, cam, '', false);
      });
    });
  } else if (kind === 'error') {
    console.warn('[AnyCam] go2rtc: ' + value);
    // 4.6.1 (B112): MSE's "codecs not matched" started the MJPEG fallback
    // Once it has played, VideoRTC reconnects; _liveLost (4.7.2) ends it when that brings nothing
    if (g.played || g.mode === 'MJPEG') return;
    // go2rtc prefixes errors with the mode that failed ("mse: ...",
    // "webrtc/offer: ..."). A WebRTC failure alone is normal behind a VPN
    // while MSE keeps playing, so wait until every attempted mode has
    // failed. An error naming no mode is fatal.
    const failed = g.modes.find(m => value.startsWith(m));
    if (!failed) { _go2rtcFail(session, value || 'stream error', false); return; }
    g.errs[failed] = value || 'stream error';
    if (g.modes.length && g.modes.every(m => g.errs[m])) {
      const repeats = _liveRepeats(g.errs);
      _go2rtcFail(session, repeats || value, !!repeats);
    }
  } else if (kind === 'close') {
    if (g.played) { g.mode = 'reconnecting'; _go2rtcUpdateInfo(); return; }
    if (++g.closes >= 2) _go2rtcFail(session, 'connection closed before the first frame', false);
  }
}

function _go2rtcPlayed(g) {
  if (g.played) return;
  g.played = true;
  clearTimeout(_go2rtcWatchdog);
  _go2rtcWatchdog = null;
  if (g.again) _liveAgainShow(g);        // 4.7.2 (B117)
  _focusLoading(false);
  _go2rtcUpdateInfo();
}

// Once a second: measure decoded fps on this device, and catch a first frame
// in browsers that do not fire 'playing' for a MediaStream source.
function _go2rtcStats(session) {
  const g = _go2rtc;
  if (!g || g.session !== session || !g.el.video) return;
  const v = g.el.video;
  const q = (typeof v.getVideoPlaybackQuality === 'function') ? v.getVideoPlaybackQuality() : null;
  const frames = v.anycamJpeg ? v.anycamJpeg.frames    // 4.6.0 (C21)
               : q ? q.totalVideoFrames : (v.webkitDecodedFrameCount || 0);
  const delta = frames - g.lastFrames;
  g.lastFrames = frames;
  // The counter restarts when VideoRTC swaps MSE for WebRTC; skip that tick.
  g.fps = delta >= 0 ? delta : null;
  if (!g.played && _videoHasFrame(v)) _go2rtcPlayed(g);
  if (_liveLost(g, delta)) return;   // 4.7.2 (B117)
  _qualitySample(g);                 // 4.5.0 (C37)
  _go2rtcUpdateInfo();
}

function _go2rtcUpdateInfo() {
  const g = _go2rtc;
  if (!g || g.again) return;          // 4.7.2 (B117): the bar still describes the snapshots
  const infoEl = document.getElementById('focus-info');
  const v = g.el.video;
  const j = v && v.anycamJpeg;
  const res = (j && j.w) ? j.w + 'x' + j.h
            : (v && v.videoWidth) ? v.videoWidth + 'x' + v.videoHeight : '…';
  const fps = (g.played && g.fps !== null) ? g.fps + ' fps' : '…';
  // 4.5.0 (C37): named by quality; how it travels only in the tooltip
  const lv = g.q && g.q.levels[g.q.pos];
  const how = !g.q ? '' : qualityChoice(g.camId) === 'auto' ? ' · automatic' : ' · chosen';
  infoEl.innerHTML =
    esc(displayName(g.cam)) + ' — <b>' + esc(lv ? lv.name : 'Full') + (g.played ? '' : ' (connecting…)')
    + ':</b> ' + res + ' · ' + fps + (g.codec ? ' · ' + esc(g.codec) : '') + how;
  infoEl.title = g.played ? 'Plays over ' + g.mode : '';
  if (g.played) _kfStart(g);          // 4.7.0 (C41)
  connFocusShow();                  // 4.7.0 (C39)
  _liveSoundButton();
  _qualityMenu();
}

/* ── 3.2.0 (C5): sound in live view ──────────────────────────────────────
 * Enhanced View asks go2rtc for the camera's sound as well as its video.
 * VideoRTC offers go2rtc only the audio codecs this browser plays, so a
 * camera whose sound the browser cannot play gives video only. The video
 * starts muted, because browsers block sound that starts on its own; the
 * button turns it on. Cards stay video only.
 */
function _liveHasAudio(g) {
  const el = g && g.el;
  if (!el) return false;
  if (/mp4a|flac|opus|alaw|ulaw/i.test(el.mseCodecs || '')) return true;
  try {
    return !!(el.pc && el.pc.getReceivers().some(r => r.track && r.track.kind === 'audio'
                                                      && r.track.readyState === 'live'));
  } catch (e) { return false; }
}

function _liveSoundButton() {
  const box = document.getElementById('focus-controls');
  if (!box) return;
  const g = _go2rtc;
  const v = g && g.el && g.el.video;
  let key = '', html = '';
  if (g) {
    const has = g.played && _liveHasAudio(g);
    const on = has && v && !v.muted;
    const title = has ? (on ? 'Turn the sound off' : 'Turn the sound on')
                : g.played ? 'This camera sends no sound this browser can play'
                : 'Sound: waiting for the stream';
    key = (has ? 'a' : 'n') + (on ? '1' : '0') + (g.played ? 'p' : '');
    html = '<button id="focus-sound" class="btn btn-ghost btn-sm" onclick="toggleLiveSound()"'
         + (has ? '' : ' disabled') + ' title="' + title + '">'
         + (on ? '🔊 Sound on' : '🔇 Sound off') + '</button>';
  }
  if (box.dataset.sound === key) return;   // redrawn only on a change, not every second
  box.dataset.sound = key;
  box.innerHTML = html;
}

function toggleLiveSound() {
  const g = _go2rtc;
  const v = g && g.el && g.el.video;
  if (!v) return;
  v.muted = !v.muted;
  // A click allows sound; if the browser still refuses, stay muted.
  if (!v.muted) Promise.resolve(v.play()).catch(() => { v.muted = true; _liveSoundButton(); });
  _liveSoundButton();
}

function _go2rtcUnmount() {
  clearTimeout(_go2rtcWatchdog);
  clearInterval(_go2rtcStatsTid);
  _go2rtcWatchdog = null;
  _go2rtcStatsTid = null;
  const g = _go2rtc;
  _go2rtc = null;
  if (g) clearTimeout(g.kfTid);       // 4.7.0 (C41)
  _kfShow('');
  if (g && g.el) {
    g.el.onanycam = null;
    // Close the socket and peer connection now. Removing the element alone
    // leaves them open for VideoRTC's 5 s DISCONNECT_TIMEOUT, holding the
    // camera's RTSP session in go2rtc for that long.
    try { g.el.ondisconnect(); } catch (e) {}
    if (g.el.reconnectTID) { clearTimeout(g.el.reconnectTID); g.el.reconnectTID = 0; }
    g.el.remove();
  }
  const wrap = document.getElementById('focus-video');
  if (wrap) { wrap.innerHTML = ''; wrap.style.display = 'none'; _liveAgainHide(wrap, false); }
  _liveSoundButton();   // 3.2.0 (C5): no live view, no sound button
  const img = document.getElementById('focus-img');
  if (img) img.style.display = '';
}

// Leave the camera's own video for Basic quality inside the same focus session.
function _focusBasic(camId, cam, message, isError) {
  _go2rtcUnmount();
  _qualityMenu();                          // 4.5.0 (C37): no menu in Basic quality
  _focusEngine = 'basic';
  if (message) showToast(message, !!isError);
  _liveAgainStart(camId, cam);             // 4.7.2 (B117)
  _startFocusBasic(camId, cam);
}

/* ── 4.7.2 (B117): live video comes back by itself ───────────────────────
 * Before, one failed start left Enhanced View on snapshots until it was
 * closed and opened again: after a go2rtc restart, or when the camera was
 * slow to answer. Now a new player starts behind the snapshots, after the
 * waits in LIVE_AGAIN_WAITS_S and then once a minute, and takes their place
 * at its first picture. It opens no more connections to the camera than
 * a new open of Enhanced View. Tries stop when Enhanced View closes, and when the
 * failure is of the kind that repeats (a codec this browser cannot play).
 * A hidden page and an open zone window wait.
 */
const LIVE_AGAIN_WAITS_S = [5, 10, 20, 30, 60];
const LIVE_LOST_S = 20;            // no new picture this long after it played: start over
let _liveNever = -1;               // the session in which no later try can play
let _liveAgain = null;             // {camId, cam, session, tries, t0, tid, stop, reason}

// The player is laid out but not seen: display:none can keep a browser from decoding.
function _liveAgainHide(wrap, on) {
  wrap.style.position = on ? 'absolute' : '';
  wrap.style.left = wrap.style.top = on ? '0' : '';
  wrap.style.opacity = on ? '0' : '';
  wrap.style.pointerEvents = on ? 'none' : '';
}

function _liveAgainStart(camId, cam) {
  _liveAgainStop();
  if (_go2rtcDeclined[camId] || _liveNever === _focusSession) return;
  _liveAgain = {camId, cam, session: _focusSession, tries: 0, t0: Date.now(), tid: 0,
                stop: false, reason: ''};
  _liveAgainLater(_liveAgain);
}

function _liveAgainStop() {
  if (_liveAgain) clearTimeout(_liveAgain.tid);
  _liveAgain = null;
}

function _liveAgainLater(a) {
  const wait = LIVE_AGAIN_WAITS_S[Math.min(a.tries, LIVE_AGAIN_WAITS_S.length - 1)];
  clearTimeout(a.tid);
  a.tid = setTimeout(() => _liveAgainTry(a), wait * 1000);
}

async function _liveAgainTry(a) {
  if (_liveAgain !== a) return;
  if (a.session !== _focusSession) { _liveAgainStop(); return; }
  if (document.hidden || _zoneBusy()) { _liveAgainLater(a); return; }
  a.tries++;
  a.reason = '';
  const mounted = await _go2rtcTryFocus(a.camId, a.cam, a.session, a);
  if (_liveAgain !== a || mounted) return;      // mounted: _go2rtcPlayed or _go2rtcFail goes on
  _liveAgainFailed(a, a.reason || 'live view is not available');
}

function _liveAgainFailed(a, reason) {
  console.info('[AnyCam] live view try ' + a.tries + ' for ' + a.camId + ': ' + reason);
  _liveFailReport(a.camId, a.stop ? 'enhanced view stop' : 'enhanced view again', reason);
  if (a.stop) _liveAgainStop(); else _liveAgainLater(a);
}

// The first picture of a try: the player takes the snapshots' place.
function _liveAgainShow(g) {
  const a = g.again;
  g.again = null;
  _liveAgainStop();
  clearTimeout(_focusTimer);
  _focusEngine = 'go2rtc';                // ends the snapshot loop
  _liveAgainHide(document.getElementById('focus-video'), false);
  document.getElementById('focus-img').style.display = 'none';
  _focusLeaveStop();                      // 4.7.4 (B118)
  _focusKeep(g.camId);
  fetch(BASE + '/snap/focus/' + encodeURIComponent(g.camId) + '?engine=go2rtc',
        {method: 'POST'}).catch(() => {});
  _liveFailReport(g.camId, 'enhanced view back',
                  'try ' + a.tries + ', ' + Math.round((Date.now() - a.t0) / 1000) + ' s on snapshots');
  showToast('Live video is back.');
}

// Once a second, after the first picture. VideoRTC reconnects by itself, but
// go2rtc forgets its streams when it restarts, and a connection can stay open
// with no video on it. True when this ended the player.
function _liveLost(g, delta) {
  if (delta > 0) g.moved = true;
  // moved: a browser that counts no pictures is not judged
  if (!g.played || !g.moved || delta !== 0 || document.hidden
      || g.switching || _zoneBusy()) { g.still = 0; return false; }
  if (++g.still < LIVE_LOST_S) return false;
  _go2rtcFail(g.session, 'no new picture for ' + LIVE_LOST_S + ' s', false);
  return true;
}

// remember: true only for a failure that repeats on every open (see
// _go2rtcDeclined).
function _go2rtcFail(session, reason, remember) {
  const g = _go2rtc;
  if (!g || g.session !== session) return;
  const again = g.again;                   // 4.7.2 (B117): a try behind the snapshots
  if (again) {
    if (remember) { _go2rtcDeclined[g.camId] = reason; again.stop = true; }
    _go2rtcUnmount();
    if (_liveAgain === again) _liveAgainFailed(again, reason);
    return;
  }
  if (!g.played && _qualityBack(g, reason)) return;     // 4.5.0 (C37)
  console.warn('[AnyCam] live view failed for ' + g.camId + ': ' + reason
               + ' — snapshots');
  if (remember) _go2rtcDeclined[g.camId] = reason;
  _liveFailReport(g.camId, 'enhanced view', reason);
  // 3.0.1 (C10): readable text, and the fix when the browser cannot play H.265
  const readable = _readableLiveError(reason);
  const help = readable === 'this browser cannot play H.265 video' ? ' ' + _h265Help()
             : /^no video within/.test(readable) ? ' ' + _noVideoHelp(readable) : '';
  _focusBasic(g.camId, g.cam,
              "The camera's video " + (g.played ? 'stopped' : 'did not start') + ' (' + readable + ').'
              + SNAPSHOT_NOTE + (remember ? '' : LIVE_AGAIN_NOTE) + help, true);
}

/* ── Enhanced View loading message (2.6.5) ───────────────────────────────
 * Shown from open until the first frame of this session, in both engines. */
function _focusLoading(on) {
  const el = document.getElementById('focus-loading');
  if (!el) return;
  el.style.display = on ? 'block' : 'none';
  if (on) _focusLoadingNote('');
}

function _focusLoadingNote(text) {
  const el = document.getElementById('focus-loading-note');
  if (el) el.textContent = text;
}

/* ── Enhanced View landscape (2.6.5) ─────────────────────────────────────
 * Landscape on a touch screen fills the screen with the picture: the
 * bottom bar hides, and the page asks Home Assistant to hide its title
 * bar. HA's app panel turns on kiosk mode when the add-on page sends
 * subscribe-properties with kioskMode, and off again on unsubscribe
 * (home-assistant/frontend, src/panels/app/ha-panel-app.ts). The
 * Fullscreen API is not an option: HA's iframe does not allow it. */
const _focusLandMq = window.matchMedia
  ? window.matchMedia('(orientation: landscape) and (pointer: coarse)') : null;
let _haKioskOn = false;

function _haKiosk(on) {
  if (on === _haKioskOn || window.parent === window) return;
  _haKioskOn = on;
  try {
    window.parent.postMessage({
      type: on ? 'home-assistant/subscribe-properties'
               : 'home-assistant/unsubscribe-properties',
      kioskMode: true,
    }, window.location.origin);
  } catch (e) {}
}

function _focusLandscapeSync() {
  const ov = document.getElementById('focus-overlay');
  if (!ov) return;
  const on = ov.style.display !== 'none' && !!(_focusLandMq && _focusLandMq.matches);
  ov.classList.toggle('focus-landscape', on);
  _haKiosk(on);
}

if (_focusLandMq) {
  if (_focusLandMq.addEventListener) _focusLandMq.addEventListener('change', _focusLandscapeSync);
  else if (_focusLandMq.addListener) _focusLandMq.addListener(_focusLandscapeSync);
}

/* ── Live cards (2.6.6, build plan C1) ───────────────────────────────────
 * Each card plays the camera's smallest stream through go2rtc, chosen by
 * the server (/api/go2rtc/card). A card that cannot play live uses the
 * snapshot path (startSnap), as before 2.6.6.
 *
 * One player per camera lives in _cardLive for the whole page. renderGrid
 * and updateCard rewrite a card's HTML on every refresh, so the player is
 * moved into the new card instead of rebuilt: VideoRTC keeps its stream
 * across a move (its disconnect waits DISCONNECT_TIMEOUT, and the
 * reconnect cancels that wait).
 *
 * VideoRTC pauses a player that is off screen (visibilityThreshold) or on
 * a hidden page (visibilityCheck), which gives "only the cards on screen
 * play". Enhanced View pauses every card while it is open.
 */
const _cardLive      = {};   // camId -> {el, played, modes, errs, closes, tid}
const _cardLiveOff   = {};   // camId -> {reason, retryAt}: use snapshots
const CARD_LIVE_RETRY_MS = 5 * 60 * 1000;   // retry a timeout after 5 min
// 4.3.1 (B97): a camera that did not answer go2rtc is tried again after 1 min,
// by a timer. Before, the card kept its still pictures until the page was
// built again, often until a reload (the Microseven, 2026-12-05).
const CARD_LIVE_BUSY_RETRY_MS = 60 * 1000;
const CARD_LOGIN_CHECK_TEXT = 'Checking the camera after its login…';

// 4.3.1 (B97): AnyCam still reads the camera after its login. The card shows
// that and asks again; it neither reports a failure nor starts still pictures,
// which would open the camera once more.
function _cardLiveWait(camId, st, ms) {
  const ph = document.getElementById('ph-' + camId);
  if (ph) ph.textContent = CARD_LOGIN_CHECK_TEXT;
  setTimeout(() => {
    if (_cardLive[camId] !== st) return;
    if (_focusCamId) { _cardLiveWait(camId, st, ms); return; }
    delete _cardLive[camId];
    if (document.querySelector('[data-snap="' + CSS.escape(camId) + '"]')) cardLiveAttach(camId);
  }, ms);
}
function _cardLiveRetry(camId) {
  const off = _cardLiveOff[camId];
  if (!off || off.retryAt === 0 || Date.now() < off.retryAt || _cardLive[camId]) return;
  if (_focusCamId || !document.querySelector('[data-snap="' + CSS.escape(camId) + '"]')) return;
  stopSnap(camId);
  cardLiveAttach(camId);
}
let _cardLiveTick = null;

// Called by initSnaps for each card image. True when the card is (or is
// becoming) live, false when the caller should poll snapshots.
function cardLiveAttach(camId) {
  const off = _cardLiveOff[camId];
  if (off && (off.retryAt === 0 || Date.now() < off.retryAt)) return false;
  if (off) delete _cardLiveOff[camId];
  const st = _cardLive[camId];
  if (!st) { _cardLiveStart(camId); _cardLivePlace(camId); return true; }
  _cardLivePlace(camId);
  return true;
}

// Put the camera's player into its current card, over the placeholder.
function _cardLivePlace(camId) {
  const st  = _cardLive[camId];
  const img = document.querySelector('[data-snap="' + CSS.escape(camId) + '"]');
  if (!st || !st.el || !img) return;
  const wrap = img.parentNode;
  if (st.el.parentNode !== wrap) wrap.appendChild(st.el);
  if (st.played) _cardLiveShow(camId);
}

function _cardLiveShow(camId) {
  const st = _cardLive[camId];
  if (st && st.el) st.el.style.opacity = '1';
  const ph = document.getElementById('ph-' + camId);
  if (ph) ph.style.display = 'none';
}

// 3.1.0 (C19): a phone gets still pictures for a camera whose smallest
// stream is wider than a card needs; a computer plays it live.
function _isPhone() {
  const uad = navigator.userAgentData;
  if (uad && typeof uad.mobile === 'boolean') return uad.mobile;
  return /Android.+Mobile|iPhone|iPod|Windows Phone/i.test(navigator.userAgent || '');
}

function _cardQuery() {
  const q = [];
  // 3.0.1 (C10): a browser that cannot play H.265 asks for another stream
  if (!_browserPlaysH265()) q.push('h265=0');
  if (!_isPhone()) q.push('wide=1');
  return q.length ? '?' + q.join('&') : '';
}

async function _cardLiveStart(camId) {
  const st = {el: null, played: false, modes: [], errs: {}, closes: 0};
  _cardLive[camId] = st;
  let info = null;
  try {
    info = await (await fetch(BASE + '/api/go2rtc/card/' + encodeURIComponent(camId)
                              + _cardQuery())).json();
  } catch (e) {}
  if (_cardLive[camId] !== st) return;
  if (info && info.wait_ms) { _cardLiveWait(camId, st, info.wait_ms); return; }   // 4.3.1 (B97)
  if (!info || !info.ok) {
    // Remembered for the page unless the server says to retry (go2rtc
    // still starting) or did not answer.
    _cardLiveFail(camId, st, (info && info.reason) || 'no answer from the addon', !!info && !info.retry);
    return;
  }
  if (info.kind === 'mjpeg') { _cardLiveMjpeg(camId, st, info); return; }
  if (!(await _go2rtcLoadPlayer())) { _cardLiveFail(camId, st, 'player did not load', true); return; }
  if (_cardLive[camId] !== st) return;
  const el = document.createElement('anycam-video');
  el.className = 'card-live';
  // 4.6.0 (C21): an MJPEG camera's pictures go to the card as they are, not decoded on the Pi
  const camC = (typeof cameras !== 'undefined' && cameras.find(c => c.id === camId)) || {};
  const cardCodec = String(info.codec || camC.stream_codec || '');
  el.mode  = /jpe?g/i.test(cardCodec) ? 'mjpeg' : _liveModeFor(cardCodec);   // 4.6.1 (B112)
  el.media = 'video';
  el.visibilityThreshold = 0.01;   // read once, when the player is first attached
  el.style.opacity = '0';          // not display:none: that reads as off screen
  el.onanycam = (kind, value) => _cardLiveEvent(camId, st, kind, value);
  el.anycamHold = () => !!_focusCamId;      // 3.9.0 (B81): paused behind Enhanced View
  el.onclick  = () => openFocus(camId);
  st.el = el;
  _cardLivePlace(camId);
  if (!el.isConnected) { _cardLiveFail(camId, st, 'card is gone', false); return; }
  el.src = BASE + '/go2rtc/ws?src=' + encodeURIComponent(info.stream);
  _cardLiveArm(camId, st);
}

/* ── 3.1.0 (C19): a card that plays the camera's MJPEG stream ────────────
 * The add-on sends each JPEG over a WebSocket (anycam_mjpeg.py); the card
 * shows the newest one. A picture that arrives while the one before is
 * still loading replaces the waiting one, so the card never falls behind.
 */
function _wsURL(path) {
  const u = new URL(BASE + path, location.href);
  u.protocol = u.protocol === 'https:' ? 'wss:' : 'ws:';
  return u.href;
}

function _cardLiveMjpeg(camId, st, info) {
  const img = document.createElement('img');
  img.className = 'card-live';
  img.alt = 'Live';
  img.style.opacity = '0';
  img.onclick = () => openFocus(camId);
  st.el = img;
  st.kind = 'mjpeg';
  st.url = info.url;
  _cardLivePlace(camId);
  if (!img.isConnected) { _cardLiveFail(camId, st, 'card is gone', false); return; }
  if (!document.hidden && !_focusCamId) _cardMjpegOpen(camId, st);
  else st.paused = true;
  _cardLiveArm(camId, st);
}

function _cardMjpegOpen(camId, st) {
  if (st.ws) return;
  let ws;
  try { ws = new WebSocket(_wsURL(st.url)); }
  catch (e) { _cardLiveFail(camId, st, 'the live stream could not open', false); return; }
  ws.binaryType = 'blob';
  st.ws = ws;
  ws.onmessage = ev => {
    if (_cardLive[camId] !== st || st.ws !== ws) return;
    if (typeof ev.data === 'string') { _cardLiveFail(camId, st, ev.data.replace(/^error: /, ''), false); return; }
    if (st.loading) { st.next = ev.data; return; }
    _cardMjpegShow(camId, st, ev.data);
  };
  ws.onclose = () => {
    if (st.ws !== ws) return;
    st.ws = null;
    if (_cardLive[camId] === st) _cardLiveFail(camId, st, 'the live stream closed', false);
  };
}

function _cardMjpegShow(camId, st, blob) {
  st.loading = true;
  const url = URL.createObjectURL(blob);
  const done = ok => {
    URL.revokeObjectURL(url);     // the shown picture stays; only the blob goes
    st.loading = false;
    if (_cardLive[camId] !== st) return;
    if (ok) _cardLivePlayed(camId, st);
    const next = st.next;
    st.next = null;
    if (next) _cardMjpegShow(camId, st, next);
  };
  st.el.onload  = () => done(true);
  st.el.onerror = () => done(false);
  st.el.src = url;
}

function _cardMjpegClose(st) {
  const ws = st.ws;
  st.ws = null;
  st.next = null;
  if (ws) { ws.onmessage = null; ws.onclose = null; try { ws.close(); } catch (e) {} }
}

// A hidden page or an open Enhanced View closes the MJPEG streams, as
// VideoRTC does for the other live cards. 3.7.1 (B27): a hidden page closes
// them only after LIVE_HIDDEN_GRACE_MS.
const LIVE_HIDDEN_GRACE_MS = 60000;
let _mjpegHideTID = 0;
function _cardMjpegPause(pause) {
  Object.keys(_cardLive).forEach(camId => {
    const st = _cardLive[camId];
    if (st.kind !== 'mjpeg') return;
    st.paused = pause;
    if (pause) _cardMjpegClose(st);
    else if (st.el && st.el.isConnected) _cardMjpegOpen(camId, st);
  });
}
document.addEventListener('visibilitychange', () => {
  clearTimeout(_mjpegHideTID);
  _mjpegHideTID = 0;
  if (document.hidden && !_focusCamId) {
    _mjpegHideTID = setTimeout(() => { _mjpegHideTID = 0; _cardMjpegPause(true); }, LIVE_HIDDEN_GRACE_MS);
  } else {
    _cardMjpegPause(document.hidden || !!_focusCamId);
  }
});

// Give up on a card that shows no video after GO2RTC_FIRST_FRAME_MS of
// trying. A hidden page, an open Enhanced View and a player paused off
// screen do not count.
// 3.7.2 (B35): a player that lost its socket and waits to reconnect (up to
// 15 s in VideoRTC) is still trying. Before, only an open socket counted, so
// the Oak-D card, whose stream closed after 1 to 2 s each time, never gave up.
function _cardLiveArm(camId, st) {
  st.tried = 0;
  if (!_cardLiveTick) _cardLiveTick = setInterval(_cardLiveCheck, 1000);
}

function _cardLiveTrying(st) {
  if (document.hidden || _focusCamId) return false;
  if (st.kind === 'mjpeg') return !!st.ws;
  const el = st.el;
  if (!el || !el.isConnected || el.disconnectTID) return false;
  return !!(el.ws || el.pc) || el.wsState !== WebSocket.CLOSED || el.pcState !== WebSocket.CLOSED;
}

// Once a second: catch a first frame in browsers that do not fire 'playing',
// and count the time each card has tried.
function _cardLiveCheck() {
  Object.keys(_cardLive).forEach(camId => {
    const st = _cardLive[camId];
    if (st.played) return;
    const v = st.el && st.el.video;
    if (_videoHasFrame(v)) { _cardLivePlayed(camId, st); return; }
    if (st.tried === undefined || !_cardLiveTrying(st)) return;
    st.tried += 1000;
    if (st.tried >= GO2RTC_FIRST_FRAME_MS && !st.failing) {
      st.failing = true;          // 4.2.0 (B83): the cause is read first
      _noVideoCause(st.el).then(cause => {
        if (!st.played) _cardLiveFail(camId, st, 'no video within '
                                      + (GO2RTC_FIRST_FRAME_MS / 1000) + ' s (' + cause + ')', false);
      });
    }
  });
}

function _cardLivePlayed(camId, st) {
  if (st.played) return;
  st.played = true;
  _cardLiveShow(camId);
}

function _cardLiveEvent(camId, st, kind, value) {
  if (_cardLive[camId] !== st) return;
  if (kind === 'playing') {
    if (_videoHasFrame(st.el && st.el.video)) _cardLivePlayed(camId, st);
  } else if (kind === 'open') {
    st.modes = Array.isArray(value) ? value : [];
  } else if (kind === 'mode') {
    if (value === 'MJPEG') st.jpeg = true;                 // 4.6.1 (B112): the fallback took over
  } else if (kind === 'webrtc-diag') {
    _liveDiagReport(camId, 'card', value);                 // 3.8.2 (B62)
  } else if (kind === 'play-diag') {
    _livePlayReport(camId, 'card', value);                 // 3.9.0 (B62)
  } else if (kind === 'decode') {
    if (st.played || st.repairTried || !DESCRIPTION_ERROR_RE.test(value || '')) return;
    st.repairTried = true;
    _liveRepair(camId, value).then(switched => {
      if (!switched || _cardLive[camId] !== st) return;
      _cardLiveFail(camId, st, 'switching to an ffmpeg copy of the stream', false);
      delete _cardLiveOff[camId];
      stopSnap(camId);
      cardLiveAttach(camId);
    });
  } else if (kind === 'error') {
    if (st.played || st.jpeg) return;   // VideoRTC recovers on its own once it has played
    const failed = st.modes.find(m => value.startsWith(m));
    if (!failed) { _cardLiveFail(camId, st, value || 'stream error', false); return; }
    st.errs[failed] = value || 'stream error';
    // Every mode failed. Only a codec this browser cannot play stays so
    // during this page load (4.7.2, B117).
    if (st.modes.length && st.modes.every(m => st.errs[m])) {
      const repeats = _liveRepeats(st.errs);
      _cardLiveFail(camId, st, repeats || value, !!repeats);
    }
  } else if (kind === 'close') {
    if (!st.played && ++st.closes >= 2) _cardLiveFail(camId, st, 'connection closed before the first frame', false);
  }
}

// Switch one card to snapshots. remember: the failure repeats on every try
// (codec, no suitable stream), so do not retry during this page load.
// 4.2.0 (B89): stop a card's player only: no failure report, no still pictures.
function _cardLiveTeardown(camId, st) {
  if (st.kind === 'mjpeg') _cardMjpegClose(st);
  if (st.el) {
    st.el.onanycam = null;
    try { st.el.ondisconnect(); } catch (e) {}
    if (st.el.reconnectTID) { clearTimeout(st.el.reconnectTID); st.el.reconnectTID = 0; }
    st.el.remove();
  }
  delete _cardLive[camId];
}
function _cardLiveFail(camId, st, reason, remember) {
  if (_cardLive[camId] !== st) return;
  console.info('[AnyCam] card ' + camId + ' uses snapshots: ' + reason);
  if (!/^card (removed|is gone)$/.test(reason)) _liveFailReport(camId, 'card', reason);
  _cardLiveTeardown(camId, st);
  const busy = !remember && /did not answer\)$/.test(reason);      // 4.3.1 (B97)
  _cardLiveOff[camId] = {reason, retryAt: remember ? 0
                         : Date.now() + (busy ? CARD_LIVE_BUSY_RETRY_MS : CARD_LIVE_RETRY_MS)};
  if (busy) setTimeout(() => _cardLiveRetry(camId), CARD_LIVE_BUSY_RETRY_MS + 100);
  const img = document.querySelector('[data-snap="' + CSS.escape(camId) + '"]');
  // 3.2.0 (C6): a WebRTC or WS-RTSP camera has no still pictures to fall back to
  if (img && img.dataset && img.dataset.nosnap) {
    const ph = document.getElementById('ph-' + camId);
    if (ph) ph.textContent = 'Live view failed: ' + reason;
  } else if (img) startSnap(camId);
}

// Enhanced View open: stop every card's stream; closed: resume them.
function cardLivePauseAll(pause) {
  _cardMjpegPause(pause || document.hidden);
  Object.values(_cardLive).forEach(st => {
    if (st.kind === 'mjpeg' || !st.el || !st.el.isConnected) return;
    if (pause) st.el.disconnectedCallback();
    else st.el.connectedCallback();
  });
}

// Drop the players of cards no longer on the page (camera removed).
function cardLivePrune() {
  Object.keys(_cardLive).forEach(camId => {
    if (document.querySelector('[data-snap="' + CSS.escape(camId) + '"]')) return;
    const st = _cardLive[camId];
    _cardLiveFail(camId, st, 'card removed', false);
    delete _cardLiveOff[camId];
  });
}

/* ── Focus / enhanced view ───────────────────────────────────────────────── */
let _focusCamId   = null;
let _focusTimer   = null;
let _focus4kWarnTimer = null;   // auto-dismiss timer for the 4K-fallback toast

// 4.7.4 (B118): tell the add-on that no camera is in Enhanced View. Nothing
// waits for the answer: with no connection the request can hang for minutes,
// and Enhanced View stayed open, black, until it ended. Until the add-on
// knows, that camera's card gets no new still pictures, so a lost request is
// sent again, up to FOCUS_LEAVE_TRIES times or until Enhanced View opens.
const FOCUS_LEAVE_TRIES = 20, FOCUS_LEAVE_TIMEOUT_MS = 5000, FOCUS_LEAVE_WAIT_MS = 3000;
// 5.0.0-rc2: while a camera is in Enhanced View, the page says so every few
// seconds. When it stops (the browser was closed), the add-on lets go of the
// camera by itself; before, its card got no new pictures on any device.
const FOCUS_KEEP_MS = 5000;
let _focusKeepTid = 0;
function _focusKeep(camId) {
  clearInterval(_focusKeepTid);
  _focusKeepTid = setInterval(() => {
    fetch(BASE + '/snap/focus/' + encodeURIComponent(camId) + '?keep=1',
          {method: 'POST'}).catch(() => {});
  }, FOCUS_KEEP_MS);
}

let _focusLeaveReq = null;      // {ctl, tid} while a leave request is on its way

function _focusLeaveStop() {
  const req = _focusLeaveReq;
  _focusLeaveReq = null;
  if (!req) return;
  clearTimeout(req.tid);
  if (req.ctl) req.ctl.abort();
}

function _focusLeave() {
  _focusLeaveStop();
  clearInterval(_focusKeepTid);
  const req = _focusLeaveReq = {ctl: null, tid: 0};
  let tries = 0;
  const send = () => {
    const ctl = req.ctl = new AbortController();
    tries++;
    req.tid = setTimeout(() => ctl.abort(), FOCUS_LEAVE_TIMEOUT_MS);
    fetch(BASE + '/snap/focus', {method: 'DELETE', signal: ctl.signal})
      .then(r => r.ok, () => false)
      .then(ok => {
        if (_focusLeaveReq !== req) return;
        clearTimeout(req.tid);
        if (ok || tries >= FOCUS_LEAVE_TRIES) { _focusLeaveReq = null; return; }
        req.tid = setTimeout(send, FOCUS_LEAVE_WAIT_MS);
      });
  };
  send();
}

async function openFocus(camId) {
  const cam = cameras.find(c => c.id === camId);
  // 3.4.0: also a WebRTC or WS-RTSP camera (status 'info'), which 3.2.0-rc1.0 plays
  if (!cam || !(cam.status === 'ready' || cam.display === 'webrtc' || cam.display === 'wsrtsp')) return;

  const session = ++_focusSession;
  document.getElementById('focus-overlay').style.display = 'flex';
  document.getElementById('focus-info').textContent = displayName(cam) + ' — loading…';
  _focusLoading(true);
  _focusLandscapeSync();
  cardLivePauseAll(true);   // 2.6.6: one stream at a time on the viewing device
  // 2.6.3: live view through go2rtc first; Basic quality when go2rtc is
  // not ready, cannot serve this camera, or this browser cannot play it.
  if (await _go2rtcTryFocus(camId, cam, session)) return;
  if (session !== _focusSession) return;
  _focusEngine = 'basic';
  _liveAgainStart(camId, cam);             // 4.7.2 (B117)
  _startFocusBasic(camId, cam);
}

/* ── 4.6.0 (C21): snapshots, the last resort ─────────────────────────────────────────
 * When the browser cannot play any of the camera's streams, Enhanced View
 * shows the pictures the add-on already makes for the camera's card. The
 * add-on no longer decodes a full-size stream for Enhanced View: on the Pi
 * that was slow, and every camera now has a stream a browser plays. */
async function _startFocusBasic(camId, cam) {
  _focusCamId = camId;
  const session = _focusSession;
  const img = document.getElementById('focus-img');
  img.style.display = '';
  img.style.visibility = 'hidden';
  _focusLoading(true);
  // Out of focus mode on the add-on, so the card's picture loop serves this camera.
  _focusLeave();
  const infoEl = document.getElementById('focus-info');
  const name = esc(displayName(cam));
  let last = -1, frames = 0, t0 = performance.now(), fps = null, res = null, prevUrl = null;
  const draw = () => {
    infoEl.innerHTML = name + ' — <b>Snapshots:</b> ' + (res || '…') + ' · '
                     + (fps !== null ? fps + ' fps' : 'measuring…')
                     + (_liveAgain ? ' · trying live video again' : '');     // 4.7.2 (B117)
    infoEl.title = _liveAgain
      ? "Snapshots from the add-on, until the camera's own video plays again"
      : "Snapshots from the add-on, because this browser could not play the camera's own video";
  };
  draw();
  // 4.7.2 (B117): also over once live video is back
  const live = () => _focusCamId === camId && session === _focusSession && _focusEngine === 'basic';
  const poll = () => {
    if (!live()) return;
    fetch(BASE + '/snapshot/' + encodeURIComponent(camId) + '?t=' + Date.now())
      .then(r => r.status === 200
        ? r.blob().then(blob => ({blob, n: parseInt(r.headers.get('X-Frame-Count') || '-1', 10)}))
        : null)
      .then(x => {
        if (!x || !live()) return;
        if (x.n < 0 || x.n !== last) {
          last = x.n;
          frames++;
          const url = URL.createObjectURL(x.blob);
          if (prevUrl) URL.revokeObjectURL(prevUrl);
          prevUrl = url;
          img.onload = () => {
            if (!live()) return;
            if (img.naturalWidth) res = img.naturalWidth + 'x' + img.naturalHeight;
            img.style.visibility = '';
            _focusLoading(false);
          };
          img.src = url;
        }
        const now = performance.now(), secs = (now - t0) / 1000;
        if (secs >= 1) {
          fps = Math.round(frames / secs);
          frames = 0;
          t0 = now;
          draw();
        }
      })
      .catch(() => {})
      .finally(() => { if (live()) _focusTimer = setTimeout(poll, 100); });
  };
  poll();
}

async function closeFocus() {
  // 3.4.0 (C17): unsaved zone changes need Done or Cancel first
  if (_ze && _ze.dirty) { showToast('Press Done or Cancel in the zone window first', true); return; }
  document.getElementById('focus-zone-show').checked = false;
  if (_ze) _zoneTeardown();
  _zoneShowOff();
  _focusSession++;          // any open still awaiting the server bails out
  _focusCamId  = null;
  _focusEngine = null;
  _liveAgainStop();         // 4.7.2 (B117)
  _go2rtcUnmount();         // no-op unless live view was playing
  connFocusShow();        // 4.7.0 (C39)
  clearTimeout(_focusTimer);
  clearTimeout(_focus4kWarnTimer);
  _focusLeave();            // 4.7.4 (B118): not waited for
  document.getElementById('focus-overlay').style.display = 'none';
  document.getElementById('focus-img').src = '';
  document.getElementById('focus-img').style.visibility = '';
  document.getElementById('focus-warning').style.display = 'none';
  _focusLoading(false);
  _focusLandscapeSync();   // leaves HA kiosk mode
  cardLivePauseAll(false);
}

// Close focus on Escape key
document.addEventListener('keydown', e => {
  if (zoneKey(e)) return;   // 3.4.0: the zone window uses Esc, Enter and Backspace
  if (e.key === 'Escape' && _focusCamId) closeFocus();
  else if (e.key === 'Escape' && document.getElementById('cs-ask-modal').classList.contains('open')) csResetAsk(false);
  else if (e.key === 'Escape' && _csCamId) closeCamSettings();
  else if (e.key === 'Escape' && document.getElementById('upload-modal').classList.contains('open')) closeUpload();
  else if (e.key === 'Escape' && _aiOpen()) closeAi();
  else if (e.key === 'Escape' && document.getElementById('restore-modal').classList.contains('open')) closeRestore();
});

// When the browser tab returns to focus after being backgrounded, the browser
// may have throttled or dropped pending image requests — resetting _snapErrors
// prevents those stale failures from triggering "Stream unavailable" on the card.
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) {
    Object.keys(_snapErrors).forEach(camId => {
      _snapErrors[camId] = 0;
      delete _snapErrSince[camId];
    });
  }
});

/* ── 3.4.0 (C17): detection zones ────────────────────────────────────────
 * The drawing window opens over Enhanced View ("Zones" in its bar, or
 * "Edit zones" in the camera's settings). The 23 answers CrystalHeeler
 * approved are in docs/Detection_Zones_Plan.md; the numbers below are
 * those answers. Points are kept in picture coordinates (0 to 1), so a
 * zone holds when the stream changes (answer 19).
 */
const ZONE_GRID = [128, 96], ZONE_MIN_CELLS = 24, ZONE_MAX = 6, ZONE_SNAP_PX = 12;
let _ze = null;            // the drawing window's state while it is open
let _zoneShow = null;      // {camId, zones} while "Show zones" is on
const _recZone = {};       // camId -> the zone that started the current recording

function _zoneClamp(v) { return Math.min(1, Math.max(0, v)); }

// The element that shows the picture, and the picture's own size.
function _zoneMedia() {
  const still = document.getElementById('zone-still');
  if (_ze && _ze.paused) return {el: still, w: still.width || 16, h: still.height || 9};
  const v = _go2rtc && _go2rtc.el && _go2rtc.el.video;
  if (v && v.videoWidth) return {el: v, w: v.videoWidth, h: v.videoHeight};
  const img = document.getElementById('focus-img');
  return {el: img, w: img.naturalWidth || 16, h: img.naturalHeight || 9};
}

// The picture's rectangle on screen: the media is drawn with object-fit: contain.
function _zoneRect() {
  const m = _zoneMedia();
  const r = m.el.getBoundingClientRect();
  const s = Math.min(r.width / m.w, r.height / m.h) || 1;
  const w = m.w * s, h = m.h * s;
  return {left: r.left + (r.width - w) / 2, top: r.top + (r.height - h) / 2, width: w, height: h};
}

/* geometry, as in anycam_zones.py */
function _zoneOrient(a, b, c) { return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]); }
function _zoneSegCross(p1, p2, p3, p4) {
  const d1 = _zoneOrient(p3, p4, p1), d2 = _zoneOrient(p3, p4, p2);
  const d3 = _zoneOrient(p1, p2, p3), d4 = _zoneOrient(p1, p2, p4);
  if ((d1 > 0) !== (d2 > 0) && (d3 > 0) !== (d4 > 0) && d1 && d2 && d3 && d4) return true;
  const on = (a, b, c) => Math.min(a[0], b[0]) <= c[0] && c[0] <= Math.max(a[0], b[0])
                       && Math.min(a[1], b[1]) <= c[1] && c[1] <= Math.max(a[1], b[1]);
  return (d1 === 0 && on(p3, p4, p1)) || (d2 === 0 && on(p3, p4, p2))
      || (d3 === 0 && on(p1, p2, p3)) || (d4 === 0 && on(p1, p2, p4));
}
function _zoneSelfCrossing(pts) {
  const n = pts.length;
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      if (j === i + 1 || (i === 0 && j === n - 1)) continue;
      if (_zoneSegCross(pts[i], pts[(i + 1) % n], pts[j], pts[(j + 1) % n])) return true;
    }
  }
  return false;
}
function _zoneInside(x, y, pts) {
  let inside = false;
  for (let i = 0, n = pts.length; i < n; i++) {
    const [x1, y1] = pts[i], [x2, y2] = pts[(i + 1) % n];
    if ((y1 > y) !== (y2 > y) && x < x1 + (y - y1) * (x2 - x1) / (y2 - y1)) inside = !inside;
  }
  return inside;
}
function _zoneCells(pts) {
  const [gw, gh] = ZONE_GRID;
  let n = 0;
  for (let y = 0; y < gh; y++) for (let x = 0; x < gw; x++)
    if (_zoneInside((x + 0.5) / gw, (y + 0.5) / gh, pts)) n++;
  return n;
}

/* ── opening and leaving (answers 21 to 23) ─────────────────────────────── */
async function zoneEditOpen() {
  const camId = _focusCamId;
  if (!camId || _ze) return;
  let d;
  try {
    d = await (await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/motion/settings')).json();
  } catch (e) { showToast('Could not load the zones', true); return; }
  if (camId !== _focusCamId || !d || !d.settings) return;
  _ze = {camId, zones: (d.zones || []).map(z => ({name: z.name, points: z.points.map(p => p.slice()),
                                                  level: z.level, closed: !!z.closed})),
         zonesOnly: !!d.zones_only, defLevel: d.settings.level || 63,
         sel: null, drawing: null, cursor: null, drag: null, press: 0,
         dirty: false, paused: false, cancelArmed: 0};
  _zoneShowOff();
  const svg = document.getElementById('zone-svg');
  svg.classList.add('zone-edit');
  svg.style.display = 'block';
  svg.onpointerdown = _zoneDown;
  svg.onpointermove = _zoneMove;
  svg.onpointerup = svg.onpointercancel = _zoneUp;
  svg.ondblclick = e => { e.preventDefault(); zoneFinish(true); };
  svg.oncontextmenu = _zoneContext;
  document.getElementById('zone-panel').style.display = 'flex';
  _zonePanelRestore();
  document.getElementById('zone-only').checked = _ze.zonesOnly;
  _zoneLayout();
  _zoneList();
  // 3.8.0-rc3: from the Cog, zone editing opens Enhanced View fresh, so the
  // picture has no size yet and the drawing overlay would stay at the 16x9
  // fallback (nothing to draw on). Re-lay-out as the picture gains real
  // dimensions. The manual Zones button opens over a loaded picture, so this
  // exits on the first check.
  let _zeTries = 0;
  const _zeRelayout = () => {
    if (!_ze) return;
    const m = _zoneMedia();
    if (m.w > 16 || m.h > 9) { _zoneLayout(); return; }
    if (_zeTries++ < 50) setTimeout(_zeRelayout, 100);   // up to ~5s
  };
  setTimeout(_zeRelayout, 100);
}

/* 3.7.0-rc2.0 (C22): the zone window moves by its title bar and folds to
 * it, so it does not cover the part of the picture being drawn on. Each
 * device keeps the place and the fold in its own browser storage. */
const ZONE_PANEL_KEY = 'anycam.zonePanel';

function _zonePanelSaved() {
  try { return JSON.parse(localStorage.getItem(ZONE_PANEL_KEY) || 'null') || {}; }
  catch (e) { return {}; }
}

function _zonePanelStore(v) {
  try { localStorage.setItem(ZONE_PANEL_KEY, JSON.stringify({..._zonePanelSaved(), ...v})); }
  catch (e) {}
}

function _zonePanelPlace(left, top) {
  const panel = document.getElementById('zone-panel');
  const r = panel.getBoundingClientRect();
  const vw = window.innerWidth || 1024, vh = window.innerHeight || 768;
  left = Math.min(Math.max(0, left), Math.max(0, vw - r.width));
  top = Math.min(Math.max(0, top), Math.max(0, vh - 40));
  Object.assign(panel.style, {left: left + 'px', top: top + 'px', right: 'auto', bottom: 'auto',
                              width: r.width + 'px'});
  return [left, top];
}

function _zonePanelRestore() {
  const panel = document.getElementById('zone-panel');
  const v = _zonePanelSaved();
  panel.classList.toggle('zp-folded', !!v.folded);
  document.getElementById('zone-fold').textContent = v.folded ? '▸' : '▾';
  if (typeof v.left === 'number' && typeof v.top === 'number') { _zonePanelPlace(v.left, v.top); return; }
  // On a phone Enhanced View's bar has several rows: open above it, not over it.
  const bar = document.getElementById('focus-bar');
  panel.style.bottom = bar && window.innerWidth <= 700 ? (bar.offsetHeight + 8) + 'px' : '';
}

function zoneFold() {
  const panel = document.getElementById('zone-panel');
  const folded = !panel.classList.contains('zp-folded');
  panel.classList.toggle('zp-folded', folded);
  document.getElementById('zone-fold').textContent = folded ? '▸' : '▾';
  _zonePanelStore({folded});
}

// The X in the title bar. It stays in reach when the window is folded, where
// Done and Cancel are hidden. Unsaved changes unfold the window instead.
function zoneX() {
  if (!_ze) return;
  if (!_ze.dirty) { zoneCancel(); return; }
  if (document.getElementById('zone-panel').classList.contains('zp-folded')) zoneFold();
  _zoneHint('Not saved yet: press Done to save, or Cancel to discard.', true);
}

function zonePanelDragStart(ev) {
  if (ev.target && (ev.target.id === 'zone-fold' || ev.target.id === 'zone-x')) return;
  if (ev.button !== undefined && ev.button !== 0) return;
  const head = document.getElementById('zone-head');
  const r = document.getElementById('zone-panel').getBoundingClientRect();
  const dx = ev.clientX - r.left, dy = ev.clientY - r.top;
  ev.preventDefault();
  try { head.setPointerCapture(ev.pointerId); } catch (e) {}
  head.onpointermove = e => _zonePanelPlace(e.clientX - dx, e.clientY - dy);
  head.onpointerup = head.onpointercancel = e => {
    head.onpointermove = head.onpointerup = head.onpointercancel = null;
    const [left, top] = _zonePanelPlace(e.clientX - dx, e.clientY - dy);
    _zonePanelStore({left, top});
  };
}

function _zoneBusy() { return !!_ze; }      // 4.7.2 (B117)

function _zoneTeardown() {
  if (_ze) clearTimeout(_ze.press);
  _ze = null;
  const svg = document.getElementById('zone-svg');
  svg.onpointerdown = svg.onpointermove = svg.onpointerup = svg.onpointercancel = null;
  svg.ondblclick = svg.oncontextmenu = null;
  svg.classList.remove('zone-edit');
  svg.style.display = 'none';
  svg.innerHTML = '';
  document.getElementById('zone-panel').style.display = 'none';
  document.getElementById('zone-still').style.display = 'none';
  if (_go2rtc && _go2rtc.el && _go2rtc.el.video && _go2rtc.el.video.paused) _go2rtc.el.video.play();
  if (document.getElementById('focus-zone-show').checked) zoneShowToggle();
}

async function zoneDone() {
  if (!_ze) return;
  const z = _ze.zones.find(z => z.closed && _zoneSelfCrossing(z.points));
  if (z) { _zoneHint('Two lines of "' + z.name + '" cross. Move a point first.', true); return; }
  const names = _ze.zones.map(z => z.name.trim().toLowerCase());
  if (names.some(n => !n) || new Set(names).size !== names.length) {
    _zoneHint('Each zone needs its own name.', true); return;
  }
  try {
    const r = await fetch(BASE + '/api/cameras/' + encodeURIComponent(_ze.camId) + '/motion/zones', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({zones: _ze.zones, zones_only: _ze.zonesOnly})});
    const d = await r.json();
    if (!r.ok) { _zoneHint(d.error || 'Could not save the zones', true); return; }
  } catch (e) { _zoneHint('Could not save the zones: ' + e, true); return; }
  _zoneTeardown();
  showToast('Zones saved');
}

function zoneCancel() {
  if (!_ze) return;
  const btn = document.getElementById('zone-cancel');
  if (_ze.dirty && !_ze.cancelArmed) {
    _ze.cancelArmed = setTimeout(() => { if (_ze) { _ze.cancelArmed = 0; btn.textContent = 'Cancel'; } }, 3000);
    btn.textContent = 'Discard changes?';
    return;
  }
  btn.textContent = 'Cancel';
  _zoneTeardown();
}

/* ── drawing ─────────────────────────────────────────────────────────────── */
function _zonePt(ev) {
  const r = _ze.rect;
  return [_zoneClamp((ev.clientX - r.left) / r.width), _zoneClamp((ev.clientY - r.top) / r.height)];
}

function _zoneNearFirst(z, ev) {
  const r = _ze.rect, p = z.points[0];
  return Math.hypot(ev.clientX - (r.left + p[0] * r.width), ev.clientY - (r.top + p[1] * r.height)) <= ZONE_SNAP_PX;
}

function _zoneAt(p) {
  for (let i = _ze.zones.length - 1; i >= 0; i--) {
    const z = _ze.zones[i];
    if (z.closed && _zoneInside(p[0], p[1], z.points)) return i;
  }
  return null;
}

function _zoneNextName() {
  const used = new Set(_ze.zones.map(z => z.name.toLowerCase()));
  for (let n = 1; ; n++) if (!used.has('zone ' + n)) return 'Zone ' + n;
}

function _zoneStart(p) {
  if (_ze.zones.length >= ZONE_MAX) { _zoneHint('A camera has at most ' + ZONE_MAX + ' zones.', true); return; }
  _ze.zones.push({name: _zoneNextName(), points: [p], level: _ze.defLevel, closed: false});
  _ze.sel = _ze.drawing = _ze.zones.length - 1;
  _ze.dirty = true;
  _zoneDraw(); _zoneList();
}

function _zoneClose(i) {
  const z = _ze.zones[i];
  if (!z || z.points.length < 3) { _zoneHint('A zone needs at least 3 points.', true); return; }
  if (_zoneSelfCrossing(z.points)) {
    _zoneHint('Two lines of this zone cross. Move a point, then close the shape again.', true); return;
  }
  z.closed = true;
  _ze.drawing = null;
  _ze.dirty = true;
  _zoneDraw(); _zoneList();
  // Answer 7: ask for the name; "Zone N" is suggested.
  const inp = document.querySelector('#zone-list [data-zname="' + i + '"]');
  if (inp) { inp.focus(); inp.select(); }
  _zoneHint('Zone closed. Type its name, and set its sensitivity.');
}

function _zoneDown(ev) {
  if (!_ze) return;
  ev.preventDefault();
  _ze.rect = _zoneRect();
  const t = ev.target, ds = (t && t.dataset) || {};
  const zi = ds.z !== undefined ? +ds.z : null;
  const svg = document.getElementById('zone-svg');
  if (ds.p !== undefined && zi !== null) {          // an anchor point
    const z = _ze.zones[zi], pi = +ds.p;
    if (_ze.drawing === zi && pi === 0 && z.points.length >= 3) { _zoneClose(zi); return; }
    _ze.sel = zi;
    _ze.drag = {z: zi, p: pi, moved: false, x: ev.clientX, y: ev.clientY};
    clearTimeout(_ze.press);
    _ze.press = setTimeout(() => {                  // answer 2: a long press removes the point
      if (_ze && _ze.drag && !_ze.drag.moved) { const d = _ze.drag; _ze.drag = null; _zoneRemovePoint(d.z, d.p); }
    }, 600);
    try { svg.setPointerCapture(ev.pointerId); } catch (e) {}
    _zoneDraw(); _zoneList();
    return;
  }
  if (ds.m !== undefined && zi !== null) {          // a line's middle handle: a new point
    const z = _ze.zones[zi], at = +ds.m + 1;
    z.points.splice(at, 0, _zonePt(ev));
    _ze.sel = zi;
    _ze.drag = {z: zi, p: at, moved: true};
    _ze.dirty = true;
    try { svg.setPointerCapture(ev.pointerId); } catch (e) {}
    _zoneDraw();
    return;
  }
  const p = _zonePt(ev);
  // Drawing, or an open zone selected (requirement 5: drawing resumes)
  const open = _ze.drawing !== null ? _ze.drawing
             : (_ze.sel !== null && _ze.zones[_ze.sel] && !_ze.zones[_ze.sel].closed ? _ze.sel : null);
  if (open !== null) {
    const z = _ze.zones[open];
    _ze.drawing = open;
    if (z.points.length >= 3 && _zoneNearFirst(z, ev)) { _zoneClose(open); return; }
    z.points.push(p);
    z.lastAdd = Date.now();
    _ze.dirty = true;
    _zoneDraw(); _zoneList();
    return;
  }
  const hit = _zoneAt(p);                           // answer 22: a click in a zone selects it
  if (hit !== null) { _ze.sel = hit; _zoneDraw(); _zoneList(); return; }
  _zoneStart(p);                                    // elsewhere: a new zone
}

function _zoneMove(ev) {
  if (!_ze) return;
  _ze.rect = _ze.rect || _zoneRect();
  _ze.cursor = _zonePt(ev);
  const d = _ze.drag;
  if (d) {
    if (!d.moved && Math.hypot(ev.clientX - (d.x || 0), ev.clientY - (d.y || 0)) > 3) {
      d.moved = true; clearTimeout(_ze.press);
    }
    if (d.moved) { _ze.zones[d.z].points[d.p] = _ze.cursor; _ze.dirty = true; }
  }
  if (d || _ze.drawing !== null) _zoneDraw();
}

function _zoneUp(ev) {
  if (!_ze) return;
  clearTimeout(_ze.press);
  const d = _ze.drag;
  _ze.drag = null;
  if (d && d.moved) {
    const z = _ze.zones[d.z];
    if (z.closed && _zoneSelfCrossing(z.points)) _zoneHint('Two lines of "' + z.name + '" now cross. Move a point.', true);
    _zoneList();
  }
}

function _zoneContext(ev) {           // answer 2: a right-click on a point removes it
  ev.preventDefault();
  const ds = (ev.target && ev.target.dataset) || {};
  if (_ze && ds.p !== undefined && ds.z !== undefined) _zoneRemovePoint(+ds.z, +ds.p);
}

function _zoneRemovePoint(zi, pi) {
  const z = _ze.zones[zi];
  if (!z) return;
  if (z.closed && z.points.length <= 3) { _zoneHint('A zone needs at least 3 points.', true); return; }
  z.points.splice(pi, 1);
  _ze.dirty = true;
  _zoneDraw(); _zoneList();
}

// Answer 2: Undo or Backspace removes the last point while drawing.
function zoneUndo() {
  if (!_ze || _ze.drawing === null) return;
  const z = _ze.zones[_ze.drawing];
  z.points.pop();
  if (!z.points.length) { _ze.zones.splice(_ze.drawing, 1); _ze.sel = _ze.drawing = null; }
  _ze.dirty = true;
  _zoneDraw(); _zoneList();
}

// Requirement 4 (double click) and answer 3 (Finish): stop drawing; the
// lines stay, as an open zone that does not detect.
function zoneFinish(fromDblClick) {
  if (!_ze || _ze.drawing === null) return;
  const z = _ze.zones[_ze.drawing];
  if (fromDblClick && z.points.length >= 2) {
    const a = z.points[z.points.length - 1], b = z.points[z.points.length - 2];
    if (Math.abs(a[0] - b[0]) < 0.005 && Math.abs(a[1] - b[1]) < 0.005) z.points.pop();
  }
  if (z.points.length < 2) {                     // nothing drawn yet: no zone
    _ze.zones.splice(_ze.drawing, 1);
    _ze.sel = _ze.drawing = null;
    _zoneDraw(); _zoneList();
    return;
  }
  _ze.drawing = null;
  _zoneDraw(); _zoneList();
  _zoneHint('Drawing stopped. The zone is open and does not detect; click to go on drawing it.');
}

function zoneCloseShape() { if (_ze && _ze.drawing !== null) _zoneClose(_ze.drawing); }

function zoneNew() {
  if (!_ze) return;
  if (_ze.zones.length >= ZONE_MAX) return;
  _ze.drawing = null;
  _ze.sel = null;
  _zoneHint('Click on the picture to set the first point of the new zone.');
}

// Answer 18: points are easier to place on a still picture.
function zonePause() {
  if (!_ze) return;
  const btn = document.getElementById('zone-pause');
  const still = document.getElementById('zone-still');
  if (_ze.paused) {
    _ze.paused = false;
    still.style.display = 'none';
    btn.textContent = 'Pause';
    const v = _go2rtc && _go2rtc.el && _go2rtc.el.video;
    if (v && v.paused) v.play();
    _zoneLayout();
    return;
  }
  const m = _zoneMedia();
  try {
    still.width = m.w; still.height = m.h;
    still.getContext('2d').drawImage(m.el, 0, 0, m.w, m.h);
  } catch (e) { _zoneHint('This picture cannot be paused.', true); return; }
  if (m.el.tagName === 'VIDEO') m.el.pause();
  _ze.paused = true;
  btn.textContent = 'Resume';
  _zoneLayout();
  still.style.display = 'block';
}

function zoneOnlyChange() {
  if (!_ze) return;
  _ze.zonesOnly = document.getElementById('zone-only').checked;
  _ze.dirty = true;
}

function zoneRename(i, v) { if (_ze && _ze.zones[i]) { _ze.zones[i].name = v.slice(0, 40); _ze.dirty = true; _zoneDraw(); } }

function zoneLevel(i, v) {
  if (!_ze || !_ze.zones[i]) return;
  _ze.zones[i].level = parseInt(v, 10) || 0;
  _ze.dirty = true;
  const lab = document.querySelector('#zone-list [data-zlev="' + i + '"]');
  if (lab) lab.textContent = _ze.zones[i].level ? _ze.zones[i].level : 'Off';
}

function zoneDelete(i, btn) {
  if (!_ze || !_ze.zones[i]) return;
  if (!btn.dataset.armed) {          // answer 2: delete asks to confirm
    btn.dataset.armed = '1';
    btn.textContent = 'Delete?';
    setTimeout(() => { delete btn.dataset.armed; btn.textContent = 'Delete'; }, 3000);
    return;
  }
  _ze.zones.splice(i, 1);
  _ze.sel = _ze.drawing = null;
  _ze.dirty = true;
  _zoneDraw(); _zoneList();
}

function zoneSelect(i) { if (_ze) { _ze.sel = i; _zoneDraw(); _zoneList(); } }

// Keys while the drawing window is open. True when the key was used.
function zoneKey(e) {
  if (!_ze) return false;
  const typing = e.target && /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName || '');
  if (e.key === 'Escape') {          // answer 23: stops drawing, never closes the window
    if (_ze.drawing !== null) zoneFinish(false);
    return true;
  }
  if (typing) return false;
  if (e.key === 'Enter') { zoneCloseShape(); return true; }
  if (e.key === 'Backspace') { e.preventDefault(); zoneUndo(); return true; }
  return false;
}

/* ── drawing the outlines ───────────────────────────────────────────────── */
function _zoneLayout() {
  const svg = document.getElementById('zone-svg');
  const r = _zoneRect();
  for (const el of [svg, document.getElementById('zone-still')]) {
    el.style.left = r.left + 'px'; el.style.top = r.top + 'px';
    el.style.width = r.width + 'px'; el.style.height = r.height + 'px';
  }
  svg.setAttribute('viewBox', '0 0 ' + r.width + ' ' + r.height);
  if (_ze) _ze.rect = r;
  _zoneDraw();
}

function _zoneSvg(zones, opt) {
  const r = opt.rect, W = r.width, H = r.height;
  const xy = p => (p[0] * W).toFixed(1) + ',' + (p[1] * H).toFixed(1);
  let out = '';
  zones.forEach((z, i) => {
    if (!z.points.length) return;
    const sel = opt.sel === i, rec = opt.recZone && opt.recZone === z.name;
    const cls = 'zone-shape' + (sel ? ' zone-sel' : '') + (z.level ? '' : ' zone-off')
              + (z.closed ? '' : ' zone-open') + (rec ? ' zone-rec' : '');
    const pts = z.points.map(xy).join(' ');
    out += z.closed
      ? '<polygon class="' + cls + '" data-z="' + i + '" points="' + pts + '"/>'
      : '<polyline class="' + cls + '" data-z="' + i + '" points="' + pts + '"/>';
    const c = z.points.reduce((a, p) => [a[0] + p[0] / z.points.length, a[1] + p[1] / z.points.length], [0, 0]);
    out += '<text class="zone-label" x="' + (c[0] * W).toFixed(1) + '" y="' + (c[1] * H).toFixed(1) + '">'
         + esc(z.name) + (rec ? ' ● REC' : '') + (z.level ? '' : ' (off)') + '</text>';
    if (!opt.edit || !sel) return;
    const n = z.points.length, last = z.closed ? n : n - 1;
    for (let k = 0; k < last; k++) {                 // middle handles: drag to add a point
      const a = z.points[k], b = z.points[(k + 1) % n];
      out += '<circle class="zone-mid" data-z="' + i + '" data-m="' + k + '" r="5" cx="'
           + ((a[0] + b[0]) / 2 * W).toFixed(1) + '" cy="' + ((a[1] + b[1]) / 2 * H).toFixed(1) + '"/>';
    }
    z.points.forEach((p, k) => {
      const first = k === 0 && opt.drawing === i;
      const near = first && opt.cursor && z.points.length >= 3
        && Math.hypot((opt.cursor[0] - p[0]) * W, (opt.cursor[1] - p[1]) * H) <= ZONE_SNAP_PX;
      out += '<circle class="zone-pt' + (first ? ' zone-first' : '') + (near ? ' zone-near' : '')
           + '" data-z="' + i + '" data-p="' + k + '" r="' + (first ? 9 : 6) + '" cx="'
           + (p[0] * W).toFixed(1) + '" cy="' + (p[1] * H).toFixed(1) + '"/>';
    });
    if (opt.drawing === i && opt.cursor) {            // the line follows the pointer
      const a = z.points[z.points.length - 1];
      out += '<line class="zone-rubber" x1="' + (a[0] * W).toFixed(1) + '" y1="' + (a[1] * H).toFixed(1)
           + '" x2="' + (opt.cursor[0] * W).toFixed(1) + '" y2="' + (opt.cursor[1] * H).toFixed(1) + '"/>';
    }
  });
  return out;
}

function _zoneDraw() {
  const svg = document.getElementById('zone-svg');
  if (_ze) {
    svg.innerHTML = _zoneSvg(_ze.zones, {edit: true, rect: _ze.rect || _zoneRect(), sel: _ze.sel,
                                         drawing: _ze.drawing, cursor: _ze.cursor});
  } else if (_zoneShow && _zoneShow.camId === _focusCamId) {
    svg.innerHTML = _zoneSvg(_zoneShow.zones, {edit: false, rect: _zoneRect(),
                                               recZone: _recZone[_zoneShow.camId]});
  }
}

function _zoneHint(text, bad) {
  const h = document.getElementById('zone-hint');
  h.textContent = text;
  h.classList.toggle('zone-bad', !!bad);
}

function _zoneList() {
  if (!_ze) return;
  const list = document.getElementById('zone-list');
  list.innerHTML = _ze.zones.map((z, i) => {
    let note = '';
    if (!z.closed) note = 'Open: does not detect until the shape is closed.';
    else if (_zoneSelfCrossing(z.points)) note = 'Two lines cross: move a point.';
    else {
      const cells = _zoneCells(z.points);
      if (cells < ZONE_MIN_CELLS) note = 'Small: ' + cells + ' cells. Detection may be unreliable.';
    }
    return '<div class="zl-row' + (_ze.sel === i ? ' zl-sel' : '') + '" onclick="zoneSelect(' + i + ')">'
      + '<input class="zl-name" data-zname="' + i + '" maxlength="40" value="' + esc(z.name) + '"'
      + ' onclick="event.stopPropagation()" oninput="zoneRename(' + i + ',this.value)">'
      + '<div class="zl-lev"><input type="range" min="0" max="100" value="' + z.level + '"'
      + ' onclick="event.stopPropagation()" oninput="zoneLevel(' + i + ',this.value)">'
      + '<span data-zlev="' + i + '">' + (z.level ? z.level : 'Off') + '</span></div>'
      + '<button class="btn btn-ghost btn-sm zl-del" onclick="event.stopPropagation();zoneDelete(' + i + ',this)">Delete</button>'
      + (note ? '<div class="zl-note">' + esc(note) + '</div>' : '')
      + '</div>';
  }).join('') || '<div class="zl-empty">No zones yet. Click on the picture to start one.</div>';
  document.getElementById('zone-new').disabled = _ze.zones.length >= ZONE_MAX;
  const drawing = _ze.drawing !== null;
  document.getElementById('zone-undo').disabled = !drawing;
  document.getElementById('zone-finish').disabled = !drawing;
  document.getElementById('zone-close').disabled = !(drawing && _ze.zones[_ze.drawing].points.length >= 3);
  if (!document.getElementById('zone-hint').textContent) {
    _zoneHint('Click to set points; click the first point (or press Enter) to close the shape. '
            + 'Right-click or long-press a point to remove it.');
  }
}

/* ── "Show zones" in Enhanced View (answer 16) ──────────────────────────── */
async function zoneShowToggle() {
  const on = document.getElementById('focus-zone-show').checked;
  if (!on || !_focusCamId) { _zoneShowOff(); return; }
  const camId = _focusCamId;
  try {
    const d = await (await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/motion/zones')).json();
    if (camId !== _focusCamId || _ze) return;
    _zoneShow = {camId, zones: (d.zones || []).filter(z => z.closed)};
    if (d.recording_zone) _recZone[camId] = d.recording_zone;
  } catch (e) { return; }
  const svg = document.getElementById('zone-svg');
  svg.style.display = 'block';
  _zoneLayout();
}

/* ── 5.0.0-rc8 (C48): the AI window ──────────────────────────────────────────
 * Each change is stored at once. Turning the AI on, or picking a model, asks
 * first when something must be downloaded; the add-on refuses without that yes. */
const AI_OBJECTS = [
  ['person',      'Person', ''],
  ['animal',      'Animal', 'Bird, cat, dog, horse, sheep, cow, elephant, bear, zebra, giraffe'],
  ['vehicle',     'Vehicle', 'Bicycle, car, motorcycle, bus, truck, airplane, boat'],
  ['carried',     'Carried objects', 'Backpack, umbrella, handbag, tie, suitcase, book'],
  ['sports',      'Sports', 'Frisbee, sports ball, kite, baseball bat, baseball glove, tennis racket'],
  ['electronics', 'Electronics', 'Cell phone, laptop'],
];
const AI_KIND_NAME = {carried: 'carried object', sports: 'sports item', electronics: 'electronics'};
const AI_POLL_MS = 250, AI_IDLE_MS = 1000, AI_STATE_MS = 30000, AI_BUSY_MS = 1000;
let _ai = null;             // the add-on's last answer
let _aiAsk = null;          // the change that waits for the download's yes
let _aiStateTimer = null, _aiTimer = null;

function _aiOpen() { return !!document.getElementById('ai-modal')?.classList.contains('open'); }

async function aiLoad() {
  clearTimeout(_aiStateTimer);
  try {
    const r = await fetch(BASE + '/api/ai');
    const d = r.ok ? await r.json() : null;
    if (d && d.models) { _ai = d; _aiRender(); }
  } catch (e) { /* the next round tries again */ }
  const busy = _aiOpen() || (_ai && _ai.download.state === 'downloading');
  _aiStateTimer = setTimeout(aiLoad, busy ? AI_BUSY_MS : AI_STATE_MS);
}

function openAi() {
  _aiAsk = null;
  document.getElementById('ai-error').textContent = '';
  document.getElementById('ai-modal').classList.add('open');
  aiLoad();
}

function closeAi() {
  _aiAsk = null;                       // closing the window is a Cancel
  document.getElementById('ai-modal').classList.remove('open');
}

function _aiStatus(d) {
  const load = d.download;
  if (load.state === 'downloading') {
    const pct = load.total ? Math.min(100, Math.round(load.done / load.total * 100)) : 0;
    return 'Downloading… ' + pct + '%';
  }
  if (!d.enabled) return '';
  if (d.missing) return "The AI's files are missing. Motion detection records everything until they are downloaded again.";
  if (d.problem === 'starting') return 'The AI is starting.';
  if (d.problem) return 'The AI is not running (' + d.problem + '). Motion detection records everything until it is back.';
  let text = 'The AI is on.';
  if (d.overloaded) text += ' The processor is overloaded, so it checks fewer frames.';
  if (d.files_waiting) text += ' Recordings waiting to be checked: ' + d.files_waiting + '.';
  return text;
}

function _aiRender() {
  const d = _ai;
  if (!d) return;
  const by = id => document.getElementById(id);
  if (!by('ai-btn')) return;
  by('ai-btn').classList.toggle('active', !!d.enabled);
  by('ai-over-bar').style.display = d.overloaded ? 'block' : 'none';
  by('ai-miss-bar').style.display = d.missing ? 'block' : 'none';
  if (d.missing) {
    by('ai-miss-btn').style.display = d.own_missing ? 'none' : '';
    by('ai-miss-text').textContent = "The AI's files are missing, so the AI is not running. Motion detection records "
      + 'everything until they are back. ' + (d.own_missing
        ? "This model is your own: put its two files into the add-on's ai-models folder, or choose another model."
        : 'The download is about ' + d.missing_mb + ' MB.')
      + (d.download.state === 'error' ? ' The last try failed: ' + d.download.error : '');
  }
  if (!_aiOpen()) return;
  const loading = d.download.state === 'downloading';
  const model = loading ? d.download.model : (_aiAsk && _aiAsk.model) || d.model;
  by('ai-on').checked = d.enabled || loading || !!_aiAsk;
  by('ai-on').disabled = loading || !!_aiAsk;
  const sel = by('ai-model');
  const ids = d.models.map(m => m.id).join();
  if (sel.dataset.ids !== ids) {
    sel.dataset.ids = ids;
    sel.innerHTML = d.models.map(m => '<option value="' + esc(m.id) + '">' + esc(m.name) + '</option>').join('');
  }
  if (document.activeElement !== sel || loading || _aiAsk) sel.value = model;
  sel.disabled = loading || !!_aiAsk;
  const m = d.models.find(x => x.id === model);
  by('ai-model-note').textContent = m ? m.note : '';
  by('ai-ask').style.display = _aiAsk ? 'block' : 'none';
  if (_aiAsk) {
    by('ai-ask-text').textContent = 'The AI needs a download of about ' + _aiAsk.mb + ' MB, once for this model. '
      + 'After that it works without the internet. Download it now?';
  }
  by('ai-status').textContent = _aiStatus(d);
  by('ai-error').textContent = d.download.state === 'error' ? 'The download failed: ' + d.download.error : by('ai-error').textContent;
  const box = by('ai-objects');
  if (!box.children.length) {
    const tick = (id, kind, name, does) => '<label class="ai-tick"><input type="checkbox" id="' + id + kind
      + '" onchange="' + does + '" aria-label="' + (id === 'ai-obj-' ? 'Record: ' : 'Alert: ') + esc(name) + '"></label>';
    box.innerHTML = '<b></b><b>Record</b><b>Alert</b>' + AI_OBJECTS.map(([id, name, what]) => '<span>' + esc(name)
      + (what ? '<small>' + esc(what) + '</small>' : '') + '</span>'
      + tick('ai-obj-', id, name, 'aiObjects(this)') + tick('ai-alert-', id, name, 'aiAlerts()')
      + '<label class="ai-conf">Confidence<input type="range" min="20" max="90" step="1" id="ai-conf-' + id
      + '" aria-label="Confidence: ' + esc(name) + '" oninput="aiConf(this, false)" onchange="aiConf(this, true)">'
      + '<output id="ai-pct-' + id + '"></output></label>').join('');
  }
  for (const [id] of AI_OBJECTS) {
    const on = d.objects.includes(id), slider = by('ai-conf-' + id);
    by('ai-obj-' + id).checked = on;
    by('ai-alert-' + id).checked = on && d.alerts.includes(id);
    by('ai-alert-' + id).disabled = !on;
    slider.disabled = loading || !!_aiAsk;       // 5.0.0-rc18: they belong to the model in use, not the one asked for
    if (_aiSliding !== slider.id) {              // not while it is dragged
      slider.value = d.confidence[id];
      by('ai-pct-' + id).textContent = d.confidence[id] + '%';
    }
  }
  by('ai-push').checked = d.alert_push;
  by('ai-raw').checked = d.save_raw;
  by('ai-small').checked = d.small_motion;
  by('ai-boxes').checked = d.boxes;
  by('ai-cams').innerHTML = !d.enabled ? '' : '<div class="ai-head">Cameras</div>' + (d.cameras.length
    ? d.cameras.map(c => {
        const cam = cameras.find(x => x.id === c.id);
        const what = c.mode === 'file' ? 'Only a 4K stream: recordings are checked afterward'
          : c.awake ? 'Following movement, ' + c.fps.toFixed(1) + ' frames a second' : 'Nothing moves';
        return '<div class="ai-cam"><span>' + esc(cam ? displayName(cam) : c.id) + '</span><span>' + esc(what) + '</span></div>';
      }).join('')
    : '<div class="cs-help">No camera has motion detection on. The AI checks the cameras that have it on.</div>');
}

async function aiSet(change) {
  document.getElementById('ai-error').textContent = '';
  try {
    const r = await fetch(BASE + '/api/ai', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                             body: JSON.stringify(change)});
    const d = await r.json();
    if (r.status === 409 && d.need_download) {
      _aiAsk = {model: change.model || _ai.model, mb: d.mb};
    } else if (!r.ok) {
      document.getElementById('ai-error').textContent = 'Not saved: ' + (d.error || r.status);
    } else _ai = d;
  } catch (e) { document.getElementById('ai-error').textContent = 'Not saved: ' + e; }
  _aiRender();
  if (_aiAsk) document.getElementById('ai-ask').scrollIntoView({block: 'nearest'});
  else aiLoad();
}

function aiSwitch() { aiSet({enabled: document.getElementById('ai-on').checked}); }
function aiModel()  { aiSet({model: document.getElementById('ai-model').value}); }

function aiAnswer(yes) {
  const ask = _aiAsk;
  _aiAsk = null;
  if (yes && ask) aiSet({enabled: true, model: ask.model, download: true});
  else _aiRender();                    // the switch and the model go back to what they were
}

function aiAgain() { aiSet({enabled: true, model: _ai.model, download: true}); }

function aiObjects(box) {
  const objects = AI_OBJECTS.map(o => o[0]).filter(id => document.getElementById('ai-obj-' + id).checked);
  if (!objects.length) {
    box.checked = true;
    document.getElementById('ai-error').textContent = 'Choose at least one to record. To record without the AI, turn it off.';
    return;
  }
  aiSet({objects});
}

// 5.0.0-rc9 (C50): a type whose Record is off keeps its Alert choice for later
function aiAlerts() {
  aiSet({alerts: AI_OBJECTS.map(o => o[0]).filter(id => _ai.objects.includes(id)
    ? document.getElementById('ai-alert-' + id).checked : _ai.alerts.includes(id))});
}

let _aiSliding = null;
function aiConf(slider, done) {
  const id = slider.id.slice('ai-conf-'.length), pct = Math.round(Number(slider.value));
  document.getElementById('ai-pct-' + id).textContent = pct + '%';
  _aiSliding = done ? null : slider.id;
  if (done) { _ai.confidence[id] = pct; aiSet({confidence: {[id]: pct}}); }
}

/* 5.0.0-rc9 (C50): what an alert links to. Home Assistant's address says /app/<id>/camera/<camera>
 * (the button), since 5.0.0-rc10 /app/<id>/recording/<name> (the other button), or /app/<id>/notifications (a tap on the phone); the word is taken off again. */
function _alertLink() {
  let top;
  try {
    top = window.top;
    if (!top || top === window || top.location.origin !== window.location.origin) return;
    const m = top.location.pathname.match(/^(\/app\/[^\/]+)\/(notifications|(camera|recording)\/([^\/]+))$/);
    if (!m) return;
    top.history.replaceState(top.history.state, '', m[1]);
    if (!m[4]) {
      const main = top.document.querySelector('home-assistant')?.shadowRoot?.querySelector('home-assistant-main');
      main?.dispatchEvent(new CustomEvent('hass-show-notifications', {bubbles: true, composed: true}));
      return;
    }
    const what = decodeURIComponent(m[4]);
    if (m[3] === 'recording') openRecording(what);
    else { playerClose(); _openLinked(what, 0); }
  } catch (e) { /* another origin, or no Home Assistant around the page */ }
}

function _openLinked(camId, tries) {              // the camera list may still be loading
  if (cameras.some(c => c.id === camId)) openFocus(camId);
  else if (tries < 20) setTimeout(() => _openLinked(camId, tries + 1), 500);
}

function _alertLinkMoved() { setTimeout(_alertLink, 0); }
try {
  if (window.top !== window) {
    window.top.addEventListener('location-changed', _alertLinkMoved);
    window.addEventListener('pagehide', () => window.top.removeEventListener('location-changed', _alertLinkMoved));
  }
} catch (e) { /* another origin */ }
_alertLinkMoved();        // 5.0.0-rc11: once the whole script has run; the player's part comes further down

/* The follow-boxes: from the newest frame the AI checked, so they can trail
 * something fast. Only around what moves. Off costs nothing. */
function _aiBoxes(boxes, r) {
  return (boxes || []).filter(b => b.active).map(b => {
    const x = b.box[0] * r.width, y = b.box[1] * r.height;
    const w = (b.box[2] - b.box[0]) * r.width, h = (b.box[3] - b.box[1]) * r.height;
    return '<rect class="ai-' + esc(b.kind) + '" x="' + x.toFixed(1)
         + '" y="' + y.toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + h.toFixed(1) + '"/>'
         + '<text x="' + x.toFixed(1) + '" y="' + Math.max(12, y - 4).toFixed(1) + '">'
         + esc((AI_KIND_NAME[b.kind] || b.kind) + ' ' + Math.round(b.score * 100) + '%') + '</text>';
  }).join('');
}

function _aiHide() {
  const svg = document.getElementById('ai-svg');
  if (svg) { svg.style.display = 'none'; svg.innerHTML = ''; }
}

async function _aiPoll() {
  const camId = _focusCamId;
  let wait = AI_IDLE_MS;
  if (camId && _ai && _ai.enabled && _ai.boxes && !document.hidden && !_ze) {
    try {
      const d = await (await fetch(BASE + '/api/cameras/' + encodeURIComponent(camId) + '/ai')).json();
      if (camId === _focusCamId && !d.off && d.boxes.length) {
        const r = _zoneRect(), svg = document.getElementById('ai-svg');
        Object.assign(svg.style, {left: r.left + 'px', top: r.top + 'px', width: r.width + 'px',
                                  height: r.height + 'px', display: 'block'});
        svg.setAttribute('viewBox', '0 0 ' + r.width + ' ' + r.height);
        svg.innerHTML = _aiBoxes(d.boxes, r);
      } else _aiHide();
      wait = AI_POLL_MS;
    } catch (e) { _aiHide(); }
  } else _aiHide();
  _aiTimer = setTimeout(_aiPoll, wait);
}
_aiTimer = setTimeout(_aiPoll, AI_IDLE_MS);
_aiStateTimer = setTimeout(aiLoad, 1500);

function _zoneShowOff() {
  _zoneShow = null;
  if (_ze) return;
  const svg = document.getElementById('zone-svg');
  svg.style.display = 'none';
  svg.innerHTML = '';
}

window.addEventListener('resize', () => { if (_ze || _zoneShow) _zoneLayout(); });
// Another stream of the camera can have another shape: the outlines follow the
// video's own size. The event does not bubble, so it is caught on the way down.
document.addEventListener('resize', () => { if (_ze || _zoneShow) _zoneLayout(); }, true);

/* ── The player (5.0.0-rc10, C51) ────────────────────────────────────────────
 * Plays a recording and draws what the AI saw over it, from the small file
 * beside the video. The video is never changed. The AI checks a few frames a
 * second, so a box moves evenly between two checks and can trail something fast.
 * A box: recognized and moving, this names the recording. What stood still gets none
 * (CrystalHeeler, 2026-12-30); the file beside the video still has it. */
const PL_JOIN_S = 1, PL_HOLD_S = 0.6, PL_FIND_MS = 3000;
let _pl = null;          // {list, at, path, objs, wait}
let _plBoxes = true;

const _plEl = id => document.getElementById('pl-' + id);
const _plTime = s => { s = Math.max(0, Math.floor(s || 0)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
const plIsVideo = name => /\.(mp4|mkv)$/i.test(name);

// where one object is at time t: [score, x1, y1, x2, y2, counted], or null
function plAt(finds, t) {
  let i = -1;
  while (i + 1 < finds.length && finds[i + 1][0] <= t) i++;
  if (i < 0) return null;
  const a = finds[i], b = finds[i + 1];
  if (b && b[0] - a[0] <= PL_JOIN_S) {
    const r = (t - a[0]) / Math.max(b[0] - a[0], 0.001);
    return [a[1], ...[2, 3, 4, 5].map(n => a[n] + (b[n] - a[n]) * r), a[6]];
  }
  return t - a[0] <= PL_HOLD_S ? a.slice(1) : null;
}

// the parts of the recording in which something counted: [[from, to], ...]
function plMarks(objs) {
  const at = objs.flatMap(o => o.finds.filter(f => f[6]).map(f => f[0])).sort((a, b) => a - b);
  const out = [];
  at.forEach(t => {
    if (out.length && t - out[out.length - 1][1] <= PL_JOIN_S) out[out.length - 1][1] = t;
    else out.push([t, t]);
  });
  return out;
}

/* 5.0.0 (C52): Ignore. A click on a box asks; from then on that type, at about that size and in
 * that spot, does not count on this camera (anycam_ignore.py). The player hides such boxes in
 * older recordings too, by the same rule; the files keep what they say. */
const IGN_NAME = {carried: 'carried object', sports: 'sports item', electronics: 'electronic device'};
const PL_TAP = 44;                  // a box is at least this large under a finger
const ignName = kind => IGN_NAME[kind] || kind;

function ignOver(a, b) {
  const w = Math.min(a[2], b[2]) - Math.max(a[0], b[0]), h = Math.min(a[3], b[3]) - Math.max(a[1], b[1]);
  if (w <= 0 || h <= 0) return 0;
  const size = q => (q[2] - q[0]) * (q[3] - q[1]);
  return w * h / (size(a) + size(b) - w * h);
}

// what was seen, without what is ignored
function ignSift(objs, ign) {
  if (!objs || !ign || !ign.items.length) return objs;
  return objs.map(o => ({...o, finds: o.finds.map(f => f[6] && ign.items.some(
    i => i.kind === o.kind && ignOver(i.box, f.slice(2, 6)) >= ign.share) ? [...f.slice(0, 6), 0] : f)}));
}

async function ignAsk(method, asked) {
  const get = method !== 'POST';
  const r = await fetch(BASE + '/api/ignored' + (get ? '?' + new URLSearchParams(asked) : ''),
    get ? {method} : {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(asked)});
  const d = await r.json();
  if (!r.ok) throw new Error(d.error || r.status);
  return d;
}

// the smallest box under this point: {kind, box}, or null
function plBoxAt(objs, t, x, y, w, h) {
  let best = null;
  for (const o of objs) {
    const f = plAt(o.finds, t);
    if (!f || !f[5]) continue;
    const bw = (f[3] - f[1]) * w, bh = (f[4] - f[2]) * h;
    const rx = Math.max(0, PL_TAP - bw) / 2, ry = Math.max(0, PL_TAP - bh) / 2;
    if (x < f[1] * w - rx || x > f[3] * w + rx || y < f[2] * h - ry || y > f[4] * h + ry) continue;
    if (!best || bw * bh < best.size) best = {kind: o.kind, box: f.slice(1, 5), size: bw * bh};
  }
  return best;
}

function plSvg(objs, t, w, h) {
  return objs.map(o => {
    const f = plAt(o.finds, t);
    if (!f || !f[5]) return '';
    const name = AI_KIND_NAME[o.kind] || o.kind;
    const text = name[0].toUpperCase() + name.slice(1) + ' ' + Math.round(f[0] * 100) + '%';
    const x = f[1] * w, y = f[2] * h, bw = (f[3] - f[1]) * w, bh = (f[4] - f[2]) * h, tw = text.length * 7.4 + 10;
    const tx = Math.max(0, Math.min(w - tw, x - 1)), ty = y < 20 ? y + bh + 1 : y - 20;
    const n = v => v.toFixed(1);
    return '<g><rect class="pl-b" x="' + n(x) + '" y="' + n(y) + '" width="' + n(bw)
         + '" height="' + n(bh) + '"/><rect class="pl-l" x="' + n(tx) + '" y="' + n(ty) + '" width="' + n(tw)
         + '" height="19"/><text x="' + n(tx + 5) + '" y="' + n(ty + 14) + '">' + esc(text) + '</text></g>';
  }).join('');
}

function _plDraw() {
  if (!_pl) return;
  const v = _plEl('video'), svg = _plEl('svg'), len = v.duration || 0;
  const t = v.currentTime || 0;
  if (!_pl.drag) _plEl('seek').value = len ? t / len * 1000 : 0;
  _plEl('time').textContent = _plTime(t) + ' / ' + _plTime(len);
  const r = v.getBoundingClientRect();
  svg.setAttribute('viewBox', '0 0 ' + (r.width || 1) + ' ' + (r.height || 1));
  svg.innerHTML = _plBoxes && _pl.objs && !_pl.bad ? plSvg(_pl.objs, t, r.width, r.height) : '';
  if (_pl.ask) {
    const b = _pl.ask.box;
    svg.innerHTML += '<rect class="pl-b pl-sel" x="' + b[0] * r.width + '" y="' + b[1] * r.height
      + '" width="' + (b[2] - b[0]) * r.width + '" height="' + (b[3] - b[1]) * r.height + '"/>';
  }
}
function _plLoop() {
  if (!_pl) return;
  _plDraw();
  requestAnimationFrame(_plLoop);
}

function _plState() {
  if (!_pl) return;
  const v = _plEl('video'), marks = _plEl('marks'), len = v.duration || 0;
  _plEl('pp').classList.toggle('pl-on', !v.paused);
  _plEl('pp').setAttribute('aria-label', v.paused ? 'Play' : 'Pause');
  _plEl('boxes').disabled = !(_pl.objs && !_pl.bad);
  _plEl('boxes').setAttribute('aria-checked', String(!!(_plBoxes && _pl.objs && !_pl.bad)));
  marks.innerHTML = _pl.objs && len ? plMarks(_pl.objs).map(m => '<i style="left:' + Math.min(100, m[0] / len * 100).toFixed(2)
    + '%;width:' + Math.max(0.6, (Math.min(m[1], len) - m[0]) / len * 100).toFixed(2) + '%"></i>').join('') : '';
  _plEl('prev').disabled = _pl.at <= 0;
  _plEl('next').disabled = _pl.at < 0 || _pl.at >= _pl.list.length - 1;
  _plHint();
}

function _plHint() {
  const pl = _pl, asking = !!pl.ask, marks = pl.objs ? plMarks(pl.objs).length : 0;
  _plEl('ask').style.display = asking ? '' : 'none';
  _plEl('box').classList.toggle('pl-asking', asking);
  for (const id of ['hint', 'track', 'ctl']) _plEl(id).style.display = asking ? 'none' : '';
  let html = '';
  if (pl.told) {
    html = '<span>' + esc(ignName(pl.told.kind)[0].toUpperCase() + ignName(pl.told.kind).slice(1)) + ' ignored here.</span>'
      + '<button onclick="plIgnoreUndo()">Undo</button><button onclick="plIgnoreList()">See the list</button>';
  } else if (pl.error) html = '<span>' + esc(pl.error) + '</span>';
  else if (pl.ign && pl.ign.camera && _plBoxes && !pl.bad) {
    if (marks) html = 'Click a wrong box to ignore it.';
    else if (plMarks(pl.raw || []).length) html = 'Everything recognized here is ignored.';
  }
  if (_plEl('hint').innerHTML !== html) _plEl('hint').innerHTML = html;
}

function _plUnder(e) {
  const pl = _pl, v = _plEl('video'), r = v.getBoundingClientRect();
  if (!pl || pl.ask || pl.bad || !_plBoxes || !pl.objs || !pl.ign || !pl.ign.camera) return null;
  return plBoxAt(pl.objs, v.currentTime || 0, e.clientX - r.left, e.clientY - r.top, r.width, r.height);
}

function plOver(e) { _plEl('video').classList.toggle('pl-hit', !!_plUnder(e)); }

// a click on a box asks, anywhere else plays or pauses
function plTap(e) {
  if (!_pl || _pl.ask) return;
  const under = _plUnder(e);
  if (!under) { plToggle(); return; }
  _plEl('video').pause();
  _pl.ask = under;
  _pl.told = _pl.error = null;
  const cam = cameras.find(c => c.id === _pl.ign.camera), kind = ignName(under.kind), a = /^[aeiou]/.test(kind) ? 'An ' : 'A ';
  _plEl('ask-title').textContent = 'Ignore this ' + kind + ' here?';
  _plEl('ask-text').textContent = a + kind + ' of about this size in this spot on ' + (cam ? displayName(cam) : _pl.ign.camera)
    + " won't count any more: no recording and no alert because of it. Everything else still counts.";
  _plEl('ask-care').textContent = 'Careful: a real ' + kind + ' of about this size in this spot can be ignored too, until '
    + (under.kind === 'person' ? 'they step' : 'it moves') + " away. AnyCam can't tell them apart.";
  _plEl('ask-yes').textContent = 'Ignore ' + kind + ' here';
  _plEl('ask-yes').disabled = false;
  _plEl('ask-error').textContent = '';
  _plState();
  _plEl('ask-no').focus({preventScroll: true});
  _plEl('ask-btns').scrollIntoView({block: 'nearest'});
}

function plIgnoreNo() { if (_pl) { _pl.ask = null; _plState(); } }

// a small picture of it for the list; without one the list still works
function _plPic(box) {
  try {
    const v = _plEl('video'), c = document.createElement('canvas'), W = v.videoWidth, H = v.videoHeight;
    const side = Math.max((box[2] - box[0]) * W, (box[3] - box[1]) * H) * 1.15;
    c.width = c.height = 96;
    c.getContext('2d').drawImage(v, (box[0] + box[2]) / 2 * W - side / 2, (box[1] + box[3]) / 2 * H - side / 2, side, side, 0, 0, 96, 96);
    return c.toDataURL('image/jpeg', .8);
  } catch (e) { return null; }
}

function _plIgnored(pl, d) {
  pl.ign = d;
  pl.objs = ignSift(pl.raw, d);
}

async function plIgnore() {
  const pl = _pl, ask = pl && pl.ask;
  if (!ask) return;
  _plEl('ask-yes').disabled = true;
  try {
    const d = await ignAsk('POST', {path: pl.path, kind: ask.kind, box: ask.box, pic: _plPic(ask.box)});
    _plIgnored(pl, d);
    pl.told = {id: d.added, kind: ask.kind};
    pl.ask = null;
  } catch (e) {
    if (_pl === pl) { _plEl('ask-error').textContent = 'Not saved: ' + e.message; _plEl('ask-yes').disabled = false; }
    return;
  }
  if (_pl === pl) _plState();
}

async function plIgnoreUndo() {
  const pl = _pl;
  if (!pl || !pl.told) return;
  try {
    _plIgnored(pl, await ignAsk('DELETE', {camera: pl.ign.camera, id: pl.told.id}));
    pl.told = null;
  } catch (e) { pl.told = null; pl.error = 'Not undone: ' + e.message; }
  if (_pl === pl) _plState();
}

function plIgnoreList() {
  const cam = _pl && _pl.ign.camera;
  playerClose();
  if (cam) openCamSettings(cam);
}

function _plNote(text) {
  _plEl('note').textContent = text || '';
  _plEl('note').style.display = text ? '' : 'none';
}
function _plBig(text, download) {
  _plEl('big').style.display = text ? '' : 'none';
  _plEl('big-text').textContent = text || '';
  _plEl('dl').style.display = download ? '' : 'none';
}

function _plShow() {
  const wasOpen = _plEl('overlay').style.display !== 'none';
  _plEl('overlay').style.display = 'flex';
  if (!wasOpen) { cardLivePauseAll(true); requestAnimationFrame(_plLoop); }
}

// list: the paths of the files around it, for Previous and Next
async function playerOpen(path, list) {
  const pl = _pl = {list: list || [], at: (list || []).indexOf(path), path, objs: null, bad: false, drag: false,
                    raw: null, ign: null, ask: null, told: null, error: null};
  _plShow();
  const v = _plEl('video'), q = 'path=' + encodeURIComponent(path);
  _plEl('name').textContent = _plEl('name').title = path.split('/').pop();
  _plEl('dl').href = BASE + '/api/storage/download?' + q;
  _plBig('');
  _plNote('');
  _plState();
  v.src = BASE + '/api/storage/download?' + q;
  const go = v.play();
  if (go) go.catch(() => {});             // the browser wants a tap first: the Play button is there
  let objs = null;
  try {
    const r = await fetch(BASE + '/api/storage/boxes?' + q);
    if (r.ok) objs = (await r.json()).objects;
  } catch (e) { /* plays without */ }
  if (_pl !== pl) return;
  pl.raw = pl.objs = objs;
  if (objs) {
    try {
      const d = await ignAsk('GET', {path});
      if (_pl !== pl) return;
      _plIgnored(pl, d);
    } catch (e) { if (_pl !== pl) return; }    // plays with every box
  }
  _plNote(!objs ? 'No boxes were saved for this recording.'
    : plMarks(objs).length ? '' : 'The AI recognized nothing that moved here.');
  _plState();
}

function playerClose() {
  if (!_pl) return;
  _pl = null;
  const v = _plEl('video');
  v.pause();
  v.removeAttribute('src');
  v.load();
  _plEl('overlay').style.display = 'none';
  _plEl('svg').innerHTML = '';
  if (!_focusCamId) cardLivePauseAll(false);
}

async function _plFailed() {
  const pl = _pl;
  if (!pl || !pl.path || pl.bad) return;
  pl.bad = true;
  let there = true;
  try {
    there = (await fetch(BASE + '/api/storage/download?path=' + encodeURIComponent(pl.path), {headers: {Range: 'bytes=0-0'}})).ok;
  } catch (e) { /* no answer: say what the browser said */ }
  if (_pl !== pl) return;
  _plNote('');
  _plBig(there ? "This browser can't play this recording's video format."
               : 'This recording is not there any more, or it just got its final name. Refresh the list.', there);
  _plState();
}

function plStep(d) {
  const path = _pl && _pl.list[_pl.at + d];
  if (_pl && _pl.at >= 0 && path) playerOpen(path, _pl.list);
}
function plToggle() {
  const v = _plEl('video');
  if (_pl) _pl.told = _pl.error = null;
  if (!v.paused) v.pause();
  else { const go = v.play(); if (go) go.catch(() => {}); }
}
function plSeek(el, done) {
  const v = _plEl('video');
  _pl.drag = !done;
  if (v.duration) v.currentTime = el.value / 1000 * v.duration;
}
function plBoxes() { _plBoxes = !_plBoxes; _plState(); }

// an alert's Watch recording: it opens once the recording has ended
async function openRecording(name) {
  const pl = _pl = {list: [], at: -1, path: null, objs: null, bad: true, drag: false};
  _plShow();
  _plEl('name').textContent = _plEl('name').title = name;
  _plNote('');
  _plBig('Looking for the recording…');
  _plState();
  while (_pl === pl) {
    let d = null;
    try { d = await (await fetch(BASE + '/api/storage/find?rec=' + encodeURIComponent(name))).json(); } catch (e) { /* again */ }
    if (_pl !== pl) return;
    if (d && d.state === 'ready') { playerOpen(d.path); return; }
    if (d && d.state !== 'recording') {
      _plBig('This recording is not on this device any more. It was deleted, renamed or uploaded.');
      return;
    }
    _plBig(d ? 'AnyCam is still recording this. It opens here when it has ended.' : 'AnyCam does not answer. Trying again…');
    await new Promise(r => setTimeout(r, PL_FIND_MS));
  }
}

document.addEventListener('keydown', e => { if (e.key === 'Escape' && _pl) { if (_pl.ask) plIgnoreNo(); else playerClose(); } });
function plMeta(v) {                     // the video element's own events, from the page
  if (!_pl) return;
  if (!v.videoWidth) { _plFailed(); return; }      // it would play the sound only
  _plEl('box').style.setProperty('--ar', (v.videoWidth / v.videoHeight).toFixed(4));
  _plState();
}

/* ── Storage browser ─────────────────────────────────────────────────────── */
let _storageData    = null;
let _dragSrc        = null;   // {path, folder} of file being dragged

async function loadStorage() {
  document.getElementById('storage-list').innerHTML
    = '<p style="color:var(--text-dim);padding:24px">Loading...</p>';
  try {
    const d = await (await fetch(BASE + '/api/storage')).json();
    _storageData = d;
    renderStorage(d);
  } catch(e) {
    document.getElementById('storage-list').innerHTML
      = '<p style="color:var(--red)">Error loading storage: ' + esc(String(e)) + '</p>';
  }
}



function storDragStart(e, path, folder) {
  _dragSrc = {path, folder};
  e.dataTransfer.effectAllowed = 'move';
}

async function storDrop(e, dstFolder) {
  e.preventDefault();
  if (!_dragSrc || _dragSrc.folder === dstFolder) return;
  const r = await fetch(BASE + '/api/storage/move', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({src_path: _dragSrc.path, dst_folder: dstFolder})
  });
  if (r.ok) { showToast('Moved to ' + dstFolder); loadStorage(); }
  else {
    const d = await r.json().catch(() => ({}));
    showToast('Not moved: ' + (d.error || 'no answer from the addon'), true);
  }
  _dragSrc = null;
}

async function storDeleteFile(path) {
  if (!confirm('Delete ' + path.split('/').pop() + '?')) return;
  const r = await fetch(BASE + '/api/storage/file', {
    method: 'DELETE', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({path})
  });
  if (r.ok) { showToast('Deleted'); loadStorage(); }
  else showToast('Delete failed', true);
}

function storRenameFile(path, oldName) {
  const newName = prompt('Rename file:', oldName);
  if (!newName || newName === oldName) return;
  fetch(BASE + '/api/storage/rename', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({old_path: path, new_name: newName})
  }).then(r => { if (r.ok) { showToast('Renamed'); loadStorage(); } else showToast('Rename failed', true); });
}

function storRenameFolder(folder) {
  const newName = prompt('Rename folder:', folder);
  if (!newName || newName === folder) return;
  fetch(BASE + '/api/storage/rename', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({old_path: folder, new_name: newName})
  }).then(r => { if (r.ok) { showToast('Renamed'); loadStorage(); } else showToast('Rename failed', true); });
}

/* ── Toast notification ──────────────────────────────────────────────────── */
let _toastTimer = null;
function showToast(msg, isError = false) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.style.background  = isError ? 'var(--red)' : 'var(--primary)';
  t.style.display     = 'block';
  t.style.opacity     = '1';
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => {
    t.style.opacity = '0';
    setTimeout(() => { t.style.display = 'none'; }, 300);
  // 2.4.0-rc2.8: 2500ms → 7000ms. The Deep Re-Probe completion toast
  // ("🔒 N locked stream(s) found", "no streams found", etc.) was
  // disappearing before users could read it. 7s gives enough time
  // to read a one-line message comfortably without lingering long
  // enough to feel obstructive.
  }, 7000);
}



/* ── Camera grid ───────────────────────────────────────────────────────────── */
// 2.4.0-rc3.3 (Camera Cards Fixed Position): cards used to swap positions
// when a user logged into a camera. Root cause: login changes the camera's
// ID (e.g. "10.0.0.22_onvif" → "10.0.0.22_onvif_MainStreamProfileToken")
// and the prior renderGrid logic matched by ID alone. The old ID disappeared
// from the cameras array, the corresponding DOM card was removed, and the
// new ID's card got appendChild'd at the end — visible as a "swap" since
// the old card vanished and a new one appeared in a different slot.
//
// Fix: match cards by a stable key derived from the camera's IP:port,
// which doesn't change across login. When an existing card's ID has
// changed (because the same IP:port now has a profile-tokened ID), we
// update its dataset.id in place and re-render its content — DOM
// position is naturally preserved because we never remove-and-re-append.
//
// Future drag-to-reorder feature can persist a user-set order in
// localStorage by capturing the DOM order of [data-stable-key] values
// and replaying it as a sort comparator at the top of renderGrid.
function _stableCardKey(cam) {
  // ip:port survives login (which mutates id but not network identity).
  // Falls back to id-as-key if a camera somehow has no ip (synthetic
  // entries during testing / dev), preserving old behavior in that edge.
  //
  // 2.5.0-rc1.7: append a #chN suffix when cam.channel is set, so multi-
  // channel DVR cards (Lorex/Dahua family) all sharing one ip:port get
  // distinct stable_keys. Without this, all 8 channel cards collapse
  // onto the same key — renderGrid's cardsByKey lookup returns the same
  // DOM element on every iteration, the loop overwrites that one card's
  // content with each iteration's HTML, and the new-card-append path is
  // never reached. Field-confirmed in 2.5.0-rc1.6 log: cred-auth
  // registered 7 channel cards in CAMERAS, +8s reload's renderGrid
  // collapsed them into one DOM card showing ch8's content (last
  // iteration wins). Only ch8 was [data-snap]'d, only ch8 was polled,
  // ch2-ch7 + parent idled out at 30s without ever being rendered.
  // Non-DVR cards have no `channel` field so they keep plain ip:port —
  // the rc3.3 fixed-position-on-login behaviour is preserved.
  if (cam.ip) {
    let key = cam.ip + ':' + (cam.port || '');
    if (cam.channel) key += '#ch' + cam.channel;
    return key;
  }
  return 'id:' + cam.id;
}

function renderGrid() {
  const grid  = document.getElementById('cam-grid');
  const empty = document.getElementById('empty-state');
  const count = document.getElementById('cam-count');
  count.textContent = '';   // device count shown in scan status bar — not duplicated here
  empty.style.display = cameras.length ? 'none' : '';

  // Build maps from existing DOM cards. cardsByKey is the primary lookup
  // (matches across login ID changes); cardsById covers the legacy edge
  // where an old card was rendered before the dataset.stableKey attribute
  // was introduced (first render after upgrade).
  const cardsByKey = new Map();
  const cardsById  = new Map();
  [...grid.querySelectorAll('.camera-card')].forEach(c => {
    if (c.dataset.id)        cardsById.set(c.dataset.id, c);
    if (c.dataset.stableKey) cardsByKey.set(c.dataset.stableKey, c);
  });

  const seenKeys = new Set();
  cameras.forEach(cam => {
    const key = _stableCardKey(cam);
    seenKeys.add(key);
    // Prefer key match (handles login ID change). Fall back to id match
    // (handles first render or stable_key-less legacy cards).
    let card = cardsByKey.get(key) || cardsById.get(cam.id);
    if (card) {
      // Existing card — update in place, preserving DOM position.
      if (card.dataset.id !== cam.id) {
        // ID changed (typical: login added a profile token). Preserve
        // position, update DOM identity, stop the old snap loop.
        stopSnap(card.dataset.id);
        card.dataset.id = cam.id;
      }
      card.dataset.stableKey = key;
      // Mirror updateCard's logic without re-querying — we already have
      // the element in hand.
      stopSnap(cam.id);
      card.innerHTML = cardHTML(cam);
      // uncertain class needs to be re-applied since we may have a fresh
      // verdict from the server (e.g. brand identification just ran).
      const isUncertain = (cam.verdict === 'uncertain' || cam.verdict === 'not_camera');
      card.classList.toggle('uncertain', isUncertain);
    } else {
      // New camera — append at the end. Future cards land here too.
      const newCard = buildCard(cam);
      newCard.dataset.stableKey = key;
      grid.appendChild(newCard);
    }
  });

  // Remove DOM cards whose stable key is no longer in the cameras array
  // (camera was deleted, marked not-camera, etc.). Using stable_key here
  // means a login-induced ID change does NOT trigger a removal, which is
  // the whole point of this rewrite.
  [...grid.querySelectorAll('.camera-card')].forEach(c => {
    const k = c.dataset.stableKey || ('id:' + c.dataset.id);
    if (!seenKeys.has(k)) c.remove();
  });

  _cardOrderApply(grid);
  grid.querySelectorAll('video[data-hls]').forEach(v => { if (!v._hls) initHls(v); });
  initSnaps();   // start polling for any newly added data-snap images
  cardLivePrune();
}

/* ── 3.1.0 (D3): drag a card to move it; one order for every viewer ───────
 * The add-on saves the order (/api/card_order) and sends the cameras in
 * it, so every viewer sees the same order at the next load. The drag uses
 * pointer events, which work with a mouse and with a finger. The card
 * moves once, when it is dropped: moving a card restarts its live stream.
 */
function _cardOrderApply(grid) {
  const want = cameras.map(_stableCardKey);
  const cards = [...grid.querySelectorAll('.camera-card')];
  const have = cards.map(c => c.dataset.stableKey);
  if (want.join('\n') === have.join('\n')) return;
  const byKey = new Map(cards.map(c => [c.dataset.stableKey, c]));
  want.forEach(k => { const c = byKey.get(k); if (c) grid.appendChild(c); });
}

let _cardDrag = null;   // {card, target, after}

function cardDragStart(ev, handle) {
  const card = handle.closest('.camera-card');
  if (!card || (ev.button !== undefined && ev.button !== 0)) return;
  ev.preventDefault();
  _cardDrag = {card, target: null, after: false};
  card.classList.add('drag-src');
  try { handle.setPointerCapture(ev.pointerId); } catch (e) {}
  handle.onpointermove = _cardDragMove;
  handle.onpointerup = handle.onpointercancel = e => _cardDragEnd(e, handle);
}

// 3.7.0-rc2.0 (D4): a line in the gap between two cards shows where the
// card lands, like a text cursor. Cards side by side get an upright line;
// cards stacked in one column (a phone held upright) get a level line.
function _cardStacked(target) {
  const grid = target.parentNode;
  const g = grid && grid.getBoundingClientRect ? grid.getBoundingClientRect() : null;
  return !!(g && target.getBoundingClientRect().width > g.width * 0.6);
}

function _cardDragMark(target, after) {
  const line = document.getElementById('card-drop-line');
  if (!line) return;
  if (!target) { line.style.display = 'none'; return; }
  const r = target.getBoundingClientRect();
  const cs = (typeof getComputedStyle === 'function' && target.parentNode)
    ? getComputedStyle(target.parentNode) : null;
  const gap = parseFloat(cs && (cs.columnGap || cs.gap)) || 16;
  if (_cardStacked(target)) {
    const y = after ? r.top + r.height + gap / 2 : r.top - gap / 2;
    Object.assign(line.style, {display: 'block', left: r.left + 'px', top: (y - 2) + 'px',
                               width: r.width + 'px', height: '4px'});
  } else {
    const x = after ? r.left + r.width + gap / 2 : r.left - gap / 2;
    Object.assign(line.style, {display: 'block', left: (x - 2) + 'px', top: r.top + 'px',
                               width: '4px', height: r.height + 'px'});
  }
}

function _cardDragMove(ev) {
  if (!_cardDrag) return;
  const under = document.elementFromPoint(ev.clientX, ev.clientY);
  const target = under && under.closest('.camera-card');
  if (!target || target === _cardDrag.card) { _cardDrag.target = null; _cardDragMark(null); return; }
  const r = target.getBoundingClientRect();
  _cardDrag.target = target;
  _cardDrag.after = _cardStacked(target) ? ev.clientY > r.top + r.height / 2
                                         : ev.clientX > r.left + r.width / 2;
  _cardDragMark(target, _cardDrag.after);
}

function _cardDragEnd(ev, handle) {
  const d = _cardDrag;
  _cardDrag = null;
  handle.onpointermove = handle.onpointerup = handle.onpointercancel = null;
  _cardDragMark(null);
  if (!d) return;
  d.card.classList.remove('drag-src');
  if (ev.type !== 'pointerup' || !d.target) return;
  d.target.parentNode.insertBefore(d.card, d.after ? d.target.nextSibling : d.target);
  cardOrderSave();
}

// Send the order on screen to the add-on, and keep `cameras` in it, so the
// next renderGrid does not move the cards back.
async function cardOrderSave() {
  const grid = document.getElementById('cam-grid');
  const keys = [...grid.querySelectorAll('.camera-card')].map(c => c.dataset.stableKey).filter(Boolean);
  const rank = new Map(keys.map((k, i) => [k, i]));
  cameras.sort((a, b) => (rank.get(_stableCardKey(a)) ?? 1e9) - (rank.get(_stableCardKey(b)) ?? 1e9));
  try {
    const r = await fetch(BASE + '/api/card_order', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({order: keys}),
    });
    if (!r.ok) throw new Error('HTTP ' + r.status);
  } catch (e) { showToast('The card order could not be saved', true); }
}

function buildCard(cam) {
  const d = document.createElement('div');
  d.className = 'camera-card' + (cam.verdict === 'uncertain' || cam.verdict === 'not_camera' ? ' uncertain' : '')
              + (_recording[cam.id] ? ' card-rec' : '');
  d.dataset.id = cam.id;
  // 2.4.0-rc3.3: stable_key set on creation so the ID-change-preserving
  // matcher in renderGrid finds this card on next update.
  d.dataset.stableKey = _stableCardKey(cam);
  d.innerHTML = cardHTML(cam);
  return d;
}
function updateCard(cam) {
  const c = document.querySelector('[data-id="' + cam.id + '"]');
  if (c) {
    stopSnap(cam.id);   // stop any existing snap loop for this card
    c.innerHTML = cardHTML(cam);
    initSnaps();        // restart if card now has a data-snap image
  }
}

function dotClass(cam) {
  if (cam.upgrade_missing)                 return 'dot-upgrade';
  if (cam.status === 'ready')              return 'dot-ready';
  if (cam.status === 'info')               return 'dot-info';
  if (cam.verdict === 'uncertain' ||
      cam.verdict === 'not_camera')        return 'dot-uncertain';
  if (cam.status === 'needs_credentials')  return 'dot-warning';
  // 2.4.0-rc2.2 — authenticating_throttled is a transient state during
  // the rate-limited auth window (~30s on rate_limit_per_ip_tcp brands).
  // Previously fell through to 'dot-error' (red), which was misleading
  // since the camera is mid-authentication, not failed. Now renders as
  // yellow (warning) like other transient/informational states.
  if (cam.status === 'authenticating_throttled')  return 'dot-warning';
  return 'dot-error';
}

/* rc2.5: pick the most useful port to show in the card badge.
   cam.port is the camera's primary HTTP/identification port (set at ONVIF
   discovery, often 80) and may differ from where the actual feed comes
   from (RTSP on 554, custom HTTP-snap port, etc.). Prefer the port parsed
   out of stream_url when present so the badge reflects the feed source. */
function cardPort(cam) {
  const m = (cam.stream_url || '').match(/:\/\/[^\/]*?:(\d+)/);
  return m ? m[1] : cam.port;
}

function feedHTML(cam) {
  const d = cam.display || 'proxy';

  // Post-upgrade: camera was saved but not found after upgrade scan
  if (cam.upgrade_missing)
    return '<div class="feed-placeholder">'
         + '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">'
         + '<circle cx="12" cy="12" r="10"/><path d="M4.93 4.93l14.14 14.14"/></svg>'
         + '<span style="color:var(--orange)"><strong>Not found after upgrade</strong><br>'
         + '<small style="opacity:.75">Was present before upgrade but did not respond.<br>'
         + 'May be offline, removed, or a false positive from the previous version.</small></span></div>';

  if (d === 'proxy' && cam.status === 'ready')
    // Snapshot polling: JS calls /snapshot/{id}?t=... every 125ms via startSnap().
    // Each request is a normal short HTTP round-trip — nginx/ingress handles it
    // correctly unlike long-lived multipart streams which ingress terminates early.
    return '<img class="live" data-snap="' + esc(cam.id) + '" alt="Live" style="display:none">'
         + '<div class="feed-placeholder" id="ph-' + esc(cam.id) + '">'
         + '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">'
         + '<path d="M15 10l4.553-2.069A1 1 0 0121 8.87v6.26a1 1 0 01-1.447.9L15 14"/>'
         + '<rect x="1" y="7" width="14" height="10" rx="2" ry="2"/></svg>'
         + '<span>Loading feed, please wait…</span></div>';

  if (d === 'hls' && cam.status === 'ready')
    return '<video data-hls="' + esc(cam.stream_url) + '" autoplay muted playsinline></video>';

  // 3.2.0 (C6): go2rtc plays a WebRTC (WHEP) or RTSP-over-WebSocket camera
  // live. No still pictures exist for it: data-nosnap stops the fallback.
  if (d === 'webrtc' || d === 'wsrtsp')
    return '<img class="live" data-snap="' + esc(cam.id) + '" data-nosnap="1" alt="Live" style="display:none">'
         + '<div class="feed-placeholder" id="ph-' + esc(cam.id) + '">'
         + '<span>' + (d === 'webrtc' ? 'WebRTC camera' : 'RTSP over WebSocket camera')
         + ' — starting live view…</span></div>';

  // 3.0.1 (B2): a camera built into an appliance, found by its MAC address
  if (d === 'appliance')
    return '<div class="info-overlay"><div class="pi">📷</div><strong>Camera in an appliance</strong>'
         + '<p>' + esc(cam.info || '') + '</p></div>';

  if (cam.verdict === 'uncertain' || cam.verdict === 'not_camera')
    return '<div class="feed-placeholder">'
         + '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">'
         + '<circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/>'
         + '<line x1="12" y1="16" x2="12.01" y2="16"/></svg>'
         + '<span>Unverified device<br><small>' + esc(cam.verdict_reason || '') + '</small></span></div>';

  return '<div class="feed-placeholder">'
       + '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">'
       + '<rect x="3" y="11" width="18" height="11" rx="2" ry="2"/>'
       + '<path d="M7 11V7a5 5 0 0110 0v4"/></svg>'
       + '<span>Credentials required</span></div>';
}

function identityHTML(cam) {
  const rows = [];
  // 2.6.6: protocol, IP and port moved here from the card's badges, and
  // always first (CrystalHeeler, 2026-09-30).
  if (cam.protocol) rows.push(['Protocol', ((PROTO_ICONS[cam.protocol] || '') + ' ' + cam.protocol).trim()]);
  if (cam.ip)       rows.push(['IP address', cam.ip]);
  const port = cardPort(cam);
  if (port)         rows.push(['Port', String(port)]);
  if (cam.manufacturer)   rows.push(['Manufacturer', cam.manufacturer]);
  if (cam.mac_addr) {
    const macLabel = cam.mac_addr + (cam.mac_vendor ? '  (' + cam.mac_vendor + ')' : '');
    rows.push(['MAC / OUI', macLabel]);
  }
  if (cam.page_title)     rows.push(['Page title',   cam.page_title]);
  if (cam.server_header)  rows.push(['Server',       cam.server_header]);
  // 2.4.0-rc1.0: RTSP-layer fingerprint fields, captured by the OPTIONS
  // pre-probe. Distinct from the HTTP-layer Server / Page title above.
  if (cam.rtsp_server_header) rows.push(['RTSP server', cam.rtsp_server_header]);
  if (cam.rtsp_auth_realm)    rows.push(['RTSP realm',  cam.rtsp_auth_realm]);
  if (cam.hostname && cam.hostname !== cam.ip) rows.push(['Hostname', cam.hostname]);
  if (cam.device_notes)   rows.push(['Notes',        cam.device_notes]);
  // Stream technical details (populated once credentials are accepted)
  if (cam.stream_codec) {
    const codec = cam.stream_codec.toUpperCase()
                + (cam.stream_profile ? ' (' + cam.stream_profile + ')' : '');
    rows.push(['Video codec', codec]);
  }
  if (cam.stream_width && cam.stream_height) {
    const res = cam.stream_width + 'x' + cam.stream_height
              + (cam.stream_fps ? '  @  ' + cam.stream_fps + ' fps' : '');
    rows.push(['Resolution', res]);
  }
  if (cam.stream_audio)   rows.push(['Audio codec',  cam.stream_audio.toUpperCase()]);
  if (!rows.length) rows.push(['Identity', 'Nothing known yet']);
  // 2.6.6: opened and closed by the info icon after the name (toggleIdentity),
  // in the same place the Identity box used to open. _idOpen keeps it open
  // across card redraws.
  return '<div class="id-section" data-idp="' + esc(cam.id) + '"'
    + (_idOpen[cam.id] ? '' : ' style="display:none"') + '><table class="id-table">'
    + rows.map(([k,v]) => '<tr><td class="id-key">' + esc(k) + '</td><td>' + esc(v) + '</td></tr>').join('')
    + '</table></div>';
}

const _idOpen = {};   // camId -> true while its Identity panel is open

function toggleIdentity(camId) {
  _idOpen[camId] = !_idOpen[camId];
  const open = !!_idOpen[camId];
  const panel = document.querySelector('[data-idp="' + CSS.escape(camId) + '"]');
  const btn   = document.querySelector('[data-idbtn="' + CSS.escape(camId) + '"]');
  if (panel) panel.style.display = open ? '' : 'none';
  if (btn) {
    btn.classList.toggle('open', open);
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
}

function credFormHTML(cam) {
  // 3.8.0-rc3: an appliance-camera card keeps its "Camera in an appliance"
  // overlay AND offers a login, in case the embedded camera exposes a local
  // stream with credentials. Its status is "info", not "needs_credentials".
  const _appliance = cam.display === 'appliance';
  if ((cam.status !== 'needs_credentials' && !_appliance)
      || ['webrtc','wsrtsp'].includes(cam.display)) return '';
  return '<div class="cred-form">'
    + (_appliance ? '<div class="cred-help">If this appliance\'s camera has a local login, try it:</div>' : '')
    + '<label>USERNAME</label>'
    + '<input type="text" id="u_' + cam.id + '" autocomplete="username">'
    + '<label>PASSWORD</label>'
    + '<input type="password" id="p_' + cam.id + '"'
    + ' autocomplete="current-password"'
    + ' onkeydown="if(event.key===\'Enter\')submitCreds(' + jsArg(cam.id) + ')">'
    + '<div class="cred-error" id="err_' + cam.id + '"></div>'
    + '<div class="cred-row">'
    + '<button class="btn btn-primary btn-sm" onclick="submitCreds(' + jsArg(cam.id) + ')">Connect</button>'
    + '</div></div>';
}

function cardActions(cam, clearBtn, notCamBtn) {
  if (cam.upgrade_missing) {
    return '<button class="btn btn-ghost btn-sm" onclick="confirmCamera(' + jsArg(cam.id) + ')">Keep (may be offline)</button>'
         + '<button class="btn btn-danger btn-sm" onclick="deleteCamera(' + jsArg(cam.id) + ')">Remove</button>';
  }
  const motOn = !!_motionEnabled[cam.id];
  const recOn = !!_recording[cam.id];
  // 4.0.0 (C32, answer 14): detection reduced to still pictures
  const red = motOn && !!_reducedDet[cam.id];
  const recBtn = (cam.status === 'ready' && ['proxy'].includes(cam.display || 'proxy'))
    ? '<button class="btn btn-sm ' + (recOn ? 'btn-rec-active' : (motOn ? 'btn-rec-on' : 'btn-rec-off'))
      + '" onclick="toggleMotion(' + jsArg(cam.id) + ')" title="'
      + (red ? 'Detection reduced: judged from still pictures, about one a second (see the cog)'
             : (motOn ? 'Motion recording on' : 'Enable motion recording')) + '">'
      + (recOn ? '⏺ REC' + (_recLabels[cam.id] ? ' · ' + esc(_recLabels[cam.id]) : '') : (motOn ? '⏺ Armed' : '⏺ Record')) + (red ? ' ⚠' : '') + '</button>'
    : '';
  // Globe button: opens camera web page (via Firefox addon or new tab)
  const webBtn = (cam.status === 'ready' && cam.ip)
    ? '<button class="btn btn-ghost btn-sm" onclick="openCameraPage(' + jsArg(cam.ip) + ')" title="Open camera web page">🌐</button>'
    : '';
  // 2.4.0-rc2.4: Deep Re-Probe button. Available on any card where
  // we may have skipped paths during the original scan (Layer 1 early-
  // bail OR Layer 2 skip via brand flag) AND on needs_credentials
  // cards in general (user might want to re-probe after camera reboot
  // or firmware change). Highlighted with yellow accent + extended
  // label when early_bail_reason is set, indicating we know we
  // skipped some scanning for this specific card.
  // 2.4.0-rc2.6: loud in-progress styling + min-width to prevent
  // button reflow. The rc2.5 version used `btn-ghost btn-sm` for
  // the in-progress state, which rendered as nearly-invisible faint
  // text against the dark card. The button label "Deep Re-Probe
  // (skipped paths)" is also significantly wider than "Deep Re-
  // Probe" alone, so the row reflowed when state changed. Now: all
  // three states use the SAME button width (min-width 200px), and
  // in-progress gets the same yellow accent + spinner emoji as the
  // skipped-paths state for high visibility.
  // 2.4.0-rc2.8: button is visible IFF cam.early_bail_reason is set —
  // i.e. there are actually skipped paths to resume. After Deep Re-
  // Probe completes the backend clears early_bail_reason (api_deep_
  // reprobe at line ~9189), so the button vanishes once the work is
  // done. Cards that never had skipped paths (e.g. Lorex/Dahua DVR-
  // family which has skip_layer2: True and walks Layer 1 cleanly) get
  // no button at all — there's nothing for it to do. The previous
  // rc2.6 design had a "subdued ghost" state for these cards which
  // was misleading: clicking it would launch a "fresh full probe"
  // that had no extra capability beyond what the original scan did,
  // so the user always got "no streams found" with no actionable
  // next step. The in-progress state also requires early_bail_reason
  // to remain visible — without that, the moment Deep Re-Probe
  // completes and clears the flag, the button disappears.
  let reprobeBtn = '';
  const _reprobeStyle = 'min-width:200px;text-align:center;';
  const _showReprobe = (cam.status === 'needs_credentials' || cam.verdict === 'not_camera')
                       && (cam.deep_reprobe_in_progress || cam.early_bail_reason);
  if (_showReprobe) {
    if (cam.deep_reprobe_in_progress) {
      reprobeBtn = '<button class="btn btn-sm" disabled '
        + 'style="' + _reprobeStyle
        + 'background:#3a2e1e;color:#f5b942;border:1px solid #f5b942;opacity:0.85" '
        + 'title="Deep re-probe in progress — walking the unwalked paths">'
        + '⏳ Deep Re-Probe (running)</button>';
    } else {
      reprobeBtn = '<button class="btn btn-sm" '
        + 'style="' + _reprobeStyle
        + 'background:#3a2e1e;color:#f5b942;border:1px solid #f5b942" '
        + 'onclick="deepReprobe(' + jsArg(cam.id) + ')" '
        + 'title="Resume scan from where rc2.4 fast-skipped — walks the unwalked paths">'
        + '🔍 Deep Re-Probe (skipped paths)</button>';
    }
  }
  return clearBtn + reprobeBtn + notCamBtn + recBtn + webBtn
       + '<button class="btn btn-danger btn-sm" onclick="deleteCamera(' + jsArg(cam.id) + ')">Remove</button>';
}

// 2.4.0-rc2.4: Deep Re-Probe handler. Posts to api_deep_reprobe and
// progressively updates UI status. Backend handler is synchronous over
// HTTP — total wait is whatever Layer 1 resume + Layer 2 walk take
// (5-60s typical). We update the button to a spinner during the call,
// then refresh the camera list so the result renders.
async function deepReprobe(cid) {
  const cam = (cameras || []).find(c => c.id === cid);
  // Build a status-line message; keep the user informed about which
  // stages are running.
  const reasonText = cam && cam.early_bail_reason
    ? ' (resuming from skipped paths)' : '';
  showToast('Deep Re-Probe started' + reasonText + '…');
  // Optimistically flip the in-progress flag so the button disables
  if (cam) { cam.deep_reprobe_in_progress = true; renderGrid(); }
  try {
    const r = await fetch(BASE + '/api/cameras/' + cid + '/deep_reprobe',
                         { method: 'POST' });
    const d = await r.json();
    if (!r.ok) {
      showToast('Deep Re-Probe failed: ' + (d.error || r.statusText), true);
      return;
    }
    let msg = 'Deep Re-Probe complete: ';
    if (d.found_stream) msg += '✅ working stream found';
    else if (d.locked_count > 0) msg += '🔒 ' + d.locked_count + ' locked stream(s) found';
    else msg += 'no streams found';
    showToast(msg);
  } catch (e) {
    showToast('Deep Re-Probe error: ' + e, true);
  } finally {
    // Force refresh from server so cam.* fields (early_bail_reason,
    // locked_streams, status, deep_reprobe_attempts) reflect the new
    // backend state.
    try { await loadCameras(); } catch (_) {}
  }
}
/* rc2.1: generic-name detector. ONVIF often returns boilerplate names
   like "IPCAM" or "Network Camera" instead of a real model. When the
   camera record has a manufacturer (typically set from MAC OUI lookup),
   prefer that over the generic ONVIF default. Regex anchors the entire
   string so user-given names that happen to contain "Camera" (e.g.
   "Front Porch Camera") are NOT treated as generic. */
function _isGenericCamName(s) {
  if (!s) return true;
  // 2.4.0-rc2.1: added "general" — observed on Lorex/Dahua DVRs which
  // report ONVIF Name="General" by default. Without this, the card
  // displayed "General" (the generic ONVIF name) instead of the
  // brand-identified manufacturer ("Lorex / Dahua DVR-NVR Family").
  // "generic" included for parity (similar product lines).
  if (/^(ip\s*cam(era)?|network\s*camera|camera|onvif[\s_-]*(device|camera)?|webcam|video\s*server|general|generic)$/i.test(s.trim()))
    return true;

  // 2.4.0-rc2.3: also treat auto-discovered hostnames as generic so
  // displayName falls through to the identified manufacturer instead
  // of the hostname. This fixes a long-latent bug surfaced by rc2.2's
  // faster scan: prev_name defaults to hostname when no ONVIF name is
  // available, and hostnames like "D861A8.lan" or
  // "tplink.my.house" or just an IP weren't recognized as generic.
  // Patterns covered:
  //   • Bare IPv4 (e.g. "10.0.0.13")
  //   • Reverse-DNS / ISP-provided FQDNs (e.g. "*.attlocal.net",
  //     "*.lan", "*.local", "*.home", "*.localdomain", and any user-
  //     provided local DNS suffix that the user hasn't customized
  //     per-camera). Heuristic: anything containing a dot AND looking
  //     like a domain — bare DNS labels with no user formatting.
  //   • MAC-OUI / serial-derived hostnames (uppercase hex chunks like
  //     "D861A8", "00:00:5E:00:53:09", "SN0123456789-ABCDEF012345")
  //   • mDNS-style "*.my.house" / "*.<userdomain>" auto-publish names
  // User-given names like "Front Door Camera" or "Driveway" still fail
  // the regex and remain user-displayed.
  const t = s.trim();
  // Bare IPv4
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(t)) return true;
  // Serial-style hostname WITHOUT a dot (e.g. "SN0123456789-ABCDEF012345"
  // — printer/IoT devices that publish their MAC- or serial-derived
  // hostname directly without a domain). Heuristic: 6+ uppercase
  // alphanumerics, optionally hyphenated into multiple all-caps blocks.
  // User-given names (mixed case "Front Door") fail this anchor.
  if (/^[A-Z0-9]{6,}(-[A-Z0-9]+)+$/.test(t)) return true;
  // Bare hostname-as-FQDN: contains a dot AND the leftmost label looks
  // device-derived (all caps + hex/digits, or has multiple hex segments
  // separated by hyphens). User-given short names rarely look like this.
  if (t.indexOf('.') >= 0) {
    const left = t.split('.')[0];
    // Pure hex or alphanum-uppercase first label (e.g. "D861A8",
    // "SN0123456789-ABCDEF012345", "tplink", "homeassistant"-NO that's
    // mixed case - we explicitly want "device-derived" patterns)
    if (/^[A-F0-9]{4,}$/.test(left)) return true;             // pure hex
    if (/^[A-Z0-9]{6,}(-[A-Z0-9]+)*$/.test(left)) return true; // serial-style
    // Common reverse-DNS suffixes — names ending in these are
    // auto-derived, not user-named
    if (/\.(local|lan|home|localdomain|attlocal\.net|hsd1\.[a-z]+\.comcast\.net|fios-router\.home)$/i.test(t))
      return true;
    // mDNS/local broadcast pattern: any FQDN with 3+ labels where the
    // leftmost label is all-lowercase short device-name. This catches
    // "tplink.my.house", "homeassistant.local", etc. Conservative —
    // requires the host part to be a single short lowercase token.
    if (/^[a-z][a-z0-9]{2,15}\.[a-z0-9]+(\.[a-z0-9]+)+$/i.test(t))
      return true;
  }
  return false;
}

function displayName(cam) {
  if (cam.manufacturer && _isGenericCamName(cam.name || '')) {
    return cam.manufacturer;
  }
  return cam.name || cam.hostname || cam.ip;
}

function cardHTML(cam) {
  const name     = esc(displayName(cam));
  // Lock badge: yellow key when creds not stored, green key when stored.
  // Only shown for cameras that actually involve credentials — pure-public
  // streams (e.g. open MJPEG with no auth) get no badge.
  const _showLock = cam.has_credentials || cam.requires_credentials || cam.status === 'needs_credentials';
  const _keyFill  = cam.has_credentials ? '#3B6D11' : '#F2BD2A';
  const _keyStrk  = cam.has_credentials ? '#173404' : '#8B6F00';
  const _lockTtl  = cam.has_credentials ? 'Credentials stored' : 'Credentials required';
  const credBdg   = _showLock
    ? '<span class="badge lock-badge" title="' + _lockTtl + '">'
      + '<svg width="20" height="20" viewBox="0 0 24 24">'
      +   '<path d="M5 9V6a3 3 0 0 1 6 0v3" fill="none" stroke="#8B6F00" stroke-width="2" stroke-linecap="round"/>'
      +   '<rect x="2" y="9" width="12" height="10" rx="2" fill="#F2BD2A" stroke="#8B6F00" stroke-width="0.6"/>'
      +   '<circle cx="8" cy="13" r="1.1" fill="#5C4400"/>'
      +   '<rect x="7.4" y="13" width="1.2" height="3" fill="#5C4400"/>'
      +   '<circle cx="14.5" cy="7" r="2.85" fill="' + _keyFill + '" stroke="' + _keyStrk + '" stroke-width="0.7"/>'
      +   '<circle cx="14.5" cy="7" r="1.2" fill="#1a1a1a"/>'
      +   '<rect x="13.75" y="9.85" width="1.5" height="6.3" fill="' + _keyFill + '" stroke="' + _keyStrk + '" stroke-width="0.5"/>'
      +   '<rect x="15.25" y="13.5" width="2.5" height="1.05" fill="' + _keyFill + '" stroke="' + _keyStrk + '" stroke-width="0.3"/>'
      +   '<rect x="15.25" y="15" width="1.8" height="0.75" fill="' + _keyFill + '" stroke="' + _keyStrk + '" stroke-width="0.3"/>'
      + '</svg>'
      + '</span>'
    : '';
  const uncBdg   = (cam.verdict === 'uncertain' || cam.verdict === 'not_camera')
    ? '<span class="badge" style="background:#3a2e1e;color:#f5b942" title="'
      + esc(cam.verdict_reason || '') + '">⚠ Unverified</span>' : '';
  const clearBtn = cam.has_credentials
    ? '<button class="btn btn-ghost btn-sm" onclick="clearCreds(' + jsArg(cam.id) + ')">Clear Creds</button>' : '';
  const notCamBtn =
    '<button class="btn btn-ghost btn-sm" onclick="markNotCamera(' + jsArg(cam.id) + ')"'
    + ' title="Permanently hide — not a camera">🚫 Not a Camera</button>';
  // 3.7.4 (B6, B32): the camera accepts connections but its live stream
  // does not answer; only a power cycle has cleared that so far.
  const stuckBdg = cam.rtsp_stuck
    ? '<span class="badge" style="background:#3a2a10;color:var(--orange)" title="The camera'
      + "'" + 's live stream does not answer, so this card shows still pictures. Cut the camera'
      + "'" + 's power for 10 s; AnyCam checks again every 5 minutes.">⚠ Power-cycle camera</span>' : '';
  const upgradeBdg = cam.upgrade_missing
    ? '<span class="badge" style="background:#3a2a10;color:var(--orange)">⚠ Not found after upgrade</span>' : '';
  const hevcPlusBdg = cam.hevc_plus_warning && !cam.has_sub_stream
    ? '<span class="badge" style="background:#3a1a1a;color:#ff7070" title="Camera streams H.265+ (Hikvision proprietary). Fix: camera web UI → Video → Encoding → change H.265+ to H.265">⚠ H.265+</span>'
    : cam.hevc_plus_fallback_active || (cam.hevc_plus_warning && cam.has_sub_stream)
    ? '<span class="badge" style="background:#1a3a1a;color:#6fcf97" title="H.265+ detected — switched to compatible sub-stream automatically">✓ H.265+ fallback</span>'
    : '';
  // 2.4.0-rc2.0 (Layered Stream Discovery): show "View Locked Streams (N)"
  // badge when the path-walker found additional 401-locked paths AND the
  // camera doesn't have stored credentials yet. Once credentials are
  // accepted, the badge disappears (the cred-auth flow handles those
  // streams, so surfacing them again would be confusing). Click opens
  // a modal listing the paths + realm with a credential entry prompt.
  const _locked = Array.isArray(cam.locked_streams) ? cam.locked_streams : [];
  const lockedBdg = (_locked.length > 0 && !cam.has_credentials)
    ? '<span class="badge locked-streams-badge" title="' + _locked.length
      + ' additional stream(s) found that require credentials"'
      + ' onclick="event.stopPropagation();openLockedStreams(' + jsArg(cam.id) + ')"'
      + ' style="background:#2d2640;color:#b39ddb;cursor:pointer">'
      + '🔒 ' + _locked.length + ' Locked Stream' + (_locked.length === 1 ? '' : 's')
      + '</span>'
    : '';

  return '<div class="feed-wrap">' + feedHTML(cam) + feedStripHTML(cam) + '</div>'   // 5.0.0-rc16 (C53)
    + '<div class="card-info">'
    // 3.1.0 (D3): drag here to move the card
    + '<span class="card-drag" title="Drag to move this card" aria-label="Move card"'
    + ' onpointerdown="cardDragStart(event,this)">⠿</span>'
    + statusDotHTML(cam)
    + '<span class="card-name" title="' + name + '"'
    + ' onclick="openRename(' + jsArg(cam.id) + ',' + jsArg(displayName(cam)) + ')">'
    + name + '</span>'
    // 2.6.6: Identity opens from an info icon right after the name.
    + '<button class="card-info-btn' + (_idOpen[cam.id] ? ' open' : '') + '" title="Identity"'
    + ' aria-label="Identity" aria-expanded="' + (_idOpen[cam.id] ? 'true' : 'false') + '"'
    + ' data-idbtn="' + esc(cam.id) + '"'
    + ' onclick="event.stopPropagation();toggleIdentity(' + jsArg(cam.id) + ')">' + INFO_SVG + '</button>'
    // 2.6.6: per-camera settings (motion and recording), top right of the
    // card's lower half.
    + (cam.status === 'ready'
        ? '<button class="card-cog" title="Camera settings" aria-label="Camera settings"'
          + ' onclick="event.stopPropagation();openCamSettings(' + jsArg(cam.id) + ')">' + COG_SVG + '</button>'
        : '')
    + '</div>'
    + ((uncBdg + stuckBdg + upgradeBdg + hevcPlusBdg + lockedBdg)
        ? '<div class="badges">' + uncBdg + stuckBdg + upgradeBdg + hevcPlusBdg + lockedBdg + '</div>'
        : '')
    + identityHTML(cam)
    + credFormHTML(cam)
    // 2.6.6: the lock sits at the right end of the button row, the card's
    // bottom-right corner.
    + '<div class="card-actions">' + cardActions(cam, clearBtn, notCamBtn)
    + (credBdg ? '<span class="card-lock">' + credBdg + '</span>' : '')
    + '</div>';
}
/* ── HLS init ──────────────────────────────────────────────────────────────── */
// 4.2.0 (B92): hls.js comes from the add-on, and only when a camera uses HLS.
// Before, every page load fetched it from a public download site.
let _hlsLib = null;
function _loadHls() {
  if (_hlsLib) return _hlsLib;
  _hlsLib = new Promise(resolve => {
    const s = document.createElement('script');
    s.src = BASE + '/static/hls.min.js';
    s.onload  = () => resolve(window.Hls || null);
    s.onerror = () => { _hlsLib = null; resolve(null); };
    document.head.appendChild(s);
  });
  return _hlsLib;
}
function initHls(video) {
  video._hls = true;
  const src = video.dataset.hls;
  if (!src) return;
  _loadHls().then(Hls => {
    if (Hls && Hls.isSupported()) {
      const h = new Hls();
      h.loadSource(src);
      h.attachMedia(video);
      h.on(Hls.Events.ERROR, (_, d) => { if (d.fatal) video.style.display = 'none'; });
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = src;
    }
  });
}

/* ── Credentials ───────────────────────────────────────────────────────────── */
async function submitCreds(cid) {
  const u = document.getElementById('u_' + cid)?.value.trim() || '';
  const p = document.getElementById('p_' + cid)?.value || '';
  const e = document.getElementById('err_' + cid);
  /* 2.3.0: rate_limit_per_ip_tcp brands need single-socket validation +
     paced ffprobe, which makes cred-auth take ~25–30s. Tell the user
     that's expected so they don't think the UI is hung. */
  const cam = (typeof cameras !== 'undefined') ?
    cameras.find(c => c.id === cid) : null;
  const _throttledBrand = cam && (
    /^Hipcam|^Microseven|^Sricam|^Vstarcam|^Wansview|^Tenvis/i.test(cam.manufacturer || ''));
  e.textContent = _throttledBrand
    ? 'Authenticating (Camera rate-limited, ~30 seconds)…'
    : 'Verifying…';
  e.classList.add('visible');
  // 3.8.0-rc2: stop a second submit while this one runs, and lock the fields
  // so a slow login (several seconds) does not look idle or invite a re-type.
  if (submitCreds._busy && submitCreds._busy[cid]) return;
  (submitCreds._busy = submitCreds._busy || {})[cid] = true;
  const _uEl = document.getElementById('u_' + cid);
  const _pEl = document.getElementById('p_' + cid);
  if (_uEl) _uEl.disabled = true;
  if (_pEl) _pEl.disabled = true;
  try {
    const r = await fetch(BASE + '/api/credentials', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({camera_id: cid, username: u, password: p})
    });
    const d = await r.json();
    if (r.ok) {
      e.classList.remove('visible');
      await loadCameras();
      // 2.5.0-rc1.6: channel-iterate brands (Lorex/Dahua DVR-NVR
      // family) spawn a background channel enumeration after cred-auth
      // returns 200. The first loadCameras() above runs before that
      // enumeration completes and sees only the parent card.
      //
      // 2.5.0-rc1.8: replaces the previous fixed setTimeout(loadCameras,
      // 8000) reload with a poll-until-done loop against the new
      // /api/dvr_enum/status/{camera_id} endpoint. The old fixed budget
      // had to assume worst-case wallclock (15 channels at ~300ms per
      // walker call plus politeness sleeps and snap_loop kickoffs);
      // the rc1.7 test log on CrystalHeeler's 7-channel Lorex showed
      // enumeration actually completing in ~3s, so the old fixed wait
      // cost ~5s of dead time before cards appeared. This poll wakes
      // the moment the backend signals done.
      //
      // Hard-cap at 12s (24 polls @ 500ms = +50% headroom over the old
      // fixed budget). If somehow done never flips true (backend bug
      // or unforeseen exception that bypasses the rc1.8 hardening),
      // the cap-fall-through calls loadCameras() anyway so the worst
      // case matches today's behavior — no regression.
      if (d.dvr_enumeration_pending) {
        let polls = 0;
        const MAX_POLLS = 24;        // 24 * 500ms = 12s hard cap
        const POLL_INTERVAL_MS = 500;
        const pollUrl = BASE + '/api/dvr_enum/status/' +
                        encodeURIComponent(cid);
        const tick = async () => {
          polls += 1;
          let done = false;
          try {
            const sr = await fetch(pollUrl);
            if (sr.ok) {
              const sd = await sr.json();
              done = !!sd.done;
            }
          } catch { /* network blip — keep polling until cap */ }
          if (done) {
            await loadCameras();
            return;
          }
          if (polls >= MAX_POLLS) {
            // Fall back to behaviour matching 2.5.0-rc1.7's fixed
            // setTimeout — refetch anyway so cards eventually surface
            // even on backend failure.
            await loadCameras();
            return;
          }
          setTimeout(tick, POLL_INTERVAL_MS);
        };
        setTimeout(tick, POLL_INTERVAL_MS);
      }
    }
    else e.textContent = d.error || 'Connection failed.';
  } catch {
    // 3.8.0-rc2: the request can time out at the Home Assistant ingress while
    // the add-on is still finishing a slow login — and then succeed. Re-sync
    // the camera list so a login that really worked shows as a ready card,
    // instead of leaving the user on the form thinking nothing happened.
    e.textContent = 'Still working — checking…';
    try { await loadCameras(); } catch {}
  } finally {
    if (submitCreds._busy) submitCreds._busy[cid] = false;
  }
}

async function clearCreds(cid) {
  if (!confirm('Clear stored credentials for this camera?')) return;
  await fetch(BASE + '/api/cameras/' + cid + '/credentials', {method: 'DELETE'});
  await loadCameras();
}

async function deleteCamera(cid) {
  if (!confirm('Remove this camera?')) return;
  await fetch(BASE + '/api/cameras/' + cid, {method: 'DELETE'});
  cameras = cameras.filter(c => c.id !== cid);
  renderGrid();
}

async function confirmCamera(cid) {
  // User acknowledges camera may just be offline — clear the upgrade_missing flag
  await fetch(BASE + '/api/cameras/' + cid + '/confirm', {method: 'POST'});
  await loadCameras();
}

/* ── Not a Camera modal ────────────────────────────────────────────────────── */
let _notCamId = null;
const COMMUNITY_ENDPOINT = ___COMMUNITY___;   // 2.6.6 (B5): filled by build_html

function openNotCamModal(cid) {
  _notCamId = cid;
  const cam = cameras.find(c => c.id === cid);
  const label = cam ? (cam.manufacturer || cam.name || cam.ip) : cid;
  document.getElementById('nc-device-label').textContent = label;
  document.querySelectorAll('.nc-reason-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('nc-detail').value = '';
  document.getElementById('nc-share').checked = !!COMMUNITY_ENDPOINT;
  document.getElementById('nc-share-row').style.display = COMMUNITY_ENDPOINT ? '' : 'none';
  document.getElementById('nc-modal').classList.add('open');
  setTimeout(() => document.querySelector('.nc-reason-btn[data-reason="unknown"]')?.focus(), 50);
}

function closeNotCamModal() {
  document.getElementById('nc-modal').classList.remove('open');
  _notCamId = null;
}

function selectReason(btn) {
  document.querySelectorAll('.nc-reason-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}

async function submitNotCam() {
  if (!_notCamId) { closeNotCamModal(); return; }
  const activeBtn   = document.querySelector('.nc-reason-btn.active');
  const reasonType  = activeBtn ? activeBtn.dataset.reason : 'unknown';
  const reasonDetail = document.getElementById('nc-detail').value.trim();
  const share       = document.getElementById('nc-share').checked;
  await fetch(BASE + '/api/cameras/' + _notCamId + '/not_camera', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({reason_type: reasonType, reason_detail: reasonDetail, share})
  });
  cameras = cameras.filter(c => c.id !== _notCamId);
  closeNotCamModal();
  renderGrid();
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && document.getElementById('nc-modal').classList.contains('open'))
    closeNotCamModal();
});

async function markNotCamera(cid) { openNotCamModal(cid); }

/* ── 2.4.0-rc2.0 Layered Stream Discovery: Locked Streams modal ─────────── */
let _lockedCid = null;

function openLockedStreams(cid) {
  _lockedCid = cid;
  const cam = cameras.find(c => c.id === cid);
  if (!cam) return;
  const label = displayName(cam);
  const locked = Array.isArray(cam.locked_streams) ? cam.locked_streams : [];
  document.getElementById('locked-device-label').textContent = label;
  document.getElementById('locked-count').textContent = locked.length;
  const list = document.getElementById('locked-list');
  list.innerHTML = locked.map(ls => {
    const path = esc(ls.path || '?');
    const realm = ls.realm ? ' (realm: ' + esc(ls.realm) + ')' : '';
    const scheme = ls.scheme ? ' [' + esc(ls.scheme) + ']' : '';
    return '<div class="locked-row"><code>' + path + '</code>'
         + '<span class="locked-meta">' + scheme + realm + '</span></div>';
  }).join('');
  document.getElementById('locked-user').value = '';
  document.getElementById('locked-pass').value = '';
  document.getElementById('locked-err').textContent = '';
  document.getElementById('locked-err').classList.remove('visible');
  document.getElementById('locked-modal').classList.add('open');
  setTimeout(() => document.getElementById('locked-user').focus(), 50);
}

function closeLockedStreams() {
  document.getElementById('locked-modal').classList.remove('open');
  _lockedCid = null;
}

async function submitLockedCreds() {
  if (!_lockedCid) { closeLockedStreams(); return; }
  const u = document.getElementById('locked-user').value.trim();
  const p = document.getElementById('locked-pass').value;
  const e = document.getElementById('locked-err');
  if (!u || !p) {
    e.textContent = 'Username and password are required.';
    e.classList.add('visible');
    return;
  }
  e.textContent = 'Authenticating…';
  e.classList.add('visible');
  try {
    /* Reuses the existing cred-auth endpoint. The server-side flow runs
       _identity-preserving cred-auth which retries the path walker WITH
       credentials supplied, so any same-realm 401-locked paths get
       authenticated automatically. After success, the camera record is
       rebuilt with stream_url(s) populated and the locked_streams list
       remains for diagnostic display (badge hides because user_saved). */
    const r = await fetch(BASE + '/api/credentials', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      /* 2.6.0-rc3.0 Item 4: tag this POST as coming from the Locked
         Streams modal so the backend knows it's safe to clear
         camera.locked_streams after auth (the user walked through
         the badge flow on purpose). The regular Login button at
         submitCreds() leaves this flag absent (defaults to false on
         the backend), which preserves the badge. */
      body: JSON.stringify({camera_id: _lockedCid, username: u, password: p,
                            from_locked_streams_modal: true})
    });
    const d = await r.json();
    if (r.ok) {
      e.classList.remove('visible');
      closeLockedStreams();
      await loadCameras();
    } else {
      e.textContent = d.error || 'Authentication failed.';
    }
  } catch {
    e.textContent = 'Network error.';
  }
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && document.getElementById('locked-modal').classList.contains('open'))
    closeLockedStreams();
});

/* ── Rename ────────────────────────────────────────────────────────────────── */
function openRename(cid, name) {
  renameId = cid;
  document.getElementById('rename-input').value = name;
  document.getElementById('rename-modal').classList.add('open');
  setTimeout(() => document.getElementById('rename-input').focus(), 50);
}
function closeRename() {
  document.getElementById('rename-modal').classList.remove('open');
  renameId = null;
}
async function submitRename() {
  const name = document.getElementById('rename-input').value.trim();
  if (!name || !renameId) { closeRename(); return; }
  await fetch(BASE + '/api/cameras/' + renameId + '/name', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name})
  });
  closeRename();
  await loadCameras();
}
document.getElementById('rename-modal').addEventListener('click',
  e => { if (e.target.id === 'rename-modal') closeRename(); });

// 3.8.4 (B69): a click closes a dialog from its backdrop only when the press
// began there too. Selecting text in a field and releasing outside the
// dialog sends the click to the backdrop (the element under both ends), which
// closed the dialog. Applies to every dialog on a .modal-backdrop.
let _pressTarget = null;
document.addEventListener('pointerdown', e => { _pressTarget = e.target; }, true);
document.addEventListener('click', e => { if (_backdropClickIgnored(e.target, _pressTarget)) e.stopPropagation(); }, true);

function _backdropClickIgnored(target, pressed) {
  return !!(target && target.classList && target.classList.contains('modal-backdrop') && pressed !== target);
}
document.getElementById('rename-input').addEventListener('keydown',
  e => { if (e.key === 'Enter') submitRename(); if (e.key === 'Escape') closeRename(); });

/* ── Port scanner ──────────────────────────────────────────────────────────── */
let _arpHosts = [];
let _selectedIPs = new Set();   // persists across view switches

async function loadArpHosts() {
  try {
    _arpHosts = await (await fetch(BASE + '/api/arp_hosts')).json();
    renderArpList();
  } catch(e) {
    console.warn('ARP hosts not available yet');
  }
}

function renderArpList() {
  const wrap = document.getElementById('arp-host-list');
  if (!_arpHosts.length) {
    wrap.innerHTML = '<span class="arp-empty">No hosts discovered yet — run a network scan first.</span>';
    return;
  }
  wrap.innerHTML = '<div class="arp-select-row">'
    + '<button class="btn btn-ghost btn-sm" onclick="arpSelectAll(true)">Select all</button>'
    + '<button class="btn btn-ghost btn-sm" onclick="arpSelectAll(false)">Clear all</button>'
    + '<span style="color:var(--text-dim);font-size:.75rem;margin-left:6px">'
    + _arpHosts.length + ' host' + (_arpHosts.length !== 1 ? 's' : '') + ' discovered</span>'
    + '</div>'
    + _arpHosts.map(h => {
        const checked = _selectedIPs.has(h.ip) ? ' checked' : '';
        return '<label class="arp-row">'
          + '<input type="checkbox" class="arp-cb" value="' + h.ip + '"'
          + checked + ' onchange="onCbChange(this)"> '
          + '<span class="arp-ip">' + h.ip + '</span>'
          + (h.hostname && h.hostname !== h.ip
              ? '<span class="arp-host">' + esc(h.hostname) + '</span>' : '')
          + '</label>';
      }).join('');
  psUpdateButtons();
}

function onCbChange(cb) {
  if (cb.checked) _selectedIPs.add(cb.value);
  else            _selectedIPs.delete(cb.value);
  psUpdateButtons();
}

// 4.1.0 (D6): the scans for chosen hosts are grey until a host is chosen
let _psRunning = false;

function psUpdateButtons() {
  const none = !getSelectedIPs().length;
  ['ps-deeper', 'ps-start'].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.disabled = none || _psRunning;
  });
}

function psSetRunning(on) {
  _psRunning = !!on;
  const show = on ? '' : 'none';
  ['ps-pause', 'ps-cancel'].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.style.display = show;
  });
  psUpdateButtons();
}

function arpSelectAll(val) {
  document.querySelectorAll('.arp-cb').forEach(cb => {
    cb.checked = val;
    if (val) _selectedIPs.add(cb.value);
    else     _selectedIPs.delete(cb.value);
  });
  psUpdateButtons();
}

function getSelectedIPs() {
  const manual = document.getElementById('pscan-ip').value.trim();
  const combined = [...new Set([..._selectedIPs, ...(manual ? [manual] : [])])];
  return combined;
}

// 4.1.0 (D6): mode 'deeper' (ports 1-10,000; cameras found get cards) or 'all'
async function startPortScan(mode) {
  mode = mode === 'deeper' ? 'deeper' : 'all';
  const ips = getSelectedIPs();
  if (!ips.length) { alert('Select at least one host or enter an IP address.'); return; }

  const body = ips.length === 1 ? {ip: ips[0], mode} : {ips, mode};
  const r = await fetch(BASE + '/api/pscan/start', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)
  });
  if (!r.ok) { const d = await r.json(); alert(d.error || 'Scan failed'); return; }
  psSetRunning(true);
  document.getElementById('ps-prog-track').style.display = '';
  document.getElementById('port-table').style.display = 'none';
  document.getElementById('port-tbody').innerHTML = '';
  document.getElementById('live-ports-box').innerHTML = '';
  document.getElementById('live-ports-box').style.display = 'none';
  _paused = false;
  pollPscan();
}

async function pollPscan() {
  clearTimeout(pscanT);
  try {
    const s = await (await fetch(BASE + '/api/pscan/status')).json();

    // Message + ETA
    const msgEl   = document.getElementById('pscan-msg');
    const timerEl = document.getElementById('ps-timer');
    msgEl.textContent = s.message;

    if (s.running && s.scan_start) {
      const clientElap = (Date.now()/1000) - s.scan_start;
      if (s.eta > 0) {
        const drift  = Math.max(0, clientElap - (s.elapsed || 0));
        const etaAdj = Math.max(0, Math.round(s.eta - drift));
        const etaM = Math.floor(etaAdj/60), etaSec = etaAdj % 60;
        timerEl.textContent = 'estimated ' + etaM + ':' + String(etaSec).padStart(2,'0') + ' remaining';
      } else {
        // No nmap ETA yet — show elapsed instead
        const m = Math.floor(clientElap/60), sec = Math.floor(clientElap) % 60;
        timerEl.textContent = m + ':' + String(sec).padStart(2,'0') + ' elapsed';
      }
      timerEl.style.display = '';
    } else if (!s.running && s.scan_start) {
      const elapsed = Math.round(s.elapsed || 0);
      const m = Math.floor(elapsed/60), sec = elapsed % 60;
      timerEl.textContent = 'Completed in ' + m + ':' + String(sec).padStart(2,'0');
      timerEl.style.display = '';
    } else {
      timerEl.style.display = 'none';
    }

    document.getElementById('ps-prog-fill').style.width = (s.progress || 0) + '%';

    // Live port discovery box (during scan)
    const liveBox = document.getElementById('live-ports-box');
    if (s.running && s.live_ports && s.live_ports.length) {
      liveBox.style.display = '';
      liveBox.innerHTML = s.live_ports.map(p =>
        '<div class="live-port-row">'
        + '<span class="pnum">' + p.port + '</span>'
        + '<span class="live-proto">/' + esc(p.proto) + '</span>'
        + '</div>'
      ).join('');
      liveBox.scrollTop = liveBox.scrollHeight;
    } else if (!s.running) {
      liveBox.style.display = 'none';
    }

    // Final results table (when done)
    if (!s.running && s.results && s.results.length) {
      renderPorts(s.results);
    }

    if (s.running) {
      pscanT = setTimeout(pollPscan, 2000);
    } else {
      psSetRunning(false);
      if (s.mode === 'deeper') loadCameras();        // 4.1.0 (D6): the cards it found
    }
  } catch { pscanT = setTimeout(pollPscan, 3000); }
}

const CAM_PORTS   = new Set([554,8554,10554,1935,1936,2020,37777,34567,8765]);
const CAM_SERVICES = ['rtsp','onvif','rtmp','camera','ipcam','nvr','dvr','cctv',
                      'video server','webcam','dahua','hikvision','lorex','reolink',
                      'axis','amcrest','axis-cgi','mediamtx'];

function isCamPort(p) {
  if (CAM_PORTS.has(p.port)) return true;
  const combined = (p.service + ' ' + p.product).toLowerCase();
  return CAM_SERVICES.some(k => combined.includes(k));
}

function makePortRow(p, hasBatch) {
  const ver = [p.product, p.version, p.extra].filter(Boolean).join(' ');
  const scripts = Object.entries(p.scripts || {})
    .map(([k,v]) => '<b>' + esc(k) + '</b>: ' + esc(v)).join('\n');
  return '<tr>'
    + (hasBatch ? '<td class="arp-ip" style="white-space:nowrap">' + esc(p.scanned_ip || '') + '</td>' : '')
    + '<td class="pnum">' + p.port + '</td>'
    + '<td>' + esc(p.proto) + '</td>'
    + '<td class="psvc">' + esc(p.service) + '</td>'
    + '<td>' + esc(ver) + '</td>'
    + '<td>' + (scripts ? '<div class="pscripts">' + scripts + '</div>' : '—') + '</td>'
    + '</tr>';
}

function renderPorts(results) {
  if (!results.length) return;
  document.getElementById('port-table').style.display = '';
  const hasBatch = results.some(p => p.scanned_ip);
  const thead = document.querySelector('#port-table thead tr');
  if (hasBatch && !thead.querySelector('.batch-ip-col')) {
    const th = document.createElement('th');
    th.textContent = 'Host'; th.className = 'batch-ip-col';
    thead.insertBefore(th, thead.firstChild);
  } else if (!hasBatch) {
    const old = thead.querySelector('.batch-ip-col');
    if (old) old.remove();
  }

  const camPorts  = results.filter(isCamPort);
  const otherPorts = results.filter(p => !isCamPort(p));

  let html = '';
  if (camPorts.length) {
    html += '<tr class="section-header"><td colspan="99">&#x1F4F9; Likely camera-related ('
          + camPorts.length + ' port' + (camPorts.length !== 1 ? 's' : '') + ')</td></tr>';
    html += camPorts.map(p => makePortRow(p, hasBatch)).join('');
  }
  if (otherPorts.length) {
    html += '<tr class="section-header other-header" onclick="toggleOther(this)">'
          + '<td colspan="99">&#x25B6; Other ports ('
          + otherPorts.length + ') — click to show/hide</td></tr>';
    html += '<tbody class="other-ports" style="display:none">'
          + otherPorts.map(p => makePortRow(p, hasBatch)).join('')
          + '</tbody>';
  }
  document.getElementById('port-tbody').innerHTML = html;
}

function toggleOther(hdrRow) {
  const next = hdrRow.nextElementSibling;
  if (!next) return;
  const hidden = next.style.display === 'none';
  next.style.display = hidden ? '' : 'none';
  const arrow = hdrRow.querySelector('td');
  if (arrow) arrow.textContent = arrow.textContent.replace(hidden ? '▶' : '▼', hidden ? '▼' : '▶');
}

async function togglePause() {
  const btn = document.getElementById('ps-pause');
  if (!_paused) {
    await fetch(BASE + '/api/pscan/pause', {method: 'POST'});
    _paused = true; btn.textContent = '▶ Resume';
  } else {
    await fetch(BASE + '/api/pscan/resume', {method: 'POST'});
    _paused = false; btn.textContent = '⏸ Pause';
    pollPscan();
  }
}

async function cancelPortScan() {
  await fetch(BASE + '/api/pscan/cancel', {method: 'POST'});
  _paused = false;
  document.getElementById('ps-pause').textContent = '⏸ Pause';
  psSetRunning(false);
}

/* ── Add camera ────────────────────────────────────────────────────────────── */
function onProtoChange() {
  const p = document.getElementById('add-proto').value;
  document.getElementById('add-port').value = DPORT[p] || 554;
  document.getElementById('path-field').style.display =
    ['RTSP','ONVIF','DVR'].includes(p) ? '' : 'none';
}

async function submitAddCamera() {
  const btn   = document.getElementById('add-btn2');
  const errEl = document.getElementById('add-error');
  errEl.style.display = 'none';
  btn.disabled = true; btn.textContent = 'Connecting…';
  try {
    const r = await fetch(BASE + '/api/cameras/add', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        name:      document.getElementById('add-name').value.trim(),
        ip:        document.getElementById('add-ip').value.trim(),
        port:      parseInt(document.getElementById('add-port').value) || 554,
        protocol:  document.getElementById('add-proto').value,
        rtsp_path: document.getElementById('add-path').value.trim(),
        username:  document.getElementById('add-user').value.trim(),
        password:  document.getElementById('add-pass').value,
      })
    });
    const d = await r.json();
    if (r.ok) { await loadCameras(); switchView('cameras'); }
    else { errEl.textContent = d.error || 'Connection failed.'; errEl.style.display = 'block'; }
  } catch { errEl.textContent = 'Network error.'; errEl.style.display = 'block'; }
  finally { btn.disabled = false; btn.textContent = 'Connect'; }
}

/* ── Helpers ───────────────────────────────────────────────────────────────── */
function esc(s) {
  return String(s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// 2.6.6 (B4): a value as a JavaScript string argument inside a double-quoted
// onclick attribute. JSON.stringify escapes quotes and backslashes for JS;
// esc() then protects the attribute (the browser turns &quot; back into "
// before the handler runs). Camera IDs can carry an ONVIF profile token and
// names are editable, so neither may be pasted between quotes raw.
function jsArg(s) {
  return esc(JSON.stringify(String(s)));
}

/* ── Home Assistant restart (4.4.0, D10) ───────────────────────────────────── */
// AnyCam copies its integration into Home Assistant, which loads it at its next
// restart. The bar asks; Home Assistant restarts only on this button
// (CrystalHeeler, 2026-12-06).
async function haStatusCheck() {
  if (EMBED_ID) return;
  try {
    const d = await (await fetch(BASE + '/api/ha-status')).json();
    document.getElementById('ha-restart-bar').style.display = d.restart_needed ? '' : 'none';
  } catch (_) {}
}

async function haRestart() {
  if (!confirm('Restart Home Assistant now? Automations and dashboards stop for about a minute.')) return;
  const btn = document.getElementById('ha-restart-btn');
  btn.disabled = true;
  try {
    const r = await fetch(BASE + '/api/ha-restart', {method: 'POST'});
    if (!r.ok) throw new Error(r.status);
    showToast('Home Assistant is restarting');
  } catch (e) {
    btn.disabled = false;
    showToast('Restart failed: ' + (e.message || e), true);
  }
}

/* ── Init ──────────────────────────────────────────────────────────────────── */
(async () => {
  // 4.5.0 (C37): the Live menu is gone; its keys in this browser too
  try { localStorage.removeItem('anycam-live-mode'); localStorage.removeItem('anycam-live-auto-mse'); } catch (e) {}
  await loadCameras();
  haStatusCheck();
  const s = await (await fetch(BASE + '/api/scan/status')).json();
  if (s.running) {
    document.getElementById('scan-btn').disabled = true;
    document.getElementById('progress-track').style.display = '';
    document.getElementById('status-bar').classList.add('scanning');
    pollScan();
  }
})();
"""
