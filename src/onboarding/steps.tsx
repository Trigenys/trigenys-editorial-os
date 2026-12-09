import { useEffect, useId, useState, type Dispatch, type FormEvent } from "react";
import type { ChannelKind, DistributionReadiness, DistributionStatus, SetupReadiness } from "../api";
import { translate, type Locale, type TranslationKey } from "../i18n";
import {
  CHANNEL_OPTIONS,
  KEY_PATTERN,
  LOCALE_OPTIONS,
  boundBindings,
  normalizeUrl,
  parseList,
  type Action,
  type WizardState,
} from "./state";

type Translate = (key: TranslationKey) => string;

type StepProps = {
  locale: Locale;
  state: WizardState;
  dispatch: Dispatch<Action>;
};

function useT(locale: Locale): Translate {
  return (key) => translate(locale, key);
}

export type Loadable<T> = { data: T | null; loading: boolean; error: string | null; reload: () => void };

function StepHeading({ title, lead, headingRef }: { title: string; lead: string; headingRef: (node: HTMLHeadingElement | null) => void }) {
  return (
    <>
      <h2 ref={headingRef} tabIndex={-1} className="ob-heading">{title}</h2>
      <p className="ob-lead">{lead}</p>
    </>
  );
}

type HeadingProps = { headingRef: (node: HTMLHeadingElement | null) => void };

/* Step 1 — channels and languages */
export function ChannelsStep({ locale, state, dispatch, headingRef }: StepProps & HeadingProps) {
  const t = useT(locale);
  return (
    <div className="ob-step">
      <StepHeading headingRef={headingRef} title={t("Where will you publish?")}
        lead={t("Pick the channels and languages this vertical will cover. You can change them later.")} />
      <fieldset className="ob-fieldset">
        <legend>{t("Channels")}</legend>
        <div className="ob-tiles">
          {CHANNEL_OPTIONS.map((option) => (
            <label key={option.kind} className="ob-tile">
              <input type="checkbox" className="ob-sr" checked={state.channels.includes(option.kind)}
                onChange={() => dispatch({ type: "toggleChannel", kind: option.kind })} />
              <span className="ob-glyph" aria-hidden="true">{option.glyph}</span>
              <b>{option.label}</b>
              <span className="ob-check" aria-hidden="true">✓</span>
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset className="ob-fieldset">
        <legend>{t("Languages")}</legend>
        <div className="ob-pills">
          {LOCALE_OPTIONS.map((option) => (
            <label key={option.code} className="ob-pill">
              <input type="checkbox" className="ob-sr" checked={state.locales.includes(option.code)}
                onChange={() => dispatch({ type: "toggleLocale", code: option.code })} />
              <span lang={option.code}>{option.label}</span>
            </label>
          ))}
        </div>
      </fieldset>
      {state.channels.length === 0 && <p className="ob-hint">{t("Select at least one channel to continue.")}</p>}
    </div>
  );
}

/* Step 2 — AI readiness, read-only */
function Badge({ ok, label }: { ok: boolean; label: string }) {
  return <span className={`ob-badge ${ok ? "ok" : "warn"}`}>{label}</span>;
}

export function AiReadinessStep({
  locale,
  readiness,
  headingRef,
}: { locale: Locale; readiness: Loadable<SetupReadiness> } & HeadingProps) {
  const t = useT(locale);
  const model = readiness.data?.model;
  return (
    <div className="ob-step">
      <StepHeading headingRef={headingRef} title={t("AI assistant readiness")}
        lead={t("This only reports what the server has configured. No key is ever typed in the console.")} />
      {readiness.loading && <p className="ob-status" role="status">{t("Checking the server configuration…")}</p>}
      {readiness.error && (
        <div className="error-banner" role="alert">
          {readiness.error}{" "}
          <button type="button" className="text-button" onClick={readiness.reload}>{t("Check again")}</button>
        </div>
      )}
      {model && (
        <section className="ob-card" aria-label={t("Model gateway")}>
          <div className="ob-card-head">
            <strong>{t("Model gateway")}</strong>
            <Badge ok={model.status === "READY"} label={model.status === "READY" ? t("Ready") : t("Not configured")} />
          </div>
          <dl className="ob-dl">
            <div><dt>{t("Mode")}</dt><dd>{model.mode}</dd></div>
            <div><dt>{t("Model")}</dt><dd>{model.model ?? "—"}</dd></div>
            <div><dt>{t("Provider key")}</dt><dd>{model.provider_key_present ? t("Present on the server") : t("Missing on the server")}</dd></div>
            <div><dt>{t("Budget per run (USD)")}</dt><dd>{model.budget_per_run_usd ?? "—"}</dd></div>
          </dl>
        </section>
      )}
      {model && model.status !== "READY" && (
        <section className="ob-card ob-howto" aria-label={t("What an operator must configure")}>
          <strong>{t("What an operator must configure")}</strong>
          <p>{t("Set these variables in the API service environment, then restart it. Values stay on the server.")}</p>
          <ul>
            <li><code>EDITORIAL_OS_MODEL_GATEWAY_MODE</code></li>
            <li><code>EDITORIAL_OS_MODEL_DEFAULT_ROUTE</code></li>
            <li><code>EDITORIAL_OS_MODEL_PROVIDER_KEY_ENV</code> — {t("the name of the variable that holds the provider key")}</li>
            <li><code>EDITORIAL_OS_MODEL_BUDGET_PER_RUN_USD</code></li>
          </ul>
        </section>
      )}
      <p className="ob-hint">{t("You can continue: your vertical is prepared now and AI drafting starts once the gateway is ready.")}</p>
    </div>
  );
}

/* Step 3 — profile from a site URL */
const SCAN_LINES: TranslationKey[] = [
  "Resolving the address…",
  "Reading the home page…",
  "Looking for the name, language and colours…",
  "Searching for RSS and Atom feeds…",
  "Drafting a profile for you to review…",
];

const WARNING_TEXT: Record<string, TranslationKey> = {
  display_name_from_title: "The name comes from the page title. Check it.",
  display_name_from_host: "The name comes from the domain. Check it.",
  audience_needs_review: "The audience comes from the page description. Check it.",
  audience_missing: "No description was found. Describe the audience below.",
  locale_defaulted: "No language was declared by the site. Check the languages in step 1.",
  no_feed_found: "No RSS or Atom feed was found. You can add sources later.",
};

function ListInput({ id, label, hint, value, onChange }: {
  id: string;
  label: string;
  hint: string;
  value: string[];
  onChange: (value: string[]) => void;
}) {
  const [text, setText] = useState(value.join(", "));
  return (
    <div className="ob-field">
      <label htmlFor={id}>{label}</label>
      <input id={id} value={text} aria-describedby={`${id}-hint`}
        onChange={(event) => { setText(event.target.value); onChange(parseList(event.target.value)); }} />
      <small id={`${id}-hint`}>{hint}</small>
    </div>
  );
}

export function ProfileStep({
  locale,
  state,
  dispatch,
  onAnalyze,
  headingRef,
}: StepProps & HeadingProps & { onAnalyze: (url: string) => void }) {
  const t = useT(locale);
  const uid = useId();
  const [urlInvalid, setUrlInvalid] = useState(false);
  const [lineCount, setLineCount] = useState(1);
  const scanning = state.phase === "scanning";

  useEffect(() => {
    if (!scanning) return;
    setLineCount(1);
    const timer = window.setInterval(() => setLineCount((count) => Math.min(count + 1, SCAN_LINES.length)), 900);
    return () => window.clearInterval(timer);
  }, [scanning, state.analysisId]);

  function submit(event: FormEvent) {
    event.preventDefault();
    const url = normalizeUrl(state.url);
    setUrlInvalid(url === null);
    if (url) onAnalyze(url);
  }

  const keyValid = KEY_PATTERN.test(state.key.trim());
  return (
    <div className="ob-step">
      <StepHeading headingRef={headingRef} title={t("Build the profile from your site")}
        lead={t("Give us the address of the site. We read the public home page to suggest a name, audience and feeds.")} />
      <form className="ob-urlform" onSubmit={submit} noValidate>
        <label htmlFor={`${uid}-url`}>{t("Site address")}</label>
        <div className="ob-urlrow">
          <input id={`${uid}-url`} type="url" inputMode="url" autoComplete="url" placeholder="https://example.com"
            value={state.url} aria-invalid={urlInvalid} aria-describedby={urlInvalid ? `${uid}-urlerr` : undefined}
            onChange={(event) => { dispatch({ type: "url", url: event.target.value }); setUrlInvalid(false); }} />
          <button type="submit" className="primary-button" disabled={scanning}>
            {scanning ? t("Analysing…") : state.profileReady ? t("Analyse again") : t("Analyse the site")}
          </button>
        </div>
        {urlInvalid && <p id={`${uid}-urlerr`} className="ob-field-error" role="alert">{t("Enter a full web address, for example https://example.com.")}</p>}
        {!state.profileReady && !scanning && (
          <button type="button" className="text-button" onClick={() => dispatch({ type: "manual" })}>
            {t("Continue without a site")}
          </button>
        )}
      </form>

      <div aria-live="polite" className="ob-scan-region">
        {scanning && (
          <ol className="ob-scan" aria-label={t("Analysis progress")}>
            {SCAN_LINES.slice(0, lineCount).map((line, index) => (
              <li key={line} className={index === lineCount - 1 ? "current" : "done"}>
                <span className="ob-scan-dot" aria-hidden="true" />{t(line)}
              </li>
            ))}
          </ol>
        )}
        {state.phase === "done" && state.base && <p className="ob-status ok">{t("Profile ready — review and edit it below.")}</p>}
      </div>

      {state.phase === "error" && state.errorKey && (
        <div className="error-banner" role="alert">
          {t(state.errorKey)}
          <div><button type="button" className="text-button" onClick={() => dispatch({ type: "manual" })}>{t("Continue without a site")}</button></div>
        </div>
      )}

      {state.profileReady && (
        <div className="ob-profile">
          {state.warnings.length > 0 && (
            <ul className="ob-warnings" aria-label={t("Points to check")}>
              {state.warnings.map((code) => <li key={code}>{WARNING_TEXT[code] ? t(WARNING_TEXT[code]) : t("A point needs your review.")}</li>)}
            </ul>
          )}
          <div className="ob-field">
            <label htmlFor={`${uid}-name`}>{t("Display name")}</label>
            <input id={`${uid}-name`} value={state.displayName} maxLength={160}
              onChange={(event) => dispatch({ type: "field", field: "displayName", value: event.target.value })} />
          </div>
          <div className="ob-field">
            <label htmlFor={`${uid}-aud`}>{t("Audience")}</label>
            <textarea id={`${uid}-aud`} rows={3} value={state.audience} maxLength={1000}
              onChange={(event) => dispatch({ type: "field", field: "audience", value: event.target.value })} />
          </div>
          <ListInput key={`tone-${state.analysisId}`} id={`${uid}-tone`} label={t("Tone of voice")}
            hint={t("Separate words with commas.")} value={state.tone}
            onChange={(value) => dispatch({ type: "tone", value })} />
          <ListInput key={`fmt-${state.analysisId}`} id={`${uid}-fmt`} label={t("Content formats")}
            hint={t("Separate formats with commas. At least one.")} value={state.formats}
            onChange={(value) => dispatch({ type: "formats", value })} />
          <details className="ob-advanced">
            <summary>{t("Advanced")}</summary>
            <div className="ob-field">
              <label htmlFor={`${uid}-key`}>{t("Vertical key")}</label>
              <input id={`${uid}-key`} value={state.key} aria-invalid={!keyValid} aria-describedby={`${uid}-key-hint`}
                onChange={(event) => dispatch({ type: "field", field: "key", value: event.target.value })} />
              <small id={`${uid}-key-hint`} className={keyValid ? "" : "ob-field-error"}>
                {t("Lowercase letters, digits, dots, dashes and underscores. It identifies the vertical in queues.")}
              </small>
            </div>
          </details>

          <fieldset className="ob-fieldset">
            <legend>{t("Proposed sources")}</legend>
            {state.sources.length === 0 ? (
              <p className="ob-hint">{t("No feed proposed. You can add sources later.")}</p>
            ) : (
              <ul className="ob-sources">
                {state.sources.map((source) => (
                  <li key={source.url}>
                    <label>
                      <input type="checkbox" checked={source.accepted}
                        onChange={() => dispatch({ type: "toggleSource", url: source.url })} />
                      <span>
                        <b>{source.title ?? source.url}</b>
                        <small>{source.kind} · {source.url}</small>
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
            )}
          </fieldset>
        </div>
      )}
    </div>
  );
}

/* Step 4 — channel connection readiness */
const DISTRIBUTION_TEXT: Record<DistributionStatus, TranslationKey> = {
  READY: "Connected",
  DISABLED: "Distribution disabled",
  NOT_CONFIGURED: "Not configured",
  UNREACHABLE: "Unreachable",
};

export function ConnectStep({
  locale,
  state,
  dispatch,
  channels,
  headingRef,
}: StepProps & HeadingProps & { channels: Loadable<DistributionReadiness> }) {
  const t = useT(locale);
  const uid = useId();
  const readiness = channels.data;
  const ready = readiness?.status === "READY";
  return (
    <div className="ob-step">
      <StepHeading headingRef={headingRef} title={t("Connect your channels")}
        lead={t("Each chosen channel needs a connected account in the scheduling service. Accounts are linked there, never here.")} />
      {channels.loading && <p className="ob-status" role="status">{t("Checking connected accounts…")}</p>}
      {channels.error && (
        <div className="error-banner" role="alert">
          {channels.error}{" "}
          <button type="button" className="text-button" onClick={channels.reload}>{t("Check again")}</button>
        </div>
      )}
      {readiness && (
        <>
          <div className="ob-card-head">
            <strong>{t("Scheduling service")}</strong>
            <Badge ok={ready} label={t(DISTRIBUTION_TEXT[readiness.status])} />
            <button type="button" className="text-button" onClick={channels.reload}>{t("Check again")}</button>
          </div>
          {!ready && (
            <p className="ob-hint" role="status">
              {readiness.status === "UNREACHABLE"
                ? t("The scheduling service did not answer. Channels stay unlinked until it is reachable.")
                : t("An operator must enable and configure the scheduling service on the server. You can finish now and link accounts later.")}
            </p>
          )}
          <ul className="ob-channels">
            {state.channels.map((kind: ChannelKind) => {
              const label = CHANNEL_OPTIONS.find((option) => option.kind === kind)?.label ?? kind;
              const candidates = readiness.integrations.filter((item) => item.kind === kind && !item.disabled);
              const chosen = state.bindings[kind] ?? "";
              return (
                <li key={kind}>
                  <span className="ob-glyph" aria-hidden="true">{CHANNEL_OPTIONS.find((option) => option.kind === kind)?.glyph}</span>
                  <div className="ob-channel-main">
                    <label htmlFor={`${uid}-${kind}`}><b>{label}</b></label>
                    {candidates.length > 0 ? (
                      <select id={`${uid}-${kind}`} value={chosen}
                        onChange={(event) => dispatch({ type: "bind", kind, id: event.target.value || null })}>
                        <option value="">{t("Not linked")}</option>
                        {candidates.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                      </select>
                    ) : (
                      <small id={`${uid}-${kind}`}>{ready ? t("No matching account found in the scheduling service.") : t("Not linked")}</small>
                    )}
                  </div>
                  <Badge ok={Boolean(chosen)} label={chosen ? t("Linked") : t("Not linked")} />
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}

/* Step 5 — gates and summary */
export function GatesStep({
  locale,
  state,
  headingRef,
}: { locale: Locale; state: WizardState } & HeadingProps) {
  const t = useT(locale);
  const uid = useId();
  const gates: { id: string; title: TranslationKey; detail: TranslationKey }[] = [
    { id: "A", title: "Gate A — topic", detail: "You approve each topic before research starts." },
    { id: "B", title: "Gate B — editorial", detail: "You approve the drafted content before it is prepared for publishing." },
    { id: "C", title: "Gate C — publication", detail: "You approve the final publication. Nothing goes out without it." },
  ];
  const bound = boundBindings(state);
  const accepted = state.sources.filter((source) => source.accepted).length;
  return (
    <div className="ob-step">
      <StepHeading headingRef={headingRef} title={t("Your approval gates")}
        lead={t("Human approval is built in. These gates are always on and cannot be switched off.")} />
      <fieldset className="ob-fieldset">
        <legend>{t("Approval gates")}</legend>
        <p id={`${uid}-locked`} className="ob-hint">
          {t("Locked by the platform policy.")}
        </p>
        <ul className="ob-gates">
          {gates.map((gate) => (
            <li key={gate.id} className={gate.id === "C" ? "mandatory" : ""}>
              <label>
                <input type="checkbox" checked disabled aria-describedby={`${uid}-locked ${uid}-${gate.id}`} />
                <span>
                  <b>{t(gate.title)}{gate.id === "C" ? ` · ${t("Mandatory")}` : ""}</b>
                  <small id={`${uid}-${gate.id}`}>{t(gate.detail)}</small>
                </span>
              </label>
            </li>
          ))}
        </ul>
      </fieldset>
      <section className="ob-card" aria-label={t("Summary")}>
        <strong>{t("Summary")}</strong>
        <dl className="ob-dl">
          <div><dt>{t("Display name")}</dt><dd>{state.displayName}</dd></div>
          <div><dt>{t("Vertical key")}</dt><dd><code>{state.key}</code></dd></div>
          <div><dt>{t("Channels")}</dt><dd>{state.channels.map((kind) => CHANNEL_OPTIONS.find((o) => o.kind === kind)?.label).join(", ")}</dd></div>
          <div><dt>{t("Languages")}</dt><dd>{state.locales.map((code) => code.toUpperCase()).join(", ")}</dd></div>
          <div><dt>{t("Linked accounts")}</dt><dd>{Object.keys(bound).length}/{state.channels.length}</dd></div>
          <div><dt>{t("Sources to follow")}</dt><dd>{accepted}</dd></div>
        </dl>
      </section>
      <p className="ob-hint">{t("Finishing activates this vertical. Its content version is then fixed; later changes create a new version.")}</p>
    </div>
  );
}
