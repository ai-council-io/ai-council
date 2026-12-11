// Present ONLY so the gate exercises SonarQube's JS/TS analyzer.
//
// That analyzer is not part of the scanner archive: sonar-scanner fetches it from
// the server at scan time together with a Node runtime it downloads into
// ~/.sonar/js/node-runtime/. On 2026-08-21 that download — a glibc build — could
// not execute on the musl scan images, so every scan of a repository with a front
// end failed while the analysis still reported COMPLETED.
//
// A Python-only fixture cannot reproduce that: with no JS or TS in the tree the
// analyzer is never invoked and the gate is blind to it. So this file is the
// fixture's front end, and it must stay JavaScript.
//
// Kept plain and dependency-free on purpose — no package.json, no install step
// and no network, exactly like the Python packages beside it.

export function formatReport(report) {
  if (!report || !Array.isArray(report.items)) {
    return { title: 'Empty report', lines: [] };
  }
  const lines = report.items.map((item) => `${item.name}: ${item.count}`);
  return { title: report.title || 'Report', lines };
}

export function totalCount(report) {
  if (!report || !Array.isArray(report.items)) {
    return 0;
  }
  return report.items.reduce((sum, item) => sum + (Number(item.count) || 0), 0);
}
