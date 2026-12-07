"""Runs the terraform binary: no shell, a filtered environment, a timeout, sorted errors."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from netops.application.errors import ProvisioningError


@dataclass(frozen=True, slots=True)
class Result:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], Path], Result]

# Terraform gets what it needs, not the worker's secrets (NETOPS_DB_PASSWORD...).
_PASSED = {
    "PATH",
    "HOME",
    "USER",
    "TMPDIR",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
}
_PASSED_PREFIXES = ("AWS_", "TF_")

_TRANSIENT = re.compile(
    r"RequestLimitExceeded|Throttling|TooManyRequests|Rate exceeded|RequestTimeout|"
    r"ServiceUnavailable|InternalError|InternalFailure|PriorRequestNotComplete|"
    r"Error acquiring the state lock|connection reset|connection refused|i/o timeout|"
    r"TLS handshake timeout|context deadline exceeded",
    re.IGNORECASE,
)
_CREDENTIALS = re.compile(
    r"ExpiredToken|InvalidClientTokenId|no valid credential sources|UnrecognizedClientException",
    re.IGNORECASE,
)


def environment(
    base: dict[str, str] | None = None, *, plugin_cache: Path | None = None
) -> dict[str, str]:
    source = os.environ if base is None else base
    env = {k: v for k, v in source.items() if k in _PASSED or k.startswith(_PASSED_PREFIXES)}
    env |= {"TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "CHECKPOINT_DISABLE": "1"}
    if plugin_cache is not None:
        env.setdefault("TF_PLUGIN_CACHE_DIR", str(plugin_cache))
    return env


def subprocess_runner(binary: str, *, timeout_seconds: float, env: dict[str, str]) -> Runner:
    def run(args: Sequence[str], cwd: Path) -> Result:
        try:
            done = subprocess.run(  # noqa: S603 - fixed binary, list arguments, no shell
                [binary, *args],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProvisioningError(
                f"terraform {args[0]} timed out after {timeout_seconds:.0f} s", transient=True
            ) from exc
        except FileNotFoundError as exc:
            raise ProvisioningError(f"terraform binary not found: {binary}") from exc
        return Result(done.returncode, done.stdout, done.stderr)

    return run


def failure(command: str, result: Result) -> ProvisioningError:
    """A ProvisioningError worth retrying or not, with Terraform's own explanation."""
    output = result.stderr or result.stdout
    start = output.find("Error:")
    message = " ".join((output[start:] if start >= 0 else output).split())[:500]
    if _CREDENTIALS.search(output):
        return ProvisioningError(
            f"terraform {command}: AWS credentials were refused ({message}); refresh them and "
            "restart the worker"
        )
    return ProvisioningError(
        f"terraform {command} failed: {message}", transient=bool(_TRANSIENT.search(output))
    )
