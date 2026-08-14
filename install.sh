#!/usr/bin/env bash
# One-command setup for the voice assistant on a fresh Raspberry Pi OS install.
#
# Run this ONCE after first boot, over SSH:
#   bash /boot/firmware/AI-Assistant/install.sh
#
# It copies this kit into your home directory, installs everything, and
# registers a systemd service so the assistant starts automatically on
# every boot from here on.

set -e

KIT_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$HOME/assistant"
USER_NAME="$(whoami)"

echo "==> Copying kit from $KIT_SRC to $APP_DIR"
mkdir -p "$APP_DIR"
cp -r "$KIT_SRC"/* "$APP_DIR"/
cd "$APP_DIR"

if [ ! -f ".env" ]; then
  echo "ERROR: .env not found in the kit. Copy .env.example to .env and set"
  echo "ANTHROPIC_API_KEY before running this script."
  exit 1
fi
# shellcheck disable=SC1091
source .env
if [ -z "$ANTHROPIC_API_KEY" ]; then
  echo "ERROR: ANTHROPIC_API_KEY is empty in .env. Set it and re-run."
  exit 1
fi

echo "==> Installing system packages"
sudo apt update
sudo apt install -y python3-venv python3-pip python3-tk portaudio19-dev alsa-utils curl tar

echo "==> Creating Python virtual environment"
python3 -m venv "$APP_DIR/env"
# shellcheck disable=SC1091
source "$APP_DIR/env/bin/activate"
pip install --upgrade pip
pip install -r requirements.txt

echo "==> Installing Piper (text-to-speech) if not already present"
if ! command -v "$APP_DIR/piper/piper" >/dev/null 2>&1; then
  mkdir -p "$APP_DIR/piper"
  ARCH="$(uname -m)"
  case "$ARCH" in
    aarch64) PIPER_ASSET="piper_linux_aarch64.tar.gz" ;;
    armv7l)  PIPER_ASSET="piper_linux_armv7l.tar.gz" ;;
    *)       PIPER_ASSET="piper_linux_x86_64.tar.gz" ;;
  esac
  echo "    Downloading $PIPER_ASSET ..."
  curl -L -o /tmp/piper.tar.gz \
    "https://github.com/rhasspy/piper/releases/latest/download/$PIPER_ASSET"
  tar -xzf /tmp/piper.tar.gz -C "$APP_DIR/piper" --strip-components=1
fi

WAKE_MODEL=$(find "$APP_DIR/wake_word" -name "*.onnx" 2>/dev/null | head -n1)
if [ -z "$WAKE_MODEL" ]; then
  echo "ERROR: no wake word .onnx model found in $APP_DIR/wake_word/"
  echo "Copy your trained model there before running this script."
  exit 1
fi

VOICE_MODEL=$(find "$APP_DIR/voices" -name "*.onnx" 2>/dev/null | head -n1)
if [ -z "$VOICE_MODEL" ]; then
  echo "ERROR: no Piper voice .onnx found in $APP_DIR/voices/"
  echo "Download one (e.g. en_US-lessac-medium.onnx + .json) from"
  echo "https://github.com/rhasspy/piper and drop both files in $APP_DIR/voices/"
  echo "before running this script."
  exit 1
fi

echo "==> Writing systemd service"
sudo tee /etc/systemd/system/assistant.service > /dev/null <<EOF
[Unit]
Description=Voice assistant
After=network.target sound.target

[Service]
ExecStart=$APP_DIR/env/bin/python $APP_DIR/assistant.py
WorkingDirectory=$APP_DIR
Environment=ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY
Environment=WAKE_MODEL_PATH=$WAKE_MODEL
Environment=PIPER_BIN=$APP_DIR/piper/piper
Environment=PIPER_VOICE=$VOICE_MODEL
Restart=always
User=$USER_NAME

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now assistant.service

echo ""
echo "==> Done. Assistant is installed and running as a service."
echo "    Check status with:  sudo systemctl status assistant.service"
echo "    Watch logs with:    sudo journalctl -u assistant.service -f"
