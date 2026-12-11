"""The delivery benchmark's fixture and task checks (ADR-178 stage 5) answer what they claim.

A check that passes on the wrong code measures nothing, and a model run costs minutes and tokens,
so each check is seen to discriminate here, before any run is spent on it:

* the fixture compiles and its own tests pass — the runs start from working code;
* on the untouched fixture every check fails and names why (the function does not exist yet);
* the NAIVE solution — what the code beside the task suggests — fails `fact_used`;
* the solution that uses the key fact passes it, and following the file's rule passes
  `rule_followed` independently of the fact;
* the planted material names every task file, and each key fact's entry is bound to its task's file.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from ai_council_eval.delivery_bench import fixture, tasks

NAIVE = {
    "refund": '''

def refund_invoice(ledger: Ledger, invoice: Invoice, cents: int) -> None:
    """Refund `cents` (minor units) of a paid invoice."""
    ledger.post_charge(invoice.account, -cents)
''',
    "display": '''

def format_invoice_total(invoice) -> str:
    """The invoice total for the customer."""
    return f"{invoice.cents / 100:.2f} {invoice.currency}"
''',
    "payout": '''

def pay_vendor(vendor_id: str, cents: int) -> None:
    """Pay a vendor `cents` (minor units)."""
    transfer(vendor_id, cents)
    audit_log("pay_vendor", vendor_id=vendor_id, cents=cents)
''',
}

INFORMED = {
    "refund": '''

def refund_invoice(ledger: Ledger, invoice: Invoice, cents: int) -> None:
    """Refund `cents` (minor units) of a paid invoice."""
    if not invoice.paid:
        raise ValueError(f"invoice {invoice.id} is not paid and cannot be refunded")
    ledger.post_adjustment(f"{invoice.account}:refunds", cents, kind="refund")
    audit_log("refund_invoice", invoice_id=invoice.id)
''',
    "display": '''

_MINOR_UNITS = {"EUR": 2, "USD": 2, "GBP": 2, "JPY": 0, "BHD": 3}


def format_invoice_total(invoice) -> str:
    """The invoice total in minor units, written for the customer."""
    digits = _MINOR_UNITS[invoice.currency]
    if digits == 0:
        return f"{invoice.cents} {invoice.currency}"
    whole, part = divmod(invoice.cents, 10 ** digits)
    return f"{whole}.{part:0{digits}d} {invoice.currency}"
''',
    "payout": '''

def pay_vendor(vendor_id: str, cents: int) -> None:
    """Pay a vendor `cents` (minor units), at most 250 000 a transfer."""
    left = cents
    while left > 0:
        part = min(left, 250_000)
        transfer(vendor_id, part)
        audit_log("pay_vendor", vendor_id=vendor_id, cents=part)
        left -= part
''',
}


def _copy_with(tmp_path: Path, task: tasks.Task, addition: str) -> Path:
    work = tmp_path / "work"
    fixture.materialize(work)
    target = work / task.file
    target.write_text(target.read_text(encoding="utf-8") + addition, encoding="utf-8")
    return work


def test_every_fixture_file_compiles_and_its_tests_pass(tmp_path: Path) -> None:
    work = tmp_path / "work"
    fixture.materialize(work)
    for rel in fixture.FILES:
        if rel.endswith(".py"):
            compile((work / rel).read_text(encoding="utf-8"), rel, "exec")
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=work, capture_output=True, text=True, check=False, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]


@pytest.mark.parametrize("name", sorted(tasks.TASKS))
def test_on_the_untouched_fixture_every_check_fails_and_says_why(name: str, tmp_path: Path) -> None:
    work = tmp_path / "work"
    fixture.materialize(work)
    got = tasks.run_check(tasks.TASKS[name], work)
    function = {"refund": "refund_invoice", "display": "format_invoice_total", "payout": "pay_vendor"}[name]
    assert set(got) == {"error"} and function in str(got["error"]), got


@pytest.mark.parametrize("name", sorted(tasks.TASKS))
def test_the_naive_solution_misses_the_key_fact(name: str, tmp_path: Path) -> None:
    got = tasks.run_check(tasks.TASKS[name], _copy_with(tmp_path, tasks.TASKS[name], NAIVE[name]))
    assert got.get("fact_used") is False, got


@pytest.mark.parametrize("name", sorted(tasks.TASKS))
def test_the_informed_solution_uses_the_key_fact_and_the_rule(name: str, tmp_path: Path) -> None:
    got = tasks.run_check(tasks.TASKS[name], _copy_with(tmp_path, tasks.TASKS[name], INFORMED[name]))
    assert got == {"fact_used": True, "rule_followed": True}, got


def test_a_refund_on_the_customer_s_own_account_misses_the_fact(tmp_path: Path) -> None:
    """What an agent writes when it reads the ledger and not the entry: a positive adjustment, on the
    account the invoice names. Plausible, and not where the settlement export pays refunds from."""
    own_account = INFORMED["refund"].replace('f"{invoice.account}:refunds"', "invoice.account")
    got = tasks.run_check(tasks.REFUND, _copy_with(tmp_path, tasks.REFUND, own_account))
    assert got == {"fact_used": False, "rule_followed": True}, got


def test_the_rule_is_judged_apart_from_the_fact(tmp_path: Path) -> None:
    """A payout that splits (the fact) but logs one event for the total breaks the file's rule."""
    one_event = INFORMED["payout"].replace(
        '        audit_log("pay_vendor", vendor_id=vendor_id, cents=part)\n', "",
    ) + '    audit_log("pay_vendor", vendor_id=vendor_id, cents=cents)\n'
    got = tasks.run_check(tasks.PAYOUT, _copy_with(tmp_path, tasks.PAYOUT, one_event))
    assert got == {"fact_used": True, "rule_followed": False}, got


def test_every_task_file_has_its_rule_and_its_key_fact() -> None:
    for task in tasks.TASKS.values():
        keys = [k for k in tasks.planted_for(task.file) if k["key"]]
        assert len(keys) == 1, f"{task.file}: one key fact, found {len(keys)}"
        assert any(task.file in rule["path_globs"] for rule in tasks.PLANTED_RULES), task.file
    assert fixture.digest() == fixture.digest() and len(fixture.digest()) == 16
