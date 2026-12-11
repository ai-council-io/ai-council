"""Cypher query templates for knowledge graph operations.

All queries are parameterized to prevent injection.
MERGE is used for idempotent operations.

Base CRUD queries live here; domain-specific queries live in domain/ modules.
"""

from __future__ import annotations

from ai_council_shared.graph_labels import base_entity_mark

# Every template below that makes a node an :Entity also marks it :BaseEntity when it belongs to a
# base graph (`base_entity_mark`): the knowledge pattern count reads the base through its own index,
# and a base node written without the mark would be invisible to it. The mark holds no braces, so
# it concatenates into these `str.format` templates as it is.

# --- Nodes ---

UPSERT_NODE = """
MERGE (n:{label} {{fqn: $fqn}})
SET n += $properties
SET n.updated_at = datetime()
SET n:Entity{marker_clause}
""" + base_entity_mark("n") + """
RETURN n
"""

#: Create only — never merge onto a node that already holds the fqn (ADR-141). No row back means
#: the fqn was taken and nothing was written. The guard reads `:Entity`, so a node of ANY label
#: holding the fqn counts as taken.
CREATE_NODE_IF_ABSENT = """
OPTIONAL MATCH (existing:Entity {{fqn: $fqn}})
WITH existing WHERE existing IS NULL
CREATE (n:{label} {{fqn: $fqn}})
SET n += $properties
SET n.updated_at = datetime()
SET n:Entity{marker_clause}
""" + base_entity_mark("n") + """
RETURN n.fqn AS fqn
"""

DELETE_NODE = """
MATCH (n:Entity {fqn: $fqn})
DETACH DELETE n
"""

GET_NODE_BY_FQN = """
MATCH (n:Entity {fqn: $fqn})
RETURN n
"""

# --- Edges ---

CREATE_EDGE = """
MATCH (a:Entity {{fqn: $source_fqn}})
MATCH (b:Entity {{fqn: $target_fqn}})
MERGE (a)-[r:{rel_type}]->(b)
SET r += $properties
SET r.updated_at = datetime()
RETURN r
"""

DELETE_EDGE = """
MATCH (a:Entity {{fqn: $source_fqn}})-[r:{rel_type}]->(b:Entity {{fqn: $target_fqn}})
DELETE r
"""

# --- Batch operations ---

BATCH_UPSERT_NODES = """
UNWIND $nodes AS node
MERGE (n:{label} {{fqn: node.fqn}})
SET n += node.properties
SET n.updated_at = datetime()
SET n:Entity{marker_clause}
""" + base_entity_mark("n") + """
// DISTINCT, and the word is load-bearing. `count(n)` counts ROWS: two input rows
// carrying one fqn MERGE onto ONE node, so a plain count returns 2 and a caller's
// `written == requested` holds while the second SET has overwritten the first and
// one intent is lost silently. Measured on this Neo4j with the query's own shape:
// three rows with one duplicate give count 3 / DISTINCT 2; without duplicates
// both give 2. Two rows with one fqn are always a caller defect —
// `merge_layer_results` keys its map on fqn precisely so they cannot arise — so
// reporting fewer is a detection, never a false alarm.
RETURN count(DISTINCT n) AS upserted
"""

#: A stamp (`graph_batch.NodeRow.existing_only`): set properties on the node with this fqn and
#: label if it exists, and create nothing. A row whose node is absent produces no row and is not
#: counted — the caller reads "found fewer" as "stamped something that is not there". MERGE here
#: was the defect: on 2026-10-01 a ticket stamp written onto 16 tickets the graph did not hold left
#: 16 husks carrying only the stamp, which the Tickets page listed first as "(no subject)".
#: DISTINCT for the reason `BATCH_UPSERT_NODES` gives.
BATCH_UPDATE_EXISTING_NODES = """
UNWIND $nodes AS node
MATCH (n:{label} {{fqn: node.fqn}})
SET n += node.properties
SET n.updated_at = datetime()
RETURN count(DISTINCT n) AS updated
"""

#: A create-only row (`graph_batch.NodeRow.create_only`): MERGE the node, and set its properties
#: ONLY when this statement creates it — a node already standing under the fqn is left exactly as it
#: is. The write for a row kept only so an edge has an end (an overlay's stub): a plain MERGE wrote the
#: stub's ``overlay_stub`` onto a real node an earlier recompute had written, and every reader of the
#: line then dropped it as a husk (KR-17, 2026-10-23: 79 060 real nodes so marked on ai_council's
#: overlays). MERGE yields a node per row either way, so the count is of nodes present, and DISTINCT
#: for the reason `BATCH_UPSERT_NODES` gives.
BATCH_CREATE_ABSENT_NODES = """
UNWIND $nodes AS node
MERGE (n:{label} {{fqn: node.fqn}})
ON CREATE SET n += node.properties, n.updated_at = datetime(), n:Entity{marker_clause}
""" + base_entity_mark("n") + """
RETURN count(DISTINCT n) AS present
"""

BATCH_CREATE_EDGES = """
UNWIND $edges AS edge
MATCH (a:Entity {{fqn: edge.source_fqn}})
MATCH (b:Entity {{fqn: edge.target_fqn}})
MERGE (a)-[r:{rel_type}]->(b)
SET r += edge.properties
SET r.updated_at = datetime()
// DISTINCT for the same reason as the node query above: two identical edge rows
// MERGE onto one relationship, and a row count would report both as written.
RETURN count(DISTINCT r) AS created
"""

FIND_CYCLES = """
MATCH path = (n)-[:DEPENDS_ON*2..{max_depth}]->(n)
WHERE n.project_id = $project_id
RETURN path
LIMIT toInteger($limit)
"""

# Project deletion lives in `graph_service.domain.project_purge` (ADR-180).

# --- Statistics ---

NODE_COUNT_BY_LABEL = """
MATCH (n)
WHERE n.project_id = $project_id
RETURN labels(n) AS label, count(n) AS count
"""

EDGE_COUNT_BY_TYPE = """
MATCH (n {project_id: $project_id})-[r]->(m)
RETURN type(r) AS rel_type, count(r) AS count
"""

# --- Connectivity check ---

CHECK_CONNECTIVITY = """
RETURN 1 AS result
"""
