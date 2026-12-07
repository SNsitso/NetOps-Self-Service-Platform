"""NetworkProvisioner backed by Terraform: plan, apply, verify and roll back one change.

Each operation runs in its own temporary workspace, against the state of the resource it
changes (ADR-0010). What the approver saw is what is applied: the plan carries a fingerprint
of its resource changes, and the apply refuses to go on if a fresh plan differs from it.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from netops.application.errors import ProvisioningError
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeAction
from netops.infrastructure.provisioning.terraform.runner import Runner, failure
from netops.infrastructure.provisioning.terraform.workspace import (
    WorkspaceSettings,
    write_workspace,
)

PLAN_FILE = "tfplan"
FINGERPRINT = re.compile(r"^Plan fingerprint: sha256:([0-9a-f]{64})$", re.MULTILINE)
NO_CHANGES, ERROR, CHANGES = 0, 1, 2  # terraform plan -detailed-exitcode


class _Workspace:
    def __init__(self, directory: Path, run: Runner) -> None:
        self.directory = directory
        self._run = run

    def command(self, *args: str) -> str:
        result = self._run(args, self.directory)
        if result.returncode != 0:
            raise failure(args[0], result)
        return result.stdout

    def init(self) -> None:
        self.command("init", "-input=false", "-no-color")

    def plan(self, *, destroy: bool) -> bool:
        """True when the plan has changes; the plan is saved for `apply`."""
        args = ["plan", "-input=false", "-no-color", "-detailed-exitcode", f"-out={PLAN_FILE}"]
        if destroy:
            args.append("-destroy")
        result = self._run(args, self.directory)
        if result.returncode not in (NO_CHANGES, CHANGES):
            raise failure("plan", result)
        return result.returncode == CHANGES

    def show(self) -> str:
        return self.command("show", "-no-color", PLAN_FILE)

    def fingerprint(self) -> str:
        """SHA-256 of the planned resource changes: addresses, actions and known new values."""
        plan = json.loads(self.command("show", "-json", PLAN_FILE))
        changes = sorted(
            (
                {
                    "address": change["address"],
                    "actions": change["change"]["actions"],
                    "after": change["change"].get("after"),
                }
                for change in plan.get("resource_changes", [])
                if change["change"]["actions"] != ["no-op"]
            ),
            key=lambda change: change["address"],
        )
        return hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()

    def apply(self) -> None:
        self.command("apply", "-input=false", "-no-color", PLAN_FILE)


class TerraformNetworkProvisioner:
    def __init__(
        self, settings: WorkspaceSettings, run: Runner, *, work_dir: Path | None = None
    ) -> None:
        self._settings = settings
        self._run = run
        self._work_dir = work_dir

    def plan(self, change_request: ChangeRequest) -> str:
        delete = change_request.action is ChangeAction.DELETE
        with self._workspace(change_request) as workspace:
            if not workspace.plan(destroy=delete):
                raise ProvisioningError(
                    "nothing to delete: this resource is not managed by the platform"
                    if delete
                    else "nothing to create: this resource already exists as requested"
                )
            text = workspace.show().rstrip()
            fingerprint = workspace.fingerprint()
        return f"{text}\n\nPlan fingerprint: sha256:{fingerprint}"

    def apply(self, change_request: ChangeRequest) -> None:
        approved = FINGERPRINT.search(change_request.plan or "")
        if approved is None:
            raise ProvisioningError("the approved plan has no fingerprint: plan the change again")
        with self._workspace(change_request) as workspace:
            if not workspace.plan(destroy=change_request.action is ChangeAction.DELETE):
                return  # already applied: a retry after an apply whose result was lost
            if workspace.fingerprint() != approved.group(1):
                raise ProvisioningError(
                    "the network changed since the plan was approved; nothing was applied, "
                    "submit the change again to review the new plan"
                )
            workspace.apply()

    def verify(self, change_request: ChangeRequest) -> bool:
        """The resource is in the requested state: a fresh plan has nothing left to do.

        Post-change connectivity and DNS checks come on top of this (step 3.4).
        """
        with self._workspace(change_request) as workspace:
            return not workspace.plan(destroy=change_request.action is ChangeAction.DELETE)

    def rollback(self, change_request: ChangeRequest) -> None:
        """Undo the change: destroy what a CREATE made, re-create what a DELETE removed."""
        with self._workspace(change_request) as workspace:
            if workspace.plan(destroy=change_request.action is ChangeAction.CREATE):
                workspace.apply()

    @contextmanager
    def _workspace(self, change_request: ChangeRequest) -> Iterator[_Workspace]:
        directory = Path(
            tempfile.mkdtemp(prefix=f"netops-{change_request.id}-", dir=self._work_dir)
        )  # mode 0700: other users cannot read the plan or the variables
        try:
            write_workspace(directory, change_request, self._settings)
            workspace = _Workspace(directory, self._run)
            workspace.init()
            yield workspace
        finally:
            shutil.rmtree(directory, ignore_errors=True)
