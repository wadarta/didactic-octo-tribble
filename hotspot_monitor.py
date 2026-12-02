#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MikroTik Hotspot Monitor - برنامج سطح مكتب
Python 3.8+ , no external packages (tkinter + socket only).
Run:  python hotspot_monitor.py
"""
import csv
import json
import os
import queue
import shutil
import socket
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, simpledialog, ttk

try:
    import winsound
except ImportError:  # not Windows
    winsound = None

CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".hotspot_monitor.json")


# ------------------------------------------------------------------
# Minimal RouterOS API client
# ------------------------------------------------------------------
import rossetup

IS_MAC = sys.platform == "darwin"
UIF = "Segoe UI" if os.name == "nt" else ("Helvetica Neue" if IS_MAC else "DejaVu Sans")
MONO = "Consolas" if os.name == "nt" else ("Menlo" if IS_MAC else "DejaVu Sans Mono")


class RouterOSError(Exception):
    pass


class RouterOS:
    def __init__(self, host, port, user, password, timeout=6):
        self.lock = threading.Lock()
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        self.sock.settimeout(timeout)
        self.talk("/login", {"name": user, "password": password})

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    @staticmethod
    def _enc(n):
        if n < 0x80:
            return bytes([n])
        if n < 0x4000:
            return bytes([(n >> 8) | 0x80, n & 0xFF])
        if n < 0x200000:
            return bytes([(n >> 16) | 0xC0, (n >> 8) & 0xFF, n & 0xFF])
        return bytes([(n >> 24) | 0xE0, (n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF])

    def _rd(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise RouterOSError("Connection closed by router")
            buf += chunk
        return buf

    def _rdlen(self):
        c = self._rd(1)[0]
        if not c & 0x80:
            return c
        if (c & 0xC0) == 0x80:
            return ((c & 0x3F) << 8) + self._rd(1)[0]
        if (c & 0xE0) == 0xC0:
            c &= 0x1F
            for _ in range(2):
                c = (c << 8) + self._rd(1)[0]
            return c
        if (c & 0xF0) == 0xE0:
            c &= 0x0F
            for _ in range(3):
                c = (c << 8) + self._rd(1)[0]
            return c
        v = 0
        for _ in range(4):
            v = (v << 8) + self._rd(1)[0]
        return v

    def _word(self, w):
        b = w.encode("utf-8")
        self.sock.sendall(self._enc(len(b)) + b)

    def talk(self, cmd, attrs=None, queries=None):
        """Send a command; return list of dict rows. Raises RouterOSError on !trap.
        attrs -> =k=v words, queries -> ?k=v filter words."""
        with self.lock:
            self._word(cmd)
            for k, v in (attrs or {}).items():
                self._word("=%s=%s" % (k, v))
            for k, v in (queries or {}).items():
                self._word("?%s=%s" % (k, v))
            self._word("")
            rows, cur, typ, trap = [], {}, None, None
            while True:
                n = self._rdlen()
                if n == 0:
                    if typ == "!re":
                        rows.append(cur)
                    elif typ == "!trap":
                        trap = cur.get("message", "trap")
                    elif typ == "!done":
                        if trap:
                            raise RouterOSError(trap)
                        return rows
                    typ, cur = None, {}
                    continue
                w = self._rd(n).decode("utf-8", "replace")
                if w.startswith("!"):
                    typ, cur = w, {}
                elif w.startswith("="):
                    k, _, v = w[1:].partition("=")
                    cur[k] = v


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def fmt_bytes(b):
    try:
        b = float(b)
    except (TypeError, ValueError):
        return "0 B"
    for u in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024 or u == "TB":
            return ("%.0f %s" if u == "B" else "%.1f %s") % (b, u)
        b /= 1024


def load_cfg():
    d = {"host": "192.168.88.1", "port": "8728", "user": "admin", "pass": "",
         "interval": "5", "max": "50", "save_pass": False, "routers": {}}
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            d.update(json.load(f))
    except (OSError, ValueError):
        pass
    d["vpn"] = {**VPN_DEFAULT, **(d.get("vpn") or {})}
    if not isinstance(d.get("routers"), dict):
        d["routers"] = {}
    if isinstance(d.get("print"), dict):
        PRINT_LAYOUT.update({k: d["print"].get(k, 0) for k in ("n", "cols", "rows")})
    return d


def save_cfg(d):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


# ------------------------------------------------------------------
# Application
# ------------------------------------------------------------------
def rtl_flip(fr):
    """Mirror a left-to-right grid form (labels with sticky='w') so it reads right-to-left."""
    kids = fr.grid_slaves()
    if not kids:
        return
    infos = [(k, k.grid_info()) for k in kids]
    if not any("w" in str(i.get("sticky", "")) for _k, i in infos) or any("e" in str(i.get("sticky", "")) for _k, i in infos):
        return
    mx = max(int(i["column"]) + int(i.get("columnspan", 1)) - 1 for _k, i in infos)
    weights = {c: fr.grid_columnconfigure(c).get("weight", 0) for c in range(mx + 1)}
    for k, i in infos:
        col, span = int(i["column"]), int(i.get("columnspan", 1))
        st = str(i.get("sticky", "")).translate(str.maketrans("we", "ew"))
        k.grid_configure(column=mx - (col + span - 1), sticky=st)
    for c, w in weights.items():
        fr.grid_columnconfigure(mx - c, weight=w)


def rtl_walk(w):
    for ch in w.winfo_children():
        rtl_walk(ch)
    if not getattr(w, "_rtl_done", False) and not isinstance(w, (ttk.Treeview, tk.Canvas, tk.Text)):
        try:
            if w.grid_slaves():
                w._rtl_done = True
                rtl_flip(w)
        except tk.TclError:
            pass


class Page(tk.Frame):
    """A full-window page that lives inside the main window (replaces separate Toplevel windows)."""

    def __init__(self, master, **kw):
        root = master.winfo_toplevel()
        super().__init__(root.container, bg=App.BG)
        self.root_app = root
        self._title = ""
        self._on_close = None
        root.push(self)

    # --- Toplevel-compatible shims ---
    def title(self, text=None):
        if text is not None:
            self._title = text
            self.root_app.refresh_title(self)
        return self._title

    def geometry(self, *_a):
        pass

    def minsize(self, *_a):
        pass

    def resizable(self, *_a):
        pass

    def protocol(self, name, fn):
        if name == "WM_DELETE_WINDOW":
            self._on_close = fn

    def lift(self, *_a):
        self.root_app.show(self)

    def go_back(self):
        if self._on_close:
            self._on_close()
        else:
            self.destroy()

    def destroy(self):
        try:
            self.root_app.pop(self)
        except Exception:  # noqa: BLE001
            pass
        super().destroy()


class App(tk.Tk):
    COLS = (("user", "المستخدم", 140), ("address", "IP", 120), ("mac-address", "MAC", 140),
            ("uptime", "مدة الاتصال", 110), ("bytes-in", "تحميل ↓", 100),
            ("bytes-out", "رفع ↑", 100), ("login-by", "الدخول", 110), ("server", "السيرفر", 100))

    def __init__(self):
        super().__init__()
        self.title("مراقب هوتسبوت ميكروتك")
        self._fit_screen()
        self.stack = []
        self.cfg = load_cfg()
        self.q = queue.Queue()
        self.ros = None
        self.running = False
        self.worker = None
        self.rows = []
        self.prev_keys = None
        self.alerted = False
        self.sort_key, self.sort_rev = "user", False
        self._build()
        self.after(200, self._pump)
        self.protocol("WM_DELETE_WINDOW", self._quit)
        self.bind("<Escape>", lambda _e: self.back())
        self.after(300, lambda: rtl_walk(self.home))

    # ---------------- adapt to any screen size ----------------
    def _fit_screen(self):
        self.ui_factor = 1.0
        self._side_shown = True
        try:
            self._fit_screen_impl()
        except Exception:  # noqa: BLE001
            self.geometry("1100x700")

    def _fit_screen_impl(self):
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        try:
            cur = float(self.tk.call("tk", "scaling"))          # pixels per point
        except tk.TclError:
            cur = 96 / 72
        lw, lh = sw / (cur * 72 / 96), sh / (cur * 72 / 96)     # logical (96-dpi) screen size
        self.ui_factor = max(0.8, min(1.25, lh / 900.0))
        if abs(self.ui_factor - 1) > 0.03:
            self.tk.call("tk", "scaling", cur * self.ui_factor)
        w = int(min(1360 * self.ui_factor, sw * 0.96))
        h = int(min(840 * self.ui_factor, sh * 0.90))
        x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 3)
        self.geometry("%dx%d+%d+%d" % (w, h, x, y))
        self.minsize(min(640, sw), min(440, sh))
        if sw <= 1100 or sh <= 700:                             # small screens: start maximised
            try:
                self.state("zoomed")
            except tk.TclError:
                try:
                    self.attributes("-zoomed", True)
                except tk.TclError:
                    pass
        self._side_shown = True
        self.bind("<Configure>", self._on_resize, add="+")

    def _toggle_side(self):
        sb = getattr(self, "sidebar", None)
        if sb is None:
            return
        if self._side_shown:
            sb.pack_forget()
        else:
            sb.pack(side="right", fill="y", before=self.container)
        self._side_shown = not self._side_shown

    def _on_resize(self, e):
        if e.widget is not self:
            return
        sb = getattr(self, "sidebar", None)
        if sb is None:
            return
        narrow = e.width < 900
        if narrow == getattr(self, "_was_narrow", None):
            return
        self._was_narrow = narrow
        if narrow and self._side_shown:
            sb.pack_forget()
            self._side_shown = False
        elif not narrow and not self._side_shown:
            sb.pack(side="right", fill="y", before=self.container)
            self._side_shown = True

    # ---------------- UI ----------------
    BG, CARD, LINE = "#0b1220", "#151d2e", "#27344d"
    TXT, MUT = "#e2e8f0", "#94a3b8"
    ACC, OK, WARN, BAD = "#fbbf24", "#22c55e", "#f59e0b", "#ef4444"

    def _build(self):
        BG, CARD, LINE, TXT, MUT = self.BG, self.CARD, self.LINE, self.TXT, self.MUT
        ACC, OK, WARN, BAD = self.ACC, self.OK, self.WARN, self.BAD
        self.configure(bg=BG)
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        F = UIF
        st.configure(".", background=BG, foreground=TXT, font=(F, 12), bordercolor=LINE,
                     lightcolor=BG, darkcolor=BG, troughcolor=CARD, focuscolor=BG)
        st.configure("TFrame", background=BG)
        st.configure("TLabel", background=BG, foreground=TXT)
        st.configure("TLabelframe", background=BG, bordercolor=LINE, relief="solid")
        st.configure("TLabelframe.Label", background=BG, foreground=ACC, font=(F, 12, "bold"))
        st.configure("TEntry", font=(F, 13), fieldbackground="#0b1220", foreground=TXT, insertcolor=TXT,
                     bordercolor=LINE, padding=5)
        st.map("TEntry", bordercolor=[("focus", ACC)])
        FIELD = "#0b1220"
        for w in ("TCombobox", "TSpinbox"):
            st.configure(w, font=(F, 13), fieldbackground=FIELD, background=LINE, foreground=TXT, arrowcolor=TXT,
                         insertcolor=TXT, bordercolor=LINE, lightcolor=FIELD, darkcolor=FIELD,
                         selectbackground="#92400e", selectforeground="#ffffff", padding=5)
            st.map(w, fieldbackground=[("readonly", FIELD), ("disabled", CARD)],
                   foreground=[("readonly", TXT), ("disabled", MUT)],
                   selectbackground=[("readonly", FIELD)], selectforeground=[("readonly", TXT)],
                   background=[("active", "#475569")], bordercolor=[("focus", ACC)])
        # dropdown list of comboboxes
        self.option_add("*TCombobox*Listbox.background", FIELD)
        self.option_add("*TCombobox*Listbox.foreground", TXT)
        self.option_add("*TCombobox*Listbox.selectBackground", "#92400e")
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.font", (F, 14))
        self.option_add("*Listbox.font", (F, 13))
        st.configure("TNotebook", tabposition="ne")
        for w in ("TEntry", "TCombobox", "TSpinbox"):
            self.option_add("*%s.justify" % w, "right")
        self.option_add("*TCombobox*Listbox.justify", "right")
        st.configure("TCheckbutton", background=BG, foreground=MUT)
        st.map("TCheckbutton", background=[("active", BG)], foreground=[("active", TXT)])
        for name, bg, fg, hov in (("Accent", ACC, "#1a1405", "#fcd34d"),
                                  ("Danger", BAD, "#ffffff", "#f87171"),
                                  ("Ghost", LINE, TXT, "#475569")):
            st.configure(name + ".TButton", background=bg, foreground=fg, borderwidth=0,
                         padding=(14, 7), font=(F, 12, "bold"))
            st.map(name + ".TButton", background=[("active", hov), ("pressed", hov)])
        st.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TXT,
                     rowheight=int(38 * getattr(self, 'ui_factor', 1)), borderwidth=0, font=(F, 12))
        st.map("Treeview", background=[("selected", "#92400e")], foreground=[("selected", "#ffffff")])
        st.configure("Treeview.Heading", background="#273449", foreground=MUT, relief="flat",
                     padding=8, font=(F, 12, "bold"))
        st.map("Treeview.Heading", background=[("active", "#334155")])
        st.configure("Vertical.TScrollbar", background=LINE, arrowcolor=MUT, bordercolor=BG)
        st.configure("TPanedwindow", background=BG)

        # ---- header ----
        hd = tk.Frame(self, bg=CARD)
        hd.pack(fill="x")
        self.hd = hd
        tk.Frame(hd, bg=ACC, width=5).pack(side="right", fill="y")
        self.lbl_title = tk.Label(hd, text="📡  مراقب هوتسبوت ميكروتك", bg=CARD, fg=TXT,
                                  font=(F, 20, "bold"))
        self.lbl_title.pack(side="right", padx=14, pady=12)
        self.btn_back = ttk.Button(hd, text="رجوع ▶", style="Ghost.TButton", command=self.back)
        mid = tk.Frame(self, bg=BG)
        mid.pack(fill="both", expand=True)
        self._build_sidebar(mid)
        self.container = tk.Frame(mid, bg=BG)
        self.container.pack(side="left", fill="both", expand=True)
        self.home = tk.Frame(self.container, bg=BG)
        self.home.pack(fill="both", expand=True)
        ttk.Button(hd, text="☰", style="Ghost.TButton", width=3, command=self._toggle_side).pack(side="left", padx=(12, 0))
        pill = tk.Frame(hd, bg=CARD)
        pill.pack(side="left", padx=18)
        self.dot = tk.Canvas(pill, width=14, height=14, bg=CARD, highlightthickness=0)
        self.dot.pack(side="left")
        self._dot_id = self.dot.create_oval(2, 2, 12, 12, fill=MUT, outline="")
        self.status = tk.Label(pill, text="غير متصل", bg=CARD, fg=MUT, font=(F, 12))
        self.status.pack(side="left", padx=6)

        # ---- connection bar ----
        bar = ttk.LabelFrame(self.home, text=" الاتصال بالراوتر ")
        bar.pack(fill="x", padx=14, pady=(12, 6))
        self.v = {k: tk.StringVar(value=str(self.cfg[k])) for k in ("host", "port", "user", "pass", "interval", "max")}
        self.v_save = tk.BooleanVar(value=self.cfg.get("save_pass", False))
        fields = (("IP", "host", 16), ("Port", "port", 6), ("المستخدم", "user", 12),
                  ("كلمة المرور", "pass", 14), ("تحديث (ث)", "interval", 4), ("حد التنبيه", "max", 5))
        bar._rtl_done = True                       # keep this bar exactly as before (no mirroring)
        for i, (lbl, key, w) in enumerate(fields):
            ttk.Label(bar, text=lbl, foreground=MUT).grid(row=0, column=i * 2, padx=(12, 3), pady=8)
            ttk.Entry(bar, textvariable=self.v[key], width=w, show="*" if key == "pass" else "").grid(row=0, column=i * 2 + 1, pady=8)
        ttk.Checkbutton(bar, text="حفظ كلمة المرور", variable=self.v_save).grid(row=0, column=12, padx=14)
        self.btn_conn = ttk.Button(bar, text="اتصال", style="Accent.TButton", command=self.toggle)
        self.btn_conn.grid(row=0, column=13, padx=10)
        ttk.Label(bar, text="الراوترات المحفوظة", foreground=MUT).grid(row=1, column=0, columnspan=2, padx=(12, 3), pady=(0, 8), sticky="w")
        self.cb_routers = ttk.Combobox(bar, state="readonly", width=34)
        self.cb_routers.grid(row=1, column=2, columnspan=4, pady=(0, 8), sticky="w")
        self.cb_routers.bind("<<ComboboxSelected>>", lambda _e: self._router_select())
        ttk.Button(bar, text="حفظ", style="Ghost.TButton", command=self._router_save).grid(row=1, column=6, padx=4, pady=(0, 8), sticky="w")
        ttk.Button(bar, text="حذف", style="Ghost.TButton", command=self._router_del).grid(row=1, column=7, padx=4, pady=(0, 8), sticky="w")
        ttk.Button(bar, text="🔐 VPN", style="Ghost.TButton", command=self.open_vpn).grid(row=1, column=13, padx=10, pady=(0, 8))
        self._routers_refresh()

        # ---- stat cards ----
        row = tk.Frame(self.home, bg=BG)
        row.pack(fill="x", padx=10, pady=4)
        self.stat = {}
        for i, (key, title, col) in enumerate((("active", "المتصلون الآن", ACC), ("users", "إجمالي المستخدمين", "#a78bfa"),
                                               ("hosts", "الأجهزة", "#2dd4bf"), ("cpu", "المعالج CPU", WARN),
                                               ("mem", "الذاكرة", "#f472b6"))):
            card = tk.Frame(row, bg=CARD, highlightbackground=LINE, highlightthickness=1)
            card.grid(row=0, column=i, sticky="nsew", padx=4)
            row.columnconfigure(i, weight=1)
            tk.Frame(card, bg=col, height=3).pack(fill="x")
            tk.Label(card, text=title, bg=CARD, fg=MUT, font=(F, 12)).pack(pady=(10, 0))
            lab = tk.Label(card, text="–", bg=CARD, fg=col, font=(F, 32, "bold"))
            lab.pack(pady=(0, 12))
            lab._base = col
            self.stat[key] = lab
        self.lbl_info = ttk.Label(self.home, text="", foreground=MUT)
        self.lbl_info.pack(fill="x", padx=16, pady=(2, 0))

        # ---- toolbar ----
        tb = ttk.Frame(self.home)
        tb.pack(fill="x", padx=14, pady=8)
        ttk.Label(tb, text="🔍", font=(F, 15)).pack(side="right")
        self.v_search = tk.StringVar()
        self.v_search.trace_add("write", lambda *_: self._render())
        ttk.Entry(tb, textvariable=self.v_search, width=32).pack(side="right", padx=6)
        ttk.Button(tb, text="طرد المحدد", style="Danger.TButton", command=self.kick).pack(side="right")
        ttk.Button(tb, text="تصدير CSV", style="Ghost.TButton", command=self.export).pack(side="right", padx=6)
        ttk.Button(tb, text="تحديث الآن", style="Ghost.TButton", command=self.poll_now).pack(side="right")
        ttk.Button(tb, text="🎫 الكروت والبروفايلات", style="Accent.TButton", command=self.open_vouchers).pack(side="right", padx=14)
        ttk.Button(tb, text="⏳ صلاحية الكروت", style="Ghost.TButton", command=self.open_cardwatch).pack(side="right", padx=4)
        ttk.Button(tb, text="💬 واتساب ويب", style="Ghost.TButton", command=self.open_whatsapp).pack(side="right", padx=4)
        ttk.Button(tb, text="🧰 سكربت تنصيب", style="Ghost.TButton", command=self.open_setup).pack(side="right", padx=4)
        ttk.Button(tb, text="🗂 كل الكروت", style="Accent.TButton", command=self.open_cards).pack(side="right", padx=4)
        ttk.Button(tb, text="📊 تقرير الهوتسبوت", style="Accent.TButton", command=self.open_report).pack(side="right", padx=4)
        ttk.Button(tb, text="🕒 ضبط الوقت", style="Ghost.TButton", command=self.open_clock).pack(side="right", padx=4)

        # ---- table + log ----
        pw = ttk.PanedWindow(self.home, orient="vertical")
        pw.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        tf = ttk.Frame(pw)
        self.tree = ttk.Treeview(tf, columns=[c[0] for c in self.COLS], show="headings", selectmode="extended")
        for key, title, w in self.COLS:
            self.tree.heading(key, text=title, command=lambda k=key: self._sort(k))
            self.tree.column(key, width=w, anchor="center")
        self.tree.tag_configure("odd", background="#1b2538")
        self.tree.tag_configure("even", background=CARD)
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        pw.add(tf, weight=4)

        lf = ttk.LabelFrame(pw, text=" سجل الأحداث ")
        self.log = tk.Text(lf, height=7, state="disabled", font=(MONO, 12), wrap="none",
                           bg="#0b1220", fg=TXT, relief="flat", bd=0, padx=8, pady=6,
                           selectbackground="#92400e", insertbackground=TXT)
        self.log.tag_configure("in", foreground="#4ade80")
        self.log.tag_configure("out", foreground="#fbbf24")
        self.log.tag_configure("bad", foreground="#f87171")
        ls = ttk.Scrollbar(lf, command=self.log.yview)
        self.log.configure(yscrollcommand=ls.set)
        self.log.pack(side="left", fill="both", expand=True)
        ls.pack(side="right", fill="y")
        pw.add(lf, weight=1)

    def _set_status(self, text, kind="idle"):
        col = {"ok": self.OK, "bad": self.BAD, "wait": self.WARN}.get(kind, self.MUT)
        self.status.config(text=text, fg=col)
        self.dot.itemconfig(self._dot_id, fill=col)

    # ---------------- connection control ----------------
    def toggle(self):
        if self.running:
            self.stop()
        else:
            self.start()

    def start(self):
        try:
            int(self.v["port"].get()); float(self.v["interval"].get()); int(self.v["max"].get())
        except ValueError:
            messagebox.showerror("خطأ", "Port والفاصل وحد التنبيه يجب أن تكون أرقاماً")
            return
        self.cfg.update({k: v.get() for k, v in self.v.items()})
        self.cfg["save_pass"] = self.v_save.get()
        self.persist()
        self.running = True
        self.prev_keys = None
        self.btn_conn.config(text="قطع الاتصال")
        self._set_status("جاري الاتصال ...", "wait")
        self.worker = threading.Thread(target=self._loop, daemon=True)
        self.worker.start()

    def persist(self):
        vpn = dict(self.cfg.get("vpn", VPN_DEFAULT))
        if not vpn.get("save_pass"):
            vpn["pass"] = ""
        routers = {n: ({**r, "pass": ""} if not self.cfg.get("save_pass") else r) for n, r in self.cfg.get("routers", {}).items()}
        save_cfg({**self.cfg, "pass": self.cfg.get("pass", "") if self.cfg.get("save_pass") else "", "vpn": vpn, "routers": routers})

    def _routers_refresh(self):
        self.cb_routers["values"] = list(self.cfg.get("routers", {}))

    def _router_select(self):
        r = self.cfg["routers"].get(self.cb_routers.get())
        if r:
            for k in ("host", "port", "user", "pass"):
                self.v[k].set(r.get(k, ""))

    def _router_save(self):
        name = simpledialog.askstring("اسم الراوتر", "اسم لحفظ هذا الراوتر:", initialvalue=self.v["host"].get(), parent=self)
        if not name:
            return
        self.cfg.setdefault("routers", {})[name] = {k: self.v[k].get() for k in ("host", "port", "user", "pass")}
        self.cfg["save_pass"] = self.v_save.get()
        self.persist()
        self._routers_refresh()
        self.cb_routers.set(name)

    def _router_del(self):
        name = self.cb_routers.get()
        if name and name in self.cfg.get("routers", {}) and messagebox.askyesno("حذف", "حذف الراوتر «%s» من القائمة؟" % name):
            del self.cfg["routers"][name]
            self.persist()
            self._routers_refresh()
            self.cb_routers.set("")

    # ---------------- right sidebar (RTL navigation) ----------------
    def _build_sidebar(self, parent):
        BG, CARD, LINE, TXT, MUT, ACC = self.BG, self.CARD, self.LINE, self.TXT, self.MUT, self.ACC
        F = UIF
        sb = tk.Frame(parent, bg="#0f1729", width=int(230 * getattr(self, "ui_factor", 1)))
        self.sidebar = sb
        sb.pack(side="right", fill="y")
        sb.pack_propagate(False)
        tk.Label(sb, text="مراقب هوتسبوت", bg="#0f1729", fg=ACC, font=(F, 21, "bold")).pack(pady=(18, 0))
        tk.Label(sb, text="NETWORK CONTROL CENTER", bg="#0f1729", fg=MUT, font=(F, 10, "bold")).pack()
        tk.Frame(sb, bg=LINE, height=1).pack(fill="x", padx=14, pady=12)
        self._side_items = {}

        def item(parent_, text, cmd, sub=False):
            lab = tk.Label(parent_, text=("•  " if sub else "") + text, bg=CARD, fg=TXT,
                           font=(F, 12, "bold"), anchor="e", cursor="hand2",
                           padx=14, pady=8 if sub else 10)
            lab.pack(fill="x", padx=(14 if not sub else 22, 14), pady=3)
            lab.bind("<Enter>", lambda _e: lab.config(bg="#1f2b44"))
            lab.bind("<Leave>", lambda _e: lab.config(bg=self._side_bg(lab)))
            lab.bind("<Button-1>", lambda _e: cmd())
            lab._key = text
            self._side_items[text] = lab
            return lab

        item(sb, "الرئيسية", self.go_home)

        def group(title, entries, opened=True):
            hdr = tk.Label(sb, text="", bg="#0f1729", fg=ACC, font=(F, 12, "bold"),
                           anchor="e", cursor="hand2", padx=18, pady=6)
            hdr.pack(fill="x", pady=(10, 0))
            box = tk.Frame(sb, bg="#0f1729")
            for t, c in entries:
                item(box, t, c, sub=True)
            state = {"open": opened}

            def paint():
                hdr.config(text=("▲  " if state["open"] else "▼  ") + title)
                if state["open"]:
                    box.pack(fill="x", after=hdr)
                else:
                    box.pack_forget()

            def toggle(_e=None):
                state["open"] = not state["open"]
                paint()
            hdr.bind("<Button-1>", toggle)
            paint()

        group("الكروت والباقات", [
            ("الكروت والبروفايلات", self.open_vouchers),
            ("كل الكروت", self.open_cards),
            ("صلاحية الكروت", self.open_cardwatch),
        ])
        group("المتابعة والتقارير", [
            ("تقرير الهوتسبوت", self.open_report),
            ("ضبط الوقت", self.open_clock),
            ("واتساب ويب", self.open_whatsapp),
        ])
        group("البرنامج", [
            ("سكربت تنصيب", self.open_setup),
            ("VPN", self.open_vpn),
        ])
        self._side_mark("الرئيسية")

    def _side_bg(self, lab):
        return "#5b4a14" if getattr(lab, "_key", None) == getattr(self, "_side_cur", None) else self.CARD

    def _side_mark(self, key):
        self._side_cur = key
        for k, lab in getattr(self, "_side_items", {}).items():
            lab.config(bg=self._side_bg(lab), fg=self.ACC if k == key else self.TXT)

    def go_home(self):
        for pg in list(reversed(self.stack)):
            try:
                pg.go_back()
            except Exception:  # noqa: BLE001
                pass

    # ---------------- in-window pages ----------------
    def push(self, page):
        cur = self.stack[-1] if self.stack else self.home
        cur.pack_forget()
        self.stack.append(page)
        page.pack(fill="both", expand=True)
        self._sync_header()
        self.after(150, lambda: rtl_walk(page) if page.winfo_exists() else None)

    def pop(self, page):
        if page not in self.stack:
            return
        was_top = self.stack[-1] is page
        self.stack.remove(page)
        page.pack_forget()
        if was_top:
            (self.stack[-1] if self.stack else self.home).pack(fill="both", expand=True)
        self._sync_header()

    def show(self, page):
        if page not in self.stack:
            return
        self.stack.remove(page)
        (self.stack[-1] if self.stack else self.home).pack_forget()
        self.stack.append(page)
        page.pack(fill="both", expand=True)
        self._sync_header()

    def back(self):
        if self.stack:
            self.stack[-1].go_back()

    def refresh_title(self, page):
        if self.stack and self.stack[-1] is page:
            self._sync_header()

    def _sync_header(self):
        try:
            t = self.stack[-1].title() if self.stack else ""
            keys = {"🎫": "الكروت والبروفايلات", "🗂": "كل الكروت", "⏳": "صلاحية الكروت", "📊": "تقرير الهوتسبوت",
                    "🕒": "ضبط الوقت", "💬": "واتساب ويب", "🧰": "سكربت تنصيب"}
            cur = "الرئيسية" if not self.stack else next((v for k, v in keys.items() if k in (t or "")), None)
            self._side_mark(cur)
        except Exception:  # noqa: BLE001
            pass
        if self.stack:
            self.lbl_title.config(text=self.stack[-1].title() or "")
            if not self.btn_back.winfo_ismapped():
                self.btn_back.pack(side="right", padx=(14, 0), before=self.lbl_title)
        else:
            self.lbl_title.config(text="📡  مراقب هوتسبوت ميكروتك")
            self.btn_back.pack_forget()

    def open_cards(self):
        if not self.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً")
            return
        if getattr(self, "_cp", None) and self._cp.winfo_exists():
            self._cp.lift()
            return
        self._cp = CardsPage(self)

    def open_whatsapp(self):
        """WhatsApp Web in its own app window (scan the QR once; the session is remembered)."""
        import importlib.util
        has_view = importlib.util.find_spec("webview") is not None
        if not has_view and not messagebox.askyesno(
                "واتساب ويب",
                "لفتح واتساب داخل نافذة البرنامج ثبّت المكتبة مرة واحدة:\n\npip install pywebview\n\n"
                "هل تريد فتحه الآن في المتصفح بدلاً من ذلك؟", parent=self):
            return
        import subprocess
        try:
            if getattr(sys, "frozen", False):
                cmd = [sys.executable, "--whatsapp"]
            else:
                cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "wa_web.py")]
            subprocess.Popen(cmd)
        except Exception as e:  # noqa: BLE001
            import webbrowser
            webbrowser.open("https://web.whatsapp.com")
            messagebox.showinfo("واتساب ويب", "تعذر فتح النافذة (%s). فُتح في المتصفح." % e, parent=self)

    def open_setup(self):
        if getattr(self, "_sp", None) and self._sp.winfo_exists():
            self._sp.lift()
            return
        self._sp = SetupScriptPage(self)

    def open_report(self):
        if not self.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً")
            return
        if getattr(self, "_rp", None) and self._rp.winfo_exists():
            self._rp.lift()
            return
        self._rp = ReportPage(self)

    def open_vpn(self):
        if getattr(self, "_vpnw", None) and self._vpnw.winfo_exists():
            self._vpnw.lift()
            return
        self._vpnw = VPNWindow(self)

    def stop(self):
        self.running = False
        if self.ros:
            self.ros.close()
            self.ros = None
        self.btn_conn.config(text="اتصال")
        self._set_status("غير متصل")

    def poll_now(self):
        self._wake = True

    _wake = False

    def _loop(self):
        v = self.cfg.get("vpn", {})
        last_vpn = time.time()
        if v.get("auto"):
            ok, msg = vpn_ensure(self.cfg)
            self.q.put(("log", ("VPN: " + msg, "in" if ok else "bad")))
        while self.running:
            try:
                if not self.ros:
                    self.ros = RouterOS(self.cfg["host"], self.cfg["port"], self.cfg["user"], self.cfg["pass"])
                r = self.ros
                active = r.talk("/ip/hotspot/active/print")
                users = len(r.talk("/ip/hotspot/user/print", {".proplist": ".id"}))
                hosts = len(r.talk("/ip/hotspot/host/print", {".proplist": ".id"}))
                res = (r.talk("/system/resource/print") or [{}])[0]
                ident = (r.talk("/system/identity/print") or [{}])[0].get("name", "")
                self.q.put(("data", dict(active=active, users=users, hosts=hosts, res=res, ident=ident)))
            except Exception as e:  # noqa: BLE001
                if self.ros:
                    self.ros.close()
                    self.ros = None
                self.q.put(("error", str(e)))
                if v.get("auto") and time.time() - last_vpn > 60 and not tcp_reachable(self.cfg["host"], self.cfg["port"], 2):
                    last_vpn = time.time()
                    ok, msg = vpn_ensure(self.cfg)
                    self.q.put(("log", ("VPN: " + msg, "in" if ok else "bad")))
            # sleep in small steps so stop/refresh react quickly
            end = time.time() + max(1.0, float(self.cfg["interval"] or 5))
            while self.running and time.time() < end and not self._wake:
                time.sleep(0.2)
            self._wake = False

    # ---------------- UI updates ----------------
    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "data":
                    self._on_data(payload)
                elif kind == "error":
                    self._set_status("خطأ: " + payload[:80], "bad")
                    self._log("خطأ اتصال: " + payload, "bad")
                elif kind == "log":
                    self._log(*payload)
        except queue.Empty:
            pass
        self.after(200, self._pump)

    def _on_data(self, d):
        self.rows = d["active"]
        res = d["res"]
        n, mx = len(self.rows), int(self.cfg["max"] or 0)
        self.stat["active"].config(text=str(n), fg=self.BAD if mx and n > mx else self.stat["active"]._base)
        self.stat["users"].config(text=str(d["users"]))
        self.stat["hosts"].config(text=str(d["hosts"]))
        cpu = int(res.get("cpu-load", 0) or 0)
        self.stat["cpu"].config(text="%d%%" % cpu, fg=self.BAD if cpu > 90 else self.stat["cpu"]._base)
        tot, free = int(res.get("total-memory", 0) or 0), int(res.get("free-memory", 0) or 0)
        self.stat["mem"].config(text="%d%%" % (100 * (tot - free) / tot) if tot else "–")
        self.lbl_info.config(text="%s  |  %s  |  RouterOS %s  |  uptime %s" % (
            d["ident"], res.get("board-name", ""), res.get("version", ""), res.get("uptime", "")))
        self._set_status("متصل — آخر تحديث " + datetime.now().strftime("%H:%M:%S"), "ok")
        self.title("(%d) مراقب هوتسبوت ميكروتك" % n)

        # login / logout detection
        keys = {(r.get("user"), r.get("mac-address")): r for r in self.rows}
        if self.prev_keys is not None:
            for k in keys.keys() - self.prev_keys.keys():
                self._log("دخول  %s  %s  %s" % (k[0], keys[k].get("address", ""), k[1]), "in")
            for k in self.prev_keys.keys() - keys.keys():
                self._log("خروج  %s  %s  %s" % (k[0], self.prev_keys[k].get("address", ""), k[1]), "out")
        self.prev_keys = keys
        if mx and n > mx and not self.alerted:
            self.alerted = True
            self._log("تنبيه: عدد المتصلين %d تجاوز الحد %d" % (n, mx), "bad")
            self._beep()
        elif mx and n <= mx:
            self.alerted = False
        self._render()

    def _render(self):
        q = self.v_search.get().strip().lower()
        rows = [r for r in self.rows if not q or any(q in (r.get(k) or "").lower() for k in ("user", "address", "mac-address"))]
        k = self.sort_key
        num = k.startswith("bytes")
        rows.sort(key=lambda r: float(r.get(k) or 0) if num else (r.get(k) or "").lower(), reverse=self.sort_rev)
        sel = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        for n_, r in enumerate(rows):
            vals = []
            for key, _, _ in self.COLS:
                v = r.get(key, "")
                vals.append(fmt_bytes(v) if key.startswith("bytes") else v)
            self.tree.insert("", "end", iid=r.get(".id"), values=vals, tags=("odd" if n_ % 2 else "even",))
        for iid in sel:
            if self.tree.exists(iid):
                self.tree.selection_add(iid)

    def _sort(self, key):
        self.sort_rev = (not self.sort_rev) if key == self.sort_key else False
        self.sort_key = key
        self._render()

    def _log(self, text, tag=""):
        self.log.config(state="normal")
        self.log.insert("end", "[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), text), tag)
        self.log.see("end")
        self.log.config(state="disabled")

    def _beep(self):
        if winsound:
            threading.Thread(target=lambda: winsound.Beep(1000, 400), daemon=True).start()
        else:
            self.bell()

    # ---------------- actions ----------------
    def kick(self):
        sel = self.tree.selection()
        if not sel or not self.ros:
            return
        if not messagebox.askyesno("تأكيد", "طرد %d مستخدم؟" % len(sel)):
            return

        def work(ids, ros):
            for i in ids:
                try:
                    ros.talk("/ip/hotspot/active/remove", {".id": i})
                    self.q.put(("log", ("تم الطرد: " + i, "out")))
                except Exception as e:  # noqa: BLE001
                    self.q.put(("log", ("فشل الطرد: %s" % e, "bad")))
            self._wake = True

        threading.Thread(target=work, args=(list(sel), self.ros), daemon=True).start()

    def open_vouchers(self):
        if not self.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً")
            return
        if getattr(self, "_vw", None) and self._vw.winfo_exists():
            self._vw.lift()
            return
        self._vw = VoucherWindow(self)

    def open_cardwatch(self):
        if not self.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً")
            return
        if getattr(self, "_cwatch", None) and self._cwatch.winfo_exists():
            self._cwatch.lift()
            return
        self._cwatch = CardWatchWindow(self)

    def open_clock(self):
        if not self.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً")
            return
        if getattr(self, "_cw", None) and self._cw.winfo_exists():
            self._cw.lift()
            return
        self._cw = ClockWindow(self)

    def export(self):
        if not self.rows:
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile="hotspot_active_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M"))
        if not path:
            return
        keys = [c[0] for c in self.COLS]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(keys)
            for r in self.rows:
                w.writerow([r.get(k, "") for k in keys])
        self._log("تم التصدير: " + path)

    def _quit(self):
        self.running = False
        if self.ros:
            self.ros.close()
        v = self.cfg.get("vpn", {})
        if v.get("auto_off"):
            t = threading.Thread(target=run_vpn, args=(v, "down"), daemon=True)
            t.start()
            t.join(8)
        self.destroy()


# ------------------------------------------------------------------
# Voucher / profile helpers
# ------------------------------------------------------------------
import html as _html
import re as _re
import secrets
import subprocess
import tempfile
import webbrowser

CHARSETS = {
    "أرقام فقط": "0123456789",
    "أحرف صغيرة وأرقام": "abcdefghijkmnpqrstuvwxyz23456789",   # no confusing l,o,0,1
    "أحرف كبيرة وأرقام": "ABCDEFGHJKLMNPQRSTUVWXYZ23456789",
}
MODES = ("يوزر وباسوورد مختلفان", "يوزر فقط (الباسوورد = اليوزر)", "يوزر فقط (بدون باسوورد)")


def parse_size(text):
    """'500M' / '1G' / '2.5G' / '1024' -> bytes (int). '' -> None."""
    t = (text or "").strip().upper().replace(" ", "")
    if not t:
        return None
    m = _re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?)B?", t)
    if not m:
        raise ValueError("حجم غير صحيح: " + text)
    mult = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}[m.group(2)]
    return int(float(m.group(1)) * mult)


def gen_cards(count, mode, charset, prefix, ulen, plen, existing=()):
    """mode: 0 = user+different password, 1 = password same as user, 2 = no password.
    Return list of (user, password) with unique usernames."""
    used = set(existing)
    out = []
    guard = 0
    while len(out) < count:
        guard += 1
        if guard > count * 50 + 1000:
            raise ValueError("لا يمكن توليد هذا العدد من الكروت بهذا الطول/الأحرف، زد الطول")
        u = prefix + "".join(secrets.choice(charset) for _ in range(ulen))
        if u in used:
            continue
        used.add(u)
        p = u if mode == 1 else "" if mode == 2 else "".join(secrets.choice(charset) for _ in range(plen))
        out.append((u, p))
    return out


_HDR = {"user": "user", "username": "user", "name": "user", "login": "user", "اليوزر": "user",
        "password": "password", "pass": "password", "pwd": "password", "الباسوورد": "password",
        "profile": "profile", "البروفايل": "profile",
        "uptime": "uptime", "limit-uptime": "uptime", "time": "uptime", "المدة": "uptime",
        "bytes": "bytes", "limit-bytes-total": "bytes", "data": "bytes", "size": "bytes", "الحجم": "bytes",
        "comment": "comment", "batch": "comment"}


def parse_cards_text(text, profile="", uptime="", bytes_text=""):
    """Parse CSV/TXT/pasted text into card dicts.
    Header optional. Without header: col1=user, col2=password (defaults to user)."""
    lines = [ln for ln in text.replace("\ufeff", "").splitlines() if ln.strip()]
    if not lines:
        return []
    first = lines[0]
    delim = next((d for d in (",", ";", "\t", "|") if d in first), None)
    if delim:
        def split(ln):
            return [c.strip().strip('"') for c in next(csv.reader([ln], delimiter=delim))]
    else:
        def split(ln):
            return ln.split()
    head = [c.lower() for c in split(first)]
    has_header = any(h in _HDR for h in head)
    if has_header:
        cols = {_HDR[h]: i for i, h in enumerate(head) if h in _HDR}
        lines = lines[1:]
    else:
        cols = {"user": 0, "password": 1}
    if "user" not in cols:
        raise ValueError("لم أجد عمود اليوزر في الملف")
    out, seen = [], set()
    for n, ln in enumerate(lines, 2 if has_header else 1):
        cells = split(ln)

        def get(k, default=""):
            i = cols.get(k)
            return cells[i].strip() if i is not None and i < len(cells) and cells[i].strip() else default

        user = get("user")
        if not user or user in seen:
            continue
        seen.add(user)
        bt = get("bytes", bytes_text)
        try:
            size = parse_size(bt)
        except ValueError as e:
            raise ValueError("سطر %d: %s" % (n, e))
        out.append({"user": user, "password": get("password", user), "profile": get("profile", profile),
                    "uptime": get("uptime", uptime), "bytes": bt, "size": size, "comment": get("comment")})
    return out


class VoucherWindow(Page):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("الكروت والبروفايلات")
        self.geometry("1000x700")
        self.minsize(900, 600)
        self.configure(bg=App.BG)
        self.profiles = []
        self.cards = []          # generated: dicts
        self.last_batch = ""
        self.job = None          # worker state dict
        self.q_ui = queue.Queue()
        self._pdf_busy = True

        st = ttk.Style(self)
        st.configure("TNotebook", background=App.BG, borderwidth=0)
        st.configure("TNotebook.Tab", background=App.CARD, foreground=App.MUT, padding=(18, 8),
                     font=(UIF, 12, "bold"))
        st.map("TNotebook.Tab", background=[("selected", App.ACC)], foreground=[("selected", "#1a1405")])

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=12, pady=12)
        self.tab_cards = ttk.Frame(nb)
        self.tab_prof = ttk.Frame(nb)
        nb.add(self.tab_cards, text="🎫  توليد الكروت")
        nb.add(self.tab_prof, text="⚙  البروفايلات")
        self._build_profiles()
        self._build_cards()
        self.load_profiles()

    # ================= Profiles tab =================
    def _build_profiles(self):
        t = self.tab_prof
        cols = (("name", "الاسم", 160), ("rate-limit", "السرعة (rx/tx)", 150), ("shared-users", "أجهزة", 80),
                ("session-timeout", "مدة الجلسة", 120), ("idle-timeout", "خمول", 100))
        self.ptree = ttk.Treeview(t, columns=[c[0] for c in cols], show="headings", height=9)
        for k, title, w in cols:
            self.ptree.heading(k, text=title)
            self.ptree.column(k, width=w, anchor="center")
        self.ptree.pack(fill="both", expand=True, padx=10, pady=(10, 6))

        bt = ttk.Frame(t)
        bt.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(bt, text="➕ إضافة بروفايل", style="Accent.TButton", command=lambda: self.edit_profile(False)).pack(side="right")
        ttk.Button(bt, text="✏ تعديل المحدد", style="Ghost.TButton", command=lambda: self.edit_profile(True)).pack(side="right", padx=6)
        ttk.Button(bt, text="حذف المحدد", style="Danger.TButton", command=self.delete_profile).pack(side="right")
        ttk.Button(bt, text="تحديث القائمة", style="Ghost.TButton", command=self.load_profiles).pack(side="right")
        self.ptree.bind("<Double-1>", lambda _e: self.edit_profile(True))

    def edit_profile(self, edit):
        if not self._ros():
            return
        prof = None
        if edit:
            sel = self.ptree.selection()
            prof = next((x for x in self.profiles if sel and x[".id"] == sel[0]), None)
            if not prof:
                messagebox.showinfo("حدد بروفايلاً", "اختر بروفايلاً من الجدول أولاً", parent=self)
                return
        ProfileEditPage(self, prof)

    def _ros(self):
        if not self.app.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً من النافذة الرئيسية", parent=self)
            return None
        return self.app.ros

    def load_profiles(self):
        r = self.app.ros
        if not r:
            return
        try:
            self.profiles = r.talk("/ip/hotspot/user/profile/print")
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("خطأ", str(e), parent=self)
            return
        self.ptree.delete(*self.ptree.get_children())
        for p in self.profiles:
            self.ptree.insert("", "end", iid=p[".id"], values=[p.get(c, "") for c in
                              ("name", "rate-limit", "shared-users", "session-timeout", "idle-timeout")])
        names = [p.get("name", "") for p in self.profiles]
        self.cb_profile["values"] = names
        if names and self.cb_profile.get() not in names:
            self.cb_profile.set(names[0])

    def delete_profile(self):
        r = self._ros()
        sel = self.ptree.selection()
        if not r or not sel:
            return
        if not messagebox.askyesno("تأكيد", "حذف البروفايل المحدد؟", parent=self):
            return
        try:
            r.talk("/ip/hotspot/user/profile/remove", {".id": sel[0]})
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("فشل", str(e), parent=self)
        self.load_profiles()

    # ================= Cards tab =================
    def _build_cards(self):
        t = self.tab_cards
        f = ttk.LabelFrame(t, text=" إعدادات الكروت ")
        f.pack(fill="x", padx=10, pady=10)
        self.cv = {k: tk.StringVar() for k in ("count", "mode", "chars", "prefix", "ulen", "plen",
                                               "uptime", "bytes", "batch", "title")}
        self.cv.update(count=tk.StringVar(value="10"), mode=tk.StringVar(value=MODES[0]),
                       chars=tk.StringVar(value=list(CHARSETS)[0]), ulen=tk.StringVar(value="6"),
                       plen=tk.StringVar(value="6"),
                       batch=tk.StringVar(value="batch-" + datetime.now().strftime("%Y%m%d-%H%M")),
                       title=tk.StringVar(value="Wi-Fi Hotspot"))

        f._rtl_done = True                          # laid out right-to-left by hand, spread over the full width
        for c in range(4):
            f.columnconfigure(c, weight=1, uniform="cs")

        def X(c):                                    # logical column 0 = far right
            return 3 - c

        def lab(txt, r, c):
            ttk.Label(f, text=txt, foreground=App.MUT, anchor="e").grid(row=r, column=X(c), padx=10, pady=(10, 0), sticky="ew")

        def put(w, r, c, span=1, last=False):
            w.grid(row=r, column=X(c + span - 1), columnspan=span, padx=10, pady=(2, 10 if last else 6), sticky="ew")

        lab("البروفايل", 0, 0)
        self.cb_profile = ttk.Combobox(f, state="readonly")
        put(self.cb_profile, 1, 0)
        lab("عدد الكروت", 0, 1)
        put(ttk.Spinbox(f, from_=1, to=5000, textvariable=self.cv["count"], justify="right"), 1, 1)
        lab("نوع الكرت", 0, 2)
        put(ttk.Combobox(f, state="readonly", values=MODES, textvariable=self.cv["mode"]), 1, 2)
        lab("الأحرف", 0, 3)
        put(ttk.Combobox(f, state="readonly", values=list(CHARSETS), textvariable=self.cv["chars"]), 1, 3)

        lab("بادئة اليوزر (اختياري)", 2, 0)
        put(ttk.Entry(f, textvariable=self.cv["prefix"], justify="right"), 3, 0)
        lab("طول اليوزر", 2, 1)
        put(ttk.Spinbox(f, from_=3, to=20, textvariable=self.cv["ulen"], justify="right"), 3, 1)
        lab("طول الباسوورد", 2, 2)
        put(ttk.Spinbox(f, from_=3, to=20, textvariable=self.cv["plen"], justify="right"), 3, 2)
        lab("مدة الكرت  مثال 1d / 5h", 2, 3)
        put(ttk.Entry(f, textvariable=self.cv["uptime"], justify="right"), 3, 3)

        lab("حجم الكرت  مثال 1G / 500M", 4, 0)
        put(ttk.Entry(f, textvariable=self.cv["bytes"], justify="right"), 5, 0, last=True)
        lab("اسم الدفعة (comment)", 4, 1)
        put(ttk.Entry(f, textvariable=self.cv["batch"], justify="right"), 5, 1, span=2, last=True)
        lab("عنوان الكرت المطبوع", 4, 3)
        put(ttk.Entry(f, textvariable=self.cv["title"], justify="right"), 5, 3, last=True)

        layout_bar(t, self.app).pack(fill="x", padx=10, pady=(6, 2))
        bt = ttk.Frame(t)
        bt.pack(fill="x", padx=10)
        self.btn_gen = ttk.Button(bt, text="⚡ توليد وإضافة للراوتر", style="Accent.TButton", command=self.generate)
        self.btn_gen.pack(side="right")
        ttk.Button(bt, text="📄 حفظ PDF", style="Accent.TButton", command=self.export_pdf).pack(side="right", padx=6)
        ttk.Button(bt, text="🖨 طباعة", style="Ghost.TButton", command=self.print_cards).pack(side="right")
        ttk.Button(bt, text="🖼 قالب الكرت", style="Ghost.TButton", command=lambda: TemplateWindow(self)).pack(side="right")
        ttk.Button(bt, text="🎨 إعدادات التصميم", style="Ghost.TButton", command=lambda: DesignPage(self)).pack(side="right", padx=4)
        ttk.Button(bt, text="تصدير CSV", style="Ghost.TButton", command=self.export_cards).pack(side="right")
        ttk.Button(bt, text="حذف آخر دفعة من الراوتر", style="Danger.TButton", command=self.delete_batch).pack(side="right")
        ttk.Button(bt, text="📥 استيراد من ملف", style="Ghost.TButton", command=self.import_file).pack(side="right", padx=6)
        ttk.Button(bt, text="📋 لصق من الحافظة", style="Ghost.TButton", command=self.import_clipboard).pack(side="right")
        self.lbl_prog = ttk.Label(t, text="", foreground=App.MUT)
        self.lbl_prog.pack(fill="x", padx=14, pady=4)

        cols = (("user", "اليوزر", 160), ("password", "الباسوورد", 160), ("profile", "البروفايل", 140),
                ("uptime", "المدة", 90), ("bytes", "الحجم", 90))
        self.ctree = ttk.Treeview(t, columns=[c[0] for c in cols], show="headings")
        for k, title, w in cols:
            self.ctree.heading(k, text=title)
            self.ctree.column(k, width=w, anchor="center")
        self.ctree.tag_configure("odd", background="#1b2538")
        self.ctree.tag_configure("even", background=App.CARD)
        self.ctree.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def generate(self):
        r = self._ros()
        if not r or self.job:
            return
        try:
            count = int(self.cv["count"].get())
            ulen, plen = int(self.cv["ulen"].get()), int(self.cv["plen"].get())
            size = parse_size(self.cv["bytes"].get())
            if not 1 <= count <= 5000:
                raise ValueError("العدد بين 1 و 5000")
            profile = self.cb_profile.get()
            if not profile:
                raise ValueError("اختر بروفايل (حدّث القائمة من تبويب البروفايلات)")
            existing = {u.get("name") for u in r.talk("/ip/hotspot/user/print", {".proplist": "name"})}
            user_only = MODES.index(self.cv["mode"].get())
            cards = gen_cards(count, user_only, CHARSETS[self.cv["chars"].get()],
                              self.cv["prefix"].get().strip(), ulen, plen, existing)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("خطأ", str(e), parent=self)
            return
        uptime = self.cv["uptime"].get().strip()
        bt = self.cv["bytes"].get().strip()
        items = [{"user": u, "password": p, "profile": profile, "uptime": uptime, "bytes": bt, "size": size, "comment": ""}
                 for u, p in cards]
        self._push(items, self.cv["batch"].get().strip())

    def _push(self, items, batch):
        r = self.app.ros
        if not r or self.job or not items:
            return
        batch = batch or "batch-" + datetime.now().strftime("%Y%m%d-%H%M")
        self.last_batch = batch
        self.cards = []
        self.ctree.delete(*self.ctree.get_children())
        self.job = {"done": 0, "total": len(items), "fail": [], "finished": False, "rows": []}
        self.btn_gen.state(["disabled"])

        def work(job):
            for it in items:
                attrs = {"name": it["user"], "password": it["password"], "profile": it["profile"],
                         "comment": it.get("comment") or batch}
                if it["uptime"]:
                    attrs["limit-uptime"] = it["uptime"]
                if it["size"]:
                    attrs["limit-bytes-total"] = str(it["size"])
                try:
                    r.talk("/ip/hotspot/user/add", attrs)
                    job["rows"].append({"user": it["user"], "password": it["password"], "profile": it["profile"],
                                        "uptime": it["uptime"], "bytes": it["bytes"], "batch": attrs["comment"]})
                except Exception as e:  # noqa: BLE001
                    job["fail"].append("%s: %s" % (it["user"], e))
                    if not isinstance(e, RouterOSError):   # socket problem -> stop
                        break
                job["done"] += 1
            job["finished"] = True

        threading.Thread(target=work, args=(self.job,), daemon=True).start()
        self._poll()

    def _import_text(self, text, source):
        r = self._ros()
        if not r or self.job:
            return
        try:
            items = parse_cards_text(text, self.cb_profile.get(), self.cv["uptime"].get().strip(),
                                     self.cv["bytes"].get().strip())
            if not items:
                raise ValueError("لم أجد كروتاً صالحة في " + source)
            existing = {u.get("name") for u in r.talk("/ip/hotspot/user/print", {".proplist": "name"})}
            known = {p.get("name") for p in self.profiles}
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("خطأ", str(e), parent=self)
            return
        new = [i for i in items if i["user"] not in existing]
        skipped = len(items) - len(new)
        bad = sorted({i["profile"] for i in new if i["profile"] not in known})
        if not new:
            messagebox.showinfo("لا جديد", "كل الكروت موجودة مسبقاً في الراوتر", parent=self)
            return
        if bad:
            messagebox.showerror("بروفايل غير موجود", "هذه البروفايلات غير موجودة في الراوتر:\n" + "\n".join(bad) +
                                 "\n\nأنشئها من تبويب البروفايلات أو اختر بروفايلاً افتراضياً.", parent=self)
            return
        if not messagebox.askyesno("تأكيد الاستيراد", "سيتم إضافة %d كرت إلى الراوتر%s.\nمتابعة؟" % (
                len(new), (" (تخطي %d موجود)" % skipped) if skipped else ""), parent=self):
            return
        self._push(new, self.cv["batch"].get().strip())

    def import_file(self):
        if not self._ros():
            return
        path = filedialog.askopenfilename(parent=self, filetypes=[("Cards", "*.csv *.txt *.tsv"), ("All", "*.*")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                text = f.read()
        except OSError as e:
            messagebox.showerror("خطأ", str(e), parent=self)
            return
        self._import_text(text, os.path.basename(path))

    def import_clipboard(self):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            messagebox.showinfo("الحافظة فارغة", "انسخ قائمة الكروت أولاً (يوزر وباسوورد في كل سطر)", parent=self)
            return
        self._import_text(text, "الحافظة")

    def _poll(self):
        j = self.job
        if not j:
            return
        self.lbl_prog.config(text="جاري الإضافة ... %d / %d" % (j["done"], j["total"]))
        if not j["finished"]:
            self.after(150, self._poll)
            return
        self.cards = j["rows"]
        for n, c in enumerate(self.cards):
            self.ctree.insert("", "end", values=(c["user"], c["password"], c["profile"], c["uptime"], c["bytes"]),
                              tags=("odd" if n % 2 else "even",))
        msg = "تمت إضافة %d كرت إلى الراوتر" % len(self.cards)
        if j["fail"]:
            msg += " — فشل %d (مثال: %s)" % (len(j["fail"]), j["fail"][0])
        self.lbl_prog.config(text=msg)
        self.btn_gen.state(["!disabled"])
        self.job = None
        self.app._log("كروت: " + msg, "in")

    def delete_batch(self):
        r = self._ros()
        if not r or not self.last_batch:
            messagebox.showinfo("لا توجد دفعة", "ولّد دفعة أولاً", parent=self)
            return
        if not messagebox.askyesno("تأكيد", "حذف كل المستخدمين ذوي التعليق «%s» من الراوتر؟" % self.last_batch, parent=self):
            return
        try:
            rows = [x for x in r.talk("/ip/hotspot/user/print", {".proplist": ".id,comment"},
                                      {"comment": self.last_batch})
                    if x.get("comment") == self.last_batch]          # never delete anything else
            for x in rows:
                r.talk("/ip/hotspot/user/remove", {".id": x[".id"]})
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("فشل", str(e), parent=self)
            return
        self.lbl_prog.config(text="تم حذف %d مستخدم" % len(rows))
        self.ctree.delete(*self.ctree.get_children())
        self.cards = []

    def export_cards(self):
        if not self.cards:
            messagebox.showinfo("لا توجد كروت", "ولّد كروتاً أولاً", parent=self)
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile="cards_%s.csv" % self.last_batch)
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["user", "password", "profile", "uptime", "bytes", "batch"])
            for c in self.cards:
                w.writerow([c[k] for k in ("user", "password", "profile", "uptime", "bytes", "batch")])

    def _cards_doc(self):
        """HTML for the current cards: user's template if set, otherwise the default design."""
        tpl = load_tpl()
        try:
            tpl["single"] = MODES.index(self.cv["mode"].get()) != 0   # the chosen card type decides
        except (ValueError, KeyError):
            pass
        if tpl_active(tpl):
            return tpl_html(self.cards, tpl)
        title = _html.escape(self.cv["title"].get() or "Hotspot")
        parts = []
        for c in self.cards:
            same = c["user"] == c["password"] or not c["password"] or bool(tpl.get("single"))
            info = " · ".join(x for x in (c["profile"], c["uptime"], c["bytes"]) if x)
            body = ("<div class=l>CODE</div><div class=v>%s</div>" % _html.escape(c["user"])) if same else (
                "<div class=l>USER</div><div class=v>%s</div><div class=l>PASS</div><div class=v>%s</div>" % (
                    _html.escape(c["user"]), _html.escape(c["password"])))
            qr = ""
            if tpl.get("qr"):
                try:
                    qr = "<div class=qr>%s</div>" % qr_svg_for(tpl, c["user"], c["password"])
                except Exception:  # noqa: BLE001
                    qr = ""
            parts.append("<div class=card><div class=t>%s</div>%s%s<div class=i>%s</div></div>" % (
                title, body, qr, _html.escape(info)))
        cols, rows, per = print_layout(1.0)
        extra, body_html = "", "".join(parts)
        if cols and rows:
            body_html = "".join("<div class=pg>%s</div>" % "".join(parts[i:i + per]) for i in range(0, len(parts), per))
            fv = max(7, min(17, int(95 / rows)))
            extra = ("*{box-sizing:border-box}.grid{display:block}.pg{width:100%%;display:grid;grid-template-columns:repeat(%d,minmax(0,1fr));"
                     "grid-template-rows:repeat(%d,minmax(0,1fr));gap:%dmm;height:281mm;overflow:hidden;break-after:page}"
                     ".pg:last-child{break-after:auto}"
                     ".card{display:flex;flex-direction:column;justify-content:center;overflow:hidden;padding:2px 4px;min-width:0}"
                     ".t{font-size:%dpx;padding:1px;margin-bottom:2px}.v{font-size:%dpx;margin-bottom:1px}.i{font-size:%dpx;margin-top:1px}"
                     ".qr{width:%dmm;height:%dmm}%s") % (
                cols, rows, 4 if per <= 20 else 2, max(7, fv - 3), fv, max(6, fv - 6),
                max(8, 270 // rows - 6), max(8, 270 // rows - 6), ".l{display:none}" if rows >= 8 else "")
        return """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Hotspot cards</title><style>
@page{size:A4;margin:8mm}
*{-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{font-family:Tahoma,Arial,sans-serif;margin:0}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:4mm}
.card{border:1.5px solid #0369a1;border-radius:8px;padding:8px;text-align:center;break-inside:avoid}
.t{background:#0369a1;color:#fff;font-weight:bold;border-radius:5px;padding:4px;margin-bottom:6px;font-size:13px}
.l{font-size:9px;color:#64748b;letter-spacing:1px}
.v{font-family:Consolas,Menlo,monospace;font-size:17px;font-weight:bold;margin-bottom:4px;direction:ltr}
.i{font-size:10px;color:#475569;margin-top:4px}
.qr{width:22mm;height:22mm;margin:4px auto 0;line-height:0}
%s</style></head><body><div class=grid>%s</div></body></html>""" % (extra, body_html)

    def print_cards(self):
        if not self.cards:
            messagebox.showinfo("لا توجد كروت", "ولّد كروتاً أولاً", parent=self)
            return
        try:
            open_html(self._cards_doc())
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("خطأ", "تعذر تجهيز الكروت: %s" % e, parent=self)

    def export_pdf(self):
        if not self.cards:
            messagebox.showinfo("لا توجد كروت", "ولّد كروتاً أولاً", parent=self)
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".pdf", filetypes=[("PDF", "*.pdf")],
                                            initialfile="cards_%s.pdf" % (self.last_batch or datetime.now().strftime("%Y%m%d_%H%M")))
        if not path:
            return
        try:
            doc = self._cards_doc()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("خطأ", "تعذر تجهيز الكروت: %s" % e, parent=self)
            return
        self.lbl_prog.config(text="جاري إنشاء PDF ...")

        def work():
            msg = ""
            try:
                html_to_pdf(doc, path)
            except Exception as e:  # noqa: BLE001
                msg = str(e) or "خطأ غير معروف"
            self.q_ui.put(lambda: self._pdf_done(path, msg))
        self._pdf_busy = True
        threading.Thread(target=work, daemon=True).start()
        self.after(300, self._pump_ui)

    def _pump_ui(self):
        try:
            while True:
                self.q_ui.get_nowait()()
        except queue.Empty:
            pass
        if self.winfo_exists() and getattr(self, "_pdf_busy", True):
            self.after(300, self._pump_ui)

    def _pdf_done(self, path, err):
        self._pdf_busy = False
        if err:
            self.lbl_prog.config(text="فشل إنشاء PDF: %s" % err)
            if not find_browser() and messagebox.askyesno("PDF", "لا يوجد Chrome أو Edge لإنشاء PDF تلقائياً.\nافتح صفحة الكروت في المتصفح لحفظها PDF من الطباعة؟", parent=self):
                self.print_cards()
            return
        self.lbl_prog.config(text="✔ تم حفظ PDF: %s" % path)
        self.app._log("تم حفظ PDF للكروت: " + path, "in")
        try:
            if os.name == "nt":
                os.startfile(path)  # noqa: S606
            elif IS_MAC:
                subprocess.Popen(["open", path])
            else:
                webbrowser.open("file://" + path)
        except OSError:
            pass


# ------------------------------------------------------------------
# Router clock / timezone / NTP
# ------------------------------------------------------------------
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
TIMEZONES = ["Africa/Khartoum", "Africa/Cairo", "Asia/Riyadh", "Asia/Dubai", "Asia/Baghdad", "Asia/Kuwait",
             "Asia/Qatar", "Asia/Amman", "Asia/Beirut", "Asia/Damascus", "Africa/Tripoli", "Africa/Tunis",
             "Africa/Algiers", "Africa/Casablanca", "Africa/Addis_Ababa", "Africa/Nairobi", "Africa/Juba",
             "Asia/Istanbul", "Europe/London", "Europe/Paris", "UTC", "manual"]


def ros_date(dt, sample):
    """Format date the way the router expects (v7 ISO or v6 mon/dd/yyyy), guessed from a sample."""
    if _re.match(r"\d{4}-\d{2}-\d{2}", sample or ""):
        return dt.strftime("%Y-%m-%d")
    return "%s/%02d/%d" % (_MONTHS[dt.month - 1], dt.day, dt.year)


def parse_ros_dt(date_s, time_s):
    try:
        if _re.match(r"\d{4}-\d{2}-\d{2}", date_s):
            d = datetime.strptime(date_s, "%Y-%m-%d")
        else:
            m, dd, yy = date_s.lower().split("/")
            d = datetime(int(yy), _MONTHS.index(m) + 1, int(dd))
        h, mi, se = (int(x) for x in time_s.split(":"))
        return d.replace(hour=h, minute=mi, second=se)
    except Exception:  # noqa: BLE001
        return None


class ClockWindow(Page):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("ضبط وقت الراوتر")
        self.geometry("560x560")
        self.resizable(False, False)
        self.configure(bg=App.BG)
        self.clock = {}
        self.version = ""
        self._alive = True
        F = UIF

        # --- live clocks ---
        top = tk.Frame(self, bg=App.BG)
        top.pack(fill="x", padx=14, pady=(14, 6))
        self.lbl = {}
        for i, (key, title, col) in enumerate((("router", "وقت الراوتر", App.ACC), ("pc", "وقت الكمبيوتر", "#a78bfa"))):
            card = tk.Frame(top, bg=App.CARD, highlightbackground=App.LINE, highlightthickness=1)
            card.grid(row=0, column=i, sticky="nsew", padx=4)
            top.columnconfigure(i, weight=1)
            tk.Frame(card, bg=col, height=3).pack(fill="x")
            tk.Label(card, text=title, bg=App.CARD, fg=App.MUT, font=(F, 12)).pack(pady=(8, 0))
            t = tk.Label(card, text="--:--:--", bg=App.CARD, fg=col, font=(F, 30, "bold"))
            t.pack()
            d = tk.Label(card, text="", bg=App.CARD, fg=App.MUT, font=(F, 12))
            d.pack(pady=(0, 10))
            self.lbl[key] = (t, d)
        self.lbl_diff = ttk.Label(self, text="", foreground=App.MUT)
        self.lbl_diff.pack(pady=2)

        # --- sync from PC ---
        f1 = ttk.LabelFrame(self, text=" مزامنة سريعة ")
        f1.pack(fill="x", padx=14, pady=8)
        ttk.Button(f1, text="⏱ مزامنة وقت الراوتر مع الكمبيوتر", style="Accent.TButton",
                   command=self.sync_pc).pack(padx=10, pady=10)

        # --- manual ---
        f2 = ttk.LabelFrame(self, text=" ضبط يدوي ")
        f2.pack(fill="x", padx=14, pady=4)
        self.v_date, self.v_time = tk.StringVar(), tk.StringVar()
        now = datetime.now()
        self.v_date.set(now.strftime("%Y-%m-%d"))
        self.v_time.set(now.strftime("%H:%M:%S"))
        ttk.Label(f2, text="التاريخ (YYYY-MM-DD)", foreground=App.MUT).grid(row=0, column=0, padx=10, pady=(8, 0), sticky="w")
        ttk.Label(f2, text="الوقت (HH:MM:SS)", foreground=App.MUT).grid(row=0, column=1, padx=10, pady=(8, 0), sticky="w")
        ttk.Entry(f2, textvariable=self.v_date, width=16).grid(row=1, column=0, padx=10, pady=(2, 10), sticky="w")
        ttk.Entry(f2, textvariable=self.v_time, width=12).grid(row=1, column=1, padx=10, pady=(2, 10), sticky="w")
        ttk.Button(f2, text="تطبيق", style="Ghost.TButton", command=self.set_manual).grid(row=1, column=2, padx=10)

        # --- timezone ---
        f3 = ttk.LabelFrame(self, text=" المنطقة الزمنية ")
        f3.pack(fill="x", padx=14, pady=8)
        self.v_tz = tk.StringVar()
        ttk.Combobox(f3, textvariable=self.v_tz, values=TIMEZONES, width=26).pack(side="right", padx=10, pady=10)
        ttk.Button(f3, text="تطبيق", style="Ghost.TButton", command=self.set_tz).pack(side="right", padx=4)
        ttk.Label(f3, text="مثال: Africa/Khartoum", foreground=App.MUT).pack(side="left", padx=10)

        # --- NTP ---
        f4 = ttk.LabelFrame(self, text=" مزامنة تلقائية NTP ")
        f4.pack(fill="x", padx=14, pady=4)
        self.v_ntp = tk.StringVar()
        ttk.Label(f4, text="السيرفرات (افصل بفاصلة)", foreground=App.MUT).grid(row=0, column=0, padx=10, pady=(8, 0), sticky="w")
        ttk.Entry(f4, textvariable=self.v_ntp, width=42).grid(row=1, column=0, padx=10, pady=(2, 10), sticky="w")
        ttk.Button(f4, text="تفعيل", style="Accent.TButton", command=lambda: self.set_ntp(True)).grid(row=1, column=1, padx=4)
        ttk.Button(f4, text="إيقاف", style="Danger.TButton", command=lambda: self.set_ntp(False)).grid(row=1, column=2, padx=4)

        self.lbl_msg = ttk.Label(self, text="", foreground=App.MUT, wraplength=520)
        self.lbl_msg.pack(fill="x", padx=16, pady=6)

        self.protocol("WM_DELETE_WINDOW", self._close)
        self._detect_version()
        self._tick()

    def _close(self):
        self._alive = False
        self.destroy()

    def _msg(self, text, bad=False):
        self.lbl_msg.config(text=text, foreground=App.BAD if bad else App.OK)

    def _detect_version(self):
        try:
            self.version = (self.app.ros.talk("/system/resource/print") or [{}])[0].get("version", "")
        except Exception:  # noqa: BLE001
            self.version = ""
        v7 = self.version[:1].isdigit() and int(self.version.split(".")[0]) >= 7
        self.is_v7 = v7
        self.v_ntp.set("pool.ntp.org, time.cloudflare.com" if v7 else "216.239.35.0, 162.159.200.1")

    def _ros(self):
        if not self.app.ros:
            self._msg("غير متصل بالراوتر", True)
            return None
        return self.app.ros

    def _tick(self):
        if not self._alive:
            return
        now = datetime.now()
        self.lbl["pc"][0].config(text=now.strftime("%H:%M:%S"))
        self.lbl["pc"][1].config(text=now.strftime("%Y-%m-%d"))
        r = self.app.ros
        if r and now.second % 2 == 0 or not self.clock:
            try:
                c = (r.talk("/system/clock/print") or [{}])[0] if r else {}
                if c:
                    self.clock = c
                    self.lbl["router"][0].config(text=c.get("time", ""))
                    self.lbl["router"][1].config(text="%s  ·  %s" % (c.get("date", ""), c.get("time-zone-name", "")))
                    if not self.v_tz.get():
                        self.v_tz.set(c.get("time-zone-name", ""))
                    rd = parse_ros_dt(c.get("date", ""), c.get("time", ""))
                    if rd:
                        diff = int((rd - now).total_seconds())
                        self.lbl_diff.config(text="فرق الراوتر عن الكمبيوتر: %d ثانية" % diff,
                                             foreground=App.OK if abs(diff) < 5 else App.WARN)
            except Exception as e:  # noqa: BLE001
                self.lbl_diff.config(text="خطأ: %s" % e, foreground=App.BAD)
        self.after(1000, self._tick)

    def _apply_time(self, dt):
        r = self._ros()
        if not r:
            return
        sample = self.clock.get("date", "")
        try:
            r.talk("/system/clock/set", {"date": ros_date(dt, sample), "time": dt.strftime("%H:%M:%S")})
            self._msg("تم ضبط الوقت: %s" % dt.strftime("%Y-%m-%d %H:%M:%S"))
            self.app._log("تم ضبط وقت الراوتر: " + dt.strftime("%Y-%m-%d %H:%M:%S"), "in")
        except Exception as e:  # noqa: BLE001
            self._msg("فشل: %s" % e, True)

    def sync_pc(self):
        self._apply_time(datetime.now())

    def set_manual(self):
        try:
            dt = datetime.strptime(self.v_date.get().strip() + " " + self.v_time.get().strip(), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            self._msg("صيغة التاريخ/الوقت غير صحيحة", True)
            return
        self._apply_time(dt)

    def set_tz(self):
        r = self._ros()
        tz = self.v_tz.get().strip()
        if not r or not tz:
            return
        try:
            try:   # v7 only: stop auto-detection so the chosen zone sticks
                r.talk("/system/clock/set", {"time-zone-autodetect": "no"})
            except RouterOSError:
                pass
            r.talk("/system/clock/set", {"time-zone-name": tz})
            self._msg("تم ضبط المنطقة الزمنية: " + tz)
            self.app._log("المنطقة الزمنية للراوتر: " + tz, "in")
        except Exception as e:  # noqa: BLE001
            self._msg("فشل: %s" % e, True)

    def set_ntp(self, enable):
        r = self._ros()
        if not r:
            return
        servers = [x.strip() for x in self.v_ntp.get().split(",") if x.strip()]
        try:
            if not enable:
                r.talk("/system/ntp/client/set", {"enabled": "no"})
                self._msg("تم إيقاف NTP")
                return
            if not servers:
                self._msg("اكتب سيرفر NTP واحداً على الأقل", True)
                return
            if self.is_v7:
                attrs = {"enabled": "yes", "servers": ",".join(servers)}
            else:
                attrs = {"enabled": "yes", "primary-ntp": servers[0]}
                if len(servers) > 1:
                    attrs["secondary-ntp"] = servers[1]
            r.talk("/system/ntp/client/set", attrs)
            self._msg("تم تفعيل NTP — قد يستغرق التزامن دقيقة. (يتطلب إنترنت/DNS في الراوتر)")
        except Exception as e:  # noqa: BLE001
            self._msg("فشل: %s" % e, True)


# ------------------------------------------------------------------
# Card template: your own design image + QR + drag & drop layout editor
# ------------------------------------------------------------------
import base64
from urllib.parse import quote as _urlquote

import qrmini

TPL_FILE = os.path.join(os.path.expanduser("~"), ".hotspot_card_template.json")
PRINT_LAYOUT = {"n": 0, "cols": 0, "rows": 0}   # cards per A4 page: n (1-60, auto grid) or cols x rows; 0 = automatic


def best_grid(n, aspect):
    """Columns x rows for n cards on A4 (198x285 mm usable) giving the biggest cards of the given aspect (w/h)."""
    best = (0, 1, 1)
    for c in range(1, n + 1):
        r = -(-n // c)
        sc = min(198.0 / c, 285.0 / r * aspect)
        if sc > best[0] + 1e-9:
            best = (sc, c, r)
    return best[1], best[2]


def print_layout(aspect=1.58):
    """(cols, rows, per_page) or (0, 0, 0) for automatic flow."""
    def num(k, hi):
        try:
            v = int(PRINT_LAYOUT.get(k) or 0)
        except (TypeError, ValueError):
            return 0
        return v if 1 <= v <= hi else 0
    n = num("n", 60)
    if n:
        c, r = best_grid(n, aspect)
        return c, r, n
    c, r = num("cols", 12), num("rows", 20)
    return (c, r, c * r) if c and r else (0, 0, 0)


def layout_bar(parent, app):
    """Control: cards per A4 page (up to 60), or explicit columns x rows. Shared by every print button."""
    f = ttk.Frame(parent)
    vn = tk.StringVar(value=str(PRINT_LAYOUT.get("n") or ""))
    vc = tk.StringVar(value=str(PRINT_LAYOUT.get("cols") or ""))
    vr = tk.StringVar(value=str(PRINT_LAYOUT.get("rows") or ""))
    lbl = ttk.Label(f, text="", foreground=App.MUT)

    def num(v, hi):
        try:
            n = int(v.get())
        except ValueError:
            return 0
        return n if 1 <= n <= hi else 0

    def upd(*_a):
        n, c, r = num(vn, 60), num(vc, 12), num(vr, 20)
        PRINT_LAYOUT.update(n=n, cols=c, rows=r)
        app.cfg["print"] = dict(PRINT_LAYOUT)
        app.persist()
        if n:
            gc, gr = best_grid(n, 1.58)
            lbl.config(text="= %d كرت في الصفحة (توزيع تقريبي %d×%d)" % (n, gc, gr))
        elif c and r:
            lbl.config(text="= %d كرت في الصفحة" % (c * r))
        else:
            lbl.config(text="(فارغ = تلقائي حسب مقاس الكرت)")
    ttk.Label(f, text="📐 عدد الكروت في صفحة A4 (حتى 60)").pack(side="right")
    ttk.Spinbox(f, from_=1, to=60, width=4, textvariable=vn, command=upd).pack(side="right", padx=4)
    ttk.Label(f, text="أو أعمدة").pack(side="right", padx=(10, 0))
    ttk.Spinbox(f, from_=1, to=12, width=3, textvariable=vc, command=upd).pack(side="right", padx=3)
    ttk.Label(f, text="× صفوف").pack(side="right")
    ttk.Spinbox(f, from_=1, to=20, width=3, textvariable=vr, command=upd).pack(side="right", padx=3)
    for v in (vn, vc, vr):
        v.trace_add("write", upd)
    ttk.Button(f, text="تلقائي", style="Ghost.TButton", command=lambda: (vn.set(""), vc.set(""), vr.set(""))).pack(side="right", padx=4)
    lbl.pack(side="right", padx=6)
    upd()
    return f


TPL_DEFAULT = {"image": "", "blank": False, "w": 85.6, "h": 54.0, "gap": 2.0,
               "ux": 50.0, "uy": 55.0, "px": 50.0, "py": 75.0,
               "size": 14.0, "color": "#000000", "center": True, "bold": True, "single": False,
               "net": "", "nx": 50.0, "ny": 15.0, "nsize": 18.0, "ncolor": "#000000",
               "qr": False, "qmode": 0, "qbase": "http://192.168.88.1", "qtext": "{user}", "qec": "M",
               "qx": 84.0, "qy": 68.0, "qsize": 16.0,
               "font": "Consolas", "serial": False, "sprefix": "S.N/", "sx": 14.0, "sy": 90.0, "ssize": 9.0, "hidden": [],
               "phone": "", "phx": 50.0, "phy": 90.0, "phsize": 10.0,
               "show_time": False, "tlabel": "", "tmx": 25.0, "tmy": 80.0, "tmsize": 10.0,
               "show_data": False, "dlabel": "", "dqx": 75.0, "dqy": 80.0, "dqsize": 10.0}
EXTRA_KEYS = ("font", "serial", "sprefix", "ssize", "hidden", "phsize", "tmsize", "dqsize")
EXTRA_SIZES = ("ssize", "phsize", "tmsize", "dqsize")
QR_MODES = ("رابط دخول تلقائي (يوزر+باسوورد)", "اليوزر فقط", "نص مخصص  {user} {pass}")
POS_KEYS = {"user": ("ux", "uy"), "pass": ("px", "py"), "net": ("nx", "ny"), "qr": ("qx", "qy"), "serial": ("sx", "sy"),
            "phone": ("phx", "phy"), "time": ("tmx", "tmy"), "data": ("dqx", "dqy")}
POS_LABELS = {"user": "اليوزر", "pass": "الباسوورد", "net": "اسم الشبكة", "qr": "QR", "serial": "التسلسل", "phone": "الهاتف", "time": "زمن الكرت", "data": "الكمية"}


def load_tpl():
    d = dict(TPL_DEFAULT)
    try:
        with open(TPL_FILE, encoding="utf-8") as f:
            d.update(json.load(f))
    except (OSError, ValueError):
        pass
    for k, old in (("tlabel", "المدة: "), ("dlabel", "الكمية: ")):
        if d.get(k) == old:
            d[k] = ""
    return d


def save_tpl(d):
    try:
        with open(TPL_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def tpl_active(tpl):
    return bool((tpl.get("image") and os.path.isfile(tpl["image"])) or tpl.get("blank"))


def qr_text(tpl, user, pw):
    mode = int(tpl.get("qmode", 0))
    if mode == 1:
        return user
    if mode == 2:
        return (tpl.get("qtext") or "{user}").replace("{user}", user).replace("{pass}", pw or "")
    url = (tpl.get("qbase") or "http://192.168.88.1").rstrip("/") + "/login?username=" + _urlquote(user, safe="")
    return url + ("&password=" + _urlquote(pw, safe="")) if pw else url


def qr_svg_for(tpl, user, pw):
    return qrmini.to_svg(qrmini.make(qr_text(tpl, user, pw), tpl.get("qec", "M")), margin=1)


def tpl_html(cards, tpl):
    """HTML page: each card printed on top of the user's design image (or a blank card)."""
    if tpl.get("image") and os.path.isfile(tpl["image"]):
        with open(tpl["image"], "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml"}.get(
            os.path.splitext(tpl["image"])[1].lower(), "image/png")
        bg = "background:url(data:%s;base64,%s) center/100%% 100%% no-repeat;" % (mime, b64)
    else:
        bg = "background:#fff;border:0.2mm solid #999;box-sizing:border-box;"
    tr = "translate(-50%,-50%)" if tpl["center"] else "none"
    parts = []
    hid = set(tpl.get("hidden") or [])
    for idx, c in enumerate(cards):
        u, p = c["user"], c.get("password", "")
        txt = '<div class=t style="left:%s%%;top:%s%%">%s</div>' % (tpl["ux"], tpl["uy"], _html.escape(u)) if "user" not in hid else ""
        if tpl.get("serial") and "serial" not in hid:
            sn = str(c.get("serial") or "%04d" % (idx + 1))
            txt += '<div class=s style="left:%s%%;top:%s%%">%s</div>' % (
                tpl.get("sx", 14), tpl.get("sy", 90), _html.escape(str(tpl.get("sprefix", "")) + sn))
        if p and p != u and not tpl.get("single") and "pass" not in hid:
            txt += '<div class=t style="left:%s%%;top:%s%%">%s</div>' % (tpl["px"], tpl["py"], _html.escape(p))
        for nm, on, txtv, kx, ky, sz in (
                ("phone", bool(tpl.get("phone")), tpl.get("phone", ""), "phx", "phy", "phsize"),
                ("time", bool(str(tpl.get("tlabel", "")).strip()), tpl.get("tlabel", ""), "tmx", "tmy", "tmsize"),
                ("data", bool(str(tpl.get("dlabel", "")).strip()), tpl.get("dlabel", ""), "dqx", "dqy", "dqsize")):
            if on and nm not in hid:
                txt += '<div class=x style="left:%s%%;top:%s%%;font-size:%spt">%s</div>' % (
                    tpl.get(kx, 50), tpl.get(ky, 90), tpl.get(sz, 10), _html.escape(str(txtv)))
        if tpl.get("net") and "net" not in hid:
            txt += '<div class=n style="left:%s%%;top:%s%%">%s</div>' % (tpl["nx"], tpl["ny"], _html.escape(tpl["net"]))
        if tpl.get("qr") and "qr" not in hid:
            txt += '<div class=q style="left:%s%%;top:%s%%;width:%smm;height:%smm">%s</div>' % (
                tpl["qx"], tpl["qy"], tpl["qsize"], tpl["qsize"], qr_svg_for(tpl, u, p))
        parts.append("<div class=card>%s</div>" % txt)
    cols, rows, per = print_layout(float(tpl["w"]) / float(tpl["h"]))
    extra = ""
    if cols and rows:
        gap = float(tpl["gap"])
        cw, ch = (198.0 - gap * (cols - 1)) / cols, (285.0 - gap * (rows - 1)) / rows
        sc = min(cw / float(tpl["w"]), ch / float(tpl["h"]))
        pages = ["<div class=pg>%s</div>" % "".join('<div class=slot>%s</div>' % x for x in parts[i:i + per])
                 for i in range(0, len(parts), per)]
        parts = pages
        extra = (".pg{display:grid;grid-template-columns:repeat(%d,%.3fmm);gap:%smm;justify-content:center;align-content:start;"
                 "break-after:page;height:285mm;overflow:hidden}.pg:last-child{break-after:auto}"
                 ".slot{width:%.3fmm;height:%.3fmm;overflow:hidden}.slot .card{transform:scale(%.5f);transform-origin:0 0}") % (
            cols, float(tpl["w"]) * sc, gap, float(tpl["w"]) * sc, float(tpl["h"]) * sc, sc)
    css = """@page{size:A4;margin:6mm}
*{-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{margin:0;font-family:@FONT@,Consolas,Menlo,monospace}
.grid{display:flex;flex-wrap:wrap;gap:@GAP@mm}
.card{position:relative;width:@W@mm;height:@H@mm;@BG@overflow:hidden;break-inside:avoid}
.t{position:absolute;transform:@TR@;white-space:nowrap;font-size:@SZ@pt;color:@CL@;font-weight:@FW@;direction:ltr}
.n{position:absolute;transform:@TR@;white-space:nowrap;font-size:@NSZ@pt;color:@NCL@;font-weight:bold;font-family:Tahoma,Arial,sans-serif}
.q{position:absolute;transform:@TR@;line-height:0}
.x{position:absolute;transform:@TR@;white-space:nowrap;color:@CL@;unicode-bidi:plaintext;font-family:Tahoma,Arial,sans-serif;font-weight:@FW@}
.s{position:absolute;transform:@TR@;white-space:nowrap;font-size:@SSZ@pt;color:@CL@;direction:ltr}"""
    for k, v in (("@GAP@", tpl["gap"]), ("@W@", tpl["w"]), ("@H@", tpl["h"]), ("@BG@", bg), ("@TR@", tr),
                 ("@SZ@", tpl["size"]), ("@CL@", _html.escape(tpl["color"])), ("@FW@", "bold" if tpl["bold"] else "normal"),
                 ("@NSZ@", tpl["nsize"]), ("@NCL@", _html.escape(tpl["ncolor"])), ("@SSZ@", tpl.get("ssize", 9)),
                 ("@FONT@", '"%s"' % _html.escape(str(tpl.get("font") or "Consolas")).replace('"', ""))):
        css = css.replace(k, str(v))
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"><title>Hotspot cards</title><style>%s</style></head>'
            '<body><div class=grid>%s</div></body></html>') % (css + extra, "".join(parts))


def find_browser():
    """Chrome / Edge / Chromium executable (used for PDF export and image preview without Pillow)."""
    cands = []
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            if base:
                cands += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                          os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    elif sys.platform == "darwin":
        cands = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium"]
    for c in cands:
        if os.path.isfile(c):
            return c
    for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "msedge", "chrome"):
        w = shutil.which(n)
        if w:
            return w
    return None


def _browser_run(extra, url, timeout=90):
    exe = find_browser()
    if not exe:
        raise RuntimeError("لم أجد Chrome أو Edge على هذا الجهاز")
    prof = tempfile.mkdtemp(prefix="hsm_prof_")
    cmd = [exe, "--headless", "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
           "--user-data-dir=" + prof] + (["--no-sandbox"] if hasattr(os, "geteuid") and os.geteuid() == 0 else []) + extra + [url]
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        subprocess.run(cmd, capture_output=True, timeout=timeout, **kw)
    finally:
        shutil.rmtree(prof, ignore_errors=True)


def html_to_pdf(doc, out_path):
    """Render the cards HTML to a PDF file using headless Chrome/Edge (exact same look as the print view)."""
    import pathlib
    fd, hp = tempfile.mkstemp(suffix=".html", prefix="hotspot_cards_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(doc)
    try:
        if os.path.exists(out_path):
            os.remove(out_path)
        _browser_run(["--no-pdf-header-footer", "--print-to-pdf-no-header", "--print-to-pdf=" + out_path],
                     pathlib.Path(hp).as_uri())
    finally:
        try:
            os.remove(hp)
        except OSError:
            pass
    if not (os.path.isfile(out_path) and os.path.getsize(out_path) > 0):
        raise RuntimeError("لم يُنشأ ملف PDF (أغلق نوافذ Chrome/Edge المفتوحة وأعد المحاولة)")


def img_to_png(path, w, h, out_path):
    """Convert/resize any image to an exact-size PNG with headless Chrome/Edge (when Pillow is missing)."""
    import pathlib
    fd, hp = tempfile.mkstemp(suffix=".html", prefix="hsm_img_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write('<html><body style="margin:0;background:#fff"><img src="%s" style="width:%dpx;height:%dpx;display:block"></body></html>' % (
            pathlib.Path(path).as_uri(), w, h))
    try:
        if os.path.exists(out_path):
            os.remove(out_path)
        _browser_run(["--screenshot=" + out_path, "--window-size=%d,%d" % (w, h)], pathlib.Path(hp).as_uri(), 60)
    finally:
        try:
            os.remove(hp)
        except OSError:
            pass
    if not (os.path.isfile(out_path) and os.path.getsize(out_path) > 0):
        raise RuntimeError("تعذر تحويل الصورة")


def open_html(doc):
    fd, path = tempfile.mkstemp(suffix=".html", prefix="hotspot_cards_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(doc)
    webbrowser.open("file://" + path)


class TemplateWindow(Page):
    """Visual card layout editor: drag user / password / network name / QR with the mouse."""
    CW, CH = 700, 460

    def __init__(self, parent):
        super().__init__(parent)
        self.vw = parent
        self.title("قالب الكرت — اسحب العناصر بالماوس")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        ww, wh = min(1200, max(900, sw - 40)), min(790, max(560, sh - 90))
        self.geometry("%dx%d+%d+%d" % (ww, wh, max(0, (sw - ww) // 2), max(0, (sh - wh) // 3)))
        self.minsize(900, 520)
        self.configure(bg=App.BG)
        t = load_tpl()
        if not t.get("net"):
            try:
                t["net"] = parent.cv["title"].get()
            except Exception:  # noqa: BLE001
                pass
        self.num = ("w", "h", "gap", "ux", "uy", "px", "py", "size", "nx", "ny", "nsize", "qx", "qy", "qsize", "sx", "sy", "phx", "phy", "tmx", "tmy", "dqx", "dqy")
        self.txt = ("image", "color", "net", "ncolor", "qbase", "qtext", "phone", "tlabel", "dlabel")
        self.v = {k: tk.StringVar(value=str(t[k])) for k in self.num + self.txt}
        self.v_center, self.v_bold = tk.BooleanVar(value=t["center"]), tk.BooleanVar(value=t["bold"])
        self.v_blank, self.v_qr = tk.BooleanVar(value=t["blank"]), tk.BooleanVar(value=t["qr"])
        self.v_group = tk.BooleanVar(value=False)
        self._extra = {k: t.get(k, TPL_DEFAULT[k]) for k in EXTRA_KEYS}
        self.v_time, self.v_data = tk.BooleanVar(value=bool(t.get("show_time"))), tk.BooleanVar(value=bool(t.get("show_data")))
        cards = getattr(parent, "cards", None) or []
        auto_single = bool(cards) and all((not c.get("password")) or c.get("password") == c.get("user") for c in cards)
        try:
            mode_single = MODES.index(parent.cv["mode"].get()) != 0
            self.v_single = tk.BooleanVar(value=mode_single)
        except Exception:  # noqa: BLE001
            self.v_single = tk.BooleanVar(value=bool(t.get("single")) or auto_single)
        self.v_qmode = tk.StringVar(value=QR_MODES[min(int(t["qmode"]), 2)])
        self.v_qec = tk.StringVar(value=t["qec"])
        self.sel, self._pending, self._lock = None, None, False
        self._bgkey, self._photo, self._geo, self._cur, self._orig = None, None, None, {}, {}
        self._qrcache = {}
        self._conv, self._done, self._bgerr = {}, [], ""
        if t["qbase"] == TPL_DEFAULT["qbase"]:
            self._guess_base()
        self._build()
        for k, var in list(self.v.items()):
            var.trace_add("write", lambda *_: self._sched())
        for var in (self.v_center, self.v_bold, self.v_blank, self.v_qr, self.v_qmode, self.v_qec, self.v_single, self.v_time, self.v_data):
            var.trace_add("write", lambda *_: self._sched())
        self.redraw()

    # ---------------- UI ----------------
    def _guess_base(self):
        try:
            r = self.vw.app.ros
            if r:
                for p in r.talk("/ip/hotspot/profile/print", {".proplist": "dns-name,hotspot-address"}):
                    if p.get("dns-name"):
                        self.v["qbase"].set("http://" + p["dns-name"])
                        return
                    if p.get("hotspot-address") and p["hotspot-address"] != "0.0.0.0":
                        self.v["qbase"].set("http://" + p["hotspot-address"])
                        return
        except Exception:  # noqa: BLE001
            pass

    def _build(self):
        # fixed action bar (always visible, even on small screens)
        bar = ttk.Frame(self)
        bar.pack(side="bottom", fill="x", padx=12, pady=(4, 10))
        ttk.Button(bar, text="💾 حفظ القالب", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(bar, text="👁 معاينة", style="Ghost.TButton", command=self.preview).pack(side="right", padx=6)
        ttk.Button(bar, text="🗑 حذف القالب", style="Danger.TButton", command=self.clear).pack(side="right")
        ttk.Button(bar, text="إعادة المواضع", style="Ghost.TButton", command=self.reset_pos).pack(side="right", padx=6)
        ttk.Button(bar, text="🗑 حذف المحدد", style="Danger.TButton", command=self.hide_sel).pack(side="right", padx=2)
        ttk.Button(bar, text="↩ إظهار المحذوف", style="Ghost.TButton", command=self.show_all).pack(side="right", padx=2)
        ttk.Button(bar, text="➖", style="Ghost.TButton", width=3, command=lambda: self.bump(-1)).pack(side="right", padx=2)
        ttk.Button(bar, text="➕", style="Ghost.TButton", width=3, command=lambda: self.bump(1)).pack(side="right", padx=2)
        self.lbl_saved = ttk.Label(bar, text="", foreground=App.OK)
        self.lbl_saved.pack(side="left", padx=10)

        main = ttk.Frame(self)
        main.pack(fill="both", expand=True, padx=12, pady=(12, 4))
        left = ttk.Frame(main)
        left.pack(side="left", fill="both", expand=True)
        holder = ttk.Frame(main)
        holder.pack(side="right", fill="y", padx=(12, 0))
        rc = tk.Canvas(holder, width=410, bg=App.BG, highlightthickness=0)
        rsb = ttk.Scrollbar(holder, orient="vertical", command=rc.yview)
        rc.configure(yscrollcommand=rsb.set)
        rsb.pack(side="right", fill="y")
        rc.pack(side="left", fill="y")
        right = ttk.Frame(rc)
        rc.create_window((0, 0), window=right, anchor="nw")
        right.bind("<Configure>", lambda _e: rc.configure(scrollregion=rc.bbox("all")))

        self.cv = tk.Canvas(left, width=self.CW, height=self.CH, bg="#0b1220", highlightthickness=1,
                            highlightbackground=App.LINE, takefocus=1)
        self.cv.pack(pady=(0, 8))
        self.cv.tag_bind("el", "<ButtonPress-1>", self._press)
        self.cv.tag_bind("el", "<B1-Motion>", self._drag)
        self.cv.tag_bind("el", "<ButtonRelease-1>", self._release)
        self.cv.tag_bind("el", "<Enter>", lambda _e: self.cv.config(cursor="fleur"))
        self.cv.tag_bind("el", "<Leave>", lambda _e: self.cv.config(cursor="arrow"))
        self.cv.bind("<ButtonPress-1>", self._bg_click, add="+")
        self._rs = None
        self.cv.tag_bind("handle", "<ButtonPress-1>", self._handle_press)
        self.cv.bind("<B1-Motion>", self._handle_drag, add="+")
        self.cv.bind("<ButtonRelease-1>", self._handle_release, add="+")
        self.cv.tag_bind("handle", "<Enter>", lambda _e: self.cv.config(cursor="size_nw_se"))
        self.cv.tag_bind("handle", "<Leave>", lambda _e: self.cv.config(cursor="arrow"))
        for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.cv.bind(ev, self._wheel)
        self.cv.bind("<Delete>", lambda _e: self.hide_sel())
        self.cv.bind("<BackSpace>", lambda _e: self.hide_sel())
        for key, dx, dy in (("<Left>", -1, 0), ("<Right>", 1, 0), ("<Up>", 0, -1), ("<Down>", 0, 1)):
            self.cv.bind(key, lambda e, a=dx, b=dy: self._nudge(a, b, e))
        ttk.Label(left, foreground=App.MUT, justify="right",
                  text="اسحب أي عنصر بالماوس لوضعه  •  عجلة الماوس أو المربع الأزرق في زاوية العنصر = تكبير/تصغير  •  Delete أو «حذف المحدد» = إخفاء\n"
                       "Shift + سحب = تحريك كل العناصر معاً  •  الأسهم = ضبط دقيق (Shift أسرع)").pack()
        self.lbl_note = ttk.Label(left, foreground=App.WARN, wraplength=700, justify="right")
        self.lbl_note.pack(pady=4)
        ttk.Checkbutton(left, text="تحريك كل العناصر معاً (بدون Shift)", variable=self.v_group).pack()

        # ---- right panel ----
        f0 = ttk.LabelFrame(right, text=" تصميم الكرت ")
        f0.pack(fill="x", pady=(0, 6))
        ttk.Entry(f0, textvariable=self.v["image"], width=34, state="readonly").grid(row=0, column=0, padx=8, pady=8)
        ttk.Button(f0, text="📂 صورة", style="Accent.TButton", command=self.pick).grid(row=0, column=1, padx=6)
        ttk.Checkbutton(f0, text="بدون صورة (خلفية بيضاء)", variable=self.v_blank).grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
        for i, (lbl, k) in enumerate((("العرض مم", "w"), ("الارتفاع مم", "h"), ("مسافة مم", "gap"))):
            ttk.Label(f0, text=lbl, foreground=App.MUT).grid(row=2, column=i, padx=6, pady=(6, 0), sticky="w")
            ttk.Spinbox(f0, from_=0, to=300, increment=0.5, textvariable=self.v[k], width=8).grid(row=3, column=i, padx=6, pady=(0, 8), sticky="w")

        f1 = ttk.LabelFrame(right, text=" خط اليوزر والباسوورد ")
        f1.pack(fill="x", pady=6)
        ttk.Label(f1, text="الحجم pt", foreground=App.MUT).grid(row=0, column=0, padx=8, pady=(6, 0), sticky="w")
        ttk.Spinbox(f1, from_=6, to=60, increment=1, textvariable=self.v["size"], width=7).grid(row=1, column=0, padx=8, pady=(0, 8))
        ttk.Label(f1, text="اللون", foreground=App.MUT).grid(row=0, column=1, padx=8, pady=(6, 0), sticky="w")
        ttk.Entry(f1, textvariable=self.v["color"], width=9).grid(row=1, column=1, padx=8, pady=(0, 8))
        ttk.Button(f1, text="🎨", style="Ghost.TButton", width=3, command=lambda: self.pick_color("color")).grid(row=1, column=2)
        ttk.Checkbutton(f1, text="توسيط", variable=self.v_center).grid(row=1, column=3, padx=6)
        ttk.Checkbutton(f1, text="عريض", variable=self.v_bold).grid(row=1, column=4)
        ttk.Checkbutton(f1, text="كرت يوزر فقط / يوزر = باسوورد (إخفاء الباسوورد لضبط موضع اليوزر)",
                        variable=self.v_single).grid(row=2, column=0, columnspan=5, padx=6, pady=(2, 6), sticky="w")

        f2 = ttk.LabelFrame(right, text=" اسم الشبكة (فارغ = مخفي) ")
        f2.pack(fill="x", pady=6)
        ttk.Entry(f2, textvariable=self.v["net"], width=18).grid(row=0, column=0, padx=8, pady=8)
        ttk.Spinbox(f2, from_=6, to=80, increment=1, textvariable=self.v["nsize"], width=5).grid(row=0, column=1)
        ttk.Entry(f2, textvariable=self.v["ncolor"], width=9).grid(row=0, column=2, padx=6)
        ttk.Button(f2, text="🎨", style="Ghost.TButton", width=3, command=lambda: self.pick_color("ncolor")).grid(row=0, column=3)

        f3 = ttk.LabelFrame(right, text=" رمز QR على الكرت ")
        f3.pack(fill="x", pady=6)
        ttk.Checkbutton(f3, text="إظهار QR", variable=self.v_qr).grid(row=0, column=0, sticky="w", padx=8, pady=(6, 0))
        ttk.Combobox(f3, state="readonly", values=QR_MODES, textvariable=self.v_qmode, width=30).grid(row=1, column=0, columnspan=3, padx=8, pady=4, sticky="w")
        ttk.Label(f3, text="عنوان صفحة الدخول", foreground=App.MUT).grid(row=2, column=0, padx=8, sticky="w")
        ttk.Entry(f3, textvariable=self.v["qbase"], width=34).grid(row=3, column=0, columnspan=3, padx=8, sticky="w")
        ttk.Label(f3, text="النص المخصص", foreground=App.MUT).grid(row=4, column=0, padx=8, sticky="w")
        ttk.Entry(f3, textvariable=self.v["qtext"], width=34).grid(row=5, column=0, columnspan=3, padx=8, sticky="w")
        ttk.Label(f3, text="الحجم مم", foreground=App.MUT).grid(row=6, column=0, padx=8, pady=(6, 0), sticky="w")
        ttk.Label(f3, text="تصحيح الأخطاء", foreground=App.MUT).grid(row=6, column=1, pady=(6, 0), sticky="w")
        ttk.Spinbox(f3, from_=8, to=60, increment=1, textvariable=self.v["qsize"], width=7).grid(row=7, column=0, padx=8, pady=(0, 8), sticky="w")
        ttk.Combobox(f3, state="readonly", values=("L", "M", "Q", "H"), textvariable=self.v_qec, width=4).grid(row=7, column=1, sticky="w")

        fx = ttk.LabelFrame(right, text=" معلومات إضافية على الكرت ")
        fx.pack(fill="x", pady=6)
        ttk.Label(fx, text="رقم الهاتف", foreground=App.MUT).grid(row=0, column=0, padx=8, pady=(6, 0), sticky="w")
        ttk.Entry(fx, textvariable=self.v["phone"], width=30).grid(row=1, column=0, columnspan=2, padx=8, pady=(0, 6), sticky="w")
        ttk.Label(fx, text="زمن الكرت (نص تكتبه أنت، مثل: ساعتان)", foreground=App.MUT).grid(row=2, column=0, padx=8, sticky="w")
        ttk.Entry(fx, textvariable=self.v["tlabel"], width=30).grid(row=3, column=0, columnspan=2, padx=8, pady=(0, 6), sticky="w")
        ttk.Label(fx, text="كمية الكوته (نص تكتبه أنت، مثل: 5 جيجا)", foreground=App.MUT).grid(row=4, column=0, padx=8, sticky="w")
        ttk.Entry(fx, textvariable=self.v["dlabel"], width=30).grid(row=5, column=0, columnspan=2, padx=8, pady=(0, 8), sticky="w")
        ttk.Label(fx, text="اتركه فارغاً = لا يُطبع. يُطبع كما كتبته تماماً على كل الكروت.", foreground=App.MUT).grid(
            row=6, column=0, columnspan=2, padx=8, pady=(0, 6), sticky="w")
        f4 = ttk.LabelFrame(right, text=" المواضع % (تتحدث أثناء السحب) ")
        f4.pack(fill="x", pady=6)
        for i, name in enumerate(("user", "pass", "net", "qr", "serial", "phone", "time", "data")):
            ttk.Label(f4, text=POS_LABELS[name]).grid(row=i, column=0, padx=8, pady=3, sticky="w")
            for j, k in enumerate(POS_KEYS[name]):
                ttk.Spinbox(f4, from_=0, to=100, increment=0.5, textvariable=self.v[k], width=7).grid(row=i, column=1 + j, padx=4)


    # ---------------- values ----------------
    def _f(self, key, default=0.0):
        try:
            return float(self.v[key].get())
        except ValueError:
            return float(TPL_DEFAULT.get(key, default))

    def _set(self, key, val):
        self._lock = True
        try:
            self.v[key].set(("%.1f" % val).rstrip("0").rstrip("."))
        finally:
            self._lock = False

    def _qmode_idx(self):
        return QR_MODES.index(self.v_qmode.get()) if self.v_qmode.get() in QR_MODES else 0

    def _sched(self):
        if self._lock or self._pending:
            return
        self._pending = self.after(80, self._run_redraw)

    def _run_redraw(self):
        self._pending = None
        self.redraw()

    def _tpl_now(self):
        d = {k: self._f(k) for k in self.num}
        d.update({k: self.v[k].get() for k in self.txt})
        d.update(center=self.v_center.get(), bold=self.v_bold.get(), blank=self.v_blank.get(), qr=self.v_qr.get(),
                 qmode=self._qmode_idx(), qec=self.v_qec.get() or "M", single=self.v_single.get(),
                 show_time=self.v_time.get(), show_data=self.v_data.get())
        d.update(self._extra)
        return d

    # ---------------- drawing ----------------
    def _bg(self, path, wpx, hpx):
        key = (path, wpx, hpx)
        if self._bgkey == key:
            return self._photo
        self._bgkey, self._photo, self._bgerr = key, None, ""
        try:
            from PIL import Image, ImageTk
            self._photo = ImageTk.PhotoImage(Image.open(path).convert("RGB").resize((max(1, wpx), max(1, hpx))))
            self.lbl_note.config(text="")
            return self._photo
        except ImportError:
            pass
        except Exception as e:  # noqa: BLE001
            self._bgerr = "تعذر قراءة الصورة: %s" % e
        wpx, hpx = max(1, wpx), max(1, hpx)
        if os.path.splitext(path)[1].lower() in (".png", ".gif") and not self._bgerr:
            try:
                img = tk.PhotoImage(file=path)
                iw, ih = img.width(), img.height()
                self._photo = img.subsample(max(1, iw // wpx), max(1, ih // hpx)) if iw >= wpx and ih >= hpx else \
                    img.zoom(max(1, round(wpx / iw)), max(1, round(hpx / ih)))
                self.lbl_note.config(text="")
                return self._photo
            except Exception as e:  # noqa: BLE001
                self._bgerr = "تعذر عرض الصورة: %s" % e
        # any other format (JPG, BMP, WEBP...) -> convert once with Chrome/Edge in the background
        out = os.path.join(tempfile.gettempdir(), "hsm_preview_%d.png" % (abs(hash(key)) % 10 ** 9))
        st = self._conv.get(key)
        if st and os.path.isfile(st):
            try:
                self._photo = tk.PhotoImage(file=st)
                self.lbl_note.config(text="")
                return self._photo
            except Exception as e:  # noqa: BLE001
                self._bgerr = "تعذر عرض الصورة المحوّلة: %s" % e
        elif st is None and find_browser():
            self._conv[key] = ""
            self._bgerr = "جاري تجهيز معاينة الصورة ..."

            def work():
                try:
                    img_to_png(path, wpx, hpx, out)
                    self._done.append((key, out, ""))
                except Exception as e:  # noqa: BLE001
                    self._done.append((key, "", str(e)))
            threading.Thread(target=work, daemon=True).start()
            self.after(400, self._poll_conv)
        elif st == "":
            self._bgerr = self._bgerr or "جاري تجهيز معاينة الصورة ..."
        else:
            self._bgerr = self._bgerr or "تعذر عرض هذه الصيغة هنا (ثبّت pillow أو استخدم PNG) — الطباعة تعمل"
        self.lbl_note.config(text=self._bgerr)
        return None

    def _poll_conv(self):
        redraw = False
        while self._done:
            key, out, err = self._done.pop(0)
            self._conv[key] = out
            if out:
                redraw = True
            else:
                self._bgerr = "تعذر تجهيز المعاينة: %s" % err
                redraw = True
        if redraw:
            self._bgkey = None
            self.redraw()
        if any(v == "" for v in self._conv.values()):
            self.after(400, self._poll_conv)

    def _qr_sample(self, tpl):
        text = qr_text(tpl, "user123", "pass456")
        key = (text, tpl["qec"])
        if key not in self._qrcache:
            try:
                self._qrcache = {key: qrmini.make(text, tpl["qec"])}
            except ValueError:
                self._qrcache = {key: qrmini.make("QR", "L")}
        return self._qrcache[key]

    def redraw(self):
        c = self.cv
        c.delete("all")
        tpl = self._tpl_now()
        w, h = max(tpl["w"], 1.0), max(tpl["h"], 1.0)
        scale = min((self.CW - 30) / w, (self.CH - 30) / h)
        cw, ch = w * scale, h * scale
        photo = None
        if tpl["image"] and os.path.isfile(tpl["image"]) and not tpl["blank"]:
            photo = self._bg(tpl["image"], int(cw), int(ch))
        else:
            self.lbl_note.config(text="" if tpl["blank"] else "اختر صورة التصميم أو فعّل «بدون صورة».")
        if photo is not None:
            cw, ch = photo.width(), photo.height()
            scale = cw / w
        ox, oy = (self.CW - cw) / 2, (self.CH - ch) / 2
        self._geo = (ox, oy, cw, ch, scale)
        if photo is not None:
            c.create_image(ox, oy, image=photo, anchor="nw")
        else:
            failed = bool(tpl["image"] and os.path.isfile(tpl["image"]) and not tpl["blank"])
            c.create_rectangle(ox, oy, ox + cw, oy + ch, fill="#e2e8f0" if failed else "#ffffff", outline="")
            if failed:
                c.create_text(ox + cw / 2, oy + ch - 16, fill="#475569", font=("Tahoma", 9), width=cw - 20,
                              text=self._bgerr or "المعاينة غير متاحة لهذه الصورة — الطباعة تعمل")
        c.create_rectangle(ox, oy, ox + cw, oy + ch, outline="#64748b")
        anchor = "center" if tpl["center"] else "nw"

        def col(v):
            try:
                self.winfo_rgb(v)
                return v
            except tk.TclError:
                return "#000000"

        def px(pt):
            return -max(6, int(pt * 0.3528 * scale))

        self._cur = {}
        for name, text, size, color, bold in (("user", "user123", tpl["size"], tpl["color"], tpl["bold"]),
                                              ("pass", "pass456", tpl["size"], tpl["color"], tpl["bold"]),
                                              ("serial", (tpl.get("sprefix") or "") + "0001" if tpl.get("serial") else "", tpl.get("ssize", 9), tpl["color"], False),
                                              ("phone", tpl.get("phone") or "", tpl.get("phsize", 10), tpl["color"], tpl["bold"]),
                                              ("time", tpl.get("tlabel") or "", tpl.get("tmsize", 10), tpl["color"], tpl["bold"]),
                                              ("data", tpl.get("dlabel") or "", tpl.get("dqsize", 10), tpl["color"], tpl["bold"]),
                                              ("net", tpl["net"], tpl["nsize"], tpl["ncolor"], True)):
            if not text or (name == "pass" and self.v_single.get()) or name in (tpl.get("hidden") or []):
                continue
            kx, ky = POS_KEYS[name]
            x, y = ox + tpl[kx] / 100 * cw, oy + tpl[ky] / 100 * ch
            c.create_text(x, y, text=text, anchor=anchor, fill=col(color), tags=("el", "el_" + name),
                          font=("Tahoma" if name == "net" else (tpl.get("font") or "Consolas"), px(size), "bold" if bold else "normal"))
            self._cur[name] = (x, y)
        if tpl["qr"]:
            try:
                m = self._qr_sample(tpl)
                side = tpl["qsize"] * scale
                x, y = ox + tpl["qx"] / 100 * cw, oy + tpl["qy"] / 100 * ch
                x0, y0 = (x - side / 2, y - side / 2) if tpl["center"] else (x, y)
                n = len(m) + 2
                cell = side / n
                c.create_rectangle(x0, y0, x0 + side, y0 + side, fill="#ffffff", outline="", tags=("el", "el_qr"))
                for yy, row in enumerate(m):
                    for xx, dark in enumerate(row):
                        if dark:
                            c.create_rectangle(x0 + (xx + 1) * cell, y0 + (yy + 1) * cell, x0 + (xx + 2) * cell,
                                               y0 + (yy + 2) * cell, fill="#000000", outline="", tags=("el", "el_qr"))
                self._cur["qr"] = (x, y)
            except Exception:  # noqa: BLE001
                pass
        self._draw_sel()

    def _draw_sel(self):
        self.cv.delete("selbox")
        if self.sel and self.cv.find_withtag("el_" + self.sel):
            x0, y0, x1, y1 = self.cv.bbox("el_" + self.sel)
            self.cv.create_rectangle(x0 - 3, y0 - 3, x1 + 3, y1 + 3, outline=App.ACC, dash=(4, 3), width=2, tags="selbox")
            self.cv.create_rectangle(x1 - 2, y1 - 2, x1 + 9, y1 + 9, outline="#ffffff", fill=App.ACC, width=1, tags=("selbox", "handle"))

    # ---------------- mouse ----------------
    def _name_under(self):
        for t in self.cv.gettags("current"):
            if t.startswith("el_"):
                return t[3:]
        return None

    def _press(self, e):
        self.cv.focus_set()
        self.sel = self._name_under()
        self._start = (e.x, e.y)
        self._orig = {n: (self._f(kx), self._f(ky)) for n, (kx, ky) in POS_KEYS.items()}
        self._draw_sel()

    def _bg_click(self, _e):
        self.cv.focus_set()
        if not self.cv.find_withtag("current"):
            self.sel = None
            self._draw_sel()

    def _drag(self, e):
        if not self.sel or not self._geo:
            return
        ox, oy, cw, ch, _s = self._geo
        dx, dy = (e.x - self._start[0]) / cw * 100, (e.y - self._start[1]) / ch * 100
        names = [n for n in self._cur] if (self.v_group.get() or (e.state & 0x1)) else [self.sel]
        for n in names:
            kx, ky = POS_KEYS[n]
            nx = min(100.0, max(0.0, self._orig[n][0] + dx))
            ny = min(100.0, max(0.0, self._orig[n][1] + dy))
            self._set(kx, nx)
            self._set(ky, ny)
            tx, ty = ox + nx / 100 * cw, oy + ny / 100 * ch
            cx, cy = self._cur[n]
            self.cv.move("el_" + n, tx - cx, ty - cy)
            self._cur[n] = (tx, ty)
        self._draw_sel()

    def _release(self, _e):
        self.redraw()

    SIZE_KEY = {"user": "size", "pass": "size", "net": "nsize", "qr": "qsize", "serial": "ssize",
                "phone": "phsize", "time": "tmsize", "data": "dqsize"}
    SIZE_MIN = {"size": 6, "nsize": 6, "qsize": 8, "ssize": 5, "phsize": 5, "tmsize": 5, "dqsize": 5}

    def _get_size(self, name):
        k = self.SIZE_KEY[name]
        return float(self._extra.get(k, 9)) if k in EXTRA_SIZES else self._f(k)

    def _set_size(self, name, val):
        k = self.SIZE_KEY[name]
        val = round(max(self.SIZE_MIN[k], min(200.0, val)), 1)
        if k in EXTRA_SIZES:
            self._extra[k] = val
        else:
            self._set(k, val)

    def _wheel(self, e):
        name = self._name_under() or self.sel
        if not name:
            return
        up = (getattr(e, "delta", 0) > 0) or getattr(e, "num", 0) == 4
        self._set_size(name, self._get_size(name) + (1 if up else -1))
        self.sel = name
        self.redraw()

    def bump(self, step):
        if self.sel:
            self._set_size(self.sel, self._get_size(self.sel) + step)
            self.redraw()

    def _handle_press(self, e):
        self.cv.focus_set()
        if not self.sel or self.sel not in self._cur:
            return "break"
        ax, ay = self._cur[self.sel]
        self._rs = (self._get_size(self.sel), max(8.0, ((e.x - ax) ** 2 + (e.y - ay) ** 2) ** 0.5))
        return "break"

    def _handle_drag(self, e):
        if not getattr(self, "_rs", None) or not self.sel or self.sel not in self._cur:
            return
        ax, ay = self._cur[self.sel]
        d = ((e.x - ax) ** 2 + (e.y - ay) ** 2) ** 0.5
        self._set_size(self.sel, self._rs[0] * d / self._rs[1])
        self.redraw()

    def _handle_release(self, _e):
        self._rs = None

    def _nudge(self, dx, dy, e):
        if not self.sel:
            return
        step = 2.0 if (e.state & 0x1) else 0.5
        kx, ky = POS_KEYS[self.sel]
        names = list(self._cur) if self.v_group.get() else [self.sel]
        for n in names:
            kx, ky = POS_KEYS[n]
            self._set(kx, min(100.0, max(0.0, self._f(kx) + dx * step)))
            self._set(ky, min(100.0, max(0.0, self._f(ky) + dy * step)))
        self.redraw()

    # ---------------- actions ----------------
    def pick(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("Images", "*.png *.jpg *.jpeg *.gif *.webp *.bmp *.svg"), ("All", "*.*")])
        if path:
            self.v["image"].set(path)
            self.v_blank.set(False)

    def pick_color(self, key):
        from tkinter import colorchooser
        c = colorchooser.askcolor(color=self.v[key].get() or "#000000", parent=self)[1]
        if c:
            self.v[key].set(c)

    def show_all(self):
        self._extra["hidden"] = []
        self.redraw()

    def hide_sel(self):
        if not self.sel:
            messagebox.showinfo("حدد عنصراً", "اضغط على عنصر في الكرت أولاً ثم احذفه", parent=self)
            return
        if self.sel not in self._extra["hidden"]:
            self._extra["hidden"] = list(self._extra["hidden"]) + [self.sel]
            self.sel = None
            self.redraw()

    def reset_pos(self):
        for k in ("ux", "uy", "px", "py", "nx", "ny", "qx", "qy", "sx", "sy", "phx", "phy", "tmx", "tmy", "dqx", "dqy"):
            self._set(k, TPL_DEFAULT[k])
        self._extra["hidden"] = []
        self.redraw()

    def _collect(self):
        t = {**TPL_DEFAULT, **load_tpl()}
        t.update(self._extra)
        for k in self.num:
            try:
                t[k] = float(self.v[k].get())
            except ValueError:
                raise ValueError("تحقق من الأرقام (استخدم النقطة للكسور): " + k)
        for k in self.txt:
            t[k] = self.v[k].get().strip()
        t.update(center=self.v_center.get(), bold=self.v_bold.get(), blank=self.v_blank.get(), qr=self.v_qr.get(),
                 qmode=self._qmode_idx(), qec=self.v_qec.get() or "M", single=self.v_single.get(),
                 show_time=self.v_time.get(), show_data=self.v_data.get())
        t["color"], t["ncolor"] = t["color"] or "#000000", t["ncolor"] or "#000000"
        if t["blank"]:
            t["image"] = t["image"] if os.path.isfile(t["image"]) else ""
        elif not t["image"] or not os.path.isfile(t["image"]):
            raise ValueError("اختر صورة التصميم أو فعّل «بدون صورة»")
        if t["w"] <= 0 or t["h"] <= 0:
            raise ValueError("أبعاد الكرت غير صحيحة")
        return t

    def preview(self):
        try:
            t = self._collect()
            if t["blank"]:
                t["image"] = ""
            sample = [{"user": "user%02d" % i, "password": "pass%02d" % i, "uptime": "1h", "bytes": "500MB"} for i in range(1, 5)]
            open_html(tpl_html(sample, t))
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("خطأ", str(e), parent=self)

    def save(self):
        try:
            t = self._collect()
        except ValueError as e:
            messagebox.showerror("خطأ", str(e), parent=self)
            return
        save_tpl(t)
        self.lbl_saved.config(text="✔ تم حفظ القالب — سيُستخدم عند «طباعة الكروت»")

    def clear(self):
        save_tpl({**TPL_DEFAULT})
        messagebox.showinfo("تم", "أُزيل القالب، وستُطبع الكروت بالتصميم الافتراضي.", parent=self)
        self.destroy()


# ------------------------------------------------------------------
# Card expiry v2 (clock-safe) + outage tools + card doctor
#   - expiry is stored ONCE in the card comment:  "... exp=<epoch> exa=<r|d>"
#   - a fast router script checks ONLY online cards, a slow sweep checks all
#   - nothing is enforced while the router clock is not set (after power loss)
#   - optional auto-compensation of the outage time at boot
# ------------------------------------------------------------------
import calendar
from datetime import timedelta

CLOCK_OK = 1735689600   # 2025-01-01: anything older means the router clock was reset

CEXP_PRELUDE = r"""
:local ep do={
  :local n do={
    :local s [:tostr $1]
    :if (([:len $s] > 1) && ([:pick $s 0 1] = "0")) do={ :return [:tonum [:pick $s 1 [:len $s]]] }
    :return [:tonum $s]
  }
  :local y 0
  :local m 0
  :local d 0
  :local ds [:tostr $1]
  :if ([:pick $ds 4 5] = "-") do={
    :set y [$n [:pick $ds 0 4]]
    :set m [$n [:pick $ds 5 7]]
    :set d [$n [:pick $ds 8 10]]
  } else={
    :local mons "janfebmaraprmayjunjulaugsepoctnovdec"
    :set m (([:find $mons [:pick $ds 0 3]] / 3) + 1)
    :set d [$n [:pick $ds 4 6]]
    :set y [$n [:pick $ds 7 11]]
  }
  :if ($m <= 2) do={ :set y ($y - 1) }
  :local era ($y / 400)
  :local yoe ($y - ($era * 400))
  :local mp 0
  :if ($m > 2) do={ :set mp ($m - 3) } else={ :set mp ($m + 9) }
  :local doy ((((153 * $mp) + 2) / 5) + $d - 1)
  :local doe (($yoe * 365) + ($yoe / 4) - ($yoe / 100) + $doy)
  :local days (($era * 146097) + $doe - 719468)
  :local ts [:tostr $2]
  :local sec (([$n [:pick $ts 0 2]] * 3600) + ([$n [:pick $ts 3 5]] * 60) + [$n [:pick $ts 6 8]])
  :return (($days * 86400) + $sec)
}
:local gx do={
  :local p [:find $1 "exp="]
  :if ([:typeof $p] = "nil") do={ :return 0 }
  :local r [:pick $1 ($p + 4) [:len $1]]
  :local sp [:find $r " "]
  :if ([:typeof $sp] != "nil") do={ :set r [:pick $r 0 $sp] }
  :local e [:tonum $r]
  :if ([:typeof $e] != "num") do={ :return 0 }
  :return $e
}
"""

CEXP_LOGIN_SRC = """# cardexp-login: starts a card's countdown at its FIRST login. Called from the hotspot profile on-login.
# Installed by Hotspot Monitor - do not edit by hand.
:global cexpUser
:global cexpS
:global cexpAct
:global cexpV
""" + CEXP_PRELUDE + r"""
:local u $cexpUser
:if (([:len $u] = 0) || ([:typeof $cexpS] != "num")) do={ :error "cardexp: missing data" }
:local ids [/ip hotspot user find where name=$u]
:if ([:len $ids] = 0) do={ :error "cardexp: user not found" }
:local id [:pick $ids 0]
:local nowE [$ep [/system clock get date] [/system clock get time]]
:if ($nowE < 1735689600) do={
  :log warning ("cardexp: router clock is not set - countdown NOT started for " . $u)
} else={
  :local cm [/ip hotspot user get $id comment]
  :local e [$gx $cm]
  :if ($e = 0) do={
    :local a "r"
    :if ($cexpAct = "disable") do={ :set a "d" }
    /ip hotspot user set $id comment=($cm . " exp=" . ($nowE + $cexpS) . " exa=" . $a)
    :log info ("cardexp: countdown started for " . $u . " (" . $cexpV . ")")
  } else={
    :if ($nowE >= $e) do={
      /ip hotspot active remove [find where user=$u]
      :log info ("cardexp: expired card tried to login: " . $u)
    }
  }
}
"""

CEXP_MONITOR_SRC = "# cardexp-monitor: fast check (every few seconds) of ONLINE cards only. Installed by Hotspot Monitor.\n" + CEXP_PRELUDE + r"""
:global cexpBusy
:local nowE [$ep [/system clock get date] [/system clock get time]]
:if (($nowE >= 1735689600) && ($cexpBusy != true)) do={
  :foreach a in=[/ip hotspot active find] do={
    :local u [/ip hotspot active get $a user]
    :local ids [/ip hotspot user find where name=$u]
    :if ([:len $ids] > 0) do={
      :local id [:pick $ids 0]
      :local cm [/ip hotspot user get $id comment]
      :local e [$gx $cm]
      :if (($e > 0) && ($nowE >= $e)) do={
        /ip hotspot active remove $a
        :if ([:typeof [:find $cm "exa=d"]] != "nil") do={
          /ip hotspot user set $id disabled=yes
        } else={
          /ip hotspot user remove $id
        }
        :log info ("cardexp: expired " . $u)
      }
    }
  }
}
"""

CEXP_SWEEP_SRC = "# cardexp-sweep: every minute: expire ALL cards, kick disabled ones, keep the 'alive' stamp. Installed by Hotspot Monitor.\n" + CEXP_PRELUDE + r"""
:global cexpBusy
:local nowE [$ep [/system clock get date] [/system clock get time]]
:if (($nowE >= 1735689600) && ($cexpBusy != true)) do={
  :foreach id in=[/ip hotspot user find where comment~"exp="] do={
    :local cm [/ip hotspot user get $id comment]
    :local e [$gx $cm]
    :if (($e > 0) && ($nowE >= $e)) do={
      :local u [/ip hotspot user get $id name]
      :foreach a in=[/ip hotspot active find where user=$u] do={ /ip hotspot active remove $a }
      :if ([:typeof [:find $cm "exa=d"]] != "nil") do={
        :if ([/ip hotspot user get $id disabled] = false) do={ /ip hotspot user set $id disabled=yes }
      } else={
        /ip hotspot user remove $id
      }
    }
  }
  :foreach a in=[/ip hotspot active find] do={
    :local au [/ip hotspot active get $a user]
    :if ([:len [/ip hotspot user find where name=$au disabled=yes]] > 0) do={ /ip hotspot active remove $a }
  }
  :local al [/system scheduler find where name="cardexp-alive"]
  :if ([:len $al] > 0) do={
    :local ac [/system scheduler get [:pick $al 0] comment]
    :local last 0
    :if ([:find $ac "alive="] = 0) do={
      :local t [:tonum [:pick $ac 6 [:len $ac]]]
      :if ([:typeof $t] = "num") do={ :set last $t }
    }
    :if (($nowE - $last) >= 600) do={ /system scheduler set [:pick $al 0] comment=("alive=" . $nowE) }
  }
}
"""

CEXP_BOOT_SRC = "# cardexp-boot: after a power loss, waits for a valid clock then gives back the outage time to unexpired cards.\n" + CEXP_PRELUDE + r"""
:global cexpBusy true
:local i 0
:while (([$ep [/system clock get date] [/system clock get time]] < 1735689600) && ($i < 120)) do={
  :delay 5s
  :set i ($i + 1)
}
:local nowE [$ep [/system clock get date] [/system clock get time]]
:local al [/system scheduler find where name="cardexp-alive"]
:if (($nowE >= 1735689600) && ([:len $al] > 0)) do={
  :local ac [/system scheduler get [:pick $al 0] comment]
  :local last 0
  :if ([:find $ac "alive="] = 0) do={
    :local t [:tonum [:pick $ac 6 [:len $ac]]]
    :if ([:typeof $t] = "num") do={ :set last $t }
  }
  :local gap ($nowE - $last)
  :if (($last >= 1735689600) && ($gap > 120) && ($gap < 2592000)) do={
    :foreach id in=[/ip hotspot user find where comment~"exp="] do={
      :local cm [/ip hotspot user get $id comment]
      :local e [$gx $cm]
      :if ($e > $last) do={
        :local p [:find $cm "exp="]
        :local rest [:pick $cm ($p + 4) [:len $cm]]
        :local sp [:find $rest " "]
        :local tail ""
        :if ([:typeof $sp] != "nil") do={ :set tail [:pick $rest $sp [:len $rest]] }
        /ip hotspot user set $id comment=([:pick $cm 0 ($p + 4)] . ($e + $gap) . $tail)
      }
    }
    :log info ("cardexp: outage of " . $gap . "s given back to cards")
  }
  /system scheduler set [:pick $al 0] comment=("alive=" . $nowE)
}
:set cexpBusy false
"""

CEXP_BEGIN, CEXP_END = "# cardexp-begin", "# cardexp-end"
_TIME_RE = _re.compile(r"(\d+[wdhms])+")
_DUR_RE = _re.compile(r"(\d+)([wdhms])")
_UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_dur(text):
    return sum(int(n) * _UNITS[u] for n, u in _DUR_RE.findall((text or "").lower()))


def fmt_dur(sec):
    sec = int(sec)
    out = ""
    for u, v in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if sec >= v:
            out += "%d%s" % (sec // v, u)
            sec %= v
    return out or "0s"


def ros_epoch(dt):
    return calendar.timegm(dt.timetuple())


def epoch_dt(e):
    return datetime(1970, 1, 1) + timedelta(seconds=int(e))


def cexp_tokens(comment):
    m = _re.search(r"exp=(\d+)", comment or "")
    a = _re.search(r"exa=([rd])", comment or "")
    return (int(m.group(1)) if m else None), (a.group(1) if a else "r")


def cexp_clear(comment):
    return _re.sub(r"\s*exa=[rd]", "", _re.sub(r"\s*exp=\d+", "", comment or "")).strip()


def cexp_set(comment, exp, act="r"):
    return (cexp_clear(comment) + " exp=%d exa=%s" % (exp, act)).strip()


def cexp_block(validity, action):
    return ('%s\n{:global cexpUser $user; :global cexpV "%s"; :global cexpS %d; :global cexpAct "%s"; '
            '/system script run cardexp-login}\n%s') % (CEXP_BEGIN, validity, parse_dur(validity), action, CEXP_END)


def cexp_strip(onlogin):
    return _re.sub(_re.escape(CEXP_BEGIN) + r".*?" + _re.escape(CEXP_END) + r"\n?", "", onlogin or "", flags=_re.S).strip()


def cexp_parse(onlogin):
    m = _re.search(r'cexpV "([^"]*)".*?cexpAct "([^"]*)"', onlogin or "", _re.S)
    return (m.group(1), m.group(2)) if m else None


def parse_next_run(text):
    parts = (text or "").replace("T", " ").split()
    return parse_ros_dt(parts[0], parts[1]) if len(parts) >= 2 else None


def fmt_left(sec):
    if sec <= 0:
        return "انتهى"
    d, rem = divmod(int(sec), 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    return ("%dd " % d if d else "") + "%02d:%02d:%02d" % (h, m, s)


def fmt_bps(text):
    try:
        a, b = (float(x) for x in (text or "0/0").split("/"))
    except ValueError:
        return text or ""

    def one(v):
        return "%.1f Mb" % (v / 1e6) if v >= 1e6 else "%.0f Kb" % (v / 1e3) if v >= 1e3 else "%d b" % v
    return "↑%s ↓%s" % (one(a), one(b))


def router_epoch(r):
    c = (r.talk("/system/clock/print") or [{}])[0]
    dt = parse_ros_dt(c.get("date", ""), c.get("time", ""))
    return (ros_epoch(dt) if dt else None), c


class CardWatchWindow(Page):
    COLS = (("user", "الكرت", 120), ("state", "الحالة", 80), ("ip", "IP", 105), ("profile", "البروفايل", 95),
            ("left", "الوقت المتبقي (تنازلي)", 160), ("exp", "ينتهي في", 140),
            ("qlimit", "حد الـ Queue", 100), ("qrate", "السرعة الآن", 140))

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("صلاحية الكروت والانقطاع — Scheduler & Queues")
        self.geometry("1120x820")
        self.minsize(980, 680)
        self.configure(bg=App.BG)
        self.rows, self.cache = [], {}
        self.stamp = time.monotonic()
        self.alive = True
        self.profiles = []

        f = ttk.LabelFrame(self, text=" إعداد الصلاحية (العدّ التنازلي يبدأ عند أول دخول للعميل) ")
        f.pack(fill="x", padx=12, pady=(12, 4))
        self.cb_prof = ttk.Combobox(f, state="readonly")
        self.v_valid = tk.StringVar(value="1d")
        self.v_act = tk.StringVar(value="حذف الكرت عند الانتهاء")
        self.v_int = tk.StringVar(value="2")
        self.v_comp = tk.BooleanVar(value=True)
        self.v_cookie = tk.BooleanVar(value=True)

        f._rtl_done = True                          # hand-built right-to-left, spread over the full width
        for c in range(4):
            f.columnconfigure(c, weight=1, uniform="cw")

        def lab(txt, c):
            ttk.Label(f, text=txt, foreground=App.MUT, anchor="e").grid(row=0, column=3 - c, padx=10, pady=(10, 0), sticky="ew")
        lab("البروفايل", 0)
        self.cb_prof.grid(row=1, column=3, padx=10, pady=(2, 6), sticky="ew")
        lab("الصلاحية  1d  5h  1h30m", 1)
        ttk.Entry(f, textvariable=self.v_valid, justify="right").grid(row=1, column=2, padx=10, sticky="ew")
        lab("عند الانتهاء", 2)
        ttk.Combobox(f, state="readonly", textvariable=self.v_act,
                     values=("حذف الكرت عند الانتهاء", "تعطيل الكرت عند الانتهاء")).grid(row=1, column=1, padx=10, sticky="ew")
        lab("فحص المتصلين كل (ثانية)", 3)
        ttk.Spinbox(f, from_=1, to=60, textvariable=self.v_int, justify="right").grid(row=1, column=0, padx=10, sticky="ew")
        ttk.Checkbutton(f, text="تعويض وقت انقطاع الكهرباء تلقائياً (يعيد الوقت الضائع للكروت)",
                        variable=self.v_comp).grid(row=2, column=0, columnspan=4, padx=10, pady=2, sticky="e")
        ttk.Checkbutton(f, text="دخول تلقائي بالكوكي بعد الانقطاع (بدون إعادة كتابة الكرت)",
                        variable=self.v_cookie).grid(row=3, column=0, columnspan=4, padx=10, pady=2, sticky="e")
        bt = ttk.Frame(f)
        bt.grid(row=4, column=0, columnspan=4, sticky="ew", padx=10, pady=(6, 10))
        for txt, sty, cmd in (("① تثبيت السكربتات", "Accent", self.install),
                              ("② تفعيل على البروفايل", "Accent", self.apply),
                              ("③ تحسين الدخول بعد الانقطاع", "Accent", self.tune),
                              ("إلغاء التفعيل", "Danger", self.unapply),
                              ("تحديث", "Ghost", self.load_profiles)):
            ttk.Button(bt, text=txt, style=sty + ".TButton", command=cmd).pack(side="right", fill="x", expand=True, padx=4)

        self.lbl_msg = ttk.Label(self, text="", foreground=App.MUT, wraplength=1060, justify="right")
        self.lbl_msg.pack(fill="x", padx=14)

        self.ptree = ttk.Treeview(self, columns=("name", "valid", "act", "ka", "on"), show="headings", height=4)
        for k, t_, w in (("name", "البروفايل", 200), ("valid", "الصلاحية", 100), ("act", "عند الانتهاء", 110),
                         ("ka", "keepalive", 100), ("on", "الحالة", 110)):
            self.ptree.heading(k, text=t_)
            self.ptree.column(k, width=w, anchor="center")
        self.ptree.pack(fill="both", expand=True, padx=12, pady=6)

        tools = ttk.Frame(self)
        tools.pack(fill="x", padx=12)
        ttk.Button(tools, text="🩺 فحص وإصلاح كرت", style="Accent.TButton", command=lambda: CardDoctor(self.app)).pack(side="right")
        self.v_min = tk.StringVar(value="60")
        ttk.Button(tools, text="تعويض يدوي لكل الكروت الجارية", style="Ghost.TButton", command=self.compensate).pack(side="left")
        ttk.Spinbox(tools, from_=1, to=10000, textvariable=self.v_min, width=7).pack(side="left", padx=6)
        ttk.Label(tools, text="دقيقة", foreground=App.MUT).pack(side="left")
        self.v_only = tk.BooleanVar(value=True)
        ttk.Checkbutton(tools, text="المتصلون فقط", variable=self.v_only).pack(side="right", padx=14)

        mf = ttk.LabelFrame(self, text=" الكروت الجارية (من التعليق exp=) مع سرعة الـ Queue — انقر مرتين لفحص الكرت ")
        mf.pack(fill="both", expand=True, padx=12, pady=(6, 6))
        self.tree = ttk.Treeview(mf, columns=[c[0] for c in self.COLS], show="headings")
        for k, t_, w in self.COLS:
            self.tree.heading(k, text=t_)
            self.tree.column(k, width=w, anchor="center")
        self.tree.tag_configure("warn", foreground="#fbbf24")
        self.tree.tag_configure("bad", foreground="#f87171")
        self.tree.tag_configure("odd", background="#1b2538")
        self.tree.tag_configure("even", background=App.CARD)
        sb = ttk.Scrollbar(mf, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: (self.tree.selection() and CardDoctor(self.app, self.tree.selection()[0])))
        self.lbl_cnt = ttk.Label(self, text="", foreground=App.MUT)
        self.lbl_cnt.pack(fill="x", padx=14, pady=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self._close)
        self.load_profiles()
        threading.Thread(target=self._fetch_loop, daemon=True).start()
        self._tick()

    # ---------- helpers ----------
    def _close(self):
        self.alive = False
        self.destroy()

    def _msg(self, text, bad=False):
        self.lbl_msg.config(text=text, foreground=App.BAD if bad else App.OK)

    def _ros(self):
        if not self.app.ros:
            self._msg("غير متصل بالراوتر", True)
            return None
        return self.app.ros

    def _validity(self):
        v = self.v_valid.get().strip().lower().replace(" ", "")
        if not v or not _TIME_RE.fullmatch(v) or parse_dur(v) < 60:
            raise ValueError("صيغة الصلاحية غير صحيحة (الحد الأدنى دقيقة). أمثلة: 1d  5h  1h30m  45m")
        return v

    def _act(self):
        return "disable" if self.v_act.get().startswith("تعطيل") else "remove"

    # ---------- install ----------
    def _upsert_script(self, r, name, source):
        ids = r.talk("/system/script/print", {".proplist": ".id"}, {"name": name})
        if ids:
            r.talk("/system/script/set", {".id": ids[0][".id"], "source": source})
        else:
            r.talk("/system/script/add", {"name": name, "source": source, "policy": "read,write,policy,test",
                                          "comment": "Hotspot Monitor - do not delete"})

    def _upsert_sched(self, r, name, **attrs):
        ids = r.talk("/system/scheduler/print", {".proplist": ".id"}, {"name": name})
        attrs.setdefault("policy", "read,write,policy,test")
        if ids:
            r.talk("/system/scheduler/set", {".id": ids[0][".id"], **attrs})
        else:
            r.talk("/system/scheduler/add", {"name": name, **attrs})

    def _drop(self, r, path, name):
        for x in r.talk(path + "/print", {".proplist": ".id"}, {"name": name}):
            r.talk(path + "/remove", {".id": x[".id"]})

    def install(self):
        r = self._ros()
        if not r:
            return
        try:
            iv = int(self.v_int.get())
            if not 1 <= iv <= 60:
                raise ValueError("فاصل الفحص بين 1 و 60 ثانية")
            for name, src in (("cardexp-login", CEXP_LOGIN_SRC), ("cardexp-monitor", CEXP_MONITOR_SRC),
                              ("cardexp-sweep", CEXP_SWEEP_SRC)):
                self._upsert_script(r, name, src)
            self._upsert_sched(r, "cardexp-monitor", interval="%ds" % iv, **{"on-event": "/system script run cardexp-monitor",
                                                                              "comment": "Hotspot Monitor: online cards"})
            self._upsert_sched(r, "cardexp-sweep", interval="1m", **{"on-event": "/system script run cardexp-sweep",
                                                                     "comment": "Hotspot Monitor: all cards"})
            if self.v_comp.get():
                self._upsert_script(r, "cardexp-boot", CEXP_BOOT_SRC)
                self._upsert_sched(r, "cardexp-boot", **{"start-time": "startup", "on-event": "/system script run cardexp-boot",
                                                         "comment": "Hotspot Monitor: outage compensation"})
                self._upsert_sched(r, "cardexp-alive", disabled="yes", comment="alive=0",
                                   **{"on-event": ":nothing", "interval": "1d"})
            else:
                self._drop(r, "/system/scheduler", "cardexp-boot")
                self._drop(r, "/system/scheduler", "cardexp-alive")
                self._drop(r, "/system/script", "cardexp-boot")
            moved = self._migrate_legacy(r)
            self._msg("تم التثبيت: cardexp-login / cardexp-monitor (كل %d ث) / cardexp-sweep (كل دقيقة)%s%s." % (
                iv, " / cardexp-boot (تعويض الانقطاع)" if self.v_comp.get() else "",
                (" — نُقل %d كرت من النظام القديم" % moved) if moved else ""))
            self.app._log("تثبيت سكربتات صلاحية الكروت (v2)", "in")
        except Exception as e:  # noqa: BLE001
            self._msg("فشل التثبيت: %s" % e, True)

    def _migrate_legacy(self, r):
        """Old version used one scheduler per card (cexp-<user>). Convert them to comment-based expiry."""
        moved = 0
        for s in r.talk("/system/scheduler/print", {".proplist": ".id,name,next-run"}):
            n = s.get("name", "")
            if not n.startswith("cexp-"):
                continue
            nr = parse_next_run(s.get("next-run", ""))
            users = r.talk("/ip/hotspot/user/print", {".proplist": ".id,comment"}, {"name": n[5:]})
            if nr and users and ros_epoch(nr) > CLOCK_OK and cexp_tokens(users[0].get("comment", ""))[0] is None:
                r.talk("/ip/hotspot/user/set", {".id": users[0][".id"],
                                                "comment": cexp_set(users[0].get("comment", ""), ros_epoch(nr), "d" if self._act() == "disable" else "r")})
                moved += 1
            r.talk("/system/scheduler/remove", {".id": s[".id"]})
        return moved

    # ---------- profiles ----------
    def _targets(self):
        sel = self.cb_prof.get()
        return list(self.profiles) if sel == "* كل البروفايلات" else [p for p in self.profiles if p.get("name") == sel]

    def apply(self):
        r = self._ros()
        if not r:
            return
        try:
            v = self._validity()
            if not r.talk("/system/script/print", {".proplist": ".id"}, {"name": "cardexp-login"}):
                raise ValueError("ثبّت السكربتات أولاً (الزر ①)")
            targets = self._targets()
            if not targets:
                raise ValueError("اختر بروفايلاً")
            if len(targets) > 1 and not messagebox.askyesno("تأكيد", "تفعيل الصلاحية %s على %d بروفايل؟" % (v, len(targets)), parent=self):
                return
            for p in targets:
                new = (cexp_strip(p.get("on-login", "")) + "\n" + cexp_block(v, self._act())).strip()
                r.talk("/ip/hotspot/user/profile/set", {".id": p[".id"], "on-login": new})
            self._msg("تم التفعيل على %d بروفايل — أي كرت يدخل لأول مرة يبدأ عدّه التنازلي (%s)." % (len(targets), v))
        except Exception as e:  # noqa: BLE001
            self._msg("فشل: %s" % e, True)
        self.load_profiles()

    def unapply(self):
        r = self._ros()
        if not r:
            return
        try:
            targets = [p for p in self._targets() if CEXP_BEGIN in (p.get("on-login") or "")]
            for p in targets:
                r.talk("/ip/hotspot/user/profile/set", {".id": p[".id"], "on-login": cexp_strip(p.get("on-login", ""))})
            self._msg("تم إلغاء التفعيل من %d بروفايل (الكروت التي بدأ عدّها تكمل)." % len(targets))
        except Exception as e:  # noqa: BLE001
            self._msg("فشل: %s" % e, True)
        self.load_profiles()

    def tune(self):
        """Fix 'card will not log in again' causes: stale sessions (keepalive) + cookie auto re-login."""
        r = self._ros()
        if not r:
            return
        try:
            targets = self._targets()
            if not targets:
                raise ValueError("اختر بروفايلاً")
            if not messagebox.askyesno("تأكيد", "ضبط keepalive-timeout=1m على %d بروفايل%s؟\n"
                                       "(يُنهي الجلسة العالقة بعد دقيقة من غياب الجهاز بدل الانتظار الطويل)" % (
                                           len(targets), " وتفعيل الكوكي على سيرفر الهوتسبوت" if self.v_cookie.get() else ""), parent=self):
                return
            for p in targets:
                r.talk("/ip/hotspot/user/profile/set", {".id": p[".id"], "keepalive-timeout": "1m"})
            if self.v_cookie.get():
                for sp in r.talk("/ip/hotspot/profile/print", {".proplist": ".id,login-by"}):
                    lb = [x for x in (sp.get("login-by", "") or "").split(",") if x]
                    attrs = {"http-cookie-lifetime": "1d"}
                    if "cookie" not in lb and any(x.startswith("http") for x in lb):
                        attrs["login-by"] = ",".join(lb + ["cookie"])
                    r.talk("/ip/hotspot/profile/set", {".id": sp[".id"], **attrs})
            self._msg("تم: keepalive=1m%s." % (" + الدخول التلقائي بالكوكي لمدة يوم" if self.v_cookie.get() else ""))
        except Exception as e:  # noqa: BLE001
            self._msg("فشل: %s" % e, True)
        self.load_profiles()

    def load_profiles(self):
        r = self.app.ros
        if not r:
            return
        try:
            self.profiles = r.talk("/ip/hotspot/user/profile/print", {".proplist": ".id,name,on-login,keepalive-timeout"})
        except Exception as e:  # noqa: BLE001
            self._msg("خطأ: %s" % e, True)
            return
        names = ["* كل البروفايلات"] + [p.get("name", "") for p in self.profiles]
        self.cb_prof["values"] = names
        if self.cb_prof.get() not in names:
            self.cb_prof.set(names[1] if len(names) > 1 else names[0])
        self.ptree.delete(*self.ptree.get_children())
        for p in self.profiles:
            info = cexp_parse(p.get("on-login", ""))
            self.ptree.insert("", "end", values=(p.get("name", ""), info[0] if info else "—",
                              ("تعطيل" if info[1] == "disable" else "حذف") if info else "—",
                              p.get("keepalive-timeout", ""), "✔ مفعّل" if info else "غير مفعّل"))

    def compensate(self):
        r = self._ros()
        if not r:
            return
        try:
            mins = int(self.v_min.get())
            now_e, _ = router_epoch(r)
            if not now_e or now_e < CLOCK_OK:
                raise ValueError("ساعة الراوتر غير مضبوطة، اضبطها أولاً")
            users = [u for u in r.talk("/ip/hotspot/user/print", {".proplist": ".id,name,comment"}, {"disabled": "no"})
                     if cexp_tokens(u.get("comment", ""))[0]]
            users = [u for u in users if cexp_tokens(u["comment"])[0] > now_e - mins * 60]
            if not users or not messagebox.askyesno("تأكيد", "إضافة %d دقيقة إلى %d كرت؟" % (mins, len(users)), parent=self):
                return
            for u in users:
                e, a = cexp_tokens(u["comment"])
                r.talk("/ip/hotspot/user/set", {".id": u[".id"], "comment": cexp_set(u["comment"], e + mins * 60, a)})
            self._msg("تمت إضافة %d دقيقة إلى %d كرت." % (mins, len(users)))
            self.app._log("تعويض يدوي %d دقيقة لـ %d كرت" % (mins, len(users)), "in")
        except Exception as e:  # noqa: BLE001
            self._msg("فشل: %s" % e, True)

    # ---------- live monitor ----------
    def _fetch_loop(self):
        n = 0
        while self.alive:
            r = self.app.ros
            if r:
                try:
                    now_e, _c = router_epoch(r)
                    if n % 5 == 0:
                        self.cache = {u.get("name"): (u.get("profile", ""), u.get("comment", ""), u.get("disabled", "false"))
                                      for u in r.talk("/ip/hotspot/user/print", {".proplist": "name,profile,comment,disabled"})}
                    active = r.talk("/ip/hotspot/active/print", {".proplist": "user,address"})
                    queues = r.talk("/queue/simple/print", {".proplist": "name,target,max-limit,rate"})
                    ip_of = {a.get("user"): a.get("address", "") for a in active}
                    qmap = {}
                    for q in queues:
                        for tgt in (q.get("target", "") or "").split(","):
                            qmap[tgt.split("/")[0]] = q
                    rows = []
                    for name, (prof, cm, dis) in self.cache.items():
                        e, _a = cexp_tokens(cm)
                        if e is None:
                            continue
                        ip = ip_of.get(name, "")
                        q = qmap.get(ip, {}) if ip else {}
                        rows.append({"user": name, "ip": ip, "profile": prof, "left": (e - now_e) if now_e else None,
                                     "exp": epoch_dt(e).strftime("%Y-%m-%d %H:%M:%S"), "dis": dis == "true",
                                     "qlimit": q.get("max-limit", ""), "qrate": fmt_bps(q.get("rate", "")) if q else ""})
                    self.rows, self.stamp = rows, time.monotonic()
                except Exception:  # noqa: BLE001
                    pass
            n += 1
            for _ in range(20):
                if not self.alive:
                    return
                time.sleep(0.1)

    def _tick(self):
        if not self.alive:
            return
        el = time.monotonic() - self.stamp
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        rows = [x for x in self.rows if (x["ip"] or not self.v_only.get())]
        rows.sort(key=lambda x: (0 if x["ip"] else 1, x["left"] if x["left"] is not None else 1e12))
        for n, x in enumerate(rows[:400]):
            left = None if x["left"] is None else x["left"] - el
            tag = "bad" if left is not None and left <= 60 else "warn" if left is not None and left <= 600 else ("odd" if n % 2 else "even")
            state = "معطّل" if x["dis"] else ("متصل" if x["ip"] else "غير متصل")
            self.tree.insert("", "end", iid=x["user"], tags=(tag,), values=(
                x["user"], state, x["ip"], x["profile"], fmt_left(left) if left is not None else "؟",
                x["exp"], x["qlimit"], x["qrate"]))
        for iid in sel:
            if self.tree.exists(iid):
                self.tree.selection_add(iid)
        self.lbl_cnt.config(text="كروت بعدّ تنازلي: %d (عرض %d)  |  أحمر < دقيقة · أصفر < 10 دقائق  |  دقة العدّ: ثانية" % (
            len(self.rows), min(len(rows), 400)))
        self.after(1000, self._tick)


class CardDoctor(Page):
    """Why can't this card log in? Diagnose and fix (stale session, disabled, limits, expiry, MAC lock)."""

    def __init__(self, app, user=""):
        super().__init__(app)
        self.app = app
        self.title("فحص وإصلاح كرت")
        self.geometry("760x640")
        self.configure(bg=App.BG)
        self.uid = None
        self.u = {}
        self.sessions = []
        top = ttk.Frame(self)
        top.pack(fill="x", padx=14, pady=12)
        self.v_user = tk.StringVar(value=user)
        ttk.Button(top, text="🔍 فحص", style="Accent.TButton", command=self.check).pack(side="left")
        e = ttk.Entry(top, textvariable=self.v_user, width=30)
        e.pack(side="right", padx=6)
        e.bind("<Return>", lambda _e: self.check())
        ttk.Label(top, text="اسم الكرت (اليوزر):").pack(side="right")
        self.out = tk.Text(self, height=17, state="disabled", wrap="word", bg="#0b1220", fg=App.TXT, relief="flat",
                           padx=12, pady=10, font=(UIF, 14))
        for tag, col in (("bad", "#f87171"), ("warn", "#fbbf24"), ("ok", "#4ade80"), ("info", App.MUT), ("h", App.ACC)):
            self.out.tag_configure(tag, foreground=col)
        self.out.pack(fill="both", expand=True, padx=14)
        self.out.tag_configure("rtl", justify="right")

        box = ttk.LabelFrame(self, text=" إصلاحات ")
        box.pack(fill="x", padx=14, pady=10)
        self.v_min = tk.StringVar(value="60")
        r1 = ttk.Frame(box)
        r1.pack(fill="x", padx=8, pady=6)
        for txt, cmd in (("طرد الجلسات العالقة", self.kick), ("تفعيل الكرت", self.enable), ("تصفير العدادات", self.reset),
                         ("فك ربط MAC", self.unbind), ("إعادة العدّ من جديد", self.clear_exp)):
            ttk.Button(r1, text=txt, style="Ghost.TButton", command=cmd).pack(side="right", padx=3)
        r2 = ttk.Frame(box)
        r2.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(r2, text="+ وقت استخدام", style="Accent.TButton", command=self.add_uptime).pack(side="right", padx=3)
        ttk.Button(r2, text="+ تمديد الصلاحية", style="Accent.TButton", command=self.add_exp).pack(side="right", padx=3)
        ttk.Label(r2, text="دقيقة", foreground=App.MUT).pack(side="right")
        ttk.Spinbox(r2, from_=1, to=100000, textvariable=self.v_min, width=8).pack(side="right", padx=4)
        ttk.Label(r2, text="المقدار:", foreground=App.MUT).pack(side="right")
        if user:
            self.after(200, self.check)

    def _w(self, text, tag="info"):
        self.out.config(state="normal")
        self.out.insert("end", text + "\n", (tag, "rtl"))
        self.out.config(state="disabled")

    def _ros(self):
        if not self.app.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً", parent=self)
        return self.app.ros

    def check(self):
        r = self._ros()
        name = self.v_user.get().strip()
        if not r or not name:
            return
        self.out.config(state="normal")
        self.out.delete("1.0", "end")
        self.out.config(state="disabled")
        self.uid, self.u, self.sessions = None, {}, []
        try:
            users = r.talk("/ip/hotspot/user/print", {}, {"name": name})
            now_e, clock = router_epoch(r)
            if now_e is not None and now_e < CLOCK_OK:
                self._w("⚠ ساعة الراوتر غير مضبوطة (%s %s) — غالباً بسبب انقطاع الكهرباء. اضبطها من «🕒 ضبط الوقت» وفعّل NTP." % (
                    clock.get("date", ""), clock.get("time", "")), "warn")
            if not users:
                self._w("✘ الكرت «%s» غير موجود في الراوتر." % name, "bad")
                self._w("الأسباب المحتملة: انتهت صلاحيته وحُذف تلقائياً، أو حُذف يدوياً، أو أُضيف باسم مختلف.", "info")
                return
            u = self.u = users[0]
            self.uid = u[".id"]
            self._w("الكرت: %s   |   البروفايل: %s" % (u.get("name"), u.get("profile")), "h")
            problems = 0
            if u.get("disabled") == "true":
                problems += 1
                self._w("✘ الكرت معطّل (disabled) ← زر «تفعيل الكرت».", "bad")
            lu, up = parse_dur(u.get("limit-uptime", "")), parse_dur(u.get("uptime", ""))
            if lu:
                self._w("وقت الاستخدام: %s من %s" % (u.get("uptime", "0s"), u.get("limit-uptime")), "info")
                if up >= lu:
                    problems += 1
                    self._w("✘ استُهلك وقت الاستخدام كاملاً ← «+ وقت استخدام» أو «تصفير العدادات».", "bad")
            lb = int(u.get("limit-bytes-total", "0") or 0)
            used = int(u.get("bytes-in", "0") or 0) + int(u.get("bytes-out", "0") or 0)
            if lb:
                self._w("الحجم المستخدم: %s من %s" % (fmt_bytes(used), fmt_bytes(lb)), "info")
                if used >= lb:
                    problems += 1
                    self._w("✘ استُهلك الحجم كاملاً ← «تصفير العدادات».", "bad")
            e, _a = cexp_tokens(u.get("comment", ""))
            if e:
                left = e - now_e if now_e else None
                self._w("الصلاحية الزمنية تنتهي: %s%s" % (epoch_dt(e).strftime("%Y-%m-%d %H:%M:%S"),
                        ("  (متبقي %s)" % fmt_left(left)) if left is not None else ""), "info")
                if left is not None and left <= 0:
                    problems += 1
                    self._w("✘ انتهت الصلاحية الزمنية ← «+ تمديد الصلاحية».", "bad")
            else:
                self._w("لا يوجد عدّ تنازلي لهذا الكرت (لم يدخل بعد أو البروفايل غير مفعّل).", "info")
            self.sessions = r.talk("/ip/hotspot/active/print", {}, {"user": name})
            prof = (r.talk("/ip/hotspot/user/profile/print", {".proplist": "shared-users,keepalive-timeout"}, {"name": u.get("profile", "")}) or [{}])[0]
            shared = int(prof.get("shared-users", "1") or 1)
            if self.sessions:
                s = self.sessions[0]
                self._w("جلسات نشطة: %d (المسموح %d) — IP %s، خمول %s" % (
                    len(self.sessions), shared, s.get("address", ""), s.get("idle-time", "")), "info")
                if len(self.sessions) >= shared:
                    problems += 1
                    self._w("✘ الكرت مشغول بجلسة قد تكون عالقة (انقطع الجهاز دون خروج) ← «طرد الجلسات العالقة».", "bad")
                    self._w("حل دائم: زر «③ تحسين الدخول بعد الانقطاع» (keepalive-timeout=1m).", "warn")
            if u.get("mac-address") and u.get("mac-address") != "00:00:00:00:00:00":
                problems += 1
                self._w("⚠ الكرت مربوط بجهاز MAC %s — لن يعمل على جهاز آخر ← «فك ربط MAC».  (keepalive: %s)" % (
                    u.get("mac-address"), prof.get("keepalive-timeout", "")), "warn")
            if not problems:
                self._w("✔ لا توجد مشكلة ظاهرة في الكرت نفسه. تأكد أن العميل يستخدم اليوزر/الباسوورد الصحيحين وأن الجهاز مسجّل في الهوتسبوت.", "ok")
        except Exception as ex:  # noqa: BLE001
            self._w("خطأ: %s" % ex, "bad")

    def _do(self, fn, ok):
        r = self._ros()
        if not r or not self.uid:
            messagebox.showinfo("افحص أولاً", "اكتب اسم الكرت واضغط فحص", parent=self)
            return
        try:
            fn(r)
            self.app._log("%s: %s" % (ok, self.u.get("name")), "in")
        except Exception as ex:  # noqa: BLE001
            messagebox.showerror("فشل", str(ex), parent=self)
        self.check()

    def kick(self):
        self._do(lambda r: [r.talk("/ip/hotspot/active/remove", {".id": s[".id"]}) for s in self.sessions], "طرد الجلسات")

    def enable(self):
        self._do(lambda r: r.talk("/ip/hotspot/user/set", {".id": self.uid, "disabled": "no"}), "تفعيل كرت")

    def reset(self):
        self._do(lambda r: r.talk("/ip/hotspot/user/reset-counters", {"numbers": self.uid}), "تصفير عدادات")

    def unbind(self):
        self._do(lambda r: r.talk("/ip/hotspot/user/unset", {".id": self.uid, "value-name": "mac-address"}), "فك ربط MAC")

    def clear_exp(self):
        self._do(lambda r: r.talk("/ip/hotspot/user/set", {".id": self.uid, "comment": cexp_clear(self.u.get("comment", ""))}),
                 "إعادة العدّ (يبدأ من الدخول القادم)")

    def _mins(self):
        try:
            m = int(self.v_min.get())
            if m > 0:
                return m
        except ValueError:
            pass
        raise ValueError("اكتب عدد دقائق صحيحاً")

    def add_uptime(self):
        def fn(r):
            m = self._mins()
            r.talk("/ip/hotspot/user/set", {".id": self.uid, "limit-uptime": fmt_dur(parse_dur(self.u.get("limit-uptime", "")) + m * 60)})
        self._do(fn, "إضافة وقت استخدام")

    def add_exp(self):
        def fn(r):
            m = self._mins()
            now_e, _ = router_epoch(r)
            e, a = cexp_tokens(self.u.get("comment", ""))
            if not now_e or now_e < CLOCK_OK:
                raise ValueError("ساعة الراوتر غير مضبوطة")
            base = max(e or 0, now_e)
            r.talk("/ip/hotspot/user/set", {".id": self.uid, "comment": cexp_set(self.u.get("comment", ""), base + m * 60, a)})
        self._do(fn, "تمديد الصلاحية")


# ------------------------------------------------------------------
# VPN: auto-connect before reaching the router + server wizards (WireGuard / L2TP-IPsec)
# ------------------------------------------------------------------
import ipaddress
import subprocess

import wgkeys

VPN_TYPES = ("VPN النظام (ويندوز rasdial / ماك scutil)", "WireGuard (ملف .conf)", "OpenVPN (ملف .ovpn)", "أمر مخصص")
VPN_DEFAULT = {"type": 0, "name": "", "file": "", "user": "", "pass": "", "up": "", "down": "",
               "auto": False, "auto_off": False, "wait": 30, "save_pass": False}
_HOST_RE = _re.compile(r"^[A-Za-z0-9.\-]+(:\d{1,5})?$")
_NAME_RE = _re.compile(r"^[A-Za-z0-9_\-]{1,32}$")


def tcp_reachable(host, port, timeout=3.0):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def vpn_cmd(v, action):
    """Return (command, use_shell) for connecting ('up') or disconnecting ('down') the VPN."""
    t, up, nt = int(v.get("type", 0)), action == "up", os.name == "nt"
    if t == 3:
        cmd = (v.get("up") if up else v.get("down")) or ""
        if not cmd.strip():
            raise ValueError("اكتب الأمر المخصص")
        return cmd.strip(), True
    if t == 0:
        name = (v.get("name") or "").strip()
        if not name:
            raise ValueError("اكتب اسم اتصال VPN في ويندوز")
        if not nt:      # macOS: a VPN service configured in System Settings -> VPN
            a = ["scutil", "--nc", "start" if up else "stop", name]
            if up and v.get("user"):
                a += ["--user", v["user"], "--password", v.get("pass", "")]
            return a, False
        a = ["rasdial", name]
        if up and v.get("user"):
            a += [v["user"], v.get("pass", "")]
        if not up:
            a.append("/disconnect")
        return a, False
    path = (v.get("file") or "").strip()
    if not path:
        raise ValueError("اختر ملف الإعداد")
    base = os.path.splitext(os.path.basename(path))[0]
    if t == 1:
        if nt:
            return (["wireguard", "/installtunnelservice", path] if up else ["wireguard", "/uninstalltunnelservice", base]), False
        return ["wg-quick", "up" if up else "down", path], False
    if up:
        return (["openvpn", "--config", path] if nt else ["openvpn", "--config", path, "--daemon"]), False
    return (["taskkill", "/IM", "openvpn.exe", "/F"] if nt else ["pkill", "-f", "openvpn --config " + path]), False


def run_vpn(v, action):
    """Run connect/disconnect. Returns (ok, output)."""
    try:
        cmd, shell = vpn_cmd(v, action)
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
        if int(v.get("type", 0)) == 2 and action == "up":
            subprocess.Popen(cmd, shell=shell, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
            return True, "تم تشغيل OpenVPN"
        r = subprocess.run(cmd, shell=shell, capture_output=True, text=True, timeout=90, **kw)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        return r.returncode == 0, out or ("تم" if r.returncode == 0 else "رمز الخروج %d" % r.returncode)
    except FileNotFoundError as e:
        return False, "الأمر غير موجود على هذا الجهاز: %s" % e
    except (ValueError, subprocess.TimeoutExpired, OSError) as e:
        return False, str(e)


def vpn_ensure(cfg):
    """Make sure the router is reachable; start the VPN if needed. Returns (ok, message)."""
    host, port, v = cfg["host"], cfg["port"], cfg.get("vpn", {})
    if tcp_reachable(host, port, 2.5):
        return True, "الراوتر متاح (%s:%s)" % (host, port)
    if not v.get("auto"):
        return False, "الراوتر غير متاح"
    ok, out = run_vpn(v, "up")
    end = time.time() + max(5, int(v.get("wait", 30) or 30))
    while time.time() < end:
        if tcp_reachable(host, port, 2.5):
            return True, "تم الاتصال عبر VPN ثم الوصول للراوتر"
        time.sleep(1.5)
    return False, "تعذر الوصول للراوتر عبر VPN. %s" % (out[:150] if not ok else "")


def _ensure_rule(r, comment, attrs):
    if r.talk("/ip/firewall/filter/print", {".proplist": ".id"}, {"comment": comment}):
        return "القاعدة %s موجودة" % comment
    for extra in ({"place-before": "0"}, {}):
        try:
            r.talk("/ip/firewall/filter/add", {**attrs, "comment": comment, **extra})
            return "أُضيفت قاعدة جدار الحماية %s%s" % (comment, " (في أول القائمة)" if extra else "")
        except RouterOSError:
            continue
    return "تعذرت إضافة قاعدة %s — أضفها يدوياً" % comment


def wg_setup(r, p):
    ver = (r.talk("/system/resource/print", {".proplist": "version"}) or [{}])[0].get("version", "")
    if ver[:1].isdigit() and int(ver.split(".")[0]) < 7:
        raise ValueError("WireGuard يحتاج RouterOS 7 أو أحدث (إصدار الراوتر %s). استخدم L2TP/IPsec." % ver)
    ifn, port = p["ifname"], int(p["port"])
    net = ipaddress.ip_network(p["net"], strict=False)
    router_ip = net.network_address + 1
    rows = r.talk("/interface/wireguard/print", {".proplist": ".id,name,public-key"}, {"name": ifn})
    if not rows:
        r.talk("/interface/wireguard/add", {"name": ifn, "listen-port": str(port), "comment": "Hotspot Monitor"})
        rows = r.talk("/interface/wireguard/print", {".proplist": ".id,name,public-key"}, {"name": ifn})
    server_pub = rows[0].get("public-key", "")
    if not server_pub:
        raise ValueError("لم أستطع قراءة المفتاح العام للواجهة")
    notes = []
    if not r.talk("/ip/address/print", {".proplist": ".id"}, {"interface": ifn}):
        r.talk("/ip/address/add", {"address": "%s/%d" % (router_ip, net.prefixlen), "interface": ifn})
        notes.append("أُضيف عنوان الراوتر %s/%d" % (router_ip, net.prefixlen))
    notes.append(_ensure_rule(r, "HSM-WG-udp", {"chain": "input", "action": "accept", "protocol": "udp", "dst-port": str(port)}))
    notes.append(_ensure_rule(r, "HSM-WG-in", {"chain": "input", "action": "accept", "in-interface": ifn}))
    used = set()
    for x in r.talk("/interface/wireguard/peers/print", {".proplist": "allowed-address"}):
        for a in (x.get("allowed-address") or "").split(","):
            used.add(a.split("/")[0].strip())
    cip = next((h for h in net.hosts() if h != router_ip and str(h) not in used), None)
    if cip is None:
        raise ValueError("لا توجد عناوين فارغة في شبكة النفق")
    priv, pub = wgkeys.gen_keypair()
    psk = wgkeys.gen_psk() if p.get("psk") else ""
    attrs = {"interface": ifn, "public-key": pub, "allowed-address": "%s/32" % cip, "comment": p["name"]}
    if psk:
        attrs["preshared-key"] = psk
    r.talk("/interface/wireguard/peers/add", attrs)
    ep = p["endpoint"] if ":" in p["endpoint"] else "%s:%d" % (p["endpoint"], port)
    allowed = "%s/32" % router_ip if p["scope"] == 0 else str(net)
    conf = wgkeys.client_config(priv, "%s/32" % cip, server_pub, ep, allowed, psk)
    return {"config": conf, "router_ip": str(router_ip), "client_ip": str(cip), "notes": notes}


def l2tp_setup(r, p):
    r.talk("/interface/l2tp-server/server/set", {"enabled": "yes", "use-ipsec": "yes", "ipsec-secret": p["psk"],
                                                 "default-profile": "default-encryption"})
    attrs = {"password": p["pass"], "service": "l2tp", "profile": "default-encryption",
             "local-address": p["local"], "remote-address": p["remote"]}
    sec = r.talk("/ppp/secret/print", {".proplist": ".id"}, {"name": p["user"]})
    if sec:
        r.talk("/ppp/secret/set", {".id": sec[0][".id"], **attrs})
    else:
        r.talk("/ppp/secret/add", {"name": p["user"], **attrs})
    return [_ensure_rule(r, "HSM-L2TP-udp", {"chain": "input", "action": "accept", "protocol": "udp", "dst-port": "500,1701,4500"}),
            _ensure_rule(r, "HSM-L2TP-esp", {"chain": "input", "action": "accept", "protocol": "ipsec-esp"})]


def _rand(n=12):
    a = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(a) for _ in range(n))


# ------------------------------------------------------------------
# Full hotspot report (in-app page + HTML/PDF/CSV export)
# ------------------------------------------------------------------
def collect_report(r):
    """Read everything useful about the hotspot from the router and return a report dict."""
    def safe(cmd, attrs=None, queries=None):
        try:
            return r.talk(cmd, attrs, queries)
        except RouterOSError:
            return []

    now_e, _clock = router_epoch(r)
    res = (safe("/system/resource/print") or [{}])[0]
    ident = (safe("/system/identity/print") or [{}])[0].get("name", "")
    raw = r.talk("/ip/hotspot/user/print", {".proplist": "name,profile,uptime,bytes-in,bytes-out,limit-uptime,"
                                                        "limit-bytes-total,disabled,comment"})
    active_raw = safe("/ip/hotspot/active/print", {".proplist": "user,address,mac-address,uptime,bytes-in,bytes-out,"
                                                                "login-by,server,session-time-left,idle-time"})
    online = {a.get("user") for a in active_raw}
    clock_ok = bool(now_e and now_e >= CLOCK_OK)
    users, profs, batches = [], {}, {}
    st_count = {"جديد": 0, "مستخدم": 0, "مستهلك": 0, "منتهي": 0, "معطّل": 0}
    total_in = total_out = total_up = expiring = 0
    for u in raw:
        up, bi, bo = parse_dur(u.get("uptime", "")), int(u.get("bytes-in", "0") or 0), int(u.get("bytes-out", "0") or 0)
        lu, lb = parse_dur(u.get("limit-uptime", "")), int(u.get("limit-bytes-total", "0") or 0)
        exp, _a = cexp_tokens(u.get("comment", ""))
        batch = cexp_clear(u.get("comment", "")) or "—"
        if u.get("disabled") == "true":
            state = "معطّل"
        elif exp and clock_ok and exp <= now_e:
            state = "منتهي"
        elif (lu and up >= lu) or (lb and bi + bo >= lb):
            state = "مستهلك"
        elif up > 0 or bi + bo > 0:
            state = "مستخدم"
        else:
            state = "جديد"
        if exp and clock_ok and now_e < exp <= now_e + 86400 and state != "معطّل":
            expiring += 1
        st_count[state] += 1
        total_in, total_out, total_up = total_in + bi, total_out + bo, total_up + up
        name, prof = u.get("name", ""), u.get("profile", "")
        users.append({"user": name, "profile": prof, "uptime": up, "limit_uptime": lu, "bin": bi, "bout": bo,
                      "limit_bytes": lb, "state": state, "batch": batch, "online": name in online,
                      "exp": epoch_dt(exp).strftime("%Y-%m-%d %H:%M") if exp else ""})
        for key, table in ((prof, profs), (batch, batches)):
            e = table.setdefault(key, {"total": 0, "used": 0, "new": 0, "consumed": 0, "online": 0, "bytes": 0})
            e["total"] += 1
            e["bytes"] += bi + bo
            e["online"] += name in online
            e["new" if state == "جديد" else "consumed" if state in ("مستهلك", "منتهي") else "used"] += 1
    prof_of = {x["user"]: x["profile"] for x in users}
    active = [{"user": a.get("user", ""), "ip": a.get("address", ""), "mac": a.get("mac-address", ""),
               "uptime": a.get("uptime", ""), "left": a.get("session-time-left", ""), "bin": int(a.get("bytes-in", "0") or 0),
               "bout": int(a.get("bytes-out", "0") or 0), "login": a.get("login-by", ""), "profile": prof_of.get(a.get("user"), "")}
              for a in active_raw]
    hosts = safe("/ip/hotspot/host/print", {".proplist": "authorized,bypassed"})
    logs = []
    for x in safe("/log/print", {".proplist": "time,topics,message"}):
        if "hotspot" in (x.get("topics") or ""):
            logs.append((x.get("time", ""), x.get("topics", ""), x.get("message", "")))
    return {
        "generated": datetime.now(), "identity": ident, "version": res.get("version", ""), "board": res.get("board-name", ""),
        "uptime": res.get("uptime", ""), "cpu": res.get("cpu-load", ""),
        "mem_used": int(res.get("total-memory", "0") or 0) - int(res.get("free-memory", "0") or 0),
        "mem_total": int(res.get("total-memory", "0") or 0), "clock_ok": clock_ok,
        "users": users, "states": st_count, "profiles": profs, "batches": batches, "active": active,
        "total_in": total_in, "total_out": total_out, "total_up": total_up, "expiring": expiring,
        "hosts": len(hosts), "hosts_auth": sum(1 for h in hosts if h.get("authorized") == "true"),
        "hosts_bypass": sum(1 for h in hosts if h.get("bypassed") == "true"),
        "servers": safe("/ip/hotspot/print", {".proplist": "name,interface,address-pool,profile,disabled"}),
        "sprofiles": safe("/ip/hotspot/profile/print", {".proplist": "name,hotspot-address,dns-name,login-by"}),
        "walled": len(safe("/ip/hotspot/walled-garden/print", {".proplist": ".id"})),
        "bindings": len(safe("/ip/hotspot/ip-binding/print", {".proplist": ".id"})),
        "cookies": len(safe("/ip/hotspot/cookie/print", {".proplist": ".id"})),
        "logs": logs[-200:],
    }


def report_html(d):
    """Printable HTML report (also used for PDF)."""
    e = _html.escape

    def tbl(head, rows, cls=""):
        h = "".join("<th>%s</th>" % e(x) for x in head)
        b = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % e(str(c)) for c in r) for r in rows)
        return '<table class="%s"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>' % (cls, h, b or '<tr><td colspan="%d" class=mut>لا توجد بيانات</td></tr>' % len(head))

    total = max(1, len(d["users"]))
    colors = {"جديد": "#38bdf8", "مستخدم": "#22c55e", "مستهلك": "#f59e0b", "منتهي": "#ef4444", "معطّل": "#94a3b8"}
    bars = "".join('<div class=bar><span class=bl>%s</span><div class=bt><div style="width:%.1f%%;background:%s"></div></div><b>%d</b></div>' % (
        e(k), 100.0 * v / total, colors[k], v) for k, v in d["states"].items())
    kpis = (("المستخدمون", len(d["users"]), "#a78bfa"), ("المتصلون الآن", len(d["active"]), "#38bdf8"),
            ("كروت جديدة", d["states"]["جديد"], "#38bdf8"), ("كروت مستخدمة", d["states"]["مستخدم"], "#22c55e"),
            ("مستهلكة", d["states"]["مستهلك"], "#f59e0b"), ("منتهية", d["states"]["منتهي"], "#ef4444"),
            ("معطّلة", d["states"]["معطّل"], "#94a3b8"), ("تنتهي خلال 24 ساعة", d["expiring"], "#f472b6"),
            ("الأجهزة (Hosts)", d["hosts"], "#2dd4bf"), ("إجمالي التحميل", fmt_bytes(d["total_in"]), "#22c55e"),
            ("إجمالي الرفع", fmt_bytes(d["total_out"]), "#f59e0b"), ("إجمالي وقت الاتصال", fmt_dur(d["total_up"]), "#a78bfa"))
    cards = "".join('<div class=k style="border-top:3px solid %s"><small>%s</small><b>%s</b></div>' % (c, e(t), e(str(v))) for t, v, c in kpis)
    by_prof = [(k, v["total"], v["new"], v["used"], v["consumed"], v["online"], fmt_bytes(v["bytes"]))
               for k, v in sorted(d["profiles"].items(), key=lambda x: -x[1]["total"])]
    by_batch = [(k, v["total"], v["new"], v["used"], v["consumed"], fmt_bytes(v["bytes"]))
                for k, v in sorted(d["batches"].items(), key=lambda x: -x[1]["total"])[:60]]
    top_data = [(i + 1, x["user"], x["profile"], fmt_bytes(x["bin"]), fmt_bytes(x["bout"]), fmt_bytes(x["bin"] + x["bout"]), fmt_dur(x["uptime"]))
                for i, x in enumerate(sorted(d["users"], key=lambda x: -(x["bin"] + x["bout"]))[:10]) if x["bin"] + x["bout"]]
    top_time = [(i + 1, x["user"], x["profile"], fmt_dur(x["uptime"]), fmt_bytes(x["bin"] + x["bout"]))
                for i, x in enumerate(sorted(d["users"], key=lambda x: -x["uptime"])[:10]) if x["uptime"]]
    act = [(a["user"], a["ip"], a["mac"], a["profile"], a["uptime"], a["left"], fmt_bytes(a["bin"]), fmt_bytes(a["bout"]))
           for a in d["active"][:300]]
    srv = [(s.get("name", ""), s.get("interface", ""), s.get("address-pool", ""), s.get("profile", ""),
            "معطّل" if s.get("disabled") == "true" else "يعمل") for s in d["servers"]]
    sp = [(s.get("name", ""), s.get("hotspot-address", ""), s.get("dns-name", ""), s.get("login-by", "")) for s in d["sprofiles"]]
    logs = [(t, tp, m) for t, tp, m in d["logs"][-120:]]
    css = """@page{size:A4;margin:10mm}
*{-webkit-print-color-adjust:exact;print-color-adjust:exact;box-sizing:border-box}
body{font-family:Tahoma,Segoe UI,Arial,sans-serif;color:#0f172a;margin:0;font-size:12px}
h1{margin:0;font-size:22px}h2{font-size:15px;margin:20px 0 8px;padding-bottom:4px;border-bottom:2px solid #0369a1;color:#0369a1}
.head{display:flex;justify-content:space-between;align-items:flex-end;border-bottom:3px solid #0369a1;padding-bottom:8px}
.mut{color:#64748b;text-align:center}.sub{color:#475569;font-size:11px}
.kg{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.k{background:#f1f5f9;border-radius:6px;padding:8px;text-align:center}.k small{display:block;color:#475569}.k b{font-size:18px;direction:ltr;unicode-bidi:isolate}
.bar{display:flex;align-items:center;gap:8px;margin:4px 0}.bl{width:90px}.bt{flex:1;background:#e2e8f0;border-radius:4px;height:12px;overflow:hidden}.bt div{height:100%}
table{width:100%;border-collapse:collapse;margin-bottom:6px}th{background:#0369a1;color:#fff;padding:5px 6px;text-align:right;font-size:11px}
td{padding:4px 6px;border-bottom:1px solid #e2e8f0;font-size:11px}tr:nth-child(even) td{background:#f8fafc}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}.log td{font-family:Consolas,Menlo,monospace;direction:ltr;text-align:left;font-size:10px}
h2,table,.k{break-inside:avoid}"""
    return ('<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>تقرير الهوتسبوت</title><style>%s</style></head><body>'
            '<div class=head><div><h1>📡 تقرير الهوتسبوت</h1><div class=sub>%s — %s %s — مدة تشغيل الراوتر: %s</div></div>'
            '<div class=sub>%s</div></div>'
            '<h2>الملخص</h2><div class=kg>%s</div>'
            '<div class=sub style="margin-top:6px">CPU %s%% — الذاكرة %s من %s%s</div>'
            '<h2>حالة الكروت</h2>%s'
            '<h2>حسب البروفايل</h2>%s'
            '<h2>حسب الدفعة (الكروت المولّدة)</h2>%s'
            '<div class=two><div><h2>أعلى 10 استهلاكاً للبيانات</h2>%s</div><div><h2>أعلى 10 وقتاً</h2>%s</div></div>'
            '<h2>المتصلون الآن (%d)</h2>%s'
            '<h2>خوادم الهوتسبوت</h2>%s%s'
            '<div class=sub>Walled Garden: %d — IP Bindings: %d — Cookies: %d — Hosts: %d (مصرّح %d، Bypass %d)</div>'
            '<h2>آخر أحداث الهوتسبوت</h2>%s</body></html>') % (
        css, e(d["identity"]), e(d["board"]), e(d["version"]), e(d["uptime"]), d["generated"].strftime("%Y-%m-%d %H:%M"), cards,
        e(str(d["cpu"])), fmt_bytes(d["mem_used"]), fmt_bytes(d["mem_total"]),
        "" if d["clock_ok"] else " — ⚠ ساعة الراوتر غير مضبوطة",
        bars,
        tbl(("البروفايل", "الإجمالي", "جديد", "مستخدم", "مستهلك/منتهي", "متصل", "البيانات"), by_prof),
        tbl(("الدفعة", "الإجمالي", "جديد", "مستخدم", "مستهلك/منتهي", "البيانات"), by_batch),
        tbl(("#", "الكرت", "البروفايل", "تحميل", "رفع", "الإجمالي", "الوقت"), top_data),
        tbl(("#", "الكرت", "البروفايل", "الوقت", "البيانات"), top_time),
        len(d["active"]), tbl(("الكرت", "IP", "MAC", "البروفايل", "المدة", "المتبقي", "تحميل", "رفع"), act),
        tbl(("الاسم", "الواجهة", "Pool", "البروفايل", "الحالة"), srv),
        tbl(("بروفايل السيرفر", "العنوان", "DNS", "طرق الدخول"), sp),
        d["walled"], d["bindings"], d["cookies"], d["hosts"], d["hosts_auth"], d["hosts_bypass"],
        tbl(("الوقت", "الموضوع", "الرسالة"), logs, "log"))


class ReportPage(Page):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("📊 تقرير الهوتسبوت الكامل")
        self.data = None
        self._res = []
        tb = ttk.Frame(self)
        tb.pack(fill="x", padx=12, pady=(10, 4))
        ttk.Button(tb, text="🔄 تحديث التقرير", style="Accent.TButton", command=self.refresh).pack(side="right")
        ttk.Button(tb, text="📄 حفظ PDF", style="Ghost.TButton", command=self.save_pdf).pack(side="right", padx=6)
        ttk.Button(tb, text="🌐 فتح/طباعة", style="Ghost.TButton", command=self.open_web).pack(side="right")
        ttk.Button(tb, text="🧾 CSV المستخدمين", style="Ghost.TButton", command=self.save_csv).pack(side="right", padx=6)
        self.lbl = ttk.Label(tb, text="", foreground=App.MUT)
        self.lbl.pack(side="left")
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=12, pady=8)
        self.tabs = {}
        for key, title in (("sum", "الملخص"), ("act", "المتصلون الآن"), ("top", "الأعلى استهلاكاً"), ("prof", "البروفايلات والدفعات"),
                           ("usr", "كل المستخدمين"), ("srv", "الخوادم"), ("log", "السجل")):
            f = ttk.Frame(nb)
            nb.add(f, text=title)
            self.tabs[key] = f
        # summary: KPI cards + info
        self.kpi = {}
        grid = tk.Frame(self.tabs["sum"], bg=App.BG)
        grid.pack(fill="x", padx=6, pady=8)
        for i, (key, title, col) in enumerate((("users", "المستخدمون", "#a78bfa"), ("active", "المتصلون الآن", App.ACC),
                                               ("new", "جديدة", App.ACC), ("used", "مستخدمة", App.OK),
                                               ("consumed", "مستهلكة", App.WARN), ("expired", "منتهية", App.BAD),
                                               ("disabled", "معطّلة", App.MUT), ("expiring", "تنتهي خلال 24 ساعة", "#f472b6"),
                                               ("hosts", "الأجهزة", "#2dd4bf"), ("din", "إجمالي التحميل", App.OK),
                                               ("dout", "إجمالي الرفع", App.WARN), ("dup", "إجمالي الوقت", "#a78bfa"))):
            card = tk.Frame(grid, bg=App.CARD, highlightbackground=App.LINE, highlightthickness=1)
            card.grid(row=i // 4, column=i % 4, sticky="nsew", padx=4, pady=4)
            grid.columnconfigure(i % 4, weight=1)
            tk.Frame(card, bg=col, height=3).pack(fill="x")
            tk.Label(card, text=title, bg=App.CARD, fg=App.MUT, font=("Segoe UI", 12)).pack(pady=(8, 0))
            v = tk.Label(card, text="–", bg=App.CARD, fg=col, font=("Segoe UI", 25, "bold"))
            v.pack(pady=(0, 10))
            self.kpi[key] = v
        self.info = tk.Label(self.tabs["sum"], text="", bg=App.BG, fg=App.MUT, justify="right", font=("Segoe UI", 12))
        self.info.pack(fill="x", padx=10, pady=8)
        self.t_act = self._table("act", (("user", "الكرت", 130), ("ip", "IP", 110), ("mac", "MAC", 130), ("profile", "البروفايل", 100),
                                         ("uptime", "المدة", 100), ("left", "المتبقي", 100), ("bin", "تحميل", 90), ("bout", "رفع", 90)))
        self.t_top1 = self._table("top", (("n", "#", 40), ("user", "الكرت", 130), ("profile", "البروفايل", 100), ("bin", "تحميل", 90),
                                          ("bout", "رفع", 90), ("tot", "الإجمالي", 100), ("up", "الوقت", 100)), height=8)
        self.t_top2 = self._table("top", (("n", "#", 40), ("user", "الكرت", 130), ("profile", "البروفايل", 100), ("up", "الوقت", 120),
                                          ("tot", "البيانات", 100)), height=8)
        self.t_prof = self._table("prof", (("name", "البروفايل", 160), ("total", "الإجمالي", 80), ("new", "جديد", 70), ("used", "مستخدم", 80),
                                           ("cons", "مستهلك/منتهي", 110), ("on", "متصل", 70), ("bytes", "البيانات", 100)), height=7)
        self.t_batch = self._table("prof", (("name", "الدفعة", 220), ("total", "الإجمالي", 80), ("new", "جديد", 70), ("used", "مستخدم", 80),
                                            ("cons", "مستهلك/منتهي", 110), ("bytes", "البيانات", 100)), height=9)
        sf = ttk.Frame(self.tabs["usr"])
        sf.pack(fill="x", padx=6, pady=6)
        self.v_q = tk.StringVar()
        self.v_q.trace_add("write", lambda *_: self._fill_users())
        ttk.Entry(sf, textvariable=self.v_q, width=30).pack(side="right")
        ttk.Label(sf, text="بحث (كرت/بروفايل/دفعة/حالة):").pack(side="right", padx=6)
        self.t_usr = self._table("usr", (("user", "الكرت", 130), ("profile", "البروفايل", 100), ("state", "الحالة", 80), ("up", "الوقت", 100),
                                         ("lim", "حد الوقت", 90), ("bin", "تحميل", 90), ("bout", "رفع", 90), ("exp", "ينتهي", 130), ("batch", "الدفعة", 150)))
        self.t_srv = self._table("srv", (("name", "السيرفر", 140), ("if", "الواجهة", 120), ("pool", "Pool", 120), ("prof", "البروفايل", 120), ("st", "الحالة", 80)), height=5)
        self.t_sp = self._table("srv", (("name", "بروفايل السيرفر", 160), ("addr", "العنوان", 120), ("dns", "DNS", 160), ("login", "طرق الدخول", 220)), height=5)
        self.lbl_srv = ttk.Label(self.tabs["srv"], text="", foreground=App.MUT)
        self.lbl_srv.pack(fill="x", padx=10, pady=6)
        self.t_log = self._table("log", (("t", "الوقت", 120), ("tp", "الموضوع", 150), ("m", "الرسالة", 600)))
        self.after(200, self.refresh)
        self.after(300, self._poll)

    def _table(self, tab, cols, height=None):
        f = ttk.Frame(self.tabs[tab])
        f.pack(fill="both", expand=height is None, padx=6, pady=4)
        t = ttk.Treeview(f, columns=[c[0] for c in cols], show="headings", **({"height": height} if height else {}))
        for k, title, w in cols:
            t.heading(k, text=title)
            t.column(k, width=w, anchor="center")
        t.tag_configure("odd", background="#1b2538")
        t.tag_configure("even", background=App.CARD)
        sb = ttk.Scrollbar(f, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return t

    def _fill(self, tree, rows):
        tree.delete(*tree.get_children())
        for i, r in enumerate(rows):
            tree.insert("", "end", values=r, tags=("odd" if i % 2 else "even",))

    # ---------------- data ----------------
    def refresh(self):
        r = self.app.ros
        if not r:
            self.lbl.config(text="اتصل بالراوتر أولاً", foreground=App.BAD)
            return
        self.lbl.config(text="جاري جمع البيانات من الراوتر ...", foreground=App.WARN)

        def work():
            try:
                self._res.append(collect_report(r))
            except Exception as e:  # noqa: BLE001
                self._res.append(str(e) or "خطأ")
        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        while self._res:
            x = self._res.pop(0)
            if isinstance(x, tuple):
                if x[2]:
                    self.lbl.config(text="فشل PDF: %s" % x[2], foreground=App.BAD)
                else:
                    self.lbl.config(text="✔ حُفظ PDF: %s" % x[1], foreground=App.OK)
            elif isinstance(x, str):
                self.lbl.config(text="فشل: %s" % x, foreground=App.BAD)
            else:
                self.data = x
                self._show()
        if self.winfo_exists():
            self.after(300, self._poll)

    def _show(self):
        d = self.data
        s = d["states"]
        vals = {"users": len(d["users"]), "active": len(d["active"]), "new": s["جديد"], "used": s["مستخدم"], "consumed": s["مستهلك"],
                "expired": s["منتهي"], "disabled": s["معطّل"], "expiring": d["expiring"], "hosts": d["hosts"],
                "din": fmt_bytes(d["total_in"]), "dout": fmt_bytes(d["total_out"]), "dup": fmt_dur(d["total_up"])}
        for k, v in vals.items():
            self.kpi[k].config(text=str(v))
        pct = (100.0 * d["mem_used"] / d["mem_total"]) if d["mem_total"] else 0
        self.info.config(text="%s — %s — RouterOS %s — تشغيل %s\nCPU %s%% — الذاكرة %.0f%% — Walled Garden %d — IP Bindings %d — Cookies %d — Hosts: مصرّح %d / Bypass %d%s" % (
            d["identity"], d["board"], d["version"], d["uptime"], d["cpu"], pct, d["walled"], d["bindings"], d["cookies"],
            d["hosts_auth"], d["hosts_bypass"], "\n⚠ ساعة الراوتر غير مضبوطة" if not d["clock_ok"] else ""))
        self._fill(self.t_act, [(a["user"], a["ip"], a["mac"], a["profile"], a["uptime"], a["left"], fmt_bytes(a["bin"]), fmt_bytes(a["bout"]))
                                for a in d["active"]])
        us = d["users"]
        self._fill(self.t_top1, [(i + 1, x["user"], x["profile"], fmt_bytes(x["bin"]), fmt_bytes(x["bout"]), fmt_bytes(x["bin"] + x["bout"]), fmt_dur(x["uptime"]))
                                 for i, x in enumerate(sorted(us, key=lambda x: -(x["bin"] + x["bout"]))[:10]) if x["bin"] + x["bout"]])
        self._fill(self.t_top2, [(i + 1, x["user"], x["profile"], fmt_dur(x["uptime"]), fmt_bytes(x["bin"] + x["bout"]))
                                 for i, x in enumerate(sorted(us, key=lambda x: -x["uptime"])[:10]) if x["uptime"]])
        self._fill(self.t_prof, [(k, v["total"], v["new"], v["used"], v["consumed"], v["online"], fmt_bytes(v["bytes"]))
                                 for k, v in sorted(d["profiles"].items(), key=lambda x: -x[1]["total"])])
        self._fill(self.t_batch, [(k, v["total"], v["new"], v["used"], v["consumed"], fmt_bytes(v["bytes"]))
                                  for k, v in sorted(d["batches"].items(), key=lambda x: -x[1]["total"])])
        self._fill(self.t_srv, [(x.get("name", ""), x.get("interface", ""), x.get("address-pool", ""), x.get("profile", ""),
                                 "معطّل" if x.get("disabled") == "true" else "يعمل") for x in d["servers"]])
        self._fill(self.t_sp, [(x.get("name", ""), x.get("hotspot-address", ""), x.get("dns-name", ""), x.get("login-by", "")) for x in d["sprofiles"]])
        self.lbl_srv.config(text="Walled Garden: %d   |   IP Bindings: %d   |   Cookies: %d" % (d["walled"], d["bindings"], d["cookies"]))
        self._fill(self.t_log, list(reversed(d["logs"])))
        self._fill_users()
        self.lbl.config(text="✔ آخر تحديث %s" % d["generated"].strftime("%H:%M:%S"), foreground=App.OK)

    def _fill_users(self):
        if not self.data:
            return
        q = self.v_q.get().strip().lower()
        rows = [x for x in self.data["users"] if not q or any(q in str(x[k]).lower() for k in ("user", "profile", "batch", "state"))]
        self._fill(self.t_usr, [(x["user"], x["profile"], x["state"], fmt_dur(x["uptime"]), fmt_dur(x["limit_uptime"]) if x["limit_uptime"] else "",
                                 fmt_bytes(x["bin"]), fmt_bytes(x["bout"]), x["exp"], x["batch"]) for x in rows[:3000]])

    # ---------------- export ----------------
    def _need(self):
        if not self.data:
            messagebox.showinfo("لا يوجد تقرير", "اضغط تحديث التقرير أولاً", parent=self)
        return self.data

    def open_web(self):
        if self._need():
            open_html(report_html(self.data))

    def save_pdf(self):
        if not self._need():
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".pdf", filetypes=[("PDF", "*.pdf")],
                                            initialfile="hotspot_report_%s.pdf" % datetime.now().strftime("%Y%m%d_%H%M"))
        if not path:
            return
        doc = report_html(self.data)
        self.lbl.config(text="جاري إنشاء PDF ...", foreground=App.WARN)

        def work():
            try:
                html_to_pdf(doc, path)
                self._res.append(("pdf", path, ""))
            except Exception as e:  # noqa: BLE001
                self._res.append(("pdf", path, str(e) or "خطأ"))
        threading.Thread(target=work, daemon=True).start()

    def save_csv(self):
        if not self._need():
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile="hotspot_users_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M"))
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["user", "profile", "state", "uptime_s", "limit_uptime_s", "bytes_in", "bytes_out", "expires", "batch"])
            for x in self.data["users"]:
                w.writerow([x["user"], x["profile"], x["state"], x["uptime"], x["limit_uptime"], x["bin"], x["bout"], x["exp"], x["batch"]])
        self.lbl.config(text="✔ حُفظ: %s" % path, foreground=App.OK)


def collect_cards(r):
    """All hotspot users (cards) with a computed state."""
    now_e, _c = router_epoch(r)
    clock_ok = bool(now_e and now_e >= CLOCK_OK)
    raw = r.talk("/ip/hotspot/user/print", {".proplist": ".id,name,password,profile,uptime,bytes-in,bytes-out,"
                                                        "limit-uptime,limit-bytes-total,disabled,comment"})
    try:
        online = {a.get("user") for a in r.talk("/ip/hotspot/active/print", {".proplist": "user"})}
    except RouterOSError:
        online = set()
    out = []
    for u in raw:
        up, bi, bo = parse_dur(u.get("uptime", "")), int(u.get("bytes-in", "0") or 0), int(u.get("bytes-out", "0") or 0)
        lu, lb = parse_dur(u.get("limit-uptime", "")), int(u.get("limit-bytes-total", "0") or 0)
        exp, _a = cexp_tokens(u.get("comment", ""))
        if u.get("disabled") == "true":
            state = "معطّل"
        elif exp and clock_ok and exp <= now_e:
            state = "منتهي"
        elif (lu and up >= lu) or (lb and bi + bo >= lb):
            state = "مستهلك"
        elif up > 0 or bi + bo > 0:
            state = "مستخدم"
        else:
            state = "جديد"
        name = u.get("name", "")
        out.append({"id": u.get(".id", ""), "user": name, "password": u.get("password", ""), "profile": u.get("profile", ""),
                    "state": state, "online": name in online, "uptime": up, "limit_uptime": lu, "bin": bi, "bout": bo,
                    "limit_bytes": lb, "exp": epoch_dt(exp).strftime("%Y-%m-%d %H:%M") if exp else "",
                    "batch": cexp_clear(u.get("comment", "")) or "—"})
    return out


class CardsPage(Page):
    STATES = ("الكل", "غير مستخدمة (جديدة)", "مستخدمة", "مستهلكة", "منتهية", "معطّلة", "متصلة الآن")
    MAP = {"غير مستخدمة (جديدة)": "جديد", "مستخدمة": "مستخدم", "مستهلكة": "مستهلك", "منتهية": "منتهي", "معطّلة": "معطّل"}
    COLORS = {"جديد": "#fbbf24", "مستخدم": "#22c55e", "مستهلك": "#f59e0b", "منتهي": "#ef4444", "معطّل": "#94a3b8"}

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("🗂 كل الكروت في النظام")
        self.cards, self.shown, self._res = [], [], []
        tb = ttk.Frame(self)
        tb.pack(fill="x", padx=12, pady=(10, 2))
        ttk.Button(tb, text="🔄 تحديث", style="Accent.TButton", command=self.refresh).pack(side="right")
        self.v_state = tk.StringVar(value=self.STATES[1])
        self.v_batch = tk.StringVar(value="الكل")
        self.v_prof = tk.StringVar(value="الكل")
        self.v_q = tk.StringVar()
        self.v_pass = tk.BooleanVar(value=True)
        ttk.Label(tb, text="الحالة").pack(side="right", padx=(12, 3))
        cb = ttk.Combobox(tb, state="readonly", width=18, values=self.STATES, textvariable=self.v_state)
        cb.pack(side="right")
        ttk.Label(tb, text="الدفعة").pack(side="right", padx=(12, 3))
        self.cb_batch = ttk.Combobox(tb, state="readonly", width=22, values=["الكل"], textvariable=self.v_batch)
        self.cb_batch.pack(side="right")
        ttk.Label(tb, text="البروفايل").pack(side="right", padx=(12, 3))
        self.cb_prof = ttk.Combobox(tb, state="readonly", width=14, values=["الكل"], textvariable=self.v_prof)
        self.cb_prof.pack(side="right")
        for c in (cb, self.cb_batch, self.cb_prof):
            c.bind("<<ComboboxSelected>>", lambda _e: self._render())
        tb2 = ttk.Frame(self)
        tb2.pack(fill="x", padx=12, pady=(2, 6))
        ttk.Label(tb2, text="🔍").pack(side="right")
        ttk.Entry(tb2, textvariable=self.v_q, width=26).pack(side="right", padx=6)
        self.v_q.trace_add("write", lambda *_: self._render())
        ttk.Checkbutton(tb2, text="إظهار كلمات المرور", variable=self.v_pass, command=self._render).pack(side="right", padx=10)
        ttk.Button(tb2, text="📋 نسخ المحدد", style="Ghost.TButton", command=self.copy_sel).pack(side="right")
        ttk.Button(tb2, text="🧾 CSV", style="Ghost.TButton", command=self.save_csv).pack(side="right", padx=4)
        ttk.Button(tb2, text="🖨 طباعة المعروض", style="Ghost.TButton", command=lambda: self.print_cards(False)).pack(side="right")
        ttk.Button(tb2, text="📄 PDF المعروض", style="Ghost.TButton", command=lambda: self.print_cards(True)).pack(side="right", padx=4)
        ttk.Button(tb2, text="🗑 حذف المحدد", style="Danger.TButton", command=self.delete_sel).pack(side="right", padx=4)
        layout_bar(self, app).pack(fill="x", padx=12, pady=(0, 4))
        self.lbl = ttk.Label(self, text="", foreground=App.MUT)
        self.lbl.pack(fill="x", padx=14)
        cols = (("user", "الكرت / المستخدم", 140), ("password", "كلمة المرور", 120), ("profile", "البروفايل", 100),
                ("state", "الحالة", 80), ("up", "الوقت المستخدم", 100), ("lim", "حد الوقت", 80), ("data", "البيانات", 90),
                ("exp", "ينتهي", 130), ("batch", "الدفعة", 160))
        f = ttk.Frame(self)
        f.pack(fill="both", expand=True, padx=12, pady=8)
        self.tree = ttk.Treeview(f, columns=[c[0] for c in cols], show="headings", selectmode="extended")
        for k, t, w in cols:
            self.tree.heading(k, text=t)
            self.tree.column(k, width=w, anchor="center")
        for st, col in self.COLORS.items():
            self.tree.tag_configure(st, foreground=col)
        sb = ttk.Scrollbar(f, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.after(200, self.refresh)
        self.after(300, self._poll)

    def refresh(self):
        r = self.app.ros
        if not r:
            self.lbl.config(text="اتصل بالراوتر أولاً", foreground=App.BAD)
            return
        self.lbl.config(text="جاري جلب الكروت ...", foreground=App.WARN)

        def work():
            try:
                self._res.append(("ok", collect_cards(r)))
            except Exception as e:  # noqa: BLE001
                self._res.append(("err", str(e) or "خطأ"))
        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        while self._res:
            kind, x = self._res.pop(0)
            if kind == "err":
                self.lbl.config(text="فشل: %s" % x, foreground=App.BAD)
            elif kind == "msg":
                self.lbl.config(text=x, foreground=App.OK)
            else:
                self.cards = x
                self.cb_batch.config(values=["الكل"] + sorted({c["batch"] for c in x}))
                self.cb_prof.config(values=["الكل"] + sorted({c["profile"] for c in x}))
                self._render()
        if self.winfo_exists():
            self.after(300, self._poll)

    def _filtered(self):
        st = self.MAP.get(self.v_state.get())
        q = self.v_q.get().strip().lower()
        b, p = self.v_batch.get(), self.v_prof.get()
        out = []
        for c in self.cards:
            if st and c["state"] != st:
                continue
            if self.v_state.get() == "متصلة الآن" and not c["online"]:
                continue
            if b != "الكل" and c["batch"] != b:
                continue
            if p != "الكل" and c["profile"] != p:
                continue
            if q and q not in (c["user"] + " " + c["profile"] + " " + c["batch"]).lower():
                continue
            out.append(c)
        return out

    def _render(self):
        self.shown = self._filtered()
        self.tree.delete(*self.tree.get_children())
        show = self.v_pass.get()
        for i, c in enumerate(self.shown[:5000]):
            self.tree.insert("", "end", iid=str(i), tags=(c["state"],), values=(
                c["user"], (c["password"] or "—") if show else "••••••", c["profile"], c["state"] + (" 🟢" if c["online"] else ""),
                fmt_dur(c["uptime"]), fmt_dur(c["limit_uptime"]) if c["limit_uptime"] else "",
                fmt_bytes(c["bin"] + c["bout"]), c["exp"], c["batch"]))
        cnt = {}
        for c in self.cards:
            cnt[c["state"]] = cnt.get(c["state"], 0) + 1
        self.lbl.config(foreground=App.MUT, text="المعروض %d من %d  |  جديدة %d · مستخدمة %d · مستهلكة %d · منتهية %d · معطّلة %d%s" % (
            len(self.shown), len(self.cards), cnt.get("جديد", 0), cnt.get("مستخدم", 0), cnt.get("مستهلك", 0), cnt.get("منتهي", 0),
            cnt.get("معطّل", 0), "  (أول 5000 فقط في الجدول)" if len(self.shown) > 5000 else ""))

    def _selected(self):
        return [self.shown[int(i)] for i in self.tree.selection() if int(i) < len(self.shown)]

    def copy_sel(self):
        sel = self._selected() or self.shown
        txt = "\n".join("%s\t%s" % (c["user"], c["password"]) if c["password"] and c["password"] != c["user"] else c["user"] for c in sel)
        self.clipboard_clear()
        self.clipboard_append(txt)
        self.lbl.config(text="✔ نُسخ %d كرت" % len(sel), foreground=App.OK)

    def save_csv(self):
        if not self.shown:
            messagebox.showinfo("لا توجد كروت", "لا يوجد ما يُصدَّر", parent=self)
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile="cards_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M"))
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["user", "password", "profile", "state", "uptime_s", "bytes", "expires", "batch"])
            for c in self.shown:
                w.writerow([c["user"], c["password"], c["profile"], c["state"], c["uptime"], c["bin"] + c["bout"], c["exp"], c["batch"]])
        self.lbl.config(text="✔ حُفظ: %s" % path, foreground=App.OK)

    def print_cards(self, pdf):
        sel = self._selected() or self.shown
        if not sel:
            messagebox.showinfo("لا توجد كروت", "لا يوجد ما يُطبع", parent=self)
            return
        if len(sel) > 400 and not messagebox.askyesno("تأكيد", "سيتم تجهيز %d كرت. متابعة؟" % len(sel), parent=self):
            return
        import types as _types
        cards = [{"user": c["user"], "password": c["password"], "profile": c["profile"],
                  "uptime": fmt_dur(c["limit_uptime"]) if c["limit_uptime"] else "",
                  "bytes": fmt_bytes(c["limit_bytes"]) if c["limit_bytes"] else ""} for c in sel]
        ns = _types.SimpleNamespace(cards=cards, cv={"title": _types.SimpleNamespace(get=lambda: load_tpl().get("net") or "Hotspot")})
        try:
            doc = VoucherWindow._cards_doc(ns)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("خطأ", str(e), parent=self)
            return
        if not pdf:
            open_html(doc)
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".pdf", filetypes=[("PDF", "*.pdf")],
                                            initialfile="cards_%s.pdf" % datetime.now().strftime("%Y%m%d_%H%M"))
        if not path:
            return
        self.lbl.config(text="جاري إنشاء PDF ...", foreground=App.WARN)

        def work():
            try:
                html_to_pdf(doc, path)
                self._res.append(("msg", "✔ حُفظ PDF: %s" % path))
            except Exception as e:  # noqa: BLE001
                self._res.append(("err", "PDF: %s" % (e or "خطأ")))
        threading.Thread(target=work, daemon=True).start()

    def delete_sel(self):
        sel = self._selected()
        if not sel:
            messagebox.showinfo("حدد كروتاً", "حدد الكروت المراد حذفها من الجدول", parent=self)
            return
        if not messagebox.askyesno("تأكيد الحذف", "حذف %d كرت من الراوتر نهائياً؟" % len(sel), parent=self):
            return
        r = self.app.ros
        if not r:
            return
        done = 0
        try:
            for c in sel:
                r.talk("/ip/hotspot/user/remove", {".id": c["id"]})
                done += 1
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("فشل", "حُذف %d ثم توقف: %s" % (done, e), parent=self)
        gone = {c["id"] for c in sel[:done]}
        self.cards = [c for c in self.cards if c["id"] not in gone]
        self._render()


RATE_UNITS = (("ميجا", "M"), ("كيلو", "k"), ("جيجا", "G"))
TIME_UNITS = (("ثانية", "s"), ("دقيقة", "m"), ("ساعة", "h"), ("يوم", "d"))
COOKIE_OPTS = ("بدون تغيير", "تعطيل", "1 يوم", "3 أيام", "7 أيام", "30 يوم")


def split_rate(txt):
    """'2M' -> ('2', 'M'); '512k' -> ('512', 'k'); '' -> ('', 'M')."""
    m = _re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kKmMgG]?)\s*", txt or "")
    if not m:
        return "", "M"
    return m.group(1), {"K": "k", "": "k"}.get(m.group(2), m.group(2).upper() if m.group(2) in "mMgG" else "k")


def split_time(txt):
    """RouterOS duration ('1h30m', '00:05:00', '6h') -> (number, unit letter) using the biggest unit that divides evenly."""
    mm = _re.fullmatch(r"\s*(\d+):(\d+):(\d+)\s*", txt or "")
    sec = int(mm.group(1)) * 3600 + int(mm.group(2)) * 60 + int(mm.group(3)) if mm else parse_dur(txt or "")
    if not sec:
        return "", "m"
    for letter, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if sec % size == 0:
            return str(sec // size), letter
    return str(sec), "s"


class ProfileEditPage(Page):
    """Add / edit a hotspot user profile (in-window page)."""

    def __init__(self, vw, profile=None):
        super().__init__(vw)
        self.vw, self.p = vw, profile or {}
        self.title("✏ تعديل بروفايل" if profile else "➕ إضافة بروفايل هوتسبوت جديد")
        p = self.p
        rate = (p.get("rate-limit") or "").split()
        rx_tx = (rate[0] if rate else "").split("/")
        self._tail = " ".join(rate[1:])            # burst settings etc. are kept as they were
        up_n, up_u = split_rate(rx_tx[0] if rx_tx else "")
        dn_n, dn_u = split_rate(rx_tx[1] if len(rx_tx) > 1 else (rx_tx[0] if rx_tx else ""))
        new = not profile
        ses_n, ses_u = split_time(p.get("session-timeout", "")) if not new else ("6", "h")
        idl_n, idl_u = split_time(p.get("idle-timeout", "")) if not new else ("5", "m")
        kee_n, kee_u = split_time(p.get("keepalive-timeout", "")) if not new else ("2", "m")
        self.v = {"name": tk.StringVar(value=p.get("name", "")), "addr": tk.StringVar(value=p.get("address-list", "")),
                  "dn": tk.StringVar(value=dn_n), "dnu": tk.StringVar(value=self._lbl(RATE_UNITS, dn_u)),
                  "up": tk.StringVar(value=up_n), "upu": tk.StringVar(value=self._lbl(RATE_UNITS, up_u)),
                  "ses": tk.StringVar(value=ses_n), "sesu": tk.StringVar(value=self._lbl(TIME_UNITS, ses_u)),
                  "idl": tk.StringVar(value=idl_n), "idlu": tk.StringVar(value=self._lbl(TIME_UNITS, idl_u)),
                  "kee": tk.StringVar(value=kee_n), "keeu": tk.StringVar(value=self._lbl(TIME_UNITS, kee_u)),
                  "shared": tk.StringVar(value=p.get("shared-users", "1") or "1"),
                  "cookie": tk.StringVar(value=COOKIE_OPTS[0])}
        card = tk.Frame(self, bg=App.CARD, highlightbackground=App.LINE, highlightthickness=1)
        card.pack(pady=20, padx=20, anchor="ne")
        tk.Label(card, text=self.title(), bg=App.CARD, fg=App.ACC, font=("Segoe UI", 19, "bold")).grid(
            row=0, column=0, columnspan=3, pady=(16, 12), padx=30)
        names = []
        if self.vw.app.ros:
            try:
                names = sorted({a.get("list", "") for a in self.vw.app.ros.talk("/ip/firewall/address-list/print", {".proplist": "list"}) if a.get("list")})
            except Exception:  # noqa: BLE001
                names = []

        def row(i, label, *widgets):
            tk.Label(card, text=label, bg=App.CARD, fg=App.TXT, font=("Segoe UI", 12)).grid(row=i, column=2, padx=(10, 24), pady=6, sticky="e")
            for j, w in enumerate(widgets):
                w.grid(row=i, column=1 - j, padx=4, pady=6, sticky="ew")

        row(1, "إسم البروفايل", ttk.Entry(card, textvariable=self.v["name"], width=34, justify="center"))
        row(2, "عناوين الأيبيهات (Address List)", ttk.Combobox(card, textvariable=self.v["addr"], values=[""] + names, width=32))
        row(3, "سرعة التحميل", ttk.Entry(card, textvariable=self.v["dn"], width=22, justify="center"),
            ttk.Combobox(card, textvariable=self.v["dnu"], values=[x[0] for x in RATE_UNITS], state="readonly", width=8))
        row(4, "سرعة الرفع", ttk.Entry(card, textvariable=self.v["up"], width=22, justify="center"),
            ttk.Combobox(card, textvariable=self.v["upu"], values=[x[0] for x in RATE_UNITS], state="readonly", width=8))
        row(5, "مدة الجلسة", ttk.Entry(card, textvariable=self.v["ses"], width=22, justify="center"),
            ttk.Combobox(card, textvariable=self.v["sesu"], values=[x[0] for x in TIME_UNITS], state="readonly", width=8))
        row(6, "مهلة الخمول", ttk.Entry(card, textvariable=self.v["idl"], width=22, justify="center"),
            ttk.Combobox(card, textvariable=self.v["idlu"], values=[x[0] for x in TIME_UNITS], state="readonly", width=8))
        row(7, "مهلة فقد الاتصال (Keepalive)", ttk.Entry(card, textvariable=self.v["kee"], width=22, justify="center"),
            ttk.Combobox(card, textvariable=self.v["keeu"], values=[x[0] for x in TIME_UNITS], state="readonly", width=8))
        row(8, "عدد المستخدمين (أجهزة)", ttk.Entry(card, textvariable=self.v["shared"], width=34, justify="center"))
        row(9, "صلاحية الكوكيز (لكل سيرفر الهوتسبوت)", ttk.Combobox(card, textvariable=self.v["cookie"], values=COOKIE_OPTS, state="readonly", width=14))
        tk.Label(card, text="اترك الرقم فارغاً = بدون حد. السرعة والمدة بالوحدة المختارة.", bg=App.CARD, fg=App.MUT,
                 font=("Segoe UI", 11)).grid(row=10, column=0, columnspan=3, pady=(2, 6))
        bt = tk.Frame(card, bg=App.CARD)
        bt.grid(row=11, column=0, columnspan=3, pady=(6, 16), padx=20, sticky="ew")
        ttk.Button(bt, text="حفظ", style="Accent.TButton", command=self.save).pack(side="right", padx=6)
        ttk.Button(bt, text="إلغاء", style="Ghost.TButton", command=self.go_back).pack(side="right", padx=6)

    @staticmethod
    def _lbl(units, letter):
        return next((n for n, k in units if k == letter), units[0][0])

    @staticmethod
    def _code(units, label):
        return next((k for n, k in units if n == label), units[0][1])

    def _num(self, key, what, integer=False):
        t = self.v[key].get().strip()
        if not t:
            return ""
        if not _re.fullmatch(r"\d+" if integer else r"\d+(\.\d+)?", t):
            raise ValueError("%s: اكتب رقماً صحيحاً" % what)
        return t

    def _time(self, key, what):
        n = self._num(key, what, True)
        return n + self._code(TIME_UNITS, self.v[key + "u"].get()) if n else ""

    def build_attrs(self):
        dn, up = self._num("dn", "سرعة التحميل"), self._num("up", "سرعة الرفع")
        rate = ""
        if dn or up:
            # RouterOS rate-limit is rx/tx = what the router receives from the client (upload) / sends to it (download)
            u = (up + self._code(RATE_UNITS, self.v["upu"].get())) if up else "0"
            d = (dn + self._code(RATE_UNITS, self.v["dnu"].get())) if dn else "0"
            rate = u + "/" + d + ((" " + self._tail) if self._tail else "")
        return {"address-list": self.v["addr"].get().strip(), "rate-limit": rate,
                "shared-users": self._num("shared", "عدد المستخدمين", True) or "1",
                "session-timeout": self._time("ses", "مدة الجلسة"), "idle-timeout": self._time("idl", "مهلة الخمول"),
                "keepalive-timeout": self._time("kee", "مهلة فقد الاتصال")}

    def save(self):
        r = self.vw.app.ros
        if not r:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً", parent=self)
            return
        name = self.v["name"].get().strip()
        if not name:
            messagebox.showerror("خطأ", "اكتب اسم البروفايل", parent=self)
            return
        try:
            attrs = self.build_attrs()
        except ValueError as e:
            messagebox.showerror("خطأ", str(e), parent=self)
            return
        cookie = self.v["cookie"].get()
        if cookie != COOKIE_OPTS[0] and not messagebox.askyesno(
                "تأكيد", "الكوكيز إعداد خاص بسيرفر الهوتسبوت وسيُطبَّق على كل بروفايلات السيرفر. المتابعة؟", parent=self):
            return
        try:
            if self.p.get(".id"):
                r.talk("/ip/hotspot/user/profile/set", {".id": self.p[".id"], "name": name, **attrs})
            else:
                if any(x.get("name") == name for x in self.vw.profiles):
                    messagebox.showerror("خطأ", "يوجد بروفايل بهذا الاسم", parent=self)
                    return
                r.talk("/ip/hotspot/user/profile/add", {"name": name, **{k: v for k, v in attrs.items() if v}})
            if cookie != COOKIE_OPTS[0]:
                self._apply_cookie(r, cookie)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("فشل", str(e), parent=self)
            return
        self.vw.load_profiles()
        self.go_back()

    @staticmethod
    def _apply_cookie(r, opt):
        life = {"1 يوم": "1d", "3 أيام": "3d", "7 أيام": "7d", "30 يوم": "30d"}.get(opt)
        for sp in r.talk("/ip/hotspot/profile/print", {".proplist": ".id,login-by"}):
            modes = [m for m in (sp.get("login-by") or "").split(",") if m and m != "cookie"]
            if life:
                r.talk("/ip/hotspot/profile/set", {".id": sp[".id"], "login-by": ",".join(modes + ["cookie"]),
                                                   "http-cookie-lifetime": life})
            else:
                r.talk("/ip/hotspot/profile/set", {".id": sp[".id"], "login-by": ",".join(modes) or "http-pap"})


FONTS = ("Arial", "Helvetica Neue", "Menlo", "Geeza Pro", "Tahoma", "Segoe UI", "Verdana", "Calibri", "Consolas", "Courier New", "Times New Roman", "Cairo", "Traditional Arabic")
ELEM_LABELS = {"user": "اليوزر", "pass": "الباسوورد", "net": "اسم الشبكة", "qr": "QR", "serial": "تسلسل الكرت", "phone": "رقم الهاتف", "time": "زمن الكرت", "data": "كمية الكوته"}


class DesignPage(Page):
    """Professional design settings: font, cards per row, network name, serial prefix, image, hidden elements."""

    def __init__(self, vw):
        super().__init__(vw)
        self.vw = vw
        self.title("🎨 إعدادات التصميم الاحترافي")
        self.t = load_tpl()
        t = self.t
        self.v_font = tk.StringVar(value=t.get("font", "Consolas"))
        self.v_row = tk.StringVar(value=str(PRINT_LAYOUT.get("cols") or "تلقائي") if not PRINT_LAYOUT.get("n") else "تلقائي")
        self.v_net = tk.StringVar(value=t.get("net", ""))
        self.v_pre = tk.StringVar(value=t.get("sprefix", "S.N/"))
        self.v_ser = tk.BooleanVar(value=bool(t.get("serial")))
        self.v_img = tk.StringVar(value=t.get("image", ""))
        self.hidden = list(t.get("hidden", []))
        card = tk.Frame(self, bg=App.CARD, highlightbackground=App.LINE, highlightthickness=1)
        card.pack(pady=14, padx=20, anchor="ne")
        tk.Label(card, text="إعدادات التصميم الاحترافي", bg=App.CARD, fg=App.ACC, font=("Segoe UI", 19, "bold")).grid(
            row=0, column=0, columnspan=3, pady=(14, 10))

        def row(i, label, *ws):
            tk.Label(card, text=label, bg=App.CARD, fg=App.TXT, font=("Segoe UI", 12)).grid(row=i, column=2, padx=(10, 24), pady=7, sticky="e")
            for j, w in enumerate(ws):
                w.grid(row=i, column=1 - j, padx=4, pady=7, sticky="ew")
        row(1, "الخط", ttk.Combobox(card, textvariable=self.v_font, values=FONTS, width=34))
        row(2, "عدد الكروت في الصف", ttk.Combobox(card, textvariable=self.v_row, values=("تلقائي",) + tuple(str(i) for i in range(1, 9)),
                                                   state="readonly", width=34))
        row(3, "تخصيص اسم الشبكة", ttk.Entry(card, textvariable=self.v_net, width=36, justify="center"))
        row(4, "اختصار تسلسل الكروت", ttk.Entry(card, textvariable=self.v_pre, width=24, justify="center"),
            ttk.Checkbutton(card, text="إظهار", variable=self.v_ser))
        fr = tk.Frame(card, bg=App.CARD)
        ttk.Button(fr, text="إزالة", style="Ghost.TButton", command=lambda: self.v_img.set("")).pack(side="right", padx=2)
        ttk.Button(fr, text="إدراج صورة", style="Ghost.TButton", command=self.pick).pack(side="right", padx=2)
        ttk.Label(fr, textvariable=self.v_img, foreground=App.MUT, width=24).pack(side="right", padx=6)
        row(5, "قالب الكارت", fr)
        tk.Label(card, text="قائمة العناصر المحذوفة من تصميم ومعاينة الكروت", bg=App.CARD, fg=App.TXT, font=("Segoe UI", 12)).grid(
            row=6, column=0, columnspan=3, pady=(10, 2))
        box = tk.Frame(card, bg=App.CARD)
        box.grid(row=7, column=0, columnspan=3, padx=20, sticky="ew")
        self.lb = tk.Listbox(box, height=5, bg=App.BG, fg=App.TXT, selectbackground=App.ACC, exportselection=False, relief="flat")
        self.lb.pack(side="left", fill="both", expand=True)
        side = tk.Frame(box, bg=App.CARD)
        side.pack(side="right", padx=10)
        ttk.Button(side, text="إرجاع المحدد", style="Ghost.TButton", command=self.restore_sel).pack(fill="x", pady=2)
        ttk.Button(side, text="إرجاع الكل", style="Ghost.TButton", command=self.restore_all).pack(fill="x", pady=2)
        ttk.Button(side, text="ضبط أماكن العناصر", style="Accent.TButton", command=self.edit_pos).pack(fill="x", pady=2)
        bt = tk.Frame(card, bg=App.CARD)
        bt.grid(row=8, column=0, columnspan=3, pady=(10, 16), padx=20, sticky="ew")
        ttk.Button(bt, text="حفظ", style="Accent.TButton", command=lambda: self.apply(True)).pack(side="right", padx=6)
        ttk.Button(bt, text="تطبيق", style="Ghost.TButton", command=lambda: self.apply(False)).pack(side="right", padx=6)
        ttk.Button(bt, text="إلغاء", style="Ghost.TButton", command=self.go_back).pack(side="right", padx=6)
        self._fill()

    def _fill(self):
        self.lb.delete(0, "end")
        for k in self.hidden:
            self.lb.insert("end", ELEM_LABELS.get(k, k))

    def pick(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("Images", "*.png *.jpg *.jpeg *.gif *.webp *.bmp *.svg"), ("All", "*.*")])
        if path:
            self.v_img.set(path)

    def restore_sel(self):
        sel = list(self.lb.curselection())
        for i in sorted(sel, reverse=True):
            if i < len(self.hidden):
                del self.hidden[i]
        self._fill()

    def restore_all(self):
        self.hidden = []
        self._fill()

    def _save(self):
        t = load_tpl()
        img = self.v_img.get().strip()
        t.update(font=self.v_font.get().strip() or "Consolas", net=self.v_net.get().strip(), sprefix=self.v_pre.get(),
                 serial=self.v_ser.get(), hidden=list(self.hidden), image=img if img and os.path.isfile(img) else "")
        if not t["image"] and not t.get("blank"):
            t["blank"] = False
        save_tpl(t)
        sel = self.v_row.get()
        if sel.isdigit():
            c, gap = int(sel), float(t["gap"])
            cw = (198.0 - gap * (c - 1)) / c
            ch = cw * float(t["h"]) / float(t["w"])
            PRINT_LAYOUT.update(n=0, cols=c, rows=max(1, int((285.0 + gap) // (ch + gap))))
        else:
            PRINT_LAYOUT.update(n=0, cols=0, rows=0)
        self.vw.app.cfg["print"] = dict(PRINT_LAYOUT)
        self.vw.app.persist()

    def apply(self, close):
        self._save()
        if close:
            self.go_back()
        else:
            messagebox.showinfo("تم", "تم تطبيق إعدادات التصميم", parent=self)

    def edit_pos(self):
        self._save()
        TemplateWindow(self.vw)


class SetupScriptPage(Page):
    """Router setup wizard page: fields on the right, generated RouterOS script (terminal style) on the left."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("🧰 إعداد راوتر جديد — توليد سكربت الهوتسبوت")
        self.script = ""
        S = lambda x="": tk.StringVar(value=x)  # noqa: E731
        self.v = {"identity": S(""), "total": S(""), "wan": S("1"), "lan": S(""), "ip": S("192.168.1.1"), "range": S(""),
                  "dns": S("8.8.8.8,8.8.4.4"), "tz": S("manual"), "dnsname": S("login.wi"), "bridge": S("bridge-hotspot"),
                  "name": S("hotspot1"), "user": S("default"), "password": S("default"), "lease": S("1h")}
        self.v_wifi, self.v_sec = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        # ---- left: terminal-style preview ----
        left = tk.Frame(self, bg=App.BG)
        left.pack(side="left", fill="both", expand=True, padx=(12, 6), pady=10)
        self.txt = tk.Text(left, wrap="none", bg="#000000", fg="#7CFC00", insertbackground="#7CFC00", font=(MONO, 12), relief="flat",
                           padx=10, pady=8)
        sbv = ttk.Scrollbar(left, command=self.txt.yview)
        sbh = ttk.Scrollbar(left, orient="horizontal", command=self.txt.xview)
        self.txt.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        bt = tk.Frame(left, bg=App.BG)
        bt.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(bt, text="نسخ محتوى التهيئة", style="Accent.TButton", command=self.copy).pack(side="right", padx=4)
        ttk.Button(bt, text="حفظ المحتوى لملف", style="Ghost.TButton", command=self.save).pack(side="right", padx=4)
        self.lbl = ttk.Label(bt, text="", foreground=App.MUT, wraplength=420, justify="right")
        self.lbl.pack(side="left", padx=6)
        sbh.pack(side="bottom", fill="x")
        sbv.pack(side="right", fill="y")
        self.txt.pack(fill="both", expand=True)
        # ---- right: scrollable form ----
        outer = ttk.LabelFrame(self, text=" حقول بيانات التهيئة ")
        outer.pack(side="right", fill="y", padx=(6, 12), pady=10)
        cv = tk.Canvas(outer, bg=App.BG, highlightthickness=0, width=470)
        sb = ttk.Scrollbar(outer, command=cv.yview)
        cv.configure(yscrollcommand=sb.set)
        sb.pack(side="left", fill="y")
        cv.pack(side="right", fill="both", expand=True)
        form = tk.Frame(cv, bg=App.BG)
        win = cv.create_window((0, 0), window=form, anchor="ne")
        form.bind("<Configure>", lambda _e: cv.configure(scrollregion=cv.bbox("all")))
        cv.bind("<Configure>", lambda e: cv.coords(win, e.width - 4, 0))
        cv.bind("<Enter>", lambda _e: cv.bind_all("<MouseWheel>", lambda ev: cv.yview_scroll(-1 if ev.delta > 0 else 1, "units")))
        cv.bind("<Leave>", lambda _e: cv.unbind_all("<MouseWheel>"))

        def field(label, key, hint, width=30, widget=None):
            fr = tk.Frame(form, bg=App.BG)
            fr.pack(fill="x", padx=10, pady=(8, 0))
            tk.Label(fr, text=label + " :", bg=App.BG, fg=App.TXT, font=(UIF, 12, "bold")).pack(side="right")
            w = (widget or ttk.Entry)(fr, textvariable=self.v[key], width=width)
            w.pack(side="right", padx=8)
            tk.Label(form, text=hint, bg=App.BG, fg=App.MUT, font=(UIF, 11), wraplength=430, justify="right").pack(anchor="e", padx=14)
            return w
        tk.Label(form, text="الإعدادات الأساسية للراوتر لإنشاء التهيئة المناسبة للشبكة والهوتسبوت", bg=App.BG, fg=App.TXT,
                 font=(UIF, 12), wraplength=430, justify="right").pack(anchor="e", padx=14, pady=(8, 0))
        field("إسم الراوتر (الهوية)", "identity", "اسم الراوتر كما سيظهر في MikroTik، يساعدك على تمييز الجهاز. فارغ = بدون تغيير.")
        # ports row
        pr = tk.Frame(form, bg=App.BG)
        pr.pack(fill="x", padx=10, pady=(8, 0))
        tk.Label(pr, text="عدد المنافذ :", bg=App.BG, fg=App.TXT, font=(UIF, 12, "bold")).pack(side="right")
        for lab, key, col in (("الكلي", "total", App.TXT), ("WAN", "wan", App.ACC), ("LAN", "lan", App.WARN)):
            ttk.Spinbox(pr, from_=0, to=64, width=4, textvariable=self.v[key]).pack(side="right", padx=(4, 0))
            tk.Label(pr, text=lab + ":", bg=App.BG, fg=col, font=(UIF, 12, "bold")).pack(side="right", padx=(8, 0))
        ttk.Button(pr, text="🔍 اكتشاف", style="Ghost.TButton", command=self.detect).pack(side="left")
        self.lbl_ports = tk.Label(form, text="الكلي: عدد منافذ الإيثرنت (فارغ/0 = اكتشاف تلقائي من الراوتر وقت التنفيذ).  WAN: رقم منفذ الإنترنت (1 = ether1).  "
                                  "LAN: عدد منافذ البريدج (فارغ/0 = كل الباقي).", bg=App.BG, fg=App.MUT, font=(UIF, 11), wraplength=430, justify="right")
        self.lbl_ports.pack(anchor="e", padx=14)
        field("عنوان Gateway IP", "ip", "عنوان Gateway الداخلي للراوتر داخل الشبكة (مثال: 192.168.1.1) — الشبكة /24.")
        field("عناوين DHCP", "range", "نطاق عناوين IP التي سيمنحها الراوتر تلقائياً للأجهزة، مثال 192.168.1.10-192.168.1.250. إن تركته فارغاً سيتم ملؤه تلقائياً.")
        field("عناوين DNS", "dns", "خوادم DNS التي سيستخدمها الراوتر والأجهزة المتصلة. الافتراضي 8.8.8.8,8.8.4.4 ويمكن إدخال أكثر من خادم مفصولاً بفاصلة.")
        field("المنطقة الزمنية", "tz", "منطقة التوقيت التي يعمل بها الراوتر (manual = بدون تغيير).", 28,
              lambda p, **k: ttk.Combobox(p, values=TIMEZONES, **k))
        field("عنوان صفحة الدخول", "dnsname", "اسم صفحة دخول الهوتسبوت (DNS Name) الذي ستُعاد توجيه المستخدمين إليه عند الاتصال، مثل login.wi")
        ex = ttk.LabelFrame(form, text=" إعدادات إضافية ")
        ex.pack(fill="x", padx=10, pady=12)
        for i, (lab, key) in enumerate((("اسم البريدج", "bridge"), ("اسم الهوتسبوت", "name"), ("يوزر افتراضي", "user"),
                                        ("باسوورد اليوزر", "password"), ("مدة إيجار DHCP", "lease"))):
            ttk.Entry(ex, textvariable=self.v[key], width=24).grid(row=i, column=0, padx=8, pady=3)
            ttk.Label(ex, text=lab).grid(row=i, column=1, sticky="e", padx=6)
        ttk.Checkbutton(ex, text="ضم الواي فاي (wlan/wifi) للبريدج", variable=self.v_wifi).grid(row=5, column=0, columnspan=2, sticky="e", padx=8, pady=3)
        ttk.Checkbutton(ex, text="إعدادات الأمان وجدار الحماية (تلقائياً)", variable=self.v_sec).grid(row=6, column=0, columnspan=2, sticky="e", padx=8, pady=3)
        ttk.Button(form, text="إنشاء السكربت", style="Accent.TButton", command=self.generate).pack(pady=(4, 16), padx=14, fill="x")
        self.generate()
        if self.app.ros:
            self.after(300, self.detect)

    def detect(self):
        r = self.app.ros
        if not r:
            self.lbl.config(text="اتصل بالراوتر لاكتشاف المنافذ، أو اكتب العدد يدوياً", foreground=App.WARN)
            return
        try:
            names = [x.get("name", "") for x in r.talk("/interface/ethernet/print", {".proplist": "name"})]
        except Exception as e:  # noqa: BLE001
            self.lbl.config(text="فشل الاكتشاف: %s" % e, foreground=App.BAD)
            return
        self.v["total"].set(str(len(names)))
        self.lbl.config(text="عدد المنافذ: %d  (%s)" % (len(names), "، ".join(names)), foreground=App.OK)
        self.generate()

    def generate(self):
        opts = {k: v.get() for k, v in self.v.items()}
        opts.update(wifi=self.v_wifi.get(), security=self.v_sec.get(), wan=self.v["wan"].get().strip() or "1")
        try:
            self.script = rossetup.build(opts)
        except ValueError as e:
            self.lbl.config(text="⚠ " + str(e), foreground=App.BAD)
            return
        self.lbl.config(text="✔ تم إنشاء السكربت — انسخه والصقه في Terminal الراوتر", foreground=App.OK)
        self.txt.delete("1.0", "end")
        self.txt.insert("1.0", self.script)

    def copy(self):
        if self.script:
            self.clipboard_clear()
            self.clipboard_append(self.script)
            self.lbl.config(text="✔ نُسخ — الصقه في Terminal الراوتر (WinBox ← New Terminal)", foreground=App.OK)

    def save(self):
        if not self.script:
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".rsc", initialfile="hotspot-setup.rsc",
                                            filetypes=[("RouterOS script", "*.rsc")])
        if path:
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(self.script)
            self.lbl.config(text="✔ حُفظ: %s" % path, foreground=App.OK)


class QRView(Page):
    def __init__(self, parent, text, title="QR"):
        super().__init__(parent)
        self.title(title)
        self.configure(bg="#ffffff")
        m = qrmini.make(text, "L")
        n = len(m) + 4
        cell = max(3, 560 // n)
        c = tk.Canvas(self, width=n * cell, height=n * cell, bg="#ffffff", highlightthickness=0)
        c.pack(padx=10, pady=10)
        for y, row in enumerate(m):
            for x, dark in enumerate(row):
                if dark:
                    c.create_rectangle((x + 2) * cell, (y + 2) * cell, (x + 3) * cell, (y + 3) * cell, fill="#000000", outline="")
        tk.Label(self, text="امسح الرمز من تطبيق WireGuard (Add tunnel ▸ Scan QR)", bg="#ffffff", fg="#334155").pack(pady=(0, 10))


class VPNWindow(Page):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("VPN — الاتصال بالراوتر عن بُعد")
        self.geometry("900x820")
        self.minsize(820, 700)
        self.configure(bg=App.BG)
        self.vpn = app.cfg["vpn"]
        self.q = queue.Queue()
        self.last_wg = None
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=10)
        self.t1, self.t2 = ttk.Frame(nb), ttk.Frame(nb)
        nb.add(self.t1, text="🔌 اتصال VPN (هذا الكمبيوتر)")
        nb.add(self.t2, text="🛠 إنشاء VPN على الراوتر")
        self._client_tab()
        self._router_tab()
        self.after(150, self._poll)

    def _poll(self):
        try:
            while True:
                self.q.get_nowait()()
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self._poll)

    def _post(self, fn):
        self.q.put(fn)

    # ---------------- client tab ----------------
    def _client_tab(self):
        t, v = self.t1, self.vpn
        self.c = {k: tk.StringVar(value=str(v.get(k, ""))) for k in ("name", "file", "user", "pass", "up", "down", "wait")}
        self.c_type = tk.StringVar(value=VPN_TYPES[min(int(v.get("type", 0)), 3)])
        self.c_auto, self.c_off, self.c_save = (tk.BooleanVar(value=bool(v.get(k))) for k in ("auto", "auto_off", "save_pass"))
        ttk.Label(t, foreground=App.MUT, justify="right", wraplength=820,
                  text="إذا كان الراوتر بعيداً، اتصل بـ VPN أولاً ثم ضع عنوان الراوتر داخل الشبكة الخاصة (مثل 10.99.0.1) في النافذة الرئيسية. "
                       "عند تفعيل «اتصال تلقائي» يشغّل البرنامج الـ VPN بنفسه إن لم يكن الراوتر متاحاً.").pack(fill="x", padx=12, pady=10)
        f = ttk.LabelFrame(t, text=" إعداد الاتصال ")
        f.pack(fill="x", padx=12, pady=4)
        r = 0
        ttk.Label(f, text="النوع", foreground=App.MUT).grid(row=r, column=0, padx=10, pady=6, sticky="w")
        ttk.Combobox(f, state="readonly", values=VPN_TYPES, textvariable=self.c_type, width=30).grid(row=r, column=1, sticky="w")
        for lbl, k, show in (("اسم اتصال ويندوز (rasdial)", "name", ""), ("اليوزر (اختياري)", "user", ""),
                             ("الباسوورد (اختياري)", "pass", "*"), ("الأمر المخصص: اتصال", "up", ""), ("الأمر المخصص: قطع", "down", "")):
            r += 1
            ttk.Label(f, text=lbl, foreground=App.MUT).grid(row=r, column=0, padx=10, pady=3, sticky="w")
            ttk.Entry(f, textvariable=self.c[k], width=52, show=show).grid(row=r, column=1, sticky="w")
        r += 1
        ttk.Label(f, text="ملف الإعداد (.conf / .ovpn)", foreground=App.MUT).grid(row=r, column=0, padx=10, pady=3, sticky="w")
        ff = ttk.Frame(f)
        ff.grid(row=r, column=1, sticky="w")
        ttk.Entry(ff, textvariable=self.c["file"], width=44).pack(side="left")
        ttk.Button(ff, text="📂", style="Ghost.TButton", width=3, command=self._pick).pack(side="left", padx=4)
        r += 1
        ttk.Label(f, text="مهلة انتظار الاتصال (ثانية)", foreground=App.MUT).grid(row=r, column=0, padx=10, pady=3, sticky="w")
        ttk.Spinbox(f, from_=5, to=180, textvariable=self.c["wait"], width=7).grid(row=r, column=1, sticky="w")
        for txt, var in (("اتصال تلقائي بالـ VPN قبل الاتصال بالراوتر (وإعادة المحاولة عند الانقطاع)", self.c_auto),
                         ("قطع الـ VPN عند إغلاق البرنامج", self.c_off),
                         ("حفظ باسوورد VPN في ملف الإعدادات (نص عادي على جهازك)", self.c_save)):
            r += 1
            ttk.Checkbutton(f, text=txt, variable=var).grid(row=r, column=0, columnspan=2, padx=10, pady=2, sticky="w")
        bt = ttk.Frame(t)
        bt.pack(fill="x", padx=12, pady=10)
        ttk.Button(bt, text="💾 حفظ", style="Accent.TButton", command=self.save_client).pack(side="right")
        ttk.Button(bt, text="⏻ اتصال VPN", style="Ghost.TButton", command=lambda: self._run("up")).pack(side="right", padx=6)
        ttk.Button(bt, text="قطع", style="Danger.TButton", command=lambda: self._run("down")).pack(side="right")
        ttk.Button(bt, text="اختبار الوصول للراوتر", style="Ghost.TButton", command=self.test).pack(side="left")
        self.lbl_c = ttk.Label(t, text="", foreground=App.MUT, wraplength=820, justify="right")
        self.lbl_c.pack(fill="x", padx=14)

    def _pick(self):
        p = filedialog.askopenfilename(parent=self, filetypes=[("VPN config", "*.conf *.ovpn"), ("All", "*.*")])
        if p:
            self.c["file"].set(p)

    def save_client(self, quiet=False):
        try:
            wait = int(self.c["wait"].get())
        except ValueError:
            wait = 30
        self.vpn.update({k: self.c[k].get() for k in ("name", "file", "user", "pass", "up", "down")})
        self.vpn.update(type=VPN_TYPES.index(self.c_type.get()), auto=self.c_auto.get(), auto_off=self.c_off.get(),
                        save_pass=self.c_save.get(), wait=wait)
        self.app.persist()
        if not quiet:
            self.lbl_c.config(text="تم الحفظ.", foreground=App.OK)

    def _run(self, action):
        self.save_client(quiet=True)
        self.lbl_c.config(text="جاري التنفيذ ...", foreground=App.WARN)

        def work():
            ok, out = run_vpn(self.vpn, action)
            reach = ""
            if action == "up" and ok:
                end = time.time() + int(self.vpn.get("wait", 30))
                while time.time() < end and not tcp_reachable(self.app.cfg["host"], self.app.cfg["port"], 2.5):
                    time.sleep(1.5)
                reach = " — الراوتر متاح ✔" if tcp_reachable(self.app.cfg["host"], self.app.cfg["port"], 2.5) else " — الراوتر غير متاح بعد"
            self._post(lambda: self.lbl_c.config(text=("%s%s\n%s" % ("تم" if ok else "فشل", reach, out[:300])),
                                                 foreground=App.OK if ok else App.BAD))
        threading.Thread(target=work, daemon=True).start()

    def test(self):
        host, port = self.app.v["host"].get(), self.app.v["port"].get()
        self.lbl_c.config(text="جاري الاختبار ...", foreground=App.WARN)

        def work():
            ok = tcp_reachable(host, port, 4)
            self._post(lambda: self.lbl_c.config(text=("✔ الراوتر متاح %s:%s" if ok else "✘ لا يمكن الوصول إلى %s:%s") % (host, port),
                                                 foreground=App.OK if ok else App.BAD))
        threading.Thread(target=work, daemon=True).start()

    # ---------------- router tab ----------------
    def _router_tab(self):
        t = self.t2
        self.e_ep = tk.StringVar()
        top = ttk.LabelFrame(t, text=" عنوان الراوتر العام (يصل إليه العميل من الإنترنت) ")
        top.pack(fill="x", padx=12, pady=(10, 4))
        ttk.Entry(top, textvariable=self.e_ep, width=40).pack(side="right", padx=10, pady=8)
        ttk.Label(top, text="IP عام أو اسم DDNS (مثل xxxx.sn.mynetname.net) — يتطلب IP عام أو فتح المنفذ", foreground=App.MUT).pack(side="right")
        self._guess_ep()

        wg = ttk.LabelFrame(t, text=" WireGuard (RouterOS 7+) — الأسهل والأسرع ")
        wg.pack(fill="x", padx=12, pady=6)
        self.w = {k: tk.StringVar(value=val) for k, val in (("ifname", "wg-hs"), ("port", "13231"), ("net", "10.99.0.0/24"), ("name", "pc1"))}
        self.w_scope, self.w_psk = tk.StringVar(value="الراوتر فقط"), tk.BooleanVar(value=True)
        for i, (lbl, k, w) in enumerate((("اسم الواجهة", "ifname", 10), ("المنفذ UDP", "port", 8), ("شبكة النفق", "net", 16), ("اسم العميل", "name", 12))):
            ttk.Label(wg, text=lbl, foreground=App.MUT).grid(row=0, column=i, padx=8, pady=(6, 0), sticky="w")
            ttk.Entry(wg, textvariable=self.w[k], width=w).grid(row=1, column=i, padx=8, pady=(0, 6), sticky="w")
        ttk.Combobox(wg, state="readonly", values=("الراوتر فقط", "كل شبكة النفق"), textvariable=self.w_scope, width=14).grid(row=1, column=4, padx=8)
        ttk.Checkbutton(wg, text="مفتاح مشترك PSK", variable=self.w_psk).grid(row=1, column=5, padx=8)
        wb = ttk.Frame(wg)
        wb.grid(row=2, column=0, columnspan=6, sticky="we", padx=8, pady=8)
        ttk.Button(wb, text="⚙ إنشاء السيرفر + عميل جديد", style="Accent.TButton", command=self.make_wg).pack(side="right")
        ttk.Button(wb, text="📱 QR", style="Ghost.TButton", command=self.show_qr).pack(side="right", padx=6)
        ttk.Button(wb, text="💾 حفظ .conf", style="Ghost.TButton", command=self.save_conf).pack(side="right")
        ttk.Button(wb, text="📋 نسخ", style="Ghost.TButton", command=self.copy_conf).pack(side="right", padx=6)

        l2 = ttk.LabelFrame(t, text=" L2TP/IPsec (يعمل مع RouterOS 6 و7 ومع VPN المدمج في ويندوز) ")
        l2.pack(fill="x", padx=12, pady=6)
        self.l = {k: tk.StringVar(value=val) for k, val in (("user", "vpnuser"), ("pass", _rand()), ("psk", _rand(16)),
                                                            ("local", "10.99.1.1"), ("remote", "10.99.1.2"), ("wname", "HS-VPN"))}
        for i, (lbl, k, w) in enumerate((("اليوزر", "user", 10), ("الباسوورد", "pass", 14), ("IPsec secret", "psk", 18),
                                         ("عنوان الراوتر", "local", 11), ("عنوان العميل", "remote", 11), ("اسم اتصال ويندوز", "wname", 10))):
            ttk.Label(l2, text=lbl, foreground=App.MUT).grid(row=0, column=i, padx=6, pady=(6, 0), sticky="w")
            ttk.Entry(l2, textvariable=self.l[k], width=w).grid(row=1, column=i, padx=6, pady=(0, 6), sticky="w")
        lb = ttk.Frame(l2)
        lb.grid(row=2, column=0, columnspan=6, sticky="we", padx=8, pady=8)
        ttk.Button(lb, text="⚙ تفعيل L2TP على الراوتر", style="Accent.TButton", command=self.make_l2tp).pack(side="right")
        ttk.Button(lb, text="🪟 إنشاء اتصال في ويندوز", style="Ghost.TButton", command=self.make_win).pack(side="right", padx=6)

        self.out = tk.Text(t, height=14, wrap="word", state="disabled", bg="#0b1220", fg=App.TXT, relief="flat",
                           padx=10, pady=8, font=("Consolas", 12))
        self.out.pack(fill="both", expand=True, padx=12, pady=(6, 10))

    def _guess_ep(self):
        try:
            r = self.app.ros
            if r:
                c = (r.talk("/ip/cloud/print", {".proplist": "dns-name,public-address"}) or [{}])[0]
                self.e_ep.set(c.get("dns-name") or c.get("public-address") or "")
        except Exception:  # noqa: BLE001
            pass

    def _say(self, text, clear=True):
        self.out.config(state="normal")
        if clear:
            self.out.delete("1.0", "end")
        self.out.insert("end", text + "\n")
        self.out.config(state="disabled")

    def _need(self):
        if not self.app.ros:
            messagebox.showwarning("غير متصل", "اتصل بالراوتر أولاً (محلياً أو عبر VPN موجود) ثم نفّذ الإعداد", parent=self)
            return None
        return self.app.ros

    def _endpoint(self):
        ep = self.e_ep.get().strip()
        if not ep or not _HOST_RE.match(ep):
            raise ValueError("اكتب عنوان الراوتر العام بشكل صحيح (IP أو اسم نطاق)")
        return ep

    def make_wg(self):
        r = self._need()
        if not r:
            return
        try:
            ep = self._endpoint()
            p = {k: v.get().strip() for k, v in self.w.items()}
            if not _NAME_RE.match(p["ifname"]) or not _NAME_RE.match(p["name"]):
                raise ValueError("اسم الواجهة/العميل: أحرف إنجليزية وأرقام وشرطة فقط")
            if not 1 <= int(p["port"]) <= 65535:
                raise ValueError("المنفذ غير صحيح")
            p.update(endpoint=ep, scope=0 if self.w_scope.get() == "الراوتر فقط" else 1, psk=self.w_psk.get())
            res = wg_setup(r, p)
            self.last_wg = res
            self._say("✔ تم إعداد WireGuard — العميل %s (%s)\n%s\n\n"
                      "⚠ المفتاح الخاص يظهر هنا فقط ولا يُخزَّن: احفظ الملف أو امسح QR الآن.\n"
                      "بعد الاتصال بالنفق استخدم عنوان الراوتر %s في النافذة الرئيسية.\n"
                      "تأكد أن /ip service api يسمح بشبكة النفق، وأن المنفذ UDP %s مفتوح/موجَّه للراوتر.\n\n%s" % (
                          p["name"], res["client_ip"], "\n".join("• " + n for n in res["notes"]), res["router_ip"], p["port"], res["config"]))
            self.app._log("WireGuard: أُضيف العميل %s" % p["name"], "in")
        except Exception as e:  # noqa: BLE001
            self._say("✘ فشل: %s" % e)

    def save_conf(self):
        if not self.last_wg:
            messagebox.showinfo("لا يوجد ملف", "أنشئ عميلاً أولاً", parent=self)
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".conf", filetypes=[("WireGuard", "*.conf")],
                                            initialfile=self.w["name"].get() + ".conf")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.last_wg["config"])
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self.c["file"].set(path)
        self.c_type.set(VPN_TYPES[1])
        self.save_client(quiet=True)
        if messagebox.askyesno("عنوان الراوتر", "اجعل %s عنوان الراوتر في النافذة الرئيسية؟" % self.last_wg["router_ip"], parent=self):
            self.app.v["host"].set(self.last_wg["router_ip"])
        self.lbl_c.config(text="حُفظ الملف وضُبط نوع الاتصال WireGuard.", foreground=App.OK)

    def copy_conf(self):
        if self.last_wg:
            self.clipboard_clear()
            self.clipboard_append(self.last_wg["config"])

    def show_qr(self):
        if not self.last_wg:
            messagebox.showinfo("لا يوجد ملف", "أنشئ عميلاً أولاً", parent=self)
            return
        try:
            QRView(self, self.last_wg["config"], "WireGuard QR")
        except ValueError as e:
            messagebox.showerror("QR", str(e), parent=self)

    def _l2(self):
        p = {k: v.get().strip() for k, v in self.l.items()}
        if not _NAME_RE.match(p["user"]) or not _NAME_RE.match(p["wname"]):
            raise ValueError("اليوزر واسم الاتصال: أحرف إنجليزية وأرقام وشرطة فقط")
        if not _re.fullmatch(r"[A-Za-z0-9]{4,40}", p["pass"]) or not _re.fullmatch(r"[A-Za-z0-9]{4,40}", p["psk"]):
            raise ValueError("الباسوورد و IPsec secret: أحرف وأرقام إنجليزية فقط (4-40)")
        for k in ("local", "remote"):
            ipaddress.ip_address(p[k])
        return p

    def make_l2tp(self):
        r = self._need()
        if not r:
            return
        try:
            p = self._l2()
            notes = l2tp_setup(r, p)
            self._say("✔ تم تفعيل L2TP/IPsec على الراوتر\n%s\n\nاليوزر: %s\nالباسوورد: %s\nIPsec secret: %s\n"
                      "عنوان الراوتر داخل النفق: %s\n\nاضغط «إنشاء اتصال في ويندوز» لإنشاء الاتصال تلقائياً، "
                      "ثم اختر نوع «Windows VPN» في تبويب الاتصال. افتح المنفذ UDP 500/1701/4500 للراوتر." % (
                          "\n".join("• " + n for n in notes), p["user"], p["pass"], p["psk"], p["local"]))
            self.app._log("تفعيل L2TP/IPsec على الراوتر", "in")
        except Exception as e:  # noqa: BLE001
            self._say("✘ فشل: %s" % e)

    def make_win(self):
        try:
            p = self._l2()
            ep = self._endpoint()
        except Exception as e:  # noqa: BLE001
            self._say("✘ %s" % e)
            return
        ps = ('Add-VpnConnection -Name "%s" -ServerAddress "%s" -TunnelType L2tp -L2tpPsk "%s" '
              '-AuthenticationMethod MSChapv2 -EncryptionLevel Required -SplitTunneling -Force') % (p["wname"], ep.split(":")[0], p["psk"])
        self.c["name"].set(p["wname"])
        self.c["user"].set(p["user"])
        self.c["pass"].set(p["pass"])
        self.c_type.set(VPN_TYPES[0])
        self.c_save.set(True)
        self.save_client(quiet=True)
        if os.name != "nt":
            self._say("هذا الجهاز ليس ويندوز. على ويندوز نفّذ في PowerShell:\n\n" + ps)
            return
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60,
                               creationflags=0x08000000)
            ok = r.returncode == 0
            self._say(("✔ أُنشئ اتصال ويندوز «%s». يمكنك الآن الضغط على «اتصال VPN» من تبويب الاتصال.\n"
                       "إن كان الراوتر خلف NAT نفّذ مرة واحدة كمسؤول ثم أعد التشغيل:\n"
                       'reg add HKLM\\SYSTEM\\CurrentControlSet\\Services\\PolicyAgent /v AssumeUDPEncapsulationContextOnSendRule /t REG_DWORD /d 2 /f'
                       % p["wname"]) if ok else "✘ فشل إنشاء الاتصال:\n" + (r.stderr or r.stdout))
        except Exception as e:  # noqa: BLE001
            self._say("✘ %s" % e)


if __name__ == "__main__":
    if "--whatsapp" in sys.argv:
        import wa_web
        wa_web.main()
        sys.exit(0)
    if os.name == "nt":
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:  # noqa: BLE001
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass
    App().mainloop()
