"""FastAPI entrypoint: routes only, no logic. Vercel finds the FastAPI instance named `app` here.

Run locally:   uvicorn app:app --reload        then open http://127.0.0.1:8000
On Vercel:     public/ is served from the CDN; /api/* reaches this app.
"""
import logging
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from agent.graph import run

app = FastAPI(title="Project Sankalp pilot")
ROOT = Path(__file__).resolve().parent


class ClaimRequest(BaseModel):
    text: str | None = None           # a pasted claim email
    claim_no: str | None = None       # or a claim number from the register
    approval: str | None = None       # optional pasted Area Manager approval (§5.4)
    claim_date: str | None = None     # date the email was received, YYYY-MM-DD
    stockist_code: str | None = None  # stockist the mailbox maps the sender to


@app.get("/api/health")
def health():
    """Quick check that the deployment is alive and the key is configured."""
    return {"ok": True, "model_key_set": bool(os.getenv("OPENROUTER_API_KEY"))}


@app.post("/api/claim")
def claim(body: ClaimRequest):
    """Run one claim email or claim number through the graph: recommendation, checks and evidence."""
    if not (body.text or body.claim_no):
        return JSONResponse({"error": "Paste an email or enter a claim number."}, status_code=400)
    try:
        return run(**body.model_dump())
    except ValueError as err:  # no model key: the claim-number lane still works without one
        return JSONResponse({"error": f"{err} The claim-number lane works without a model."}, status_code=503)
    except Exception as err:  # provider down, bad model output or a bug: name it instead of a bare 500
        logging.exception("graph run failed")
        return JSONResponse({"error": f"The run failed ({type(err).__name__}: {err}). Nothing was decided; "
                                      "check the logs."}, status_code=502)


@app.get("/")
def index():
    return FileResponse(ROOT / "public" / "index.html")


# On Vercel the public/ folder is served by the platform, and Vercel's docs say not to
# mount it. On your laptop nothing serves it, so mount it only when not on Vercel.
if not os.getenv("VERCEL"):
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=ROOT / "public"), name="public")
