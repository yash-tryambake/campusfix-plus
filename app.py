import os
import requests
import csv
import io
from datetime import datetime
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, Response
)
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv
from database import get_connection, init_db
from engine import (
    submit_complaint,
    update_complaint_status,
    save_feedback,
    check_and_run_escalations,
    simulate_time_jump,
    now_str,
)

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "campusfix_plus_vit_pune_secret")

UPLOAD_FOLDER = os.path.join("static", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

# Make sure database exists when app starts
init_db()
if not os.path.exists("campusfix.db"):
    init_db()


SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY")
STORAGE_BUCKET = "complaint-images"


def save_uploaded_file(file_obj):
    if not file_obj or file_obj.filename == "":
        return None

    filename = f"{int(datetime.now().timestamp())}_{secure_filename(file_obj.filename)}"

    if SUPABASE_URL and SUPABASE_SERVICE_KEY:
        upload_url = f"{SUPABASE_URL}/storage/v1/object/{STORAGE_BUCKET}/{filename}"
        headers = {
            "apikey": SUPABASE_SERVICE_KEY,
            "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
            "Content-Type": file_obj.content_type or "application/octet-stream",
        }
        response = requests.post(upload_url, headers=headers, data=file_obj.read())
        if response.status_code in (200, 201):
            return f"{SUPABASE_URL}/storage/v1/object/public/{STORAGE_BUCKET}/{filename}"

    file_obj.seek(0)
    filepath = os.path.join(app.config["UPLOAD_FOLDER"], filename)
    file_obj.save(filepath)
    return f"uploads/{filename}"


def current_user():
    if "user_id" not in session:
        return None
    conn = get_connection()
    user = conn.execute(
        "SELECT * FROM users WHERE user_id = ?;", (session["user_id"],)
    ).fetchone()
    conn.close()
    return user


@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    conn = get_connection()
    demo_users = conn.execute(
        "SELECT user_id, name, email, role, department FROM users ORDER BY user_id;"
    ).fetchall()

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "").strip()
        user = conn.execute(
            "SELECT * FROM users WHERE LOWER(email) = ?;",
            (email,),
        ).fetchone()
        conn.close()

        valid_password = False
        if user:
            stored_pw = user["password"]
            if stored_pw.startswith(("scrypt:", "pbkdf2:")):
                valid_password = check_password_hash(stored_pw, password)
            else:
                valid_password = (stored_pw == password)

        if user and valid_password:
            session["user_id"] = user["user_id"]
            flash(f"Welcome, {user['name']} ({user['role']})!", "success")
            return redirect(url_for("dashboard"))
        else:
            flash("Invalid email or password.", "danger")
            return redirect(url_for("login"))

    conn.close()
    return render_template("login.html", demo_users=demo_users)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        role = request.form.get("role", "Student").strip()
        department = request.form.get("department", "IT").strip()
        password = request.form.get("password", "").strip()

        if role not in ("Student", "Teacher/Staff"):
            role = "Student"

        if len(password) < 4:
            flash("Password must be at least 4 characters long.", "danger")
            return redirect(url_for("register"))

        conn = get_connection()
        existing = conn.execute(
            "SELECT user_id FROM users WHERE LOWER(email) = ?;", (email,)
        ).fetchone()

        if existing:
            conn.close()
            flash("An account with this email already exists. Please sign in.", "danger")
            return redirect(url_for("login"))

        hashed_pw = generate_password_hash(password)
        conn.execute(
            """
            INSERT INTO users (name, email, password, role, department)
            VALUES (?, ?, ?, ?, ?);
            """,
            (name, email, hashed_pw, role, department),
        )
        conn.commit()
        conn.close()

        flash("Account created! You can now sign in with your email and password.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")

    conn.close()
    return render_template("login.html", demo_users=demo_users)


@app.route("/quick_login/<int:user_id>")
def quick_login(user_id):
    conn = get_connection()
    user = conn.execute(
        "SELECT * FROM users WHERE user_id = ?;", (user_id,)
    ).fetchone()
    conn.close()
    if user:
        session["user_id"] = user["user_id"]
        flash(f"Logged in as {user['name']} ({user['role']}).", "info")
    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out successfully.", "info")
    return redirect(url_for("login"))


@app.route("/dashboard")
def dashboard():
    user = current_user()
    if not user:
        return redirect(url_for("login"))

    # Run automatic SLA escalation check every time dashboard opens
    check_and_run_escalations()

    conn = get_connection()
    role = user["role"]

    # Fetch dropdown options for QR-free complaint intake
    categories = conn.execute("SELECT * FROM categories ORDER BY category_id;").fetchall()
    locations = conn.execute("SELECT * FROM locations ORDER BY building, room_number;").fetchall()
    equipment_list = conn.execute("""
        SELECT e.*, l.building, l.room_number
        FROM equipment e
        JOIN locations l ON e.location_id = l.location_id
        ORDER BY l.building, l.room_number;
    """).fetchall()

    # Fetch technicians list (for reassignment & workload display)
    technicians = conn.execute("""
        SELECT t.tech_id, u.name, c.name AS specialty, t.active_workload, t.is_available
        FROM technicians t
        JOIN users u ON t.user_id = u.user_id
        JOIN categories c ON t.specialty_category_id = c.category_id
        ORDER BY c.name, t.active_workload ASC;
    """).fetchall()

    # Base query for complaints with joined names
    base_query = """
        SELECT c.*,
               rep.name AS reporter_name,
               cat.name AS category_name,
               loc.building, loc.floor, loc.room_number, loc.department AS loc_department,
               eq.equipment_code, eq.equipment_type,
               tech_u.name AS technician_name
        FROM complaints c
        JOIN users rep ON c.reporter_id = rep.user_id
        JOIN categories cat ON c.category_id = cat.category_id
        JOIN locations loc ON c.location_id = loc.location_id
        LEFT JOIN equipment eq ON c.equipment_id = eq.equipment_id
        LEFT JOIN technicians t ON c.assigned_tech_id = t.tech_id
        LEFT JOIN users tech_u ON t.user_id = tech_u.user_id
    """

    if role in ("Student", "Teacher/Staff"):
        complaints = conn.execute(
            base_query + " WHERE c.reporter_id = ? ORDER BY c.complaint_id DESC;",
            (user["user_id"],),
        ).fetchall()
    elif role == "Technician":
        tech_row = conn.execute(
            "SELECT tech_id FROM technicians WHERE user_id = ?;", (user["user_id"],)
        ).fetchone()
        tech_id = tech_row["tech_id"] if tech_row else -1
        complaints = conn.execute(
            base_query + " WHERE c.assigned_tech_id = ? ORDER BY c.complaint_id DESC;",
            (tech_id,),
        ).fetchall()
    elif role == "Department Head":
        complaints = conn.execute(
            base_query + " WHERE loc.department = ? OR c.escalation_level >= 2 ORDER BY c.complaint_id DESC;",
            (user["department"],),
        ).fetchall()
    else:
        # Maintenance In-Charge & Admin see all college complaints
        complaints = conn.execute(
            base_query + " ORDER BY c.complaint_id DESC;"
        ).fetchall()

    # Notifications for logged-in user
    notifications = conn.execute("""
        SELECT * FROM notifications
        WHERE user_id = ?
        ORDER BY notification_id DESC LIMIT 8;
    """, (user["user_id"],)).fetchall()

    # Analytics summary (college-wide metrics)
    stats = conn.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN status NOT IN ('Closed', 'Resolved') THEN 1 ELSE 0 END) AS active,
            SUM(CASE WHEN status = 'Escalated' THEN 1 ELSE 0 END) AS escalated,
            SUM(CASE WHEN status = 'Pending Verification' THEN 1 ELSE 0 END) AS pending_verify,
            SUM(CASE WHEN status = 'Closed' THEN 1 ELSE 0 END) AS closed
        FROM complaints;
    """).fetchone()

    category_stats = conn.execute("""
        SELECT cat.name, COUNT(c.complaint_id) AS count
        FROM categories cat
        LEFT JOIN complaints c ON cat.category_id = c.category_id
        GROUP BY cat.category_id
        ORDER BY count DESC;
    """).fetchall()

    # Preventive maintenance flags: equipment reported 2 or more times
    repeat_equipment = conn.execute("""
        SELECT eq.equipment_code, eq.equipment_type, loc.building, loc.room_number,
               COUNT(c.complaint_id) AS fault_count
        FROM complaints c
        JOIN equipment eq ON c.equipment_id = eq.equipment_id
        JOIN locations loc ON eq.location_id = loc.location_id
        GROUP BY eq.equipment_id, eq.equipment_code, eq.equipment_type, loc.building, loc.room_number
        HAVING COUNT(c.complaint_id) >= 2
        ORDER BY fault_count DESC;
    """).fetchall()

    conn.close()
    return render_template(
        "dashboard.html",
        user=user,
        complaints=complaints,
        categories=categories,
        locations=locations,
        equipment_list=equipment_list,
        technicians=technicians,
        notifications=notifications,
        stats=stats,
        category_stats=category_stats,
        repeat_equipment=repeat_equipment,
    )


@app.route("/submit_complaint", methods=["POST"])
def create_complaint():
    user = current_user()
    if not user:
        return redirect(url_for("login"))

    category_id = int(request.form.get("category_id"))
    location_id = int(request.form.get("location_id"))
    eq_raw = request.form.get("equipment_id", "").strip()
    equipment_id = int(eq_raw) if eq_raw else None
    priority = request.form.get("priority", "Medium")
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    evidence_path = save_uploaded_file(request.files.get("evidence"))

    result = submit_complaint(
        reporter_id=user["user_id"],
        category_id=category_id,
        location_id=location_id,
        equipment_id=equipment_id,
        title=title,
        description=description,
        priority=priority,
        evidence_path=evidence_path,
    )

    flash(result["message"], "warning" if result["status"] == "duplicate" else "success")
    return redirect(url_for("dashboard"))


@app.route("/ticket/<int:complaint_id>")
def ticket_detail(complaint_id):
    user = current_user()
    if not user:
        return redirect(url_for("login"))

    conn = get_connection()
    ticket = conn.execute("""
        SELECT c.*,
               rep.name AS reporter_name, rep.email AS reporter_email,
               cat.name AS category_name,
               loc.building, loc.floor, loc.room_number,
               eq.equipment_code, eq.equipment_type,
               tech_u.name AS technician_name
        FROM complaints c
        JOIN users rep ON c.reporter_id = rep.user_id
        JOIN categories cat ON c.category_id = cat.category_id
        JOIN locations loc ON c.location_id = loc.location_id
        LEFT JOIN equipment eq ON c.equipment_id = eq.equipment_id
        LEFT JOIN technicians t ON c.assigned_tech_id = t.tech_id
        LEFT JOIN users tech_u ON t.user_id = tech_u.user_id
        WHERE c.complaint_id = ?;
    """, (complaint_id,)).fetchone()

    history = conn.execute("""
        SELECT h.*, u.name AS changed_by_name, u.role AS changed_by_role
        FROM complaint_history h
        JOIN users u ON h.changed_by_id = u.user_id
        WHERE h.complaint_id = ?
        ORDER BY h.history_id ASC;
    """, (complaint_id,)).fetchall()

    escalations = conn.execute("""
        SELECT * FROM escalation_records
        WHERE complaint_id = ?
        ORDER BY escalation_id ASC;
    """, (complaint_id,)).fetchall()

    feedback = conn.execute(
        "SELECT * FROM feedback WHERE complaint_id = ?;", (complaint_id,)
    ).fetchone()

    technicians = conn.execute("""
        SELECT t.tech_id, u.name, c.name AS specialty, t.active_workload
        FROM technicians t
        JOIN users u ON t.user_id = u.user_id
        JOIN categories c ON t.specialty_category_id = c.category_id;
    """).fetchall()

    conn.close()
    return render_template(
        "ticket_detail.html",
        user=user,
        ticket=ticket,
        history=history,
        escalations=escalations,
        feedback=feedback,
        technicians=technicians,
    )


@app.route("/ticket/<int:complaint_id>/update", methods=["POST"])
def update_ticket(complaint_id):
    user = current_user()
    if not user:
        return redirect(url_for("login"))

    new_status = request.form.get("new_status")
    remarks = request.form.get("remarks", "").strip()
    proof_path = save_uploaded_file(request.files.get("proof"))

    update_complaint_status(
        complaint_id=complaint_id,
        changed_by_id=user["user_id"],
        new_status=new_status,
        remarks=remarks,
        proof_path=proof_path,
    )
    flash(f"Ticket updated to '{new_status}'.", "success")
    return redirect(url_for("ticket_detail", complaint_id=complaint_id))


@app.route("/ticket/<int:complaint_id>/verify", methods=["POST"])
def verify_ticket(complaint_id):
    user = current_user()
    if not user:
        return redirect(url_for("login"))

    action = request.form.get("action")
    remarks = request.form.get("remarks", "").strip()

    if action == "confirm":
        rating = int(request.form.get("rating", 5))
        update_complaint_status(
            complaint_id=complaint_id,
            changed_by_id=user["user_id"],
            new_status="Closed",
            remarks=f"Verified fixed by reporter. {remarks}",
        )
        save_feedback(complaint_id, user["user_id"], rating, remarks)
        flash("Repair verified and complaint closed. Thank you for your feedback!", "success")
    elif action == "reopen":
        update_complaint_status(
            complaint_id=complaint_id,
            changed_by_id=user["user_id"],
            new_status="Reopened",
            remarks=f"Reopened by reporter: {remarks}",
        )
        flash("Complaint reopened and sent back to the technician.", "warning")

    return redirect(url_for("ticket_detail", complaint_id=complaint_id))


@app.route("/ticket/<int:complaint_id>/reassign", methods=["POST"])
def reassign_ticket(complaint_id):
    user = current_user()
    if not user or user["role"] not in ("Maintenance In-Charge", "Admin"):
        return redirect(url_for("login"))

    new_tech_id = int(request.form.get("tech_id"))
    conn = get_connection()
    ticket = conn.execute(
        "SELECT * FROM complaints WHERE complaint_id = ?;", (complaint_id,)
    ).fetchone()

    if ticket and ticket["assigned_tech_id"] != new_tech_id:
        if ticket["assigned_tech_id"]:
            conn.execute(
                "UPDATE technicians SET active_workload = GREATEST(active_workload - 1, 0) WHERE tech_id = ?;",
                (ticket["assigned_tech_id"],),
            )
        conn.execute(
            "UPDATE technicians SET active_workload = active_workload + 1 WHERE tech_id = ?;",
            (new_tech_id,),
        )
        conn.execute(
            "UPDATE complaints SET assigned_tech_id = ?, status = 'Assigned' WHERE complaint_id = ?;",
            (new_tech_id, complaint_id),
        )
        new_tech = conn.execute("""
            SELECT u.name FROM technicians t JOIN users u ON t.user_id = u.user_id WHERE t.tech_id = ?;
        """, (new_tech_id,)).fetchone()
        conn.execute("""
            INSERT INTO complaint_history (complaint_id, changed_by_id, old_status, new_status, remarks, changed_at)
            VALUES (?, ?, ?, 'Assigned', ?, ?);
        """, (
            complaint_id,
            user["user_id"],
            ticket["status"],
            f"Reassigned to {new_tech['name']} by {user['name']}.",
            now_str(),
        ))
        conn.commit()
        flash(f"Complaint reassigned to {new_tech['name']}.", "info")

    conn.close()
    return redirect(url_for("ticket_detail", complaint_id=complaint_id))


@app.route("/simulate_escalation")
def trigger_demo_escalation():
    user = current_user()
    if not user:
        return redirect(url_for("login"))
    count = simulate_time_jump(hours=5)
    flash(f"Demo Time Jump (+5 hours): {count} overdue complaint(s) escalated!", "warning")
    return redirect(url_for("dashboard"))


@app.route("/notifications/read")
def mark_notifications_read():
    user = current_user()
    if user:
        conn = get_connection()
        conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE user_id = ?;", (user["user_id"],)
        )
        conn.commit()
        conn.close()
    return redirect(url_for("dashboard"))


@app.route("/export_report")
def export_report():
    user = current_user()
    if not user:
        return redirect(url_for("login"))

    conn = get_connection()
    rows = conn.execute("""
        SELECT c.ticket_code, rep.name AS reporter, cat.name AS category,
               loc.building, loc.room_number, eq.equipment_type,
               c.title, c.priority, c.status, c.escalation_level,
               c.duplicate_count, c.created_at, c.sla_deadline
        FROM complaints c
        JOIN users rep ON c.reporter_id = rep.user_id
        JOIN categories cat ON c.category_id = cat.category_id
        JOIN locations loc ON c.location_id = loc.location_id
        LEFT JOIN equipment eq ON c.equipment_id = eq.equipment_id
        ORDER BY c.complaint_id DESC;
    """).fetchall()
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Ticket ID", "Reporter", "Category", "Building", "Room",
        "Equipment", "Issue Title", "Priority", "Status",
        "Escalation Level", "Duplicate Reports", "Created At", "SLA Deadline"
    ])
    for r in rows:
        writer.writerow(list(r))

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=campusfix_report.csv"},
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)