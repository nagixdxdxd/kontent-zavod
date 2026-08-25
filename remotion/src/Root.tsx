import React from "react";
import { Composition, registerRoot } from "remotion";
import { Lesson } from "./Lesson";
import { LessonProps, ScenePlan } from "./types";

const DEFAULT_SCENE: ScenePlan = {
  idx: 0,
  type: "avatar",
  speech: "Добро пожаловать в урок!",
  visual_prompt: "",
  duration_sec: 10,
};

const DEFAULT_PROPS: LessonProps = {
  scenePlans: [DEFAULT_SCENE],
  assets: {},
  editPlan: null,
};

const FPS = 30;

function totalFrames(props: LessonProps): number {
  const sceneSecs = props.scenePlans.reduce((s, sc) => s + sc.duration_sec, 0);
  return Math.round((4 + sceneSecs) * FPS); // 2s intro + scenes + 2s outro
}

export function RemotionRoot(): React.ReactElement {
  return (
    <Composition
      id="Lesson"
      component={Lesson}
      durationInFrames={totalFrames(DEFAULT_PROPS)}
      fps={FPS}
      width={1920}
      height={1080}
      defaultProps={DEFAULT_PROPS}
      calculateMetadata={async ({ props }) => ({
        durationInFrames: totalFrames(props),
      })}
    />
  );
}

registerRoot(RemotionRoot);
