// The team's primary call platform: guides onboarding and highlights the recommended setup.
// Every integration stays visible and usable regardless of the choice.
import type { PlatformsOut } from "./api";
import { useAuth } from "./auth";

export type NativePlatform = PlatformsOut["shown"][number];
export type PrimaryPlatform = NonNullable<PlatformsOut["primary"]>;

export const ALL_PLATFORMS: NativePlatform[] = ["livekit", "elevenlabs", "vapi"];

export function primaryPlatformLabel(platform: PrimaryPlatform | null | undefined): string {
  if (platform === "livekit") return "LiveKit";
  if (platform === "elevenlabs") return "ElevenLabs";
  if (platform === "vapi") return "Vapi";
  if (platform === "otel") return "Other or custom stack";
  return "";
}

export function isNativePlatform(platform: string | null | undefined): platform is NativePlatform {
  return platform === "livekit" || platform === "elevenlabs" || platform === "vapi";
}

export type Platforms = {
  /** The team's single primary call platform, or null while unset. */
  primary: PrimaryPlatform | null;
  /** Single-item list when set, empty list for a legacy multi-platform org, or null before anyone has picked. */
  selected: PrimaryPlatform[] | null;
  /** True when a legacy org had multiple platforms selected and an owner or admin has not picked one primary yet. */
  legacyUnresolved: boolean;
  /** Always every native platform so no integration is hidden. */
  shown: NativePlatform[];
  /** Default platform for new SOP agents (native platforms only). */
  defaultAgentPlatform: NativePlatform;
};

export function platformsOf(p: PlatformsOut | null | undefined): Platforms {
  const selected = p?.selected ?? null;
  const primary = p?.primary ?? null;
  return {
    primary,
    selected,
    legacyUnresolved: selected !== null && primary === null,
    shown: ALL_PLATFORMS,
    defaultAgentPlatform: isNativePlatform(primary) ? primary : "livekit",
  };
}

export function usePlatforms(): Platforms {
  return platformsOf(useAuth().data?.platforms);
}

/** "LiveKit, ElevenLabs or Vapi", for copy. */
export function listNames(names: string[], last = "or"): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} ${last} ${names[names.length - 1]}`;
}
