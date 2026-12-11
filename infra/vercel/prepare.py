"""Assemble the Vercel Services deployment layout, without moving product code.

Vercel Services wants sibling service roots (frontend/ Next.js, backend/
FastAPI) under one vercel.json. This repo is apps/web + apps/api + packages/
at the root, and the Python app resolves its root as parents[2] of
apps/api/main.py — so neither "root directory = apps/web" (Python packages
outside the project) nor pointing a service at apps/api (packages/ outside
the service) is clean, and restructuring the product for one host is worse.
So: copy, don't move.

    .vercel-stage/
      vercel.json            services + private backend binding, frontend-only routing
      frontend/              apps/web (no node_modules/.next) + .env.production
      backend/               main.py shim, requirements.txt, apps/api, packages/
                             (no evals/tests/caches), semantic-demo packs (YAML only)

Only the frontend is routed publicly; the backend is reachable solely through
the BACKEND_URL service binding used by frontend/app/api/backend. Nothing
secret is written here — .env.production carries one relative path. The
stage's .vercel/ link directory is preserved across re-prepares.

Usage: python3 infra/vercel/prepare.py [--out DIR]   (default .vercel-stage/)
"""
import argparse, pathlib, shutil, sys

REPO = pathlib.Path(__file__).resolve().parents[2]
HERE = pathlib.Path(__file__).resolve().parent
JUNK = shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules", ".next",
                              "test_*.py", "*.db", "*.jsonl", ".DS_Store")

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default=str(REPO / ".vercel-stage"))
    stage = pathlib.Path(ap.parse_args().out).resolve()
    if stage == REPO or REPO in stage.parents and stage.name in ("apps", "packages"):
        sys.exit("refusing to stage over product code")
    link = stage / ".vercel"
    saved = None
    if link.exists():  # keep the project link; everything else is rebuilt
        saved = stage.parent / (stage.name + "-vercel-link")
        if saved.exists(): shutil.rmtree(saved)
        link.replace(saved)
    if stage.exists(): shutil.rmtree(stage)
    stage.mkdir(parents=True)
    if saved: saved.replace(link)

    shutil.copy(HERE / "vercel.json", stage / "vercel.json")
    (stage / ".vercelignore").write_text(
        "node_modules\n.next\n__pycache__\n*.pyc\n*.db\n.env.local\n")

    # frontend: the real Next.js app, API base relative to this origin
    shutil.copytree(REPO / "apps/web", stage / "frontend", ignore=JUNK)
    (stage / "frontend" / ".env.production").write_text(
        "# Same origin: app/api/backend proxies to the private Python service.\n"
        "# Not a secret, and nothing secret may ever join it (NEXT_PUBLIC_* ships\n"
        "# to the browser).\nNEXT_PUBLIC_VERITY_API=/api/backend\n")

    # backend: product Python at the shape it already expects
    backend = stage / "backend"
    shutil.copytree(REPO / "apps/api", backend / "apps/api", ignore=JUNK)
    for pkg in ("connectors", "demo", "pipelines", "query", "semantic"):
        shutil.copytree(REPO / "packages" / pkg, backend / "packages" / pkg, ignore=JUNK)
    (backend / "packages" / "__init__.py").write_text("") if not (backend / "packages" / "__init__.py").exists() else None
    for pack in ("pack", "draft-pack"):  # demo is 403 in trial; YAML kept so imports/paths stay real
        shutil.copytree(REPO / "semantic-demo" / pack, backend / "semantic-demo" / pack, ignore=JUNK)
    shutil.copy(HERE / "backend_main.py", backend / "main.py")
    shutil.copy(HERE / "requirements.txt", backend / "requirements.txt")
    (backend / ".python-version").write_text("3.12\n")

    files = [p for p in stage.rglob("*") if p.is_file()]
    size = sum(p.stat().st_size for p in files)
    leaked = [str(p.relative_to(stage)) for p in files
              if p.suffix in (".db", ".jsonl") or p.name in (".env", ".env.local")]
    assert not leaked, f"state/secrets in stage: {leaked}"
    print(f"staged {stage}: {len(files)} files, {size/1e6:.1f} MB "
          f"(frontend + backend; no node_modules, caches, tests, evals, demo DB, or env secrets)")

if __name__ == "__main__":
    main()
