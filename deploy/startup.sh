#!/bin/bash
# Failure2Sim cloud VM startup script (runs as root on every boot; installs only the first time).
[ -f /var/log/f2s-startup.log ] && { echo "=== previous f2s log (last 40 lines) ==="; tail -40 /var/log/f2s-startup.log; } > /dev/ttyS0
exec > >(tee -a /var/log/f2s-startup.log) 2>&1     # file + stdout (the GCE script runner copies stdout to the serial console)
echo "=== f2s startup $(date -u) ==="
META=http://metadata.google.internal/computeMetadata/v1/instance/attributes
H="Metadata-Flavor: Google"
APP=/opt/f2s
VENV=/opt/f2s-venv

if [ ! -f "$APP/.installed" ] || [ ! -f "$APP/api.py" ] || ! "$VENV/bin/python" -c "import mujoco, starlette, lerobot" 2>/dev/null; then
  rm -f "$APP/.installed"
  echo "--- installing (first boot or previous install incomplete)"
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-pip python3-dev ffmpeg \
      libegl1 libegl-mesa0 libgl1 libgles2 libosmesa6 libglfw3 curl tar build-essential
  mkdir -p "$APP"
  BUCKET=$(curl -s -H "$H" "$META/f2s-bucket")
  echo "--- downloading package from gs://$BUCKET"
  gcloud storage cp "gs://$BUCKET/f2s.tar.gz" /tmp/f2s.tar.gz || gsutil cp "gs://$BUCKET/f2s.tar.gz" /tmp/f2s.tar.gz
  ls -la /tmp/f2s.tar.gz
  tar -xzf /tmp/f2s.tar.gz -C "$APP" && echo "--- unpacked: $(ls $APP | head -20 | tr '\n' ' ')"
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install --upgrade pip wheel
  "$VENV/bin/pip" install torch==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cpu
  "$VENV/bin/pip" install -r "$APP/deploy/requirements-cloud.txt"
  # Qualia CLI is optional: if it does not install, the cloud copy uses the cached Qualia results only
  ( "$VENV/bin/pip" install uv && HOME=/root "$VENV/bin/uv" tool install qualia-cli ) || echo "--- qualia CLI install failed (cached results only)"
  if [ -f "$APP/api.py" ] && "$VENV/bin/python" -c "import mujoco, starlette, lerobot"; then
    touch "$APP/.installed"; echo "--- install done $(date -u)"
  else
    echo "--- INSTALL INCOMPLETE $(date -u): will retry on next boot"
  fi
fi

# keys + access code from instance metadata (visible only to the project owner), never in the package
curl -s -H "$H" "$META/f2s-env" > "$APP/.env"
echo "F2S_ACCESS_CODE=$(curl -s -H "$H" "$META/f2s-access-code")" >> "$APP/.env"
chmod 600 "$APP/.env"

# safety net 1 (in addition to the GCP instance schedule): power off at 01:00 UTC on 29 Nov = 02:00 Copenhagen
echo "0 1 29 11 * root /sbin/shutdown -h now" > /etc/cron.d/f2s-stop

cat > /etc/systemd/system/f2s.service <<EOF
[Unit]
Description=Failure2Sim web API
After=network-online.target
[Service]
WorkingDirectory=$APP
Environment=F2S_HOST=0.0.0.0
Environment=PORT=8080
Environment=MUJOCO_GL=egl
Environment=PYTHONUNBUFFERED=1
Environment=HOME=/root
Environment=PATH=/root/.local/bin:$VENV/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=$VENV/bin/python api.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable f2s
systemctl restart f2s
echo "=== f2s service started $(date -u) ==="
