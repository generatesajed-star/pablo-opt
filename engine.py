"""Transparent rule-based advisor. Sensitivities are calibration starting points,
not a proven optimum: your test feedback is what personalizes them."""

SCOPES = {  # name: (baseline on 0-200 scale, why)
    "General": (130, "Camera and hip-fire speed. A moderate start leaves room to adjust both ways with a mouse."),
    "Red Dot": (120, "Slightly under General so head-level corrections stay controllable."),
    "2x Scope": (105, "Zoom enlarges on-screen movement, so it starts lower than Red Dot."),
    "4x Scope": (90, "More zoom needs finer control for sprays and tracking."),
    "Sniper Scope": (60, "Highest zoom: precision matters more than speed."),
    "Free Look": (100, "Looking around does not affect aim; set by comfort."),
}

FEEDBACK = {  # label: (setting affected, direction); None = the scope you selected
    "Aim overshoots": (None, -1),
    "Aim feels slow / falls short": (None, 1),
    "Drag goes above the head": ("Emulator Y", -1),
    "Drag stops below the head": ("Emulator Y", 1),
}

def learn(state, scope, feedback):
    """Step starts at 8% and halves each time you reverse direction, so it converges."""
    key, direction = FEEDBACK[feedback]
    s = state.setdefault(key or scope, {"mult": 1.0, "step": 0.08, "dir": 0})
    if s["dir"] and s["dir"] != direction:
        s["step"] = max(s["step"] / 2, 0.01)
    s["dir"] = direction
    s["mult"] = min(1.6, max(0.5, s["mult"] * (1 + direction * s["step"])))

def sensitivity(m, state, scale=200):
    """m: manual mouse/emulator values {dpi, win_speed, accel}. Returns (name, value, why)."""
    dpi = m["dpi"]
    rec_dpi = dpi if 400 <= dpi <= 1600 else 800
    mult = lambda k: state.get(k, {}).get("mult", 1.0)
    rows = [("Mouse DPI", rec_dpi, "Your DPI is in a usable range, so keep your muscle memory."
             if rec_dpi == dpi else "Your DPI is extreme; 800 is a common, controllable reference.")]
    base = min(2.0, max(0.5, 800 / rec_dpi))
    for axis in "XY":
        rows.append((f"Emulator {axis}", round(base * mult(f"Emulator {axis}"), 2),
            f"Shooting-mode {axis} sensitivity: 1.0 at 800 DPI, scaled by 800/{rec_dpi}. "
            "X and Y start equal and change only through your test results."))
    for name, (value, why) in SCOPES.items():
        rows.append((name, min(scale, round(value * scale / 200 * mult(name))), why))
    if m["win_speed"] != 10 or m["accel"]:
        rows.append(("Windows pointer", "6/11 (10), precision off",
                     "Avoids Windows scaling or accelerating mouse movement."))
    return rows

def performance(hw, m):
    cpu = hw.get("cpu") or {}
    threads = cpu.get("NumberOfLogicalProcessors") or 4
    ram = hw["ram_total"]
    gpus = hw.get("gpu") or []
    strong = any(any(t in (g["name"] or "") for t in ("GeForce", "Radeon RX", "Arc A", "Arc B"))
                 for g in gpus) and ram >= 7.5
    hz = max([g.get("hz") or 60 for g in gpus] + [60])
    cores = 4 if threads >= 8 else 2
    mem = 4096 if ram >= 11 else 3072 if ram >= 7 else 2048
    fps = min(hz, 120 if strong else 90 if threads >= 8 else 60)
    w, h = (1920, 1080) if strong else (1280, 720)
    rec = [
        ("CPU cores", cores, f"Leaves threads for Windows ({threads} logical processors found)."),
        ("RAM (MB)", mem, f"Fits {ram:.1f} GB total without forcing Windows to page."),
        ("Resolution", f"{w}x{h}", "Matched to GPU class; lower it first if FPS drops."),
        ("Emulator DPI", 240, "A standard Android density; does not change mouse DPI."),
        ("FPS limit", fps, f"Capped by your {hz} Hz display and hardware tier. A held cap beats spikes."),
        ("In-game graphics", "Smooth, High FPS", "Favors stable frame time over visuals."),
        ("Renderer", "Test OpenGL, then DirectX", "The best one varies by driver: compare 1% lows on the FPS tab."),
        ("Windows", "Game Mode on, background capture off", "Reduces competing work during matches."),
        ("Power / GPU", "High performance", "Plug in laptops; set HD-Player.exe to the fast GPU in Graphics settings."),
    ]
    return rec, {"cpus": cores, "ram": mem, "max_fps": fps, "fb_width": w, "fb_height": h,
                 "dpi": 240, "enable_high_fps": int(fps > 60)}

def bottlenecks(hw, temps):
    cpu = hw.get("cpu") or {}
    out = []
    if (cpu.get("NumberOfCores") or 4) < 4: out.append("Fewer than 4 CPU cores: close background apps.")
    if hw["ram_total"] < 7.5: out.append("Under 8 GB RAM: likely stutter source.")
    if hw["ram_free"] < 2: out.append("Less than 2 GB RAM free right now.")
    if cpu and not cpu.get("VirtualizationFirmwareEnabled") and not hw.get("hv"):
        out.append("Virtualization appears disabled: enable VT-x / AMD-V in BIOS.")
    if hw.get("hv"): out.append("A hypervisor (Hyper-V / VBS) is active: check your emulator build supports it.")
    if any(d["type"] in ("HDD", "3") for d in hw.get("disks", [])):
        out.append("An HDD is present: install the emulator on an SSD if possible.")
    for k, v in temps.items():
        if v and v >= 85: out.append(f"{k} is {v:.0f} °C: thermal throttling is possible.")
    return out or ["No obvious bottleneck found. Verify with the FPS monitor."]
