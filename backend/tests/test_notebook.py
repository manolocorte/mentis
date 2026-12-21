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
