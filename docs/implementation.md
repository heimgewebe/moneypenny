# First executable coordinator foundation

This implementation is deliberately fail-closed and not a production deployment.
It realizes the authority boundary in the approved architecture rather than
simulating a second task database. No live model call is enabled.

## Existing evidence and gaps

Bureau's existing native CLI has a read-only `frontier` command with a
`--resource repo.*` filter. Its JSON envelope contains a result list of
advisory task projections, including effective state, eligibility, and reasons.
This is accepted only as planning input: the actual frontier does not establish
a task revision, a current PR, a canonical execution lease, or completion.

Bureau has an existing state event vocabulary and committed event stream; it
also provides coordinated claim/receipt/status/closeout primitives.
Grabowski provides route selection, execute/claim/release, and exact
session-message delivery. The current native FYI resolver is explicitly
bound to Claude Code Cloud sessions; generalizing this to every provider
requires actual native integration, not assumed delivery.

The successful ManaBrew webhook event mechanism is evidence that Dot can be
woken. There is no confirmed native Bureau wake subscription yet. Penny
must not add a competing authoritative event or task store.

## Entry point

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m moneypenny inspect --bureau /absolute/path/to/authorized/bureau --resource repo.example
```

The live inspect command invokes only Bureau's existing read-only frontier.
A real existing repository frontier smoke test returned one task; the adapter
reported advisory-only and no dispatch authority.
It emits an advisory task projection, not a dispatch or task closeout.
An unregistered resource is an explicit native failure, not an empty result.

The service loop in `service.py` combines authoritative recovery scans with
event wakes, including restart reconciliation. `core.py` uses ports for
canonical source, exclusive coordinator fence, idempotent native action
receipt, grant-only budget and model decision. In advisory mode it never
claims or invokes a model. The mutating path is exercised only through
synthetic test authorities. A real external authority must supply atomic
fencing, CAS, intent journaling, effect idempotence and receipt recovery;
the protocol alone does not establish those guarantees. Unknown delivery
retains authority for recovery rather than releasing and retrying it. A single
recorded decision slot per canonical task-state revision is checked before any
model invocation (not just before applying effects). The native grant owner must
atomically admit an invocation once per operation ID, return a previously settled
result for restart/takeover, and refuse a second invocation when its outcome is
uncertain. This also covers a model returning WAIT (no execution receipt exists)
and a crash between budget settlement and effect submission. Model results require
a provider usage receipt within the reserved ceiling and explicit budget settlement.
The test double exercises this contract; a native implementation is still required.
The reconciliation scan runs periodically even during a continuous wake stream.

## Next implementation requirements

1. Register the real repository in Bureau; verify effective runtime resource.
2. Expose a bounded authoritative Bureau task snapshot with task/revision,
   already-active execution/PR/review and acceptance evidence. Reuse
   existing native status/claim contracts. Do not equate frontier advisory
   eligibility with actual admission.
3. Bind a source adapter to committed Bureau event identities, native replay
   and adaptive recovery; add authenticated Dot wake delivery. Prove a
   startup scan catches a lost wake and that two coordinators cannot claim
   the same task generation. The durable cursor and receipt identity remain
   in the owning existing authority.
4. Implement production authority port through Bureau/Grabowski so an
   effect is revalidated at its execution boundary, not simply before a
   network call. Prove no redispatch after an unknown outcome and controlled
   handback. An existing merged task routes to verification and must not
   cause a second writer.
5. Connect an OpenAI Responses or other approved model adapter only through
   the verified native grant-only reservation mechanism; enforce account
   binding, hard ceiling, no paid fallback and explicit settlement of
   interrupted calls. The current Budget/Model protocol is not an implemented
   provider billing guarantee.
6. Install an independently supervised service only after the above
   contracts and real protected effects are tested. Acceptance requires a
   real delivered Bureau task with verified result, restart and takeover.

## Native event reader (candidate integration)

The Bureau coordination read contract provides exact TaskSpec revision and
operational observation digest, plus bounded committed event pages with
SHA-256 cursor-anchor identity. A reused ID with differing anchor, rewind or
retention gap forces a new reconciliation. Start-up reads a high-water cursor
before scanning the configured resources, so changes during the scan can be
seen again. Event pages and a small process-local pending deque are hints;
there is no second durable cursor, queue or task state.

```sh
PYTHONPATH=src python3 -m moneypenny watch --bureau /absolute/path/to/authorized/bureau --resource repo.magic --once
```

Omit --once for supervised read-only monitoring, with adaptive bounded poll and
reconciliation intervals. This requires Bureau's new coordination-snapshot
and coordination-events commands; an unsupported installed Bureau does not
silently fall back to a writer, and an unavailable stream retries on the normal
reconciliation schedule. A missing TaskSpec is not a new task. A digest-bound
snapshot still does not establish live PR/CI, route, lease, or effect authority.
The CLI is advisory-only; its authority adapter refuses every write and does
not call a model. Production write/fence, native budget, and service installation
remain separate acceptance requirements.

The next native claim attempt is part of the observed operational digest even
when the TaskSpec revision has not changed. The provisionally prepared
claim expectation binds task identity, exact TaskSpec revision/digest, expected
prior state and attempt. It is not sent to an unsupported pickup API. The
existing Bureau claim commit already provides CAS on those fields. Updating
Grabowski's caller-bound expectation remains separate native integration.

Route observations come from Grabowski's existing catalog, not a local model
catalog. Configured zero-marginal policy and advisory runtime availability never
imply provider cost exclusion or execution authority. Explicitly bound merged
PR evidence yields verification advice, not a second implementation or a
fabricated completed task.
