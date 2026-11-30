# Query layer

Retrieve (certified only) -> Plan (QueryPlan JSON, no free-form SQL) -> Validate (deterministic) -> Compile (Cube) -> Execute (read-only, 30s timeout, 10k row cap) -> Grounded answer + lineage. See spec §7.3.
