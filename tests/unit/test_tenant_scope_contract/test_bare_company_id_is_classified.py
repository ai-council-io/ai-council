"""A bare ``company_id`` on the wire must say which kind it is (ADR-065).

ADR-065 moved every tenant FILTER onto ``TenantScope``, so a plain
``string company_id`` left in the protos should now only ever be one of two
other things. This gate makes that explicit rather than assumed: every such
field is classified once, with a reason, and a field nobody has classified fails
the build.

## The two legitimate kinds

* **ADDRESSES** — the company IS the resource the request names ("list this
  company's roles", "purge this company's project roles"). Readers apply it
  unconditionally (``WHERE company_id = :x``), so an empty value matches
  nothing. That is fail-CLOSED, and it is why these were never the problem.
* **CARRIES** — the message records which company a row belongs to: a stamp on
  write, an attribute on read. It is data, not a lens.

The kind that must NOT appear again is the third one: a filter applied
conditionally (``if company_id:``), where empty means "every tenant". That shape
is what ADR-065 removed, and re-introducing it means adding a field here — at
which point the author reads this file.

## What this gate does and does not prove

It proves the SET has not grown behind anyone's back: the inventory is compared
against the live protos in both directions, so an added field fails as
unclassified and a removed one fails as stale. It does not prove a classification
is TRUE — a filter mislabelled ``ADDRESSES`` would pass here. That half is held
from the other side, by ``test_unscoped_reads_are_refused.py``, which exercises
the actual handlers.

This is the same discipline as ``test_pii_gate.py``: a per-item declaration
against a derived roster, where forgetting is loud and lying is a separate
problem.
"""

from __future__ import annotations

import re
from pathlib import Path

PROTO_ROOT = Path(__file__).resolve().parents[3] / "proto"

_MESSAGE = re.compile(r"^\s*message\s+(\w+)\s*\{")
_FIELD = re.compile(r"^\s*(repeated\s+)?string\s+(company_id|company_ids)\s*=\s*\d+")

# The lens itself. Excluded by name because it is the thing every other entry is
# measured against — classifying it would be circular.
_THE_LENS = "types.TenantScope"


# The company IS the resource being named. Readers apply it unconditionally, so
# an empty value matches nothing.
ADDRESSES = {
    "authz.AddCompanyMemberRequest": "the company gaining a member",
    "authz.UpdateCompanyMemberRequest": "the company whose membership changes",
    "authz.RemoveCompanyMemberRequest": "the company losing a member",
    "authz.ListCompanyMembersRequest": (
        "the company whose members are listed; repository.list_company_members "
        "filters unconditionally, so empty lists nobody"
    ),
    "authz.CheckPermissionRequest": "the company the permission is evaluated in",
    "authz.BatchCheckPermissionRequest": "the company the permissions are evaluated in",
    "authz.GetEffectivePermissionsRequest": "the company the grants are resolved in",
    "authz.CreateRoleRequest": "the company the new role belongs to",
    "authz.ListRolesRequest": (
        "the company whose roles are listed; repository.list_roles applies "
        "WHERE Role.company_id == company_id unconditionally"
    ),
    "authz.PurgeProjectRolesRequest": "the company whose project roles are purged",
    "authz.ListUserRolesRequest": "the company the user's roles are read in",
    "state.ListDeveloperVMsRequest": (
        "the company whose VMs are listed; when empty the reader falls back to "
        "user_id — narrower than the company, never wider"
    ),
}

# The message records which company a row belongs to. Data, not a lens.
CARRIES = {
    "authz.CompanyMember": "the membership's own company",
    "authz.Role": "the role's own company",
    "state.Project": "the project's own company",
    "state.SaveProjectArchiveRequest": "stamps the deleted project's company onto its archive",
    "state.ProjectArchiveInfo": "the archive's own company (its project's, kept by value)",
    "state.CreateProjectRequest": "stamps the creator's company onto the new row",
    "state.ApiKeyInfo": "the key's own company",
    "state.CreateApiKeyRequest": "the company the new key is bound to",
    "state.HookMachine": "the company of the key the computer reported under, kept with its row",
    "state.ReportHookMachineRequest": "stamps the reporting key's company onto the computer's row",
    "state.ValidateApiKeyResponse": "the validated key's company, stamped onto request.state",
    "state.RegenerateApiKeyRequest": "the company the regenerated key is bound to",
    "state.DeveloperVM": "the VM's own company",
    "state.CreateDeveloperVMRequest": "the company the new VM is enrolled into",
    "state.SetDeveloperVMCompaniesRequest": (
        "the whole new set of companies the VM is opened to (RN-D21), written as the "
        "VM's own data; an empty list closes it to every company, it never widens a read"
    ),
    "state.DocumentSourcePollItem": "the polled source's own company",
    "state.ConversationArtifact": "the artefact's own company",
    "telemetry.McpToolCallEvent": "stamps the calling agent's company onto the event",
    "telemetry.RecordSessionBoundaryRequest": "stamps the session's company",
    "telemetry.RecordClientHookEventRequest": "stamps the hook event's company",
    "telemetry.IngestGap": (
        "the company whose events the producer had to throw away (AF-94) — a stamp on "
        "what was lost, not a lens: the read path scopes gaps with the caller's own "
        "TenantScope, so an empty value here means the lost events named no company, "
        "never 'every company'"
    ),
}


def bare_company_id_fields() -> set[str]:
    """Every ``<proto>.<Message>`` still declaring a plain company id."""
    found: set[str] = set()
    for path in sorted(PROTO_ROOT.rglob("*.proto")):
        message = None
        for line in path.read_text(encoding="utf-8").splitlines():
            header = _MESSAGE.match(line)
            if header:
                message = header.group(1)
            if message and _FIELD.match(line):
                found.add(f"{path.stem}.{message}")
    return found - {_THE_LENS}


def test_the_scan_found_the_protos() -> None:
    """A scanner whose subject set silently empties reports success forever."""
    assert len(bare_company_id_fields()) > 10, (
        "almost no company_id fields found in proto/ — the parser above is "
        "looking at the wrong thing, and every check below would pass"
    )


def test_every_bare_company_id_is_classified() -> None:
    unclassified = sorted(bare_company_id_fields() - set(ADDRESSES) - set(CARRIES))
    assert not unclassified, (
        "these messages declare a plain `string company_id` that nobody has "
        f"classified: {unclassified}.\n"
        "Since ADR-065 a tenant FILTER travels as "
        "`ai_council.common.v1.TenantScope scope`, because an empty string "
        "filter means 'every tenant' and is exactly the value you get when the "
        "lens is lost. If this field is a filter, convert it. If it names the "
        "company being addressed, or records the company a row belongs to, add "
        "it to ADDRESSES / CARRIES above with the reason."
    )


def test_the_inventory_has_no_stale_entries() -> None:
    """A classification for a field that no longer exists is a lie in waiting.

    Left alone it makes the inventory look more thorough than it is, and the
    next reader trusts it.
    """
    live = bare_company_id_fields()
    stale = sorted((set(ADDRESSES) | set(CARRIES)) - live)
    assert not stale, (
        f"these entries no longer match any proto field: {stale}. Remove them, "
        f"or find out what they were renamed to"
    )


def test_a_classification_carries_a_reason() -> None:
    """An entry with an empty reason is a rubber stamp, not a decision."""
    empty = sorted(k for k, v in {**ADDRESSES, **CARRIES}.items() if not v.strip())
    assert not empty, f"classified with no reason given: {empty}"
