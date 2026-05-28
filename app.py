"""
OTA / Deep-Sleep Test Summary Generator  (Python / Flask + pywebview)
======================================================================

A small desktop app that re-creates the *Over Night testing - Deepsleep and
Wake up* summary tables (as they appear on the **Test Summary** sheet of the
master workbook) from the two raw logs produced during a deep-sleep test run:

  1. Data-consumption_log-HH_MM_SS-DD-MM-YYYY.txt
        - The VCU cellular consumption logger output.
        - Each "IFACE: rmnet_dataX | SPD: ... | TOT: ..." line is a
          1-second sample of cumulative cellular DL/UL bytes.
        - Used to drive the overall consumption header and the
          per-session cellular delta column.

  2. Autowakeup_data_consumption_*.csv
        - The captured MQTT packet log.
        - Columns: Topic, QoS, Retained, PacketStatus, MessageName,
          Header, Message, Timestamp
        - Used to detect session boundaries, packet counts, and
          the "Total Data (KB)" column (sum of UTF-8 byte length of
          the Message column / 1024) - this is what the original
          Test Summary tables use.

Architecture
------------
- Flask serves the UI + /generate endpoint on a free localhost port.
- pywebview opens a native desktop window pointing at that port.
- When the window closes, the Flask thread exits and the process ends.

The same source builds two ways:
  * Dev / scripted run :  python app.py            (native window)
  * Build a Windows exe:  build-windows.bat        (PyInstaller --onefile)

Author : Anish (Royal Enfield - Automation Engineer)
Deps   : flask  pywebview
"""

from __future__ import annotations

import csv
import io
import os
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from flask import Flask, render_template_string, request, jsonify

# ------------------------------------------------------------------ CONFIG
SESSION_GAP_MINUTES = 5         # CSV: gap > this --> new session
TXT_GAP_SECONDS     = 60        # TXT: gap > this --> new wake-burst
HOST                = "127.0.0.1"
MAX_UPLOAD_MB       = 64
WINDOW_TITLE        = "Deep-Sleep / OTA Summary Generator"
WINDOW_WIDTH        = 1180
WINDOW_HEIGHT       = 800

# ------------------------------------------------------------------ DATACLASSES
@dataclass
class Packet:
    ts: datetime
    msg_bytes: int
    msgname: str = ""

@dataclass
class IfaceSample:
    ts: datetime
    iface: str
    dl_kb_tot: float        # cumulative DL since baseline (Kbits/8)
    ul_kb_tot: float
    dl_mbps: float          # instantaneous speed
    ul_mbps: float

@dataclass
class CsvSession:
    idx: int
    start: datetime
    end: datetime
    packet_count: int
    total_kb: float
    sleep_gap_before: Optional[timedelta]    # None for first session
    cell_dl_kb: float = 0.0
    cell_ul_kb: float = 0.0
    remarks: str = ""

# ------------------------------------------------------------------ PARSERS
_IFACE_RE = re.compile(
    r"^\[(\d{2}):(\d{2}):(\d{2})\]\s+IFACE:\s+(\S+)\s+\|\s+"
    r"SPD:\s+DL\s+([0-9.]+)\s+Mbps.*?UL\s+([0-9.]+)\s+Mbps.*?\|\s+"
    r"TOT:\s+DL\s+([0-9.]+)\s+MB\s+\(\s*([0-9,]+)\s+Kbits.*?"
    r"UL\s+([0-9.]+)\s+MB\s+\(\s*([0-9,]+)\s+Kbits"
)

_FILENAME_DATE_RE = re.compile(r"-(\d{2})-(\d{2})-(\d{4})")


def parse_log_txt(text: str, filename: str = "") -> List[IfaceSample]:
    """Parse the VCU cellular consumption .txt log.

    Lines look like:
      [HH:MM:SS] IFACE: rmnet_dataX | SPD: DL X Mbps (...), UL Y Mbps (...) |
      TOT: DL Z MB (Z Kbits / z bits), UL W MB (W Kbits / w bits)

    The file only carries HH:MM:SS - the calendar date is recovered from
    the filename (`-DD-MM-YYYY` segment).  Date rolls over automatically
    when HH:MM:SS jumps backward.
    """
    m = _FILENAME_DATE_RE.search(filename)
    if m:
        start_date = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    else:
        start_date = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    samples: List[IfaceSample] = []
    prev_ts: Optional[datetime] = None
    day_offset = 0

    for line in text.splitlines():
        mo = _IFACE_RE.match(line)
        if not mo:
            continue
        h, mi, s = int(mo.group(1)), int(mo.group(2)), int(mo.group(3))
        ts = start_date.replace(hour=h, minute=mi, second=s) + timedelta(days=day_offset)
        if prev_ts is not None and ts < prev_ts:
            day_offset += 1
            ts += timedelta(days=1)
        prev_ts = ts

        samples.append(IfaceSample(
            ts        = ts,
            iface     = mo.group(4),
            dl_mbps   = float(mo.group(5)),
            ul_mbps   = float(mo.group(6)),
            dl_kb_tot = int(mo.group(8).replace(",", "")) / 8.0,
            ul_kb_tot = int(mo.group(10).replace(",", "")) / 8.0,
        ))
    return samples


def parse_csv_packets(file_bytes: bytes) -> List[Packet]:
    """Parse the Autowakeup MQTT CSV. Tolerates either utf-8 or cp1252."""
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            text = file_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Could not decode CSV file (tried utf-8 / cp1252).")

    rd = csv.DictReader(io.StringIO(text))
    required = {"Timestamp", "Message"}
    if not required.issubset(set(rd.fieldnames or [])):
        raise ValueError(
            f"CSV is missing required columns. Found: {rd.fieldnames}."
            f"  Expected at least: {sorted(required)}"
        )

    packets: List[Packet] = []
    for row in rd:
        raw_ts = (row.get("Timestamp") or "").strip()
        if not raw_ts:
            continue
        ts = _coerce_ts(raw_ts)
        if ts is None:
            continue
        msg = row.get("Message") or ""
        packets.append(Packet(
            ts        = ts,
            msg_bytes = len(msg.encode("utf-8")),
            msgname   = row.get("MessageName") or "",
        ))
    packets.sort(key=lambda p: p.ts)
    return packets


def _coerce_ts(s: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ AGGREGATION
def group_packets_into_sessions(packets: List[Packet],
                                gap_minutes: int = SESSION_GAP_MINUTES) -> List[List[Packet]]:
    if not packets:
        return []
    gap = timedelta(minutes=gap_minutes)
    sessions = [[packets[0]]]
    for p in packets[1:]:
        if p.ts - sessions[-1][-1].ts > gap:
            sessions.append([p])
        else:
            sessions[-1].append(p)
    return sessions


def cellular_delta_for_window(samples: List[IfaceSample],
                              start: datetime,
                              end: datetime,
                              slack: timedelta = timedelta(seconds=90)) -> Tuple[float, float]:
    """Return the DL/UL KB delta from the modem log that falls inside
    [start - slack, end + slack].

    Because TOT counters are cumulative per interface from a baseline,
    the per-window delta is (max - min) of samples in the window for the
    dominant interface in that window.
    """
    if not samples:
        return 0.0, 0.0
    lo, hi = start - slack, end + slack
    window = [s for s in samples if lo <= s.ts <= hi]
    if not window:
        return 0.0, 0.0
    # pick dominant interface in this window
    if_counts: dict = {}
    for s in window:
        if_counts[s.iface] = if_counts.get(s.iface, 0) + 1
    dom = max(if_counts.items(), key=lambda kv: kv[1])[0]
    w2 = [s for s in window if s.iface == dom]
    dl_delta = max(s.dl_kb_tot for s in w2) - min(s.dl_kb_tot for s in w2)
    ul_delta = max(s.ul_kb_tot for s in w2) - min(s.ul_kb_tot for s in w2)
    return dl_delta, ul_delta


def build_summary(packets: List[Packet],
                  samples: List[IfaceSample]) -> dict:
    sess_groups = group_packets_into_sessions(packets, SESSION_GAP_MINUTES)
    sessions: List[CsvSession] = []
    prev_end: Optional[datetime] = None
    for i, grp in enumerate(sess_groups):
        start = grp[0].ts
        end   = grp[-1].ts
        gap_before = (start - prev_end) if prev_end else None
        total_kb = sum(p.msg_bytes for p in grp) / 1024.0
        cs = CsvSession(
            idx              = i + 1,
            start            = start,
            end              = end,
            packet_count     = len(grp),
            total_kb         = total_kb,
            sleep_gap_before = gap_before,
        )
        cs.cell_dl_kb, cs.cell_ul_kb = cellular_delta_for_window(samples, start, end)
        sessions.append(cs)
        prev_end = end

    # Overall TXT-derived stats
    overall = {}
    if samples:
        overall["log_start"]   = samples[0].ts
        overall["log_end"]     = samples[-1].ts
        overall["max_dl_mbps"] = max(s.dl_mbps for s in samples)
        overall["max_ul_mbps"] = max(s.ul_mbps for s in samples)
        # Sum of deltas per-interface (handles iface switches mid-test)
        dl_total = ul_total = 0.0
        for iface in {s.iface for s in samples}:
            sub = [s for s in samples if s.iface == iface]
            dl_total += sub[-1].dl_kb_tot - sub[0].dl_kb_tot
            ul_total += sub[-1].ul_kb_tot - sub[0].ul_kb_tot
        overall["total_dl_kb"] = dl_total
        overall["total_ul_kb"] = ul_total

    # Title (matches Test Summary tab convention)
    if packets:
        title = (
            "Over Night testing - Deepsleep and Wake up ("
            f"{packets[0].ts.strftime('%d/%m/%Y')} - "
            f"{packets[-1].ts.strftime('%d/%m/%Y')})"
        )
    else:
        title = "Over Night testing - Deepsleep and Wake up"

    return {
        "title"   : title,
        "sessions": [_session_to_dict(s) for s in sessions],
        "overall" : _overall_to_dict(overall),
    }


def _fmt_duration(td: timedelta) -> str:
    secs = int(round(td.total_seconds()))
    h, rem = divmod(secs, 3600)
    m, s   = divmod(rem, 60)
    return f"{h}h {m}m {s}s" if h else f"{m}m {s}s"


def _session_to_dict(cs: CsvSession) -> dict:
    return {
        "session_no"      : cs.idx,
        "start"           : cs.start.strftime("%d/%m/%Y %H:%M:%S"),
        "end"             : cs.end.strftime("%d/%m/%Y %H:%M:%S"),
        "active_duration" : _fmt_duration(cs.end - cs.start),
        "sleep_gap_before": "N/A (First Session)" if cs.sleep_gap_before is None
                            else _fmt_duration(cs.sleep_gap_before),
        "packet_count"    : cs.packet_count,
        "total_data_kb"   : f"{cs.total_kb:.2f} KB",
        "remarks"         : cs.remarks,
        "cell_dl_kb"      : f"{cs.cell_dl_kb:.2f}",
        "cell_ul_kb"      : f"{cs.cell_ul_kb:.2f}",
        "cell_total_kb"   : f"{(cs.cell_dl_kb + cs.cell_ul_kb):.2f}",
    }


def _overall_to_dict(o: dict) -> dict:
    if not o:
        return {}
    return {
        "log_start"   : o["log_start"].strftime("%d/%m/%Y %H:%M:%S"),
        "log_end"     : o["log_end"].strftime("%d/%m/%Y %H:%M:%S"),
        "duration"    : _fmt_duration(o["log_end"] - o["log_start"]),
        "max_dl_mbps" : f"{o['max_dl_mbps']:.2f}",
        "max_ul_mbps" : f"{o['max_ul_mbps']:.2f}",
        "total_dl_kb" : f"{o['total_dl_kb']:.2f}",
        "total_ul_kb" : f"{o['total_ul_kb']:.2f}",
        "total_kb"    : f"{(o['total_dl_kb'] + o['total_ul_kb']):.2f}",
    }


# ------------------------------------------------------------------ FLASK
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024


INDEX_HTML = r"""
<!doctype html>
<html><head>
<meta charset="utf-8"><title>Deep-Sleep / OTA Summary Generator</title>
<style>
  :root{--brand:#0d3b66;--brand-light:#3e6fa6;--accent:#f4a261;--ok:#2a9d8f;
        --bg:#f5f7fa;--border:#d0d7de;--row-alt:#f0f4f8;--text:#1d2530;}
  *{box-sizing:border-box;}
  body{font-family:'Segoe UI',Roboto,Arial,sans-serif;margin:0;padding:24px;
       background:var(--bg);color:var(--text);}
  h1{margin:0 0 4px;font-size:22px;color:var(--brand);}
  .subtitle{color:#5a6470;margin-bottom:18px;font-size:13px;}
  .card{background:#fff;border:1px solid var(--border);border-radius:8px;
        padding:18px 20px;margin-bottom:18px;box-shadow:0 1px 2px rgba(0,0,0,.04);}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;}
  label.f{display:flex;flex-direction:column;font-size:12px;font-weight:600;color:#445;}
  label.f input{margin-top:6px;padding:8px 6px;border:1px solid var(--border);
                border-radius:6px;font-size:13px;background:#fafbfc;}
  button{height:38px;padding:0 18px;font-size:14px;font-weight:600;color:#fff;
         background:var(--brand);border:0;border-radius:6px;cursor:pointer;
         transition:background .15s;}
  button:hover:not(:disabled){background:var(--brand-light);}
  button:disabled{background:#a0a8b3;cursor:not-allowed;}
  button.secondary{background:var(--ok);}
  button.secondary:hover:not(:disabled){background:#34b3a3;}
  .btnbar{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px;}
  .status{font-size:13px;color:#5a6470;padding:4px 0;min-height:18px;}
  .error{color:#c0392b;}
  table.summary{width:100%;border-collapse:collapse;font-size:13px;
                border:1px solid #6b7280;}
  table.summary th,table.summary td{border:1px solid #6b7280;padding:7px 9px;
                                    vertical-align:top;text-align:left;}
  table.summary thead th{background:var(--brand);color:#fff;font-weight:600;}
  table.summary tbody tr:nth-child(even) td{background:var(--row-alt);}
  table.summary .num{text-align:right;font-variant-numeric:tabular-nums;}
  .title-row td{background:#fce6c6 !important;font-weight:700;text-align:center;}
  .kv{display:grid;grid-template-columns:max-content 1fr;gap:6px 18px;font-size:13px;}
  .kv .k{color:#5a6470;}
  .kv .v{font-weight:600;}
  .small{font-size:11px;color:#5a6470;}
  .spinner{display:inline-block;width:14px;height:14px;border:2px solid #ccd;
           border-top-color:var(--brand);border-radius:50%;
           animation:spin .8s linear infinite;vertical-align:middle;margin-right:6px;}
  @keyframes spin{to{transform:rotate(360deg);}}
</style></head><body>

<h1>Deep-Sleep / OTA &mdash; Summary Generator</h1>
<div class="subtitle">
  Upload the cellular log (<code>.txt</code>) and the MQTT capture (<code>.csv</code>)
  produced during one Over-Night Testing run. The app rebuilds the exact summary
  table format used on the <b>Test Summary</b> tab of the master workbook.
</div>

<div class="card">
  <form id="upForm">
    <div class="grid">
      <label class="f">VCU Data-Consumption Log (.txt)
        <input type="file" id="txt" name="txt" accept=".txt,.log" required>
      </label>
      <label class="f">Autowakeup MQTT Capture (.csv)
        <input type="file" id="csv" name="csv" accept=".csv" required>
      </label>
    </div>
    <div class="btnbar">
      <button type="submit" id="goBtn">Generate Summary</button>
      <button type="button" class="secondary" onclick="document.getElementById('upForm').reset();clearResult();">Clear</button>
    </div>
  </form>
  <div id="status" class="status"></div>
</div>

<div id="result" class="card" style="display:none;">
  <h2 id="outTitle" style="margin:0 0 12px;font-size:16px;color:var(--brand);"></h2>

  <div id="overallBox" class="kv" style="margin-bottom:14px;"></div>

  <div class="btnbar" style="margin-top:0;margin-bottom:12px;">
    <button onclick="copyRich()">Copy Table</button>
    <button class="secondary" onclick="copyTSV()">Copy as TSV (for Excel)</button>
  </div>

  <div id="tableWrap"></div>

  <div class="small" style="margin-top:8px;">
    Tip: &ldquo;Copy as TSV&rdquo; is the right choice for pasting into Excel or
    back into the Test Summary sheet &mdash; cell grid is preserved exactly.
    The supplementary <b>Cellular DL/UL</b> columns at the right are derived
    from the .txt log (delta of TOT counters during each session window).
  </div>
</div>

<script>
let currentSummary = null;

function setStatus(html, isErr){
  const el = document.getElementById('status');
  el.className = 'status' + (isErr ? ' error' : '');
  el.innerHTML = html || '';
}
function clearResult(){
  document.getElementById('result').style.display='none';
  setStatus('');
  currentSummary = null;
}
function escapeHtml(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
                  .replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
}

document.getElementById('upForm').addEventListener('submit', async (e)=>{
  e.preventDefault();
  const txt = document.getElementById('txt').files[0];
  const csv = document.getElementById('csv').files[0];
  if(!txt || !csv){ setStatus('Please pick both a .txt and a .csv file.', true); return; }
  const fd = new FormData(); fd.append('txt', txt); fd.append('csv', csv);
  setStatus('<span class="spinner"></span>Analysing logs&hellip;');
  document.getElementById('goBtn').disabled = true;
  try{
    const r = await fetch('/generate', {method:'POST', body: fd});
    const data = await r.json();
    if(!r.ok){ throw new Error(data.error || 'Server error'); }
    render(data);
    setStatus('Summary ready &mdash; '+data.sessions.length+' session(s) detected.');
  }catch(err){ setStatus('Failed: '+err.message, true); }
  finally{ document.getElementById('goBtn').disabled = false; }
});

function render(data){
  currentSummary = data;
  document.getElementById('outTitle').textContent = data.title;

  // overall block from txt
  const o = data.overall || {};
  const kv = document.getElementById('overallBox');
  if(Object.keys(o).length){
    kv.innerHTML =
      '<div class="k">Log window</div>'
       +'<div class="v">'+escapeHtml(o.log_start)+' &rarr; '+escapeHtml(o.log_end)
       +' &nbsp; ('+escapeHtml(o.duration)+')</div>'
      +'<div class="k">Total cellular consumption</div>'
       +'<div class="v">DL '+escapeHtml(o.total_dl_kb)+' KB &nbsp;|&nbsp; UL '
       +escapeHtml(o.total_ul_kb)+' KB &nbsp;|&nbsp; <b>Total '+escapeHtml(o.total_kb)+' KB</b></div>'
      +'<div class="k">Max throughput</div>'
       +'<div class="v">DL '+escapeHtml(o.max_dl_mbps)+' Mbps &nbsp;|&nbsp; UL '
       +escapeHtml(o.max_ul_mbps)+' Mbps</div>';
  }else{
    kv.innerHTML = '';
  }

  // build table
  const headers = ['Session #','Start Session','End Session','Active Duration',
                   'Sleep Gap Before Session','Packet Count','Total Data (KB)','Remarks',
                   'Cellular DL (KB)','Cellular UL (KB)'];
  let html = '<table class="summary" id="summaryTable"><tbody>';
  html += '<tr class="title-row"><td colspan="'+headers.length+'">'
        + escapeHtml(data.title) + '</td></tr>';
  html += '<tr>';
  headers.forEach(h => html += '<th>'+escapeHtml(h)+'</th>');
  html += '</tr>';
  data.sessions.forEach(s => {
    html += '<tr>'
         +  '<td class="num">'+s.session_no+'</td>'
         +  '<td>'+escapeHtml(s.start)+'</td>'
         +  '<td>'+escapeHtml(s.end)+'</td>'
         +  '<td>'+escapeHtml(s.active_duration)+'</td>'
         +  '<td>'+escapeHtml(s.sleep_gap_before)+'</td>'
         +  '<td class="num">'+s.packet_count+'</td>'
         +  '<td class="num">'+escapeHtml(s.total_data_kb)+'</td>'
         +  '<td>'+escapeHtml(s.remarks||'')+'</td>'
         +  '<td class="num">'+escapeHtml(s.cell_dl_kb)+'</td>'
         +  '<td class="num">'+escapeHtml(s.cell_ul_kb)+'</td>'
         +  '</tr>';
  });
  html += '</tbody></table>';
  document.getElementById('tableWrap').innerHTML = html;
  document.getElementById('result').style.display = 'block';
}

function copyRich(){
  const t = document.getElementById('summaryTable');
  if(!t) return;
  const range = document.createRange(); range.selectNode(t);
  const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
  try{ document.execCommand('copy'); setStatus('Table copied to clipboard.'); }
  catch(e){ setStatus('Copy failed: '+e.message, true); }
  sel.removeAllRanges();
}
function copyTSV(){
  if(!currentSummary) return;
  const headers = ['Session #','Start Session','End Session','Active Duration',
                   'Sleep Gap Before Session','Packet Count','Total Data (KB)','Remarks',
                   'Cellular DL (KB)','Cellular UL (KB)'];
  const lines = [currentSummary.title, headers.join('\t')];
  currentSummary.sessions.forEach(s => {
    lines.push([s.session_no,s.start,s.end,s.active_duration,s.sleep_gap_before,
                s.packet_count,s.total_data_kb,(s.remarks||''),
                s.cell_dl_kb,s.cell_ul_kb].join('\t'));
  });
  const txt = lines.join('\n');
  const ta = document.createElement('textarea'); ta.value = txt;
  ta.style.position='fixed'; ta.style.left='-9999px';
  document.body.appendChild(ta); ta.select();
  try{ document.execCommand('copy'); setStatus('TSV copied - paste into Excel/Sheets.'); }
  catch(e){ setStatus('Copy failed: '+e.message, true); }
  document.body.removeChild(ta);
}
</script>
</body></html>
"""


@app.route("/", methods=["GET"])
def index():
    return render_template_string(INDEX_HTML)


@app.route("/generate", methods=["POST"])
def generate():
    try:
        if "txt" not in request.files or "csv" not in request.files:
            return jsonify(error="Please upload both .txt and .csv files."), 400
        txt_f = request.files["txt"]
        csv_f = request.files["csv"]
        txt_raw = txt_f.read()
        csv_raw = csv_f.read()

        # decode the txt log
        try:
            txt_text = txt_raw.decode("utf-8")
        except UnicodeDecodeError:
            txt_text = txt_raw.decode("cp1252", errors="replace")

        samples = parse_log_txt(txt_text, txt_f.filename or "")
        packets = parse_csv_packets(csv_raw)

        if not packets:
            return jsonify(error="No timestamped packets found in the CSV."), 400

        result = build_summary(packets, samples)
        return jsonify(result)
    except Exception as e:
        return jsonify(error=f"{type(e).__name__}: {e}"), 500


# ------------------------------------------------------------------ ENTRYPOINT
def _pick_free_port() -> int:
    """Ask the OS for a free TCP port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def _wait_for_server(port: int, timeout_s: float = 10.0) -> bool:
    """Block until the Flask server is accepting connections (or timeout)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with socket.create_connection((HOST, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _start_flask(port: int) -> None:
    """Run Flask in a daemon thread - no reloader, no debug."""
    # use_reloader must be False (we're not on the main thread) and threaded=True
    # so that the UI can fire follow-up requests without blocking.
    app.run(host=HOST, port=port, debug=False,
            use_reloader=False, threaded=True)


def _launch_window(port: int) -> None:
    """Open a native desktop window pointing at the local Flask server."""
    try:
        import webview  # pywebview
    except ImportError:
        # Dev fallback - if pywebview isn't installed, just open a browser tab.
        print(f"[info] pywebview not installed; falling back to browser.")
        print(f"[info] open  http://{HOST}:{port}  in your browser.")
        import webbrowser
        webbrowser.open_new(f"http://{HOST}:{port}/")
        # Keep the main thread alive (so the Flask daemon thread doesn't die).
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return

    webview.create_window(
        title  = WINDOW_TITLE,
        url    = f"http://{HOST}:{port}/",
        width  = WINDOW_WIDTH,
        height = WINDOW_HEIGHT,
        resizable = True,
        confirm_close = False,
    )
    # Block until the window is closed by the user.
    webview.start()


def main() -> None:
    port = _pick_free_port()

    flask_thread = threading.Thread(
        target = _start_flask, args = (port,), daemon = True
    )
    flask_thread.start()

    if not _wait_for_server(port):
        print(f"[error] Flask server did not start on port {port}.", file=sys.stderr)
        sys.exit(1)

    _launch_window(port)


if __name__ == "__main__":
    main()
