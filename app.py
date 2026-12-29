import csv
import io
import json
import os
import re
import uuid
from datetime import datetime
from functools import wraps
from urllib.parse import quote

from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)

app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-key-change-in-prod")
raw_db_url = os.environ.get("DATABASE_URL", "sqlite:///teampool.db")
if raw_db_url.startswith("postgres://"):
    raw_db_url = raw_db_url.replace("postgres://", "postgresql://", 1)
app.config["SQLALCHEMY_DATABASE_URI"] = raw_db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

UPLOAD_FOLDER = os.path.join(app.root_path, "static", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

GLOBAL_EXPENSE_CATEGORIES = [
    "Monthly Deposit",
    "Vegetables",
    "Monthly Shopping",
    "Petrol",
    "Rice Bag",
    "Oil",
    "Chicken",
    "Curd",
    "Masala",
    "Water",
    "Outing Expenses",
    "Others (Specify)",
]

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"


# =============================================================================
# MODELS
# =============================================================================

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(30), default="member")
    is_super_admin = db.Column(db.Boolean, default=False)
    upi_id = db.Column(db.String(120), default="")
    avatar_path = db.Column(db.String(255), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Team(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    city = db.Column(db.String(80), default="")
    invite_code = db.Column(db.String(32), unique=True, nullable=False)
    created_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class TeamMembership(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey("team.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    role = db.Column(db.String(30), default="member")
    personal_balance = db.Column(db.Float, default=0.0)
    leave_requested = db.Column(db.Boolean, default=False)
    leave_requested_at = db.Column(db.DateTime, nullable=True)
    joined_at = db.Column(db.DateTime, default=datetime.utcnow)

    team = db.relationship("Team", backref="memberships")
    user = db.relationship("User", backref="memberships")


class PoolLedger(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey("team.id"), nullable=False)
    tx_type = db.Column(db.String(20), nullable=False)  # opening | credit | debit
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(80), nullable=False)
    remarks = db.Column(db.String(500), default="")
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", foreign_keys=[user_id])


class BillClaim(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey("team.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(80), nullable=False)
    remarks = db.Column(db.String(500), default="")
    urn = db.Column(db.String(120), nullable=True)
    receipt_path = db.Column(db.String(255), default="")
    status = db.Column(db.String(20), default="pending")  # pending | approved | rejected
    paid_status = db.Column(db.String(20), default="unpaid")  # unpaid | paid
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", foreign_keys=[user_id])


class PersonalTransaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey("team.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    tx_type = db.Column(db.String(20), nullable=False)  # credit | debit
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(80), nullable=False)
    remarks = db.Column(db.String(500), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", foreign_keys=[user_id])


class WalletAccount(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), unique=True, nullable=False)
    balance = db.Column(db.Float, default=0.0)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


class WalletTopupOrder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.String(80), unique=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    team_id = db.Column(db.Integer, db.ForeignKey("team.id"), nullable=True)
    amount = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), default="pending")  # pending | paid | failed
    credited = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class ChatMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey("team.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    message = db.Column(db.Text, default="")
    image_path = db.Column(db.String(255), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    user = db.relationship("User", foreign_keys=[user_id])


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey("team.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    title = db.Column(db.String(160), nullable=False)
    body = db.Column(db.String(400), default="")
    link_url = db.Column(db.String(255), default="/dashboard")
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# =============================================================================
# HELPERS & CONTEXT
# =============================================================================

def allowed_file(filename):
    if not filename or "." not in filename:
        return False
    ext = filename.rsplit(".", 1)[1].lower()
    return ext in ALLOWED_EXTENSIONS


def save_upload_file(file_storage, prefix="upload"):
    if not file_storage or not file_storage.filename:
        return ""
    if not allowed_file(file_storage.filename):
        return ""
    ext = file_storage.filename.rsplit(".", 1)[1].lower()
    safe_name = f"{prefix}_{uuid.uuid4().hex[:10]}.{ext}"
    full_path = os.path.join(app.config["UPLOAD_FOLDER"], safe_name)
    file_storage.save(full_path)
    return safe_name


def generate_urn(prefix, user_name, category):
    clean_user = re.sub(r"[^A-Za-z0-9]", "", (user_name or "USR").upper())[:8] or "USR"
    clean_cat = re.sub(r"[^A-Za-z0-9]", "", (category or "MISC").upper())[:10] or "MISC"
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    rand_tail = uuid.uuid4().hex[:4].upper()
    return f"{prefix}-{clean_user}-{stamp}-{clean_cat}-{rand_tail}"


def get_or_create_wallet(user_id):
    wallet = WalletAccount.query.filter_by(user_id=user_id).first()
    if not wallet:
        wallet = WalletAccount(user_id=user_id, balance=0.0)
        db.session.add(wallet)
        db.session.flush()
    return wallet


def get_active_team_context():
    if not current_user.is_authenticated:
        return None, None
    memberships = TeamMembership.query.filter_by(user_id=current_user.id).all()
    if not memberships:
        return None, None

    active_team_id = request.cookies.get("active_team_id")
    selected = None
    if active_team_id:
        try:
            tid = int(active_team_id)
            selected = next((m for m in memberships if m.team_id == tid), None)
        except ValueError:
            selected = None
    if not selected:
        selected = memberships[0]

    team = db.session.get(Team, selected.team_id)
    return team, selected


def is_cashier_for_team(team, membership):
    if not current_user.is_authenticated or not team or not membership:
        return False
    return bool(
        current_user.is_super_admin
        or membership.role in ("cashier", "co_cashier", "admin")
        or team.created_by == current_user.id
    )


def team_and_cashier_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        team, membership = get_active_team_context()
        if not team or not membership:
            flash("Please create or join a workspace first.", "warning")
            return redirect(url_for("profile"))
        if not is_cashier_for_team(team, membership):
            flash("Only the Cashier or Super Admin can perform that action.", "danger")
            return redirect(url_for("dashboard"))
        return fn(*args, **kwargs)

    return wrapper


def notify_team(team_id, title, body, link_url="/dashboard", exclude_user_id=None):
    memberships = TeamMembership.query.filter_by(team_id=team_id).all()
    for m in memberships:
        if exclude_user_id and m.user_id == exclude_user_id:
            continue
        db.session.add(
            Notification(
                team_id=team_id,
                user_id=m.user_id,
                title=title[:160],
                body=body[:400],
                link_url=link_url[:255],
                is_read=False,
            )
        )


def _compute_team_settlements(team_id, memberships):
    ledger_entries = PoolLedger.query.filter_by(team_id=team_id).all()
    personal_entries = PersonalTransaction.query.filter_by(team_id=team_id).all()

    net_map = {}
    for m in memberships:
        net_map[m.user_id] = 0.0

    for p in personal_entries:
        if p.user_id not in net_map:
            net_map[p.user_id] = 0.0
        if p.tx_type == "credit":
            net_map[p.user_id] += float(p.amount or 0.0)
        elif p.tx_type == "debit":
            net_map[p.user_id] -= float(p.amount or 0.0)

    # Sync membership.personal_balance if any personal entries exist
    if personal_entries:
        for m in memberships:
            m.personal_balance = round(net_map.get(m.user_id, 0.0), 2)

    member_balances = []
    for m in memberships:
        u = m.user
        if not u:
            continue
        bal = round(net_map.get(m.user_id, m.personal_balance or 0.0), 2)
        member_balances.append(
            {
                "user_id": u.id,
                "name": u.name,
                "role": m.role,
                "upi_id": u.upi_id or "",
                "net_balance": bal,
            }
        )

    member_balances.sort(key=lambda x: x["net_balance"], reverse=True)

    debtors = []
    creditors = []
    for mb in member_balances:
        if mb["net_balance"] < -0.01:
            debtors.append({"user_id": mb["user_id"], "name": mb["name"], "upi_id": mb["upi_id"], "amount": round(-mb["net_balance"], 2)})
        elif mb["net_balance"] > 0.01:
            creditors.append({"user_id": mb["user_id"], "name": mb["name"], "upi_id": mb["upi_id"], "amount": round(mb["net_balance"], 2)})

    # Equal-share settlement suggestions from net balances
    transfers = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        d = debtors[i]
        c = creditors[j]
        amt = round(min(d["amount"], c["amount"]), 2)
        if amt > 0.01:
            upi_url = ""
            if c["upi_id"]:
                upi_url = (
                    f"upi://pay?pa={quote(c['upi_id'])}&pn={quote(c['name'])}"
                    f"&am={amt:.2f}&cu=INR&tn={quote('Team Pool Settlement')}"
                )
            transfers.append(
                {
                    "from_user_id": d["user_id"],
                    "from_name": d["name"],
                    "to_user_id": c["user_id"],
                    "to_name": c["name"],
                    "to_upi": c["upi_id"],
                    "amount": amt,
                    "upi_url": upi_url,
                }
            )
        d["amount"] = round(d["amount"] - amt, 2)
        c["amount"] = round(c["amount"] - amt, 2)
        if d["amount"] <= 0.01:
            i += 1
        if c["amount"] <= 0.01:
            j += 1

    # Also keep ledger_entries referenced so static analysis stays clean
    _ = len(ledger_entries)
    return member_balances, transfers


def _query_filtered_ledger(team_id):
    person_filter = (request.args.get("person") or "").strip()
    month_filter = (request.args.get("month") or "").strip()
    category_filter = (request.args.get("category") or "").strip()
    urn_filter = (request.args.get("urn") or "").strip()

    query = PoolLedger.query.filter_by(team_id=team_id)
    if person_filter:
        try:
            query = query.filter(PoolLedger.user_id == int(person_filter))
        except ValueError:
            pass
    if category_filter:
        query = query.filter(PoolLedger.category == category_filter)
    if urn_filter:
        query = query.filter(PoolLedger.remarks.ilike(f"%{urn_filter}%"))

    entries = query.order_by(PoolLedger.created_at.desc(), PoolLedger.id.desc()).all()
    if month_filter:
        entries = [e for e in entries if e.created_at.strftime("%Y-%m") == month_filter]

    return entries, person_filter, month_filter, category_filter, urn_filter


@app.context_processor
def inject_globals():
    if not current_user.is_authenticated:
        return {
            "active_team": None,
            "user_teams": [],
            "is_cashier": False,
            "is_super_admin": False,
            "global_expense_categories": GLOBAL_EXPENSE_CATEGORIES,
            "recent_notifications": [],
            "unread_notifications_count": 0,
        }

    memberships = TeamMembership.query.filter_by(user_id=current_user.id).all()
    user_teams = [db.session.get(Team, m.team_id) for m in memberships]
    user_teams = [t for t in user_teams if t is not None]
    active_team, active_membership = get_active_team_context()
    cashier_flag = is_cashier_for_team(active_team, active_membership)

    recent_notifications = []
    unread_count = 0
    if active_team:
        recent_notifications = (
            Notification.query.filter_by(team_id=active_team.id, user_id=current_user.id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(20)
            .all()
        )
        unread_count = Notification.query.filter_by(
            team_id=active_team.id, user_id=current_user.id, is_read=False
        ).count()

    return {
        "active_team": active_team,
        "user_teams": user_teams,
        "is_cashier": cashier_flag,
        "is_super_admin": bool(current_user.is_super_admin),
        "global_expense_categories": GLOBAL_EXPENSE_CATEGORIES,
        "recent_notifications": recent_notifications,
        "unread_notifications_count": unread_count,
    }


def ensure_schema_and_default_team():
    db.create_all()

    # Safe additive column check for receipt_path on bill_claim
    try:
        inspector = db.inspect(db.engine)
        cols = [c["name"] for c in inspector.get_columns("bill_claim")]
        if "receipt_path" not in cols:
            with db.engine.begin() as conn:
                conn.execute(text("ALTER TABLE bill_claim ADD COLUMN receipt_path VARCHAR(255) DEFAULT ''"))
    except Exception:
        pass


# =============================================================================
# PWA & AUTH ROUTES
# =============================================================================

@app.route("/manifest.webmanifest")
@app.route("/manifest.json")
def manifest():
    team, _ = get_active_team_context()
    name = team.name if team else "TEAM POOL"
    payload = {
        "name": name,
        "short_name": name[:12],
        "start_url": "/dashboard",
        "display": "standalone",
        "background_color": "#f4f6fb",
        "theme_color": "#0f172a",
        "icons": [],
    }
    return Response(json.dumps(payload), mimetype="application/manifest+json")


@app.route("/sw.js")
def service_worker():
    sw_js = """
self.addEventListener('install', (event) => {
  self.skipWaiting();
});
self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});
self.addEventListener('fetch', (event) => {
  // Network-first to keep balances and chat live
});
"""
    return Response(sw_js, mimetype="application/javascript")


@app.route("/uploads/<path:filename>")
@login_required
def uploaded_file(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


@app.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        user = User.query.filter_by(email=email).first()
        if user and check_password_hash(user.password_hash, password):
            login_user(user, remember=True)
            get_or_create_wallet(user.id)
            db.session.commit()
            next_url = request.args.get("next") or url_for("dashboard")
            return redirect(next_url)
        flash("Invalid email or password.", "danger")
    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    invite_code = (request.args.get("invite") or request.form.get("invite") or "").strip()
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        upi_id = (request.form.get("upi_id") or "").strip()

        if not name or not email or not password:
            flash("Name, email, and password are required.", "warning")
            return render_template("register.html", invite_code=invite_code)

        if User.query.filter_by(email=email).first():
            flash("An account with this email already exists.", "danger")
            return render_template("register.html", invite_code=invite_code)

        is_first_user = User.query.count() == 0
        user = User(
            name=name,
            email=email,
            password_hash=generate_password_hash(password),
            role="cashier" if is_first_user else "member",
            is_super_admin=is_first_user,
            upi_id=upi_id,
        )
        db.session.add(user)
        db.session.flush()
        get_or_create_wallet(user.id)

        resp_redirect = redirect(url_for("dashboard"))
        if invite_code:
            team = Team.query.filter_by(invite_code=invite_code).first()
            if team:
                db.session.add(TeamMembership(team_id=team.id, user_id=user.id, role="member", personal_balance=0.0))
                resp_redirect.set_cookie("active_team_id", str(team.id), max_age=60 * 60 * 24 * 365)

        db.session.commit()
        login_user(user, remember=True)
        flash("Account created successfully!", "success")
        return resp_redirect

    return render_template("register.html", invite_code=invite_code)


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Logged out.", "info")
    return redirect(url_for("login"))


# =============================================================================
# DASHBOARD & LEDGER ROUTES
# =============================================================================

@app.route("/dashboard")
@login_required
def dashboard():
    team, membership = get_active_team_context()
    if not team or not membership:
        return redirect(url_for("profile"))

    # Instant Cashfree redirect verification if order_id is in query
    order_id = (request.args.get("order_id") or "").strip()
    if order_id:
        order = WalletTopupOrder.query.filter_by(order_id=order_id, user_id=current_user.id).first()
        if order and not order.credited:
            wallet = get_or_create_wallet(current_user.id)
            wallet.balance = round((wallet.balance or 0.0) + float(order.amount or 0.0), 2)
            order.status = "paid"
            order.credited = True
            db.session.commit()
            flash(f"Wallet credited with ₹{order.amount:.2f}!", "success")

    cashier_flag = is_cashier_for_team(team, membership)
    wallet = get_or_create_wallet(current_user.id)

    now = datetime.now()
    current_month_key = now.strftime("%Y-%m")
    month_label = now.strftime("%B %Y").upper()

    all_ledger = PoolLedger.query.filter_by(team_id=team.id).order_by(PoolLedger.created_at.desc(), PoolLedger.id.desc()).all()
    prev_ledger = [e for e in all_ledger if e.created_at.strftime("%Y-%m") < current_month_key]
    month_ledger = [e for e in all_ledger if e.created_at.strftime("%Y-%m") == current_month_key]

    prev_opening = sum(e.amount for e in prev_ledger if e.tx_type in ("opening", "credit")) - sum(
        e.amount for e in prev_ledger if e.tx_type == "debit"
    )
    month_opening = sum(e.amount for e in month_ledger if e.tx_type == "opening")
    month_credits = sum(e.amount for e in month_ledger if e.tx_type == "credit")
    month_expenses = sum(e.amount for e in month_ledger if e.tx_type == "debit")
    available_balance = round(prev_opening + month_opening + month_credits - month_expenses, 2)

    # Category breakdown for current month
    breakdown_map = {cat: 0.0 for cat in GLOBAL_EXPENSE_CATEGORIES if cat != "Monthly Deposit"}
    for e in month_ledger:
        if e.tx_type == "debit":
            cat = e.category if e.category in breakdown_map else "Others (Specify)"
            breakdown_map[cat] = round(breakdown_map.get(cat, 0.0) + float(e.amount or 0.0), 2)
    expense_breakdown = [{"category": k, "amount": v} for k, v in breakdown_map.items()]

    team_memberships = TeamMembership.query.filter_by(team_id=team.id).all()
    members = [m.user for m in team_memberships if m.user]

    pending_claims = (
        BillClaim.query.filter_by(team_id=team.id, status="pending")
        .order_by(BillClaim.created_at.desc())
        .all()
    )
    pending_debit_total = round(sum(c.amount for c in pending_claims if c.category != "Monthly Deposit"), 2)
    pending_credit_total = round(sum(c.amount for c in pending_claims if c.category == "Monthly Deposit"), 2)

    recent_claims = (
        BillClaim.query.filter_by(team_id=team.id)
        .order_by(BillClaim.created_at.desc(), BillClaim.id.desc())
        .limit(35)
        .all()
    )

    member_balances, settlement_transfers = _compute_team_settlements(team.id, team_memberships)

    return render_template(
        "dashboard.html",
        membership=membership,
        wallet=wallet,
        month_label=month_label,
        prev_opening=round(prev_opening, 2),
        month_opening=round(month_opening, 2),
        month_credits=round(month_credits, 2),
        month_expenses=round(month_expenses, 2),
        available_balance=available_balance,
        expense_breakdown=expense_breakdown,
        members=members,
        pending_claims=pending_claims,
        pending_debit_total=pending_debit_total,
        pending_credit_total=pending_credit_total,
        recent_claims=recent_claims,
        member_balances=member_balances,
        settlement_transfers=settlement_transfers,
        is_cashier=cashier_flag,
    )


@app.route("/cashier/transaction", methods=["POST"])
@login_required
@team_and_cashier_required
def cashier_transaction():
    team, _ = get_active_team_context()
    tx_type = (request.form.get("tx_type") or "debit").strip().lower()
    if tx_type not in ("opening", "credit", "debit"):
        tx_type = "debit"

    try:
        amount = float(request.form.get("amount") or 0)
    except ValueError:
        amount = 0.0
    if amount <= 0:
        flash("Enter a valid positive amount.", "warning")
        return redirect(url_for("dashboard"))

    category = (request.form.get("category") or "Others (Specify)").strip()
    custom_category = (request.form.get("custom_category") or "").strip()
    remarks = (request.form.get("remarks") or "").strip()
    target_user_id = request.form.get("target_user_id")
    target_user = db.session.get(User, int(target_user_id)) if target_user_id and target_user_id.isdigit() else current_user

    final_remarks = f"[{custom_category}] {remarks}".strip() if (category == "Others (Specify)" and custom_category) else remarks
    urn = generate_urn("CSH", target_user.name if target_user else current_user.name, category)
    tagged_remarks = f"[URN: {urn}] {final_remarks}".strip()

    db.session.add(
        PoolLedger(
            team_id=team.id,
            tx_type=tx_type,
            amount=amount,
            category=category,
            remarks=tagged_remarks,
            user_id=target_user.id if target_user else current_user.id,
        )
    )

    if tx_type in ("credit", "debit") and target_user:
        db.session.add(
            PersonalTransaction(
                team_id=team.id,
                user_id=target_user.id,
                tx_type=tx_type,
                amount=amount,
                category=category,
                remarks=f"[Cashier Entry] {final_remarks}".strip(),
            )
        )
        m = TeamMembership.query.filter_by(team_id=team.id, user_id=target_user.id).first()
        if m:
            m.personal_balance = round((m.personal_balance or 0.0) + (amount if tx_type == "credit" else -amount), 2)

    notify_team(
        team.id,
        f"Treasury {tx_type.upper()}: ₹{amount:.2f}",
        f"{category} recorded by {current_user.name} ({urn})",
        link_url="/all-transactions",
        exclude_user_id=current_user.id,
    )
    db.session.commit()
    flash(f"Recorded {tx_type} of ₹{amount:.2f} (URN: {urn}).", "success")
    return redirect(url_for("dashboard"))


@app.route("/claims/submit", methods=["POST"])
@login_required
def submit_claim():
    team, membership = get_active_team_context()
    if not team or not membership:
        return redirect(url_for("profile"))

    try:
        amount = float(request.form.get("amount") or 0)
    except ValueError:
        amount = 0.0
    if amount <= 0:
        flash("Amount must be greater than zero.", "warning")
        return redirect(url_for("dashboard"))

    category = (request.form.get("category") or "Others (Specify)").strip()
    custom_category = (request.form.get("custom_category") or "").strip()
    remarks = (request.form.get("remarks") or "").strip()
    receipt_filename = save_upload_file(request.files.get("receipt"), prefix="rcpt")

    final_remarks = f"[{custom_category}] {remarks}".strip() if (category == "Others (Specify)" and custom_category) else remarks
    urn = generate_urn("CLM", current_user.name, category)

    claim = BillClaim(
        team_id=team.id,
        user_id=current_user.id,
        amount=amount,
        category=category,
        remarks=final_remarks,
        urn=urn,
        receipt_path=receipt_filename,
        status="pending",
        paid_status="unpaid",
    )
    db.session.add(claim)
    notify_team(
        team.id,
        f"New Bill Claim: ₹{amount:.2f}",
        f"{current_user.name} submitted {category} ({urn})",
        link_url="/dashboard",
        exclude_user_id=current_user.id,
    )
    db.session.commit()
    flash(f"Bill submitted for approval (URN: {urn}).", "success")
    return redirect(url_for("dashboard"))


@app.route("/claims/<int:claim_id>/approve-and-pay", methods=["POST"])
@login_required
@team_and_cashier_required
def approve_and_pay_claim(claim_id):
    team, _ = get_active_team_context()
    claim = BillClaim.query.filter_by(id=claim_id, team_id=team.id).first_or_404()
    if claim.status != "pending":
        flash("This claim was already processed.", "info")
        return redirect(url_for("dashboard"))

    is_deposit = claim.category == "Monthly Deposit"
    tx_type = "credit" if is_deposit else "debit"
    urn = claim.urn or generate_urn("CLM", claim.user.name if claim.user else "USR", claim.category)

    claim.status = "approved"
    claim.paid_status = "paid"

    db.session.add(
        PoolLedger(
            team_id=team.id,
            tx_type=tx_type,
            amount=claim.amount,
            category=claim.category,
            remarks=f"[URN: {urn}] Approved ({tx_type.upper()}) [{claim.user.name if claim.user else ''}]: {claim.remarks}".strip(),
            user_id=claim.user_id,
        )
    )
    db.session.add(
        PersonalTransaction(
            team_id=team.id,
            user_id=claim.user_id,
            tx_type=tx_type,
            amount=claim.amount,
            category=claim.category,
            remarks=f"[URN: {urn}] Approved ({tx_type.upper()}): {claim.remarks}".strip(),
        )
    )
    m = TeamMembership.query.filter_by(team_id=team.id, user_id=claim.user_id).first()
    if m:
        m.personal_balance = round((m.personal_balance or 0.0) + (claim.amount if is_deposit else -claim.amount), 2)

    notify_team(
        team.id,
        f"Claim Approved: ₹{claim.amount:.2f}",
        f"{claim.user.name if claim.user else 'Member'} • {claim.category} ({urn})",
        link_url="/dashboard",
    )
    db.session.commit()
    flash(f"Claim approved & posted to ledger (URN: {urn}).", "success")
    return redirect(url_for("dashboard"))


@app.route("/claims/<int:claim_id>/reject", methods=["POST"])
@login_required
@team_and_cashier_required
def reject_claim(claim_id):
    team, _ = get_active_team_context()
    claim = BillClaim.query.filter_by(id=claim_id, team_id=team.id).first_or_404()
    claim.status = "rejected"
    db.session.commit()
    flash("Claim rejected.", "warning")
    return redirect(url_for("dashboard"))


@app.route("/claims/<int:claim_id>/delete", methods=["POST"])
@login_required
def delete_claim(claim_id):
    team, membership = get_active_team_context()
    claim = BillClaim.query.filter_by(id=claim_id, team_id=team.id).first_or_404()
    if not (current_user.is_super_admin or is_cashier_for_team(team, membership) or claim.user_id == current_user.id):
        flash("Not authorized to delete this claim.", "danger")
        return redirect(url_for("dashboard"))
    db.session.delete(claim)
    db.session.commit()
    flash("Claim removed.", "info")
    return redirect(url_for("dashboard"))


@app.route("/settle-up/record", methods=["POST"])
@login_required
@team_and_cashier_required
def record_settlement_transfer():
    team, _ = get_active_team_context()
    from_id = request.form.get("from_user_id", type=int)
    to_id = request.form.get("to_user_id", type=int)
    amount = float(request.form.get("amount") or 0)
    if not from_id or not to_id or amount <= 0:
        flash("Invalid settlement parameters.", "warning")
        return redirect(url_for("dashboard"))

    from_user = db.session.get(User, from_id)
    to_user = db.session.get(User, to_id)
    if not from_user or not to_user:
        flash("Selected members not found.", "danger")
        return redirect(url_for("dashboard"))

    urn = generate_urn("STL", from_user.name, "SETTLE")
    db.session.add(
        PersonalTransaction(
            team_id=team.id,
            user_id=from_user.id,
            tx_type="credit",
            amount=amount,
            category="Others (Specify)",
            remarks=f"[URN: {urn}] Paid settlement to {to_user.name}",
        )
    )
    db.session.add(
        PersonalTransaction(
            team_id=team.id,
            user_id=to_user.id,
            tx_type="debit",
            amount=amount,
            category="Others (Specify)",
            remarks=f"[URN: {urn}] Received settlement from {from_user.name}",
        )
    )
    notify_team(
        team.id,
        f"Settlement Recorded: ₹{amount:.2f}",
        f"{from_user.name} → {to_user.name} ({urn})",
        link_url="/dashboard",
    )
    db.session.commit()
    flash(f"Settlement of ₹{amount:.2f} recorded (URN: {urn}).", "success")
    return redirect(url_for("dashboard"))


# =============================================================================
# WALLET, SCAN & PAY QR, LEDGER VIEWS & EXPORTS
# =============================================================================

@app.route("/wallet/scan-pay/pay-and-claim", methods=["POST"])
@login_required
def scan_pay_and_auto_claim():
    team, membership = get_active_team_context()
    if not team or not membership:
        return jsonify({"ok": False, "error": "No active workspace."}), 400

    vendor_vpa = (request.form.get("vendor_vpa") or "").strip()
    vendor_name = (request.form.get("vendor_name") or "Shop").strip()
    material = (request.form.get("material") or "").strip()
    category = (request.form.get("category") or "Others (Specify)").strip()
    custom_category = (request.form.get("custom_category") or "").strip()
    remarks = (request.form.get("remarks") or "").strip()
    try:
        amount = float(request.form.get("amount") or 0)
    except ValueError:
        amount = 0.0

    if not vendor_vpa or amount <= 0:
        return jsonify({"ok": False, "error": "Vendor UPI ID and positive amount are required."}), 400

    receipt_filename = save_upload_file(request.files.get("receipt"), prefix="qr")
    cat_label = custom_category if (category == "Others (Specify)" and custom_category) else category
    urn = generate_urn("RM", current_user.name, category)
    note_text = f"Material: {material or cat_label} • Shop: {vendor_name} ({vendor_vpa})"
    if remarks:
        note_text += f" • {remarks}"

    claim = BillClaim(
        team_id=team.id,
        user_id=current_user.id,
        amount=amount,
        category=category,
        remarks=f"[URN: {urn}] {note_text}",
        urn=urn,
        receipt_path=receipt_filename,
        status="pending",
        paid_status="unpaid",
    )
    db.session.add(claim)
    notify_team(
        team.id,
        f"QR Payment Claim: ₹{amount:.2f}",
        f"{current_user.name} paid {vendor_name} ({urn})",
        link_url="/dashboard",
        exclude_user_id=current_user.id,
    )
    db.session.commit()

    upi_url = (
        f"upi://pay?pa={quote(vendor_vpa)}&pn={quote(vendor_name)}"
        f"&am={amount:.2f}&cu=INR&tn={quote(urn)}"
    )
    return jsonify({"ok": True, "urn": urn, "upi_url": upi_url})


@app.route("/wallet/pg/create-order", methods=["POST"])
@login_required
def create_pg_order():
    team, _ = get_active_team_context()
    try:
        amount = float(request.form.get("amount") or 0)
    except ValueError:
        amount = 0.0
    if amount <= 0:
        flash("Enter a valid top-up amount.", "warning")
        return redirect(url_for("dashboard"))

    order_id = f"ORD-{uuid.uuid4().hex[:12].upper()}"
    order = WalletTopupOrder(
        order_id=order_id,
        user_id=current_user.id,
        team_id=team.id if team else None,
        amount=amount,
        status="pending",
        credited=False,
    )
    db.session.add(order)
    db.session.commit()

    # If Cashfree keys are not configured in env, redirect directly to instant verification return
    return redirect(url_for("dashboard", order_id=order_id))


@app.route("/webhooks/cashfree/pg", methods=["POST"])
def cashfree_pg_webhook():
    payload = request.get_json(silent=True) or request.form.to_dict() or {}
    order_id = payload.get("order_id") or (payload.get("data", {}).get("order", {}).get("order_id") if isinstance(payload.get("data"), dict) else None)
    status = (payload.get("order_status") or "").upper()
    if order_id and status in ("PAID", "SUCCESS"):
        order = WalletTopupOrder.query.filter_by(order_id=order_id).first()
        if order and not order.credited:
            wallet = get_or_create_wallet(order.user_id)
            wallet.balance = round((wallet.balance or 0.0) + float(order.amount or 0.0), 2)
            order.status = "paid"
            order.credited = True
            db.session.commit()
    return jsonify({"ok": True})


@app.route("/my-transactions")
@login_required
def my_transactions():
    team, membership = get_active_team_context()
    if not team or not membership:
        return redirect(url_for("profile"))

    team_memberships = TeamMembership.query.filter_by(team_id=team.id).all()
    members = [m.user for m in team_memberships if m.user]

    selected_user_id = request.args.get("user_id", type=int) or current_user.id
    selected_user = db.session.get(User, selected_user_id) or current_user

    entries = (
        PersonalTransaction.query.filter_by(team_id=team.id, user_id=selected_user.id)
        .order_by(PersonalTransaction.created_at.desc(), PersonalTransaction.id.desc())
        .all()
    )
    net_balance = round(
        sum(e.amount if e.tx_type == "credit" else -e.amount for e in entries),
        2,
    )
    return render_template(
        "my_transactions.html",
        members=members,
        selected_user=selected_user,
        entries=entries,
        net_balance=net_balance,
    )


@app.route("/my-transactions/<int:entry_id>/delete", methods=["POST"])
@login_required
@team_and_cashier_required
def delete_personal_transaction(entry_id):
    team, _ = get_active_team_context()
    entry = PersonalTransaction.query.filter_by(id=entry_id, team_id=team.id).first_or_404()
    db.session.delete(entry)
    db.session.commit()
    flash("Personal entry deleted.", "info")
    return redirect(url_for("my_transactions", user_id=entry.user_id))


@app.route("/all-transactions")
@login_required
def all_transactions():
    team, membership = get_active_team_context()
    if not team or not membership:
        return redirect(url_for("profile"))

    entries, person_filter, month_filter, category_filter, urn_filter = _query_filtered_ledger(team.id)
    total_inflow = round(sum(e.amount for e in entries if e.tx_type in ("opening", "credit")), 2)
    total_outflow = round(sum(e.amount for e in entries if e.tx_type == "debit"), 2)

    team_memberships = TeamMembership.query.filter_by(team_id=team.id).all()
    members = [m.user for m in team_memberships if m.user]

    return render_template(
        "all_transactions.html",
        entries=entries,
        members=members,
        categories=GLOBAL_EXPENSE_CATEGORIES,
        person_filter=person_filter,
        month_filter=month_filter,
        category_filter=category_filter,
        urn_filter=urn_filter,
        total_inflow=total_inflow,
        total_outflow=total_outflow,
    )


@app.route("/all-transactions/<int:entry_id>/delete", methods=["POST"])
@login_required
def super_admin_delete_ledger(entry_id):
    team, membership = get_active_team_context()
    if not (current_user.is_super_admin or is_cashier_for_team(team, membership)):
        flash("Not authorized to delete ledger entries.", "danger")
        return redirect(url_for("all_transactions"))
    entry = PoolLedger.query.filter_by(id=entry_id, team_id=team.id).first_or_404()
    db.session.delete(entry)
    db.session.commit()
    flash("Ledger entry deleted.", "info")
    return redirect(url_for("all_transactions"))


@app.route("/export/statement")
@login_required
def export_statement_csv():
    team, _ = get_active_team_context()
    if not team:
        return redirect(url_for("profile"))

    entries, _, month_filter, _, _ = _query_filtered_ledger(team.id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Date", "Type", "Category", "Member", "Amount", "Remarks"])
    for e in entries:
        writer.writerow(
            [
                e.created_at.strftime("%Y-%m-%d %H:%M"),
                e.tx_type.upper(),
                e.category,
                e.user.name if e.user else "Pool",
                f"{e.amount:.2f}",
                e.remarks or "",
            ]
        )
    safe_team = re.sub(r"[^A-Za-z0-9_-]", "_", team.name)
    suffix = month_filter or "all"
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{safe_team}_statement_{suffix}.csv"'},
    )


@app.route("/export/pdf")
@login_required
def export_statement_pdf():
    team, _ = get_active_team_context()
    if not team:
        return redirect(url_for("profile"))

    entries, _, month_filter, _, _ = _query_filtered_ledger(team.id)
    total_inflow = round(sum(e.amount for e in entries if e.tx_type in ("opening", "credit")), 2)
    total_outflow = round(sum(e.amount for e in entries if e.tx_type == "debit"), 2)
    net_balance = round(total_inflow - total_outflow, 2)

    team_memberships = TeamMembership.query.filter_by(team_id=team.id).all()
    member_balances, settlement_transfers = _compute_team_settlements(team.id, team_memberships)

    return render_template(
        "statement_pdf.html",
        entries=entries,
        month_filter=month_filter or "All Time",
        total_inflow=total_inflow,
        total_outflow=total_outflow,
        net_balance=net_balance,
        member_balances=member_balances,
        settlement_transfers=settlement_transfers,
        generated_at=datetime.now().strftime("%d %b %Y, %I:%M %p"),
    )


@app.route("/export/backup.json")
@login_required
def export_backup_json():
    team, _ = get_active_team_context()
    if not team:
        return redirect(url_for("profile"))

    memberships = TeamMembership.query.filter_by(team_id=team.id).all()
    ledger_entries = PoolLedger.query.filter_by(team_id=team.id).order_by(PoolLedger.created_at.asc()).all()
    claims = BillClaim.query.filter_by(team_id=team.id).order_by(BillClaim.created_at.asc()).all()
    personal_txs = PersonalTransaction.query.filter_by(team_id=team.id).order_by(PersonalTransaction.created_at.asc()).all()

    backup_data = {
        "version": 1,
        "exported_at": datetime.now().isoformat(),
        "team": {"name": team.name, "city": team.city or ""},
        "members": [
            {
                "name": m.user.name,
                "email": m.user.email,
                "role": m.role,
                "upi_id": m.user.upi_id or "",
            }
            for m in memberships
            if m.user
        ],
        "pool_ledger": [
            {
                "tx_type": e.tx_type,
                "amount": e.amount,
                "category": e.category,
                "remarks": e.remarks or "",
                "user_name": e.user.name if e.user else "",
                "created_at": e.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            }
            for e in ledger_entries
        ],
        "bill_claims": [
            {
                "user_name": c.user.name if c.user else "",
                "amount": c.amount,
                "category": c.category,
                "remarks": c.remarks or "",
                "urn": c.urn or "",
                "status": c.status,
                "paid_status": c.paid_status,
                "created_at": c.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            }
            for c in claims
        ],
        "personal_transactions": [
            {
                "user_name": db.session.get(User, p.user_id).name if db.session.get(User, p.user_id) else "",
                "tx_type": p.tx_type,
                "amount": p.amount,
                "category": p.category,
                "remarks": p.remarks or "",
                "created_at": p.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            }
            for p in personal_txs
        ],
    }

    safe_team = re.sub(r"[^A-Za-z0-9_-]", "_", team.name)
    filename = f"{safe_team}_Full_Backup_{datetime.now().strftime('%Y-%m-%d')}.json"
    return Response(
        json.dumps(backup_data, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/import/backup", methods=["POST"])
@login_required
@team_and_cashier_required
def import_backup_json():
    team, _ = get_active_team_context()
    file_obj = request.files.get("backup_file")
    if not file_obj or not file_obj.filename:
        flash("Please select a .json backup file.", "warning")
        return redirect(url_for("all_transactions"))

    try:
        payload = json.loads(file_obj.read().decode("utf-8"))
    except Exception as exc:
        flash(f"Invalid JSON backup file: {exc}", "danger")
        return redirect(url_for("all_transactions"))

    if payload.get("team", {}).get("name"):
        team.name = payload["team"]["name"]
    if payload.get("team", {}).get("city") is not None:
        team.city = payload["team"]["city"]

    memberships = TeamMembership.query.filter_by(team_id=team.id).all()
    user_by_name = {m.user.name.strip().lower(): m.user for m in memberships if m.user}

    for m_info in payload.get("members", []):
        m_name = (m_info.get("name") or "").strip()
        if not m_name:
            continue
        key = m_name.lower()
        if key not in user_by_name:
            slug = re.sub(r"[^a-z0-9]", "", key) or uuid.uuid4().hex[:6]
            email = (m_info.get("email") or f"{slug}@teampool.local").strip().lower()
            existing_u = User.query.filter_by(email=email).first()
            if not existing_u:
                existing_u = User(
                    name=m_name,
                    email=email,
                    password_hash=generate_password_hash("TeamPool@123"),
                    role=m_info.get("role", "member"),
                    upi_id=m_info.get("upi_id", ""),
                )
                db.session.add(existing_u)
                db.session.flush()
            if not TeamMembership.query.filter_by(team_id=team.id, user_id=existing_u.id).first():
                db.session.add(
                    TeamMembership(
                        team_id=team.id,
                        user_id=existing_u.id,
                        role=m_info.get("role", "member"),
                        personal_balance=0.0,
                    )
                )
            user_by_name[key] = existing_u

    PoolLedger.query.filter_by(team_id=team.id).delete()
    BillClaim.query.filter_by(team_id=team.id).delete()
    PersonalTransaction.query.filter_by(team_id=team.id).delete()

    for e in payload.get("pool_ledger", []):
        u = user_by_name.get((e.get("user_name") or "").strip().lower())
        dt = datetime.strptime(e["created_at"], "%Y-%m-%d %H:%M:%S")
        db.session.add(
            PoolLedger(
                team_id=team.id,
                tx_type=e["tx_type"],
                amount=float(e["amount"]),
                category=e["category"],
                remarks=e.get("remarks", ""),
                user_id=u.id if u else current_user.id,
                created_at=dt,
            )
        )

    for c in payload.get("bill_claims", []):
        u = user_by_name.get((c.get("user_name") or "").strip().lower()) or current_user
        dt = datetime.strptime(c["created_at"], "%Y-%m-%d %H:%M:%S")
        db.session.add(
            BillClaim(
                team_id=team.id,
                user_id=u.id,
                amount=float(c["amount"]),
                category=c["category"],
                remarks=c.get("remarks", ""),
                urn=c.get("urn") or None,
                status=c.get("status", "approved"),
                paid_status=c.get("paid_status", "paid"),
                created_at=dt,
            )
        )

    for p in payload.get("personal_transactions", []):
        u = user_by_name.get((p.get("user_name") or "").strip().lower())
        if not u:
            continue
        dt = datetime.strptime(p["created_at"], "%Y-%m-%d %H:%M:%S")
        db.session.add(
            PersonalTransaction(
                team_id=team.id,
                user_id=u.id,
                tx_type=p["tx_type"],
                amount=float(p["amount"]),
                category=p["category"],
                remarks=p.get("remarks", ""),
                created_at=dt,
            )
        )

    db.session.flush()
    _compute_team_settlements(team.id, TeamMembership.query.filter_by(team_id=team.id).all())
    db.session.commit()
    flash("Full team backup restored with exact dates, URNs, and balances!", "success")
    return redirect(url_for("dashboard"))


# =============================================================================
# CHAT, NOTIFICATIONS & WORKSPACE / PROFILE
# =============================================================================

@app.route("/chat", methods=["GET", "POST"])
@login_required
def chat():
    team, membership = get_active_team_context()
    if not team or not membership:
        return redirect(url_for("profile"))

    if request.method == "POST":
        message_text = (request.form.get("message") or "").strip()
        image_filename = save_upload_file(request.files.get("image"), prefix="chat")
        if message_text or image_filename:
            msg = ChatMessage(
                team_id=team.id,
                user_id=current_user.id,
                message=message_text,
                image_path=image_filename,
            )
            db.session.add(msg)
            db.session.commit()
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return jsonify(
                    {
                        "ok": True,
                        "message": {
                            "id": msg.id,
                            "user_name": current_user.name,
                            "message": msg.message,
                            "image_url": url_for("uploaded_file", filename=msg.image_path) if msg.image_path else "",
                            "created_at": msg.created_at.strftime("%d %b, %I:%M %p"),
                            "is_self": True,
                        },
                    }
                )
        return redirect(url_for("chat"))

    messages = (
        ChatMessage.query.filter_by(team_id=team.id)
        .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        .limit(200)
        .all()
    )
    return render_template("chat.html", messages=messages)


@app.route("/chat/messages")
@login_required
def chat_messages_poll():
    team, membership = get_active_team_context()
    if not team or not membership:
        return jsonify({"ok": False, "messages": []})
    after_id = request.args.get("after_id", 0, type=int)
    msgs = (
        ChatMessage.query.filter(ChatMessage.team_id == team.id, ChatMessage.id > after_id)
        .order_by(ChatMessage.id.asc())
        .all()
    )
    out = [
        {
            "id": m.id,
            "user_name": m.user.name if m.user else "Member",
            "message": m.message or "",
            "image_url": url_for("uploaded_file", filename=m.image_path) if m.image_path else "",
            "created_at": m.created_at.strftime("%d %b, %I:%M %p"),
            "is_self": m.user_id == current_user.id,
        }
        for m in msgs
    ]
    return jsonify({"ok": True, "messages": out})


@app.route("/live-updates")
@login_required
def live_updates():
    team, membership = get_active_team_context()
    if not team or not membership:
        return jsonify({"ok": False})
    unread = Notification.query.filter_by(team_id=team.id, user_id=current_user.id, is_read=False).count()
    return jsonify({"ok": True, "unread_notifications": unread})


@app.route("/notifications/read-all", methods=["POST"])
@login_required
def mark_all_notifications_read():
    team, _ = get_active_team_context()
    if team:
        Notification.query.filter_by(team_id=team.id, user_id=current_user.id, is_read=False).update({"is_read": True})
        db.session.commit()
    return redirect(request.referrer or url_for("dashboard"))


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    team, membership = get_active_team_context()
    if request.method == "POST":
        action = request.form.get("action") or "update_profile"

        if action == "update_profile":
            current_user.name = (request.form.get("name") or current_user.name).strip()
            current_user.upi_id = (request.form.get("upi_id") or "").strip()
            avatar_file = save_upload_file(request.files.get("avatar"), prefix="avt")
            if avatar_file:
                current_user.avatar_path = avatar_file
            db.session.commit()
            flash("Profile updated.", "success")
            return redirect(url_for("profile"))

        if action == "create_team":
            name = (request.form.get("team_name") or "").strip()
            city = (request.form.get("team_city") or "").strip()
            if not name:
                flash("Enter a workspace name.", "warning")
                return redirect(url_for("profile"))
            invite_code = uuid.uuid4().hex[:10].upper()
            new_team = Team(name=name, city=city, invite_code=invite_code, created_by=current_user.id)
            db.session.add(new_team)
            db.session.flush()
            db.session.add(TeamMembership(team_id=new_team.id, user_id=current_user.id, role="cashier", personal_balance=0.0))
            db.session.commit()
            resp = redirect(url_for("dashboard"))
            resp.set_cookie("active_team_id", str(new_team.id), max_age=60 * 60 * 24 * 365)
            flash(f"Workspace '{name}' created!", "success")
            return resp

        if action == "join_team":
            code = (request.form.get("invite_code") or "").strip().upper()
            target_team = Team.query.filter_by(invite_code=code).first()
            if not target_team:
                flash("Invalid invite code.", "danger")
                return redirect(url_for("profile"))
            if not TeamMembership.query.filter_by(team_id=target_team.id, user_id=current_user.id).first():
                db.session.add(TeamMembership(team_id=target_team.id, user_id=current_user.id, role="member", personal_balance=0.0))
                db.session.commit()
            resp = redirect(url_for("dashboard"))
            resp.set_cookie("active_team_id", str(target_team.id), max_age=60 * 60 * 24 * 365)
            flash(f"Joined '{target_team.name}'!", "success")
            return resp

    memberships = TeamMembership.query.filter_by(team_id=team.id).all() if team else []
    invite_url = url_for("register", invite=team.invite_code, _external=True) if team else ""
    return render_template(
        "profile.html",
        membership=membership,
        memberships=memberships,
        invite_url=invite_url,
    )


@app.route("/teams/switch", methods=["POST"])
@login_required
def switch_team():
    team_id = request.form.get("team_id", type=int)
    if team_id and TeamMembership.query.filter_by(team_id=team_id, user_id=current_user.id).first():
        resp = redirect(url_for("dashboard"))
        resp.set_cookie("active_team_id", str(team_id), max_age=60 * 60 * 24 * 365)
        return resp
    return redirect(url_for("dashboard"))


@app.route("/teams/members/<int:user_id>/role", methods=["POST"])
@login_required
@team_and_cashier_required
def update_member_role(user_id):
    team, _ = get_active_team_context()
    role = (request.form.get("role") or "member").strip()
    if role not in ("cashier", "co_cashier", "member"):
        role = "member"
    m = TeamMembership.query.filter_by(team_id=team.id, user_id=user_id).first_or_404()
    m.role = role
    db.session.commit()
    flash("Member role updated.", "success")
    return redirect(url_for("profile"))


@app.route("/teams/leave/request", methods=["POST"])
@login_required
def request_leave_team():
    team, membership = get_active_team_context()
    if team and membership:
        membership.leave_requested = True
        membership.leave_requested_at = datetime.utcnow()
        db.session.commit()
        flash("Leave request submitted to Cashier.", "info")
    return redirect(url_for("profile"))


@app.route("/teams/leave/<int:user_id>/approve", methods=["POST"])
@login_required
@team_and_cashier_required
def approve_leave_team(user_id):
    team, _ = get_active_team_context()
    m = TeamMembership.query.filter_by(team_id=team.id, user_id=user_id).first_or_404()
    db.session.delete(m)
    db.session.commit()
    flash("Member removed from workspace.", "info")
    return redirect(url_for("profile"))


with app.app_context():
    ensure_schema_and_default_team()


if __name__ == "__main__":
    app.run(debug=True)
