export interface SessionIdentity {
  name?: string;
  email?: string;
}

export interface SessionError {
  code: string;
  message: string;
  retryable: boolean;
  status?: number;
  requestId?: string;
  param?: string;
  responseShape?: string;
}

/** Safe to send to a renderer. Credentials never form part of this type. */
export interface SessionState {
  status: "disconnected" | "connecting" | "connected" | "reauth_required";
  sharing: boolean;
  profileId?: string;
  profileLabel?: string;
  identity?: SessionIdentity;
  error?: SessionError;
}

export interface LoginProfile {
  id: string;
  label: string;
  status: SessionState["status"];
  sharing: boolean;
  identity?: SessionIdentity;
  /** A pre-migration localhost registration cannot change its registered callback host. */
  requiresNewRegistration?: boolean;
  /** Registration returned a client ID but identity validation has not completed yet. */
  pending?: boolean;
}

export interface ChatGPTModel {
  slug: string;
  displayName: string;
  contextWindow?: number;
  maxOutputTokens?: number;
  reasoningEfforts?: string[];
  defaultReasoningEffort?: string;
}

/** Implement in the trusted local process with an OS-backed secret store. Never use plaintext or a hardcoded key. */
export interface CredentialEncryption {
  /** Stable format identifier. Keep this unchanged while existing files use this provider. */
  id: string;
  isAvailable(): boolean | Promise<boolean>;
  encrypt(plaintext: string): Uint8Array | Promise<Uint8Array>;
  decrypt(ciphertext: Uint8Array): string | Promise<string>;
}

export interface ChatGPTConfig {
  /** The same human-readable app name on every installation. */
  appName: string;
  /** Stable filesystem identifier, separate from the issued OAuth client ID. */
  appId: string;
  /** Port of the IPv4 loopback callback, or 0 to select an available port. */
  redirectPort: number;
  storageDir?: string;
  /** Required; credentials are never persisted without this provider. */
  credentialEncryption: CredentialEncryption;
  openBrowser?: (url: string) => Promise<void> | void;
  /**
   * Include the persisted host ID in authorization requests. Defaults to false.
   * Enable only when the authorization provider supports ext_agent_host_id.
   */
  sendHostId?: boolean;
}

export type ResponseInputMessage = {
  role: "user";
  content: [{ type: "input_text"; text: string }, { type: "input_audio"; audio_url: string }];
} | {
  role: "user" | "assistant" | "developer";
  content: string;
} | {
  role: "user";
  content: [{ type: "input_text"; text: string },
    { type: "input_image"; image_url: string; detail: "auto" },
    ...{ type: "input_image"; image_url: string; detail: "auto" }[]];
};

// Haven modification 2026-11-16: passive quota evidence, not an entitlement decision.
export interface GptQuotaWindow {
  used_percent: number;
  window_minutes: number | null;
  resets_at: number | null;
}

export interface GptQuotaSnapshot {
  source: "response_headers" | "stream_event";
  observed_at: string;
  limit_id: string;
  scope: "unverified";
  primary: GptQuotaWindow | null;
  secondary: GptQuotaWindow | null;
}

export interface GptQuotaEvidence {
  status: "observed" | "unavailable";
  snapshots: GptQuotaSnapshot[];
}

// Passive response metadata only; never sent as a model request option.
export interface GptCacheEvidence {
  version: 1;
  response_model: string | null;
  service_tier: string | null;
  cache_write_tokens: number | null;
  diagnostics: {
    type: 'cache_hit' | 'cache_miss' | 'comparison_response_not_found' | 'unavailable';
    reason: string | null;
    comparison_reusable_tokens: number | null;
    cache_missed_tokens: number | null;
  } | null;
}

export interface StreamResponseOptions {
  model: string;
  input: string | (ResponseInputMessage | import("openai").OpenAI.Responses.ResponseInputItem)[];
  instructions?: string;
  reasoning?: { summary?: "auto"; effort?: Exclude<import("openai").OpenAI.ReasoningEffort, null> };
  tools?: import("openai").OpenAI.Responses.Tool[];
  tool_choice?: "none";
  include?: ["reasoning.encrypted_content"];
  expectedProfileId?: string;
  signal?: AbortSignal;
  onThinking?: (delta: string) => void;
  onDelta?: (delta: string) => void;
  // Haven audit: awaited before model send; private-pipe acknowledgement is durable.
  expectedRequestHash?: string;
  onRequest?: (value: { body_hash: string; connection_id?: string; transportEvidence?: { version: 1; mode: "websocket_full"; wire_hash: string; socket_id: string } }) => Promise<void>;
  // Haven-only in-process adapter. Never deserialized from an external request.
  responseTransport?: (accessToken: string, options: StreamResponseOptions, signal: AbortSignal) => Promise<{ text: string }>;
  onReceipt?: (value: { requestId?: string }) => void;
  onToolContinuation?: (items: unknown[]) => void;
  // Haven modification 2026-11-15: terminal metadata, never credentials or raw responses.
  onCompleted?: (metadata: { responseId?: string; requestId?: string; usage: Record<string, number> | null; quotaEvidence: GptQuotaEvidence; cacheEvidence: GptCacheEvidence }) => void;
}

export interface SignInOptions {
  signal?: AbortSignal;
  /** Register another account instead of reauthorizing the selected profile. */
  newProfile?: boolean;
  profileId?: string;
  label?: string;
  /** Only set after an explicit user choice to enable or reconnect token sharing. */
  reconsent?: boolean;
}

export interface ChatGPTClient {
  signIn(options?: SignInOptions): Promise<SessionState>;
  cancelSignIn(): void;
  getSession(): Promise<SessionState>;
  listProfiles(): Promise<LoginProfile[]>;
  selectProfile(id: string): Promise<SessionState>;
  listModels(options?: { signal?: AbortSignal }): Promise<ChatGPTModel[]>;
  subscribe(listener: (session: SessionState) => void): () => void;
  /** Sign out of the selected profile. Its registration and identity remain saved. */
  disconnect(): Promise<void>;
  streamResponse(options: StreamResponseOptions): Promise<{ text: string }>;
}

export interface StoredCredentials {
  accessToken: string;
  refreshToken?: string;
  expiresAt: number;
  earliestRefreshAt?: string | number;
}

/** A received rotation is encrypted at rest and cannot be used before identity verification. */
export interface PendingRefresh {
  credentials: StoredCredentials;
  scopes: string[];
  idToken: string;
  /** Trusted local receipt time; retries validate the ID token as received, not after an outage. */
  receivedAt: number;
}

/** Internal persistence types. Never expose these through IPC or logs. */
export interface StoredConnection {
  version: 1;
  clientId: string;
  status: "connected" | "disconnected" | "reauth_required";
  scopes: string[];
  savedAt: string;
  subject?: string;
  identity?: SessionIdentity;
  profileIdToken?: string;
  credentials?: StoredCredentials;
  pendingRefresh?: PendingRefresh;
}

export interface StoredProfile extends StoredConnection {
  id: string;
  label: string;
  requiresNewRegistration?: boolean;
}

export interface PendingRegistration {
  id: string;
  label: string;
  clientId: string;
  savedAt: string;
}

export interface StoredState {
  version: 2;
  activeProfileId?: string;
  profiles: StoredProfile[];
  pendingRegistrations: PendingRegistration[];
}
