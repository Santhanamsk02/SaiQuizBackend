import os
import tempfile
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Configure test SQLite database before importing app modules
_tmp_dir = tempfile.mkdtemp()
_test_db_path = os.path.join(_tmp_dir, "test_quizportal.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_test_db_path}"
os.environ["ENVIRONMENT"] = "development"

from app.db.session import Base, get_db  # noqa: E402
from app.db.init_db import init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    engine = create_engine(
        f"sqlite:///{_test_db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)

    Base.metadata.create_all(bind=engine)
    # Seed admin via init_db using app's session
    init_db()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _login(client: TestClient, email: str, password: str, expected_role: str):
    res = client.post(
        "/api/auth/login",
        json={"email": email, "password": password, "expected_role": expected_role},
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_full_quiz_portal_workflow(client: TestClient):
    # 1. Admin login
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # Wrong role login should fail
    bad_role = client.post(
        "/api/auth/login",
        json={"email": "admin@quizportal.com", "password": "Admin@12345", "expected_role": "student"},
    )
    assert bad_role.status_code == 403

    # 2. Admin adds two students using name, email, phone
    s1_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Aarav Mehta", "email": "aarav@example.com", "phone": "+91 9876543210"},
    )
    assert s1_res.status_code == 201, s1_res.text
    s1_data = s1_res.json()
    s1 = s1_data["student"]
    s1_password = s1_data["initial_password"]

    s2_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Priya Nair", "email": "priya@example.com", "phone": "+91 9123456789"},
    )
    assert s2_res.status_code == 201, s2_res.text
    s2_data = s2_res.json()
    s2 = s2_data["student"]
    s2_password = s2_data["initial_password"]

    # 3. Admin creates a quiz with all 4 question types
    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Computer Science Fundamentals",
            "description": "Covers MCQ, Fill-in-the-blank, Matching, and True/False.",
            "duration_minutes": 20,
            "passing_percentage": 50,
            "max_violations": 3,
            "shuffle_questions": False,
            "questions": [
                {
                    "question_type": "mcq",
                    "prompt": "Which data structure operates on FIFO?",
                    "marks": 2,
                    "payload": {
                        "options": ["Stack", "Queue", "Tree", "Graph"],
                        "correct_option_index": 1,
                    },
                },
                {
                    "question_type": "fillup",
                    "prompt": "HTTP stands for HyperText ___ Protocol.",
                    "marks": 2,
                    "payload": {
                        "accepted_answers": ["Transfer"],
                        "case_sensitive": False,
                    },
                },
                {
                    "question_type": "match",
                    "prompt": "Match the protocol to its default port.",
                    "marks": 4,
                    "payload": {
                        "pairs": [
                            {"left": "HTTP", "right": "80"},
                            {"left": "HTTPS", "right": "443"},
                        ]
                    },
                },
                {
                    "question_type": "true_false",
                    "prompt": "TCP guarantees ordered delivery of packets.",
                    "marks": 2,
                    "payload": {
                        "correct_answer": True,
                    },
                },
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz = quiz_res.json()
    assert quiz["total_marks"] == 10.0
    questions = quiz["questions"]

    # 4. Admin assigns quiz to both students
    assign_res = client.post(
        f"/api/admin/quizzes/{quiz['id']}/assign",
        headers=admin_headers,
        json={"student_ids": [s1["id"], s2["id"]]},
    )
    assert assign_res.status_code == 200, assign_res.text
    assert len(assign_res.json()["created"]) == 2

    # 5. Student 1 logs in, views allotted quizzes, starts attempt, submits answers
    s1_auth = _login(client, "aarav@example.com", s1_password, "student")
    s1_headers = {"Authorization": f"Bearer {s1_auth['access_token']}"}

    s1_list = client.get("/api/student/assignments", headers=s1_headers)
    assert s1_list.status_code == 200
    assert len(s1_list.json()) == 1
    s1_assignment_id = s1_list.json()[0]["assignment_id"]

    start_res = client.post(f"/api/student/assignments/{s1_assignment_id}/start", headers=s1_headers)
    assert start_res.status_code == 200, start_res.text
    attempt_data = start_res.json()
    attempt_id = attempt_data["attempt_id"]

    # Verify correct answers are NOT exposed in student question payload
    for q in attempt_data["questions"]:
        assert "correct_option_index" not in q["payload"]
        assert "accepted_answers" not in q["payload"]
        assert "correct_answer" not in q["payload"]
        assert "pairs" not in q["payload"]

    q_by_type = {q["question_type"]: q for q in attempt_data["questions"]}
    answers_payload = {
        str(q_by_type["mcq"]["id"]): {"selected_index": 1},  # 2/2
        str(q_by_type["fillup"]["id"]): {"text": "  transfer "},  # 2/2
        str(q_by_type["match"]["id"]): {"matches": {"0": "80", "1": "999"}},  # 2/4 (1 of 2 pairs)
        str(q_by_type["true_false"]["id"]): {"answer": True},  # 2/2
    }

    draft_res = client.patch(
        f"/api/student/attempts/{attempt_id}/answers",
        headers=s1_headers,
        json={"answers": answers_payload},
    )
    assert draft_res.status_code == 200

    submit_res = client.post(
        f"/api/student/attempts/{attempt_id}/submit",
        headers=s1_headers,
        json={"answers": answers_payload},
    )
    assert submit_res.status_code == 200, submit_res.text
    submitted = submit_res.json()
    assert submitted["score"] == 8.0
    assert submitted["max_score"] == 10.0
    assert submitted["percentage"] == 80.0
    assert submitted["passed"] is True

    # 6. Student 2 logs in and triggers 3 malpractice violations -> auto-termination
    s2_auth = _login(client, "priya@example.com", s2_password, "student")
    s2_headers = {"Authorization": f"Bearer {s2_auth['access_token']}"}
    s2_list = client.get("/api/student/assignments", headers=s2_headers).json()
    s2_assignment_id = s2_list[0]["assignment_id"]
    s2_start = client.post(f"/api/student/assignments/{s2_assignment_id}/start", headers=s2_headers).json()
    s2_attempt_id = s2_start["attempt_id"]

    v1 = client.post(
        f"/api/student/attempts/{s2_attempt_id}/violation",
        headers=s2_headers,
        json={"violation_type": "tab_switch", "details": "Switched tab"},
    ).json()
    assert v1["auto_submitted"] is False
    assert v1["violation_count"] == 1

    v2 = client.post(
        f"/api/student/attempts/{s2_attempt_id}/violation",
        headers=s2_headers,
        json={"violation_type": "fullscreen_exit", "details": "Exited fullscreen"},
    ).json()
    assert v2["auto_submitted"] is False
    assert v2["violation_count"] == 2

    v3 = client.post(
        f"/api/student/attempts/{s2_attempt_id}/violation",
        headers=s2_headers,
        json={"violation_type": "tab_switch", "details": "Switched tab again"},
    ).json()
    assert v3["auto_submitted"] is True
    assert v3["status"] == "terminated_malpractice"

    # 7. Admin views results of a certain quiz and results of a certain student
    quiz_results_res = client.get(f"/api/admin/results/quiz/{quiz['id']}", headers=admin_headers)
    assert quiz_results_res.status_code == 200, quiz_results_res.text
    qr = quiz_results_res.json()
    assert qr["summary"]["total_assigned"] == 2
    assert qr["summary"]["completed_count"] == 2
    assert qr["summary"]["terminated_count"] == 1

    student_results_res = client.get(f"/api/admin/results/student/{s1['id']}", headers=admin_headers)
    assert student_results_res.status_code == 200, student_results_res.text
    sr = student_results_res.json()
    assert sr["student"]["email"] == "aarav@example.com"
    assert len(sr["results"]) == 1
    assert sr["results"][0]["percentage"] == 80.0

    attempt_detail_res = client.get(f"/api/admin/results/attempt/{s2_attempt_id}", headers=admin_headers)
    assert attempt_detail_res.status_code == 200
    detail = attempt_detail_res.json()
    assert len(detail["violations"]) == 3
    assert detail["status"] == "terminated_malpractice"


def test_settings_supabase_url_normalization_and_validation(client: TestClient):
    from app.core.config import Settings

    s_postgres = Settings(
        DATABASE_URL="postgres://postgres.proj:secret@aws-0-ap-south-1.pooler.supabase.com:6543/postgres",
        _env_file=None,
    )
    assert s_postgres.normalized_database_url.startswith("postgresql+psycopg://")
    assert s_postgres.is_sqlite is False

    s_sqlite = Settings(DATABASE_URL="sqlite:///./quizportal.db", _env_file=None)
    assert s_sqlite.is_sqlite is True

    # Verify duplicate student email returns 409 Conflict
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}
    dup = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Duplicate", "email": "aarav@example.com", "phone": "+91 9000000000"},
    )
    assert dup.status_code == 409


def test_question_bank_excel_csv_upload_and_multi_attempt_random_subset(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Download sample CSV and XLSX templates
    csv_tpl = client.get("/api/admin/templates/questions.csv", headers=admin_headers)
    assert csv_tpl.status_code == 200
    assert "question_type" in csv_tpl.text

    xlsx_tpl = client.get("/api/admin/templates/questions.xlsx", headers=admin_headers)
    assert xlsx_tpl.status_code == 200
    assert len(xlsx_tpl.content) > 500

    # 2. Upload the downloaded XLSX template directly into Question Bank
    upload_res = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        data={"default_subject": "Computer Science", "default_topic": "Core"},
        files={
            "file": (
                "sample.xlsx",
                xlsx_tpl.content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert upload_res.status_code == 201, upload_res.text
    assert upload_res.json()["imported_count"] == 10

    # 3. Also upload CSV to Question Bank under another Subject/Topic
    csv_content = (
        "subject,topic,question_type,prompt,marks,option_a,option_b,option_c,option_d,correct_answer,case_sensitive,match_pairs\n"
        "Mathematics,Algebra,mcq,What is 3 * 4?,2,10,11,12,13,C,false,\n"
        "Mathematics,Algebra,fillup,The square root of 81 is ___.,2,,,,,9,false,\n"
    ).encode("utf-8")
    csv_upload = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        data={"default_subject": "Mathematics", "default_topic": "Algebra"},
        files={"file": ("algebra.csv", csv_content, "text/csv")},
    )
    assert csv_upload.status_code == 201, csv_upload.text
    assert csv_upload.json()["imported_count"] == 2

    # 4. Verify Question Bank returns grouped by Subject -> Topic
    bank_res = client.get("/api/admin/question-bank", headers=admin_headers)
    assert bank_res.status_code == 200
    bank_data = bank_res.json()
    assert bank_data["total_count"] >= 6
    subject_names = [g["subject"] for g in bank_data["groups"]]
    assert "Computer Science" in subject_names
    assert "Mathematics" in subject_names

    # 5. Create a quiz using items from Question Bank: 6-question pool, ask 3 per attempt, max 2 attempts
    bank_items = bank_data["items"][:6]
    quiz_questions = [
        {
            "question_type": item["question_type"],
            "prompt": item["prompt"],
            "marks": item["marks"],
            "payload": item["payload"],
            "bank_item_id": item["id"],
        }
        for item in bank_items
    ]

    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Random Pool & Multi-Attempt Quiz",
            "description": "Tests random subsetting and 2 attempts.",
            "duration_minutes": 15,
            "passing_percentage": 50,
            "max_violations": 3,
            "shuffle_questions": True,
            "questions_to_ask": 3,
            "max_attempts": 2,
            "questions": quiz_questions,
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz = quiz_res.json()
    assert quiz["question_count"] == 6
    assert quiz["effective_question_count"] == 3
    assert quiz["max_attempts"] == 2

    # 6. Create & assign student
    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Rohan Kapoor", "email": "rohan@example.com", "phone": "+91 9811112222"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]

    client.post(
        f"/api/admin/quizzes/{quiz['id']}/assign",
        headers=admin_headers,
        json={"student_ids": [st_id]},
    )

    st_auth = _login(client, "rohan@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}

    assignments = client.get("/api/student/assignments", headers=st_headers).json()
    assert len(assignments) == 1
    a_id = assignments[0]["assignment_id"]
    assert assignments[0]["max_attempts"] == 2
    assert assignments[0]["effective_question_count"] == 3

    # Attempt 1: gets 3 questions
    att1 = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert att1["attempt_number"] == 1
    assert len(att1["questions"]) == 3
    sub1 = client.post(
        f"/api/student/attempts/{att1['attempt_id']}/submit",
        headers=st_headers,
        json={"answers": {}},
    )
    assert sub1.status_code == 200
    assert sub1.json()["attempt_number"] == 1

    # Attempt 2: gets 3 random questions again
    att2 = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert att2["attempt_number"] == 2
    assert len(att2["questions"]) == 3
    sub2 = client.post(
        f"/api/student/attempts/{att2['attempt_id']}/submit",
        headers=st_headers,
        json={"answers": {}},
    )
    assert sub2.status_code == 200
    assert sub2.json()["attempt_number"] == 2

    # Attempt 3: should be rejected (409)
    att3 = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers)
    assert att3.status_code == 409

    # Verify Admin Quiz Results shows both attempts
    qr = client.get(f"/api/admin/results/quiz/{quiz['id']}", headers=admin_headers).json()
    assert len(qr["results"]) == 2
    assert {r["attempt_number"] for r in qr["results"]} == {1, 2}


def test_show_answer_single_select_lock_and_student_full_results(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # Create student
    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Meera Nair", "email": "meera@example.com", "phone": "+91 9822223333"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]

    # Create quiz with show_answer=True
    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Instant Feedback Practice Quiz",
            "description": "Single-select instant reveal mode",
            "duration_minutes": 15,
            "passing_percentage": 50,
            "max_violations": 3,
            "show_answer": True,
            "max_attempts": 1,
            "questions": [
                {
                    "question_type": "mcq",
                    "prompt": "Which planet is closest to the Sun?",
                    "marks": 2,
                    "payload": {
                        "options": ["Venus", "Mercury", "Mars", "Earth"],
                        "correct_option_index": 1,
                    },
                },
                {
                    "question_type": "true_false",
                    "prompt": "Sound travels faster than light.",
                    "marks": 2,
                    "payload": {"correct_answer": False},
                },
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz = quiz_res.json()
    assert quiz["show_answer"] is True

    client.post(
        f"/api/admin/quizzes/{quiz['id']}/assign",
        headers=admin_headers,
        json={"student_ids": [st_id]},
    )

    st_auth = _login(client, "meera@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}

    assignments = client.get("/api/student/assignments", headers=st_headers).json()
    assert assignments[0]["show_answer"] is True
    a_id = assignments[0]["assignment_id"]

    start = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert start["show_answer"] is True
    attempt_id = start["attempt_id"]
    q_mcq = next(q for q in start["questions"] if q["question_type"] == "mcq")
    q_tf = next(q for q in start["questions"] if q["question_type"] == "true_false")

    # Select WRONG option (0 = Venus) -> reveals correct option index (1 = Mercury) and locks it
    check_wrong = client.post(
        f"/api/student/attempts/{attempt_id}/check-answer",
        headers=st_headers,
        json={"question_id": q_mcq["id"], "answer": {"selected_index": 0}},
    )
    assert check_wrong.status_code == 200, check_wrong.text
    cw = check_wrong.json()
    assert cw["is_correct"] is False
    assert cw["correct_option_index"] == 1
    assert cw["locked"] is True
    assert cw["already_locked"] is False

    # Attempt to re-select RIGHT option (1 = Mercury) -> rejected/locked to original choice
    check_retry = client.post(
        f"/api/student/attempts/{attempt_id}/check-answer",
        headers=st_headers,
        json={"question_id": q_mcq["id"], "answer": {"selected_index": 1}},
    )
    assert check_retry.status_code == 200
    cr = check_retry.json()
    assert cr["already_locked"] is True
    assert cr["is_correct"] is False
    assert cr["student_answer"] == "Venus"

    # Select RIGHT answer for True/False (False)
    check_tf = client.post(
        f"/api/student/attempts/{attempt_id}/check-answer",
        headers=st_headers,
        json={"question_id": q_tf["id"], "answer": {"answer": False}},
    )
    assert check_tf.status_code == 200
    assert check_tf.json()["is_correct"] is True

    # Even if client tries submitting a changed answer for locked MCQ, backend keeps locked choice (0 pts for MCQ, 2 pts for TF)
    sub = client.post(
        f"/api/student/attempts/{attempt_id}/submit",
        headers=st_headers,
        json={
            "answers": {
                str(q_mcq["id"]): {"selected_index": 1},
                str(q_tf["id"]): {"answer": False},
            }
        },
    )
    assert sub.status_code == 200, sub.text
    sub_data = sub.json()
    assert sub_data["score"] == 2.0
    assert sub_data["max_score"] == 4.0
    assert sub_data["percentage"] == 50.0

    # Student Full Result Analysis endpoint
    all_res = client.get("/api/student/results", headers=st_headers)
    assert all_res.status_code == 200, all_res.text
    full = all_res.json()
    assert full["summary"]["total_quizzes_attended"] == 1
    assert full["summary"]["total_attempts"] == 1
    assert full["summary"]["average_percentage"] == 50.0
    assert len(full["by_question_type"]) == 2
    assert len(full["attempts"]) == 1
    assert full["attempts"][0]["quiz_title"] == "Instant Feedback Practice Quiz"


def test_custom_sections_coding_bank_sync_and_testcase_grading(client):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    coding_payload = {
        "title": "Two Sum",
        "topic": "Arrays & Hashing",
        "difficulty": "Easy",
        "description": "Given an integer array nums and target, return indices adding up to target.",
        "hint": "Track seen values in a HashMap.",
        "constraints": ["2 <= nums.length <= 10^4"],
        "example_testcases": [
            {
                "input": "nums = [2, 7, 11, 15], target = 9",
                "output": "[0, 1]",
                "explanation": "nums[0] + nums[1] == 9",
            }
        ],
        "method_definition": {
            "className": "Solution",
            "methodName": "twoSum",
            "returnType": "int[]",
            "params": [
                {"name": "nums", "type": "int[]"},
                {"name": "target", "type": "int"},
            ],
            "comparison": "unordered_int_array",
        },
        "solution": "class Solution { public int[] twoSum(int[] nums, int target) { return new int[]{0, 1}; } }",
        "input_testcases": [
            {"label": "Sample 1", "input": {"nums": [2, 7, 11, 15], "target": 9}, "expected": [0, 1], "is_sample": True},
            {"label": "Sample 2", "input": {"nums": [3, 2, 4], "target": 6}, "expected": [1, 2], "is_sample": True},
            {"label": "Hidden 1", "input": {"nums": [3, 3], "target": 6}, "expected": [0, 1], "is_sample": False},
            {"label": "Hidden 2", "input": {"nums": [-3, 4, 3, 90], "target": 0}, "expected": [0, 2], "is_sample": False},
        ],
    }

    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Java Sectioned Assessment",
            "description": "3 customizable sections including Java Coding.",
            "duration_minutes": 45,
            "passing_percentage": 50,
            "max_violations": 3,
            "shuffle_questions": False,
            "max_attempts": 1,
            "sections": [
                {
                    "id": "sec-1",
                    "title": "Section 1: MCQ & Fillup",
                    "description": "Core Java questions",
                    "allowed_types": ["mcq", "fillup"],
                },
                {
                    "id": "sec-2",
                    "title": "Section 2: Match & True/False",
                    "description": "Concepts",
                    "allowed_types": ["match", "true_false"],
                },
                {
                    "id": "sec-3",
                    "title": "Section 3: Java Coding",
                    "description": "LeetCode execution",
                    "allowed_types": ["coding"],
                },
            ],
            "questions": [
                {
                    "section_id": "sec-1",
                    "question_type": "mcq",
                    "prompt": "Which keyword inherits a class in Java?",
                    "marks": 2,
                    "payload": {"options": ["implements", "extends", "inherits", "super"], "correct_option_index": 1},
                },
                {
                    "section_id": "sec-2",
                    "question_type": "true_false",
                    "prompt": "Java strings are immutable.",
                    "marks": 2,
                    "payload": {"correct_answer": True},
                },
                {
                    "section_id": "sec-3",
                    "question_type": "coding",
                    "prompt": "Find two indices that sum to target.",
                    "marks": 10,
                    "payload": coding_payload,
                },
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz = quiz_res.json()
    assert len(quiz["sections"]) == 3
    coding_q = next(q for q in quiz["questions"] if q["question_type"] == "coding")
    assert coding_q["section_id"] == "sec-3"
    assert coding_q["bank_item_id"] is not None

    # Verify automatic save to Question Bank without duplicates
    bank_res = client.get("/api/admin/question-bank?question_type=coding", headers=admin_headers)
    assert bank_res.status_code == 200
    bank_items = bank_res.json()["items"]
    matched_bank = next((item for item in bank_items if item["id"] == coding_q["bank_item_id"]), None)
    assert matched_bank is not None
    assert matched_bank["subject"] == "Java Coding"
    assert matched_bank["topic"] == "Arrays & Hashing"

    # Assign and start student attempt
    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Vikram Coding", "email": "vikram.coding@example.com", "phone": "+91 9822224444"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]

    client.post(f"/api/admin/quizzes/{quiz['id']}/assign", headers=admin_headers, json={"student_ids": [st_id]})
    st_auth = _login(client, "vikram.coding@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}
    a_id = client.get("/api/student/assignments", headers=st_headers).json()[0]["assignment_id"]

    started = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert len(started["sections"]) == 3
    q_map = {q["question_type"]: q for q in started["questions"]}
    assert "solution" not in q_map["coding"]["payload"]
    assert len(q_map["coding"]["payload"]["test_cases"]) == 4

    # Submit 2 of 4 passed testcases on coding (5.0 / 10.0) + wrong MCQ (0/2) + right TF (2/2) = 7.0 / 14.0 (50%)
    submit = client.post(
        f"/api/student/attempts/{started['attempt_id']}/submit",
        headers=st_headers,
        json={
            "answers": {
                str(q_map["mcq"]["id"]): {"selected_index": 0},
                str(q_map["true_false"]["id"]): {"answer": True},
                str(q_map["coding"]["id"]): {
                    "code": "class Solution { public int[] twoSum(int[] nums, int target) { return new int[]{0,1}; } }",
                    "passed_count": 2,
                    "total_count": 4,
                    "test_results": [
                        {"index": 1, "passed": True},
                        {"index": 2, "passed": True},
                        {"index": 3, "passed": False},
                        {"index": 4, "passed": False},
                    ],
                },
            }
        },
    )
    assert submit.status_code == 200, submit.text
    res = submit.json()
    assert res["score"] == 7.0
    assert res["max_score"] == 14.0
    assert res["percentage"] == 50.0
    assert res["passed"] is True


def test_bulk_upload_coding_templates_xlsx_csv_docx(client):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Download .xlsx, .csv, and .docx sample templates (all include Two Sum coding question)
    xlsx_res = client.get("/api/admin/templates/questions.xlsx", headers=admin_headers)
    assert xlsx_res.status_code == 200

    csv_res = client.get("/api/admin/templates/questions.csv", headers=admin_headers)
    assert csv_res.status_code == 200

    docx_res = client.get("/api/admin/templates/questions.docx", headers=admin_headers)
    assert docx_res.status_code == 200
    assert "wordprocessingml.document" in docx_res.headers["content-type"]

    # 2. Upload .docx sample to Question Bank -> imports 4 coding (Two Sum, TreeNode, ListNode, List<List<String>>) + 1 MCQ
    up_docx = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        data={"default_subject": "Java Coding", "default_topic": "Arrays"},
        files={
            "file": (
                "coding_sample.docx",
                docx_res.content,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert up_docx.status_code == 201, up_docx.text
    docx_data = up_docx.json()
    assert docx_data["imported_count"] == 7
    predef_sql_docx = next(
        i for i in docx_data["items"] if i["question_type"] == "sql" and i["payload"].get("database_key") == "student_management"
    )
    assert predef_sql_docx["payload"]["database_name"] == "Student Management Database"
    assert predef_sql_docx["payload"]["input_testcases"][0]["use_predefined_seed"] is True
    coding_item = next(
        i for i in docx_data["items"] if i["question_type"] == "coding" and i["payload"]["title"] == "Two Sum"
    )
    assert coding_item["payload"]["title"] == "Two Sum"
    assert coding_item["payload"]["method_definition"]["methodName"] == "twoSum"
    assert coding_item["payload"]["method_definition"]["comparison"] == "unordered_int_array"
    assert len(coding_item["payload"]["input_testcases"]) == 3
    hidden_tc = next(tc for tc in coding_item["payload"]["input_testcases"] if not tc["is_sample"])
    assert hidden_tc["input"] == {"nums": [3, 3], "target": 6}
    assert hidden_tc["expected"] is None
    assert (
        coding_item["payload"]["example_testcases"][0]["image"]
        == "https://example.com/two-sum-example.png"
    )

    # 3. Upload .xlsx sample via parse-upload (coding question is auto-saved/deduplicated in bank)
    up_xlsx = client.post(
        "/api/admin/questions/parse-upload",
        headers=admin_headers,
        data={"default_subject": "Java", "default_topic": "General", "save_to_bank": "false"},
        files={
            "file": (
                "questions_sample.xlsx",
                xlsx_res.content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert up_xlsx.status_code == 200, up_xlsx.text
    xlsx_parsed = up_xlsx.json()
    assert xlsx_parsed["count"] == 10
    predef_sql_xlsx = next(
        q for q in xlsx_parsed["questions"] if q["question_type"] == "sql" and q["payload"].get("database_key") == "student_management"
    )
    assert predef_sql_xlsx["payload"]["schema_sql"] == ""
    assert predef_sql_xlsx["payload"]["input_testcases"][0]["use_predefined_seed"] is True
    xlsx_coding = next(
        q for q in xlsx_parsed["questions"] if q["question_type"] == "coding" and q["payload"]["title"] == "Two Sum"
    )
    assert xlsx_coding["bank_item_id"] is not None
    assert len(xlsx_coding["payload"]["input_testcases"]) == 3

    # 4. Upload .csv sample via parse-upload -> parses all 10 rows including predefined DB + custom sql cleanly
    up_csv = client.post(
        "/api/admin/questions/parse-upload",
        headers=admin_headers,
        data={"default_subject": "Java", "default_topic": "General", "save_to_bank": "false"},
        files={"file": ("questions_sample.csv", csv_res.content, "text/csv")},
    )
    assert up_csv.status_code == 200, up_csv.text
    assert up_csv.json()["count"] == 10


def test_coding_show_answer_returns_only_failing_testcases(client):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Coding Instant Check Quiz",
            "duration_minutes": 30,
            "passing_percentage": 50,
            "max_violations": 3,
            "show_answer": True,
            "questions": [
                {
                    "question_type": "coding",
                    "prompt": "Return sum of two integers.",
                    "marks": 10,
                    "payload": {
                        "title": "Add Two",
                        "topic": "Math",
                        "difficulty": "Easy",
                        "description": "Add a and b.",
                        "method_definition": {
                            "className": "Solution",
                            "methodName": "add",
                            "returnType": "int",
                            "params": [{"name": "a", "type": "int"}, {"name": "b", "type": "int"}],
                        },
                        "solution": "class Solution { public int add(int a, int b) { return a + b; } }",
                        "input_testcases": [
                            {"label": "Sample 1", "input": {"a": 1, "b": 2}, "expected": 3, "is_sample": True},
                            {"label": "Hidden Edge", "input": {"a": -5, "b": 2}, "expected": -3, "is_sample": False},
                        ],
                    },
                }
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz_id = quiz_res.json()["id"]

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Sonia Dev", "email": "sonia.dev@example.com", "phone": "+91 9844445555"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]

    client.post(f"/api/admin/quizzes/{quiz_id}/assign", headers=admin_headers, json={"student_ids": [st_id]})
    st_auth = _login(client, "sonia.dev@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}
    a_id = client.get("/api/student/assignments", headers=st_headers).json()[0]["assignment_id"]
    started = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    q_id = started["questions"][0]["id"]

    check = client.post(
        f"/api/student/attempts/{started['attempt_id']}/check-answer",
        headers=st_headers,
        json={
            "question_id": q_id,
            "answer": {
                "code": "class Solution { public int add(int a, int b) { return 3; } }",
                "passed_count": 1,
                "total_count": 2,
                "test_results": [
                    {"index": 1, "label": "Sample 1", "is_sample": True, "passed": True, "status": "Passed"},
                    {"index": 2, "label": "Hidden Edge", "is_sample": False, "passed": False, "status": "Wrong Answer"},
                ],
            },
        },
    )
    assert check.status_code == 200, check.text
    body = check.json()
    assert body["is_correct"] is False
    assert body["earned_marks"] == 5.0
    # Must NOT return the full Java code string; returns failing_testcases instead
    assert isinstance(body["correct_answer"], dict)
    failing = body["correct_answer"]["failing_testcases"]
    assert len(failing) == 1
    assert failing[0]["label"] == "Hidden Edge"
    assert failing[0]["is_sample"] is False
    assert "return a + b" not in str(body["correct_answer"])


def test_random_type_based_sections_insufficient_validation_and_qb_pagination(client):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Verify Question Bank pagination works cleanly
    qb_page1 = client.get("/api/admin/question-bank?page=1&page_size=10", headers=admin_headers)
    assert qb_page1.status_code == 200, qb_page1.text
    qb_p1 = qb_page1.json()
    assert qb_p1["page"] == 1
    assert qb_p1["page_size"] == 10
    assert len(qb_p1["items"]) <= 10
    assert qb_p1["total_count"] >= len(qb_p1["items"])

    pool_questions = [
        {"question_type": "mcq", "prompt": "MCQ 1", "marks": 1, "payload": {"options": ["A", "B"], "correct_option_index": 0}},
        {"question_type": "mcq", "prompt": "MCQ 2", "marks": 1, "payload": {"options": ["A", "B"], "correct_option_index": 1}},
        {"question_type": "fillup", "prompt": "Fill ___", "marks": 1, "payload": {"accepted_answers": ["ans"], "case_sensitive": False}},
        {"question_type": "true_false", "prompt": "TF 1", "marks": 1, "payload": {"correct_answer": True}},
        {"question_type": "true_false", "prompt": "TF 2", "marks": 1, "payload": {"correct_answer": False}},
    ]

    # 2. Insufficient questions for section -> 422
    bad_quiz = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Short Section Quiz",
            "duration_minutes": 20,
            "sections": [
                {"id": "s1", "title": "MCQ & Fillup", "allowed_types": ["mcq", "fillup"], "questions_to_ask": 5}
            ],
            "questions": pool_questions,
        },
    )
    assert bad_quiz.status_code == 422

    # 3. Valid random type-based sections (no manual section_id on questions)
    good_quiz = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Auto Sectioned Quiz",
            "duration_minutes": 20,
            "sections": [
                {"id": "s1", "title": "Sec 1 (MCQ/Fillup)", "allowed_types": ["mcq", "fillup"], "questions_to_ask": 2},
                {"id": "s2", "title": "Sec 2 (TF)", "allowed_types": ["true_false"], "questions_to_ask": 1},
            ],
            "questions": pool_questions,
        },
    )
    assert good_quiz.status_code == 201, good_quiz.text
    qz = good_quiz.json()
    assert qz["effective_question_count"] == 3

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Kiran Rao", "email": "kiran.rao@example.com", "phone": "+91 9855556666"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]
    client.post(f"/api/admin/quizzes/{qz['id']}/assign", headers=admin_headers, json={"student_ids": [st_id]})

    st_auth = _login(client, "kiran.rao@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}
    a_id = client.get("/api/student/assignments", headers=st_headers).json()[0]["assignment_id"]
    started = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert len(started["questions"]) == 3
    s1_qs = [q for q in started["questions"] if q["section_id"] == "s1"]
    s2_qs = [q for q in started["questions"] if q["section_id"] == "s2"]
    assert len(s1_qs) == 2
    assert len(s2_qs) == 1
    assert all(q["question_type"] in {"mcq", "fillup"} for q in s1_qs)
    assert all(q["question_type"] == "true_false" for q in s2_qs)


def test_repeat_only_failed_and_unseen_questions_across_attempts(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Ananya Iyer", "email": "ananya.iyer@example.com", "phone": "+91 9866667777"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]

    # 3-question quiz with max_attempts=3 and sections so we verify failed repeats and correct never repeats
    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Adaptive Retry Quiz",
            "duration_minutes": 20,
            "passing_percentage": 50,
            "max_attempts": 3,
            "sections": [
                {"id": "mcq_sec", "title": "MCQ Section", "allowed_types": ["mcq"], "questions_to_ask": 2},
                {"id": "tf_sec", "title": "TF Section", "allowed_types": ["true_false"], "questions_to_ask": 1},
            ],
            "questions": [
                {
                    "question_type": "mcq",
                    "prompt": "Retry MCQ Alpha",
                    "marks": 1,
                    "payload": {"options": ["Right", "Wrong"], "correct_option_index": 0},
                },
                {
                    "question_type": "mcq",
                    "prompt": "Retry MCQ Beta",
                    "marks": 1,
                    "payload": {"options": ["Right", "Wrong"], "correct_option_index": 0},
                },
                {
                    "question_type": "true_false",
                    "prompt": "Retry TF Gamma",
                    "marks": 1,
                    "payload": {"correct_answer": True},
                },
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz_id = quiz_res.json()["id"]

    client.post(f"/api/admin/quizzes/{quiz_id}/assign", headers=admin_headers, json={"student_ids": [st_id]})
    st_auth = _login(client, "ananya.iyer@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}
    a_id = client.get("/api/student/assignments", headers=st_headers).json()[0]["assignment_id"]

    # Attempt 1: answer MCQ Alpha RIGHT (0), MCQ Beta WRONG (1), TF Gamma RIGHT (True)
    att1 = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert len(att1["questions"]) == 3
    q_alpha = next(q for q in att1["questions"] if q["prompt"] == "Retry MCQ Alpha")
    q_beta = next(q for q in att1["questions"] if q["prompt"] == "Retry MCQ Beta")
    q_gamma = next(q for q in att1["questions"] if q["prompt"] == "Retry TF Gamma")

    sub1 = client.post(
        f"/api/student/attempts/{att1['attempt_id']}/submit",
        headers=st_headers,
        json={
            "answers": {
                str(q_alpha["id"]): {"selected_index": 0},
                str(q_beta["id"]): {"selected_index": 1},
                str(q_gamma["id"]): {"answer": True},
            }
        },
    )
    assert sub1.status_code == 200, sub1.text
    assert sub1.json()["score"] == 2.0

    # Attempt 2: only the failed question (MCQ Beta) should appear; Alpha & Gamma were already answered correctly!
    att2 = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert att2["attempt_number"] == 2
    served_prompts_2 = {q["prompt"] for q in att2["questions"]}
    assert served_prompts_2 == {"Retry MCQ Beta"}

    # Complete Attempt 2 getting Beta RIGHT -> now all 3 questions are mastered
    sub2 = client.post(
        f"/api/student/attempts/{att2['attempt_id']}/submit",
        headers=st_headers,
        json={"answers": {str(q_beta["id"]): {"selected_index": 0}}},
    )
    assert sub2.status_code == 200
    assert sub2.json()["score"] == 1.0

    # Attempt 3: since 100% of questions are already mastered, fallback safely serves a non-empty quiz
    att3 = client.post(f"/api/student/assignments/{a_id}/start", headers=st_headers).json()
    assert att3["attempt_number"] == 3
    assert len(att3["questions"]) == 3


def test_dsa_collections_and_node_signatures_supported(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # Verify creating coding questions with TreeNode, List<List<Integer>>, Set<Integer>, Map<String, Integer>, ListNode, Node
    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "DSA Structures Assessment",
            "duration_minutes": 45,
            "sections": [
                {"id": "dsa_sec", "title": "DSA Coding", "allowed_types": ["coding"], "questions_to_ask": 3},
            ],
            "questions": [
                {
                    "question_type": "coding",
                    "prompt": "Binary Tree Level Order Traversal",
                    "marks": 10,
                    "payload": {
                        "title": "Level Order Traversal",
                        "description": "Return level order traversal as List<List<Integer>>.",
                        "method_definition": {
                            "className": "Solution",
                            "methodName": "levelOrder",
                            "returnType": "List<List<Integer>>",
                            "params": [{"name": "root", "type": "TreeNode"}],
                            "comparison": "exact",
                        },
                        "solution": "import java.util.*; class Solution { public List<List<Integer>> levelOrder(TreeNode root) { return new ArrayList<>(); } }",
                        "input_testcases": [
                            {"label": "Sample 1", "input": {"root": [3, 9, 20, None, None, 15, 7]}, "expected": [[3], [9, 20], [15, 7]], "is_sample": True}
                        ],
                    },
                },
                {
                    "question_type": "coding",
                    "prompt": "Frequency Count & Unique Elements",
                    "marks": 10,
                    "payload": {
                        "title": "Group Frequencies",
                        "description": "Count frequencies across string list.",
                        "method_definition": {
                            "className": "Solution",
                            "methodName": "countFreq",
                            "returnType": "Map<String, Integer>",
                            "params": [{"name": "items", "type": "List<String>"}, {"name": "allowed", "type": "Set<String>"}],
                            "comparison": "unordered",
                        },
                        "solution": "import java.util.*; class Solution { public Map<String, Integer> countFreq(List<String> items, Set<String> allowed) { return new HashMap<>(); } }",
                        "input_testcases": [
                            {"label": "Sample 1", "input": {"items": ["a", "b", "a"], "allowed": ["a"]}, "expected": {"a": 2}, "is_sample": True}
                        ],
                    },
                },
                {
                    "question_type": "coding",
                    "prompt": "Clone Graph / Reverse ListNode",
                    "marks": 10,
                    "payload": {
                        "title": "Clone Graph",
                        "description": "Clone undirected graph.",
                        "method_definition": {
                            "className": "Solution",
                            "methodName": "cloneGraph",
                            "returnType": "Node",
                            "params": [{"name": "node", "type": "Node"}],
                        },
                        "solution": "import java.util.*; class Solution { public Node cloneGraph(Node node) { return node; } }",
                        "input_testcases": [
                            {"label": "Sample 1", "input": {"node": [[2, 4], [1, 3], [2, 4], [1, 3]]}, "expected": [[2, 4], [1, 3], [2, 4], [1, 3]], "is_sample": True}
                        ],
                    },
                },
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    created = quiz_res.json()
    assert len(created["questions"]) == 3
    # Verify TreeNode starter comment auto-generated cleanly
    tree_starter = created["questions"][0]["payload"]["method_definition"]["starter_code"]
    assert "class TreeNode" in tree_starter
    assert "return new ArrayList<>();" in tree_starter

    # Verify CSV bulk import with generic parameters containing commas e.g. Map<String, Integer>
    csv_body = (
        "question_type,prompt,marks,title,topic,difficulty,description,method_definition,solution,input_testcases\n"
        '"coding","Frequency Map",10,"Frequency Map","Hashing","Easy","Count words.","Map<String, Integer> wordCounts(List<String> words, Map<Integer, List<Integer>> graph) | comparison=unordered","import java.util.*; class Solution { public Map<String, Integer> wordCounts(List<String> words, Map<Integer, List<Integer>> graph) { return new HashMap<>(); } }","Case 1 | words=[""hi"",""hi""], graph={""1"":[2,3]} | expected={""hi"":2} | sample=true"'
    )
    imp = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        data={"default_subject": "DSA", "default_topic": "Hashing"},
        files={"file": ("dsa_bank.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert imp.status_code == 201, imp.text
    imp_data = imp.json()
    assert imp_data["imported_count"] == 1
    q_imp = imp_data["items"][0]["payload"]
    assert q_imp["method_definition"]["returnType"] == "Map<String, Integer>"
    assert q_imp["method_definition"]["params"] == [
        {"type": "List<String>", "name": "words"},
        {"type": "Map<Integer, List<Integer>>", "name": "graph"},
    ]


def test_student_coding_practice_module(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Vikram Das", "email": "vikram.das@example.com", "phone": "+91 9877778888"},
    )
    assert st_res.status_code == 201
    st_pw = st_res.json()["initial_password"]

    # Create 3 coding items in Question Bank across Easy (10m), Medium (20m), Hard (50m)
    problems_to_add = [
        {
            "subject": "DSA",
            "topic": "Strings",
            "question_type": "coding",
            "prompt": "Valid Anagram Practice",
            "marks": 10,
            "payload": {
                "title": "Valid Anagram Practice",
                "topic": "Strings",
                "subtopic": "Hashing",
                "difficulty": "Easy",
                "description": "Check if two strings are anagrams.",
                "method_definition": {
                    "className": "Solution",
                    "methodName": "isAnagram",
                    "returnType": "boolean",
                    "params": [{"name": "s", "type": "String"}, {"name": "t", "type": "String"}],
                },
                "solution": "class Solution { public boolean isAnagram(String s, String t) { return true; } }",
                "input_testcases": [
                    {"label": "S1", "input": {"s": "ab", "t": "ba"}, "expected": True, "is_sample": True},
                    {"label": "H1", "input": {"s": "ab", "t": "ac"}, "expected": False, "is_sample": False},
                ],
            },
        },
        {
            "subject": "DSA",
            "topic": "Strings",
            "question_type": "coding",
            "prompt": "Longest Substring Practice",
            "marks": 15,
            "payload": {
                "title": "Longest Substring Practice",
                "topic": "Strings",
                "subtopic": "Sliding Window",
                "difficulty": "Medium",
                "description": "Longest substring without repeating characters.",
                "method_definition": {
                    "className": "Solution",
                    "methodName": "lengthOfLongestSubstring",
                    "returnType": "int",
                    "params": [{"name": "s", "type": "String"}],
                },
                "solution": "class Solution { public int lengthOfLongestSubstring(String s) { return 3; } }",
                "input_testcases": [
                    {"label": "S1", "input": {"s": "abcabcbb"}, "expected": 3, "is_sample": True},
                ],
            },
        },
        {
            "subject": "DSA",
            "topic": "Trees",
            "question_type": "coding",
            "prompt": "Serialize Binary Tree Practice",
            "marks": 25,
            "payload": {
                "title": "Serialize Binary Tree Practice",
                "topic": "Trees",
                "subtopic": "BFS",
                "difficulty": "Hard",
                "description": "Traverse binary tree.",
                "method_definition": {
                    "className": "Solution",
                    "methodName": "maxDepth",
                    "returnType": "int",
                    "params": [{"name": "root", "type": "TreeNode"}],
                },
                "solution": "class Solution { public int maxDepth(TreeNode root) { return 0; } }",
                "input_testcases": [
                    {"label": "S1", "input": {"root": [3, 9, 20]}, "expected": 2, "is_sample": True},
                ],
            },
        },
    ]
    created_ids = []
    for item_body in problems_to_add:
        r = client.post("/api/admin/question-bank", headers=admin_headers, json=item_body)
        assert r.status_code == 201, r.text
        created_ids.append(r.json()["id"])

    st_auth = _login(client, "vikram.das@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}

    # List all practice questions and inspect summary + difficulty timer defaults
    all_list = client.get("/api/student/practice/questions", headers=st_headers)
    assert all_list.status_code == 200, all_list.text
    list_data = all_list.json()
    assert list_data["summary"]["total"] >= 3
    by_id = {q["id"]: q for q in list_data["questions"]}
    assert by_id[created_ids[0]]["recommended_minutes"] == 10  # Easy -> 10m
    assert by_id[created_ids[1]]["recommended_minutes"] == 20  # Medium -> 20m
    assert by_id[created_ids[2]]["recommended_minutes"] == 50  # Hard -> 50m

    # Filter by topic & subtopic
    sub_filtered = client.get(
        "/api/student/practice/questions?topic=Strings&subtopic=Sliding%20Window",
        headers=st_headers,
    ).json()
    assert len(sub_filtered["questions"]) == 1
    assert sub_filtered["questions"][0]["id"] == created_ids[1]

    # Save draft on Easy problem -> marks as attempted
    save_res = client.post(
        f"/api/student/practice/questions/{created_ids[0]}/save",
        headers=st_headers,
        json={"code": "class Solution { /* typing */ }", "elapsed_seconds": 35},
    )
    assert save_res.status_code == 200, save_res.text
    assert save_res.json()["status"] == "attempted"

    # Partial submit (1/2 passed) -> stays attempted
    part_sub = client.post(
        f"/api/student/practice/questions/{created_ids[0]}/submit",
        headers=st_headers,
        json={"code": "class Solution { /* partial */ }", "passed_count": 1, "total_count": 2, "elapsed_seconds": 90},
    )
    assert part_sub.status_code == 200
    assert part_sub.json()["status"] == "attempted"

    # Full submit (2/2 passed) -> becomes solved
    full_sub = client.post(
        f"/api/student/practice/questions/{created_ids[0]}/submit",
        headers=st_headers,
        json={"code": "class Solution { /* solved */ }", "passed_count": 2, "total_count": 2, "elapsed_seconds": 145},
    )
    assert full_sub.status_code == 200
    assert full_sub.json()["status"] == "solved"
    assert full_sub.json()["best_elapsed_seconds"] == 145

    # Verify status filter ("solved" / "unanswered") and topic stats
    solved_list = client.get(
        "/api/student/practice/questions?status_filter=solved&topic=Strings",
        headers=st_headers,
    ).json()
    assert any(q["id"] == created_ids[0] for q in solved_list["questions"])
    strings_topic = next(t for t in solved_list["topics"] if t["topic"] == "Strings")
    assert strings_topic["easy_solved"] >= 1
    assert strings_topic["medium_total"] >= 1

    # Save draft on 2nd problem so profile shows both recent_solved and recent_attempted
    client.post(
        f"/api/student/practice/questions/{created_ids[1]}/save",
        headers=st_headers,
        json={"code": "class Solution { /* wip */ }", "elapsed_seconds": 15},
    )

    prof = client.get("/api/student/profile", headers=st_headers)
    assert prof.status_code == 200, prof.text
    prof_data = prof.json()
    assert prof_data["student"]["email"] == "vikram.das@example.com"
    assert prof_data["rank"] >= 1
    assert prof_data["coding_summary"]["solved"] >= 1
    assert prof_data["coding_summary"]["attempted"] >= 1
    assert len(prof_data["heatmap"]) == 365
    assert prof_data["heatmap_stats"]["active_days"] >= 1
    assert "badges" not in prof_data
    assert len(prof_data["recent_solved"]) >= 1
    assert len(prof_data["recent_attempted"]) >= 1

    # Verify student can edit their own profile name & phone
    upd = client.patch(
        "/api/student/profile",
        headers=st_headers,
        json={"name": "Vikramaditya Das", "phone": "+91 9999988888"},
    )
    assert upd.status_code == 200, upd.text
    upd_data = upd.json()
    assert upd_data["student"]["name"] == "Vikramaditya Das"
    assert upd_data["student"]["phone"] == "+91 9999988888"

    # Mark solved problem for Revisit (purple) -> persists in summary and stays sticky across re-submit
    rev_res = client.patch(
        f"/api/student/practice/questions/{created_ids[0]}/status",
        headers=st_headers,
        json={"status": "revisit"},
    )
    assert rev_res.status_code == 200, rev_res.text
    assert rev_res.json()["status"] == "revisit"

    revisit_list = client.get(
        "/api/student/practice/questions?status_filter=revisit",
        headers=st_headers,
    )
    assert revisit_list.status_code == 200
    revisit_data = revisit_list.json()
    assert revisit_data["summary"]["revisit"] >= 1
    assert any(q["id"] == created_ids[0] for q in revisit_data["questions"])

    # Re-submitting 100% AC while flagged Revisit keeps Revisit status sticky
    sticky_sub = client.post(
        f"/api/student/practice/questions/{created_ids[0]}/submit",
        headers=st_headers,
        json={"code": "class Solution { /* revisited */ }", "passed_count": 2, "total_count": 2, "elapsed_seconds": 120},
    )
    assert sticky_sub.status_code == 200
    assert sticky_sub.json()["status"] == "revisit"
    assert sticky_sub.json()["best_elapsed_seconds"] == 120

    # Reset problem back to Unsolved ("unanswered") -> clears saved code & best progress
    reset_res = client.patch(
        f"/api/student/practice/questions/{created_ids[0]}/status",
        headers=st_headers,
        json={"status": "unanswered"},
    )
    assert reset_res.status_code == 200, reset_res.text
    reset_data = reset_res.json()
    assert reset_data["status"] == "unanswered"
    assert reset_data["last_code"] is None
    assert reset_data["best_passed_count"] == 0
    assert reset_data["best_elapsed_seconds"] is None
    assert reset_data["solved_at"] is None


def test_student_mcq_practice_module(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Meera Nair", "email": "meera.nair@example.com", "phone": "+91 9811122233"},
    )
    assert st_res.status_code == 201
    st_pw = st_res.json()["initial_password"]

    bank_items = [
        {
            "subject": "DBMS",
            "topic": "Normalization",
            "question_type": "mcq",
            "prompt": "Which normal form eliminates transitive dependency?",
            "marks": 2,
            "payload": {
                "options": ["1NF", "2NF", "3NF", "UNF"],
                "correct_option_index": 2,
            },
        },
        {
            "subject": "DBMS",
            "topic": "SQL Basics",
            "question_type": "fillup",
            "prompt": "Keyword used to remove duplicate rows in SQL SELECT:",
            "marks": 1,
            "payload": {
                "accepted_answers": ["DISTINCT"],
                "case_sensitive": False,
            },
        },
        {
            "subject": "Operating Systems",
            "topic": "Scheduling",
            "question_type": "match",
            "prompt": "Match scheduling algorithm with characteristic",
            "marks": 4,
            "payload": {
                "pairs": [
                    {"left": "Round Robin", "right": "Time Quantum"},
                    {"left": "SJF", "right": "Shortest Burst"},
                ],
            },
        },
        {
            "subject": "Operating Systems",
            "topic": "Deadlock",
            "question_type": "true_false",
            "prompt": "Circular wait is one of the four Coffman conditions for deadlock.",
            "marks": 1,
            "payload": {
                "correct_answer": True,
            },
        },
    ]

    item_ids = {}
    for body in bank_items:
        r = client.post("/api/admin/question-bank", headers=admin_headers, json=body)
        assert r.status_code == 201, r.text
        item_ids[body["question_type"]] = r.json()["id"]

    st_auth = _login(client, "meera.nair@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}

    # Verify list + filters by question_type, subject, and topic
    all_res = client.get("/api/student/mcq-practice/questions", headers=st_headers)
    assert all_res.status_code == 200, all_res.text
    all_data = all_res.json()
    assert all_data["summary"]["total"] >= 4
    assert "DBMS" in all_data["available_filters"]["subjects"]
    assert "Normalization" in all_data["available_filters"]["topics_by_subject"]["DBMS"]

    mcq_filtered = client.get(
        "/api/student/mcq-practice/questions?question_type=mcq&subject=DBMS&topic=Normalization",
        headers=st_headers,
    )
    assert mcq_filtered.status_code == 200
    mcq_rows = mcq_filtered.json()["questions"]
    assert any(q["id"] == item_ids["mcq"] for q in mcq_rows)
    assert all(q["question_type"] == "mcq" and q["subject"] == "DBMS" for q in mcq_rows)
    # Must not leak answer keys in question list payload
    mcq_item = next(q for q in mcq_rows if q["id"] == item_ids["mcq"])
    assert "correct_option_index" not in mcq_item["payload"]

    # Wrong MCQ selection -> status becomes "attempted"
    wrong_res = client.post(
        f"/api/student/mcq-practice/questions/{item_ids['mcq']}/check",
        headers=st_headers,
        json={"answer": {"selected_index": 0}},
    )
    assert wrong_res.status_code == 200, wrong_res.text
    wrong_data = wrong_res.json()
    assert wrong_data["is_correct"] is False
    assert wrong_data["status"] == "attempted"
    assert wrong_data["correct_option_index"] == 2

    # Correct MCQ selection -> status becomes "solved"
    right_res = client.post(
        f"/api/student/mcq-practice/questions/{item_ids['mcq']}/check",
        headers=st_headers,
        json={"answer": {"selected_index": 2}},
    )
    assert right_res.status_code == 200
    assert right_res.json()["is_correct"] is True
    assert right_res.json()["status"] == "solved"

    # Check fillup, match, and true_false answers
    fill_res = client.post(
        f"/api/student/mcq-practice/questions/{item_ids['fillup']}/check",
        headers=st_headers,
        json={"answer": {"text": "distinct"}},
    )
    assert fill_res.status_code == 200
    assert fill_res.json()["is_correct"] is True
    assert fill_res.json()["status"] == "solved"

    match_res = client.post(
        f"/api/student/mcq-practice/questions/{item_ids['match']}/check",
        headers=st_headers,
        json={"answer": {"matches": {"0": "Time Quantum", "1": "Shortest Burst"}}},
    )
    assert match_res.status_code == 200
    assert match_res.json()["is_correct"] is True
    assert match_res.json()["earned_marks"] == 4.0

    tf_res = client.post(
        f"/api/student/mcq-practice/questions/{item_ids['true_false']}/check",
        headers=st_headers,
        json={"answer": {"answer": True}},
    )
    assert tf_res.status_code == 200
    assert tf_res.json()["is_correct"] is True

    # Flag for Revisit (purple) -> remains sticky when re-checking, then Reset to Unsolved
    rev_res = client.patch(
        f"/api/student/mcq-practice/questions/{item_ids['mcq']}/status",
        headers=st_headers,
        json={"status": "revisit"},
    )
    assert rev_res.status_code == 200
    assert rev_res.json()["status"] == "revisit"

    recheck_res = client.post(
        f"/api/student/mcq-practice/questions/{item_ids['mcq']}/check",
        headers=st_headers,
        json={"answer": {"selected_index": 2}},
    )
    assert recheck_res.status_code == 200
    assert recheck_res.json()["status"] == "revisit"

    revisit_filtered = client.get(
        "/api/student/mcq-practice/questions?status_filter=revisit",
        headers=st_headers,
    ).json()
    assert any(q["id"] == item_ids["mcq"] for q in revisit_filtered["questions"])

    reset_res = client.patch(
        f"/api/student/mcq-practice/questions/{item_ids['mcq']}/status",
        headers=st_headers,
        json={"status": "unanswered"},
    )
    assert reset_res.status_code == 200
    assert reset_res.json()["status"] == "unanswered"
    assert reset_res.json()["last_answer"] is None
    assert reset_res.json()["is_correct"] is False


def test_explanation_and_is_practice_visibility(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Arjun Rao", "email": "arjun.rao@example.com", "phone": "+91 9822233344"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]

    # 1. Practice MCQ with explanation + Quiz-Only MCQ (is_practice=False) with explanation
    prac_res = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Algorithms",
            "topic": "Sorting",
            "question_type": "mcq",
            "prompt": "What is the average time complexity of Merge Sort?",
            "marks": 2,
            "is_practice": True,
            "payload": {
                "options": ["O(n)", "O(n log n)", "O(n^2)", "O(log n)"],
                "correct_option_index": 1,
                "explanation": "Merge Sort always divides the array in half and merges in linear time.",
            },
        },
    )
    assert prac_res.status_code == 201, prac_res.text
    prac_id = prac_res.json()["id"]
    assert prac_res.json()["is_practice"] is True
    assert "Merge Sort always divides" in prac_res.json()["payload"]["explanation"]

    quiz_only_res = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Algorithms",
            "topic": "Sorting",
            "question_type": "true_false",
            "prompt": "Quicksort worst-case time complexity is O(n^2).",
            "marks": 1,
            "is_practice": False,
            "payload": {
                "correct_answer": True,
                "explanation": "Worst case happens when pivots are consistently extreme elements.",
            },
        },
    )
    assert quiz_only_res.status_code == 201, quiz_only_res.text
    quiz_only_id = quiz_only_res.json()["id"]
    assert quiz_only_res.json()["is_practice"] is False

    # 2. Bulk CSV upload with explanation & is_practice columns
    csv_body = (
        "subject,topic,question_type,prompt,marks,option_a,option_b,option_c,option_d,correct_answer,case_sensitive,match_pairs,explanation,is_practice\n"
        'Algorithms,Graphs,fillup,Algorithm used for shortest paths without negative weights is ___.,1,,,,,Dijkstra,false,,Uses a min-priority queue for non-negative edge weights.,true\n'
        'Algorithms,Graphs,match,Match traversal to data structure,2,,,,,,,"BFS=Queue | DFS=Stack",BFS uses FIFO Queue while DFS uses LIFO Stack.,false\n'
    )
    up_res = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        files={"file": ("visibility.csv", csv_body.encode("utf-8"), "text/csv")},
        data={"default_subject": "Algorithms", "default_topic": "Graphs"},
    )
    assert up_res.status_code == 201, up_res.text
    uploaded_items = up_res.json()["items"]
    assert len(uploaded_items) == 2
    fill_up_item = next(i for i in uploaded_items if i["question_type"] == "fillup")
    match_up_item = next(i for i in uploaded_items if i["question_type"] == "match")
    assert fill_up_item["is_practice"] is True
    assert "priority queue" in fill_up_item["payload"]["explanation"]
    assert match_up_item["is_practice"] is False
    assert "FIFO Queue" in match_up_item["payload"]["explanation"]

    # 3. Student MCQ Practice lists only is_practice=True items and never leaks explanation upfront
    st_auth = _login(client, "arjun.rao@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}
    list_res = client.get("/api/student/mcq-practice/questions?subject=Algorithms", headers=st_headers)
    assert list_res.status_code == 200
    listed_ids = {q["id"] for q in list_res.json()["questions"]}
    assert prac_id in listed_ids
    assert fill_up_item["id"] in listed_ids
    assert quiz_only_id not in listed_ids
    assert match_up_item["id"] not in listed_ids

    prac_row = next(q for q in list_res.json()["questions"] if q["id"] == prac_id)
    assert "explanation" not in prac_row["payload"]

    # Direct check/status on Quiz-Only item must return 404 from practice API
    blocked = client.post(
        f"/api/student/mcq-practice/questions/{quiz_only_id}/check",
        headers=st_headers,
        json={"answer": {"answer": True}},
    )
    assert blocked.status_code == 404

    # Checking Practice item returns its explanation
    chk = client.post(
        f"/api/student/mcq-practice/questions/{prac_id}/check",
        headers=st_headers,
        json={"answer": {"selected_index": 1}},
    )
    assert chk.status_code == 200
    assert "Merge Sort always divides" in chk.json()["explanation"]

    # Admin can still toggle Quiz-Only item -> Practice enabled via PATCH
    toggled = client.patch(
        f"/api/admin/question-bank/{quiz_only_id}",
        headers=admin_headers,
        json={"is_practice": True},
    )
    assert toggled.status_code == 200
    assert toggled.json()["is_practice"] is True
    listed_after = client.get("/api/student/mcq-practice/questions?subject=Algorithms", headers=st_headers)
    assert quiz_only_id in {q["id"] for q in listed_after.json()["questions"]}

    # 4. Quiz using Quiz-Only (is_practice=False) item still works in quizzes & exposes explanation on submit/instant-check
    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Quiz Only Verification",
            "duration_minutes": 15,
            "passing_percentage": 50,
            "max_violations": 3,
            "show_answer": True,
            "max_attempts": 1,
            "questions": [
                {
                    "bank_item_id": match_up_item["id"],
                    "question_type": "match",
                    "prompt": match_up_item["prompt"],
                    "marks": 2,
                    "payload": match_up_item["payload"],
                }
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz_id = quiz_res.json()["id"]
    assign_res = client.post(
        f"/api/admin/quizzes/{quiz_id}/assign",
        headers=admin_headers,
        json={"student_ids": [st_id]},
    )
    assert assign_res.status_code == 200
    st_assignments = client.get("/api/student/assignments", headers=st_headers).json()
    assignment_id = next(a["assignment_id"] for a in st_assignments if a["quiz_id"] == quiz_id)
    start_res = client.post(f"/api/student/assignments/{assignment_id}/start", headers=st_headers)
    assert start_res.status_code == 200
    attempt_data = start_res.json()
    q_in_quiz = attempt_data["questions"][0]
    assert "FIFO Queue" in q_in_quiz["instant_key"]["explanation"]

    sub_res = client.post(
        f"/api/student/attempts/{attempt_data['attempt_id']}/submit",
        headers=st_headers,
        json={"answers": {str(q_in_quiz["id"]): {"matches": {"0": "Queue", "1": "Stack"}}}},
    )
    assert sub_res.status_code == 200
    assert "FIFO Queue" in sub_res.json()["graded_details"][0]["explanation"]


def test_question_bank_full_edit_and_bulk_delete(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # Create 3 items (MCQ, Fillup, Coding)
    q1 = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java",
            "topic": "Collections",
            "question_type": "mcq",
            "prompt": "Old MCQ prompt",
            "marks": 1,
            "is_practice": True,
            "payload": {
                "options": ["List", "Set", "Map", "Queue"],
                "correct_option_index": 0,
                "explanation": "Old explanation",
            },
        },
    ).json()

    q2 = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java",
            "topic": "Collections",
            "question_type": "fillup",
            "prompt": "FIFO structure is ___.",
            "marks": 2,
            "is_practice": False,
            "payload": {
                "accepted_answers": ["Queue"],
                "case_sensitive": False,
            },
        },
    ).json()

    q3 = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java Coding",
            "topic": "Arrays",
            "question_type": "coding",
            "prompt": "Double Value",
            "marks": 10,
            "is_practice": True,
            "payload": {
                "title": "Double Value",
                "description": "Return n * 2.",
                "topic": "Arrays",
                "difficulty": "Easy",
                "method_definition": {
                    "className": "Solution",
                    "methodName": "solve",
                    "returnType": "int",
                    "params": [{"name": "n", "type": "int"}],
                },
                "solution": "class Solution { public int solve(int n) { return n * 2; } }",
                "input_testcases": [
                    {"label": "Sample 1", "input": {"n": 3}, "expected": 6, "is_sample": True},
                ],
            },
        },
    ).json()

    # Full edit of MCQ (subject, topic, prompt, marks, options, correct index, explanation, is_practice)
    edit_res = client.patch(
        f"/api/admin/question-bank/{q1['id']}",
        headers=admin_headers,
        json={
            "subject": "Core Java",
            "topic": "Generics",
            "question_type": "mcq",
            "prompt": "Updated MCQ prompt",
            "marks": 4,
            "is_practice": False,
            "payload": {
                "options": ["ArrayList", "HashSet", "HashMap"],
                "correct_option_index": 2,
                "explanation": "HashMap stores key-value entries.",
            },
        },
    )
    assert edit_res.status_code == 200, edit_res.text
    edited = edit_res.json()
    assert edited["subject"] == "Core Java"
    assert edited["topic"] == "Generics"
    assert edited["prompt"] == "Updated MCQ prompt"
    assert edited["marks"] == 4.0
    assert edited["is_practice"] is False
    assert edited["payload"]["options"] == ["ArrayList", "HashSet", "HashMap"]
    assert edited["payload"]["correct_option_index"] == 2
    assert edited["payload"]["explanation"] == "HashMap stores key-value entries."

    # Invalid edit returns 422 cleanly
    bad_edit = client.patch(
        f"/api/admin/question-bank/{q1['id']}",
        headers=admin_headers,
        json={
            "question_type": "mcq",
            "payload": {"options": ["Only One"], "correct_option_index": 0},
        },
    )
    assert bad_edit.status_code == 422

    # Full edit of Coding question
    edit_coding = client.patch(
        f"/api/admin/question-bank/{q3['id']}",
        headers=admin_headers,
        json={
            "subject": "DSA",
            "topic": "Math",
            "question_type": "coding",
            "prompt": "Triple Value",
            "marks": 15,
            "payload": {
                "title": "Triple Value",
                "description": "Return n * 3.",
                "topic": "Math",
                "difficulty": "Medium",
                "hint": "Multiply by 3",
                "constraints": ["0 <= n <= 1000"],
                "method_definition": {
                    "className": "Solution",
                    "methodName": "solve",
                    "returnType": "int",
                    "params": [{"name": "n", "type": "int"}],
                },
                "solution": "class Solution { public int solve(int n) { return n * 3; } }",
                "input_testcases": [
                    {"label": "Sample 1", "input": {"n": 3}, "expected": 9, "is_sample": True},
                    {"label": "Hidden 1", "input": {"n": 5}, "expected": None, "is_sample": False},
                ],
            },
        },
    )
    assert edit_coding.status_code == 200, edit_coding.text
    assert edit_coding.json()["payload"]["title"] == "Triple Value"
    assert edit_coding.json()["payload"]["difficulty"] == "Medium"
    assert len(edit_coding.json()["payload"]["input_testcases"]) == 2

    # Bulk delete q1 and q2 while preserving q3
    bulk_del = client.post(
        "/api/admin/question-bank/bulk-delete",
        headers=admin_headers,
        json={"item_ids": [q1["id"], q2["id"]]},
    )
    assert bulk_del.status_code == 200, bulk_del.text
    assert bulk_del.json()["deleted_count"] == 2

    remaining = client.get("/api/admin/question-bank", headers=admin_headers).json()
    remaining_ids = {item["id"] for item in remaining["items"]}
    assert q1["id"] not in remaining_ids
    assert q2["id"] not in remaining_ids
    assert q3["id"] in remaining_ids


def test_mcq_practice_pagination_and_multiline_excel_prompt(client: TestClient):
    import io
    from openpyxl import Workbook

    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Divya Menon", "email": "divya.menon@example.com", "phone": "+91 9833344455"},
    )
    assert st_res.status_code == 201
    st_pw = st_res.json()["initial_password"]

    # Build .xlsx containing 27 questions including a multi-line Java output program prompt
    multiline_prompt = (
        "What is the output of the following Java code?\n"
        "int x = 5;_x000D_\n"
        "System.out.println(++x + x++);"
    )
    wb = Workbook()
    ws = wb.active
    ws.append([
        "subject", "topic", "question_type", "prompt", "marks",
        "option_a", "option_b", "option_c", "option_d", "correct_answer",
        "explanation", "is_practice",
    ])
    for idx in range(27):
        prompt_val = (
            multiline_prompt
            if idx == 0
            else f"Pagination Sample Output Question #{idx + 1}\nLine 2 value = {idx}"
        )
        ws.append([
            "Java Output", "Expressions", "mcq", prompt_val, 1,
            "11", "12", "13", "14", "B",
            "++x is 6, then x++ uses 6.\nSum is 12.", "true",
        ])
    buf = io.BytesIO()
    wb.save(buf)

    up_res = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        files={
            "file": (
                "multiline_27.xlsx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"default_subject": "Java Output", "default_topic": "Expressions"},
    )
    assert up_res.status_code == 201, up_res.text
    uploaded = up_res.json()["items"]
    assert len(uploaded) == 27
    first_prompt = uploaded[0]["prompt"]
    assert "\n" in first_prompt
    assert "_x000D_" not in first_prompt
    assert first_prompt.splitlines() == [
        "What is the output of the following Java code?",
        "int x = 5;",
        "System.out.println(++x + x++);",
    ]

    st_auth = _login(client, "divya.menon@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}

    # Verify default 25-per-page pagination on MCQ Practice endpoint
    p1 = client.get(
        "/api/student/mcq-practice/questions?subject=Java%20Output&page=1&page_size=25",
        headers=st_headers,
    )
    assert p1.status_code == 200, p1.text
    p1_data = p1.json()
    assert p1_data["total_count"] == 27
    assert p1_data["page"] == 1
    assert p1_data["page_size"] == 25
    assert p1_data["total_pages"] == 2
    assert len(p1_data["questions"]) == 25
    assert p1_data["questions"][0]["prompt"].splitlines() == [
        "What is the output of the following Java code?",
        "int x = 5;",
        "System.out.println(++x + x++);",
    ]

    p2 = client.get(
        "/api/student/mcq-practice/questions?subject=Java%20Output&page=2&page_size=25",
        headers=st_headers,
    )
    assert p2.status_code == 200
    p2_data = p2.json()
    assert p2_data["page"] == 2
    assert p2_data["total_pages"] == 2
    assert len(p2_data["questions"]) == 2


def test_coding_example_testcase_images_and_bank_get(client: TestClient):
    import io
    import zipfile

    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Kiran Patel", "email": "kiran.patel@example.com", "phone": "+91 9844455566"},
    )
    assert st_res.status_code == 201
    st_pw = st_res.json()["initial_password"]

    # 1. Create coding item with image URL in example_testcases and verify GET /question-bank/{id}
    img_url = "https://example.com/binary-tree-diagram.png"
    created = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java Coding",
            "topic": "Trees",
            "question_type": "coding",
            "prompt": "Invert Binary Tree Visual",
            "marks": 10,
            "payload": {
                "title": "Invert Binary Tree Visual",
                "description": "Invert a binary tree given its root.",
                "topic": "Trees",
                "difficulty": "Easy",
                "example_testcases": [
                    {
                        "input": "root = [4,2,7,1,3,6,9]",
                        "output": "[4,7,2,9,6,3,1]",
                        "explanation": "Swap children recursively.",
                        "image": img_url,
                    }
                ],
                "method_definition": {
                    "className": "Solution",
                    "methodName": "solve",
                    "returnType": "int",
                    "params": [{"name": "n", "type": "int"}],
                },
                "solution": "class Solution { public int solve(int n) { return n; } }",
                "input_testcases": [
                    {"label": "S1", "input": {"n": 1}, "expected": 1, "is_sample": True}
                ],
            },
        },
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]

    fetched = client.get(f"/api/admin/question-bank/{cid}", headers=admin_headers)
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["payload"]["example_testcases"][0]["image"] == img_url

    missing = client.get("/api/admin/question-bank/999999", headers=admin_headers)
    assert missing.status_code == 404

    # Student coding practice detail exposes the example image
    st_auth = _login(client, "kiran.patel@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}
    detail = client.get(f"/api/student/practice/questions/{cid}", headers=st_headers)
    assert detail.status_code == 200
    assert detail.json()["payload"]["example_testcases"][0]["image"] == img_url

    # 2. Verify .docx embedded image + inline Image: URL parsing in Example Testcases
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc```\x00\x00"
        b"\x00\x05\x00\x01\xa5\xf6E@\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rImg1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            'Target="media/sample.png"/>'
            "</Relationships>",
        )
        zf.writestr("word/media/sample.png", tiny_png)
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<w:body>"
            "<w:p><w:r><w:t>Question Type: coding</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Subject: Java Coding</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Topic: Graphs</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Title: Graph Embedded Visual</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Description: Traverse graph nodes.</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Example Testcases:</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Input: n = 3 | Output: 3 | Explanation: First diagram</w:t></w:r></w:p>"
            "<w:p><w:r><w:drawing><a:blip r:embed=\"rImg1\"/></w:drawing></w:r></w:p>"
            "<w:p><w:r><w:t>Input: n = 4 | Output: 4 | Explanation: Link diagram | Image: https://example.com/graph2.png</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Method Definition: int solve(int n)</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Solution: class Solution { public int solve(int n) { return n; } }</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Input Testcases: S1 | n=3 | expected=3 | sample=true</w:t></w:r></w:p>"
            "</w:body></w:document>",
        )

    up_docx = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        files={
            "file": (
                "visual_coding.docx",
                docx_buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"default_subject": "Java Coding", "default_topic": "Graphs"},
    )
    assert up_docx.status_code == 201, up_docx.text
    ex_cases = up_docx.json()["items"][0]["payload"]["example_testcases"]
    assert len(ex_cases) == 2
    assert ex_cases[0]["image"].startswith("data:image/png;base64,")
    assert ex_cases[1]["image"] == "https://example.com/graph2.png"


def test_sample_templates_include_and_parse_treenode_listnode_nested_lists(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Download and re-upload Sample .xlsx (includes Two Sum, TreeNode, ListNode, List<List<String>>)
    xlsx_dl = client.get("/api/admin/templates/questions.xlsx", headers=admin_headers)
    assert xlsx_dl.status_code == 200
    xlsx_up = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        files={
            "file": (
                "sample.xlsx",
                xlsx_dl.content,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"default_subject": "General", "default_topic": "General"},
    )
    assert xlsx_up.status_code == 201, xlsx_up.text
    xlsx_coding_titles = {
        item["payload"]["title"]
        for item in xlsx_up.json()["items"]
        if item["question_type"] == "coding"
    }
    assert {
        "Two Sum",
        "Binary Tree Level Order Traversal",
        "Reverse Linked List",
        "Group Anagrams",
    }.issubset(xlsx_coding_titles)

    # 2. Download and re-upload Sample .docx (includes TreeNode, ListNode, List<List<String>>, MCQ)
    docx_dl = client.get("/api/admin/templates/questions.docx", headers=admin_headers)
    assert docx_dl.status_code == 200
    docx_up = client.post(
        "/api/admin/question-bank/upload",
        headers=admin_headers,
        files={
            "file": (
                "sample.docx",
                docx_dl.content,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"default_subject": "General", "default_topic": "General"},
    )
    assert docx_up.status_code == 201, docx_up.text
    docx_coding_titles = {
        item["payload"]["title"]
        for item in docx_up.json()["items"]
        if item["question_type"] == "coding"
    }
    assert {
        "Two Sum",
        "Binary Tree Level Order Traversal",
        "Reverse Linked List",
        "Group Anagrams",
    }.issubset(docx_coding_titles)
    docx_sql = [
        item for item in docx_up.json()["items"] if item["question_type"] == "sql"
    ]
    assert len(docx_sql) == 2
    assert any(item["payload"].get("database_key") == "student_management" for item in docx_sql)
    assert any(
        "FOREIGN KEY" in item["payload"]["schema_sql"].upper()
        or "REFERENCES" in item["payload"]["schema_sql"].upper()
        for item in docx_sql
    )
    assert len(docx_sql[0]["payload"]["input_testcases"]) == 1
    assert len(docx_sql[1]["payload"]["input_testcases"]) == 3
    assert len(xlsx_up.json()["items"]) == 10
    assert len(docx_up.json()["items"]) == 7

    # 3. Verify complete Predefined SQL Schema documentation in both .xlsx and .docx templates
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(xlsx_dl.content))
    assert "Predefined SQL Schemas" in wb.sheetnames
    schema_ws = wb["Predefined SQL Schemas"]
    xlsx_schema_text = "\n".join(
        " | ".join(str(cell) for cell in row if cell is not None)
        for row in schema_ws.iter_rows(values_only=True)
    )
    for expected_token in (
        "student_management",
        "employee_management",
        "ecommerce",
        "hospital",
        "banking",
        "UNIQUE (student_id, course_id)",
        "UNIQUE (emp_id, project_id)",
        "CHECK (max_salary >= min_salary)",
        "employees(emp_id) ON DELETE SET NULL",
        "loan_payments",
    ):
        assert expected_token in xlsx_schema_text, f"Missing {expected_token} in xlsx schema sheet"

    with zipfile.ZipFile(io.BytesIO(docx_dl.content)) as zf:
        doc_root = ET.fromstring(zf.read("word/document.xml"))
    w_ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    doc_tables = doc_root.findall(".//w:tbl", w_ns)
    assert len(doc_tables) == 5
    docx_full_text = "".join(doc_root.itertext())
    for expected_token in (
        "student_management",
        "employee_management",
        "ecommerce",
        "hospital",
        "banking",
        "UNIQUE (student_id, course_id)",
        "UNIQUE (emp_id, project_id)",
        "CHECK (max_salary >= min_salary)",
        "employees(emp_id) ON DELETE SET NULL",
        "loan_payments",
    ):
        assert expected_token in docx_full_text, f"Missing {expected_token} in docx document"


def test_arbitrary_unrestricted_java_types_supported(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # Previously blocked arbitrary combinations should now be accepted seamlessly
    res = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java Coding",
            "topic": "Graphs & Trees",
            "question_type": "coding",
            "prompt": "Solve arbitrary generic & array structures.",
            "marks": 15,
            "payload": {
                "title": "Arbitrary Nested Return & Params",
                "difficulty": "Hard",
                "description": "Uses Map<String, List<TreeNode>>, char[][], Set<List<Integer>>, and ListNode[].",
                "example_testcases": [{"input": "grid=[[\"a\",\"b\"]]", "output": "{}"}],
                "method_definition": {
                    "className": "Solution",
                    "methodName": "solveComplex",
                    "returnType": "Map<String, List<TreeNode>>",
                    "params": [
                        {"name": "grid", "type": "char[][]"},
                        {"name": "lists", "type": "ListNode[]"},
                        {"name": "seen", "type": "Set<List<Integer>>"},
                        {"name": "flag", "type": "boolean[]"},
                    ],
                    "comparison": "exact",
                },
                "solution": "class Solution { public Map<String, List<TreeNode>> solveComplex(char[][] grid, ListNode[] lists, Set<List<Integer>> seen, boolean[] flag) { return new HashMap<>(); } }",
                "input_testcases": [
                    {
                        "label": "Sample 1",
                        "input": {"grid": [["a", "b"]], "lists": [[1, 2]], "seen": [[1, 2]], "flag": [True]},
                        "expected": {},
                        "is_sample": True,
                    }
                ],
            },
        },
    )
    assert res.status_code == 201, res.text
    created = res.json()
    assert created["payload"]["method_definition"]["returnType"] == "Map<String, List<TreeNode>>"
    assert "public class TreeNode" in created["payload"]["method_definition"]["starter_code"]
    assert "public class ListNode" in created["payload"]["method_definition"]["starter_code"]

    # Reject void parameters and invalid syntax injection
    bad = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java Coding",
            "topic": "Bad",
            "question_type": "coding",
            "prompt": "Bad sig",
            "marks": 5,
            "payload": {
                "title": "Bad",
                "difficulty": "Easy",
                "description": "Bad",
                "example_testcases": [],
                "method_definition": {
                    "className": "Solution",
                    "methodName": "bad",
                    "returnType": "int",
                    "params": [{"name": "x", "type": "void"}],
                },
                "solution": "class Solution { public int bad() { return 0; } }",
                "input_testcases": [{"label": "S1", "input": {}, "expected": 0, "is_sample": True}],
            },
        },
    )
    assert bad.status_code in (400, 422)


def test_sql_multitable_fk_constraints_grading_and_practice(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Admin creates a student & a multi-table FK SQL quiz with show_answer=True
    stu_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "SQL Learner", "email": "sqllearner@example.com", "phone": "9988776655"},
    )
    assert stu_res.status_code == 201, stu_res.text
    student_id = stu_res.json()["student"]["id"]
    student_pw = stu_res.json()["initial_password"]

    sql_payload = {
        "title": "Department Headcount with Foreign Keys",
        "topic": "Multi-Table JOIN",
        "difficulty": "Medium",
        "description": "Report dept_name and emp_count ordered by dept_name ASC.",
        "hint": "Use LEFT JOIN departments to employees.",
        "constraints": ["employees.dept_id references departments(id)"],
        "schema_sql": (
            "CREATE TABLE departments (id INT PRIMARY KEY, dept_name VARCHAR(60) UNIQUE NOT NULL);\n"
            "CREATE TABLE employees (id INT PRIMARY KEY, name VARCHAR(60) NOT NULL, "
            "dept_id INT NOT NULL REFERENCES departments(id) ON DELETE CASCADE);"
        ),
        "order_sensitive": True,
        "starter_code": "SELECT d.dept_name, COUNT(e.id) AS emp_count FROM departments d;",
        "solution": (
            "SELECT d.dept_name, COUNT(e.id) AS emp_count "
            "FROM departments d LEFT JOIN employees e ON e.dept_id = d.id "
            "GROUP BY d.id, d.dept_name ORDER BY d.dept_name ASC;"
        ),
        "example_testcases": [
            {"input": "departments=[(1,'Eng')], employees=[(1,'A',1)]", "output": "[('Eng', 1)]"}
        ],
        "input_testcases": [
            {
                "label": "Sample 1",
                "seed_sql": "INSERT INTO departments VALUES (1, 'Engineering'); INSERT INTO employees VALUES (10, 'Alice', 1);",
                "is_sample": True,
            },
            {
                "label": "Hidden Empty Dept",
                "seed_sql": "INSERT INTO departments VALUES (1, 'Eng'), (2, 'Legal'); INSERT INTO employees VALUES (10, 'Alice', 1);",
                "is_sample": False,
            },
        ],
    }

    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "PostgreSQL Assessment",
            "duration_minutes": 30,
            "passing_percentage": 50,
            "max_violations": 3,
            "show_answer": True,
            "sections": [
                {"id": "sec-sql", "title": "SQL Queries", "allowed_types": ["sql"], "questions_to_ask": 1}
            ],
            "questions": [
                {
                    "section_id": "sec-sql",
                    "question_type": "sql",
                    "prompt": "Department Headcount with Foreign Keys",
                    "marks": 10,
                    "payload": sql_payload,
                }
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    quiz_id = quiz_res.json()["id"]

    # Auto-synced to Question Bank as question_type="sql"
    qb_res = client.get("/api/admin/question-bank?question_type=sql", headers=admin_headers)
    assert qb_res.status_code == 200
    assert qb_res.json()["total_count"] >= 1
    sql_bank_item = next(
        it for it in qb_res.json()["items"] if it["payload"].get("title") == sql_payload["title"]
    )
    sql_bank_id = sql_bank_item["id"]

    assign_res = client.post(
        f"/api/admin/quizzes/{quiz_id}/assign",
        headers=admin_headers,
        json={"student_ids": [student_id]},
    )
    assert assign_res.status_code == 200, assign_res.text
    assignment_id = assign_res.json()["created"][0]["id"]

    # 2. Student logs in, views Practice Arena (includes sql problem!), and attends exam
    st_auth = _login(client, "sqllearner@example.com", student_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}

    practice_list = client.get("/api/student/practice/questions", headers=st_headers)
    assert practice_list.status_code == 200
    assert any(q["id"] == sql_bank_id and q["question_type"] == "sql" for q in practice_list.json()["questions"])

    practice_detail = client.get(f"/api/student/practice/questions/{sql_bank_id}", headers=st_headers)
    assert practice_detail.status_code == 200
    assert practice_detail.json()["question_type"] == "sql"
    assert "REFERENCES departments(id)" in practice_detail.json()["payload"]["schema_sql"]

    att = client.post(f"/api/student/assignments/{assignment_id}/start", headers=st_headers)
    assert att.status_code == 200
    att_data = att.json()
    q_view = att_data["questions"][0]
    assert q_view["question_type"] == "sql"
    assert "CREATE TABLE employees" in q_view["payload"]["schema_sql"]
    assert q_view["payload"]["reference_solution"] == sql_payload["solution"]

    # 3. Check-answer in show_answer mode keeps code unlocked & returns only failing dataset info
    chk = client.post(
        f"/api/student/attempts/{att_data['attempt_id']}/check-answer",
        headers=st_headers,
        json={
            "question_id": q_view["id"],
            "answer": {
                "code": "SELECT d.dept_name, COUNT(e.id) AS emp_count FROM departments d JOIN employees e ON e.dept_id = d.id GROUP BY d.dept_name;",
                "passed_count": 1,
                "total_count": 2,
                "overall_status": "Wrong Answer",
                "test_results": [
                    {"index": 1, "label": "Sample 1", "passed": True, "status": "Accepted"},
                    {"index": 2, "label": "Hidden Empty Dept", "passed": False, "status": "Wrong Answer"},
                ],
            },
        },
    )
    assert chk.status_code == 200, chk.text
    assert chk.json()["locked"] is False
    assert len(chk.json()["correct_answer"]["failing_testcases"]) == 1
    assert chk.json()["correct_answer"]["failing_testcases"][0]["label"] == "Hidden Empty Dept"

    # 4. Submit final SQL attempt with 1/2 passed -> 5.0/10 marks
    sub = client.post(
        f"/api/student/attempts/{att_data['attempt_id']}/submit",
        headers=st_headers,
        json={
            "answers": {
                str(q_view["id"]): {
                    "code": sql_payload["solution"],
                    "passed_count": 1,
                    "total_count": 2,
                    "overall_status": "Wrong Answer",
                    "test_results": [
                        {"index": 1, "passed": True},
                        {"index": 2, "passed": False},
                    ],
                }
            }
        },
    )
    assert sub.status_code == 200
    assert sub.json()["score"] == 5.0
    assert sub.json()["graded_details"][0]["correct_answer"] == sql_payload["solution"]


def test_predefined_sql_databases_endpoints_and_quiz_workflow(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. List all 5 predefined PostgreSQL databases with realistic uneven row counts
    list_res = client.get("/api/sql/databases", headers=admin_headers)
    assert list_res.status_code == 200, list_res.text
    dbs = list_res.json()["databases"]
    assert len(dbs) == 5
    by_key = {db["key"]: db for db in dbs}
    assert set(by_key.keys()) == {"student_management", "employee_management", "ecommerce", "hospital", "banking"}
    expected_counts = {
        "student_management": {"departments": 6, "students": 120, "courses": 24, "enrollments": 360, "marks": 300, "attendance": 600},
        "employee_management": {"departments": 8, "job_roles": 12, "employees": 100, "projects": 20, "assignments": 180, "salaries": 300},
        "ecommerce": {"categories": 8, "customers": 100, "products": 60, "orders": 250, "order_items": 600, "payments": 250},
        "hospital": {"departments": 8, "doctors": 25, "patients": 120, "appointments": 300, "prescriptions": 350, "bills": 200},
        "banking": {"branches": 6, "customers": 100, "accounts": 140, "transactions": 600, "loans": 40, "loan_payments": 200},
    }
    for k, exp in expected_counts.items():
        db = by_key[k]
        assert db["table_row_counts"] == exp
        assert db["total_rows"] == sum(exp.values())
        assert len(db["edge_cases"]) >= 3
        assert "CREATE TABLE" in db["schema_sql"]

    # 2. Fetch detail (schema_sql + seed_sql) for each DB, and 404 for unknown key
    for k in expected_counts:
        detail_res = client.get(f"/api/sql/databases/{k}", headers=admin_headers)
        assert detail_res.status_code == 200, f"Failed detail for {k}: {detail_res.text}"
        detail = detail_res.json()
        assert detail["key"] == k
        assert "INSERT INTO" in detail["seed_sql"]

    assert client.get("/api/sql/databases/unknown_db", headers=admin_headers).status_code == 404

    # 3. Admin creates an SQL quiz using database_key="employee_management" WITHOUT manual schema_sql or input_testcases
    ref_solution = (
        "SELECT e.emp_id, e.name, e.salary "
        "FROM Employees e "
        "WHERE e.manager_id IS NULL "
        "ORDER BY e.emp_id ASC;"
    )
    quiz_res = client.post(
        "/api/admin/quizzes",
        headers=admin_headers,
        json={
            "title": "Predefined Employee DB Assessment",
            "duration_minutes": 30,
            "passing_percentage": 50,
            "questions": [
                {
                    "question_type": "sql",
                    "prompt": "Find top-level managers with NULL manager_id",
                    "marks": 10,
                    "payload": {
                        "title": "Top Managers (NULL manager_id)",
                        "topic": "Self-Join & NULL Handling",
                        "difficulty": "Easy",
                        "description": "Return emp_id, name, and salary of all employees with manager_id IS NULL, ordered by emp_id ASC.",
                        "database_key": "employee_management",
                        "order_sensitive": True,
                        "solution": ref_solution,
                    },
                }
            ],
        },
    )
    assert quiz_res.status_code == 201, quiz_res.text
    created_quiz = quiz_res.json()
    q_payload = created_quiz["questions"][0]["payload"]
    assert q_payload["database_key"] == "employee_management"
    assert q_payload["database_name"] == "Employee Management Database"
    assert len(q_payload["input_testcases"]) == 1
    assert q_payload["input_testcases"][0]["use_predefined_seed"] is True

    # 4. Assign to student, student can fetch DB detail and start/submit quiz
    st_res = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Predef SQL Student", "email": "predefsql@example.com", "phone": "+91 9811112233"},
    )
    assert st_res.status_code == 201
    st_id = st_res.json()["student"]["id"]
    st_pw = st_res.json()["initial_password"]
    assign_res = client.post(
        f"/api/admin/quizzes/{created_quiz['id']}/assign",
        headers=admin_headers,
        json={"student_ids": [st_id]},
    )
    assignment_id = assign_res.json()["created"][0]["id"]

    st_auth = _login(client, "predefsql@example.com", st_pw, "student")
    st_headers = {"Authorization": f"Bearer {st_auth['access_token']}"}
    assert client.get("/api/sql/databases/employee_management", headers=st_headers).status_code == 200

    started = client.post(f"/api/student/assignments/{assignment_id}/start", headers=st_headers).json()
    st_q = started["questions"][0]
    assert st_q["payload"]["database_key"] == "employee_management"
    assert st_q["payload"]["database_name"] == "Employee Management Database"
    assert st_q["payload"]["test_cases"][0]["use_predefined_seed"] is True
    assert st_q["payload"]["reference_solution"] == ref_solution

    submit_res = client.post(
        f"/api/student/attempts/{started['attempt_id']}/submit",
        headers=st_headers,
        json={
            "answers": {
                str(st_q["id"]): {
                    "code": ref_solution,
                    "passed_count": 1,
                    "total_count": 1,
                    "overall_status": "Accepted",
                    "test_results": [{"index": 1, "passed": True, "status": "Accepted"}],
                }
            }
        },
    )
    assert submit_res.status_code == 200, submit_res.text
    assert submit_res.json()["score"] == 10.0

    # 5. Verify SQL Practice Arena vs Coding Practice Arena separation + database_key filter
    sql_practice = client.get("/api/student/practice/questions?question_type=sql", headers=st_headers)
    assert sql_practice.status_code == 200, sql_practice.text
    sql_data = sql_practice.json()
    assert len(sql_data["questions"]) >= 1
    assert all(q["question_type"] == "sql" for q in sql_data["questions"])
    assert "employee_management" in sql_data["available_filters"]["databases"]

    emp_sql_only = client.get(
        "/api/student/practice/questions?question_type=sql&database_key=employee_management",
        headers=st_headers,
    )
    assert emp_sql_only.status_code == 200
    assert len(emp_sql_only.json()["questions"]) >= 1
    assert all(q["database_key"] == "employee_management" for q in emp_sql_only.json()["questions"])

    coding_only = client.get("/api/student/practice/questions?question_type=coding", headers=st_headers)
    assert coding_only.status_code == 200
    assert all(q["question_type"] == "coding" for q in coding_only.json()["questions"])


def test_student_leaderboard_and_peer_profile(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Create two coding & SQL practice questions
    code_q = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java DSA",
            "topic": "Arrays",
            "question_type": "coding",
            "prompt": "Return sum of two numbers.",
            "marks": 10,
            "payload": {
                "title": "Leaderboard Sum",
                "difficulty": "Easy",
                "description": "Return a + b.",
                "method_definition": {
                    "className": "Solution",
                    "methodName": "addNums",
                    "returnType": "int",
                    "params": [{"name": "a", "type": "int"}, {"name": "b", "type": "int"}],
                },
                "solution": "class Solution { public int addNums(int a, int b) { return a + b; } }",
                "input_testcases": [{"label": "Sample", "input": {"a": 1, "b": 2}, "is_sample": True}],
            },
        },
    )
    assert code_q.status_code == 201, code_q.text
    code_q_id = code_q.json()["id"]

    sql_q = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "SQL",
            "topic": "SELECT",
            "question_type": "sql",
            "prompt": "List departments.",
            "marks": 10,
            "payload": {
                "title": "Leaderboard Depts",
                "difficulty": "Medium",
                "description": "List all departments ordered by dept_id.",
                "database_key": "student_management",
                "solution": "SELECT dept_id, dept_name FROM departments ORDER BY dept_id;",
            },
        },
    )
    assert sql_q.status_code == 201, sql_q.text
    sql_q_id = sql_q.json()["id"]

    # 2. Create two students
    s1 = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Alpha Coder", "email": "alpha@example.com", "phone": "+91 9000000001"},
    ).json()
    s2 = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "Beta Coder", "email": "beta@example.com", "phone": "+91 9000000002"},
    ).json()
    s1_id, s1_pw = s1["student"]["id"], s1["initial_password"]
    s2_id, s2_pw = s2["student"]["id"], s2["initial_password"]

    s1_headers = {"Authorization": f"Bearer {_login(client, 'alpha@example.com', s1_pw, 'student')['access_token']}"}
    s2_headers = {"Authorization": f"Bearer {_login(client, 'beta@example.com', s2_pw, 'student')['access_token']}"}

    # 3. Student 1 solves both Java & SQL problems; Student 2 solves 1
    assert client.post(
        f"/api/student/practice/questions/{code_q_id}/submit",
        headers=s1_headers,
        json={"code": "class Solution {}", "passed_count": 1, "total_count": 1, "overall_status": "Accepted", "elapsed_seconds": 30},
    ).status_code == 200
    assert client.post(
        f"/api/student/practice/questions/{sql_q_id}/submit",
        headers=s1_headers,
        json={"code": "SELECT dept_id, dept_name FROM departments ORDER BY dept_id;", "passed_count": 1, "total_count": 1, "overall_status": "Accepted", "elapsed_seconds": 45},
    ).status_code == 200
    assert client.post(
        f"/api/student/practice/questions/{code_q_id}/submit",
        headers=s2_headers,
        json={"code": "class Solution {}", "passed_count": 1, "total_count": 1, "overall_status": "Accepted", "elapsed_seconds": 50},
    ).status_code == 200

    # 4. Student 2 inspects the leaderboard
    lb_res = client.get("/api/student/leaderboard", headers=s2_headers)
    assert lb_res.status_code == 200, lb_res.text
    lb = lb_res.json()
    assert lb["current_student_id"] == s2_id
    assert lb["my_rank"] == 2
    assert lb["total_students"] >= 2
    by_id = {e["student_id"]: e for e in lb["entries"]}
    assert by_id[s1_id]["rank"] == 1
    assert by_id[s1_id]["total_solved"] == 2
    assert by_id[s1_id]["coding_solved"] == 1
    assert by_id[s1_id]["sql_solved"] == 1
    assert by_id[s1_id]["max_streak"] >= 1
    assert by_id[s1_id]["is_current_user"] is False
    assert by_id[s2_id]["is_current_user"] is True
    assert by_id[s2_id]["total_solved"] == 1

    # Search filter check
    filtered = client.get("/api/student/leaderboard?search=Alpha", headers=s2_headers).json()
    assert [e["student_id"] for e in filtered["entries"]] == [s1_id]

    # 5. Student 2 views Student 1's peer profile (private email/phone must remain hidden)
    peer_res = client.get(f"/api/student/leaderboard/{s1_id}/profile", headers=s2_headers)
    assert peer_res.status_code == 200, peer_res.text
    peer = peer_res.json()
    assert peer["student"]["id"] == s1_id
    assert peer["student"]["name"] == "Alpha Coder"
    assert peer["student"]["email"] is None
    assert peer["student"]["phone"] is None
    assert peer["rank"] == 1
    assert peer["coding_summary"]["solved"] == 2
    assert peer["heatmap_stats"]["max_streak"] >= 1

    # Own profile still retains email/phone
    own = client.get("/api/student/profile", headers=s1_headers).json()
    assert own["student"]["email"] == "alpha@example.com"
    assert own["student"]["phone"] == "+91 9000000001"


def test_lms_courses_blocks_question_bank_and_student_completion(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Seed a Question Bank Coding question & MCQ for course attachment
    bank_coding = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java DSA",
            "topic": "Arrays",
            "question_type": "coding",
            "prompt": "Find max element.",
            "marks": 10,
            "payload": {
                "title": "Max Array Value",
                "difficulty": "Easy",
                "description": "Return max element in array.",
                "method_definition": {
                    "className": "Solution",
                    "methodName": "findMax",
                    "returnType": "int",
                    "params": [{"name": "nums", "type": "int[]"}],
                },
                "solution": "class Solution { public int findMax(int[] nums) { return nums[0]; } }",
                "input_testcases": [{"label": "Sample", "input": {"nums": [1, 5, 2]}, "is_sample": True}],
            },
        },
    ).json()

    bank_mcq = client.post(
        "/api/admin/question-bank",
        headers=admin_headers,
        json={
            "subject": "Java DSA",
            "topic": "Complexity",
            "question_type": "mcq",
            "prompt": "Time complexity of binary search?",
            "marks": 2,
            "payload": {
                "options": ["O(1)", "O(log n)", "O(n)", "O(n^2)"],
                "correct_option_index": 1,
                "explanation": "Search space halves on every step.",
            },
        },
    ).json()

    # 2. Create published course (with full metadata) + draft course
    c_res = client.post(
        "/api/admin/courses",
        headers=admin_headers,
        json={
            "title": "Algorithms Mastery",
            "subtitle": "Block-based interactive algorithms track",
            "description": "Deep dive into searching, recursion, and asymptotics.",
            "thumbnail_url": "https://example.com/algo-thumb.png",
            "category": "DSA",
            "difficulty": "Intermediate",
            "learning_objectives": ["Master Binary Search", "Analyze Big-O bounds"],
            "prerequisites": ["Basic Java syntax"],
            "tags": ["algorithms", "dsa"],
            "estimated_hours": 6.0,
            "is_published": True,
        },
    )
    assert c_res.status_code == 201, c_res.text
    c_body = c_res.json()
    course_id = c_body["id"]
    assert c_body["thumbnail_url"] == "https://example.com/algo-thumb.png"
    assert c_body["learning_objectives"] == ["Master Binary Search", "Analyze Big-O bounds"]
    assert c_body["prerequisites"] == ["Basic Java syntax"]
    assert c_body["tags"] == ["algorithms", "dsa"]

    draft_res = client.post(
        "/api/admin/courses",
        headers=admin_headers,
        json={"title": "Hidden Draft Course", "is_published": False},
    )
    assert draft_res.status_code == 201
    draft_id = draft_res.json()["id"]

    # 3. Create Topic with multiple rich blocks & both Bank + Manual attached questions
    topic_res = client.post(
        f"/api/admin/courses/{course_id}/topics",
        headers=admin_headers,
        json={
            "title": "Searching & Big-O",
            "description": "Introduction to search algorithms.",
            "content_blocks": [
                {"id": "b1", "type": "heading", "data": {"level": "h1", "text": "Binary Search"}},
                {"id": "b2", "type": "definition", "data": {"term": "Binary Search", "definition": "Divide and conquer on sorted data."}},
                {"id": "b3", "type": "formula", "data": {"title": "Complexity", "expression": "T(n) = O(log n)"}},
                {"id": "b4", "type": "code", "data": {"language": "java", "code": "int mid = low + (high - low) / 2;"}},
                {"id": "b5", "type": "table", "data": {"headers": ["Op", "Time"], "rows": [["Search", "O(log n)"]]}},
                {"id": "b6", "type": "diagram", "data": {"diagram_type": "flowchart", "direction": "LR", "nodes": [{"id": "n1", "label": "Start"}], "edges": []}},
                {"id": "b7", "type": "quiz", "data": {"quiz_type": "multiple_select", "question": "Select sorted prerequisites:", "options": ["Sorted", "Random"], "correct_option_indices": [0]}},
            ],
            "attached_questions": [
                {
                    "id": "aq_1",
                    "source": "question_bank",
                    "bank_item_id": bank_mcq["id"],
                    "question_type": "mcq",
                    "prompt": bank_mcq["prompt"],
                    "marks": 2,
                },
                {
                    "id": "mq_1",
                    "source": "manual",
                    "question_type": "true_false",
                    "prompt": "Binary search requires sorted input.",
                    "marks": 1,
                    "payload": {"correct_answer": True, "explanation": "Sorting preserves monotonic order."},
                },
            ],
        },
    )
    assert topic_res.status_code == 201, topic_res.text
    topic_id = topic_res.json()["id"]

    # 4. Create Subtopic with remaining block types + linked Coding Question Bank question
    sub_res = client.post(
        f"/api/admin/courses/topics/{topic_id}/subtopics",
        headers=admin_headers,
        json={
            "title": "Practice Lab & Patterns",
            "content_blocks": [
                {"id": "s1", "type": "paragraph", "data": {"text": "**Important**: watch overflow!"}},
                {"id": "s2", "type": "image", "data": {"src": "https://example.com/tree.png", "caption": "Tree", "alt": "Tree"}},
                {"id": "s3", "type": "accordion", "data": {"items": [{"question": "Why mid formula?", "answer": "Avoids integer overflow."}]}},
                {"id": "s4", "type": "example", "data": {"input": "[1,3,5], 3", "output": "1", "explanation": "Found at index 1"}},
                {"id": "s5", "type": "interview_qa", "data": {"question": "Upper bound vs lower bound?", "answer": "Strict vs inclusive.", "difficulty": "Medium"}},
                {"id": "s6", "type": "callout", "data": {"variant": "tip", "title": "Tip", "text": "Use unsigned right shift or low + (high-low)/2."}},
                {"id": "s7", "type": "video", "data": {"url": "https://youtu.be/dQw4w9WgXcQ", "title": "Walkthrough", "description": "Visual trace"}},
                {"id": "s8", "type": "practice_task", "data": {"title": "Find Peak", "difficulty": "Medium", "problem": "Find peak element.", "constraints": ["n >= 1"], "test_cases": [{"input": "[1,2,1]", "output": "1"}]}},
                {"id": "s9", "type": "references", "data": {"title": "Further Reading", "items": [{"title": "CLRS Ch. 2", "url": "https://mitpress.mit.edu", "source": "Book", "note": "Classic invariants"}]}},
            ],
            "attached_questions": [
                {
                    "id": "aq_code",
                    "source": "question_bank",
                    "bank_item_id": bank_coding["id"],
                    "question_type": "coding",
                    "prompt": bank_coding["prompt"],
                    "marks": 10,
                }
            ],
        },
    )
    assert sub_res.status_code == 201, sub_res.text
    sub_id = sub_res.json()["id"]

    # 5. Student views published catalog (draft hidden), learns, marks units & course completed
    stu = client.post(
        "/api/admin/students",
        headers=admin_headers,
        json={"name": "LMS Learner", "email": "lms@example.com", "phone": "+91 9123456789"},
    ).json()
    stu_headers = {"Authorization": f"Bearer {_login(client, 'lms@example.com', stu['initial_password'], 'student')['access_token']}"}

    stu_catalog = client.get("/api/student/courses", headers=stu_headers)
    assert stu_catalog.status_code == 200
    stu_ids = {c["id"] for c in stu_catalog.json()}
    assert course_id in stu_ids
    assert draft_id not in stu_ids

    detail = client.get(f"/api/student/courses/{course_id}", headers=stu_headers)
    assert detail.status_code == 200, detail.text
    d = detail.json()
    assert len(d["topics"]) == 1
    assert len(d["topics"][0]["content_blocks"]) == 7
    assert len(d["topics"][0]["subtopics"][0]["content_blocks"]) == 9
    assert d["thumbnail_url"] == "https://example.com/algo-thumb.png"
    assert d["tags"] == ["algorithms", "dsa"]
    # Linked coding question from bank should be hydrated with test_cases + method_definition
    sub_coding_q = d["topics"][0]["subtopics"][0]["attached_questions"][0]
    assert sub_coding_q["question_type"] == "coding"
    assert len(sub_coding_q["payload"]["test_cases"]) == 1

    # Complete Topic (1/2 units -> 50%)
    p1 = client.post(
        f"/api/student/courses/{course_id}/progress",
        headers=stu_headers,
        json={"unit_type": "topic", "unit_id": topic_id, "is_completed": True},
    )
    assert p1.status_code == 200
    assert p1.json()["completed_units"] == 1
    assert p1.json()["total_units"] == 2
    assert p1.json()["progress_percentage"] == 50.0

    # Complete Subtopic (2/2 units -> 100%)
    p2 = client.post(
        f"/api/student/courses/{course_id}/progress",
        headers=stu_headers,
        json={"unit_type": "subtopic", "unit_id": sub_id, "is_completed": True},
    )
    assert p2.status_code == 200
    assert p2.json()["completed_units"] == 2
    assert p2.json()["progress_percentage"] == 100.0

    # Mark Course explicitly completed
    comp = client.post(
        f"/api/student/courses/{course_id}/complete",
        headers=stu_headers,
        json={"is_completed": True},
    )
    assert comp.status_code == 200
    assert comp.json()["is_completed"] is True
    assert comp.json()["completed_at"] is not None

    # 6. Topic Publish/Draft visibility + Drag-and-Drop Reorder API
    draft_topic = client.post(
        f"/api/admin/courses/{course_id}/topics",
        headers=admin_headers,
        json={"title": "Hidden Topic", "is_published": False},
    )
    assert draft_topic.status_code == 201, draft_topic.text
    draft_topic_id = draft_topic.json()["id"]

    # Student still sees only 1 published topic
    stu_after_draft = client.get(f"/api/student/courses/{course_id}", headers=stu_headers)
    assert len(stu_after_draft.json()["topics"]) == 1

    # Add second subtopic under first topic, publish second topic, and reorder both
    sub2_res = client.post(
        f"/api/admin/courses/topics/{topic_id}/subtopics",
        headers=admin_headers,
        json={"title": "Second Subtopic"},
    )
    assert sub2_res.status_code == 201
    sub2_id = sub2_res.json()["id"]

    pub_topic = client.patch(
        f"/api/admin/courses/topics/{draft_topic_id}",
        headers=admin_headers,
        json={"is_published": True},
    )
    assert pub_topic.status_code == 200
    assert pub_topic.json()["is_published"] is True

    reorder_res = client.put(
        f"/api/admin/courses/{course_id}/reorder",
        headers=admin_headers,
        json={
            "topic_ids": [draft_topic_id, topic_id],
            "subtopic_orders": {str(topic_id): [sub2_id, sub_id]},
        },
    )
    assert reorder_res.status_code == 200, reorder_res.text
    reordered = reorder_res.json()["topics"]
    assert [t["id"] for t in reordered] == [draft_topic_id, topic_id]
    assert [s["id"] for s in reordered[1]["subtopics"]] == [sub2_id, sub_id]


def test_course_content_blocks_sample_docx_and_upload(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    # 1. Download Sample Content Blocks .docx Template
    tpl_res = client.get("/api/admin/courses/templates/content-blocks.docx", headers=admin_headers)
    assert tpl_res.status_code == 200
    assert tpl_res.content[:2] == b"PK"

    # 2. Upload the downloaded sample .docx directly -> all 14 content block types should parse (no quiz/practice_task)
    up_res = client.post(
        "/api/admin/courses/parse-blocks-doc",
        headers=admin_headers,
        files={
            "file": (
                "quizportal_content_blocks_template.docx",
                tpl_res.content,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert up_res.status_code == 200, up_res.text
    body = up_res.json()
    assert body["imported_count"] == 14
    parsed_types = [b["type"] for b in body["blocks"]]
    assert parsed_types == [
        "heading",
        "paragraph",
        "definition",
        "callout",
        "image",
        "code",
        "table",
        "accordion",
        "example",
        "interview_qa",
        "diagram",
        "formula",
        "video",
        "references",
    ]
    assert "quiz" not in parsed_types
    assert "practice_task" not in parsed_types

    # Verify structured parsing details for complex blocks
    blocks_by_type = {b["type"]: b["data"] for b in body["blocks"]}
    assert blocks_by_type["code"]["language"] == "java"
    assert "class Solution" in blocks_by_type["code"]["code"]
    assert len(blocks_by_type["table"]["headers"]) == 5
    assert len(blocks_by_type["table"]["rows"]) == 3
    assert len(blocks_by_type["accordion"]["items"]) == 2
    assert len(blocks_by_type["diagram"]["nodes"]) == 4
    assert len(blocks_by_type["diagram"]["edges"]) == 3
    assert len(blocks_by_type["references"]["items"]) == 2

    # 3. Markdown / txt upload warns & skips quiz/practice_task while importing valid blocks
    mixed_md = (
        "===\nBlock Type: heading\nLevel: h2\nText: Trees Overview\n"
        "===\nBlock Type: quiz\nQuestion: Should be skipped\n"
        "===\nBlock Type: practice_task\nTitle: Should also skip\n"
    ).encode("utf-8")
    md_res = client.post(
        "/api/admin/courses/parse-blocks-doc",
        headers=admin_headers,
        files={"file": ("notes.md", mixed_md, "text/markdown")},
    )
    assert md_res.status_code == 200, md_res.text
    md_body = md_res.json()
    assert md_body["imported_count"] == 1
    assert md_body["blocks"][0]["type"] == "heading"
    assert len(md_body["warnings"]) == 2
    assert all("Question Bank" in w for w in md_body["warnings"])


def test_course_duplicate_topic_subtopic_prevention(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    c_res = client.post(
        "/api/admin/courses",
        headers=admin_headers,
        json={"title": "Dedup Test Course", "is_published": True},
    )
    assert c_res.status_code == 201
    cid = c_res.json()["id"]

    t1 = client.post(
        f"/api/admin/courses/{cid}/topics",
        headers=admin_headers,
        json={"title": "Arrays"},
    )
    assert t1.status_code == 201
    # Immediate duplicate submit within debounce window does NOT create a second row
    t2 = client.post(
        f"/api/admin/courses/{cid}/topics",
        headers=admin_headers,
        json={"title": "arrays"},
    )
    assert t2.status_code == 201
    assert t2.json()["id"] == t1.json()["id"]

    s1 = client.post(
        f"/api/admin/courses/topics/{t1.json()['id']}/subtopics",
        headers=admin_headers,
        json={"title": "Sliding Window"},
    )
    assert s1.status_code == 201
    s2 = client.post(
        f"/api/admin/courses/topics/{t1.json()['id']}/subtopics",
        headers=admin_headers,
        json={"title": "sliding window"},
    )
    assert s2.status_code == 201
    assert s2.json()["id"] == s1.json()["id"]

    course_detail = client.get(f"/api/admin/courses/{cid}", headers=admin_headers).json()
    assert len(course_detail["topics"]) == 1
    assert len(course_detail["topics"][0]["subtopics"]) == 1


def test_question_bank_multi_type_and_subject_scoped_topic_pagination(client: TestClient):
    admin_auth = _login(client, "admin@quizportal.com", "Admin@12345", "admin")
    admin_headers = {"Authorization": f"Bearer {admin_auth['access_token']}"}

    seeds = [
        {"subject": "Java", "topic": "OOP", "question_type": "mcq", "prompt": "Inheritance?", "marks": 1, "payload": {"options": ["extends", "implements"], "correct_option_index": 0}},
        {"subject": "Java", "topic": "Strings", "question_type": "true_false", "prompt": "Strings immutable?", "marks": 1, "payload": {"correct_answer": True}},
        {"subject": "Databases", "topic": "Joins", "question_type": "fillup", "prompt": "Outer join keeps unmatched rows.", "marks": 1, "payload": {"accepted_answers": ["LEFT"]}},
    ]
    for item in seeds:
        r = client.post("/api/admin/question-bank", headers=admin_headers, json=item)
        assert r.status_code == 201

    # Comma-separated question_type + pagination + subject-scoped topics list
    res = client.get(
        "/api/admin/question-bank?question_type=mcq,true_false&subject=Java&page=1&page_size=10",
        headers=admin_headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total_count"] == 2
    assert set(body["topics"]) == {"OOP", "Strings"}
    assert "Joins" not in body["topics"]
    assert all(i["question_type"] in {"mcq", "true_false"} for i in body["items"])

    topic_res = client.get(
        "/api/admin/question-bank?question_type=mcq,true_false&subject=Java&topic=OOP&page=1&page_size=10",
        headers=admin_headers,
    )
    assert topic_res.status_code == 200
    assert topic_res.json()["total_count"] == 1
    assert topic_res.json()["items"][0]["topic"] == "OOP"
