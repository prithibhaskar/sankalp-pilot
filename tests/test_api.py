"""The API end to end with a fake model: no key, no cost."""
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import agent.graph as g
from agent.prompts import ClaimLine, EmailRead
from app import app

client = TestClient(app)


class FakeLLM:
    """Reads the email as given in `read`; writes a note; never asks for tools."""

    def __init__(self, read: EmailRead, note: str = "Recommendation as shown."):
        self.read, self.note = read, note

    def with_structured_output(self, schema):
        fake = self

        class _S:
            def invoke(self, messages):
                return fake.read
        return _S()

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        return AIMessage(content=self.note)


def no_key():
    raise ValueError("OPENROUTER_API_KEY is not set.")


def test_health():
    assert client.get("/api/health").json()["ok"] is True


def test_claim_number_lane_works_without_a_model(monkeypatch):
    monkeypatch.setattr(g, "get_llm", no_key)
    body = client.post("/api/claim", json={"claim_no": "CLM-2607-02627"}).json()
    r = body["results"][0]
    assert r["recommendation"].startswith("Straight through")
    assert [c["passed"] for c in r["checks"]] == [True, True, True, True]
    assert body["summary_source"].startswith("template")
    assert any(e["file"] == "expiry_claims.csv" or e["file"] == "primary_sales.csv" for e in r["evidence"])


def test_repeat_claim_goes_to_a_person(monkeypatch):
    monkeypatch.setattr(g, "get_llm", no_key)
    r = client.post("/api/claim", json={"claim_no": "CLM-2605-04488"}).json()["results"][0]
    assert r["recommendation"].startswith("Already credited")  # credited in the register
    assert r["review"] == "Needs a person"
    assert any("CLM-2603-01616" in x for x in r["reasons"])


def test_unknown_claim_is_not_found(monkeypatch):
    monkeypatch.setattr(g, "get_llm", no_key)
    r = client.post("/api/claim", json={"claim_no": "CLM-2609-99999"}).json()["results"][0]
    assert r["recommendation"] == "Not found"


def test_email_lane_with_fake_model(monkeypatch):
    read = EmailRead(intent="claim", lines=[ClaimLine(product="Linezolid 600", batch="L2400579", quantity=38, unit="strips",
                                                      invoice="INV/S01/2507/044588")])
    monkeypatch.setattr(g, "get_llm", lambda: FakeLLM(read, note="Credit 38 packs of L2400579."))
    text = "Linezolid 600 mg tablets, batch L2400579, exp Oct-26, 38 strips, inv INV/S01/2507/044588"
    body = client.post("/api/claim", json={"text": text, "stockist_code": "STK0117", "claim_date": "2026-10-01"}).json()
    assert body["results"][0]["recommendation"].startswith("Straight through")
    assert body["summary_source"] == "model, numbers checked"


def test_invented_number_in_note_falls_back_to_template(monkeypatch):
    read = EmailRead(intent="claim", lines=[ClaimLine(batch="L2400579", quantity=38, invoice="INV/S01/2507/044588")])
    monkeypatch.setattr(g, "get_llm", lambda: FakeLLM(read, note="Credit 9999 packs."))
    text = "Linezolid 600 mg tablets, batch L2400579, exp Oct-26, 38 strips, inv INV/S01/2507/044588"
    body = client.post("/api/claim", json={"text": text, "stockist_code": "STK0117", "claim_date": "2026-10-01"}).json()
    assert body["summary_source"].startswith("template (model note had a number")


def test_model_cannot_add_a_batch_that_is_not_in_the_email(monkeypatch):
    read = EmailRead(intent="claim", lines=[ClaimLine(batch="K2300101", quantity=5)])  # not in the text
    monkeypatch.setattr(g, "get_llm", lambda: FakeLLM(read, note="No batch found."))
    body = client.post("/api/claim", json={"text": "Please take back 5 strips of Azithro, batch unknown.",
                                           "stockist_code": "STK0117", "claim_date": "2026-10-01"}).json()
    r = body["results"][0]
    assert r["batch_no"] is None and r["recommendation"] == "Needs a person"  # dropped, then sent to investigate


def test_email_needs_the_model(monkeypatch):
    monkeypatch.setattr(g, "get_llm", no_key)
    r = client.post("/api/claim", json={"text": "Linezolid batch L2400579 38 strips please credit", "stockist_code": "STK0117"})
    assert r.status_code == 503


def test_empty_request_is_rejected():
    assert client.post("/api/claim", json={}).status_code == 400


def test_no_invoice_claim_with_named_approval_and_transit_anchor(monkeypatch):
    """Short supply with no invoice reference: 7 days counted from the stockist's latest invoice of that batch."""
    monkeypatch.setattr(g, "get_llm", no_key)
    r = client.post("/api/claim", json={"claim_no": "CLM-2404-04181", "approval": "Approved CLM-2404-04181 - AM"}).json()["results"][0]
    window = next(c for c in r["checks"] if c["rule"] == "window")
    assert window["passed"] is True and "latest invoice" in window["detail"]
    assert r["review"].startswith("Straight through")


def test_already_credited_claim_is_marked_processed(monkeypatch):
    """CLM-2404-04177 was credited by CN/S02/2405/45970: the checks still run, but as a review of that decision."""
    monkeypatch.setattr(g, "get_llm", no_key)
    r = client.post("/api/claim", json={"claim_no": "CLM-2404-04177"}).json()["results"][0]
    assert r["register_status"] == "Credited"
    assert r["recommendation"] == "Already credited: CN/S02/2405/45970 on 2024-05-30, no new credit note"
    assert not r["recommendation"].startswith("Straight through")
    assert r["review"].startswith("Straight through")
    assert "do not raise a second credit note" in r["reasons"][0]
    assert any(e["file"] == "expiry_claims.csv" and e["values"]["claim_no"] == "CLM-2404-04177" for e in r["evidence"])


def test_already_rejected_claim_is_marked_processed(monkeypatch):
    monkeypatch.setattr(g, "get_llm", no_key)
    r = client.post("/api/claim", json={"claim_no": "CLM-2504-04435"}).json()["results"][0]
    assert r["register_status"] == "Rejected"
    assert r["recommendation"].startswith("Already rejected")
    assert r["review"] == "Needs a person"


def test_pending_claim_is_not_marked_processed(monkeypatch):
    monkeypatch.setattr(g, "get_llm", no_key)
    r = client.post("/api/claim", json={"claim_no": "CLM-2607-02627"}).json()["results"][0]
    assert "register_status" not in r and "review" not in r
    assert r["recommendation"].startswith("Straight through")
    assert not any(x.startswith("Already processed") for x in r["reasons"])


def test_policies_endpoint_has_text_for_every_clause():
    import config as C
    p = client.get("/api/policies").json()
    assert set(p) == set(C.CLAUSES)
    assert p["7.1"]["source"].startswith("Trade policy") and "60% of total shelf life" not in p["7.1"]["label"]
    assert p["S2.5"]["source"] == "C&F agreement SC-AGR-CF-003" and p["S2.5"]["label"] == "Sch 2 §2.5 p.3"
    assert p["drop"]["source"] == "Pilot rule (not policy)"
