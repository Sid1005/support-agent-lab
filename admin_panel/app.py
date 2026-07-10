import os
import string
import random
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, flash, g
from pymongo import MongoClient

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-key-change-in-prod")

MONGODB_URI = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DB = os.environ.get("MONGODB_DB", "support_agent_lab")

AVAILABLE_LICENSES = ["Office 365", "Slack Pro", "GitHub Enterprise", "Jira", "Zoom Business"]
ROLES = ["Admin", "Engineer", "Member", "Viewer"]
STATUSES = ["active", "locked"]

_client: MongoClient | None = None


def _mongo_client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(MONGODB_URI)
    return _client


def get_db():
    if "db" not in g:
        g.db = _mongo_client()[MONGODB_DB]
    return g.db


@app.teardown_appcontext
def close_db(exception):
    g.pop("db", None)


def _next_id(db, counter_name: str) -> int:
    doc = db.counters.find_one_and_update(
        {"_id": counter_name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    return doc["seq"]


def init_db():
    db = _mongo_client()[MONGODB_DB]

    if db.users.count_documents({}) == 0:
        seed_users = [
            ("john@company.com", "John Doe", "Admin", "active", ["Office 365", "GitHub Enterprise", "Slack Pro"]),
            ("jane.smith@company.com", "Jane Smith", "Member", "active", ["Slack Pro"]),
            ("bob.wilson@company.com", "Bob Wilson", "Engineer", "active", ["Jira"]),
            ("alice.jones@company.com", "Alice Jones", "Viewer", "active", ["Slack Pro"]),
            ("mike.brown@company.com", "Mike Brown", "Member", "locked", ["Slack Pro"]),
            ("sarah.lee@company.com", "Sarah Lee", "Admin", "active", ["Office 365", "Zoom Business", "Slack Pro"]),
            ("tom.davis@company.com", "Tom Davis", "Viewer", "locked", ["Slack Pro"]),
            ("emily.chen@company.com", "Emily Chen", "Member", "active", ["Slack Pro"]),
        ]
        now = datetime.now().isoformat()
        for email, name, role, status, products in seed_users:
            user_id = _next_id(db, "user_id")
            licenses = []
            for product in products:
                licenses.append({"id": _next_id(db, "license_id"), "product": product, "assigned_at": now})
            db.users.insert_one({
                "id": user_id,
                "email": email,
                "name": name,
                "role": role,
                "status": status,
                "password_hash": "hashed_default_123",
                "created_at": now,
                "licenses": licenses,
            })


def generate_password(length=12):
    chars = string.ascii_letters + string.digits + "!@#$%"
    return "".join(random.choice(chars) for _ in range(length))


def mock_plain_password_from_hash(password_hash: str) -> str:
    """Demo only: passwords are stored as 'hashed_' + plaintext."""
    if not password_hash:
        return "—"
    prefix = "hashed_"
    if password_hash.startswith(prefix):
        return password_hash[len(prefix):]
    return password_hash


@app.route("/")
def dashboard():
    db = get_db()
    total = db.users.count_documents({})
    active = db.users.count_documents({"status": "active"})
    locked = db.users.count_documents({"status": "locked"})
    license_count = sum(len(u.get("licenses", [])) for u in db.users.find({}, {"licenses": 1}))
    breakdown = list(db.users.aggregate([
        {"$unwind": "$licenses"},
        {"$group": {"_id": "$licenses.product", "cnt": {"$sum": 1}}},
        {"$sort": {"cnt": -1}},
    ]))
    slack_pro_count = next((b["cnt"] for b in breakdown if b["_id"] == "Slack Pro"), 0)
    license_breakdown = [{"product": b["_id"], "cnt": b["cnt"]} for b in breakdown]
    return render_template(
        "dashboard.html",
        total=total, active=active, locked=locked,
        license_count=license_count,
        slack_pro_count=slack_pro_count,
        license_breakdown=license_breakdown,
    )


@app.route("/users")
def users_list():
    db = get_db()
    search = request.args.get("search", "").strip()
    query = {}
    if search:
        query = {"$or": [
            {"email": {"$regex": search, "$options": "i"}},
            {"name": {"$regex": search, "$options": "i"}},
        ]}
    users = list(db.users.find(query).sort("name", 1))
    licenses_by_user = {u["id"]: u.get("licenses", []) for u in users}
    return render_template(
        "users.html", users=users, search=search, licenses_by_user=licenses_by_user
    )


@app.route("/users/<int:user_id>")
def user_detail(user_id):
    db = get_db()
    user = db.users.find_one({"id": user_id})
    if not user:
        flash("User not found.", "error")
        return redirect(url_for("users_list"))
    licenses = user.get("licenses", [])
    assigned_products = [lic["product"] for lic in licenses]
    available = [p for p in AVAILABLE_LICENSES if p not in assigned_products]
    current_password_plain = mock_plain_password_from_hash(user["password_hash"])
    return render_template(
        "user_detail.html",
        user=user, licenses=licenses,
        available_licenses=available, roles=ROLES,
        current_password_plain=current_password_plain,
    )


MIN_PASSWORD_LENGTH = 8


@app.route("/users/<int:user_id>/reset-password", methods=["POST"])
def reset_password(user_id):
    db = get_db()
    user = db.users.find_one({"id": user_id}, {"id": 1})
    if not user:
        flash("User not found.", "error")
        return redirect(url_for("users_list"))

    new_password = (request.form.get("new_password") or "").strip()
    confirm = (request.form.get("confirm_password") or "").strip()

    if not new_password:
        flash("Password is required.", "error")
        return redirect(url_for("user_detail", user_id=user_id))
    if len(new_password) < MIN_PASSWORD_LENGTH:
        flash(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.", "error")
        return redirect(url_for("user_detail", user_id=user_id))
    if new_password != confirm:
        flash("Passwords do not match.", "error")
        return redirect(url_for("user_detail", user_id=user_id))

    db.users.update_one({"id": user_id}, {"$set": {"password_hash": f"hashed_{new_password}"}})
    flash("Password updated successfully.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/toggle-lock", methods=["POST"])
def toggle_lock(user_id):
    db = get_db()
    user = db.users.find_one({"id": user_id}, {"status": 1})
    new_status = "locked" if user["status"] == "active" else "active"
    db.users.update_one({"id": user_id}, {"$set": {"status": new_status}})
    action = "locked" if new_status == "locked" else "unlocked"
    flash(f"Account {action} successfully.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/update-role", methods=["POST"])
def update_role(user_id):
    db = get_db()
    new_role = request.form.get("role")
    if new_role in ROLES:
        db.users.update_one({"id": user_id}, {"$set": {"role": new_role}})
        flash(f"Role updated to {new_role}.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/assign-license", methods=["POST"])
def assign_license(user_id):
    db = get_db()
    product = request.form.get("product")
    if product in AVAILABLE_LICENSES:
        existing = db.users.find_one({"id": user_id, "licenses.product": product})
        if not existing:
            license_id = _next_id(db, "license_id")
            db.users.update_one(
                {"id": user_id},
                {"$push": {"licenses": {
                    "id": license_id, "product": product, "assigned_at": datetime.now().isoformat(),
                }}},
            )
            flash(f"License '{product}' assigned successfully.", "success")
        else:
            flash(f"User already has '{product}' license.", "warning")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/remove-license/<int:license_id>", methods=["POST"])
def remove_license(user_id, license_id):
    db = get_db()
    db.users.update_one({"id": user_id}, {"$pull": {"licenses": {"id": license_id}}})
    flash("License removed successfully.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/create", methods=["GET", "POST"])
def create_user():
    if request.method == "POST":
        db = get_db()
        email = request.form.get("email", "").strip()
        name = request.form.get("name", "").strip()
        role = request.form.get("role", "Member")

        if not email or not name:
            flash("Email and name are required.", "error")
            return render_template("create_user.html", roles=ROLES)

        if db.users.find_one({"email": email}):
            flash(f"User with email {email} already exists.", "error")
            return render_template("create_user.html", roles=ROLES)

        password = generate_password()
        db.users.insert_one({
            "id": _next_id(db, "user_id"),
            "email": email,
            "name": name,
            "role": role,
            "status": "active",
            "password_hash": f"hashed_{password}",
            "created_at": datetime.now().isoformat(),
            "licenses": [],
        })
        flash(f"User {name} ({email}) created successfully. Temporary password: {password}", "success")
        return redirect(url_for("users_list"))

    return render_template("create_user.html", roles=ROLES)


@app.route("/reset-db", methods=["POST"])
def reset_db():
    try:
        db = _mongo_client()[MONGODB_DB]
        db.users.delete_many({})
        db.counters.delete_many({})
        init_db()
        flash("Database reset to seed data successfully.", "success")
    except Exception as e:
        flash(f"Reset failed: {e}", "error")
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    init_db()
    app.run(debug=True, use_reloader=False, port=5001)
