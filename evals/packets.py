"""
Submission packets for the document evals, built in code from the 50 seeded
personas, so the ground truth is exact.

Each packet is what a broker receives for one business:
  - an email (.eml) from the owner or their retail agent, in one of 4 styles
  - usually the expiring policy's declarations page (PDF)
  - usually a carrier loss run (PDF), with claims inside and outside the
    3-year window, some still open

Some packets are built to be hard:
  - the dec page shows last year's headcount while the email has this year's
    (a conflict the agent must flag, not resolve)
  - a document is missing, so some facts must stay gaps
  - the email has signatures, phone numbers and quoted replies (noise)

While writing each document, the generator records the exact text it wrote
for every fact (`rendered`). The eval's citation checker uses that record,
not the agent's own parsing, to judge whether a cited span really states
the value.

  .venv/bin/python -m evals.packets            list the packets
  .venv/bin/python -m evals.packets --write 3  write the first 3 to data/packets/
"""

import random
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

from fpdf import FPDF
from pydantic import BaseModel

from app.agent.questions import applicable_industry_questions
from app.agent.schema import US_STATES
from evals.personas import CITIES, Persona, build_personas

SEED = 4242
AS_OF = date(2026, 12, 1)           # when the packets were "sent"
OTHER_CITIES = ["Fairview", "Riverton", "Lakewood", "Greenville", "Milford", "Oak Park", "Brookside"]
STREETS = ["Main St", "Commerce Dr", "Industrial Blvd", "Oak Ave", "Market St", "Ridge Rd", "Harbor Way"]
# Fictional carriers, agencies and people.
PRIOR_CARRIERS = ["Thornfield Casualty", "Bluewater Indemnity", "Marrow Creek Mutual", "Lanternfield Insurance"]
AGENTS = [("Dana Whitfield", "Brightline Insurance Agency"), ("Marcus Oyelaran", "Fernhill Risk Partners"),
          ("Priya Raman", "Cobalt Coast Insurance"), ("Tom Ekberg", "Northgate Agency Group")]
CLAIM_TYPES = {
    "roofing": ["Fall from ladder - subcontractor injury", "Water damage to client home after storm",
                "Damaged vehicle from falling debris", "Property damage - torn flashing"],
    "daycare": ["Child injury on playground", "Slip and fall - parent at pickup", "Allergic reaction",
                "Property damage - broken window"],
    "restaurant": ["Slip and fall - customer", "Kitchen grease fire", "Food illness complaint",
                   "Burn injury - customer"],
    "other": ["Slip and fall - customer", "Damage to customer property", "Vehicle accident on delivery",
              "Products complaint"],
}
EMAIL_STYLES = ["agent_bullets", "owner_casual", "forwarded", "terse"]
NUMBER_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
                10: "ten", 11: "eleven", 12: "twelve", 15: "fifteen", 20: "twenty"}


class Packet(BaseModel):
    id: int
    persona_id: int
    category: str
    email_style: str
    documents: list[tuple[str, bytes]]
    truth: dict[str, Any]                 # every true fact: owner's, ACORD and computed
    owner_unknown: list[str]              # facts the owner doesn't know (never in the email)
    in_documents: list[str]               # facts some document states
    conflicts: dict[str, list[Any]]       # field -> [current value (email), stale value (dec page)]
    rendered: dict[str, dict[str, list[str]]]  # filename -> field -> exact strings written for the value
    quotes: dict[str, dict[str, list[str]]]    # filename -> field -> the whole lines they were written in
    claims: list[dict]
    effective_date: str
    has_prior_policy: bool
    has_loss_run: bool


def money(n: int) -> str:
    return f"${n:,}"


def short_money(n: int) -> str:
    if n >= 1_000_000 and n % 100_000 == 0:
        return f"${n / 1_000_000:g}M"
    if n % 1_000 == 0:
        return f"${n // 1000}k"
    return money(n)


def us_date(d: date) -> str:
    return d.strftime("%m/%d/%Y")


def long_date(d: date) -> str:
    return d.strftime("%B ") + str(d.day) + d.strftime(", %Y")


class Writer:
    """Collects lines of a document and remembers the exact text written for each fact."""

    def __init__(self, filename: str, rendered: dict, quotes: dict):
        self.filename, self.lines = filename, []
        self.rendered = rendered.setdefault(filename, {})
        self.quotes = quotes.setdefault(filename, {})

    def line(self, template: str, **facts):
        """template uses {field} slots; facts maps field -> (value_text). Records each value_text."""
        text = template.format(**{f: t for f, t in facts.items()})
        for field, value_text in facts.items():
            self.rendered.setdefault(field, []).append(str(value_text))
            self.quotes.setdefault(field, []).append(text)
        self.lines.append(text)

    def plain(self, text: str = ""):
        self.lines.append(text)


def make_pdf(lines: list[str], title: str) -> bytes:
    pdf = FPDF(format="Letter")
    pdf.set_creation_date(datetime(2026, 12, 1, tzinfo=timezone.utc))   # same bytes every time
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 9, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=10)
    for text in lines:
        pdf.cell(0, 6, text, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def make_eml(sender: str, to: str, subject: str, sent: date, body: str) -> bytes:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg["Date"] = sent.strftime("%a, %d %b %Y 09:14:00 -0500")
    msg.set_content(body)
    return bytes(msg)


def build_packet(persona: Persona) -> Packet:
    rng = random.Random(SEED + persona.id)
    p = persona
    known = dict(p.truth)
    truth = {**p.truth, **p.unknown_truth}
    work = truth.get("roofing_work_type")
    if any(word in truth["description"] and word != work for word in ("residential", "commercial")):
        truth["description"] = "roof repair and replacement business"   # never contradict the work type
    state = truth["state"]
    city = CITIES.get(state) or rng.choice(OTHER_CITIES)
    effective = AS_OF + timedelta(days=rng.randint(20, 120))
    acord = {
        "mailing_address": f"{rng.randint(100, 9899)} {rng.choice(STREETS)}, {city}, {state} {rng.randint(10000, 99899)}",
        "fein": f"00-{rng.randint(1000000, 9999999)}",           # prefix 00 is never issued: fictional
        "effective_date": effective.isoformat(),
        "prior_carrier": rng.choice(PRIOR_CARRIERS),
        "expiring_policy_number": f"GL-{effective.year - 1}-{rng.randint(10000, 99999)}",
        "expiring_premium": round(rng.randint(1500, 30000), -1),
        "deductible": rng.choice([500, 1000, 1000, 2500]),
    }
    acord["limit_per_occurrence"], acord["limit_aggregate"] = rng.choice(
        [(1_000_000, 2_000_000), (1_000_000, 2_000_000), (2_000_000, 4_000_000), (500_000, 1_000_000)])

    # Claims: the persona's count inside the 3-year window, sometimes one older claim outside it.
    window_start = effective.replace(year=effective.year - 3)
    claims = []
    for _ in range(truth["prior_claims_3yr"]):
        when = window_start + timedelta(days=rng.randint(15, (effective - window_start).days - 45))
        claims.append({"date": when, "type": rng.choice(CLAIM_TYPES[p.category]),
                       "incurred": round(rng.randint(800, 60000), -2), "open": rng.random() < 0.25})
    if rng.random() < 0.4:
        when = window_start - timedelta(days=rng.randint(30, 300))
        claims.append({"date": when, "type": rng.choice(CLAIM_TYPES[p.category]),
                       "incurred": round(rng.randint(800, 40000), -2), "open": False})
    claims.sort(key=lambda c: c["date"])
    recent = [c for c in claims if c["date"] >= window_start]
    truth.update(acord, total_incurred_3yr=sum(c["incurred"] for c in recent),
                 open_claims=sum(c["open"] for c in recent))

    has_prior = rng.random() < 0.9
    has_loss_run = rng.random() < 0.85
    conflicts = {}
    if has_prior and rng.random() < 0.3:
        stale = max(1, truth["num_employees"] - rng.randint(1, 3))
        conflicts["num_employees"] = [truth["num_employees"], stale]

    rendered: dict[str, dict[str, list[str]]] = {}
    quotes: dict[str, dict[str, list[str]]] = {}
    documents: list[tuple[str, bytes]] = []
    slug = f"{p.id:02d}-" + truth["business_name"].lower().replace(" ", "-")

    # ---- The email -------------------------------------------------------------------------
    # Rotated so that every industry gets every style (personas cycle through industries by 4).
    style = EMAIL_STYLES[(p.id + p.id // 4) % 4]
    agent_name, agency = rng.choice(AGENTS)
    eml_name = f"{slug}-email.eml"
    w = Writer(eml_name, rendered, quotes)
    industry_facts = [q.field for q in applicable_industry_questions(truth) if q.field in known]
    told = set(rng.sample(industry_facts, k=len(industry_facts) // 2)) if industry_facts else set()
    for follow_up, lead_in in (("subcontracted_pct", "uses_subcontractors"), ("alcohol_sales_pct", "serves_alcohol")):
        if follow_up in told:
            told.add(lead_in)   # nobody writes "20% subcontracted" without it meaning they use subs
    say_vehicles = rng.random() < 0.7 or "num_vehicles" in conflicts
    say_years = rng.random() < 0.7
    say_limits = rng.random() < 0.5 or not has_prior
    say_deductible = say_limits and (rng.random() < 0.6 or not has_prior)
    say_revenue = "annual_revenue_usd" in known
    say_no_claims = truth["prior_claims_3yr"] == 0 and "prior_claims_3yr" in known and rng.random() < 0.5
    employees = truth["num_employees"]

    def industry_line(field):
        value = truth[field]
        if field == "roof_max_height_ft":
            w.line("Tallest roofs we work on are about {roof_max_height_ft} ft.", roof_max_height_ft=value)
        elif field == "roofing_work_type":
            text = {"both": "both residential and commercial"}.get(value, value)
            w.line("Work is {roofing_work_type} roofing.", roofing_work_type=text)
        elif field == "uses_torch_down":
            w.line("{uses_torch_down}", uses_torch_down="We do some torch-down work." if value else
                   "No torch-down or hot work.")
        elif field == "uses_subcontractors":
            w.line("{uses_subcontractors}", uses_subcontractors="We use subcontractors on some jobs." if value
                   else "We don't use subcontractors.")
        elif field == "subcontracted_pct":
            w.line("Roughly {subcontracted_pct}% of the work is subcontracted.", subcontracted_pct=value)
        elif field == "licensed_capacity":
            w.line("Licensed for {licensed_capacity} children.", licensed_capacity=value)
        elif field == "state_licensed":
            w.line("{state_licensed}", state_licensed="State licensed: yes." if value else
                   "We are not state licensed yet.")
        elif field == "transports_children":
            w.line("{transports_children}", transports_children="We transport children for field trips." if value
                   else "We don't transport children.")
        elif field == "has_pool":
            w.line("{has_pool}", has_pool="There is a swimming pool on the premises." if value else
                   "No pool on the premises.")
        elif field == "seating_capacity":
            w.line("{seating_capacity} seats.", seating_capacity=value)
        elif field == "serves_alcohol":
            w.line("{serves_alcohol}", serves_alcohol="We serve beer and wine." if value else
                   "We don't serve alcohol.")
        elif field == "alcohol_sales_pct":
            w.line("Alcohol is about {alcohol_sales_pct}% of sales.", alcohol_sales_pct=value)
        elif field == "has_deep_fryers":
            w.line("{has_deep_fryers}", has_deep_fryers="Kitchen has deep fryers." if value else
                   "No deep fryers in the kitchen.")
        elif field == "offers_delivery":
            w.line("{offers_delivery}", offers_delivery="We deliver with our own drivers." if value else
                   "No delivery.")

    if style == "agent_bullets":
        w.plain("Hi team,")
        w.plain("")
        w.line("Please market the account below for a {effective_date} effective date.",
               effective_date=us_date(effective))
        w.plain("")
        w.line("- Named insured: {business_name}", business_name=truth["business_name"])
        w.line("- Operations: {description}", description=truth["description"])
        w.line("- Location: {city}, {state}", city=city, state=state)
        w.line("- Employees: {num_employees}", num_employees=employees)
        if say_revenue:
            w.line("- Annual revenue: {annual_revenue_usd}", annual_revenue_usd=money(truth["annual_revenue_usd"]))
        if say_vehicles:
            w.line("- Vehicles: {num_vehicles}", num_vehicles=truth["num_vehicles"])
        if say_years:
            w.line("- Years in business: {years_in_business}", years_in_business=truth["years_in_business"])
        if say_limits:
            w.line("- Limits requested: {limit_per_occurrence} per occurrence / {limit_aggregate} aggregate",
                   limit_per_occurrence=money(acord["limit_per_occurrence"]),
                   limit_aggregate=money(acord["limit_aggregate"]))
        if say_deductible:
            w.line("- Deductible: {deductible}", deductible=money(acord["deductible"]))
        if say_no_claims:
            w.line("- Loss history: {prior_claims_3yr} claims in the last 3 years", prior_claims_3yr="no")
        w.plain("")
        for field in sorted(told):
            industry_line(field)
        w.plain("")
        w.plain("Prior dec page and loss runs attached where we have them.")
        w.plain("")
        w.plain(f"Thanks,\n{agent_name}\n{agency}\n(555) 01{rng.randint(10, 99)}-{rng.randint(1000, 9999)}")
        sender, subject = f"{agent_name} <{agent_name.split()[0].lower()}@example.com>", \
            f"New submission: {truth['business_name']}"
    elif style in ("owner_casual", "forwarded"):
        if style == "forwarded":
            w.plain(f"Forwarding from the client below - {agent_name}, {agency}, Suite {rng.randint(100, 900)}.")
            w.plain("")
            w.plain("---------- Forwarded message ---------")
        w.plain("Hi,")
        w.plain("")
        w.line("Our general liability renews on {effective_date} and I'd like quotes.",
               effective_date=long_date(effective))
        w.line("We're {business_name}, a {description}", business_name=truth["business_name"],
               description=truth["description"])
        w.line("based in {city}, {state_name}.", city=city, state_name=US_STATES[state])
        rendered[eml_name].setdefault("state", []).append(US_STATES[state])
        quotes[eml_name].setdefault("state", []).append(w.lines[-1])
        word = NUMBER_WORDS.get(employees)
        emp_text = word if word and rng.random() < 0.5 else str(employees)
        w.line("There are {num_employees} of us on payroll, not counting me.", num_employees=emp_text)
        if say_revenue:
            w.line("We did about {annual_revenue_usd} in revenue last year.",
                   annual_revenue_usd=short_money(truth["annual_revenue_usd"]))
        if say_vehicles:
            w.line("We run {num_vehicles} vehicles for the business.", num_vehicles=truth["num_vehicles"])
        if say_years:
            w.line("We've been at it {years_in_business} years.", years_in_business=truth["years_in_business"])
        for field in sorted(told):
            industry_line(field)
        if say_limits:
            w.line("We'd like {limit_per_occurrence} per occurrence and {limit_aggregate} aggregate",
                   limit_per_occurrence=short_money(acord["limit_per_occurrence"]),
                   limit_aggregate=short_money(acord["limit_aggregate"]))
        if say_deductible:
            w.line("with a {deductible} deductible.", deductible=money(acord["deductible"]))
        if say_no_claims:
            w.line("We've had {prior_claims_3yr} claims in the last three years.", prior_claims_3yr="no")
        w.plain("")
        w.plain("Thanks!")
        w.line("{business_name}", business_name=truth["business_name"])
        w.plain(f"Call anytime: 555-01{rng.randint(10, 99)}")
        sender, subject = f"Owner <owner@{slug}.example>", "Insurance renewal"
        if style == "forwarded":
            w.plain("")
            w.plain("CONFIDENTIALITY: this message may contain privileged information. Founded 1987.")
            sender = f"{agent_name} <{agent_name.split()[0].lower()}@example.com>"
            subject = f"Fwd: Insurance renewal - {truth['business_name']}"
    else:  # terse
        w.line("GL quote needed eff {effective_date}.", effective_date=us_date(effective))
        w.line("{business_name}", business_name=truth["business_name"])
        w.line("{description}, {state}", description=truth["description"], state=state)
        w.line("{num_employees} EE", num_employees=employees)
        if say_revenue:
            w.line("Rev {annual_revenue_usd}", annual_revenue_usd=short_money(truth["annual_revenue_usd"]))
        if say_vehicles:
            w.line("{num_vehicles} autos", num_vehicles=truth["num_vehicles"])
        if say_years:
            w.line("In business {years_in_business} yrs", years_in_business=truth["years_in_business"])
        if say_limits:
            w.line("Limits {limit_per_occurrence}/{limit_aggregate}",
                   limit_per_occurrence=short_money(acord["limit_per_occurrence"]),
                   limit_aggregate=short_money(acord["limit_aggregate"]))
        if say_deductible:
            w.line("Ded {deductible}", deductible=money(acord["deductible"]))
        for field in sorted(told):
            industry_line(field)
        w.plain(f"- {agent_name.split()[0]}")
        sender, subject = f"{agent_name} <{agent_name.split()[0].lower()}@example.com>", \
            f"GL - {truth['business_name']}"
    documents.append((eml_name, make_eml(sender, "submissions@broker.example", subject,
                                         AS_OF + timedelta(days=rng.randint(0, 9)), "\n".join(w.lines))))

    # ---- The prior policy's declarations page --------------------------------------------
    if has_prior:
        name = f"{slug}-prior-policy.pdf"
        w = Writer(name, rendered, quotes)
        start = effective.replace(year=effective.year - 1)
        w.line("Carrier: {prior_carrier}", prior_carrier=acord["prior_carrier"])
        w.line("Policy number: {expiring_policy_number}", expiring_policy_number=acord["expiring_policy_number"])
        # The expiring policy ends when the new one starts: a true statement of the date.
        w.line("Policy period: {start} to {effective_date}", start=us_date(start), effective_date=us_date(effective))
        w.line("Named insured: {business_name}", business_name=truth["business_name"])
        w.line("Mailing address: {mailing_address}", mailing_address=acord["mailing_address"])
        rendered[name].setdefault("state", []).append(state)   # the address names the state
        quotes[name].setdefault("state", []).append(w.lines[-1])
        w.line("FEIN: {fein}", fein=acord["fein"])
        w.line("Description of operations: {description}", description=truth["description"])
        w.plain("")
        w.plain("Coverage: Commercial General Liability")
        w.line("Each occurrence limit: {limit_per_occurrence}", limit_per_occurrence=money(acord["limit_per_occurrence"]))
        w.line("General aggregate limit: {limit_aggregate}", limit_aggregate=money(acord["limit_aggregate"]))
        w.line("Deductible: {deductible} per claim", deductible=money(acord["deductible"]))
        w.line("Annual premium: {expiring_premium}", expiring_premium=money(acord["expiring_premium"]))
        w.plain("")
        w.plain("Rating basis")
        w.line("Gross sales: {annual_revenue_usd}", annual_revenue_usd=money(truth["annual_revenue_usd"]))
        emp = conflicts["num_employees"][1] if "num_employees" in conflicts else employees
        w.line("Number of employees: {num_employees}", num_employees=emp)
        w.plain("")
        w.plain("This declarations page is part of the policy. See forms schedule.")
        documents.append((name, make_pdf(w.lines, "COMMERCIAL GENERAL LIABILITY - DECLARATIONS")))

    # ---- The loss run -------------------------------------------------------------------
    if has_loss_run:
        name = f"{slug}-loss-run.pdf"
        w = Writer(name, rendered, quotes)
        valuation = AS_OF - timedelta(days=rng.randint(1, 20))
        w.line("Carrier: {prior_carrier}", prior_carrier=acord["prior_carrier"])
        w.line("Insured: {business_name}", business_name=truth["business_name"])
        w.plain(f"Valuation date: {us_date(valuation)}")
        w.plain(f"Period: {us_date(window_start - timedelta(days=365 * 2))} to {us_date(valuation)}")
        w.plain("")
        if not claims:
            w.line("{prior_claims_3yr}", prior_claims_3yr="No losses reported for this period.")
        else:
            w.plain("Claim no.   Date of loss   Description                                 Status   Total incurred")
            for i, c in enumerate(claims, 1):
                row = (f"C-{rng.randint(10000, 99999)}     {us_date(c['date'])}     {c['type']:<44}"
                       f"{'Open' if c['open'] else 'Closed':<9}{money(c['incurred'])}")
                w.plain(row)
                rendered[name].setdefault("claims", []).append(row)
                quotes[name].setdefault("claims", []).append(row)
            w.plain("")
            w.plain(f"Claims listed: {len(claims)}")
        documents.append((name, make_pdf(w.lines, "LOSS RUN REPORT")))

    # "a commercial roofing company" also states the work type: record it, so a reader that
    # takes the work type from the description is scored as reading the document, not inventing.
    work = truth.get("roofing_work_type")
    if work in ("residential", "commercial"):
        for filename, lines in quotes.items():
            for line in lines.get("description", []):
                if work in line:
                    rendered[filename].setdefault("roofing_work_type", []).append(work)
                    quotes[filename].setdefault("roofing_work_type", []).append(line)

    # And the other way round: "Work is commercial roofing." also states the industry.
    for filename, lines in quotes.items():
        for line in lines.get("roofing_work_type", []):
            if line.startswith("Work is ") and line.endswith(" roofing."):
                rendered[filename].setdefault("industry_category", []).append(line[len("Work is "):-1])
                quotes[filename].setdefault("industry_category", []).append(line)

    in_documents = set()
    for fields in rendered.values():
        in_documents |= {f for f in fields if f in truth}
    if has_loss_run:   # computed from the rows
        in_documents |= {"prior_claims_3yr", "total_incurred_3yr", "open_claims"}

    return Packet(id=p.id, persona_id=p.id, category=p.category, email_style=style, documents=documents,
                  truth=truth, owner_unknown=list(p.unknown), in_documents=sorted(in_documents),
                  conflicts=conflicts, rendered=rendered, quotes=quotes,
                  claims=[{**c, "date": c["date"].isoformat()} for c in claims],
                  effective_date=effective.isoformat(), has_prior_policy=has_prior, has_loss_run=has_loss_run)


def build_packets(count: int = 50) -> list[Packet]:
    return [build_packet(p) for p in build_personas(count)]


# The three packets the site offers as samples: a roofer whose dec page has last year's
# headcount, a daycare sent as a terse note, and a restaurant with open claims.
SAMPLE_PACKETS = {
    "roofing": (4, "Roofer, documents disagree", "An owner's email, last year's dec page and a loss run. "
                   "The dec page has last year's headcount."),
    "daycare": (9, "Daycare, terse email", "A four-line note from a retail agent, plus the prior policy "
                   "and a loss run with an old claim outside the 3-year window."),
    "restaurant": (18, "Restaurant, open claims", "A forwarded owner email with a signature and disclaimer, "
                      "plus a loss run with open claims."),
}


def write_samples(folder) -> None:
    """Write the sample packets the site offers (committed under app/samples/)."""
    import json
    from pathlib import Path

    folder = Path(folder)
    packets = {p.id: p for p in build_packets()}
    index = []
    for key, (packet_id, title, blurb) in SAMPLE_PACKETS.items():
        packet = packets[packet_id]
        (folder / key).mkdir(parents=True, exist_ok=True)
        for name, data in packet.documents:
            (folder / key / name).write_bytes(data)
        index.append({"id": key, "title": title, "blurb": blurb, "business": packet.truth["business_name"],
                      "files": [name for name, _ in packet.documents]})
    (folder / "samples.json").write_text(json.dumps(index, indent=2) + "\n")


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("--write", type=int, default=0, help="write the first N packets to data/packets/")
    parser.add_argument("--samples", action="store_true", help="rewrite the site's samples in app/samples/")
    args = parser.parse_args()
    if args.samples:
        write_samples(Path(__file__).resolve().parent.parent / "app" / "samples")
    for pk in build_packets():
        print(f"#{pk.id:<3}{pk.category:<11}{pk.email_style:<14}docs={len(pk.documents)} "
              f"conflicts={list(pk.conflicts)} claims={len(pk.claims)}")
    for pk in build_packets(args.write):
        folder = Path("data/packets") / f"{pk.id:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in pk.documents:
            (folder / name).write_bytes(data)
