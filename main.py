import os
import re
import smtplib
import shutil
from email.message import EmailMessage
from datetime import date, datetime, timedelta
from typing import Optional, Annotated

from fastapi import (
    FastAPI, Form, Request, Depends, HTTPException,
    status, Response, UploadFile, File
)
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.security import OAuth2PasswordRequestForm
from jose import JWTError, jwt
from sqlmodel import SQLModel, Field, Session, create_engine, select
from passlib.context import CryptContext
from dotenv import load_dotenv
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import create_engine as sa_create_engine, text, delete

load_dotenv()

SECRET_KEY = os.getenv("SECRET_KEY", "a_very_secret_key_that_should_be_changed")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 8 # 8 hours

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(BASE_DIR, "app")
STATIC_DIR = os.path.join(APP_DIR, "static")
TEMPLATES_DIR = os.path.join(APP_DIR, "templates")
UPLOADS_DIR = os.path.join(BASE_DIR, "uploads")
DATA_DIR = os.path.join(BASE_DIR, "data")

APP_DB_URL = os.getenv("APP_DB_URL", "").strip()
if not APP_DB_URL:
    DB_PATH = os.path.join(BASE_DIR, "app-native.db")
    APP_DB_URL = f"sqlite:///{DB_PATH}"

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(UPLOADS_DIR, exist_ok=True)
connect_args = {"check_same_thread": False}
engine = create_engine(APP_DB_URL, connect_args=connect_args)

# --- DATABASE MODELS ---

class Store(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str; number: str; email: str; pos_db_url: str; pos_table: str
    pos_date_column: str; pos_amount_column: str
    pos_where_extra: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)

class Clerk(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: int = Field(foreign_key="store.id")
    full_name: str; is_active: bool = Field(default=True)

class Closure(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    date_of_day: date = Field(default_factory=date.today, index=True)
    store_id: int = Field(foreign_key="store.id", index=True)
    clerk_id: int = Field(foreign_key="clerk.id", index=True)
    fiscal_daily_sales: float = 0.0; fiscal_monthly_sales: float = 0.0
    cash_received_pln: float = 0.0; cash_received_eur: float = 0.0; cash_received_usd: float = 0.0
    cash_to_convoy_pln: float = 0.0; cash_to_convoy_eur: float = 0.0; cash_to_convoy_usd: float = 0.0
    opening_cash: float = 0.0; closing_cash: float = 0.0
    is_month_end: bool = False
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)

class Attachment(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    closure_id: int = Field(foreign_key="closure.id", index=True)
    original_filename: str; stored_filename: str
    created_at: datetime = Field(default_factory=datetime.utcnow)

class AdminUser(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    password_hash: str; role: str = Field(default="admin")
    is_active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)

class TokenData(SQLModel): username: Optional[str] = None

# --- APP INITIALIZATION ---

app = FastAPI(title="Retail Close APP v2", version="2.0.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals["now"] = datetime.utcnow

def get_db():
    with Session(engine) as session: yield session

# --- SECURITY SETUP ---

pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
ADMIN_USER = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASS = os.getenv("ADMIN_PASSWORD", "changeme")
ADMIN_HASH = pwd_context.hash(ADMIN_PASS)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)

def get_user(db: Session, username: str) -> Optional[AdminUser]:
    return db.exec(select(AdminUser).where(AdminUser.username == username)).first()

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=15))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

async def get_current_admin_user(request: Request, db: Session = Depends(get_db)) -> AdminUser:
    token = request.cookies.get("access_token")
    redirect_login = RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    if not token: return redirect_login

    credentials_exception = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Could not validate credentials")
    credentials_exception.headers = {"Location": "/admin/login"}

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        if username is None: raise credentials_exception
        token_data = TokenData(username=username)
    except JWTError:
        redirect_login.delete_cookie("access_token")
        return redirect_login

    user = get_user(db, username=token_data.username)
    if user is None:
        redirect_login.delete_cookie("access_token")
        return redirect_login
    if not user.is_active:
        redirect_inactive = RedirectResponse(url="/admin/login?error=inactive", status_code=status.HTTP_303_SEE_OTHER)
        redirect_inactive.delete_cookie("access_token")
        return redirect_inactive
    return user

# --- STARTUP EVENT ---

@app.on_event("startup")
def on_startup():
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        if not db.exec(select(AdminUser)).first():
            print("No admin user found. Creating default admin...")
            db.add(AdminUser(username=ADMIN_USER, password_hash=ADMIN_HASH, role="superadmin", is_active=True))
            db.commit()
            print(f"Default admin user '{ADMIN_USER}' created.")
    scheduler = BackgroundScheduler(timezone=os.getenv("TZ", "Europe/Warsaw"))
    scheduler.add_job(send_reminders, CronTrigger.from_crontab("45 21 * * *"))
    scheduler.add_job(send_missing_reports, CronTrigger.from_crontab("30 22 * * *"))
    scheduler.start()

# --- KIOSK & UTILITY ROUTES ---

@app.get("/", response_class=HTMLResponse)
def home(request: Request): return RedirectResponse(url="/kiosk")
# ... (POS, email, date functions unchanged) ...
_ident_rx = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
def _validate_ident(s: str) -> str:
    if not _ident_rx.match(s or ""): raise ValueError("Invalid identifier")
    return s
def _pos_sum_for_day(store, thedate):
    _validate_ident(store.pos_table); _validate_ident(store.pos_date_column); _validate_ident(store.pos_amount_column)
    sa_engine = sa_create_engine(store.pos_db_url, pool_pre_ping=True, pool_recycle=180)
    q = f"SELECT SUM({store.pos_amount_column}) AS total FROM {store.pos_table} WHERE {store.pos_date_column} >= :d1 AND {store.pos_date_column} < :d2"
    if store.pos_where_extra and store.pos_where_extra.strip(): q += f" AND ({store.pos_where_extra})"
    d1 = datetime.combine(thedate, datetime.min.time()); d2 = d1 + timedelta(days=1)
    with sa_engine.connect() as conn: res = conn.execute(text(q), {"d1": d1, "d2": d2}).scalar()
    return float(res or 0.0)
def _pos_sum_for_month(store, thedate):
    _validate_ident(store.pos_table); _validate_ident(store.pos_date_column); _validate_ident(store.pos_amount_column)
    sa_engine = sa_create_engine(store.pos_db_url, pool_pre_ping=True, pool_recycle=180)
    first = thedate.replace(day=1)
    nxt = (first.replace(year=first.year+1, month=1, day=1) if first.month==12 else first.replace(month=first.month+1, day=1))
    q = f"SELECT SUM({store.pos_amount_column}) AS total FROM {store.pos_table} WHERE {store.pos_date_column} >= :d1 AND {store.pos_date_column} < :d2"
    if store.pos_where_extra and store.pos_where_extra.strip(): q += f" AND ({store.pos_where_extra})"
    with sa_engine.connect() as conn: res = conn.execute(text(q), {"d1": first, "d2": nxt}).scalar()
    return float(res or 0.0)
def _is_last_day_of_month(d: date) -> bool: return (d + timedelta(days=1)).month != d.month
def _smtp_send(to_addr: str, subject: str, body: str):
    host = os.getenv("SMTP_HOST", "")
    if not host: return
    port = int(os.getenv("SMTP_PORT", "587")); user = os.getenv("SMTP_USER", ""); pw = os.getenv("SMTP_PASS", "")
    from_addr = os.getenv("SMTP_FROM", user or "no-reply@example.com")
    use_tls = os.getenv("SMTP_TLS", "true").lower() in ("1","true","yes","y")
    msg = EmailMessage(); msg["From"] = from_addr; msg["To"] = to_addr; msg["Subject"] = subject; msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=20) as s:
        if use_tls: s.starttls()
        if user: s.login(user, pw)
        s.send_message(msg)
def send_reminders():
    base_url = os.getenv("BASE_URL", "http://localhost:11000"); today = date.today()
    with Session(engine) as db:
        for st in db.exec(select(Store)).all():
            body = f"Przypomnienie o wypełnieniu raportu za {today.isoformat()}.\n{base_url}/kiosk?store_id={st.id}"
            try: _smtp_send(st.email, "Przypomnienie o raporcie", body)
            except Exception: pass
def send_missing_reports():
    base_url = os.getenv("BASE_URL", "http://localhost:11000"); today = date.today()
    with Session(engine) as db:
        for st in db.exec(select(Store)).all():
            if not db.exec(select(Closure).where(Closure.store_id==st.id, Closure.date_of_day==today)).first():
                body = f"Brak raportu za {today.isoformat()}.\nUzupełnij: {base_url}/kiosk?store_id={st.id}"
                try: _smtp_send(st.email, "Brak raportu dziennego", body)
                except Exception: pass

@app.get("/kiosk", response_class=HTMLResponse)
def kiosk_form(request: Request, store_id: Optional[int] = None, db: Session = Depends(get_db)):
    stores = db.exec(select(Store).order_by(Store.name)).all()
    clerks = []; selected_store = None; opening_cash = 0.0; daily_sales = 0.0
    is_month_end_required = _is_last_day_of_month(date.today())
    if store_id:
        selected_store = db.get(Store, store_id)
        if selected_store:
            clerks = db.exec(select(Clerk).where(Clerk.store_id==selected_store.id, Clerk.is_active==True).order_by(Clerk.full_name)).all()
            prev = db.exec(select(Closure).where(Closure.store_id==selected_store.id, Closure.date_of_day==date.today()-timedelta(days=1))).first()
            if prev: opening_cash = float(prev.closing_cash or 0.0)
            try: daily_sales = _pos_sum_for_day(selected_store, date.today())
            except Exception: daily_sales = 0.0
    return templates.TemplateResponse("kiosk.html", {"request": request,"stores": stores,"clerks": clerks, "selected_store": selected_store, "today": date.today().isoformat(), "opening_cash": opening_cash, "daily_sales": daily_sales, "is_month_end_required": is_month_end_required})

@app.post("/kiosk/submit")
def kiosk_submit(request: Request, db: Session = Depends(get_db),
    store_id: int = Form(...), clerk_id: int = Form(...), date_of_day: str = Form(...),
    opening_cash: float = Form(...), cash_received_pln: float = Form(...), cash_received_eur: float = Form(...),
    cash_received_usd: float = Form(...), cash_to_convoy_pln: float = Form(...), cash_to_convoy_eur: float = Form(...),
    cash_to_convoy_usd: float = Form(...), closing_cash: float = Form(...), is_month_end: str = Form("false"),
    attachment_file: UploadFile = File(None) ):
    try: d = datetime.fromisoformat(date_of_day).date()
    except Exception: raise HTTPException(status_code=400, detail="Invalid date format")
    st = db.get(Store, store_id); ck = db.get(Clerk, clerk_id)
    if not st or not ck or ck.store_id != st.id or not ck.is_active: raise HTTPException(status_code=400, detail="Invalid store/clerk")
    must_month_end = _is_last_day_of_month(d); is_month_end_bool = str(is_month_end).lower() in ("1","true","on","yes","y")
    try: daily_sales = _pos_sum_for_day(st, d)
    except Exception: daily_sales = 0.0
    monthly_sales = 0.0
    if must_month_end:
        try: monthly_sales = _pos_sum_for_month(st, d)
        except Exception: monthly_sales = 0.0
        if not is_month_end_bool: raise HTTPException(status_code=400, detail="W ostatnim dniu miesiąca wymagane jest zamknięcie miesiąca.")
    closure = Closure(date_of_day=d, store_id=st.id, clerk_id=ck.id, fiscal_daily_sales=float(daily_sales), fiscal_monthly_sales=float(monthly_sales),
        cash_received_pln=float(cash_received_pln), cash_received_eur=float(cash_received_eur), cash_received_usd=float(cash_received_usd),
        cash_to_convoy_pln=float(cash_to_convoy_pln), cash_to_convoy_eur=float(cash_to_convoy_eur), cash_to_convoy_usd=float(cash_to_convoy_usd),
        opening_cash=float(opening_cash), closing_cash=float(closing_cash), is_month_end=bool(is_month_end_bool))
    db.add(closure); db.commit(); db.refresh(closure)
    if attachment_file and attachment_file.filename:
        unique_name = f"{closure.id}_{d.isoformat()}_{attachment_file.filename}"
        save_path = os.path.join(UPLOADS_DIR, unique_name)
        try:
            with open(save_path, "wb") as buffer: shutil.copyfileobj(attachment_file.file, buffer)
        except Exception as e: pass # Add logging later
        finally: attachment_file.file.close()
        db.add(Attachment(closure_id=closure.id, original_filename=attachment_file.filename, stored_filename=unique_name)); db.commit()
    return RedirectResponse(url=f"/kiosk/success?id={closure.id}", status_code=303)

@app.get("/kiosk/success", response_class=HTMLResponse)
def kiosk_success(request: Request, id: int, db: Session = Depends(get_db)):
    obj = db.get(Closure, id)
    if not obj: raise HTTPException(404, "Closure not found")
    return templates.TemplateResponse("success.html", {"request": request, "obj": obj})

# --- ADMIN LOGIN/LOGOUT ROUTES ---

@app.get("/admin/login", response_class=HTMLResponse)
def admin_login_form(request: Request, error: Optional[str] = None):
    error_msg = "Nieprawidłowa nazwa użytkownika lub hasło" if error == "invalid" else "Konto użytkownika jest nieaktywne." if error == "inactive" else None
    return templates.TemplateResponse("login.html", {"request": request, "error": error_msg})

@app.post("/admin/login")
def admin_login_submit(request: Request, response: Response, db: Session = Depends(get_db),
    username: str = Form(...), password: str = Form(...)):
    user = get_user(db, username)
    error_key = "invalid"
    if user and verify_password(password, user.password_hash):
        if user.is_active:
            expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
            token = create_access_token(data={"sub": user.username}, expires_delta=expires)
            response = RedirectResponse(url="/admin", status_code=status.HTTP_303_SEE_OTHER)
            response.set_cookie(key="access_token", value=token, httponly=True)
            return response
        else: error_key = "inactive"
    return RedirectResponse(f"/admin/login?error={error_key}", status_code=status.HTTP_303_SEE_OTHER)

@app.get("/admin/logout")
def admin_logout(response: Response):
    response = RedirectResponse(url="/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie("access_token")
    return response

# --- ADMIN ROUTES ---

@app.get("/admin", response_class=HTMLResponse)
def admin_home(request: Request, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db)):
    if isinstance(current_user, RedirectResponse): return current_user
    stores = db.exec(select(Store).order_by(Store.name)).all()
    clerks = db.exec(select(Clerk).order_by(Clerk.full_name)).all() if current_user.role in ('admin', 'superadmin') else []
    admin_users = db.exec(select(AdminUser).order_by(AdminUser.username)).all() if current_user.role == 'superadmin' else []
    return templates.TemplateResponse("admin.html", {"request": request, "stores": stores, "clerks": clerks, "current_user": current_user, "admin_users": admin_users})

@app.post("/admin/store/add")
def admin_store_add(current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db),
    name: str = Form(...), number: str = Form(...), email: str = Form(...), pos_db_url: str = Form(...), pos_table: str = Form(...),
    pos_date_column: str = Form(...), pos_amount_column: str = Form(...), pos_where_extra: str = Form("")):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role not in ('admin', 'superadmin'): raise HTTPException(403, "Not authorized")
    db.add(Store(name=name.strip(), number=number.strip(), email=email.strip(), pos_db_url=pos_db_url.strip(), pos_table=pos_table.strip(),
           pos_date_column=pos_date_column.strip(), pos_amount_column=pos_amount_column.strip(), pos_where_extra=pos_where_extra.strip() or None))
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)

# --- NEW: Routes for store delete confirmation ---
@app.get("/admin/store/delete/{store_id}/confirm", response_class=HTMLResponse)
def admin_delete_store_confirm_form(
    store_id: int,
    request: Request,
    current_user: Annotated[AdminUser, Depends(get_current_admin_user)],
    db: Session = Depends(get_db)
):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role != 'superadmin': raise HTTPException(403, "Not authorized")

    store_to_delete = db.get(Store, store_id)
    if not store_to_delete: raise HTTPException(404, "Store not found")

    return templates.TemplateResponse("confirm_delete_store.html", {
        "request": request,
        "current_user": current_user,
        "store_to_delete": store_to_delete
    })

# --- UPDATED: POST route now handles confirmation ---
@app.post("/admin/store/delete/{store_id}/confirm") # Changed route
def admin_delete_store_confirm_submit( # Renamed function
    store_id: int,
    request: Request, # Add request for template rendering on error
    current_user: Annotated[AdminUser, Depends(get_current_admin_user)],
    db: Session = Depends(get_db),
    password: str = Form(...) # Get superadmin's password
):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role != 'superadmin': raise HTTPException(403, "Not authorized")

    # Verify the *current* superadmin's password
    if not verify_password(password, current_user.password_hash):
        store_to_delete = db.get(Store, store_id) # Need store info for the template
        if not store_to_delete: raise HTTPException(404, "Store not found") # Should not happen, but check
        return templates.TemplateResponse("confirm_delete_store.html", {
            "request": request,
            "current_user": current_user,
            "store_to_delete": store_to_delete,
            "error": "Nieprawidłowe hasło administratora."
        }, status_code=400)

    # Password correct, proceed with deletion
    store_to_delete = db.get(Store, store_id)
    if not store_to_delete: raise HTTPException(404, "Store not found")

    closures = db.exec(select(Closure).where(Closure.store_id == store_id)).all()
    for cl in closures:
        atts = db.exec(select(Attachment).where(Attachment.closure_id == cl.id)).all()
        for att in atts:
            try:
                fp = os.path.join(UPLOADS_DIR, att.stored_filename)
                if os.path.exists(fp): os.remove(fp)
            except OSError: pass
            db.delete(att)
        db.delete(cl)
    clerks = db.exec(select(Clerk).where(Clerk.store_id == store_id)).all()
    for ck in clerks: db.delete(ck)
    db.delete(store_to_delete); db.commit()
    return RedirectResponse(url="/admin", status_code=303)
# --- END Store Delete Changes ---

@app.post("/admin/clerk/add")
def admin_clerk_add(current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db),
    store_id: int = Form(...), full_name: str = Form(...)):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role not in ('admin', 'superadmin'): raise HTTPException(403, "Not authorized")
    st = db.get(Store, store_id)
    if not st: raise HTTPException(400, "Store not found")
    db.add(Clerk(store_id=st.id, full_name=full_name.strip(), is_active=True)); db.commit()
    return RedirectResponse(url="/admin", status_code=303)

@app.post("/admin/clerk/toggle-active/{clerk_id}")
def admin_toggle_clerk_active(clerk_id: int, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db)):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role != 'superadmin': raise HTTPException(403, "Not authorized")
    clerk = db.get(Clerk, clerk_id)
    if not clerk: raise HTTPException(404, "Clerk not found")
    clerk.is_active = not clerk.is_active
    db.add(clerk); db.commit()
    return RedirectResponse(url="/admin", status_code=303)

@app.post("/admin/user/add")
def admin_add_user(request: Request, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db),
    username: str = Form(...), password: str = Form(...), role: str = Form(...)):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role != 'superadmin': raise HTTPException(403, "Not authorized")
    if get_user(db, username):
        stores = db.exec(select(Store).order_by(Store.name)).all()
        clerks = db.exec(select(Clerk).order_by(Clerk.full_name)).all()
        admin_users = db.exec(select(AdminUser).order_by(AdminUser.username)).all()
        return templates.TemplateResponse("admin.html", {"request": request, "stores": stores,"clerks": clerks, "current_user": current_user, "admin_users": admin_users, "user_add_error": f"Użytkownik '{username}' już istnieje."}, status_code=400)
    db.add(AdminUser(username=username.strip(), password_hash=get_password_hash(password), role=role)); db.commit()
    return RedirectResponse(url="/admin", status_code=303)

# Role change route REMOVED

@app.post("/admin/user/toggle-active/{user_id}")
def admin_toggle_user_active(user_id: int, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db)):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role != 'superadmin': raise HTTPException(403, "Not authorized")
    if current_user.id == user_id: raise HTTPException(400, "Cannot change your own status")
    user = db.get(AdminUser, user_id)
    if not user: raise HTTPException(404, "User not found")
    user.is_active = not user.is_active; db.add(user); db.commit()
    return RedirectResponse(url="/admin", status_code=303)

@app.get("/admin/user/delete/{user_id}/confirm", response_class=HTMLResponse)
def admin_delete_user_confirm_form(user_id: int, request: Request, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db)):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role != 'superadmin': raise HTTPException(403, "Not authorized")
    if current_user.id == user_id: raise HTTPException(400, "Cannot delete yourself")
    user_to_delete = db.get(AdminUser, user_id)
    if not user_to_delete: raise HTTPException(404, "User not found")
    return templates.TemplateResponse("confirm_delete_user.html", {"request": request, "current_user": current_user, "user_to_delete": user_to_delete})

@app.post("/admin/user/delete/{user_id}/confirm")
def admin_delete_user_confirm_submit(user_id: int, request: Request, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db), password: str = Form(...)):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role != 'superadmin': raise HTTPException(403, "Not authorized")
    if current_user.id == user_id: raise HTTPException(400, "Cannot delete yourself")
    if not verify_password(password, current_user.password_hash):
        user_to_delete = db.get(AdminUser, user_id)
        return templates.TemplateResponse("confirm_delete_user.html", {"request": request, "current_user": current_user, "user_to_delete": user_to_delete, "error": "Nieprawidłowe hasło administratora."}, status_code=400)
    user_to_delete = db.get(AdminUser, user_id)
    if not user_to_delete: raise HTTPException(404, "User not found")
    db.delete(user_to_delete); db.commit()
    return RedirectResponse(url="/admin", status_code=303)

@app.get("/admin/pos/test/{store_id}")
def admin_pos_test(store_id: int, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db)):
    if isinstance(current_user, RedirectResponse): return current_user
    if current_user.role not in ('admin', 'superadmin'): raise HTTPException(403, "Not authorized")
    st = db.get(Store, store_id)
    if not st: raise HTTPException(404, "Store not found")
    try: total = _pos_sum_for_day(st, date.today()); return {"ok": True, "sample_total_today": total}
    except Exception as e: return {"ok": False, "error": str(e)}

@app.get("/admin/reports", response_class=HTMLResponse)
def admin_reports(request: Request, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db),
    store_id: Optional[int] = None, date_from: Optional[str] = None, date_to: Optional[str] = None):
    if isinstance(current_user, RedirectResponse): return current_user
    stmt = select(Closure, Attachment).outerjoin(Attachment, Closure.id == Attachment.closure_id)
    if store_id: stmt = stmt.where(Closure.store_id==store_id)
    if date_from:
        try:
            df = datetime.fromisoformat(date_from).date()
            stmt = stmt.where(Closure.date_of_day >= df)
        except Exception: pass
    if date_to:
        try:
            dt = datetime.fromisoformat(date_to).date()
            stmt = stmt.where(Closure.date_of_day <= dt)
        except Exception: pass
    stmt = stmt.order_by(Closure.date_of_day.desc(), Closure.created_at.desc())
    rows = db.exec(stmt).all()
    stores = db.exec(select(Store).order_by(Store.name)).all()
    return templates.TemplateResponse("reports.html", {"request": request, "rows": rows, "stores": stores, "store_id": store_id or "", "current_user": current_user})

@app.get("/admin/attachment/{attachment_id}")
def get_attachment(attachment_id: int, current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db)):
    if isinstance(current_user, RedirectResponse): return current_user
    att = db.get(Attachment, attachment_id)
    if not att: raise HTTPException(404, "Attachment not found")
    fp = os.path.join(UPLOADS_DIR, att.stored_filename)
    if not os.path.exists(fp): raise HTTPException(404, "File not found on disk")
    return FileResponse(fp, filename=att.original_filename)

@app.get("/admin/export.csv")
def export_csv(current_user: Annotated[AdminUser, Depends(get_current_admin_user)], db: Session = Depends(get_db),
    store_id: Optional[int] = None, date_from: Optional[str] = None, date_to: Optional[str] = None):
    if isinstance(current_user, RedirectResponse): return current_user
    import csv, io
    stmt = select(Closure)
    if store_id: stmt = stmt.where(Closure.store_id==store_id)
    if date_from:
        try:
            df = datetime.fromisoformat(date_from).date()
            stmt = stmt.where(Closure.date_of_day >= df)
        except Exception: pass
    if date_to:
        try:
            dt = datetime.fromisoformat(date_to).date()
            stmt = stmt.where(Closure.date_of_day <= dt)
        except Exception: pass
    stmt = stmt.order_by(Closure.date_of_day.desc(), Closure.created_at.desc()); rows = db.exec(stmt).all()
    output = io.StringIO(); writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id","date_of_day","store_id","clerk_id","fiscal_daily_sales","fiscal_monthly_sales", "cash_received_pln","cash_received_eur","cash_received_usd", "cash_to_convoy_pln","cash_to_convoy_eur","cash_to_convoy_usd", "opening_cash","closing_cash","is_month_end","created_at"])
    for r in rows: writer.writerow([r.id, r.date_of_day.isoformat(), r.store_id, r.clerk_id, r.fiscal_daily_sales, r.fiscal_monthly_sales, r.cash_received_pln, r.cash_received_eur, r.cash_received_usd, r.cash_to_convoy_pln, r.cash_to_convoy_eur, r.cash_to_convoy_usd, r.opening_cash, r.closing_cash, int(r.is_month_end), r.created_at.isoformat()])
    return Response(content=output.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=export.csv"})