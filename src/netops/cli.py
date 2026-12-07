"""Administration command line: `netops api-key create|list|revoke`.

A driving adapter like the API, wired by the composition root.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from netops.application.api_keys import ApiKeyService
from netops.application.errors import NotFoundError
from netops.application.identity import Role
from netops.domain.errors import InvalidValueError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="netops", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    api_key = commands.add_parser("api-key", help="manage personal API keys")
    actions = api_key.add_subparsers(dest="action", required=True)

    create = actions.add_parser("create", help="issue a key; the secret is printed once")
    create.add_argument("--owner", required=True, help="person the key belongs to")
    create.add_argument(
        "--role",
        dest="roles",
        action="append",
        required=True,
        choices=[r.value for r in Role],
        help="repeat for several roles",
    )
    actions.add_parser("list", help="list keys (never shows secrets)")
    revoke = actions.add_parser("revoke", help="revoke a key immediately")
    revoke.add_argument("key_id")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    service_factory: Callable[[], ApiKeyService] | None = None,
) -> int:
    args = _parser().parse_args(argv)
    if service_factory is None:
        from netops.bootstrap import build_api_key_service, connect

        def service_factory() -> ApiKeyService:
            return build_api_key_service(connect())

    service = service_factory()
    try:
        match args.action:
            case "create":
                issued = service.issue(args.owner, {Role(r) for r in args.roles})
                print(issued.plaintext)
                print(
                    f"API key {issued.record.key_id} created for {issued.record.owner} "
                    f"({', '.join(sorted(issued.record.roles))}). Store it now: "
                    "it cannot be shown again.",
                    file=sys.stderr,
                )
            case "list":
                print(f"{'KEY ID':<14}{'OWNER':<24}{'ROLES':<22}{'CREATED':<27}STATUS")
                for key in service.list_keys():
                    status = f"revoked {key.revoked_at:%Y-%m-%d}" if key.revoked_at else "active"
                    print(
                        f"{key.key_id:<14}{key.owner:<24}{','.join(sorted(key.roles)):<22}"
                        f"{key.created_at:%Y-%m-%d %H:%M:%S %Z}   {status}"
                    )
            case "revoke":
                service.revoke(args.key_id)
                print(f"API key {args.key_id} revoked", file=sys.stderr)
    except (InvalidValueError, NotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
