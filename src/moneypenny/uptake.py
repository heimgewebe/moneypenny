"""Automatic uptake on an operator-delegated OpenAI Bureau assignment.

Only the trusted local service supplies the grant. PR text, wake payloads
and model output cannot select a worker, change scope or request a retry.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlencode

from .coordination import coordinate
from .review import AssignmentChanged, Revision, _require_operator_release


_REPO = "heimgewebe/moneypenny"


@dataclass(frozen=True)
class OpenAIWork:
    run: str
    task: str
    envelope: str
    account: int

    def __post_init__(self):
        if (not re.fullmatch(r"BUR-RUN-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{10}", self.run)
                or not re.fullmatch("[A-Z0-9][A-Z0-9-]{0,127}", self.task)
                or not re.fullmatch("[a-f0-9]{64}", self.envelope)
                or type(self.account) is not int or self.account <= 0):
            raise ValueError("invalid operator delegation")

    def assignment(self, status):
        c = status["coordination"]
        run = c["run"]
        binding = status["execution_binding"]
        if (status["run_id"] != self.run or run["run_id"] != self.run
                or run["task_id"] != self.task or run["envelope_sha256"] != self.envelope
                or run["worker_id"] != "grabowski-primary" or type(run["attempt"]) is not int
                or run["attempt"] != 1):
            raise ValueError("assignment identity changed")
        if (run["state"] != "assigned" or c["status"] != "coordinated" or c.get("blocking") is not False
                or c["lease"]["status"] != "active-bound"
                or binding["actively_bound"] is not True
                or binding["external_binding"]["present"] is not False):
            return None
        branch = run["workspace_branch"]
        if (not re.fullmatch(r"bureau/[a-z0-9-]+/" + self.run[-10:], branch)
                or Path(run["workspace_path"]) != Path.home() / "repos/.bureau-worktrees" / self.run):
            raise ValueError("workspace changed")
        return branch

    def generation(self, status):
        rows = status["coordination"]["lease"]["binding"]["lease_snapshots"]
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError("one positive lease snapshot required")
        row = rows[0]
        if (row.get("owner_id") != "bureau-run:" + self.run
                or row.get("resource_key") != "repo:" + str(Path.home() / "repos/moneypenny")
                or not re.fullmatch("[a-f0-9]{64}", row.get("metadata_sha256") or "")
                or not all(type(row.get(k)) is int for k in
                           ("acquired_at_unix", "updated_at_unix", "expires_at_unix"))
                or not 0 < row["acquired_at_unix"] <= row["updated_at_unix"]
                < row["expires_at_unix"]):
            raise ValueError("incomplete lease generation")
        if not row["updated_at_unix"] <= time.time() < row["expires_at_unix"]:
            raise AssignmentChanged("lease outside its validity window")
        return [row.copy()]

    def owns(self, account):
        return type(account) is int and account == self.account

    def select(self, rows, branch, head, base):
        if not isinstance(rows, list) or len(rows) > 1:
            raise ValueError("ambiguous PR selection")
        if not rows:
            return None
        row = rows[0]
        if (not self.owns(row["user"]["id"]) or row["state"] != "open"
                or row["base"]["repo"]["full_name"] != _REPO
                or row["head"]["repo"]["full_name"] != _REPO
                or row["base"]["ref"] != "main" or row["head"]["ref"] != branch):
            raise ValueError("unexpected PR origin")
        if row["draft"] is not False or row["head"]["sha"] != head or row["base"]["sha"] != base:
            return None
        return Revision(self.run, self.task, self.envelope, _REPO, row["number"], head, base)


def _api(path):
    return json.loads(subprocess.run(
        ["/run/current-system/sw/bin/gh", "api", "--hostname", "github.com", path],
        check=True, capture_output=True, timeout=20).stdout)


def _status(run):
    from grabowski_bureau_pickup import grabowski_bureau_pickup_status
    return grabowski_bureau_pickup_status(run)


class _LocalHold(ValueError):
    """The checkout is changing or its delegation is not established."""


def _integrated_head(first, base):
    # A squash does not preserve ancestry. Require the exact merged head,
    # destination and resulting commit from the canonical repository.
    try:
        pulls = _api(f"repos/{_REPO}/commits/{base}/pulls")
        return isinstance(pulls, list) and any(
            row["state"] == "closed" and bool(row["merged_at"])
            and row["base"]["ref"] == "main" and row["base"]["repo"]["full_name"] == _REPO
            and row["merge_commit_sha"] == base and row["head"]["sha"] == first
            and row["head"]["repo"]["full_name"] == _REPO for row in pulls)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return False


def _local(work, branch):
    path = Path.home() / "repos/.bureau-worktrees" / work.run
    if path.resolve(strict=True) != path:
        raise ValueError("changed checkout")

    def git(*args):
        return subprocess.run(
            ["/run/current-system/sw/bin/git", "--no-replace-objects", "--no-optional-locks", "-C", str(path), *args],
            text=True, capture_output=True, check=True, timeout=10).stdout.strip()

    if git("symbolic-ref", "HEAD") != "refs/heads/" + branch:
        raise ValueError("branch drift")
    if git("status", "--porcelain", "--untracked-files=normal"):
        raise _LocalHold("checkout has local changes")
    head = git("rev-parse", "HEAD")
    base = git("rev-parse", "refs/remotes/origin/main")
    if git("rev-parse", head + "^{tree}") == git("rev-parse", base + "^{tree}"):
        return None
    # Delegation covers only local OpenAI commits on this branch. A trailer
    # narrows that grant; it never grants authority by itself.
    current = head
    for _ in range(32):
        if current == base:
            return head, base
        parents = git("show", "-s", "--format=%P", current).split()
        if len(parents) == 2 and parents[1] == base:
            # Equal trees alone say nothing about discarded first-parent commits.
            tree = git("rev-parse", base + "^{tree}")
            if (git("rev-parse", current + "^{tree}") == tree
                    and (not git("rev-list", "--max-count=1", parents[0], "--not", base)
                         or (git("rev-parse", parents[0] + "^{tree}") == tree
                             and _integrated_head(parents[0], base)))):
                return head, base
            raise _LocalHold("merge contains undelegated changes")
        if (len(parents) != 1 or git("show", "-s",
                "--format=%(trailers:key=Penny-Author,valueonly)", current) != "openai"):
            raise _LocalHold("commit outside delegation")
        current = parents[0]
    if current == base:
        return head, base
    raise _LocalHold("delegation history exceeds 32 commits")


def _delegated(work, revision, branch, generation):
    # Every _workspace read, including the final first_review preflight,
    # goes through checkout. Keep the grant out of vars(revision) so that
    # a manual wake and a timer wake use the same native request identity.
    class DelegatedRevision(Revision):
        def checkout(self, status, pull):
            if (work.assignment(status) != branch or work.generation(status) != generation
                    or not work.owns(pull["user"]["id"])):
                raise AssignmentChanged("delegation changed during coordination")
            return super().checkout(status, pull)

    return DelegatedRevision(**vars(revision))


def _service_grant():
    # An explicit SetCredential on this user unit selects local mode for
    # one exact attempt. Neither a CLI argument nor a wake supplies a grant.
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        return None
    unit = "moneypenny-uptake.service"
    root = Path("/run/user") / str(os.getuid()) / "credentials" / unit
    if (directory != str(root) or root.resolve(strict=True) != root
            or not any(line.startswith("0::/") and line.endswith("/" + unit)
                       for line in Path("/proc/self/cgroup").read_text().splitlines())):
        raise ValueError("unbound service credentials")
    source = root / "penny-local"
    try:
        info = source.lstat()
    except FileNotFoundError:
        return None
    import stat
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o400 or not 1 <= info.st_size <= 8192):
        raise ValueError("invalid service credential")
    raw = source.read_text(encoding="ascii")
    if raw.lstrip().startswith("{"):
        from .interactive import Scope
        return Scope.parse(raw)
    fields = raw.split()
    if len(fields) != 4 or any(not re.fullmatch("[1-9][0-9]{0,18}", fields[i]) for i in (1, 3)):
        raise ValueError("invalid local grant")
    return fields


def uptake(work: OpenAIWork | None = None):
    """Use the unit grant without requiring a historical checkout or run."""
    _require_operator_release()
    grant = _service_grant()
    if grant is not None:
        from .interactive import Scope, cycle as interactive_cycle
        if isinstance(grant, Scope):
            from .native import Native
            if work is not None and any(g.task == work.task for g in grant.grants):
                raise ValueError("cannot repurpose the interactive delegation")
            return interactive_cycle(Native(), grant)
        from .native import cycle
        if work is not None and grant[0] == work.task:
            raise ValueError("cannot repurpose the interactive delegation")
        return cycle(*grant)
    if work is None:
        return {"action": "WAIT", "reason": "no operator delegation"}
    try:
        return _interactive(work)
    except AssignmentChanged as exc:
        return {"action": "WAIT", "reason": str(exc)}


def _interactive(work):
    before = _status(work.run)
    branch = work.assignment(before)
    if branch is None:
        return {"action": "WAIT", "reason": "no active assignment"}
    generation = work.generation(before)
    try:
        local = _local(work, branch)
    except _LocalHold as exc:
        return {"action": "reconcile", "reason": str(exc)}
    if not local:
        return {"action": "WAIT", "reason": "no delegated change"}
    if not work.owns(_api("user")["id"]):
        raise ValueError("GitHub account changed")
    query = urlencode(dict(state="open", base="main", head="heimgewebe:" + branch, per_page=2))
    rows = _api("repos/" + _REPO + "/pulls?" + query)
    revision = work.select(rows, branch, *local)
    if revision is None:
        return {"action": "WAIT", "reason": "no matching published revision"}
    after = _status(work.run)
    if work.assignment(after) != branch or generation != work.generation(after):
        raise AssignmentChanged("assignment changed during discovery")
    # coordinate performs the full exact PR, lease, journal and model
    # admission checks. A stale or concurrent wake has no alternate path.
    return coordinate(_delegated(work, revision, branch, generation))
