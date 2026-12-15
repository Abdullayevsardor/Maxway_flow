#!/usr/bin/env bash
# MAXWAY Flow — avtomatik deploy.
#
# systemd taymeri har 2 daqiqada ishga tushiradi (root sifatida):
#   1) GitHub'dan $BRANCH ni oladi; yangi commit bo'lmasa — hech narsa qilmaydi;
#   2) serverda qo'lda o'zgartirilgan fayl bo'lsa — TO'XTAYDI (hech narsani buzmaydi);
#   3) faqat fast-forward yangilaydi, Python sintaksisini tekshiradi;
#   4) requirements.txt o'zgargan bo'lsa — paketlarni o'rnatadi;
#   5) xizmatni qayta ishga tushiradi va tekshiradi; ishlamasa — eski
#      versiyaga qaytaradi.
# Jurnal: journalctl -t maxway-autodeploy
set -u

APP_DIR="${APP_DIR:-/var/www/maxway/Maxway_flow}"
BRANCH="${BRANCH:-claude/comment-attachments}"
SERVICE="${SERVICE:-maxway}"

log(){ echo "$*"; logger -t maxway-autodeploy -- "$*"; }

cd "$APP_DIR" || { log "papka topilmadi: $APP_DIR"; exit 1; }
exec 9>/run/maxway-autodeploy.lock
flock -n 9 || exit 0                      # oldingi ishga tushirish hali tugamagan

OWNER="$(stat -c %U "$APP_DIR")"
g(){ sudo -u "$OWNER" -H git -C "$APP_DIR" "$@"; }

g fetch -q origin "$BRANCH" || { log "git fetch xatosi ($BRANCH)"; exit 1; }
OLD="$(g rev-parse HEAD)"
NEW="$(g rev-parse FETCH_HEAD)"
[ "$OLD" = "$NEW" ] && exit 0
if ! g merge-base --is-ancestor "$OLD" "$NEW"; then
  log "serverdagi kod $BRANCH bilan bir chiziqda emas — deploy to'xtatildi (qo'lda tekshiring)"
  exit 1
fi
if [ -n "$(g status --porcelain --untracked-files=no)" ]; then
  log "serverda qo'lda o'zgartirilgan fayllar bor — deploy to'xtatildi: $(g status --porcelain --untracked-files=no | tr '\n' ' ')"
  exit 1
fi

# xizmat qaysi Python bilan ishlayotganini aniqlaymiz
EXE="$(systemctl show -p ExecStart --value "$SERVICE" | grep -o 'path=[^ ;]*' | head -1 | cut -d= -f2)"
case "$(basename "${EXE:-x}")" in
  python*) PY="$EXE" ;;
  *) if [ -n "${EXE:-}" ] && [ -x "$(dirname "$EXE")/python" ]; then PY="$(dirname "$EXE")/python"; else PY="$(command -v python3)"; fi ;;
esac
PORT="$(systemctl show -p ExecStart --value "$SERVICE" | grep -o -- '--port[ =][0-9]*' | grep -o '[0-9]*' | head -1)"
[ -z "$PORT" ] && PORT="$(systemctl show -p Environment --value "$SERVICE" | tr ' ' '\n' | sed -n 's/^PORT=//p' | head -1)"

rollback(){
  log "XATO: $1 — eski versiyaga ($OLD) qaytarilmoqda"
  g reset -q --hard "$OLD"
  systemctl restart "$SERVICE"
  exit 1
}

g merge -q --ff-only "$NEW" || { log "fast-forward bo'lmadi"; exit 1; }
"$PY" -m py_compile main.py app/*.py || rollback "Python sintaksis xatosi"
if ! g diff --quiet "$OLD" "$NEW" -- requirements.txt; then
  log "requirements.txt o'zgardi — paketlar o'rnatilmoqda"
  sudo -u "$(stat -c %U "$PY")" -H "$PY" -m pip install -q -r requirements.txt \
    || rollback "pip install xatosi"
fi

systemctl restart "$SERVICE"
sleep 15
systemctl is-active --quiet "$SERVICE" || rollback "xizmat ishga tushmadi"
if [ -n "$PORT" ] && command -v curl >/dev/null; then
  curl -fsS -o /dev/null --max-time 10 "http://127.0.0.1:$PORT/login" \
    || rollback "sayt javob bermadi (port $PORT)"
fi
log "deploy OK: ${OLD:0:7} → ${NEW:0:7} ($(g log -1 --format=%s "$NEW"))"
