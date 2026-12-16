from datetime import datetime, date, timedelta
import os
import re
import uuid
import secrets
import hmac
from functools import wraps
from urllib.parse import urlsplit

from flask import Flask, render_template, request, redirect, url_for, flash, session, g, abort
from flask_sqlalchemy import SQLAlchemy
from markupsafe import Markup
from sqlalchemy import event
from sqlalchemy.engine import Engine, URL
from werkzeug.security import generate_password_hash, check_password_hash

backend = Flask(__name__)

# ---------------------------------------------------------------------------
# DATABASE CONFIG (Supports SQLite fallback + MySQL connection)
# ---------------------------------------------------------------------------
DB_USER = os.environ.get("DB_USER")
DB_PASSWORD = os.environ.get("DB_PASSWORD")
DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "3306")
DB_NAME = os.environ.get("DB_NAME", "dbms")

if os.environ.get("DATABASE_URL"):
    backend.config["SQLALCHEMY_DATABASE_URI"] = os.environ["DATABASE_URL"]
elif DB_USER and DB_PASSWORD:
    backend.config["SQLALCHEMY_DATABASE_URI"] = URL.create(
        "mysql+pymysql",
        username=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=int(DB_PORT),
        database=DB_NAME,
    )
else:
    # Keep local operational data in Flask's instance directory, not beside code.
    os.makedirs(backend.instance_path, exist_ok=True)
    db_path = os.path.join(backend.instance_path, "bloodline.db")
    backend.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"

backend.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
# The local secret is generated once and kept outside source control. Set
# BLOODLINE_SECRET_KEY explicitly when using multiple app workers/deployments.
backend.config["SECRET_KEY"] = os.environ.get("BLOODLINE_SECRET_KEY") or ""
if not backend.config["SECRET_KEY"]:
    os.makedirs(backend.instance_path, exist_ok=True)
    secret_path = os.path.join(backend.instance_path, "secret_key")
    if not os.path.exists(secret_path):
        with open(secret_path, "w", encoding="utf-8") as secret_file:
            secret_file.write(secrets.token_hex(32))
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
    with open(secret_path, encoding="utf-8") as secret_file:
        backend.config["SECRET_KEY"] = secret_file.read().strip()

backend.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)

db = SQLAlchemy(backend)
_tables_initialized = False

# ---------------------------------------------------------------------------
# DOMAIN CONSTANTS & VALIDATION HELPERS
# ---------------------------------------------------------------------------
BLOOD_GROUPS = ("A+", "A-", "B+", "B-", "O+", "O-", "AB+", "AB-")
GENDERS = ("male", "female", "other")
AVAILABILITIES = ("available", "unavailable")
URGENCIES = ("critical", "high", "normal")
REQUEST_STATUSES = ("pending", "in-progress", "fulfilled", "cancelled")
MIN_PASSWORD_LENGTH = 12

PHONE_RE = re.compile(r"^\d{10}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,50}$")
CUSTOM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def is_demo_mode():
    return os.environ.get("BLOODLINE_DEMO_DATA", "0") == "1"


def is_valid_phone(phone):
    return bool(PHONE_RE.fullmatch(phone))


def is_valid_email(email):
    return len(email) <= 100 and bool(EMAIL_RE.fullmatch(email))


def is_valid_username(username):
    return bool(USERNAME_RE.fullmatch(username))


def is_valid_custom_id(value):
    return bool(CUSTOM_ID_RE.fullmatch(value))


def parse_int_in_range(raw_value, min_value, max_value):
    try:
        parsed = int(str(raw_value).strip())
    except (TypeError, ValueError):
        return None
    if parsed < min_value or parsed > max_value:
        return None
    return parsed


def parse_iso_date(raw_value, allow_future=True):
    try:
        parsed = datetime.strptime(str(raw_value).strip(), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    if not allow_future and parsed > date.today():
        return None
    return parsed


def is_safe_local_url(target):
    if not target:
        return False
    parsed = urlsplit(target)
    return (
        target.startswith("/")
        and not target.startswith("//")
        and not parsed.scheme
        and not parsed.netloc
        and "\\" not in target
    )


def current_local_target():
    return request.full_path.rstrip("?") or "/"


def generate_custom_id(prefix="ID"):
    """Generates clean auto ID if user leaves ID input empty (e.g., ADM-8F12A)."""
    return f"{prefix}-{uuid.uuid4().hex[:5].upper()}"


def get_or_404(model, primary_key):
    record = db.session.get(model, primary_key)
    if record is None:
        abort(404)
    return record


# ---------------------------------------------------------------------------
# AUTHENTICATION & ACCESS CONTROL DECORATORS
# ---------------------------------------------------------------------------

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session or g.user is None:
            if not Admin.query.first():
                return redirect(url_for("setup"))
            flash("Please log in to access this section.", "error")
            return redirect(url_for("login", next=current_local_target()))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session or g.user is None:
            if not Admin.query.first():
                return redirect(url_for("setup"))
            flash("Please log in with Administrator credentials.", "error")
            return redirect(url_for("login", next=current_local_target()))
        if g.user.get("role") != "admin":
            flash("Access denied. Administrator privileges required.", "error")
            return redirect(url_for("home"))
        return f(*args, **kwargs)
    return decorated_function


@backend.before_request
def ensure_database_tables():
    global _tables_initialized
    if not _tables_initialized and not backend.config.get("TESTING"):
        db.create_all()
        if is_demo_mode():
            seed_demo_data()
        _tables_initialized = True


@backend.before_request
def load_logged_in_user():
    user_id = session.get("user_id")
    if user_id is None:
        g.user = None
        return

    role_hint = session.get("role")
    admin = db.session.get(Admin, user_id) if role_hint != "donor" else None
    if admin:
        g.user = {
            "id": admin.admin_id,
            "name": admin.name,
            "username": admin.username,
            "email": admin.email,
            "role": "admin",
        }
        return

    donor = db.session.get(Donor, user_id) if role_hint != "admin" else None
    if donor:
        g.user = {
            "id": donor.donor_id,
            "name": donor.name,
            "username": donor.phone_no,
            "email": donor.email,
            "role": "donor",
        }
        return

    # Fallback lookup in case session had user_id without role hint.
    admin = db.session.get(Admin, user_id)
    if admin:
        g.user = {
            "id": admin.admin_id,
            "name": admin.name,
            "username": admin.username,
            "email": admin.email,
            "role": "admin",
        }
        return
    donor = db.session.get(Donor, user_id)
    if donor:
        g.user = {
            "id": donor.donor_id,
            "name": donor.name,
            "username": donor.phone_no,
            "email": donor.email,
            "role": "donor",
        }
        return

    g.user = None
    for key in ("user_id", "username", "name", "role"):
        session.pop(key, None)


# Session-bound CSRF token for every state-changing form.
def csrf_field():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return Markup('<input type="hidden" name="_csrf_token" value="{}">').format(token)


backend.jinja_env.globals["csrf_field"] = csrf_field


@backend.before_request
def protect_state_changes():
    if request.method == "POST":
        expected = session.get("_csrf_token", "")
        provided = request.form.get("_csrf_token", "")
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            return "Invalid or missing form security token. Reload the page and try again.", 400


# ---------------------------------------------------------------------------
# MODELS
# ---------------------------------------------------------------------------

class Admin(db.Model):
    __tablename__ = "admin"

    admin_id = db.Column(db.String(20), primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    username = db.Column(db.String(50), unique=True, nullable=False)
    email = db.Column(db.String(100), nullable=True)
    password = db.Column(db.String(255), nullable=False)
    phone_no = db.Column(db.String(10), nullable=False)
    manages = db.Column(db.String(50), nullable=False, default="Blood Bank")
    handles = db.Column(db.String(50), nullable=False, default="Operations")

    donors = db.relationship("Donor", backref="admin", lazy=True)
    requests = db.relationship("BloodRequest", backref="admin", lazy=True)


class Donor(db.Model):
    __tablename__ = "donor"

    donor_id = db.Column(db.String(20), primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), nullable=True)
    age = db.Column(db.Integer, nullable=False)
    gender = db.Column(db.String(10), nullable=False)
    blood_group = db.Column(db.String(5), nullable=False)
    phone_no = db.Column(db.String(10), nullable=False)
    city = db.Column(db.String(50), nullable=False)
    last_donation_date = db.Column(db.Date, nullable=True)
    availability = db.Column(db.String(15), nullable=False, default="available")
    password = db.Column(db.String(255), nullable=True)

    admin_id = db.Column(db.String(20), db.ForeignKey("admin.admin_id"), nullable=False)

    donations = db.relationship("Donation", backref="donor", lazy=True)


class BloodRequest(db.Model):
    __tablename__ = "blood_request"

    request_id = db.Column(db.String(20), primary_key=True)
    patient_name = db.Column(db.String(100), nullable=False)
    blood_group = db.Column(db.String(5), nullable=False)
    units_required = db.Column(db.Integer, nullable=False)
    hospital_name = db.Column(db.String(100), nullable=False)
    city = db.Column(db.String(50), nullable=False)
    contact_no = db.Column(db.String(10), nullable=False)
    request_date = db.Column(db.Date, nullable=False)
    urgency = db.Column(db.String(15), nullable=False, default="normal")
    status = db.Column(db.String(20), nullable=False, default="pending")

    admin_id = db.Column(db.String(20), db.ForeignKey("admin.admin_id"), nullable=False)

    donations = db.relationship("Donation", backref="blood_request", lazy=True)


class Donation(db.Model):
    __tablename__ = "donation"

    donation_id = db.Column(db.String(20), primary_key=True)
    blood_group = db.Column(db.String(5), nullable=False)
    donation_date = db.Column(db.Date, nullable=False)
    units = db.Column(db.Integer, nullable=False)
    location = db.Column(db.String(100), nullable=False)
    notes = db.Column(db.Text, nullable=True)

    donor_id = db.Column(db.String(20), db.ForeignKey("donor.donor_id"), nullable=False)
    request_id = db.Column(db.String(20), db.ForeignKey("blood_request.request_id"), nullable=False)


# ---------------------------------------------------------------------------
# AUTHENTICATION ROUTES (SETUP / LOGIN / REGISTER / LOGOUT / PROFILE)
# ---------------------------------------------------------------------------

@backend.route("/setup", methods=["GET", "POST"])
def setup():
    if Admin.query.first():
        return redirect(url_for("login"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip() or None
        password = request.form.get("password", "")

        error = None
        if not name or len(name) > 100:
            error = "Enter a valid full name (up to 100 characters)."
        elif not is_valid_username(username):
            error = "Username must be 3 to 50 characters (letters, numbers, _, ., -)."
        elif not is_valid_phone(phone):
            error = "Phone number must be exactly 10 digits."
        elif email and not is_valid_email(email):
            error = "Enter a valid email address or leave it blank."
        elif len(password) < MIN_PASSWORD_LENGTH:
            error = f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."

        if error:
            flash(error, "error")
            return render_template("setup.html", form_data=request.form)

        admin = Admin(
            admin_id=generate_custom_id("ADM"),
            name=name,
            username=username,
            email=email,
            password=generate_password_hash(password),
            phone_no=phone,
            manages="Blood operations",
            handles="Donor and request coordination",
        )
        db.session.add(admin)
        db.session.commit()

        session.clear()
        session.permanent = True
        session["user_id"] = admin.admin_id
        session["username"] = admin.username
        session["name"] = admin.name
        session["role"] = "admin"
        flash("First administrator account created. Welcome to Bloodline Connect!", "success")
        return redirect(url_for("home"))

    return render_template("setup.html", form_data={})


@backend.route("/login", methods=["GET", "POST"])
def login():
    if not Admin.query.first():
        return redirect(url_for("setup"))

    if g.user is not None and request.method == "GET":
        return redirect(url_for("home"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        next_page = request.args.get("next", "") or request.form.get("next", "")

        if not username or not password:
            flash("Enter both username/phone number and password.", "error")
            return render_template("login.html", demo_mode=is_demo_mode(), username=username)

        # Check Admin users
        admin = Admin.query.filter_by(username=username).first()
        if admin and check_password_hash(admin.password, password):
            session.clear()
            session.permanent = True
            session["user_id"] = admin.admin_id
            session["username"] = admin.username
            session["name"] = admin.name
            session["role"] = "admin"
            flash(f"Welcome back, Administrator {admin.name}!", "success")
            if is_safe_local_url(next_page):
                return redirect(next_page)
            return redirect(url_for("home"))

        # Check Donor users
        donor = Donor.query.filter_by(phone_no=username).first()
        if donor and donor.password and check_password_hash(donor.password, password):
            session.clear()
            session.permanent = True
            session["user_id"] = donor.donor_id
            session["username"] = donor.phone_no
            session["name"] = donor.name
            session["role"] = "donor"
            flash(f"Welcome back, {donor.name}!", "success")
            if is_safe_local_url(next_page):
                return redirect(next_page)
            return redirect(url_for("home"))

        flash("Invalid username/phone number or password.", "error")
        return render_template("login.html", demo_mode=is_demo_mode(), username=username)

    return render_template("login.html", demo_mode=is_demo_mode(), username="")


@backend.route("/register", methods=["GET", "POST"])
def register():
    first_admin = Admin.query.first()
    if not first_admin:
        flash("An administrator must complete first-run setup before donor registration is available.", "error")
        return redirect(url_for("setup"))

    if request.method == "POST":
        role = request.form.get("role", "donor")
        if role == "admin":
            flash("Administrator accounts can only be created through first-run setup or by an existing administrator.", "error")
            return redirect(url_for("register"))

        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip() or None
        password = request.form.get("password", "")
        age = parse_int_in_range(request.form.get("age", ""), 18, 65)
        gender = request.form.get("gender", "").strip().lower()
        blood_group = request.form.get("bloodGroup", "").strip()
        city = request.form.get("city", "").strip()

        error = None
        if not name or len(name) > 100:
            error = "Enter a valid full name (up to 100 characters)."
        elif not is_valid_phone(phone):
            error = "Phone number must be exactly 10 digits."
        elif Donor.query.filter_by(phone_no=phone).first():
            error = "A donor account with this phone number already exists. Please sign in instead."
        elif email and not is_valid_email(email):
            error = "Enter a valid email address or leave it blank."
        elif len(password) < MIN_PASSWORD_LENGTH:
            error = f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."
        elif age is None:
            error = "Age must be a whole number between 18 and 65."
        elif gender not in GENDERS:
            error = "Select a valid gender."
        elif blood_group not in BLOOD_GROUPS:
            error = "Select a valid blood group."
        elif not city or len(city) > 50:
            error = "Enter your city (up to 50 characters)."

        if error:
            flash(error, "error")
            return render_template("register.html", form_data=request.form)

        donor_id = generate_custom_id("DNR")
        while db.session.get(Donor, donor_id):
            donor_id = generate_custom_id("DNR")

        new_donor = Donor(
            donor_id=donor_id,
            name=name,
            email=email,
            age=age,
            gender=gender,
            blood_group=blood_group,
            phone_no=phone,
            city=city,
            availability="available",
            password=generate_password_hash(password),
            admin_id=first_admin.admin_id,
        )
        db.session.add(new_donor)
        db.session.commit()

        session.clear()
        session.permanent = True
        session["user_id"] = new_donor.donor_id
        session["username"] = new_donor.phone_no
        session["name"] = new_donor.name
        session["role"] = "donor"

        flash("Donor profile created and logged in successfully!", "success")
        return redirect(url_for("home"))

    return render_template("register.html", form_data={})


@backend.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    user_id = g.user["id"]
    role = g.user["role"]

    if role == "admin":
        user_obj = get_or_404(Admin, user_id)
    else:
        user_obj = get_or_404(Donor, user_id)

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip() or None
        new_password = request.form.get("password", "")

        error = None
        if not name or len(name) > 100:
            error = "Enter a valid full name (up to 100 characters)."
        elif not is_valid_phone(phone):
            error = "Phone number must be exactly 10 digits."
        elif email and not is_valid_email(email):
            error = "Enter a valid email address or leave it blank."
        elif new_password and len(new_password) < MIN_PASSWORD_LENGTH:
            error = f"New password must be at least {MIN_PASSWORD_LENGTH} characters."

        if not error and role == "admin":
            manages = request.form.get("manages", "").strip()
            handles = request.form.get("handles", "").strip()
            if not manages or len(manages) > 50 or not handles or len(handles) > 50:
                error = "Operational scope fields (Manages / Handles) are required (up to 50 characters)."
        elif not error:
            city = request.form.get("city", "").strip()
            age = parse_int_in_range(request.form.get("age", ""), 18, 65)
            gender = request.form.get("gender", "").strip().lower()
            blood_group = request.form.get("bloodGroup", "").strip()
            availability = request.form.get("availability", "").strip().lower()

            duplicate_phone = Donor.query.filter(
                Donor.phone_no == phone, Donor.donor_id != user_obj.donor_id
            ).first()
            if duplicate_phone:
                error = "Another donor account already uses this phone number."
            elif not city or len(city) > 50:
                error = "City is required (up to 50 characters)."
            elif age is None:
                error = "Age must be a whole number between 18 and 65."
            elif gender not in GENDERS:
                error = "Select a valid gender."
            elif blood_group not in BLOOD_GROUPS:
                error = "Select a valid blood group."
            elif availability not in AVAILABILITIES:
                error = "Select a valid availability status."

        if error:
            flash(error, "error")
            return render_template("profile.html", user=user_obj, role=role)

        user_obj.name = name
        user_obj.phone_no = phone
        user_obj.email = email
        if new_password:
            user_obj.password = generate_password_hash(new_password)

        if role == "admin":
            user_obj.manages = manages
            user_obj.handles = handles
        else:
            user_obj.city = city
            user_obj.age = age
            user_obj.gender = gender
            user_obj.blood_group = blood_group
            user_obj.availability = availability
            session["username"] = user_obj.phone_no

        db.session.commit()
        session["name"] = user_obj.name
        flash("Your profile details have been updated successfully!", "success")
        return redirect(url_for("profile"))

    return render_template("profile.html", user=user_obj, role=role)


@backend.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have been logged out successfully.", "success")
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# HOME / DASHBOARD
# ---------------------------------------------------------------------------

@backend.route("/")
@login_required
def home():
    if g.user["role"] == "donor":
        donor = get_or_404(Donor, g.user["id"])
        my_donations = (
            Donation.query.filter_by(donor_id=donor.donor_id)
            .order_by(Donation.donation_date.desc())
            .all()
        )
        return render_template("home.html", donor=donor, my_donations=my_donations)

    stats = {
        "total_admins": Admin.query.count(),
        "total_donors": Donor.query.count(),
        "pending_requests": BloodRequest.query.filter(
            BloodRequest.status.in_(["pending", "in-progress"])
        ).count(),
        "fulfilled_donations": Donation.query.count(),
    }
    recent_requests = BloodRequest.query.order_by(BloodRequest.request_date.desc()).limit(5).all()
    return render_template("home.html", stats=stats, recent_requests=recent_requests)


# ---------------------------------------------------------------------------
# ADMIN ROUTES
# ---------------------------------------------------------------------------

@backend.route("/admin", methods=["GET", "POST"])
@admin_required
def admin_page():
    if request.method == "POST":
        raw_id = request.form.get("adminId", "").strip()
        admin_id = raw_id or generate_custom_id("ADM")
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip() or None
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        manages = request.form.get("manages", "donors").strip()
        handles = request.form.get("handles", "approvals").strip()

        error = None
        if not is_valid_custom_id(admin_id):
            error = "Admin ID must be 1 to 20 characters (letters, numbers, _, -)."
        elif db.session.get(Admin, admin_id):
            error = f"Admin ID '{admin_id}' already exists."
        elif not name or len(name) > 100:
            error = "Enter a valid full name (up to 100 characters)."
        elif not is_valid_username(username):
            error = "Username must be 3 to 50 characters (letters, numbers, _, ., -)."
        elif Admin.query.filter_by(username=username).first():
            error = f"Username '{username}' is already in use."
        elif email and not is_valid_email(email):
            error = "Enter a valid email address or leave it blank."
        elif not is_valid_phone(phone):
            error = "Phone number must be exactly 10 digits."
        elif len(password) < MIN_PASSWORD_LENGTH:
            error = f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."
        elif not manages or len(manages) > 50 or not handles or len(handles) > 50:
            error = "Area of responsibility and day-to-day tasks are required."

        if error:
            flash(error, "error")
            return render_template(
                "admin_form.html",
                suggested_id=raw_id or generate_custom_id("ADM"),
                form_data=request.form,
            )

        new_admin = Admin(
            admin_id=admin_id,
            name=name,
            username=username,
            email=email,
            password=generate_password_hash(password),
            phone_no=phone,
            manages=manages,
            handles=handles,
        )
        db.session.add(new_admin)
        db.session.commit()
        flash("New Admin account created successfully!", "success")
        return redirect(url_for("admin_list"))

    return render_template("admin_form.html", suggested_id=generate_custom_id("ADM"), form_data={})


@backend.route("/admin/list")
@admin_required
def admin_list():
    admins = Admin.query.order_by(Admin.name.asc()).all()
    return render_template("admin_list.html", admins=admins)


@backend.route("/admin/delete/<admin_id>", methods=["POST"])
@admin_required
def delete_admin(admin_id):
    if g.user["id"] == admin_id:
        flash("You cannot delete your own logged-in admin account.", "error")
        return redirect(url_for("admin_list"))

    admin = get_or_404(Admin, admin_id)
    if Admin.query.count() <= 1:
        flash("The last administrator account cannot be deleted.", "error")
        return redirect(url_for("admin_list"))
    if admin.donors or admin.requests:
        flash("This administrator still owns donor or request records. Transfer them before removal.", "error")
        return redirect(url_for("admin_list"))
    db.session.delete(admin)
    db.session.commit()
    flash(f"Admin {admin_id} deleted successfully.", "success")
    return redirect(url_for("admin_list"))


# ---------------------------------------------------------------------------
# DONOR ROUTES
# ---------------------------------------------------------------------------

@backend.route("/donor", methods=["GET", "POST"])
@admin_required
def donor_page():
    if request.method == "POST":
        admin = db.session.get(Admin, g.user["id"]) or Admin.query.first()
        if not admin:
            flash("Complete first-run administrator setup first.", "error")
            return redirect(url_for("setup"))

        raw_id = request.form.get("donorId", "").strip()
        donor_id = raw_id or generate_custom_id("DNR")
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip() or None
        age = parse_int_in_range(request.form.get("age", ""), 18, 65)
        gender = request.form.get("gender", "").strip().lower()
        blood_group = request.form.get("bloodGroup", "").strip()
        phone = request.form.get("phone", "").strip()
        city = request.form.get("city", "").strip()
        raw_last_donation = request.form.get("lastDonation", "").strip()
        last_donation = None
        availability = request.form.get("availability", "available").strip().lower()
        password = request.form.get("password", "")

        error = None
        if not is_valid_custom_id(donor_id):
            error = "Donor ID must be 1 to 20 characters (letters, numbers, _, -)."
        elif db.session.get(Donor, donor_id):
            error = f"Donor ID '{donor_id}' already exists."
        elif not name or len(name) > 100:
            error = "Enter a valid donor name (up to 100 characters)."
        elif email and not is_valid_email(email):
            error = "Enter a valid email address or leave it blank."
        elif age is None:
            error = "Age must be a whole number between 18 and 65."
        elif gender not in GENDERS:
            error = "Select a valid gender."
        elif blood_group not in BLOOD_GROUPS:
            error = "Select a valid blood group."
        elif not is_valid_phone(phone):
            error = "Phone number must be exactly 10 digits."
        elif Donor.query.filter_by(phone_no=phone).first():
            error = f"Phone number '{phone}' is already registered to another donor."
        elif not city or len(city) > 50:
            error = "City is required (up to 50 characters)."
        elif availability not in AVAILABILITIES:
            error = "Select a valid availability status."
        elif len(password) < MIN_PASSWORD_LENGTH:
            error = f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."
        elif raw_last_donation:
            last_donation = parse_iso_date(raw_last_donation, allow_future=False)
            if last_donation is None:
                error = "Last donation date must be a valid past or present date (YYYY-MM-DD)."

        if error:
            flash(error, "error")
            return render_template(
                "donor_form.html",
                suggested_id=raw_id or generate_custom_id("DNR"),
                donor=None,
                form_data=request.form,
            )

        new_donor = Donor(
            donor_id=donor_id,
            name=name,
            email=email,
            age=age,
            gender=gender,
            blood_group=blood_group,
            phone_no=phone,
            city=city,
            last_donation_date=last_donation,
            availability=availability,
            password=generate_password_hash(password),
            admin_id=admin.admin_id,
        )
        db.session.add(new_donor)
        db.session.commit()
        flash("Donor registered successfully!", "success")
        return redirect(url_for("donor_list"))

    return render_template("donor_form.html", suggested_id=generate_custom_id("DNR"), donor=None, form_data={})


@backend.route("/donor/edit/<donor_id>", methods=["GET", "POST"])
@admin_required
def edit_donor(donor_id):
    donor = get_or_404(Donor, donor_id)

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip() or None
        age = parse_int_in_range(request.form.get("age", ""), 18, 65)
        gender = request.form.get("gender", "").strip().lower()
        blood_group = request.form.get("bloodGroup", "").strip()
        phone = request.form.get("phone", "").strip()
        city = request.form.get("city", "").strip()
        raw_last_donation = request.form.get("lastDonation", "").strip()
        last_donation = None
        availability = request.form.get("availability", "").strip().lower()
        new_password = request.form.get("password", "")

        error = None
        if not name or len(name) > 100:
            error = "Enter a valid donor name (up to 100 characters)."
        elif email and not is_valid_email(email):
            error = "Enter a valid email address or leave it blank."
        elif age is None:
            error = "Age must be a whole number between 18 and 65."
        elif gender not in GENDERS:
            error = "Select a valid gender."
        elif blood_group not in BLOOD_GROUPS:
            error = "Select a valid blood group."
        elif not is_valid_phone(phone):
            error = "Phone number must be exactly 10 digits."
        elif Donor.query.filter(Donor.phone_no == phone, Donor.donor_id != donor.donor_id).first():
            error = f"Phone number '{phone}' is already registered to another donor."
        elif not city or len(city) > 50:
            error = "City is required (up to 50 characters)."
        elif availability not in AVAILABILITIES:
            error = "Select a valid availability status."
        elif new_password and len(new_password) < MIN_PASSWORD_LENGTH:
            error = f"New password must be at least {MIN_PASSWORD_LENGTH} characters."
        elif raw_last_donation:
            last_donation = parse_iso_date(raw_last_donation, allow_future=False)
            if last_donation is None:
                error = "Last donation date must be a valid past or present date (YYYY-MM-DD)."

        if error:
            flash(error, "error")
            return render_template("donor_form.html", suggested_id=donor.donor_id, donor=donor, form_data=request.form)

        donor.name = name
        donor.email = email
        donor.age = age
        donor.gender = gender
        donor.blood_group = blood_group
        donor.phone_no = phone
        donor.city = city
        donor.last_donation_date = last_donation
        donor.availability = availability
        if new_password:
            donor.password = generate_password_hash(new_password)

        db.session.commit()
        flash(f"Donor {donor.donor_id} updated successfully.", "success")
        return redirect(url_for("donor_list"))

    return render_template("donor_form.html", suggested_id=donor.donor_id, donor=donor, form_data={})


@backend.route("/donor/list")
@admin_required
def donor_list():
    query = Donor.query

    blood_group = request.args.get("blood_group", "").strip()
    city = request.args.get("city", "").strip()
    availability = request.args.get("availability", "").strip()
    search = request.args.get("search", "").strip()

    if blood_group:
        query = query.filter(Donor.blood_group == blood_group)
    if city:
        query = query.filter(Donor.city.ilike(f"%{city}%"))
    if availability:
        query = query.filter(Donor.availability == availability)
    if search:
        query = query.filter(
            (Donor.name.ilike(f"%{search}%"))
            | (Donor.donor_id.ilike(f"%{search}%"))
            | (Donor.phone_no.ilike(f"%{search}%"))
        )

    donors = query.order_by(Donor.name.asc()).all()
    return render_template("donor_list.html", donors=donors)


@backend.route("/donor/delete/<donor_id>", methods=["POST"])
@admin_required
def delete_donor(donor_id):
    donor = get_or_404(Donor, donor_id)
    if donor.donations:
        flash("This donor has donation history and cannot be deleted. Update availability to 'Unavailable' instead.", "error")
        return redirect(url_for("donor_list"))
    db.session.delete(donor)
    db.session.commit()
    flash(f"Donor {donor_id} removed.", "success")
    return redirect(url_for("donor_list"))


# ---------------------------------------------------------------------------
# BLOOD REQUEST ROUTES
# ---------------------------------------------------------------------------

@backend.route("/request", methods=["GET", "POST"])
@admin_required
def request_page():
    if request.method == "POST":
        admin = db.session.get(Admin, g.user["id"]) or Admin.query.first()
        if not admin:
            flash("Complete first-run administrator setup first.", "error")
            return redirect(url_for("setup"))

        raw_id = request.form.get("requestId", "").strip()
        request_id = raw_id or generate_custom_id("REQ")
        patient_name = request.form.get("patientName", "").strip()
        blood_group = request.form.get("bloodGroup", "").strip()
        units = parse_int_in_range(request.form.get("units", ""), 1, 20)
        hospital_name = request.form.get("hospitalName", "").strip()
        city = request.form.get("city", "").strip()
        contact_no = request.form.get("contactNo", "").strip()
        req_date = parse_iso_date(request.form.get("requestDate", ""), allow_future=True)
        urgency = request.form.get("urgency", "normal").strip().lower()

        error = None
        if not is_valid_custom_id(request_id):
            error = "Request ID must be 1 to 20 characters (letters, numbers, _, -)."
        elif db.session.get(BloodRequest, request_id):
            error = f"Request ID '{request_id}' already exists."
        elif not patient_name or len(patient_name) > 100:
            error = "Enter a valid patient name (up to 100 characters)."
        elif blood_group not in BLOOD_GROUPS:
            error = "Select a valid blood group."
        elif units is None:
            error = "Units required must be a whole number between 1 and 20."
        elif not hospital_name or len(hospital_name) > 100:
            error = "Enter a valid hospital name (up to 100 characters)."
        elif not city or len(city) > 50:
            error = "City is required (up to 50 characters)."
        elif not is_valid_phone(contact_no):
            error = "Contact number must be exactly 10 digits."
        elif req_date is None:
            error = "Enter a valid request date (YYYY-MM-DD)."
        elif urgency not in URGENCIES:
            error = "Select a valid urgency level."

        if error:
            flash(error, "error")
            return render_template(
                "request_form.html",
                suggested_id=raw_id or generate_custom_id("REQ"),
                today_date=date.today().strftime("%Y-%m-%d"),
                blood_req=None,
                form_data=request.form,
            )

        new_request = BloodRequest(
            request_id=request_id,
            patient_name=patient_name,
            blood_group=blood_group,
            units_required=units,
            hospital_name=hospital_name,
            city=city,
            contact_no=contact_no,
            request_date=req_date,
            urgency=urgency,
            status="pending",
            admin_id=admin.admin_id,
        )
        db.session.add(new_request)
        db.session.commit()
        flash("Blood request submitted successfully!", "success")
        return redirect(url_for("request_list"))

    return render_template(
        "request_form.html",
        suggested_id=generate_custom_id("REQ"),
        today_date=date.today().strftime("%Y-%m-%d"),
        blood_req=None,
        form_data={},
    )


@backend.route("/request/edit/<request_id>", methods=["GET", "POST"])
@admin_required
def edit_request(request_id):
    blood_req = get_or_404(BloodRequest, request_id)

    if request.method == "POST":
        patient_name = request.form.get("patientName", "").strip()
        blood_group = request.form.get("bloodGroup", "").strip()
        units = parse_int_in_range(request.form.get("units", ""), 1, 20)
        hospital_name = request.form.get("hospitalName", "").strip()
        city = request.form.get("city", "").strip()
        contact_no = request.form.get("contactNo", "").strip()
        req_date = parse_iso_date(request.form.get("requestDate", ""), allow_future=True)
        urgency = request.form.get("urgency", "").strip().lower()
        status = request.form.get("status", blood_req.status).strip().lower()

        error = None
        if not patient_name or len(patient_name) > 100:
            error = "Enter a valid patient name (up to 100 characters)."
        elif blood_group not in BLOOD_GROUPS:
            error = "Select a valid blood group."
        elif units is None:
            error = "Units required must be a whole number between 1 and 20."
        elif not hospital_name or len(hospital_name) > 100:
            error = "Enter a valid hospital name (up to 100 characters)."
        elif not city or len(city) > 50:
            error = "City is required (up to 50 characters)."
        elif not is_valid_phone(contact_no):
            error = "Contact number must be exactly 10 digits."
        elif req_date is None:
            error = "Enter a valid request date (YYYY-MM-DD)."
        elif urgency not in URGENCIES:
            error = "Select a valid urgency level."
        elif status not in REQUEST_STATUSES:
            error = "Select a valid request status."

        if error:
            flash(error, "error")
            return render_template(
                "request_form.html",
                suggested_id=blood_req.request_id,
                today_date=blood_req.request_date.strftime("%Y-%m-%d"),
                blood_req=blood_req,
                form_data=request.form,
            )

        blood_req.patient_name = patient_name
        blood_req.blood_group = blood_group
        blood_req.units_required = units
        blood_req.hospital_name = hospital_name
        blood_req.city = city
        blood_req.contact_no = contact_no
        blood_req.request_date = req_date
        blood_req.urgency = urgency
        blood_req.status = status

        db.session.commit()
        flash(f"Blood request {blood_req.request_id} updated successfully.", "success")
        return redirect(url_for("request_list"))

    return render_template(
        "request_form.html",
        suggested_id=blood_req.request_id,
        today_date=blood_req.request_date.strftime("%Y-%m-%d"),
        blood_req=blood_req,
        form_data={},
    )


@backend.route("/request/list")
@admin_required
def request_list():
    query = BloodRequest.query

    blood_group = request.args.get("blood_group", "").strip()
    status = request.args.get("status", "").strip()
    urgency = request.args.get("urgency", "").strip()
    search = request.args.get("search", "").strip()

    if blood_group:
        query = query.filter(BloodRequest.blood_group == blood_group)
    if status:
        query = query.filter(BloodRequest.status == status)
    if urgency:
        query = query.filter(BloodRequest.urgency == urgency)
    if search:
        query = query.filter(
            (BloodRequest.patient_name.ilike(f"%{search}%"))
            | (BloodRequest.hospital_name.ilike(f"%{search}%"))
            | (BloodRequest.request_id.ilike(f"%{search}%"))
        )

    requests_ = query.order_by(BloodRequest.request_date.desc()).all()
    return render_template("request_list.html", requests=requests_)


@backend.route("/request/status/<request_id>/<new_status>", methods=["POST"])
@admin_required
def update_request_status(request_id, new_status):
    req = get_or_404(BloodRequest, request_id)
    if new_status in REQUEST_STATUSES:
        req.status = new_status
        db.session.commit()
        flash(f"Blood Request {request_id} status updated to '{new_status}'.", "success")
    else:
        flash("Invalid status specified.", "error")
    return redirect(url_for("request_list"))


@backend.route("/request/delete/<request_id>", methods=["POST"])
@admin_required
def delete_request(request_id):
    req = get_or_404(BloodRequest, request_id)
    if req.donations:
        flash("This request has linked donation records and cannot be deleted.", "error")
        return redirect(url_for("request_list"))
    db.session.delete(req)
    db.session.commit()
    flash(f"Blood request {request_id} deleted.", "success")
    return redirect(url_for("request_list"))


# ---------------------------------------------------------------------------
# DONATION ROUTES
# ---------------------------------------------------------------------------

def _donation_form_choices():
    donors = Donor.query.filter_by(availability="available").order_by(Donor.name.asc()).all()
    if not donors:
        donors = Donor.query.order_by(Donor.name.asc()).all()
    requests_ = BloodRequest.query.filter(BloodRequest.status != "fulfilled").order_by(BloodRequest.request_date.desc()).all()
    if not requests_:
        requests_ = BloodRequest.query.order_by(BloodRequest.request_date.desc()).all()
    return donors, requests_


@backend.route("/donation", methods=["GET", "POST"])
@admin_required
def donation_page():
    if request.method == "POST":
        donor_id = request.form.get("donorId", "").strip()
        request_id = request.form.get("requestId", "").strip()
        raw_id = request.form.get("donationId", "").strip()
        donation_id = raw_id or generate_custom_id("DON")
        blood_group = request.form.get("bloodGroup", "").strip()
        don_date = parse_iso_date(request.form.get("donationDate", ""), allow_future=False)
        units = parse_int_in_range(request.form.get("units", ""), 1, 5)
        location = request.form.get("location", "").strip()
        notes = request.form.get("notes", "").strip()

        donor = db.session.get(Donor, donor_id) if donor_id else None
        blood_req = db.session.get(BloodRequest, request_id) if request_id else None

        error = None
        if not is_valid_custom_id(donation_id):
            error = "Donation ID must be 1 to 20 characters (letters, numbers, _, -)."
        elif db.session.get(Donation, donation_id):
            error = f"Donation ID '{donation_id}' already exists."
        elif donor is None:
            error = f"Donor ID '{donor_id}' does not exist."
        elif blood_req is None:
            error = f"Request ID '{request_id}' does not exist."
        elif blood_group not in BLOOD_GROUPS:
            error = "Select a valid blood group."
        elif blood_group != donor.blood_group:
            error = f"Blood group ({blood_group}) must match donor {donor.name}'s registered blood group ({donor.blood_group})."
        elif don_date is None:
            error = "Donation date must be a valid past or present date (YYYY-MM-DD)."
        elif units is None:
            error = "Units donated must be a whole number between 1 and 5."
        elif not location or len(location) > 100:
            error = "Location / blood bank name is required (up to 100 characters)."

        if error:
            flash(error, "error")
            donors, requests_ = _donation_form_choices()
            return render_template(
                "donation_form.html",
                donors=donors,
                requests=requests_,
                suggested_id=raw_id or generate_custom_id("DON"),
                today_date=date.today().strftime("%Y-%m-%d"),
                form_data=request.form,
            )

        new_donation = Donation(
            donation_id=donation_id,
            blood_group=blood_group,
            donation_date=don_date,
            units=units,
            location=location,
            notes=notes,
            donor_id=donor_id,
            request_id=request_id,
        )
        db.session.add(new_donation)

        if donor.last_donation_date is None or don_date > donor.last_donation_date:
            donor.last_donation_date = don_date

        # Donation history is not evidence that a unit is tested or releasable.
        # Request fulfillment remains an explicit, separately verified staff action.
        db.session.commit()
        flash("Donation history recorded. This does not update blood stock or fulfil a hospital request.", "success")
        return redirect(url_for("donation_list"))

    donors, requests_ = _donation_form_choices()
    return render_template(
        "donation_form.html",
        donors=donors,
        requests=requests_,
        suggested_id=generate_custom_id("DON"),
        today_date=date.today().strftime("%Y-%m-%d"),
        form_data={},
    )


@backend.route("/donation/list")
@admin_required
def donation_list():
    query = Donation.query

    blood_group = request.args.get("blood_group", "").strip()
    search = request.args.get("search", "").strip()

    if blood_group:
        query = query.filter(Donation.blood_group == blood_group)
    if search:
        query = query.filter(
            (Donation.donation_id.ilike(f"%{search}%"))
            | (Donation.donor_id.ilike(f"%{search}%"))
            | (Donation.request_id.ilike(f"%{search}%"))
            | (Donation.location.ilike(f"%{search}%"))
        )

    donations = query.order_by(Donation.donation_date.desc()).all()
    return render_template("donation_list.html", donations=donations)


@backend.route("/donation/delete/<donation_id>", methods=["POST"])
@admin_required
def delete_donation(donation_id):
    don = get_or_404(Donation, donation_id)
    donor = db.session.get(Donor, don.donor_id)
    deleted_date = don.donation_date

    db.session.delete(don)
    db.session.flush()

    if donor and donor.last_donation_date == deleted_date:
        latest_remaining = (
            db.session.query(db.func.max(Donation.donation_date))
            .filter(Donation.donor_id == donor.donor_id)
            .scalar()
        )
        donor.last_donation_date = latest_remaining

    db.session.commit()
    flash(f"Donation record {donation_id} deleted.", "success")
    return redirect(url_for("donation_list"))


# ---------------------------------------------------------------------------
# ERROR HANDLERS
# ---------------------------------------------------------------------------

@backend.errorhandler(404)
def handle_not_found(err):
    return render_template(
        "error.html",
        code=404,
        title="Page Not Found",
        message="The page or record you requested could not be found.",
    ), 404


@backend.errorhandler(500)
def handle_server_error(err):
    db.session.rollback()
    return render_template(
        "error.html",
        code=500,
        title="Unexpected Error",
        message="An unexpected error occurred while processing your request. Please try again.",
    ), 500


# ---------------------------------------------------------------------------
# OPTIONAL DEMO DATA SEEDING (Opt-in only via BLOODLINE_DEMO_DATA=1)
# ---------------------------------------------------------------------------

def seed_demo_data():
    if Admin.query.count() == 0:
        demo_admin1 = Admin(
            admin_id="ADM-1001",
            name="Dr. Palak Sharma",
            username="admin",
            email="palak@bloodline.org",
            password=generate_password_hash("admin123"),
            phone_no="9876543210",
            manages="Blood Banks",
            handles="System Admin",
        )
        demo_admin2 = Admin(
            admin_id="ADM-1002",
            name="Dr. Ramesh Verma",
            username="ramesh_adm",
            email="ramesh@bloodline.org",
            password=generate_password_hash("ramesh123456"),
            phone_no="9876500001",
            manages="hospitals",
            handles="approvals",
        )
        db.session.add_all([demo_admin1, demo_admin2])
        db.session.commit()

        donors = [
            Donor(
                donor_id="DNR-2001",
                name="Aarav Mehta",
                email="aarav.mehta@example.com",
                age=26,
                gender="male",
                blood_group="O+",
                phone_no="9812345678",
                city="Pune",
                last_donation_date=date(2026, 9, 11),
                availability="available",
                password=generate_password_hash("donor123"),
                admin_id=demo_admin1.admin_id,
            ),
            Donor(
                donor_id="DNR-2002",
                name="Ananya Roy",
                email="ananya.roy@example.com",
                age=24,
                gender="female",
                blood_group="AB-",
                phone_no="9765432109",
                city="Mumbai",
                last_donation_date=date(2026, 8, 15),
                availability="available",
                password=generate_password_hash("donor123"),
                admin_id=demo_admin1.admin_id,
            ),
            Donor(
                donor_id="DNR-2003",
                name="Kabir Deshmukh",
                email="kabir.d@example.com",
                age=31,
                gender="male",
                blood_group="A+",
                phone_no="9823456789",
                city="Pune",
                last_donation_date=date(2026, 7, 22),
                availability="available",
                password=generate_password_hash("donor123"),
                admin_id=demo_admin1.admin_id,
            ),
            Donor(
                donor_id="DNR-2004",
                name="Sneha Kulkarni",
                email="sneha.k@example.com",
                age=28,
                gender="female",
                blood_group="B+",
                phone_no="9834567890",
                city="Nashik",
                last_donation_date=date(2026, 10, 4),
                availability="unavailable",
                password=generate_password_hash("donor123"),
                admin_id=demo_admin1.admin_id,
            ),
            Donor(
                donor_id="DNR-2005",
                name="Vikram Joshi",
                email="vikram.j@example.com",
                age=34,
                gender="male",
                blood_group="O-",
                phone_no="9845678901",
                city="Mumbai",
                last_donation_date=None,
                availability="available",
                password=generate_password_hash("donor123"),
                admin_id=demo_admin1.admin_id,
            ),
            Donor(
                donor_id="DNR-2006",
                name="Meera Nair",
                email="meera.nair@example.com",
                age=22,
                gender="female",
                blood_group="A-",
                phone_no="9856789012",
                city="Pune",
                last_donation_date=None,
                availability="available",
                password=generate_password_hash("donor123"),
                admin_id=demo_admin1.admin_id,
            ),
        ]
        db.session.add_all(donors)

        requests_list = [
            BloodRequest(
                request_id="REQ-3001",
                patient_name="Rohan Gupta",
                blood_group="O+",
                units_required=2,
                hospital_name="Sahyadri Specialty Hospital",
                city="Pune",
                contact_no="9543210987",
                request_date=date(2026, 12, 10),
                urgency="critical",
                status="pending",
                admin_id=demo_admin1.admin_id,
            ),
            BloodRequest(
                request_id="REQ-3002",
                patient_name="Kavita Patil",
                blood_group="A+",
                units_required=3,
                hospital_name="Ruby Hall Clinic",
                city="Pune",
                contact_no="9543210988",
                request_date=date(2026, 12, 11),
                urgency="high",
                status="in-progress",
                admin_id=demo_admin1.admin_id,
            ),
            BloodRequest(
                request_id="REQ-3003",
                patient_name="Siddharth Nair",
                blood_group="AB-",
                units_required=1,
                hospital_name="Kokilaben Dhirubhai Ambani Hospital",
                city="Mumbai",
                contact_no="9543210989",
                request_date=date(2026, 12, 8),
                urgency="normal",
                status="fulfilled",
                admin_id=demo_admin1.admin_id,
            ),
            BloodRequest(
                request_id="REQ-3004",
                patient_name="Neha Bansal",
                blood_group="O-",
                units_required=2,
                hospital_name="Lilavati Hospital",
                city="Mumbai",
                contact_no="9543210990",
                request_date=date(2026, 12, 12),
                urgency="critical",
                status="pending",
                admin_id=demo_admin1.admin_id,
            ),
            BloodRequest(
                request_id="REQ-3005",
                patient_name="Arjun Rao",
                blood_group="B+",
                units_required=1,
                hospital_name="Apollo Hospital",
                city="Nashik",
                contact_no="9543210991",
                request_date=date(2026, 12, 5),
                urgency="normal",
                status="cancelled",
                admin_id=demo_admin1.admin_id,
            ),
        ]
        db.session.add_all(requests_list)
        db.session.commit()

        donations = [
            Donation(
                donation_id="DON-4001",
                blood_group="O+",
                donation_date=date(2026, 9, 11),
                units=1,
                location="Sahyadri Blood Bank, Pune",
                notes="Routine blood donation drive.",
                donor_id="DNR-2001",
                request_id="REQ-3001",
            ),
            Donation(
                donation_id="DON-4002",
                blood_group="O+",
                donation_date=date(2026, 5, 12),
                units=1,
                location="Deenanath Mangeshkar Blood Bank, Pune",
                notes="Voluntary repeat donor visit.",
                donor_id="DNR-2001",
                request_id="REQ-3001",
            ),
            Donation(
                donation_id="DON-4003",
                blood_group="AB-",
                donation_date=date(2026, 8, 15),
                units=1,
                location="Kokilaben Blood Centre, Mumbai",
                notes="Scheduled apheresis/whole blood collection.",
                donor_id="DNR-2002",
                request_id="REQ-3003",
            ),
            Donation(
                donation_id="DON-4004",
                blood_group="A+",
                donation_date=date(2026, 7, 22),
                units=1,
                location="Ruby Hall Blood Bank, Pune",
                notes="Verified donor ID and hemoglobin check.",
                donor_id="DNR-2003",
                request_id="REQ-3002",
            ),
        ]
        db.session.add_all(donations)
        db.session.commit()


# ---------------------------------------------------------------------------
# ENTRY POINT
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    with backend.app_context():
        db.create_all()
        if is_demo_mode():
            seed_demo_data()
        _tables_initialized = True

    host = os.environ.get("BLOODLINE_HOST", "127.0.0.1")
    port = int(os.environ.get("BLOODLINE_PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    print(f"Bloodline Connect server running on http://{host}:{port}")
    backend.run(host=host, port=port, debug=debug)
