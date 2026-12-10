"""The ERCOT products the repository knows, one ``Product`` record each.

A product is named by its EMIL id. ``source`` says which API serves it (EWS or the Public API),
``is_fetched`` whether ``fetch`` downloads its documents or only lists them, ``report_type_id`` the
EWS handle, and ``display_days`` how long EWS keeps a document. ``daily_snapshot`` marks a report whose
every posting is the whole report, so ``fetch`` keeps one a day. ``kept_hours`` are the hours of the Central
day whose postings ``fetch`` keeps, for an hourly report sampled to save space; empty keeps every hour. Adding a dataset starts here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Classification = Literal["Public", "Secure", "ECEII"]
Source = Literal["ews", "public_api"]


@dataclass(frozen=True)
class Product:
    emil_id: str
    name: str
    classification: Classification
    source: Source
    is_fetched: bool
    report_type_id: int | None = None
    display_days: int | None = None
    daily_snapshot: bool = False
    kept_hours: tuple[int, ...] = ()


PRODUCTS: dict[str, Product] = {
    p.emil_id: p
    for p in (
        Product("NP7-801-M", "CRR Network Model (Long-Term)", "ECEII", "ews", True, 11204, 365),
        Product("NP7-800-M", "CRR Network Model (Monthly)", "ECEII", "ews", True, 11205, 365),
        Product("NP7-803-M", "CRR Monthly Auction Results", "Public", "ews", True, 11201, 365),
        Product("NP7-802-M", "CRR Long-Term Auction Results", "Public", "ews", True, 11203, 1095),
        Product(
            "NP4-500-SG",
            "Day-Ahead PSS/E Network Operations Model and Supporting Files",
            "ECEII", "ews", True, 13070, 31,
        ),
        Product(
            "NP4-160-SG",
            "Settlement Points List and Electrical Buses Mapping",
            "Public", "ews", True, 10008, 31,
        ),
        Product("NP3-220-SG", "Electrical Bus to Hub List", "Public", "ews", True, 10011, 31),
        Product("NP5-615-SG", "Standard Contingency List", "ECEII", "ews", True, 13006, 31),
        # GTC limits and definitions are posted to the MIS Secure Area (Protocols 3.10.7.6); the DAM package carries neither.
        Product("NP3-766-M", "Generic Transmission Limits", "ECEII", "ews", True, 11424, 31),
        Product("NP3-770-M", "Generic Transmission Constraints Methodology", "ECEII", "ews", True, 11425),
        # The Outage Scheduler's proposed, approved, accepted, rejected and withdrawn transmission outages, reposted whole every hour.
        Product("NP3-157-CD", "Consolidated Transmission Outage Report", "ECEII", "ews", True, 13446, 3, daily_snapshot=True),
        Product("NP6-6-CD", "NSA Active Constraints", "ECEII", "ews", False, 12305),
        # ERCOT's own real-time shift factors, EWS only, posted every hour; no parser yet. Two postings a day are kept,
        # one before dawn and one in the late afternoon: enough to hold our shift factors against ERCOT's at low and high load.
        Product("NP6-607-CD", "SCED Settlement Point Shift Factors", "Secure", "ews", True, 16013, 31, kept_hours=(4, 17)),
        Product("SYS-608-CD", "SCED Resource Shift Factors", "Secure", "ews", False, 12354, 31),
        Product("NP3-966-ER", "60-Day DAM Disclosure Reports", "Public", "public_api", True, 13051),
        Product("NP4-183-CD", "DAM Hourly LMPs", "Public", "public_api", True, 12328),
        Product("NP4-190-CD", "DAM Settlement Point Prices", "Public", "public_api", True, 12331),
        Product("NP4-191-CD", "DAM Shadow Prices", "Public", "public_api", True, 12332),
        Product("NP4-159-CD", "Load Distribution Factors", "Public", "public_api", True, 12324),
        # Planning-stage inputs: docs/datasets/planning-inputs.md says what each is for.
        Product("NP4-523-CD", "DAM System Lambda", "Public", "public_api", True, 13113),
        Product("NP4-200-CD", "DAM De-Energized Settlement Points in Base Case", "Public", "public_api", True, 13063),
        Product("NP4-158-SG", "DAM Electrically Similar Settlement Points", "Public", "public_api", True, 13058),
        Product("NP4-231-CD", "Electrical Bus Mapping for Heuristic Pricing", "Public", "public_api", True, 13098),
        Product("NP4-194-CD", "DAM PTP Obligation Results by Settlement Point", "Public", "public_api", False, 13042),
        Product("NP3-965-ER", "60-Day SCED Disclosure Reports", "Public", "public_api", False, 13052),
        Product("NP3-909-ER", "2-Day DAM Bids and Offers Reports", "Public", "public_api", False, 13055),
        Product("NP3-907-EX", "2-Day DAM Energy Curves", "Public", "public_api", False, 25813),
        Product("NP3-233-CD", "Hourly Resource Outage Capacity", "Public", "public_api", False, 13103),
        Product("NP1-346-ER", "Unplanned Resource Outages Report", "Public", "public_api", True, 22912),
        Product("NP3-161-CD", "Available Resource Planned Outage Capacity Margin_7 Day Plus", "Public", "public_api", False, 22470),
        Product("NP6-345-CD", "Actual System Load by Weather Zone", "Public", "public_api", False, 13101),
        Product("NP3-565-CD", "Seven-Day Load Forecast by Model and Weather Zone", "Public", "public_api", False, 14837),
        Product("NP4-732-CD", "Wind Power Production - Hourly Averaged Actual and Forecasted Values", "Public", "public_api", False, 13028),
        Product("NP4-737-CD", "Solar Power Production - Hourly Averaged Actual and Forecasted Values", "Public", "public_api", False, 13483),
        Product("NP6-86-CD", "SCED Shadow Prices and Binding Transmission Constraints", "Public", "public_api", False, 12302),
        # Reserves: the quantities ERCOT plans and what cleared in the DAM are fetched (small files, no parser yet). The demand
        # curves and the weekly real-time files are megabytes per document and the Public API keeps them for years, so they
        # are listed, with a sample of the curves archived by hand.
        Product("NP4-212-CD", "DAM and SCED Ancillary Service Demand Curves", "Public", "public_api", False, 24893),
        Product("NP4-33-CD", "DAM Ancillary Service Plan", "Public", "public_api", True, 12316),
        Product("NP4-188-CD", "DAM Clearing Prices for Capacity", "Public", "public_api", True, 12329),
        Product("NP4-532-CD", "DAM Total Ancillary Services Sold", "Public", "public_api", True, 24888),
        Product("NP6-795-ER", "Historical RTM Clearing Prices for Capacity by SCED Interval", "Public", "public_api", False, 25569),
        Product(
            "NP6-794-ER",
            "Historical Total Capability of Resources Available to Provide Ancillary Services by SCED Interval",
            "Public", "public_api", False, 25568,
        ),
        Product("NP6-792-ER", "Historical Real-Time Price Adders by SCED Interval", "Public", "public_api", False, 13231),
    )
}


def get_product(key: str | int) -> Product:
    """The product with this EMIL id (any case) or EWS report type id."""
    if isinstance(key, int) or (isinstance(key, str) and key.isdigit()):
        for product in PRODUCTS.values():
            if product.report_type_id == int(key):
                return product
    elif key.upper() in PRODUCTS:
        return PRODUCTS[key.upper()]
    raise KeyError(f"Unknown product {key!r}; known EMIL IDs: {', '.join(PRODUCTS)}")
