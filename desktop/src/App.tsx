import { createEffect, createSignal, onCleanup, onMount, Show } from "solid-js";
import {
  cancelChat,
  checkBackend,
  getProviderStatus,
  getSettings,
  listConversations,
  loadMessages,
  sendChat,
  subscribeToDesktopEvents,
  type ChatMessage,
  type Conversation,
  type DesktopSettings,
} from "./desktopApi";
import {
  providerReadiness,
  type DesktopEvent,
  type ProviderStatus,
} from "./desktopProtocol";
import ConversationSidebar from "./components/ConversationSidebar";
import MessageTimeline from "./components/MessageTimeline";
import "./App.css";

type EngineStatus = "checking" | "ready" | "offline";
type ActiveExecution = { id: string; cancelRequested: boolean };

function errorText(error: unknown): string {
  if (typeof error === "string" && error.trim()) return error;
  if (error instanceof Error && error.message.trim()) return error.message;
  return "The request could not be completed.";
}

function wait(milliseconds: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

function App() {
  const [engineStatus, setEngineStatus] = createSignal<EngineStatus>("checking");
  const [providerStatus, setProviderStatus] = createSignal<ProviderStatus>();
  const [settings, setSettings] = createSignal<DesktopSettings>();
  const [conversations, setConversations] = createSignal<Conversation[]>([]);
  const [activeConversationId, setActiveConversationId] = createSignal<string>();
  const [messages, setMessages] = createSignal<ChatMessage[]>([]);
  const [draft, setDraft] = createSignal("");
  const [execution, setExecution] = createSignal<ActiveExecution>();
  const [activity, setActivity] = createSignal("");
  const [error, setError] = createSignal("");
  const [mobileHistoryOpen, setMobileHistoryOpen] = createSignal(
    typeof window === "undefined" || window.innerWidth > 700,
  );
  let disposed = false;
  let initializationInProgress = false;
  let unlisten: (() => void) | undefined;
  let conversationLoad = 0;
  let historyRail: HTMLElement | undefined;
  let historyToggle: HTMLButtonElement | undefined;
  let newConversationButton: HTMLButtonElement | undefined;
  let previousHistoryOpen = mobileHistoryOpen();

  const readiness = () => {
    const status = providerStatus();
    return status ? providerReadiness(status) : "configuration-missing";
  };
  const canChat = () => engineStatus() === "ready" && readiness() === "ready";
  const providerCheckFailed = () =>
    !providerStatus() && error().startsWith("Could not read model status:");
  const syncHistoryVisibility = () => setMobileHistoryOpen(window.innerWidth > 700);
  const handleMobileEscape = (event: KeyboardEvent) => {
    if (event.key === "Escape" && window.innerWidth <= 700 && mobileHistoryOpen()) {
      setMobileHistoryOpen(false);
    }
  };
  const closeMobileHistory = () => {
    if (window.innerWidth <= 700) setMobileHistoryOpen(false);
  };
  const currentConversation = () =>
    conversations().find((item) => item.id === activeConversationId());

  createEffect(() => {
    const isOpen = mobileHistoryOpen();
    if (window.innerWidth <= 700 && isOpen !== previousHistoryOpen) {
      queueMicrotask(() => {
        const target = isOpen
          ? newConversationButton?.disabled
            ? historyRail
            : newConversationButton
          : historyToggle;
        target?.focus();
      });
    }
    previousHistoryOpen = isOpen;
  });

  async function initialize(): Promise<void> {
    if (initializationInProgress || disposed) return;
    initializationInProgress = true;
    setEngineStatus("checking");
    setProviderStatus(undefined);
    setError("");

    try {
      let lastFailure: unknown;
      let backendReady = false;
      for (let attempt = 0; attempt < 5; attempt += 1) {
        try {
          await checkBackend();
          backendReady = true;
          break;
        } catch (failure) {
          lastFailure = failure;
          if (attempt < 4) await wait(250 * (attempt + 1));
        }
      }
      if (!backendReady) throw lastFailure ?? new Error("Backend readiness could not be confirmed.");
      if (disposed) return;

      setEngineStatus("ready");
      const [providerResult, settingsResult, conversationsResult] = await Promise.allSettled([
        getProviderStatus(),
        getSettings(),
        listConversations(),
      ]);
      if (disposed) return;

      if (providerResult.status === "fulfilled") {
        setProviderStatus(providerResult.value);
      } else {
        setError(`Could not read model status: ${errorText(providerResult.reason)}`);
      }
      if (settingsResult.status === "fulfilled") {
        setSettings(settingsResult.value);
      } else if (!error()) {
        setError(`Could not read ReActor settings: ${errorText(settingsResult.reason)}`);
      }
      if (conversationsResult.status === "fulfilled") {
        const items = conversationsResult.value;
        setConversations(items);
        const mostRecent = items[0];
        if (mostRecent) {
          const currentLoad = ++conversationLoad;
          setActiveConversationId(mostRecent.id);
          try {
            const loaded = await loadMessages(mostRecent.id);
            if (currentLoad === conversationLoad && !disposed) setMessages(loaded);
          } catch (failure) {
            if (currentLoad === conversationLoad && !disposed) {
              setError(`Could not open this conversation: ${errorText(failure)}`);
            }
          }
        }
      } else if (!error()) {
        setError(`Could not load conversation history: ${errorText(conversationsResult.reason)}`);
      }
    } catch (failure) {
      if (!disposed) {
        setEngineStatus("offline");
        setError(`ReActor could not connect to its backend: ${errorText(failure)}`);
      }
    } finally {
      initializationInProgress = false;
    }
  }

  function handleBackendEvent(event: DesktopEvent): void {
    if (event.event === "system.error") {
      const message = event.payload.message;
      setEngineStatus("offline");
      setError(typeof message === "string" ? message : "The ReActor backend stopped.");
      return;
    }
    if (event.event === "system.ready" && engineStatus() !== "ready") {
      void initialize();
      return;
    }
    if (
      event.event === "chat.activity" &&
      event.payload.execution_id === execution()?.id &&
      typeof event.payload.label === "string"
    ) {
      setActivity(event.payload.label);
    }
  }

  onMount(() => {
    window.addEventListener("resize", syncHistoryVisibility);
    window.addEventListener("keydown", handleMobileEscape);
    void subscribeToDesktopEvents(handleBackendEvent)
      .then((stopListening) => {
        if (disposed) stopListening();
        else unlisten = stopListening;
      })
      .catch(() => {
        if (!disposed) setError("Live backend events are unavailable in this window.");
      });
    void initialize();
  });

  onCleanup(() => {
    disposed = true;
    window.removeEventListener("resize", syncHistoryVisibility);
    window.removeEventListener("keydown", handleMobileEscape);
    unlisten?.();
  });

  function startNewConversation(): void {
    conversationLoad += 1;
    setActiveConversationId(undefined);
    setMessages([]);
    setDraft("");
    setError("");
    setActivity("");
    closeMobileHistory();
  }

  async function openConversation(id: string): Promise<void> {
    const currentLoad = ++conversationLoad;
    setError("");
    setActiveConversationId(id);
    setMessages([]);
    try {
      const loaded = await loadMessages(id);
      if (currentLoad === conversationLoad && !disposed) setMessages(loaded);
    } catch (failure) {
      if (currentLoad === conversationLoad && !disposed) {
        setError(`Could not open this conversation: ${errorText(failure)}`);
      }
    }
  }

  async function recoverAfterFailure(
    text: string,
    previousIds: Set<string>,
    previousConversationIds: Set<string>,
  ): Promise<boolean> {
    let saved = false;
    try {
      const freshConversations = await listConversations();
      setConversations(freshConversations);
      let targetId = activeConversationId();
      if (!targetId) {
        targetId = freshConversations.find((item) => !previousConversationIds.has(item.id))?.id;
      }
      if (targetId) {
        const freshMessages = await loadMessages(targetId);
        setActiveConversationId(targetId);
        setMessages(freshMessages);
        saved = freshMessages.some(
          (message) =>
            !previousIds.has(message.id) && message.role === "user" && message.content === text,
        );
      }
    } catch {
      // Keep the original request available for a deliberate user retry.
    }
    if (!saved) setDraft(text);
    return saved;
  }

  async function submitMessage(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    const text = draft().trim();
    if (!text || !canChat() || execution()) return;

    const executionId = crypto.randomUUID();
    const previousMessageIds = new Set(messages().map((message) => message.id));
    const previousConversationIds = new Set(conversations().map((item) => item.id));
    setError("");
    setActivity("");
    setExecution({ id: executionId, cancelRequested: false });

    try {
      const result = await sendChat(text, executionId, activeConversationId());
      if (disposed) return;
      setDraft("");
      setActiveConversationId(result.conversation_id);
      const [conversationsResult, messagesResult] = await Promise.allSettled([
        listConversations(),
        loadMessages(result.conversation_id),
      ]);
      if (disposed) return;
      if (conversationsResult.status === "fulfilled") {
        setConversations(conversationsResult.value);
      } else {
        setError(`Reply completed, but history could not be refreshed: ${errorText(conversationsResult.reason)}`);
      }
      if (messagesResult.status === "fulfilled") {
        setMessages(messagesResult.value);
      } else if (!error()) {
        setError(`Reply completed, but messages could not be refreshed: ${errorText(messagesResult.reason)}`);
      }
    } catch (failure) {
      if (disposed) return;
      const promptSaved = await recoverAfterFailure(
        text,
        previousMessageIds,
        previousConversationIds,
      );
      if (!disposed) {
        if (promptSaved) setDraft("");
        const stopped = execution()?.cancelRequested;
        setError(
          stopped
            ? promptSaved
              ? "The response was stopped. The prompt remains in conversation history."
              : "The response stopped before saving the prompt. It remains in the composer."
            : `The response failed: ${errorText(failure)}`,
        );
      }
    } finally {
      if (!disposed) {
        setExecution(undefined);
        setActivity("");
      }
    }
  }

  async function stopResponse(): Promise<void> {
    const active = execution();
    if (!active || active.cancelRequested) return;
    setExecution({ ...active, cancelRequested: true });
    setActivity("Stopping the response");
    try {
      const accepted = await cancelChat(active.id);
      if (!accepted && !disposed) {
        setExecution((current) =>
          current?.id === active.id ? { ...current, cancelRequested: false } : current,
        );
        setActivity("");
        setError("This response had already finished and could not be stopped.");
      }
    } catch (failure) {
      if (!disposed) {
        setExecution((current) =>
          current?.id === active.id ? { ...current, cancelRequested: false } : current,
        );
        setActivity("");
        setError(`Could not stop the response: ${errorText(failure)}`);
      }
    }
  }

  const providerName = () => {
    const status = providerStatus();
    if (!status?.configured) return "No model configured";
    return status.model || status.default_model || "Model configured";
  };

  return (
    <div class="app-shell">
      <Show when={mobileHistoryOpen()}>
        <button
          class="history-scrim"
          type="button"
          aria-label="Close conversation history"
          onClick={() => setMobileHistoryOpen(false)}
        />
      </Show>
      <ConversationSidebar
        conversations={conversations()}
        selectedId={activeConversationId()}
        mobileOpen={mobileHistoryOpen()}
        disabled={Boolean(execution())}
        onRailRef={(element) => {
          historyRail = element;
        }}
        onNewButtonRef={(element) => {
          newConversationButton = element;
        }}
        onNew={startNewConversation}
        onSelect={(id) => void openConversation(id)}
        onClose={closeMobileHistory}
      />

      <main class="chat-workspace">
        <header class="workspace-header">
          <button
            ref={(element) => {
              historyToggle = element;
            }}
            class="history-toggle"
            type="button"
            aria-expanded={mobileHistoryOpen()}
            aria-controls="conversation-history"
            onClick={() => setMobileHistoryOpen(!mobileHistoryOpen())}
          >
            History
          </button>
          <div class="workspace-heading">
            <h1>Chat</h1>
            <p>{providerName()}</p>
          </div>
          <span
            class="engine-state"
            classList={{
              "engine-state-ready": engineStatus() === "ready",
              "engine-state-offline": engineStatus() === "offline",
            }}
          >
            <span class="status-pip" aria-hidden="true" />
            {engineStatus() === "checking"
              ? "Connecting"
              : engineStatus() === "ready"
                ? "Connected"
                : "Offline"}
          </span>
        </header>

        <Show when={error()}>
          <div class="error-banner" role="alert">
            <p>{error()}</p>
            <Show when={engineStatus() === "offline" || providerCheckFailed()}>
              <button type="button" onClick={() => void initialize()}>
                Check again
              </button>
            </Show>
          </div>
        </Show>

        <Show when={engineStatus() === "offline" || (engineStatus() === "ready" && !canChat())}>
          <section class="setup-notice" aria-labelledby="setup-title">
            <span class="notice-rule" aria-hidden="true" />
            <h2 id="setup-title">
              {engineStatus() === "offline"
                ? "The backend is not available."
                : providerCheckFailed()
                  ? "Model status is unavailable."
                : readiness() === "credential-missing"
                  ? "The configured model needs a credential."
                  : "Choose a model to begin."}
            </h2>
            <p>
              {engineStatus() === "offline"
                ? "Check the connection and try again. Saved conversations stay on this device."
                : providerCheckFailed()
                  ? "The backend is connected, but provider configuration could not be read. Your saved conversations remain available."
                : readiness() === "credential-missing"
                  ? "Provider credentials cannot be added in this build. No key is read from the UI or shown here."
                  : "No model profile is configured. Provider setup is not available in this build yet."}
            </p>
            <Show when={settings()?.config_path}>
              <p class="config-location">
                Configuration file <code dir="ltr">{settings()?.config_path}</code>
              </p>
            </Show>
          </section>
        </Show>

        <MessageTimeline
          messages={messages()}
          pending={Boolean(execution())}
          activity={execution()?.cancelRequested ? "Stopping the response" : activity()}
          conversationTitle={currentConversation()?.title || undefined}
        />

        <form class="composer" onSubmit={(event) => void submitMessage(event)}>
          <label for="message-draft">Message ReActor</label>
          <div class="composer-controls">
            <textarea
              id="message-draft"
              dir="auto"
              rows="2"
              maxlength="12000"
              value={draft()}
              onInput={(event) => setDraft(event.currentTarget.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }}
              aria-keyshortcuts="Enter"
              placeholder={
                canChat()
                  ? "Ask a question or describe what you need."
                  : "Configure a model before starting a new request."
              }
              disabled={!canChat() || Boolean(execution())}
            />
            <Show
              when={execution()}
              fallback={
                <button class="send-button" type="submit" disabled={!canChat() || !draft().trim()}>
                  Send
                </button>
              }
            >
              <button class="stop-button" type="button" onClick={() => void stopResponse()}>
                {execution()?.cancelRequested ? "Stopping…" : "Stop"}
              </button>
            </Show>
          </div>
          <p class="composer-note">
            {canChat()
              ? "Enter sends. Shift+Enter adds a line. Stop cancels the active request."
              : "Conversation history remains available while model setup is incomplete."}
          </p>
        </form>
      </main>
    </div>
  );
}

export default App;
