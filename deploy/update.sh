#!/bin/bash
# Update the running cloud copy with the latest package (keeps .env with keys + access code).
set -e
gcloud storage cp gs://f2s-deploy-379176995477/f2s.tar.gz /tmp/f2s.tar.gz -q
tar -xzf /tmp/f2s.tar.gz -C /opt/f2s
systemctl restart f2s
sleep 5
echo "SERVICE_STATE=$(systemctl is-active f2s)"
echo "NEW_TAGLINE_LINES=$(grep -c 'No guess' /opt/f2s/web/index.html)"
ls /opt/f2s/tools
