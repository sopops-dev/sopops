import { createFileRoute } from "@tanstack/react-router";
import { ControlsView } from "@/components/controls";

export const Route = createFileRoute("/w/$ws/controls")({ component: ControlsView });
