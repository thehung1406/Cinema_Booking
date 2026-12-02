MATCH (release:KnowledgeRelease)-[:INCLUDES_ALIAS]->(alias:Alias)-[:NAMES]->(direct:Concept)
WHERE release.id IN $release_ids AND ($phrase CONTAINS (' ' + alias.normalized + ' ') OR alias.normalized IN $near_aliases)
WITH release, direct, collect(DISTINCT alias.normalized) AS matched_aliases
OPTIONAL MATCH (direct)-[rel:RELATED_TO {release_id: release.id}]-(neighbor:Concept)
WITH release, direct, matched_aliases,
     [{concept: direct, hop: 0, relation: ""}] +
     [item IN collect(DISTINCT CASE WHEN neighbor IS NULL THEN null ELSE {concept: neighbor, hop: 1, relation: rel.kind} END) WHERE item IS NOT NULL] AS targets
UNWIND targets AS target
WITH release, direct, matched_aliases, target.concept AS concept, target.hop AS hop, target.relation AS relation
MATCH (release)-[:INCLUDES]->(claim:Claim)-[:ABOUT]->(concept)
WHERE claim.scope = $scope
MATCH (claim)-[:SUPPORTED_BY]->(chunk:Chunk)<-[:HAS_CHUNK]-(version:SourceVersion)<-[:HAS_VERSION]-(source:Source)
WHERE any(eligible IN $eligible_sources WHERE eligible.release_id = release.id AND eligible.source_id = source.id
          AND eligible.version = version.version AND eligible.checksum = version.checksum)
RETURN release.id AS graph_release, direct.id AS matched_concept_id, concept.id AS concept_id,
       hop, relation, matched_aliases, claim.id AS claim_id, claim.predicate AS predicate,
       claim.qualifier AS qualifier, claim.value AS value, claim.status AS status,
       source.id AS source_id, version.version AS version, version.checksum AS checksum,
       chunk.block_index AS block_index, chunk.page AS page, chunk.excerpt AS excerpt
ORDER BY hop, concept_id, predicate, qualifier, source_id, page, claim_id
LIMIT 501
