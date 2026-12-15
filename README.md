# CampusFix+ — Smart Campus Complaint Management System

A full-stack campus maintenance and grievance redressal web application built with **Python, Flask, PostgreSQL (Supabase), and HTML/CSS**. CampusFix+ replaces scattered paper registers and informal messages with structured issue reporting, automated technician assignment, SLA countdown tracking, and closed-loop verification.

🌐 **Live Demo:** [https://campusfix-plus.onrender.com/login](https://campusfix-plus.onrender.com/login)

---

## Key Features

- **6 Role-Based Dashboards:** Dedicated interfaces for **Students**, **Faculty**, **Technicians**, **Maintenance In-Charge**, **Department Heads**, and **Admin/Principal**[cite: 13].
- **QR-Free Structured Intake:** Users select **Building → Floor/Room → Equipment** across 7 maintenance categories (Electrical, Plumbing, IT/Lab, Civil/Furniture, Housekeeping, Network, Others) with cloud photo evidence[cite: 13].
- **Duplicate Complaint Detection & Merging:** Checks active tickets by location, equipment, and text similarity to merge duplicate reports instead of creating redundant work orders[cite: 13].
- **Workload-Aware Technician Routing:** Automatically assigns incoming complaints to the matching trade specialist with the lowest active task count[cite: 13].
- **SLA Timers & 4-Level Auto-Escalation:** Enforces priority-based deadlines (**4h High**, **24h Medium**, **72h Low**) and escalates overdue tickets automatically from Technician → Maintenance In-Charge → Department Head → Principal[cite: 13].
- **Closed-Loop Verification:** Resolved tickets stay in *Pending Verification* until the original reporter confirms the repair with a 1–5 star rating (or reopens the ticket)[cite: 13].
- **Preventive Maintenance Analytics:** Tracks SLA compliance, technician performance, and repeat equipment failures from historical repair logs[cite: 13].

---

## Interface Preview

| Login & Quick Role Access | Student Reporting Portal |
| :---: | :---: |
| ![Login Screen](screenshots/login.png) | ![Student Dashboard](screenshots/student_dashboard.png) |

| Technician Task Board | Admin SLA & Failure Analytics |
| :---: | :---: |
| ![Technician Board](screenshots/technician_board.png) | ![Admin Analytics](screenshots/admin_analytics.png) |

---

## Try the Live Demo

1. Open **[https://campusfix-plus.onrender.com/login](https://campusfix-plus.onrender.com/login)**.
2. Click **Help** at the bottom of the login card to use the **1-Click Demo Role Switcher** (or register a new Student/Faculty account via **Create an account**).
3. Test the full lifecycle: **Submit a ticket as Student → Upload proof & resolve as Technician → Verify & rate 5 stars as Student → Check SLA analytics as Admin**.

---

## Tech Stack

- **Backend:** Python, Flask, Gunicorn, Werkzeug Security (password hashing)
- **Database & Cloud Storage:** PostgreSQL & Object Storage via Supabase
- **Frontend:** HTML5, CSS3 (Responsive Mobile-First UI), Jinja2
- **Deployment & Monitoring:** GitHub, Render, UptimeRobot

---

## Local Setup

```bash
# 1. Clone the repository
git clone [https://github.com/yash-tryambake/campusfix-plus.git](https://github.com/yash-tryambake/campusfix-plus.git)
cd campusfix-plus

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create a .env file with your Supabase credentials
# DATABASE_URL="your_postgresql_session_pooler_uri"
# SUPABASE_URL="your_supabase_project_url"
# SUPABASE_SERVICE_KEY="your_supabase_service_key"
# SECRET_KEY="your_flask_secret_key"

# 4. Run the application
python app.py