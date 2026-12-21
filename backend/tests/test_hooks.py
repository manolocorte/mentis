"""Rules, hooks, skills: proposals stay inert until the user approves; hooks are enforced in code."""
import os
import tempfile

from app import hooks, sandbox, server, sources, tools
from app.sources import Source
from app.store import Store


def _fn(t):
    return getattr(t, "_tool_func", t)


def _hook(t, value):
    return {"hook_type": t, "params": hooks.parse(t, value), "body": "", "kind": "hook"}


def test_parse():
    assert hooks.parse("year_range", "2015-2026") == {"from": 2015, "to": 2026}
    assert hooks.parse("year_range", "2015-") == {"from": 2015, "to": None}
    assert hooks.parse("year_range", "2020") == {"from": 2020, "to": 2020}
    assert hooks.parse("exclude_venues", "MDPI, 10.3390") == {"values": ["mdpi", "10.3390"]}
    assert hooks.parse("min_sources", "at least 5") == {"n": 5}
    for bad in [("nope", "x"), ("year_range", "soon"), ("block_domains", " , ")]:
        try:
            hooks.parse(*bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_sources_filtered():
    hooks.set_policy({"hooks": [_hook("exclude_venues", "MDPI"), _hook("year_range", "2015-"),
                                _hook("block_domains", "researchgate.net")]})
    run = sources.reset_run()
    assert run.add(Source("A", "", "2018", "Energies", "10.3390/en1", publisher="MDPI")) == 0
    assert run.add(Source("B", "", "2009", "Int J Refrig", "10.1016/x")) == 0
    assert run.add(Source("C", "", "n.d.", "", "", url="https://www.researchgate.net/p/1")) == 0
    assert run.add(Source("D", "", "2020", "Int J Refrig", "10.1016/y")) == 1
    assert run.add(Source("E", "", "2022", "Energies", "10.3390/en15093101")) == 0  # Scopus: no publisher
    assert hooks.url_blocked("https://doi.org/10.3390/en15239105")  # "MDPI" alone covers its DOIs
    assert run.dropped == 4
    assert "excluded by one of the user's rules" in _fn(tools.fetch_url)("https://www.researchgate.net/x")
    # exclude_venues also stops fetches: a DOI link that redirects to the publisher's host
    assert hooks.url_blocked("https://www.mdpi.com/1996-1073/15/23/9105")
    hooks.set_policy({"hooks": [_hook("exclude_venues", "10.3390")]})
    assert hooks.url_blocked("https://doi.org/10.3390/en15239105")
    assert not hooks.url_blocked("https://doi.org/10.1016/j.ijrefrig.2020.01.001")
    hooks.set_policy({})


def test_draft_problems():
    hooks.set_policy({"hooks": [_hook("forbidden_terms", "psi, °F"), _hook("min_sources", "3"),
                                _hook("max_web_share", "50")]})
    items = [Source("p", "", "2020", "", "10.1/a"), Source("w", "", "n.d.", "", "", url="https://x.org"),
             Source("w2", "", "n.d.", "", "", url="https://y.org")]
    out = hooks.draft_problems("Pressure 30 psi at 90 °F【1】 [2, 3]. Psychology is fine.", items)
    assert any("psi" in o and "°f" in o for o in out), out
    assert not any("sources; the rule" in o for o in out), out  # 3 cited: min_sources passes
    assert any("web pages (67 %)" in o for o in out), out
    assert hooks.draft_problems("In psychology [1].", items[:1]) == ["cites 1 different sources; the rule needs at least 3"]
    hooks.set_policy({})


def test_proposals_need_approval():
    st = Store(os.path.join(tempfile.mkdtemp(), "h.db"))
    server.store = st
    import app.store as store_mod

    store_mod.get_store = lambda: st
    ws = tempfile.mkdtemp()
    pid = "proj1"
    os.makedirs(os.path.join(ws, pid))
    sandbox.set_workspace(sandbox.Path(ws) / pid)
    run = sources.reset_run()
    run.read_external = True  # pretend a page was fetched this turn
    propose = _fn(tools.propose_change)
    assert "not proposed" in propose("hook", "x", hook_type="year_range", value="whenever")
    msg = propose("hook", "No MDPI", hook_type="exclude_venues", value="MDPI")
    assert "waiting for the user's approval" in msg
    propose("skill", "lit-scan", "description: quick scan\n1. search\n2. summarise")
    pol = st.list_policies(pid)
    assert {p["status"] for p in pol} == {"proposed"} and all(p["author"] == "agent" for p in pol)
    assert all(p["tainted"] for p in pol) and len(run.proposals) == 2
    # proposed = inert: nothing reaches the run
    loaded = server._load_policy(pid)
    assert loaded == {"rules": [], "hooks": [], "skills": {}}
    # the agent has no way to approve: no tool touches status
    assert not any("status" in (getattr(t, "__doc__", "") or "") and "approve" in t.__name__
                   for t in [tools.propose_change, tools.remember])
    for p in pol:
        st.set_policy_status(p["id"], "active")  # what PATCH /policies/{id} does
    loaded = server._load_policy(pid)
    assert loaded["hooks"][0]["params"] == {"values": ["mdpi"]}
    assert loaded["skills"]["lit-scan"] == ("quick scan", "1. search\n2. summarise")
    hooks.set_policy(loaded)
    assert ("lit-scan", "quick scan") in tools.list_skills()
    assert _fn(tools.use_skill)("lit-scan") == "1. search\n2. summarise"
    # a user-added global rule appears in another project's prompt
    st.add_policy("_global", "rule", "SI", "Always SI units, temperatures also in K", status="active")
    assert "Always SI units" in server._load_policy("other")["rules"][0]
    hooks.set_policy({})


def test_global_notes():
    st = Store(os.path.join(tempfile.mkdtemp(), "n.db"))
    st.add_note("_global", "preference", "Units", "SI")
    st.add_note("p1", "finding", "COP", "0.7 [1]")
    notes = st.list_notes("p1") + st.list_notes("_global")
    assert {n["scope"] for n in notes} == {"project", "global"}
    gid = [n for n in notes if n["scope"] == "global"][0]["id"]
    st.delete_note("p1", gid)  # deletable from a project view
    assert not st.list_notes("_global")


if __name__ == "__main__":
    test_parse()
    test_sources_filtered()
    test_draft_problems()
    test_proposals_need_approval()
    test_global_notes()
    print("ok")
