export type SceneType = "avatar" | "titre";
export type TransitionType = "cut" | "fade";
export type SpeakerRole = "ambassador" | "partner" | "trainer" | "narrator";
export type LocationKey =
  | "premium_lounge"
  | "tobacco_boutique"
  | "specialty_tobacco_shop"
  | "trainer_studio"
  | "neutral";

export interface ScenePlan {
  idx: number;
  type: SceneType;
  speech: string;
  visual_prompt: string;
  duration_sec: number;
  speaker?: SpeakerRole;
  role_label?: string;
  location?: LocationKey;
}

export interface Caption {
  text: string;
  from_sec: number;
  to_sec: number;
}

export interface LowerThird {
  name: string;
  title?: string;
}

export interface KeyPoint {
  text: string;
  from_sec?: number;
  to_sec?: number;
}

export interface NumberCallout {
  label: string;
  value: string;
  from_sec: number;
  to_sec: number;
}

export interface EditedScene extends ScenePlan {
  transition_in?: TransitionType;
  transition_duration_sec?: number;
  captions?: Caption[];
  key_points?: KeyPoint[];
  number_callouts?: NumberCallout[];
  lower_third?: LowerThird | null;
  emphasis_color?: string | null;
  trainer_cutin?: boolean;
  background_image_key?: string | null;
  chapter_idx?: number;
}

export interface BGM {
  track: string;
  volume: number;
}

export interface Chapter {
  idx: number;
  title: string;
  summary?: string;
}

export interface EditPlan {
  scenes: EditedScene[];
  intro_title: string;
  outro_cta: string;
  bgm?: BGM | null;
  chapters?: Chapter[];
}

export interface LessonProps {
  scenePlans: (ScenePlan | EditedScene)[];
  assets: Record<string, string>;
  editPlan?: EditPlan | null;
}
