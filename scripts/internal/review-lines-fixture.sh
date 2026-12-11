#!/usr/bin/env bash
# The history of the lines fixture — one definition (ADR-169).
#
# Sourced by `run-tests.sh`, which builds it in the install's /projects for sections 16h, 16y and
# the review-range leg, and by the offline gate, which builds the same history in a temporary
# directory so its stand-in answers from the commits the live gate asks about. Two copies of a
# history drift, and a drifted one makes the leg compute a fork point the product never saw.
#
#   main                 the base: the analysis checks it out, so the listing marks it is_base
#   smoke/active-line    committed NOW, and built because the leg READS on it (16h, review-lines-leg.sh):
#                        a line pushed with its work on it and read on by nobody is still at the tip it
#                        was first recorded at, which is nobody's work (KR-19); a reader on it is the
#                        work (KR-20). The one line `review-branch` starts a run on. Its file carries,
#                        on line 4, the literal leg 16y's rule forbids
#   smoke/dormant-line   committed with a 2020 date and read on by nobody: dormant by two grounds, its
#                        first recorded tip and its date — the date kept as a ground of its own — so no
#                        pass builds it until a review asks: the first review of a new line
#   (main moves on)      a commit on main after both lines were cut. A review measured from the
#                        base's TIP put that file into the active line's change with the sign
#                        reversed — big-crm's 270 files where PROJ-10387 had written 24
#   smoke/merged-line    cut from the moved base, merged back into main by a MERGE COMMIT, after
#                        which main moves once more: its review is its change as it was in its
#                        merge request, from where it left the base to its own tip
#
# What keeps the dormant line bare is that nobody asks about it or reads on it — and then either of its
# two grounds: the planner calls a line dormant when its tip is still the one it was first recorded at, or
# was committed before the activity window (`branches.worked_on`, read by `stale_overlays`). The line the
# branch-pass leg pushes after the analysis (`smoke/pushed-after-analysis`, ADR-168) is dormant the same way.

# shellcheck source=scripts/internal/review-planted-violation.sh
source "$(dirname "${BASH_SOURCE[0]}")/review-planted-violation.sh"

#: The line merged by a merge commit, and the file its one commit adds.
RANGE_MERGED_LINE="smoke/merged-line"
RANGE_MERGED_PATH="review_merged_line.py"
#: What main adds after the lines are cut, and after the merged line is merged.
RANGE_BASE_MOVED_PATH="review_base_moved.py"
RANGE_AFTER_MERGE_PATH="review_after_merge.py"

# `build_review_lines_repo <dir>` — turns the files already in <dir> into the fixture's history.
# Call it plainly, in a subshell that sets -e, and read its status: a multi-step build run as a
# condition keeps going after a failed step (the project's rule on `set -e`).
build_review_lines_repo() {
  local repo="$1"
  # Identity per command: the gate must not depend on, or write into, the git config of whoever
  # runs it.
  local ident=(-c user.email=smoke@ai-council.local -c "user.name=AI Council smoke")
  cd "$repo"
  git -c init.defaultBranch=main init -q
  git add -A
  git "${ident[@]}" commit -q -m "smoke fixture"
  git branch -M main
  git checkout -q -b "$REVIEWER_LINE_BRANCH"
  # Line 4 carries the literal leg 16y's rule forbids: the finding a real reviewer of this line
  # must report, and the one a person then marks "not an issue" (ADR-162).
  printf 'def active_line_marker():\n    return "active"\n\nLINE_MARKER = "%s"\n' \
    "$REVIEWER_PLANTED_TOKEN" > "$REVIEWER_LINE_PATH"
  git add -A
  git "${ident[@]}" commit -q -m "a line of work committed now"
  git checkout -q main
  git checkout -q -b smoke/dormant-line
  printf 'def dormant_line_marker():\n    return "dormant"\n' > review_dormant_line.py
  git add -A
  GIT_AUTHOR_DATE="2020-01-01T00:00:00Z" GIT_COMMITTER_DATE="2020-01-01T00:00:00Z" \
    git "${ident[@]}" commit -q -m "a line nobody has touched since 2020"
  git checkout -q main
  printf 'def base_moved_marker():\n    return "moved"\n' > "$RANGE_BASE_MOVED_PATH"
  git add -A
  git "${ident[@]}" commit -q -m "the base moves on after the lines were cut"
  git checkout -q -b "$RANGE_MERGED_LINE"
  printf 'def merged_line_marker():\n    return "merged"\n' > "$RANGE_MERGED_PATH"
  git add -A
  git "${ident[@]}" commit -q -m "a line merged into the base by a merge commit"
  git checkout -q main
  git "${ident[@]}" merge -q --no-ff -m "merge $RANGE_MERGED_LINE" "$RANGE_MERGED_LINE"
  printf 'def after_merge_marker():\n    return "after"\n' > "$RANGE_AFTER_MERGE_PATH"
  git add -A
  git "${ident[@]}" commit -q -m "the base moves on after the merge"
  # Back on the base: the analysis analyses what is checked out, and that is what the listing
  # will call the base line.
  git checkout -q main
}
