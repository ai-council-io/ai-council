#!/usr/bin/env python3
"""Automated PII audit for telemetry data.

Dumps 100 random ``args_fingerprint`` (from ``mcp_tool_call``) and
``payload`` (from ``client_hook_event``) records, then greps for PII
patterns. Any match is a **blocker** for Phase 0.G baseline collection.

PII patterns checked (from roadmap §0.G):
  1. Cyrillic characters (non-ASCII user data leak)
  2. Long JSON string values (>100 chars — likely raw content)
  3. Sensitive keywords: password, token, secret, api_key, private_key

Exit codes:
  0 — clean, no PII detected
  1 — PII DETECTED, review required (blocker)
  2 — connection/setup error

Usage:
  uv run python scripts/dev/pii_audit.py \
      --db-url "postgresql+asyncpg://telemetry_reader:password@localhost:5432/telemetry"

  # Or with env var:
  AI_COUNCIL_TELEMETRY_DB_URL=... uv run python scripts/dev/pii_audit.py

Part of Phase 0.G baseline collection (roadmap §0.G).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Add packages to path
_project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_project_root / "packages" / "shared" / "src"))


# ---------------------------------------------------------------------------
# PII detection patterns
# ---------------------------------------------------------------------------

# 1. Cyrillic characters (any script outside basic Latin suggests user data)
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")

# 2. Long JSON string values (>100 chars — raw content leak)
_LONG_VALUE_RE = re.compile(r'"[^"]{100,}"')

# 3. Sensitive keywords (case-insensitive, word boundary)
_SENSITIVE_KEYWORDS = re.compile(
    r"\b(password|passwd|token|secret|api_key|apikey|private_key|"
    r"privatekey|credential|bearer|authorization|cookie|session_token)\b",
    re.IGNORECASE,
)

# 4. Absolute filesystem paths outside project (potential user data)
_ABSOLUTE_PATH_RE = re.compile(r'"/(?:etc|home|Users|var|tmp)/[^"]{5,}"')

# 5. Email-like patterns
_EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")

# 6. BEGIN PRIVATE KEY / RSA headers
_KEY_HEADER_RE = re.compile(r"BEGIN\s+(RSA\s+)?(PRIVATE|PUBLIC)\s+KEY")


@dataclass
class PiiMatch:
    """A single PII detection match."""
    table: str
    record_id: int | str
    field: str
    pattern_name: str
    matched_text: str
    context: str  # surrounding substring for human review


@dataclass
class AuditResult:
    """Full audit result."""
    total_records_scanned: int = 0
    mcp_tool_call_records: int = 0
    client_hook_event_records: int = 0
    matches: list[PiiMatch] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return len(self.matches) == 0


# ---------------------------------------------------------------------------
# Pattern scanning
# ---------------------------------------------------------------------------

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("cyrillic", _CYRILLIC_RE),
    ("long_json_value", _LONG_VALUE_RE),
    ("sensitive_keyword", _SENSITIVE_KEYWORDS),
    ("absolute_path", _ABSOLUTE_PATH_RE),
    ("email", _EMAIL_RE),
    ("private_key_header", _KEY_HEADER_RE),
]


def scan_json_field(
    table: str,
    record_id: int | str,
    field_name: str,
    value: dict | str | None,
) -> list[PiiMatch]:
    """Scan a JSONB field for PII patterns."""
    if value is None:
        return []

    text = json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else str(value)
    matches: list[PiiMatch] = []

    for pattern_name, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            start = max(0, m.start() - 30)
            end = min(len(text), m.end() + 30)
            matches.append(
                PiiMatch(
                    table=table,
                    record_id=record_id,
                    field=field_name,
                    pattern_name=pattern_name,
                    matched_text=m.group()[:100],  # truncate for safety
                    context=text[start:end],
                )
            )

    return matches


# ---------------------------------------------------------------------------
# Database queries
# ---------------------------------------------------------------------------

async def fetch_random_fingerprints(
    db_url: str,
    limit: int = 100,
) -> list[tuple[int, dict | None]]:
    """Fetch random args_fingerprint records from mcp_tool_call."""
    from ai_council_shared.db import create_service_engine
    from sqlalchemy import text

    engine = create_service_engine(db_url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(
                text(
                    "SELECT id, args_fingerprint FROM mcp_tool_call "
                    "WHERE args_fingerprint IS NOT NULL "
                    "ORDER BY random() LIMIT :limit"
                ),
                {"limit": limit},
            )
            rows = result.fetchall()
            return [(row[0], row[1]) for row in rows]
    finally:
        await engine.dispose()


async def fetch_random_hook_payloads(
    db_url: str,
    limit: int = 100,
) -> list[tuple[int, dict | None]]:
    """Fetch random payload records from client_hook_event."""
    from ai_council_shared.db import create_service_engine
    from sqlalchemy import text

    engine = create_service_engine(db_url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(
                text(
                    "SELECT id, payload FROM client_hook_event "
                    "WHERE payload IS NOT NULL "
                    "ORDER BY random() LIMIT :limit"
                ),
                {"limit": limit},
            )
            rows = result.fetchall()
            return [(row[0], row[1]) for row in rows]
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Offline mode (scan synthetic data to verify patterns work)
# ---------------------------------------------------------------------------

def run_offline_validation() -> AuditResult:
    """Run PII patterns against synthetic test data to verify correctness."""
    result = AuditResult()

    # These SHOULD be detected
    test_cases: list[tuple[str, dict]] = [
        ("cyrillic", {"query": "найти все сервисы"}),
        ("sensitive_keyword", {"api_key": "sk-1234567890", "target": "foo"}),
        ("long_json_value", {"content": "x" * 150}),
        ("absolute_path", {"file_path": "/home/user/.ssh/id_rsa"}),
        ("email", {"user": "test@example.com"}),
        ("private_key_header", {"data": "-----BEGIN PRIVATE KEY-----"}),
    ]

    # These should NOT be detected (clean data)
    clean_cases: list[dict] = [
        {"entity_type": "Class", "query_length": "150"},
        {"file_path": "src/main.py"},
        {"byte_count": "4096"},
        {"tool_name": "search_code", "success": "true"},
    ]

    for expected_pattern, payload in test_cases:
        matches = scan_json_field("test", 0, "payload", payload)
        found = any(m.pattern_name == expected_pattern for m in matches)
        if not found:
            print(f"  PATTERN MISS: expected '{expected_pattern}' in {payload}")
        result.matches.extend(matches)
        result.total_records_scanned += 1

    for payload in clean_cases:
        matches = scan_json_field("test", 0, "payload", payload)
        if matches:
            print(f"  FALSE POSITIVE: {[m.pattern_name for m in matches]} in {payload}")
        result.total_records_scanned += 1

    return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def run_db_audit(db_url: str, sample_size: int) -> AuditResult:
    """Run PII audit against live telemetry database."""
    result = AuditResult()

    print(f"Fetching {sample_size} random args_fingerprint records...")
    fingerprints = await fetch_random_fingerprints(db_url, sample_size)
    result.mcp_tool_call_records = len(fingerprints)
    print(f"  Got {len(fingerprints)} records")

    for record_id, fingerprint in fingerprints:
        matches = scan_json_field("mcp_tool_call", record_id, "args_fingerprint", fingerprint)
        result.matches.extend(matches)
        result.total_records_scanned += 1

    print(f"Fetching {sample_size} random hook event payloads...")
    payloads = await fetch_random_hook_payloads(db_url, sample_size)
    result.client_hook_event_records = len(payloads)
    print(f"  Got {len(payloads)} records")

    for record_id, payload in payloads:
        matches = scan_json_field("client_hook_event", record_id, "payload", payload)
        result.matches.extend(matches)
        result.total_records_scanned += 1

    return result


def print_audit_result(result: AuditResult) -> None:
    """Print human-readable audit report."""
    print(f"\n{'=' * 70}")
    print("PII AUDIT REPORT — Telemetry Data")
    print(f"{'=' * 70}")
    print(f"  Records scanned: {result.total_records_scanned}")
    print(f"    mcp_tool_call.args_fingerprint: {result.mcp_tool_call_records}")
    print(f"    client_hook_event.payload: {result.client_hook_event_records}")
    print(f"  PII matches found: {len(result.matches)}")
    print()

    if result.is_clean:
        print("  RESULT: CLEAN — no PII detected")
    else:
        print("  RESULT: PII DETECTED — BLOCKER")
        print()

        # Group by pattern
        by_pattern: dict[str, list[PiiMatch]] = {}
        for m in result.matches:
            by_pattern.setdefault(m.pattern_name, []).append(m)

        for pattern, matches in sorted(by_pattern.items()):
            print(f"  [{pattern}] — {len(matches)} matches")
            for m in matches[:3]:  # show up to 3 per pattern
                print(f"    table={m.table} id={m.record_id} field={m.field}")
                print(f"    matched: {m.matched_text[:80]}")
                print(f"    context: ...{m.context[:80]}...")
                print()

    print(f"{'=' * 70}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="PII audit for telemetry data")
    parser.add_argument(
        "--db-url",
        type=str,
        default=os.environ.get(
            "AI_COUNCIL_TELEMETRY_DB_URL",
            "postgresql+asyncpg://telemetry_reader:password@localhost:5432/telemetry",
        ),
        help="Telemetry database URL (read-only user recommended)",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=100,
        help="Number of random records to sample per table",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run pattern validation against synthetic data (no DB required)",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Write JSON results to this file",
    )
    args = parser.parse_args()

    if args.offline:
        print("Running offline pattern validation...")
        result = run_offline_validation()
    else:
        try:
            result = asyncio.run(run_db_audit(args.db_url, args.samples))
        except Exception as exc:
            print(f"ERROR: Could not connect to telemetry DB: {exc}")
            print("Use --offline for pattern validation without a database.")
            sys.exit(2)

    print_audit_result(result)

    if args.output:
        output_path = Path(args.output)
        report = {
            "total_records_scanned": result.total_records_scanned,
            "mcp_tool_call_records": result.mcp_tool_call_records,
            "client_hook_event_records": result.client_hook_event_records,
            "pii_matches": [
                {
                    "table": m.table,
                    "record_id": m.record_id,
                    "field": m.field,
                    "pattern_name": m.pattern_name,
                    "matched_text": m.matched_text,
                }
                for m in result.matches
            ],
            "is_clean": result.is_clean,
        }
        output_path.write_text(json.dumps(report, indent=2))
        print(f"Results written to {output_path}")

    sys.exit(0 if result.is_clean else 1)


if __name__ == "__main__":
    main()
