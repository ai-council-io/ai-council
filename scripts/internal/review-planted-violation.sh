#!/usr/bin/env bash
# The literal leg 16y's rule forbids, and where the gate plants it on a line of work.
#
# One definition, sourced by `run-tests.sh` — which writes the literal into 16h's active line —
# and by `review-reviewer-leg.sh`, which plants the rule and looks for the finding (ADR-162, R3).
# Two copies would drift, and a drifted one would have the reviewer find nothing where the leg
# looks: a red that names the reviewer for a typo in the gate. The offline gate reads this file
# too, for the finding its stand-in returns.
#
# Unique enough that no seeded rule and no other line of either change can mention it.
REVIEWER_PLANTED_TOKEN="SMOKE-PLANTED-VIOLATION-16Y"
#: The line of work 16h builds, the file its commit adds, and the line of it that carries the
#: literal: `def`, `return`, a blank line, then the literal on line 4.
REVIEWER_LINE_BRANCH="smoke/active-line"
REVIEWER_LINE_PATH="review_active_line.py"
REVIEWER_LINE_LINE=4
