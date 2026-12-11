"""Workspace state persistence for serverless hosting: the whole workspaces
directory as ONE private object, hydrated to /tmp and written back after a
request that actually changed something.

Why one object, and why only on change: Vercel Blob on Hobby allows 2,000
Advanced operations/month (every upload/list counts; over the limit Blob is
unavailable for 30 days, not billed). So: no `list` ever, a known pathname,
one upload per mutating request (detected by a file fingerprint, so previews,
refusals and reads upload nothing), and `head` (a Simple op, 10,000/month)
as the freshness/conflict check, throttled to once per
VERITY_STATE_CHECK_S seconds per instance. A heavy trial day is ~100
mutations — an order of magnitude inside the quota.

Concurrency, honestly: object storage is not a database. Requests inside one
instance are serialised (see main.py). Across instances, a write first
checks the remote ETag against the one this instance hydrated and REFUSES
(409) rather than clobbering if they differ. The official Python SDK
(vercel-blob 0.6.3) exposes `if_match` on copy/delete but NOT on put, so the
check-then-put is not atomic: two instances mutating in the same instant can
still last-write-wins. For a single-user trial that window is theoretical;
for multi-user this module is the thing to replace with a real database,
not to harden.

Read-after-overwrite: Vercel documents that an overwritten private blob can
serve a cached body for up to ~60s unless the read bypasses cache
(`useCache:false` in the JS SDK); the Python SDK 0.6.3 get_blob() exposes no
such flag. Mitigation here: `cache_control_max_age=60` (the minimum) on
upload, and hydrate compares the body's ETag with the `head` ETag and
retries briefly on mismatch. TODO-verify at deploy: whether private
get_blob() after an overwrite is in fact stale, and whether head is
authoritative — if both are cached identically the retry sees no mismatch
and a cold instance can be up to a minute stale (never destructive: the
write check still refuses to clobber a newer ETag it can see).

Credential tripwire: an archive is refused if any connection.json in it
carries a DSN that is not the trial alias. Trial workspaces store only the
alias, so this should never fire — it exists so enabling state sync can
never quietly upload a warehouse credential to object storage.
"""
import hashlib, io, json, os, pathlib, shutil, tempfile, time, uuid, zipfile

from . import trial

PATHNAME = os.environ.get("VERITY_STATE_PATHNAME", "verity-trial/workspaces.zip")
MANIFEST = "__verity_state.json"
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024


class StateConflict(Exception):
    """Remote state moved since this instance hydrated. Refuse, don't clobber."""


class StateUnavailable(Exception):
    """State storage failed. Surfaced as 503 — never a silent 'saved'."""


# ------------------------------------------------------------------- stores
# A store is three methods over one known pathname:
#   head() -> etag | None          get() -> (bytes, etag) | None
#   put(data, overwrite) -> etag
class FileStore:
    """Local file-backed double (tests, and the local end-to-end smoke).
    Same contract as Blob, including etags and overwrite refusal."""
    def __init__(self, path):
        self.path = pathlib.Path(path)

    def _etag(self):
        return '"' + hashlib.sha256(self.path.read_bytes()).hexdigest() + '"'

    def head(self):
        return self._etag() if self.path.exists() else None

    def get(self):
        return (self.path.read_bytes(), self._etag()) if self.path.exists() else None

    def put(self, data, overwrite):
        if self.path.exists() and not overwrite:
            raise StateConflict("state object already exists")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(data); tmp.replace(self.path)
        return self._etag()


class VercelBlobStore:
    """Official Python SDK (`vercel-blob`, pinned), private store. The REST
    surface underneath is undocumented and version-fragile, so it is not
    hand-rolled here. Credentials come from env: OIDC + BLOB_STORE_ID when
    Vercel injects them, else BLOB_READ_WRITE_TOKEN (SDK discovery order).
    TODO-verify at deploy: OIDC from a Python service in a Services project;
    the token is the fallback and needs no code change."""
    def __init__(self, pathname=PATHNAME):
        self.pathname = pathname
        try:
            from vercel.blob import sync as blob
            from vercel.blob import BlobNotFoundError
        except ImportError as e:  # pragma: no cover - deploy packaging error
            raise StateUnavailable(f"vercel-blob SDK not installed: {e}")
        self.blob, self.not_found = blob, BlobNotFoundError

    def head(self):
        try:
            return self.blob.head_blob(self.pathname).etag
        except self.not_found:
            return None
        except Exception as e:
            raise StateUnavailable(f"blob head failed ({type(e).__name__})")

    def get(self):
        try:
            r = self.blob.get_blob(self.pathname, access="private")
        except self.not_found:
            return None
        except Exception as e:
            raise StateUnavailable(f"blob get failed ({type(e).__name__})")
        return r.body, r.metadata.etag

    def put(self, data, overwrite):
        try:
            r = self.blob.put_blob(self.pathname, data, access="private",
                                   content_type="application/zip",
                                   allow_overwrite=overwrite,
                                   cache_control_max_age=60)
        except Exception as e:
            raise StateUnavailable(f"blob put failed ({type(e).__name__})")
        return r.etag


def store_from_env():
    """VERITY_STATE_SYNC=blob|file (file needs VERITY_STATE_FILE). Unset = off,
    which is the local/product default: workspaces are just a directory."""
    mode = (os.environ.get("VERITY_STATE_SYNC") or "").strip().lower()
    if mode == "blob":
        return "blob", VercelBlobStore()
    if mode == "file":
        path = os.environ.get("VERITY_STATE_FILE")
        if not path:
            raise StateUnavailable("VERITY_STATE_SYNC=file needs VERITY_STATE_FILE")
        return "file", FileStore(path)
    return None, None


# ------------------------------------------------------------------ archive
def fingerprint(root):
    root = pathlib.Path(root)
    if not root.exists():
        return ()
    return tuple(sorted(
        (str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns)
        for p in root.rglob("*") if p.is_file()))


def _check_no_credentials(root):
    for p in pathlib.Path(root).glob("*/connection.json"):
        conn = (json.loads(p.read_text()) or {}).get("connection") or {}
        if conn.get("dsn") and conn["dsn"] != trial.ALIAS:
            raise StateUnavailable(
                "refusing to persist workspace state: a connection.json carries a "
                "real DSN. State sync is for alias/credential-free workspaces only.")


def pack(root, version):
    root = pathlib.Path(root)
    _check_no_credentials(root)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST, json.dumps({"version": version, "instance": uuid.uuid4().hex[:8],
                                         "at": int(time.time())}))
        if root.exists():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    z.write(p, str(p.relative_to(root)))
    data = buf.getvalue()
    if len(data) > MAX_ARCHIVE_BYTES:
        raise StateUnavailable(f"workspace state is {len(data)} bytes, over the "
                               f"{MAX_ARCHIVE_BYTES} cap — not uploading it")
    return data


def unpack(data, root):
    """Replace `root` with the archive's contents. Extracted to a sibling
    temp dir and swapped in, so a truncated download never half-eats the
    live workspaces. Member paths are validated (zip-slip)."""
    root = pathlib.Path(root)
    root.parent.mkdir(parents=True, exist_ok=True)
    staging = pathlib.Path(tempfile.mkdtemp(prefix=".verity-hydrate-", dir=root.parent))
    version = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                name = info.filename
                if name == MANIFEST:
                    version = int(json.loads(z.read(name)).get("version") or 0)
                    continue
                dest = (staging / name).resolve()
                if not str(dest).startswith(str(staging.resolve()) + os.sep):
                    raise StateUnavailable(f"state archive member escapes root: {name!r}")
                if info.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(z.read(name))
        if root.exists():
            shutil.rmtree(root)
        staging.replace(root)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return version


# --------------------------------------------------------------------- sync
class StateSync:
    def __init__(self, store, root, check_s=None):
        self.store, self.root = store, pathlib.Path(root)
        self.check_s = float(os.environ.get("VERITY_STATE_CHECK_S", "2")) if check_s is None else check_s
        self.etag = None
        self.version = 0
        self.hydrated = False
        self._checked_at = 0.0

    def _pull(self, remote_etag):
        for attempt in range(4):
            got = self.store.get()
            if got is None:
                self.etag, self.hydrated = None, True
                self.root.mkdir(parents=True, exist_ok=True)
                return
            data, etag = got
            if remote_etag is None or etag is None or etag == remote_etag or attempt == 3:
                self.version = unpack(data, self.root)
                self.etag, self.hydrated = etag or remote_etag, True
                return
            time.sleep(0.5)  # body lagging head (cached overwrite) — brief retry

    def ensure_fresh(self, force=False):
        """Hydrate on cold start; afterwards re-check the remote ETag at most
        every check_s seconds and re-hydrate only if another instance wrote."""
        now = time.monotonic()
        if self.hydrated and not force and now - self._checked_at < self.check_s:
            return
        remote = self.store.head()
        self._checked_at = now
        if not self.hydrated or remote != self.etag:
            if remote is None and self.hydrated and self.etag is not None:
                raise StateUnavailable("workspace state object vanished from storage; "
                                       "refusing to continue on a copy that cannot be saved")
            self._pull(remote)

    def persist(self):
        """Upload if (and only if) the caller says something changed. Refuses
        on ETag mismatch instead of clobbering another instance's write."""
        remote = self.store.head()
        if remote != self.etag:
            self.hydrated = False  # next request re-hydrates the truth
            raise StateConflict(
                "workspace state was changed by another instance since this one "
                "loaded it; your last change was NOT saved over it. Reload and redo it.")
        data = pack(self.root, self.version + 1)
        self.etag = self.store.put(data, overwrite=self.etag is not None)
        self.version += 1
        self._checked_at = time.monotonic()
        return self.version
