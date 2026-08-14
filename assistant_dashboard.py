"""
assistant_dashboard.py - customtkinter dashboard for the voice assistant.

A fixed app shell: a left sidebar with four page buttons (Home,
Productivity, Lights, Settings) and a content area that swaps between
them. This replaced an earlier "floating draggable cards" layout - with
real pages instead of a customizable widget board, the content area is
just responsive (grid/pack fill+expand), so there's no manual drag,
resize-grip, or fullscreen-rescaling code to maintain anymore.

Styled after DIY "Magic Mirror" builds - true-black background, no
filled/bordered card surfaces, section labels as plain colored text
rather than pill badges, buttons as thin outlines rather than solid
fills. Everything is meant to read like text floating on glass, not a
conventional boxed "app" UI. The purple/cyan/pink accent trio is still
used, just sparingly - the animated status orb, slider/switch fills,
and small highlights, the way the reference photos use the occasional
colored badge or progress bar against otherwise monochrome text.

Pages:
  Home         - an animated Siri-style status orb, current weather,
                 a visual-only calendar, and the Spotify Now Playing card.
  Productivity - today's tasks, longer-term projects, and placeholder
                 spots for email/schoolwork (not wired up yet).
  Lights       - the full Aidot lights list (icon, on/off switch,
                 brightness + color sliders per bulb, plus an ALL LIGHTS
                 row) - unchanged from before, just given a full page.
  Settings     - volume (via pactl/PulseAudio), screen brightness (via
                 the Pi touchscreen's backlight - a no-op on Windows/WSL,
                 that's expected until this runs on the Pi), a
                 microphone mute switch, and a "clear conversation
                 memory" action (previously the transcript card's Clear
                 button - the live transcript itself was dropped from
                 the UI, Markus still speaks answers aloud as before).

A small status dot + label at the bottom of the sidebar mirrors the
Home page's orb state, so you can tell whether Markus is idle/
listening/thinking/speaking from any page.

Thread safety: assistant.py's audio pipeline runs on a background
thread, and the Spotify, weather, and lights widgets each poll on their
own background thread. Tkinter itself may only be touched from the main
thread, so set_state(), set_now_playing(), set_weather(), set_tasks(),
and set_lights() just drop a message on a queue; the window's own
after() loop drains that queue on the main thread.

Usage:
    from assistant_dashboard import Dashboard
    dash = Dashboard()
    dash.set_state("thinking")               # safe to call from any thread
    dash.set_now_playing("Song", "Artist", art_bytes_or_none)
    dash.set_weather(78, "Partly Cloudy", 45, 12)
    dash.run()                                # blocks - call on the main thread
"""

import calendar as calendar_module
import colorsys
import io
import math
import queue
import threading
import tkinter as tk
from datetime import date

import customtkinter as ctk
from PIL import Image, ImageDraw

import audio_settings
import lights_widget
import mic_control
import weather_widget

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")

# ---- palette: Magic Mirror-inspired - near-black, borderless, mostly
# white/gray text floating directly on black rather than filled colorful
# cards. Accent colors are used sparingly, for small highlights (icons,
# sliders, the state orb) the way the reference photos use the odd blue
# badge or colored progress bar against otherwise monochrome text. ----
BG = "#000000"                # window background - true black, mirror-style
CARD_BG = "#000000"           # panels/sidebar are flush with BG - no visible surface
CARD_BORDER = "#2a2a30"       # only used for the rare hairline separator
INPUT_BG = "#0a0a0a"          # barely-there well for text areas/sliders - just enough
                               # to hint "this is an interactive region"
HANDLE_FG = "#5a5a60"         # dim gray for secondary chrome/icons
TEXT_PRIMARY = "#f5f5f5"      # near-white
TEXT_SECONDARY = "#8a8a90"    # muted gray for subtitles

ACCENT_PURPLE = "#9B5DE5"
ACCENT_CYAN = "#22D3EE"
ACCENT_PINK = "#EC4899"
PILL_TEXT = "#000000"         # unused now that section labels are plain text, not
                               # filled pills - kept in case anything still fills

STATE_COLORS = {
    "idle": "#6b6b8f",
    "listening": ACCENT_PINK,
    "thinking": ACCENT_PURPLE,
    "speaking": ACCENT_CYAN,
}

STATE_LABELS = {
    "idle": "IDLE",
    "listening": "LISTENING",
    "thinking": "THINKING",
    "speaking": "SPEAKING",
}

# (page key, icon kind, label) - icons are hand-drawn line art (see
# _draw_nav_icon), not emoji characters. Color emoji like 🏠/✅/💡 often
# don't render at all once a specific font (e.g. "Segoe UI") is forced
# on the widget - Tk doesn't fall back to the emoji font the way native
# text rendering does - so drawing them ourselves sidesteps the whole
# font/glyph-availability problem, and matches the minimal Magic Mirror
# look better than colorful emoji would have anyway.
NAV_ITEMS = [
    ("home", "home", "Home"),
    ("productivity", "tasks", "Tasks"),
    ("lights", "lights", "Lights"),
    ("settings", "settings", "Settings"),
]

NAV_ICON_SIZE = 26


def _draw_nav_icon(canvas, kind, color):
    """Simple monochrome line-art icons, drawn directly on a small Canvas
    - no font/emoji dependency at all."""
    canvas.delete("all")
    w = NAV_ICON_SIZE
    cx, cy = w / 2, w / 2
    lw = 2

    if kind == "home":
        canvas.create_polygon(cx, cy - 9, cx - 9, cy - 1, cx + 9, cy - 1,
                              outline=color, fill="", width=lw, joinstyle="round")
        canvas.create_rectangle(cx - 6, cy - 1, cx + 6, cy + 8, outline=color, width=lw)
    elif kind == "tasks":
        canvas.create_rectangle(cx - 8, cy - 8, cx + 8, cy + 8, outline=color, width=lw)
        canvas.create_line(cx - 4, cy, cx - 1, cy + 3, cx + 5, cy - 4,
                           fill=color, width=lw, capstyle="round", joinstyle="round")
    elif kind == "lights":
        canvas.create_oval(cx - 7, cy - 10, cx + 7, cy + 4, outline=color, width=lw)
        canvas.create_line(cx - 3, cy + 4, cx - 3, cy + 9, fill=color, width=lw)
        canvas.create_line(cx + 3, cy + 4, cx + 3, cy + 9, fill=color, width=lw)
        canvas.create_line(cx - 3, cy + 9, cx + 3, cy + 9, fill=color, width=lw)
    elif kind == "settings":
        canvas.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, outline=color, width=lw)
        canvas.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, outline=color, width=lw)

SPOTIFY_ART_SIZE = 90


def _round_image(image, radius):
    """Returns a copy of image with rounded corners (alpha-masked)."""
    image = image.convert("RGBA")
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, image.size[0], image.size[1]],
                                            radius=radius, fill=255)
    image.putalpha(mask)
    return image


def _placeholder_art(size=SPOTIFY_ART_SIZE, radius=16):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, size, size], radius=radius,
                                           outline=(90, 90, 96, 255), width=1)
    return img


def _pill(parent, text, color, width=None):
    """A small bold, colored section label. Despite the name (kept from
    the old filled-badge version so call sites didn't all need renaming),
    this is now just plain colored uppercase text with no background -
    the Magic Mirror reference photos label sections ("KALENDER",
    "STROMVERBRAUCH") the same way: text floating on black, no chip."""
    kwargs = {"anchor": "w"}
    if width:
        kwargs["width"] = width
    return ctk.CTkLabel(parent, text=text, text_color=color, fg_color="transparent",
                         font=("Segoe UI", 11, "bold"), **kwargs)


class Panel(ctk.CTkFrame):
    """A plain content grouping - this app uses fixed pages, not floating/
    draggable widgets, and (per the Magic Mirror reference) doesn't use
    filled/bordered card surfaces at all. This is really just a Frame
    plus an optional section-label header; everything sits directly on
    the black background. Give it a title for an accent label, or leave
    it None if the page builds its own header (the calendar panel does,
    so its label can show the current month)."""

    def __init__(self, parent, title=None, title_color=ACCENT_PURPLE, **kwargs):
        kwargs.setdefault("fg_color", "transparent")
        super().__init__(parent, **kwargs)

        if title:
            _pill(self, title, title_color).pack(anchor="w", pady=(0, 12))

        self.content = ctk.CTkFrame(self, fg_color="transparent")
        self.content.pack(fill="both", expand=True)


class _LightRow(ctk.CTkFrame):
    """One row in the Lights page - built once per light (keyed by dev_id,
    or a sentinel for the 'ALL LIGHTS' row) and updated in place on every
    refresh rather than destroyed and rebuilt, so polling and post-action
    refreshes never flash the page or fight an in-progress slider drag.
    Uses real CTkSwitch/CTkSlider controls instead of hand-drawn canvases.

    A slider that's currently being dragged (mouse still down) is never
    overwritten by an incoming refresh, so it can't fight the user. The
    color slider also live-previews the chosen hue on the bulb icon while
    dragging, before any network call is sent (that only happens on
    release)."""

    def __init__(self, dashboard, parent, is_all):
        super().__init__(parent, fg_color="transparent")
        self.pack(fill="x", pady=(0, 16))
        self.dashboard = dashboard
        self.is_all = is_all
        self.dev_id = None

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x")

        self.icon = ctk.CTkFrame(top, width=16, height=16, corner_radius=8,
                                  fg_color=BG, border_width=1, border_color=HANDLE_FG)
        self.icon.pack(side="left")

        self.name_label = ctk.CTkLabel(top, text="", font=("Segoe UI", 13, "bold"),
                                        text_color=TEXT_PRIMARY, anchor="w")
        self.name_label.pack(side="left", padx=(8, 6), fill="x", expand=True)

        self.toggle = None
        if is_all:
            ctk.CTkButton(top, text="All On", width=58, height=24, corner_radius=12,
                          fg_color="transparent", border_width=1, border_color=ACCENT_CYAN,
                          text_color=ACCENT_CYAN, hover_color=INPUT_BG,
                          font=("Segoe UI", 10, "bold"),
                          command=lambda: dashboard._dispatch_light_action(
                              lambda: lights_widget.turn_on())).pack(side="right", padx=(4, 0))
            ctk.CTkButton(top, text="All Off", width=58, height=24, corner_radius=12,
                          fg_color="transparent", border_width=1, border_color=HANDLE_FG,
                          text_color=TEXT_SECONDARY, hover_color=INPUT_BG,
                          font=("Segoe UI", 10, "bold"),
                          command=lambda: dashboard._dispatch_light_action(
                              lambda: lights_widget.turn_off())).pack(side="right")
        else:
            self.toggle = ctk.CTkSwitch(top, text="", width=40, onvalue=1, offvalue=0,
                                         fg_color=INPUT_BG, progress_color=ACCENT_CYAN,
                                         button_color=TEXT_PRIMARY, button_hover_color=ACCENT_CYAN,
                                         command=self._on_toggle_click)
            self.toggle.pack(side="right")

        b_row = ctk.CTkFrame(self, fg_color="transparent")
        b_row.pack(fill="x", pady=(10, 0))
        b_head = ctk.CTkFrame(b_row, fg_color="transparent")
        b_head.pack(fill="x")
        ctk.CTkLabel(b_head, text="brightness", font=("Segoe UI", 10), text_color=TEXT_SECONDARY,
                     anchor="w").pack(side="left")
        self.b_value_label = ctk.CTkLabel(b_head, text="0%", font=("Segoe UI", 10),
                                           text_color=TEXT_SECONDARY, anchor="e")
        self.b_value_label.pack(side="right")
        self.b_scale = ctk.CTkSlider(b_row, from_=0, to=100, number_of_steps=100,
                                      fg_color=INPUT_BG, progress_color=ACCENT_CYAN,
                                      button_color=TEXT_PRIMARY, button_hover_color=ACCENT_CYAN,
                                      command=self._on_brightness_drag)
        self.b_scale.pack(fill="x", pady=(4, 0))
        self.b_scale._dragging = False
        self.b_scale.bind("<ButtonPress-1>", lambda e: setattr(self.b_scale, "_dragging", True), add="+")
        self.b_scale.bind("<ButtonRelease-1>", self._on_brightness_release, add="+")

        self.c_row = ctk.CTkFrame(self, fg_color="transparent")
        ctk.CTkLabel(self.c_row, text="color", font=("Segoe UI", 10), text_color=TEXT_SECONDARY,
                     anchor="w").pack(anchor="w", pady=(10, 0))
        self.c_scale = ctk.CTkSlider(self.c_row, from_=0, to=360, number_of_steps=360,
                                      fg_color=INPUT_BG, progress_color=ACCENT_PINK,
                                      button_color=ACCENT_PINK, button_hover_color=ACCENT_PURPLE,
                                      command=self._on_color_drag)
        self.c_scale.pack(fill="x", pady=(4, 0))
        self.c_scale._dragging = False
        self.c_scale.bind("<ButtonPress-1>", lambda e: setattr(self.c_scale, "_dragging", True), add="+")
        self.c_scale.bind("<ButtonRelease-1>", self._on_color_release, add="+")
        self._color_visible = False

    # ---- live preview while dragging (no network calls until release) ----

    def _on_brightness_drag(self, value):
        self.b_value_label.configure(text=f"{int(value)}%")

    def _on_color_drag(self, value):
        hue = float(value) % 360
        r, g, b = colorsys.hsv_to_rgb(hue / 360, 1.0, 1.0)
        hexcolor = "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))
        self.icon.configure(fg_color=hexcolor, border_color=hexcolor)

    # ---- user interaction -> dispatch to lights_widget, only on release ----

    def _on_toggle_click(self):
        turning_on = bool(self.toggle.get())
        dev_id = self.dev_id
        action = (lambda: lights_widget.turn_on(dev_id=dev_id)) if turning_on \
            else (lambda: lights_widget.turn_off(dev_id=dev_id))
        self.dashboard._dispatch_light_action(action)

    def _on_brightness_release(self, event):
        self.b_scale._dragging = False
        value = int(self.b_scale.get())
        dev_id = self.dev_id
        self.dashboard._dispatch_light_action(
            lambda: lights_widget.set_brightness(value, dev_id=dev_id))

    def _on_color_release(self, event):
        self.c_scale._dragging = False
        value = self.c_scale.get()
        dev_id = self.dev_id
        self.dashboard._dispatch_light_action(
            lambda: lights_widget.set_color(value, dev_id=dev_id))

    # ---- refresh from lights_widget.get_lights() ----
    # (named update_light, not update - CTkFrame already has a built-in
    # .update() and shadowing it would be asking for trouble)

    def update_light(self, light):
        self.dev_id = None if self.is_all else light["id"]
        self.name_label.configure(text=light["name"])

        lit = bool(light["on"])
        icon_color = light.get("color_hex") or ACCENT_CYAN
        if not self.c_scale._dragging:
            self.icon.configure(fg_color=icon_color if lit else CARD_BG,
                                 border_color=icon_color if lit else HANDLE_FG)

        if self.toggle is not None:
            if lit:
                self.toggle.select()
            else:
                self.toggle.deselect()

        if not self.b_scale._dragging:
            brightness = light["brightness"] or 0
            self.b_scale.set(brightness)
            self.b_value_label.configure(text=f"{brightness}%")

        supports_color = bool(light.get("supports_color"))
        if supports_color and not self._color_visible:
            self.c_row.pack(fill="x", pady=(0, 0))
            self._color_visible = True
        elif not supports_color and self._color_visible:
            self.c_row.pack_forget()
            self._color_visible = False
        if supports_color and not self.c_scale._dragging:
            self.c_scale.set(light.get("hue") or 0)


class Dashboard:
    def __init__(self, title="Markus"):
        self._queue = queue.Queue()
        self._state = "idle"
        self._frame = 0
        self._art_image = None
        self._last_art_image = None   # cached raw (unrounded) album art

        # Set this from assistant.py after construction, e.g.
        # dashboard.on_clear_requested = clear_requested.set - called when
        # Settings' "Clear conversation memory" button is clicked, so the
        # pipeline thread can also drop its in-memory history and the
        # saved memory file.
        self.on_clear_requested = None

        # Set this from assistant.py after construction - called when
        # Productivity's "Clear today" button is clicked, so the on-disk
        # task store can be updated (no pipeline-thread coordination
        # needed here, unlike on_clear_requested, since tasks aren't
        # held in any thread's in-memory state).
        self.on_clear_today_requested = None

        self.root = ctk.CTk()
        self.root.title(title)
        self.root.geometry("1150x760")
        self.root.minsize(900, 600)
        self.root.configure(fg_color=BG)

        self._is_fullscreen = False
        self.root.bind("<F11>", self._toggle_fullscreen)
        self.root.bind("<Escape>", self._exit_fullscreen)

        self._current_page = "home"
        self._nav_buttons = {}
        self._pages = {}

        self._build_shell()
        self._build_home_page()
        self._build_productivity_page()
        self._build_lights_page()
        self._build_settings_page()
        self._show_page("home")

        self._poll_queue()
        self._animate()
        threading.Thread(target=self._load_initial_settings, daemon=True).start()

    # ---------------- shell: sidebar + content area ----------------

    def _build_shell(self):
        # Flush with the content background (BG), not a distinct filled
        # surface - the Magic Mirror reference has no chrome at all, just
        # text on black. Selection is shown with colored text and a thin
        # accent bar, not a filled button box.
        sidebar = ctk.CTkFrame(self.root, width=110, corner_radius=0, fg_color=BG)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        self.fullscreen_button = ctk.CTkLabel(sidebar, text="⛶", font=("Segoe UI", 16),
                                               text_color=HANDLE_FG, fg_color="transparent",
                                               cursor="hand2")
        self.fullscreen_button.pack(pady=(16, 8))
        self.fullscreen_button.bind("<Button-1>", self._toggle_fullscreen, add="+")

        self._nav_bars = {}
        self._nav_icons = {}
        self._nav_kind = {key: kind for key, kind, _label in NAV_ITEMS}
        for key, kind, label in NAV_ITEMS:
            item = ctk.CTkFrame(sidebar, fg_color="transparent", cursor="hand2")
            item.pack(pady=6, padx=11, fill="x")
            bar = ctk.CTkFrame(item, width=3, fg_color="transparent")
            bar.pack(side="left", fill="y")
            self._nav_bars[key] = bar

            body = ctk.CTkFrame(item, fg_color="transparent")
            body.pack(side="left", fill="x", expand=True, ipady=6)

            icon = tk.Canvas(body, width=NAV_ICON_SIZE, height=NAV_ICON_SIZE, bg=BG,
                             highlightthickness=0, cursor="hand2")
            icon.pack(pady=(4, 4))
            _draw_nav_icon(icon, kind, TEXT_SECONDARY)
            self._nav_icons[key] = icon

            label_widget = ctk.CTkLabel(body, text=label, font=("Segoe UI", 11, "bold"),
                                        text_color=TEXT_SECONDARY, cursor="hand2")
            label_widget.pack()
            self._nav_buttons[key] = label_widget

            for widget in (item, body, icon, label_widget):
                widget.bind("<Button-1>", lambda e, k=key: self._show_page(k), add="+")

        status = ctk.CTkFrame(sidebar, fg_color="transparent")
        status.pack(side="bottom", pady=22)
        self.sidebar_dot = ctk.CTkFrame(status, width=12, height=12, corner_radius=6,
                                         fg_color=STATE_COLORS["idle"])
        self.sidebar_dot.pack()
        self.sidebar_state_label = ctk.CTkLabel(status, text="IDLE", font=("Segoe UI", 9, "bold"),
                                                 text_color=TEXT_SECONDARY)
        self.sidebar_state_label.pack(pady=(6, 0))

        self.content_area = ctk.CTkFrame(self.root, fg_color=BG, corner_radius=0)
        self.content_area.pack(side="left", fill="both", expand=True, padx=24, pady=24)

        for key, _icon, _label in NAV_ITEMS:
            page = ctk.CTkFrame(self.content_area, fg_color="transparent")
            page.place(relx=0, rely=0, relwidth=1, relheight=1)
            self._pages[key] = page

    def _show_page(self, key):
        self._current_page = key
        self._pages[key].tkraise()
        for k, btn in self._nav_buttons.items():
            selected = k == key
            color = ACCENT_CYAN if selected else TEXT_SECONDARY
            btn.configure(text_color=color)
            self._nav_bars[k].configure(fg_color=ACCENT_CYAN if selected else "transparent")
            _draw_nav_icon(self._nav_icons[k], self._nav_kind[k], color)

    # ---------------- Home page ----------------

    def _build_home_page(self):
        page = self._pages["home"]

        hero = ctk.CTkFrame(page, fg_color="transparent")
        hero.pack(fill="both", expand=True, pady=(0, 20))

        self.orb_canvas = tk.Canvas(hero, bg=BG, highlightthickness=0)
        self.orb_canvas.pack(fill="both", expand=True)
        self._orb_w, self._orb_h = 300, 260
        self.orb_canvas.bind("<Configure>", self._on_orb_configure)

        self.home_state_label = _pill(hero, "IDLE", STATE_COLORS["idle"], width=140)
        self.home_state_label.place(relx=0.5, rely=1.0, anchor="s", y=-8)

        row = ctk.CTkFrame(page, fg_color="transparent")
        row.pack(fill="x")

        weather_panel = Panel(row, title=weather_widget.LOCATION_NAME.upper(), title_color=ACCENT_PURPLE)
        weather_panel.pack(side="left", fill="both", expand=True, padx=(0, 12))
        w = weather_panel.content
        self.weather_temp_label = ctk.CTkLabel(w, text="--°", font=("Segoe UI", 28, "bold"),
                                                text_color=TEXT_PRIMARY, anchor="w")
        self.weather_temp_label.pack(anchor="w")
        self.weather_desc_label = ctk.CTkLabel(w, text="Waiting for data...", font=("Segoe UI", 11),
                                                text_color=TEXT_SECONDARY, wraplength=160,
                                                justify="left", anchor="w")
        self.weather_desc_label.pack(anchor="w", fill="x", pady=(0, 6))
        self.weather_details_label = ctk.CTkLabel(w, text="Humidity --%  ·  Wind -- mph",
                                                   font=("Segoe UI", 10), text_color=TEXT_SECONDARY,
                                                   wraplength=160, justify="left", anchor="w")
        self.weather_details_label.pack(anchor="w", fill="x")

        calendar_panel = Panel(row, title=None)
        calendar_panel.pack(side="left", fill="both", expand=True, padx=12)
        self._build_calendar(calendar_panel.content)

        spotify_panel = Panel(row, title="NOW PLAYING", title_color=ACCENT_CYAN)
        spotify_panel.pack(side="left", fill="both", expand=True, padx=(12, 0))
        sp = spotify_panel.content
        body = ctk.CTkFrame(sp, fg_color="transparent")
        body.pack(fill="both", expand=True)
        self.album_art_label = ctk.CTkLabel(body, text="", fg_color="transparent")
        self.album_art_label.pack(side="left", anchor="n")
        text_col = ctk.CTkFrame(body, fg_color="transparent")
        text_col.pack(side="left", fill="both", expand=True, padx=(12, 0))
        self.track_label = ctk.CTkLabel(text_col, text="Nothing playing", font=("Segoe UI", 13, "bold"),
                                         text_color=TEXT_PRIMARY, anchor="w", justify="left",
                                         wraplength=120)
        self.track_label.pack(fill="x", pady=(2, 2), anchor="n")
        self.artist_label = ctk.CTkLabel(text_col, text="", font=("Segoe UI", 10),
                                          text_color=TEXT_SECONDARY, anchor="w", justify="left",
                                          wraplength=120)
        self.artist_label.pack(fill="x", anchor="n")
        self._render_placeholder()

        forecast_panel = Panel(page, title="7-DAY FORECAST", title_color=ACCENT_PURPLE)
        forecast_panel.pack(fill="x", pady=(16, 0))
        strip = ctk.CTkFrame(forecast_panel.content, fg_color="transparent")
        strip.pack(fill="x")
        self._forecast_cols = []
        for _ in range(7):
            col = ctk.CTkFrame(strip, fg_color="transparent")
            col.pack(side="left", fill="both", expand=True)
            day_label = ctk.CTkLabel(col, text="--", font=("Segoe UI", 10, "bold"),
                                      text_color=TEXT_SECONDARY)
            day_label.pack(pady=(0, 4))
            temp_label = ctk.CTkLabel(col, text="--°", font=("Segoe UI", 15, "bold"),
                                       text_color=TEXT_PRIMARY)
            temp_label.pack()
            desc_label = ctk.CTkLabel(col, text="", font=("Segoe UI", 9), text_color=TEXT_SECONDARY,
                                       wraplength=90, justify="center")
            desc_label.pack(pady=(2, 0))
            self._forecast_cols.append((day_label, temp_label, desc_label))

    def _build_calendar(self, parent):
        today = date.today()
        _pill(parent, today.strftime("%B %Y").upper(), ACCENT_PINK,
              width=max(90, 11 * len(today.strftime("%B %Y")))).pack(anchor="w", pady=(0, 10))

        grid = ctk.CTkFrame(parent, fg_color="transparent")
        grid.pack(fill="both", expand=True)
        for col, letter in enumerate("SMTWTFS"):
            ctk.CTkLabel(grid, text=letter, font=("Segoe UI", 9, "bold"), text_color=TEXT_SECONDARY,
                         width=24).grid(row=0, column=col, pady=(0, 4))

        cal = calendar_module.Calendar(firstweekday=6)  # Sunday-first
        for row_i, week in enumerate(cal.monthdayscalendar(today.year, today.month), start=1):
            for col, day in enumerate(week):
                if day == 0:
                    continue
                is_today = day == today.day
                # No filled badge for today - just bolder, accent-colored
                # text, matching the reference photos' plain-text style.
                ctk.CTkLabel(grid, text=str(day), width=24, height=24,
                             fg_color="transparent",
                             text_color=ACCENT_CYAN if is_today else TEXT_PRIMARY,
                             font=("Segoe UI", 10, "bold" if is_today else "normal")
                             ).grid(row=row_i, column=col, pady=2)

    def _on_orb_configure(self, event):
        self._orb_w, self._orb_h = event.width, event.height
        self._draw_orb()

    def _draw_orb(self):
        c = self.orb_canvas
        w, h = self._orb_w, self._orb_h
        if w < 10 or h < 10:
            return
        c.delete("all")
        cx, cy = w / 2, h / 2
        base_r = min(w, h) * 0.24
        color = STATE_COLORS.get(self._state, "#6b6b8f")
        frame = self._frame

        if self._state == "listening":
            pulse = 0.18 * abs(math.sin(frame * 0.35))
        elif self._state == "thinking":
            pulse = 0.10 * math.sin(frame * 0.25)
        elif self._state == "speaking":
            pulse = 0.22 * abs(math.sin(frame * 0.55))
        else:
            pulse = 0.05 * math.sin(frame * 0.12)
        r = base_r * (1 + pulse)

        # Layered, phase-offset rings in the three accent colors approximate
        # a soft, blurred Siri-like blob (tkinter has no real blur/alpha).
        for i, ring_color in enumerate((ACCENT_PURPLE, ACCENT_CYAN, ACCENT_PINK)):
            offset = frame * 0.05 + i * 2.1
            ox = math.cos(offset) * base_r * 0.16
            oy = math.sin(offset) * base_r * 0.16
            c.create_oval(cx - r + ox, cy - r + oy, cx + r + ox, cy + r + oy,
                          outline=ring_color, width=max(2, int(base_r * 0.07)))

        core_r = r * 0.55
        c.create_oval(cx - core_r, cy - core_r, cx + core_r, cy + core_r,
                      fill=color, outline="")

    # ---------------- Productivity page ----------------

    def _build_productivity_page(self):
        page = self._pages["productivity"]
        row = ctk.CTkFrame(page, fg_color="transparent")
        row.pack(fill="both", expand=True)

        today_panel = Panel(row, title="TODAY", title_color=ACCENT_PINK)
        today_panel.pack(side="left", fill="both", expand=True, padx=(0, 12))
        self.today_text = ctk.CTkTextbox(today_panel.content, fg_color=INPUT_BG,
                                          text_color=TEXT_PRIMARY, wrap="word",
                                          corner_radius=10, border_width=0, font=("Segoe UI", 11))
        self.today_text.pack(fill="both", expand=True)
        self.today_text.tag_config("empty", foreground=TEXT_SECONDARY)

        ctk.CTkButton(today_panel.content, text="Clear today", height=30, corner_radius=10,
                      fg_color="transparent", border_width=1, border_color=ACCENT_PINK,
                      hover_color=INPUT_BG, text_color=ACCENT_PINK,
                      font=("Segoe UI", 10, "bold"), command=self._handle_clear_today_click).pack(
            fill="x", pady=(8, 0))

        project_panel = Panel(row, title="LONG-TERM PROJECTS", title_color=ACCENT_PURPLE)
        project_panel.pack(side="left", fill="both", expand=True, padx=12)
        self.project_text = ctk.CTkTextbox(project_panel.content, fg_color=INPUT_BG,
                                            text_color=TEXT_PRIMARY, wrap="word",
                                            corner_radius=10, border_width=0, font=("Segoe UI", 11))
        self.project_text.pack(fill="both", expand=True)
        self.project_text.tag_config("empty", foreground=TEXT_SECONDARY)

        right_col = ctk.CTkFrame(row, fg_color="transparent")
        right_col.pack(side="left", fill="both", expand=True, padx=(12, 0))

        email_panel = Panel(right_col, title="EMAIL", title_color=ACCENT_CYAN)
        email_panel.pack(fill="both", expand=True, pady=(0, 12))
        ctk.CTkLabel(email_panel.content, text="Coming soon", font=("Segoe UI", 11),
                     text_color=TEXT_SECONDARY).pack(expand=True)

        school_panel = Panel(right_col, title="SCHOOL WORK", title_color=ACCENT_CYAN)
        school_panel.pack(fill="both", expand=True, pady=(12, 0))
        ctk.CTkLabel(school_panel.content, text="Coming soon", font=("Segoe UI", 11),
                     text_color=TEXT_SECONDARY).pack(expand=True)

        self._render_tasks([])

    # ---------------- Lights page ----------------

    def _build_lights_page(self):
        page = self._pages["lights"]
        panel = Panel(page, title="LIGHTS", title_color=ACCENT_PURPLE)
        panel.pack(fill="both", expand=True)

        self.lights_list = ctk.CTkScrollableFrame(panel.content, fg_color="transparent")
        self.lights_list.pack(fill="both", expand=True)

        self._light_rows = {}          # dev_id (or "__all__") -> _LightRow, reused across refreshes
        self._lights_empty_label = None
        self._render_lights([])

    # ---------------- Settings page ----------------

    def _build_settings_page(self):
        page = self._pages["settings"]
        panel = Panel(page, title="SETTINGS", title_color=ACCENT_CYAN)
        panel.pack(fill="both", expand=True)
        c = panel.content

        # Volume
        v_head = ctk.CTkFrame(c, fg_color="transparent")
        v_head.pack(fill="x", pady=(4, 0))
        ctk.CTkLabel(v_head, text="Volume", font=("Segoe UI", 12, "bold"),
                     text_color=TEXT_PRIMARY, anchor="w").pack(side="left")
        self.volume_value_label = ctk.CTkLabel(v_head, text="--%", font=("Segoe UI", 11),
                                                text_color=TEXT_SECONDARY, anchor="e")
        self.volume_value_label.pack(side="right")
        self.volume_scale = ctk.CTkSlider(c, from_=0, to=100, number_of_steps=100,
                                           fg_color=INPUT_BG, progress_color=ACCENT_CYAN,
                                           button_color=TEXT_PRIMARY, button_hover_color=ACCENT_CYAN,
                                           command=self._on_volume_drag)
        self.volume_scale.set(70)
        self.volume_scale.pack(fill="x", pady=(6, 24))
        self.volume_scale.bind("<ButtonRelease-1>", self._on_volume_release, add="+")

        # Brightness
        b_head = ctk.CTkFrame(c, fg_color="transparent")
        b_head.pack(fill="x")
        ctk.CTkLabel(b_head, text="Screen Brightness", font=("Segoe UI", 12, "bold"),
                     text_color=TEXT_PRIMARY, anchor="w").pack(side="left")
        self.brightness_value_label = ctk.CTkLabel(b_head, text="--%", font=("Segoe UI", 11),
                                                    text_color=TEXT_SECONDARY, anchor="e")
        self.brightness_value_label.pack(side="right")
        self.brightness_scale = ctk.CTkSlider(c, from_=0, to=100, number_of_steps=100,
                                               fg_color=INPUT_BG, progress_color=ACCENT_PURPLE,
                                               button_color=TEXT_PRIMARY,
                                               button_hover_color=ACCENT_PURPLE,
                                               command=self._on_brightness_drag)
        self.brightness_scale.set(80)
        self.brightness_scale.pack(fill="x", pady=(6, 4))
        self.brightness_scale.bind("<ButtonRelease-1>", self._on_brightness_release, add="+")
        ctk.CTkLabel(c, text="Only takes effect on the Pi's touchscreen - no-op on Windows/WSL.",
                     font=("Segoe UI", 9), text_color=TEXT_SECONDARY, anchor="w").pack(
            anchor="w", pady=(0, 24))

        # Microphone mute
        mic_row = ctk.CTkFrame(c, fg_color="transparent")
        mic_row.pack(fill="x", pady=(0, 28))
        mic_text_col = ctk.CTkFrame(mic_row, fg_color="transparent")
        mic_text_col.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(mic_text_col, text="Microphone", font=("Segoe UI", 12, "bold"),
                     text_color=TEXT_PRIMARY, anchor="w").pack(anchor="w")
        self.mic_status_label = ctk.CTkLabel(mic_text_col, text="Listening for \"Hey Markus\"",
                                              font=("Segoe UI", 10), text_color=TEXT_SECONDARY,
                                              anchor="w")
        self.mic_status_label.pack(anchor="w")
        self.mic_switch = ctk.CTkSwitch(mic_row, text="Mute", onvalue=1, offvalue=0,
                                         fg_color=INPUT_BG, progress_color=ACCENT_PINK,
                                         button_color=TEXT_PRIMARY, button_hover_color=ACCENT_PINK,
                                         command=self._on_mic_toggle)
        self.mic_switch.pack(side="right")

        ctk.CTkButton(c, text="Clear conversation memory", height=36, corner_radius=12,
                      fg_color="transparent", border_width=1, border_color=ACCENT_PINK,
                      hover_color=INPUT_BG, text_color=ACCENT_PINK,
                      font=("Segoe UI", 11, "bold"), command=self._handle_clear_click).pack(
            fill="x", pady=(8, 0))

    def _on_volume_drag(self, value):
        self.volume_value_label.configure(text=f"{int(value)}%")

    def _on_volume_release(self, event):
        value = int(self.volume_scale.get())
        threading.Thread(target=audio_settings.set_volume, args=(value,), daemon=True).start()

    def _on_brightness_drag(self, value):
        self.brightness_value_label.configure(text=f"{int(value)}%")

    def _on_brightness_release(self, event):
        value = int(self.brightness_scale.get())
        threading.Thread(target=audio_settings.set_brightness, args=(value,), daemon=True).start()

    def _on_mic_toggle(self):
        muted = bool(self.mic_switch.get())
        mic_control.set_muted(muted)
        self.mic_status_label.configure(
            text="Microphone muted" if muted else "Listening for \"Hey Markus\"")

    def _load_initial_settings(self):
        """Runs once on a background thread at startup to read the real
        current volume/brightness (if available) so the sliders don't
        just show arbitrary defaults."""
        vol = audio_settings.get_volume()
        if vol is not None:
            self._queue.put(("volume", vol))
        bright = audio_settings.get_brightness()
        if bright is not None:
            self._queue.put(("brightness", bright))

    # ---------------- thread-safe public API ----------------

    def set_state(self, state: str):
        """Safe to call from any thread."""
        self._queue.put(("state", state))

    def add_transcript(self, speaker: str, text: str):
        """Safe to call from any thread. No-op - the dashboard no longer
        displays a live transcript (dropped in favor of the paged
        layout; Markus still speaks answers aloud). Kept so assistant.py
        doesn't need to change how it calls this."""
        pass

    def set_now_playing(self, name, artist, art_bytes):
        """Safe to call from any thread. Pass name=None to clear (nothing playing)."""
        self._queue.put(("spotify", name, artist, art_bytes))

    def set_weather(self, temp_f, description, humidity, wind_mph):
        """Safe to call from any thread. Any field can be None if unavailable."""
        self._queue.put(("weather", temp_f, description, humidity, wind_mph))

    def set_forecast(self, forecast):
        """Safe to call from any thread. forecast is a list of up to 7
        {"day", "temp_f", "description"} dicts from
        weather_widget.get_weekly_forecast(), oldest/soonest first."""
        self._queue.put(("forecast", forecast))

    def set_tasks(self, tasks):
        """Safe to call from any thread. tasks is a list of
        {"text": ..., "done": ..., "category": "today"|"project"} dicts."""
        self._queue.put(("tasks", tasks))

    def clear_transcript(self):
        """Safe to call from any thread. No-op - see add_transcript()."""
        pass

    def set_lights(self, lights):
        """Safe to call from any thread. lights is a list of dicts from
        lights_widget.get_lights()."""
        self._queue.put(("lights", lights))

    def close(self):
        """Safe to call from any thread. Closes the window."""
        self._queue.put(("close", None))

    def run(self):
        """Blocks until the window closes. Call this on the main thread only."""
        self.root.mainloop()

    # ---------------- fullscreen (F11, Escape, or the ⛶ button) ----------------
    # The content area is already responsive (fill/expand), so unlike the
    # old floating-card layout, fullscreen here is just the OS attribute -
    # no manual rescaling math needed.

    def _toggle_fullscreen(self, event=None):
        self._is_fullscreen = not self._is_fullscreen
        self.root.attributes("-fullscreen", self._is_fullscreen)

    def _exit_fullscreen(self, event=None):
        if self._is_fullscreen:
            self._is_fullscreen = False
            self.root.attributes("-fullscreen", False)

    # ---------------- internal, main-thread only ----------------

    def _poll_queue(self):
        try:
            while True:
                item = self._queue.get_nowait()
                if item[0] == "state":
                    self._state = item[1]
                    self._frame = 0
                    self._apply_state_visuals(STATE_LABELS.get(self._state, self._state.upper()),
                                              STATE_COLORS.get(self._state, "#6b6b8f"))
                elif item[0] == "spotify":
                    self._update_now_playing(item[1], item[2], item[3])
                elif item[0] == "weather":
                    self._update_weather(item[1], item[2], item[3], item[4])
                elif item[0] == "forecast":
                    self._render_forecast(item[1])
                elif item[0] == "tasks":
                    self._render_tasks(item[1])
                elif item[0] == "lights":
                    self._render_lights(item[1])
                elif item[0] == "volume":
                    self.volume_scale.set(item[1])
                    self.volume_value_label.configure(text=f"{item[1]}%")
                elif item[0] == "brightness":
                    self.brightness_scale.set(item[1])
                    self.brightness_value_label.configure(text=f"{item[1]}%")
                elif item[0] == "close":
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _apply_state_visuals(self, text, color):
        self.sidebar_dot.configure(fg_color=color)
        self.sidebar_state_label.configure(text=text)
        self.home_state_label.configure(text=text, text_color=color)

    def _update_now_playing(self, name, artist, art_bytes):
        if name is None:
            self.track_label.configure(text="Nothing playing")
            self.artist_label.configure(text="")
            self._last_art_image = None
            self._render_placeholder()
            return

        self.track_label.configure(text=name)
        self.artist_label.configure(text=artist or "")

        if art_bytes:
            self._last_art_image = Image.open(io.BytesIO(art_bytes)).convert("RGB")
            self._render_art(self._last_art_image)
        else:
            self._last_art_image = None
            self._render_placeholder()

    def _render_art(self, image):
        resized = image.resize((SPOTIFY_ART_SIZE, SPOTIFY_ART_SIZE))
        rounded = _round_image(resized, radius=14)
        self._art_image = ctk.CTkImage(light_image=rounded, dark_image=rounded,
                                        size=(SPOTIFY_ART_SIZE, SPOTIFY_ART_SIZE))
        self.album_art_label.configure(image=self._art_image, text="")

    def _render_placeholder(self):
        img = _placeholder_art()
        self._art_image = ctk.CTkImage(light_image=img, dark_image=img,
                                        size=(SPOTIFY_ART_SIZE, SPOTIFY_ART_SIZE))
        self.album_art_label.configure(image=self._art_image, text="")

    def _update_weather(self, temp_f, description, humidity, wind_mph):
        self.weather_temp_label.configure(text=f"{temp_f}°" if temp_f is not None else "--°")
        self.weather_desc_label.configure(text=description or "Unknown")
        h = f"{humidity}%" if humidity is not None else "--%"
        wd = f"{wind_mph} mph" if wind_mph is not None else "-- mph"
        self.weather_details_label.configure(text=f"Humidity {h}  ·  Wind {wd}")

    def _render_forecast(self, forecast):
        """Updates the 7 pre-built forecast columns in place - same
        in-place-update pattern as the lights rows, so a poll refresh never
        flashes the strip. Columns past len(forecast) are just blanked."""
        for i, (day_label, temp_label, desc_label) in enumerate(self._forecast_cols):
            if i < len(forecast):
                f = forecast[i]
                day_label.configure(text=(f.get("day") or "--").upper())
                temp_f = f.get("temp_f")
                temp_label.configure(text=f"{temp_f}°" if temp_f is not None else "--°")
                desc_label.configure(text=f.get("description") or "")
            else:
                day_label.configure(text="--")
                temp_label.configure(text="--°")
                desc_label.configure(text="")

    def _render_tasks(self, tasks):
        today = [t for t in tasks if not t.get("done") and t.get("category", "today") == "today"]
        projects = [t for t in tasks if not t.get("done") and t.get("category", "today") == "project"]
        self._fill_task_box(self.today_text, today, "Nothing due today.")
        self._fill_task_box(self.project_text, projects, "No long-term projects yet.")

    def _fill_task_box(self, box, items, empty_text):
        box.configure(state="normal")
        box.delete("1.0", "end")
        if not items:
            box.insert("end", empty_text, "empty")
        else:
            for t in items:
                box.insert("end", f"☐  {t['text']}\n")
        box.configure(state="disabled")

    def _dispatch_light_action(self, fn):
        """Runs fn() (a lights_widget call - turn_on/turn_off/set_brightness/
        set_color, all of which return an (ok, message) tuple) on a
        background thread so a slow or unreachable bulb never freezes the
        UI, then immediately pulls fresh state and pushes it back to the
        dashboard - rather than waiting on lights_poll_loop's next
        20-second sweep. Failures are printed - a slider "resetting itself"
        right after you release it, or an All On/All Off button that seems
        to do nothing, means the action failed; this is what tells you why."""
        def worker():
            ok, message = fn()
            if not ok:
                print(f"Lights widget: action failed - {message}")
            lights = lights_widget.get_lights()
            if lights is not None:
                self.set_lights(lights)
        threading.Thread(target=worker, daemon=True).start()

    def _render_lights(self, lights):
        """Updates existing _LightRow widgets in place and only creates or
        destroys rows when a light actually appears or disappears - never
        a full teardown/rebuild, so this can run on every poll without
        flashing or disturbing a slider mid-drag."""
        if not lights:
            for row in self._light_rows.values():
                row.destroy()
            self._light_rows = {}
            if self._lights_empty_label is None:
                self._lights_empty_label = ctk.CTkLabel(
                    self.lights_list, text="No lights found.", font=("Segoe UI", 11),
                    text_color=TEXT_SECONDARY, anchor="w")
                self._lights_empty_label.pack(anchor="w", pady=4)
            return

        if self._lights_empty_label is not None:
            self._lights_empty_label.destroy()
            self._lights_empty_label = None

        color_lights = [l for l in lights if l.get("supports_color")]
        avg_brightness = round(sum(l["brightness"] for l in lights) / len(lights))
        avg_hue = round(sum(l["hue"] for l in color_lights) / len(color_lights)) if color_lights else 0
        all_light = {"id": "__all__", "name": "ALL LIGHTS", "on": True,
                     "brightness": avg_brightness, "supports_color": bool(color_lights),
                     "hue": avg_hue, "color_hex": None}

        by_key = {"__all__": all_light}
        by_key.update({l["id"]: l for l in lights})

        # drop rows for lights that no longer exist
        for key in list(self._light_rows.keys()):
            if key not in by_key:
                self._light_rows.pop(key).destroy()

        for key, light in by_key.items():
            row = self._light_rows.get(key)
            if row is None:
                row = _LightRow(self, self.lights_list, is_all=(key == "__all__"))
                self._light_rows[key] = row
            row.update_light(light)

    def _handle_clear_click(self, event=None):
        """Settings page's 'Clear conversation memory' button - notifies
        assistant.py to drop its in-memory history and saved memory file."""
        if self.on_clear_requested:
            self.on_clear_requested()

    def _handle_clear_today_click(self, event=None):
        """Productivity page's 'Clear today' button - notifies assistant.py
        to wipe today's tasks from the on-disk store, then refreshes."""
        if self.on_clear_today_requested:
            self.on_clear_today_requested()

    def _animate(self):
        self._frame += 1
        self._draw_orb()
        self.root.after(180, self._animate)


if __name__ == "__main__":
    import time

    dash = Dashboard()

    def demo():
        time.sleep(1)
        dash.set_now_playing("Example Song Title", "Example Artist", None)
        dash.set_weather(78, "Partly Cloudy", 45, 12)
        dash.set_forecast([
            {"day": "Today", "temp_f": 78, "description": "Partly Cloudy"},
            {"day": "Tuesday", "temp_f": 82, "description": "Sunny"},
            {"day": "Wednesday", "temp_f": 75, "description": "Chance Showers"},
            {"day": "Thursday", "temp_f": 80, "description": "Sunny"},
            {"day": "Friday", "temp_f": 84, "description": "Sunny"},
            {"day": "Saturday", "temp_f": 79, "description": "Windy"},
            {"day": "Sunday", "temp_f": 77, "description": "Partly Cloudy"},
        ])
        dash.set_tasks([
            {"text": "Pick up dry cleaning", "done": False, "category": "today"},
            {"text": "Rewrite the season finale", "done": False, "category": "project"},
        ])
        dash.set_state("listening")
        time.sleep(2)
        dash.set_state("thinking")
        time.sleep(2)
        dash.set_state("speaking")
        time.sleep(2)
        dash.set_state("idle")

    threading.Thread(target=demo, daemon=True).start()
    dash.run()
