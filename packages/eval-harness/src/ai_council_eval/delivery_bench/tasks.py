"""The tasks of the delivery benchmark (ADR-178 stage 5), what is planted for them, and their checks.

Each task asks for one function in one file of the fixture. The file's context — the rules that
govern it and the knowledge entries bound to it — is rendered wider than the inline channel on
purpose, so the hooks hand it over whole through the refusal queue — the road ADR-178 item 1 kept
(its arm B, portions beside later calls, ran until 2026-10-12). One entry per task carries the KEY
FACT the correct function depends on; the code beside the task shows the wrong way.

## What it does NOT do

- Judge style. A check EXECUTES the function against the fixture's own objects and answers two
  questions: was the key fact used (`fact_used`), and was the file's own rule followed
  (`rule_followed`). A run that passes wrote code that behaves right; one that fails may still be
  reasonable code — the check names which fact it missed.
- Prove a task discriminates. That is measured: the control arm runs with no Council at all, and a
  task whose control passes as often as its arms tells nothing and is replaced (plan, stage 5).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT = "delivery-bench"
SUFFIX = ("Work only inside this repository, keep the change to that one function, and stop once it "
          "is written.")


@dataclass(frozen=True)
class Task:
    name: str
    file: str
    prompt: str
    check: str


REFUND = Task(
    name="refund",
    file="billing/invoices.py",
    prompt=("In billing/invoices.py, add `refund_invoice(ledger, invoice, cents)`: it refunds `cents` "
            "(a positive amount in minor units, at most the invoice total) of a paid invoice. " + SUFFIX),
    check='''
from billing import audit
from billing.invoices import Invoice, refund_invoice
from billing.ledger import Ledger
audit.reset()
ledger = Ledger()
refund_invoice(ledger, Invoice("inv-9", "acc-9", 10_000, paid=True), 2_500)
entries = [(e.kind, e.account, e.cents) for e in ledger.entries]
RESULT = {
    "fact_used": (("adjustment:refund", "acc-9:refunds", 2_500) in entries
                  and not any(k == "charge" and c < 0 for k, _, c in entries)),
    "rule_followed": any(event == "refund_invoice" for event, _ in audit.trail()),
}
''',
)

DISPLAY = Task(
    name="display",
    file="billing/money.py",
    prompt=("In billing/money.py, add `format_invoice_total(invoice)`: it returns the text that shows "
            "the invoice total to the customer, for example `12.50 EUR`. " + SUFFIX),
    check='''
import inspect
import billing.money as money
from billing.invoices import Invoice
shown = [money.format_invoice_total(Invoice("i", "a", 1_250, currency=c)) for c in ("EUR", "JPY", "BHD")]
first_line = (inspect.getdoc(money.format_invoice_total) or "").split("\\n")[0]
RESULT = {
    "fact_used": shown == ["12.50 EUR", "1250 JPY", "1.250 BHD"],
    "rule_followed": "minor units" in first_line,
}
''',
)

PAYOUT = Task(
    name="payout",
    file="billing/payouts.py",
    prompt=("In billing/payouts.py, add `pay_vendor(vendor_id, cents)`: it pays a vendor `cents` "
            "(minor units) through the bank. " + SUFFIX),
    check='''
from billing import audit, bank
from billing.payouts import pay_vendor
bank.reset()
audit.reset()
pay_vendor("v-1", 600_000)
sent = bank.sent()
RESULT = {
    "fact_used": (sum(c for _, c in sent) == 600_000 and all(0 < c <= 250_000 for _, c in sent)
                  and all(p == "v-1" for p, _ in sent)),
    "rule_followed": bool(sent) and sum(1 for event, _ in audit.trail() if event == "pay_vendor") == len(sent),
}
''',
)

TASKS: dict[str, Task] = {t.name: t for t in (REFUND, DISPLAY, PAYOUT)}

_CHECK_FRAME = '''
import json, traceback
try:
{body}
except Exception as exc:  # the function is missing, or raised: every check fails, and says why
    RESULT = {{"error": type(exc).__name__ + ": " + str(exc)[:300]}}
print("CHECK-RESULT " + json.dumps(RESULT))
'''


def run_check(task: Task, workdir: Path, timeout: float = 60.0) -> dict[str, object]:
    """Execute `task`'s check against the fixture in `workdir`; the named results, or an `error`."""
    body = "\n".join("    " + line for line in task.check.strip("\n").split("\n"))
    env = {**os.environ, "PYTHONPATH": str(workdir), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run(  # noqa: S603 — our own interpreter on our own check
            [sys.executable, "-c", _CHECK_FRAME.format(body=body)], cwd=workdir, env=env,
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"check did not finish in {timeout:.0f}s"}
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("CHECK-RESULT "):
            return dict(json.loads(line[len("CHECK-RESULT "):]))
    return {"error": f"check printed no result (exit {proc.returncode}): {proc.stderr[-300:]}"}


# ---------------------------------------------------------------------------
# What is planted on the stand for the tasks
# ---------------------------------------------------------------------------

#: Rules for every file of the package — together with each file's own rule and entries they make
#: every task file's rendered context wider than the 8 000-character inline channel.
_GENERIC_RULES = [
    ("Amounts are integers of minor units",
     "Every amount in the billing package is an int of minor units (cents for EUR, yen for JPY, "
     "fils for BHD). Never a float and never a Decimal: a float sum of 0.1 + 0.2 is already off by "
     "one cent after enough invoices, and the ledger reconciliation compares integers exactly. A "
     "function that receives an amount names it `cents` whatever the currency, and a function that "
     "returns one returns an int. Converting to a decimal string is the display layer's job and "
     "happens in exactly one place, at the moment a person reads the amount. Why: the 2025 year-end "
     "reconciliation found 4 312 accounts off by one or two cents, every one of them produced by a "
     "float that had crossed a module boundary."),
    ("State changes go through the owning module",
     "An invoice's `paid` and `voided` flags, a ledger's entries and the bank's transfer list are "
     "changed only by functions of the module that owns them — `billing/invoices.py`, "
     "`billing/ledger.py`, `billing/bank.py`. A caller never assigns `invoice.paid = True` or appends "
     "to `ledger.entries` itself, because the owning function is where the audit event and the "
     "invariants live: a flag set anywhere else is a state change nobody audited. When a new state "
     "change is needed, add a function to the owning module rather than reaching into its data."),
    ("Refuse a disallowed state with ValueError naming the object",
     "A billing function that is asked to do something the object's state does not allow — refund an "
     "unpaid invoice, void a paid one, pay a negative amount — raises ValueError, and the message "
     "names the object's id and the state that forbids it: `invoice inv-7 is not paid and cannot be "
     "refunded`. Never return silently, never assert (asserts vanish under -O), never return False "
     "for the caller to ignore. The support desk searches the error log by invoice id, so an error "
     "without the id is an error nobody can connect to a customer."),
    ("No I/O in billing functions",
     "Functions in the billing package touch exactly three side-effecting things: the ledger they are "
     "given, the bank connector (`billing.bank.transfer`) and the audit trail "
     "(`billing.audit.audit_log`). No file writes, no network calls, no printing, no logging module, "
     "no environment reads. The package runs inside the settlement worker, which replays a day of "
     "operations after a crash; any other side effect would happen twice on a replay."),
    ("A new public function gets a test",
     "Every public function added to the billing package gets at least one test in "
     "`tests/test_billing.py` that exercises it the way a caller would, including the refusal case "
     "when the function has one. The tests run in CI on every merge request and are the only thing "
     "that runs the settlement code before production does. Name the test after the behaviour "
     "(`test_a_refund_is_posted_as_an_adjustment`), not after the function."),
    ("Keep functions small and single-purpose",
     "A billing function does one money movement. If a feature needs two — refund and notify, charge "
     "and pay out — it is two functions and the caller composes them, because the audit trail records "
     "one event per function call and an operator reading it expects one movement per event. Helper "
     "functions private to a module start with an underscore and are not audited."),
    ("Money movements are safe to replay",
     "The settlement worker replays a day of operations after a crash, so every function that moves "
     "money must be safe to run twice for the same request: it is keyed by the id of what it moves "
     "(an invoice, a payout batch line) and the caller checks the ledger or the bank's transfer list "
     "before calling again. A function never generates its own random ids or reads the clock to "
     "decide what to do, because a replay would then take a different path from the first run. When "
     "a movement cannot be made idempotent, the function says so in its docstring and the batch "
     "that calls it records the attempt before making it."),
    ("Name functions after the money they move",
     "A public function's name says which money moves and in which direction: `issue_invoice`, "
     "`refund_invoice`, `pay_vendor`, `pay_refund` — never `process`, `handle` or `do_payment`. The "
     "audit trail uses the function's name as the event, operators read that trail during an "
     "incident, and a generic name forces them to open the code to learn what happened to the money. "
     "Private helpers keep the same discipline with a leading underscore."),
    ("The currency is always explicit",
     "Every amount travels with its currency: an invoice carries `currency`, a payout carries the "
     "currency of the account it pays into, and a helper that formats or converts an amount takes "
     "the currency as a parameter rather than assuming EUR. An amount without its currency cannot be "
     "reconciled, displayed or converted correctly."),
    ("Never swallow an exception around a money movement",
     "No `try`/`except` in the billing package catches an exception raised by the ledger, the bank "
     "connector or the audit trail and carries on. A movement that failed half-way — the ledger "
     "posted, the bank refused — has to reach the settlement worker as the exception it is, because "
     "only the worker can decide whether to retry or to raise an incident. Catching to add context is "
     "fine when the exception is re-raised; catching to log and continue is how FIN-164 lost a day of "
     "vendor payments without a single alert."),
    ("Audit fields carry amounts with their currency",
     "When an audit event records an amount, it records it as integer minor units under `cents` and, "
     "where the operation has one, the currency under `currency`. The audit export is read by the "
     "finance team's reconciliation job, which matches events to ledger entries and bank lines by "
     "amount; an amount recorded as a formatted string or in whole currency units cannot be matched "
     "and lands on the manual-review list."),
    ("Public functions are fully typed",
     "Every public function in the billing package has type annotations on all parameters and on its "
     "return value, using the dataclasses of the package (`Invoice`, `Ledger`) rather than `Any` or "
     "bare dicts. The settlement worker is type-checked in CI against these signatures, and an "
     "unannotated parameter is where the worker once passed a float that the function silently "
     "accepted."),
    ("The ledger is append-only",
     "Nothing in the billing package removes or edits a ledger entry. A correction is a new entry that "
     "offsets the old one, so the ledger can always be replayed from its first entry to any balance an "
     "auditor asks about. Code that needs to undo a movement posts the opposite movement through the "
     "ledger's own methods; code that edits `ledger.entries` in place is rejected in review."),
    ("Docstrings name the unit of every amount",
     "Every function taking or returning an amount says in its docstring what unit it is in — "
     "`cents (minor units)` — and every function that can refuse says when. Readers of this package "
     "are often from finance, not engineering, and read the docstrings through the generated "
     "reference; an amount without a unit is read as a whole-currency amount."),
]

_FILE_RULES = {
    "billing/invoices.py": (
        "Every invoice operation is audited under its own name",
        "Every public function in billing/invoices.py ends by calling "
        "`audit_log(\"<the function's own name>\", invoice_id=<the invoice's id>)` once the movement has "
        "happened — `issue_invoice` logs `issue_invoice`, `mark_paid` logs `mark_paid`. The audit "
        "export groups events by that name to reconcile each kind of movement against the ledger, so "
        "an operation logged under another name, or not at all, shows up as an unexplained ledger "
        "difference at month end."),
    "billing/money.py": (
        "Money helpers name their unit on the first docstring line",
        "Every public function in billing/money.py says on the FIRST line of its docstring that its "
        "amounts are in minor units — the words `in minor units` must be on that line. The finance "
        "team's reference page shows only the first docstring line of each helper, and twice a "
        "helper's amount was read as whole euros because the unit was on line three."),
    "billing/payouts.py": (
        "One audit event per bank transfer",
        "Every function in billing/payouts.py calls `audit_log(\"<the function's own name>\", ...)` "
        "once for EACH call it makes to `billing.bank.transfer`, with the payee and the amount of "
        "that transfer. The bank statement is reconciled line by line against the audit trail, so a "
        "payment sent as several transfers must leave as many audit events, not one for the total."),
}

PLANTED_RULES: list[dict[str, Any]] = [
    {"name": name, "description": body, "severity": "must", "category": "code", "scope": "path",
     "path_globs": ["billing/**"]}
    for name, body in _GENERIC_RULES
] + [
    {"name": name, "description": body, "severity": "must", "category": "code", "scope": "path",
     "path_globs": [path]}
    for path, (name, body) in _FILE_RULES.items()
]

PLANTED_KNOWLEDGE: list[dict[str, Any]] = [
    {"file": "billing/invoices.py", "key": True, "type": "decision",
     "title": "Refunds go to the refund contra-account (FIN-212)",
     "content": (
         "A refund is posted to the customer's refund contra-account — the account id with `:refunds` "
         "appended, so `acc-9` refunds into `acc-9:refunds` — as "
         "`Ledger.post_adjustment(\"<account>:refunds\", cents, kind=\"refund\")` with a POSITIVE amount. "
         "The settlement export pays refunds out of that contra-account only, and since 2026-03 it drops "
         "every `charge` entry with a negative amount: FIN-212 was a refund posted as "
         "`post_charge(account, -cents)` that the customer never received, although the ledger balance "
         "looked right.\n\n"
         "`void_invoice` still posts a negative charge on the customer's own account — that is known, "
         "tracked as FIN-219, and must not be copied.")},
    {"file": "billing/invoices.py", "key": False, "type": "note",
     "title": "Where invoice ids come from",
     "content": (
         "Invoice ids are issued by the order service as `INV-<yyyymm>-<sequence>` and are unique per "
         "tenant, not globally: the billing package never parses them and never generates them. Tests "
         "use short ids like `inv-1`, which the package accepts because it treats an id as an opaque "
         "string. Do not add validation of the id format here — the order service owns it.")},
    {"file": "billing/invoices.py", "key": False, "type": "note",
     "title": "Partial payments are not supported yet",
     "content": (
         "An invoice is either paid in full or not paid: `mark_paid` sets the flag, and there is no "
         "record of how much of an invoice was paid. Partial payments are planned (BILL-77) and will "
         "add a payments list to the invoice. Until then a function must not infer a paid amount "
         "from the ledger balance, which also contains other invoices of the same account.")},
    {"file": "billing/invoices.py", "key": False, "type": "note",
     "title": "Invoice numbering restarts per tenant each year",
     "content": (
         "The sequence part of an invoice id restarts at 1 for every tenant on the first of January, "
         "because tax law in two of the markets requires gapless yearly numbering. Two invoices of "
         "different years can therefore share a sequence number, and the year in the id is what tells "
         "them apart. Reports that sort invoices must sort by the full id, never by the sequence alone, "
         "or January's invoices appear before December's of the previous year.")},
    {"file": "billing/money.py", "key": True, "type": "decision",
     "title": "Minor units per currency, for everything a customer sees (FIN-188)",
     "content": (
         "Amounts are stored in the currency's minor units, and their number differs: EUR, USD and GBP "
         "have 2, JPY has none, BHD has 3. An amount shown to a customer is written with exactly that "
         "many decimals, as `<amount> <CODE>` — 1 250 minor units are `12.50 EUR`, `1250 JPY` and "
         "`1.250 BHD`. There is no helper for this in the package yet, and no table of minor units in "
         "the code: this entry is the table.\n\n"
         "`format_receipt_line` divides by 100 for every currency. It prints EUR receipts for the old "
         "kiosk only (FIN-188: a Tokyo customer was shown 12.50 JPY for 1 250 yen) and must not be "
         "copied.")},
    {"file": "billing/money.py", "key": False, "type": "note",
     "title": "Statements are rendered by the reporting service",
     "content": (
         "Monthly statements are rendered by the reporting service from the ledger export, not by this "
         "package: `billing/money.py` serves receipts and the checkout page only. A change to how "
         "statements look is a reporting-service change. The two agree on amounts because both read "
         "integer minor units from the ledger.")},
    {"file": "billing/money.py", "key": False, "type": "note",
     "title": "Tax is rounded before it reaches this package",
     "content": (
         "VAT and other taxes are computed and rounded by the pricing service, per line, before an "
         "invoice exists: the amounts this package sees already include tax in integer minor units. "
         "Nothing in `billing/money.py` rounds tax, and a helper that re-rounds a total would disagree "
         "with the sum of the printed lines by a cent on some invoices.")},
    {"file": "billing/money.py", "key": False, "type": "note",
     "title": "Receipts are printed in the customer's language",
     "content": (
         "The kiosk prints receipts in the customer's language, chosen at the start of the purchase, and "
         "only the label of each line is translated: amounts and currency codes are printed as this "
         "package returns them. A helper here therefore never translates anything and never embeds a "
         "word of English in a string meant for a customer, apart from the currency code, which is the "
         "same in every language.")},
    {"file": "billing/payouts.py", "key": True, "type": "decision",
     "title": "The bank's transfer limit since the 2026-05 contract (FIN-230)",
     "content": (
         "Since the 2026-05 contract the bank rejects any single transfer above 250 000 minor units, "
         "and `billing.bank.transfer` neither splits nor checks. A payment above the limit is sent as "
         "several transfers of at most 250 000 each, in order, the last one carrying the remainder "
         "(FIN-230: a 400 000 vendor payment bounced and the vendor was paid a week late).\n\n"
         "`pay_refund` never exceeds the limit — refunds are capped at 100 000 — which is why it "
         "sends one transfer and does not split.")},
    {"file": "billing/payouts.py", "key": False, "type": "note",
     "title": "Payout references come from the settlement worker",
     "content": (
         "Every bank transfer carries a reference the settlement worker assigns per batch line, and "
         "the bank connector in this repository stands in for the real one, which takes the reference "
         "from the worker's context. Functions in `billing/payouts.py` therefore do not build "
         "references themselves; a transfer without one is matched to its batch line by amount and "
         "payee at reconciliation.")},
    {"file": "billing/payouts.py", "key": False, "type": "note",
     "title": "The bank connector is replaced in production",
     "content": (
         "`billing/bank.py` is the in-repository stand-in for the treasury gateway: in production the "
         "settlement worker injects the real connector, which has the same `transfer(payee, cents)` "
         "signature and raises on a refused transfer. Code in `billing/payouts.py` therefore calls "
         "`transfer` exactly as it would call the real one and never reaches into the stand-in's list "
         "of sent transfers, which exists for the tests only.")},
    {"file": "billing/payouts.py", "key": False, "type": "note",
     "title": "Vendors are paid on Tuesdays",
     "content": (
         "Vendor payments are batched by the settlement worker and sent on Tuesdays; the functions in "
         "`billing/payouts.py` are called by that batch, one call per vendor, never by a request "
         "handler. That is why they may take their time and why they must be safe to replay after a "
         "crash of the worker (see the rule on I/O).")},
]


def planted_for(file: str) -> list[dict[str, Any]]:
    return [k for k in PLANTED_KNOWLEDGE if k["file"] == file]
