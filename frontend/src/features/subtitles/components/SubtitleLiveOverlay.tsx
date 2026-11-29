import React, { useMemo } from "react";
import { SubtitleEvent, SubtitleStyleConfig } from "../../../types/api";

export interface SubtitleLiveOverlayProps {
  events: SubtitleEvent[];
  currentTimeMs: number;
  styleConfig: SubtitleStyleConfig | null;
  containerWidth?: number;
  containerHeight?: number;
}

export const SubtitleLiveOverlay: React.FC<SubtitleLiveOverlayProps> = ({
  events,
  currentTimeMs,
  styleConfig,
  containerWidth = 340,
}) => {
  // Find the active event for current playback timestamp
  const activeEvent = useMemo(() => {
    return events.find(
      (ev) => currentTimeMs >= ev.start_ms && currentTimeMs <= ev.end_ms
    );
  }, [events, currentTimeMs]);

  if (!activeEvent || !activeEvent.text.trim()) {
    return null;
  }

  // Visual layout & scale calculations (Reference canvas: 1080 x 1920)
  const scale = containerWidth / 1080;
  const style = styleConfig?.resolved_style;

  const rawFontSize = style?.font_size ?? 84;
  const fontSize = Math.max(10, Math.round(rawFontSize * scale));

  const fontFamily =
    styleConfig?.resolved_font ||
    style?.font_family ||
    "Arial, Helvetica, sans-serif";

  const isBold = style?.is_bold ?? true;
  const isItalic = style?.is_italic ?? false;

  const primaryColor = style?.primary_color_hex || "#FFFFFF";
  const highlightColor = style?.secondary_color_hex || "#00D7FF";
  const outlineColor = style?.outline_color_hex || "#000000";
  const shadowColor = style?.back_color_hex || "#000000";

  const outlineWidth = Math.max(1, Math.round((style?.outline_width ?? 6) * scale));
  const shadowDepth = Math.max(0, Math.round((style?.shadow_depth ?? 3) * scale));

  const marginV = Math.round((style?.margin_v ?? 380) * scale);
  const marginL = Math.round((style?.margin_l ?? 90) * scale);
  const marginR = Math.round((style?.margin_r ?? 90) * scale);

  const alignment = style?.alignment ?? 2;
  const karaokeMode = style?.karaoke_mode || "kf";

  // Vertical position from ASS alignment
  let verticalStyle: React.CSSProperties = { bottom: `${marginV}px` };
  if ([7, 8, 9].includes(alignment)) {
    verticalStyle = { top: `${marginV}px` };
  } else if ([4, 5, 6].includes(alignment)) {
    verticalStyle = {
      top: "50%",
      transform: "translateY(-50%)",
    };
  }

  // Horizontal alignment from ASS alignment
  let textAlign: "left" | "center" | "right" = "center";
  if ([1, 4, 7].includes(alignment)) {
    textAlign = "left";
  } else if ([3, 6, 9].includes(alignment)) {
    textAlign = "right";
  }

  // 8-way outline text-shadow for solid color words (and non-karaoke text)
  const textShadowCss = [
    `-${outlineWidth}px -${outlineWidth}px 0 ${outlineColor}`,
    `${outlineWidth}px -${outlineWidth}px 0 ${outlineColor}`,
    `-${outlineWidth}px ${outlineWidth}px 0 ${outlineColor}`,
    `${outlineWidth}px ${outlineWidth}px 0 ${outlineColor}`,
    `0px ${outlineWidth}px 0 ${outlineColor}`,
    `0px -${outlineWidth}px 0 ${outlineColor}`,
    `${outlineWidth}px 0px 0 ${outlineColor}`,
    `-${outlineWidth}px 0px 0 ${outlineColor}`,
  ].join(", ");

  const dropShadowFilter =
    shadowDepth > 0
      ? `drop-shadow(${shadowDepth}px ${shadowDepth}px 1px ${shadowColor})`
      : undefined;

  const words = activeEvent.words || [];

  return (
    <div
      className="absolute inset-0 pointer-events-none select-none overflow-hidden z-20 flex flex-col"
      data-testid="subtitle-live-overlay"
      data-karaoke-mode={karaokeMode}
      data-active-event-id={activeEvent.id}
    >
      <div
        className="absolute w-full"
        style={{
          ...verticalStyle,
          paddingLeft: `${Math.max(10, marginL)}px`,
          paddingRight: `${Math.max(10, marginR)}px`,
          textAlign,
        }}
      >
        <div
          className="inline-block max-w-full leading-tight"
          style={{
            fontFamily,
            fontSize: `${fontSize}px`,
            fontWeight: isBold ? 800 : 500,
            fontStyle: isItalic ? "italic" : "normal",
            wordBreak: "break-word",
            letterSpacing: `${Math.max(0, (style?.spacing ?? 0) * scale).toFixed(2)}px`,
            filter: dropShadowFilter,
          }}
        >
          {words.length === 0 || karaokeMode === "none" ? (
            <span
              style={{
                color: primaryColor,
                textShadow: textShadowCss,
              }}
            >
              {activeEvent.text}
            </span>
          ) : (
            words.map((w, idx) => {
              const isPast = currentTimeMs >= w.end_ms;
              const isFuture = currentTimeMs < w.start_ms;
              const isCurrent = !isPast && !isFuture;
              const wordState = isPast ? "past" : isCurrent ? "current" : "future";

              let wordColor = primaryColor;
              let sweepGradient: string | undefined = undefined;
              let sweepPctStr: string | undefined = undefined;

              if (karaokeMode === "k") {
                wordColor = isPast || isCurrent ? highlightColor : primaryColor;
              } else if (karaokeMode === "kf") {
                if (isPast) {
                  wordColor = highlightColor;
                } else if (isFuture) {
                  wordColor = primaryColor;
                } else {
                  const wordDuration = Math.max(1, w.end_ms - w.start_ms);
                  const pct = Math.min(
                    100,
                    Math.max(0, ((currentTimeMs - w.start_ms) / wordDuration) * 100)
                  );
                  sweepPctStr = pct.toFixed(2);
                  sweepGradient = `linear-gradient(90deg, ${highlightColor} ${sweepPctStr}%, ${primaryColor} ${sweepPctStr}%)`;
                }
              }

              return (
                <span
                  key={`${w.text}-${w.start_ms}-${idx}`}
                  className="inline-block mr-[0.25em]"
                  style={
                    sweepGradient
                      ? {
                          backgroundImage: sweepGradient,
                          backgroundClip: "text",
                          WebkitBackgroundClip: "text",
                          WebkitTextFillColor: "transparent",
                          WebkitTextStroke: `${outlineWidth * 2}px ${outlineColor}`,
                          paintOrder: "stroke fill",
                          display: "inline-block",
                        }
                      : {
                          color: wordColor,
                          textShadow: textShadowCss,
                        }
                  }
                  data-testid={isCurrent ? "active-karaoke-word" : undefined}
                  data-word-state={wordState}
                  data-sweep-pct={sweepPctStr}
                >
                  {w.text}
                </span>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
};
