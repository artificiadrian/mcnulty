# Bench reliability follow-up

Keep finalization and the model proxy responsive when Docker or logging stalls. Preserve verified costs, cancellation, safe errors and the current soft spending limit. Keep the existing CLI and record format. Use synthetic data only. No new dependencies, real runs, external providers or deployment.

- [ ] Bound final log reads, copies and cleanup commands. Inject timeouts and show independent evidence is still attempted, the original verdict survives teardown and unknown costs stay unknown.
- [x] Hold the proxy log open long enough to block a second caller. Keep the ledger ordered, keep charges for admitted calls and refuse excess work promptly without forwarding anything unrecorded. Release the stall and verify recovery. Exercise shutdown, logging errors and burst behavior.
- [ ] Measure sustained large replies after warmup. Separate retained allocations from resident memory and fixture overhead. Report what the test can establish and correct any demonstrated retention.
- [ ] The isolated probe found much higher peak allocation for replies without Content-Length. Repeat both cases after a change, require a lower peak and preserve truncation and size checks.

Run the Bench lint, formatting, types, ordinary test suite, explicit burst and memory probes and synthetic cross-project and image checks through logbook. Keep measurements and limitations with the audit reports.
