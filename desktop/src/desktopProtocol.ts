export interface DesktopEvent {
  protocol_version: 1;
  type: "event";
  event: string;
  id: string | null;
  payload: Record<string, unknown>;
  timestamp?: string;
}

export type ProviderReadiness =
  | "configuration-missing"
  | "credential-missing"
  | "ready";

export interface ProviderStatus {
  configured: boolean;
  reason?: string;
  default_model?: string;
  provider?: string;
  model?: string;
  api_key_env?: string | null;
  has_api_key?: boolean;
  streaming?: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function decodeDesktopEvent(value: unknown): DesktopEvent | null {
  if (!isRecord(value)) return null;
  if (value.type !== "event") return null;
  const isHostSystemError =
    value.protocol_version === undefined &&
    value.event === "system.error" &&
    value.id === undefined &&
    value.timestamp === undefined;
  if (value.protocol_version !== 1 && !isHostSystemError) return null;
  if (typeof value.event !== "string" || !/^[a-zA-Z0-9._:/-]{1,128}$/.test(value.event)) {
    return null;
  }
  const id = isHostSystemError ? null : value.id;
  if (id !== null && typeof id !== "string") return null;
  if (!isHostSystemError && typeof value.timestamp !== "string") return null;
  if (value.timestamp !== undefined && typeof value.timestamp !== "string") return null;
  if (typeof value.timestamp === "string" && value.timestamp.length > 128) return null;
  if (!isRecord(value.payload)) return null;
  if (isHostSystemError && typeof value.payload.message !== "string") return null;

  return {
    protocol_version: 1,
    type: "event",
    event: value.event,
    id,
    payload: value.payload,
    ...(typeof value.timestamp === "string" ? { timestamp: value.timestamp } : {}),
  };
}

export function providerReadiness(status: ProviderStatus): ProviderReadiness {
  if (!status.configured) return "configuration-missing";
  if (status.api_key_env && !status.has_api_key) return "credential-missing";
  return "ready";
}
