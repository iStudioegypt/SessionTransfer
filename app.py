#!/usr/bin/env python3
"""
Session Transfer — copy tracks, plug-ins and track settings from one
Pro Tools session to another.  macOS, Pro Tools 2023.3 or later.
"""
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from ptcore import ProToolsBridge, TransferOptions, NEW_TRACK

DONT_IMPORT = "—"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        ver = ""
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".version")) as f:
                ver = "  ·  v" + f.read().strip()[:7]
        except Exception:
            pass
        self.title("Session Transfer — Pro Tools" + ver)
        self.recent = []        # last log lines, shown with errors
        self.geometry("1100x760")
        self.minsize(900, 600)

        self.q: "queue.Queue" = queue.Queue()
        self.bridge = ProToolsBridge(log=lambda m: self.q.put(("log", m)))
        self.busy = False
        self.selected = {}      # source name -> bool
        self.dest = {}          # source name -> target name / NEW_TRACK

        self._build()
        self.after(100, self._pump)

    # ------------------------------------------------------------------ UI
    def _build(self):
        pad = dict(padx=8, pady=4)
        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        self.btn_connect = ttk.Button(top, text="Connect to Pro Tools", command=self.on_connect)
        self.btn_connect.pack(side="left")
        self.lbl_status = ttk.Label(top, text="Not connected", foreground="#a33")
        self.lbl_status.pack(side="left", padx=10)

        # step 1 / step 2
        files = ttk.Frame(self)
        files.pack(fill="x", **pad)
        self.src_var = tk.StringVar()
        self.tgt_var = tk.StringVar()
        self._file_row(files, 0, "1. Source session (has the plug-ins):", self.src_var,
                       "Analyze source", self.on_analyze)
        self._file_row(files, 1, "2. Target session (apply to):", self.tgt_var,
                       "Load target", self.on_load_target)
        files.columnconfigure(1, weight=1)

        # table
        mid = ttk.LabelFrame(self, text="3. Choose tracks — their plug-ins & settings go to the destination  "
                             "(click ☐ to select · double-click Destination to change)")
        mid.pack(fill="both", expand=True, **pad)
        cols = ("sel", "track", "type", "plugins", "dest")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="browse")
        for c, w, t in [("sel", 40, "✓"), ("track", 180, "Source track"),
                        ("type", 110, "Type"), ("plugins", 460, "Insert plug-ins"),
                        ("dest", 200, "Destination in target")]:
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, stretch=(c in ("plugins", "dest")),
                             anchor="center" if c == "sel" else "w")
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<Double-1>", self.on_tree_double)

        tools = ttk.Frame(self)
        tools.pack(fill="x", **pad)
        ttk.Button(tools, text="Select all", command=lambda: self._select_all(True)).pack(side="left")
        ttk.Button(tools, text="Select none", command=lambda: self._select_all(False)).pack(side="left", padx=4)
        ttk.Button(tools, text="Auto-match by name", command=self.on_automatch).pack(side="left", padx=4)
        ttk.Button(tools, text="All → New tracks", command=self.on_all_new).pack(side="left", padx=4)
        self.lbl_summary = ttk.Label(tools, text="")
        self.lbl_summary.pack(side="right")

        # options
        opt = ttk.LabelFrame(self, text="Options")
        opt.pack(fill="x", **pad)
        self.preset_var = tk.StringVar()
        ttk.Label(opt, text="Track Data preset (optional):").grid(row=0, column=0, sticky="w", padx=6)
        ttk.Entry(opt, textvariable=self.preset_var).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(opt, text="Browse…", command=self.on_browse_preset).grid(row=0, column=2, padx=6)
        opt.columnconfigure(1, weight=1)

        self.v_vol = tk.BooleanVar(value=False)
        self.v_save = tk.BooleanVar(value=True)
        self.v_auto = tk.BooleanVar(value=True)
        row = ttk.Frame(opt)
        row.grid(row=1, column=0, columnspan=3, sticky="w", padx=6, pady=4)
        for txt, var in [("Save target as …_mix & apply automatically", self.v_auto),
                         ("Volume automation", self.v_vol),
                         ("Save target when done", self.v_save)]:
            ttk.Checkbutton(row, text=txt, variable=var).pack(side="left", padx=6)
        ttk.Label(row, text="Audio clips are never transferred — plug-ins & track settings only.",
                  foreground="#777").pack(side="left", padx=12)

        self.btn_apply = ttk.Button(self, text="▶  Apply to target session", command=self.on_apply)
        self.btn_apply.pack(pady=6)

        logf = ttk.LabelFrame(self, text="Log")
        logf.pack(fill="both", **pad)
        self.log = tk.Text(logf, height=8, wrap="word", state="disabled",
                           font=("Menlo", 11))
        self.log.pack(fill="both", expand=True)

    def _file_row(self, parent, r, label, var, btn_text, cmd):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w")
        ttk.Entry(parent, textvariable=var).grid(row=r, column=1, sticky="ew", padx=6)
        ttk.Button(parent, text="Browse…",
                   command=lambda: self._browse_ptx(var)).grid(row=r, column=2)
        ttk.Button(parent, text=btn_text, command=cmd).grid(row=r, column=3, padx=6)

    def _browse_ptx(self, var):
        p = filedialog.askopenfilename(title="Choose Pro Tools session",
                                       filetypes=[("Pro Tools session", "*.ptx *.ptf"), ("All", "*")])
        if p:
            var.set(p)

    def on_browse_preset(self):
        p = filedialog.askopenfilename(title="Choose Track Data to Import preset")
        if p:
            self.preset_var.set(p)

    # -------------------------------------------------------------- threads
    def _run(self, fn, done=None):
        if self.busy:
            return
        self.busy = True
        self.config(cursor="watch")

        def work():
            try:
                res = fn()
                self.q.put(("done", (done, res)))
            except Exception as e:  # noqa
                self.q.put(("error", e))
        threading.Thread(target=work, daemon=True).start()

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "target":
                    self.tgt_var.set(payload)
                elif kind == "done":
                    self.busy = False
                    self.config(cursor="")
                    cb, res = payload
                    if cb:
                        cb(res)
                elif kind == "error":
                    self.busy = False
                    self.config(cursor="")
                    steps = "\n".join(self.recent[-4:])
                    self._log(f"❌ {payload}")
                    messagebox.showerror(
                        "Error", self._friendly(payload) +
                        ("\n\nLast steps:\n" + steps if steps else ""))
        except queue.Empty:
            pass
        self.after(100, self._pump)

    def _friendly(self, e):
        s = str(e)
        if "UNAVAILABLE" in s or "31416" in s or "Connection refused" in s:
            return "Can't reach Pro Tools.\nMake sure Pro Tools 2023.3+ is running."
        return s

    def _log(self, m):
        self.recent = (self.recent + [m])[-20:]
        self.log.configure(state="normal")
        self.log.insert("end", m + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------- actions
    def _need_connection(self):
        if self.bridge.engine is None:
            messagebox.showinfo("Session Transfer", "Connect to Pro Tools first.")
            return False
        return True

    def on_connect(self):
        def ok(ver):
            self.lbl_status.config(text=f"Connected · PTSL {ver}", foreground="#2a7")
        self._run(self.bridge.connect, ok)

    def on_analyze(self):
        if not self._need_connection():
            return
        p = self.src_var.get().strip()
        if not p:
            return messagebox.showinfo("Session Transfer", "Choose a source session.")
        if not messagebox.askokcancel(
                "Analyze source",
                "Pro Tools will save & close the open session, open the source "
                "to read its tracks and plug-ins, then close it without saving.\n\nContinue?"):
            return
        self._run(lambda: self.bridge.analyze_source(p), self._fill_source)

    def on_load_target(self):
        if not self._need_connection():
            return
        p = self.tgt_var.get().strip()
        if not p:
            return messagebox.showinfo("Session Transfer", "Choose a target session.")
        if os.path.abspath(p) == os.path.abspath(self.src_var.get().strip() or "-"):
            return messagebox.showwarning("Session Transfer", "Target must differ from source.")
        self._run(lambda: self.bridge.load_target(p), lambda _: self._after_target())

    def _fill_source(self, tracks):
        self.selected = {t.name: True for t in tracks}
        self.dest = {t.name: NEW_TRACK for t in tracks}
        self._refresh()
        # Analyzing closed the source, so open the target automatically
        # (if one is chosen) — no need to press "Load target".
        tgt = self.tgt_var.get().strip()
        if not tgt:
            self._log("ℹ️ Choose a target session (step 2), then press Load target.")
            return
        if os.path.abspath(tgt) == os.path.abspath(self.src_var.get().strip()):
            self._log("⚠️ Source and target are the same file — choose a different target.")
            messagebox.showwarning("Session Transfer",
                                   "Source and target are the same session:\n\n"
                                   f"{os.path.basename(tgt)}\n\n"
                                   "Choose the session WITH the plug-ins as Source (1) "
                                   "and the other one as Target (2).")
            return
        self._log("Loading target automatically…")
        self._run(lambda: self.bridge.load_target(tgt), lambda _: self._after_target())

    def _after_target(self):
        self.on_automatch()
        if self.v_auto.get():
            self._log("Auto: saving target as _mix and applying…")
            self._start_apply()

    def _refresh(self):
        self.tree.delete(*self.tree.get_children())
        for t in self.bridge.source_tracks:
            sel = self.selected.get(t.name, False)
            kind = t.kind.replace("AudioTrack", "Audio") + (f" · {t.fmt}" if t.fmt else "")
            plugs = "  |  ".join(t.plugins) if t.plugins else "(none)"
            dest = self.dest.get(t.name, NEW_TRACK) if sel else DONT_IMPORT
            self.tree.insert("", "end", iid=t.name,
                             values=("☑" if sel else "☐", t.name, kind, plugs, dest))
        n_sel = sum(self.selected.values())
        n_new = sum(1 for k, v in self.dest.items() if self.selected.get(k) and v == NEW_TRACK)
        self.lbl_summary.config(text=f"{n_sel} selected · {n_sel - n_new} onto existing · {n_new} new")

    def _select_all(self, val):
        for k in self.selected:
            self.selected[k] = val
        self._refresh()

    def on_automatch(self):
        targets = {t.name.lower(): t.name for t in self.bridge.target_tracks}
        for s in self.dest:
            self.dest[s] = targets.get(s.lower(), NEW_TRACK)
        self._refresh()

    def on_all_new(self):
        for s in self.dest:
            self.dest[s] = NEW_TRACK
        self._refresh()

    def on_tree_click(self, ev):
        if self.tree.identify_region(ev.x, ev.y) != "cell":
            return
        if self.tree.identify_column(ev.x) == "#1":
            row = self.tree.identify_row(ev.y)
            if row:
                self.selected[row] = not self.selected.get(row, False)
                self._refresh()
                return "break"

    def on_tree_double(self, ev):
        row = self.tree.identify_row(ev.y)
        if not row or self.tree.identify_column(ev.x) != "#5":
            return
        if not self.bridge.target_tracks:
            messagebox.showinfo("Session Transfer", "Load the target session first to map tracks.")
            return
        x, y, w, h = self.tree.bbox(row, "#5")
        used = {v for k, v in self.dest.items() if k != row and self.selected.get(k) and v != NEW_TRACK}
        choices = [NEW_TRACK] + [t.name for t in self.bridge.target_tracks if t.name not in used]
        cb = ttk.Combobox(self.tree, values=choices, state="readonly")
        cb.set(self.dest.get(row, NEW_TRACK))
        cb.place(x=x, y=y, width=w, height=h)
        cb.focus_set()

        def commit(_=None):
            self.dest[row] = cb.get()
            self.selected[row] = True
            cb.destroy()
            self._refresh()
        cb.bind("<<ComboboxSelected>>", commit)
        cb.bind("<FocusOut>", lambda _: cb.destroy())
        cb.bind("<Escape>", lambda _: cb.destroy())

    def on_apply(self):
        if not self._need_connection():
            return
        if not self.bridge.source_tracks or not self.bridge.target_tracks:
            return messagebox.showinfo("Session Transfer", "Analyze the source and load the target first.")
        mapping = {s: self.dest.get(s, NEW_TRACK) for s, on in self.selected.items() if on}
        if not mapping:
            return messagebox.showinfo("Session Transfer", "Select at least one track.")
        onto = [f"  {s} → {d}" for s, d in mapping.items() if d != NEW_TRACK]
        new = [f"  {s}" for s, d in mapping.items() if d == NEW_TRACK]
        txt = ""
        if onto:
            txt += "Apply onto existing tracks:\n" + "\n".join(onto[:15]) + ("\n  …" if len(onto) > 15 else "") + "\n\n"
        if new:
            txt += "Add as new tracks:\n" + "\n".join(new[:15]) + ("\n  …" if len(new) > 15 else "") + "\n\n"
        if self.v_auto.get():
            txt += "The target will be saved as …_mix first (original untouched). Continue?"
        else:
            txt += "Tip: save a copy of the target first. Continue?"
        if not messagebox.askokcancel("Apply", txt):
            return
        self._start_apply()

    def _start_apply(self):
        mapping = {s: self.dest.get(s, NEW_TRACK) for s, on in self.selected.items() if on}
        if not mapping:
            return messagebox.showinfo("Session Transfer", "Select at least one track.")
        auto = self.v_auto.get()
        opts = TransferOptions(
            track_data_preset=self.preset_var.get().strip(),
            import_volume_automation=self.v_vol.get(),
            save_after=self.v_save.get() or auto,   # the _mix copy is always saved
        )

        def work():
            if auto:
                new = self.bridge.save_target_as_mix()
                self.q.put(("target", new))
            return self.bridge.apply(mapping, opts)
        self._run(work, lambda msg: (self.on_automatch(), messagebox.showinfo("Session Transfer", msg)))


def _ensure_ptsl():
    """Install the Pro Tools library on first run if it's missing."""
    try:
        import ptsl  # noqa: F401
        return
    except ImportError:
        pass
    import subprocess, sys
    root = tk.Tk(); root.withdraw()
    if sys.version_info < (3, 12) or sys.version_info.releaselevel != "final":
        messagebox.showerror(
            "Session Transfer",
            f"This Mac runs the app with Python {sys.version.split()[0]}, "
            "but the Pro Tools library needs a STABLE Python 3.12 or newer "
            "(not an alpha/beta).\n\n"
            "1. Install a stable Python (e.g. 3.14) from python.org/downloads/macos\n"
            "2. Run the Session Transfer installer command again.")
        sys.exit(1)
    messagebox.showinfo("Session Transfer",
                        "Installing the Pro Tools library (one time)… press OK and wait.")
    def pip(*args):
        r = None
        for extra in ([], ["--break-system-packages"]):
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--upgrade",
                                *args, *extra], capture_output=True, text=True)
            if r.returncode == 0:
                break
        return r
    r = pip("--only-binary=grpcio", "py-ptsl>=602")
    if r.returncode != 0:
        # py-ptsl pins an exact grpcio with no prebuilt wheel for the newest
        # Python: install a newer prebuilt grpcio, then py-ptsl without deps.
        r = pip("--only-binary=grpcio", "grpcio>=1.76", "protobuf>=7,<8")
        if r.returncode == 0:
            r = pip("--no-deps", "py-ptsl>=602")
    try:
        import importlib, site
        importlib.reload(site)
        import ptsl  # noqa: F401
    except ImportError:
        messagebox.showerror("Session Transfer",
                             "Could not install the Pro Tools library:\n\n" + (r.stderr or r.stdout)[-600:])
        sys.exit(1)
    root.destroy()


if __name__ == "__main__":
    _ensure_ptsl()
    App().mainloop()
