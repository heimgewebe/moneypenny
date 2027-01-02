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
canonical source, native resource generation, idempotent native action
receipt, grant-only budget and model decision. In advisory mode it never
claims or invokes a model. The mutating path is exercised only through
synthetic test authorities. A real external authority must supply atomic
fencing, CAS, intent journaling, effect idempotence and receipt recovery;
the protocol alone does not establish those guarantees. Only DISPATCH can prepare an external effect. VERIFY,
RECONCILE, REVIEW and WAIT are observations. The claim fingerprint binds
the task and the four native expected-claim fields. The observation digest,
active writer, delivery status, PR evidence, free capacity and planner policy
affect planning separately. After commit, recovery follows the original
Bureau run and dispatch request into Grabowski. A timeout or malformed response
can trigger a readback only. No local flag or lease expiry permits another
submission. A release transport error leaves the commit visible and requires a
generation check. Programming errors still surface.

The native grant owner must
atomically admit an invocation once per planning ID, return a previously settled
result for restart/takeover, and refuse a second invocation when its outcome is
uncertain. This also covers a model returning WAIT (no execution receipt exists)
and a crash between budget settlement and effect submission. Model results require
a provider usage receipt within the reserved ceiling and explicit budget settlement.
The test double exercises this contract; a native implementation is still required.
The reconciliation scan runs periodically even during a continuous wake stream.

## Next implementation requirements

1. Keep repo.moneypenny on the registered Bureau resource.
2. Deploy and verify the bounded Bureau read contract through native release
   gates. Compare live evidence with the pinned identity before every scan.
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

## Native event reader

The Bureau coordination read contract provides exact TaskSpec revision and
operational observation digest, plus bounded committed event pages with
SHA-256 cursor-anchor identity. A reused ID with differing anchor, rewind or
retention gap forces a new reconciliation. Start-up reads a high-water cursor
before scanning the configured resources, so changes during the scan can be
seen again. Event pages and a small process-local pending deque are hints;
there is no second durable cursor, queue or task state.

```sh
PYTHONPATH=src python3 -m moneypenny watch --resource repo.example --once --bureau "$BUREAU" \
  --bureau-sha256 "$LAUNCHER_SHA" --bureau-commit "$RELEASE" \
  --package-sha256 "$PACKAGE_SHA" --state "$STATE"
```

Both modes verify the launcher, release commit, installed package and exact
StateStore. Fast reads use an explicit state path, the last full identity,
the deployment manifest digest before and after each read, and a matching
package version and schema in both projections. Frontier refreshes the full
identity each scan. An active run is sufficient to recommend reconciliation.
Any displayed expected_claim is provisional and never grants execution.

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
existing Bureau claim commit already provides CAS on those fields. Grabowski supports caller-bound expectations.
A client must never silently omit them.

Route observations come from Grabowski's existing catalog, not a local model
catalog. Configured zero-marginal policy and advisory runtime availability never
imply provider cost exclusion or execution authority. Explicitly bound merged
PR evidence yields verification advice, not a second implementation or a
fabricated completed task.


## Following a release

For supervised reads, replace the fixed --bureau-commit and --package-sha256
pair with --follow-manifest /absolute/path/to/deployment-manifest.json.
The operator still fixes the launcher hash and StateStore path. A different
launcher must be reviewed separately. Only a new scan may select a new
release. Each read checks that the same manifest is still active. A full
identity check verifies the immutable release, observed package digest,
database integrity and schema. The watch reports the observed commit.
Do not use the advisory reader as a claim or execution gate.

Use --gh-sha256 for an operator-pinned GitHub CLI. An immutable Nix store
executable can be bound at startup. Both PR reads verify the binary digest.
A partial leading cohort or truncated sample requests reconciliation. A
rotating window of up to two alternatives supplies additional observations
without displacing the first item. The report is not a work queue.

A live lease cannot hide a retained dispatch intent. Look up the exact
attempt before acquisition and again under the lease. A held or uncertain
receipt requires readback. Bureau must exclude unresolved earlier attempts.
The native authority must supply common canonical account bindings and
atomically validate the selected route, owner and shared capacity at launch.
An advisory subscription check never establishes that authority.

## Global planning with deployed native contracts

Use the installed immutable Bureau release, an operator-selected GitHub CLI,
and pins from the trusted deployment manifest and configured state path.
Keep the pins outside the public repository. Example with shell variables

```sh
python3 -m moneypenny watch --portfolio --once --bureau "$BUREAU" --gh "$GH" \
  --bureau-sha256 "$LAUNCHER_SHA" --bureau-commit "$RELEASE" \
  --package-sha256 "$PACKAGE_SHA" --state "$STATE"
```

This path reads what-now --brief and retains native order within priority
groups. It checks the leading verification run, its exact external GitHub
binding, the current PR head and disposition, then rereads the run and the PR,
including the draft flag and merge identity.
A mismatch demands reconciliation. The output shows each criterion's current
state and whether the native sample is incomplete. An issue mention or a
caller-supplied PR never substitutes for this chain. This is a read decision.
Repeated observations may select the same unfinished run. There is no claim,
fair scheduling of concurrent assignments, model inference or acceptance write.
The scoped event reader remains a separate read mode for Bureau's deployed
API. Unknown events advance the raw cursor, while regular scans recover
membership changes. A full scan has a bounded retry delay after read failure.

The test authority now supplies an expiring generation. The native authority
must check it at submission, own renewal/recovery and enforce a distinct
execution account. The planner binds an invocation to its own account, model,
policy, planning ID and reservation. A settled WAIT is reusable across route
reordering and repeated wakes. Changed admissible routes permit fresh judgment.
The effect key is stable across those choices. Before admitting any new plan
the budget owner must block unresolved invocations for that effect. Neither
a locally well-formed usage string nor a valid client hash proves settlement.
The gateway and end-to-end handover remain outstanding.

Run the portfolio with --capacity and --grabowski-python /absolute/operator/python3
to size a read-only window of scope checks via the native inventory CLI.
When omitted, the interpreter defaults to the current interpreter. An unavailable
inventory produces a bounded diagnostic and no scope checks. Existing work precedes new work.
Models on the same pool draw from the same headroom, including parent pools.
The result is a planning estimate. A selected task still needs live scope and
capability checks. No execution route, grant or slot has been reserved.

The existing Bureau claim owns the task. Reuse its intent and attempt for
handover. Use native Grabowski resource generations at the execution edge
for scarce pool slots. The test Fence models this boundary only. Do not add a
third coordinator lock or a Penny journal. Until native submission binds all
required slots and verifies the claim, neither CLI mode can perform a pickup.

A read error for one scoped task is logged separately. Other tasks and
subsequent event polling continue. One-shot mode still exits nonzero after
reporting healthy tasks. No failed read is treated as an empty queue.

WAIT is settled in the grant owner's invocation result, keyed by planning ID.
It intentionally consumes no execution receipt. A second call for that plan
must return the settled result. A new execution receipt for WAIT would block
a materially changed plan on the same task. The synthetic grant regression
covers this requirement. It does not certify any provider's implementation.


## Dispatch recovery boundary

The native Bureau dispatch transaction must win first preparation and
match the frozen handoff. Its committed request is durable before the call
to Grabowski. An unresolved intent without an executor match can require
operator investigation. Never infer non-delivery from an empty lookup.
The checkout dispatch and coordinated pickup paths have different resource
owners. An isolated successful checkout cannot certify a handoff of the
coordinated lease, automatic model delivery, or provider billing.

## Dot via the primary Grabowski connector

The existing uptake credential (penny-local) can select a single autonomous
interactive-agent task with two additional fields. Set `dot` to `consult`
(read and advise only) or `work` (prepare the requested result within the listed
files). Pin `subscription` to the verified primary penny.assignment subscription
ID. No URL, webhook key or second credential goes in this grant. Only use this
route for an explicitly delegated, included Dot seat. There is no model API call,
contrast role, paid fallback or automatic review approval. A grant cannot turn
a review-before-effect task into autonomous work.

Penny checks the credential and native frontier before pickup. The committed
operator approval binds the scope, subscription and baseline. Grabowski sends
only the run, attempt and envelope hint after journal and lease checks. A
transport success is never work evidence. A missing reply or an existing
intent requires observation via Bureau. Do not retry the webhook manually.

In the authenticated Grabowski session use the installed uptake release's
`moneypenny.interactive.dot_assignment(Native(), **hint)` before working.
Treat the task as data. Use the original worker grabowski-moneypenny-dot
and the exact Bureau run for bound activity and return. Recheck the live
assignment before effects. Advice carries no write permission. Return the
advice or proposed work with actual evidence via Bureau's existing handoff
and acceptance path. Leave repository effects to Grabowski and independent
review to another identity. Never auto-complete a run on delivery, claim
a replacement or infer permission to resume after expiry.

The readback includes the exact arguments for the worker's bound activity.
Only the receiving worker may use those values after reading the assignment
with Bureau heartbeat (--bound-activity, --external-unbound). Subsequent
uptakes check that specific activity, even after a lost callback reply.
It proves activity only. Use acceptance-record for genuine criterion evidence
with the original worker ID. Independent authentication is separate.
