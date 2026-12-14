"""
The correct field mapping for each fictional portal, written by hand.

This is ground truth for the quotes and appetite evals (what each carrier
SHOULD receive) and the fake LLM's answer in unit tests. The agent never sees it.
Where a carrier has no option for a kind of business (Lakeside has no roofers,
Prairie no daycares), that value is left out on purpose: the right outcome is
"not offered", not a guess.
"""

INDUSTRY = "industry_category"
# How each portal writes dates, read off its pages by a person: MM/DD/YYYY unless listed.
DATE_FORMATS = {"lakeside.start_date": "%Y-%m-%d"}

REFERENCE_MAPPINGS = {
    "granite": {
        "insured_name": ("business_name", "as_is"),
        "fein": ("fein", "as_is"),
        "mailing_address": ("mailing_address", "as_is"),
        "risk_state": ("state", "as_is"),
        "business_class": (INDUSTRY, "choice", {
            "roofing": "Roofing contractor", "daycare": "Child day care center",
            "restaurant": "Restaurant", "other": "Other small business"}),
        "yrs_in_business": ("years_in_business", "as_is"),
        "full_time_employees": ("num_employees", "as_is"),
        "gross_sales_thousands": ("annual_revenue_usd", "thousands"),
        "owned_autos": ("num_vehicles", "as_is"),
        "max_height_ft": ("roof_max_height_ft", "as_is"),
        "hot_work": ("uses_torch_down", "yes_no"),
        "policy_effective": ("effective_date", "date"),
        "occurrence_limit": ("limit_per_occurrence", "as_is"),
        "aggregate_limit": ("limit_aggregate", "as_is"),
        "deductible": ("deductible", "as_is"),
        "losses_3yr": ("prior_claims_3yr", "as_is"),
        "incurred_3yr": ("total_incurred_3yr", "as_is"),
    },
    "harborline": {
        "applicant_legal_name": ("business_name", "as_is"),
        "location_state": ("state", "as_is"),
        "operations": ("description", "as_is"),
        "class_code": (INDUSTRY, "choice", {
            "roofing": "R-100 Roofing", "restaurant": "F-210 Restaurant / bar",
            "daycare": "C-330 Childcare", "other": "G-900 General small business"}),
        "effective_date": ("effective_date", "date"),
        "annual_revenue": ("annual_revenue_usd", "as_is"),
        "headcount": ("num_employees", "as_is"),
        "prior_claims": ("prior_claims_3yr", "as_is"),
        "total_incurred": ("total_incurred_3yr", "as_is"),
        "open_claims": ("open_claims", "as_is"),
        "roof_height_ft": ("roof_max_height_ft", "as_is"),
        "torch_down": ("uses_torch_down", "yes_no"),
        "subcontracted_percent": ("subcontracted_pct", "as_is"),
        "liquor_percent": ("alcohol_sales_pct", "as_is"),
        "each_occurrence": ("limit_per_occurrence", "as_is"),
        "general_aggregate": ("limit_aggregate", "as_is"),
        "deductible": ("deductible", "as_is"),
    },
    "lakeside": {
        "business_name": ("business_name", "as_is"),
        "state": ("state", "as_is"),
        "business_type": (INDUSTRY, "choice", {"restaurant": "Restaurant", "daycare": "Daycare", "other": "Other"}),
        "years_operating": ("years_in_business", "as_is"),
        "start_date": ("effective_date", "date"),
        "revenue": ("annual_revenue_usd", "as_is"),
        "employees": ("num_employees", "as_is"),
        "seats": ("seating_capacity", "as_is"),
        "alcohol_percent": ("alcohol_sales_pct", "as_is"),
        "children_capacity": ("licensed_capacity", "as_is"),
        "swimming_pool": ("has_pool", "yes_no"),
        "transports_children": ("transports_children", "yes_no"),
        "prior_losses": ("prior_claims_3yr", "as_is"),
        "open_claims": ("open_claims", "as_is"),
        "occurrence_limit": ("limit_per_occurrence", "as_is"),
        "aggregate_limit": ("limit_aggregate", "as_is"),
        "deductible": ("deductible", "as_is"),
    },
    "ridgeline": {
        "firm_name": ("business_name", "as_is"),
        "fein": ("fein", "as_is"),
        "state": ("state", "as_is"),
        "trade": ("roofing_work_type", "choice", {
            "residential": "Residential roofing", "commercial": "Commercial roofing",
            "both": "Residential & commercial roofing"}),
        "years_experience": ("years_in_business", "as_is"),
        "crew_size": ("num_employees", "as_is"),
        "receipts": ("annual_revenue_usd", "as_is"),
        "max_roof_height": ("roof_max_height_ft", "as_is"),
        "torch_applied": ("uses_torch_down", "yes_no"),
        "subs_used": ("uses_subcontractors", "yes_no"),
        "subs_pct": ("subcontracted_pct", "as_is"),
        "effective": ("effective_date", "date"),
        "occ": ("limit_per_occurrence", "as_is"),
        "agg": ("limit_aggregate", "as_is"),
        "ded": ("deductible", "as_is"),
        "claims_3yr": ("prior_claims_3yr", "as_is"),
        "open_claims": ("open_claims", "as_is"),
    },
    "prairie": {
        "insured": ("business_name", "as_is"),
        "physical_state": ("state", "as_is"),
        "category": (INDUSTRY, "choice", {"restaurant": "Restaurant"}),
        "years": ("years_in_business", "as_is"),
        "annual_sales": ("annual_revenue_usd", "thousands"),
        "staff": ("num_employees", "as_is"),
        "vehicles": ("num_vehicles", "as_is"),
        "seating": ("seating_capacity", "as_is"),
        "liquor_pct": ("alcohol_sales_pct", "as_is"),
        "fryers": ("has_deep_fryers", "yes_no"),
        "claims": ("prior_claims_3yr", "as_is"),
        "incurred": ("total_incurred_3yr", "as_is"),
        "eff_date": ("effective_date", "date"),
        "occ_limit": ("limit_per_occurrence", "as_is"),
        "agg_limit": ("limit_aggregate", "as_is"),
        "deductible": ("deductible", "as_is"),
    },
    # The unseen portal (app/routes/unseen_portal.py): its risk-details page, in its own words.
    "bramblecote": {
        "insd_nm": ("business_name", "as_is"),
        "cob": (INDUSTRY, "choice", {"restaurant": "5812 Eating places", "other": "8999 General commercial, NOC"}),
        "risk_st": ("state", "as_is"),
        "prop_eff": ("effective_date", "date"),
        "gross_rcpts": ("annual_revenue_usd", "as_is"),
        "fte": ("num_employees", "as_is"),
        "yrs_cur_own": ("years_in_business", "as_is"),
        "loss_ct_36": ("prior_claims_3yr", "as_is"),
        "liq_pct": ("alcohol_sales_pct", "as_is"),
        "occ_lmt": ("limit_per_occurrence", "as_is"),
        "agg_lmt": ("limit_aggregate", "as_is"),
        "ded": ("deductible", "as_is"),
    },
}


def as_field_maps(carrier: str) -> dict:
    """The reference mapping as the agent's own FieldMap objects."""
    from app.agent.submit import FieldMap
    return {name: FieldMap(portal_field=name, source=spec[0], transform=spec[1],
                           option_map=spec[2] if len(spec) > 2 else {})
            for name, spec in REFERENCE_MAPPINGS[carrier].items()}


def as_tool_answer(portal_fields: list[str]) -> dict:
    """The reference mapping for these portal fields, in the map_fields tool's format."""
    flat = {name: spec for carrier in REFERENCE_MAPPINGS.values() for name, spec in carrier.items()}
    fields = []
    for name in portal_fields:
        spec = flat.get(name)
        if spec is None:
            fields.append({"portal_field": name, "source": None, "transform": "as_is"})
        else:
            fields.append({"portal_field": name, "source": spec[0], "transform": spec[1],
                           "option_map": spec[2] if len(spec) > 2 else {}})
    return {"fields": fields}
