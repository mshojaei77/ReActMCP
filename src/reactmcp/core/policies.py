"""Permission policy engine.

Decisions are advisory; permissions are enforced here. A decision layer can
never widen what this engine allows. It may only be used by callers to add
further restrictions (for example, requiring approval for a high-risk call).
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase

from reactmcp.core.config import ExecutionConfig, PolicyConfig


def matches_tool(patterns: list[str] | tuple[str, ...], tool_id: str, tool_name: str) -> str | None:
    """Return the first matching pattern against ``server.tool`` or the bare tool name."""
    for pattern in patterns:
        if fnmatchcase(tool_id, pattern) or fnmatchcase(tool_name, pattern):
            return pattern
    return None


@dataclass(frozen=True)
class Authorization:
    allowed: bool
    requires_approval: bool
    reason: str
    rule: str

    def as_dict(self) -> dict[str, object]:
        return {
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "rule": self.rule,
        }


class PermissionEngine:
    def __init__(
        self,
        policy: PolicyConfig,
        *,
        execution: ExecutionConfig | None = None,
    ) -> None:
        self._policy = policy
        self._execution = execution or ExecutionConfig()

    def is_read_only(
        self, tool_id: str, tool_name: str, *, annotation_read_only: bool | None
    ) -> bool:
        if annotation_read_only:
            return True
        return matches_tool(self._policy.read_only_tools, tool_id, tool_name) is not None

    def authorize(
        self,
        tool_id: str,
        *,
        tool_name: str,
        read_only: bool = False,
        server_trusted: bool = True,
        estimated_cost_usd: float = 0.0,
    ) -> Authorization:
        policy = self._policy

        denied = matches_tool(policy.denied_tools, tool_id, tool_name)
        if denied is not None:
            return Authorization(False, False, f"tool denied by pattern {denied!r}", "denied_tools")

        if policy.allowed_tools is not None:
            allowed = matches_tool(policy.allowed_tools, tool_id, tool_name)
            if allowed is None:
                return Authorization(False, False, "tool is not in the allowlist", "allowed_tools")

        threshold = self._execution.approval_required_above_usd
        if threshold is not None and estimated_cost_usd > threshold:
            return Authorization(
                True,
                True,
                f"estimated cost ${estimated_cost_usd:.4f} exceeds approval "
                f"threshold ${threshold:.4f}",
                "approval_required_above_usd",
            )

        approval = matches_tool(policy.require_approval_for, tool_id, tool_name)
        if approval is not None:
            return Authorization(
                True, True, f"approval required by pattern {approval!r}", "require_approval_for"
            )

        if not server_trusted and not policy.trust_remote_servers:
            if read_only and policy.auto_approve_read_only:
                return Authorization(
                    True,
                    False,
                    "read-only call on an untrusted server is auto-approved",
                    "auto_approve_read_only",
                )
            return Authorization(
                True,
                True,
                "mutating call on an untrusted server requires approval",
                "untrusted_server",
            )

        return Authorization(True, False, "allowed", "default_allow")
