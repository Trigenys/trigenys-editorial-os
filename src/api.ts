import { DEFAULT_LOCALE, translate, type Locale } from "./i18n";

/** Error raised for non-2xx API answers; keeps the HTTP status so callers can map it to guidance. */
export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export async function readJson<T>(response: Response, locale: Locale = DEFAULT_LOCALE): Promise<T> {
  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.includes("application/json")) {
    throw new ApiError(
      response.ok
        ? translate(locale, "The server returned an unexpected response.")
        : `${translate(locale, "Request failed with HTTP")} ${response.status}.`,
      response.status,
    );
  }

  const payload = (await response.json()) as T | { detail?: string };
  if (!response.ok) {
    const detail =
      typeof payload === "object" &&
      payload !== null &&
      "detail" in payload &&
      typeof payload.detail === "string"
        ? payload.detail
        : `${translate(locale, "Request failed with HTTP")} ${response.status}`;
    throw new ApiError(detail, response.status);
  }
  return payload as T;
}

export type ChannelKind = "linkedin" | "facebook" | "instagram" | "x";

export type VerticalPack = {
  key: string;
  version: string;
  display_name: string;
  audience: string;
  locales: string[];
  default_locale: string;
  formats: string[];
  default_format: string;
  voice: { tone: string[]; [field: string]: unknown };
  distribution: { channels: ChannelKind[] };
  // Fields the wizard does not edit travel back unchanged.
  [field: string]: unknown;
};

export type ProposedSource = {
  url: string;
  title: string | null;
  kind: "RSS" | "ATOM";
  accepted: boolean;
};

export type SiteProfileSuggestion = {
  final_url: string;
  pack: VerticalPack;
  theme_color: string | null;
  proposed_sources: ProposedSource[];
  warnings: string[];
};

export type ModelReadiness = {
  mode: "disabled" | "fake" | "litellm";
  model: string | null;
  provider_key_present: boolean;
  budget_per_run_usd: string | null;
  status: "READY" | "NOT_CONFIGURED";
};

export type IntegrationInfo = {
  id: string;
  channel: string;
  kind: ChannelKind | null;
  name: string;
  disabled: boolean;
};

export type DistributionStatus = "READY" | "DISABLED" | "NOT_CONFIGURED" | "UNREACHABLE";

export type DistributionReadiness = {
  provider: "postiz";
  enabled: boolean;
  configured: boolean;
  status: DistributionStatus;
  integrations: IntegrationInfo[];
};

export type SetupReadiness = {
  model: ModelReadiness;
  distribution: DistributionReadiness;
  gate_policy: { required: string[]; locked: boolean; publish_gate_mandatory: boolean };
  supported_channels: ChannelKind[];
};

export type VerticalPackView = {
  key: string;
  version: string;
  status: "DRAFT" | "ACTIVE" | "RETIRED";
  origin: "builtin" | "operator";
  pack: VerticalPack;
  pack_sha256: string;
  proposed_sources: ProposedSource[];
  channel_bindings: Partial<Record<ChannelKind, string>>;
  activated_at: string | null;
  source_ids: Record<string, string>;
};

const JSON_HEADERS = { "Content-Type": "application/json" };

export async function getSetupReadiness(locale: Locale): Promise<SetupReadiness> {
  return readJson<SetupReadiness>(await fetch("/api/operator/setup/readiness"), locale);
}

export async function getChannels(locale: Locale): Promise<DistributionReadiness> {
  return readJson<DistributionReadiness>(await fetch("/api/operator/setup/channels"), locale);
}

export async function analyzeSite(url: string, locale: Locale): Promise<SiteProfileSuggestion> {
  return readJson<SiteProfileSuggestion>(
    await fetch("/api/operator/setup/site-analysis", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ url }),
    }),
    locale,
  );
}

export async function putVerticalPack(
  body: {
    pack: VerticalPack;
    proposed_sources: ProposedSource[];
    channel_bindings: Partial<Record<ChannelKind, string>>;
    actor_id?: string;
  },
  locale: Locale,
): Promise<VerticalPackView> {
  const path = `/api/operator/vertical-packs/${encodeURIComponent(body.pack.key)}/versions/${encodeURIComponent(body.pack.version)}`;
  return readJson<VerticalPackView>(
    await fetch(path, { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(body) }),
    locale,
  );
}

export async function activateVerticalPack(
  key: string,
  version: string,
  expectedSha256: string,
  actorId: string | undefined,
  locale: Locale,
): Promise<VerticalPackView> {
  const path = `/api/operator/vertical-packs/${encodeURIComponent(key)}/versions/${encodeURIComponent(version)}/activate`;
  return readJson<VerticalPackView>(
    await fetch(path, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ expected_sha256: expectedSha256, actor_id: actorId }),
    }),
    locale,
  );
}
