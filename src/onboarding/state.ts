import type { ChannelKind, ProposedSource, SiteProfileSuggestion, VerticalPack } from "../api";
import type { TranslationKey } from "../i18n";

export const STEP_COUNT = 5;
export const KEY_PATTERN = /^[a-z0-9][a-z0-9._-]*$/;

export const CHANNEL_OPTIONS: { kind: ChannelKind; label: string; glyph: string; limit: number | null }[] = [
  { kind: "linkedin", label: "LinkedIn", glyph: "in", limit: 3000 },
  { kind: "facebook", label: "Facebook", glyph: "f", limit: null },
  { kind: "instagram", label: "Instagram", glyph: "ig", limit: 2200 },
  { kind: "x", label: "X", glyph: "X", limit: 280 },
];

export const LOCALE_OPTIONS: { code: string; label: string }[] = [
  { code: "fr", label: "Français" },
  { code: "en", label: "English" },
  { code: "es", label: "Español" },
  { code: "de", label: "Deutsch" },
];

export const DEFAULT_FORMATS = ["article", "social_post"];

export type AnalysisPhase = "idle" | "scanning" | "done" | "error";

export type WizardState = {
  step: number;
  channels: ChannelKind[];
  locales: string[];
  url: string;
  phase: AnalysisPhase;
  analysisId: number;
  errorKey: TranslationKey | null;
  profileReady: boolean;
  base: VerticalPack | null;
  themeColor: string | null;
  warnings: string[];
  key: string;
  keyTouched: boolean;
  displayName: string;
  audience: string;
  tone: string[];
  formats: string[];
  sources: ProposedSource[];
  bindings: Partial<Record<ChannelKind, string>>;
};

export const initialState: WizardState = {
  step: 1,
  channels: [],
  locales: ["fr"],
  url: "",
  phase: "idle",
  analysisId: 0,
  errorKey: null,
  profileReady: false,
  base: null,
  themeColor: null,
  warnings: [],
  key: "",
  keyTouched: false,
  displayName: "",
  audience: "",
  tone: [],
  formats: DEFAULT_FORMATS,
  sources: [],
  bindings: {},
};

export type Action =
  | { type: "step"; step: number }
  | { type: "toggleChannel"; kind: ChannelKind }
  | { type: "toggleLocale"; code: string }
  | { type: "url"; url: string }
  | { type: "scanStart" }
  | { type: "scanDone"; suggestion: SiteProfileSuggestion }
  | { type: "scanFail"; errorKey: TranslationKey }
  | { type: "manual" }
  | { type: "field"; field: "displayName" | "audience" | "key"; value: string }
  | { type: "tone"; value: string[] }
  | { type: "formats"; value: string[] }
  | { type: "toggleSource"; url: string }
  | { type: "bind"; kind: ChannelKind; id: string | null };

export function slugify(value: string): string {
  return value
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 80);
}

export function reducer(state: WizardState, action: Action): WizardState {
  switch (action.type) {
    case "step":
      return { ...state, step: Math.min(STEP_COUNT, Math.max(1, action.step)) };
    case "toggleChannel": {
      const channels = state.channels.includes(action.kind)
        ? state.channels.filter((kind) => kind !== action.kind)
        : CHANNEL_OPTIONS.map((option) => option.kind).filter(
            (kind) => kind === action.kind || state.channels.includes(kind),
          );
      const bindings = { ...state.bindings };
      for (const kind of Object.keys(bindings) as ChannelKind[]) {
        if (!channels.includes(kind)) delete bindings[kind];
      }
      return { ...state, channels, bindings };
    }
    case "toggleLocale": {
      const has = state.locales.includes(action.code);
      if (has && state.locales.length === 1) return state;
      const locales = has
        ? state.locales.filter((code) => code !== action.code)
        : LOCALE_OPTIONS.map((option) => option.code).filter(
            (code) => code === action.code || state.locales.includes(code),
          );
      return { ...state, locales };
    }
    case "url":
      return { ...state, url: action.url };
    case "scanStart":
      return { ...state, phase: "scanning", analysisId: state.analysisId + 1, errorKey: null };
    case "scanDone": {
      const { pack, theme_color, proposed_sources, warnings } = action.suggestion;
      return {
        ...state,
        phase: "done",
        errorKey: null,
        profileReady: true,
        base: pack,
        themeColor: theme_color,
        warnings,
        key: pack.key,
        keyTouched: true,
        displayName: pack.display_name,
        audience: pack.audience,
        tone: pack.voice?.tone ?? [],
        formats: pack.formats.length ? pack.formats : DEFAULT_FORMATS,
        sources: proposed_sources,
      };
    }
    case "scanFail":
      return { ...state, phase: "error", errorKey: action.errorKey };
    case "manual":
      return { ...state, phase: "done", errorKey: null, profileReady: true, base: null, warnings: [] };
    case "field": {
      if (action.field === "key") return { ...state, key: action.value, keyTouched: true };
      const next = { ...state, [action.field]: action.value };
      if (action.field === "displayName" && !state.keyTouched) next.key = slugify(action.value);
      return next;
    }
    case "tone":
      return { ...state, tone: action.value };
    case "formats":
      return { ...state, formats: action.value };
    case "toggleSource":
      return {
        ...state,
        sources: state.sources.map((source) =>
          source.url === action.url ? { ...source, accepted: !source.accepted } : source,
        ),
      };
    case "bind": {
      const bindings = { ...state.bindings };
      if (action.id) bindings[action.kind] = action.id;
      else delete bindings[action.kind];
      return { ...state, bindings };
    }
  }
}

export function parseList(text: string): string[] {
  const seen = new Set<string>();
  for (const part of text.split(/[,\n;]/)) {
    const item = part.trim();
    if (item) seen.add(item);
  }
  return [...seen];
}

/** Builds the pack sent to the API; fields the wizard does not edit are carried over from the analysis. */
export function buildPack(state: WizardState): VerticalPack {
  const base = state.base;
  const locales = state.locales;
  const formats = state.formats;
  return {
    ...(base ?? {}),
    key: state.key.trim(),
    version: base?.version ?? "1",
    display_name: state.displayName.trim(),
    audience: state.audience.trim(),
    locales,
    default_locale: base && locales.includes(base.default_locale) ? base.default_locale : locales[0],
    formats,
    default_format: base && formats.includes(base.default_format) ? base.default_format : formats[0],
    voice: { ...(base?.voice ?? {}), tone: state.tone },
    distribution: { channels: state.channels },
  };
}

export function profileValid(state: WizardState): boolean {
  return (
    state.profileReady &&
    KEY_PATTERN.test(state.key.trim()) &&
    state.key.trim().length <= 120 &&
    state.displayName.trim().length > 0 &&
    state.displayName.trim().length <= 160 &&
    state.audience.trim().length > 0 &&
    state.audience.trim().length <= 1000 &&
    state.formats.length > 0
  );
}

export function stepValid(state: WizardState, step: number): boolean {
  if (step === 1) return state.channels.length > 0 && state.locales.length > 0;
  if (step === 3) return profileValid(state);
  return true;
}

export function boundBindings(state: WizardState): Partial<Record<ChannelKind, string>> {
  const out: Partial<Record<ChannelKind, string>> = {};
  for (const kind of state.channels) {
    const id = state.bindings[kind];
    if (id) out[kind] = id;
  }
  return out;
}

export function normalizeUrl(raw: string): string | null {
  const value = raw.trim();
  if (!value) return null;
  const candidate = /^[a-z][a-z0-9+.-]*:\/\//i.test(value) ? value : `https://${value}`;
  try {
    const url = new URL(candidate);
    if (!["http:", "https:"].includes(url.protocol) || !url.hostname.includes(".")) return null;
    return url.href;
  } catch {
    return null;
  }
}

export function safeColor(value: string | null | undefined): string | null {
  return value && /^#[0-9a-f]{6}$/i.test(value.trim()) ? value.trim() : null;
}

export function readableOn(hex: string): string {
  const n = parseInt(hex.slice(1), 16);
  const luminance = (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255;
  return luminance > 0.6 ? "#14281d" : "#ffffff";
}
