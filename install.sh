#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UDEV_DST="/etc/udev/rules.d/99-omen-max-45l-lcd.rules"
BIN_DST="/usr/local/bin/omen-lcd"
UNINSTALL=0

for arg in "$@"; do
    case "$arg" in
        --uninstall) UNINSTALL=1 ;;
        -h|--help)
            cat <<'EOF'
Usage: sudo ./install.sh [OPTIONS]

Options:
  --uninstall   Remove installed CLI launcher, udev rules, desktop entry, and systemd unit.
  -h, --help    Show this help message.
EOF
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 2
            ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    echo "Please run with sudo: sudo $0 $*" >&2
    exit 1
fi

TARGET_USER="${SUDO_USER:-$USER}"
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"

if [[ $UNINSTALL -eq 1 ]]; then
    echo "Removing OMEN MAX 45L LCD system files..."
    systemctl --user --machine="$TARGET_USER@.host" disable --now omen-max-45l-lcd.service 2>/dev/null || true
    rm -f "$BIN_DST" "$UDEV_DST"
    rm -f "$TARGET_HOME/.local/share/applications/omen-max-45l-lcd.desktop"
    rm -f "$TARGET_HOME/.config/systemd/user/default.target.wants/omen-max-45l-lcd.service"
    rm -f "$TARGET_HOME/.config/systemd/user/omen-max-45l-lcd.service"
    udevadm control --reload-rules
    udevadm trigger --subsystem-match=hidraw || true
    echo "Done."
    exit 0
fi

echo "==> Installing CLI executable: $BIN_DST"
chmod +x "$SCRIPT_DIR/omen-lcd"
cat > "$BIN_DST" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="$SCRIPT_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m omen_lcd.cli "\$@"
EOF
chmod 0755 "$BIN_DST"

echo "==> Ensuring $TARGET_USER is in plugdev group"
getent group plugdev >/dev/null || groupadd --system plugdev
usermod -aG plugdev "$TARGET_USER" || true

echo "==> Installing udev rules: $UDEV_DST"
install -m 0644 "$SCRIPT_DIR/udev/99-omen-max-45l-lcd.rules" "$UDEV_DST"
udevadm control --reload-rules
udevadm trigger --subsystem-match=hidraw --attr-match=idVendor=03f0 --attr-match=idProduct=7397 || true
udevadm trigger --subsystem-match=hidraw || true

echo "==> Installing desktop launcher for $TARGET_USER"
APP_DIR="$TARGET_HOME/.local/share/applications"
install -d -o "$TARGET_USER" -g "$TARGET_USER" "$APP_DIR"
install -m 0644 -o "$TARGET_USER" -g "$TARGET_USER" \
    "$SCRIPT_DIR/desktop/omen-max-45l-lcd.desktop" \
    "$APP_DIR/omen-max-45l-lcd.desktop"

echo "==> Installing systemd user service for $TARGET_USER"
UNIT_DIR="$TARGET_HOME/.config/systemd/user"
WANTS_DIR="$UNIT_DIR/default.target.wants"
install -d -o "$TARGET_USER" -g "$TARGET_USER" "$UNIT_DIR" "$WANTS_DIR"
install -m 0644 -o "$TARGET_USER" -g "$TARGET_USER" \
    "$SCRIPT_DIR/systemd/omen-max-45l-lcd.service" \
    "$UNIT_DIR/omen-max-45l-lcd.service"
ln -sfn "../omen-max-45l-lcd.service" "$WANTS_DIR/omen-max-45l-lcd.service"
chown -h "$TARGET_USER:$TARGET_USER" "$WANTS_DIR/omen-max-45l-lcd.service"

# Also reload & start immediately if user systemd session is active
if systemctl --user --machine="$TARGET_USER@.host" daemon-reload 2>/dev/null; then
    systemctl --user --machine="$TARGET_USER@.host" enable --now omen-max-45l-lcd.service 2>/dev/null || true
fi

cat <<EOF

Installation complete! No reboot needed.

Next steps (run as $TARGET_USER):
  1. Verify hardware & firmware detection:
       omen-lcd probe

  2. Launch the Ubuntu GNOME desktop control app:
       omen-lcd gui

  3. Enable automatic live telemetry on login:
       systemctl --user daemon-reload
       systemctl --user enable --now omen-max-45l-lcd.service

  4. Quick CLI examples:
       omen-lcd mode dual_temp --accent omen --brightness 80
       omen-lcd mode telemetry --accent cyan
       omen-lcd mode gauges
       omen-lcd mode clock
       omen-lcd image ~/Pictures/wallpaper.png
       omen-lcd gif ~/Pictures/anim.gif
       omen-lcd rotate 0
       omen-lcd brightness 60
       omen-lcd off
EOF
