"""Upload links: how files from the person's computer reach Odoo (a file shared in the Claude chat never reaches
this server).

odoo_upload_link → the person opens the link and drops files or a folder → each file becomes an Odoo file
(ir.attachment) on no record, created with the person's own Odoo key → odoo_uploaded_files lists them → Claude
reads them and moves each onto its record with one odoo_preview_update (the person approves the moves there).

The link holds an encrypted, expiring note of which connection made it, so nothing is stored for it: each file
is tagged in Odoo with the link's id, and that tag is how the files are found again. Files go up one per request,
at most MAX_FILE_BYTES each, under Vercel's 4.5 MB limit on a request.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import time
import unicodedata
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .errors import OdooError
from .oauth.crypto import DecryptionError, Sealer
from .oauth.login_page import _CSS, _escape, _message_page

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 4 * 1024 * 1024
LINK_SECONDS = 3600
MAX_FILES_PER_LINK = 100
ALLOWED_EXTENSIONS = frozenset({
    "pdf", "png", "jpg", "jpeg", "webp", "gif", "heic", "txt", "csv", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
    "odt", "ods", "odp", "rtf", "zip", "eml", "msg",
})
_CONTEXT = "upload-link"
_IMAGES = frozenset({"png", "jpg", "jpeg", "webp", "gif", "heic"})
_UPLOAD_ID = re.compile(r"[0-9a-f]{16}")


def tag(upload_id: str) -> str:
    """The description each uploaded file gets in Odoo: how odoo_uploaded_files finds the link's files."""
    return f"Uploaded through Claude (upload {upload_id})"


def valid_upload_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_UPLOAD_ID.fullmatch(value))


def clean_name(name: str) -> str | None:
    """The file's own name without folders or control characters, or None if nothing usable is left."""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C").strip().strip(".")
    return name[:200] or None


def extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


class UploadLinks:
    """Makes upload links and serves /upload/<link>.

    credentials_for_grant(grant_id) gives a live connection's Odoo credentials (or raises OdooError);
    make_client(credentials) gives an OdooClient; record(login, outcome, detail) writes the usage log.
    """

    def __init__(
        self,
        *,
        secret: str,
        public_url: str,
        credentials_for_grant: Callable[[str], Any],
        make_client: Callable[[Any], Any],
        record: Callable[[str, str, str | None], None],
        clock: Callable[[], float] = time.time,
    ):
        self._sealer = Sealer(secret)
        self._public_url = public_url.rstrip("/")
        self._credentials_for_grant = credentials_for_grant
        self._make_client = make_client
        self._record = record
        self._clock = clock

    # ------------------------------------------------------------------ links

    def new_link(self, grant_id: str, login: str) -> dict:
        upload_id = secrets.token_hex(8)
        expires = int(self._clock()) + LINK_SECONDS
        note = json.dumps({"g": grant_id, "l": login, "u": upload_id, "e": expires}, separators=(",", ":"))
        token = self._sealer.seal(_CONTEXT, note).decode("ascii")
        return {
            "upload_link": f"{self._public_url}/upload/{token}",
            "upload_id": upload_id,
            "valid_for": "1 hour",
            "max_file_size": "4 MB per file",
            "next_step": (
                "Give the person this link. They open it, choose files or a whole folder (PDFs, images, Office files), "
                "and each file goes into Odoo, not attached to any record yet. Files over 4 MB are refused: the person "
                "attaches those in Odoo. When they say they are done, call odoo_uploaded_files with this upload_id."
            ),
        }

    def _open(self, token: str) -> dict | None:
        try:
            note = json.loads(self._sealer.open(_CONTEXT, token.encode("ascii")))
        except (DecryptionError, UnicodeEncodeError, ValueError):
            return None
        if not isinstance(note, dict) or not isinstance(note.get("e"), int) or note["e"] <= self._clock():
            return None
        return note

    # ------------------------------------------------------------------ routes

    @property
    def routes(self) -> list[Route]:
        return [Route("/upload/{token}", self._endpoint, methods=["GET", "POST"])]

    async def _endpoint(self, request: Request) -> Response:
        note = self._open(request.path_params["token"])
        if request.method == "GET":
            if note is None:
                return _message_page(
                    "This upload link has expired",
                    "Upload links work for 1 hour. Go back to Claude and ask for a new one.",
                    status_code=400,
                )
            return self._page(note)
        if note is None:
            return _answer(400, "This upload link has expired. Go back to Claude and ask for a new one.")
        return await self._upload(request, note)

    async def _upload(self, request: Request, note: dict) -> Response:
        name = clean_name(unquote(request.headers.get("x-file-name", "")))
        if name is None:
            return _answer(400, "The file has no name.")
        if extension(name) not in ALLOWED_EXTENSIONS:
            return _answer(415, f"'{name}' is not a file type this page takes (PDFs, images and Office files).")
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_FILE_BYTES:
            return _too_big(name)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_FILE_BYTES:
                return _too_big(name)
        if not data:
            return _answer(400, f"'{name}' is empty.")

        login = note["l"]
        try:
            client = self._make_client(self._credentials_for_grant(note["g"]))
        except OdooError:
            return _answer(401, "This Claude connection has ended. Reconnect the connector in Claude, then ask for a new link.")
        marker = tag(note["u"])
        checksum = hashlib.sha1(data).hexdigest()  # noqa: S324 - Odoo's own file checksum, not a security measure
        try:
            same = await client.call(
                "ir.attachment", "search_read", domain=[["description", "=", marker], ["checksum", "=", checksum]],
                fields=["id"], limit=1,
            )
            if same:
                return JSONResponse({"ok": True, "name": name, "id": same[0]["id"], "note": "already uploaded"})
            if await client.call("ir.attachment", "search_count", domain=[["description", "=", marker]]) >= MAX_FILES_PER_LINK:
                return _answer(429, f"This link has taken {MAX_FILES_PER_LINK} files. Ask Claude for a new link.")
            created = await client.call(
                "ir.attachment", "create",
                vals_list=[{"name": name, "datas": base64.b64encode(bytes(data)).decode("ascii"), "description": marker}],
            )
        except OdooError as exc:
            self._record(login, "error", f"upload: {exc.kind}: {exc}")
            damaged = " It may be a damaged image." if extension(name) in _IMAGES and exc.kind == "server" else ""
            return _answer(502, f"Odoo could not save '{name}'.{damaged} Try it again, or attach it in Odoo yourself.")
        file_id = created[0] if isinstance(created, list) else created
        self._record(login, "ok", None)
        return JSONResponse({"ok": True, "name": name, "id": file_id})

    # ------------------------------------------------------------------ page

    def _page(self, note: dict) -> HTMLResponse:
        nonce = secrets.token_urlsafe(16)
        minutes = max(1, (note["e"] - int(self._clock())) // 60)
        accepted = ",".join(f".{ext}" for ext in sorted(ALLOWED_EXTENSIONS))
        body = f"""
<p class="eyebrow">Odoo connector</p>
<h1>Upload files to Odoo</h1>
<p>Choose files or a whole folder. Each file goes into Odoo for <strong>{_escape(note["l"])}</strong>, not attached
to any record yet. Then go back to Claude and say you are done: Claude reads them and asks you before attaching
each one to its record.</p>
<p class="muted">Up to 4 MB per file. PDFs, images and Office files. Bigger files: attach them in Odoo yourself.
This link works for {minutes} more minute{"s" if minutes != 1 else ""}.</p>
<div id="drop" class="drop" tabindex="0">Drop files or a folder here</div>
<div class="actions picks">
<label class="pick">Choose files<input id="files" type="file" multiple accept="{accepted}"></label>
<label class="pick">Choose a folder<input id="folder" type="file" webkitdirectory></label>
</div>
<ul id="list" class="files" aria-live="polite"></ul>
<p id="done" class="note" hidden>All done. Go back to Claude and say the files are uploaded.</p>
"""
        script = f"""
const MAX = {MAX_FILE_BYTES}, OK = new Set({json.dumps(sorted(ALLOWED_EXTENSIONS))});
const list = document.getElementById('list'), done = document.getElementById('done');
let queue = Promise.resolve(), pending = 0;
function row(name, text, kind) {{
  const li = document.createElement('li'), n = document.createElement('span'), s = document.createElement('span');
  n.textContent = name; s.textContent = text; s.className = 'status ' + kind; li.append(n, s); list.append(li); return s;
}}
function add(files) {{
  for (const f of files) {{
    const name = f.webkitRelativePath || f.name, base = f.name, ext = base.includes('.') ? base.split('.').pop().toLowerCase() : '';
    if (base.startsWith('.')) continue;
    if (!OK.has(ext)) {{ row(name, 'Skipped: not a PDF, image or Office file', 'skip'); continue; }}
    if (f.size > MAX) {{ row(name, 'Too big (over 4 MB): attach it in Odoo yourself', 'skip'); continue; }}
    const s = row(name, 'Waiting', 'wait'); pending++; done.hidden = true;
    queue = queue.then(async () => {{
      s.textContent = 'Uploading'; s.className = 'status wait';
      try {{
        const r = await fetch(location.pathname, {{method: 'POST', body: f, headers: {{'X-File-Name': encodeURIComponent(base)}}}});
        const a = await r.json().catch(() => ({{}}));
        if (r.ok) {{ s.textContent = a.note === 'already uploaded' ? 'Already uploaded' : 'Uploaded'; s.className = 'status ok'; }}
        else {{ s.textContent = a.error || ('Failed (' + r.status + ')'); s.className = 'status err'; }}
      }} catch (e) {{ s.textContent = 'Failed: check your connection and try this file again'; s.className = 'status err'; }}
      if (--pending === 0) done.hidden = false;
    }});
  }}
}}
for (const id of ['files', 'folder']) document.getElementById(id).addEventListener('change', e => {{ add(e.target.files); e.target.value = ''; }});
const drop = document.getElementById('drop');
drop.addEventListener('dragover', e => {{ e.preventDefault(); drop.classList.add('over'); }});
drop.addEventListener('dragleave', () => drop.classList.remove('over'));
drop.addEventListener('drop', async e => {{
  e.preventDefault(); drop.classList.remove('over');
  const files = [], walk = async entry => {{
    if (entry.isFile) files.push(await new Promise((ok, no) => entry.file(ok, no)));
    else if (entry.isDirectory) {{
      const reader = entry.createReader();
      for (let batch; (batch = await new Promise((ok, no) => reader.readEntries(ok, no))).length;) for (const c of batch) await walk(c);
    }}
  }};
  const entries = [...e.dataTransfer.items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  if (entries.length) {{ for (const en of entries) await walk(en); add(files); }} else add(e.dataTransfer.files);
}});
"""
        page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="light dark">
<title>Upload files to Odoo</title>
<style>{_CSS}{_UPLOAD_CSS}</style>
</head>
<body>
<main>{body}</main>
<script nonce="{nonce}">{script}</script>
</body>
</html>
"""
        headers = {
            "Content-Security-Policy": (
                f"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'; connect-src 'self'; "
                "form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
            ),
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        return HTMLResponse(page, headers=headers)


def _answer(status: int, message: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status, headers={"Cache-Control": "no-store"})


def _too_big(name: str) -> JSONResponse:
    return _answer(413, f"'{name}' is over 4 MB. Attach it in Odoo yourself.")


_UPLOAD_CSS = """
main{max-width:560px}
.drop{border:2px dashed var(--border);border-radius:12px;padding:28px 16px;text-align:center;color:var(--muted);margin:18px 0 0}
.drop.over{border-color:var(--accent);color:var(--accent)}
.picks{justify-content:flex-start;margin-top:14px}
.pick{margin:0;font-weight:600;padding:10px 16px;border-radius:8px;background:var(--accent);color:var(--on-accent);cursor:pointer}
.pick input{position:absolute;width:1px;height:1px;opacity:0}
.pick:focus-within{outline:2px solid var(--accent);outline-offset:2px}
.files{list-style:none;padding:0;margin:18px 0 0;font-size:14px}
.files li{display:flex;justify-content:space-between;gap:12px;padding:8px 0;border-top:1px solid var(--border)}
.files li span:first-child{overflow-wrap:anywhere}
.status{white-space:nowrap;color:var(--muted)}
.status.ok{color:#1f7a3a}.status.err{color:var(--err-text);white-space:normal;text-align:right}.status.skip{white-space:normal;text-align:right}
@media (prefers-color-scheme:dark){.status.ok{color:#7fd69a}}
"""
