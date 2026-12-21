"""FastAPI app — SSE streaming chat over the Strands supervisor, with projects,
conversations, a per-project source library, and conversation memory.

Run locally:  uvicorn app.server:app --reload --port 8080   (from the backend/ dir)
Lift to AgentCore later: swap FastAPI for BedrockAgentCoreApp + @app.entrypoint.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import mimetypes
import re
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, File, Header, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from .agents import AVAILABLE_SOURCES, build_supervisor
from .compiler import compile_whitepaper
from .config import get_settings
from .export import build_docx, build_pdf
from .hooks import HOOK_TYPES, describe, parse, set_policy
from .sandbox import set_workspace, workspace_for
from .sources import set_active_sources
from .store import get_store
from .streaming import run_agent_sse

settings = get_settings()
store = get_store()

# Our own INFO logs (tool calls, fallbacks) to stderr → journald. Scoped to the "app" logger so
# third-party INFO noise (httpx request URLs, which can carry API keys) stays out of the logs.
_app_log = logging.getLogger("app")
if not _app_log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    _app_log.addHandler(_h)
    _app_log.setLevel(logging.INFO)
    _app_log.propagate = False

app = FastAPI(title="Mentis-lean", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.allowed_origins.split(",")],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- schemas ---
class ChatRequest(BaseModel):
    message: str
    conversation_id: str | None = None


class ExportRequest(BaseModel):
    markdown: str
    title: str | None = None
    format: str = "pdf"  # "pdf" | "docx"


class CompileRequest(BaseModel):
    format: str = "pdf"  # "pdf" | "docx"


class ProjectCreate(BaseModel):
    name: str


class ProjectUpdate(BaseModel):
    name: str | None = None
    brief: str | None = None
    sources: list[str] | None = None


class ConversationCreate(BaseModel):
    title: str | None = None


class ConversationUpdate(BaseModel):
    title: str


class LoginRequest(BaseModel):
    username: str
    password: str


class PolicyCreate(BaseModel):
    kind: str  # rule | hook | skill
    title: str = ""
    body: str = ""
    hook_type: str = ""
    value: str = ""
    scope: str = "project"  # or "global"


class PolicyUpdate(BaseModel):
    status: str  # active | off | rejected


class JobRequest(BaseModel):
    message: str
    conversation_id: str | None = None


def _auth_enabled() -> bool:
    return bool(settings.auth_password)


def _check_auth(x_api_key: str | None) -> None:
    """Validate the session token sent as x-api-key. No-op when auth is disabled
    (local dev, no password configured)."""
    if not _auth_enabled():
        return
    if not x_api_key or not store.get_session(x_api_key):
        raise HTTPException(status_code=401, detail="not authenticated")


def _derive_title(message: str) -> str:
    t = " ".join(message.strip().split())
    return (t[:48].rstrip() + "…") if len(t) > 48 else t


def _build_prompt(
    project: dict | None, history: list[dict], message: str, files: list[str] | None = None,
    notes: str = "", summary: str = "",
) -> str:
    """Compose the agent prompt with project brief + recent history (continuity)."""
    from datetime import date

    # The model has no clock: "last decade" / "recent" need today's date to become a real range.
    parts: list[str] = [f"TODAY: {date.today().isoformat()}"]
    if project and project.get("brief"):
        parts.append("PROJECT BRIEF (the paper you are helping with):\n" + project["brief"])
    if notes:
        parts.append(notes)
    if files:
        parts.append(
            "FILES UPLOADED TO THIS PROJECT (read documents with read_file(name); "
            "spreadsheets/images via analyze()):\n" + ", ".join(files)
        )
    if summary:
        parts.append("EARLIER IN THIS CONVERSATION (summary):\n" + summary)
    if history:
        # the last exchange in full (e.g. the outline the user just said "go" to), older turns clipped
        convo = "\n".join(f"{m['role']}: {m['content'][: 4000 if i >= len(history) - 2 else 600]}"
                          for i, m in enumerate(history))
        parts.append("CONVERSATION SO FAR:\n" + convo)
    if history and history[-1]["role"] == "assistant" and "?" in history[-1]["content"][-400:]:
        # The user is answering our question. Without this, gpt-oss keeps asking more questions.
        message += ("\n\n(This answers your question above. Proceed with the task now using sensible "
                    "defaults for anything still open, stated in one line. Do not ask another question.)")
    parts.append("CURRENT REQUEST:\n" + message)
    return "\n\n".join(parts)


@app.get("/sources")
async def list_sources(x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    out = []
    for s in AVAILABLE_SOURCES:
        req = s.get("requires")
        available = True if not req else bool(getattr(settings, req, None))
        out.append(
            {"key": s["key"], "label": s["label"], "free": s.get("free", False), "available": available}
        )
    return {"sources": out}


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "region": settings.aws_region,
        "llm_provider": settings.llm_provider,
        "supervisor_model": settings.model_supervisor,
        "draft_model": settings.model_draft,
        "scopus": bool(settings.scopus_api_key),
    }


# --- auth (single-user login -> server-side session token) ---
@app.get("/auth/status")
async def auth_status() -> dict:
    return {"auth_required": _auth_enabled()}


@app.post("/auth/login")
async def login(req: LoginRequest) -> dict:
    if not _auth_enabled():
        raise HTTPException(status_code=400, detail="auth is not enabled")
    ok_user = hmac.compare_digest(req.username, settings.auth_username)
    ok_pass = hmac.compare_digest(req.password, settings.auth_password or "")
    if not (ok_user and ok_pass):
        raise HTTPException(status_code=401, detail="invalid username or password")
    store.purge_expired_sessions()
    token = secrets.token_urlsafe(32)
    expires = time.time() + settings.session_ttl_hours * 3600
    store.create_session(token, req.username, expires)
    return {"token": token, "username": req.username, "expires_at": expires}


@app.post("/auth/logout")
async def logout(x_api_key: str | None = Header(default=None)) -> dict:
    if x_api_key:
        store.delete_session(x_api_key)
    return {"ok": True}


@app.get("/auth/me")
async def me(x_api_key: str | None = Header(default=None)) -> dict:
    if not _auth_enabled():
        return {"username": None, "auth_required": False}
    sess = store.get_session(x_api_key) if x_api_key else None
    if not sess:
        raise HTTPException(status_code=401, detail="not authenticated")
    return {"username": sess["username"], "auth_required": True}


# --- projects ---
@app.get("/projects")
async def list_projects(x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    return {"projects": store.list_projects()}


@app.post("/projects")
async def create_project(req: ProjectCreate, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    name = req.name.strip() or "Untitled project"
    return store.create_project(name)


@app.get("/projects/{pid}")
async def get_project(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    project = store.get_project(pid)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return project


@app.patch("/projects/{pid}")
async def update_project(pid: str, req: ProjectUpdate, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    if not store.get_project(pid):
        raise HTTPException(status_code=404, detail="project not found")
    if req.name is not None:
        store.rename_project(pid, req.name.strip() or "Untitled project")
    if req.brief is not None:
        store.update_brief(pid, req.brief)
    if req.sources is not None:
        store.update_sources(pid, req.sources)
    return store.get_project(pid)


@app.delete("/projects/{pid}")
async def delete_project(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    store.delete_project(pid)
    return {"ok": True}


# --- project files (per-project workspace the Analyst reads/writes) ---
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}
_MAX_UPLOAD = 100 * 1024 * 1024  # ponytail: per-file cap; raise if big datasets show up


def _project_or_404(pid: str) -> dict:
    project = store.get_project(pid)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    return project


def _safe_file(pid: str, name: str) -> Path:
    """Resolve a workspace file path, rejecting any path traversal."""
    ws = workspace_for(pid).resolve()
    target = (ws / Path(name).name).resolve()
    if target != ws and ws not in target.parents:
        raise HTTPException(status_code=400, detail="invalid filename")
    return target


def _file_info(p: Path) -> dict:
    st = p.stat()
    return {
        "name": p.name,
        "size": st.st_size,
        "modified": st.st_mtime,
        "kind": "image" if p.suffix.lower() in _IMAGE_EXT else "file",
    }


@app.get("/projects/{pid}/files")
async def list_files(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    _project_or_404(pid)
    ws = workspace_for(pid)
    files = (
        sorted((_file_info(p) for p in ws.iterdir() if p.is_file()), key=lambda f: f["name"])
        if ws.exists()
        else []
    )
    return {"files": files}


@app.post("/projects/{pid}/files")
async def upload_files(
    pid: str,
    files: list[UploadFile] = File(...),
    x_api_key: str | None = Header(default=None),
):
    _check_auth(x_api_key)
    _project_or_404(pid)
    ws = workspace_for(pid)
    ws.mkdir(parents=True, exist_ok=True)
    saved: list[dict] = []
    for uf in files:
        name = Path(uf.filename or "").name
        if not name:
            continue
        dest = _safe_file(pid, name)
        data = await uf.read(_MAX_UPLOAD + 1)  # cap memory on the 2 GB box
        if len(data) > _MAX_UPLOAD:
            raise HTTPException(status_code=413, detail=f"{name} exceeds {_MAX_UPLOAD >> 20} MB")
        dest.write_bytes(data)
        saved.append(_file_info(dest))
    store.touch_project(pid)
    return {"files": saved}


@app.get("/projects/{pid}/files/{name}")
async def get_file(pid: str, name: str, x_api_key: str | None = Header(default=None)):
    # No auth gate: images load via <img src> which can't send headers. Files are
    # scoped to the project workspace and contain only user/agent project data.
    target = _safe_file(pid, name)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media)


@app.delete("/projects/{pid}/files/{name}")
async def delete_file(pid: str, name: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    target = _safe_file(pid, name)
    if target.is_file():
        target.unlink()
    return {"ok": True}


@app.get("/projects/{pid}/notes")
async def list_notes(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    return {"notes": store.list_notes(pid) + store.list_notes("_global")}


@app.delete("/projects/{pid}/notes/{nid}")
async def delete_note(pid: str, nid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    store.delete_note(pid, nid)
    return {"ok": True}


# --- rules, hooks, skills: the agent proposes (tools.propose_change), only these endpoints approve ---
@app.get("/hook-types")
async def hook_types(x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    return {"types": [{"type": k, "label": v[1], "example": v[2]} for k, v in HOOK_TYPES.items()]}


@app.get("/projects/{pid}/policies")
async def list_policies(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    return {"policies": store.list_policies(pid)}


@app.post("/projects/{pid}/policies")
async def add_policy(pid: str, req: PolicyCreate, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    if req.kind not in ("rule", "hook", "skill"):
        raise HTTPException(400, "kind must be rule, hook or skill")
    body, params = req.body.strip(), {}
    if req.kind == "hook":
        try:
            params = parse(req.hook_type, req.value)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        body = describe(req.hook_type, params)
    elif not body:
        raise HTTPException(400, "body is required")
    scope = "_global" if req.scope == "global" else pid
    return store.add_policy(scope, req.kind, req.title.strip() or body[:60], body,
                            req.hook_type if req.kind == "hook" else "", params, status="active", author="user")


@app.patch("/policies/{policy_id}")
async def update_policy(policy_id: str, req: PolicyUpdate, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    if req.status not in ("active", "off", "rejected"):
        raise HTTPException(400, "status must be active, off or rejected")
    store.set_policy_status(policy_id, req.status)
    return {"ok": True}


@app.delete("/policies/{policy_id}")
async def delete_policy(policy_id: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    store.delete_policy(policy_id)
    return {"ok": True}


def _load_policy(pid: str) -> dict:
    """Active rules/hooks/skills for a run (project + global)."""
    active = [p for p in store.list_policies(pid) if p["status"] == "active"]
    skills = {}
    for p in active:
        if p["kind"] == "skill":
            first, _, rest = p["body"].partition("\n")
            desc = first.split(":", 1)[1].strip() if first.lower().startswith("description:") else first
            skills[p["title"]] = (desc[:200], rest.strip() or p["body"])
    return {"rules": [p["body"] for p in active if p["kind"] == "rule"],
            "hooks": [p for p in active if p["kind"] == "hook"], "skills": skills}


@app.get("/projects/{pid}/conversations")
async def list_conversations(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    return {"conversations": store.list_conversations(pid)}


@app.post("/projects/{pid}/conversations")
async def create_conversation(
    pid: str, req: ConversationCreate, x_api_key: str | None = Header(default=None)
):
    _check_auth(x_api_key)
    if not store.get_project(pid):
        raise HTTPException(status_code=404, detail="project not found")
    return store.create_conversation(pid, (req.title or "New conversation").strip())


@app.get("/projects/{pid}/library")
async def get_library(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    return {"sources": store.get_library(pid)}


@app.get("/conversations/{cid}")
async def get_conversation(cid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    conv = store.get_conversation(cid)
    if not conv:
        raise HTTPException(status_code=404, detail="conversation not found")
    return {**conv, "messages": store.get_messages(cid, limit=200)}


@app.patch("/conversations/{cid}")
async def rename_conversation(
    cid: str, req: ConversationUpdate, x_api_key: str | None = Header(default=None)
):
    _check_auth(x_api_key)
    if not store.get_conversation(cid):
        raise HTTPException(status_code=404, detail="conversation not found")
    store.rename_conversation(cid, req.title.strip() or "New conversation")
    return store.get_conversation(cid)


@app.delete("/conversations/{cid}")
async def delete_conversation(cid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    store.delete_conversation(cid)
    return {"ok": True}


# --- chat ---
def _prepare_turn(message: str, conversation_id: str | None):
    """Resolve/create the conversation + project, auto-title, persist the user
    message, and build the agent prompt. Returns (project, conv, prompt). Does NOT
    set run-context state (sources/workspace) — the caller does that in its own
    run context (the SSE generator or the job task)."""
    conv = store.get_conversation(conversation_id) if conversation_id else None
    if conv is None:
        project = store.create_project("Default project")
        conv = store.create_conversation(project["id"], "New conversation")
    else:
        project = store.get_project(conv["project_id"])
    history = store.get_messages(conv["id"], limit=settings.history_limit)
    summary = _compact(conv["id"])
    title = conv.get("title")
    if (title in (None, "", "New conversation")) and not history:
        derived = _derive_title(message)
        if derived:
            store.rename_conversation(conv["id"], derived)
            conv["title"] = derived
    store.add_message(conv["id"], "user", message)
    proposed = _extract_instructions(project["id"], message)
    ws = workspace_for(project["id"])
    ws_files = sorted(p.name for p in ws.iterdir() if p.is_file()) if ws.exists() else []
    notes = store.list_notes(project["id"]) + store.list_notes("_global")
    pol = _load_policy(project["id"])
    rules = ("USER RULES (set by the user; follow them, they override defaults):\n"
             + "\n".join(f"- {r}" for r in pol["rules"] + [h["body"] for h in pol["hooks"]])
             ) if pol["rules"] or pol["hooks"] else ""
    if proposed:
        rules += ("\n\nPROPOSED FROM THIS MESSAGE (awaiting the user's approval in the app; apply them to "
                  "this answer, and end with one line saying they apply to future answers once approved):\n"
                  + "\n".join(f"- {p['body']}" for p in proposed))
    prompt = _build_prompt(project, history, message, ws_files,
                           "\n\n".join(x for x in (rules, _notebook_context(notes, message)) if x), summary)
    return project, conv, prompt, proposed


COMPACT_EVERY = 6  # summarise once this many messages have fallen out of the history window


def _compact(cid: str) -> str:
    """Rolling summary of the messages older than the history window (Claude Code's compaction,
    minus the layers we don't need): previous summary + newly-dropped messages → new summary, in
    batches so it's one cheap call per few turns. On failure keep the old summary — never retry
    in a loop."""
    summary, upto = store.get_summary(cid)
    msgs = store.get_messages(cid, limit=10_000)
    older = msgs[: max(0, len(msgs) - settings.history_limit)]
    if len(older) - upto < COMPACT_EVERY:
        return summary
    from .models import converse_text, validator_models

    new = "\n".join(f"{m['role']}: {m['content'][:2000]}" for m in older[upto:])
    try:
        out = converse_text(
            "Summarise a research conversation for the assistant's own memory. Keep: the user's goals, "
            "decisions and agreed outlines, preferences, key figures WITH their citations, files used, "
            "and open tasks. Drop pleasantries and process chatter. At most 250 words, plain text.",
            f"PREVIOUS SUMMARY:\n{summary or '(none)'}\n\nNEWER MESSAGES:\n{new}",
            validator_models(), max_tokens=600)
    except Exception:  # noqa: BLE001
        _app_log.warning("compaction failed for %s; keeping the previous summary", cid)
        return summary
    if out.strip():
        summary = out.strip()
        store.set_summary(cid, summary, len(older))
    return summary


_PREF_CUE = re.compile(r"\b(from now on|always|never|i prefer|i'd rather|please use|don't use|do not use|"
                       r"stop using|in (?:the )?future|every answer|must|only (?:use|cite|papers|sources|"
                       r"include))\b", re.I)


def _extract_instructions(pid: str, message: str) -> list[dict]:
    """Lasting instructions in the user's message -> preference notes + PROPOSED hooks/rules.

    Done in code before the agent runs (Claude Code's extractor pattern), not left to the
    orchestrator: live, gpt-oss skipped propose_change even when told to. Proposals stay inert
    until the user approves them. Runs only on cue words, so most turns cost nothing."""
    if not _PREF_CUE.search(message):
        return []
    from .models import converse_text, validator_models

    menu = "\n".join(f'- {k}: {v[1]} (value e.g. "{v[2]}")' for k, v in HOOK_TYPES.items())
    try:
        raw = converse_text(
            "Extract the LASTING instructions the user gives for all future work in this research "
            "project. Ignore one-off details of the current question. For each, reply with ONE of:\n"
            '{"type": "hook", "hook_type": ..., "value": ..., "title": "short plain English"} when it '
            "fits a hook type below (preferred: hooks are enforced);\n"
            '{"type": "rule", "title": ..., "body": "the instruction, one sentence"} for other '
            "constraints on answers;\n"
            '{"type": "preference", "title": ..., "body": ...} for style/units/format wishes.\n'
            "Several constraints = several items. Hook types:\n" + menu
            + "\nReply ONLY with a JSON list, or [] if there are none.",
            message[:3000], validator_models(), max_tokens=500)
        items = json.loads(re.search(r"\[.*\]", raw, re.S).group(0))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for it in items[:5]:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "")[:120]
        if it.get("type") == "hook" or it.get("hook_type") in HOOK_TYPES:  # mistral-small puts the
            # hook name in "type" ({"type": "block_domains", "hook_type": "block_domains", ...})
            try:
                params = parse(str(it.get("hook_type")), str(it.get("value") or ""))
            except ValueError:
                continue
            body = describe(str(it["hook_type"]), params)
            out.append(store.add_policy(pid, "hook", title or body[:60], body, it["hook_type"], params,
                                        status="proposed", author="agent"))
        elif it.get("type") in ("rule", "preference") and it.get("body"):
            body = str(it["body"])[:1500]
            if it["type"] == "rule":
                out.append(store.add_policy(pid, "rule", title or body[:60], body,
                                            status="proposed", author="agent"))
            else:
                store.add_note(pid, "preference", title or body[:60], body)
    return out


NOTES_BUDGET = 6000  # chars of note bodies injected per turn (~1.5k tokens)


def _age(ts: float) -> str:
    days = int((time.time() - ts) // 86400)
    return "" if days <= 1 else f" (saved {days} days ago — re-check if time-sensitive)"


def _notebook_context(notes: list[dict], message: str) -> str:
    """Project notebook for the prompt, Claude-Code style: an index of every note (cheap) plus
    the bodies that matter. Preferences always; the rest all fit until the budget is hit, then a
    cheap model picks up to 5 relevant ones (keywords can't tell "use X" from "never use X")."""
    if not notes:
        return ""
    prefs = [n for n in notes if n["kind"] == "preference"]
    rest = [n for n in notes if n["kind"] != "preference"]
    if sum(len(n["body"]) for n in notes) > NOTES_BUDGET and len(rest) > 5:
        rest = _select_notes(rest, message)
    shown = prefs + rest
    lines = ["PROJECT NOTEBOOK (saved in earlier conversations):"]
    lines += [f"- [{n['kind']}] {n['title']}{_age(n['updated_at'])}: {n['body']}" for n in shown]
    hidden = [n for n in notes if n not in shown]
    if hidden:
        lines.append("Other notes (titles only): " + "; ".join(n["title"] for n in hidden[:40]))
    return "\n".join(lines)[: NOTES_BUDGET + 2000]


def _select_notes(notes: list[dict], message: str) -> list[dict]:
    from .models import converse_text, validator_models

    manifest = "\n".join(f"{i}: [{n['kind']}] {n['title']}" for i, n in enumerate(notes))
    try:
        raw = converse_text(
            "You pick which saved research notes are relevant to a request. Be conservative: "
            "skip anything not clearly useful. Reply with ONLY a JSON list of up to 5 numbers.",
            f"REQUEST: {message[:1500]}\n\nNOTES:\n{manifest}", validator_models(), max_tokens=60)
        picked = [int(i) for i in json.loads(re.search(r"\[[\d,\s]*\]", raw).group(0))]
        return [notes[i] for i in picked[:5] if 0 <= i < len(notes)]
    except Exception:  # noqa: BLE001 — selection is a nicety: fall back to the newest
        return notes[:5]


@app.post("/chat/stream")
async def chat_stream(req: ChatRequest, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    project, conv, prompt, proposed = await asyncio.to_thread(_prepare_turn, req.message, req.conversation_id)
    cid, pid = conv["id"], project["id"]
    title = conv.get("title")
    sources_keys = project.get("sources") or ["openalex"]

    async def gen():
        yield "event: conversation\ndata: " + json.dumps(
            {"conversation_id": cid, "project_id": pid, "title": title}
        ) + "\n\n"
        for p in proposed:  # approval cards up front, before the agent starts
            yield "event: proposal\ndata: " + json.dumps(p) + "\n\n"
        set_active_sources(sources_keys)
        set_workspace(workspace_for(pid))
        set_policy(await asyncio.to_thread(_load_policy, pid))
        agent = build_supervisor()  # after set_workspace + set_policy: lists files and skills
        sink: dict = {}
        async for frame in run_agent_sse(agent, prompt, sink, artifact_base=f"/projects/{pid}/files"):
            yield frame
        if sink.get("text"):
            store.add_message(cid, "assistant", sink["text"])
        if sink.get("citations"):
            keep = _library_worthy(sink["citations"])
            if keep:
                store.add_library(pid, keep)
        store.touch_project(pid)

    return StreamingResponse(gen(), media_type="text/event-stream")


def _library_worthy(citations: list[dict]) -> list[dict]:
    """Cited sources worth keeping: DOI-verified papers, and web pages the claim check
    didn't reject (they have no DOI, so 'verified' is never true for them)."""
    return [c for c in citations
            if c.get("verified") or (c.get("url") and c.get("supported") is not False)]


# --- background jobs (fire-and-forget; results land in the conversation) ----
async def _run_job(job_id: str, pid: str, cid: str, prompt: str, sources_keys: list[str],
                   message: str = "") -> None:
    # Runs on the event loop via the SAME async path as interactive chat (proven),
    # just without streaming to a client — consume the generator and keep the result.
    try:
        set_active_sources(sources_keys)
        set_workspace(workspace_for(pid))
        set_policy(await asyncio.to_thread(_load_policy, pid))
        agent = build_supervisor()
        sink: dict = {}
        async for _ in run_agent_sse(agent, prompt, sink, artifact_base=f"/projects/{pid}/files"):
            pass
        text = sink.get("text", "") or "(no output)"
        store.add_message(cid, "assistant", text)
        citations = sink.get("citations") or []
        if citations:
            store.add_library(pid, _library_worthy(citations))
        store.update_job(job_id, "done", result=text)
        store.touch_project(pid)
    except Exception as e:  # noqa: BLE001
        store.update_job(job_id, "error", error=str(e))


@app.post("/jobs")
async def submit_job(req: JobRequest, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    project, conv, prompt, _ = await asyncio.to_thread(_prepare_turn, req.message, req.conversation_id)
    job = store.create_job(project["id"], conv["id"], req.message)
    sources_keys = project.get("sources") or ["openalex"]
    asyncio.create_task(_run_job(job["id"], project["id"], conv["id"], prompt, sources_keys, req.message))
    return {
        "job_id": job["id"],
        "conversation_id": conv["id"],
        "project_id": project["id"],
        "title": conv.get("title"),
    }


@app.get("/projects/{pid}/jobs")
async def list_project_jobs(pid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    _project_or_404(pid)
    return {"jobs": store.list_jobs(pid)}


@app.get("/jobs/{jid}")
async def get_job_status(jid: str, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    job = store.get_job(jid)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    return job


@app.post("/export")
async def export_doc(req: ExportRequest, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    if req.format == "docx":
        data = build_docx(req.markdown, req.title)
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        filename = "mentis-whitepaper.docx"
    else:
        data = build_pdf(req.markdown, req.title)
        media = "application/pdf"
        filename = "mentis-whitepaper.pdf"
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/projects/{pid}/compile")
async def compile_project(pid: str, req: CompileRequest, x_api_key: str | None = Header(default=None)):
    _check_auth(x_api_key)
    project = store.get_project(pid)
    if not project:
        raise HTTPException(status_code=404, detail="project not found")
    paper_md = await asyncio.to_thread(
        compile_whitepaper,
        project.get("brief", ""),
        store.get_project_drafts(pid),
        store.get_library(pid),
    )
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", project["name"])[:60] or "whitepaper"
    if req.format == "docx":
        data = build_docx(paper_md, project["name"])
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        filename = f"{safe}.docx"
    else:
        data = build_pdf(paper_md, project["name"])
        media = "application/pdf"
        filename = f"{safe}.pdf"
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
