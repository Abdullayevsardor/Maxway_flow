"""MAXWAY — ishlarni saqlash va ijrochilarga yo'naltirish tizimi (FastAPI)."""
import os
import json
import re
import hashlib
import hmac
import threading
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta, time as dtime
from typing import Optional, List

from fastapi import FastAPI, Depends, Request, Form, HTTPException, File, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, or_, text as sqltext
from sqlalchemy.orm import Session

from app.database import Base, engine, get_db, SessionLocal
from app import models, auth, iiko
from app.models import Role, Status, Priority

print(">>> [MAXWAY] create_all boshlandi", flush=True)
Base.metadata.create_all(bind=engine)
print(">>> [MAXWAY] create_all tugadi", flush=True)


def _ensure_columns():
    """Eski bazaga yetishmagan ustunlarни qo'shadi (SQLite + Postgres mos)."""
    from sqlalchemy import inspect as sa_inspect
    checks = [("attachments", "stage", "VARCHAR(10) DEFAULT 'request'"),
              ("requests", "subcategory_id", "INTEGER"),
              ("branches", "phone", "VARCHAR(40) DEFAULT ''"),
              ("branches", "director_name", "VARCHAR(120) DEFAULT ''"),
              ("branches", "tg_chat_ids", "TEXT DEFAULT ''"),
              ("notifications", "from_name", "VARCHAR(120)"),
              ("stop_entries", "resolved_at", "TIMESTAMP"),
              ("stop_entries", "supply_comment", "TEXT DEFAULT ''"),
              ("stop_entries", "supply_confirmed", "BOOLEAN DEFAULT FALSE"),
              ("stop_entries", "confirmed_by", "INTEGER"),
              ("stop_entries", "confirmed_at", "TIMESTAMP"),
              ("stop_entries", "updated_by", "INTEGER"),
              ("stop_entries", "updated_at", "TIMESTAMP"),
              ("stop_entries", "source", "VARCHAR(10) DEFAULT 'manual'"),
              ("branches", "iiko_terminal_id", "VARCHAR(64) DEFAULT ''"),
              ("branches", "iiko_org_id", "VARCHAR(64) DEFAULT ''"),
              ("branches", "iiko_terminal_name", "VARCHAR(160) DEFAULT ''"),
              ("branches", "iiko_synced_at", "TIMESTAMP"),
              ("branches", "work_from", "VARCHAR(5) DEFAULT ''"),
              ("branches", "work_to", "VARCHAR(5) DEFAULT ''"),
              ("users", "perms", "TEXT"),
              ("requests", "dep_number", "INTEGER"),
              ("attachments", "comment_id", "INTEGER"),
              ("attachments", "orig_name", "VARCHAR(255)")]
    try:
        insp = sa_inspect(engine)
        tables = insp.get_table_names()
        for table, col, ddl in checks:
            if table not in tables:
                continue
            cols = [c["name"] for c in insp.get_columns(table)]
            if col not in cols:
                with engine.begin() as conn:
                    conn.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                print(f">>> [MAXWAY] '{col}' ustuni '{table}' ga qo'shildi", flush=True)
    except Exception as e:
        print(">>> [MAXWAY] ensure_columns xato:", e, flush=True)


def _ensure_indexes():
    """Stop-list ro'yxati tez ochilishi uchun indekslar (SQLite + Postgres mos).
    create_all faqat yangi jadval yaratganda indeks qo'yadi — mavjud jadvalga qo'lda."""
    from sqlalchemy import inspect as sa_inspect
    idx = [("stop_entries", "ix_stop_entries_created_at", "created_at"),
           ("stop_entries", "ix_stop_entries_branch_id", "branch_id"),
           ("stop_entries", "ix_stop_entries_menu_item_id", "menu_item_id"),
           ("stop_entries", "ix_stop_entries_reason", "reason"),
           ("stop_entries", "ix_stop_entries_supply_confirmed", "supply_confirmed"),
           ("stop_entries", "ix_stop_entries_resolved", "resolved"),
           # ro'yxat doim (resolved + sana) bo'yicha o'qiladi — kompozit indeks
           ("stop_entries", "ix_stop_entries_resolved_created", "resolved, created_at"),
           ("stop_entries", "ix_stop_entries_source", "source"),
           ("menu_items", "ix_menu_items_ext_id", "ext_id"),
           ("branches", "ix_branches_iiko_terminal_id", "iiko_terminal_id")]
    try:
        insp = sa_inspect(engine)
        tables = insp.get_table_names()
        for table, name, cols in idx:
            if table not in tables:
                continue
            have = {i["name"] for i in insp.get_indexes(table)}
            if name in have:
                continue
            with engine.begin() as conn:
                conn.exec_driver_sql(
                    f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})")
            print(f">>> [MAXWAY] indeks '{name}' yaratildi", flush=True)
    except Exception as e:
        print(">>> [MAXWAY] ensure_indexes xato:", e, flush=True)


print(">>> [MAXWAY] ensure_columns boshlandi", flush=True)
_ensure_columns()
_ensure_indexes()
print(">>> [MAXWAY] ensure_columns tugadi", flush=True)


def _ensure_enum_values():
    """Postgres 'role' enum turiga yangi qiymatlarni (viewer) qo'shadi.
    Python enumga qiymat qo'shilsa, PG enum turi avtomatik yangilanmaydi."""
    try:
        if "postgres" not in str(engine.url):
            return  # SQLite'da enum matn sifatida — kerak emas
        from sqlalchemy import text
        conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            row = conn.execute(text(
                "SELECT t.typname FROM pg_type t JOIN pg_enum e ON e.enumtypid=t.oid "
                "WHERE e.enumlabel='executor' LIMIT 1")).first()
            if row:
                tname = row[0]
                for val in ("viewer", "kpp"):
                    conn.execute(text(f"ALTER TYPE {tname} ADD VALUE IF NOT EXISTS '{val}'"))
                print(f">>> [MAXWAY] enum '{tname}' ga viewer/kpp qo'shildi", flush=True)
        finally:
            conn.close()
    except Exception as e:
        print(">>> [MAXWAY] enum migratsiya xato:", e, flush=True)


_ensure_enum_values()


def _auto_seed():
    """Birinchi ishga tushishда (foydalanuvchи yo'q bo'lsa) demo ma'lumot yaratadi."""
    try:
        db = SessionLocal()
        has_user = db.query(models.User).first()
        db.close()
        if not has_user:
            import seed as _seed
            _seed.seed()
            print(">>> [MAXWAY] Demo ma'lumot yaratildi (auto-seed)", flush=True)
        else:
            print(">>> [MAXWAY] Foydalanuvchи bor — seed o'tkazib yuborildi", flush=True)
    except Exception as e:
        print(">>> [MAXWAY] auto-seed xato:", e, flush=True)


print(">>> [MAXWAY] auto_seed boshlandi", flush=True)
_auto_seed()
print(">>> [MAXWAY] auto_seed tugadi — ilova yaratilmoqda", flush=True)


def _admin_tools():
    """Startupда: barcha admin emaillarini ko'rsatadi va (ADMIN_RESET berilsa) parol tiklaydi.
    ADMIN_RESET formati: "email:yangiparol"  (masalan: a.ruzikulov@gmail.com:12345678)"""
    try:
        db = SessionLocal()
        # eski "На проверке" (on_check) zayavkalarni "В работе" (in_progress) ga o'tkazamiz
        try:
            n1 = db.query(models.Request).filter(models.Request.status == models.Status.on_check)\
                .update({models.Request.status: models.Status.in_progress}, synchronize_session=False)
            n2 = db.query(models.StatusHistory).filter(models.StatusHistory.status == models.Status.on_check)\
                .update({models.StatusHistory.status: models.Status.in_progress}, synchronize_session=False)
            if n1 or n2:
                db.commit()
                print(f">>> [MAXWAY] on_check ko'chirildi: zayavka={n1}, tarix={n2}", flush=True)
        except Exception as e:
            db.rollback()
            print(">>> [MAXWAY] on_check migratsiya xato:", e, flush=True)
        admins = db.query(models.User).filter(models.User.role == models.Role.admin).all()
        print(">>> [MAXWAY] Adminlar:", flush=True)
        for a in admins:
            print(f"      - {a.email}  (active={a.is_active})", flush=True)
        reset = os.environ.get("ADMIN_RESET", "").strip()
        if reset and ":" in reset:
            em, pw = reset.split(":", 1)
            em = em.lower().strip()
            u = db.query(models.User).filter(models.User.email == em).first()
            if u:
                u.hashed_password = auth.hash_password(pw)
                u.is_active = True
                db.commit()
                print(f">>> [MAXWAY] ✅ Parol tiklandi: {em}", flush=True)
            else:
                print(f">>> [MAXWAY] ⚠ ADMIN_RESET: '{em}' topilmadi", flush=True)
        db.close()
    except Exception as e:
        print(">>> [MAXWAY] admin_tools xato:", e, flush=True)


_admin_tools()

app = FastAPI(title="MAXWAY")
# Sahifalar gzip bilan ketadi — HTML/CSS/JS hajmi bir necha barobar kichrayadi,
# sekin mobil internetda sezilarli tezlanish. 800 baytdan kichik javoblarga
# tegilmaydi (siqish foydasidan ko'ra ortiqcha ish bo'lardi).
app.add_middleware(GZipMiddleware, minimum_size=800)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.middleware("http")
async def _no_cache(request: Request, call_next):
    """Sahifalar keshda saqlanmasin (eski qiymatlar ko'rinmasin). Statika keshlanaveradi."""
    response = await call_next(request)
    if not request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    elif request.url.path.startswith("/static/fonts/"):
        # shriftlar o'zgarmaydi — brauzer har sahifada qayta so'ramasin
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response
templates = Jinja2Templates(directory="templates")
print(">>> [MAXWAY] ilova tayyor ✅", flush=True)

STATUS_LABELS = {
    "new": "Новая", "approved": "Одобрена", "in_progress": "В работе",
    "done": "Выполнена", "rejected": "Отклонена",
}
PRIORITY_LABELS = {"low": "Низкий", "medium": "Средний", "high": "Высокий"}
ROLE_LABELS = {"admin": "АДМИН", "manager": "МЕНЕДЖЕР", "executor": "ИСПОЛНИТЕЛЬ", "client": "ЗАКАЗЧИК", "viewer": "ПРОСМОТР", "kpp": "КПП"}


def _protected_emails() -> set:
    """O'chirib bo'lmaydigan akkauntlar (bosh admin).
    MAXWAY_PROTECTED_EMAILS env orqali o'zgartirish mumkin (vergul bilan)."""
    raw = os.environ.get("MAXWAY_PROTECTED_EMAILS", "").strip()
    if not raw:
        raw = "a.ruzikulov@maxway.uz"
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def is_protected_user(u) -> bool:
    """Shu foydalanuvchini hech bir admin o'chira olmaydi."""
    return bool(u) and (u.email or "").lower() in _protected_emails()


PROTECTED_EMAILS = _protected_emails()
# Stop-list sabablari (spravochnik). Yangi yozuvlar shu ro'yxatdan tanlanadi.
REASON_LABELS = {
    # iiko sabab bermaydi — yangi yozuv shu kalit bilan tushadi, keyin odam aniqlaydi
    "not_set": "Причина не указана",
    "equipment_broken": "Сломалось оборудование",
    "supplier_no_product": "Нет продукта у поставщика",
    "wrong_order": "Неправильный заказ",
    "menu_removed": "Вывод из меню продукта",
    "sales_growth": "Рост продаж",
    "wrong_forecast": "Неправильный прогноз продаж",
    "supplier_late": "Поставщик опоздал",
    "supplier_stop": "На стопе у поставщика",
    "branch_no_order": "Не заказал филиал",
    "tech_problem": "Технический проблема",
}
CONFIRM_LABELS = {True: "ДА", False: "НЕТ"}
# iiko avtomatik yozuvi shu sabab bilan tushadi (keyin edit_stop ruxsatli odam aniqlaydi)
REASON_NOT_SET = "not_set"
# yozuv manbasi: iiko avtomatikasi yoki eski qo'lda kiritilgan yozuv
SOURCE_IIKO = "iiko"
SOURCE_MANUAL = "manual"
SOURCE_LABELS = {SOURCE_IIKO: "iiko (автоматически)", SOURCE_MANUAL: "вручную"}
# Stop-list ro'yxati: sahifalash va saralash
STOP_PAGE_SIZES = (10, 25, 50, 100)
STOP_PAGE_SIZE_DEFAULT = 25
# tashqi nom -> saralanadigan ustun (SQL injection'ga yopiq: faqat shu kalitlar)
STOP_SORT_FIELDS = {
    "created_at": lambda: models.StopEntry.created_at,
    "branch": lambda: models.Branch.name,
    "dish": lambda: models.MenuItem.name,
    "reason": lambda: models.StopEntry.reason,
    "comment": lambda: models.StopEntry.comment,
    "supply_confirmed": lambda: models.StopEntry.supply_confirmed,
    "supply_comment": lambda: models.StopEntry.supply_comment,
    "resolved_at": lambda: models.StopEntry.resolved_at,
}
# matn maydonlari uchun chegaralar (backend validatsiyasi)
STOP_COMMENT_MAX = 1000

templates.env.globals.update(
    STATUS_LABELS=STATUS_LABELS, PRIORITY_LABELS=PRIORITY_LABELS,
    ROLE_LABELS=ROLE_LABELS, REASON_LABELS=REASON_LABELS,
    CONFIRM_LABELS=CONFIRM_LABELS, STOP_PAGE_SIZES=STOP_PAGE_SIZES,
    SOURCE_LABELS=SOURCE_LABELS, REASON_NOT_SET=REASON_NOT_SET,
    confirm_label=lambda v: CONFIRM_LABELS[bool(v)],
    APP_NAME="MAXWAY", now=datetime.utcnow,
)


def current_user(request: Request, db: Session):
    return auth.get_current_user_optional(request, db)


# ---------- Telegram bot ----------
def get_bot_token() -> str:
    """Token: MAXWAY_BOT_TOKEN env yoki telegram_token.txt fayldan."""
    tok = os.environ.get("MAXWAY_BOT_TOKEN", "").strip()
    if not tok:
        try:
            with open("telegram_token.txt", encoding="utf-8") as f:
                tok = f.read().strip()
        except FileNotFoundError:
            tok = ""
    # Agar "MAXWAY_BOT_TOKEN=xxx" ko'rinishida yozilgan bo'lsa, faqat qiymatini olamiz
    if "=" in tok:
        tok = tok.split("=", 1)[1].strip()
    return tok


def get_app_url() -> str:
    """Loyiha manzili: MAXWAY_URL env yoki maxway_url.txt, aks holда localhost."""
    u = os.environ.get("MAXWAY_URL", "").strip()
    if not u:
        try:
            with open("maxway_url.txt", encoding="utf-8") as f:
                u = f.read().strip()
        except FileNotFoundError:
            u = ""
    return u or "http://127.0.0.1:8000"


def get_stop_bot_token() -> str:
    """Stop-list xabarlari uchun ALOHIDA bot tokeni (ixtiyoriy).
    MAXWAY_STOP_BOT_TOKEN env yoki stop_bot_token.txt fayldan.
    Sozlanmagan bo'lsa — asosiy bot (MAXWAY_BOT_TOKEN) ishlatiladi."""
    tok = os.environ.get("MAXWAY_STOP_BOT_TOKEN", "").strip()
    if not tok:
        try:
            with open("stop_bot_token.txt", encoding="utf-8") as f:
                tok = f.read().strip()
        except FileNotFoundError:
            tok = ""
    if "=" in tok:
        tok = tok.split("=", 1)[1].strip()
    return tok or get_bot_token()


def send_telegram(chat_id: str, text: str, button_url: str = "",
                  button_text: str = "Открыть MAXWAY", token: str = ""):
    """Telegramга xabar yuboradi (ixtiyoriy tugma bilan). Xatolik tinch o'tadi.
    `token` berilmasa — asosiy bot tokeni ishlatiladi."""
    token = token or get_bot_token()
    if not token or not chat_id:
        return
    try:
        params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
        if button_url:
            params["reply_markup"] = json.dumps(
                {"inline_keyboard": [[{"text": button_text, "url": button_url}]]})
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        data = urllib.parse.urlencode(params).encode()
        urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=8)
    except urllib.error.HTTPError as e:
        # Telegram sababni tanada aytadi: «chat not found», «bot was blocked» va h.k.
        # Ilgari hamma xato jim yutilardi va nega xabar kelmagani noma'lum qolardi.
        sabab = ""
        try:
            sabab = json.loads(e.read().decode()).get("description", "")
        except Exception:
            pass
        print(f">>> [MAXWAY] telegram {chat_id}: HTTP {e.code} {sabab}", flush=True)
    except Exception as e:
        print(f">>> [MAXWAY] telegram {chat_id}: {type(e).__name__}: {e}", flush=True)


def branch_chat_ids(db: Session, r: models.Request, creator=None) -> List[str]:
    """Zayavka filialiga tegishli barcha telegram chat_id lar (takrorsiz).
    Manba: zayavka egasining chat_id si + filialga yozilgan qo'shimcha ID lar."""
    ids, seen = [], set()

    def _add(cid):
        cid = (cid or "").strip()
        if cid and cid not in seen:
            seen.add(cid)
            ids.append(cid)

    if creator is None and r.created_by:
        creator = db.get(models.User, r.created_by)
    if creator:
        _add(creator.telegram_chat_id)
    br_id = r.branch_id or (creator.user_branch_id if creator else None)
    if br_id:
        b = db.get(models.Branch, br_id)
        raw = (b.tg_chat_ids or "") if b else ""
        for part in raw.replace(";", ",").replace("\n", ",").replace(" ", ",").split(","):
            _add(part)
    return ids


def get_stop_channel() -> str:
    """Stop-list xabarlari uchun umumiy kanal/guruh ID si (ixtiyoriy).
    MAXWAY_STOP_CHANNEL env yoki stop_channel.txt fayldan. Bo'sh — kanal ishlatilmaydi."""
    ch = os.environ.get("MAXWAY_STOP_CHANNEL", "").strip()
    if not ch:
        try:
            with open("stop_channel.txt", encoding="utf-8") as f:
                ch = f.read().strip()
        except FileNotFoundError:
            ch = ""
    if "=" in ch:
        ch = ch.split("=", 1)[1].strip()
    return ch


def _send_async(chat_ids, text: str, button_url: str = "", token: str = ""):
    """Xabarlarni fon oqimida yuboradi — foydalanuvchi sahifasi kutib qolmasin."""
    ids = [c for c in chat_ids if c]
    if not ids:
        return
    import threading

    def _run():
        for cid in ids:
            send_telegram(cid, text, button_url=button_url, token=token)

    threading.Thread(target=_run, daemon=True).start()


def base_requests(db: Session, user):
    """Klient → o'z filiali; bo'limga biriktirilgan admin/menejer/ijrochi → faqat o'z bo'limi;
    bo'limsiz admin (категория = —) → barcha zayavkalar (bosh admin)."""
    q = db.query(models.Request)
    if user.role == Role.client:
        q = q.filter(models.Request.branch_id == user.user_branch_id)
    elif user.role == Role.kpp:
        ids = [b.id for b in user.visible_branches]
        q = q.filter(models.Request.branch_id.in_(ids if ids else [-1]))
    elif user.role in (Role.admin, Role.manager, Role.executor) and user.department_id:
        q = q.filter(models.Request.department_id == user.department_id)
        sub_ids = user_subcat_ids(user)
        if sub_ids is not None:
            q = q.filter(models.Request.subcategory_id.in_(sub_ids))
    return q


def user_subcat_ids(user):
    """Xodimga admin biriktirgan podkategoriyalar.

    None — cheklov yo'q (kategoriyadagi barcha zayavkalar). Cheklov faqat
    bo'limga biriktirilgan admin/menejer/ijrochiga ta'sir qiladi va faqat
    o'z bo'limiga tegishli podkategoriyalar hisobga olinadi."""
    if user is None or not user.department_id \
            or user.role not in (Role.admin, Role.manager, Role.executor):
        return None
    ids = [s.id for s in user.subcategories if s.department_id == user.department_id]
    return ids or None


def can_see_request(user, r) -> bool:
    """Bo'lim va podkategoriya bo'yicha xodim zayavkani ko'ra oladimi."""
    if user.role in (Role.admin, Role.manager, Role.executor) and user.department_id \
            and r.department_id != user.department_id:
        return False
    sub_ids = user_subcat_ids(user)
    if sub_ids is not None and r.subcategory_id not in sub_ids:
        return False
    return True


def scoped_executors(db: Session, user):
    """Biriktirish uchun ijrochilar: bo'limga biriktirilgan admin/menejer faqat
    o'z bo'limidagi ijrochilarni ko'radi; bo'limsiz admin — hammasini."""
    q = db.query(models.User).filter(models.User.is_active == True)
    if user.role in (Role.admin, Role.manager, Role.executor) and user.department_id:
        q = q.filter(models.User.department_id == user.department_id)
    return q.all()


def scoped_branches(db: Session, user):
    """Filtrlar uchun filiallar ro'yxati.
    КПП — faqat admin biriktirgan filiallar; qolganlar — barchasi."""
    q = db.query(models.Branch)
    vis = kpp_visible_ids(user)
    if vis is not None:
        q = q.filter(models.Branch.id.in_(vis if vis else [-1]))
    return q.order_by(models.Branch.name).all()


def scoped_departments(db: Session, user):
    """Bo'limga biriktirilgan admin/ijrochi faqat o'z bo'limini ko'radi."""
    q = db.query(models.Department)
    if user.role in (Role.admin, Role.manager, Role.executor) and user.department_id:
        q = q.filter(models.Department.id == user.department_id)
    return q.all()


def display_name(u):
    """Filial (client) bo'lsa — direktor ismi, aks holda full_name."""
    if u and u.role == Role.client and u.branch and u.branch.director_name:
        return u.branch.director_name
    return u.full_name if u else "—"


def _status_counts(q, fn=func) -> dict:
    """{status_nomi: soni} — bitta GROUP BY so'rovi.

    Ilgari har bir status uchun alohida COUNT ketardi (dashboardда 5 ta,
    /requests da 7 ta). Kalit doim matn: SQLite Status.new ni matn, Postgres
    esa enum obyekti qilib qaytaradi."""
    rows = (q.with_entities(models.Request.status, fn.count(models.Request.id))
            .group_by(models.Request.status).all())
    return {(k.value if hasattr(k, "value") else str(k)): n for k, n in rows if k is not None}


def add_history(db: Session, req: models.Request, status: models.Status, note=""):
    db.add(models.StatusHistory(request_id=req.id, status=status, note=note))


# ===================== AUTH =====================
@app.get("/", response_class=HTMLResponse)
def root(request: Request, db: Session = Depends(get_db)):
    return RedirectResponse("/dashboard" if current_user(request, db) else "/login", 302)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if current_user(request, db):
        return RedirectResponse("/dashboard", 302)
    return templates.TemplateResponse(request, "login.html", {"request": request})


@app.post("/login")
def login_submit(request: Request, email: str = Form(...), password: str = Form(...),
                 db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == email.lower()).first()
    if not user or not auth.verify_password(password, user.hashed_password):
        return templates.TemplateResponse(request, "login.html",
            {"request": request, "error": "Неверный email или пароль"}, status_code=401)
    # o'chirilgan (is_active=false) akkaunt kira olmaydi — ilgari parol to'g'ri
    # bo'lsa kiraverardi va «o'chirish» faqat ro'yxatdan yashirardi
    if auth.is_disabled(user):
        return templates.TemplateResponse(request, "login.html",
            {"request": request, "error": "Аккаунт отключён. Обратитесь к администратору"},
            status_code=403)
    token = auth.create_access_token(user.id)
    resp = RedirectResponse("/dashboard", 302)
    resp.set_cookie(auth.COOKIE_NAME, token, httponly=True, max_age=7200,
                    samesite="lax")
    return resp


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request, db: Session = Depends(get_db)):
    deps = db.query(models.Department).all()
    return templates.TemplateResponse(request, "register.html",
        {"request": request, "departments": deps})


@app.post("/register")
def register_submit(request: Request, full_name: str = Form(...), email: str = Form(...),
                    password: str = Form(...), department_id: Optional[int] = Form(None),
                    db: Session = Depends(get_db)):
    email = email.lower().strip()
    if db.query(models.User).filter(models.User.email == email).first():
        deps = db.query(models.Department).all()
        return templates.TemplateResponse(request, "register.html",
            {"request": request, "departments": deps,
             "error": "Bu email allaqachon ro'yxatdan o'tgan"}, status_code=400)
    # Ochiq ro'yxatdan o'tish: bo'limni odam o'zi tanlaydi. «Снабжение» ni
    # tanlasa, rol standarti bo'yicha butun stop-list huquqlari ochilib ketardi
    # (ko'rish, tahrirlash, tasdiqlash). Shuning uchun yangi akkauntga stop-list
    # ruxsatlari ANIQ yopiq yoziladi — keraklisini admin panelda ochadi.
    new_perms = json.dumps({k: False for k in PERMISSION_KEYS
                            if k.endswith("_stop") or k in ("manage_menu", "view_analytics")})
    user = models.User(full_name=full_name.strip(), email=email,
                       hashed_password=auth.hash_password(password),
                       role=Role.executor, department_id=department_id,
                       perms=new_perms)
    db.add(user); db.commit(); db.refresh(user)
    token = auth.create_access_token(user.id)
    resp = RedirectResponse("/dashboard", 302)
    resp.set_cookie(auth.COOKIE_NAME, token, httponly=True, max_age=7200,
                    samesite="lax")
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", 302)
    resp.delete_cookie(auth.COOKIE_NAME)
    return resp


# ===================== DASHBOARD =====================
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db),
              department_id: str = "", subcategory_id: str = "", assignee: str = "",
              customer: str = "", date_from: str = "", date_to: str = "", unassigned: str = "",
              month: str = "", branch_id: str = ""):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    q = base_requests(db, user)
    from sqlalchemy import func as _func
    dep_counts = dict(q.with_entities(models.Request.department_id, _func.count(models.Request.id))
                      .group_by(models.Request.department_id).all())
    # statuslar bo'yicha sanoq — bitta so'rov (ilgari har biriga alohida COUNT edi)
    st_counts = _status_counts(q, _func)
    # КПП uchun: zayavkalar filial va kategoriya bo'yicha guruhlangan
    kpp_groups = None
    if user.role == Role.kpp:
        tmp = {}
        for r in q.order_by(models.Request.created_at.desc()).all():
            bn = r.branch_obj.name if r.branch_obj else (r.branch or "—")
            cn = r.department.name if r.department else "—"
            tmp.setdefault(bn, {}).setdefault(cn, []).append(r)
        kpp_groups = [{"branch": bn,
                       "cats": [{"cat": cn, "reqs": tmp[bn][cn]} for cn in sorted(tmp[bn])]}
                      for bn in sorted(tmp)]

    # ---- Filtrlar (dashboardda) ----
    f_dep = int(department_id) if str(department_id).isdigit() else None
    f_sub = int(subcategory_id) if str(subcategory_id).isdigit() else None
    f_asg = int(assignee) if str(assignee).isdigit() else None
    f_branch = int(branch_id) if str(branch_id).isdigit() else None
    fq = base_requests(db, user)
    if f_dep:
        fq = fq.filter(models.Request.department_id == f_dep)
    if f_sub:
        fq = fq.filter(models.Request.subcategory_id == f_sub)
    if f_asg:
        fq = fq.filter(models.Request.assignees.any(models.User.id == f_asg))
    if f_branch:
        fq = fq.filter(models.Request.branch_id == f_branch)
    if customer.strip():
        fq = fq.filter(models.Request.customer_name.ilike(f"%{customer.strip()}%"))
    if unassigned:
        fq = fq.filter(~models.Request.assignees.any(),
                       models.Request.status.notin_([Status.done, Status.rejected]))
    if month.strip():
        try:
            m0 = datetime.strptime(month.strip(), "%Y-%m")
            m1 = m0.replace(year=m0.year + 1, month=1) if m0.month == 12 else m0.replace(month=m0.month + 1)
            fq = fq.filter(models.Request.created_at >= m0, models.Request.created_at < m1)
        except ValueError:
            pass
    if date_from.strip():
        try:
            fq = fq.filter(models.Request.created_at >= datetime.strptime(date_from.strip(), "%Y-%m-%d"))
        except ValueError:
            pass
    if date_to.strip():
        try:
            fq = fq.filter(models.Request.created_at < datetime.strptime(date_to.strip(), "%Y-%m-%d") + timedelta(days=1))
        except ValueError:
            pass
    any_filter = bool(f_dep or f_sub or f_asg or f_branch or customer.strip() or unassigned or month.strip() or date_from.strip() or date_to.strip())
    # natijalar paneli faqat filtr qo'yilganda ko'rsatiladi — aks holda butun
    # jadvalni o'qib, keyin tashlab yuborardik
    filtered = fq.order_by(models.Request.created_at.desc()).all() if any_filter else []

    # bo'lim -> podkategoriyalar (dinamik filtr uchun)
    subcats_map = {}
    _my_subs = user_subcat_ids(user)
    for d in scoped_departments(db, user):
        subcats_map[d.id] = [{"id": s.id, "name": s.name} for s in d.subcategories
                             if _my_subs is None or s.id in _my_subs]
    # zakazchiklar ro'yxati (datalist uchun)
    customers = [c[0] for c in base_requests(db, user).with_entities(models.Request.customer_name)
                 .filter(models.Request.customer_name != "").distinct().all() if c[0]]
    _today = datetime.utcnow() + timedelta(hours=5)
    month_start = _today.replace(day=1).strftime("%Y-%m-%d")
    today_str = _today.strftime("%Y-%m-%d")
    cur_month = _today.strftime("%Y-%m")

    ctx = {
        "request": request, "user": user, "active": "dashboard",
        "total": sum(st_counts.values()),
        "new": st_counts.get("new", 0),
        "in_progress": st_counts.get("in_progress", 0),
        "done": st_counts.get("done", 0),
        "unassigned": q.filter(~models.Request.assignees.any(),
                               ~models.Request.status.in_([Status.done, Status.rejected])).count(),
        "departments": scoped_departments(db, user),
        "dep_counts": dep_counts,
        "kpp_groups": kpp_groups,
        "recent": q.order_by(models.Request.created_at.desc()).limit(10).all(),
        # filtr
        "filtered": filtered, "any_filter": any_filter,
        "executors": scoped_executors(db, user),
        "subcats_map": subcats_map,
        "f_dep": f_dep, "f_sub": f_sub, "f_asg": f_asg,
        "f_customer": customer, "f_date_from": date_from, "f_date_to": date_to,
        "f_unassigned": unassigned, "f_month": month,
        "customers": sorted(customers), "month_start": month_start, "today_str": today_str,
        "cur_month": cur_month,
        "branches": scoped_branches(db, user),
        "f_branch": f_branch,
    }
    return templates.TemplateResponse(request, "dashboard.html", ctx)


# ===================== ZAYAVKALAR =====================
@app.get("/requests", response_class=HTMLResponse)
def requests_page(request: Request, department_id: str = "",
                  status: Optional[str] = None, q: Optional[str] = None,
                  subcategory_id: str = "", date_from: str = "", date_to: str = "",
                  customer: str = "", assignee: str = "", branch_id: str = "",
                  unassigned: str = "", ok: str = "", err: str = "",
                  db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    # bo'sh qatorlarni xavfsiz int/None ga aylantiramiz
    department_id = int(department_id) if str(department_id).isdigit() else None
    subcategory_id = int(subcategory_id) if str(subcategory_id).isdigit() else None
    assignee = int(assignee) if str(assignee).isdigit() else None
    branch_id = int(branch_id) if str(branch_id).isdigit() else None
    unassigned = 1 if unassigned else None
    query = base_requests(db, user)
    if branch_id:
        query = query.filter(models.Request.branch_id == branch_id)
    if department_id:
        query = query.filter(models.Request.department_id == department_id)
    if subcategory_id:
        query = query.filter(models.Request.subcategory_id == subcategory_id)
    if unassigned:
        query = query.filter(~models.Request.assignees.any(),
                             models.Request.status.notin_([Status.done, Status.rejected]))
    if status == "overdue":
        query = query.filter(models.Request.deadline.isnot(None),
                             models.Request.deadline < datetime.utcnow(),
                             models.Request.status.notin_([Status.done, Status.rejected]))
    elif status in STATUS_LABELS:
        query = query.filter(models.Request.status == status)
    if q:
        query = query.filter(models.Request.title.ilike(f"%{q}%"))
    if customer.strip():
        query = query.filter(models.Request.customer_name.ilike(f"%{customer.strip()}%"))
    if assignee:
        query = query.filter(models.Request.assignees.any(models.User.id == assignee))
    for fmt in ("%Y-%m-%d",):
        if date_from.strip():
            try:
                query = query.filter(models.Request.created_at >= datetime.strptime(date_from.strip(), fmt))
            except ValueError:
                pass
        if date_to.strip():
            try:
                query = query.filter(models.Request.created_at < datetime.strptime(date_to.strip(), fmt) + timedelta(days=1))
            except ValueError:
                pass
    items = query.order_by(models.Request.created_at.desc()).all()

    base = base_requests(db, user)
    st = _status_counts(base, func)          # bitta so'rov — hamma status sanog'i
    counts = {
        "all": sum(st.values()),
        "new": st.get("new", 0),
        "approved": st.get("approved", 0),
        "in_progress": st.get("in_progress", 0),
        "on_check": st.get("on_check", 0),
        "done": st.get("done", 0),
        "rejected": st.get("rejected", 0),
        "overdue": base.filter(models.Request.deadline.isnot(None),
                              models.Request.deadline < datetime.utcnow(),
                              models.Request.status.notin_([Status.done, Status.rejected])).count(),
    }
    selected_dep = db.get(models.Department, department_id) if department_id else None
    subcats = db.query(models.Subcategory).order_by(models.Subcategory.name).all()
    subcats_map = {}
    for s in subcats:
        subcats_map.setdefault(s.department_id, []).append({"id": s.id, "name": s.name})
    return templates.TemplateResponse(request, "requests.html", {
        "request": request, "user": user, "active": "requests",
        "items": items, "departments": scoped_departments(db, user),
        "executors": scoped_executors(db, user), "selected_dep": selected_dep,
        "selected_status": status, "counts": counts, "search": q or "",
        "branches": scoped_branches(db, user),
        "subcats_map": subcats_map, "all_subcats": subcats,
        "f_subcategory": subcategory_id, "f_date_from": date_from, "f_date_to": date_to,
        "f_customer": customer, "f_assignee": assignee, "f_unassigned": unassigned,
        "f_branch": branch_id, "f_department": department_id,
        "ok_msg": ok, "err_msg": err,
        "any_filter": bool(department_id or subcategory_id or assignee or branch_id
                           or q or customer.strip() or date_from.strip() or date_to.strip()),
    })


@app.get("/requests/{req_id}", response_class=HTMLResponse)
def request_detail(req_id: int, request: Request, ok: str = "", err: str = "",
                   db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    if not r:
        raise HTTPException(404, "Заявка не найдена")
    if user.role == Role.client and r.branch_id != user.user_branch_id:
        return RedirectResponse("/requests", 302)
    # bo'limga biriktirilgan admin/menejer/ijrochi boshqa bo'lim (yoki o'ziga
    # biriktirilmagan podkategoriya) zayavkasini ko'rolmaydi
    if not can_see_request(user, r):
        return RedirectResponse("/requests", 302)
    # «Перевести в другой отдел» uchun BARCHA kategoriyalar kerak —
    # scoped_departments faqat o'z bo'limini qaytaradi, u bu yerda yaramaydi
    move_deps = db.query(models.Department).order_by(models.Department.name).all()
    subcats_map = {}
    for sc in db.query(models.Subcategory).order_by(models.Subcategory.name).all():
        subcats_map.setdefault(sc.department_id, []).append(
            {"id": sc.id, "name": sc.name})
    return templates.TemplateResponse(request, "request_detail.html", {
        "request": request, "user": user, "active": "requests", "r": r,
        "executors": scoped_executors(db, user),
        "move_deps": move_deps, "subcats_map": subcats_map,
        "ok_msg": ok, "err_msg": err,
    })


@app.post("/requests/{req_id}/notify-again")
def request_notify_again(req_id: int, request: Request, db: Session = Depends(get_db)):
    """Zayavka bo'yicha telegram xabarini QAYTA yuboradi (faqat admin).

    Sayt bildirishnomasi qayta yaratilmaydi — faqat telegram. Har bir qabul
    qiluvchi bo'yicha natija qaytadi, shuning uchun kimga yetmagani ko'rinadi."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Только для администратора")
    r = db.get(models.Request, req_id)
    if not r:
        raise HTTPException(404, "Заявка не найдена")
    token = get_bot_token()
    if not token:
        return RedirectResponse(f"/requests/{req_id}?err=" + urllib.parse.quote(
            "Токен бота не задан (MAXWAY_BOT_TOKEN)"), 302)

    text = category_tg_text(r)
    url = f"{get_app_url()}/requests/{r.id}"
    yuborildi, xatolar, chatsiz = 0, [], 0
    korilgan = set()
    for u in category_notify_users(db, r.department_id, r.created_by,
                                     r.subcategory_id, check_subcat=True):
        cid = (u.telegram_chat_id or "").strip()
        if not cid:
            chatsiz += 1
            continue
        if cid in korilgan:                 # bitta chatga ikki marta yubormaymiz
            continue
        korilgan.add(cid)
        res = _tg_api(token, "sendMessage", chat_id=cid, text=text, parse_mode="HTML",
                      reply_markup=json.dumps({"inline_keyboard": [[
                          {"text": "Открыть MAXWAY", "url": url}]]}))
        if res.get("ok"):
            yuborildi += 1
        else:
            xatolar.append(f"{u.full_name}: {res.get('description')}")
    qismlar = [f"Отправлено: {yuborildi}"]
    if chatsiz:
        qismlar.append(f"без Telegram: {chatsiz}")
    if xatolar:
        qismlar.append("ошибки — " + "; ".join(xatolar[:4]))
    key = "err" if (xatolar and not yuborildi) else "ok"
    return RedirectResponse(f"/requests/{req_id}?{key}=" + urllib.parse.quote(
        " · ".join(qismlar)), 302)


@app.post("/requests/create")
def create_request(request: Request, title: str = Form(...), description: str = Form(""),
                   department_id: int = Form(...), subcategory_id: Optional[int] = Form(None),
                   priority: str = Form("medium"),
                   customer_name: str = Form(""), customer_email: str = Form(""),
                   customer_phone: str = Form(""), branch_id: Optional[int] = Form(None),
                   deadline: str = Form(""), photos: List[UploadFile] = File([]),
                   videos: List[UploadFile] = File([]), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not has_perm(user, "create_request"):
        return RedirectResponse("/requests", 302)
    if not title.strip():
        return RedirectResponse("/requests?err=title", 302)
    # kategoriyada podkategoriyalar bo'lsa — bittasini tanlash MAJBURIY
    # (podkategoriyaga biriktirilgan xodimlar zayavkani faqat shu orqali ko'radi)
    dep_subs = db.query(models.Subcategory.id).filter(
        models.Subcategory.department_id == department_id).all()
    if dep_subs and subcategory_id not in {sid for (sid,) in dep_subs}:
        return RedirectResponse("/requests?err=" + urllib.parse.quote(
            "Выберите подкатегорию заявки"), 302)
    if not dep_subs:
        subcategory_id = None
    dl = None
    if deadline:
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                dl = datetime.strptime(deadline, fmt)
                break
            except ValueError:
                dl = None
    branch_name = ""
    branch_phone = ""
    branch_director = ""
    if user.role == Role.client and user.user_branch_id:
        branch_id = user.user_branch_id
    if branch_id:
        b = db.get(models.Branch, branch_id)
        if b:
            branch_name = b.name
            branch_phone = b.phone or ""
            branch_director = b.director_name or ""
    # Заказчик: filial bo'lsa — direktor ismi; boshqalar — profil ismi
    if user.role == Role.client:
        cust_name = customer_name.strip() or branch_director or user.full_name or branch_name
        cust_phone = customer_phone.strip() or branch_phone or (user.phone or "")
    else:
        cust_name = customer_name.strip() or user.full_name
        cust_phone = customer_phone.strip() or (user.phone or "")
    cust_email = customer_email.strip() or user.email
    # bo'lim ichidagi tartib raqami (1 dan boshlanadi, har bo'lim alohida)
    from sqlalchemy import func as _f
    last_no = db.query(_f.max(models.Request.dep_number)).filter(
        models.Request.department_id == department_id).scalar() or 0
    r = models.Request(title=title.strip(), description=description.strip(),
                       department_id=department_id,
                       subcategory_id=subcategory_id or None,
                       priority=Priority(priority),
                       status=Status.new, created_by=user.id,
                       dep_number=last_no + 1,
                       customer_name=cust_name, customer_email=cust_email,
                       customer_phone=cust_phone, branch=branch_name,
                       branch_id=branch_id, deadline=dl)
    db.add(r); db.flush()
    add_history(db, r, Status.new, "Заявка создана")

    img_ext = (".jpg", ".jpeg", ".png", ".webp", ".gif")
    vid_ext = (".mp4", ".mov", ".webm", ".avi", ".mkv", ".m4v", ".3gp")
    os.makedirs("static/uploads/requests", exist_ok=True)
    idx = 0
    for up in list(photos) + list(videos):
        if not up or not up.filename:
            continue
        ext = os.path.splitext(up.filename)[1].lower()
        if ext in img_ext:
            kind = "image"
        elif ext in vid_ext:
            kind = "video"
        else:
            continue
        fname = f"req_{r.id}_{idx}{ext}"
        idx += 1
        with open(os.path.join("static", "uploads", "requests", fname), "wb") as fh:
            fh.write(up.file.read())
        db.add(models.Attachment(request_id=r.id,
                                 file_path=f"/static/uploads/requests/{fname}", kind=kind))
    db.commit()
    notify_category(db, r)
    return RedirectResponse(f"/requests/{r.id}", 302)


def category_notify_users(db: Session, department_id, exclude_user_id=None,
                          subcategory_id=None, check_subcat=False):
    """Zayavka ochilganda kimga xabar ketishi.

    Bitta manba: xabar yuboruvchi ham, /api/request-notify-preview tashxisi ham
    shu funksiyani ishlatadi — ro'yxatlar bir-biridan farq qilib qolmasin."""
    q = db.query(models.User).filter(
        models.User.is_active == True,
        models.User.role.in_([Role.executor, Role.manager, Role.admin, Role.viewer]),
        ((models.User.department_id == department_id)
         | ((models.User.role == Role.admin) & (models.User.department_id.is_(None)))
         | (models.User.role == Role.viewer))
    )
    if exclude_user_id is not None:
        q = q.filter(models.User.id != exclude_user_id)
    users = q.all()
    if check_subcat:
        # podkategoriyaga biriktirilgan xodim faqat o'z podkategoriyasi zayavkasi
        # haqida xabar oladi
        users = [u for u in users
                 if (ids := user_subcat_ids(u)) is None or subcategory_id in ids]
    return users


def category_tg_text(r: models.Request) -> str:
    """Zayavka haqidagi telegram xabari. Qayta yuborishda ham shu matn ketadi."""
    dep = r.department
    return (f"🔔 <b>Новая заявка — MAXWAY</b>\n\n"
            f"📌 <b>{r.title}</b>\n"
            f"🏷 Категория: {dep.name if dep else '—'}\n"
            f"⚡️ Приоритет: {PRIORITY_LABELS.get(r.priority.value)}\n"
            f"🏢 Филиал: {r.branch_obj.name if r.branch_obj else (r.branch or '—')}\n"
            f"👤 Заказчик: {r.customer_name or '—'}\n"
            f"📞 Телефон: {r.customer_phone or '—'}\n"
            f"⏰ Дедлайн: {r.deadline.strftime('%d.%m.%Y') if r.deadline else '—'}")


def notify_category(db: Session, r: models.Request):
    """Zayavка kategoriyasidagi xodimlarга va adminларга bildirishnoma (sayt + Telegram)."""
    dep = r.department
    recipients = category_notify_users(db, r.department_id, r.created_by,
                                     r.subcategory_id, check_subcat=True)
    seen = set()
    link = f"/requests/{r.id}"
    tg_text = category_tg_text(r)
    site_text = f"Новая заявка «{r.title}» — {dep.name if dep else 'без категории'}"
    chat_ids = []
    for u in recipients:
        if u.id in seen:
            continue
        seen.add(u.id)
        db.add(models.Notification(user_id=u.id, text=site_text, link=link,
                                   from_name=r.customer_name or "—"))
        if u.telegram_chat_id:
            chat_ids.append(u.telegram_chat_id)
    db.commit()
    # Telegram fon oqimida — ijrochilar ko'p bo'lsa zayavka yaratish sahifasi
    # har bir xabarni (8 s timeout) kutib turmasin. Stop-list allaqachon shunday.
    _send_async(chat_ids, tg_text, button_url=f"{get_app_url()}{link}")


def category_moved_tg_text(r: models.Request, old_dep_name: str, actor,
                           reason: str = "") -> str:
    """Zayavka boshqa kategoriyaga o'tkazilgani haqidagi telegram xabari."""
    dep = r.department
    txt = (f"🔁 <b>Заявка переведена в вашу категорию — MAXWAY</b>\n\n"
           f"📌 <b>{r.title}</b>\n"
           f"🏷 Категория: {old_dep_name or '—'} → {dep.name if dep else '—'}\n"
           f"⚡️ Приоритет: {PRIORITY_LABELS.get(r.priority.value)}\n"
           f"🏢 Филиал: {r.branch_obj.name if r.branch_obj else (r.branch or '—')}\n"
           f"👤 Заказчик: {r.customer_name or '—'}\n"
           f"📞 Телефон: {r.customer_phone or '—'}\n"
           f"⏰ Дедлайн: {r.deadline.strftime('%d.%m.%Y') if r.deadline else '—'}\n"
           f"✍️ Перевёл: {display_name(actor)}")
    if reason:
        txt += f"\n💬 Причина: {reason}"
    return txt


def notify_category_moved(db: Session, r: models.Request, old_dep_name: str,
                          actor, reason: str = ""):
    """Zayavka o'tkazilgan YANGI kategoriya xodimlariga xabar (sayt + Telegram).

    Qabul qiluvchilar notify_category bilan bitta manbadan —
    category_notify_users — olinadi, shuning uchun «yangi zayavka» va
    «o'tkazilgan zayavka» xabarlari aynan bir xil odamlarga boradi. O'tkazgan
    odamning o'ziga xabar ketmaydi — u allaqachon biladi."""
    dep = r.department
    link = f"/requests/{r.id}"
    tg_text = category_moved_tg_text(r, old_dep_name, actor, reason)
    site_text = (f"Заявка «{r.title}» переведена в категорию "
                 f"{dep.name if dep else 'без категории'}")[:300]
    seen, chat_ids = set(), []
    for u in category_notify_users(db, r.department_id, actor.id if actor else None,
                                   r.subcategory_id, check_subcat=True):
        if u.id in seen:
            continue
        seen.add(u.id)
        db.add(models.Notification(user_id=u.id, text=site_text, link=link,
                                   from_name=display_name(actor)))
        if u.telegram_chat_id:
            chat_ids.append(u.telegram_chat_id)
    db.commit()
    _send_async(chat_ids, tg_text, button_url=f"{get_app_url()}{link}")


@app.post("/requests/{req_id}/move")
def move_request(req_id: int, request: Request, department_id: int = Form(...),
                 subcategory_id: Optional[int] = Form(None), reason: str = Form(""),
                 db: Session = Depends(get_db)):
    """Zayavkani boshqa kategoriyaga o'tkazadi.

    Filial zayavkani xato kategoriyaga yuborib qo'yishi mumkin. Shunda o'sha
    kategoriyaga qaraydigan xodim (admin/menejer/ijrochi) uni to'g'ri
    kategoriyaga o'tkazadi, yangi kategoriya xodimlariga esa botdan xabar
    boradi — zayavka e'tiborsiz qolib ketmasin."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not has_perm(user, "move_request"):
        return RedirectResponse(f"/requests/{req_id}", 302)
    r = db.get(models.Request, req_id)
    if not r:
        raise HTTPException(404, "Заявка не найдена")
    # bo'limga biriktirilgan xodim faqat O'ZI ko'radigan zayavkani o'tkazadi
    if not can_see_request(user, r):
        return RedirectResponse("/requests", 302)
    dep = db.get(models.Department, department_id)
    if not dep:
        return RedirectResponse(f"/requests/{req_id}?err="
                                + urllib.parse.quote("Категория не найдена"), 302)
    if dep.id == r.department_id:
        return RedirectResponse(f"/requests/{req_id}?err="
                                + urllib.parse.quote("Заявка уже в этой категории"), 302)
    old_name = r.department.name if r.department else "—"
    # podkategoriya yangi kategoriyaga tegishli bo'lmasa — tushib qoladi
    sub = db.get(models.Subcategory, subcategory_id) if subcategory_id else None
    r.subcategory_id = sub.id if sub and sub.department_id == dep.id else None
    r.department_id = dep.id
    # tartib raqami har kategoriyada alohida sanaladi — yangi kategoriyada
    # oxirgisidan keyingi raqam beriladi
    last_no = db.query(func.max(models.Request.dep_number)).filter(
        models.Request.department_id == dep.id).scalar() or 0
    r.dep_number = last_no + 1
    # eski kategoriya ijrochilari endi javobgar emas: ro'yxat bo'shatiladi va
    # ish yangi kategoriyada «Новая» dan boshlanadi (одобрить → назначить)
    r.assignees.clear()
    r.assigned_to = None
    r.status = Status.new
    note = f"Категория изменена: {old_name} → {dep.name}"
    add_history(db, r, Status.new, note[:255])
    txt = f"🔁 {note} — {display_name(user)}"
    if reason.strip():
        txt += f"\n💬 {reason.strip()}"
    db.add(models.Comment(request_id=r.id, user_id=user.id, text=txt))
    db.commit()
    notify_category_moved(db, r, old_name, user, reason.strip())
    msg = urllib.parse.quote(f"Заявка переведена в категорию «{dep.name}»")
    # o'tkazilgandan keyin zayavka boshqa bo'limda — bo'limga biriktirilgan
    # xodim uni ko'rolmaydi, shuning uchun ro'yxat sahifasiga xabar bilan qaytamiz
    if not can_see_request(user, r):
        return RedirectResponse(f"/requests?ok={msg}", 302)
    return RedirectResponse(f"/requests/{req_id}?ok={msg}", 302)


def can_change_subcategory(user) -> bool:
    """Podkategoriyani almashtirish — admin va menejer."""
    return user is not None and user.role in (Role.admin, Role.manager)


@app.post("/requests/{req_id}/subcategory")
def change_subcategory(req_id: int, request: Request, subcategory_id: int = Form(...),
                       reason: str = Form(""), db: Session = Depends(get_db)):
    """Adashib tanlangan podkategoriyani shu kategoriyadagi boshqasiga almashtirish."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    if not r:
        raise HTTPException(404, "Заявка не найдена")
    if not can_change_subcategory(user) or not can_see_request(user, r):
        return RedirectResponse(f"/requests/{req_id}", 302)
    sub = db.get(models.Subcategory, subcategory_id)
    if not sub or sub.department_id != r.department_id:
        return RedirectResponse(f"/requests/{req_id}?err=" + urllib.parse.quote(
            "Подкатегория не найдена в этой категории"), 302)
    if sub.id == r.subcategory_id:
        return RedirectResponse(f"/requests/{req_id}?err=" + urllib.parse.quote(
            "Заявка уже в этой подкатегории"), 302)
    old_sub_id = r.subcategory_id
    old_name = r.subcategory.name if r.subcategory else "—"
    r.subcategory_id = sub.id
    # yangi podkategoriyani ko'rmaydigan ijrochilar zayavkadan olinadi
    dropped = [a for a in list(r.assignees)
               if (ids := user_subcat_ids(a)) is not None and sub.id not in ids]
    for a in dropped:
        r.assignees.remove(a)
    if dropped:
        r.assigned_to = r.assignees[-1].id if r.assignees else None
    note = f"Подкатегория изменена: {old_name} → {sub.name}"
    add_history(db, r, r.status, note[:255])
    txt = f"📂 {note} — {display_name(user)}"
    if dropped:
        txt += "\nСняты исполнители: " + ", ".join(a.full_name for a in dropped)
    if reason.strip():
        txt += f"\n💬 {reason.strip()}"
    db.add(models.Comment(request_id=r.id, user_id=user.id, text=txt))
    db.commit()
    db.refresh(r)
    # xabar — faqat zayavkani avval ko'rmagan, endi ko'radigan xodimlarga
    link = f"/requests/{r.id}"
    site_text = (f"Заявка «{r.title}» переведена в подкатегорию {sub.name}")[:300]
    tg_text = (f"📂 <b>Заявка переведена в вашу подкатегорию — MAXWAY</b>\n\n"
               f"📌 <b>{r.title}</b>\n"
               f"🏷 Категория: {r.department.name if r.department else '—'}\n"
               f"📂 Подкатегория: {old_name} → {sub.name}\n"
               f"🏢 Филиал: {r.branch_obj.name if r.branch_obj else (r.branch or '—')}\n"
               f"✍️ Перевёл: {display_name(user)}")
    if reason.strip():
        tg_text += f"\n💬 Причина: {reason.strip()}"
    chat_ids = []
    for u in category_notify_users(db, r.department_id, user.id, sub.id, check_subcat=True):
        ids = user_subcat_ids(u)
        if ids is None or old_sub_id in ids:
            continue          # avval ham ko'rardi — xabar shart emas
        db.add(models.Notification(user_id=u.id, text=site_text, link=link,
                                   from_name=display_name(user)))
        if u.telegram_chat_id:
            chat_ids.append(u.telegram_chat_id)
    db.commit()
    _send_async(chat_ids, tg_text, button_url=f"{get_app_url()}{link}")
    msg = urllib.parse.quote(f"Заявка переведена в подкатегорию «{sub.name}»")
    if not can_see_request(user, r):
        return RedirectResponse(f"/requests?ok={msg}", 302)
    return RedirectResponse(f"/requests/{req_id}?ok={msg}", 302)


@app.get("/api/notifications")
def api_notifications(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return JSONResponse({"unread": 0, "items": []})
    items = db.query(models.Notification).filter(models.Notification.user_id == user.id)\
        .order_by(models.Notification.created_at.desc()).limit(50).all()
    # bo'limga biriktirilgan foydalanuvchi faqat o'z bo'limi zayavkalariga oid xabarlarni ko'radi
    if user.role in (Role.admin, Role.manager, Role.executor) and user.department_id:
        # podkategoriya cheklovi ham hisobga olinadi (can_see_request)
        kept = []
        for n in items:
            ok = True
            if n.link and n.link.startswith("/requests/"):
                try:
                    rid = int(n.link.rsplit("/", 1)[1])
                    req = db.get(models.Request, rid)
                    if req and not can_see_request(user, req):
                        ok = False
                except (ValueError, IndexError):
                    pass
            if ok:
                kept.append(n)
        items = kept[:20]
    else:
        items = items[:20]
    unread = sum(1 for n in items if not n.is_read)
    return JSONResponse({
        "unread": unread,
        "items": [{"text": n.text, "link": n.link, "is_read": n.is_read,
                   "from_name": n.from_name or "",
                   "time": n.created_at.strftime("%d.%m %H:%M")} for n in items]
    })


@app.post("/api/notifications/read")
def api_notifications_read(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user:
        db.query(models.Notification).filter(
            models.Notification.user_id == user.id,
            models.Notification.is_read == False).update({models.Notification.is_read: True})
        db.commit()
    return JSONResponse({"ok": True})


@app.post("/requests/{req_id}/assign")
def assign_request(req_id: int, request: Request, assigned_to: int = Form(...),
                   db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not has_perm(user, "assign"):
        return RedirectResponse(f"/requests/{req_id}", 302)
    r = db.get(models.Request, req_id)
    if r:
        # bo'limga biriktirilgan admin/menejer faqat o'z bo'limida ish qiladi
        if user.role in (Role.admin, Role.manager, Role.executor) and user.department_id:
            if not can_see_request(user, r):
                return RedirectResponse("/requests", 302)
            assignee_chk = db.get(models.User, assigned_to)
            if not assignee_chk or assignee_chk.department_id != user.department_id:
                return RedirectResponse(f"/requests/{req_id}", 302)
        assignee = db.get(models.User, assigned_to)
        if not assignee:
            return RedirectResponse(f"/requests/{req_id}", 302)
        # ro'yxatga qo'shamiz (avvalgilarni almashtirmaymiz)
        if assignee not in r.assignees:
            r.assignees.append(assignee)
        r.assigned_to = assigned_to   # legacy: oxirgi biriktirilgan
        # statusni majburan o'zgartirmaymiz — ijrochi o'zi: Одобрить → Начать работу
        if r.status == Status.rejected:
            r.status = Status.new
        add_history(db, r, r.status, f"Исполнитель назначен: {assignee.full_name}")
        db.commit()
        # Telegram xabari (ijrochining chat_id si bo'lsa)
        if assignee.telegram_chat_id:
            br = r.branch_obj.name if r.branch_obj else (r.branch or "—")
            text = (f"🔔 <b>Новое назначение — MAXWAY</b>\n\n"
                    f"📌 <b>{r.title}</b>\n"
                    f"🏷 Исполнитель: {assignee.full_name}\n"
                    f"⚡️ Приоритет: {PRIORITY_LABELS.get(r.priority.value)}\n"
                    f"🏢 Филиал: {br}\n"
                    f"👤 Заказчик: {r.customer_name or '—'}\n"
                    f"📞 Телефон: {r.customer_phone or '—'}\n"
                    f"⏰ Дедлайн: {r.deadline.strftime('%d.%m.%Y') if r.deadline else '—'}")
            # fon oqimida — Telegram sekin javob bersa sahifa qotib qolmasin
            _send_async([assignee.telegram_chat_id], text,
                        button_url=f"{get_app_url()}/requests/{r.id}")
    return RedirectResponse(f"/requests/{req_id}", 302)


@app.post("/requests/{req_id}/unassign/{uid}")
def unassign_request(req_id: int, uid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role not in (Role.admin, Role.manager):
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    p = db.get(models.User, uid)
    if r and p and p in r.assignees:
        r.assignees.remove(p)
        # legacy assigned_to ni yangilaymiz
        r.assigned_to = r.assignees[-1].id if r.assignees else None
        add_history(db, r, r.status, f"Исполнитель снят: {p.full_name}")
        db.commit()
    return RedirectResponse(f"/requests/{req_id}", 302)


@app.post("/requests/{req_id}/reject")
def reject_request(req_id: int, request: Request, reason: str = Form(""),
                   db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    if r:
        r.status = Status.rejected
        r.reject_reason = reason.strip()
        add_history(db, r, Status.rejected, reason.strip()[:200])
        db.commit()
    return RedirectResponse(f"/requests/{req_id}", 302)


@app.post("/requests/{req_id}/delete")
def delete_request(req_id: int, request: Request, db: Session = Depends(get_db)):
    """Заявкани butunlay o'chiradi — admin yoki menejer."""
    user = current_user(request, db)
    if not user or user.role not in (Role.admin, Role.manager):
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    if r:
        # diskдаги fayllarни ham o'chiramiz
        for att in r.attachments:
            try:
                fp = att.file_path.lstrip("/")
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass
        # shu zayavkaga tegishli bildirishnomalarni o'chiramiz (link orqali bog'langan)
        db.query(models.Notification).filter(
            models.Notification.link == f"/requests/{req_id}").delete(synchronize_session=False)
        db.delete(r)   # comments/history/attachments cascade bilan o'chadi
        db.commit()
    return RedirectResponse("/requests", 302)


@app.post("/requests/{req_id}/status")
def change_status(req_id: int, request: Request, status: str = Form(...),
                  db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    if r and status in STATUS_LABELS:
        notes = {
            "new": "Статус изменён",
            "approved": "Одобрено исполнителем",
            "in_progress": "Работа начата",
            "on_check": "Отправлено на проверку",
            "done": "Работа завершена",
            "rejected": "Отклонено",
        }
        r.status = Status(status)
        # ijrochi ishni boshlasa va hali biriktirilmagan bo'lsa — o'zi ro'yxatga qo'shiladi
        if user.role == Role.executor and not r.assignees \
                and status in ("approved", "in_progress", "on_check", "done"):
            r.assignees.append(user)
            r.assigned_to = user.id
        add_history(db, r, Status(status), notes.get(status, "Статус изменён"))
        db.commit()
    ref = request.headers.get("referer", f"/requests/{req_id}")
    return RedirectResponse(ref, 302)


COMMENT_IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif")
COMMENT_VID_EXT = (".mp4", ".mov", ".webm", ".avi", ".mkv", ".m4v", ".3gp")
COMMENT_MAX_BYTES = 50 * 1024 * 1024   # bitta fayl — 50 MB gacha


def _comment_file_kind(filename: str):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in COMMENT_IMG_EXT:
        return "image", ext
    if ext in COMMENT_VID_EXT:
        return "video", ext
    return None, ext


@app.post("/requests/{req_id}/comment")
def add_comment(req_id: int, request: Request, text: str = Form(""),
                files: List[UploadFile] = File([]),
                db: Session = Depends(get_db)):
    """Izoh + ixtiyoriy rasm/video/fayl (ijrochi, menejer, admin, filial)."""
    user = current_user(request, db)
    if not user or user.role in (Role.viewer, Role.kpp):
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    if not r:
        return RedirectResponse("/requests", 302)
    uploads = []
    for up in files or []:
        if not up or not up.filename:
            continue
        kind, ext = _comment_file_kind(up.filename)
        if not kind:
            continue
        data = up.file.read(COMMENT_MAX_BYTES + 1)
        if not data or len(data) > COMMENT_MAX_BYTES:
            continue
        uploads.append((kind, ext, os.path.basename(up.filename)[:255], data))
    text = (text or "").strip()
    if not text and not uploads:
        return RedirectResponse(f"/requests/{req_id}", 302)
    c = models.Comment(request_id=req_id, user_id=user.id,
                       text=text or f"📎 Вложения: {len(uploads)}")
    db.add(c)
    db.flush()
    if uploads:
        os.makedirs(os.path.join("static", "uploads", "requests"), exist_ok=True)
        for i, (kind, ext, orig, data) in enumerate(uploads):
            fname = f"req_{r.id}_c{c.id}_{i}{ext}"
            with open(os.path.join("static", "uploads", "requests", fname), "wb") as fh:
                fh.write(data)
            db.add(models.Attachment(request_id=r.id, comment_id=c.id, stage="comment",
                   file_path=f"/static/uploads/requests/{fname}", kind=kind,
                   orig_name=orig))
    db.commit()
    # zayavка egasiga bildirishnoma (boshqa odam izoh yozsa)
    if r.created_by and r.created_by != user.id:
        link = f"/requests/{r.id}"
        short = text[:60] if text else f"📎 {len(uploads)} файл(ов)"
        db.add(models.Notification(user_id=r.created_by,
               text=f"Новый комментарий к «{r.title}»: {short}", link=link,
               from_name=display_name(user)))
        db.commit()
        creator = db.get(models.User, r.created_by)
        tg_text = (f"💬 <b>Новый комментарий — MAXWAY</b>\n\n"
                   f"📌 <b>{r.title}</b>\n"
                   f"👤 {user.full_name}:\n{text}"
                   + (f"\n📎 Вложений: {len(uploads)}" if uploads else ""))
        # fon oqimida — har chat uchun 8 s gacha kutib, sahifa qotib qolmasin
        _send_async(branch_chat_ids(db, r, creator), tg_text,
                    button_url=f"{get_app_url()}{link}")
    return RedirectResponse(f"/requests/{req_id}", 302)


@app.post("/requests/{req_id}/solution")
def add_solution(req_id: int, request: Request, comment: str = Form(""),
                 photos: List[UploadFile] = File([]), videos: List[UploadFile] = File([]),
                 db: Session = Depends(get_db)):
    """Ijrochи yechimни (rasm/video/izoh) biriktiradi."""
    user = current_user(request, db)
    if not user or user.role == Role.client:
        return RedirectResponse("/login", 302)
    r = db.get(models.Request, req_id)
    if not r:
        return RedirectResponse("/requests", 302)
    img_ext = (".jpg", ".jpeg", ".png", ".webp", ".gif")
    vid_ext = (".mp4", ".mov", ".webm", ".avi", ".mkv", ".m4v", ".3gp")
    # kamida bittasi bo'lishi shart: rasm YOKI video YOKI izoh
    has_file = any(up and up.filename for up in (list(photos) + list(videos)))
    if not has_file and not comment.strip():
        return RedirectResponse(f"/requests/{req_id}?err=solution", 302)
    os.makedirs("static/uploads/requests", exist_ok=True)
    idx = db.query(models.Attachment).filter(models.Attachment.request_id == r.id).count()
    n_files = 0
    for up in list(photos) + list(videos):
        if not up or not up.filename:
            continue
        ext = os.path.splitext(up.filename)[1].lower()
        kind = "image" if ext in img_ext else ("video" if ext in vid_ext else None)
        if not kind:
            continue
        fname = f"req_{r.id}_sol_{idx}{ext}"
        idx += 1
        n_files += 1
        with open(os.path.join("static", "uploads", "requests", fname), "wb") as fh:
            fh.write(up.file.read())
        db.add(models.Attachment(request_id=r.id,
               file_path=f"/static/uploads/requests/{fname}", kind=kind, stage="solution"))
    if comment.strip():
        db.add(models.Comment(request_id=r.id, user_id=user.id,
               text="✅ Решение: " + comment.strip()))
    # yechim yuborilgach — ish yakunlandi
    if r.status not in (Status.done, Status.rejected):
        r.status = Status.done
        add_history(db, r, Status.done, "Работа завершена")
    db.commit()
    # zayavка egasiga (klиентга) bildirishnoma
    if r.created_by and r.created_by != user.id:
        link = f"/requests/{r.id}"
        db.add(models.Notification(user_id=r.created_by,
               text=f"Добавлено решение по заявке «{r.title}»"
                    + (f" — 📷 фото/видео: {n_files}" if n_files else ""), link=link,
               from_name=display_name(user)))
        db.commit()
        creator = db.get(models.User, r.created_by)
        tg_text = (f"✅ <b>Решение добавлено — MAXWAY</b>\n\n📌 <b>{r.title}</b>\n"
                   f"👤 {user.full_name}"
                   + (f"\n💬 {comment.strip()}" if comment.strip() else ""))
        # fon oqimida — har chat uchun 8 s gacha kutib, sahifa qotib qolmasin
        _send_async(branch_chat_ids(db, r, creator), tg_text,
                    button_url=f"{get_app_url()}{link}")
    return RedirectResponse(f"/requests/{req_id}", 302)


@app.post("/comments/{cid}/delete")
def delete_comment(cid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    c = db.get(models.Comment, cid)
    if c and (user.role in (Role.admin, Role.manager) or c.user_id == user.id):
        rid = c.request_id
        # izohga biriktirilgan fayllar ham o'chadi
        atts = db.query(models.Attachment).filter(
            models.Attachment.comment_id == c.id).all()
        for att in atts:
            try:
                fp = att.file_path.lstrip("/")
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass
            db.delete(att)
        db.delete(c); db.commit()
        return RedirectResponse(f"/requests/{rid}", 302)
    return RedirectResponse("/requests", 302)


# ===================== PROFIL =====================
@app.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    return templates.TemplateResponse(request, "profile.html",
        {"request": request, "user": user, "active": "profile", "saved": False})


@app.post("/profile/update")
def profile_update(request: Request, full_name: str = Form(...), phone: str = Form(""),
                   bio: str = Form(""), telegram_chat_id: str = Form(""),
                   email: str = Form(""),
                   current_password: str = Form(""),
                   new_password: str = Form(""), confirm_password: str = Form(""),
                   photo: UploadFile = File(None), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    # filial (client) bo'lsa — ism/telefon filial direktoriga yoziladi (filial nomi o'zgarmaydi)
    if user.role == Role.client and user.user_branch_id:
        b = db.get(models.Branch, user.user_branch_id)
        if b:
            b.director_name = full_name.strip()
            b.phone = phone.strip()
    else:
        user.full_name = full_name.strip()
        user.phone = phone.strip()
        # email (login) — faqat ADMIN o'zgartira oladi
        new_email = email.lower().strip()
        if user.role == Role.admin and new_email and new_email != user.email:
            taken = db.query(models.User).filter(
                models.User.email == new_email, models.User.id != user.id).first()
            if not taken:
                user.email = new_email
    user.bio = bio.strip()
    user.telegram_chat_id = telegram_chat_id.strip() or None
    # rasm yuklash
    if photo is not None and photo.filename:
        ext = os.path.splitext(photo.filename)[1].lower()
        if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
            os.makedirs("static/uploads", exist_ok=True)
            fname = f"avatar_{user.id}{ext}"
            with open(os.path.join("static", "uploads", fname), "wb") as f:
                f.write(photo.file.read())
            user.avatar = f"/static/uploads/{fname}"
    # parol o'zgartirish (yangi == tasdiq va joriy to'g'ri bo'lsa)
    msg = None
    if new_password:
        if new_password != confirm_password:
            msg = "Новые пароли не совпадают"
        elif not auth.verify_password(current_password, user.hashed_password):
            msg = "Текущий пароль неверный"
        else:
            user.hashed_password = auth.hash_password(new_password)
    db.commit()
    return templates.TemplateResponse(request, "profile.html",
        {"request": request, "user": user, "active": "profile",
         "saved": True, "msg": msg})


# ===================== IJROCHILAR =====================
@app.get("/executors", response_class=HTMLResponse)
def executors_page(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    # xodimlar: admin, menejer va ijrochi. Filial loginlari (Заказчик),
    # КПП va kuzatuvchilar bu sahifada ko'rinmaydi — ular xodim emas.
    people_q = db.query(models.User).filter(
        models.User.role.in_([Role.admin, Role.manager, Role.executor]))
    # bo'limga biriktirilgan admin/ijrochi faqat o'z bo'limidagilarni ko'radi
    if user.role in (Role.admin, Role.manager, Role.executor) and user.department_id:
        people_q = people_q.filter(models.User.department_id == user.department_id)
    people = people_q.order_by(models.User.full_name).all()
    stats = {}
    for p in people:
        rq = db.query(models.Request).filter(models.Request.assignees.any(models.User.id == p.id))
        stats[p.id] = {
            "total": rq.count(),
            "in_progress": rq.filter(models.Request.status == Status.in_progress).count(),
            "done": rq.filter(models.Request.status == Status.done).count(),
        }
    return templates.TemplateResponse(request, "executors.html",
        {"request": request, "user": user, "active": "executors",
         "people": people, "stats": stats})


@app.post("/executors/{uid}/toggle")
def toggle_executor(uid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if user.role not in (Role.admin, Role.manager):
        return RedirectResponse("/executors", 302)
    p = db.get(models.User, uid)
    if p:
        p.is_active = not p.is_active
        db.commit()
    return RedirectResponse("/executors", 302)


@app.post("/executors/create")
def create_executor(request: Request, full_name: str = Form(...), email: str = Form(...),
                    password: str = Form("12345678"), position: str = Form(""),
                    specialization: str = Form(""), phone: str = Form(""),
                    db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if user.role not in (Role.admin, Role.manager):
        return RedirectResponse("/executors", 302)
    email = email.lower().strip()
    if not db.query(models.User).filter(models.User.email == email).first():
        db.add(models.User(full_name=full_name.strip(), email=email,
                           hashed_password=auth.hash_password(password or "12345678"),
                           role=Role.executor, position=position.strip(),
                           specialization=specialization.strip(), phone=phone.strip(),
                           department_id=user.department_id, is_active=True))
        db.commit()
    return RedirectResponse("/executors", 302)


@app.post("/executors/{uid}/delete")
def delete_executor(uid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if user.role not in (Role.admin, Role.manager):
        return RedirectResponse("/executors", 302)
    p = db.get(models.User, uid)
    if p and p.id != user.id:
        db.query(models.Request).filter(models.Request.assigned_to == uid)\
            .update({models.Request.assigned_to: None})
        db.delete(p); db.commit()
    return RedirectResponse("/executors", 302)


@app.post("/executors/{uid}/edit")
def edit_executor(uid: int, request: Request, full_name: str = Form(...),
                  position: str = Form(""), specialization: str = Form(""),
                  phone: str = Form(""), schedule: str = Form(""),
                  experience: str = Form(""), telegram: str = Form(""),
                  db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if user.role not in (Role.admin, Role.manager):
        return RedirectResponse("/executors", 302)
    p = db.get(models.User, uid)
    if p:
        p.full_name = full_name.strip()
        p.position = position.strip()
        p.specialization = specialization.strip()
        p.phone = phone.strip()
        p.schedule = schedule.strip()
        p.experience = experience.strip()
        p.telegram = telegram.strip()
        db.commit()
    return RedirectResponse("/executors", 302)


# ===================== ANALITIKA =====================
@app.get("/analytics", response_class=HTMLResponse)
def analytics_page(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not has_perm(user, "view_analytics"):
        return RedirectResponse("/dashboard", 302)
    base = db.query(models.Request)
    total = base.count()
    status_stats = {s: base.filter(models.Request.status == s).count() for s in Status}
    done = status_stats[Status.done]
    sla = round(done / total * 100) if total else 0
    overdue = base.filter(models.Request.deadline.isnot(None),
                         models.Request.deadline < datetime.utcnow(),
                         models.Request.status.notin_([Status.done, Status.rejected])).count()
    dep_stats = (db.query(models.Department.name, models.Department.color,
                          func.count(models.Request.id))
                 .outerjoin(models.Request).group_by(models.Department.id).all())
    max_count = max([row[2] for row in dep_stats], default=1) or 1
    # ijrochilar samaradorligi
    execs = db.query(models.User).filter(models.User.is_active == True).all()
    exec_stats = []
    for e in execs:
        rq = db.query(models.Request).filter(models.Request.assignees.any(models.User.id == e.id))
        t = rq.count()
        d = rq.filter(models.Request.status == Status.done).count()
        if t:
            exec_stats.append({"name": e.full_name, "email": e.email, "total": t,
                               "done": d, "pct": round(d / t * 100)})
    return templates.TemplateResponse(request, "analytics.html", {
        "request": request, "user": user, "active": "analytics",
        "total": total, "sla": sla, "overdue": overdue,
        "status_stats": {s.value: status_stats[s] for s in Status},
        "dep_stats": dep_stats, "max_count": max_count, "exec_stats": exec_stats,
    })


# ===================== BO'LIMLAR =====================
@app.get("/departments", response_class=HTMLResponse)
def departments_page(request: Request, error: Optional[str] = None,
                     db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    return templates.TemplateResponse(request, "departments.html",
        {"request": request, "user": user, "active": "departments",
         "departments": db.query(models.Department).all(), "error": error})


@app.post("/departments/create")
def departments_create(request: Request, name: str = Form(...), icon: str = Form("🗂️"),
                       color: str = Form("#2563eb"), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if db.query(models.Department).count() >= 10:
        return RedirectResponse("/departments?error=limit", 302)
    db.add(models.Department(name=name.strip(), icon=(icon.strip() or "🗂️"), color=color))
    db.commit()
    return RedirectResponse("/departments", 302)


@app.post("/departments/{dep_id}/delete")
def departments_delete(dep_id: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    d = db.get(models.Department, dep_id)
    if d:
        db.query(models.User).filter(models.User.department_id == dep_id)\
            .update({models.User.department_id: None}, synchronize_session=False)
        _drop_user_subcats(db, [sc.id for sc in d.subcategories])
        for r in db.query(models.Request).filter(models.Request.department_id == dep_id).all():
            db.query(models.Notification).filter(
                models.Notification.link == f"/requests/{r.id}").delete(synchronize_session=False)
            db.delete(r)
        db.delete(d); db.commit()
    return RedirectResponse("/departments", 302)


# ===================== ADMIN PANEL =====================
@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, ok: str = "", err: str = "",
               db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if user.role != Role.admin:
        return RedirectResponse("/dashboard", 302)
    from sqlalchemy import func as _func
    req_counts = dict(db.query(models.Request.created_by, _func.count(models.Request.id))
                      .group_by(models.Request.created_by).all())
    # har filialning login (client) emaili — tahrirlashda ko'rsatish uchun
    branch_logins = dict(db.query(models.User.user_branch_id, models.User.email)
                         .filter(models.User.role == Role.client,
                                 models.User.user_branch_id.isnot(None)).all())
    # o'chirishdan oldin ogohlantirish uchun: har filialda nechta yozuv bor
    branch_stats = {}
    for bid_, cnt in db.query(models.StopEntry.branch_id,
                              _func.count(models.StopEntry.id))            .group_by(models.StopEntry.branch_id).all():
        branch_stats.setdefault(bid_, {})["stops"] = cnt
    for bid_, cnt in db.query(models.Request.branch_id,
                              _func.count(models.Request.id))            .filter(models.Request.branch_id.isnot(None))            .group_by(models.Request.branch_id).all():
        branch_stats.setdefault(bid_, {})["reqs"] = cnt
    return templates.TemplateResponse(request, "admin.html", {
        "request": request, "user": user, "active": "admin",
        "users": db.query(models.User).order_by(models.User.full_name).all(),
        "departments": db.query(models.Department).all(),
        "dep_subs": {str(d.id): [{"id": sc.id, "name": sc.name} for sc in d.subcategories]
                     for d in db.query(models.Department).all()},
        "branches": db.query(models.Branch).order_by(models.Branch.name).all(),
        "req_counts": req_counts, "branch_logins": branch_logins,
        "branch_stats": branch_stats,
        "iiko_on": iiko.iiko_enabled(),
        "ok_msg": ok, "err_msg": err,
    })


@app.post("/admin/users/create")
def admin_user_create(request: Request, full_name: str = Form(...), email: str = Form(...),
                      password: str = Form("12345678"), role: str = Form("executor"),
                      department_id: Optional[int] = Form(None), phone: str = Form(""),
                      telegram_chat_id: str = Form(""), kpp_branch_ids: List[int] = Form([]),
                      subcategory_ids: List[int] = Form([]),
                      perms: List[str] = Form([]),
                      db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    email = email.lower().strip()
    if role == "kpp":
        department_id = None
    if not db.query(models.User).filter(models.User.email == email).first():
        nu = models.User(full_name=full_name.strip(), email=email,
                         hashed_password=auth.hash_password(password or "12345678"),
                         role=Role(role), department_id=department_id,
                         phone=phone.strip(), telegram_chat_id=telegram_chat_id.strip(),
                         is_active=True)
        if role == "kpp" and kpp_branch_ids:
            nu.visible_branches = db.query(models.Branch).filter(
                models.Branch.id.in_(kpp_branch_ids)).all()
        nu.subcategories = _pick_subcats(db, role, department_id, subcategory_ids)
        # ruxsatlar belgilangan bo'lsa — aniq yozamiz; aks holda null (rol bo'yicha)
        if perms:
            nu.perms = json.dumps({k: (k in perms) for k in PERMISSION_KEYS})
        db.add(nu)
        db.commit()
    return RedirectResponse("/admin", 302)


def _drop_user_subcats(db: Session, sub_ids):
    """O'chirilayotgan podkategoriyalarning xodimlarga bog'lanishini tozalaydi
    (SQLite'da ON DELETE CASCADE ishlamaydi)."""
    if sub_ids:
        db.execute(models.user_subcategories.delete().where(
            models.user_subcategories.c.subcategory_id.in_(sub_ids)))


def _pick_subcats(db: Session, role: str, department_id, subcategory_ids):
    """Formadan kelgan podkategoriyalar — faqat tanlangan kategoriyaga
    tegishlilari va faqat admin/menejer/ijrochi uchun saqlanadi."""
    if not department_id or not subcategory_ids \
            or role not in ("admin", "manager", "executor"):
        return []
    return db.query(models.Subcategory).filter(
        models.Subcategory.id.in_(subcategory_ids),
        models.Subcategory.department_id == department_id).all()


def _purge_user(db: Session, p) -> dict:
    """Foydalanuvchini va unga bog'liq barcha ishoralarni tozalaydi.
    Commit QILMAYDI — chaqiruvchi commit qiladi."""
    uid = p.id
    stats = {"reqs": 0, "comments": 0}
    # ijrochi bo'lgan zayavkalar bo'shatiladi
    db.query(models.Request).filter(models.Request.assigned_to == uid)\
        .update({models.Request.assigned_to: None}, synchronize_session=False)
    # ko'p-ko'p bog'lanishlar (SQLite'da CASCADE ishlamaydi — qo'lda tozalaymiz)
    db.execute(models.request_assignees.delete().where(
        models.request_assignees.c.user_id == uid))
    db.execute(models.kpp_branches.delete().where(
        models.kpp_branches.c.user_id == uid))
    db.execute(models.user_subcategories.delete().where(
        models.user_subcategories.c.user_id == uid))
    # stop-list yozuvlaridagi ishoralar bo'shatiladi (yozuvlar saqlanadi)
    for col in (models.StopEntry.created_by, models.StopEntry.updated_by,
                models.StopEntry.confirmed_by):
        db.query(models.StopEntry).filter(col == uid)\
            .update({col: None}, synchronize_session=False)
    # yaratgan zayavkalari (izoh/tarix/fayllari bilan) o'chiriladi
    reqs = db.query(models.Request).filter(models.Request.created_by == uid).all()
    stats["reqs"] = len(reqs)
    for r in reqs:
        for att in r.attachments:
            try:
                fp = att.file_path.lstrip("/")
                if os.path.exists(fp):
                    os.remove(fp)
            except Exception:
                pass
        db.execute(models.request_assignees.delete().where(
            models.request_assignees.c.request_id == r.id))
        db.query(models.Notification).filter(
            models.Notification.link == f"/requests/{r.id}").delete(synchronize_session=False)
        db.delete(r)
    stats["comments"] = db.query(models.Comment).filter(models.Comment.user_id == uid).count()
    db.query(models.Comment).filter(models.Comment.user_id == uid)\
        .delete(synchronize_session=False)
    db.query(models.Notification).filter(models.Notification.user_id == uid)\
        .delete(synchronize_session=False)
    db.flush()
    db.delete(p)
    return stats


def _purge_branch(db: Session, b) -> dict:
    """Filialni va unga bog'liq ma'lumotlarni tozalaydi (loginlaridan tashqari).
    Commit QILMAYDI."""
    bid, name = b.id, b.name
    stats = {"reqs": 0, "stops": 0}
    # zayavkalar saqlanadi — filial nomi matn sifatida qoladi
    stats["reqs"] = db.query(models.Request).filter(models.Request.branch_id == bid).count()
    db.query(models.Request).filter(models.Request.branch_id == bid).update(
        {models.Request.branch_id: None, models.Request.branch: name},
        synchronize_session=False)
    # stop yozuvlari — filialsiz saqlab bo'lmaydi (branch_id majburiy)
    stats["stops"] = db.query(models.StopEntry).filter(models.StopEntry.branch_id == bid).count()
    db.query(models.StopEntry).filter(models.StopEntry.branch_id == bid)\
        .delete(synchronize_session=False)
    # КПП ko'rinish bog'lanishlari
    db.execute(models.kpp_branches.delete().where(
        models.kpp_branches.c.branch_id == bid))
    db.flush()
    db.delete(b)
    return stats


@app.post("/admin/users/{uid}/delete")
def admin_user_delete(uid: int, request: Request, db: Session = Depends(get_db)):
    """Foydalanuvchini o'chirish. Agar u filial logini bo'lsa — filial ham o'chadi."""
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    p = db.get(models.User, uid)
    if not p:
        return RedirectResponse("/admin", 302)
    if p.id == user.id:
        return RedirectResponse("/admin?err=" + urllib.parse.quote(
            "Нельзя удалить самого себя"), 302)
    if is_protected_user(p):
        return RedirectResponse("/admin?err=" + urllib.parse.quote(
            f"Аккаунт {p.email} защищён и не может быть удалён"), 302)
    name = p.full_name
    # filialga biriktirilgan bo'lsa — filialni ham o'chiramiz (ikkalasi bir butun)
    br = db.get(models.Branch, p.user_branch_id) if p.user_branch_id else None
    br_name, br_stats = (br.name if br else None), {}
    if br:
        # o'sha filialning boshqa loginlari ham bor bo'lishi mumkin
        others = db.query(models.User).filter(
            models.User.user_branch_id == br.id, models.User.id != uid).all()
        # TARTIB MUHIM: avval loginlarni filialdan uzamiz, aks holda filialni
        # o'chirishda tashqi kalit xatosi (500) chiqadi
        db.query(models.User).filter(models.User.user_branch_id == br.id).update(
            {models.User.user_branch_id: None}, synchronize_session=False)
        db.flush()
        for other in others:
            _purge_user(db, other)
        stats = _purge_user(db, p)
        br_stats = _purge_branch(db, br)
    else:
        stats = _purge_user(db, p)
    db.commit()
    msg = f"Пользователь «{name}» удалён (заявок: {stats['reqs']})"
    if br_name:
        msg += (f". Вместе с ним удалён филиал «{br_name}» "
                f"(записей стоп-листа: {br_stats.get('stops', 0)})")
    return RedirectResponse("/admin?ok=" + urllib.parse.quote(msg), 302)


@app.post("/admin/users/{uid}/edit")
def admin_user_edit(uid: int, request: Request, full_name: str = Form(...),
                    email: str = Form(""), role: str = Form("executor"),
                    department_id: Optional[int] = Form(None),
                    phone: str = Form(""), telegram_chat_id: str = Form(""),
                    password: str = Form(""), kpp_branch_ids: List[int] = Form([]),
                    subcategory_ids: List[int] = Form([]),
                    perms: List[str] = Form([]), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    p = db.get(models.User, uid)
    if p:
        p.full_name = full_name.strip()
        # email — boshqa odamda band bo'lmasa o'zgartiramiz
        new_email = email.lower().strip()
        if new_email and new_email != p.email:
            taken = db.query(models.User).filter(
                models.User.email == new_email, models.User.id != uid).first()
            if not taken:
                p.email = new_email
        p.role = Role(role)
        p.department_id = None if role == "kpp" else department_id
        p.phone = phone.strip()
        p.telegram_chat_id = telegram_chat_id.strip()
        # КПП filiallari
        if role == "kpp":
            p.visible_branches = db.query(models.Branch).filter(
                models.Branch.id.in_(kpp_branch_ids)).all() if kpp_branch_ids else []
        else:
            p.visible_branches = []
        p.subcategories = _pick_subcats(db, role, p.department_id, subcategory_ids)
        # parol — faqat kiritilgan bo'lsa o'zgartiramiz
        if password.strip():
            p.hashed_password = auth.hash_password(password.strip())
        # ruxsatlar (admin belgilaydi) — barcha kalitlar aniq yoziladi
        p.perms = json.dumps({k: (k in perms) for k in PERMISSION_KEYS})
        db.commit()
    return RedirectResponse("/admin", 302)


@app.post("/admin/requests/clear")
def admin_clear_requests(request: Request, db: Session = Depends(get_db)):
    """Barcha zayavkalar, kommentlar, fayllar va tegishli bildirishnomalarni o'chiradi."""
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    # biriktirilgan fayllarni diskdan o'chiramiz
    for a in db.query(models.Attachment).all():
        fp = (a.file_path or "").lstrip("/")
        try:
            if fp and os.path.exists(fp):
                os.remove(fp)
        except Exception:
            pass
    db.query(models.Attachment).delete(synchronize_session=False)
    db.query(models.Comment).delete(synchronize_session=False)
    db.query(models.StatusHistory).delete(synchronize_session=False)
    db.query(models.Notification).filter(
        models.Notification.link.like("/requests/%")).delete(synchronize_session=False)
    # stop-list tarixini (yechilgan yozuvlar) ham tozalaymiz
    db.query(models.StopEntry).filter(
        models.StopEntry.resolved == True).delete(synchronize_session=False)
    try:
        db.execute(models.request_assignees.delete())
    except Exception:
        pass
    db.query(models.Request).delete(synchronize_session=False)
    db.commit()
    print(">>> [MAXWAY] Barcha zayavkalar tozalandi", flush=True)
    return RedirectResponse("/admin?cleared=1", 302)


@app.post("/admin/branches/iiko/autobind")
def admin_branches_iiko_autobind(request: Request, force: str = Form(""),
                                 db: Session = Depends(get_db)):
    """Filiallarni iiko'ga bir tugma bilan bog'laydi (nomi bo'yicha).

    Qo'lda 20 ta filialga GUID kiritish uzoq va xato qilish oson."""
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    if not iiko.iiko_enabled():
        return RedirectResponse("/admin?err=" + urllib.parse.quote(
            "iiko недоступен: apiKey не задан"), 302)
    try:
        res = iiko_autobind(db, force=bool(force))
    except iiko.IikoError as e:
        return RedirectResponse("/admin?err=" + urllib.parse.quote(
            "Ошибка iiko: " + str(e)[:200]), 302)
    parts = [f"Привязано: {len(res['bound'])}"]
    if res["skipped"]:
        parts.append(f"уже было: {len(res['skipped'])}")
    if res["not_found"]:
        parts.append("не найдено в iiko: " + ", ".join(res["not_found"][:5]))
    if res["ambiguous"]:
        parts.append("проверьте вручную: " + ", ".join(res["ambiguous"][:5]))
    return RedirectResponse("/admin?ok=" + urllib.parse.quote(" · ".join(parts)), 302)


@app.post("/admin/categories/create")
def admin_cat_create(request: Request, name: str = Form(...), icon: str = Form("🗂️"),
                     color: str = Form("#2563eb"), subcategories: str = Form(""),
                     db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    if db.query(models.Department).count() < 10:
        d = models.Department(name=name.strip(), icon=(icon.strip() or "🗂️"), color=color)
        db.add(d); db.flush()
        for line in subcategories.splitlines():
            nm = line.strip()
            if nm:
                db.add(models.Subcategory(name=nm, department_id=d.id))
        db.commit()
    return RedirectResponse("/admin", 302)


@app.post("/admin/categories/{dep_id}/delete")
def admin_cat_delete(dep_id: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    d = db.get(models.Department, dep_id)
    if d:
        db.query(models.User).filter(models.User.department_id == dep_id)\
            .update({models.User.department_id: None}, synchronize_session=False)
        _drop_user_subcats(db, [sc.id for sc in d.subcategories])
        for r in db.query(models.Request).filter(models.Request.department_id == dep_id).all():
            for att in r.attachments:
                try:
                    fp = att.file_path.lstrip("/")
                    if os.path.exists(fp):
                        os.remove(fp)
                except Exception:
                    pass
            db.query(models.Notification).filter(
                models.Notification.link == f"/requests/{r.id}").delete(synchronize_session=False)
            db.delete(r)
        db.delete(d); db.commit()
    return RedirectResponse("/admin", 302)


@app.post("/admin/categories/{dep_id}/edit")
def admin_cat_edit(dep_id: int, request: Request, name: str = Form(...),
                   icon: str = Form("🗂️"), color: str = Form("#2563eb"),
                   subcategories: str = Form(""), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    d = db.get(models.Department, dep_id)
    if d:
        d.name = name.strip()
        d.icon = icon.strip() or "🗂️"
        d.color = color
        # podkategoriyalarni sinxronlaymiz: nomi qolganlari (va ularning id'si)
        # saqlanadi — zayavkalar va xodimlarga biriktirilganlari yo'qolmaydi;
        # ro'yxatdan olib tashlanganlari o'chiriladi, yangilari qo'shiladi
        wanted = []
        for line in subcategories.splitlines():
            nm = line.strip()
            if nm and nm not in wanted:
                wanted.append(nm)
        existing = db.query(models.Subcategory).filter(
            models.Subcategory.department_id == dep_id).all()
        have = {s.name: s for s in existing}
        gone_ids = [s.id for s in existing if s.name not in wanted]
        if gone_ids:
            db.query(models.Request).filter(
                models.Request.subcategory_id.in_(gone_ids)).update(
                {models.Request.subcategory_id: None}, synchronize_session=False)
            _drop_user_subcats(db, gone_ids)
            db.query(models.Subcategory).filter(
                models.Subcategory.id.in_(gone_ids)).delete(synchronize_session=False)
        for nm in wanted:
            if nm not in have:
                db.add(models.Subcategory(name=nm, department_id=dep_id))
        db.commit()
    return RedirectResponse("/admin", 302)


@app.post("/admin/branches/create")
def admin_branch_create(request: Request, name: str = Form(...), location: str = Form(""),
                        phone: str = Form(""), director_name: str = Form(""),
                        login_email: str = Form(""), password: str = Form(""),
                        tg_chat_ids: str = Form(""),
                        db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    b = models.Branch(name=name.strip(), location=location.strip(),
                      phone=phone.strip(), director_name=director_name.strip(),
                      tg_chat_ids=tg_chat_ids.strip())
    db.add(b); db.flush()
    # filial uchun login (klient) yaratish
    login_email = login_email.lower().strip()
    warn = ""
    if login_email:
        busy = db.query(models.User).filter(models.User.email == login_email).first()
        if busy:
            # jimgina o'tkazib yubormaymiz — admin buni bilishi kerak
            warn = (f"Филиал «{b.name}» создан, но логин НЕ создан: "
                    f"email {login_email} уже занят ({busy.full_name}). "
                    f"Задайте другой email в «Изменить филиал».")
        else:
            db.add(models.User(full_name=name.strip(), email=login_email,
                               hashed_password=auth.hash_password(password or "12345678"),
                               role=Role.client, user_branch_id=b.id, is_active=True))
    db.commit()
    if warn:
        return RedirectResponse("/admin?err=" + urllib.parse.quote(warn), 302)
    return RedirectResponse("/admin?ok=" + urllib.parse.quote(
        f"Филиал «{b.name}» добавлен"), 302)


@app.post("/admin/branches/{bid}/delete")
def admin_branch_delete(bid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    b = db.get(models.Branch, bid)
    if not b:
        return RedirectResponse("/admin", 302)
    name = b.name
    # Filial va uning logini bir butun — biri o'chsa, ikkinchisi ham o'chadi.
    all_logins = db.query(models.User).filter(models.User.user_branch_id == bid).all()
    # himoyalangan akkaunt (bosh admin) hech qachon o'chmaydi — faqat uziladi
    logins = [u for u in all_logins if not is_protected_user(u)]
    kept = [u for u in all_logins if is_protected_user(u)]
    login_names = [u.email for u in logins]
    n_user_reqs = 0
    if kept:
        db.query(models.User).filter(models.User.id.in_([u.id for u in kept]))\
            .update({models.User.user_branch_id: None}, synchronize_session=False)
        db.flush()
    for u in logins:
        n_user_reqs += _purge_user(db, u)["reqs"]
    stats = _purge_branch(db, b)
    db.commit()
    msg = (f"Филиал «{name}» удалён. Заявок сохранено: {stats['reqs']}; "
           f"записей стоп-листа удалено: {stats['stops']}")
    if login_names:
        msg += (f"; удалён логин: {', '.join(login_names)} "
                f"(его заявок удалено: {n_user_reqs})")
    return RedirectResponse("/admin?ok=" + urllib.parse.quote(msg + "."), 302)


def _apply_iiko_bind(branch, raw: str):
    """Formadan kelgan «terminalGroupId|organizationId|nomi» ni filialga yozadi.

    Bo'sh qiymat — bog'lanish uziladi (filial yana iiko'dan ajraladi). Formadan
    bo'shliq «-» sifatida keladi: FastAPI bo'sh matnni «maydon yuborilmagan»
    deb hisoblab, uni None ga aylantiradi va uzish buyrug'i yo'qolib ketardi.
    Terminal guruh o'zgarsa iiko_synced_at tozalanadi: yangi bog'lanishning
    birinchi sinxroni telegramga to'kilib ketmasin."""
    raw = "" if (raw or "").strip() == "-" else raw
    parts = [p.strip() for p in (raw or "").split("|")]
    tg = parts[0] if parts else ""
    org = parts[1] if len(parts) > 1 else ""
    nm = parts[2] if len(parts) > 2 else ""
    if tg != (branch.iiko_terminal_id or ""):
        branch.iiko_synced_at = None
    branch.iiko_terminal_id = tg
    branch.iiko_org_id = org
    branch.iiko_terminal_name = nm[:160]


@app.post("/admin/branches/{bid}/edit")
def admin_branch_edit(bid: int, request: Request, name: str = Form(...),
                      location: str = Form(""), phone: str = Form(""),
                      director_name: str = Form(""), login_email: str = Form(""),
                      password: str = Form(""), tg_chat_ids: str = Form(""),
                      iiko_bind: str = Form(None),
                      db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        return RedirectResponse("/login", 302)
    b = db.get(models.Branch, bid)
    if b:
        b.name = name.strip()
        b.location = location.strip()
        b.phone = phone.strip()
        b.director_name = director_name.strip()
        b.tg_chat_ids = tg_chat_ids.strip()
        if iiko_bind is not None:
            _apply_iiko_bind(b, iiko_bind)
        # filial logini (client akkaunt)
        login_email = login_email.lower().strip()
        client = db.query(models.User).filter(
            models.User.user_branch_id == bid, models.User.role == Role.client).first()
        if login_email:
            taken = db.query(models.User).filter(
                models.User.email == login_email,
                models.User.user_branch_id != bid).first()
            if client:
                # mavjud login: email (band bo'lmasa) va parol (kiritilgan bo'lsa) yangilanadi
                if not taken and login_email != client.email:
                    client.email = login_email
                if password.strip():
                    client.hashed_password = auth.hash_password(password.strip())
            elif not taken:
                # login yo'q edi — yangi client akkaunt yaratamiz
                db.add(models.User(full_name=b.name, email=login_email,
                                   hashed_password=auth.hash_password(password.strip() or "12345678"),
                                   role=Role.client, user_branch_id=bid, is_active=True))
            if taken:
                db.commit()
                return RedirectResponse("/admin?err=" + urllib.parse.quote(
                    f"Email {login_email} уже занят ({taken.full_name}) — "
                    f"логин филиала «{b.name}» не изменён."), 302)
        elif client and password.strip():
            # email o'zgarmasa ham — faqat parol yangilash
            client.hashed_password = auth.hash_password(password.strip())
        db.commit()
    return RedirectResponse("/admin", 302)


# ===================== JSON API =====================
@app.get("/api/departments")
def api_departments(db: Session = Depends(get_db)):
    return [{"id": d.id, "name": d.name, "icon": d.icon, "color": d.color,
             "count": len(d.requests)} for d in db.query(models.Department).all()]


@app.get("/api/requests")
def api_requests(department_id: Optional[int] = None, db: Session = Depends(get_db)):
    q = db.query(models.Request)
    if department_id:
        q = q.filter(models.Request.department_id == department_id)
    return [{"id": r.id, "title": r.title, "status": r.status.value,
             "priority": r.priority.value,
             "department": r.department.name if r.department else None,
             "assignee": ", ".join(a.full_name for a in r.assignees) if r.assignees else None}
            for r in q.order_by(models.Request.created_at.desc()).all()]


# ===================== STOP-LIST =====================
def is_supply(user):
    """Foydalanuvchi Снабжение bo'limidami?"""
    return user.department is not None and "набжен" in (user.department.name or "").lower()


def actor_label(u) -> str:
    """Stop-listda amalni kim bajargani — rol/bo'lim bo'yicha qisqa yorliq.

    Tasdiqlashda odamning ismi emas, QAYSI TOMON tasdiqlagani muhim: КПП mi,
    Снабжение mi. Ikkalasiga ham kirmaydigan odam (admin alohida ruxsat
    bergan xodim) o'z ismi bilan ko'rinadi — aks holda «kim tasdiqladi» degan
    savol javobsiz qolardi."""
    if u is None:
        return ""
    if u.role == Role.kpp:
        return ROLE_LABELS.get("kpp", "КПП")
    if is_supply(u):
        return (u.department.name or "").strip() or "Снабжение"
    return display_name(u)


# ===================== RUXSATLAR (admin har bir userga belgilaydi) =====================
# (kalit, ko'rinadigan nomi, bo'lim)
PERMISSION_DEFS = [
    ("create_request", "Создавать заявки", "Заявки"),
    ("assign",         "Назначать исполнителей", "Заявки"),
    ("move_request",   "Переводить заявку в другой отдел", "Заявки"),
    ("view_stop",      "Видеть стоп-лист", "Стоп-лист"),
    ("add_stop",       "Добавлять в стоп-лист", "Стоп-лист"),
    ("edit_stop",      "Редактировать запись стоп-листа", "Стоп-лист"),
    ("resolve_stop",   "Убирать из стоп-листа", "Стоп-лист"),
    ("comment_stop",   "Комментировать стоп-лист (снабжение)", "Стоп-лист"),
    ("confirm_stop",   "Подтверждать причину стопа (снабжение)", "Стоп-лист"),
    ("export_stop",    "Выгружать стоп-лист в Excel", "Стоп-лист"),
    ("manage_menu",    "Управлять меню стоп-листа", "Стоп-лист"),
    ("view_analytics", "Видеть аналитику", "Аналитика"),
]
PERMISSION_KEYS = [k for k, _, _ in PERMISSION_DEFS]


def _role_default(user, key):
    """Ruxsat maxsus belgilanmagan bo'lsa — rol bo'yicha standart xatti-harakat."""
    r = user.role
    if key == "create_request":
        return r in (Role.admin, Role.manager, Role.client)
    if key == "assign":
        return r in (Role.admin, Role.manager)
    if key == "move_request":
        # xato kategoriyaga tushgan zayavkani o'sha kategoriyaga qaraydigan
        # xodim to'g'ri kategoriyaga o'tkazadi
        return r in (Role.admin, Role.manager, Role.executor)
    if key == "view_stop":
        # standart: filial, Просмотр, КПП, Снабжение (admin — has_perm ichida)
        return r in (Role.client, Role.viewer, Role.admin, Role.kpp) or is_supply(user)
    if key == "add_stop":
        return r == Role.client
    if key == "edit_stop":
        # filial — o'z yozuvini, Снабжение — o'z maydonlarini tahrirlaydi
        return r == Role.client or is_supply(user)
    if key == "resolve_stop":
        return r == Role.client or is_supply(user)
    if key == "comment_stop":
        return is_supply(user)
    if key == "confirm_stop":
        # stop sababini tasdiqlash — faqat Снабжение (va admin, has_perm'da)
        return is_supply(user)
    if key == "export_stop":
        return r in (Role.client, Role.viewer, Role.kpp) or is_supply(user)
    if key == "manage_menu":
        return r == Role.manager and is_supply(user)
    if key == "view_analytics":
        return r in (Role.admin, Role.viewer)
    return False


def has_perm(user, key):
    """Admin — hamma narsaga ruxsatli. Aks holda: maxsus ruxsat bo'lsa o'sha, bo'lmasa rol standarti."""
    if user is None:
        return False
    if user.role == Role.admin:
        return True
    try:
        perms = json.loads(user.perms) if user.perms else None
    except Exception:
        perms = None
    if isinstance(perms, dict) and key in perms:
        return bool(perms[key])
    return _role_default(user, key)


# shablonlarда `can(user, 'create_request')` sifatida ishlatiladi
templates.env.globals["can"] = has_perm
templates.env.globals["my_subcat_ids"] = user_subcat_ids
templates.env.globals["can_change_subcategory"] = can_change_subcategory
templates.env.globals["actor_label"] = actor_label
templates.env.globals["is_protected_user"] = is_protected_user
templates.env.globals["PERMISSION_DEFS"] = PERMISSION_DEFS


def branch_is_iiko(db: Session, branch_id) -> bool:
    """Filial iiko terminal guruhiga bog'langanmi — bog'langan bo'lsa uning
    stop-listi avtomatik to'ladi va qo'lda qo'shishga ruxsat berilmaydi."""
    if not branch_id:
        return False
    b = db.get(models.Branch, branch_id)
    return bool(b and (b.iiko_terminal_id or "").strip())


def can_see_stoplist(user):
    """Stop-listni ko'rish — ruxsatga qarab. Admin istagan rolga bera oladi
    (Админ панель → ruxsatlar → «Видеть стоп-лист»)."""
    return has_perm(user, "view_stop")


def kpp_visible_ids(user):
    """КПП ga admin biriktirgan filial ID lari.
    КПП bo'lmasa — None (cheklov yo'q). Biriktirilmagan КПП — bo'sh ro'yxat,
    ya'ni hech nima ko'rmaydi (zayavkalardagi base_requests bilan bir xil)."""
    if user is None or user.role != Role.kpp:
        return None
    return [b.id for b in user.visible_branches]


def can_manage_menu(user):
    """Menyu boshqaruvi — ruxsatga qarab (default: Снабжение menejeri)."""
    return has_perm(user, "manage_menu")


# ---------- Stop-list: ruxsatlar (maydonlar darajasida) ----------
def can_edit_stop_branch_fields(user, e) -> bool:
    """Filial maydonlari (причина, комментарий филиала) — o'z filiali yoki admin."""
    if user.role == Role.admin:
        return True
    if not has_perm(user, "edit_stop"):
        return False
    if user.role == Role.client:
        return e.branch_id == user.user_branch_id
    return False


def can_edit_stop_supply_comment(user, e) -> bool:
    """Снабжение izohi."""
    return has_perm(user, "comment_stop")


def can_confirm_stop(user, e) -> bool:
    """Подтверждение причины стопа (ДА/НЕТ)."""
    return has_perm(user, "confirm_stop")


def can_view_stop(user, e) -> bool:
    """Yozuvni ko'rish: filial faqat o'zinikini, qolganlar — ruxsatga qarab."""
    if not can_see_stoplist(user):
        return False
    if user.role == Role.client:
        return e.branch_id == user.user_branch_id
    vis = kpp_visible_ids(user)
    if vis is not None:
        return e.branch_id in vis
    return True


# ---------- Stop-list: filtr / saralash / sahifalash ----------
def _stop_filters(user, branch_id="", menu_item_id="", reason="", confirmed="",
                  date_from="", date_to="", month="") -> dict:
    """Query paramlarni tozalaydi. Noto'g'ri qiymat — e'tiborsiz qoldiriladi (filtr yo'q)."""
    f = {"branch_id": None, "menu_item_id": None, "reason": "", "confirmed": "",
         "date_from": "", "date_to": "", "month": ""}
    # filial: klient doim o'z filiali bilan cheklanadi (backendda majburiy)
    if user.role == Role.client:
        f["branch_id"] = user.user_branch_id
    elif str(branch_id).isdigit():
        bid = int(branch_id)
        vis = kpp_visible_ids(user)
        # КПП o'ziga biriktirilmagan filialni so'rasa — filtr qo'llanmaydi
        if vis is None or bid in vis:
            f["branch_id"] = bid
    if str(menu_item_id).isdigit():
        f["menu_item_id"] = int(menu_item_id)
    if reason in REASON_LABELS:
        f["reason"] = reason
    if confirmed in ("yes", "no"):
        f["confirmed"] = confirmed
    for key, val in (("date_from", date_from), ("date_to", date_to)):
        val = (val or "").strip()
        if val:
            try:
                datetime.strptime(val, "%Y-%m-%d")
                f[key] = val
            except ValueError:
                pass
    month = (month or "").strip()
    if month:
        try:
            datetime.strptime(month, "%Y-%m")
            f["month"] = month
        except ValueError:
            pass
    return f


def _stop_query(db: Session, user, f: dict, resolved: bool):
    """Filtrlangan StopEntry query. branch/menu_item darhol yuklanadi (N+1 yo'q)."""
    from sqlalchemy.orm import contains_eager, joinedload
    q = (db.query(models.StopEntry)
         .outerjoin(models.Branch, models.StopEntry.branch_id == models.Branch.id)
         .outerjoin(models.MenuItem, models.StopEntry.menu_item_id == models.MenuItem.id)
         .options(contains_eager(models.StopEntry.branch),
                  contains_eager(models.StopEntry.menu_item),
                  # kim tasdiqlagani har qatorda ko'rsatiladi — alohida so'rovsiz
                  joinedload(models.StopEntry.confirmer)
                  .joinedload(models.User.branch))
         .filter(models.StopEntry.resolved == resolved))
    # klient filialga biriktirilmagan bo'lsa — hech nima ko'rmaydi (ma'lumot sizib chiqmasin)
    if user.role == Role.client and not f["branch_id"]:
        return q.filter(sqltext("1 = 0"))
    # КПП — faqat admin biriktirgan filiallar bo'yicha
    vis = kpp_visible_ids(user)
    if vis is not None:
        q = q.filter(models.StopEntry.branch_id.in_(vis if vis else [-1]))
    if f["branch_id"]:
        q = q.filter(models.StopEntry.branch_id == f["branch_id"])
    if f["menu_item_id"]:
        q = q.filter(models.StopEntry.menu_item_id == f["menu_item_id"])
    if f["reason"]:
        q = q.filter(models.StopEntry.reason == f["reason"])
    if f["confirmed"]:
        q = q.filter(models.StopEntry.supply_confirmed == (f["confirmed"] == "yes"))
    if f["month"]:
        m0 = datetime.strptime(f["month"], "%Y-%m")
        m1 = m0.replace(year=m0.year + 1, month=1) if m0.month == 12 \
            else m0.replace(month=m0.month + 1)
        q = q.filter(models.StopEntry.created_at >= m0, models.StopEntry.created_at < m1)
    if f["date_from"]:
        q = q.filter(models.StopEntry.created_at >= datetime.strptime(f["date_from"], "%Y-%m-%d"))
    if f["date_to"]:
        q = q.filter(models.StopEntry.created_at
                     < datetime.strptime(f["date_to"], "%Y-%m-%d") + timedelta(days=1))
    return q


def _stop_sorted(q, sort_by: str, sort_order: str, resolved: bool):
    """Saralash. Faqat oq ro'yxatdagi ustunlar — SQL injection imkonsiz."""
    if sort_by not in STOP_SORT_FIELDS:
        sort_by = "resolved_at" if resolved else "created_at"
    order = "asc" if sort_order == "asc" else "desc"
    col = STOP_SORT_FIELDS[sort_by]()
    expr = col.asc() if order == "asc" else col.desc()
    if sort_by == "resolved_at":
        expr = expr.nullslast()
    # barqaror tartib uchun ikkilamchi kalit
    return q.order_by(expr, models.StopEntry.id.desc()), sort_by, order


def _stop_page(q, page: str, page_size: str):
    """Sahifalash. Qaytadi: (yozuvlar, meta-dict)."""
    try:
        size = int(page_size)
    except (TypeError, ValueError):
        size = STOP_PAGE_SIZE_DEFAULT
    if size not in STOP_PAGE_SIZES:
        size = STOP_PAGE_SIZE_DEFAULT
    total = q.order_by(None).count()
    pages = max(1, -(-total // size))
    try:
        cur = int(page)
    except (TypeError, ValueError):
        cur = 1
    cur = min(max(cur, 1), pages)
    items = q.offset((cur - 1) * size).limit(size).all()
    return items, {"total": total, "page": cur, "page_size": size, "pages": pages}


def _name_key(s: str):
    """Alifbo tartibi uchun kalit. SQLite'ning ORDER BY'i baytlar bo'yicha saralaydi:
    kichik harflar va «Ё» ro'yxat oxiriga tushib qoladi. Bu kalit buni to'g'rilaydi."""
    return (s or "").casefold().replace("ё", "е")


def sorted_by_name(items):
    """Nomi bo'yicha to'g'ri alifbo tartibi (lotin/kirill, katta-kichik harf aralash)."""
    return sorted(items, key=lambda x: _name_key(x.name))


def _validate_stop(db: Session, branch_id, menu_item_id, reason,
                   comment="", supply_comment=""):
    """Backend validatsiyasi. Qaytadi: (xatolar ro'yxati, tozalangan qiymatlar)."""
    errors = []
    if not branch_id:
        errors.append("Филиал обязателен")
    elif not db.get(models.Branch, branch_id):
        errors.append("Филиал не найден")
    if not menu_item_id:
        errors.append("Блюдо обязательно")
    elif not db.get(models.MenuItem, menu_item_id):
        errors.append("Блюдо не найдено")
    if not reason:
        errors.append("Причина обязательна")
    elif reason not in REASON_LABELS:
        errors.append("Причина не найдена в справочнике")
    comment = (comment or "").strip()
    supply_comment = (supply_comment or "").strip()
    if len(comment) > STOP_COMMENT_MAX:
        errors.append(f"Комментарий филиала — максимум {STOP_COMMENT_MAX} символов")
    if len(supply_comment) > STOP_COMMENT_MAX:
        errors.append(f"Комментарий снабжения — максимум {STOP_COMMENT_MAX} символов")
    return errors, {"comment": comment, "supply_comment": supply_comment}


def _parse_bool(v) -> bool:
    """ДА/НЕТ qiymatini boolean'ga aylantiradi (form ham, JSON ham)."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "да")


def _stop_dict(e) -> dict:
    """Bitta yozuvning JSON ko'rinishi (API va detal sahifa uchun)."""
    return {
        "id": e.id,
        "created_at": e.created_at.strftime("%Y-%m-%d %H:%M") if e.created_at else None,
        "branch_id": e.branch_id,
        "branch": e.branch.name if e.branch else None,
        "product_id": e.menu_item_id,
        "product": e.menu_item.name if e.menu_item else None,
        "reason": e.reason,
        "reason_label": REASON_LABELS.get(e.reason, e.reason),
        "branch_comment": e.comment or "",
        "supply_confirmed": bool(e.supply_confirmed),
        "supply_comment": e.supply_comment or "",
        "created_by": e.created_by,
        "created_by_name": display_name(e.creator) if e.creator else None,
        "updated_at": e.updated_at.strftime("%Y-%m-%d %H:%M") if e.updated_at else None,
        "updated_by": e.updated_by,
        "updated_by_name": display_name(e.updater) if e.updater else None,
        "confirmed_at": e.confirmed_at.strftime("%Y-%m-%d %H:%M") if e.confirmed_at else None,
        "confirmed_by_name": display_name(e.confirmer) if e.confirmer else None,
        "resolved": bool(e.resolved),
        "resolved_at": e.resolved_at.strftime("%Y-%m-%d %H:%M") if e.resolved_at else None,
    }


def _touch_stop(e, user):
    """Audit: har qanday o'zgarishда kim va qachon o'zgartirgani yoziladi."""
    e.updated_by = user.id
    e.updated_at = models.tashkent_now()


def _add_blocked_by_iiko(db: Session, user) -> bool:
    """Qo'lda qo'shish tugmasi ko'rsatilmaydimi.

    Filial logini uchun — o'z filiali iiko'ga bog'langan bo'lsa. Boshqalar
    (admin, снабжение) uchun — hamma filial bog'langan bo'lsa: bog'lanmagan
    filial qolgan bo'lsa ularga qo'lda qo'shish hali kerak."""
    if user.role == Role.client:
        return branch_is_iiko(db, user.user_branch_id)
    total = db.query(models.Branch).count()
    if not total:
        return False
    return len(iiko_linked_branches(db)) == total


def _stoplist_context(request: Request, db: Session, user, resolved: bool,
                      branch_id, menu_item_id, reason, confirmed,
                      date_from, date_to, month, sort_by, sort_order, page, page_size):
    """/stoplist va /stoplist/history uchun umumiy kontekst (filtr+sort+pagination)."""
    is_client = user.role == Role.client
    f = _stop_filters(user, branch_id, menu_item_id, reason, confirmed,
                      date_from, date_to, month)
    q = _stop_query(db, user, f, resolved)
    q, sort_by, sort_order = _stop_sorted(q, sort_by, sort_order, resolved)
    entries, pg = _stop_page(q, page, page_size)
    # filtr uchun spravochniklar
    if is_client:
        branches = []
    else:
        bq = db.query(models.Branch)
        vis = kpp_visible_ids(user)
        if vis is not None:
            bq = bq.filter(models.Branch.id.in_(vis if vis else [-1]))
        branches = sorted_by_name(bq.all())
    # filtr ro'yxatiga faqat id va nom kerak — butun obyektni yuklash ortiqcha
    dishes = sorted_by_name(db.query(models.MenuItem.id, models.MenuItem.name).all())
    # joriy filtrni saqlab qoluvchi query-string (sort/pagination/export havolalari uchun)
    keep = {"branch_id": f["branch_id"] if not is_client else "",
            "menu_item_id": f["menu_item_id"], "reason": f["reason"],
            "confirmed": f["confirmed"], "date_from": f["date_from"],
            "date_to": f["date_to"], "month": f["month"], "page_size": pg["page_size"]}
    qs = urllib.parse.urlencode({k: v for k, v in keep.items() if v not in ("", None)})
    # klientning filiali majburiy filtr — uni "foydalanuvchi qo'ygan filtr" deb hisoblamaymiz
    has_filters = bool(f["menu_item_id"] or f["reason"] or f["confirmed"]
                       or f["date_from"] or f["date_to"] or f["month"]
                       or (f["branch_id"] and not is_client))
    return {
        "request": request, "user": user, "entries": entries, "is_client": is_client,
        "branches": branches, "dishes": dishes, "f": f, "pg": pg,
        "has_filters": has_filters,
        "sort_by": sort_by, "sort_order": sort_order, "qs": qs,
        "cur_month": models.tashkent_now().strftime("%Y-%m"),
        # iiko boshqaradigan filialga qo'lda qo'shilmaydi — ro'yxat avtomatik to'ladi
        "can_add": has_perm(user, "add_stop") and not _add_blocked_by_iiko(db, user),
        "iiko_on": iiko.iiko_enabled(),
        "can_comment": has_perm(user, "comment_stop"),
        "can_confirm": has_perm(user, "confirm_stop"),
        "can_edit": has_perm(user, "edit_stop") or user.role == Role.admin,
        "can_export": has_perm(user, "export_stop"),
    }


@app.get("/stoplist", response_class=HTMLResponse)
def stoplist_page(request: Request, sync: str = "", err: str = "", ok: str = "",
                  branch_id: str = "", menu_item_id: str = "", reason: str = "",
                  confirmed: str = "", date_from: str = "", date_to: str = "",
                  month: str = "", sort_by: str = "created_at", sort_order: str = "desc",
                  page: str = "1", page_size: str = "", db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not can_see_stoplist(user):
        return RedirectResponse("/dashboard", 302)
    ctx = _stoplist_context(request, db, user, False, branch_id, menu_item_id, reason,
                            confirmed, date_from, date_to, month,
                            sort_by, sort_order, page, page_size)
    ctx.update({"active": "stoplist", "sync_msg": sync, "err_msg": err, "ok_msg": ok})
    return templates.TemplateResponse(request, "stoplist.html", ctx)


@app.get("/stoplist/history", response_class=HTMLResponse)
def stoplist_history_page(request: Request, err: str = "", ok: str = "",
                          branch_id: str = "", menu_item_id: str = "", reason: str = "",
                          confirmed: str = "", date_from: str = "", date_to: str = "",
                          month: str = "", sort_by: str = "resolved_at",
                          sort_order: str = "desc", page: str = "1", page_size: str = "",
                          db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not can_see_stoplist(user):
        return RedirectResponse("/dashboard", 302)
    ctx = _stoplist_context(request, db, user, True, branch_id, menu_item_id, reason,
                            confirmed, date_from, date_to, month,
                            sort_by, sort_order, page, page_size)
    ctx.update({"active": "stophistory", "err_msg": err, "ok_msg": ok,
                "history": ctx["entries"]})
    return templates.TemplateResponse(request, "stoplist_history.html", ctx)


@app.get("/stoplist/menu", response_class=HTMLResponse)
def stoplist_menu_page(request: Request, sync: str = "", db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not can_manage_menu(user):
        return RedirectResponse("/dashboard", 302)
    menu_items = sorted_by_name(db.query(models.MenuItem).all())
    return templates.TemplateResponse(request, "stoplist_menu.html", {
        "request": request, "user": user, "active": "stopmenu",
        "menu_items": menu_items, "sync_msg": sync,
    })


def _create_stop_entries(db: Session, user, branch_id, item_ids, reason,
                         comment, supply_comment="", supply_confirmed=False):
    """Bir yoki bir nechta taomni stopga qo'yadi.
    created_at / created_by — faqat backend belgilaydi (frontendga ishonilmaydi).
    Qaytadi: (yaratilgan yozuvlar, xatolar, allaqachon stopda bo'lganlar)."""
    if not item_ids:
        return [], ["Блюдо обязательно"], []
    created, skipped, errors = [], [], []
    for mid in item_ids:
        errs, clean = _validate_stop(db, branch_id, mid, reason, comment, supply_comment)
        if errs:
            return [], errs, []
        mi = db.get(models.MenuItem, mid)
        exists = db.query(models.StopEntry).filter(
            models.StopEntry.branch_id == branch_id,
            models.StopEntry.menu_item_id == mid,
            models.StopEntry.resolved == False).first()
        if exists:
            skipped.append(mi.name)
            continue
        e = models.StopEntry(
            branch_id=branch_id, menu_item_id=mid, reason=reason,
            comment=clean["comment"], supply_comment=clean["supply_comment"],
            supply_confirmed=bool(supply_confirmed),
            created_by=user.id, created_at=models.tashkent_now())
        if supply_confirmed:
            e.confirmed_by = user.id
            e.confirmed_at = models.tashkent_now()
        db.add(e)
        created.append(e)
    if created:
        db.commit()
        notify_stop_added(db, created, user)
    return created, errors, skipped


def stop_notify_rows(db: Session, branch_id: int, actor=None) -> List[dict]:
    """Stop xabarnomasi kimga ketishini MANBASI bilan qaytaradi.

    Barcha filiallar bo'yicha: Снабжение, Просмотр (viewer), Админ.
    КПП — admin biriktirgan filiallar bo'yicha (biriktirilmagan bo'lsa — barchasi).
    Faqat o'z filiali bo'yicha: filial logini (client) va filialga yozilgan
    qo'shimcha telegram ID lar (Branch.tg_chat_ids).
    Xabarni qo'shgan odamning o'ziga yuborilmaydi."""
    rows, seen = [], set()

    def _add(cid, source, who):
        cid = (cid or "").strip()
        if cid and cid not in seen:
            seen.add(cid)
            rows.append({"chat_id": cid, "source": source, "who": who})

    users = db.query(models.User).filter(
        models.User.is_active == True,
        models.User.telegram_chat_id.isnot(None),
        models.User.telegram_chat_id != "").all()
    for u in users:
        if actor and u.id == actor.id:
            continue
        label = f"{u.full_name} ({u.email})"
        if u.role == Role.client:
            if u.user_branch_id and u.user_branch_id == branch_id:
                _add(u.telegram_chat_id, "Логин филиала", label)
        elif u.role == Role.kpp:
            vis = {b.id for b in u.visible_branches}
            if not vis or branch_id in vis:
                _add(u.telegram_chat_id, "КПП", label)
        elif is_supply(u):
            _add(u.telegram_chat_id, "Снабжение", label)
        elif u.role == Role.viewer:
            _add(u.telegram_chat_id, "Просмотр", label)
        elif u.role == Role.admin:
            _add(u.telegram_chat_id, "Админ", label)
    # filialning qo'shimcha xodimlari (login emas — faqat telegram ID)
    b = db.get(models.Branch, branch_id) if branch_id else None
    if b and b.tg_chat_ids:
        raw = b.tg_chat_ids.replace(";", ",").replace("\n", ",").replace(" ", ",")
        for part in raw.split(","):
            _add(part, "Сотрудник филиала", b.name)
    # umumiy kanal/guruh (sozlangan bo'lsa)
    _add(get_stop_channel(), "Канал", "MAXWAY_STOP_CHANNEL")
    return rows


def stop_notify_targets(db: Session, branch_id: int, actor=None) -> List[str]:
    """Faqat chat_id lar ro'yxati (yuborish uchun)."""
    return [r["chat_id"] for r in stop_notify_rows(db, branch_id, actor)]


# Telegram bitta xabarga 4096 belgi qo'yadi. Bir vaqtda bir nechta taom stopga
# tushsa, BITTA xabarda hammasining nomi ko'rinishi kerak — shuning uchun
# ro'yxat sun'iy ravishda qisqartirilmaydi, faqat shu chegara ushlab turadi.
TG_TEXT_LIMIT = 4096
TG_TEXT_SAFE = 3700          # sarlavha, izoh va oxirgi qatorlar uchun zaxira


def _dish_lines(names, head: str = "🍽 Блюда") -> list:
    """«🍽 Блюда (N):» va har bir taom alohida qatorda — hammasi.

    Faqat Telegram chegarasiga yetganda qolgani soni bilan aytiladi."""
    lines = [f"{head} ({len(names)}):"]
    used = len(lines[0])
    for i, n in enumerate(names):
        row = f" • {n}"
        if used + len(row) + 1 > TG_TEXT_SAFE:
            lines.append(f" • …и ещё {len(names) - i}")
            break
        lines.append(row)
        used += len(row) + 1
    return lines


def notify_stop_added(db: Session, created, actor):
    """Filialdan stopga taom qo'shilganda telegram xabari (bitta umumiy xabar)."""
    if not created:
        return
    first = created[0]
    branch = first.branch or db.get(models.Branch, first.branch_id)
    dishes = [(e.menu_item.name if e.menu_item else "—") for e in created]
    lines = [f"🛑 <b>Новый стоп — MAXWAY</b>", "",
             f"🏢 Филиал: <b>{branch.name if branch else '—'}</b>",
             f"🏷 Причина: {REASON_LABELS.get(first.reason, first.reason)}"]
    lines += _dish_lines(dishes)
    if first.comment:
        lines.append(f"💬 Комментарий филиала: {first.comment}")
    # iiko avtomatikasida «kim qo'shgani» yo'q — bunday holda qator umuman
    # yozilmaydi (manba haqidagi eslatma xabarda keraksiz edi)
    if actor:
        lines.append(f"👤 Добавил: {display_name(actor)}")
    if first.reason == REASON_NOT_SET:
        lines.append("❗️ Причина не указана — уточните на сайте")
    lines.append(f"🕑 {first.created_at.strftime('%d.%m.%Y %H:%M')}"
                 if first.created_at else "")
    text = "\n".join(l for l in lines if l != "")
    link = f"/stoplist/{first.id}" if len(created) == 1 else "/stoplist"
    _send_async(stop_notify_targets(db, first.branch_id, actor),
                text, button_url=f"{get_app_url()}{link}",
                token=get_stop_bot_token())


# Filialning ish grafigi. iiko API uni bermaydi (tekshirildi: organizations va
# delivery_restrictions da yo'q), shuning uchun sozlama sifatida saqlanadi.
# Loyiha oynalarida ko'rinmaydi — faqat «stopda qancha turdi» hisobiga ta'sir
# qiladi. Filialda alohida grafik bo'lsa, branches.work_from/work_to to'ldiriladi.
WORK_HOURS = os.environ.get("MAXWAY_WORK_HOURS", "09:00-03:00").strip()


def _parse_hhmm(value: str):
    """«09:00» -> (9, 0). Noto'g'ri qiymat -> None."""
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", value or "")
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    return (h, mi) if h <= 23 and mi <= 59 else None


def _parse_range(value: str):
    """«08:00-03:00» -> ((8, 0), (3, 0)). Noto'g'ri qiymat -> (None, None)."""
    parts = (value or "").split("-")
    if len(parts) != 2:
        return None, None
    f, t = _parse_hhmm(parts[0]), _parse_hhmm(parts[1])
    return (f, t) if f and t else (None, None)


# Filiallar ish grafigi spravochnigi («MAXWAY grafik» jadvali, 12.09.2026).
# iiko API grafikni bermaydi, shuning uchun ro'yxat shu yerda turadi.
# MUHIM: bu grafik loyiha oynalarida KO'RINMAYDI va tahrirlanmaydi — u faqat
# «stopda qancha turdi» ni to'g'ri hisoblash uchun (filial yopiq soatlar
# muddatga qo'shilmasin). O'zgarsa — shu ro'yxat yangilanadi.
BRANCH_WORK_HOURS = {
    "MW01-UNIVERSAM": "08:00-03:00",
    "MW02-MAKSIM GORKIY": "08:00-03:00",
    "MW03-GRAND MIR": "08:00-03:00",
    "MW04-XADRA": "08:00-03:00",
    "MW05-SERGELI": "08:00-03:00",        # Ремонт
    "MW06-NEXT": "10:00-22:00",
    "MW07-MINOR": "08:00-03:00",
    "MW08-SAYRAM": "08:00-03:00",
    "MW09-MUQIMIY": "08:00-03:00",
    "MW10-PARKENT": "08:00-03:00",
    "MW12-MAGIC CITY": "09:00-23:00",
    "MW13-KATORTOL": "08:00-03:00",
    "MW14-RISOVIY": "09:00-03:00",
    "MW15-AVIASOZLAR": "09:00-03:00",
    "MW16-YANGISHAHAR": "08:00-03:00",
    "MW17-DRUJBA": "08:00-03:00",
    "MW18-ATLAS": "10:00-22:00",          # Нет на карте
    "MW19-BERUNIY": "08:00-03:00",
    "MW20-ALAYSKIY": "09:00-03:00",
    "MW21-GOLDENLIFE": "10:00-23:00",
    "MW22-ECO CHIMGAN": "08:00-03:00",
}


def _sched_key(name: str) -> str:
    """Solishtirish uchun nom: faqat harf va raqamlar, katta harfda.
    «MW03-GRAND MIR», «mw03 grandmir» — bitta kalitga tushadi."""
    return "".join(c for c in (name or "").upper() if c.isalnum())


def _build_schedule_index():
    """Spravochnikdan ikki indeks: to'liq nom bo'yicha va MW-kodi bo'yicha.
    Kod takrorlansa — noaniq deb hisoblanadi va kod bo'yicha izlanmaydi."""
    by_name, by_code, takror = {}, {}, set()
    for name, hours in BRANCH_WORK_HOURS.items():
        by_name[_sched_key(name)] = hours
        m = re.match(r"MW\d+", _sched_key(name))
        if not m:
            continue
        code = m.group(0)
        if code in by_code and by_code[code] != hours:
            takror.add(code)
        by_code[code] = hours
    for code in takror:
        by_code.pop(code, None)
    return by_name, by_code


_SCHED_BY_NAME, _SCHED_BY_CODE = _build_schedule_index()


def branch_schedule(name: str) -> str:
    """Filial nomi bo'yicha grafik («08:00-03:00») yoki bo'sh satr.
    Avval to'liq nom, topilmasa — MW-kodi (filial qayta nomlansa ham ishlaydi)."""
    key = _sched_key(name)
    if not key:
        return ""
    if key in _SCHED_BY_NAME:
        return _SCHED_BY_NAME[key]
    m = re.match(r"MW\d+", key)
    return _SCHED_BY_CODE.get(m.group(0), "") if m else ""


def branch_work_hours(branch):
    """Filial grafigi. Uch qavat, ustunlik tartibida:
    1) filialning o'z work_from/work_to si (bazaga yozilgan);
    2) BRANCH_WORK_HOURS spravochnigi (nomi yoki MW-kodi bo'yicha);
    3) umumiy MAXWAY_WORK_HOURS sozlamasi."""
    f = _parse_hhmm(getattr(branch, "work_from", "") or "")
    t = _parse_hhmm(getattr(branch, "work_to", "") or "")
    if f and t:
        return f, t
    f, t = _parse_range(branch_schedule(getattr(branch, "name", "")))
    if f and t:
        return f, t
    return _parse_range(WORK_HOURS)


def working_delta(start, end, work_from, work_to):
    """[start, end] oralig'idagi FAQAT ish vaqti.

    Filial 09:00–03:00 ishlasa, yopiq turgan soatlar (03:00–09:00) hisobga
    olinmaydi. Grafik berilmagan yoki noto'g'ri bo'lsa — oddiy ayirma (24/7)."""
    if not work_from or not work_to or work_from == work_to:
        return end - start
    if end <= start:
        return timedelta(0)
    total = timedelta(0)
    # oldingi kunning oynasi yarim tundan o'tib bugungi kunga cho'zilishi mumkin
    day = (start - timedelta(days=1)).date()
    while day <= end.date():
        w1 = datetime.combine(day, dtime(*work_from))
        w2 = datetime.combine(day, dtime(*work_to))
        if w2 <= w1:                       # yarim tundan o'tadi: 09:00 -> 03:00
            w2 += timedelta(days=1)
        lo, hi = max(w1, start), min(w2, end)
        if hi > lo:
            total += hi - lo
        day += timedelta(days=1)
    return total


def _human_duration(delta) -> str:
    """Muddatni ruscha qisqa yozadi: «2 д 5 ч», «3 ч 40 мин», «12 мин»."""
    mins = int(delta.total_seconds() // 60)
    if mins < 1:
        return "меньше минуты"
    d, rem = divmod(mins, 1440)
    h, m = divmod(rem, 60)
    parts = []
    if d:
        parts.append(f"{d} д")
    if h:
        parts.append(f"{h} ч")
    if m and not d:            # kunlar bo'lsa daqiqa ortiqcha
        parts.append(f"{m} мин")
    return " ".join(parts) or f"{mins} мин"


def stop_duration(e, branch=None) -> str:
    """«Stopda qancha turdi» — filial ish grafigi bo'yicha (yopiq soatlar
    sanalmaydi). Hali yechilmagan yoki sanasi yo'q bo'lsa — bo'sh satr.

    Bitta manba: telegram xabari ham, tarix jadvalidagi ustun ham shuni
    chaqiradi — ikki joyda ikki xil son chiqmasin."""
    if e is None or not e.created_at or not e.resolved_at:
        return ""
    wf, wt = branch_work_hours(branch if branch is not None else e.branch)
    return _human_duration(working_delta(e.created_at, e.resolved_at, wf, wt))


# tarix jadvalida «Убрано» yonidagi ustun uchun
templates.env.globals["stop_duration"] = stop_duration


def notify_stop_resolved(db: Session, entries, actor):
    """Stopdan olinganda telegram xabari. Bir nechta yozuv birga olinsa —
    har bir filial uchun bitta umumiy xabar (spam bo'lmasin)."""
    if not entries:
        return
    if not isinstance(entries, (list, tuple)):
        entries = [entries]
    # filiallar bo'yicha guruhlaymiz (admin bir vaqtda turli filialdan olishi mumkin)
    by_branch = {}
    for e in entries:
        by_branch.setdefault(e.branch_id, []).append(e)

    for br_id, items in by_branch.items():
        branch = items[0].branch or db.get(models.Branch, br_id)
        lines = ["✅ <b>Снят со стопа — MAXWAY</b>", "",
                 f"🏢 Филиал: <b>{branch.name if branch else '—'}</b>"]
        if len(items) == 1:
            e = items[0]
            lines.append(f"🍽 Блюдо: <b>{e.menu_item.name if e.menu_item else '—'}</b>")
            lines.append(f"🏷 Причина была: {REASON_LABELS.get(e.reason, e.reason)}")
            dur = stop_duration(e, branch)
            if dur:
                lines.append(f"⏱ На стопе был: {dur}")
            if e.supply_comment:
                lines.append(f"💬 Комментарий снабжения: {e.supply_comment}")
            link = f"/stoplist/{e.id}"
        else:
            # har bir taom yonida qancha turgani (grafik bo'yicha) ko'rinadi
            names = []
            for x in items:
                nm = x.menu_item.name if x.menu_item else "—"
                dur = stop_duration(x, branch)
                names.append(f"{nm} — {dur}" if dur else nm)
            lines += _dish_lines(names)
            link = "/stoplist/history"
        # iiko o'zi yechganda «kim» degan qator yozilmaydi
        if actor:
            lines.append(f"👤 Снял: {display_name(actor)}")
        done_at = items[0].resolved_at
        if done_at:
            lines.append(f"🕑 {done_at.strftime('%d.%m.%Y %H:%M')}")
        _send_async(stop_notify_targets(db, br_id, actor),
                    "\n".join(lines), button_url=f"{get_app_url()}{link}",
                    token=get_stop_bot_token())


def notify_stop_reason_set(db: Session, e, actor, old_reason: str):
    """Sabab aniqlanganda telegram xabari.

    iiko sabab bermaydi — yozuv «Причина не указана» bilan tushadi. Keyin
    edit_stop ruxsatli odam sababni qo'yadi va shu xabar ketadi."""
    if not e or e.resolved:
        return
    if old_reason != REASON_NOT_SET or e.reason == REASON_NOT_SET:
        return          # faqat «не указана» → aniq sabab o'tishida
    branch = e.branch or db.get(models.Branch, e.branch_id)
    lines = ["🏷 <b>Причина стопа уточнена — MAXWAY</b>", "",
             f"🏢 Филиал: <b>{branch.name if branch else '—'}</b>",
             f"🍽 Блюдо: <b>{e.menu_item.name if e.menu_item else '—'}</b>",
             f"🏷 Причина: <b>{REASON_LABELS.get(e.reason, e.reason)}</b>"]
    if e.comment:
        lines.append(f"💬 Комментарий филиала: {e.comment}")
    lines.append(f"👤 Указал: {display_name(actor)}")
    lines.append(f"🕑 {models.tashkent_now().strftime('%d.%m.%Y %H:%M')}")
    _send_async(stop_notify_targets(db, e.branch_id, actor), "\n".join(lines),
                button_url=f"{get_app_url()}/stoplist/{e.id}",
                token=get_stop_bot_token())


# ===================== iiko: avtomatik stop-list =====================
# Stop-list endi qo'lda emas, iikoCloud'dan keladi. Har MAXWAY_IIKO_INTERVAL
# soniyada (standart 120) iiko'dagi holat baza bilan solishtiriladi: yangi
# pozitsiya stopga qo'shiladi, yo'qolgani stopdan olinadi.
# iiko sabab bermaydi — yangi yozuv REASON_NOT_SET bilan tushadi, sababni keyin
# edit_stop ruxsatli odam qo'yadi.
IIKO_INTERVAL = max(30, int(os.environ.get("MAXWAY_IIKO_INTERVAL", "120")))
IIKO_LOCK_SECONDS = IIKO_INTERVAL + 60      # qulf sikldan uzun — osilib qolsa ham bo'shaydi
_IIKO_OWNER = f"pid{os.getpid()}-{os.urandom(3).hex()}"


def iiko_sync_state(db: Session):
    """iiko_sync jadvalining yagona qatori (bo'lmasa yaratadi)."""
    st = db.get(models.IikoSync, 1)
    if st is None:
        db.add(models.IikoSync(id=1, last_ok=True, last_error=""))
        try:
            db.commit()
        except Exception:       # boshqa worker bir vaqtda yaratgan bo'lishi mumkin
            db.rollback()
        st = db.get(models.IikoSync, 1)
    return st


def _iiko_try_lock(db: Session) -> bool:
    """Qulfni olishga urinish. Bitta atomar UPDATE — SQLite'da ham, Postgres'da
    ham bir vaqtda faqat bitta worker muvaffaqiyat qozonadi (WEB_CONCURRENCY=2)."""
    iiko_sync_state(db)
    now = models.tashkent_now()
    res = db.execute(sqltext(
        "UPDATE iiko_sync SET lock_owner=:owner, lock_until=:until "
        "WHERE id=1 AND (lock_until IS NULL OR lock_until < :now)"),
        {"owner": _IIKO_OWNER, "until": now + timedelta(seconds=IIKO_LOCK_SECONDS),
         "now": now})
    db.commit()
    return (res.rowcount or 0) == 1


def _iiko_release_lock(db: Session, ok: bool, error: str = "",
                       added: int = 0, resolved: int = 0):
    """Qulfni bo'shatadi va oxirgi natijani yozadi."""
    try:
        db.execute(sqltext(
            "UPDATE iiko_sync SET lock_until=NULL, lock_owner='', last_run_at=:at, "
            "last_ok=:ok, last_error=:err, last_added=:added, last_resolved=:res "
            "WHERE id=1 AND lock_owner=:owner"),
            {"at": models.tashkent_now(), "ok": bool(ok), "err": (error or "")[:500],
             "added": added, "res": resolved, "owner": _IIKO_OWNER})
        db.commit()
    except Exception as e:
        db.rollback()
        print(">>> [MAXWAY] iiko qulfni bo'shatish xato:", e, flush=True)


def _iiko_menu_items(db: Session, product_ids, names: dict) -> dict:
    """{productId: MenuItem} — bazada yo'q taomlar avtomatik yaratiladi.

    To'liq menyu sinxronizatsiyasi qilinmaydi: faqat stopga tushgan pozitsiya
    MenuItem sifatida paydo bo'ladi."""
    pids = [p for p in product_ids if p]
    if not pids:
        return {}
    found = {}
    for i in range(0, len(pids), 400):      # IN (...) juda uzun bo'lmasin
        chunk = pids[i:i + 400]
        for mi in db.query(models.MenuItem).filter(models.MenuItem.ext_id.in_(chunk)).all():
            found[mi.ext_id] = mi
    fresh = 0
    for pid in pids:
        mi = found.get(pid)
        new_name = (names.get(pid) or "").strip()
        if mi is not None:
            if new_name and mi.name != new_name:    # iiko'da nom o'zgargan
                mi.name = new_name
            if not mi.is_active:
                mi.is_active = True
            continue
        mi = models.MenuItem(name=new_name or f"iiko {pid[:8]}", ext_id=pid, is_active=True)
        db.add(mi)
        found[pid] = mi
        fresh += 1
    if fresh:
        print(f">>> [MAXWAY] iiko: {fresh} ta yangi taom menyuga qo'shildi", flush=True)
    db.flush()
    return found


def iiko_linked_branches(db: Session):
    """iiko terminal guruhiga bog'langan filiallar."""
    return db.query(models.Branch).filter(
        models.Branch.iiko_terminal_id.isnot(None),
        models.Branch.iiko_terminal_id != "").all()


IIKO_UTC_OFFSET = timedelta(hours=5)    # iiko UTC beradi, biz Toshkent vaqtida yashaymiz


def _iiko_stop_time(info, fallback):
    """iiko'dagi `dateAdd` ni Toshkent vaqtiga o'giradi.

    Bu — stop KASSADA qachon qo'yilgani, bizning sinxron uni qachon ko'rgani emas.
    Farqi katta: birinchi sinxronda stopda bir yildan beri turgan pozitsiyalar ham
    bor edi (eng eskisi 13.11.2025), ular «bugun qo'yilgan» bo'lib chiqmasligi kerak.

    dateAdd bo'lmasa yoki o'qib bo'lmasa — fallback (odatda hozirgi vaqt)."""
    raw = (info or {}).get("date_add") if isinstance(info, dict) else None
    if not raw:
        return fallback
    try:
        t = datetime.strptime(str(raw)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return fallback
    return t + IIKO_UTC_OFFSET


def _iiko_sync_branch(db: Session, branch, current: dict, items: dict):
    """Bitta filialning stop-listini iiko holatiga keltiradi.

    Birinchi sinxronizatsiyada (branch.iiko_synced_at bo'sh) telegram JIM turadi —
    aks holda iiko'da turgan hamma stop bir vaqtda kanalga to'kilib ketardi."""
    silent = branch.iiko_synced_at is None
    current_pids = set(current)
    active = db.query(models.StopEntry).filter(
        models.StopEntry.branch_id == branch.id,
        models.StopEntry.resolved == False).all()

    by_pid = {}
    for e in active:
        mi = e.menu_item or db.get(models.MenuItem, e.menu_item_id)
        pid = (mi.ext_id or "") if mi else ""
        if pid:
            by_pid[pid] = e

    now = models.tashkent_now()
    created, closed = [], []
    for pid in current_pids - set(by_pid):
        mi = items.get(pid)
        if mi is None:
            continue
        e = models.StopEntry(
            branch_id=branch.id, menu_item_id=mi.id, reason=REASON_NOT_SET,
            comment="", supply_comment="", supply_confirmed=False,
            source=SOURCE_IIKO, created_by=None,
            created_at=_iiko_stop_time(current.get(pid), now))
        db.add(e)
        created.append(e)

    for pid, e in by_pid.items():
        if pid in current_pids:
            # qo'lda kiritilgan yozuv iiko'da ham chiqdi — dublikat yaratmay,
            # mavjud yozuvni avtomatikaga o'tkazamiz (tarixi saqlanadi)
            if (e.source or SOURCE_MANUAL) != SOURCE_IIKO:
                e.source = SOURCE_IIKO
            continue
        if (e.source or SOURCE_MANUAL) != SOURCE_IIKO:
            continue                    # eski qo'lda yozuvga tegmaymiz — tarixda qoladi
        e.resolved = True
        e.resolved_at = now
        closed.append(e)

    branch.iiko_synced_at = now
    db.flush()
    if silent:
        if created or closed:
            print(f">>> [MAXWAY] iiko: «{branch.name}» birinchi sinxron — "
                  f"{len(created)} stop, {len(closed)} yechim (telegram jim)", flush=True)
    else:
        if created:
            notify_stop_added(db, created, None)
        if closed:
            notify_stop_resolved(db, closed, None)
    return len(created), len(closed)


def iiko_sync_once(db: Session) -> dict:
    """Bitta sinxronizatsiya sikli. Qaytadi: natija lug'ati (diagnostika uchun).

    Xavfsizlik qoidasi uch holatga bo'linadi, chunki /api/1/stop_lists javobida
    faqat STOPI BOR guruhlar keladi (bo'sh ro'yxatli guruh umuman ko'rinmaydi):

      * guruh javobda bor          -> ro'yxat bo'yicha to'liq solishtirish;
      * javobda yo'q, lekin TIRIK  -> stop-listi bo'sh -> hammasi stopdan olinadi;
      * javobda yo'q va O'LIK      -> kassa o'chiq, holat noma'lum -> TEGILMAYDI.

    Ikkinchi holat bo'lmasa, filialdagi oxirgi taom stopdan olinganda guruh
    javobdan yo'qolardi va yozuvlar stop-listda abadiy osilib qolardi."""
    branches = iiko_linked_branches(db)
    if not branches:
        return {"ok": True, "added": 0, "resolved": 0, "branches": 0, "offline": [],
                "skipped": "Ни один филиал не связан с iiko"}

    client = iiko.get_client()
    org_ids = sorted({(b.iiko_org_id or "").strip()
                      for b in branches if (b.iiko_org_id or "").strip()})
    if not org_ids:
        org_ids = [o["id"] for o in client.organizations() if o.get("id")]
    # {terminalGroupId: {productId: {balance, sku, date_add}}}
    stops = client.stop_lists(org_ids)

    wanted = set()
    for b in branches:
        wanted |= set(stops.get(b.iiko_terminal_id) or {})
    names = client.resolve_names(org_ids, wanted) if wanted else {}
    items = _iiko_menu_items(db, wanted, names)

    # Tirik guruhlar: «bo'sh stop-list» ni «kassa o'chiq» dan ajratish uchun.
    # is_alive ishlamasa — eski, ehtiyotkor xatti-harakat (javobda yo'q = tegilmaydi).
    tg_ids = [b.iiko_terminal_id for b in branches if b.iiko_terminal_id]
    try:
        alive = client.alive_terminal_groups(org_ids, tg_ids)
    except iiko.IikoError as e:
        alive = set()
        print(">>> [MAXWAY] iiko: is_alive olinmadi, bo'sh ro'yxatlar tozalanmaydi:",
              str(e)[:200], flush=True)

    added_n, resolved_n, offline = 0, 0, []
    for b in branches:
        tg = b.iiko_terminal_id
        if tg in stops:
            current = stops[tg]
        elif tg in alive:
            current = {}            # kassa ishlayapti, stop-listi bo'sh
        else:
            offline.append(b.name)
            continue
        a, r = _iiko_sync_branch(db, b, current, items)
        added_n += a
        resolved_n += r
    db.commit()
    if offline:
        print(f">>> [MAXWAY] iiko: javob bermagan filiallar — {', '.join(offline)}", flush=True)
    return {"ok": True, "added": added_n, "resolved": resolved_n,
            "branches": len(branches), "offline": offline}


# ---------- filiallarni iiko'ga avtomatik bog'lash ----------
# 20 ta filialni qo'lda bog'lash uzoq va xato qilish oson (GUID o'rniga nom
# yozilib qolishi mumkin), shuning uchun admin panelidan bir tugma bilan
# bog'lanadi: filial nomi iiko tashkiloti nomiga to'g'ri kelsa, o'sha
# tashkilotning eng mos terminal guruhi tanlanadi.

# iiko'da nomlar kirillcha («Универсам»), bizda lotincha («UNIVERSAM») —
# solishtirish uchun harfma-harf o'giramiz.
_KIRIL = {
    "А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Е": "E", "Ё": "E",
    "Ж": "ZH", "З": "Z", "И": "I", "Й": "Y", "К": "K", "Л": "L", "М": "M",
    "Н": "N", "О": "O", "П": "P", "Р": "R", "С": "S", "Т": "T", "У": "U",
    "Ф": "F", "Х": "X", "Ц": "TS", "Ч": "CH", "Ш": "SH", "Щ": "SCH",
    "Ъ": "", "Ы": "Y", "Ь": "", "Э": "E", "Ю": "YU", "Я": "YA",
}


def _iiko_key(text: str) -> str:
    """Solishtirish uchun nom: kirill -> lotin, faqat harf va raqamlar."""
    out = []
    for ch in (text or "").upper():
        out.append(_KIRIL.get(ch, ch))
    return "".join(c for c in "".join(out) if c.isalnum())


def _iiko_branch_tail(name: str) -> str:
    """«MW01-UNIVERSAM» -> «UNIVERSAM». Bitta tashkilotda bir nechta NUQTA
    bo'lganda (MW01 ichida Универсам va Фонтан) kerakli guruhni shu bo'lak
    ajratadi."""
    tail = (name or "").split("-", 1)[1] if "-" in (name or "") else (name or "")
    return _iiko_key(tail)


def _iiko_pick_group(branch_name: str, groups: list, alive: set):
    """Filialga eng mos terminal guruh. Qaytadi: (guruh, shubhalimi).

    Ballar: nomi filialga mos kelsa +100 (eng kuchli belgi), kassasi tirik
    bo'lsa +10, «Зал» bo'lsa +5 (asosiy zal odatda doim ishlaydi)."""
    tail = _iiko_branch_tail(branch_name)
    best, scored = None, []
    for g in groups:
        key = _iiko_key(g.get("name"))
        score = 1
        if len(tail) >= 4 and tail in key:
            score += 100
        if g.get("id") in alive:
            score += 10
        if "ZAL" in key:
            score += 5
        scored.append((score, g))
    if not scored:
        return None, False
    scored.sort(key=lambda x: -x[0])
    best_score = scored[0][0]
    # bir xil ballik bir nechta nomzod bo'lsa — odam ko'rib chiqsin
    shubhali = sum(1 for sc, _ in scored if sc == best_score) > 1
    return scored[0][1], shubhali


def iiko_autobind(db: Session, force: bool = False) -> dict:
    """Filiallarni nomi bo'yicha iiko tashkilotlariga bog'laydi.

    force=False — allaqachon TO'G'RI bog'langanlarga tegilmaydi (terminal_id
    haqiqiy GUID bo'lsa). Noto'g'ri qiymat (masalan GUID o'rniga nom) yozilgan
    bo'lsa — ustidan yoziladi."""
    client = iiko.get_client()
    orgs = client.organizations()
    org_by_key = {_iiko_key(o.get("name")): o for o in orgs}
    tg = client.terminal_groups([o["id"] for o in orgs if o.get("id")])
    all_ids = {t["id"] for items in tg.values() for t in items if t.get("id")}
    try:
        alive = client.alive_terminal_groups([o["id"] for o in orgs], sorted(all_ids))
    except iiko.IikoError:
        alive = set()

    bogilandi, otkazildi, topilmadi, shubhali = [], [], [], []
    for b in db.query(models.Branch).order_by(models.Branch.name).all():
        cur = (b.iiko_terminal_id or "").strip()
        if cur in all_ids and not force:
            otkazildi.append(b.name)          # allaqachon to'g'ri bog'langan
            continue
        o = org_by_key.get(_iiko_key(b.name))
        if not o:
            topilmadi.append(b.name)
            continue
        g, ikkilanish = _iiko_pick_group(b.name, tg.get(o["id"]) or [], alive)
        if not g:
            topilmadi.append(b.name)
            continue
        _apply_iiko_bind(b, f"{g['id']}|{o['id']}|{g.get('name') or ''}")
        bogilandi.append(f"{b.name} -> {g.get('name')}")
        if ikkilanish:
            shubhali.append(b.name)
    db.commit()
    return {"ok": True, "bound": bogilandi, "skipped": otkazildi,
            "not_found": topilmadi, "ambiguous": shubhali}


def iiko_sync_locked(db: Session) -> dict:
    """Qulf bilan bitta sikl. Boshqa worker ishlayotgan bo'lsa — o'tkazib yuboradi."""
    if not iiko.iiko_enabled():
        return {"ok": False, "error": "apiKey не задан (MAXWAY_IIKO_LOGIN)"}
    if not _iiko_try_lock(db):
        return {"ok": True, "added": 0, "resolved": 0,
                "skipped": "Синхронизация уже идёт в другом процессе"}
    try:
        res = iiko_sync_once(db)
        _iiko_release_lock(db, True, "", res.get("added", 0), res.get("resolved", 0))
        return res
    except Exception as e:
        db.rollback()
        _iiko_release_lock(db, False, str(e))
        print(">>> [MAXWAY] iiko sync xato:", e, flush=True)
        return {"ok": False, "error": str(e)}


_IIKO_THREAD = None          # fon oqimi — /api/iiko/status da tirikligi ko'rinadi


def _iiko_loop():
    """Fon oqimi: har IIKO_INTERVAL soniyada sinxronizatsiya."""
    import time
    time.sleep(10)          # ilova to'liq ko'tarilsin
    while True:
        db = SessionLocal()
        try:
            iiko_sync_locked(db)
        except Exception as e:
            print(">>> [MAXWAY] iiko loop xato:", e, flush=True)
        finally:
            db.close()
        time.sleep(IIKO_INTERVAL)


def start_iiko_worker():
    """apiKey berilgan bo'lsa fon sinxronizatsiyasini ishga tushiradi.
    MAXWAY_IIKO_SYNC=0 bilan o'chirib qo'yish mumkin (test/lokal ish uchun)."""
    if os.environ.get("MAXWAY_IIKO_SYNC", "1").strip() in ("0", "off", "false"):
        print(">>> [MAXWAY] iiko sync MAXWAY_IIKO_SYNC=0 bilan o'chirilgan", flush=True)
        return
    if not iiko.iiko_enabled():
        print(">>> [MAXWAY] iiko: apiKey yo'q — avtomatik sync o'chirilgan", flush=True)
        return
    import threading
    global _IIKO_THREAD
    _IIKO_THREAD = threading.Thread(target=_iiko_loop, daemon=True, name="iiko-sync")
    _IIKO_THREAD.start()
    print(f">>> [MAXWAY] iiko sync ishga tushdi (har {IIKO_INTERVAL} s, "
          f"pid={os.getpid()})", flush=True)


start_iiko_worker()


# ---------- iiko webhook: token talab qilmaydigan kanal ----------
# iikoWeb → Внешние заказы → API логин → Подключённые точки → веб-хуки.
# Bu kanal access_token so'ramaydi: iiko o'zi bizga POST qiladi. Shuning uchun
# apiKey /api/1/access_token dan token ololmayotgan holatda ham ishlaydi.
#
# Hozircha faqat YOZIB OLADI, stop-listga tegmaydi. Sabab: iiko to'liq ro'yxat
# yuboradimi yoki faqat o'zgargan pozitsiyalarnimi — hujjatda aniq emas.
# Delta'ni to'liq ro'yxat deb qabul qilsak, _iiko_sync_branch qolgan hamma
# taomni stopdan olib yuborardi. Real hodisalarni ko'rgach tahlil qo'shiladi.
IIKO_WEBHOOK_TOKEN = os.environ.get("MAXWAY_IIKO_WEBHOOK_TOKEN", "").strip()
IIKO_WEBHOOK_KEEP = 300          # nechta oxirgi hodisa bazada qoladi
IIKO_WEBHOOK_BODY_MAX = 20000    # bitta yozuvda saqlanadigan JSON uzunligi

# iikoWeb'da filtrni sozlash qo'lda va xato qilish oson, shuning uchun himoya
# shu yerda ham turadi: 22 filialdan oqib keladigan zakaz hodisalari bazani
# to'ldirib yubormasin. Bular jurnalga YOZILMAYDI, faqat sanaladi.
# Ro'yxat "taqiq" tamoyilida: stop-list hodisasi aynan qanday nomlanishini hali
# ko'rmadik, shuning uchun notanish tur baribir jurnalga tushadi.
IIKO_WEBHOOK_SKIP_TYPES = {
    "deliveryorderupdate", "deliveryordererror",
    "tableorderupdate", "tableordererror",
    "reserveupdate", "reserveerror",
    "personalshiftupdate",
}


def _iiko_webhook_count_skip(db: Session, event_type: str):
    """O'tkazib yuborilgan hodisani sanaydi (iiko_webhook_skips jadvalida).

    Sanoq xotirada emas, bazada: WEB_CONCURRENCY=2 bo'lgani uchun xotiradagi
    sanoq har worker'da alohida chiqib, jurnal goh o'sib goh kamayib ko'rinardi.
    Sanoq faqat diagnostika uchun — xato bo'lsa hodisa qabuli buzilmasin."""
    t = (event_type or "?")[:64]
    now = models.tashkent_now()
    try:
        res = db.execute(sqltext(
            "UPDATE iiko_webhook_skips SET n = n + 1, last_at = :at "
            "WHERE event_type = :t"), {"at": now, "t": t})
        if (res.rowcount or 0) == 0:
            db.add(models.IikoWebhookSkip(event_type=t, n=1, last_at=now))
        db.commit()
    except Exception:
        db.rollback()       # bir vaqtda ikki worker qo'shsa — keyingisida sanaladi


def _iiko_webhook_authorized(request: Request) -> bool:
    """iikoWeb'dagi «Токен авторизации» bilan solishtiradi.

    Token Authorization sarlavhasida keladi; «Bearer » prefiksi bilan ham,
    prefiksiz ham bo'lishi mumkin — ikkalasi ham qabul qilinadi."""
    if not IIKO_WEBHOOK_TOKEN:
        return False
    got = (request.headers.get("authorization") or "").strip()
    if got.lower().startswith("bearer "):
        got = got[7:].strip()
    return bool(got) and hmac.compare_digest(got, IIKO_WEBHOOK_TOKEN)


def _iiko_stoplist_updates(info: dict) -> list:
    """StopListUpdate hodisasidan terminal guruhlar ro'yxati.

    Haqiqiy payload (2026-09-06 da o'lchandi):
        "eventInfo": {"terminalGroupsStopListsUpdates":
                      [{"id": "<terminalGroupId>", "isFull": false}]}

    Diqqat: ichida taomlar YO'Q — bu shunchaki «shu terminal guruhning
    stop-listi o'zgardi» degan xabar. Nima o'zgarganini bilish uchun
    /api/1/stop_lists ni so'rash kerak (u esa access_token talab qiladi)."""
    ups = info.get("terminalGroupsStopListsUpdates")
    out = []
    if isinstance(ups, list):
        for u in ups:
            if isinstance(u, dict) and u.get("id"):
                out.append((str(u["id"])[:64], bool(u.get("isFull"))))
    return out


def _iiko_webhook_rows(payload) -> list:
    """Xom payload'ni jurnal qatorlariga ajratadi.

    iiko odatda hodisalar RO'YXATINI yuboradi; ro'yxat bo'lmasa — bitta qator.
    StopListUpdate ichida bir nechta terminal guruh bo'lishi mumkin — har biriga
    alohida qator, chunki keyinchalik ular filialga alohida bog'lanadi."""
    events = payload if isinstance(payload, list) else [payload]
    rows = []
    for ev in events[:50]:          # bitta so'rovda juda ko'p bo'lsa — cheklaymiz
        if not isinstance(ev, dict):
            rows.append({"event_type": "", "org_id": "", "terminal_group_id": "",
                         "note": "hodisa obyekt emas", "raw": ev})
            continue
        info = ev.get("eventInfo")
        info = info if isinstance(info, dict) else {}
        base = {
            "event_type": str(ev.get("eventType") or "")[:64],
            "org_id": str(ev.get("organizationId")
                          or info.get("organizationId") or "")[:64],
            "raw": ev,
        }
        updates = _iiko_stoplist_updates(info)
        if updates:
            for tg, is_full in updates:
                rows.append(dict(base, terminal_group_id=tg,
                                 note="isFull=true" if is_full else "isFull=false"))
            continue
        rows.append(dict(base, note="",
                         terminal_group_id=str(info.get("terminalGroupId")
                                               or ev.get("terminalGroupId") or "")[:64]))
    return rows


# Webhook turtkisi: iiko stop-list o'zgarganini o'zi aytadi, biz darrov
# sinxronlaymiz. Fon oqimiga qaraganda ishonchliroq — kelgan so'rovning o'zi
# ilovani uyg'otadi va yangilanish 2 daqiqa emas, bir necha soniyada ko'rinadi.
IIKO_KICK_MIN_GAP = 15           # bir necha filial birdan xabar bersa — bir marta
_iiko_kick_at = 0.0
_iiko_kick_lock = threading.Lock()


def _iiko_kick_sync():
    """Webhook kelganda sinxronizatsiyani fonda ishga tushiradi.

    Tez-tez kelganda takror ishga tushmasin: IIKO_KICK_MIN_GAP soniyadan
    tez-tez emas. Bir vaqtda ikki sinxron ketishidan iiko_sync jadvalidagi
    qulf himoya qiladi."""
    import time as _t
    global _iiko_kick_at
    with _iiko_kick_lock:
        if _t.monotonic() - _iiko_kick_at < IIKO_KICK_MIN_GAP:
            return False
        _iiko_kick_at = _t.monotonic()

    def _run():
        db = SessionLocal()
        try:
            res = iiko_sync_locked(db)
            if res.get("added") or res.get("resolved"):
                print(f">>> [MAXWAY] iiko webhook turtkisi: +{res.get('added')} "
                      f"-{res.get('resolved')}", flush=True)
        except Exception as e:
            print(">>> [MAXWAY] iiko webhook turtkisi xato:", e, flush=True)
        finally:
            db.close()

    threading.Thread(target=_run, daemon=True, name="iiko-kick").start()
    return True


def _iiko_webhook_prune(db: Session):
    """Jurnal cheksiz o'smasin — oxirgi IIKO_WEBHOOK_KEEP tadan boshqasi o'chadi."""
    try:
        total = db.query(func.count(models.IikoWebhookEvent.id)).scalar() or 0
        if total <= IIKO_WEBHOOK_KEEP + 50:     # har safar emas, to'planib qolganda
            return
        cut = db.query(models.IikoWebhookEvent.id).order_by(
            models.IikoWebhookEvent.id.desc()).offset(IIKO_WEBHOOK_KEEP).first()
        if cut:
            db.query(models.IikoWebhookEvent).filter(
                models.IikoWebhookEvent.id <= cut[0]).delete(synchronize_session=False)
            db.commit()
    except Exception as e:
        db.rollback()
        print(">>> [MAXWAY] iiko webhook jurnalini tozalash xato:", e, flush=True)


@app.post("/iiko/webhook")
async def iiko_webhook(request: Request, db: Session = Depends(get_db)):
    """iiko hodisalarini qabul qiladi va jurnalga yozadi.

    DOIM 200 qaytaradi. iiko javob bermagan manzilga yuborishni to'xtatadi
    («Ограничения на отправку: веб-хуки не доставляются на указанный url»),
    shuning uchun ichkarida xato chiqsa ham 200 beramiz — sabab jurnalga
    yoziladi, hodisa esa yo'qolmaydi."""
    ok_auth = _iiko_webhook_authorized(request)
    try:
        raw = (await request.body()).decode("utf-8", "replace")
    except Exception as e:
        print(">>> [MAXWAY] iiko webhook: tanani o'qib bo'lmadi:", e, flush=True)
        return JSONResponse({"ok": True})
    note = "" if ok_auth else "token mos emas — faqat jurnalga yozildi"
    try:
        rows = _iiko_webhook_rows(json.loads(raw) if raw.strip() else None)
    except Exception as e:
        rows = [{"event_type": "", "org_id": "", "terminal_group_id": "",
                 "note": f"JSON emas: {e}"[:200], "raw": None}]
    keep = []
    for r in rows:
        if r["event_type"].lower() in IIKO_WEBHOOK_SKIP_TYPES:
            _iiko_webhook_count_skip(db, r["event_type"])
            continue
        keep.append(r)
    if not keep:
        return JSONResponse({"ok": True})
    try:
        for r in keep:
            body = (json.dumps(r["raw"], ensure_ascii=False)
                    if r["raw"] is not None else raw)
            db.add(models.IikoWebhookEvent(
                event_type=r["event_type"], org_id=r["org_id"],
                terminal_group_id=r["terminal_group_id"], authorized=ok_auth,
                note=(r["note"] or note)[:200], body=body[:IIKO_WEBHOOK_BODY_MAX]))
        db.commit()
        _iiko_webhook_prune(db)
    except Exception as e:
        db.rollback()
        print(">>> [MAXWAY] iiko webhook: jurnalga yozib bo'lmadi:", e, flush=True)
    # stop-list o'zgargan bo'lsa — darrov sinxronlaymiz (payloadda taomlar
    # kelmaydi, faqat «o'zgardi» degan xabar, shuning uchun API'dan o'qiymiz)
    if ok_auth and any(r["event_type"].lower() == "stoplistupdate" for r in keep):
        _iiko_kick_sync()
    return JSONResponse({"ok": True})


@app.post("/stoplist/add")
def stoplist_add(request: Request, menu_item_id: List[int] = Form([]),
                 menu_name: List[str] = Form([]), branch_id: str = Form(""),
                 reason: str = Form(""), comment: str = Form(""),
                 db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not has_perm(user, "add_stop"):
        return RedirectResponse("/stoplist?err=" + urllib.parse.quote(
            "Нет прав на добавление в стоп-лист"), 302)
    # filial: klient — doim o'ziniki; admin/менеджер — formadan
    if user.role == Role.client:
        b_id = user.user_branch_id
    else:
        b_id = int(branch_id) if str(branch_id).isdigit() else None
    # iiko boshqaradigan filialga qo'lda qo'shib bo'lmaydi: 2 daqiqadan keyin
    # sinxronizatsiya uni baribir olib tashlardi
    if branch_is_iiko(db, b_id):
        return RedirectResponse("/stoplist?err=" + urllib.parse.quote(
            "Стоп-лист филиала заполняется автоматически из iiko — добавлять вручную нельзя"), 302)
    # taomlar: id bo'yicha (yangi forma) yoki nomi bo'yicha (eski forma)
    ids = list(menu_item_id)
    for nm in menu_name:
        mi = db.query(models.MenuItem).filter(
            models.MenuItem.name == (nm or "").strip(),
            models.MenuItem.is_active == True).first()
        if mi and mi.id not in ids:
            ids.append(mi.id)
    created, errors, skipped = _create_stop_entries(db, user, b_id, ids, reason, comment)
    if errors:
        # xato bo'lsa — qo'shish sahifasiga qaytamiz, foydalanuvchi tuzatsin
        return RedirectResponse("/stoplist/new?err=" + urllib.parse.quote("; ".join(errors)), 302)
    msg = f"Добавлено записей: {len(created)}"
    if skipped:
        msg += f" · уже в стоп-листе: {', '.join(skipped[:5])}"
    return RedirectResponse("/stoplist?ok=" + urllib.parse.quote(msg), 302)


def _apply_stop_update(db: Session, user, e, data: dict):
    """Yozuvni tahrirlash — har bir maydon o'z ruxsatiga tekshiriladi.
    Qaytadi: (o'zgardimi, xato matni yoki None, HTTP kod)."""
    changed = False
    prev_reason = e.reason        # sabab «не указана» dan aniqqa o'tsa — xabar ketadi
    # --- filial maydonlari: причина, комментарий филиала ---
    wants_branch = any(k in data for k in ("reason", "branch_comment"))
    if wants_branch:
        if not can_edit_stop_branch_fields(user, e):
            return False, "Нет прав на редактирование полей филиала", 403
        reason = data.get("reason", e.reason)
        comment = data.get("branch_comment", e.comment)
        errs, clean = _validate_stop(db, e.branch_id, e.menu_item_id, reason, comment)
        if errs:
            return False, "; ".join(errs), 400
        if e.reason != reason:
            e.reason = reason; changed = True
        if (e.comment or "") != clean["comment"]:
            e.comment = clean["comment"]; changed = True
    # --- снабжение izohi ---
    if "supply_comment" in data:
        if not can_edit_stop_supply_comment(user, e):
            return False, "Нет прав на комментарий снабжения", 403
        val = (data["supply_comment"] or "").strip()
        if len(val) > STOP_COMMENT_MAX:
            return False, f"Комментарий снабжения — максимум {STOP_COMMENT_MAX} символов", 400
        if (e.supply_comment or "") != val:
            e.supply_comment = val; changed = True
    # --- подтверждение причины стопа (ДА/НЕТ) ---
    if "supply_confirmed" in data:
        if not can_confirm_stop(user, e):
            return False, "Нет прав на подтверждение причины стопа", 403
        val = _parse_bool(data["supply_confirmed"])
        if bool(e.supply_confirmed) != val:
            e.supply_confirmed = val
            e.confirmed_by = user.id if val else None
            e.confirmed_at = models.tashkent_now() if val else None
            changed = True
    if changed:
        _touch_stop(e, user)
        db.commit()
        notify_stop_reason_set(db, e, user, prev_reason)
    return changed, None, 200


@app.post("/stoplist/{sid}/edit")
def stoplist_edit(sid: int, request: Request,
                  reason: str = Form(None), branch_comment: str = Form(None),
                  supply_comment: str = Form(None), supply_confirmed: str = Form(None),
                  fields: str = Form(""), db: Session = Depends(get_db)):
    """Yozuvni tahrirlash. `fields` — qaysi maydonlar yuborilgani (vergul bilan)."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    e = db.get(models.StopEntry, sid)
    if not e:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    if not can_view_stop(user, e):
        raise HTTPException(status_code=403, detail="Нет доступа к этой записи")
    sent = {n.strip() for n in fields.split(",") if n.strip()}
    data = {}
    for name, val in (("reason", reason), ("branch_comment", branch_comment),
                      ("supply_comment", supply_comment),
                      ("supply_confirmed", supply_confirmed)):
        # checkbox yuborilmasa None keladi — shuning uchun `fields` ro'yxatiga tayanamiz
        if name in sent or (val is not None and not sent):
            data[name] = val if val is not None else ""
    _, err, code = _apply_stop_update(db, user, e, data)
    if err:
        raise HTTPException(status_code=code, detail=err)
    return RedirectResponse(f"/stoplist/{sid}?ok=" + urllib.parse.quote("Сохранено"), 302)


@app.post("/stoplist/{sid}/comment")
def stoplist_comment(sid: int, request: Request, comment: str = Form(""),
                     db: Session = Depends(get_db)):
    """Снабжение xodimi o'z izohini (supply_comment) qo'shadi/tahrirlaydi."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    e = db.get(models.StopEntry, sid)
    if not e:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    _, err, code = _apply_stop_update(db, user, e, {"supply_comment": comment})
    if err:
        raise HTTPException(status_code=code, detail=err)
    ref = request.headers.get("referer") or "/stoplist"
    dest = "/stoplist/history" if "history" in ref else "/stoplist"
    return RedirectResponse(dest, 302)


@app.post("/stoplist/{sid}/confirm")
def stoplist_confirm(sid: int, request: Request, supply_confirmed: str = Form("0"),
                     supply_comment: str = Form(None), db: Session = Depends(get_db)):
    """Подтверждение причины стопа (ДА/НЕТ)."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    e = db.get(models.StopEntry, sid)
    if not e:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    data = {"supply_confirmed": supply_confirmed}
    if supply_comment is not None:
        data["supply_comment"] = supply_comment
    _, err, code = _apply_stop_update(db, user, e, data)
    if err:
        raise HTTPException(status_code=code, detail=err)
    ref = request.headers.get("referer") or "/stoplist"
    return RedirectResponse(ref, 302)


@app.post("/stoplist/{sid}/resolve")
def stoplist_resolve(sid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    e = db.get(models.StopEntry, sid)
    if e:
        if not _can_resolve_entry(user, e):
            raise HTTPException(status_code=403, detail="Нет прав убирать из стоп-листа")
        e.resolved = True
        e.resolved_at = models.tashkent_now()
        _touch_stop(e, user)
        db.commit()
        notify_stop_resolved(db, [e], user)
    return RedirectResponse("/stoplist", 302)


def _can_resolve_entry(user, e) -> bool:
    """Yozuvni stopdan olish huquqi.
    MUHIM: filial (client) faqat O'Z filiali yozuvini olishi mumkin —
    resolve_stop ruxsati unga boshqa filialga tegish huquqini bermaydi.
    iiko boshqaradigan yozuvni esa hech kim qo'lda olmaydi — taom iiko'dan
    chiqqanda sinxronizatsiya o'zi oladi (aks holda 2 daqiqadan keyin qaytardi)."""
    if e is not None and (e.source or SOURCE_MANUAL) == SOURCE_IIKO:
        return False
    if not has_perm(user, "resolve_stop"):
        return False
    if user.role == Role.client:
        return bool(user.user_branch_id) and e.branch_id == user.user_branch_id
    return True


@app.post("/stoplist/resolve-bulk")
def stoplist_resolve_bulk(request: Request, sid: List[int] = Form([]),
                          db: Session = Depends(get_db)):
    """Bir vaqtda bir nechta taomni stopdan olish (belgilangan qatorlar)."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not sid:
        return RedirectResponse("/stoplist?err=" + urllib.parse.quote(
            "Не выбрано ни одной записи"), 302)
    entries = db.query(models.StopEntry).filter(
        models.StopEntry.id.in_(sid),
        models.StopEntry.resolved == False).all()
    if not entries:
        return RedirectResponse("/stoplist?err=" + urllib.parse.quote(
            "Записи не найдены или уже сняты"), 302)
    # ruxsat har bir yozuv uchun alohida tekshiriladi
    for e in entries:
        if not _can_resolve_entry(user, e):
            raise HTTPException(status_code=403,
                                detail="Нет прав убирать из стоп-листа")
    now = models.tashkent_now()
    for e in entries:
        e.resolved = True
        e.resolved_at = now
        _touch_stop(e, user)
    db.commit()
    notify_stop_resolved(db, entries, user)
    return RedirectResponse("/stoplist?ok=" + urllib.parse.quote(
        f"Снято со стопа: {len(entries)}"), 302)


@app.post("/stoplist/menu/add")
def stoplist_menu_add(request: Request, name: str = Form(...), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or not can_manage_menu(user):
        return RedirectResponse("/login", 302)
    for line in name.splitlines():
        nm = line.strip()
        if nm and not db.query(models.MenuItem).filter(models.MenuItem.name == nm).first():
            db.add(models.MenuItem(name=nm))
    db.commit()
    return RedirectResponse("/stoplist/menu", 302)


@app.post("/stoplist/menu/{mid}/delete")
def stoplist_menu_delete(mid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or not can_manage_menu(user):
        return RedirectResponse("/login", 302)
    m = db.get(models.MenuItem, mid)
    if m:
        db.query(models.StopEntry).filter(models.StopEntry.menu_item_id == mid).delete()
        db.delete(m); db.commit()
    return RedirectResponse("/stoplist/menu", 302)


# ===================== MENYU YUKLASH (Excel/PDF) + STOP-LIST EXPORT =====================
def _parse_menu_file(filename, data):
    """Excel (.xlsx) yoki PDF fayldan taom nomlarini ajratib oladi. Nomlar ro'yxatini qaytaradi."""
    names = []
    fn = (filename or "").lower()
    if fn.endswith((".xlsx", ".xlsm")):
        import openpyxl, io
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                for cell in row:
                    if isinstance(cell, str) and cell.strip() and len(cell.strip()) >= 2:
                        names.append(cell.strip())
        wb.close()
    elif fn.endswith(".pdf"):
        from pypdf import PdfReader
        import io
        reader = PdfReader(io.BytesIO(data))
        for page in reader.pages:
            for line in (page.extract_text() or "").splitlines():
                s = line.strip()
                if len(s) >= 2:
                    names.append(s)
    else:
        raise ValueError("Faqat .xlsx yoki .pdf")
    # takrorlarni olib tashlaymiz (tartibni saqlab)
    seen, out = set(), []
    for n in names:
        if n not in seen:
            seen.add(n); out.append(n)
    return out


@app.post("/stoplist/menu/upload")
def stoplist_menu_upload(request: Request, replace: str = Form(""),
                         file: UploadFile = File(...), db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or not can_manage_menu(user):
        return RedirectResponse("/login", 302)
    try:
        data = file.file.read()
        names = _parse_menu_file(file.filename, data)
    except Exception as e:
        return RedirectResponse(f"/stoplist/menu?sync={urllib.parse.quote('Ошибка файла: ' + str(e)[:120])}", 302)
    if replace == "1":
        # eski menyuni o'chiramiz (stop-listlar bilan)
        db.query(models.StopEntry).delete(synchronize_session=False)
        db.query(models.MenuItem).delete(synchronize_session=False)
    added = 0
    for nm in names:
        if not db.query(models.MenuItem).filter(models.MenuItem.name == nm).first():
            db.add(models.MenuItem(name=nm, is_active=True)); added += 1
    db.commit()
    msg = f"Меню загружено: {added} новых из {len(names)} (файл: {file.filename})"
    return RedirectResponse(f"/stoplist/menu?sync={urllib.parse.quote(msg)}", 302)


@app.post("/stoplist/menu/clear")
def stoplist_menu_clear(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user or not can_manage_menu(user):
        return RedirectResponse("/login", 302)
    db.query(models.StopEntry).delete(synchronize_session=False)
    db.query(models.MenuItem).delete(synchronize_session=False)
    db.commit()
    return RedirectResponse("/stoplist/menu?sync=" + urllib.parse.quote("Меню очищено"), 302)


def _xlsx_title(name, used):
    bad = '[]:*?/\\'
    t = "".join(c for c in (name or "—") if c not in bad)[:28] or "Лист"
    base = t; i = 2
    while t in used:
        t = f"{base[:25]} {i}"; i += 1
    used.add(t); return t


@app.get("/stoplist/export")
def stoplist_export(request: Request, mode: str = "active",
                    branch_id: str = "", menu_item_id: str = "", reason: str = "",
                    confirmed: str = "", date_from: str = "", date_to: str = "",
                    month: str = "", sort_by: str = "", sort_order: str = "desc",
                    db: Session = Depends(get_db)):
    """Excel eksport — ekrandagi filtrlar va saralash aynan qo'llanadi."""
    user = current_user(request, db)
    if not user or not can_see_stoplist(user):
        return RedirectResponse("/login", 302)
    if not has_perm(user, "export_stop"):
        raise HTTPException(status_code=403, detail="Нет прав на выгрузку в Excel")
    import openpyxl, io
    from openpyxl.styles import Font, PatternFill, Alignment
    from sqlalchemy.orm import joinedload
    from fastapi.responses import StreamingResponse
    resolved = (mode == "history")
    f = _stop_filters(user, branch_id, menu_item_id, reason, confirmed,
                      date_from, date_to, month)
    q = _stop_query(db, user, f, resolved).options(
        joinedload(models.StopEntry.creator))
    if not sort_by:
        sort_by = "resolved_at" if resolved else "created_at"
    q, _sb, _so = _stop_sorted(q, sort_by, sort_order, resolved)
    entries = q.all()

    headers = ["Добавлено", "Филиал", "Блюдо", "Причина", "Комментарий Филиала",
               "Подтверждение причины стопа", "Комментарий"]
    widths = [18, 24, 34, 28, 30, 22, 30]
    if resolved:
        # tarixda «Убрано» yonida — grafik bo'yicha qancha turgani (sahifadagidek)
        headers += ["Убрано", "На стопе был"]
        widths += [18, 16]

    def row(e):
        r = [e.created_at.strftime("%d.%m.%Y %H:%M") if e.created_at else "",
             e.branch.name if e.branch else "—",
             e.menu_item.name if e.menu_item else "—",
             REASON_LABELS.get(e.reason, e.reason),
             e.comment or "",
             CONFIRM_LABELS[bool(e.supply_confirmed)],
             e.supply_comment or ""]
        if resolved:
            r.append(e.resolved_at.strftime("%d.%m.%Y %H:%M") if e.resolved_at else "")
            r.append(stop_duration(e))
        return r

    head_fill = PatternFill("solid", fgColor="1E293B")
    head_font = Font(color="FFFFFF", bold=True)
    head_align = Alignment(vertical="center", wrap_text=True)

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    def fill(title, items):
        ws = wb.create_sheet(title)
        ws.append(headers)
        for c in ws[1]:
            c.fill = head_fill; c.font = head_font; c.alignment = head_align
        for e in items:
            ws.append(row(e))
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
        ws.freeze_panes = "A2"

    fill("Все филиалы", entries)
    # har bir filial uchun alohida varaq (klient bo'lmasa)
    if user.role != Role.client:
        by_branch = {}
        for e in entries:
            bn = e.branch.name if e.branch else "—"
            by_branch.setdefault(bn, []).append(e)
        used = {"Все филиалы"}
        for bn in sorted(by_branch):
            fill(_xlsx_title(bn, used), by_branch[bn])

    buf = io.BytesIO()
    wb.save(buf); buf.seek(0)
    tag = "product_stops_history" if resolved else "product_stops"
    fname = f"{tag}_{models.tashkent_now().strftime('%Y-%m-%d')}.xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.get("/stoplist/new", response_class=HTMLResponse)
def stoplist_new_page(request: Request, err: str = "", db: Session = Depends(get_db)):
    """Stopga qo'shish — alohida to'liq sahifa."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if not has_perm(user, "add_stop"):
        return RedirectResponse("/stoplist?err=" + urllib.parse.quote(
            "Нет прав на добавление в стоп-лист"), 302)
    if _add_blocked_by_iiko(db, user):
        return RedirectResponse("/stoplist?err=" + urllib.parse.quote(
            "Стоп-лист филиала заполняется автоматически из iiko — добавлять вручную нельзя"), 302)
    is_client = user.role == Role.client
    menu_items = sorted_by_name(db.query(models.MenuItem).filter(
        models.MenuItem.is_active == True).all())
    # allaqachon stopda turgan taomlar — qayta tanlanmasin
    br_id = user.user_branch_id if is_client else None
    on_stop = set()
    if br_id:
        on_stop = {r[0] for r in db.query(models.StopEntry.menu_item_id).filter(
            models.StopEntry.branch_id == br_id,
            models.StopEntry.resolved == False).all()}
    return templates.TemplateResponse(request, "stoplist_new.html", {
        "request": request, "user": user, "active": "stoplist",
        "is_client": is_client, "menu_items": menu_items, "on_stop": on_stop,
        "branches": [] if is_client else sorted_by_name(db.query(models.Branch).all()),
        "my_branch": db.get(models.Branch, br_id) if br_id else None,
        "err_msg": err,
    })


@app.get("/stoplist/{sid}", response_class=HTMLResponse)
def stoplist_detail(sid: int, request: Request, ok: str = "", err: str = "",
                    db: Session = Depends(get_db)):
    """Yozuv haqida to'liq ma'lumot (просмотр) + ruxsat bo'lsa tahrirlash formasi."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    from sqlalchemy.orm import joinedload
    e = (db.query(models.StopEntry)
         .options(joinedload(models.StopEntry.branch),
                  joinedload(models.StopEntry.menu_item),
                  joinedload(models.StopEntry.confirmer))
         .filter(models.StopEntry.id == sid).first())
    if not e:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    if not can_view_stop(user, e):
        raise HTTPException(status_code=403, detail="Нет доступа к этой записи")
    return templates.TemplateResponse(request, "stoplist_detail.html", {
        "request": request, "user": user,
        "active": "stophistory" if e.resolved else "stoplist",
        "e": e, "ok_msg": ok, "err_msg": err,
        "can_edit_branch": can_edit_stop_branch_fields(user, e),
        "can_edit_supply": can_edit_stop_supply_comment(user, e),
        "can_confirm": can_confirm_stop(user, e),
    })


# ===================== STOP-LIST JSON API =====================
@app.get("/api/product-stops")
def api_product_stops(request: Request, mode: str = "active",
                      branch_id: str = "", menu_item_id: str = "", reason: str = "",
                      confirmed: str = "", date_from: str = "", date_to: str = "",
                      month: str = "", sort_by: str = "created_at",
                      sort_order: str = "desc", page: str = "1", page_size: str = "",
                      db: Session = Depends(get_db)):
    """Stop-list ro'yxati: filtr + saralash + sahifalash."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    if not can_see_stoplist(user):
        raise HTTPException(status_code=403, detail="Нет доступа к стоп-листу")
    resolved = (mode == "history")
    f = _stop_filters(user, branch_id, menu_item_id, reason, confirmed,
                      date_from, date_to, month)
    q = _stop_query(db, user, f, resolved)
    q, sb, so = _stop_sorted(q, sort_by, sort_order, resolved)
    items, pg = _stop_page(q, page, page_size)
    return JSONResponse({"items": [_stop_dict(e) for e in items],
                         "sort_by": sb, "sort_order": so, **pg})


@app.get("/api/product-stops/{sid}")
def api_product_stop_detail(sid: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    e = db.get(models.StopEntry, sid)
    if not e:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    if not can_view_stop(user, e):
        raise HTTPException(status_code=403, detail="Нет доступа к этой записи")
    return JSONResponse(_stop_dict(e))


@app.post("/api/product-stops")
async def api_product_stop_create(request: Request, db: Session = Depends(get_db)):
    """Yangi stop yozuvi. created_at/created_by — faqat backend belgilaydi."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    if not has_perm(user, "add_stop"):
        raise HTTPException(status_code=403, detail="Нет прав на добавление в стоп-лист")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Ожидается JSON")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Ожидается JSON-объект")
    if user.role == Role.client:
        b_id = user.user_branch_id
    else:
        b_id = body.get("branch_id")
        b_id = int(b_id) if str(b_id).isdigit() else None
    raw_ids = body.get("product_ids") or ([body["product_id"]] if body.get("product_id") else [])
    ids = [int(i) for i in raw_ids if str(i).isdigit()]
    confirmed = _parse_bool(body.get("supply_confirmed", False))
    if confirmed and not has_perm(user, "confirm_stop"):
        raise HTTPException(status_code=403, detail="Нет прав на подтверждение причины стопа")
    created, errors, skipped = _create_stop_entries(
        db, user, b_id, ids, body.get("reason", ""), body.get("branch_comment", ""),
        body.get("supply_comment", ""), confirmed)
    if errors:
        raise HTTPException(status_code=400, detail="; ".join(errors))
    return JSONResponse({"created": [_stop_dict(e) for e in created],
                         "skipped": skipped}, status_code=201)


@app.patch("/api/product-stops/{sid}")
async def api_product_stop_update(sid: int, request: Request, db: Session = Depends(get_db)):
    """Yozuvni tahrirlash. Har bir maydon alohida ruxsatga tekshiriladi."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    e = db.get(models.StopEntry, sid)
    if not e:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    if not can_view_stop(user, e):
        raise HTTPException(status_code=403, detail="Нет доступа к этой записи")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Ожидается JSON")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Ожидается JSON-объект")
    allowed = ("reason", "branch_comment", "supply_comment", "supply_confirmed")
    data = {k: v for k, v in body.items() if k in allowed}
    if not data:
        raise HTTPException(status_code=400, detail="Нет полей для изменения")
    _, err, code = _apply_stop_update(db, user, e, data)
    if err:
        raise HTTPException(status_code=code, detail=err)
    db.refresh(e)
    return JSONResponse(_stop_dict(e))


# PUT — PATCH bilan bir xil semantika (mavjud maydonlar yangilanadi)
app.add_api_route("/api/product-stops/{sid}", api_product_stop_update, methods=["PUT"])


@app.get("/api/stop-notify-preview")
def api_stop_notify_preview(branch_id: int, request: Request, check: str = "1",
                            db: Session = Depends(get_db)):
    """TASHXIS (faqat admin): shu filialdan stop qo'shilsa kimga xabar ketadi.
    Hech qanday xabar YUBORMAYDI — faqat ro'yxat va yetib borish holati."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    if user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Только для администратора")
    b = db.get(models.Branch, branch_id)
    if not b:
        raise HTTPException(status_code=404, detail="Филиал не найден")
    rows = stop_notify_rows(db, branch_id)
    token = get_stop_bot_token()
    bot = "—"
    if token:
        me = _tg_api(token, "getMe")
        bot = "@" + me["result"]["username"] if me.get("ok") else \
              f"ТОКЕН НЕ РАБОТАЕТ: {me.get('description')}"
    if check == "1" and token:
        for r in rows:
            res = _tg_api(token, "getChat", chat_id=r["chat_id"])
            if res.get("ok"):
                c = res["result"]
                r["reachable"] = True
                r["telegram"] = c.get("title") or c.get("username") or \
                    " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x)
            else:
                r["reachable"] = False
                r["error"] = res.get("description")
    return JSONResponse({
        "branch": b.name,
        "branch_id": b.id,
        "bot": bot,
        "channel": get_stop_channel() or None,
        "separate_stop_bot": bool(os.environ.get("MAXWAY_STOP_BOT_TOKEN", "").strip()
                                  or os.path.exists("stop_bot_token.txt")),
        "app_url": get_app_url(),
        "recipients": rows,
    })


def _tg_api(token: str, method: str, **params):
    """Telegram API ga so'rov (faqat tashxis uchun — xabar yubormaydi)."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode() if params else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=10) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "description": str(e)}


@app.get("/api/request-notify-preview")
def api_request_notify_preview(request: Request, department_id: int = 0,
                               check: str = "1", db: Session = Depends(get_db)):
    """TASHXIS (faqat admin): zayavka ochilganda kimga telegram ketadi.

    Hech qanday xabar YUBORMAYDI. «Zayavka ochildi, lekin xabar kelmadi»
    holatida sababni shu yerdan ko'rish mumkin: token ishlayaptimi, kimda
    chat_id bor, bot o'sha chatga yeta oladimi (/start bosilganmi)."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    if user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Только для администратора")

    token = get_bot_token()
    bot = "—"
    if token:
        me = _tg_api(token, "getMe")
        bot = "@" + me["result"]["username"] if me.get("ok") else               f"ТОКЕН НЕ РАБОТАЕТ: {me.get('description')}"

    deps = ([db.get(models.Department, department_id)] if department_id
            else db.query(models.Department).order_by(models.Department.name).all())
    deps = [d for d in deps if d]
    if department_id and not deps:
        raise HTTPException(status_code=404, detail="Категория не найдена")

    tekshirildi = {}
    out = []
    for d in deps:
        rows = []
        for u in category_notify_users(db, d.id):
            row = {"user_id": u.id, "name": u.full_name, "role": u.role.value,
                   "chat_id": u.telegram_chat_id or None}
            if not u.telegram_chat_id:
                row["error"] = "Telegram chat_id не указан в профиле"
            elif check == "1" and token:
                cid = u.telegram_chat_id
                if cid not in tekshirildi:          # bitta chat bir marta so'raladi
                    tekshirildi[cid] = _tg_api(token, "getChat", chat_id=cid)
                res = tekshirildi[cid]
                row["reachable"] = bool(res.get("ok"))
                if res.get("ok"):
                    c = res["result"]
                    row["telegram"] = c.get("username") or " ".join(
                        x for x in (c.get("first_name"), c.get("last_name")) if x)
                else:
                    row["error"] = res.get("description")
            rows.append(row)
        out.append({"department_id": d.id, "department": d.name,
                    "recipients": rows,
                    "with_chat_id": sum(1 for r in rows if r.get("chat_id"))})
    return JSONResponse({
        "bot": bot,
        "token_set": bool(token),
        "app_url": get_app_url(),
        "categories": out,
    })


@app.get("/api/stop-reasons")
def api_stop_reasons(request: Request, db: Session = Depends(get_db)):
    """Sabablar spravochnigi (dropdown uchun)."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    return JSONResponse([{"id": k, "name": v} for k, v in REASON_LABELS.items()])


@app.get("/api/iiko/terminals")
def api_iiko_terminals(request: Request, db: Session = Depends(get_db)):
    """iiko'dagi terminal guruhlar — admin panelida filialga bog'lash uchun.

    Xato bo'lsa ham 200 qaytaradi: {"ok": false, "error": ...} — admin oynasi
    o'rniga qo'lda GUID kiritish maydonini ko'rsatadi."""
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Только для администратора")
    if not iiko.iiko_enabled():
        return JSONResponse({"ok": False, "error": "apiKey не задан (MAXWAY_IIKO_LOGIN)",
                             "groups": []})
    try:
        client = iiko.get_client()
        orgs = client.organizations()
        org_names = {o.get("id"): o.get("name") for o in orgs}
        groups = client.terminal_groups([o["id"] for o in orgs if o.get("id")])
    except iiko.IikoError as e:
        return JSONResponse({"ok": False, "error": str(e), "groups": []})
    rows = []
    for org_id, items in groups.items():
        for t in items:
            rows.append({"id": t.get("id", ""), "name": t.get("name", ""),
                         "address": t.get("address", "") or "",
                         "org_id": org_id, "org_name": org_names.get(org_id, "")})
    rows.sort(key=lambda r: (r["org_name"] or "", r["name"] or ""))
    return JSONResponse({"ok": True, "groups": rows})


@app.get("/api/iiko/status")
def api_iiko_status(request: Request, db: Session = Depends(get_db)):
    """iiko integratsiyasining holati — sozlash to'g'rimi, oxirgi sinxron qachon."""
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Только для администратора")
    creds = iiko.get_credentials()
    st = iiko_sync_state(db)
    branches = db.query(models.Branch).order_by(models.Branch.name).all()
    return JSONResponse({
        "enabled": iiko.iiko_enabled(),
        "auth_mode": "v2" if creds["app_id"] and creds["client_secret"] else "v1",
        "has_app_id": bool(creds["app_id"]),
        "has_client_secret": bool(creds["client_secret"]),
        "interval_sec": IIKO_INTERVAL,
        "last_run_at": st.last_run_at.strftime("%d.%m.%Y %H:%M:%S") if st and st.last_run_at else None,
        "last_ok": bool(st.last_ok) if st else None,
        "last_error": (st.last_error or "") if st else "",
        "last_added": (st.last_added or 0) if st else 0,
        "last_resolved": (st.last_resolved or 0) if st else 0,
        "branches": [{"id": b.id, "name": b.name,
                      "terminal_id": b.iiko_terminal_id or "",
                      "terminal_name": b.iiko_terminal_name or "",
                      "synced_at": b.iiko_synced_at.strftime("%d.%m.%Y %H:%M")
                                   if b.iiko_synced_at else None}
                     for b in branches],
        "linked": sum(1 for b in branches if (b.iiko_terminal_id or "").strip()),
        # fon oqimi shu jarayonda tirikmi (WEB_CONCURRENCY tufayli javob
        # beradigan worker har safar boshqa bo'lishi mumkin)
        "worker_alive": bool(_IIKO_THREAD and _IIKO_THREAD.is_alive()),
        "pid": os.getpid(),
        "webhook_token_set": bool(IIKO_WEBHOOK_TOKEN),
        "webhook_events": db.query(func.count(models.IikoWebhookEvent.id)).scalar() or 0,
        "webhook_last_at": (lambda e: e.received_at.strftime("%d.%m.%Y %H:%M:%S")
                            if e and e.received_at else None)(
            db.query(models.IikoWebhookEvent).order_by(
                models.IikoWebhookEvent.id.desc()).first()),
    })


@app.get("/api/iiko/webhook-log")
def api_iiko_webhook_log(request: Request, limit: int = 20,
                         db: Session = Depends(get_db)):
    """Oxirgi webhook hodisalari — payload ko'rinishini aniqlash uchun.

    iiko aynan nima yuborayotganini ko'rmasdan tahlil mantiqini yozib bo'lmaydi,
    shuning uchun xom JSON shu yerda ochiladi."""
    user = current_user(request, db)
    if not user or user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Только для администратора")
    n = max(1, min(int(limit or 20), 100))
    rows = db.query(models.IikoWebhookEvent).order_by(
        models.IikoWebhookEvent.id.desc()).limit(n).all()
    return JSONResponse({
        "token_set": bool(IIKO_WEBHOOK_TOKEN),
        "total": db.query(func.count(models.IikoWebhookEvent.id)).scalar() or 0,
        # jurnalga yozilmagan zakaz hodisalari — trafik bor-yo'qligini ko'rsatadi
        "skipped": {k.event_type: k.n or 0 for k in
                    db.query(models.IikoWebhookSkip).all()},
        "skipped_last_at": (lambda k: k.last_at.strftime("%d.%m.%Y %H:%M:%S")
                            if k and k.last_at else None)(
            db.query(models.IikoWebhookSkip).order_by(
                models.IikoWebhookSkip.last_at.desc()).first()),
        "events": [{
            "id": e.id,
            "at": e.received_at.strftime("%d.%m.%Y %H:%M:%S") if e.received_at else "",
            "type": e.event_type or "",
            "org_id": e.org_id or "",
            "terminal_group_id": e.terminal_group_id or "",
            "authorized": bool(e.authorized),
            "note": e.note or "",
            "body": e.body or "",
        } for e in rows],
    })


@app.post("/stoplist/iiko/sync")
def stoplist_iiko_sync(request: Request, db: Session = Depends(get_db)):
    """Sinxronizatsiyani qo'lda ishga tushirish (fon oqimini kutmasdan)."""
    user = current_user(request, db)
    if not user:
        return RedirectResponse("/login", 302)
    if user.role != Role.admin:
        raise HTTPException(status_code=403, detail="Только для администратора")
    res = iiko_sync_locked(db)
    if not res.get("ok"):
        msg = "Ошибка iiko: " + str(res.get("error", ""))[:200]
        return RedirectResponse("/stoplist?err=" + urllib.parse.quote(msg), 302)
    if res.get("skipped"):
        return RedirectResponse("/stoplist?ok=" + urllib.parse.quote(res["skipped"]), 302)
    msg = (f"iiko: добавлено {res.get('added', 0)}, "
           f"снято {res.get('resolved', 0)} · филиалов: {res.get('branches', 0)}")
    if res.get("offline"):
        msg += " · не ответили: " + ", ".join(res["offline"][:5])
    return RedirectResponse("/stoplist?ok=" + urllib.parse.quote(msg), 302)


@app.get("/api/branches")
def api_branches(request: Request, db: Session = Depends(get_db)):
    """Filiallar spravochnigi. Klient — faqat o'z filialini ko'radi."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    q = db.query(models.Branch)
    if user.role == Role.client and user.user_branch_id:
        q = q.filter(models.Branch.id == user.user_branch_id)
    return JSONResponse([{"id": b.id, "name": b.name, "location": b.location or ""}
                         for b in sorted_by_name(q.all())])


@app.get("/api/products")
def api_products(request: Request, active_only: str = "1", db: Session = Depends(get_db)):
    """Blyudolar (menyu) spravochnigi."""
    user = current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    q = db.query(models.MenuItem)
    if active_only == "1":
        q = q.filter(models.MenuItem.is_active == True)
    return JSONResponse([{"id": m.id, "name": m.name}
                         for m in sorted_by_name(q.all())])
