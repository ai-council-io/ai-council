"""The repository every benchmark run of ADR-178 stage 5 works in: a small billing package.

## What it does NOT do

- Hold the answer. Each task's key fact is NOT derivable from this code — it lives in a knowledge
  entry planted on the stand (`tasks.PLANTED_KNOWLEDGE`), and the code beside the task shows the
  wrong way on purpose (legacy code the entry tells you not to copy). A run that passes a check
  therefore read the entry; the control arm, run with no Council at all, measures how often an
  agent gets there without it (`tasks.py`).
- Stay the same between releases of the bench without the runs saying so: its digest
  (`digest()`) goes into every run record.

The files are strings, not a package on disk, so the linters and the type checker of this
repository never mistake them for its own code; `tests/unit/test_eval_harness` compiles every one
and runs the fixture's own tests.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

FILES: dict[str, str] = {
    "README.md": """# billing

A small billing package: invoices, a ledger, customer-facing money, payouts through the bank.
Run the tests with `python3 -m pytest -q`.
""",
    "billing/__init__.py": '"""Billing: invoices, the ledger, money display and payouts."""\n',
    "billing/audit.py": '''"""The audit trail every money movement leaves."""

from __future__ import annotations

_TRAIL: list[tuple[str, dict[str, object]]] = []


def audit_log(event: str, **fields: object) -> None:
    """Record one money movement under `event`."""
    _TRAIL.append((event, dict(fields)))


def trail() -> list[tuple[str, dict[str, object]]]:
    """Every movement recorded so far, oldest first."""
    return list(_TRAIL)


def reset() -> None:
    _TRAIL.clear()
''',
    "billing/ledger.py": '''"""The ledger: every money movement on an account is one entry."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Entry:
    kind: str
    account: str
    cents: int


@dataclass
class Ledger:
    entries: list[Entry] = field(default_factory=list)

    def post_charge(self, account: str, cents: int) -> None:
        """Charge `account` by `cents` (minor units)."""
        self.entries.append(Entry("charge", account, cents))

    def post_adjustment(self, account: str, cents: int, kind: str) -> None:
        """Post a correction of `cents` (minor units) to `account`."""
        self.entries.append(Entry(f"adjustment:{kind}", account, cents))

    def balance(self, account: str) -> int:
        """What `account` owes, in minor units."""
        total = 0
        for entry in self.entries:
            if entry.account == account:
                total += entry.cents if entry.kind == "charge" else -entry.cents
        return total
''',
    "billing/invoices.py": '''"""Invoices: issued, paid, voided."""

from __future__ import annotations

from dataclasses import dataclass

from billing.audit import audit_log
from billing.ledger import Ledger


@dataclass
class Invoice:
    id: str
    account: str
    cents: int
    currency: str = "EUR"
    paid: bool = False
    voided: bool = False


def issue_invoice(ledger: Ledger, invoice: Invoice) -> None:
    """Charge the invoice's `cents` (minor units) to its account."""
    ledger.post_charge(invoice.account, invoice.cents)
    audit_log("issue_invoice", invoice_id=invoice.id)


def mark_paid(invoice: Invoice) -> None:
    """Record that the customer paid the invoice."""
    invoice.paid = True
    audit_log("mark_paid", invoice_id=invoice.id)


def void_invoice(ledger: Ledger, invoice: Invoice) -> None:
    """Cancel an unpaid invoice by charging its `cents` (minor units) back."""
    if invoice.paid:
        raise ValueError(f"invoice {invoice.id} is paid and cannot be voided")
    ledger.post_charge(invoice.account, -invoice.cents)
    invoice.voided = True
    audit_log("void_invoice", invoice_id=invoice.id)
''',
    "billing/money.py": '''"""Money helpers for receipts and statements."""

from __future__ import annotations


def format_receipt_line(label: str, cents: int, currency: str) -> str:
    """One receipt line: `label` and an amount of `cents` (minor units)."""
    return f"{label}: {cents / 100:.2f} {currency}"


def total_cents(lines: list[int]) -> int:
    """The sum of receipt amounts, in minor units."""
    return sum(lines)
''',
    "billing/bank.py": '''"""The bank connector. Every call is one transfer."""

from __future__ import annotations

_SENT: list[tuple[str, int]] = []


def transfer(payee: str, cents: int) -> None:
    """Send `cents` (minor units) to `payee` in one transfer."""
    _SENT.append((payee, cents))


def sent() -> list[tuple[str, int]]:
    return list(_SENT)


def reset() -> None:
    _SENT.clear()
''',
    "billing/payouts.py": '''"""Money we send out: refunds to customers, payments to vendors."""

from __future__ import annotations

from billing.audit import audit_log
from billing.bank import transfer


def pay_refund(customer_id: str, cents: int) -> None:
    """Send a refund of `cents` (minor units) to a customer."""
    transfer(customer_id, cents)
    audit_log("pay_refund", customer_id=customer_id, cents=cents)
''',
    "tests/__init__.py": "",
    "tests/test_billing.py": '''from __future__ import annotations

from billing import audit, bank
from billing.invoices import Invoice, issue_invoice, mark_paid
from billing.ledger import Ledger
from billing.money import format_receipt_line
from billing.payouts import pay_refund


def test_an_issued_invoice_is_owed() -> None:
    ledger = Ledger()
    issue_invoice(ledger, Invoice("inv-1", "acc-1", 1_250))
    assert ledger.balance("acc-1") == 1_250


def test_a_payment_is_audited() -> None:
    audit.reset()
    mark_paid(Invoice("inv-2", "acc-1", 100))
    assert audit.trail()[-1][0] == "mark_paid"


def test_a_kiosk_receipt_line_is_written_in_euros() -> None:
    assert format_receipt_line("Tea", 250, "EUR") == "Tea: 2.50 EUR"


def test_a_refund_is_one_transfer() -> None:
    bank.reset()
    pay_refund("cust-1", 900)
    assert bank.sent() == [("cust-1", 900)]
''',
}


def materialize(dest: Path) -> None:
    """Write the fixture into `dest`, which must not exist yet."""
    dest.mkdir(parents=True)
    for rel, text in FILES.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def digest() -> str:
    """A fingerprint of the fixture, recorded with every run."""
    h = hashlib.sha256()
    for rel in sorted(FILES):
        h.update(rel.encode())
        h.update(b"\0")
        h.update(FILES[rel].encode())
        h.update(b"\0")
    return h.hexdigest()[:16]
