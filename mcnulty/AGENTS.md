# McNulty

## What the model uses

These rules cover everything the model calls or reads: helpers, tool arguments, results, errors and prompts. A wrong form costs it a turn, and every printed word fills its context.

- **Add a helper only for what plain Python or a tool the model knows cannot easily do.** It already knows httpx and `subprocess`, so a wrapper needs a reason, such as stopping a command with all its processes or reporting what failed.
- **Accept natural Python, convert once.** Take returned objects, numbers, numbers as text, names and nested lists. Turn them into one precise type at the helper's door, before any effect, so the code behind it sees one form. Type every accepted form, but document only one. The root rule against guessing from payload shape is about provider data and files, not about the model's calls.
- **Forgive the form, never guess the meaning.** Infer what can only mean one thing, and say so when the result differs from what was asked. Raise an error when a wrong guess could cause a false finding or send a login to the wrong place.
- **Make correct use structural.** Give each object only the operations that are valid in its present state, and hand out the object for the next step from the step before it, so a wrong order cannot be written. Where Python cannot prevent a call, its error names the state and what works instead.
- **Enforce the same rules behind the interface.** A process that model code can reach, such as a proxy, checks every request itself, because the model can call it without the helper.
- **Let results be inputs.** Whatever a helper returns works wherever that thing is expected, so the model never copies an ID out of printed text.
- **Keep result types predictable.** One value gives one result. A list gives a list, also when it holds one entry or none.
- **Give each thing one name in every helper**, and use the name from the library the model knows, such as `status_code`. For a job, commands follow `subprocess` and coroutines `asyncio`, but `job.done` has no parentheses.
- **Make large results iterable.** Load bodies only when asked for, so a loop over everything keeps memory bounded.
- **Print little, keep everything.** A result prints counts, exceptions and what changed, and says what it leaves out. Attributes hold the rest. A reply holds 8 KiB, so let one result take about half. Leave out what the model just sent, except a short quote in an error. A shell command shows its whole output, because the output is what was asked for.
- **Report what really happened**, including what a helper added, removed or changed by itself, because the model draws conclusions from it.
- **Make errors say what is wrong, where, and what to do**, with the valid choices. Check the whole call first and report all the mistakes the helper can check at once, before any effect.
- **Keep scope explicit.** Pass a login, folder or environment to the call that needs it. Never switch it for the whole process, because background jobs share the process.
- **Let state survive a lost context.** Printing the object that owns sessions, jobs or rules shows what exists, so the model can go on after its context was shortened.
- **Keep the tool description short** and leave details to docstrings, because every request sends the description again. `help()` must fit in one reply.
