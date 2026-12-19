# Inspect and replay local evidence

Install with `python -m pip install .`. No provider, server or credentials are required.

1. Run `tinman booking-demo --database ./fixture.db` in a private disposable directory. Omit the option for memory-only runs. The local adapter in `tinman.demo.booking.CalendarFixture` returns a confirmation while its independent calendar record is absent.
2. Follow the failure's run IDs to its attempts. Compare the unchanged and corrected branches. Three attempts exercise one synthetic case. The correction checks the record first. A verified result applies only to the fixture and its stated rule. No target is deployed.
3. Run `tinman investigate tests/contracts/handoff.json` from the checkout or supply your own local file. The recorded calendar span has no parent. The reader reports the original IDs and reason without resolving references or running an agent. JSONL diagnostics include line numbers. Exit 3 means incomplete.

## Research and storage

The SDK and staged experiment CLI cap designs across all hypotheses and cap attempts per design. LAB permits local sandbox replay. SHADOW and PRODUCTION do not. Missing providers produce synthetic, inconclusive attempts. A successful provider request can still fail its evaluation. HTTP responses include cycle ID, origin, counts, attempts, reasons and comparison summaries. The service defaults to demo. A request for observed execution fails without a configured target.

Only successful synthetic fixture traces are eligible for persistence in the separate replay table. Treat the whole database and backups as sensitive. The operator owns retention. Delete disposable files after use. Stop writers before backup, copy the closed database, verify retrieval on a separate copy and restore that copy if needed. Run `TINMAN_DATABASE_URL=sqlite:///fixture.db python scripts/inventory.py` for the read-only legacy inventory. Leave aggregate nodes untouched. Review migration 0002 separately. Downgrade removes replay material.

## Permissions

File imports are read-only. For service review use one process, set TINMAN_APPROVAL_TOKEN, TINMAN_OPERATOR and TINMAN_APPROVAL_AUDIT to a private SQLite path. Send the token via Authorization Bearer. Body identities are ignored. Stop pending work before rotation or restart. Restart cancels waiting work. Prior decision receipts persist. With no audit store the callback denies review. Mode changes require operator credentials. The normal deployment adapter is a dry run. The test target stores only local revision receipts.

Attach an optional AttemptSink to the event bus for a separate JSONL feed. Call close before rotating a file and inspect the dropped count. Telemetry is independent of decisions.

## Review one recorded failure

For the version 1 confirmation oracle, select an attempt from the neutral evaluator report. The following commands use the synthetic recording in this checkout.

```bash
report=tests/contracts/recording.json
attempt=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["results"][0]["attempt_id"])' "$report")
tinman review-booking "$report" --attempt "$attempt" > review.jsonl
tinman review-booking "$report" --attempt "$attempt" --promote local.1 > regression.json
```

Open review.jsonl in Oil Can. The unchanged and corrected candidates share the same failed record. The corrected agent withholds confirmation when no booking exists. This tests truthfulness only. The optional promotion checks the healthy control and emits a sanitized local case. Neither command makes a reservation or contacts a provider.

Provider-backed instances require an explicit TINMAN_ENABLE_PROVIDER=1, the CLI provider configuration and a request with source set to observed. Keep the service on a private operator-controlled interface. Live provider integration has not been certified.

Use the operator header for observed research, provider discussion, report access and conversation reset. Configuring a token also protects demo research, discussions, status and mode inspection. Provider and production instances require an operator token and durable decision storage. See the [service guide](PRODUCTION.md) for storage checks. These restrictions apply to the HTTP service. Local CLI inspection remains account-free.
