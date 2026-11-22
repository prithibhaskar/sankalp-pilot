"""Every policy number the pilot uses, with where it comes from. Rules read from here; prompts never hold a number.

POLICY = Trade Terms, Schemes and Returns Policy, CO-POL-014 v4.2 (data-pack/02_trade_terms_and_returns_policy.pdf).
"""

POLICY = "CO-POL-014 v4.2"

# ---- Claims (policy section 5) ----
NE_DAYS_BEFORE_EXPIRY = 90       # §5.2 p.3: near expiry from 90 days before expiry to the expiry date
EXPIRED_DAYS_AFTER_EXPIRY = 90   # §5.2 p.3: expired from the expiry date to 90 days after
TRANSIT_DAYS_FROM_INVOICE = 7    # §5.2 p.3: breakage in transit / short supply within 7 days of the invoice
CREDIT_NOTE_DAYS = 30            # §5.6 p.4: credit note within 30 days of receipt of the claim

# ---- Data limits (Overview, data dictionary) ----
BATCH_MASTER_FROM = "2023-10-01"  # batch master covers batches made from Oct 2023; older ones "predate the data"
EXTRACT_END = "2026-09-30"        # last day in the extracts (claims register, sales)

# ---- Input checks (pilot settings, not policy) ----
MIN_CHARS = 20          # shortest real claim email is 38 characters
MAX_CHARS = 4000        # longest real claim email is 361 characters
MAX_CLAIM_LINES = 20    # caps how many line checks one email can start
MAX_TOOL_TRIPS = 4      # investigate loop stops after 4 lookups

# Policy text shown as evidence next to each rule.
CLAUSES = {
    "5.1": ("§5.1 p.3", "Non-saleable returns are received only at the C&F that billed the stock."),
    "5.2": ("§5.2 p.3", "Near expiry: 90 days before expiry to expiry. Expired: expiry to 90 days after. "
                        "Breakage and short supply: within 7 days of the invoice. Outside the window: rejected."),
    "5.3": ("§5.3 p.3", "A valid claim quotes the original Pfizer invoice number on which the stock was supplied."),
    "5.4": ("§5.4 p.3", "Without an invoice reference, the claim may be verified on the stockist's purchases of that "
                        "batch with written approval from the Area Manager."),
    "5.5": ("§5.5 p.3", "Quantity claimed for a batch must not exceed the packs of that batch invoiced to that "
                        "stockist, including free packs."),
    "5.6": ("§5.6 p.4", "Check for an earlier claim on the same stockist and batch. Credit note within 30 days."),
    "8.3": ("§8.3 p.4", "No credit note to anyone other than the stockist to whom the goods were invoiced."),
}
