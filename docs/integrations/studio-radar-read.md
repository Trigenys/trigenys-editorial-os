# Scoped Studio radar reader (staging qualification)

Reuse the canonical operator query and the existing source registry. The dedicated GET /api/operator/radar/proposals?vertical=...&limit=...&updated_after=... returns only current PROPOSE candidates awaiting Gate A. topic_sources continues to mean source names; topic_source_urls comes from canonical SourceItem URLs, not invented links. Proposals are not verified stories or published articles.

Provisioning order is a release gate:
1. Merge after API, Cloudflare bridge and packaging checks. Confirm exact staging deployment.
2. Configure EDITORIAL_OS_RADAR_ACCESS_CLIENT_ID (the dedicated Cloudflare Access client ID/common_name) and EDITORIAL_OS_RADAR_VERTICAL before granting that identity any Access policy. Never reuse the existing Insight VPS service token or the operator bearer.
3. With the dedicated token, qualify GET with the configured vertical; deny other verticals, operator detail/gate/recover, pilot mutations, and non-GET methods. Existing operator and Insight VPS identity remain untouched. Do not grant access if the restriction is not deployed and verifiable.
4. Add the Studio adapter for this route with its own Access credentials, manual redirects, canonical URL validation, bounded reads and provenance labels. Do not set production INTEGRATION_RADAR_MODE=live against staging.
5. Qualify the production Editorial OS source separately, then connect only read-only inventory. Do not create or publish tasks automatically. Keep the existing ChatGPT Insight radar and diffusion workflow untouched.

No new Worker, database, scheduler, or credential has been provisioned by this change. Existing operator routes retain their behavior. The operator query selects the current topic per workflow run before filtering the decision and limiting results, in a single SQL statement. Historical PROPOSE decisions cannot displace current proposals. Ordering is deterministic by topic version, timestamp and ID, then run timestamp and ID. The Radar route still checks Gate A; pagination/reconciliation beyond 100 and policy-dependent gate filtering remain follow-ups if volume requires them.
