// Backfill :CodePackage / :CodeModule marker labels onto existing grouping
// nodes (ADR-037).  Idempotent and additive — only adds secondary labels,
// never removes or mutates data.  Run once after deploying the marker-label
// refactor so already-analyzed projects keep working without a full
// re-analysis.  New analyses get the markers from the graph-service write path.
//
// Usage:
//   docker exec -i ai-council-neo4j-1 cypher-shell -u neo4j -p "$NEO4J_PASSWORD" \
//       -f /dev/stdin < scripts/migrate_marker_labels.cypher

// Package/namespace-level grouping nodes -> :CodePackage
MATCH (n)
WHERE n:PythonPackage OR n:PHPNamespace OR n:TSPackage
   OR n:CSharpNamespace OR n:CppNamespace
SET n:CodePackage;

// Module/file-level nodes -> :CodeModule
MATCH (n)
WHERE n:PythonModule OR n:TSModule OR n:PHPFile
   OR n:CSharpFile OR n:CppFile OR n:CFile
SET n:CodeModule;
