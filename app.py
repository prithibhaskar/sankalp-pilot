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


@app.get("/api/policies")
def policies():
    """Policy and agreement text behind every clause reference the screen shows (for the hover popover)."""
    import config as C
    docs = {"agreement": "C&F agreement SC-AGR-CF-003", "policy": f"Trade policy {C.POLICY}",
            "pilot": "Pilot rule (not policy)"}
    out = {}
    for key, (label, text) in C.CLAUSES.items():
        doc = "pilot" if label.startswith("proposed") else "agreement" if label.startswith("C&F") else "policy"
        out[key] = {"source": docs[doc], "label": label.replace("C&F agreement ", "clause ").replace("C&F ", ""),
                    "text": text}
    return out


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


class SchemeRequest(BaseModel):
    sku_code: str | None = None       # one Tier A/B SKU; blank = all of them
    stockist_code: str | None = None  # only this stockist's warning lines


@app.post("/api/scheme")
def scheme(body: SchemeRequest):
    """December quarter-end scheme: per-SKU evidence and the stockist 2.5-month warning list. No model needed."""
    try:
        return run(task="scheme", **body.model_dump())
    except Exception as err:
        logging.exception("scheme lane failed")
        return JSONResponse({"error": f"The run failed ({type(err).__name__}: {err}). Nothing was decided; "
                                      "check the logs."}, status_code=502)


class AllocationRequest(BaseModel):
    cnf_code: str | None = None       # one C&F, e.g. CF-E01; blank = all six
    sku_code: str | None = None       # one SKU; blank = all


@app.post("/api/allocation")
def allocation(body: AllocationRequest):
    """Allocation shares vs orders per C&F, and returns to the CDC. No model needed."""
    try:
        return run(task="allocation", **body.model_dump())
    except Exception as err:
        logging.exception("allocation lane failed")
        return JSONResponse({"error": f"The run failed ({type(err).__name__}: {err}). Nothing was decided; "
                                      "check the logs."}, status_code=502)


@app.post("/api/expiry")
def expiry(body: AllocationRequest):
    """FEFO at each C&F, batches losing shelf life and short-dated dispatch. No model needed."""
    try:
        return run(task="expiry", **body.model_dump())
    except Exception as err:
        logging.exception("expiry lane failed")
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
