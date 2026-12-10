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
    assert upload_res.json()["imported_count"] == 5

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

    # 2. Upload .docx sample to Question Bank -> imports 1 coding + 1 MCQ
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
    assert docx_data["imported_count"] == 2
    coding_item = next(i for i in docx_data["items"] if i["question_type"] == "coding")
    assert coding_item["payload"]["title"] == "Two Sum"
    assert coding_item["payload"]["method_definition"]["methodName"] == "twoSum"
    assert coding_item["payload"]["method_definition"]["comparison"] == "unordered_int_array"
    assert len(coding_item["payload"]["input_testcases"]) == 3
    hidden_tc = next(tc for tc in coding_item["payload"]["input_testcases"] if not tc["is_sample"])
    assert hidden_tc["input"] == {"nums": [3, 3], "target": 6}
    assert hidden_tc["expected"] is None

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
    assert xlsx_parsed["count"] == 5
    xlsx_coding = next(q for q in xlsx_parsed["questions"] if q["question_type"] == "coding")
    assert xlsx_coding["bank_item_id"] is not None
    assert len(xlsx_coding["payload"]["input_testcases"]) == 3

    # 4. Upload .csv sample via parse-upload -> parses all 5 rows including coding cleanly
    up_csv = client.post(
        "/api/admin/questions/parse-upload",
        headers=admin_headers,
        data={"default_subject": "Java", "default_topic": "General", "save_to_bank": "false"},
        files={"file": ("questions_sample.csv", csv_res.content, "text/csv")},
    )
    assert up_csv.status_code == 200, up_csv.text
    assert up_csv.json()["count"] == 5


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
