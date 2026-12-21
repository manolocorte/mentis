"""Offline check for read_file: text, docx, pdf-less binary, traversal. No Bedrock."""
from docx import Document

from app import sandbox, tools


def test_read_file(tmp_path):
    sandbox.set_workspace(tmp_path)
    (tmp_path / "notes.md").write_text("# COP of LiBr cycle\n0.7")
    d = Document(); d.add_paragraph("draft intro"); d.save(tmp_path / "draft.docx")
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02")
    read = tools.read_file._tool_func if hasattr(tools.read_file, "_tool_func") else tools.read_file
    assert "COP of LiBr" in read("notes.md")
    assert "draft intro" in read("draft.docx")
    assert "use analyze()" in read("blob.bin")
    assert "no such file" in read("../../etc/passwd")
    assert "call again with offset=5" in read("notes.md", max_chars=5)
    # The orchestrator is told which files exist, so it reads them instead of asking.
    from app.agents import build_supervisor
    assert "notes.md" in build_supervisor().system_prompt
    sandbox.set_workspace(None)


if __name__ == "__main__":  # runnable without pytest: python -m tests.test_read_file
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        test_read_file(Path(d))
    print("ok")
