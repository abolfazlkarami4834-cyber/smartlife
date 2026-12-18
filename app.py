from flask import Flask, abort, g, render_template, request, redirect, url_for, session, flash, jsonify, Response
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from psycopg import IntegrityError as PostgresIntegrityError
from psycopg import Error as PostgresError
from psycopg import connect as postgres_connect
from psycopg.rows import dict_row
import sqlite3, os, csv, io, secrets, re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

app = Flask(__name__)
PRODUCTION = os.environ.get("SMARTLIFE_ENV", "").lower() == "production"
secret_key = os.environ.get("SMARTLIFE_SECRET")
if PRODUCTION and (not secret_key or len(secret_key) < 32):
    raise RuntimeError("SMARTLIFE_SECRET must be set to at least 32 characters in production.")
app.secret_key = secret_key or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=PRODUCTION,
    MAX_CONTENT_LENGTH=1 * 1024 * 1024,
)
ADMIN_USERNAME = os.environ.get("SMARTLIFE_ADMIN_USERNAME", "admin").strip()
ADMIN_INITIAL_PASSWORD = os.environ.get("SMARTLIFE_ADMIN_PASSWORD")
DB = os.environ.get("SMARTLIFE_DATABASE", os.path.join(os.path.dirname(__file__), "smartlife.db"))
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
if not ADMIN_USERNAME:
    raise RuntimeError("SMARTLIFE_ADMIN_USERNAME cannot be empty.")
if PRODUCTION and not DATABASE_URL:
    raise RuntimeError("DATABASE_URL must point to a persistent PostgreSQL database in production.")
if not DATABASE_URL and DB != ":memory:":
    os.makedirs(os.path.dirname(os.path.abspath(DB)), exist_ok=True)



APP_TIMEZONE = ZoneInfo(os.environ.get("SMARTLIFE_TIMEZONE", "Asia/Tehran"))


def local_today():
    return datetime.now(APP_TIMEZONE).date()


DEFAULT_CATEGORIES = [
    ("خوراک", "expense"), ("خرید", "expense"), ("تفریح", "expense"),
    ("قبوض", "expense"), ("حمل‌ونقل", "expense"), ("متفرقه", "expense"),
    ("حقوق", "income"), ("درآمد جانبی", "income"),
]


class PostgresConnection:
    def __init__(self, database_url):
        self.connection = postgres_connect(database_url, row_factory=dict_row)

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return self.connection.__exit__(exc_type, exc_value, traceback)

    def execute(self, statement, params=()):
        return self.connection.execute(statement.replace("?", "%s"), params)

    def executescript(self, script):
        script = re.sub(r"\bid INTEGER PRIMARY KEY\b", "id SERIAL PRIMARY KEY", script)
        script = script.replace("DEFAULT CURRENT_DATE", "DEFAULT CURRENT_DATE::text")
        script = script.replace("DEFAULT CURRENT_TIMESTAMP", "DEFAULT CURRENT_TIMESTAMP::text")
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)


def connect():
    if DATABASE_URL:
        return PostgresConnection(DATABASE_URL)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout = 5000")
    return c


def table_columns(connection, table):
    if DATABASE_URL:
        rows = connection.execute(
            """SELECT column_name FROM information_schema.columns
               WHERE table_schema=current_schema() AND table_name=?""",
            (table,),
        ).fetchall()
        return [row["column_name"] for row in rows]
    return [row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()]


def insert_id(connection, statement, params):
    if DATABASE_URL:
        return connection.execute(statement + " RETURNING id", params).fetchone()["id"]
    return connection.execute(statement, params).lastrowid


DATABASE_INTEGRITY_ERRORS = (sqlite3.IntegrityError, PostgresIntegrityError)
DATABASE_ERRORS = (sqlite3.Error, PostgresError)


def init_db():
    with connect() as c:
        schema = """
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            role TEXT DEFAULT 'user',
            status TEXT DEFAULT 'active',
            created TEXT DEFAULT CURRENT_DATE
        );
        CREATE TABLE IF NOT EXISTS transactions(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            title TEXT NOT NULL, category TEXT NOT NULL,
            amount INTEGER NOT NULL, kind TEXT NOT NULL,
            tx_date TEXT NOT NULL, account_id INTEGER,
            note TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS goals(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, title TEXT NOT NULL, target INTEGER NOT NULL, saved INTEGER DEFAULT 0, deadline TEXT);
        CREATE TABLE IF NOT EXISTS budgets(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, category TEXT NOT NULL, limit_amount INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS habits(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, title TEXT NOT NULL, done INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL, balance INTEGER NOT NULL, color TEXT DEFAULT 'violet');
        CREATE TABLE IF NOT EXISTS account_transfers(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            from_account_id INTEGER NOT NULL, to_account_id INTEGER NOT NULL,
            amount INTEGER NOT NULL, transfer_date TEXT NOT NULL,
            note TEXT DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS recurring(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,title TEXT NOT NULL,category TEXT NOT NULL,amount INTEGER NOT NULL,kind TEXT NOT NULL,due_day INTEGER NOT NULL,active INTEGER DEFAULT 1,last_run TEXT);
        CREATE TABLE IF NOT EXISTS debts(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,person TEXT NOT NULL,title TEXT NOT NULL,amount INTEGER NOT NULL,kind TEXT NOT NULL,due_date TEXT,status TEXT DEFAULT 'open');
        CREATE TABLE IF NOT EXISTS debt_payments(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, debt_id INTEGER NOT NULL,
            amount INTEGER NOT NULL, payment_date TEXT NOT NULL, account_id INTEGER,
            note TEXT DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS subscriptions(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,title TEXT NOT NULL,amount INTEGER NOT NULL,period TEXT NOT NULL,next_date TEXT,active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,title TEXT NOT NULL,body TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS challenges(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,title TEXT NOT NULL,goal_amount INTEGER NOT NULL,progress INTEGER DEFAULT 0,days INTEGER NOT NULL,active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS user_settings(user_id INTEGER PRIMARY KEY, currency TEXT DEFAULT 'تومان', monthly_income INTEGER DEFAULT 0, savings_percent INTEGER DEFAULT 10, reminder_enabled INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS audit_logs(id INTEGER PRIMARY KEY,admin_id INTEGER,action TEXT NOT NULL,target TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS support_messages(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, sender_role TEXT NOT NULL,
            subject TEXT NOT NULL, message TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP,
            status TEXT DEFAULT 'open');
        CREATE TABLE IF NOT EXISTS categories(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            name TEXT NOT NULL, kind TEXT NOT NULL,
            UNIQUE(user_id, name, kind)
        );
        CREATE TABLE IF NOT EXISTS notifications(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            title TEXT NOT NULL, body TEXT DEFAULT '',
            kind TEXT DEFAULT 'info',
            link TEXT DEFAULT '',
            is_read INTEGER DEFAULT 0,
            created TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS income_sources(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            name TEXT NOT NULL, amount INTEGER NOT NULL,
            frequency TEXT DEFAULT 'monthly',
            active INTEGER DEFAULT 1,
            note TEXT DEFAULT '',
            created TEXT DEFAULT CURRENT_DATE
        );
        CREATE TABLE IF NOT EXISTS loans(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            title TEXT NOT NULL, principal INTEGER NOT NULL,
            interest_rate REAL DEFAULT 0,
            installments INTEGER NOT NULL,
            installment_amount INTEGER NOT NULL,
            start_date TEXT NOT NULL,
            paid_count INTEGER DEFAULT 0,
            note TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS bills(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            title TEXT NOT NULL, category TEXT NOT NULL,
            amount INTEGER NOT NULL,
            due_date TEXT NOT NULL,
            status TEXT DEFAULT 'unpaid',
            recurring INTEGER DEFAULT 1,
            note TEXT DEFAULT '',
            created TEXT DEFAULT CURRENT_DATE
        );
        CREATE TABLE IF NOT EXISTS net_worth_history(
            id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
            snapshot_date TEXT NOT NULL,
            assets INTEGER NOT NULL,
            liabilities INTEGER NOT NULL,
            net INTEGER NOT NULL,
            UNIQUE(user_id, snapshot_date)
        );
        CREATE TABLE IF NOT EXISTS emergency_fund(
            user_id INTEGER PRIMARY KEY,
            target_months INTEGER DEFAULT 3,
            current_amount INTEGER DEFAULT 0,
            updated TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_transactions_user_date
            ON transactions(user_id, tx_date DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_transactions_user_kind_date
            ON transactions(user_id, kind, tx_date);
        CREATE INDEX IF NOT EXISTS idx_notifications_user_read_id
            ON notifications(user_id, is_read, id DESC);
        CREATE INDEX IF NOT EXISTS idx_bills_user_status_due
            ON bills(user_id, status, due_date);
        CREATE INDEX IF NOT EXISTS idx_recurring_user_active_day
            ON recurring(user_id, active, due_day);
        CREATE INDEX IF NOT EXISTS idx_account_transfers_user_date
            ON account_transfers(user_id, transfer_date DESC);
        CREATE INDEX IF NOT EXISTS idx_debt_payments_user_debt
            ON debt_payments(user_id, debt_id);
        """
        c.executescript(schema)
        cols = table_columns(c, "users")
        if "status" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN status TEXT DEFAULT 'active'")
        tcols = table_columns(c, "transactions")
        if "account_id" not in tcols:
            c.execute("ALTER TABLE transactions ADD COLUMN account_id INTEGER")
        if "note" not in tcols:
            c.execute("ALTER TABLE transactions ADD COLUMN note TEXT DEFAULT ''")
        rcols = table_columns(c, "recurring")
        if "last_run" not in rcols:
            c.execute("ALTER TABLE recurring ADD COLUMN last_run TEXT")

        admin = c.execute("SELECT * FROM users WHERE username=?", (ADMIN_USERNAME,)).fetchone()
        if PRODUCTION and not ADMIN_INITIAL_PASSWORD:
            raise RuntimeError("SMARTLIFE_ADMIN_PASSWORD must be set in production.")
        if ADMIN_INITIAL_PASSWORD:
            if len(ADMIN_INITIAL_PASSWORD) < 12:
                raise RuntimeError("SMARTLIFE_ADMIN_PASSWORD must contain at least 12 characters.")
            if admin:
                if (not check_password_hash(admin["password"], ADMIN_INITIAL_PASSWORD)
                        or admin["role"] != "admin" or admin["status"] != "active"):
                    c.execute(
                        "UPDATE users SET password=?, role='admin', status='active' WHERE id=?",
                        (generate_password_hash(ADMIN_INITIAL_PASSWORD), admin["id"]),
                    )
            else:
                c.execute(
                    "INSERT INTO users(username,password,role,status) VALUES(?,?,?,?)",
                    (ADMIN_USERNAME, generate_password_hash(ADMIN_INITIAL_PASSWORD), "admin", "active"),
                )


def ensure_default_categories(uid):
    with connect() as c:
        # دسته‌های پیش‌فرض گم‌شده را اضافه می‌کنیم، بدون حذف دسته‌های سفارشی کاربر.
        for name, kind in DEFAULT_CATEGORIES:
            c.execute(
                """INSERT INTO categories(user_id,name,kind) VALUES(?,?,?)
                   ON CONFLICT(user_id,name,kind) DO NOTHING""",
                (uid, name, kind),
            )


def normalize_transaction_category(uid, category, kind):
    """دسته را با نوع تراکنش هماهنگ می‌کند و همیشه یک دسته معتبر برمی‌گرداند."""
    category = (category or "").strip()
    with connect() as c:
        valid = c.execute(
            "SELECT name FROM categories WHERE user_id=? AND name=? AND kind=?",
            (uid, category, kind),
        ).fetchone()
        if valid:
            return valid["name"]
        replacement = c.execute(
            "SELECT name FROM categories WHERE user_id=? AND kind=? ORDER BY name LIMIT 1",
            (uid, kind),
        ).fetchone()
        if replacement:
            return replacement["name"]
        fallback = "متفرقه" if kind == "expense" else "درآمد جانبی"
        c.execute(
            "INSERT INTO categories(user_id,name,kind) VALUES(?,?,?) ON CONFLICT(user_id,name,kind) DO NOTHING",
            (uid, fallback, kind),
        )
        return fallback


def valid_iso_date(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError):
        raise ValueError("تاریخ نامعتبر است.")


def user():
    if hasattr(g, "current_user"):
        return g.current_user
    if "uid" not in session:
        g.current_user = None
        return None
    with connect() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (session["uid"],)).fetchone()
    g.current_user = dict(row) if row else None
    return g.current_user


def to_jalali(d):
    if isinstance(d, str):
        try:
            d = datetime.strptime(d, "%Y-%m-%d").date()
        except Exception:
            return None
    gy, gm, gd = d.year, d.month, d.day
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    if gm > 2:
        gy += 1
    days = 355666 + (365 * gy) + ((gy + 3) // 4) - ((gy + 99) // 100) + ((gy + 399) // 400) + gd + g_d_m[gm - 1]
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def to_persian_digits(s):
    return str(s).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


@app.template_filter("jalali")
def jalali_filter(d):
    j = to_jalali(d)
    if not j:
        return d or ""
    return to_persian_digits(f"{j[0]:04d}/{j[1]:02d}/{j[2]:02d}")


@app.template_filter("fa")
def fa_filter(s):
    return to_persian_digits(s)


@app.template_filter("money")
def money_filter(n):
    try:
        return to_persian_digits(f"{int(n):,}".replace(",", "٬"))
    except Exception:
        return to_persian_digits(str(n))


@app.context_processor
def inject_globals():
    u = user()
    notif = []
    cats = []
    if u:
        uid = u["id"]
        with connect() as c:
            notif = c.execute(
                "SELECT * FROM notifications WHERE user_id=? AND is_read=0 ORDER BY id DESC LIMIT 20",
                (uid,),
            ).fetchall()
            cats = c.execute(
                "SELECT * FROM categories WHERE user_id=? ORDER BY kind, name", (uid,)
            ).fetchall()
    return {
        "user": u,
        "unread_notifications": notif,
        "unread_count": len(notif),
        "categories": cats,
        "csrf_token": session.setdefault("_csrf_token", secrets.token_urlsafe(32)),
        "today": local_today(),
    }


@app.before_request
def protect_state_changing_requests():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE") or app.config.get("TESTING"):
        return None
    expected = session.get("_csrf_token", "")
    supplied = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    if not expected or not supplied or not secrets.compare_digest(expected, supplied):
        abort(400, description="درخواست معتبر نیست؛ صفحه را تازه‌سازی و دوباره تلاش کنید.")
    return None


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
        "style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; "
        "font-src 'self' https://fonts.gstatic.com data:; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    return response


def push_notification(uid, title, body="", kind="info", link=""):
    with connect() as c:
        c.execute(
            """INSERT INTO notifications(user_id,title,body,kind,link,created)
               VALUES(?,?,?,?,?,?)""",
            (uid, title, body, kind, link,
             datetime.now(APP_TIMEZONE).isoformat(timespec="seconds")),
        )


def maybe_notify_budget(uid, category):
    with connect() as c:
        b = c.execute("SELECT * FROM budgets WHERE user_id=? AND category=?", (uid, category)).fetchone()
        if not b:
            return
        month_prefix = local_today().strftime("%Y-%m")
        used = c.execute(
            "SELECT COALESCE(SUM(amount),0) n FROM transactions WHERE user_id=? AND category=? AND kind='expense' AND tx_date LIKE ?",
            (uid, category, month_prefix + "%"),
        ).fetchone()["n"]
        if used > b["limit_amount"]:
            already = c.execute(
                "SELECT COUNT(*) n FROM notifications WHERE user_id=? AND title LIKE ? AND created LIKE ?",
                (uid, f"عبور از بودجه {category}%", local_today().isoformat() + "%"),
            ).fetchone()["n"]
            if already == 0:
                limit = b["limit_amount"]
                used_fa = to_persian_digits(f"{used:,}")
                limit_fa = to_persian_digits(f"{limit:,}")
                push_notification(
                    uid,
                    f"عبور از بودجه {category}",
                    f"شما {used_fa} از {limit_fa} تومان بودجه‌ی این دسته را مصرف کرده‌اید.",
                    "warning", "/budgets",
                )


def loan_schedule(loan):
    try:
        start = datetime.strptime(loan["start_date"], "%Y-%m-%d").date()
    except Exception:
        return []
    import calendar
    out = []
    n = loan["installments"]
    for i in range(1, n + 1):
        y = start.year
        m = start.month + (i - 1)
        while m > 12:
            m -= 12
            y += 1
        d = min(start.day, calendar.monthrange(y, m)[1])
        out.append((i, f"{y:04d}-{m:02d}-{d:02d}", loan["installment_amount"]))
    return out


def loan_paid_amount(loan):
    return loan["paid_count"] * loan["installment_amount"]


def loan_remaining(loan):
    return (loan["installments"] - loan["paid_count"]) * loan["installment_amount"]


def total_liabilities(uid):
    with connect() as c:
        debt_row = c.execute(
            """SELECT COALESCE(SUM(
                   CASE WHEN d.amount-COALESCE(p.paid,0)>0
                        THEN d.amount-COALESCE(p.paid,0) ELSE 0 END
               ),0) n
               FROM debts d
               LEFT JOIN (
                   SELECT debt_id, user_id, SUM(amount) paid
                   FROM debt_payments GROUP BY debt_id, user_id
               ) p ON p.debt_id=d.id AND p.user_id=d.user_id
               WHERE d.user_id=? AND d.kind='i_owe' AND d.status='open'""",
            (uid,),
        ).fetchone()
        debt = debt_row["n"] if debt_row else 0
        loans = c.execute("SELECT * FROM loans WHERE user_id=?", (uid,)).fetchall()
        loan_rem = sum(loan_remaining(l) for l in loans)
    return debt + loan_rem


def total_assets(uid):
    # حساب‌ها منبع اصلی دارایی هستند. اهداف و صندوق اضطراری، برچسب/بخش‌بندی
    # بخشی از همین پول‌اند و جداگانه جمع نمی‌شوند تا دارایی دوباره‌شماری نشود.
    with connect() as c:
        row = c.execute(
            """SELECT
                 (SELECT COALESCE(SUM(balance),0) FROM accounts WHERE user_id=?) account_total,
                 (SELECT COALESCE(SUM(
                    CASE WHEN d.amount-COALESCE(p.paid,0)>0
                         THEN d.amount-COALESCE(p.paid,0) ELSE 0 END
                  ),0)
                  FROM debts d
                  LEFT JOIN (
                    SELECT debt_id,user_id,SUM(amount) paid
                    FROM debt_payments GROUP BY debt_id,user_id
                  ) p ON p.debt_id=d.id AND p.user_id=d.user_id
                  WHERE d.user_id=? AND d.kind='owed_to_me' AND d.status='open') receivables""",
            (uid, uid),
        ).fetchone()
    return (row["account_total"] + row["receivables"]) if row else 0


def snapshot_net_worth(uid, refresh=True):
    today = local_today().isoformat()
    with connect() as c:
        exists = c.execute(
            "SELECT id FROM net_worth_history WHERE user_id=? AND snapshot_date=?",
            (uid, today),
        ).fetchone()
    if exists and not refresh:
        return
    assets = total_assets(uid)
    liabilities = total_liabilities(uid)
    with connect() as c:
        c.execute(
            """INSERT INTO net_worth_history(user_id,snapshot_date,assets,liabilities,net)
               VALUES(?,?,?,?,?)
               ON CONFLICT(user_id,snapshot_date) DO UPDATE SET
                 assets=excluded.assets,
                 liabilities=excluded.liabilities,
                 net=excluded.net""",
            (uid, today, assets, liabilities, assets - liabilities),
        )


def avg_monthly_expense(uid, months=3):
    today = local_today()
    year, month = today.year, today.month
    for _ in range(max(months - 1, 0)):
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    start = date(year, month, 1)
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    with connect() as c:
        total = c.execute(
            """SELECT COALESCE(SUM(amount),0) n FROM transactions
               WHERE user_id=? AND kind='expense' AND tx_date>=? AND tx_date<?""",
            (uid, start.isoformat(), next_month.isoformat()),
        ).fetchone()["n"]
    return total // max(months, 1)


def emergency_fund_status(uid):
    with connect() as c:
        row = c.execute("SELECT * FROM emergency_fund WHERE user_id=?", (uid,)).fetchone()
    months_target = row["target_months"] if row else 3
    current = row["current_amount"] if row else 0
    avg = avg_monthly_expense(uid)
    target_amount = avg * months_target
    covered_months = (current / avg) if avg else 0
    return {
        "target_months": months_target,
        "current_amount": current,
        "avg_expense": avg,
        "target_amount": target_amount,
        "covered_months": round(covered_months, 1),
        "progress": min(100, round(current / target_amount * 100)) if target_amount else 0,
    }


def generate_due_bills(uid):
    today = local_today().isoformat()
    pending_notifications = []
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM bills WHERE user_id=? AND status='unpaid' AND due_date<=?",
            (uid, today),
        ).fetchall()
        for b in rows:
            already = c.execute(
                "SELECT COUNT(*) n FROM notifications WHERE user_id=? AND title=? AND created LIKE ?",
                (uid, f"سررسید قبض: {b['title']}", today + "%"),
            ).fetchone()["n"]
            if already == 0:
                pending_notifications.append(dict(b))
    for bill in pending_notifications:
        amount_fa = to_persian_digits(f"{bill['amount']:,}")
        push_notification(
            uid,
            f"سررسید قبض: {bill['title']}",
            f"قبض «{bill['title']}» به مبلغ {amount_fa} تومان امروز یا قبل‌تر سررسید شده است.",
            "warning", "/bills",
        )


def run_due_recurring():
    """اقلام دوره‌ای سررسیدشده را جبران می‌کند؛ هر دوره فقط یک بار ثبت می‌شود."""
    u = user()
    if not u:
        return
    uid = u["id"]
    today = local_today()
    import calendar

    created_items = []
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM recurring WHERE user_id=? AND active=1",
            (uid,),
        ).fetchall()
        for r in rows:
            last_run = r["last_run"]
            if last_run:
                try:
                    last_year, last_month = map(int, last_run[:7].split("-"))
                    month_cursor = date(last_year, last_month, 1)
                    month_cursor = (month_cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
                except (TypeError, ValueError):
                    month_cursor = today.replace(day=1)
            else:
                # برای رکوردهای قدیمی بدون تاریخ شروع، فقط ماه جاری را بررسی می‌کنیم.
                month_cursor = today.replace(day=1)

            last_processed = last_run[:7] if last_run else None
            while month_cursor <= today.replace(day=1):
                period_key = month_cursor.strftime("%Y-%m")
                month_end = calendar.monthrange(month_cursor.year, month_cursor.month)[1]
                due_date = date(
                    month_cursor.year, month_cursor.month,
                    min(int(r["due_day"]), month_end),
                )
                if due_date > today:
                    break
                if last_processed == period_key:
                    month_cursor = (month_cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
                    continue
                if last_processed:
                    claimed = c.execute(
                        """UPDATE recurring SET last_run=?
                           WHERE id=? AND user_id=? AND active=1 AND last_run=?""",
                        (period_key, r["id"], uid, last_processed),
                    )
                else:
                    claimed = c.execute(
                        """UPDATE recurring SET last_run=?
                           WHERE id=? AND user_id=? AND active=1 AND last_run IS NULL""",
                        (period_key, r["id"], uid),
                    )
                if claimed.rowcount != 1:
                    break
                c.execute(
                    """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,note)
                       VALUES(?,?,?,?,?,?,?)""",
                    (uid, r["title"] + " (دوره‌ای)", r["category"], r["amount"],
                     r["kind"], due_date.isoformat(), "auto"),
                )
                created_items.append(dict(r) | {"period": period_key, "due_date": due_date.isoformat()})
                last_processed = period_key
                month_cursor = (month_cursor.replace(day=28) + timedelta(days=4)).replace(day=1)

    # اعلان و بررسی بودجه پس از commit انجام می‌شود تا قفل تو در تو ایجاد نشود.
    for item in created_items:
        amt_fa = to_persian_digits(f"{item['amount']:,}")
        kind_fa = "درآمد" if item["kind"] == "income" else "هزینه"
        push_notification(
            uid,
            f"تراکنش دوره‌ای ثبت شد: {item['title']}",
            f"{amt_fa} تومان {kind_fa} · تاریخ {item['due_date']}.",
            "info", "/transactions",
        )
        if item["kind"] == "expense":
            maybe_notify_budget(uid, item["category"])


def login_required(f):
    @wraps(f)
    def w(*a, **kw):
        if not user():
            return redirect(url_for("login"))
        return f(*a, **kw)
    return w


def page_data(include_recent_transactions=False, include_financial_totals=False, sections=()):
    u = user()
    uid = u["id"]
    data = {
        "user": u,
        "tx": [],
        "goals": [],
        "budgets": [],
        "habits": [],
        "accounts": [],
        "income_sources": [],
        "loans": [],
        "bills": [],
        "income": 0,
        "expense": 0,
        "balance": 0,
    }
    queries = {
        "goals": "SELECT * FROM goals WHERE user_id=?",
        "budgets": "SELECT * FROM budgets WHERE user_id=?",
        "habits": "SELECT * FROM habits WHERE user_id=?",
        "accounts": "SELECT * FROM accounts WHERE user_id=?",
        "income_sources": "SELECT * FROM income_sources WHERE user_id=? ORDER BY active DESC,name",
        "loans": "SELECT * FROM loans WHERE user_id=? ORDER BY id DESC",
        "bills": "SELECT * FROM bills WHERE user_id=? ORDER BY status,due_date",
    }
    if include_financial_totals or include_recent_transactions or any(section in queries for section in sections):
        with connect() as c:
            if include_financial_totals:
                data.update(c.execute(
                    """SELECT
                           COALESCE(SUM(CASE WHEN kind='income' THEN amount ELSE 0 END),0) income,
                           COALESCE(SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END),0) expense
                       FROM transactions WHERE user_id=?""",
                    (uid,),
                ).fetchone())
            if include_recent_transactions:
                data["tx"] = c.execute(
                    "SELECT * FROM transactions WHERE user_id=? ORDER BY tx_date DESC,id DESC LIMIT 5",
                    (uid,),
                ).fetchall()
            for section in sections:
                if section in queries:
                    data[section] = c.execute(queries[section], (uid,)).fetchall()
    data["balance"] = sum(account["balance"] for account in data["accounts"])
    return data


def monthly_series(uid):
    today = local_today()
    months = []
    for i in range(5, -1, -1):
        y = today.year
        m = today.month - i
        while m <= 0:
            m += 12
            y -= 1
        months.append(f"{y:04d}-{m:02d}")
    income = {m: 0 for m in months}
    expense = {m: 0 for m in months}
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    with connect() as c:
        rows = c.execute(
            """SELECT substr(tx_date,1,7) AS month_key, kind, SUM(amount) amount
               FROM transactions WHERE user_id=? AND tx_date>=? AND tx_date<?
               GROUP BY substr(tx_date,1,7), kind""",
            (uid, months[0] + "-01", next_month.isoformat()),
        ).fetchall()
        for r in rows:
            key = r["month_key"]
            if key in income:
                if r["kind"] == "income":
                    income[key] += r["amount"]
                else:
                    expense[key] += r["amount"]
    fa_months = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
                 "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
    labels = []
    for m in months:
        y, mm = map(int, m.split("-"))
        jalali_year, jalali_month, _ = to_jalali(date(y, mm, 1))
        labels.append(f"{fa_months[jalali_month - 1]} {to_persian_digits(jalali_year)}")
    return {
        "labels": labels,
        "income": [income[m] for m in months],
        "expense": [expense[m] for m in months],
    }


@app.route("/")
@login_required
def dashboard():
    uid = user()["id"]
    run_due_recurring()
    generate_due_bills(uid)
    snapshot_net_worth(uid, refresh=False)
    d = page_data(
        include_recent_transactions=True,
        include_financial_totals=True,
        sections=("goals", "budgets", "accounts"),
    )
    d["monthly"] = monthly_series(uid)
    d["ef"] = emergency_fund_status(uid)
    today = local_today()
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    with connect() as c:
        spend_rows = c.execute(
            """SELECT category, SUM(amount) amount FROM transactions
               WHERE user_id=? AND kind='expense' AND tx_date>=? AND tx_date<?
               GROUP BY category""",
            (uid, today.replace(day=1).isoformat(), next_month.isoformat()),
        ).fetchall()
    spend = {row["category"]: row["amount"] for row in spend_rows}
    alerts = []
    for b in d["budgets"]:
        used = spend.get(b["category"], 0)
        if used > b["limit_amount"]:
            limit = b["limit_amount"]
            used_fa = to_persian_digits(f"{used:,}")
            limit_fa = to_persian_digits(f"{limit:,}")
            alerts.append(f"از بودجه‌ی «{b['category']}» عبور کرده‌ای: {used_fa} از {limit_fa} تومان.")
    d["alerts"] = alerts
    return render_template("dashboard.html", **d)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        with connect() as c:
            u = c.execute("SELECT * FROM users WHERE username=?", (request.form.get("username", "").strip(),)).fetchone()
        if (u and check_password_hash(u["password"], request.form.get("password", ""))
                and u["role"] in ("user", "admin")
                and (u["status"] or "active") == "active"):
            session.clear()
            session["uid"] = u["id"]
            ensure_default_categories(u["id"])
            return redirect(url_for("dashboard"))
        flash("نام کاربری یا رمز عبور اشتباه است یا حساب مسدود شده.")
    return render_template("login.html")


@app.route("/register", methods=["POST"])
def register():
    name = request.form.get("username", "").strip()
    pw = request.form.get("password", "")
    if len(name) < 3 or len(pw) < 8:
        flash("نام کاربری حداقل ۳ و رمز حداقل ۸ کاراکتر باشد.")
    else:
        try:
            with connect() as c:
                uid = insert_id(
                    c,
                    "INSERT INTO users(username,password) VALUES(?,?)",
                    (name, generate_password_hash(pw)),
                )
            session.clear()
            session["uid"] = uid
            ensure_default_categories(uid)
            flash("حساب با موفقیت ساخته شد؛ خوش آمدی.")
            return redirect(url_for("dashboard"))
        except DATABASE_INTEGRITY_ERRORS:
            flash("این نام کاربری قبلاً استفاده شده.")
    return redirect(url_for("login"))


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/transactions", methods=["GET", "POST"])
@login_required
def transactions():
    uid = user()["id"]
    if request.method == "POST":
        try:
            amount = int(request.form["amount"])
            kind = request.form["kind"]
            title = request.form["title"].strip()
            cat = request.form["category"]
            dt = valid_iso_date(request.form.get("tx_date") or local_today().isoformat())
            account_id = int(request.form["account_id"]) if request.form.get("account_id") else None
            note = request.form.get("note", "").strip()
            if amount <= 0 or not title or not cat.strip() or kind not in ("income", "expense"):
                raise ValueError()
            cat = normalize_transaction_category(uid, cat, kind)
            with connect() as c:
                if account_id:
                    owned = c.execute(
                        "SELECT id FROM accounts WHERE id=? AND user_id=?", (account_id, uid)
                    ).fetchone()
                    if not owned:
                        raise ValueError("حساب انتخاب‌شده معتبر نیست.")
                c.execute(
                    "INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,account_id,note) VALUES(?,?,?,?,?,?,?,?)",
                    (uid, title, cat, amount, kind, dt, account_id, note),
                )
                if account_id:
                    c.execute(
                        "UPDATE accounts SET balance = balance + ? WHERE id=? AND user_id=?",
                        (amount if kind == "income" else -amount, account_id, uid),
                    )
            if kind == "expense":
                maybe_notify_budget(uid, cat)
            snapshot_net_worth(uid)
            flash("تراکنش ذخیره شد.")
        except Exception:
            flash("اطلاعات واردشده معتبر نیست.")
        return redirect(url_for("transactions"))

    q = request.args.get("q", "").strip()
    kind_f = request.args.get("kind", "")
    cat_f = request.args.get("category", "")
    from_d = request.args.get("from", "")
    to_d = request.args.get("to", "")
    sql = "SELECT * FROM transactions WHERE user_id=?"
    count_sql = "SELECT COUNT(*) total FROM transactions WHERE user_id=?"
    params = [uid]
    count_params = [uid]
    if q:
        condition = " AND (title LIKE ? OR note LIKE ?)"
        sql += condition
        count_sql += condition
        params += [f"%{q}%", f"%{q}%"]
        count_params += [f"%{q}%", f"%{q}%"]
    if kind_f in ("income", "expense"):
        sql += " AND kind=?"
        count_sql += " AND kind=?"
        params.append(kind_f)
        count_params.append(kind_f)
    if cat_f:
        sql += " AND category=?"
        count_sql += " AND category=?"
        params.append(cat_f)
        count_params.append(cat_f)
    if from_d:
        sql += " AND tx_date>=?"
        count_sql += " AND tx_date>=?"
        params.append(from_d)
        count_params.append(from_d)
    if to_d:
        sql += " AND tx_date<=?"
        count_sql += " AND tx_date<=?"
        params.append(to_d)
        count_params.append(to_d)
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    per_page = 50
    sql += " ORDER BY tx_date DESC, id DESC"
    with connect() as c:
        total = c.execute(count_sql, count_params).fetchone()["total"]
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        tx = c.execute(sql + " LIMIT ? OFFSET ?", (*params, per_page, (page - 1) * per_page)).fetchall()

    d = page_data(include_financial_totals=True, sections=("accounts",))
    d["tx"] = tx
    d["filters"] = dict(q=q, kind=kind_f, category=cat_f, from_=from_d, to=to_d)
    query_args = request.args.to_dict()
    d["pagination"] = dict(
        page=page,
        pages=pages,
        total=total,
        previous_url=url_for("transactions", **(query_args | {"page": page - 1})) if page > 1 else None,
        next_url=url_for("transactions", **(query_args | {"page": page + 1})) if page < pages else None,
    )
    return render_template("transactions.html", **d)


@app.route("/transactions/<int:item>/edit", methods=["GET", "POST"])
@login_required
def edit_transaction(item):
    uid = user()["id"]
    with connect() as c:
        t = c.execute("SELECT * FROM transactions WHERE id=? AND user_id=?", (item, uid)).fetchone()
    if not t:
        flash("تراکنش پیدا نشد.")
        return redirect(url_for("transactions"))
    if request.method == "POST":
        try:
            amount = int(request.form["amount"])
            kind = request.form["kind"]
            title = request.form["title"].strip()
            cat = request.form["category"]
            dt = valid_iso_date(request.form.get("tx_date") or local_today().isoformat())
            new_account_id = int(request.form["account_id"]) if request.form.get("account_id") else None
            note = request.form.get("note", "").strip()
            if amount <= 0 or not title or not cat.strip() or kind not in ("income", "expense"):
                raise ValueError()
            cat = normalize_transaction_category(uid, cat, kind)
            with connect() as c:
                if new_account_id:
                    owned = c.execute(
                        "SELECT id FROM accounts WHERE id=? AND user_id=?", (new_account_id, uid)
                    ).fetchone()
                    if not owned:
                        raise ValueError("حساب انتخاب‌شده معتبر نیست.")
                old_delta = t["amount"] if t["kind"] == "income" else -t["amount"]
                new_delta = amount if kind == "income" else -amount
                if t["account_id"]:
                    c.execute(
                        "UPDATE accounts SET balance=balance-? WHERE id=? AND user_id=?",
                        (old_delta, t["account_id"], uid),
                    )
                if new_account_id:
                    c.execute(
                        "UPDATE accounts SET balance=balance+? WHERE id=? AND user_id=?",
                        (new_delta, new_account_id, uid),
                    )
                c.execute(
                    """UPDATE transactions SET title=?, category=?, amount=?, kind=?,
                       tx_date=?, account_id=?, note=? WHERE id=? AND user_id=?""",
                    (title, cat, amount, kind, dt, new_account_id, note, item, uid),
                )
            snapshot_net_worth(uid)
            flash("تراکنش ویرایش شد.")
            return redirect(url_for("transactions"))
        except Exception:
            flash("اطلاعات معتبر نیست.")
    return render_template("edit_transaction.html", t=t, **page_data(sections=("accounts",)))


@app.route("/transactions/<int:item>/delete", methods=["POST"])
@login_required
def delete_transaction(item):
    uid = user()["id"]
    with connect() as c:
        t = c.execute("SELECT * FROM transactions WHERE id=? AND user_id=?", (item, uid)).fetchone()
        c.execute("DELETE FROM transactions WHERE id=? AND user_id=?", (item, uid))
        if t and t["account_id"]:
            c.execute(
                "UPDATE accounts SET balance = balance - ? WHERE id=? AND user_id=?",
                (t["amount"] if t["kind"] == "income" else -t["amount"], t["account_id"], uid),
            )
    snapshot_net_worth(uid)
    flash("تراکنش حذف شد.")
    return redirect(url_for("transactions"))


@app.route("/transactions/export.csv")
@login_required
def export_transactions_csv():
    uid = user()["id"]
    with connect() as c:
        rows = c.execute(
            "SELECT tx_date, title, category, kind, amount, note FROM transactions WHERE user_id=? ORDER BY tx_date DESC",
            (uid,),
        ).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["تاریخ", "عنوان", "دسته", "نوع", "مبلغ", "یادداشت"])
    for r in rows:
        w.writerow([r["tx_date"], r["title"], r["category"],
                    "درآمد" if r["kind"] == "income" else "هزینه",
                    r["amount"], r["note"] or ""])
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=transactions.csv"},
    )


@app.route("/categories", methods=["GET", "POST"])
@login_required
def categories_page():
    uid = user()["id"]
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        kind = request.form.get("kind", "expense")
        if name and kind in ("income", "expense"):
            try:
                with connect() as c:
                    c.execute("INSERT INTO categories(user_id,name,kind) VALUES(?,?,?)", (uid, name, kind))
                flash("دسته اضافه شد.")
            except DATABASE_INTEGRITY_ERRORS:
                flash("این دسته از قبل وجود دارد.")
        else:
            flash("نام و نوع دسته را درست وارد کن.")
        return redirect(url_for("categories_page"))
    with connect() as c:
        rows = c.execute("SELECT * FROM categories WHERE user_id=? ORDER BY kind, name", (uid,)).fetchall()
    return render_template("categories.html", rows=rows, **page_data())


@app.route("/categories/<int:item>/delete", methods=["POST"])
@login_required
def delete_category(item):
    with connect() as c:
        c.execute("DELETE FROM categories WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("دسته حذف شد.")
    return redirect(url_for("categories_page"))


@app.route("/notifications")
@login_required
def notifications_page():
    uid = user()["id"]
    with connect() as c:
        rows = c.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100", (uid,)).fetchall()
    return render_template("notifications.html", rows=rows, **page_data())


@app.route("/notifications/<int:item>/read", methods=["POST"])
@login_required
def mark_notification_read(item):
    with connect() as c:
        c.execute("UPDATE notifications SET is_read=1 WHERE id=? AND user_id=?", (item, user()["id"]))
    return redirect(url_for("notifications_page"))


@app.route("/budgets", methods=["GET", "POST"])
@login_required
def budgets():
    if request.method == "POST":
        try:
            cat = request.form["category"].strip()
            amount = int(request.form["limit_amount"])
            if not cat or amount <= 0:
                raise ValueError()
            with connect() as c:
                c.execute("INSERT INTO budgets(user_id,category,limit_amount) VALUES(?,?,?)",
                          (user()["id"], cat, amount))
            flash("بودجه اضافه شد.")
        except Exception:
            flash("اطلاعات بودجه معتبر نیست.")
        return redirect(url_for("budgets"))
    d = page_data(sections=("budgets",))
    today = local_today()
    next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
    with connect() as c:
        rows = c.execute(
            """SELECT category, SUM(amount) amount FROM transactions
               WHERE user_id=? AND kind='expense' AND tx_date>=? AND tx_date<?
               GROUP BY category""",
            (user()["id"], today.replace(day=1).isoformat(), next_month.isoformat()),
        ).fetchall()
    spend = {row["category"]: row["amount"] for row in rows}
    d["spend"] = spend
    return render_template("budgets.html", **d)


@app.route("/budgets/<int:item>/delete", methods=["POST"])
@login_required
def delete_budget(item):
    with connect() as c:
        c.execute("DELETE FROM budgets WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("بودجه حذف شد.")
    return redirect(url_for("budgets"))


@app.route("/goals", methods=["GET", "POST"])
@login_required
def goals():
    if request.method == "POST":
        try:
            title = request.form["title"].strip()
            target = int(request.form["target"])
            deadline = request.form.get("deadline", "")
            if not title or target <= 0:
                raise ValueError()
            with connect() as c:
                c.execute("INSERT INTO goals(user_id,title,target,saved,deadline) VALUES(?,?,?,0,?)",
                          (user()["id"], title, target, deadline))
            flash("هدف جدید ساخته شد.")
        except Exception:
            flash("اطلاعات هدف معتبر نیست.")
        return redirect(url_for("goals"))
    return render_template("goals.html", **page_data(sections=("goals",)))


@app.route("/goals/<int:item>/deposit", methods=["POST"])
@login_required
def deposit_goal(item):
    try:
        amount = int(request.form["amount"])
    except Exception:
        amount = 0
    uid = user()["id"]
    with connect() as c:
        value = max(0, amount)
        c.execute(
            """UPDATE goals SET saved=CASE WHEN saved+?>target THEN target ELSE saved+? END
               WHERE id=? AND user_id=?""",
            (value, value, item, uid),
        )
    snapshot_net_worth(uid)
    flash("مبلغ به هدف اضافه شد.")
    return redirect(url_for("goals"))


@app.route("/goals/<int:item>/delete", methods=["POST"])
@login_required
def delete_goal(item):
    uid = user()["id"]
    with connect() as c:
        c.execute("DELETE FROM goals WHERE id=? AND user_id=?", (item, uid))
    snapshot_net_worth(uid)
    flash("هدف حذف شد.")
    return redirect(url_for("goals"))


@app.route("/habits", methods=["GET", "POST"])
@login_required
def habits():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        if title:
            with connect() as c:
                c.execute("INSERT INTO habits(user_id,title) VALUES(?,?)", (user()["id"], title))
            flash("عادت اضافه شد.")
        return redirect(url_for("habits"))
    return render_template("habits.html", **page_data(sections=("habits",)))


@app.route("/habits/<int:item>/toggle", methods=["POST"])
@login_required
def toggle_habit(item):
    with connect() as c:
        c.execute("UPDATE habits SET done=1-done WHERE id=? AND user_id=?", (item, user()["id"]))
    return redirect(url_for("habits"))


@app.route("/habits/<int:item>/delete", methods=["POST"])
@login_required
def delete_habit(item):
    with connect() as c:
        c.execute("DELETE FROM habits WHERE id=? AND user_id=?", (item, user()["id"]))
    return redirect(url_for("habits"))


@app.route("/accounts", methods=["GET", "POST"])
@login_required
def accounts():
    if request.method == "POST":
        try:
            name = request.form["name"].strip()
            bal = int(request.form["balance"])
            if not name or bal < 0:
                raise ValueError()
            with connect() as c:
                c.execute("INSERT INTO accounts(user_id,name,balance,color) VALUES(?,?,?,'purple')",
                          (user()["id"], name, bal))
            snapshot_net_worth(user()["id"])
            flash("حساب اضافه شد.")
        except Exception:
            flash("اطلاعات حساب معتبر نیست.")
        return redirect(url_for("accounts"))
    d = page_data(sections=("accounts",))
    with connect() as c:
        d["transfer_history"] = c.execute(
            """SELECT tr.*, a.name AS from_name, b.name AS to_name
               FROM account_transfers tr
               JOIN accounts a ON a.id=tr.from_account_id
               JOIN accounts b ON b.id=tr.to_account_id
               WHERE tr.user_id=? ORDER BY tr.transfer_date DESC, tr.id DESC LIMIT 20""",
            (user()["id"],),
        ).fetchall()
    return render_template("accounts.html", **d)


@app.route("/accounts/<int:item>/delete", methods=["POST"])
@login_required
def delete_account(item):
    uid = user()["id"]
    with connect() as c:
        linked = c.execute(
            "SELECT COUNT(*) n FROM transactions WHERE account_id=? AND user_id=?", (item, uid)
        ).fetchone()["n"]
        if linked:
            flash("این حساب به تراکنش‌ها متصل است؛ ابتدا تراکنش‌ها را به حساب دیگری منتقل یا ویرایش کن.")
            return redirect(url_for("accounts"))
        c.execute("DELETE FROM account_transfers WHERE user_id=? AND (from_account_id=? OR to_account_id=?)",
                  (uid, item, item))
        c.execute("DELETE FROM accounts WHERE id=? AND user_id=?", (item, uid))
    snapshot_net_worth(uid)
    flash("حساب حذف شد.")
    return redirect(url_for("accounts"))


@app.route("/accounts/transfer", methods=["POST"])
@login_required
def transfer_between_accounts():
    uid = user()["id"]
    try:
        from_id = int(request.form.get("from_account_id", ""))
        to_id = int(request.form.get("to_account_id", ""))
        amount = int(request.form.get("amount", ""))
        transfer_date = valid_iso_date(request.form.get("transfer_date") or local_today().isoformat())
        note = request.form.get("note", "").strip()
        if from_id == to_id or amount <= 0:
            raise ValueError()
        with connect() as c:
            source = c.execute(
                "SELECT id,balance FROM accounts WHERE id=? AND user_id=?", (from_id, uid)
            ).fetchone()
            target = c.execute(
                "SELECT id FROM accounts WHERE id=? AND user_id=?", (to_id, uid)
            ).fetchone()
            if not source or not target or source["balance"] < amount:
                raise ValueError()
            debited = c.execute(
                "UPDATE accounts SET balance=balance-? WHERE id=? AND user_id=? AND balance>=?",
                (amount, from_id, uid, amount),
            )
            if debited.rowcount != 1:
                raise ValueError()
            c.execute(
                "UPDATE accounts SET balance=balance+? WHERE id=? AND user_id=?",
                (amount, to_id, uid),
            )
            c.execute(
                """INSERT INTO account_transfers(user_id,from_account_id,to_account_id,amount,transfer_date,note)
                   VALUES(?,?,?,?,?,?)""",
                (uid, from_id, to_id, amount, transfer_date, note),
            )
        snapshot_net_worth(uid)
        flash("انتقال وجه انجام شد؛ مجموع دارایی تغییر نکرد.")
    except (TypeError, ValueError):
        flash("اطلاعات انتقال معتبر نیست یا موجودی حساب مبدأ کافی نیست.")
    return redirect(url_for("accounts"))


@app.route("/income-sources", methods=["GET", "POST"])
@login_required
def income_sources():
    uid = user()["id"]
    if request.method == "POST":
        try:
            name = request.form["name"].strip()
            amount = int(request.form["amount"])
            frequency = request.form.get("frequency", "monthly")
            note = request.form.get("note", "").strip()
            if not name or amount <= 0:
                raise ValueError()
            with connect() as c:
                c.execute(
                    "INSERT INTO income_sources(user_id,name,amount,frequency,note) VALUES(?,?,?,?,?)",
                    (uid, name, amount, frequency, note),
                )
            flash("منبع درآمد اضافه شد.")
        except Exception:
            flash("اطلاعات معتبر نیست.")
        return redirect(url_for("income_sources"))
    with connect() as c:
        rows = c.execute("SELECT * FROM income_sources WHERE user_id=? ORDER BY active DESC, name", (uid,)).fetchall()
    total_monthly = 0
    for r in rows:
        if not r["active"]:
            continue
        if r["frequency"] == "monthly":
            total_monthly += r["amount"]
        elif r["frequency"] == "yearly":
            total_monthly += r["amount"] // 12
        elif r["frequency"] == "weekly":
            total_monthly += r["amount"] * 4
        else:
            total_monthly += r["amount"]
    return render_template("income_sources.html", rows=rows, total_monthly=total_monthly, **page_data())


@app.route("/income-sources/<int:item>/toggle", methods=["POST"])
@login_required
def toggle_income_source(item):
    with connect() as c:
        c.execute("UPDATE income_sources SET active=1-active WHERE id=? AND user_id=?", (item, user()["id"]))
    return redirect(url_for("income_sources"))


@app.route("/income-sources/<int:item>/delete", methods=["POST"])
@login_required
def delete_income_source(item):
    with connect() as c:
        c.execute("DELETE FROM income_sources WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("منبع درآمد حذف شد.")
    return redirect(url_for("income_sources"))


@app.route("/loans", methods=["GET", "POST"])
@login_required
def loans():
    uid = user()["id"]
    if request.method == "POST":
        try:
            title = request.form["title"].strip()
            principal = int(request.form["principal"])
            installments = int(request.form["installments"])
            installment_amount = int(request.form["installment_amount"])
            interest_rate = float(request.form.get("interest_rate", 0) or 0)
            start_date = valid_iso_date(request.form.get("start_date") or local_today().isoformat())
            note = request.form.get("note", "").strip()
            if (not title or principal <= 0 or installments <= 0 or installment_amount <= 0
                    or not 0 <= interest_rate <= 100):
                raise ValueError()
            with connect() as c:
                c.execute(
                    """INSERT INTO loans(user_id,title,principal,interest_rate,installments,
                       installment_amount,start_date,note) VALUES(?,?,?,?,?,?,?,?)""",
                    (uid, title, principal, interest_rate, installments, installment_amount, start_date, note),
                )
            snapshot_net_worth(uid)
            flash("وام ثبت شد.")
        except Exception:
            flash("اطلاعات وام معتبر نیست.")
        return redirect(url_for("loans"))
    with connect() as c:
        rows = c.execute("SELECT * FROM loans WHERE user_id=? ORDER BY id DESC", (uid,)).fetchall()
    enriched = []
    for l in rows:
        d = dict(l)
        d["paid_amount"] = loan_paid_amount(l)
        d["remaining"] = loan_remaining(l)
        d["progress"] = round(l["paid_count"] / l["installments"] * 100) if l["installments"] else 0
        d["schedule"] = loan_schedule(l)
        d["next_due"] = None
        for i, dt, amt in d["schedule"]:
            if i == l["paid_count"] + 1:
                d["next_due"] = dt
                break
        enriched.append(d)
    return render_template("loans.html", rows=enriched, **page_data())


@app.route("/loans/<int:item>/pay", methods=["POST"])
@login_required
def pay_loan_installment(item):
    uid = user()["id"]
    with connect() as c:
        loan = c.execute("SELECT * FROM loans WHERE id=? AND user_id=?", (item, uid)).fetchone()
        if not loan:
            flash("وام پیدا نشد.")
            return redirect(url_for("loans"))
        if loan["paid_count"] >= loan["installments"]:
            flash("همه اقساط پرداخت شده‌اند.")
            return redirect(url_for("loans"))
        next_paid_count = loan["paid_count"] + 1
        claimed = c.execute(
            "UPDATE loans SET paid_count=paid_count+1 WHERE id=? AND user_id=? AND paid_count=?",
            (item, uid, loan["paid_count"]),
        )
        if claimed.rowcount != 1:
            flash("این قسط قبلاً ثبت شده؛ صفحه را تازه‌سازی کن.")
            return redirect(url_for("loans"))
        tx_date = local_today().isoformat()
        c.execute(
            "INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,note) VALUES(?,?,?,?,?,?,?)",
            (uid, f"قسط {loan['title']} (#{next_paid_count})", "وام و اقساط",
             loan["installment_amount"], "expense", tx_date, "auto"),
        )
    snapshot_net_worth(uid)
    flash("قسط پرداخت شد و تراکنش ثبت شد.")
    return redirect(url_for("loans"))


@app.route("/loans/<int:item>/delete", methods=["POST"])
@login_required
def delete_loan(item):
    uid = user()["id"]
    with connect() as c:
        c.execute("DELETE FROM loans WHERE id=? AND user_id=?", (item, uid))
    snapshot_net_worth(uid)
    flash("وام حذف شد.")
    return redirect(url_for("loans"))


@app.route("/bills", methods=["GET", "POST"])
@login_required
def bills():
    uid = user()["id"]
    if request.method == "POST":
        try:
            title = request.form["title"].strip()
            category = request.form.get("category", "قبوض").strip()
            amount = int(request.form["amount"])
            due_date = request.form["due_date"]
            recurring = 1 if request.form.get("recurring") else 0
            note = request.form.get("note", "").strip()
            if not title or amount <= 0 or not due_date:
                raise ValueError()
            with connect() as c:
                c.execute(
                    "INSERT INTO bills(user_id,title,category,amount,due_date,recurring,note) VALUES(?,?,?,?,?,?,?)",
                    (uid, title, category, amount, due_date, recurring, note),
                )
            flash("قبض اضافه شد.")
        except Exception:
            flash("اطلاعات قبض معتبر نیست.")
        return redirect(url_for("bills"))
    with connect() as c:
        rows = c.execute("SELECT * FROM bills WHERE user_id=? ORDER BY status, due_date", (uid,)).fetchall()
    today = local_today().isoformat()
    enriched = []
    for b in rows:
        d = dict(b)
        d["is_overdue"] = (b["status"] == "unpaid" and b["due_date"] < today)
        d["is_soon"] = (b["status"] == "unpaid" and today <= b["due_date"] <= (local_today() + timedelta(days=7)).isoformat())
        enriched.append(d)
    return render_template("bills.html", rows=enriched, **page_data())


@app.route("/bills/<int:item>/pay", methods=["POST"])
@login_required
def pay_bill(item):
    uid = user()["id"]
    with connect() as c:
        b = c.execute("SELECT * FROM bills WHERE id=? AND user_id=?", (item, uid)).fetchone()
        if not b:
            flash("قبض پیدا نشد.")
            return redirect(url_for("bills"))
        if b["status"] == "paid":
            flash("این قبض قبلاً پرداخت شده.")
            return redirect(url_for("bills"))
        claimed = c.execute(
            "UPDATE bills SET status='paid' WHERE id=? AND user_id=? AND status='unpaid'",
            (item, uid),
        )
        if claimed.rowcount != 1:
            flash("این قبض قبلاً پرداخت شده است.")
            return redirect(url_for("bills"))
        tx_date = local_today().isoformat()
        c.execute(
            "INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,note) VALUES(?,?,?,?,?,?,?)",
            (uid, f"پرداخت {b['title']}", b["category"], b["amount"], "expense", tx_date, "auto"),
        )
    snapshot_net_worth(uid)
    flash("قبض پرداخت شد و تراکنش ثبت شد.")
    return redirect(url_for("bills"))


@app.route("/bills/<int:item>/delete", methods=["POST"])
@login_required
def delete_bill(item):
    with connect() as c:
        c.execute("DELETE FROM bills WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("قبض حذف شد.")
    return redirect(url_for("bills"))


@app.route("/emergency-fund", methods=["GET", "POST"])
@login_required
def emergency_fund_page():
    uid = user()["id"]
    if request.method == "POST":
        try:
            action = request.form.get("action", "set")
            if action == "deposit":
                amount = int(request.form["amount"])
                with connect() as c:
                    c.execute(
                        """INSERT INTO emergency_fund(user_id,current_amount) VALUES(?,?)
                           ON CONFLICT(user_id) DO UPDATE SET current_amount = current_amount + ?""",
                        (uid, max(0, amount), max(0, amount)),
                    )
                snapshot_net_worth(uid)
                flash("مبلغ به پس‌انداز اضطراری اضافه شد.")
            elif action == "withdraw":
                amount = int(request.form["amount"])
                with connect() as c:
                    c.execute(
                        """UPDATE emergency_fund
                           SET current_amount=CASE WHEN current_amount-? < 0 THEN 0
                                                   ELSE current_amount-? END
                           WHERE user_id=?""",
                        (max(0, amount), max(0, amount), uid),
                    )
                snapshot_net_worth(uid)
                flash("مبلغ از پس‌انداز اضطراری برداشت شد.")
            else:
                months = int(request.form["target_months"])
                with connect() as c:
                    c.execute(
                        """INSERT INTO emergency_fund(user_id,target_months) VALUES(?,?)
                           ON CONFLICT(user_id) DO UPDATE SET target_months=?""",
                        (uid, max(1, min(24, months)), max(1, min(24, months))),
                    )
                flash("هدف پس‌انداز اضطراری ذخیره شد.")
        except Exception:
            flash("اطلاعات معتبر نیست.")
        return redirect(url_for("emergency_fund_page"))
    status = emergency_fund_status(uid)
    return render_template("emergency_fund.html", status=status, **page_data())


@app.route("/net-worth")
@login_required
def net_worth_page():
    uid = user()["id"]
    snapshot_net_worth(uid)
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM net_worth_history WHERE user_id=? ORDER BY snapshot_date ASC",
            (uid,),
        ).fetchall()
    current_assets = total_assets(uid)
    current_liabilities = total_liabilities(uid)
    current_net = current_assets - current_liabilities
    months = []
    today = local_today()
    for i in range(5, -1, -1):
        y = today.year
        m = today.month - i
        while m <= 0:
            m += 12
            y -= 1
        months.append(f"{y:04d}-{m:02d}")
    fa_months = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
                 "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
    labels = []
    for month_key in months:
        gy, gm = map(int, month_key.split("-"))
        jy, jm, _ = to_jalali(date(gy, gm, 1))
        labels.append(f"{fa_months[jm - 1]} {to_persian_digits(jy)}")
    history_by_month = {mk: 0 for mk in months}
    for r in rows:
        mk = r["snapshot_date"][:7]
        if mk in history_by_month:
            history_by_month[mk] = r["net"]
    return render_template(
        "net_worth.html",
        rows=rows,
        current_assets=current_assets,
        current_liabilities=current_liabilities,
        current_net=current_net,
        nw_labels=labels,
        nw_values=[history_by_month[m] for m in months],
        **page_data(),
    )


@app.route("/reports")
@login_required
def reports():
    uid = user()["id"]
    from_d = request.args.get("from", "").strip()
    to_d = request.args.get("to", "").strip()
    account_id = request.args.get("account_id", "").strip()
    try:
        if from_d:
            from_d = valid_iso_date(from_d)
        if to_d:
            to_d = valid_iso_date(to_d)
        if from_d and to_d and from_d > to_d:
            raise ValueError()
        account_id = int(account_id) if account_id else None
    except ValueError:
        flash("بازه تاریخ یا حساب انتخاب‌شده معتبر نیست.")
        return redirect(url_for("reports"))
    d = page_data(include_financial_totals=False, sections=("accounts",))
    where = ["user_id=?"]
    params = [uid]
    if from_d:
        where.append("tx_date>=?")
        params.append(from_d)
    if to_d:
        where.append("tx_date<=?")
        params.append(to_d)
    if account_id:
        with connect() as c:
            owned = c.execute(
                "SELECT id FROM accounts WHERE id=? AND user_id=?", (account_id, uid)
            ).fetchone()
        if not owned:
            flash("حساب انتخاب‌شده متعلق به این کاربر نیست.")
            return redirect(url_for("reports"))
        where.append("account_id=?")
        params.append(account_id)
    where_sql = " AND ".join(where)
    with connect() as c:
        totals = c.execute(
            f"""SELECT
                COALESCE(SUM(CASE WHEN kind='income' THEN amount ELSE 0 END),0) income,
                COALESCE(SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END),0) expense,
                COUNT(*) transaction_count
                FROM transactions WHERE {where_sql}""",
            params,
        ).fetchone()
        rows = c.execute(
            f"""SELECT category, SUM(amount) amount FROM transactions
                WHERE {where_sql} AND kind='expense'
                GROUP BY category ORDER BY amount DESC""",
            params,
        ).fetchall()
    d.update(dict(totals))
    d["categories"] = {row["category"]: row["amount"] for row in rows}
    d["monthly"] = monthly_series(uid)
    d["report_filters"] = {"from": from_d, "to": to_d, "account_id": str(account_id or "")}
    return render_template("reports.html", **d)


@app.route("/assistant", methods=["GET", "POST"])
@login_required
def assistant():
    d = page_data(include_financial_totals=True)
    answer = None
    if request.method == "POST":
        msg = request.form.get("message", "").strip()
        income, expense = d["income"], d["expense"]
        if "پس‌انداز" in msg or "پس انداز" in msg:
            inc_fa = to_persian_digits(f"{income:,}")
            exp_fa = to_persian_digits(f"{expense:,}")
            sav_fa = to_persian_digits(f"{income // 10:,}")
            answer = (f"درآمد ثبت‌شده شما {inc_fa} تومان و هزینه‌تان {exp_fa} تومان است. "
                      f"اگر ۱۰٪ درآمد را پس‌انداز کنید، ماهانه حدود {sav_fa} تومان کنار می‌گذارید.")
        elif "بودجه" in msg:
            answer = ("پیشنهاد ساده: ۵۰٪ نیازها، ۳۰٪ خواسته‌ها، ۲۰٪ پس‌انداز. "
                      "برای هر دسته سقف واقع‌بینانه تعیین کنید و هفتگی مرور کنید.")
        elif "هزینه" in msg:
            exp_fa = to_persian_digits(f"{expense:,}")
            inc_fa = to_persian_digits(f"{income:,}")
            ratio = (expense / income * 100) if income else 0
            ratio_fa = to_persian_digits(f"{ratio:.1f}")
            answer = (f"مجموع هزینه‌های ثبت‌شده شما {exp_fa} تومان است. "
                      f"اگر درآمدتان {inc_fa} تومان باشد، نسبت هزینه به درآمد {ratio_fa}٪ است.")
        else:
            answer = ("سؤال شما ثبت شد. این دستیار فعلاً بر اساس داده‌های مالی شما پاسخ‌های ساده می‌دهد.")
    return render_template("assistant.html", **d, answer=answer)


@app.route("/support", methods=["GET", "POST"])
@login_required
def support():
    if request.method == "POST":
        subject = request.form.get("subject", "").strip()
        message = request.form.get("message", "").strip()
        if subject and message:
            with connect() as c:
                c.execute("INSERT INTO support_messages(user_id,sender_role,subject,message) VALUES(?,?,?,?)",
                          (user()["id"], user()["role"], subject, message))
            flash("پیام شما برای پشتیبانی ارسال شد.")
        else:
            flash("عنوان و متن پیام را کامل کنید.")
        return redirect(url_for("support"))
    with connect() as c:
        messages = c.execute("SELECT * FROM support_messages WHERE user_id=? ORDER BY created DESC",
                             (user()["id"],)).fetchall()
    return render_template("support.html", **page_data(), messages=messages)


@app.route("/admin/support/<int:item>/reply", methods=["POST"])
@login_required
def support_reply(item):
    if user()["role"] != "admin":
        flash("دسترسی غیرمجاز.")
        return redirect(url_for("dashboard"))
    reply = request.form.get("reply", "").strip()
    if reply:
        with connect() as c:
            ticket = c.execute("SELECT * FROM support_messages WHERE id=?", (item,)).fetchone()
            if ticket:
                c.execute("INSERT INTO support_messages(user_id,sender_role,subject,message,status) VALUES(?,?,?,?,?)",
                          (ticket["user_id"], "admin", "پاسخ: " + ticket["subject"], reply, "closed"))
                c.execute("UPDATE support_messages SET status='closed' WHERE id=?", (item,))
                push_notification(ticket["user_id"], "پاسخ جدید پشتیبانی",
                                  f"به پیام «{ticket['subject']}» پاسخ داده شد.", "info", "/support")
        flash("پاسخ پشتیبانی ارسال شد.")
    return redirect(url_for("admin"))


@app.route("/admin")
@login_required
def admin():
    if user()["role"] != "admin":
        flash("این بخش فقط برای ادمین است.")
        return redirect(url_for("dashboard"))
    with connect() as c:
        users = c.execute("SELECT id,username,role,status,created FROM users ORDER BY id DESC").fetchall()
        tx = c.execute("""SELECT t.*,u.username FROM transactions t JOIN users u ON u.id=t.user_id
                          ORDER BY t.tx_date DESC,t.id DESC LIMIT 100""").fetchall()
        user_count = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        tx_count = c.execute("SELECT COUNT(*) n FROM transactions").fetchone()["n"]
        total_income = c.execute("SELECT COALESCE(SUM(amount),0) n FROM transactions WHERE kind='income'").fetchone()["n"]
        total_expense = c.execute("SELECT COALESCE(SUM(amount),0) n FROM transactions WHERE kind='expense'").fetchone()["n"]
        open_tickets = c.execute("SELECT COUNT(*) n FROM support_messages WHERE status='open'").fetchone()["n"]
        tickets = c.execute("""SELECT s.*,u.username FROM support_messages s JOIN users u ON u.id=s.user_id
                               ORDER BY s.created DESC LIMIT 60""").fetchall()
    return render_template("admin.html", users=users, tx=tx, user_count=user_count, tx_count=tx_count,
                           total_income=total_income, total_expense=total_expense,
                           open_tickets=open_tickets, tickets=tickets, active="admin", user=user())


@app.route("/admin/user/<int:item>/role", methods=["POST"])
@login_required
def user_role(item):
    if user()["role"] != "admin":
        return redirect(url_for("dashboard"))
    role = request.form.get("role")
    if role in ("user", "admin") and item != user()["id"]:
        with connect() as c:
            c.execute("UPDATE users SET role=? WHERE id=?", (role, item))
            c.execute("INSERT INTO audit_logs(admin_id,action,target) VALUES(?,?,?)",
                      (user()["id"], "تغییر نقش کاربر", str(item)))
    flash("نقش کاربر به‌روزرسانی شد.")
    return redirect(url_for("admin"))


@app.route("/admin/user/<int:item>/status", methods=["POST"])
@login_required
def admin_user_status(item):
    if user()["role"] != "admin":
        return redirect(url_for("dashboard"))
    status = request.form.get("status")
    if status in ("active", "blocked") and item != user()["id"]:
        with connect() as c:
            c.execute("UPDATE users SET status=? WHERE id=?", (status, item))
            c.execute("INSERT INTO audit_logs(admin_id,action,target) VALUES(?,?,?)",
                      (user()["id"], "تغییر وضعیت حساب", str(item)))
        flash("وضعیت حساب به‌روزرسانی شد.")
    return redirect(url_for("admin"))


@app.route("/admin/user/<int:item>/detail")
@login_required
def admin_user_detail(item):
    if user()["role"] != "admin":
        return redirect(url_for("dashboard"))
    with connect() as c:
        target = c.execute("SELECT id,username,role,status,created FROM users WHERE id=?", (item,)).fetchone()
        tx = c.execute("SELECT * FROM transactions WHERE user_id=? ORDER BY tx_date DESC", (item,)).fetchall()
        goals = c.execute("SELECT * FROM goals WHERE user_id=?", (item,)).fetchall()
        accts = c.execute("SELECT * FROM accounts WHERE user_id=?", (item,)).fetchall()
    if not target:
        flash("کاربر پیدا نشد.")
        return redirect(url_for("admin"))
    return render_template("admin_user_detail.html", target=target, tx=tx, goals=goals, accts=accts,
                           active="admin", user=user())


@app.route("/admin/audit")
@login_required
def admin_audit():
    if user()["role"] != "admin":
        return redirect(url_for("dashboard"))
    with connect() as c:
        logs = c.execute("""SELECT a.*,u.username FROM audit_logs a
                            LEFT JOIN users u ON u.id=a.admin_id
                            ORDER BY a.created DESC LIMIT 200""").fetchall()
    return render_template("admin_audit.html", logs=logs, active="admin_audit", user=user())


@app.route("/recurring", methods=["GET", "POST"])
@login_required
def recurring():
    uid = user()["id"]
    if request.method == "POST":
        try:
            title = request.form["title"].strip()
            cat = request.form["category"].strip()
            amount = int(request.form["amount"])
            kind = request.form["kind"]
            day = int(request.form["due_day"])
            if not title or not cat or amount <= 0 or kind not in ("income", "expense") or not 1 <= day <= 31:
                raise ValueError()
            with connect() as c:
                c.execute("INSERT INTO recurring(user_id,title,category,amount,kind,due_day) VALUES(?,?,?,?,?,?)",
                          (uid, title, cat, amount, kind, day))
            flash("تراکنش تکرارشونده اضافه شد.")
        except Exception:
            flash("اطلاعات واردشده معتبر نیست.")
        return redirect(url_for("recurring"))
    with connect() as c:
        rows = c.execute("SELECT * FROM recurring WHERE user_id=? ORDER BY due_day", (uid,)).fetchall()
    return render_template("feature_page.html", **page_data(), active="recurring",
                           feature_title="پرداخت‌ها و درآمدهای دوره‌ای",
                           feature_description="حقوق، اجاره، قسط و هزینه‌های تکرارشونده را یک‌جا برنامه‌ریزی کن. سر روز سررسید، تراکنش خودکار ثبت می‌شود.",
                           feature_fields=[('عنوان', 'title'), ('دسته‌بندی', 'category'), ('مبلغ', 'amount'),
                                           ('نوع', 'kind'), ('روز ماه', 'due_day')],
                           feature_records=rows, form_action=request.path,
                           feature_kind="recurring", delete_url_base="/recurring")


@app.route("/recurring/<int:item>/delete", methods=["POST"])
@login_required
def delete_recurring(item):
    with connect() as c:
        c.execute("DELETE FROM recurring WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("مورد حذف شد.")
    return redirect(url_for("recurring"))


@app.route("/debts", methods=["GET", "POST"])
@login_required
def debts():
    uid = user()["id"]
    if request.method == "POST":
        try:
            person = request.form["person"].strip()
            title = request.form["title"].strip()
            amount = int(request.form["amount"])
            kind = request.form["kind"]
            due = valid_iso_date(request.form["due_date"]) if request.form.get("due_date") else ""
            if not person or not title or amount <= 0 or kind not in ("owed_to_me", "i_owe"):
                raise ValueError()
            with connect() as c:
                c.execute("INSERT INTO debts(user_id,person,title,amount,kind,due_date) VALUES(?,?,?,?,?,?)",
                          (uid, person, title, amount, kind, due))
            snapshot_net_worth(uid)
            flash("بدهی یا طلب ثبت شد.")
        except Exception:
            flash("اطلاعات معتبر نیست.")
        return redirect(url_for("debts"))
    with connect() as c:
        rows = c.execute(
            """SELECT d.*,
                      COALESCE(p.paid_amount,0) paid_amount,
                      CASE WHEN d.amount-COALESCE(p.paid_amount,0)>0
                           THEN d.amount-COALESCE(p.paid_amount,0) ELSE 0 END remaining
               FROM debts d
               LEFT JOIN (
                   SELECT debt_id,user_id,SUM(amount) paid_amount
                   FROM debt_payments GROUP BY debt_id,user_id
               ) p ON p.debt_id=d.id AND p.user_id=d.user_id
               WHERE d.user_id=? ORDER BY d.status,d.due_date""",
            (uid,),
        ).fetchall()
    return render_template("feature_page.html", **page_data(sections=("accounts",)), active="debts",
                           feature_title="مدیریت بدهی و طلب",
                           feature_description="طلب‌ها و بدهی‌ها را با پرداخت‌های جزئی، مانده و موعد تسویه دنبال کن.",
                           feature_fields=[('نام شخص', 'person'), ('شرح', 'title'), ('مبلغ اولیه', 'amount'),
                                           ('نوع', 'kind'), ('موعد', 'due_date')],
                           feature_records=rows, form_action=request.path,
                           feature_kind="debts", delete_url_base="/debts")


@app.route("/debts/<int:item>/pay", methods=["POST"])
@login_required
def pay_debt(item):
    uid = user()["id"]
    try:
        amount = int(request.form.get("amount", ""))
        payment_date = valid_iso_date(request.form.get("payment_date") or local_today().isoformat())
        account_id = int(request.form["account_id"]) if request.form.get("account_id") else None
        note = request.form.get("note", "").strip()
        if not account_id:
            raise ValueError()
        with connect() as c:
            debt = c.execute(
                "SELECT * FROM debts WHERE id=? AND user_id=?",
                (item, uid),
            ).fetchone()
            if not debt or amount <= 0 or debt["status"] != "open":
                raise ValueError()
            claimed = c.execute(
                "UPDATE debts SET status='processing' WHERE id=? AND user_id=? AND status='open'",
                (item, uid),
            )
            if claimed.rowcount != 1:
                raise ValueError()
            paid_row = c.execute(
                "SELECT COALESCE(SUM(amount),0) paid FROM debt_payments WHERE debt_id=? AND user_id=?",
                (item, uid),
            ).fetchone()
            remaining_before = debt["amount"] - paid_row["paid"]
            if amount > remaining_before:
                raise ValueError()
            account = None
            if account_id:
                account = c.execute(
                    "SELECT id,balance FROM accounts WHERE id=? AND user_id=?",
                    (account_id, uid),
                ).fetchone()
                if not account:
                    raise ValueError()
                if debt["kind"] == "i_owe" and account["balance"] < amount:
                    raise ValueError()
            if account_id:
                delta = amount if debt["kind"] == "owed_to_me" else -amount
                c.execute(
                    "UPDATE accounts SET balance=balance+? WHERE id=? AND user_id=?",
                    (delta, account_id, uid),
                )
            c.execute(
                """INSERT INTO debt_payments(user_id,debt_id,amount,payment_date,account_id,note)
                   VALUES(?,?,?,?,?,?)""",
                (uid, item, amount, payment_date, account_id, note),
            )
            remaining = remaining_before - amount
            c.execute(
                "UPDATE debts SET status=? WHERE id=? AND user_id=?",
                ("closed" if remaining == 0 else "open", item, uid),
            )
            kind = "expense" if debt["kind"] == "i_owe" else "income"
            category_row = c.execute(
                "SELECT name FROM categories WHERE user_id=? AND kind=? ORDER BY name LIMIT 1",
                (uid, kind),
            ).fetchone()
            if category_row:
                category = category_row["name"]
            else:
                category = "متفرقه" if kind == "expense" else "درآمد جانبی"
                c.execute(
                    "INSERT INTO categories(user_id,name,kind) VALUES(?,?,?) ON CONFLICT(user_id,name,kind) DO NOTHING",
                    (uid, category, kind),
                )
            c.execute(
                """INSERT INTO transactions(user_id,title,category,amount,kind,tx_date,account_id,note)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (uid, f"{'پرداخت' if kind == 'expense' else 'دریافت'} {debt['title']}",
                 category, amount, kind, payment_date, account_id, note or "ثبت پرداخت بدهی/طلب"),
            )
        snapshot_net_worth(uid)
        if debt["kind"] == "i_owe":
            maybe_notify_budget(uid, category)
        flash("پرداخت جزئی ثبت شد و مانده به‌روزرسانی شد.")
    except (TypeError, ValueError):
        flash("مبلغ، تاریخ یا حساب انتخاب‌شده معتبر نیست؛ مانده و موجودی حساب را بررسی کن.")
    return redirect(url_for("debts"))


@app.route("/debts/<int:item>/delete", methods=["POST"])
@login_required
def delete_debt(item):
    uid = user()["id"]
    with connect() as c:
        c.execute("DELETE FROM debt_payments WHERE debt_id=? AND user_id=?", (item, uid))
        c.execute("DELETE FROM debts WHERE id=? AND user_id=?", (item, uid))
    snapshot_net_worth(uid)
    flash("مورد حذف شد.")
    return redirect(url_for("debts"))


@app.route("/subscriptions", methods=["GET", "POST"])
@login_required
def subscriptions():
    uid = user()["id"]
    if request.method == "POST":
        try:
            title = request.form["title"].strip()
            amount = int(request.form["amount"])
            period = request.form["period"]
            nxt = request.form.get("next_date") or ""
            if not title or amount <= 0 or period not in ("ماهانه", "سالانه", "هفتگی"):
                raise ValueError()
            with connect() as c:
                c.execute("INSERT INTO subscriptions(user_id,title,amount,period,next_date) VALUES(?,?,?,?,?)",
                          (uid, title, amount, period, nxt))
            flash("اشتراک اضافه شد.")
        except Exception:
            flash("اطلاعات اشتراک معتبر نیست.")
        return redirect(url_for("subscriptions"))
    with connect() as c:
        rows = c.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY next_date", (uid,)).fetchall()
    return render_template("feature_page.html", **page_data(), active="subscriptions",
                           feature_title="مدیریت اشتراک‌ها",
                           feature_description="سرویس‌های آنلاین، اپلیکیشن‌ها و تمدیدهای دوره‌ای را کنترل کن.",
                           feature_fields=[('نام سرویس', 'title'), ('هزینه', 'amount'),
                                           ('دوره', 'period'), ('تمدید بعدی', 'next_date')],
                           feature_records=rows, form_action=request.path,
                           feature_kind="subscriptions", delete_url_base="/subscriptions")


@app.route("/subscriptions/<int:item>/delete", methods=["POST"])
@login_required
def delete_subscription(item):
    with connect() as c:
        c.execute("DELETE FROM subscriptions WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("مورد حذف شد.")
    return redirect(url_for("subscriptions"))


@app.route("/notes", methods=["GET", "POST"])
@login_required
def notes():
    uid = user()["id"]
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        if title and body:
            with connect() as c:
                c.execute("INSERT INTO notes(user_id,title,body) VALUES(?,?,?)", (uid, title, body))
            flash("یادداشت ذخیره شد.")
        else:
            flash("عنوان و متن یادداشت را وارد کن.")
        return redirect(url_for("notes"))
    with connect() as c:
        rows = c.execute("SELECT * FROM notes WHERE user_id=? ORDER BY created DESC", (uid,)).fetchall()
    return render_template("feature_page.html", **page_data(), active="notes",
                           feature_title="دفترچه مالی و یادداشت‌ها",
                           feature_description="یادداشت خرید، تصمیم مالی، ایده پس‌انداز یا برنامه ماهانه‌ات را ثبت کن.",
                           feature_fields=[('عنوان', 'title'), ('متن یادداشت', 'body')],
                           feature_records=rows, form_action=request.path,
                           feature_kind="notes", delete_url_base="/notes")


@app.route("/notes/<int:item>/delete", methods=["POST"])
@login_required
def delete_note(item):
    with connect() as c:
        c.execute("DELETE FROM notes WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("مورد حذف شد.")
    return redirect(url_for("notes"))


@app.route("/challenges", methods=["GET", "POST"])
@login_required
def challenges():
    uid = user()["id"]
    if request.method == "POST":
        try:
            title = request.form["title"].strip()
            target = int(request.form["goal_amount"])
            days = int(request.form["days"])
            if not title or target <= 0 or days <= 0:
                raise ValueError()
            with connect() as c:
                c.execute("INSERT INTO challenges(user_id,title,goal_amount,days) VALUES(?,?,?,?)",
                          (uid, title, target, days))
            flash("چالش پس‌انداز شروع شد.")
        except Exception:
            flash("اطلاعات چالش معتبر نیست.")
        return redirect(url_for("challenges"))
    with connect() as c:
        rows = c.execute("SELECT * FROM challenges WHERE user_id=? ORDER BY active DESC,id DESC", (uid,)).fetchall()
    return render_template("feature_page.html", **page_data(), active="challenges",
                           feature_title="چالش‌های مالی و پس‌انداز",
                           feature_description="برای خودت چالش تعریف کن؛ هدف مبلغ و بازه زمانی را تعیین کن و پیشرفت را ببین.",
                           feature_fields=[('عنوان چالش', 'title'), ('مبلغ هدف', 'goal_amount'), ('مدت روز', 'days')],
                           feature_records=rows, form_action=request.path,
                           feature_kind="challenges", delete_url_base="/challenges")


@app.route("/challenges/<int:item>/delete", methods=["POST"])
@login_required
def delete_challenge(item):
    with connect() as c:
        c.execute("DELETE FROM challenges WHERE id=? AND user_id=?", (item, user()["id"]))
    flash("مورد حذف شد.")
    return redirect(url_for("challenges"))


@app.route("/planner", methods=["GET", "POST"])
@login_required
def planner():
    uid = user()["id"]
    with connect() as c:
        if request.method == "POST":
            try:
                income = int(request.form["monthly_income"])
                pct = int(request.form["savings_percent"])
                rem = 1 if request.form.get("reminder_enabled") else 0
                if income < 0 or not 0 <= pct <= 100:
                    raise ValueError()
                c.execute(
                    """INSERT INTO user_settings(user_id,monthly_income,savings_percent,reminder_enabled)
                       VALUES(?,?,?,?)
                       ON CONFLICT(user_id) DO UPDATE SET
                         monthly_income=excluded.monthly_income,
                         savings_percent=excluded.savings_percent,
                         reminder_enabled=excluded.reminder_enabled""",
                    (uid, income, pct, rem),
                )
                flash("برنامه مالی ذخیره شد.")
                return redirect(url_for("planner"))
            except Exception:
                flash("مقادیر برنامه مالی معتبر نیست.")
        row = c.execute("SELECT * FROM user_settings WHERE user_id=?", (uid,)).fetchone()
    income = row["monthly_income"] if row else 0
    pct = row["savings_percent"] if row else 10
    return render_template("planner.html", **page_data(), active="planner",
                           monthly_income=income, savings_percent=pct,
                           reminder_enabled=row["reminder_enabled"] if row else 1,
                           savings_target=income * pct // 100,
                           needs=income * 50 // 100,
                           wants=income * 30 // 100,
                           savings=income * 20 // 100)


with app.app_context():
    init_db()


@app.route("/healthz")
def health_check():
    try:
        with connect() as c:
            c.execute("SELECT 1")
    except DATABASE_ERRORS:
        abort(503)
    return jsonify(status="ok")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
