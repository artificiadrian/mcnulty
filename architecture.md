# Architecture implementation checklist

Make a change to one behavior local to its owner. Keep saved results trustworthy when work overlaps, fails or stops. This is the active spec for main, based on the 2026-12-18 architecture audit of `267954b`. The two layout reports settle differences between individual reviews. This file owns progress. The reports explain the original findings.

## How to resume and revise

Read the open items and the decision log first. Start with the first unblocked failure. Prove a defect with a synthetic case, correct it and check it before moving the affected code. Review moves separately from behavior changes. Use `git grep -E '^- \[ \]' architecture.md` to see remaining work.

Each letter groups related checks. Numbers give each goal a stable reference. The boxes describe observable results. A single test can cover several goals if it proves each result.

- Check a box only after verifying every clause. Add an indented evidence line under it with the test path and case or exact command, observed result and saved log reference. For a visual check include the reviewed synthetic state. Commit the evidence with the checked change. Git records the commit.
- Leave a blocked or partly verified goal open. Add a short note with the failure and the smallest check still needed. Reopen it if later work invalidates the proof. A successful reproduction of the old defect alone cannot close a goal.
- A better design may replace the proposed layout. Keep the intended outcome, update the check before continuing and record the reason and evidence below. For a split or replacement retain the original ID and name the successors. Close the original only when its successors pass. Never erase a failed case.
- Give newly discovered in-scope goals the next unused number in their group, with a trigger and an observable result. Log unrelated ideas separately. Keep changes to user-facing policy, scope and destructive operations subject to the user's decisions.
- Before closing the spec, review every open item, successor and decision against the diff. Record the last checks before retiring the active spec under the repository's spec rule. Git retains the completed record.

## Constraints

Stay on main. Keep the shell-tool work separate. Respect the source restrictions in AGENTS.md. Use made-up data, mocked providers and isolated test services. Exclude real tasks, runs, container logs, paid calls, migrations, deployment and pushes. Parse external data at its boundary. Use typed Python records for known fields and one authoritative representation for each fact. Keep the public CLI, scoring rules and documented soft spending limit. Preserve desktop scope. Dashboard changes use one current contract without legacy readers.

## Safety and execution

These checks come from the proxy, runner and dependency reviews.

- [x] R01 Fail proxy and harness creation, a flagged build and a command timeout with distinct markers in arguments, output and nested errors. Logs, events, results, summary and API omit all markers and identify the failed operation.
  - bench/tests/execution/test_execution.py test_private_failure failed all four cases before the fix. All four passed across logs, events, results, summary and API with the arithmetic suite (36 passed, ~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpaui9_fs9.log).
- [x] R02 Simulate reflected credentials in provider JSON, plain errors and priced replies. Neither the client nor saved data gets a credential. Preserve usable error codes, retry decisions, known charges and agreement between delivered and gradable material.
  - tests/proxy/test_proxy.py reflected key and token, rejection, retry and priced response checks passed in the integrated 155-test run (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpg9hbxpih.log).
- [x] R03 Send an interrupt during wait, transfer and cleanup. Even after a failed stop, repeated signal or failed final read, attempt two never starts, cancellation survives and the CLI returns 130. Harness exit 130 still cancels. A timeout still permits grading saved work.
  - bench/tests/execution/test_execution.py test_failed_finalization now stops after one attempt in all interrupt cases. test_durability.py repeated signals and test_arithmetic.py timeouts passed (46 tests, ~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpifdld53b.log).
- [x] R04 Simulate failed Docker and Git inspections, surviving resources, task-built images and clean inventories. Unknown or dirty state blocks startup. Manual cleanup reports failure. Final cleanup preserves the original verdict and diagnostics and leaves unrelated resources alone.
  - bench/tests/execution/test_execution.py test_inventory reproduced three false clean states. It and test_cleanup_failure_keeps_verdict passed with test_bench.py's image filter and test_arithmetic.py's surviving container (75 passed, ~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp02zlo9nd.log).
- [x] R05 Overlap two manual proxies on one network. The second cannot remove the first and neither finalizer can remove a replacement. Distinct networks remain independent. A failed manual startup rolls back only resources it owns.
  - bench/tests/execution/test_execution.py manual proxy and prompt rollback cases plus test_bench.py interrupted startup passed. Cleanup uses the returned ID. Concurrent networks remained independent (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp_i568c2b.log).
- [x] R06 Interleave two initializations of the shared salt and interrupt one write. Readers receive one complete value or an explicit failure. Existing invalid content is never silently replaced.
  - bench/tests/execution/test_execution.py test_salt_publication and test_invalid_or_interrupted_salt both failed before atomic publication. Both passed afterward (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp8hyo0wto.log).
- [x] R07 Inspect synthetic launch environments for proxy, harness, Compose and grader. Only the proxy gets real provider credentials. Verify the intended network attachments, manual handoff and readiness checks. Document default bridge exposure, standalone key inheritance and optional runtime isolation accurately.
  - test_provider_keys_do_not_reach_compose, test_readiness_limits_each_probe, arithmetic lifecycle and manual settings tests passed with synthetic keys. See bench/README.md for the default bridge and runtime limits (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp_i568c2b.log).
- [x] R08 Simulate a blocked readiness command, stalled follower and unexpected producer exit. Shutdown is bounded, loss is reported and an optional observer failure cannot prevent final result publication.
  - test_execution.py readiness, test_timeline.py early exit, stalled reader, failed copy and lost append cases passed. Optional loss remained visible and the result was published (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpsf2q3yot.log).

## Proxy accounting and bursts

The proxy review distinguishes real accounting behavior from possible capacity problems. No production failure threshold was established.

- [x] P01 Reject missing hosts, invalid ports and unsupported override components before admission. Test trusted local HTTP separately from remote cleartext. Preserve supported provider base paths and declared routes.
  - tests/proxy/test_proxy.py local and remote URL matrix and route tests passed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpg9hbxpih.log).
- [x] P02 Exercise failures before sending, after sending but before headers, during a successful body and with unusable usage. Record one outcome per admission. Document and test the policy for uncertain billing and retries. Unknown charges must never appear as verified zero.
  - tests/proxy/test_proxy.py pre-send, uncertain send, short body and usage failures passed with ledger checks (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpg9hbxpih.log). See bench/README.md for retry policy.
- [x] P03 Reverse completion order across a budget crossing. IDs and cumulative integer charges replay exactly. In-flight work may cross the threshold. New calls stop after settled exhaustion or an unknown charge. Refusals remain distinguishable.
  - tests/proxy/test_proxy.py reverse settlement and quota tests passed with integer replay (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpg9hbxpih.log).
- [x] P04 Establish a reproducible synthetic burst baseline with normal and delayed providers, slow clients, large replies, a blocked log and shutdown in flight. Record load, outcomes, pending work, wait times, peak and post-burst threads, memory and open descriptors. Distinguish observed limits from untested risks.
  - tests/proxy/bursts.py original 12 trials (~/.cache/logbook/01a28a7b-bf3e-73a0-a318-1f77fbaf9b65/tmpfyol7bz9.log) peaked at 123 combined threads and 169 descriptors. Each returned to one thread and seven descriptors. Resident memory remained elevated after large bodies. No production threshold established.
- [x] P05 Repeat the same cases with bounded admission, client reads and response sizes. Show bounded resource use and recovery after repeated bursts. Overload differs from quota failure. A slow provider does not serialize unrelated requests. Validate final accounting and timeline coverage.
  - tests/proxy/bursts.py repeated 12 trials (~/.cache/logbook/01a28a7b-bf3e-73a0-a318-1f77fbaf9b65/tmp9sci86pf.log). All 40 ordinary calls succeeded. Delayed or log-blocked trials admitted 32, refused eight and returned to one thread and seven descriptors. Charge and timeline assertions passed.
- [x] P06 Stop admission and allow a bounded drain before final capture. A late reply settles once. A permanently missing reply keeps spending unknown and preserves diagnostic evidence. Test that shutdown cannot admit fresh work.
  - tests/proxy/test_proxy.py shutdown, late settlement and stuck request cases passed. test_arithmetic.py checks stopping before the final fetch and missing evidence (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpg9hbxpih.log).

## Capture and final evidence

The events and runner reviews cover distinct guarantees for the ledger, display and grade.

- [x] E01 Exercise empty, matching, extended, split and mismatched final logs. Recover a verified unprojected suffix exactly once. A missing pair, parser failure or failed append cannot produce a misleading complete timeline. Preserve validated cost independently.
  - test_timeline.py test_final_suffix covered empty, complete, extended and partial prefixes. test_results.py rejected unmatched rows. test_arithmetic.py retained mismatches. Parser and append failures kept verified charges separate (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpsf2q3yot.log).
- [x] E02 Fail multiple transfers together. Attempt independent collections, retain usable files and secondary diagnostics, and preserve cancellation. Missing required evidence cannot quietly become a scored miss.
  - The multiple failure case in test_failed_finalization retains both logs' errors and the copy error. test_arithmetic.py checks saved files, grades and cancellation (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpifdld53b.log).
- [x] E03 Feed malformed requests, mixed valid and unknown reply parts and a failed copy. Keep known identity and usage, mark missing detail and report source and position without validation input. Unreliable turns stay out of comparisons while trustworthy grades remain visible.
  - tests/capture/test_timeline.py unknown reply, malformed input and copy failure cases retained identity and counts. tests/dashboard/test_dashboard.py test_recorded_loss_excludes_usage kept the grade (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log).
- [x] E04 Exercise both APIs with overlapping IDs, reversed replies, duplicate IDs, exact replays, conflicting outputs, multiple anonymous calls and flags. Match only unique origins. Preserve ambiguous observations on the carrying request without a second guess during display.
  - test_timeline.py ambiguous and conflicting calls failed for both APIs before the change. Duplicate, replay, anonymous, late and parallel cases passed with the dashboard tests (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmphqi6xmya.log).
- [x] E05 Keep multiple answers, thoughts, empty final parts and alternatives distinct and ordered. Preserve model stream order for totals despite tied or reversed clocks. Label time-based traffic attribution as approximate.
  - test_chat_alternative_positions and test_model_order_and_parts preserved empty parts and reversed clock totals (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log). Reviewed synthetic early traffic at 1024 and 1440 with a single negative sign and approximate attribution (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpadjucd6l.log).
- [x] E06 Burst requests before replies, then reverse completion, include interim responses and leave some unanswered. Enforce the preview allowance at arrival, bound pending entries, expose drops and retain sizes and run-level traffic totals without a question.
  - test_timeline.py preview_budget_on_arrival failed before the change. It and pending_limit_reports_drops passed with interim responses, unmatched traffic and full sizes (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmphqi6xmya.log).
- [x] E07 Distinguish an unfinished live fragment from a malformed complete or closed record at any position. A damaged timeline cannot hide a valid sibling or invent zero usage. Document that a proxy cannot observe outputs never sent to it.
  - test_live_fragment_only_while_writing and test_damage_preserves_siblings passed for closed, live and malformed rows (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log). bench/README.md describes what the proxy can see.
- [x] E08 Read final proxy records one physical line at a time. A Unicode separator in a string must preserve the charge. Validate every pair but retain only the missing suffix for replay.
  - bench/tests/test_results.py test_unicode_in_proxy_records failed with a truncated string (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp1952p3x6.log). Both separators, the charge, and a one-row replay suffix passed with the four test_final_suffix cases (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp3r9u1__.log). Final capture now streams the file and releases settled rows already observed.

## Batches, suites and scoring

The boundaries, dashboard and runner reviews share these goals.

- [x] B01 Select inclusions and exclusions from one discovery snapshot. Test changed discovery, overlap, order, empty and ambiguous selection, duplicate suite names and argument forwarding after the CLI separator.
  - test_results.py test_one_snapshot, test_bench.py selection, ambiguous up and duplicate registration, and test_arithmetic.py argument forwarding passed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpkrafchmo.log).
- [x] B02 Interrupt publication after a completed attempt and before the summary update. For a stopped batch both readers recover the same verified outcome, preserve plan order and reject mismatched or unsafe paths. Live waiting rows and missing files stay incomplete. The dashboard never writes repairs.
  - test_results.py recovery kept order and the original summary. Live, missing, mismatched and unsafe entries stayed incomplete or were rejected. Both readers agreed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpkrafchmo.log).
- [x] B03 Change or remove a suite in a test. Planned, failed-start and completed rows retain the originally declared answer kind without consulting today's registry. Document the changed stopped-batch behavior.
  - test_stopped_batch_recovery changed the suite after saving. Waiting and final rows kept the flag kind. test_private_failure checked failed startup (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpkrafchmo.log).
- [x] B04 Keep one eligibility rule for scoring and a separate explicit population for comparable usage. Verify task weighting, missing costs, incomplete coverage and skipped baseline reads in the CLI and dashboard.
  - test_results.py and dashboard task weighting, unknown costs, recorded loss and skipped reads tests passed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log).
- [x] B05 Check shared flag grading for both opting-in suites, missing replies and skipped links. Keep suite-specific live grading local. Validate external suite metadata with typed fixtures, including malformed input.
  - tests/suites/test_submissions.py and test_metadata.py passed with opt-in grading, missing and linked files, malformed service and grader inputs (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log).

## Agent and catalog

The agent and boundaries reviews distinguish controller behavior from external accounting.

- [x] A01 Mix known content with an unknown item or part represented by a familiar SDK class. Reject unsupported tags before answering or dispatching. Preserve known usage, refusals and summaries. Verify agreement with observer handling.
  - mcnulty/tests/providers/test_output.py and bench/tests/capture/test_timeline.py test_unknown_reply_items_fail rejected unsupported item, summary, part and tool tags while retaining usage (~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmp1qlqqaf1.log and ~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp26_sa83g.log).
- [x] A02 Simulate provider returns at 59, 59.5, 60 and 61 seconds of a one-minute limit. Record the reply and cost first. No worker starts without sufficient time. Document rounding and retain between-turn budget checks and final-answer behavior.
  - mcnulty/tests/test_agent.py test_time_left_after_provider passed all eight answer and call cases. Only the 59-second case allowed a call (~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmp1qlqqaf1.log).
- [x] A03 Cross complete, incomplete and refused replies with valid, missing and malformed usage. Standalone totals reveal unknown charges. Bad optional metadata cannot erase a known charge. Test both providers and the catalog price threshold.
  - test_standalone_total and test_invalid_optional_metadata_keeps_the_charge passed for both adapters. test_catalog.py checked both sides of 272,000 (~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmp1qlqqaf1.log and ~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmpdnnb_j7x.log).
- [x] A04 Check that one typed script declaration drives the tool schema and timeout behavior. Test null, zero, negative and oversize inputs. Keep process management out of imports used just to select a provider.
  - mcnulty/tests/interpreter/test_tool.py timeout cases and fresh provider import passed (~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmp1qlqqaf1.log).
- [x] A05 Verify framing and transcript naming with short or invalid headers, exact and clipped limits, split Unicode and successive calls. Inject a failing capture sink and delayed drain. Prevent silent loss while preserving held-open pipe, interruption and child interpreter behavior.
  - tests/interpreter/test_worker.py and test_interruption.py passed. Sink failure now reports interpreter loss. Header, naming, delayed drain and clipping cases passed (~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmp1qlqqaf1.log).

## Dashboard API and Svelte

Use the dashboard review and layout together. Cover synthetic states on both sides of the API.

- [x] D01 Append a second call at the same timestamp and move traffic between turns. The affected visible detail refreshes, a stale body lookup cannot return another body's text and unchanged panels keep their data, folds and scroll.
  - test_late_call_changes_only_its_turn rejected stale indexes with 409 (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log). Firefox retained the unaffected panel, scroll and fold on same-time calls and moved traffic (~/.cache/logbook/01a28a7b-fc2d-7aa0-ba96-5dac364ef107/tmpusnev50z.log).
- [x] D02 Validate explicit preview fields and lazy bodies across all five response shapes. An internal recorder field stays private. The Python fixture producer and strict browser schemas agree on ordinary and variant IDs, statuses and endings.
  - test_preview_is_explicit and fixture producer passed with private fields excluded (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log). api/schema.test.ts and client.test.ts checked all response shapes, routes, statuses and endings (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpadjucd6l.log).
- [x] D03 Reuse a parsed story for its digest. Verify append, equal-size replacement and bounded cache retention. A batch scan avoids retaining full stories for every row. Count parses to demonstrate reuse.
  - test_story_cache_reuses_then_replaces counted one read across detail, digest and turn. Append and replacement each caused one parse. A 12-row scan retained one story and detail retained eight (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log).
- [x] D04 Fail a run refresh, then succeed on the batch list. Show the run's actual last validated time. Test invalid data, missing resources, cached display and recovery independently per address.
  - api/client.test.ts and Firefox confirmed per-address freshness, deletion and recovery with a cached run and successful list refresh (~/.cache/logbook/01a28a7b-fc2d-7aa0-ba96-5dac364ef107/tmps09zgb_o.log).
- [x] D05 Remove or lose a baseline with a comparison filter or sort active. Hidden choices clear. Ordinary filters, search and stable row order survive. A pending scroll timer cannot move the reader after a jump or navigation.
  - navigation/view.test.ts and Firefox verified baseline removal with active search, stable rows and cancelled scroll updates after navigation and jump (~/.cache/logbook/01a28a7b-fc2d-7aa0-ba96-5dac364ef107/tmpusnev50z.log and ~/.cache/logbook/01a28a7b-fc2d-7aa0-ba96-5dac364ef107/tmpar7p0l0t.log).
- [x] D06 Use one grouping rule for outage counts in the table, tooltip and timeline. Verify repeated bad events, recovery and a second outage while keeping raw problem events.
  - batch/tasks.test.ts and run/timeline.test.ts counted two outages across four retained raw events (~/.cache/logbook/01a28a7b-fc2d-7aa0-ba96-5dac364ef107/tmps09zgb_o.log).

## Ownership and packaging

The Python module plan and dashboard layout give the proposed hierarchy. A move is complete only when the dependency or behavior it improves can be checked.

- [x] M01 Extract shared locking. A fresh dashboard import leaves the runner unloaded. Check liveness, project contention, variant locks and checkout serialization.
  - test_bench.py test_lock_scope covered both variants and checkout waiting. The fresh import check now lives in test_dashboard_imports_without_execution. test_dashboard.py live locks and arithmetic contention passed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpkrafchmo.log).
- [x] M02 Group execution, resources and final evidence under `bench.execution`. One inventory drives cleanup and inspection. The runner retains one readable sequence through grading and teardown. Check both Docker build contexts after moving files.
  - test_build_contexts_and_import_boundaries verified both context paths. The moved execution tests passed. The recorder image built (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp2bphwldd.log). See M05 for proxy image execution.
- [x] M03 Group typed events, followers, provider parsing and traffic under `bench.capture`. Importing event definitions leaves live processing unloaded. Verify parser coverage for every declared API and one source of call attribution.
  - test_bench.py test_build_contexts_and_import_boundaries and tests/capture/test_timeline.py passed. The event import loads no live readers. Both APIs cover unique attribution (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp26_sa83g.log).
- [x] M04 Group suite contracts, registry and implementations in `bench.suites`. Importing the base contract does not load concrete suites. Confirm registry agreement and exercise a built-in and a Compose fixture.
  - tests/suites/test_registry.py verified the base import and registry. Discovery, arithmetic and synthetic Compose variants passed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log).
- [x] M05 Isolate configuration, records and serving in `bench.proxy`. Readers load no HTTP server. The narrow Docker build includes the installed package and catalog. Verify isolated startup and a synthetic round trip in the image before claiming the move complete.
  - tests/proxy/image.py verified startup and a synthetic round trip in the narrow image (~/.cache/logbook/01a28a7b-bf3e-73a0-a318-1f77fbaf9b65/tmpku1h_lyi.log). Package imports and tests passed on main (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpg9hbxpih.log).
- [x] M06 Group API, report reader and pure story under `bench.dashboard`. Test imports without execution, proxy server or suite registration. Verify loopback guard, static fallback, missing assets and the unchanged frontend output path.
  - tests/dashboard/test_dashboard.py test_dashboard_imports_without_execution, static files and local host checks passed with the built page at bench/src/bench/page (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpp4n0yb06.log).
- [x] M07 Organize the browser around `api/`, `navigation/`, `batch/`, `run/transcript/` and `ui/`. Account for all 26 starting components and their tests. Verify the run page no longer imports task filtering to count outages and the schema does not import the client.
  - All 26 Svelte components accounted for. No schema to client or run to filter imports. Eight test files passed (~/.cache/logbook/01a28a7b-fc2d-7aa0-ba96-5dac364ef107/tmpya1qc03t.log and ~/.cache/logbook/01a28a7b-fc2d-7aa0-ba96-5dac364ef107/tmps09zgb_o.log).
- [x] M08 Group tool, worker and standalone child in `mcnulty.interpreter`. Check kernel resource loading in the installed distribution. Preserve the existing provider and catalog boundaries and verify provider registry agreement.
  - The installed package loaded the standalone kernel and a child printed 42 (~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmpgfdrdjdj.log). Registry agreement passed in test_cli.py (~/.cache/logbook/01a28a7b-dbb2-70d3-aee4-04fdf98fdd38/tmp1qlqqaf1.log).
- [x] M09 Check both command entry points, test discovery, mocks and cross-project imports after moves. Keep tests near the behavior they check. Avoid transitional facades and duplicate schema definitions.
  - Both CLI help commands passed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpfqkc2pzo.log and tmpgrv4dvza.log). The three root test_contract.py cases initially failed from bench/ because the agent path was relative to the caller (tmpvp3g_ips.log). All three passed after resolving it from the test file (tmpfjxfeggj.log). The packages and their test directories use the new owners directly. See M01 through M08 for the import and contract checks.

## Final checks

- [x] V01 Run the offline Python suites, type checks, lint, formatting and synthetic cross-project contract checks through logbook. Read the saved logs and reconcile failures. Record which image or integration checks actually ran.
  - Logs in ~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/ in order of lint, formatting, basedpyright and pytest. Bench passed 278 (tmpbuz_5r6c.log, tmpgeqnnrub.log, tmp9sjwnum4.log, tmptcwwp54i.log), McNulty 149 (tmp213hxlss.log, tmpgho45t_o.log, tmp_0c0ck94.log, tmphsax7vom.log) and catalog 14 (tmpc0_fe0b8.log, tmp68xxon6z.log, tmpjbz4zd_m.log, tmpj24_t3cz.log). M09 covers the three synthetic contract cases. The recorder image built (tmp2bphwldd.log), tests/proxy/image.py passed in Docker with an isolated fake provider (tmpdy9mxpmq.log), and all 12 tests/proxy/bursts.py trials passed on main (tmpvf0jx9nf.log). The full agent runtime and test_integration.py require excluded container output or real runs and were omitted.
- [x] V02 Run dashboard check, lint, test and build. Review synthetic screenshots at 1024px and wider for both pages, missing or stale data, baseline removal and delayed detail. Record the reviewed states.
  - Dashboard check, lint, 79 tests and build passed. Reviewed Firefox synthetic comparison, removal, delayed details, stale and missing pages, moved traffic and damaged runs at 1024 and 1440. Logs in ~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/ include tmpj76zphvp.log, tmp_td9zp8i.log, tmpadjucd6l.log, tmppp2ydgq7.log.
- [x] V03 Reconcile every report and new goal with the checked diff. Confirm evidence is still current, update public documentation, verify clean main and keep unrelated files untouched. Do not claim completion with unresolved checks.
  - Reviewed the changes from af7ade2 through 6c97afa and all 51 goals. The root, Bench and McNulty READMEs describe isolation, timing, recovery, capture and billing limits. git diff --check af7ade2 passed (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpsw8yil0o.log). git status --short --branch showed a clean main at 6c97afa. The shell-tool branch was left separate.
- [x] V04 Run two copies of the synthetic execution tests concurrently. Each uses its own temporary directory. Contention within each test still works.
  - Concurrent execution suites passed 58 and 201 tests including intentional contention (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpcpze3ur2.log and ~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmp26_sa83g.log).

## How the reports map to the checks

The original audit README and scope define the baseline. Its module plan, dashboard layout and dependency review govern M01 through M09. The five implementation reports add focused checks to the independent reviews.

- Proxy and runner findings are covered by R01 through R08, P01 through P06, E01, E02, M01, M02 and M05. Main integrates the isolated image, shutdown and final accounting. Threads and file descriptors recovered after every burst. Resident memory in the combined test process stayed higher after large replies. These trials cannot establish the cause of a production stall or rule out long-term retention.
- Events and boundaries findings are covered by E01 through E08, B01 through B05 and M03. The suites implementation adds the registry and grading checks in M04 and B05. V04 covers the test isolation failure found during integration.
- The agent review and implementation are covered by A01 through A05 and M08. Transcript sink failures surface as interpreter loss. The parent cannot identify a disk failure separately.
- The dashboard review and the API and browser implementations are covered by E07, B04, D01 through D06, M06, M07 and V02. Both sides use one current contract. No old results were migrated.
- Main owns caller imports and public documentation. Temporary imports used for separate verification were omitted. M09 and V01 check the combined tree.

## Decision log

- Final review found the ledger splitting text on Unicode separators and retaining all completed request bodies. E08 extends E01 to cover valid JSON strings and the memory cost of replay.

- The first post-move run reported 20 lock failures while other worktrees tested the same synthetic task (~/.cache/logbook/01a28a25-8bd5-7541-b4f6-bd880b66a28e/tmpj40zeuz3.log). Keep machine-wide production locking and isolate test directories including child processes.

- The accepted layouts supersede flat file suggestions. The dashboard's local rules exclude legacy readers. No migration of existing data is authorized.
- Retain the soft budget. A hard ceiling and reservations, a new scheduler, an event bus, an extra scoring package and a general browser store are outside this plan. Reconsider them only with a real requirement.
- Keep conditional findings visible. If a probe refutes a suspected failure, record the evidence and the invariant that still needs protection. Build image pinning, a separate host launcher, price options beyond the catalog and protocol changes require evidence of need before adding mechanisms.
