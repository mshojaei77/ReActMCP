import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { decodeDesktopEvent, type DesktopEvent, type ProviderStatus } from "./desktopProtocol";

export interface Conversation {
  id: string;
  title: string | null;
  updated_at: string;
  message_count: number;
  last_message: string | null;
}

export interface ChatMessage {
  id: string;
  conversation_id: string;
  role: "user" | "assistant";
  content: string;
  created_at: string;
}

export interface ChatResult {
  execution_id: string;
  conversation_id: string;
  reply: string;
  user_message_id: string;
  assistant_message_id: string;
  elapsed_ms: number;
}

export interface DesktopSettings {
  config_path: string | null;
  data_dir: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function record(value: unknown, label: string): Record<string, unknown> {
  if (!isRecord(value)) throw new Error(`The backend returned an invalid ${label}.`);
  return value;
}

function requiredString(
  value: Record<string, unknown>,
  field: string,
  label: string,
): string {
  const fieldValue = value[field];
  if (typeof fieldValue !== "string") {
    throw new Error(`The backend returned an invalid ${label}.`);
  }
  return fieldValue;
}

async function rpc<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  return invoke<T>("rpc", { method, params });
}

export async function subscribeToDesktopEvents(
  handler: (event: DesktopEvent) => void,
): Promise<UnlistenFn> {
  return listen<unknown>("reactor://event", ({ payload }) => {
    const event = decodeDesktopEvent(payload);
    if (event) handler(event);
  });
}

export async function checkBackend(): Promise<void> {
  const hello = record(await rpc<unknown>("system.hello"), "handshake");
  if (hello.protocol_version !== 1) {
    throw new Error("The ReActor backend uses an incompatible protocol.");
  }
  const health = record(await rpc<unknown>("system.health"), "health status");
  if (health.ok !== true || health.protocol_version !== 1) {
    throw new Error("The ReActor backend did not report readiness.");
  }
}

export async function getProviderStatus(): Promise<ProviderStatus> {
  const value = record(await rpc<unknown>("provider.status"), "provider status");
  if (typeof value.configured !== "boolean") {
    throw new Error("The backend returned an invalid provider status.");
  }
  const status: ProviderStatus = { configured: value.configured };
  for (const field of ["reason", "default_model", "provider", "model"] as const) {
    const fieldValue = value[field];
    if (fieldValue !== undefined && typeof fieldValue !== "string") {
      throw new Error("The backend returned an invalid provider status.");
    }
    if (typeof fieldValue === "string") status[field] = fieldValue;
  }
  if (
    value.api_key_env !== undefined &&
    value.api_key_env !== null &&
    typeof value.api_key_env !== "string"
  ) {
    throw new Error("The backend returned an invalid provider status.");
  }
  if (value.api_key_env === null || typeof value.api_key_env === "string") {
    status.api_key_env = value.api_key_env;
  }
  if (value.has_api_key !== undefined) {
    if (typeof value.has_api_key !== "boolean") {
      throw new Error("The backend returned an invalid provider status.");
    }
    status.has_api_key = value.has_api_key;
  }
  if (value.streaming !== undefined) {
    if (typeof value.streaming !== "boolean") {
      throw new Error("The backend returned an invalid provider status.");
    }
    status.streaming = value.streaming;
  }
  return status;
}

export async function getSettings(): Promise<DesktopSettings> {
  const value = record(await rpc<unknown>("settings.get"), "settings");
  if (
    (value.config_path !== null && typeof value.config_path !== "string") ||
    typeof value.data_dir !== "string"
  ) {
    throw new Error("The backend returned invalid settings.");
  }
  return {
    config_path: value.config_path,
    data_dir: value.data_dir,
  };
}

export async function listConversations(): Promise<Conversation[]> {
  const result = record(await rpc<unknown>("chat.conversations.list", { limit: 50 }), "history");
  if (!Array.isArray(result.conversations)) {
    throw new Error("The backend returned invalid conversation history.");
  }
  return result.conversations.map((item) => {
    const value = record(item, "conversation");
    const title = value.title;
    const lastMessage = value.last_message;
    if (
      typeof value.id !== "string" ||
      typeof value.updated_at !== "string" ||
      typeof value.message_count !== "number" ||
      !Number.isInteger(value.message_count) ||
      (title !== null && typeof title !== "string") ||
      (lastMessage !== null && typeof lastMessage !== "string")
    ) {
      throw new Error("The backend returned invalid conversation history.");
    }
    return {
      id: value.id,
      title,
      updated_at: value.updated_at,
      message_count: value.message_count,
      last_message: lastMessage,
    };
  });
}

export async function loadMessages(conversationId: string): Promise<ChatMessage[]> {
  const result = record(
    await rpc<unknown>("chat.history", { conversation_id: conversationId, limit: 200 }),
    "conversation messages",
  );
  if (!Array.isArray(result.messages)) {
    throw new Error("The backend returned invalid conversation messages.");
  }
  return result.messages.map((item) => {
    const value = record(item, "message");
    if (
      typeof value.id !== "string" ||
      typeof value.conversation_id !== "string" ||
      (value.role !== "user" && value.role !== "assistant") ||
      typeof value.content !== "string" ||
      typeof value.created_at !== "string"
    ) {
      throw new Error("The backend returned invalid conversation messages.");
    }
    return {
      id: value.id,
      conversation_id: value.conversation_id,
      role: value.role,
      content: value.content,
      created_at: value.created_at,
    };
  });
}

export async function sendChat(
  text: string,
  executionId: string,
  conversationId?: string,
): Promise<ChatResult> {
  const params: Record<string, unknown> = {
    text,
    execution_id: executionId,
    include_memory: true,
  };
  if (conversationId) params.conversation_id = conversationId;
  const value = record(await rpc<unknown>("chat.send", params), "chat response");
  const elapsedMs = value.elapsed_ms;
  if (typeof elapsedMs !== "number" || !Number.isFinite(elapsedMs)) {
    throw new Error("The backend returned an invalid chat response.");
  }
  return {
    execution_id: requiredString(value, "execution_id", "chat response"),
    conversation_id: requiredString(value, "conversation_id", "chat response"),
    reply: requiredString(value, "reply", "chat response"),
    user_message_id: requiredString(value, "user_message_id", "chat response"),
    assistant_message_id: requiredString(value, "assistant_message_id", "chat response"),
    elapsed_ms: elapsedMs,
  };
}

export async function cancelChat(executionId: string): Promise<boolean> {
  const value = record(
    await rpc<unknown>("chat.cancel", { execution_id: executionId }),
    "cancellation response",
  );
  if (typeof value.cancelled !== "boolean") {
    throw new Error("The backend returned an invalid cancellation response.");
  }
  return value.cancelled;
}
