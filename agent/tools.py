"""@tool wrappers around data.py for the investigate loop. Exact facts come from here, never from the model."""
from langchain_core.tools import tool

from agent import data

MAX_ROWS = 12  # keep tool results short; the model only needs candidates


@tool
def find_sku_by_name(product: str) -> list[dict]:
    """Find SKUs whose product description contains every word given, e.g. 'amlo 5' or 'iron folic'.
    Use short words; try fewer words if nothing is found."""
    return data.find_sku_by_name(product)[:MAX_ROWS]


@tool
def invoices_for(stockist_code: str, sku_code: str) -> list[dict]:
    """This stockist's supplied invoice lines for one SKU (invoice, date, batch, packs). Latest first."""
    return data.invoices_for(stockist_code, sku_code)[::-1][:MAX_ROWS]


@tool
def lookup_batch(batch_no: str) -> dict:
    """One batch from the batch master (SKU, manufacture and expiry dates), or found=False."""
    b = data.batch(batch_no)
    return {"found": False, "batch_no": batch_no, "near_matches": data.near_batches(batch_no)} if b is None else {"found": True, **b}


TOOLS = [find_sku_by_name, invoices_for, lookup_batch]
