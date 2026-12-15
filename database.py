import os
import re
import psycopg2
from psycopg2.extras import DictCursor
from dotenv import load_dotenv

# Load secret DATABASE_URL from your .env file
load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

# Maps each table to its primary key so cursor.lastrowid works with PostgreSQL
TABLE_PK_MAP = {
    "users": "user_id",
    "categories": "category_id",
    "technicians": "tech_id",
    "locations": "location_id",
    "equipment": "equipment_id",
    "complaints": "complaint_id",
    "escalation_records": "escalation_id",
    "notifications": "notification_id",
    "complaint_history": "history_id",
    "feedback": "feedback_id",
}


def _convert_placeholders(sql):
    """Safely converts SQLite '?' placeholders to PostgreSQL '%s' outside quotes."""
    result = []
    in_single_quote = False
    for char in sql:
        if char == "'":
            in_single_quote = not in_single_quote
            result.append(char)
        elif char == "?" and not in_single_quote:
            result.append("%s")
        else:
            result.append(char)
    return "".join(result)


class PostgresCursorWrapper:
    """Makes psycopg2 cursor behave like sqlite3 cursor (supports '?' and lastrowid)."""

    def __init__(self, cursor):
        self._cursor = cursor
        self.lastrowid = None

    def execute(self, sql, params=None):
        converted_sql = _convert_placeholders(sql)
        insert_match = re.match(
            r"^\s*INSERT\s+INTO\s+([a-zA-Z_][a-zA-Z0-9_]*)",
            converted_sql,
            re.IGNORECASE,
        )
        if insert_match and "RETURNING" not in converted_sql.upper():
            table_name = insert_match.group(1).lower()
            pk_col = TABLE_PK_MAP.get(table_name)
            if pk_col:
                converted_sql = (
                    converted_sql.rstrip().rstrip(";") + f" RETURNING {pk_col};"
                )
                self._cursor.execute(converted_sql, params)
                row = self._cursor.fetchone()
                self.lastrowid = row[0] if row else None
                return self

        self.lastrowid = None
        self._cursor.execute(converted_sql, params)
        return self

    def executemany(self, sql, seq_of_params):
        converted_sql = _convert_placeholders(sql)
        self._cursor.executemany(converted_sql, seq_of_params)
        return self

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class PostgresConnectionWrapper:
    """Makes psycopg2 connection behave like sqlite3 connection (supports conn.execute)."""

    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return PostgresCursorWrapper(self._conn.cursor(cursor_factory=DictCursor))

    def execute(self, sql, params=None):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_connection():
    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is missing! Make sure your .env file is saved in the project folder."
        )
    raw_conn = psycopg2.connect(DATABASE_URL)
    return PostgresConnectionWrapper(raw_conn)


def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    # 1. User Entity (6 Roles)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN (
            'Student', 'Teacher/Staff', 'Technician',
            'Maintenance In-Charge', 'Department Head', 'Admin'
        )),
        department TEXT NOT NULL
    );
    """)

    # 2. Category Entity (7 Categories)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS categories (
        category_id SERIAL PRIMARY KEY,
        name TEXT UNIQUE NOT NULL,
        default_priority TEXT NOT NULL CHECK(default_priority IN ('High', 'Medium', 'Low'))
    );
    """)

    # 3. Technician Entity (Skill mapping + active workload counter)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS technicians (
        tech_id SERIAL PRIMARY KEY,
        user_id INTEGER UNIQUE NOT NULL,
        specialty_category_id INTEGER NOT NULL,
        active_workload INTEGER DEFAULT 0,
        is_available INTEGER DEFAULT 1,
        FOREIGN KEY (user_id) REFERENCES users(user_id),
        FOREIGN KEY (specialty_category_id) REFERENCES categories(category_id)
    );
    """)

    # 4. Location Entity (QR-free structured campus locations)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS locations (
        location_id SERIAL PRIMARY KEY,
        building TEXT NOT NULL,
        floor TEXT NOT NULL,
        room_number TEXT NOT NULL,
        department TEXT NOT NULL
    );
    """)

    # 5. Equipment Entity (Linked to a location)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS equipment (
        equipment_id SERIAL PRIMARY KEY,
        equipment_code TEXT UNIQUE NOT NULL,
        equipment_type TEXT NOT NULL,
        location_id INTEGER NOT NULL,
        FOREIGN KEY (location_id) REFERENCES locations(location_id)
    );
    """)

    # 6. Complaint Entity (9 Statuses, SLA deadline, duplicate linking)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS complaints (
        complaint_id SERIAL PRIMARY KEY,
        ticket_code TEXT UNIQUE NOT NULL,
        reporter_id INTEGER NOT NULL,
        category_id INTEGER NOT NULL,
        location_id INTEGER NOT NULL,
        equipment_id INTEGER,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        evidence_path TEXT,
        priority TEXT NOT NULL CHECK(priority IN ('High', 'Medium', 'Low')),
        status TEXT NOT NULL DEFAULT 'Submitted' CHECK(status IN (
            'Submitted', 'Assigned', 'In Progress',
            'Pending Material/Approval', 'Pending Verification',
            'Resolved', 'Closed', 'Reopened', 'Escalated'
        )),
        assigned_tech_id INTEGER,
        parent_complaint_id INTEGER,
        duplicate_count INTEGER DEFAULT 1,
        escalation_level INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        sla_deadline TEXT NOT NULL,
        resolved_at TEXT,
        closed_at TEXT,
        FOREIGN KEY (reporter_id) REFERENCES users(user_id),
        FOREIGN KEY (category_id) REFERENCES categories(category_id),
        FOREIGN KEY (location_id) REFERENCES locations(location_id),
        FOREIGN KEY (equipment_id) REFERENCES equipment(equipment_id),
        FOREIGN KEY (assigned_tech_id) REFERENCES technicians(tech_id),
        FOREIGN KEY (parent_complaint_id) REFERENCES complaints(complaint_id)
    );
    """)

    # 7. Escalation Record Entity
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS escalation_records (
        escalation_id SERIAL PRIMARY KEY,
        complaint_id INTEGER NOT NULL,
        from_level INTEGER NOT NULL,
        to_level INTEGER NOT NULL,
        escalated_to_role TEXT NOT NULL,
        reason TEXT NOT NULL,
        escalated_at TEXT NOT NULL,
        FOREIGN KEY (complaint_id) REFERENCES complaints(complaint_id)
    );
    """)

    # 8. Notification Entity
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS notifications (
        notification_id SERIAL PRIMARY KEY,
        user_id INTEGER NOT NULL,
        complaint_id INTEGER,
        message TEXT NOT NULL,
        is_read INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(user_id),
        FOREIGN KEY (complaint_id) REFERENCES complaints(complaint_id)
    );
    """)

    # 9. Complaint History Entity (Audit trail & preventive maintenance log)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS complaint_history (
        history_id SERIAL PRIMARY KEY,
        complaint_id INTEGER NOT NULL,
        changed_by_id INTEGER NOT NULL,
        old_status TEXT,
        new_status TEXT NOT NULL,
        remarks TEXT,
        proof_path TEXT,
        changed_at TEXT NOT NULL,
        FOREIGN KEY (complaint_id) REFERENCES complaints(complaint_id),
        FOREIGN KEY (changed_by_id) REFERENCES users(user_id)
    );
    """)

    # 10. Feedback Entity (Post-verification rating & comments)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS feedback (
        feedback_id SERIAL PRIMARY KEY,
        complaint_id INTEGER UNIQUE NOT NULL,
        reporter_id INTEGER NOT NULL,
        rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
        comments TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (complaint_id) REFERENCES complaints(complaint_id),
        FOREIGN KEY (reporter_id) REFERENCES users(user_id)
    );
    """)

    conn.commit()
    seed_initial_data(conn)
    conn.close()
    print("Cloud database initialized successfully on Supabase!")


def seed_initial_data(conn):
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) FROM categories;")
    if cursor.fetchone()[0] > 0:
        return

    # Seed 7 Categories
    categories = [
        ("Electrical", "High"),
        ("Plumbing", "High"),
        ("IT/Lab", "Medium"),
        ("Civil/Furniture", "Low"),
        ("Housekeeping", "Low"),
        ("Network", "Medium"),
        ("Others", "Medium"),
    ]
    cursor.executemany(
        "INSERT INTO categories (name, default_priority) VALUES (?, ?);",
        categories,
    )

    # Seed Users across all 6 Roles
    users = [
        ("Yash Tryambake", "student@vit.edu", "1234", "Student", "IT"),
        ("Prof. A. Garande", "teacher@vit.edu", "1234", "Teacher/Staff", "IT"),
        ("Ramesh (Plumber 1)", "plumber1@vit.edu", "1234", "Technician", "Maintenance"),
        ("Suresh (Plumber 2)", "plumber2@vit.edu", "1234", "Technician", "Maintenance"),
        ("Anil (Electrician)", "electrician@vit.edu", "1234", "Technician", "Maintenance"),
        ("Kiran (IT Tech)", "ittech@vit.edu", "1234", "Technician", "IT"),
        ("Mahesh (Carpenter)", "carpenter@vit.edu", "1234", "Technician", "Maintenance"),
        ("Sunita (Housekeeping)", "housekeeping@vit.edu", "1234", "Technician", "Maintenance"),
        ("Vikram (Network Tech)", "network@vit.edu", "1234", "Technician", "IT"),
        ("R. Kulkarni (In-Charge)", "incharge@vit.edu", "1234", "Maintenance In-Charge", "Maintenance"),
        ("Dr. S. Patil (HOD IT)", "hod@vit.edu", "1234", "Department Head", "IT"),
        ("Principal / Admin", "admin@vit.edu", "1234", "Admin", "Administration"),
    ]
    cursor.executemany(
        "INSERT INTO users (name, email, password, role, department) VALUES (?, ?, ?, ?, ?);",
        users,
    )

    # Map Technicians to Categories
    tech_mappings = [
        ("plumber1@vit.edu", "Plumbing", 2),
        ("plumber2@vit.edu", "Plumbing", 0),
        ("electrician@vit.edu", "Electrical", 1),
        ("ittech@vit.edu", "IT/Lab", 0),
        ("carpenter@vit.edu", "Civil/Furniture", 0),
        ("housekeeping@vit.edu", "Housekeeping", 0),
        ("network@vit.edu", "Network", 0),
    ]
    for email, cat_name, workload in tech_mappings:
        cursor.execute("SELECT user_id FROM users WHERE email = ?;", (email,))
        u_id = cursor.fetchone()["user_id"]
        cursor.execute("SELECT category_id FROM categories WHERE name = ?;", (cat_name,))
        c_id = cursor.fetchone()["category_id"]
        cursor.execute(
            "INSERT INTO technicians (user_id, specialty_category_id, active_workload) VALUES (?, ?, ?);",
            (u_id, c_id, workload),
        )

    # Seed Campus Locations
    locations = [
        ("Main Building", "2nd Floor", "Room 204", "IT"),
        ("Main Building", "2nd Floor", "Lab 206", "IT"),
        ("Main Building", "1st Floor", "Room 102", "IT"),
        ("Library Block", "Ground Floor", "Reading Hall", "General"),
    ]
    cursor.executemany(
        "INSERT INTO locations (building, floor, room_number, department) VALUES (?, ?, ?, ?);",
        locations,
    )

    # Seed Equipment at those locations
    equipment_list = [
        ("WC-204", "Water Cooler", 1),
        ("FAN-204A", "Ceiling Fan", 1),
        ("PROJ-206", "Classroom Projector", 2),
        ("PC-206-04", "Lab Desktop PC", 2),
        ("WIFI-102", "Wi-Fi Router", 3),
        ("DESK-102", "Student Bench/Desk", 3),
    ]
    cursor.executemany(
        "INSERT INTO equipment (equipment_code, equipment_type, location_id) VALUES (?, ?, ?);",
        equipment_list,
    )

    conn.commit()


if __name__ == "__main__":
    init_db()