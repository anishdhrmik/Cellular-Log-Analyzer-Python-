# Cellular Log Analyzer (Python)

A small desktop tool that re-creates the **Over Night testing - Deepsleep and Wake up** summary tables used in VCU OTA / cellular data-consumption test reports, directly from the two raw logs produced during one over-night run:

1. **`Data-consumption_log-HH_MM_SS-DD-MM-YYYY.txt`** — VCU cellular logger.
   Each `[HH:MM:SS] IFACE: rmnet_dataX | SPD: ... | TOT: ...` line is a per-second snapshot of cumulative cellular DL/UL bytes. The calendar date is recovered from the filename; date roll-over (e.g. 23:59 → 00:00) is handled automatically. The active interface can switch mid-run (e.g. `rmnet_data1` → `rmnet_data2`) — both segments are merged correctly.

2. **`Autowakeup_data_consumption_*.csv`** — MQTT packet capture with columns
   `Topic, QoS, Retained, PacketStatus, MessageName, Header, Message, Timestamp`.

The app produces a copy-pastable summary table with these columns:

| Session # | Start Session | End Session | Active Duration | Sleep Gap Before Session | Packet Count | Total Data (KB) | Remarks | Cellular DL (KB) | Cellular UL (KB) |

plus a header block with the overall log window, total cellular consumption (DL/UL/Total), and max throughput.

---

## How it works

| Summary column | Source | Rule |
|---|---|---|
| Session # | CSV | sequential within the run |
| Start / End Session | CSV | first / last `Timestamp` in the session group |
| Active Duration | CSV | End − Start, formatted `Hh Mm Ss` (hours omitted when zero) |
| Sleep Gap Before Session | CSV | current.Start − previous.End (`N/A (First Session)` for #1) |
| Packet Count | CSV | rows in the session group |
| Total Data (KB) | CSV | sum of UTF-8 byte length of the `Message` column ÷ 1024, 2 dp |
| Cellular DL / UL (KB) | TXT | max − min of cumulative `TOT` counters for the dominant interface in `[session_start − 90s, session_end + 90s]` |

Session boundary rule: any gap of **more than 5 minutes** between consecutive CSV timestamps starts a new session. Configurable at the top of `app.py` (`SESSION_GAP_MINUTES`).

---

## Run from source

```bash
python -m pip install -r requirements.txt
python app.py
```

A native desktop window opens. Pick the `.txt` cellular log + `.csv` MQTT capture, click **Generate Summary**, then **Copy as TSV** to paste straight into Excel / Sheets.

Requires Python 3.10+. On Windows the UI uses Edge WebView2 (preinstalled on Windows 11; available as a free Microsoft download for Windows 10).

---

## Build a standalone Windows .exe

On a Windows machine with Python 3.10+ installed:

```cmd
build-windows.bat
```

The script installs PyInstaller + dependencies, runs a `--onefile --noconsole` build, and produces:

```
dist\DeepSleepSummary.exe
```

That single `.exe` (≈ 35–45 MB) is self-contained — copy it to any Windows machine and double-click to run. No Python install required on the target machine; just the Edge WebView2 runtime.

---

## Project layout

```
.
├── app.py                  # Flask backend + pywebview launcher (single source of truth)
├── requirements.txt        # Runtime deps: flask, pywebview
├── requirements-build.txt  # Build deps: pyinstaller + runtime
├── build-windows.bat       # One-click .exe build (Windows)
├── run.bat / run.sh        # Convenience launchers for dev runs
└── README.md
```

Raw test data files (`.txt`, `.csv`, `.xlsx`) are intentionally excluded from the repository via `.gitignore` — supply your own logs when running the app.

---

## Configuration

Edit the top of `app.py`:

| Constant | Default | Purpose |
|---|---|---|
| `SESSION_GAP_MINUTES` | `5` | Gap above which a new MQTT session starts |
| `TXT_GAP_SECONDS`     | `60` | Gap above which a new TXT-log wake-burst starts (overall stats only) |
| `MAX_UPLOAD_MB`       | `64` | Maximum combined upload size |
| `WINDOW_WIDTH/HEIGHT` | `1180 × 800` | Native window dimensions |

---

## License

Internal automation tool. Not licensed for redistribution beyond Anish's own use unless explicitly stated.
