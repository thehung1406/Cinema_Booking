MATCH (release:KnowledgeRelease)-[:INCLUDES]->(claim:Claim)-[:ABOUT]->(concept:Concept)
WHERE release.id IN $release_ids AND claim.scope = $scope AND claim.status = 'verified'
MATCH (claim)-[:SUPPORTED_BY]->(:Chunk)<-[:HAS_CHUNK]-(version:SourceVersion)<-[:HAS_VERSION]-(source:Source)
WHERE any(eligible IN $eligible_sources WHERE eligible.release_id = release.id AND eligible.source_id = source.id
          AND eligible.version = version.version AND eligible.checksum = version.checksum)
MATCH (release)-[:INCLUDES_ALIAS]->(alias:Alias)-[:NAMES]->(concept)
RETURN DISTINCT alias.normalized AS alias
ORDER BY alias
LIMIT 501
