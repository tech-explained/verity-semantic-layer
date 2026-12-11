"""Vercel Services backend entrypoint (copied to backend/main.py by
infra/vercel/prepare.py). The product app, unchanged — trial mode and state
sync are env, not a fork. No uvicorn/Mangum: the current Vercel Python
runtime loads the ASGI `app` itself."""
import pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from apps.api.main import app  # noqa: F401
