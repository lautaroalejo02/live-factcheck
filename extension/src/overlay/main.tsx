/**
 * Overlay content script. Injected by the service worker with
 * `chrome.scripting.executeScript` when the action is clicked; never declared
 * statically. Built as one classic IIFE (see vite.config.ts) because injected files
 * cannot be ES modules. It opens no network connection: all state comes over a
 * `chrome.runtime` port from the service worker.
 */
import { StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";

import { OverlayHost, loadLayout } from "./host";
import shellCss from "./overlay.css?inline";
import { createMemory } from "./memory";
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
 * The widget paints its own surfaces and defines its own tokens, so the host carries
 * only a reset. Dark and left to right whatever the page says; `all: initial` keeps
 * page fonts, colors and direction from leaking in.
 */
function shadowCss(): string {
  return [":host { all: initial; color-scheme: dark; direction: ltr; }", shellCss].join("\n");
}

async function boot(): Promise<void> {
  const layout = await loadLayout();
  const host = new OverlayHost(shadowCss(), layout);
  const memory = createMemory(layout.collapsed);
  let root: Root | null = null;

  function show() {
    host.setVisible(true);
    if (!root) {
      root = createRoot(host.mount);
      root.render(
        <StrictMode>
          <OverlayApp host={host} memory={memory} onClose={hide} />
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
