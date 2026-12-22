# HGE usage subscriber

Independent standard-library Go executable + Python SQLite writer. No Manager
Plus binary, process, API, DB path or service is used at runtime.

MIT parser and RESP client vendored from seakee/cpa-manager-plus commit
`a67ed8834a914ab24c36d2490fa6bb6d4166724c`; see LICENSE.manager-parser.
Accounting, timestamps and event hashes retain source compatibility. SQLite scalar
registration was removed from usageidentity because this executable does not use
that driver. Heartbeats are surfaced by RESP; control-frame test adapted accordingly.
The remaining upstream usage/parser tests and shared cache fixtures are retained.

`go test ./... && go build -o ../hge-subscriber .`

The subscriber uses the existing loopback RESP AUTH/SUBSCRIBE usage endpoint.
Events are sanitized before emitting to the Python writer. Writer fsyncs a private
spool before DB commit, deduplicates by event_hash and persists response-header
quota observations in HGE-owned tables. Original request/response bodies are not
newly persisted. Existing migrated history is preserved without rewriting.

Only after legacy collection is stopped, HGE_DRAIN_BACKLOG=1 enables an additional
short-lived RESP connection to drain old queued events after subscribing. This
closes ordinary offline gaps while the gateway stays alive. It is NOT an ack-based
durable broker: broadcast events can still be lost between receipt and local spool,
when the gateway restarts, or when an overloaded subscriber buffer is dropped.
No claim of exactly-once or crash-proof end-to-end capture. Telemetry does not block
inference. Avoid concurrent old HTTP consumers during backlog recovery.
