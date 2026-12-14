"""Text-to-SQL pipeline tests with a scripted LLM: prompt building, parsing, validation, repair, clarification.

These verify the pipeline logic around the model. They do NOT measure real model quality (see evaluation/).
"""
import json

import pytest

from app.llm.sql_explainer import explain_steps
from app.llm.sql_generator import format_conversation, parse_llm_output, render_template
from app.llm.sql_optimizer import analyze_plan, compare_plans, static_analysis
from app.schemas.sql import GenerateRequest
from app.services.chat_service import looks_like_followup


def test_parse_clean_json():
    p = parse_llm_output('{"needs_clarification": false, "clarification_question": "", "sql": "SELECT 1", "reasoning": "r"}')
    assert p.sql == "SELECT 1" and not p.needs_clarification and p.reasoning == "r"


def test_parse_json_inside_prose_and_fences():
    raw = 'Sure! Here you go:\n```json\n{"sql": "SELECT a FROM t WHERE x = \'}\'", "needs_clarification": "false"}\n```'
    assert parse_llm_output(raw).sql == "SELECT a FROM t WHERE x = '}'"


def test_parse_fenced_sql_and_bare_sql_and_question():
    assert parse_llm_output("```sql\nSELECT * FROM employees;\n```").sql.startswith("SELECT * FROM employees")
    assert parse_llm_output("SELECT employee_name FROM employees").sql == "SELECT employee_name FROM employees"
    q = parse_llm_output("Which department do you mean?")
    assert q.needs_clarification and q.clarification_question.endswith("?")
    assert parse_llm_output("").sql == "" and not parse_llm_output("lorem ipsum").sql


def test_template_rendering_does_not_choke_on_braces():
    assert render_template("a {{x}} {not_a_var} {{y}}", {"x": "1", "y": "{2}"}) == "a 1 {not_a_var} {2}"
    assert "(no previous turns)" in format_conversation([])


def _gen(connected, question, **payload):
    connected.llm.push(**payload)
    return connected.chat_service.generate(GenerateRequest(question=question))


CASES = [
    ("simple select", "List all department names", "SELECT department_name FROM departments"),
    ("where", "Employees earning above 100000", "SELECT employee_name, salary FROM employees WHERE salary > 100000"),
    ("join", "Top 5 paid in IT", "SELECT e.employee_name, e.salary FROM employees e JOIN departments d ON e.department_id = d.department_id WHERE d.department_name = 'IT' ORDER BY e.salary DESC LIMIT 5"),
    ("group by", "Employees per department", "SELECT department_id, COUNT(*) AS n FROM employees GROUP BY department_id"),
    ("aggregate", "Total project budget", "SELECT SUM(budget) AS total FROM projects"),
    ("subquery", "Above average earners", "SELECT employee_name FROM employees WHERE salary > (SELECT AVG(salary) FROM employees)"),
    ("window", "Rank by salary", "SELECT employee_name, RANK() OVER (ORDER BY salary DESC) AS r FROM employees"),
]


@pytest.mark.parametrize("label,question,sql", CASES, ids=[c[0] for c in CASES])
def test_valid_generation_flows(connected, label, question, sql):
    res = _gen(connected, question, needs_clarification=False, sql=sql, reasoning="ok")
    assert res.status == "ok" and res.validation.is_valid and res.validation.schema_issues == []
    assert res.explanation.steps and res.history_id and res.sources and res.tables
    assert connected.history.get_query(res.history_id)["status"] == "generated"


@pytest.mark.parametrize("question,kind", [
    ("Show all tables", "tables"),
    ("Describe employees table", "table"),
    ("Explain table relationships", "relationships"),
])
def test_schema_questions_use_inspector_metadata_without_llm(connected, question, kind):
    res = connected.chat_service.generate(GenerateRequest(question=question))
    assert res.status == "ok" and res.sql is None and res.metadata["kind"] == kind
    assert connected.llm.prompts == []


def test_ambiguous_question_returns_clarification(connected):
    res = _gen(connected, "Show me the best ones", needs_clarification=True, clarification_question="Best by what measure?", sql="")
    assert res.status == "needs_clarification" and res.needs_clarification and res.sql is None
    assert res.clarification_question == "Best by what measure?"


def test_nonexistent_table_triggers_repair_then_rejection(connected):
    connected.llm.push(sql="SELECT * FROM customer_orders")
    connected.llm.push(sql="SELECT order_total FROM customer_orders")
    res = connected.chat_service.generate(GenerateRequest(question="Show customer orders"))
    assert res.status == "invalid_sql" and res.attempts == 2
    assert any("customer_orders" in e for e in res.validation.errors)
    assert "rejected for these reasons" in connected.llm.prompts[1]  # the repair prompt carried the errors


def test_repair_attempt_can_fix_hallucinated_column(connected):
    connected.llm.push(sql="SELECT full_name FROM employees")
    connected.llm.push(sql="SELECT employee_name FROM employees")
    res = connected.chat_service.generate(GenerateRequest(question="names of employees"))
    assert res.status == "ok" and res.attempts == 2


def test_destructive_sql_from_the_model_is_never_accepted(connected):
    for evil in ["DROP TABLE employees", "DELETE FROM employees", "SELECT 1; DROP TABLE employees"]:
        connected.llm.push(sql=evil)
        connected.llm.push(sql=evil)
        res = connected.chat_service.generate(GenerateRequest(question="remove everyone"))
        assert res.status == "invalid_sql" and res.validation.is_valid is False


def test_prompt_contains_schema_and_untrusted_data_rule(connected):
    connected.llm.push(sql="SELECT 1 FROM employees")
    connected.chat_service.generate(GenerateRequest(question="how many employees are there"))
    prompt = connected.llm.prompts[-1]
    assert "Table: employees" in prompt and "untrusted" in prompt and "how many employees are there" in prompt


def test_followup_uses_previous_turn_and_reset_clears_context(connected):
    from app.schemas.chat import ChatRequest

    sid = "session-abc-12345"
    connected.llm.push(sql="SELECT e.employee_name FROM employees e JOIN departments d ON e.department_id = d.department_id WHERE d.department_name = 'IT'")
    connected.chat_service.chat(ChatRequest(session_id=sid, message="Show all employees in IT"))
    connected.llm.push(sql="SELECT e.employee_name FROM employees e JOIN departments d ON e.department_id = d.department_id WHERE d.department_name = 'IT' AND e.salary > 50000")
    connected.chat_service.chat(ChatRequest(session_id=sid, message="Now show only those earning more than 50000"))
    assert "Previous question: Show all employees in IT" in connected.llm.prompts[-1]
    assert connected.chat_service.reset(sid) == 4
    connected.llm.push(sql="SELECT 1 FROM employees")
    connected.chat_service.chat(ChatRequest(session_id=sid, message="Now show only those earning more than 50000"))
    assert "(no previous turns)" in connected.llm.prompts[-1]


def test_other_sessions_do_not_leak_context(connected):
    from app.schemas.chat import ChatRequest

    connected.llm.push(sql="SELECT department_name FROM departments")
    connected.chat_service.chat(ChatRequest(session_id="session-one-1111", message="List departments"))
    connected.llm.push(sql="SELECT 1 FROM employees")
    connected.chat_service.chat(ChatRequest(session_id="session-two-2222", message="Count employees"))
    assert "List departments" not in connected.llm.prompts[-1]


def test_followup_heuristic(schema):
    assert looks_like_followup("Now show only those earning more than 50000", schema)
    assert looks_like_followup("sort by name", schema)
    assert not looks_like_followup("How many employees are in each department?", schema)
    assert not looks_like_followup("list employees", schema)  # short, but names a table


def test_explainer_covers_clauses():
    steps = " ".join(explain_steps("SELECT employee_name, salary FROM employees WHERE salary > 1 ORDER BY salary DESC LIMIT 5"))
    for word in ("SELECT", "FROM employees", "WHERE", "ORDER BY", "highest to lowest", "LIMIT", "5"):
        assert word in steps
    joined = " ".join(explain_steps("SELECT d.department_name, COUNT(*) AS n FROM employees e JOIN departments d ON e.department_id = d.department_id GROUP BY d.department_name HAVING COUNT(*) > 1"))
    assert "JOIN" in joined and "GROUP BY" in joined and "HAVING" in joined


def test_optimizer_flags_common_problems(schema):
    issues, _ = static_analysis("SELECT * FROM employees WHERE YEAR(hire_date) = 2023", schema)
    codes = {i.code for i in issues}
    assert {"select_star", "function_on_column"} <= codes
    assert "leading_wildcard" in {i.code for i in static_analysis("SELECT employee_name FROM employees WHERE email LIKE '%x'", schema)[0]}
    _, indexes = static_analysis("SELECT employee_name FROM employees WHERE job_title = 'Recruiter'", schema)
    assert indexes == ["CREATE INDEX idx_employees_job_title ON employees (job_title);"]
    _, none_needed = static_analysis("SELECT employee_name FROM employees WHERE department_id = 1", schema)
    assert none_needed == []


def test_plan_analysis_and_comparison():
    plan = [{"table": "employees", "type": "ALL", "rows": 1000, "Extra": "Using where; Using filesort"}]
    findings, total = analyze_plan(plan)
    assert total == 1000 and any("Full table scan" in f for f in findings) and any("filesort" in f for f in findings)
    better = [{"table": "employees", "type": "ref", "rows": 10, "Extra": ""}]
    assert "fewer" in compare_plans(plan, better)["verdict"]
