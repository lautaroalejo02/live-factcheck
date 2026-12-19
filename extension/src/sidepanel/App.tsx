import { useController } from "../bridge/useController";
import { ConnectedPanel } from "../views/ConnectedPanel";

/**
 * The side panel is a view over the offscreen engine, like the overlay. It is the
 * fallback where an overlay cannot be injected (chrome:// pages, the Web Store, PDFs).
 */
export function App() {
  const controller = useController();
  return <ConnectedPanel controller={controller} />;
}
