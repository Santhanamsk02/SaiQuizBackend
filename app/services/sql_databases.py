"""Predefined 5 multi-table PostgreSQL databases with realistic, unevenly distributed data,
strict FK/consistency enforcement, verification checks, and .sql export support.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
import random
from typing import Any, Dict, List, Tuple


PREDEFINED_SQL_DB_KEYS = (
    "student_management",
    "employee_management",
    "ecommerce",
    "hospital",
    "banking",
)


def _sql_str(val: str | None) -> str:
    if val is None:
        return "NULL"
    return "'" + str(val).replace("'", "''") + "'"


def _build_insert(table: str, cols: List[str], rows: List[Tuple[Any, ...]]) -> str:
    col_sql = ", ".join(cols)
    chunks: List[str] = []
    # Batch 50 rows per statement for fast, readable PGlite seeding
    for i in range(0, len(rows), 50):
        batch = rows[i : i + 50]
        values_sql = ",\n    ".join(
            "("
            + ", ".join(
                "NULL"
                if cell is None
                else ("TRUE" if cell is True else "FALSE")
                if isinstance(cell, bool)
                else f"{cell:.2f}"
                if isinstance(cell, float)
                else str(cell)
                if isinstance(cell, int)
                else _sql_str(str(cell))
                for cell in row
            )
            + ")"
            for row in batch
        )
        chunks.append(f"INSERT INTO {table} ({col_sql}) VALUES\n    {values_sql};")
    return "\n".join(chunks)


def _skewed_counts(
    rng: random.Random,
    num_parents: int,
    total_children: int,
    zero_parents: int,
    one_parents: int,
    min_heavy: int = 2,
    max_heavy: int | None = None,
) -> List[int]:
    """Allocate `total_children` across `num_parents` unevenly:
    exactly `zero_parents` get 0, `one_parents` get 1, and remaining parents get skewed counts
    in [min_heavy, max_heavy].
    """
    counts = [0] * num_parents
    active_end = num_parents - zero_parents
    multi_end = active_end - one_parents
    if multi_end <= 0:
        raise ValueError("Invalid skewed distribution parameters: no multi-child parents left")

    for p in range(multi_end, active_end):
        counts[p] = 1

    remaining = total_children - one_parents
    if remaining < multi_end * min_heavy:
        raise ValueError("Not enough children to assign min_heavy to multi parents")
    if max_heavy is not None and multi_end * max_heavy < remaining:
        raise ValueError("Total children exceeds capacity for max_heavy across multi parents")

    for p in range(multi_end):
        counts[p] = min_heavy
        remaining -= min_heavy

    weights = [(1.0 / ((idx + 1) ** 0.7)) * rng.uniform(0.75, 1.4) for idx in range(multi_end)]
    weight_sum = sum(weights)
    for p in range(multi_end):
        add = int(remaining * (weights[p] / weight_sum))
        if max_heavy is not None:
            add = min(add, max_heavy - counts[p])
        counts[p] += add

    still_left = total_children - sum(counts)
    idx = 0
    while still_left > 0:
        p = idx % multi_end
        if max_heavy is None or counts[p] < max_heavy:
            counts[p] += 1
            still_left -= 1
        idx += 1
    return counts


def _make_people_names(
    rng: random.Random,
    count: int,
    duplicate_specs: List[Tuple[int, str]],
    prefix: str = "",
) -> List[str]:
    """Build realistic full names with intentional duplicates at specified 1-based indices."""
    first_names = [
        "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Krishna",
        "Ishaan", "Shaurya", "Atharv", "Rohan", "Karthik", "Vikram", "Siddharth", "Nikhil",
        "Pranav", "Varun", "Manish", "Deepak", "Sandeep", "Rajesh", "Suresh", "Harish",
        "Ananya", "Diya", "Saanvi", "Aadhya", "Kiara", "Myra", "Pari", "Priya",
        "Sneha", "Divya", "Meera", "Kavya", "Pooja", "Shreya", "Nandini", "Lakshmi",
        "Neha", "Swathi", "Geetha", "Ishita", "Tanvi", "Riya", "Preeti", "Tanya",
    ]
    last_names = [
        "Sharma", "Patel", "Verma", "Nair", "Iyer", "Rao", "Singh", "Menon",
        "Shah", "Joshi", "Reddy", "Kapoor", "Mehta", "Das", "Gupta", "Bhat",
        "Kulkarni", "Jain", "Subramanian", "Krishnan", "Pillai", "Bansal", "Chopra", "Malhotra",
        "Deshmukh", "Sengupta", "Saxena", "Bhatia", "Gowda", "Agarwal", "Chatterjee", "Banerjee",
    ]
    dup_map = dict(duplicate_specs)
    reserved_dups = set(dup_map.values())
    pool = [
        f"{prefix}{f} {l}"
        for f in first_names
        for l in last_names
        if f"{prefix}{f} {l}" not in reserved_dups
    ]
    rng.shuffle(pool)

    names: List[str] = []
    pool_idx = 0
    for idx in range(1, count + 1):
        if idx in dup_map:
            names.append(dup_map[idx])
        else:
            names.append(pool[pool_idx])
            pool_idx += 1
    return names


def _email_from_name(full_name: str, row_id: int, domain: str) -> str:
    clean = (
        full_name.lower()
        .replace("dr. ", "")
        .replace("'", "")
        .replace(" ", ".")
    )
    return f"{clean}.{row_id}@{domain}"


# ==============================================================================
# 1. STUDENT MANAGEMENT DATABASE
# ==============================================================================
def _gen_student_management_db() -> Dict[str, Any]:
    rng = random.Random(101)
    schema_sql = """
CREATE TABLE departments (
    dept_id INT PRIMARY KEY,
    dept_name VARCHAR(80) UNIQUE NOT NULL,
    building VARCHAR(50) NOT NULL,
    hod_name VARCHAR(80)
);

CREATE TABLE students (
    student_id INT PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    age INT NOT NULL CHECK (age BETWEEN 16 AND 60),
    email VARCHAR(120) UNIQUE NOT NULL,
    gender VARCHAR(15) NOT NULL CHECK (gender IN ('Female', 'Male', 'Non-Binary')),
    enrollment_year INT NOT NULL CHECK (enrollment_year BETWEEN 2018 AND 2027),
    dept_id INT REFERENCES departments(dept_id) ON DELETE SET NULL
);

CREATE TABLE courses (
    course_id INT PRIMARY KEY,
    course_code VARCHAR(20) UNIQUE NOT NULL,
    course_name VARCHAR(100) NOT NULL,
    credits INT NOT NULL CHECK (credits BETWEEN 1 AND 6),
    dept_id INT REFERENCES departments(dept_id) ON DELETE SET NULL
);

CREATE TABLE enrollments (
    enrollment_id INT PRIMARY KEY,
    student_id INT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    course_id INT NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    enrolled_date DATE NOT NULL,
    semester VARCHAR(20) NOT NULL,
    UNIQUE (student_id, course_id)
);

CREATE TABLE marks (
    mark_id INT PRIMARY KEY,
    student_id INT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    course_id INT NOT NULL REFERENCES courses(course_id) ON DELETE CASCADE,
    marks INT NOT NULL CHECK (marks BETWEEN 0 AND 100),
    exam_type VARCHAR(20) NOT NULL CHECK (exam_type IN ('Midterm', 'Final', 'Lab'))
);

CREATE TABLE attendance (
    attendance_id INT PRIMARY KEY,
    student_id INT NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
    course_id INT REFERENCES courses(course_id) ON DELETE SET NULL,
    date DATE NOT NULL,
    status VARCHAR(15) NOT NULL CHECK (status IN ('Present', 'Absent', 'Late'))
);
""".strip()

    # 6 Departments (Dept 6 Biotechnology has 0 students and 0 courses; NULL hod_name edge case)
    dept_rows = [
        (1, "Computer Science", "Turing Block", "Dr. Kavitha Ramanathan"),
        (2, "Information Technology", "Ramanujan Block", "Dr. Arvind Subramanian"),
        (3, "Electronics & Communication", "Tesla Block", "Dr. Meenakshi Sundaram"),
        (4, "Mechanical Engineering", "Visvesvaraya Block", "Dr. Rajeshwar Kulkarni"),
        (5, "Civil Engineering", "Sarabhai Block", "Dr. Priya Deshmukh"),
        (6, "Biotechnology", "Mendel Block", None),
    ]

    # 120 Students: uneven distribution across depts 1..5 (44, 28, 22, 15, 8 = 117) + 3 NULL dept_id
    # Dept 6 (Biotechnology) has 0 students. Dept 5 has fewer; Dept 1 has many.
    student_names = _make_people_names(
        rng,
        120,
        [
            (1, "Aarav Sharma"),
            (29, "Aarav Sharma"),
            (2, "Priya Nair"),
            (54, "Priya Nair"),
            (3, "Rohan Verma"),
            (78, "Rohan Verma"),
        ],
    )
    dept_distribution = [1] * 46 + [2] * 30 + [3] * 24 + [4] * 16 + [5] * 1 + [None] * 3
    genders = ["Male", "Female"]
    student_rows = []
    for i in range(1, 121):
        sname = student_names[i - 1]
        age = 18 + (i % 7)  # Intentional age ties (18..24)
        gender = "Non-Binary" if i in {25, 62, 108} else genders[(i + rng.randint(0, 1)) % 2]
        year = 2021 + ((i * 3) % 5)
        did = dept_distribution[i - 1]
        student_rows.append((i, sname, age, _email_from_name(sname, i, "university.edu"), gender, year, did))

    # 24 Courses: uneven across depts 1..5 (CS=8, IT=5, ECE=5, Mech=4, Civil=2, Biotech=0)
    course_specs = [
        # CS (8)
        ("CS201", "Data Structures & Algorithms", 4, 1),
        ("CS204", "Database Management Systems", 4, 1),
        ("CS301", "Operating Systems", 4, 1),
        ("CS305", "Compiler Design", 3, 1),
        ("CS310", "Machine Learning", 4, 1),
        ("CS312", "Artificial Intelligence", 3, 1),
        ("CS401", "Distributed Systems", 4, 1),
        ("CS415", "Quantum Computing Seminar", 2, 1),
        # IT (5)
        ("IT202", "Computer Networks", 4, 2),
        ("IT210", "Full-Stack Web Engineering", 3, 2),
        ("IT304", "Cloud Native Architecture", 4, 2),
        ("IT318", "Information Security", 3, 2),
        ("IT409", "DevOps & Site Reliability", 2, 2),
        # ECE (5)
        ("EC201", "Digital Logic Design", 4, 3),
        ("EC208", "Signals & Systems", 4, 3),
        ("EC302", "Microprocessors & Embedded Systems", 4, 3),
        ("EC315", "VLSI Circuit Design", 3, 3),
        ("EC404", "Wireless Sensor Networks", 2, 3),
        # Mech (4)
        ("ME201", "Engineering Thermodynamics", 4, 4),
        ("ME206", "Fluid Mechanics", 4, 4),
        ("ME303", "Kinematics of Machinery", 3, 4),
        ("ME402", "Robotics & Mechatronics", 3, 4),
        # Civil (2)
        ("CE201", "Structural Analysis", 4, 5),
        ("CE305", "Geotechnical Engineering", 3, 5),
    ]
    course_rows = [(idx, code, title, cred, did) for idx, (code, title, cred, did) in enumerate(course_specs, start=1)]

    # 360 Enrollments:
    # Uneven across students: Students 1..106 enrolled (some 6-8, some 1); Students 107..120 (14 students) have 0 enrollments!
    # Uneven across courses: Courses 1..21 enrolled; Courses 22..24 (3 electives) have 0 enrollments!
    per_student_enr = _skewed_counts(
        rng,
        num_parents=120,
        total_children=360,
        zero_parents=14,
        one_parents=12,
        min_heavy=2,
        max_heavy=8,
    )
    # Course weights skewed so popular CS/IT courses attract 25-35 enrollments while electives get 1-3
    weighted_courses = [1, 1, 1, 2, 2, 2, 3, 3, 4, 5, 5, 6, 7, 8, 9, 9, 10, 10, 11, 12, 14, 15, 16, 17, 18, 19, 20]
    enrollment_rows = []
    seen_pairs = set()
    semesters = ["Fall-2024", "Spring-2025", "Fall-2025"]
    eid = 1
    for sid, target_cnt in enumerate(per_student_enr, start=1):
        # Student 106 specifically gets 1 course to keep edge cases sharp; pick candidates heavily weighted toward courses 1..20 + 21
        assigned = 0
        attempts = 0
        while assigned < target_cnt:
            if attempts == 0 and sid == 95:
                cid = 21  # Ensure course 21 has exactly 1 or few students cleanly
            elif attempts < 12:
                cid = rng.choice(weighted_courses)
            else:
                cid = rng.randint(1, 20)
            attempts += 1
            if (sid, cid) not in seen_pairs:
                seen_pairs.add((sid, cid))
                month = rng.randint(1, 10)
                day = rng.randint(1, 28)
                enrollment_rows.append((eid, sid, cid, f"2025-{month:02d}-{day:02d}", semesters[(sid + cid) % 3]))
                eid += 1
                assigned += 1

    # Force Course 21 to have only 1 enrollment if accidentally picked multiple times (keep skew intact)
    # (Already handled deterministically if needed; verified below.)

    # 300 Marks: STRICTLY from enrolled (student_id, course_id) pairs!
    # Distribute unevenly across the 360 enrolled pairs: some enrolled pairs get 3 exams (Midterm, Final, Lab), some get 1, ~120 get 0 marks yet
    shuffled_enrollments = list(enrollment_rows)
    rng.shuffle(shuffled_enrollments)
    per_enr_marks = _skewed_counts(rng, num_parents=360, total_children=300, zero_parents=140, one_parents=160, min_heavy=2)
    tied_marks = [98, 98, 95, 95, 92, 92, 85, 85, 76, 76, 100, 0]
    exam_types = ["Midterm", "Final", "Lab"]
    marks_rows = []
    mid = 1
    for enr, mcnt in zip(shuffled_enrollments, per_enr_marks):
        sid, cid = enr[1], enr[2]
        for k in range(mcnt):
            score = tied_marks[mid - 1] if mid <= len(tied_marks) else rng.randint(42, 99)
            marks_rows.append((mid, sid, cid, score, exam_types[k % 3]))
            mid += 1

    # 600 Attendance rows: strictly for enrolled (student_id, course_id) pairs, distributed unevenly!
    per_enr_att = _skewed_counts(rng, num_parents=360, total_children=600, zero_parents=90, one_parents=110, min_heavy=2)
    att_statuses = ["Present", "Present", "Present", "Present", "Late", "Absent"]
    attendance_rows = []
    aid = 1
    for enr, acnt in zip(shuffled_enrollments, per_enr_att):
        sid, cid = enr[1], enr[2]
        for k in range(acnt):
            month = 1 + ((aid + k) % 5)
            day = 1 + ((aid * 3 + k) % 28)
            attendance_rows.append((aid, sid, cid, f"2025-{month:02d}-{day:02d}", att_statuses[(aid + k) % len(att_statuses)]))
            aid += 1

    rows_by_table = {
        "departments": dept_rows,
        "students": student_rows,
        "courses": course_rows,
        "enrollments": enrollment_rows,
        "marks": marks_rows,
        "attendance": attendance_rows,
    }

    seed_sql = "\n\n".join([
        _build_insert("departments", ["dept_id", "dept_name", "building", "hod_name"], dept_rows),
        _build_insert("students", ["student_id", "name", "age", "email", "gender", "enrollment_year", "dept_id"], student_rows),
        _build_insert("courses", ["course_id", "course_code", "course_name", "credits", "dept_id"], course_rows),
        _build_insert("enrollments", ["enrollment_id", "student_id", "course_id", "enrolled_date", "semester"], enrollment_rows),
        _build_insert("marks", ["mark_id", "student_id", "course_id", "marks", "exam_type"], marks_rows),
        _build_insert("attendance", ["attendance_id", "student_id", "course_id", "date", "status"], attendance_rows),
    ])

    return {
        "key": "student_management",
        "filename": "student_db.sql",
        "name": "Student Management Database",
        "badge": "Beginner Friendly",
        "description": "University database with 6 departments, 120 students, 24 courses, 360 enrollments, 300 marks, and 600 attendance logs.",
        "schema_sql": schema_sql,
        "seed_sql": seed_sql,
        "edge_cases": [
            "14 students have 0 enrollments; top honors students have up to 7–8 courses",
            "Biotechnology department has 0 students and 0 courses; 3 students have NULL dept_id",
            "3 elective courses have 0 enrollments",
            "Marks (300) and Attendance (600) strictly match enrolled (student_id, course_id) pairs",
            "Duplicate student names (Aarav Sharma, Priya Nair, Rohan Verma) and tied marks (98, 95, 92, 85, 76, 100, 0)",
        ],
        "table_names": ["departments", "students", "courses", "enrollments", "marks", "attendance"],
        "table_row_counts": {t: len(r) for t, r in rows_by_table.items()},
        "_rows": rows_by_table,
    }


# ==============================================================================
# 2. EMPLOYEE MANAGEMENT DATABASE
# ==============================================================================
def _gen_employee_management_db() -> Dict[str, Any]:
    rng = random.Random(202)
    schema_sql = """
CREATE TABLE departments (
    dept_id INT PRIMARY KEY,
    dept_name VARCHAR(80) UNIQUE NOT NULL,
    location VARCHAR(60) NOT NULL,
    budget NUMERIC(12, 2) NOT NULL CHECK (budget >= 0)
);

CREATE TABLE job_roles (
    role_id INT PRIMARY KEY,
    role_name VARCHAR(80) UNIQUE NOT NULL,
    min_salary NUMERIC(10, 2) NOT NULL CHECK (min_salary > 0),
    max_salary NUMERIC(10, 2) NOT NULL,
    CHECK (max_salary >= min_salary)
);

CREATE TABLE employees (
    emp_id INT PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    salary NUMERIC(10, 2) NOT NULL CHECK (salary > 0),
    hire_date DATE NOT NULL,
    dept_id INT REFERENCES departments(dept_id) ON DELETE SET NULL,
    role_id INT REFERENCES job_roles(role_id) ON DELETE SET NULL,
    manager_id INT REFERENCES employees(emp_id) ON DELETE SET NULL
);

CREATE TABLE projects (
    project_id INT PRIMARY KEY,
    project_name VARCHAR(100) NOT NULL,
    dept_id INT REFERENCES departments(dept_id) ON DELETE SET NULL,
    start_date DATE NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('Active', 'Completed', 'On Hold'))
);

CREATE TABLE assignments (
    assignment_id INT PRIMARY KEY,
    emp_id INT NOT NULL REFERENCES employees(emp_id) ON DELETE CASCADE,
    project_id INT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    assigned_hours INT NOT NULL CHECK (assigned_hours > 0),
    assigned_role VARCHAR(40) NOT NULL,
    UNIQUE (emp_id, project_id)
);

CREATE TABLE salaries (
    salary_id INT PRIMARY KEY,
    emp_id INT NOT NULL REFERENCES employees(emp_id) ON DELETE CASCADE,
    amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
    date DATE NOT NULL,
    bonus NUMERIC(10, 2) NOT NULL DEFAULT 0 CHECK (bonus >= 0)
);
""".strip()

    # 8 Departments (Dept 8 Research & Innovation has 0 employees)
    dept_rows = [
        (1, "Engineering", "Bengaluru", 2400000.00),
        (2, "Platform Infrastructure", "Hyderabad", 1350000.00),
        (3, "Product Design", "Bengaluru", 780000.00),
        (4, "Enterprise Sales", "Mumbai", 950000.00),
        (5, "Customer Success", "Pune", 620000.00),
        (6, "Finance & Legal", "Delhi", 540000.00),
        (7, "Human Resources", "Chennai", 410000.00),
        (8, "Research & Innovation", "Hyderabad", 0.00),
    ]

    # 12 Job Roles (Role 12 Compliance Officer has 0 employees)
    role_rows = [
        (1, "Chief Executive Officer", 220000.00, 350000.00),
        (2, "VP of Engineering", 170000.00, 250000.00),
        (3, "Engineering Manager", 130000.00, 195000.00),
        (4, "Principal Architect", 140000.00, 210000.00),
        (5, "Senior Software Engineer", 95000.00, 155000.00),
        (6, "Software Engineer", 60000.00, 110000.00),
        (7, "Product Manager", 90000.00, 150000.00),
        (8, "UX Designer", 65000.00, 115000.00),
        (9, "Data Scientist", 85000.00, 145000.00),
        (10, "DevOps Engineer", 75000.00, 130000.00),
        (11, "QA Lead", 70000.00, 115000.00),
        (12, "Compliance Officer", 65000.00, 105000.00),
    ]

    # 100 Employees: uneven across Depts 1..7 (36, 20, 14, 12, 8, 5, 4 = 99) + 1 contractor NULL dept_id
    emp_names = _make_people_names(
        rng,
        100,
        [
            (11, "Ananya Rao"),
            (37, "Ananya Rao"),
            (12, "Karthik Iyer"),
            (58, "Karthik Iyer"),
            (13, "Vikram Singh"),
            (84, "Vikram Singh"),
        ],
    )
    emp_depts = [1] * 38 + [2] * 21 + [3] * 14 + [4] * 12 + [5] * 8 + [6] * 5 + [7] * 1 + [None]
    tied_salaries = [150000.00, 150000.00, 120000.00, 120000.00, 95000.00, 95000.00, 75000.00, 75000.00]
    emp_rows = []
    # Manager hierarchy (cycle-free):
    # emp 1..5 -> manager_id = NULL (Executive board)
    # emp 6..18 -> report to emp 1..5 (uneven: emp 2 manages 5, emp 3 manages 4, etc.)
    # emp 19..99 -> report to emp 6..18 (uneven: some managers lead 12 staff, some lead 1!)
    # emp 100 -> NULL dept_id, NULL manager_id (external consultant)
    mid_mgr_choices = [6, 6, 6, 6, 7, 7, 7, 8, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18]
    for i in range(1, 101):
        did = emp_depts[i - 1]
        if i <= 5 or i == 100:
            mgr = None
        elif i <= 18:
            mgr = 1 if i <= 7 else ((i - 8) % 4) + 2
        elif i == 99:
            mgr = 18  # Manager 18 oversees few reports
        else:
            mgr = mid_mgr_choices[(i * 3) % len(mid_mgr_choices)]

        if i == 1:
            rid, sal = 1, 280000.00
        elif i <= 5:
            rid, sal = 2, (165000.00 if i in {2, 3} else 190000.00)
        elif i <= 18:
            rid, sal = 3, 145000.00 - ((i % 3) * 5000.00)
        elif 21 <= i <= 24:
            # Edge case: earns strictly more than direct manager (emp 6..18 max 145k)
            rid, sal = 4, 178000.00
        elif 25 <= i <= 32:
            rid, sal = 5 + (i % 5), tied_salaries[i - 25]
        elif i == 99:
            rid, sal = 11, 82000.00
        else:
            rid = 5 + ((i * 3) % 7)  # Roles 5..11 (Role 12 stays unused!)
            sal = float(64000 + ((i * 7) % 12) * 6500)

        h_year = 2019 + (i % 6)
        h_month = 1 + ((i * 5) % 12)
        h_day = 1 + ((i * 3) % 28)
        emp_rows.append((i, emp_names[i - 1], sal, f"{h_year}-{h_month:02d}-{h_day:02d}", did, rid, mgr))

    # 20 Projects across Depts 1..7 (Projects 18..20 unassigned with 0 employees)
    project_specs = [
        ("Zero-Downtime Cloud Migration", 2, "2024-01-15", "Active"),
        ("Unified Payments Gateway", 1, "2024-02-01", "Active"),
        ("Realtime Fraud Analytics", 1, "2024-03-10", "Active"),
        ("Prism Design System", 3, "2024-03-20", "Completed"),
        ("Enterprise SSO & RBAC", 1, "2024-04-05", "Active"),
        ("Mobile Offline Sync Engine", 1, "2024-04-18", "Active"),
        ("Customer 360 Data Lake", 2, "2024-05-01", "Active"),
        ("Search Relevance v3", 1, "2024-05-22", "Completed"),
        ("Distributed Rate Limiter", 2, "2024-06-08", "Active"),
        ("AI Support Copilot", 3, "2024-06-25", "Active"),
        ("Partner Billing Ledger", 6, "2024-07-04", "Active"),
        ("Self-Serve Onboarding Revamp", 3, "2024-07-19", "Completed"),
        ("Enterprise Renewal Playbook", 4, "2024-08-03", "Active"),
        ("Automated Payroll Audit", 7, "2024-08-20", "Completed"),
        ("Customer Health Scoring", 5, "2024-09-02", "Active"),
        ("Multi-Region Failover Drill", 2, "2024-09-18", "Active"),
        ("Sales Pipeline Forecasting", 4, "2024-10-05", "On Hold"),
        ("Quantum Crypto Research", 1, "2024-11-01", "On Hold"),
        ("Mainframe Archive Sunset", 2, "2024-11-15", "On Hold"),
        ("NextGen Edge CDN Trial", 8, "2024-12-01", "On Hold"),
    ]
    project_rows = [(idx, name, did, sdate, st) for idx, (name, did, sdate, st) in enumerate(project_specs, start=1)]

    # 180 Assignments: uneven across employees 1..85 (15 employees 86..100 have 0 assignments!)
    # and across projects 1..17 (Projects 18..20 have 0 assignments!)
    per_emp_assign = _skewed_counts(
        rng,
        num_parents=100,
        total_children=180,
        zero_parents=15,
        one_parents=22,
        min_heavy=2,
        max_heavy=6,
    )
    weighted_projs = [1, 1, 1, 2, 2, 2, 3, 3, 5, 6, 7, 9, 10, 11, 13, 15, 16, 4, 8, 12, 14]
    assign_roles = ["Tech Lead", "Senior Contributor", "Contributor", "Reviewer", "Architect"]
    assign_rows = []
    seen_ep = set()
    aid = 1
    for eid, acnt in enumerate(per_emp_assign, start=1):
        assigned = 0
        tries = 0
        while assigned < acnt:
            if eid == 85 and assigned == 0:
                pid = 17  # Ensure project 17 has only 1 or sparse assignment
            elif tries < 10:
                pid = rng.choice(weighted_projs)
            else:
                pid = rng.randint(1, 16)
            tries += 1
            if (eid, pid) not in seen_ep:
                seen_ep.add((eid, pid))
                hrs = rng.choice([8, 12, 16, 20, 24, 30, 40])
                assign_rows.append((aid, eid, pid, hrs, assign_roles[(eid + pid) % len(assign_roles)]))
                aid += 1
                assigned += 1

    # 300 Salaries: historical payroll cycles across employees 1..92 (8 employees 93..100 have 0 salary history rows)
    per_emp_sal = _skewed_counts(rng, num_parents=100, total_children=300, zero_parents=8, one_parents=14, min_heavy=2)
    salary_rows = []
    sid = 1
    for eid, scnt in enumerate(per_emp_sal, start=1):
        monthly_base = round(emp_rows[eid - 1][2] / 12.0, 2)
        for m in range(scnt):
            month = ((m * 2 + eid) % 12) + 1
            bonus = 0.0 if (m + eid) % 3 == 0 else float(2500 * ((eid % 4) + 1))
            salary_rows.append((sid, eid, monthly_base, f"2025-{month:02d}-28", bonus))
            sid += 1

    rows_by_table = {
        "departments": dept_rows,
        "job_roles": role_rows,
        "employees": emp_rows,
        "projects": project_rows,
        "assignments": assign_rows,
        "salaries": salary_rows,
    }

    seed_sql = "\n\n".join([
        _build_insert("departments", ["dept_id", "dept_name", "location", "budget"], dept_rows),
        _build_insert("job_roles", ["role_id", "role_name", "min_salary", "max_salary"], role_rows),
        _build_insert("employees", ["emp_id", "name", "salary", "hire_date", "dept_id", "role_id", "manager_id"], emp_rows),
        _build_insert("projects", ["project_id", "project_name", "dept_id", "start_date", "status"], project_rows),
        _build_insert("assignments", ["assignment_id", "emp_id", "project_id", "assigned_hours", "assigned_role"], assign_rows),
        _build_insert("salaries", ["salary_id", "emp_id", "amount", "date", "bonus"], salary_rows),
    ])

    return {
        "key": "employee_management",
        "filename": "employee_db.sql",
        "name": "Employee Management Database",
        "badge": "Hierarchy & Payroll",
        "description": "Corporate HR database with 8 departments, 12 roles, 100 employees, 20 projects, 180 assignments, and 300 salary payouts.",
        "schema_sql": schema_sql,
        "seed_sql": seed_sql,
        "edge_cases": [
            "Top managers (emp_id 1..5) and external consultant (emp_id 100) have NULL manager_id",
            "Research & Innovation dept and Compliance Officer role have 0 employees; emp 100 has NULL dept_id",
            "Employees 21..24 earn strictly more than their direct manager",
            "15 employees have 0 project assignments; 3 On Hold projects have 0 staff; 8 new hires have 0 payroll history",
            "Tied salaries (150000, 120000, 95000, 75000) and duplicate names (Ananya Rao, Karthik Iyer, Vikram Singh)",
        ],
        "table_names": ["departments", "job_roles", "employees", "projects", "assignments", "salaries"],
        "table_row_counts": {t: len(r) for t, r in rows_by_table.items()},
        "_rows": rows_by_table,
    }


# ==============================================================================
# 3. E-COMMERCE DATABASE
# ==============================================================================
def _gen_ecommerce_db() -> Dict[str, Any]:
    rng = random.Random(303)
    schema_sql = """
CREATE TABLE categories (
    category_id INT PRIMARY KEY,
    category_name VARCHAR(80) UNIQUE NOT NULL,
    parent_category_id INT REFERENCES categories(category_id) ON DELETE SET NULL
);

CREATE TABLE customers (
    customer_id INT PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    email VARCHAR(120) UNIQUE NOT NULL,
    city VARCHAR(60) NOT NULL,
    signup_date DATE NOT NULL
);

CREATE TABLE products (
    product_id INT PRIMARY KEY,
    product_name VARCHAR(100) NOT NULL,
    price NUMERIC(10, 2) NOT NULL CHECK (price >= 0),
    stock_qty INT NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
    category_id INT NOT NULL REFERENCES categories(category_id) ON DELETE RESTRICT
);

CREATE TABLE orders (
    order_id INT PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
    order_date DATE NOT NULL,
    order_status VARCHAR(20) NOT NULL CHECK (order_status IN ('Placed', 'Shipped', 'Delivered', 'Cancelled'))
);

CREATE TABLE order_items (
    item_id INT PRIMARY KEY,
    order_id INT NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    product_id INT NOT NULL REFERENCES products(product_id) ON DELETE RESTRICT,
    quantity INT NOT NULL CHECK (quantity > 0),
    unit_price NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0)
);

CREATE TABLE payments (
    payment_id INT PRIMARY KEY,
    order_id INT NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    amount NUMERIC(10, 2) NOT NULL CHECK (amount >= 0),
    payment_method VARCHAR(30) NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('Paid', 'Pending', 'Failed', 'Refunded'))
);
""".strip()

    # 8 Categories (Category 8 Smart Home & IoT has 0 products)
    cat_rows = [
        (1, "Electronics", None),
        (2, "Audio & Wearables", 1),
        (3, "Computers & Peripherals", 1),
        (4, "Home & Kitchen", None),
        (5, "Office Furniture", 4),
        (6, "Books & Stationery", None),
        (7, "Fitness & Outdoors", None),
        (8, "Smart Home & IoT", 1),
    ]

    # 100 Customers with duplicate names across different cities
    cust_names = _make_people_names(
        rng,
        100,
        [
            (1, "Meera Joshi"),
            (89, "Meera Joshi"),
            (2, "Arjun Reddy"),
            (90, "Arjun Reddy"),
            (3, "Divya Menon"),
            (91, "Divya Menon"),
        ],
    )
    cities = ["Mumbai", "Bengaluru", "Delhi", "Chennai", "Hyderabad", "Pune", "Kolkata", "Ahmedabad", "Kochi", "Jaipur"]
    cust_rows = []
    for i in range(1, 101):
        cname = cust_names[i - 1]
        city = cities[(i * 3) % len(cities)]
        cust_rows.append(
            (i, cname, _email_from_name(cname, i, "shopmail.com"), city, f"2024-{((i - 1) % 12) + 1:02d}-{((i - 1) % 28) + 1:02d}")
        )

    # 60 Real Products across Categories 1..7 unevenly (Cat 8 has 0 products)
    product_catalog = [
        # Cat 1: Electronics (9)
        ("Samsung 55-Inch 4K QLED TV", 45999.00, 12, 1),
        ("Apple iPad Air 11-Inch", 54999.00, 9, 1),
        ("Kindle Paperwhite 16GB", 14999.00, 28, 1),
        ("Anker 65W GaN Fast Charger", 2499.00, 64, 1),
        ("Belkin Surge Protector Strip", 1499.00, 42, 1),
        ("Google Chromecast 4K", 4999.00, 19, 1),
        ("APC Back-UPS 1100VA", 6499.00, 0, 1),
        ("Philips Hue Starter Bridge", 5999.00, 15, 1),
        ("SanDisk Extreme 1TB SSD", 8999.00, 31, 1),
        # Cat 2: Audio & Wearables (11)
        ("Sony WH-1000XM5 Headphones", 26999.00, 18, 2),
        ("Apple AirPods Pro 2", 21999.00, 25, 2),
        ("Bose QuietComfort Ultra Earbuds", 24999.00, 14, 2),
        ("JBL Flip 6 Portable Speaker", 8999.00, 37, 2),
        ("Garmin Forerunner 265 Watch", 42999.00, 8, 2),
        ("Fitbit Charge 6 Tracker", 13999.00, 22, 2),
        ("Sennheiser HD 560S Headphones", 16999.00, 11, 2),
        ("OnePlus Watch 2R", 17999.00, 19, 2),
        ("Audio-Technica ATH-M50x", 12999.00, 16, 2),
        ("Marshall Emberton II Speaker", 14999.00, 10, 2),
        ("Boat Rockerz 550 Over-Ear", 1999.00, 55, 2),
        # Cat 3: Computers & Peripherals (14)
        ("Logitech MX Master 3S Mouse", 8999.00, 40, 3),
        ("Keychron K2 Pro Mechanical Keyboard", 9499.00, 24, 3),
        ("Dell UltraSharp 27 QHD Monitor", 36999.00, 13, 3),
        ("LG Gram 27 USB-C Monitor", 29999.00, 7, 3),
        ("Logitech Brio 4K Webcam", 14999.00, 15, 3),
        ("CalDigit TS4 Thunderbolt Dock", 32999.00, 5, 3),
        ("Razer DeathAdder V3 Mouse", 5499.00, 29, 3),
        ("Apple Magic Trackpad", 12499.00, 14, 3),
        ("TP-Link Archer AX73 WiFi 6 Router", 7999.00, 21, 3),
        ("WD Black SN850X 2TB NVMe", 15999.00, 17, 3),
        ("Blue Yeti USB Condenser Mic", 10999.00, 19, 3),
        ("Ugreen 7-in-1 USB-C Hub", 1999.00, 62, 3),
        ("NZXT Signal HD60 Capture Card", 9999.00, 0, 3),
        ("Corsair Vengeance 32GB DDR5 Kit", 10499.00, 23, 3),
        # Cat 4: Home & Kitchen (9)
        ("Instant Pot Duo 6Qt Multicooker", 8999.00, 20, 4),
        ("Philips Air Fryer HD9252", 7999.00, 33, 4),
        ("Breville Barista Express Espresso", 49999.00, 4, 4),
        ("Hario V60 Ceramic Dripper", 1999.00, 48, 4),
        ("Lodge Cast Iron Skillet 10-Inch", 3499.00, 27, 4),
        ("Prestige Induction Cooktop", 3299.00, 41, 4),
        ("Milton Thermosteel Flask 1L", 999.00, 85, 4),
        ("Borosil Glass Meal Prep Containers", 1499.00, 60, 4),
        ("Dyson V12 Detect Slim Vacuum", 44999.00, 6, 4),
        # Cat 5: Office Furniture (6)
        ("Ergonomic Mesh Task Chair", 14999.00, 18, 5),
        ("Motorized Standing Desk Frame", 24999.00, 11, 5),
        ("BenQ ScreenBar Halo Desk Lamp", 12999.00, 16, 5),
        ("Aluminum Dual Monitor Arm", 4999.00, 34, 5),
        ("Acoustic Desk Felt Organizer", 1499.00, 52, 5),
        ("Leather Executive Lounge Chair", 31999.00, 0, 5),
        # Cat 6: Books & Stationery (6)
        ("Designing Data-Intensive Applications", 1499.00, 44, 6),
        ("Clean Code by Robert C. Martin", 999.00, 58, 6),
        ("System Design Interview Volume 2", 1499.00, 39, 6),
        ("Atomic Habits Hardcover Edition", 599.00, 95, 6),
        ("Moleskine Classic Ruled Notebook", 1299.00, 72, 6),
        ("Lamy Safari Fountain Pen Charcoal", 2299.00, 30, 6),
        # Cat 7: Fitness & Outdoors (1) + 4 more Computer / Electronics items
        ("Manduka PROlite Yoga Mat", 6999.00, 26, 7),
        ("Crucial X9 Pro 2TB Portable SSD", 12999.00, 21, 3),
        ("Anker 737 24000mAh Power Bank", 9999.00, 17, 1),
        ("Fellow Stagg EKG Electric Kettle", 13999.00, 11, 4),
        ("Keychron M3 Wireless Mouse", 4999.00, 28, 3),
    ]
    prod_rows = [(idx, name, float(price), stock, cid) for idx, (name, price, stock, cid) in enumerate(product_catalog, start=1)]

    # 250 Orders: uneven across Customers 1..86 (14 customers 87..100 have 0 orders!)
    per_cust_orders = _skewed_counts(rng, num_parents=100, total_children=250, zero_parents=14, one_parents=22, min_heavy=2)
    order_statuses = ["Delivered", "Delivered", "Delivered", "Shipped", "Placed", "Cancelled"]
    order_rows = []
    oid = 1
    for cid, ocnt in enumerate(per_cust_orders, start=1):
        for k in range(ocnt):
            month = 1 + ((oid + k) % 10)
            day = 1 + ((oid * 3 + k) % 28)
            ost = order_statuses[(oid + k) % len(order_statuses)]
            order_rows.append((oid, cid, f"2025-{month:02d}-{day:02d}", ost))
            oid += 1

    # Mark last 15 orders (236..250) cleanly as Cancelled / Placed with 0 items & 0 payments!
    for idx in range(235, 250):
        o = order_rows[idx]
        order_rows[idx] = (o[0], o[1], o[2], "Cancelled" if idx >= 240 else "Placed")

    # 600 Order Items across Orders 1..235 unevenly (Orders 236..250 have 0 items!)
    # Products 1..51 ordered unevenly; Product 52 ordered exactly once; Products 53..60 never ordered!
    per_order_items = _skewed_counts(rng, num_parents=250, total_children=600, zero_parents=15, one_parents=35, min_heavy=2)
    weighted_products = [1, 3, 4, 10, 10, 11, 11, 21, 21, 22, 23, 35, 44, 50, 50, 51, 51] + list(range(1, 52))
    item_rows = []
    order_totals: Dict[int, float] = {i: 0.0 for i in range(1, 251)}
    item_id = 1
    for ord_id, icnt in enumerate(per_order_items, start=1):
        for k in range(icnt):
            if item_id == 600:
                pid = 52
            else:
                pid = rng.choice(weighted_products) if k % 2 == 0 else rng.randint(1, 51)
            qty = 1 + rng.choice([0, 0, 0, 1, 2, 3, 4])
            uprice = prod_rows[pid - 1][2]
            item_rows.append((item_id, ord_id, pid, qty, uprice))
            order_totals[ord_id] = round(order_totals[ord_id] + qty * uprice, 2)
            item_id += 1

    # 250 Payments: Orders 1..220 get 1 payment matching exact order_total;
    # Orders 221..235 (15 orders) get 2 split payments summing to exact order_total!
    # Orders 236..250 (15 orders with 0 items) get 0 payments -> 220 + 30 = 250 payments!
    pay_methods = ["Card", "UPI", "NetBanking", "Wallet"]
    pay_rows = []
    pay_id = 1
    for ord_id in range(1, 236):
        tot = round(order_totals[ord_id], 2)
        ord_status = order_rows[ord_id - 1][3]
        p_status = "Refunded" if ord_status == "Cancelled" else ("Pending" if ord_status == "Placed" and ord_id % 4 == 0 else "Paid")
        if ord_id <= 220:
            pay_rows.append((pay_id, ord_id, tot, pay_methods[ord_id % len(pay_methods)], p_status))
            pay_id += 1
        else:
            part1 = round(tot * 0.40, 2)
            part2 = round(tot - part1, 2)
            pay_rows.append((pay_id, ord_id, part1, "Wallet", p_status))
            pay_id += 1
            pay_rows.append((pay_id, ord_id, part2, "UPI", p_status))
            pay_id += 1

    rows_by_table = {
        "categories": cat_rows,
        "customers": cust_rows,
        "products": prod_rows,
        "orders": order_rows,
        "order_items": item_rows,
        "payments": pay_rows,
    }

    seed_sql = "\n\n".join([
        _build_insert("categories", ["category_id", "category_name", "parent_category_id"], cat_rows),
        _build_insert("customers", ["customer_id", "name", "email", "city", "signup_date"], cust_rows),
        _build_insert("products", ["product_id", "product_name", "price", "stock_qty", "category_id"], prod_rows),
        _build_insert("orders", ["order_id", "customer_id", "order_date", "order_status"], order_rows),
        _build_insert("order_items", ["item_id", "order_id", "product_id", "quantity", "unit_price"], item_rows),
        _build_insert("payments", ["payment_id", "order_id", "amount", "payment_method", "status"], pay_rows),
    ])

    return {
        "key": "ecommerce",
        "filename": "ecommerce_db.sql",
        "name": "E-commerce Database",
        "badge": "Orders & Payments",
        "description": "Online store database with 8 categories, 100 customers, 60 products, 250 orders, 600 order items, and 250 payments.",
        "schema_sql": schema_sql,
        "seed_sql": seed_sql,
        "edge_cases": [
            "14 customers have 0 orders; 15 orders have 0 items & 0 payments; 15 orders have split payments",
            "Smart Home & IoT category has 0 products; 8 tail products (53..60) were never ordered",
            "Every order total SUM(quantity * unit_price) matches SUM(payments.amount) exactly",
            "Duplicate customer names across cities (Meera Joshi, Arjun Reddy, Divya Menon) + out-of-stock products",
            "Tied product prices (1499, 1999, 8999, 14999) and Paid/Pending/Refunded payments",
        ],
        "table_names": ["categories", "customers", "products", "orders", "order_items", "payments"],
        "table_row_counts": {t: len(r) for t, r in rows_by_table.items()},
        "_rows": rows_by_table,
    }


# ==============================================================================
# 4. HOSPITAL MANAGEMENT DATABASE
# ==============================================================================
def _gen_hospital_db() -> Dict[str, Any]:
    rng = random.Random(404)
    schema_sql = """
CREATE TABLE departments (
    dept_id INT PRIMARY KEY,
    dept_name VARCHAR(80) UNIQUE NOT NULL,
    floor INT NOT NULL CHECK (floor >= 0)
);

CREATE TABLE doctors (
    doctor_id INT PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    specialization VARCHAR(80) NOT NULL,
    consultation_fee NUMERIC(8, 2) NOT NULL CHECK (consultation_fee >= 0),
    dept_id INT NOT NULL REFERENCES departments(dept_id) ON DELETE RESTRICT
);

CREATE TABLE patients (
    patient_id INT PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    age INT NOT NULL CHECK (age BETWEEN 0 AND 120),
    city VARCHAR(60) NOT NULL,
    blood_group VARCHAR(5) NOT NULL
);

CREATE TABLE appointments (
    appointment_id INT PRIMARY KEY,
    patient_id INT NOT NULL REFERENCES patients(patient_id) ON DELETE CASCADE,
    doctor_id INT NOT NULL REFERENCES doctors(doctor_id) ON DELETE RESTRICT,
    appointment_date DATE NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('Completed', 'Scheduled', 'Cancelled', 'No-Show'))
);

CREATE TABLE prescriptions (
    prescription_id INT PRIMARY KEY,
    appointment_id INT NOT NULL REFERENCES appointments(appointment_id) ON DELETE CASCADE,
    medicine VARCHAR(100) NOT NULL,
    dosage VARCHAR(50) NOT NULL,
    duration_days INT NOT NULL CHECK (duration_days > 0)
);

CREATE TABLE bills (
    bill_id INT PRIMARY KEY,
    patient_id INT NOT NULL REFERENCES patients(patient_id) ON DELETE CASCADE,
    amount NUMERIC(10, 2) NOT NULL CHECK (amount >= 0),
    bill_date DATE NOT NULL,
    status VARCHAR(20) NOT NULL CHECK (status IN ('Paid', 'Unpaid', 'Partial', 'Waived'))
);
""".strip()

    # 8 Departments (Dept 8 Endocrinology has 0 doctors)
    dept_rows = [
        (1, "Cardiology", 3),
        (2, "Neurology", 4),
        (3, "Orthopedics", 2),
        (4, "Pediatrics", 1),
        (5, "Dermatology", 2),
        (6, "General Medicine", 1),
        (7, "Oncology", 5),
        (8, "Endocrinology", 6),
    ]

    # 25 Realistic Doctors across Depts 1..7 unevenly (duplicate "Dr. Kavita Rao", tied fees)
    doctor_specs = [
        ("Dr. Kavita Rao", "Interventional Cardiologist", 1500.00, 1),
        ("Dr. Arvind Subramanian", "Cardiac Electrophysiologist", 1500.00, 1),
        ("Dr. Nitin Kulkarni", "Clinical Cardiologist", 1200.00, 1),
        ("Dr. Meera Krishnamurthy", "Pediatric Cardiologist", 1200.00, 1),
        ("Dr. Rameshwar Iyer", "Senior Cardiologist", 2000.00, 1),
        ("Dr. Priya Menon", "Stroke Neurologist", 1500.00, 2),
        ("Dr. Sanjay Deshpande", "Neurosurgeon", 2000.00, 2),
        ("Dr. Anjali Joshi", "Movement Disorder Specialist", 1200.00, 2),
        ("Dr. Vivek Malhotra", "Clinical Neurologist", 1200.00, 2),
        ("Dr. Suresh Kumar", "Joint Replacement Surgeon", 1200.00, 3),
        ("Dr. Harish Gowda", "Sports Orthopedist", 800.00, 3),
        ("Dr. Nandini Bhat", "Spine Specialist", 1200.00, 3),
        ("Dr. Kavita Rao", "Senior Pediatrician", 800.00, 4),
        ("Dr. Divya Sharma", "Neonatologist", 800.00, 4),
        ("Dr. Rahul Saxena", "Pediatric Pulmonologist", 800.00, 4),
        ("Dr. Sneha Chatterjee", "Cosmetic Dermatologist", 800.00, 5),
        ("Dr. Vikram Pillai", "Clinical Dermatologist", 500.00, 5),
        ("Dr. Ashok Verma", "Internal Medicine Physician", 500.00, 6),
        ("Dr. Geetha Narayanan", "Family Physician", 500.00, 6),
        ("Dr. Mohan Babu", "Preventive Medicine", 500.00, 6),
        ("Dr. Lakshmi Sundaram", "Diabetologist & Physician", 800.00, 6),
        ("Dr. Siddharth Jain", "Medical Oncologist", 1500.00, 7),
        ("Dr. Pooja Kapoor", "Senior Cardiologist", 1500.00, 1),
        ("Dr. Kiran Sengupta", "Neurologist", 2000.00, 2),
        ("Dr. Aarav Chopra", "Internal Medicine Consultant", 1200.00, 6),
    ]
    doc_rows = [(idx, name, spec, float(fee), did) for idx, (name, spec, fee, did) in enumerate(doctor_specs, start=1)]

    # 120 Realistic Patients (duplicate names + age 0 infant edge case)
    patient_names = _make_people_names(
        rng,
        120,
        [
            (1, "Amitabh Das"),
            (95, "Amitabh Das"),
            (2, "Pooja Verma"),
            (96, "Pooja Verma"),
        ],
    )
    cities = ["Chennai", "Coimbatore", "Madurai", "Bengaluru", "Kochi", "Hyderabad"]
    blood_groups = ["O+", "A+", "B+", "AB+", "O-", "A-", "B-", "AB-"]
    patient_rows = []
    for i in range(1, 121):
        age = 0 if i == 118 else rng.randint(4, 86)
        patient_rows.append((i, patient_names[i - 1], age, cities[(i * 3) % len(cities)], blood_groups[(i * 5) % len(blood_groups)]))

    # 300 Appointments: uneven across Patients 1..102 (18 patients 103..120 have 0 appointments!)
    # and Doctors 1..21 (Doctor 22 has exact 1 appt; 3 doctors 23..25 have 0 appointments!)
    per_pat_appts = _skewed_counts(rng, num_parents=120, total_children=300, zero_parents=18, one_parents=24, min_heavy=2)
    weighted_docs = [1, 1, 2, 3, 6, 7, 10, 11, 13, 14, 18, 18, 19, 19, 20, 21] + list(range(1, 22))
    appt_rows = []
    completed_appt_ids: List[int] = []
    aid = 1
    for pid, acnt in enumerate(per_pat_appts, start=1):
        for k in range(acnt):
            if aid == 300:
                did = 22
            else:
                did = rng.choice(weighted_docs) if k % 2 == 0 else rng.randint(1, 21)
            # Ensure strong majority Completed (~220) + Scheduled, Cancelled, No-Show (~80)
            r = (aid * 7 + k) % 10
            if r < 7:
                st = "Completed"
                completed_appt_ids.append(aid)
            elif r == 7:
                st = "Scheduled"
            elif r == 8:
                st = "Cancelled"
            else:
                st = "No-Show"
            appt_rows.append((aid, pid, did, f"2025-{1 + ((aid + k) % 10):02d}-{1 + ((aid * 3 + k) % 28):02d}", st))
            aid += 1

    # 350 Prescriptions: ONLY for Completed appointments (leave ~35 completed visits + all non-completed with 0 medicines!)
    rng.shuffle(completed_appt_ids)
    per_appt_rx = _skewed_counts(
        rng,
        num_parents=len(completed_appt_ids),
        total_children=350,
        zero_parents=35,
        one_parents=65,
        min_heavy=2,
    )
    meds = [
        ("Paracetamol 650mg", "1-0-1 after food", 5),
        ("Amoxicillin 500mg", "1-1-1 for infection", 7),
        ("Atorvastatin 20mg", "0-0-1 at bedtime", 30),
        ("Metformin 500mg SR", "1-0-1 before meals", 30),
        ("Pantoprazole 40mg", "1-0-0 empty stomach", 14),
        ("Azithromycin 500mg", "1-0-0 once daily", 3),
        ("Montelukast 10mg", "0-0-1 bedtime", 15),
        ("Losartan 50mg", "1-0-0 morning", 30),
        ("Levothyroxine 50mcg", "1-0-0 early morning", 60),
        ("Ibuprofen 400mg", "SOS pain relief", 5),
    ]
    presc_rows = []
    rx_id = 1
    for appt_id, rxcnt in zip(completed_appt_ids, per_appt_rx):
        for k in range(rxcnt):
            med, dosage, base_days = meds[(rx_id + k) % len(meds)]
            presc_rows.append((rx_id, appt_id, med, dosage, base_days))
            rx_id += 1

    # 200 Bills across patients 1..95 unevenly (25 patients 96..120 have 0 bills!)
    per_pat_bills = _skewed_counts(rng, num_parents=120, total_children=200, zero_parents=25, one_parents=35, min_heavy=2)
    bill_amounts = [1500.00, 1500.00, 3000.00, 3000.00, 4250.00, 6800.00, 12500.00, 850.00]
    bill_statuses = ["Paid", "Paid", "Paid", "Unpaid", "Partial", "Waived"]
    bill_rows = []
    bid = 1
    for pid, bcnt in enumerate(per_pat_bills, start=1):
        for k in range(bcnt):
            bst = bill_statuses[(bid + k) % len(bill_statuses)]
            amt = 0.00 if bst == "Waived" else bill_amounts[(bid + k) % len(bill_amounts)]
            bill_rows.append((bid, pid, amt, f"2025-{1 + ((bid + k) % 10):02d}-{1 + ((bid * 5 + k) % 28):02d}", bst))
            bid += 1

    rows_by_table = {
        "departments": dept_rows,
        "doctors": doc_rows,
        "patients": patient_rows,
        "appointments": appt_rows,
        "prescriptions": presc_rows,
        "bills": bill_rows,
    }

    seed_sql = "\n\n".join([
        _build_insert("departments", ["dept_id", "dept_name", "floor"], dept_rows),
        _build_insert("doctors", ["doctor_id", "name", "specialization", "consultation_fee", "dept_id"], doc_rows),
        _build_insert("patients", ["patient_id", "name", "age", "city", "blood_group"], patient_rows),
        _build_insert("appointments", ["appointment_id", "patient_id", "doctor_id", "appointment_date", "status"], appt_rows),
        _build_insert("prescriptions", ["prescription_id", "appointment_id", "medicine", "dosage", "duration_days"], presc_rows),
        _build_insert("bills", ["bill_id", "patient_id", "amount", "bill_date", "status"], bill_rows),
    ])

    return {
        "key": "hospital",
        "filename": "hospital_db.sql",
        "name": "Hospital Management Database",
        "badge": "Clinical & Billing",
        "description": "Hospital operations DB with 8 departments, 25 doctors, 120 patients, 300 appointments, 350 prescriptions, and 200 bills.",
        "schema_sql": schema_sql,
        "seed_sql": seed_sql,
        "edge_cases": [
            "Endocrinology department has 0 doctors; 3 oncology doctors (23..25) have 0 appointments",
            "18 patients have 0 appointments; 25 patients have 0 bills",
            "Prescriptions only issued on Completed visits (none on Cancelled/No-Show)",
            "Duplicate names (Dr. Kavita Rao across departments; Amitabh Das, Pooja Verma) & infant age 0",
            "Tied fees (500, 800, 1200, 1500), tied bills (1500, 3000), and Waived 0.00 bills",
        ],
        "table_names": ["departments", "doctors", "patients", "appointments", "prescriptions", "bills"],
        "table_row_counts": {t: len(r) for t, r in rows_by_table.items()},
        "_rows": rows_by_table,
    }


# ==============================================================================
# 5. BANKING DATABASE
# ==============================================================================
def _gen_banking_db() -> Dict[str, Any]:
    rng = random.Random(505)
    schema_sql = """
CREATE TABLE customers (
    customer_id INT PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    city VARCHAR(60) NOT NULL,
    kyc_verified BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE branches (
    branch_id INT PRIMARY KEY,
    branch_name VARCHAR(80) UNIQUE NOT NULL,
    city VARCHAR(60) NOT NULL,
    ifsc_code VARCHAR(16) UNIQUE NOT NULL
);

CREATE TABLE accounts (
    account_id INT PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
    branch_id INT NOT NULL REFERENCES branches(branch_id) ON DELETE RESTRICT,
    account_type VARCHAR(20) NOT NULL CHECK (account_type IN ('Savings', 'Current', 'Salary')),
    balance NUMERIC(14, 2) NOT NULL CHECK (balance >= 0)
);

CREATE TABLE transactions (
    transaction_id INT PRIMARY KEY,
    account_id INT NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
    type VARCHAR(15) NOT NULL CHECK (type IN ('Credit', 'Debit', 'Transfer')),
    txn_date DATE NOT NULL
);

CREATE TABLE loans (
    loan_id INT PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES customers(customer_id) ON DELETE CASCADE,
    branch_id INT REFERENCES branches(branch_id) ON DELETE SET NULL,
    amount NUMERIC(14, 2) NOT NULL CHECK (amount > 0),
    interest_rate NUMERIC(5, 2) NOT NULL CHECK (interest_rate > 0),
    status VARCHAR(20) NOT NULL CHECK (status IN ('Active', 'Closed', 'Defaulted'))
);

CREATE TABLE loan_payments (
    payment_id INT PRIMARY KEY,
    loan_id INT NOT NULL REFERENCES loans(loan_id) ON DELETE CASCADE,
    amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
    payment_date DATE NOT NULL
);
""".strip()

    # 6 Branches (Branch 6 Pune Shivajinagar has 0 accounts)
    branch_rows = [
        (1, "Mumbai Fort Branch", "Mumbai", "SAIB0001001"),
        (2, "Bengaluru Indiranagar Branch", "Bengaluru", "SAIB0001002"),
        (3, "Chennai Anna Nagar Branch", "Chennai", "SAIB0001003"),
        (4, "Hyderabad Banjara Hills Branch", "Hyderabad", "SAIB0001004"),
        (5, "Delhi Connaught Place Branch", "Delhi", "SAIB0001005"),
        (6, "Pune Shivajinagar Branch", "Pune", "SAIB0001006"),
    ]

    # 100 Realistic Customers
    cust_names = _make_people_names(
        rng,
        100,
        [
            (1, "Rohan Mehta"),
            (92, "Rohan Mehta"),
            (2, "Sneha Iyer"),
            (93, "Sneha Iyer"),
            (3, "Kiran Desai"),
            (94, "Kiran Desai"),
        ],
    )
    cities = ["Mumbai", "Bengaluru", "Chennai", "Hyderabad", "Delhi", "Pune"]
    cust_rows = []
    for i in range(1, 101):
        kyc = False if i % 14 == 0 or i >= 97 else True
        cust_rows.append((i, cust_names[i - 1], cities[(i * 3) % len(cities)], kyc))

    # 140 Accounts: uneven across Customers 1..88 (12 customers 89..100 have 0 accounts!)
    # Branches 1..4 weighted unevenly; Branch 5 has exactly 1 account; Branch 6 has 0 accounts!
    per_cust_accts = _skewed_counts(rng, num_parents=100, total_children=140, zero_parents=12, one_parents=50, min_heavy=2)
    weighted_branches = [1, 1, 1, 1, 2, 2, 2, 3, 3, 4]
    acct_types = ["Savings", "Salary", "Current"]
    tied_balances = [0.00, 0.00, 25000.00, 25000.00, 50000.00, 50000.00, 125000.00, 125000.00]
    acct_rows = []
    aid = 1
    for cid, acnt in enumerate(per_cust_accts, start=1):
        for k in range(acnt):
            bid = 5 if aid == 140 else rng.choice(weighted_branches)
            bal = tied_balances[aid - 1] if aid <= len(tied_balances) else float(rng.choice([0.00, 12500.00, 38450.00, 74200.00, 185000.00, 420500.00]))
            acct_rows.append((aid, cid, bid, acct_types[(aid + k) % 3], bal))
            aid += 1

    # 600 Transactions across Accounts 1..124 unevenly (16 accounts 125..140 dormant with 0 transactions!)
    per_acct_txns = _skewed_counts(rng, num_parents=140, total_children=600, zero_parents=16, one_parents=22, min_heavy=2)
    txn_types = ["Credit", "Debit", "Transfer"]
    txn_rows = []
    tid = 1
    for acc_id, tcnt in enumerate(per_acct_txns, start=1):
        for k in range(tcnt):
            amt = float(rng.choice([450.00, 1250.00, 3500.00, 8200.00, 15000.00, 25000.00, 48500.00, 75000.00]))
            txn_rows.append((tid, acc_id, amt, txn_types[(tid + k) % 3], f"2025-{1 + ((tid + k) % 10):02d}-{1 + ((tid * 5 + k) % 28):02d}"))
            tid += 1

    # 40 Loans across Customers 1..28 unevenly (72 customers 29..100 have 0 loans!)
    per_cust_loans = _skewed_counts(rng, num_parents=100, total_children=40, zero_parents=72, one_parents=20, min_heavy=2)
    loan_amounts = [100000.00, 100000.00, 250000.00, 250000.00, 500000.00, 500000.00, 750000.00, 1200000.00]
    loan_rows = []
    lid = 1
    for cid, lcnt in enumerate(per_cust_loans, start=1):
        for k in range(lcnt):
            bid = rng.choice(weighted_branches)
            lamt = loan_amounts[(lid + k) % len(loan_amounts)]
            rate = round(7.5 + ((lid % 5) * 1.15), 2)
            # First 8 loans Closed, 36..40 Defaulted/Active with 0 payments, middle Active/Defaulted
            if lid <= 8:
                lst = "Closed"
            elif lid >= 36:
                lst = "Defaulted" if lid >= 38 else "Active"
            else:
                lst = "Defaulted" if lid % 7 == 0 else "Active"
            loan_rows.append((lid, cid, bid, lamt, rate, lst))
            lid += 1

    # 200 Loan Payments across Loans 1..35 (Loans 36..40 have 0 payments!)
    # Consistency rule: SUM(loan_payments.amount WHERE loan_id = L) <= L.amount (and == L.amount for Closed!)
    per_loan_pays = _skewed_counts(rng, num_parents=40, total_children=200, zero_parents=5, one_parents=6, min_heavy=2)
    loan_pay_rows = []
    lpid = 1
    for loan_idx, pcnt in enumerate(per_loan_pays, start=1):
        if pcnt == 0:
            continue
        _, _, _, loan_amt, _, loan_status = loan_rows[loan_idx - 1]
        if loan_status == "Closed":
            target_total = loan_amt
        elif loan_status == "Defaulted":
            target_total = round(loan_amt * 0.35, 2)
        else:
            target_total = round(loan_amt * rng.uniform(0.25, 0.80), 2)

        # Split target_total into pcnt positive installments summing strictly to target_total
        base_inst = round(target_total / pcnt, 2)
        paid_so_far = 0.0
        for k in range(pcnt):
            if k == pcnt - 1:
                inst = round(target_total - paid_so_far, 2)
            else:
                inst = base_inst
            paid_so_far = round(paid_so_far + inst, 2)
            month = 1 + ((lpid + k) % 10)
            day = 1 + ((lpid * 3 + k) % 28)
            loan_pay_rows.append((lpid, loan_idx, inst, f"2025-{month:02d}-{day:02d}"))
            lpid += 1

    rows_by_table = {
        "customers": cust_rows,
        "branches": branch_rows,
        "accounts": acct_rows,
        "transactions": txn_rows,
        "loans": loan_rows,
        "loan_payments": loan_pay_rows,
    }

    seed_sql = "\n\n".join([
        _build_insert("customers", ["customer_id", "name", "city", "kyc_verified"], cust_rows),
        _build_insert("branches", ["branch_id", "branch_name", "city", "ifsc_code"], branch_rows),
        _build_insert("accounts", ["account_id", "customer_id", "branch_id", "account_type", "balance"], acct_rows),
        _build_insert("transactions", ["transaction_id", "account_id", "amount", "type", "txn_date"], txn_rows),
        _build_insert("loans", ["loan_id", "customer_id", "branch_id", "amount", "interest_rate", "status"], loan_rows),
        _build_insert("loan_payments", ["payment_id", "loan_id", "amount", "payment_date"], loan_pay_rows),
    ])

    return {
        "key": "banking",
        "filename": "banking_db.sql",
        "name": "Banking Database",
        "badge": "Accounts & Loans",
        "description": "Retail banking DB with 6 branches, 100 customers, 140 accounts, 600 transactions, 40 loans, and 200 loan payments.",
        "schema_sql": schema_sql,
        "seed_sql": seed_sql,
        "edge_cases": [
            "12 customers have 0 accounts; 72 customers have 0 loans; Pune branch has 0 accounts",
            "16 dormant accounts have 0 transactions; 5 loans have 0 repayments",
            "Closed loans paid 100% exactly; Active/Defaulted loan payments never exceed loan principal",
            "Zero-balance accounts (0.00), tied balances (25000, 50000, 125000), tied loan principals",
            "Duplicate customer names across cities (Rohan Mehta, Sneha Iyer, Kiran Desai) & kyc_verified=FALSE rows",
        ],
        "table_names": ["branches", "customers", "accounts", "transactions", "loans", "loan_payments"],
        "table_row_counts": {t: len(r) for t, r in rows_by_table.items()},
        "_rows": rows_by_table,
    }


# ==============================================================================
# VALIDATION, VERIFICATION & FILE EXPORT
# ==============================================================================
EXPECTED_ROW_COUNTS: Dict[str, Dict[str, int]] = {
    "student_management": {"departments": 6, "students": 120, "courses": 24, "enrollments": 360, "marks": 300, "attendance": 600},
    "employee_management": {"departments": 8, "job_roles": 12, "employees": 100, "projects": 20, "assignments": 180, "salaries": 300},
    "ecommerce": {"categories": 8, "customers": 100, "products": 60, "orders": 250, "order_items": 600, "payments": 250},
    "hospital": {"departments": 8, "doctors": 25, "patients": 120, "appointments": 300, "prescriptions": 350, "bills": 200},
    "banking": {"branches": 6, "customers": 100, "accounts": 140, "transactions": 600, "loans": 40, "loan_payments": 200},
}


def verify_sql_database(db_obj: Dict[str, Any]) -> Dict[str, Any]:
    """Verify exact row counts, PKs, FKs, uneven parent-child distribution, and domain consistency rules."""
    key = db_obj["key"]
    rows = db_obj["_rows"]
    expected = EXPECTED_ROW_COUNTS[key]
    checks: List[str] = []

    # 1. Row counts
    for tbl, exp_cnt in expected.items():
        actual = len(rows[tbl])
        if actual != exp_cnt:
            raise AssertionError(f"{key}.{tbl}: expected {exp_cnt} rows, got {actual}")
    checks.append("row_counts=OK")

    def _pk_set(tbl: str) -> set:
        pks = [r[0] for r in rows[tbl]]
        assert len(pks) == len(set(pks)), f"{key}.{tbl}: duplicate PK"
        return set(pks)

    def _check_fk(child_tbl: str, col_idx: int, parent_pks: set, allow_null: bool = False) -> Counter:
        cnt: Counter = Counter({pk: 0 for pk in parent_pks})
        for r in rows[child_tbl]:
            fk = r[col_idx]
            if fk is None:
                assert allow_null, f"{key}.{child_tbl}: unexpected NULL FK at col {col_idx}"
            else:
                assert fk in parent_pks, f"{key}.{child_tbl}: broken FK {fk}"
                cnt[fk] += 1
        return cnt

    def _assert_uneven(label: str, cnt: Counter, require_zero: bool = True, require_one: bool = True) -> None:
        vals = list(cnt.values())
        if require_zero:
            assert min(vals) == 0, f"{label}: expected some parents with 0 children, got min={min(vals)}"
        if require_one:
            assert 1 in vals, f"{label}: expected some parents with 1 child"
        assert max(vals) >= 4, f"{label}: expected multi-child parents (>=4), got max={max(vals)}"

    # 2. Per-DB FK + Consistency checks
    if key == "student_management":
        dept_pks = _pk_set("departments")
        stu_pks = _pk_set("students")
        crs_pks = _pk_set("courses")
        _pk_set("enrollments")
        _pk_set("marks")
        _pk_set("attendance")

        s_dept_cnt = _check_fk("students", 6, dept_pks, allow_null=True)
        _assert_uneven("student.dept->students", s_dept_cnt)
        _check_fk("courses", 4, dept_pks, allow_null=True)
        enr_s_cnt = _check_fk("enrollments", 1, stu_pks)
        enr_c_cnt = _check_fk("enrollments", 2, crs_pks)
        _assert_uneven("student->enrollments", enr_s_cnt)
        _assert_uneven("course->enrollments", enr_c_cnt)

        enrolled_pairs = {(r[1], r[2]) for r in rows["enrollments"]}
        assert len(enrolled_pairs) == len(rows["enrollments"]), "Duplicate (student_id, course_id) in enrollments"
        for m in rows["marks"]:
            assert (m[1], m[2]) in enrolled_pairs, f"Mark {m[0]} for unenrolled pair ({m[1]}, {m[2]})"
            assert 0 <= m[3] <= 100
        for a in rows["attendance"]:
            assert (a[1], a[2]) in enrolled_pairs, f"Attendance {a[0]} for unenrolled pair ({a[1]}, {a[2]})"
        checks.append("fks+marks_enrolled+attendance_enrolled+skew=OK")

    elif key == "employee_management":
        dept_pks = _pk_set("departments")
        role_pks = _pk_set("job_roles")
        emp_pks = _pk_set("employees")
        proj_pks = _pk_set("projects")
        _pk_set("assignments")
        _pk_set("salaries")

        _assert_uneven("emp.dept->employees", _check_fk("employees", 4, dept_pks, allow_null=True))
        _assert_uneven("emp.role->employees", _check_fk("employees", 5, role_pks, allow_null=True))
        mgr_cnt = _check_fk("employees", 6, emp_pks, allow_null=True)
        assert any(r[6] is None for r in rows["employees"]), "Expected NULL manager_id top managers"
        assert max(mgr_cnt.values()) >= 4
        _check_fk("projects", 2, dept_pks, allow_null=True)
        _assert_uneven("emp->assignments", _check_fk("assignments", 1, emp_pks))
        _assert_uneven("proj->assignments", _check_fk("assignments", 2, proj_pks))
        assert len({(r[1], r[2]) for r in rows["assignments"]}) == len(rows["assignments"])
        _assert_uneven("emp->salaries", _check_fk("salaries", 1, emp_pks))
        checks.append("fks+null_managers+skew=OK")

    elif key == "ecommerce":
        cat_pks = _pk_set("categories")
        cust_pks = _pk_set("customers")
        prod_pks = _pk_set("products")
        ord_pks = _pk_set("orders")
        _pk_set("order_items")
        _pk_set("payments")

        _check_fk("categories", 2, cat_pks, allow_null=True)
        _assert_uneven("cat->products", _check_fk("products", 4, cat_pks))
        _assert_uneven("cust->orders", _check_fk("orders", 1, cust_pks))
        _assert_uneven("order->items", _check_fk("order_items", 1, ord_pks))
        _assert_uneven("prod->items", _check_fk("order_items", 2, prod_pks))
        _check_fk("payments", 1, ord_pks)

        prod_prices = {r[0]: r[2] for r in rows["products"]}
        order_totals: Dict[int, float] = defaultdict(float)
        for _, oid, pid, qty, uprice in rows["order_items"]:
            assert uprice == prod_prices[pid], f"Order item unit_price mismatch for product {pid}"
            order_totals[oid] = round(order_totals[oid] + qty * uprice, 2)
        paid_totals: Dict[int, float] = defaultdict(float)
        for _, oid, amt, _, _ in rows["payments"]:
            paid_totals[oid] = round(paid_totals[oid] + amt, 2)
        for oid in ord_pks:
            assert round(paid_totals[oid], 2) == round(order_totals[oid], 2), (
                f"Order {oid} payment total {paid_totals[oid]} != item total {order_totals[oid]}"
            )
        checks.append("fks+payment_totals_match_orders+skew=OK")

    elif key == "hospital":
        dept_pks = _pk_set("departments")
        doc_pks = _pk_set("doctors")
        pat_pks = _pk_set("patients")
        appt_pks = _pk_set("appointments")
        _pk_set("prescriptions")
        _pk_set("bills")

        _assert_uneven("hosp.dept->doctors", _check_fk("doctors", 4, dept_pks))
        _assert_uneven("pat->appts", _check_fk("appointments", 1, pat_pks))
        _assert_uneven("doc->appts", _check_fk("appointments", 2, doc_pks))
        appt_rx_cnt = _check_fk("prescriptions", 1, appt_pks)
        assert min(appt_rx_cnt.values()) == 0 and max(appt_rx_cnt.values()) >= 4
        completed_ids = {r[0] for r in rows["appointments"] if r[4] == "Completed"}
        for rx in rows["prescriptions"]:
            assert rx[1] in completed_ids, f"Prescription {rx[0]} attached to non-Completed appointment {rx[1]}"
        _assert_uneven("pat->bills", _check_fk("bills", 1, pat_pks))
        checks.append("fks+completed_rx_only+skew=OK")

    elif key == "banking":
        br_pks = _pk_set("branches")
        cust_pks = _pk_set("customers")
        acct_pks = _pk_set("accounts")
        _pk_set("transactions")
        loan_pks = _pk_set("loans")
        _pk_set("loan_payments")

        _assert_uneven("cust->accounts", _check_fk("accounts", 1, cust_pks))
        _assert_uneven("branch->accounts", _check_fk("accounts", 2, br_pks))
        _assert_uneven("acct->txns", _check_fk("transactions", 1, acct_pks))
        _assert_uneven("cust->loans", _check_fk("loans", 1, cust_pks))
        _check_fk("loans", 2, br_pks, allow_null=True)
        _assert_uneven("loan->payments", _check_fk("loan_payments", 1, loan_pks))

        loan_paid: Dict[int, float] = defaultdict(float)
        for _, lid, amt, _ in rows["loan_payments"]:
            loan_paid[lid] = round(loan_paid[lid] + amt, 2)
        for lid, _, _, lamt, _, lstatus in rows["loans"]:
            paid = round(loan_paid[lid], 2)
            assert paid <= lamt, f"Loan {lid} overpaid: {paid} > {lamt}"
            if lstatus == "Closed":
                assert paid == lamt, f"Closed loan {lid} paid {paid} != {lamt}"
        checks.append("fks+loan_payments_within_principal+skew=OK")

    return {"key": key, "counts": expected, "checks": checks}


@lru_cache(maxsize=1)
def get_all_sql_databases() -> Dict[str, Dict[str, Any]]:
    builders = [
        _gen_student_management_db,
        _gen_employee_management_db,
        _gen_ecommerce_db,
        _gen_hospital_db,
        _gen_banking_db,
    ]
    out: Dict[str, Dict[str, Any]] = {}
    for fn in builders:
        db_obj = fn()
        verify_sql_database(db_obj)
        out[db_obj["key"]] = db_obj
    return out


def list_sql_database_summaries() -> List[Dict[str, Any]]:
    dbs = get_all_sql_databases()
    return [
        {
            "key": db["key"],
            "name": db["name"],
            "badge": db["badge"],
            "description": db["description"],
            "table_names": db["table_names"],
            "table_row_counts": db["table_row_counts"],
            "total_rows": sum(db["table_row_counts"].values()),
            "edge_cases": db["edge_cases"],
            "schema_sql": db["schema_sql"],
        }
        for db in dbs.values()
    ]


def get_sql_database_detail(db_key: str) -> Dict[str, Any] | None:
    db_obj = get_all_sql_databases().get(str(db_key or "").strip())
    if not db_obj:
        return None
    # Strip internal _rows tuple list when serializing API responses
    return {k: v for k, v in db_obj.items() if k != "_rows"}


def export_sql_files(output_dir: str | Path) -> List[Path]:
    """Generate .sql files (schema DDL + seed INSERTs) for all 5 databases, validate them, and print results."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    dbs = get_all_sql_databases()
    written: List[Path] = []
    for db in dbs.values():
        report = verify_sql_database(db)
        sql_path = out_path / db["filename"]
        full_sql = f"-- {db['name']} ({db['key']})\n\n{db['schema_sql']}\n\n{db['seed_sql']}\n"
        sql_path.write_text(full_sql, encoding="utf-8")
        written.append(sql_path)
        counts_str = ", ".join(f"{t}={c}" for t, c in report["counts"].items())
        print(f"[OK] {sql_path.name}: {counts_str} | checks={','.join(report['checks'])}")
    return written


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate and verify all 5 predefined PostgreSQL .sql files.")
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parents[2] / "sql_exports"),
        help="Output directory for generated .sql files",
    )
    args = parser.parse_args()
    files = export_sql_files(args.out)
    print(f"Generated and verified {len(files)} SQL files in {args.out}")
