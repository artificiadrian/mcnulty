# Dashboard on shell-tool

Keep the existing shell-tool agent and Drost suite together with the dashboard from main (1299d5a).

- [ ] The newest dashboard can display the active checkout's batch format and new batches without rewriting results. No guessed scores or invented measurements.
- [ ] Drost retains its existing registration, grading and suite tests. The timeline displays both shell and Python calls.
- [ ] Type checks, lint, synthetic tests and the dashboard build pass. Verify the dashboard with made-up batches, including incomplete attempts and old events.
- [ ] Serve the dashboard at the existing local address. Preserve user changes, the stash, secrets, and live benchmark processes.

No live data inspection, network benchmarks, agent behavior changes, rewriting branch history or remote pushes.
