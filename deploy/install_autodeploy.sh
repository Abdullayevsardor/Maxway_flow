#!/usr/bin/env bash
# Avtomatik deployni BIR MARTA o'rnatish:
#   cd /var/www/maxway/Maxway_flow && sudo bash deploy/install_autodeploy.sh
# O'chirish:
#   sudo systemctl disable --now maxway-autodeploy.timer
set -eu
[ "$(id -u)" = 0 ] || { echo "sudo bilan ishga tushiring: sudo bash $0"; exit 1; }
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# qaysi GitHub branch'i deploy qilinadi (boshqasi kerak bo'lsa: sudo BRANCH=main bash ...)
BRANCH="${BRANCH:-claude/comment-attachments}"

install -m 755 "$APP_DIR/deploy/auto_deploy.sh" /usr/local/bin/maxway-autodeploy
cat > /etc/systemd/system/maxway-autodeploy.service <<UNIT
[Unit]
Description=MAXWAY Flow — GitHub'dan avtomatik deploy
After=network-online.target

[Service]
Type=oneshot
Environment=APP_DIR=$APP_DIR
Environment=BRANCH=$BRANCH
Environment=SERVICE=maxway
ExecStart=/usr/local/bin/maxway-autodeploy
UNIT
cat > /etc/systemd/system/maxway-autodeploy.timer <<'UNIT'
[Unit]
Description=MAXWAY Flow — har 2 daqiqada yangilanishni tekshirish

[Timer]
OnBootSec=2min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now maxway-autodeploy.timer
echo "✅ Avtomatik deploy yoqildi: $APP_DIR, branch: $BRANCH"
echo "   Jurnal: journalctl -t maxway-autodeploy -n 20"
/usr/local/bin/maxway-autodeploy || true
