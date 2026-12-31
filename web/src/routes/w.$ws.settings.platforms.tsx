import { createFileRoute } from "@tanstack/react-router";
import { RuntimePanels } from "@/components/runtime";
import { SectionHead } from "@/components/settings";
import { PrimaryCallPlatform } from "@/components/setup";

export const Route = createFileRoute("/w/$ws/settings/platforms")({ component: Platforms });

function Platforms() {
  return (
    <>
      <SectionHead title="Connect your agents to sopops">
        LiveKit, ElevenLabs and Vapi include native integrations. Any other stack can send calls through OpenTelemetry or post finished transcripts. Every
        connection stays available regardless of your primary choice.
      </SectionHead>
      <PrimaryCallPlatform />
      <RuntimePanels />
    </>
  );
}
