"""Offline: skills are listed by frontmatter, loaded by name, and named in the orchestrator prompt.

Run from backend/:  python -m tests.test_skills
"""
from app import agents, tools


def test_skills():
    names = dict(tools.list_skills())
    assert {"systematic-review", "absorption-cop", "elsevier-manuscript"} <= set(names), names
    assert all(names.values()), "every skill needs a description"
    use = getattr(tools.use_skill, "_tool_func", tools.use_skill)
    body = use("absorption-cop")
    assert body.startswith("# Absorption cycle") and "description:" not in body
    assert "Available:" in use("../../etc/passwd")  # no path escape
    agents.models.supervisor_model = lambda: None  # no model client offline
    sp = agents.build_supervisor().system_prompt
    assert "- elsevier-manuscript: Structure" in sp and "use_skill(name) FIRST" in sp


if __name__ == "__main__":
    test_skills()
    print("ok")
