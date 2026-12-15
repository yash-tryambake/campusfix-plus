from datetime import datetime, timedelta
from difflib import SequenceMatcher
from database import get_connection


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def calculate_sla_deadline(priority):
    # Configurable SLA rules: High = 4h, Medium = 24h, Low = 72h
    hours_map = {
        "High": 4,
        "Medium": 24,
        "Low": 72
    }
    hours = hours_map.get(priority, 24)
    deadline = datetime.now() + timedelta(hours=hours)
    return deadline.strftime("%Y-%m-%d %H:%M:%S")


def find_duplicate_complaint(conn, category_id, location_id, equipment_id, title):
    cursor = conn.cursor()
    cursor.execute("""
        SELECT * FROM complaints
        WHERE location_id = ?
          AND category_id = ?
          AND status NOT IN ('Closed', 'Resolved');
    """, (location_id, category_id))
    open_tickets = cursor.fetchall()

    for ticket in open_tickets:
        # Match if same specific equipment is already reported open at that room
        if equipment_id and ticket["equipment_id"] == equipment_id:
            return ticket

        # Or match if complaint titles are similar (50% or more word similarity)
        similarity = SequenceMatcher(
            None, title.lower().strip(), ticket["title"].lower().strip()
        ).ratio()
        if similarity >= 0.5:
            return ticket

    return None


def assign_best_technician(conn, category_id):
    cursor = conn.cursor()
    # Pick available technician in that category with the fewest active tasks
    cursor.execute("""
        SELECT t.tech_id, t.user_id, u.name
        FROM technicians t
        JOIN users u ON t.user_id = u.user_id
        WHERE t.specialty_category_id = ?
          AND t.is_available = 1
        ORDER BY t.active_workload ASC, t.tech_id ASC
        LIMIT 1;
    """, (category_id,))
    return cursor.fetchone()


def add_notification(conn, user_id, complaint_id, message):
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO notifications (user_id, complaint_id, message, created_at)
        VALUES (?, ?, ?, ?);
    """, (user_id, complaint_id, message, now_str()))


def submit_complaint(reporter_id, category_id, location_id, equipment_id,
                     title, description, priority, evidence_path=None):
    conn = get_connection()
    cursor = conn.cursor()
    current_time = now_str()

    # 1. Check for duplicate complaint first
    duplicate = find_duplicate_complaint(
        conn, category_id, location_id, equipment_id, title
    )
    if duplicate:
        new_count = duplicate["duplicate_count"] + 1
        cursor.execute("""
            UPDATE complaints
            SET duplicate_count = ?
            WHERE complaint_id = ?;
        """, (new_count, duplicate["complaint_id"]))

        cursor.execute("""
            INSERT INTO complaint_history
            (complaint_id, changed_by_id, old_status, new_status, remarks, changed_at)
            VALUES (?, ?, ?, ?, ?, ?);
        """, (
            duplicate["complaint_id"],
            reporter_id,
            duplicate["status"],
            duplicate["status"],
            f"Duplicate report merged (Total reports: {new_count}).",
            current_time
        ))

        add_notification(
            conn,
            reporter_id,
            duplicate["complaint_id"],
            f"Your issue matched existing ticket {duplicate['ticket_code']} and was linked to it."
        )
        conn.commit()
        conn.close()
        return {
            "status": "duplicate",
            "ticket_code": duplicate["ticket_code"],
            "message": f"Duplicate detected! Linked to existing ticket {duplicate['ticket_code']}."
        }

    # 2. Create a new complaint ticket
    cursor.execute("SELECT COALESCE(MAX(complaint_id), 0) + 1 FROM complaints;")
    next_id = cursor.fetchone()[0]
    ticket_code = f"CF-{1000 + next_id}"
    sla_deadline = calculate_sla_deadline(priority)

    # 3. Find least-loaded technician for this category
    tech = assign_best_technician(conn, category_id)
    assigned_tech_id = tech["tech_id"] if tech else None
    initial_status = "Assigned" if tech else "Submitted"

    cursor.execute("""
        INSERT INTO complaints (
            ticket_code, reporter_id, category_id, location_id, equipment_id,
            title, description, evidence_path, priority, status,
            assigned_tech_id, created_at, sla_deadline
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
    """, (
        ticket_code, reporter_id, category_id, location_id, equipment_id,
        title, description, evidence_path, priority, initial_status,
        assigned_tech_id, current_time, sla_deadline
    ))
    complaint_id = cursor.lastrowid

    # 4. Increase technician workload and notify both user and technician
    if tech:
        cursor.execute("""
            UPDATE technicians
            SET active_workload = active_workload + 1
            WHERE tech_id = ?;
        """, (assigned_tech_id,))

        add_notification(
            conn,
            tech["user_id"],
            complaint_id,
            f"New {priority}-priority task {ticket_code} assigned to you (Deadline: {sla_deadline})."
        )
        remark = f"Auto-assigned to {tech['name']} (SLA Deadline: {sla_deadline})."
    else:
        remark = "Complaint submitted; awaiting manual technician assignment."

    cursor.execute("""
        INSERT INTO complaint_history
        (complaint_id, changed_by_id, old_status, new_status, remarks, changed_at)
        VALUES (?, ?, ?, ?, ?, ?);
    """, (complaint_id, reporter_id, None, initial_status, remark, current_time))

    add_notification(
        conn,
        reporter_id,
        complaint_id,
        f"Complaint {ticket_code} submitted ({initial_status})."
    )

    conn.commit()
    conn.close()
    return {
        "status": "created",
        "ticket_code": ticket_code,
        "message": f"Complaint {ticket_code} created! {remark}"
    }


def update_complaint_status(complaint_id, changed_by_id, new_status, remarks="", proof_path=None):
    conn = get_connection()
    cursor = conn.cursor()
    current_time = now_str()

    cursor.execute("SELECT * FROM complaints WHERE complaint_id = ?;", (complaint_id,))
    complaint = cursor.fetchone()
    if not complaint:
        conn.close()
        return

    old_status = complaint["status"]

    # When technician marks repair done, send to reporter for verification
    if new_status == "Resolved":
        new_status = "Pending Verification"
        cursor.execute("""
            UPDATE complaints
            SET status = ?, resolved_at = ?
            WHERE complaint_id = ?;
        """, (new_status, current_time, complaint_id))

        add_notification(
            conn,
            complaint["reporter_id"],
            complaint_id,
            f"Technician marked {complaint['ticket_code']} as repaired. Please verify and close."
        )

    elif new_status == "Closed":
        cursor.execute("""
            UPDATE complaints
            SET status = 'Closed', closed_at = ?
            WHERE complaint_id = ?;
        """, (current_time, complaint_id))

        # Free up technician workload slot (PostgreSQL uses GREATEST instead of MAX)
        if complaint["assigned_tech_id"]:
            cursor.execute("""
                UPDATE technicians
                SET active_workload = GREATEST(active_workload - 1, 0)
                WHERE tech_id = ?;
            """, (complaint["assigned_tech_id"],))

    elif new_status == "Reopened":
        cursor.execute("""
            UPDATE complaints
            SET status = 'Reopened', resolved_at = NULL
            WHERE complaint_id = ?;
        """, (complaint_id,))

        if complaint["assigned_tech_id"]:
            cursor.execute(
                "SELECT user_id FROM technicians WHERE tech_id = ?;",
                (complaint["assigned_tech_id"],)
            )
            tech_user = cursor.fetchone()
            if tech_user:
                add_notification(
                    conn,
                    tech_user["user_id"],
                    complaint_id,
                    f"Complaint {complaint['ticket_code']} was reopened by the reporter."
                )

    else:
        cursor.execute("""
            UPDATE complaints
            SET status = ?
            WHERE complaint_id = ?;
        """, (new_status, complaint_id))

    cursor.execute("""
        INSERT INTO complaint_history
        (complaint_id, changed_by_id, old_status, new_status, remarks, proof_path, changed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?);
    """, (complaint_id, changed_by_id, old_status, new_status, remarks, proof_path, current_time))

    conn.commit()
    conn.close()


def save_feedback(complaint_id, reporter_id, rating, comments):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO feedback (complaint_id, reporter_id, rating, comments, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (complaint_id) DO UPDATE SET
            reporter_id = EXCLUDED.reporter_id,
            rating = EXCLUDED.rating,
            comments = EXCLUDED.comments,
            created_at = EXCLUDED.created_at;
    """, (complaint_id, reporter_id, rating, comments, now_str()))
    conn.commit()
    conn.close()


def check_and_run_escalations():
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now()
    current_time = now_str()

    # Escalation chain: Level 1 -> Maintenance In-Charge, Level 2 -> Department Head, Level 3 -> Admin
    role_chain = {
        1: "Maintenance In-Charge",
        2: "Department Head",
        3: "Admin"
    }

    cursor.execute("""
        SELECT * FROM complaints
        WHERE status NOT IN ('Closed', 'Resolved', 'Pending Verification');
    """)
    active_tickets = cursor.fetchall()

    escalated_count = 0
    for ticket in active_tickets:
        deadline = datetime.strptime(ticket["sla_deadline"], "%Y-%m-%d %H:%M:%S")
        current_level = ticket["escalation_level"]

        if now > deadline and current_level < 3:
            next_level = current_level + 1
            target_role = role_chain[next_level]
            reason = f"SLA deadline ({ticket['sla_deadline']}) missed at Level {current_level}."

            cursor.execute("""
                UPDATE complaints
                SET escalation_level = ?, status = 'Escalated'
                WHERE complaint_id = ?;
            """, (next_level, ticket["complaint_id"]))

            cursor.execute("""
                INSERT INTO escalation_records
                (complaint_id, from_level, to_level, escalated_to_role, reason, escalated_at)
                VALUES (?, ?, ?, ?, ?, ?);
            """, (
                ticket["complaint_id"], current_level, next_level,
                target_role, reason, current_time
            ))

            # Notify everyone in the escalated authority role
            cursor.execute("SELECT user_id FROM users WHERE role = ?;", (target_role,))
            for authority in cursor.fetchall():
                add_notification(
                    conn,
                    authority["user_id"],
                    ticket["complaint_id"],
                    f"ESCALATION (Level {next_level}): {ticket['ticket_code']} is overdue!"
                )
            escalated_count += 1

    conn.commit()
    conn.close()
    return escalated_count


def simulate_time_jump(hours=5):
    # Helper for live project demo: moves deadlines backward so SLA escalations trigger immediately
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT complaint_id, sla_deadline FROM complaints
        WHERE status NOT IN ('Closed', 'Resolved', 'Pending Verification');
    """)
    for row in cursor.fetchall():
        old_dt = datetime.strptime(row["sla_deadline"], "%Y-%m-%d %H:%M:%S")
        new_dt = (old_dt - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            "UPDATE complaints SET sla_deadline = ? WHERE complaint_id = ?;",
            (new_dt, row["complaint_id"])
        )
    conn.commit()
    conn.close()
    return check_and_run_escalations()