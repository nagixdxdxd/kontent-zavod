import React from "react";
import {
  AbsoluteFill,
  Sequence,
  OffthreadVideo,
  Img,
  Audio,
  useCurrentFrame,
  useVideoConfig,
  interpolate,
} from "remotion";
import {
  LessonProps,
  EditedScene,
  Caption,
  KeyPoint,
  NumberCallout,
  LowerThird,
  LocationKey,
  SpeakerRole,
} from "./types";

const FPS = 30;

const LOCATION_BG: Record<LocationKey, string> = {
  premium_lounge: "#2a1a14",
  tobacco_boutique: "#1f1410",
  specialty_tobacco_shop: "#1a1612",
  trainer_studio: "#0f1a2e",
  neutral: "#16213e",
};

const LOCATION_LABEL: Record<LocationKey, string> = {
  premium_lounge: "Премиум-лаундж",
  tobacco_boutique: "Табачный бутик",
  specialty_tobacco_shop: "Спец. табачный магазин",
  trainer_studio: "Студия разбора",
  neutral: "",
};

const SPEAKER_ACCENT: Record<SpeakerRole, string> = {
  ambassador: "rgba(245,166,35,0.95)", // brand orange
  partner: "rgba(180,200,220,0.95)", // cool grey
  trainer: "rgba(26,84,144,0.95)", // calm blue
  narrator: "rgba(60,60,60,0.95)",
};

function IntroSlide({ title }: { title: string }): React.ReactElement {
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#1a1a2e",
        alignItems: "center",
        justifyContent: "center",
        padding: 60,
      }}
    >
      <span
        style={{
          color: "#fff",
          fontSize: 56,
          fontWeight: "bold",
          textAlign: "center",
          lineHeight: 1.2,
        }}
      >
        {title}
      </span>
    </AbsoluteFill>
  );
}

function OutroSlide({ cta }: { cta: string }): React.ReactElement {
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#1a1a2e",
        alignItems: "center",
        justifyContent: "center",
        padding: 60,
      }}
    >
      <span
        style={{
          color: "#eee",
          fontSize: 40,
          textAlign: "center",
          lineHeight: 1.3,
        }}
      >
        {cta}
      </span>
    </AbsoluteFill>
  );
}

function FadeWrapper({
  children,
  durationSec,
  transition,
  transitionDurationSec,
}: {
  children: React.ReactNode;
  durationSec: number;
  transition: "cut" | "fade";
  transitionDurationSec: number;
}): React.ReactElement {
  const frame = useCurrentFrame();
  const totalFrames = Math.max(1, Math.round(durationSec * FPS));
  if (transition === "cut" || totalFrames < 8) {
    return <>{children}</>;
  }
  // Keep fadeFrames strictly less than totalFrames/2 so the interpolate input
  // range [0, fadeFrames, totalFrames-fadeFrames, totalFrames] stays monotonic.
  const maxFade = Math.max(1, Math.floor(totalFrames / 2) - 1);
  const fadeFrames = Math.max(1, Math.min(Math.round(transitionDurationSec * FPS), maxFade));
  const opacity = interpolate(
    frame,
    [0, fadeFrames, totalFrames - fadeFrames, totalFrames],
    [0, 1, 1, 0],
    { extrapolateLeft: "clamp", extrapolateRight: "clamp" }
  );
  return <AbsoluteFill style={{ opacity }}>{children}</AbsoluteFill>;
}

function CaptionOverlay({ captions }: { captions: Caption[] }): React.ReactElement | null {
  const frame = useCurrentFrame();
  const t = frame / FPS;
  const active = captions.find((c) => t >= c.from_sec && t <= c.to_sec);
  if (!active) return null;
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "center",
        paddingBottom: 80,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          backgroundColor: "rgba(0,0,0,0.7)",
          color: "#fff",
          padding: "14px 28px",
          fontSize: 36,
          fontWeight: 600,
          borderRadius: 8,
          maxWidth: "80%",
          textAlign: "center",
        }}
      >
        {active.text}
      </div>
    </AbsoluteFill>
  );
}

function KeyPointsOverlay({ points, durationSec }: { points: KeyPoint[]; durationSec: number }): React.ReactElement | null {
  if (!points || points.length === 0) return null;
  const frame = useCurrentFrame();
  const t = frame / FPS;
  // A point with from_sec=to_sec=0 (or missing) shows the whole scene.
  const visible = points.filter((p) => {
    const f = p.from_sec ?? 0;
    const to = p.to_sec ?? 0;
    if (f === 0 && to === 0) return true;
    return t >= f && t <= to;
  });
  if (visible.length === 0) return null;
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-start",
        alignItems: "flex-start",
        paddingTop: 90,
        paddingLeft: 60,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          backgroundColor: "rgba(15,52,96,0.92)",
          color: "#fff",
          padding: "14px 24px",
          fontSize: 30,
          fontWeight: 700,
          borderRadius: 10,
          borderLeft: "6px solid #f5a623",
          maxWidth: "55%",
          lineHeight: 1.3,
        }}
      >
        {visible.map((p, i) => (
          <div key={i} style={{ marginTop: i === 0 ? 0 : 8 }}>
            • {p.text}
          </div>
        ))}
      </div>
    </AbsoluteFill>
  );
}

function MarkerBoard({ callouts }: { callouts: NumberCallout[] }): React.ReactElement | null {
  if (!callouts || callouts.length === 0) return null;
  const frame = useCurrentFrame();
  const t = frame / FPS;
  const active = callouts.find((c) => t >= c.from_sec && t <= c.to_sec);
  if (!active) return null;
  // "Marker-board" style: chalkboard-ish dark background with hand-written
  // emphasis on the number itself.
  return (
    <AbsoluteFill
      style={{
        justifyContent: "center",
        alignItems: "flex-end",
        paddingRight: 80,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          backgroundColor: "rgba(20,30,40,0.95)",
          color: "#fff",
          padding: "22px 32px",
          borderRadius: 14,
          border: "3px solid rgba(245,166,35,0.7)",
          boxShadow: "0 10px 28px rgba(0,0,0,0.45)",
          textAlign: "center",
          minWidth: 260,
        }}
      >
        <div style={{ fontSize: 22, fontWeight: 500, opacity: 0.85, marginBottom: 6 }}>
          {active.label}
        </div>
        <div style={{ fontSize: 64, fontWeight: 800, color: "#f5a623", letterSpacing: 1 }}>
          {active.value}
        </div>
      </div>
    </AbsoluteFill>
  );
}

function LowerThirdBar({
  lt,
  speaker,
}: {
  lt: LowerThird;
  speaker: SpeakerRole;
}): React.ReactElement {
  const bg = SPEAKER_ACCENT[speaker] ?? SPEAKER_ACCENT.ambassador;
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "flex-start",
        paddingBottom: 160,
        paddingLeft: 80,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          backgroundColor: bg,
          color: "#1a1a2e",
          padding: "12px 24px",
          borderRadius: 6,
        }}
      >
        <div style={{ fontSize: 28, fontWeight: "bold" }}>{lt.name}</div>
        {lt.title ? <div style={{ fontSize: 20, opacity: 0.85 }}>{lt.title}</div> : null}
      </div>
    </AbsoluteFill>
  );
}

function LocationChip({ label }: { label: string }): React.ReactElement | null {
  if (!label) return null;
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-start",
        alignItems: "flex-end",
        paddingTop: 40,
        paddingRight: 50,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          backgroundColor: "rgba(0,0,0,0.55)",
          color: "#fff",
          padding: "8px 18px",
          fontSize: 22,
          borderRadius: 4,
          letterSpacing: 0.5,
        }}
      >
        {label}
      </div>
    </AbsoluteFill>
  );
}

function TrainerFrame(): React.ReactElement {
  return (
    <AbsoluteFill
      style={{
        border: "10px solid rgba(26,84,144,0.85)",
        boxSizing: "border-box",
        pointerEvents: "none",
      }}
    >
      <AbsoluteFill
        style={{
          justifyContent: "flex-start",
          alignItems: "flex-start",
          paddingTop: 28,
          paddingLeft: 32,
          pointerEvents: "none",
        }}
      >
        <div
          style={{
            backgroundColor: "rgba(26,84,144,0.92)",
            color: "#fff",
            padding: "6px 16px",
            fontSize: 22,
            fontWeight: 700,
            borderRadius: 4,
            letterSpacing: 1,
          }}
        >
          РАЗБОР
        </div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
}

function KenBurnsImage({ src, durationSec }: { src: string; durationSec: number }): React.ReactElement {
  const frame = useCurrentFrame();
  const totalFrames = Math.max(1, Math.round(durationSec * FPS));
  // Slow zoom 1.00 → 1.06 over the scene's duration.
  const scale = interpolate(frame, [0, totalFrames], [1.0, 1.06], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  // Use CSS background-image instead of <Img> to avoid Remotion's delayRender
  // path which can hang on certain JPG decoding paths under concurrency.
  return (
    <AbsoluteFill style={{ overflow: "hidden" }}>
      <div
        style={{
          width: "100%",
          height: "100%",
          backgroundImage: `url("${src}")`,
          backgroundSize: "cover",
          backgroundPosition: "center",
          backgroundRepeat: "no-repeat",
          transform: `scale(${scale})`,
          transformOrigin: "center center",
        }}
      />
    </AbsoluteFill>
  );
}

function AvatarInset({ src }: { src: string }): React.ReactElement {
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "flex-end",
        padding: 60,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          width: "32%",
          aspectRatio: "16 / 9",
          borderRadius: 16,
          overflow: "hidden",
          boxShadow: "0 12px 32px rgba(0,0,0,0.55), 0 0 0 3px rgba(255,255,255,0.85)",
          backgroundColor: "#000",
        }}
      >
        <OffthreadVideo
          src={src}
          style={{ width: "100%", height: "100%", objectFit: "cover" }}
        />
      </div>
    </AbsoluteFill>
  );
}

function SubtitleOverlay({ text, durationSec }: { text: string; durationSec: number }): React.ReactElement | null {
  if (!text) return null;
  // News-style lower-third caption: bold, high-contrast, static-per-chunk
  // (no scrolling), 1–2 lines, large readable font. Speech is paced into
  // ~7-word chunks across the scene duration.
  const frame = useCurrentFrame();
  const t = frame / FPS;
  const words = text.split(/\s+/).filter(Boolean);
  if (words.length === 0) return null;
  const chunkSize = 7;
  const chunks: string[] = [];
  for (let i = 0; i < words.length; i += chunkSize) {
    chunks.push(words.slice(i, i + chunkSize).join(" "));
  }
  const perChunk = durationSec / chunks.length;
  const idx = Math.min(chunks.length - 1, Math.floor(t / Math.max(perChunk, 0.01)));
  const active = chunks[idx];
  if (!active) return null;
  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "center",
        paddingBottom: 70,
        paddingLeft: 60,
        paddingRight: 60,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          backgroundColor: "rgba(0,0,0,0.82)",
          color: "#fff",
          padding: "20px 36px",
          fontSize: 46,
          fontWeight: 700,
          borderRadius: 6,
          maxWidth: "78%",
          textAlign: "center",
          lineHeight: 1.25,
          borderLeft: "8px solid #f5a623",
          textShadow: "0 2px 6px rgba(0,0,0,0.7)",
        }}
      >
        {active}
      </div>
    </AbsoluteFill>
  );
}

function SceneSlide({
  scene,
  assets,
}: {
  scene: EditedScene;
  assets: Record<string, string>;
}): React.ReactElement {
  const speaker: SpeakerRole = scene.speaker ?? "ambassador";
  const location: LocationKey = scene.location ?? "premium_lounge";
  const isTrainerCutin = Boolean(scene.trainer_cutin) || speaker === "trainer";

  if (scene.type === "titre") {
    const bg = scene.emphasis_color ?? "#0f3460";
    return (
      <AbsoluteFill
        style={{
          backgroundColor: bg,
          alignItems: "center",
          justifyContent: "center",
          padding: 60,
        }}
      >
        <span
          style={{
            color: "#fff",
            fontSize: 48,
            textAlign: "center",
            lineHeight: 1.3,
            fontWeight: 600,
          }}
        >
          {scene.visual_prompt || scene.speech}
        </span>
      </AbsoluteFill>
    );
  }

  const videoSrc = assets[`avatar_${scene.idx}`];
  const bgSrc = assets[`bg_${scene.idx}`];
  const locationFallback = LOCATION_BG[location] ?? LOCATION_BG.neutral;
  const locationLabel = LOCATION_LABEL[location] ?? "";

  // Trainer cut-in keeps the previous full-screen avatar layout with frame.
  if (isTrainerCutin) {
    return (
      <AbsoluteFill style={{ backgroundColor: locationFallback }}>
        {bgSrc ? <KenBurnsImage src={bgSrc} durationSec={scene.duration_sec} /> : null}
        {videoSrc ? (
          <OffthreadVideo
            src={videoSrc}
            style={{ width: "100%", height: "100%", objectFit: "cover" }}
          />
        ) : (
          <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", padding: 60 }}>
            <span style={{ color: "#ddd", fontSize: 32, textAlign: "center" }}>{scene.speech}</span>
          </AbsoluteFill>
        )}
        <LocationChip label={locationLabel} />
        {scene.captions && scene.captions.length > 0 ? (
          <CaptionOverlay captions={scene.captions} />
        ) : (
          <SubtitleOverlay text={scene.speech ?? ""} durationSec={scene.duration_sec} />
        )}
        {scene.key_points && scene.key_points.length > 0 ? (
          <KeyPointsOverlay points={scene.key_points} durationSec={scene.duration_sec} />
        ) : null}
        {scene.number_callouts && scene.number_callouts.length > 0 ? (
          <MarkerBoard callouts={scene.number_callouts} />
        ) : null}
        {scene.lower_third ? <LowerThirdBar lt={scene.lower_third} speaker={speaker} /> : null}
        <TrainerFrame />
      </AbsoluteFill>
    );
  }

  // Dialogue scene: AI background + avatar inset bottom-right.
  return (
    <AbsoluteFill style={{ backgroundColor: locationFallback }}>
      {bgSrc ? (
        <KenBurnsImage src={bgSrc} durationSec={scene.duration_sec} />
      ) : videoSrc ? (
        // No AI background available — fall back to full-screen avatar (legacy behaviour).
        <OffthreadVideo
          src={videoSrc}
          style={{ width: "100%", height: "100%", objectFit: "cover" }}
        />
      ) : null}
      {bgSrc && videoSrc ? <AvatarInset src={videoSrc} /> : null}
      <LocationChip label={locationLabel} />
      {scene.captions && scene.captions.length > 0 ? (
        <CaptionOverlay captions={scene.captions} />
      ) : (
        <SubtitleOverlay text={scene.speech ?? ""} durationSec={scene.duration_sec} />
      )}
      {scene.key_points && scene.key_points.length > 0 ? (
        <KeyPointsOverlay points={scene.key_points} durationSec={scene.duration_sec} />
      ) : null}
      {scene.number_callouts && scene.number_callouts.length > 0 ? (
        <MarkerBoard callouts={scene.number_callouts} />
      ) : null}
      {scene.lower_third ? <LowerThirdBar lt={scene.lower_third} speaker={speaker} /> : null}
    </AbsoluteFill>
  );
}

export function Lesson({ scenePlans, assets, editPlan }: LessonProps): React.ReactElement {
  const INTRO_FRAMES = 2 * FPS;
  const OUTRO_FRAMES = 2 * FPS;
  const introTitle = editPlan?.intro_title ?? "Контент-завод";
  const outroCta = editPlan?.outro_cta ?? "Конец урока";
  const scenes: EditedScene[] = (editPlan?.scenes as EditedScene[]) ?? (scenePlans as EditedScene[]);

  let offset = INTRO_FRAMES;

  return (
    <AbsoluteFill>
      {editPlan?.bgm ? (
        <Audio src={editPlan.bgm.track} volume={editPlan.bgm.volume ?? 0.15} />
      ) : null}

      <Sequence from={0} durationInFrames={INTRO_FRAMES}>
        <IntroSlide title={introTitle} />
      </Sequence>

      {scenes.map((scene) => {
        const durationInFrames = Math.max(1, Math.round(scene.duration_sec * FPS));
        const from = offset;
        // Default fade is longer (0.9s) so the cross-fade between scenes is
        // clearly visible — a 0.4s default flashes by too quickly.
        const transitionDurationSec = scene.transition_duration_sec ?? 0.9;
        const transition = scene.transition_in ?? "fade";
        // Overlap subsequent sequences by the transition duration so the
        // FadeWrapper of scene N+1 (which fades in from 0) cross-fades with
        // the fading-out tail of scene N instead of leaving a black flash.
        const overlap = transition === "fade"
          ? Math.min(Math.round(transitionDurationSec * FPS), Math.floor(durationInFrames / 2))
          : 0;
        offset += Math.max(1, durationInFrames - overlap);
        return (
          <Sequence key={scene.idx} from={from} durationInFrames={durationInFrames}>
            <FadeWrapper
              durationSec={scene.duration_sec}
              transition={transition}
              transitionDurationSec={transitionDurationSec}
            >
              <SceneSlide scene={scene} assets={assets} />
            </FadeWrapper>
          </Sequence>
        );
      })}

      <Sequence from={offset} durationInFrames={OUTRO_FRAMES}>
        <OutroSlide cta={outroCta} />
      </Sequence>
    </AbsoluteFill>
  );
}
