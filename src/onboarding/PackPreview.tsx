import { useEffect, useState } from "react";
import type { ChannelKind } from "../api";
import { translate, type Locale, type TranslationKey } from "../i18n";
import { CHANNEL_OPTIONS, LOCALE_OPTIONS, readableOn, safeColor, slugify } from "./state";

type Props = {
  locale: Locale;
  name: string;
  audience: string;
  tone: string[];
  channels: ChannelKind[];
  locales: string[];
  sourceCount: number;
  themeColor: string | null;
};

function initials(name: string): string {
  const letters = name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0]?.toUpperCase() ?? "");
  return letters.join("") || "•";
}

function clip(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
}

export function PackPreview({ locale, name, audience, tone, channels, locales, sourceCount, themeColor }: Props) {
  const t = (key: TranslationKey) => translate(locale, key);
  const [active, setActive] = useState<ChannelKind | null>(channels[0] ?? null);
  const current = active && channels.includes(active) ? active : (channels[0] ?? null);
  useEffect(() => {
    if (current !== active) setActive(current);
  }, [current, active]);

  const color = safeColor(themeColor) ?? "#28543a";
  const displayName = name.trim() || t("Your vertical");
  const hook = audience.trim() ? clip(audience.trim(), 150) : t("Your audience description will appear here.");
  const tag = slugify(name).replaceAll("-", "");
  const option = CHANNEL_OPTIONS.find((item) => item.kind === current);
  const lines = [
    `${t("Latest from")} ${displayName}`,
    hook,
    tone.length ? `${t("Tone")}: ${tone.slice(0, 3).join(", ")}` : "",
    tag && current !== "facebook" ? `#${tag}` : "",
  ].filter(Boolean);
  const body = lines.join("\n\n");
  const localeLabels = locales
    .map((code) => LOCALE_OPTIONS.find((item) => item.code === code)?.code.toUpperCase() ?? code.toUpperCase())
    .join(" · ");

  return (
    <aside className="ob-preview" aria-label={t("Live preview")}>
      <div className="ob-facts" aria-label={t("What you have set up so far")}>
        {channels.length > 0 && <span className="ob-fact" key={`c${channels.length}`}>{channels.length} {t(channels.length > 1 ? "channels" : "channel")}</span>}
        {locales.length > 0 && <span className="ob-fact" key={`l${locales.join()}`}>{localeLabels}</span>}
        {sourceCount > 0 && <span className="ob-fact" key={`s${sourceCount}`}>{sourceCount} {t(sourceCount > 1 ? "sources" : "source")}</span>}
      </div>

      <div className="ob-preview-card">
        <div className="ob-preview-tabs" role="group" aria-label={t("Preview channel")}>
          {channels.map((kind) => (
            <button key={kind} type="button" aria-pressed={kind === current} className={kind === current ? "active" : ""}
              onClick={() => setActive(kind)}>
              {CHANNEL_OPTIONS.find((item) => item.kind === kind)?.label}
            </button>
          ))}
        </div>

        {current ? (
          <div className="ob-post" key={`${current}-${displayName}`}>
            <span className="ob-sample-tag">{t("Example")}</span>
            <div className="ob-post-head">
              <span className="ob-avatar" style={{ background: color, color: readableOn(color) }} aria-hidden="true">
                {initials(displayName)}
              </span>
              <div>
                <strong>{displayName}</strong>
                <small>{option?.label} · {t("Draft awaiting your approval")}</small>
              </div>
            </div>
            <p className="ob-post-text">{body}</p>
            <div className="ob-post-media" style={{ background: `linear-gradient(135deg, ${color}, #14281d)` }} aria-hidden="true" />
            {option?.limit && (
              <small className={`ob-count ${body.length > option.limit ? "over" : ""}`}>
                {body.length}/{option.limit}
              </small>
            )}
          </div>
        ) : (
          <p className="ob-preview-empty">{t("Choose a channel to see a sample post.")}</p>
        )}
      </div>
      <p className="ob-preview-note">{t("Sample only — nothing is published without your approval.")}</p>
    </aside>
  );
}
