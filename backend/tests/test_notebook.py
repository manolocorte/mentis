"""Offline: the project notebook stores notes, upserts by title, and reaches the prompt.

Run from backend/:  python -m tests.test_notebook
"""
import os
import tempfile
import time


def test_notebook():
    d = tempfile.mkdtemp()
    os.environ["STORE_PATH"] = os.path.join(d, "t.db")
    from app import config

    config.get_settings.cache_clear()
    from app import sandbox, server, store as store_mod, tools

    st = store_mod.Store(os.environ["STORE_PATH"])
    store_mod.get_store = lambda: st
    server.store = st

    remember = getattr(tools.remember, "_tool_func", tools.remember)
    sandbox.set_workspace(None)
    assert "nothing saved" in remember("preference", "Units", "SI units")
    sandbox.set_workspace(os.path.join(d, "ws", "proj1"))
    assert "Saved" in remember("preference", "Units", "SI units only")
    remember("finding", "LNMO Cr-doping", "94.1 % retention after 500 cycles [10.1007/s40820-016-0123-3]")
    remember("preference", "units", "SI units, kelvin for temperatures")  # same title → update
    notes = st.list_notes("proj1")
    assert len(notes) == 2 and any("kelvin" in n["body"] for n in notes)

    ctx = server._notebook_context(notes, "summarise LNMO")
    assert "PROJECT NOTEBOOK" in ctx and "kelvin" in ctx and "94.1 %" in ctx and "days ago" not in ctx
    old = dict(notes[0], updated_at=time.time() - 47 * 86400)
    assert "saved 47 days ago" in server._notebook_context([old], "x")
    p = server._build_prompt(None, [], "summarise LNMO", None, ctx)
    assert p.index("PROJECT NOTEBOOK") < p.index("CURRENT REQUEST")

    many = [{"kind": "finding", "title": f"t{i}", "body": "x" * 900, "updated_at": time.time()} for i in range(10)]
    server._select_notes = lambda ns, m: ns[:2]  # no model call offline
    ctx = server._notebook_context(many, "q")
    assert ctx.count("[finding]") == 2 and "Other notes (titles only): t2" in ctx

    st.delete_note("proj1", notes[0]["id"])
    assert len(st.list_notes("proj1")) == 1


if __name__ == "__main__":
    test_notebook()
    print("ok")


def test_instruction_extractor():
    import os
    import tempfile

    from app import models, server
    from app.store import Store

    st = Store(os.path.join(tempfile.mkdtemp(), "p.db"))
    server.store = st
    calls = []
    reply = ('[{"type": "hook", "hook_type": "block_domains", "value": "wikipedia.org", "title": "No Wikipedia"},'
             ' {"type": "min_sources", "hook_type": "min_sources", "value": "3", "title": "At least 3 sources"},'
             ' {"type": "hook", "hook_type": "year_range", "value": "someday"},'
             ' {"type": "preference", "title": "Units", "body": "SI, temperatures also in K"}]')
    models.converse_text = lambda *a, **k: calls.append(a) or reply
    assert server._extract_instructions("p1", "Calculate the COP for 85 C generator.") == []  # no cue
    assert not calls
    got = server._extract_instructions("p1", "From now on never cite Wikipedia; every answer must cite 3 sources.")
    assert [p["hook_type"] for p in got] == ["block_domains", "min_sources"]  # invalid one dropped
    assert all(p["status"] == "proposed" and p["author"] == "agent" for p in got)
    assert st.list_notes("p1")[0]["body"] == "SI, temperatures also in K"
    models.converse_text = lambda *a, **k: "not json"
    assert server._extract_instructions("p1", "never use Wikipedia") == []  # bad output: no crash


if __name__ == "__main__":
    test_instruction_extractor()
    print("ok")
