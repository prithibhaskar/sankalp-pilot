"""Every policy number the pilot uses, with where it comes from. Rules read from here; prompts never hold a number.

POLICY = Trade Terms, Schemes and Returns Policy, CO-POL-014 v4.2 (data-pack/02_trade_terms_and_returns_policy.pdf).
"""

POLICY = "CO-POL-014 v4.2"

# ---- Claims (policy section 5) ----
NE_DAYS_BEFORE_EXPIRY = 90       # §5.2 p.3: near expiry from 90 days before expiry to the expiry date
EXPIRED_DAYS_AFTER_EXPIRY = 90   # §5.2 p.3: expired from the expiry date to 90 days after
TRANSIT_DAYS_FROM_INVOICE = 7    # §5.2 p.3: breakage in transit / short supply within 7 days of the invoice
CREDIT_NOTE_DAYS = 30            # §5.6 p.4: credit note within 30 days of receipt of the claim

# ---- December quarter-end scheme (scheme_evidence lane; policy §4 and Annexure B) ----
TIER_A = ("PFL1001", "PFL1002", "PFL1003", "PFL1101", "PFL1102", "PFL1103", "PFL1105", "PFL1202", "PFL1301", "PFL1303")
TIER_B = ("PFL1004", "PFL1104", "PFL1201", "PFL1302", "PFL1401")   # Annexure B p.5: SKUs on the quarter-end scheme
COVER_LIMIT_MONTHS = 2.5          # §4.5 p.3: no scheme on an SKU to a stockist above 2.5 months' stock; estimated
MIN_ORDER_MULTIPLE = 1.5          # Annexure B p.5: scheme order at least 1.5x the stockist's average monthly purchase
MIN_ORDER_MONTHS = 3              # Annexure B p.5: ... of that SKU over the previous three months
MIN_RSL_SHARE = 0.60              # §7.1 p.4: no dispatch below 60% residual shelf life
DEC_WINDOW_OPENS = "2026-12-22"   # Annexure B p.5: quarter-end scheme valid from the 22nd to month-end
NEXT_SCHEME = "QS-FY27Q3"         # the scheme being decided: Dec 2026 (FY27 Q3), SC/26/12
SEP_SCHEME = "QS-FY27Q2"          # latest quarter-end scheme in the data (Sep 2026): the guide to December supply
DEC_LAST_YEAR = "QS-FY26Q3"       # Dec 2025 scheme: whose orders were already above 2.5 months
LAST_12M_FROM = "2025-10-01"      # last 12 months in the extracts: Oct 2025 to Sep 2026
NE_WINDOW_OPEN_BY = "2026-12-29"  # batches whose near-expiry window had opened by the extract end (expiry ≤ +90 days)
# Proposal settings (stated rules for the National Sales Manager to accept or change; not policy):
REVIEW_IF_DEC_RATE = 0.08         # flag an SKU for review if 8% or more of its December scheme stock came back as expiry
STANDS_OUT_MULTIPLE = 1.5         # December "stands out" if its rate is at least 1.5x every other complete quarter-end
FRESH_MONTHS_LEFT = 12            # fill scheme orders only from batches with at least 12 months' shelf life left
FREE_PER_PAID = {"A": 0.2, "B": 0.1}   # scheme terms in the invoices since Dec 2024: Tier A 10+2, Tier B 10+1
HEAVIER_LOAD_MULTIPLE = 1.2       # a quarter's loading is "heavier" than another's at 1.2x its median order vs normal month
OLDER_STOCK_MONTHS = 0.5          # a quarter's stock is "older" than another's with 0.5+ months less shelf life left
TREND_RANK_CORR = 0.7             # across closed quarter-ends, a rank correlation of 0.7+ between rate and a cause = a trend
RATE_GAP = 0.20                   # in a like-for-like pair, the worse quarter's rate must be 20%+ higher to count
SHORT_BELOW = 0.90                # a C&F is short if it supplied under 90% of paid September-scheme orders

# ---- Allocation and returns to the CDC (allocation_check lane; C&F agreement SC-AGR-CF-003, Schedule 2) ----
ALLOC_FROM, ALLOC_TO = "2026-04-01", "2026-09-30"   # H1 FY27: the period the share table uses
TOP_UP_MONTHS = 2          # Sch 2 §2.2 p.3: each C&F is topped up to 2 months of its allocated volume
RETURN_ABOVE_MONTHS = 2    # above 2 months' cover = return-to-CDC candidate (Head of Supply Chain, round 3)
RETURN_DAYS = 14           # Sch 2 §2.5 p.3: a return takes 10 to 14 days to be available at the CDC
SHARE_TOLERANCE_POINTS = 0.5   # pilot setting: a share within 0.5 points of the order share is left as it is

# ---- Expiry watch (expiry_watch lane; weekly, per Regional Distribution Manager region) ----
WATCH_RSL_SHARE = 0.70     # discovery note: weekly alert when a batch at a C&F reaches 70% shelf life left
BLOCK_DAYS = 60            # Sch 2 §2.3 p.3 and §7.1 p.4: under 60 days to expiry is blocked, not picked
FEFO_LOOKBACK_MONTHS = 6   # oldest batch per SKU 6 months ago: is any of it still on hand? (other C&Fs: none)
FEFO_SNAPSHOT_GAP_DAYS = 31  # the shipment check uses the C&F's previous count only if it is at most 31 days old
WATCH_HORIZON_MONTHS = 9   # stock expiring within 9 months of the count (by Jun 2027): sells only if picked first
REGIONS = {"CF-E01": "East", "CF-N01": "North", "CF-N02": "North", "CF-S01": "South", "CF-S02": "South",
           "CF-W01": "West"}  # Regional Distribution Manager regions, from the C&F codes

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
    "4.1": ("§4.1 p.2", "A scheme is issued by circular with a scheme code, validity, SKU list and terms."),
    "4.3": ("§4.3 p.2", "Schemes are proposed by Sales, checked by Commercial Finance for the cost accrual, and approved "
                        "by the National Sales Manager. Schemes above the cap in §4.4 also need the CFO's approval."),
    "4.4": ("§4.4 p.2", "Free goods issued under all schemes in a quarter, at PTS, must not exceed 3% of the quarter's "
                        "primary sales value of the portfolio."),
    "7.2": ("§7.2 p.4", "Stock at the C&F that falls below 60 days to expiry moves to restricted (blocked) stock in SAP "
                        "and is destroyed under §5.6. Write-off is booked against the inventory provision."),
    "4.5": ("§4.5 p.3", "A scheme must not be offered on an SKU to a stockist whose closing stock exceeds 2.5 months of "
                        "average secondary for that SKU. The RSM confirms the stockist's closing stock before the "
                        "scheme order is accepted; with no secondary data, this is confirmed in discussion with the "
                        "stockist."),
    "7.1": ("§7.1 p.4", "No dispatch to a stockist below 60% residual shelf life."),
    "B": ("Annexure B p.5", "Each circular is valid from the 22nd of the last month of the quarter to month-end. The "
                            "minimum order is 1.5 times the stockist's average monthly purchase of that SKU over the "
                            "previous three months."),
    "review": ("proposed rule, not policy", "Flag an SKU for review if 8% or more of the packs stockists bought on the last "
                           "measurable December scheme came back as near-expiry or expired claims. The rate is compared "
                           "with the SKU's other quarter-end schemes: December stands out if it is at least 1.5 times "
                           "each of them. A flag for the National Sales Manager, not a drop, and not policy."),
    "fresh": ("proposed rule, not policy", "Fill Dec 2026 (FY27 Q3) scheme orders only from batches with at least 12 months' "
                          "shelf life left when the window opens on 22 Dec 2026, and never under 60% (§7.1)."),
    "supply": ("proposed rule, not policy", "A C&F is short if it supplied under 90% of the paid packs ordered on the Sep 2026 (FY27 Q2) "
                           "scheme, the latest scheme in the data."),
    "S2.2": ("C&F Sch 2 §2.2 p.3", "Monthly replenishment from the CDC: a national forecast split by each C&F's "
                                   "allocation share for that SKU; stock topped up to 2 months of allocated volume. "
                                   "Shares are set by Demand Planning; a C&F may ask for a mid-year change through the "
                                   "Regional Distribution Manager."),
    "S2.4": ("C&F Sch 2 §2.4 p.3", "If stock cannot fill an order line, the balance is cancelled and the stockist "
                                   "reorders. Back orders are not kept."),
    "S2.5": ("C&F Sch 2 §2.5 p.3", "No stock from one C&F to another. A C&F with stock in excess of its needs may "
                                   "return it to the CDC on the Regional Distribution Manager's request, approved by "
                                   "the Head of Supply Chain. A return takes 10 to 14 days."),
    "6.3": ("C&F agreement 6.3 p.2", "The C&F picks every order first-expiry, first-out at batch level, unless the "
                                     "Company instructs otherwise in writing for a specific batch."),
    "4.3a": ("C&F agreement 4.3 p.2", "30 days' written notice before any WMS change; the Company confirms batch "
                                      "picking rules in writing before it goes live."),
    "S2.3": ("C&F Sch 2 §2.3 p.3", "The WMS proposes the batch in FEFO order; stock with under 60 days to expiry is "
                                   "blocked and must not be picked."),
    "8.3": ("§8.3 p.4", "No credit note to anyone other than the stockist to whom the goods were invoiced."),
}
