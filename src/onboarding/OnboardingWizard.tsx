import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import {
  ApiError,
  activateVerticalPack,
  analyzeSite,
  getChannels,
  getSetupReadiness,
  putVerticalPack,
  type VerticalPackView,
} from "../api";
import { translate, type Locale, type TranslationKey } from "../i18n";
import { PackPreview } from "./PackPreview";
import {
  AiReadinessStep,
  ChannelsStep,
  ConnectStep,
  GatesStep,
  ProfileStep,
  type Loadable,
} from "./steps";
import { STEP_COUNT, boundBindings, buildPack, initialState, reducer, stepValid } from "./state";

type Props = {
  locale: Locale;
  actorId: string;
  onFinished: (verticalKey: string) => void;
  onCancel: () => void;
};

const STEP_LABELS: TranslationKey[] = ["Channels", "AI", "Profile", "Accounts", "Approval"];

function useLoadable<T>(load: () => Promise<T>, enabled: boolean): Loadable<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    if (!enabled) return;
    let active = true;
    setLoading(true);
    setError(null);
    loadRef.current()
      .then((value) => { if (active) setData(value); })
      .catch((reason: unknown) => { if (active) setError(reason instanceof Error ? reason.message : String(reason)); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [enabled, tick]);

  const reload = useCallback(() => setTick((value) => value + 1), []);
  return { data, loading, error, reload };
}

export function OnboardingWizard({ locale, actorId, onFinished, onCancel }: Props) {
  const t = (key: TranslationKey) => translate(locale, key);
  const [state, dispatch] = useReducer(reducer, initialState);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const headingNode = useRef<HTMLHeadingElement | null>(null);
  const firstRender = useRef(true);
  const analysisRef = useRef(0);
  const { step } = state;

  const readiness = useLoadable(() => getSetupReadiness(locale), step === 2);
  const channels = useLoadable(() => getChannels(locale), step === 4);

  useEffect(() => {
    if (firstRender.current) {
      firstRender.current = false;
      return;
    }
    headingNode.current?.focus();
  }, [step]);

  // When exactly one connected account matches a chosen channel, link it automatically.
  useEffect(() => {
    const data = channels.data;
    if (!data) return;
    for (const kind of state.channels) {
      if (state.bindings[kind]) continue;
      const candidates = data.integrations.filter((item) => item.kind === kind && !item.disabled);
      if (candidates.length === 1) dispatch({ type: "bind", kind, id: candidates[0].id });
    }
  }, [channels.data, state.channels, state.bindings]);

  const headingRef = useCallback((node: HTMLHeadingElement | null) => { headingNode.current = node; }, []);

  async function analyse(url: string) {
    const id = ++analysisRef.current;
    dispatch({ type: "scanStart" });
    try {
      const suggestion = await analyzeSite(url, locale);
      if (id === analysisRef.current) dispatch({ type: "scanDone", suggestion });
    } catch (reason) {
      if (id !== analysisRef.current) return;
      const status = reason instanceof ApiError ? reason.status : 0;
      dispatch({
        type: "scanFail",
        errorKey:
          status === 422
            ? "That address cannot be analysed: it is not a public website or not an HTML page."
            : status === 502
              ? "The site could not be reached. Try again later, or continue without a site."
              : "The analysis failed unexpectedly. Try again, or continue without a site.",
      });
    }
  }

  function save(): Promise<VerticalPackView> {
    return putVerticalPack(
      {
        pack: buildPack(state),
        proposed_sources: state.sources,
        channel_bindings: boundBindings(state),
        actor_id: actorId.trim() || undefined,
      },
      locale,
    );
  }

  async function run(action: () => Promise<void>, errorKey: TranslationKey) {
    setBusy(true);
    setFailure(null);
    try {
      await action();
    } catch (reason) {
      setFailure(`${t(errorKey)} ${reason instanceof Error ? reason.message : ""}`.trim());
    } finally {
      setBusy(false);
    }
  }

  function next() {
    if (step === 3 || step === 4) {
      void run(async () => {
        await save();
        dispatch({ type: "step", step: step + 1 });
      }, "The draft could not be saved.");
    } else {
      dispatch({ type: "step", step: step + 1 });
    }
  }

  function finish() {
    void run(async () => {
      const draft = await save();
      const active = await activateVerticalPack(draft.key, draft.version, draft.pack_sha256, actorId.trim() || undefined, locale);
      onFinished(active.key);
    }, "The vertical could not be activated.");
  }

  function back() {
    setFailure(null);
    dispatch({ type: "step", step: step - 1 });
  }

  const valid = stepValid(state, step);
  const sourceCount = state.sources.filter((source) => source.accepted).length;

  return (
    <section className="ob" aria-label={t("Set up a new vertical")}>
      <div className="ob-top">
        <div>
          <p className="eyebrow">{t("New vertical")}</p>
          <p className="ob-title">{t("Set up a new vertical")}</p>
        </div>
        <button type="button" className="text-button" onClick={onCancel}>{t("Cancel")}</button>
      </div>

      <ol className="ob-steps" aria-label={t("Setup steps")}>
        {STEP_LABELS.map((label, index) => {
          const number = index + 1;
          const status = number < step ? "done" : number === step ? "current" : "todo";
          return (
            <li key={label} className={status} aria-current={number === step ? "step" : undefined}>
              <i aria-hidden="true" />
              <span><b>{number}</b> <em>{t(label)}</em></span>
            </li>
          );
        })}
      </ol>

      <div className="ob-layout">
        <div className="ob-main">
          <div className="ob-stage" key={step}>
            {step === 1 && <ChannelsStep locale={locale} state={state} dispatch={dispatch} headingRef={headingRef} />}
            {step === 2 && <AiReadinessStep locale={locale} readiness={readiness} headingRef={headingRef} />}
            {step === 3 && <ProfileStep locale={locale} state={state} dispatch={dispatch} onAnalyze={(url) => void analyse(url)} headingRef={headingRef} />}
            {step === 4 && <ConnectStep locale={locale} state={state} dispatch={dispatch} channels={channels} headingRef={headingRef} />}
            {step === 5 && <GatesStep locale={locale} state={state} headingRef={headingRef} />}
          </div>

          {failure && <div className="error-banner" role="alert">{failure}</div>}
          {step === 3 && !valid && (
            <p className="ob-hint">{t("Analyse a site (or continue without one), then complete the name, audience, key and at least one format.")}</p>
          )}

          <div className="ob-nav">
            <button type="button" className="ghost-button" onClick={back} disabled={step === 1 || busy}>{t("Back")}</button>
            {step < STEP_COUNT ? (
              <button type="button" className="primary-button" onClick={next} disabled={!valid || busy || state.phase === "scanning"}>
                {busy ? t("Saving…") : t("Continue")}
              </button>
            ) : (
              <button type="button" className="primary-button" onClick={finish} disabled={busy || !valid}>
                {busy ? t("Activating…") : t("Activate the vertical")}
              </button>
            )}
          </div>
        </div>

        <PackPreview locale={locale} name={state.displayName} audience={state.audience} tone={state.tone}
          channels={state.channels} locales={state.locales} sourceCount={sourceCount} themeColor={state.themeColor} />
      </div>
    </section>
  );
}
