"""Typed error hierarchy.

Rules:

* A failure is never returned as a successful-looking string.
* Errors carry enough context to act on, but never carry credentials.
* ``ToolExecutionError`` is the boundary between ReActMCP and the agent
  runtime: the agent sees a failed tool call, not a normal result.
"""

from __future__ import annotations

from typing import Any


class ReActMCPError(Exception):
    """Base class for every error raised by ReActMCP."""

    code = "reactmcp_error"
    retryable = False

    def __init__(self, message: str, **context: Any) -> None:
        super().__init__(message)
        self.message = message
        self.context: dict[str, Any] = {k: v for k, v in context.items() if v is not None}

    def __str__(self) -> str:
        if not self.context:
            return self.message
        details = ", ".join(f"{key}={value!r}" for key, value in self.context.items())
        return f"{self.message} ({details})"


class ConfigurationError(ReActMCPError):
    """Configuration is missing, malformed, or internally inconsistent."""

    code = "configuration_error"


class MissingCredentialError(ConfigurationError):
    """A required API key or token is not present in the environment."""

    code = "missing_credential"


class ServerConfigurationError(ConfigurationError):
    """A single MCP server entry is invalid."""

    code = "server_configuration_error"


class MCPError(ReActMCPError):
    """Base class for MCP connectivity and protocol failures."""

    code = "mcp_error"


class MCPConnectionError(MCPError):
    """A server could not be started or the session could not be initialized."""

    code = "mcp_connection_error"
    retryable = True


class MCPDiscoveryError(MCPError):
    """Tool discovery failed for an otherwise connected server."""

    code = "mcp_discovery_error"
    retryable = True


class MCPToolError(MCPError):
    """The server returned ``is_error=True`` for a tool call.

    The message is safe to show to the model: it is the server-provided error
    text, sanitized and size-limited by the caller.
    """

    code = "mcp_tool_error"


class MCPProtocolError(MCPError):
    """The server returned a malformed or unexpected protocol response."""

    code = "mcp_protocol_error"


class ToolNotFoundError(ReActMCPError):
    """A requested tool is not registered or not available."""

    code = "tool_not_found"


class ToolArgumentError(ReActMCPError):
    """Tool arguments do not match the tool's declared JSON schema."""

    code = "tool_argument_error"


class ToolExecutionError(ReActMCPError):
    """A tool call was rejected or failed before reaching the MCP server."""

    code = "tool_execution_error"


class PermissionDeniedError(ToolExecutionError):
    """The permission policy denied the tool call."""

    code = "permission_denied"


class ApprovalRequiredError(ToolExecutionError):
    """The call needs human approval and no approving handler is configured."""

    code = "approval_required"


class LoopDetectedError(ToolExecutionError):
    """The same tool call was repeated too often."""

    code = "loop_detected"


class BudgetExceededError(ReActMCPError):
    """A deterministic budget limit would be exceeded."""

    code = "budget_exceeded"


class RetryExhaustedError(ReActMCPError):
    """A bounded retry policy gave up."""

    code = "retry_exhausted"


class ModelProviderError(ReActMCPError):
    """A model provider request failed."""

    code = "model_provider_error"
    retryable = True


class ModelAuthenticationError(ModelProviderError):
    """The model provider rejected the credentials."""

    code = "model_authentication_error"


class ModelQuotaError(ModelProviderError):
    """The account has no remaining quota or credit."""

    code = "model_quota_error"


class ModelRateLimitError(ModelProviderError):
    """The provider rate-limited the request (HTTP 429)."""

    code = "model_rate_limit_error"


class ModelUnavailableError(ModelProviderError):
    """The provider or model is temporarily unavailable."""

    code = "model_unavailable_error"


class DecisionError(ReActMCPError):
    """Base class for decision-layer failures."""

    code = "decision_error"


class DecisionProviderUnavailableError(DecisionError):
    """The configured decision provider could not be reached."""

    code = "decision_provider_unavailable"
    retryable = True


class DecisionTimeoutError(DecisionError):
    """The decision provider exceeded its latency budget."""

    code = "decision_timeout"
    retryable = True


class InvalidDecisionError(DecisionError):
    """A decision result is malformed or selects an unknown outcome."""

    code = "invalid_decision"


class DecisionPolicyError(DecisionError):
    """The decision policy refused to authorize an outcome."""

    code = "decision_policy_error"


class DecisionEscalationRequired(DecisionError):
    """A decision needs a human and none is available."""

    code = "decision_escalation_required"


class UntrustedContentError(ReActMCPError):
    """External content could not be safely represented."""

    code = "untrusted_content_error"


class SecurityError(ReActMCPError):
    """A security boundary rejected an operation."""

    code = "security_error"


class SSRFBlockedError(SecurityError):
    """An outbound URL points at a blocked destination."""

    code = "ssrf_blocked"


class TraceError(ReActMCPError):
    """Execution tracing failed."""

    code = "trace_error"
