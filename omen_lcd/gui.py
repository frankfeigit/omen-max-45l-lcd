"""Native Ubuntu GNOME (GTK4 + Libadwaita) GUI for HP OMEN MAX 45L CPU Cooler LCD."""

from __future__ import annotations

import io
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .config import (
    ACCENT_PRESETS,
    VALID_ROTATIONS,
    hex_to_rgb,
    load_config,
    normalize_hex,
    save_config,
)
from .daemon import (
    apply_once,
    enable_and_start_user_service,
    is_user_service_active,
    is_user_service_enabled,
    reload_user_service,
    stop_and_disable_user_service,
)
from .protocol import probe_hardware
from .sensors import TelemetryCollector
from .themes import apply_circular_preview_mask, render_frame_for_config

THEME_CHOICES: list[tuple[str, str]] = [
    ("dual_temp", "Dual Temp Ring (CPU & GPU)"),
    ("telemetry", "Full System Monitor (OMEN)"),
    ("gauges", "Arc Thermal Gauges"),
    ("clock", "Digital Clock & Temps"),
    ("image", "Custom Image (PNG/JPG/WEBP)"),
    ("gif", "Animated GIF"),
    ("off", "Screen Off"),
]

PRESET_LABELS: list[tuple[str, str, str, str]] = [
    ("omen", "OMEN Red", "E41E26", "FF6B35"),
    ("cyber", "Cyber", "E040FB", "00E5FF"),
    ("cyan", "Cyan", "00E5FF", "0066FF"),
    ("emerald", "Emerald", "00D084", "00E5FF"),
    ("amber", "Amber", "FFAA00", "FF3D00"),
    ("purple", "Purple", "A020F0", "FF2E93"),
    ("ice", "Ice", "E0F7FA", "00B0FF"),
    ("white", "White", "FFFFFF", "B0BEC5"),
]

SERVICE_UNIT = "omen-max-45l-lcd.service"


def _configure_cpu_rendering() -> None:
    """Force GTK4 to use CPU Cairo software rendering instead of Vulkan/OpenGL.

    Prevents the settings window from creating a Vulkan C+G context on the
    NVIDIA GPU (which would consume VRAM and show up as a python3 compute app
    in nvidia-smi, blocking exclusive-mode CUDA training/preflight checks).
    """
    os.environ.setdefault("GSK_RENDERER", "cairo")
    os.environ.setdefault("GDK_DISABLE", "vulkan,gl")


def _import_gtk():
    _configure_cpu_rendering()
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk

    return Gtk, Adw, Gdk, Gio, GLib


def _hex_to_rgba(Gdk, hex_col: str):
    r, g, b = hex_to_rgb(hex_col)
    rgba = Gdk.RGBA()
    rgba.red = r / 255.0
    rgba.green = g / 255.0
    rgba.blue = b / 255.0
    rgba.alpha = 1.0
    return rgba


def _rgba_to_hex(rgba) -> str:
    r = max(0, min(255, round(rgba.red * 255)))
    g = max(0, min(255, round(rgba.green * 255)))
    b = max(0, min(255, round(rgba.blue * 255)))
    return f"{r:02X}{g:02X}{b:02X}"


def launch_gui() -> int:
    Gtk, Adw, Gdk, Gio, GLib = _import_gtk()

    css = """
    .swatch-btn {
        min-width: 32px;
        min-height: 32px;
        border-radius: 16px;
        padding: 0;
        border: 2px solid alpha(@window_fg_color, 0.25);
    }
    .swatch-btn:hover {
        border-color: @window_fg_color;
    }
    .status-ok { color: #2ec27e; font-weight: 700; }
    .status-warn { color: #e5a50a; font-weight: 700; }
    .status-err { color: #e01b24; font-weight: 700; }
    .preview-frame {
        background: transparent;
        padding: 8px;
    }
    """
    for idx, (_key, _name, c1, c2) in enumerate(PRESET_LABELS):
        css += f".lcd-swatch-{idx} {{ background: linear-gradient(135deg, #{c1}, #{c2}); }}\n"

    class OmenLcdWindow(Adw.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="OMEN MAX 45L LCD Control")
            self.set_default_size(760, 720)
            self.cfg = load_config()
            self.collector = TelemetryCollector()
            self.started = time.monotonic()
            self._busy = False

            provider = Gtk.CssProvider()
            provider.load_from_data(css.encode("utf-8"))
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

            self._build_ui()
            self._sync_widgets_from_config()
            self._refresh_hardware_status()
            self._update_preview()
            GLib.timeout_add(1200, self._on_preview_tick)

        def _build_ui(self):
            toolbar_view = Adw.ToolbarView()
            header = Adw.HeaderBar()

            btn_refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Re-probe Hardware")
            btn_refresh.connect("clicked", lambda *_: self._refresh_hardware_status())
            header.pack_start(btn_refresh)

            self.btn_apply = Gtk.Button(label="Apply to LCD")
            self.btn_apply.add_css_class("suggested-action")
            self.btn_apply.connect("clicked", lambda *_: self._apply_current_config())
            header.pack_end(self.btn_apply)

            btn_off = Gtk.Button(label="Off")
            btn_off.connect("clicked", lambda *_: self._turn_off())
            header.pack_end(btn_off)

            toolbar_view.add_top_bar(header)

            scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
            clamp = Adw.Clamp(maximum_size=720, tightening_threshold=560)
            root_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=18,
                margin_top=16,
                margin_bottom=24,
                margin_start=16,
                margin_end=16,
            )

            # Top hero: live circular preview + hardware status
            hero_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
            hero_box.set_halign(Gtk.Align.CENTER)

            self.preview_picture = Gtk.Picture()
            self.preview_picture.set_size_request(240, 240)
            self.preview_picture.set_can_shrink(True)
            self.preview_picture.add_css_class("preview-frame")
            hero_box.append(self.preview_picture)

            info_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
            info_col.set_size_request(340, -1)

            self.lbl_hw_status = Gtk.Label(xalign=0, wrap=True)
            self.lbl_hw_status.set_text("Detecting HP OMEN LCD-PUMP...")
            info_col.append(self.lbl_hw_status)

            self.lbl_fw = Gtk.Label(xalign=0, wrap=True)
            self.lbl_fw.add_css_class("dim-label")
            info_col.append(self.lbl_fw)

            self.lbl_service = Gtk.Label(xalign=0, wrap=True)
            info_col.append(self.lbl_service)

            svc_btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_top=4)
            self.btn_svc_toggle = Gtk.Button(label="Start Background Service")
            self.btn_svc_toggle.connect("clicked", lambda *_: self._toggle_service())
            svc_btn_row.append(self.btn_svc_toggle)
            info_col.append(svc_btn_row)

            self.lbl_feedback = Gtk.Label(xalign=0, wrap=True, margin_top=4)
            self.lbl_feedback.add_css_class("dim-label")
            info_col.append(self.lbl_feedback)

            hero_box.append(info_col)
            root_box.append(hero_box)

            # Display Mode & Hardware Controls
            grp_display = Adw.PreferencesGroup(title="Display Settings")

            mode_names = Gtk.StringList.new([lbl for _, lbl in THEME_CHOICES])
            self.row_mode = Adw.ComboRow(title="Display Theme", model=mode_names)
            self.row_mode.connect("notify::selected", self._on_mode_changed)
            grp_display.add(self.row_mode)

            # Brightness slider
            row_bright = Adw.ActionRow(title="Backlight Brightness", subtitle="0% turns the panel off")
            self.lbl_bright = Gtk.Label(width_chars=4)
            self.scale_bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            self.scale_bright.set_size_request(210, -1)
            self.scale_bright.set_draw_value(False)
            self.scale_bright.connect("value-changed", self._on_brightness_changed)
            row_bright.add_suffix(self.scale_bright)
            row_bright.add_suffix(self.lbl_bright)
            grp_display.add(row_bright)

            # Rotation
            rot_names = Gtk.StringList.new([f"{r}°" for r in VALID_ROTATIONS])
            self.row_rotation = Adw.ComboRow(
                title="Screen Rotation",
                subtitle="0° matches standard upright OMEN MAX 45L pump orientation",
                model=rot_names,
            )
            self.row_rotation.connect("notify::selected", self._on_rotation_changed)
            grp_display.add(self.row_rotation)

            # Temperature unit
            unit_names = Gtk.StringList.new(["Celsius (°C)", "Fahrenheit (°F)"])
            self.row_unit = Adw.ComboRow(title="Temperature Unit", model=unit_names)
            self.row_unit.connect("notify::selected", self._on_unit_changed)
            grp_display.add(self.row_unit)

            root_box.append(grp_display)

            # Theme Colors
            grp_colors = Adw.PreferencesGroup(title="Accent Colors")

            row_swatches = Adw.ActionRow(title="Color Presets")
            swatch_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
            for idx, (key, name, c1, c2) in enumerate(PRESET_LABELS):
                b = Gtk.Button(tooltip_text=name)
                b.add_css_class("swatch-btn")
                b.add_css_class(f"lcd-swatch-{idx}")
                b.connect("clicked", lambda _btn, a=c1, z=c2: self._set_accent_pair(a, z))
                swatch_box.append(b)
            row_swatches.add_suffix(swatch_box)
            grp_colors.add(row_swatches)

            color_dialog = Gtk.ColorDialog(title="Choose Accent Color", with_alpha=False)
            row_pickers = Adw.ActionRow(title="Custom Gradient Colors", subtitle="Primary & Secondary accent")
            self.btn_c1 = Gtk.ColorDialogButton(dialog=color_dialog)
            self.btn_c1.connect("notify::rgba", self._on_custom_color_changed)
            self.btn_c2 = Gtk.ColorDialogButton(dialog=color_dialog)
            self.btn_c2.connect("notify::rgba", self._on_custom_color_changed)
            picker_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
            picker_box.append(self.btn_c1)
            picker_box.append(self.btn_c2)
            row_pickers.add_suffix(picker_box)
            grp_colors.add(row_pickers)

            root_box.append(grp_colors)

            # Custom Image & GIF Media
            grp_media = Adw.PreferencesGroup(title="Custom Media (Image / Animated GIF)")

            self.row_image = Adw.ActionRow(title="Static Image", subtitle="None selected")
            btn_pick_img = Gtk.Button(label="Browse…", valign=Gtk.Align.CENTER)
            btn_pick_img.connect("clicked", lambda *_: self._pick_file("image"))
            self.row_image.add_suffix(btn_pick_img)
            grp_media.add(self.row_image)

            self.row_gif = Adw.ActionRow(title="Animated GIF", subtitle="None selected")
            btn_pick_gif = Gtk.Button(label="Browse…", valign=Gtk.Align.CENTER)
            btn_pick_gif.connect("clicked", lambda *_: self._pick_file("gif"))
            self.row_gif.add_suffix(btn_pick_gif)
            grp_media.add(self.row_gif)

            fit_names = Gtk.StringList.new(["Cover (Fill Circle)", "Contain (Letterbox)"])
            self.row_fit = Adw.ComboRow(title="Media Scaling", model=fit_names)
            self.row_fit.connect("notify::selected", self._on_fit_changed)
            grp_media.add(self.row_fit)

            root_box.append(grp_media)

            clamp.set_child(root_box)
            scroller.set_child(clamp)
            toolbar_view.set_content(scroller)
            self.set_content(toolbar_view)

        def _sync_widgets_from_config(self):
            self._busy = True
            try:
                modes = [k for k, _ in THEME_CHOICES]
                mode = self.cfg.get("mode", "dual_temp")
                self.row_mode.set_selected(modes.index(mode) if mode in modes else 0)

                b = int(self.cfg.get("brightness", 80))
                self.scale_bright.set_value(b)
                self.lbl_bright.set_text(f"{b}%")

                rot = int(self.cfg.get("rotation", 0))
                self.row_rotation.set_selected(
                    VALID_ROTATIONS.index(rot) if rot in VALID_ROTATIONS else 0
                )

                self.row_unit.set_selected(1 if self.cfg.get("temp_unit") == "F" else 0)
                self.btn_c1.set_rgba(_hex_to_rgba(Gdk, self.cfg.get("accent_start", "E41E26")))
                self.btn_c2.set_rgba(_hex_to_rgba(Gdk, self.cfg.get("accent_end", "FF6B35")))

                img_p = self.cfg.get("image_path", "")
                self.row_image.set_subtitle(Path(img_p).name if img_p else "None selected")
                gif_p = self.cfg.get("gif_path", "")
                self.row_gif.set_subtitle(Path(gif_p).name if gif_p else "None selected")
                self.row_fit.set_selected(1 if self.cfg.get("image_fit") == "contain" else 0)
            finally:
                self._busy = False

        def _on_mode_changed(self, *_args):
            if self._busy:
                return
            idx = self.row_mode.get_selected()
            if 0 <= idx < len(THEME_CHOICES):
                self.cfg["mode"] = THEME_CHOICES[idx][0]
                self._update_preview()

        def _on_brightness_changed(self, scale):
            val = int(round(scale.get_value()))
            self.lbl_bright.set_text(f"{val}%")
            if not self._busy:
                self.cfg["brightness"] = val

        def _on_rotation_changed(self, *_args):
            if self._busy:
                return
            idx = self.row_rotation.get_selected()
            if 0 <= idx < len(VALID_ROTATIONS):
                self.cfg["rotation"] = VALID_ROTATIONS[idx]

        def _on_unit_changed(self, *_args):
            if self._busy:
                return
            self.cfg["temp_unit"] = "F" if self.row_unit.get_selected() == 1 else "C"
            self._update_preview()

        def _on_fit_changed(self, *_args):
            if self._busy:
                return
            self.cfg["image_fit"] = "contain" if self.row_fit.get_selected() == 1 else "cover"
            self._update_preview()

        def _set_accent_pair(self, c1: str, c2: str):
            self.cfg["accent_start"] = normalize_hex(c1)
            self.cfg["accent_end"] = normalize_hex(c2)
            self._busy = True
            try:
                self.btn_c1.set_rgba(_hex_to_rgba(Gdk, c1))
                self.btn_c2.set_rgba(_hex_to_rgba(Gdk, c2))
            finally:
                self._busy = False
            self._update_preview()

        def _on_custom_color_changed(self, *_args):
            if self._busy:
                return
            self.cfg["accent_start"] = _rgba_to_hex(self.btn_c1.get_rgba())
            self.cfg["accent_end"] = _rgba_to_hex(self.btn_c2.get_rgba())
            self._update_preview()

        def _pick_file(self, kind: str):
            dialog = Gtk.FileDialog(title="Select Image" if kind == "image" else "Select Animated GIF")
            flt = Gtk.FileFilter()
            if kind == "image":
                flt.set_name("Images (PNG, JPG, WEBP)")
                for pat in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp"):
                    flt.add_pattern(pat)
            else:
                flt.set_name("Animated GIFs")
                flt.add_pattern("*.gif")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(flt)
            dialog.set_filters(filters)

            def _on_done(dlg, res):
                try:
                    gfile = dlg.open_finish(res)
                except Exception:
                    return
                if not gfile:
                    return
                path = gfile.get_path()
                if not path:
                    return
                if kind == "image":
                    self.cfg["image_path"] = path
                    self.cfg["mode"] = "image"
                else:
                    self.cfg["gif_path"] = path
                    self.cfg["mode"] = "gif"
                self._sync_widgets_from_config()
                self._update_preview()

            dialog.open(self, None, _on_done)

        def _on_preview_tick(self) -> bool:
            if self.cfg.get("mode") in ("dual_temp", "telemetry", "gauges", "clock"):
                self._update_preview()
            return True

        def _update_preview(self):
            try:
                metrics = self.collector.snapshot()
                raw = render_frame_for_config(self.cfg, metrics, elapsed=time.monotonic() - self.started)
                masked = apply_circular_preview_mask(raw)
                buf = io.BytesIO()
                masked.save(buf, format="PNG")
                gbytes = GLib.Bytes.new(buf.getvalue())
                texture = Gdk.Texture.new_from_bytes(gbytes)
                self.preview_picture.set_paintable(texture)
            except Exception as exc:
                self.lbl_feedback.set_text(f"Preview error: {exc}")

        def _refresh_hardware_status(self):
            def _worker():
                info = probe_hardware()
                svc_active = is_user_service_active(SERVICE_UNIT)
                svc_enabled = is_user_service_enabled(SERVICE_UNIT)
                GLib.idle_add(self._apply_hardware_status, info, svc_active, svc_enabled)

            threading.Thread(target=_worker, daemon=True).start()

        def _apply_hardware_status(
            self, info: dict[str, Any], svc_active: bool, svc_enabled: bool
        ):
            for cls in ("status-ok", "status-warn", "status-err"):
                self.lbl_hw_status.remove_css_class(cls)

            if not info.get("found"):
                self.lbl_hw_status.set_text("HP OMEN LCD-PUMP (03f0:7397) not detected")
                self.lbl_hw_status.add_css_class("status-err")
                self.lbl_fw.set_text("Check internal USB header connection.")
            else:
                dev = info["devices"][0]
                if dev["writable"]:
                    self.lbl_hw_status.set_text(f"Connected: {dev['hid_name']} ({dev['hidraw_path']})")
                    self.lbl_hw_status.add_css_class("status-ok")
                    fw = " · ".join(dev["firmware"]) if dev["firmware"] else f"Serial {dev['serial']}"
                    self.lbl_fw.set_text(fw)
                else:
                    self.lbl_hw_status.set_text(
                        f"Detected at {dev['hidraw_path']} (permission needed)"
                    )
                    self.lbl_hw_status.add_css_class("status-warn")
                    self.lbl_fw.set_text("Run 'sudo ./install.sh' to install udev permissions.")

            if svc_active and svc_enabled:
                self.lbl_service.set_text("Background daemon: Running (auto-starts on reboot)")
                self.btn_svc_toggle.set_label("Stop Background Service")
            elif svc_active:
                self.lbl_service.set_text("Background daemon: Running (auto-start on reboot OFF)")
                self.btn_svc_toggle.set_label("Enable Auto-Start on Reboot")
            else:
                self.lbl_service.set_text("Background daemon: Stopped")
                self.btn_svc_toggle.set_label("Enable & Start Background Service")
            return False

        def _toggle_service(self):
            active = is_user_service_active(SERVICE_UNIT)
            enabled = is_user_service_enabled(SERVICE_UNIT)

            def _worker():
                save_config(self.cfg)
                if active and enabled:
                    _ok, msg = stop_and_disable_user_service(SERVICE_UNIT, disable=True)
                else:
                    _ok, msg = enable_and_start_user_service(SERVICE_UNIT)
                GLib.idle_add(self.lbl_feedback.set_text, msg)
                self._refresh_hardware_status()

            threading.Thread(target=_worker, daemon=True).start()

        def _apply_current_config(self):
            self.cfg = save_config(self.cfg)
            self.lbl_feedback.set_text("Applying to CPU cooler LCD...")

            def _worker():
                try:
                    if is_user_service_active(SERVICE_UNIT):
                        if not is_user_service_enabled(SERVICE_UNIT):
                            enable_and_start_user_service(SERVICE_UNIT)
                        reload_user_service(SERVICE_UNIT)
                        GLib.idle_add(
                            self.lbl_feedback.set_text,
                            "Saved & pushed live to background daemon (auto-starts on reboot)!",
                        )
                        self._refresh_hardware_status()
                    elif self.cfg.get("mode") != "off":
                        ok, msg = enable_and_start_user_service(SERVICE_UNIT)
                        if ok:
                            GLib.idle_add(
                                self.lbl_feedback.set_text,
                                "Applied! Background daemon enabled & running (auto-starts on reboot).",
                            )
                            self._refresh_hardware_status()
                        else:
                            n_bytes, n_pkts = apply_once(self.cfg)
                            GLib.idle_add(
                                self.lbl_feedback.set_text,
                                f"Sent 1 frame ({n_bytes} B / {n_pkts} pkts). Service error: {msg}",
                            )
                    else:
                        n_bytes, n_pkts = apply_once(self.cfg)
                        GLib.idle_add(
                            self.lbl_feedback.set_text,
                            f"LCD turned off ({n_bytes} B / {n_pkts} HID packets).",
                        )
                except Exception as exc:
                    GLib.idle_add(self.lbl_feedback.set_text, f"Apply failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()

        def _turn_off(self):
            self.cfg["mode"] = "off"
            self._sync_widgets_from_config()
            self._update_preview()
            self._apply_current_config()

    class OmenLcdApp(Adw.Application):
        def __init__(self):
            super().__init__(application_id="com.omenmax45l.LcdControl")

        def do_activate(self):
            win = self.props.active_window
            if not win:
                win = OmenLcdWindow(self)
            win.present()

    app = OmenLcdApp()
    return app.run(None)
