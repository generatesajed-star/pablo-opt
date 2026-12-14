"""FREE FIRE AI OPTIMIZER.  pip install PySide6 psutil  &&  python app.py"""
import csv, json, statistics, sys, time
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import Qt, QTimer, QProcess
from PySide6.QtWidgets import *
import detect, engine

STYLE = """
QWidget{background:#04060b;color:#dce8ff;font:10pt 'Segoe UI'}
QGroupBox{background:#0a1120;border:1px solid #183052;border-radius:8px;margin-top:18px;padding:10px}
QGroupBox::title{subcontrol-origin:margin;color:#4aa3ff;left:8px}
QPushButton{background:#0d63d6;border:0;border-radius:5px;padding:8px 14px}
QPushButton:hover{background:#1e8bff}
QTabBar::tab{padding:9px 16px;background:#0a1120}QTabBar::tab:selected{border-bottom:3px solid #1e8bff}
QProgressBar{border:1px solid #183052;text-align:center;height:20px}QProgressBar::chunk{background:#1668d8}
QTableWidget,QPlainTextEdit,QLineEdit,QComboBox,QSpinBox{background:#0a1120;border:1px solid #183052}
QHeaderView::section{background:#10203a;border:0;padding:5px}
"""
PROFILES = detect.DATA / "profiles.json"

def button(text, slot):
    b = QPushButton(text); b.clicked.connect(lambda _=False: slot()); return b

def table(headers):
    t = QTableWidget(0, len(headers)); t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setStretchLastSection(True); t.setWordWrap(True)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers); return t

def fill(t, rows):
    t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            t.setItem(r, c, QTableWidgetItem(str(v)))
    t.resizeColumnsToContents(); t.resizeRowsToContents()

def page(*widgets):
    w = QWidget(); l = QVBoxLayout(w)
    for x in widgets:
        l.addLayout(x) if isinstance(x, QLayout) else l.addWidget(x)
    return w

def row(*widgets):
    l = QHBoxLayout()
    for x in widgets: l.addWidget(x)
    return l

class PollPad(QLabel):
    """Estimates polling rate from mouse event timing."""
    def __init__(self):
        super().__init__("Move the mouse quickly in this box to estimate polling rate")
        self.setMouseTracking(True); self.setAlignment(Qt.AlignCenter)
        self.setMinimumHeight(90); self.setStyleSheet("border:2px dashed #1e8bff")
        self.times = []
    def mouseMoveEvent(self, e):
        self.times = (self.times + [time.perf_counter()])[-300:]
        gaps = [b - a for a, b in zip(self.times, self.times[1:]) if 0 < b - a < 0.05]
        if len(gaps) > 50:
            self.setText(f"Measured estimate: about {1 / statistics.median(gaps):.0f} Hz")

class App(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FREE FIRE AI OPTIMIZER"); self.resize(1000, 650)
        self.hw, self.apps, self.cfgs, self.state, self.temp, self.frames = {}, {}, [], {}, {}, []
        self.pool, self.job, self.tjob = ThreadPoolExecutor(2), None, None
        tabs = QTabWidget(); self.setCentralWidget(tabs)

        # Dashboard
        self.bars = {k: QProgressBar() for k in ("CPU", "RAM")}
        self.temps = QLabel("Temperatures: reading…")
        self.hwt = table(["Hardware", "Detected value"])
        mon = QGroupBox("Live monitor"); f = QFormLayout(mon)
        for k, b in self.bars.items(): f.addRow(k, b)
        f.addRow("Sensors", self.temps)
        tabs.addTab(page(mon, self.hwt, button("Rescan PC", self.scan)), "Dashboard")

        # Mouse
        self.mouse = table(["Mouse", "Value", "Source"])
        self.dpi = QSpinBox(); self.dpi.setRange(100, 26000); self.dpi.setValue(800)
        self.dpi.valueChanged.connect(self.refresh)
        tabs.addTab(page(self.mouse, row(QLabel("Your mouse DPI (manual, from its software or manual)"),
                                         self.dpi),
                         row(button("Disable mouse acceleration (6/11)", self.fix_mouse),
                             button("Restore mouse backup", self.undo_mouse)), PollPad()), "Mouse")

        # Emulator
        self.pick = QComboBox(); self.pick.currentIndexChanged.connect(self.show_cfg)
        self.emu = table(["Setting", "Value"])
        tabs.addTab(page(self.pick, self.emu,
                         row(button("Apply recommendations", self.apply),
                             button("Restore a backup", self.restore))), "Emulator")

        # Sensitivity
        self.scale = QComboBox(); self.scale.addItems(["200", "100"])
        self.scale.currentIndexChanged.connect(self.refresh)
        self.sens = table(["Setting", "Current", "Suggested", "Why"])
        self.cur = {}
        box = QGroupBox("Your current settings (enter them; 0 = not entered)"); grid = QGridLayout(box)
        for i, n in enumerate(list(engine.SCOPES) + ["Emulator X", "Emulator Y"]):
            s = QDoubleSpinBox(); s.setRange(0, 1000)
            s.setDecimals(2 if n.startswith("Emulator") else 0)
            s.valueChanged.connect(self.refresh); self.cur[n] = s
            grid.addWidget(QLabel(n), i // 4, i % 4 * 2); grid.addWidget(s, i // 4, i % 4 * 2 + 1)
        self.scope = QComboBox(); self.scope.addItems(list(engine.SCOPES))
        self.fb = QComboBox(); self.fb.addItems(list(engine.FEEDBACK))
        self.name = QComboBox(); self.name.setEditable(True)
        tabs.addTab(page(row(QLabel("In-game slider maximum"), self.scale), box, self.sens,
            QLabel("Test in Training Grounds for a few minutes, then report one problem:"),
            row(self.scope, self.fb, button("Adjust", self.feedback)),
            row(self.name, button("Save profile", self.save), button("Load profile", self.load))),
            "Free Fire settings")

        # Analysis
        self.perf = table(["Performance", "Recommended", "Why"])
        self.notes = QPlainTextEdit(); self.notes.setReadOnly(True); self.notes.setMaximumHeight(140)
        tabs.addTab(page(QLabel("Smart analysis (local rules; no data leaves your PC)"),
                         self.notes, self.perf), "Analysis")

        # FPS
        self.fps = QLabel("FPS: not running"); self.fps.setStyleSheet("font-size:28pt;color:#4aa3ff")
        self.fps.setAlignment(Qt.AlignCenter)
        self.proc = QProcess(self); self.proc.readyReadStandardOutput.connect(self.read_fps)
        self.proc.finished.connect(lambda *_: self.fps.setText("FPS monitor stopped (run as administrator?)"))
        hint = QLabel("Live FPS needs Intel PresentMon (free, separate download) and administrator rights.")
        tabs.addTab(page(hint, self.fps, button("Choose PresentMon.exe and start", self.start_fps)), "FPS")

        if PROFILES.exists():
            self.name.addItems(list(json.loads(PROFILES.read_text("utf-8"))))
        self.timer = QTimer(self); self.timer.timeout.connect(self.tick); self.timer.start(1000)
        self.count = 0; self.scan()

    # ---------- detection (worker thread keeps the UI responsive) ----------
    def scan(self):
        def work():
            apps = detect.installed()
            return detect.hardware(), apps, detect.configs(apps)
        self.statusBar().showMessage("Scanning…")
        self.job = self.pool.submit(work)

    def tick(self):
        self.bars["CPU"].setValue(int(detect.psutil.cpu_percent()))
        self.bars["RAM"].setValue(int(detect.psutil.virtual_memory().percent))
        if self.count % 5 == 0 and (not self.tjob or self.tjob.done()):
            if self.tjob and not self.tjob.exception():
                self.temp = self.tjob.result()
                self.temps.setText("   ".join(f"{k}: {f'{v:.0f} °C' if v else 'not exposed'}"
                                              for k, v in self.temp.items()))
            self.tjob = self.pool.submit(detect.temps)
        self.count += 1
        if self.job and self.job.done():
            job, self.job = self.job, None
            try:
                self.hw, self.apps, self.cfgs = job.result()
            except Exception as e:
                return QMessageBox.warning(self, "Scan failed", str(e))
            self.show_all()

    def show_all(self):
        h = self.hw; c = h.get("cpu") or {}; o = h.get("os") or {}; na = "not exposed"
        rows = [("CPU", c.get("Name", na)),
                ("Cores / threads", f"{c.get('NumberOfCores', na)} / {c.get('NumberOfLogicalProcessors', na)}"),
                ("Max clock (MHz)", c.get("MaxClockSpeed", na)),
                ("RAM total / free (GB)", f"{h['ram_total']:.1f} / {h['ram_free']:.1f}"),
                ("Windows", f"{o.get('Caption', na)} {o.get('Version', '')} {o.get('OSArchitecture', '')}")]
        for r in h.get("ram") or []:
            rows.append(("RAM module speed (MHz)", r.get("ConfiguredClockSpeed") or r.get("Speed") or na))
        for g in h.get("gpu") or []:
            rows.append(("Display", f"{g.get('res', na)} at {g.get('hz') or na} Hz"))
            vram = f"{g['vram'] / 2**30:.1f} GB" if g.get("vram") else na
            rows.append(("GPU", f"{g['name']} | VRAM {vram} | driver {g['driver']}"))
        for d in h.get("disks") or []:
            rows.append(("Storage", f"{d['name']}: {d['type']}"))
        fill(self.hwt, rows)
        self.pick.clear()
        self.pick.addItems([x["label"] for x in self.cfgs] or ["No readable emulator configuration"])
        self.statusBar().showMessage("Scan complete")
        self.refresh()

    def manual(self):
        w = detect.mouse_windows()
        return {"dpi": self.dpi.value(), "win_speed": w["speed"], "accel": w["accel"], **w}

    def refresh(self):
        if not self.hw: return
        m = self.manual()
        rows = [(x["Name"], f"Maker: {x['Manufacturer']} | {x['PNPDeviceID']}", "Detected")
                for x in self.hw.get("mice") or []]
        rows += [("DPI", m["dpi"], "Manual"),
                 ("Windows pointer speed (1-20)", m["speed"], "Detected"),
                 ("Enhance pointer precision", "On" if m["accel"] else "Off", "Detected"),
                 ("Raw Input mice", m["raw_mice"], "Detected (emulator use of it is not)"),
                 ("In-game / emulator sensitivity", "Not readable", "Enter into your emulator manually")]
        rows += [(k, v, "Registry") for k, v in detect.mouse_registry().items()]
        fill(self.mouse, rows)
        def current(name):
            if name == "Mouse DPI": return m["dpi"]
            if name == "Windows pointer":
                return f"{m['speed']}, precision {'on' if m['accel'] else 'off'}"
            v = self.cur[name].value()
            return f"{v:g}" if v else "not entered"
        fill(self.sens, [(n, current(n), v, why) for n, v, why in
                         engine.sensitivity(m, self.state, int(self.scale.currentText()))])
        fill(self.perf, engine.performance(self.hw, m)[0])
        self.notes.setPlainText("\n".join("• " + n for n in engine.bottlenecks(self.hw, self.temp)))

    def show_cfg(self, i):
        rows = [(f"Installed: {n}", f"version {a['version']}") for n, a in self.apps.items()]
        if 0 <= i < len(self.cfgs):
            rows += list(self.cfgs[i]["values"].items())
        fill(self.emu, rows or [("Emulators", "None detected")])

    # ---------- actions ----------
    def feedback(self):
        engine.learn(self.state, self.scope.currentText(), self.fb.currentText()); self.refresh()

    def save(self):
        name = self.name.currentText().strip()
        if not name: return
        data = json.loads(PROFILES.read_text("utf-8")) if PROFILES.exists() else {}
        data[name] = {"dpi": self.dpi.value(), "scale": self.scale.currentText(), "state": self.state,
                      "current": {k: s.value() for k, s in self.cur.items()}}
        PROFILES.write_text(json.dumps(data, indent=2), "utf-8")
        if self.name.findText(name) < 0: self.name.addItem(name)
        self.statusBar().showMessage("Profile saved")

    def load(self):
        data = json.loads(PROFILES.read_text("utf-8")) if PROFILES.exists() else {}
        p = data.get(self.name.currentText())
        if p:
            self.state = p["state"]; self.dpi.setValue(p["dpi"])
            for k, v in p.get("current", {}).items(): self.cur[k].setValue(v)
            self.scale.setCurrentText(p["scale"]); self.refresh()

    def fix_mouse(self):
        if QMessageBox.question(self, "Confirm", "Back up, then set pointer speed to 10 "
                                "and turn pointer precision off?") != QMessageBox.Yes: return
        try:
            b = detect.backup_mouse(); detect.set_mouse(10, [0, 0, 0]); self.refresh()
            QMessageBox.information(self, "Done", f"Backup saved: {b}")
        except (OSError, RuntimeError) as e:
            QMessageBox.warning(self, "Not applied", str(e))

    def undo_mouse(self):
        f, _ = QFileDialog.getOpenFileName(self, "Mouse backup", str(detect.DATA / "backups"), "mouse-*.json")
        if not f: return
        try: detect.restore_mouse(f); self.refresh()
        except (OSError, RuntimeError, ValueError, KeyError) as e:
            QMessageBox.warning(self, "Not restored", str(e))

    def apply(self):
        i = self.pick.currentIndex()
        if not (self.hw and 0 <= i < len(self.cfgs) and self.cfgs[i]["writable"]):
            return QMessageBox.information(self, "Manual setup",
                "Automatic apply supports BlueStacks / MSI App Player only. Use the Analysis tab values.")
        cfg = self.cfgs[i]
        changes = {k: v for k, v in engine.performance(self.hw, self.manual())[1].items() if k in cfg["values"]}
        text = "\n".join(f"{k}: {cfg['values'][k]} → {v}" for k, v in changes.items())
        if QMessageBox.question(self, "Confirm changes", text + "\n\nBack up and apply?") != QMessageBox.Yes:
            return
        try:
            b = detect.apply_bluestacks(cfg, changes)
            QMessageBox.information(self, "Applied", f"Backup saved: {b}"); self.scan()
        except (OSError, RuntimeError) as e:
            QMessageBox.warning(self, "Not applied", str(e))

    def restore(self):
        f, _ = QFileDialog.getOpenFileName(self, "Backup", str(detect.DATA / "backups"), "*.conf")
        if f and QMessageBox.question(self, "Restore", "Overwrite the current config?") == QMessageBox.Yes:
            try: detect.restore(f); self.scan()
            except (OSError, RuntimeError) as e: QMessageBox.warning(self, "Not restored", str(e))

    def start_fps(self):
        exe, _ = QFileDialog.getOpenFileName(self, "PresentMon", "", "*.exe")
        if not exe: return
        self.proc.kill(); self.proc.waitForFinished(2000)
        self.frames, self.col, self.buf = [], None, ""
        self.proc.start(exe, ["--process_name", "HD-Player.exe", "--output_stdout", "--stop_existing_session"])
        self.fps.setText("Waiting for HD-Player.exe frames…")

    def read_fps(self):
        self.buf += bytes(self.proc.readAllStandardOutput()).decode(errors="replace")
        *lines, self.buf = self.buf.split("\n")
        for cells in csv.reader(lines):
            low = [c.strip().lower() for c in cells]
            key = next((k for k in ("msbetweenpresents", "frametime") if k in low), None)
            if key: self.col = low.index(key)
            elif self.col is not None and len(cells) > self.col:
                try: self.frames.append(float(cells[self.col]))
                except ValueError: pass
        self.frames = self.frames[-600:]
        if len(self.frames) > 30:
            worst = sorted(self.frames)[-max(1, len(self.frames) // 100):]
            self.fps.setText(f"FPS {1000 / statistics.mean(self.frames[-60:]):.0f}   |   "
                             f"1% low {1000 / statistics.mean(worst):.0f}")

    def closeEvent(self, e):
        self.proc.kill(); self.pool.shutdown(wait=False); e.accept()

if __name__ == "__main__":
    QApplication.setAttribute(Qt.AA_CompressHighFrequencyEvents, False)
    app = QApplication(sys.argv); app.setStyleSheet(STYLE)
    window = App(); window.show(); sys.exit(app.exec())
