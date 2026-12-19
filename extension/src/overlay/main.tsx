/**
 * Overlay content script. Injected by the service worker with
 * `chrome.scripting.executeScript` when the action is clicked; never declared
 * statically. Built as one classic IIFE (see vite.config.ts) because injected files
 * cannot be ES modules. It opens no network connection: all state comes over a
 * `chrome.runtime` port from the service worker.
 */
import { StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";

import panelCss from "../sidepanel/styles.css?inline";
import { OverlayHost, loadLayout } from "./host";
import shellCss from "./overlay.css?inline";
import { OverlayApp } from "./OverlayApp";

interface OverlayHandle {
  /** Show or hide. Returns false when this instance is orphaned and should be replaced. */
  toggle: () => boolean;
}

declare global {
  // eslint-disable-next-line no-var
  var __liveFactcheckOverlay: OverlayHandle | undefined;
}

function runtimeAlive(): boolean {
  try {
    return Boolean(chrome.runtime?.id);
  } catch {
    return false;
  }
}

/**
 * The panel sheet targets `:root`; inside a shadow root that is the host. The host
 * itself stays transparent so only the card or pill paints.
 */
function shadowCss(): string {
  return [
    ":host { all: initial; }",
    panelCss.replaceAll(":root", ":host"),
    ":host { background: transparent; }",
    shellCss,
  ].join("\n");
}

async function boot(): Promise<void> {
  const layout = await loadLayout();
  const host = new OverlayHost(shadowCss(), layout);
  let root: Root | null = null;

  function show() {
    host.setVisible(true);
    if (!root) {
      root = createRoot(host.mount);
      root.render(
        <StrictMode>
          <OverlayApp host={host} initialCollapsed={layout.collapsed} onClose={hide} />
        </StrictMode>,
      );
    }
  }

  // Hiding unmounts the view and drops its port. The session lives in the offscreen
  // document, so it keeps running; the next show gets a fresh snapshot.
  function hide() {
    root?.unmount();
    root = null;
    host.setVisible(false);
  }

  function destroy() {
    hide();
    host.destroy();
    globalThis.__liveFactcheckOverlay = undefined;
  }

  globalThis.__liveFactcheckOverlay = {
    toggle() {
      if (!runtimeAlive()) {
        destroy();
        return false;
      }
      if (host.visible) {
        hide();
      } else {
        show();
      }
      return true;
    },
  };

  host.attach();
  show();
}

if (!globalThis.__liveFactcheckOverlay) {
  void boot();
}
