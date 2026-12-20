# Live dashboard refresh

A live transcript stays readable while the writer appends events, including long shell calls with many requests.

- [ ] Reading while appending returns a consistent snapshot of complete events. Partial writes, replacements, truncation, completion and actual I/O failures remain distinct.
- [ ] A turn and its request bodies always belong to the requested revision. Normal appends do not cause missing turns or clear a visible call while the next version loads.
- [ ] Repeated polls avoid reprocessing unchanged history. Limit detail to the requested page, preserve late error indexes and avoid reloading unchanged open previews. Compare synthetic burst timings, check bounded caches and verify that older reads cannot displace newer ones.
- [ ] Trace browser requests, server time and rendered states before and after the change. Keep request metadata and response preview availability distinct and explain missing previews without guessing about old records. Identify available text before expanding a row.
- [ ] Test simultaneous reads and appends, a changing visible turn, delayed responses and recovery. Run server and dashboard checks and review synthetic screenshots.

Keep existing navigation, scoring, privacy and the runner unchanged. No real run data, format migration or provider calls.
