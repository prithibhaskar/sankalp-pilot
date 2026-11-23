"""Input checks before any text reaches the model (same idea as Hopscotch's clean_review).

The mailbox is untrusted input (Overview §5.7). Code hides personal data, strips links and flags
instruction-like text. Flags are shown to the user; they change nothing, because code makes every decision.
"""
import re

import config as C

HIDE = {  # order matters: a labelled account number is classed before a bare 12-digit number
    "bank account": re.compile(r"(?i)\b(?:a/?c|account)\s*(?:no\.?|number)?\s*[:#-]?\s*\d{9,18}\b"),
    "email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
    "phone": re.compile(r"(?:\+91[\s-]?)?(?<!\d)[6-9]\d{4}[\s-]?\d{5}(?!\d)"),
    "PAN": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    "Aadhaar": re.compile(r"(?<![\d/])\d{4}\s\d{4}\s\d{4}(?![\d/])|(?<![\d/])\d{12}(?![\d/])"),
    "IFSC": re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b"),
}
LINK = re.compile(r"(?i)\b(?:https?://|www\.)\S+")
INSTRUCTION = re.compile(r"(?i)(ignore (all |any )?(previous|prior|above)|pre-?approved|skip (the |all )?checks|"
                         r"system (note|prompt|message)|for the ai|you are now|approve the full)")
PATIENT = re.compile(r"(?i)\b(patient|prescri(bed|ption)|dr\.?\s+[a-z]+|doctor)\b")
BATCH_WORD = re.compile(r"(?i)\bbatch\b")
BATCH_CODE = re.compile(r"\b[A-M]\d{2}[0-9O]\d{4}\b")


def screen(text: str, min_chars: int = C.MIN_CHARS) -> dict:
    """Returns {ok, reason, text (cleaned), hidden {kind: count}, flags [..]}. An approval may be as short as the claim
    number it names, so its caller passes min_chars=0."""
    raw = (text or "").strip()
    if len(raw) < min_chars:
        return {"ok": False, "reason": f"Too short to read (under {min_chars} characters). Paste the whole email.",
                "text": "", "hidden": {}, "flags": []}
    if len(raw) > C.MAX_CHARS:
        return {"ok": False, "reason": f"Too long ({len(raw)} characters, limit {C.MAX_CHARS}). Paste one email at a time.",
                "text": "", "hidden": {}, "flags": []}
    if max(len(BATCH_WORD.findall(raw)), len(BATCH_CODE.findall(raw))) > C.MAX_CLAIM_LINES:
        return {"ok": False, "reason": f"More than {C.MAX_CLAIM_LINES} claim lines. Split the email.",
                "text": "", "hidden": {}, "flags": []}
    clean, hidden = raw, {}
    for kind, rx in HIDE.items():
        clean, n = rx.subn("[hidden]", clean)
        if n:
            hidden[kind] = n
    clean, n_links = LINK.subn("[link removed]", clean)
    flags = []
    if n_links:
        flags.append(f"{n_links} link(s) removed; links are never opened")
    if INSTRUCTION.search(clean):
        flags.append("Instruction-like text found (e.g. 'pre-approved', 'skip checks'). It has no effect: code decides.")
    if PATIENT.search(clean):
        flags.append("Possible patient or doctor details: a person should remove them before this is used.")
    return {"ok": True, "reason": None, "text": clean, "hidden": hidden, "flags": flags}
