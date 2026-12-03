"""Human-confirmed CLI for signed, test-only remediation dry runs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .action_safety import (ActionRejected, approval_binding, execute_dry_run, issue_approval,
    load_or_create_key, record_cli_arguments_rejected, revoke_approval,
    record_approval_issue_rejected, record_approval_revoke_rejected,
    record_identity_resolution_rejected)
from .identity import LocalTestActorResolver, resolve_principal


ROOT = Path(__file__).resolve().parents[1]
KEY_PATH = ROOT / "var" / "action-approval.key"
APPROVAL_DIR = ROOT / "var" / "action-approvals"
AUDIT_PATH = ROOT / "var" / "action-audit.jsonl"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or simulate local test-only action approvals")
    commands = parser.add_subparsers(dest="command", required=True)
    approve = commands.add_parser("approve", help="create a signed, expiring human approval")
    approve.add_argument("--case-id", required=True)
    approve.add_argument("--action", choices=("restart_service", "rollback_release"), required=True)
    approve.add_argument("--target", choices=("gateway", "orders", "inventory", "payment"), required=True)
    approve.add_argument("--environment", choices=("test", "production"), required=True)
    approve.add_argument("--identity-mode", choices=("local-test",))
    approve.add_argument("--actor-id")
    approve.add_argument("--ttl-seconds", type=int, default=120)
    approve.add_argument("--investigation-report", type=Path, required=True)
    dry_run = commands.add_parser("dry-run", help="consume an approval in the local simulator")
    dry_run.add_argument("--approval-file", type=Path, required=True)
    dry_run.add_argument("--investigation-report", type=Path, required=True)
    dry_run.add_argument("--environment", choices=("test", "production"), required=True)
    dry_run.add_argument("--dry-run", action="store_true", required=True)
    dry_run.add_argument("--identity-mode", choices=("local-test",))
    dry_run.add_argument("--actor-id")
    revoke = commands.add_parser("revoke", help="revoke an unused signed approval")
    revoke.add_argument("--approval-file", type=Path, required=True)
    revoke.add_argument("--identity-mode", choices=("local-test",))
    revoke.add_argument("--actor-id")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        if exc.code != 0:
            known = {"approve", "dry-run", "revoke"}
            if not raw_argv:
                command, reason = "missing", "missing_root_command"
            elif raw_argv[0] not in known:
                command, reason = "unknown", "unknown_root_command"
            else:
                command, reason = raw_argv[0], "cli_arguments_invalid"
            record_cli_arguments_rejected(command, ledger_path=AUDIT_PATH, reason=reason)
        raise
    try:
        resolver = LocalTestActorResolver() if args.identity_mode == "local-test" else None
        try:
            principal = resolve_principal(resolver, args.actor_id)
        except ValueError as exc:
            reason = str(exc)
            if reason in {"actor_resolver_unconfigured", "actor_identity_required",
                          "actor_identity_unverified"}:
                record_identity_resolution_rejected(args.command, ledger_path=AUDIT_PATH,
                    reason=reason)
            raise
        key = load_or_create_key(KEY_PATH)
        if args.command == "revoke":
            approval: Any = json.loads(args.approval_file.read_text(encoding="utf-8"))
            if not isinstance(approval, dict):
                raise ActionRejected("approval_payload_invalid")
            try:
                confirmation = input(f"Type REVOKE {approval.get('approval_id', '')} to revoke this approval: ").strip()
            except EOFError:
                record_approval_revoke_rejected(approval, ledger_path=AUDIT_PATH,
                    reason="human_revocation_confirmation_mismatch")
                raise ActionRejected("human_revocation_confirmation_mismatch") from None
            if confirmation != f"REVOKE {approval.get('approval_id', '')}":
                raise ActionRejected("human_revocation_confirmation_mismatch")
            result = revoke_approval(approval, key=key, ledger_path=AUDIT_PATH, principal=principal)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "approve":
            investigation_report = json.loads(args.investigation_report.read_text(encoding="utf-8"))
            binding = approval_binding(investigation_report, action=args.action,
                target=args.target, environment=args.environment)
            if binding["case_id"] != args.case_id:
                raise ActionRejected("investigation_case_mismatch")
            try:
                confirmation = input(f"Type APPROVE {args.case_id} to create a test-only dry-run token: ").strip()
            except EOFError:
                record_approval_issue_rejected(ledger_path=AUDIT_PATH, case_id=args.case_id,
                    action=args.action, target=args.target, environment=args.environment,
                    reason="human_confirmation_mismatch")
                raise ActionRejected("human_confirmation_mismatch") from None
            if confirmation != f"APPROVE {args.case_id}":
                raise ActionRejected("human_confirmation_mismatch")
            approval = issue_approval(case_id=args.case_id, action=args.action, target=args.target,
                environment=args.environment, principal=principal,
                investigation_run_id=binding["investigation_run_id"],
                evidence_sha256=binding["evidence_sha256"],
                recommendation_sha256=binding["recommendation_sha256"],
                key=key, ttl_seconds=args.ttl_seconds)
            APPROVAL_DIR.mkdir(parents=True, exist_ok=True)
            path = APPROVAL_DIR / f"{approval['approval_id']}.json"
            path.write_text(json.dumps(approval, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"approval_id": approval["approval_id"], "expires_at": approval["expires_at"],
                "approval_file": str(path), "external_system_calls": 0}, ensure_ascii=False))
            return 0
        approval: dict[str, Any] = json.loads(args.approval_file.read_text(encoding="utf-8"))
        investigation_report = json.loads(args.investigation_report.read_text(encoding="utf-8"))
        result = execute_dry_run(approval, key=key, environment=args.environment,
            ledger_path=AUDIT_PATH, investigation_report=investigation_report, principal=principal)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ActionRejected, OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "rejected", "reason": str(exc), "external_system_calls": 0}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
