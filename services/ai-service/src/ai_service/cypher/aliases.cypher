CALL db.index.fulltext.queryNodes('kb_alias_fulltext', $fuzzy_query) YIELD node AS alias
MATCH (release:KnowledgeRelease)-[:INCLUDES_ALIAS]->(alias)-[:NAMES]->(concept:Concept)
WHERE release.id IN $release_ids
MATCH (release)-[:INCLUDES]->(claim:Claim)-[:ABOUT]->(concept)
WHERE claim.scope = $scope AND claim.status = 'verified'
MATCH (claim)-[:SUPPORTED_BY]->(:Chunk)<-[:HAS_CHUNK]-(version:SourceVersion)<-[:HAS_VERSION]-(source:Source)
WHERE any(eligible IN $eligible_sources WHERE eligible.release_id = release.id AND eligible.source_id = source.id
          AND eligible.version = version.version AND eligible.checksum = version.checksum)
RETURN DISTINCT alias.normalized AS alias
ORDER BY alias
LIMIT 501
