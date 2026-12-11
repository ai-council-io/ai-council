# smoke-fixture — the repository the pre-deploy gate analyses

Carried by `run-tests.sh e2e` so the gate needs no argument: it copies this tree
into the install's `/projects` mount and analyses it. Nothing to remember, and
nothing that depends on which repositories a given machine happens to have.

Deliberately tiny (analysed in seconds) but **not** trivial, and the difference
matters:

* two PACKAGES where one imports the other, because the interesting step is 2.6c
  (`version_project_edges`) — the payload it returns is exactly where the
  2026-08-18 outage lived — and only `DEPENDS_ON`, `BELONGS_TO`,
  `ALLOWED_DEPENDENCY` and `VIOLATES_DEPENDENCY` keep history
  (`ai_council_shared.versioned_edges`), `IMPORTS` deliberately not.

  **Measured, so that nobody assumes more than this fixture gives** (before
  `webui/report-view.js` was added, so the counts are now a floor rather than an
  equality): the analysis produces 53 nodes and 31 edges, every layer and steps 2.5–2.8 run, and 2.6c
  runs and its payload decodes — which IS the failure of 2026-08-18, because the
  offending keys (`at`, `scope`, `kinds`, …) are in the payload whatever the
  counts are. But the reconcile still reports `+0 appeared`: no VERSIONED edge is
  produced. Whoever wants that stronger property should start at
  `l2_dependencies/python.py::_track_package_dep` and `_resolve_via_context` —
  they decide whether an import counts as internal, and a bare directory with no
  packaging metadata may resolve it as external, in which case no package
  dependency is tracked;
* a class and functions, so the structure/metrics layers have nodes to produce;
  one of them, `reporting/service.py::carry_bait`, is anchored by the knowledge-review leg's
  entry U but named in no entry's text: the leg moves it — code U's verdict did not read — to
  see that verdict carried to the new commit without the model (KR-12). Rename it and that step
  has nothing to move;
* plain Python with no dependencies, so no install step and no network;
* **one JavaScript file** (`webui/report-view.js`), and it is not decoration.
  SonarQube's JS/TS analyzer is fetched from the server at scan time along with a
  Node runtime it downloads itself — and on 2026-08-21 that download was a glibc
  build that could not execute on the musl scan images, so every scan of a
  repository with a front end failed while the analysis still reported COMPLETED.
  A Python-only fixture cannot see that: with no JS or TS in the tree the analyzer
  is never invoked. Keep this file JavaScript, and keep it free of a
  `package.json` so the no-install / no-network property above still holds;
* **one Rust crate** (`ledger/`, a `Cargo.toml` and two modules, no dependencies).
  The filesystem scan writes a `File` for every file whatever the language, so the
  graph has the crate's files even when Rust's layers never ran; the gate asks for
  `RustModule` and `RustFile`, which only those layers write. It also puts a
  `Cargo.toml` in front of SonarQube's Rust analyzer, which runs `cargo clippy` on
  one unless the scan turns it off — keep the crate dependency-free so that, if it
  ever does run, it needs no network.

Not a git repository on purpose: a `local` project without `.git` is a supported
shape (branch sync reports "not a git repository" and carries on), so the gate
covers it too.

What needs git gets a COPY of this tree, made a repository by `run-tests.sh e2e`, each
copy with exactly the shape its section needs:

* `.ai-council-smoke-git` — `main` only. The workspace leg: a task builds a git bundle
  from its project's tree and is abandoned on a non-repo.
* `.ai-council-smoke-lines` — `main`, `smoke/active-line` (committed now) and
  `smoke/dormant-line` (committed with a 2020 date). Section 16h's lines: the base, a line
  whose overlay the pass after the analysis builds, and a line the pass leaves dormant.
  Before this copy existed (2026-09-23) every line assertion of 16h sat behind "this project
  has no branches" on every gate run.

Never one git copy for both, and never this tree itself: each merger would silently delete
a shape some section asks about.
