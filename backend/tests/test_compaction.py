"""Offline: history is the LATEST messages; old ones get a rolling summary, batched.

Run from backend/:  python -m tests.test_compaction
"""
import os
import tempfile


def test_compaction():
    os.environ["STORE_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
    from app import config

    config.get_settings.cache_clear()
    from app import models, server
    from app.store import Store

    st = Store(os.environ["STORE_PATH"])
    server.store = st
    conv = st.create_conversation(st.create_project("p")["id"], "c")
    for i in range(16):
        st.add_message(conv["id"], "user" if i % 2 == 0 else "assistant", f"msg{i}")
    hist = st.get_messages(conv["id"], limit=12)
    assert [m["content"] for m in hist][0] == "msg4" and hist[-1]["content"] == "msg15"  # latest, in order

    calls = []
    models.converse_text = lambda sys, prompt, ids, max_tokens=0: calls.append(prompt) or "SUMMARY v1"
    server.settings.history_limit = 12
    assert server._compact(conv["id"]) == "" and not calls  # 4 dropped < 6: not yet
    for i in range(16, 18):
        st.add_message(conv["id"], "user", f"msg{i}")
    assert server._compact(conv["id"]) == "SUMMARY v1" and "msg0" in calls[0] and "msg5" in calls[0]
    assert server._compact(conv["id"]) == "SUMMARY v1" and len(calls) == 1  # stored, no re-summarise
    p = server._build_prompt(None, st.get_messages(conv["id"], 12), "next", None, "", "SUMMARY v1")
    assert "EARLIER IN THIS CONVERSATION (summary):\nSUMMARY v1" in p

    def boom(*a, **k):
        raise RuntimeError("provider down")
    models.converse_text = boom
    for i in range(18, 24):
        st.add_message(conv["id"], "user", f"msg{i}")
    assert server._compact(conv["id"]) == "SUMMARY v1"  # failure keeps the old summary


if __name__ == "__main__":
    test_compaction()
    print("ok")
