/**
 * Routes between views (overlay, side panel) and the offscreen engine, injects the
 * overlay on an action click, and asks for tab-capture stream ids. Holds no session
 * state: the offscreen document is the single source of truth.
 */
import {
  ENGINE_PORT,
  OFFSCREEN_PATH,
  UI_PORT,
  type EngineCommand,
  type EngineMessage,
  type ViewCommand,
  type ViewMessage,
} from "../bridge/messages";

// The action click is handled here, not by `openPanelOnActionClick`. Chrome grants
// `activeTab` for a tab only when the click reaches the extension as an event, and
// both `scripting.executeScript` and `tabCapture.getMediaStreamId` need that grant.
void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: false });

// ---------------------------------------------------------------------------
// Overlay injection

/** Pages where Chrome never lets an extension inject, even with `activeTab`. */
function canInject(url: string | undefined): boolean {
  if (!url) {
    return false;
  }
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:" && parsed.protocol !== "file:") {
    return false;
  }
  const webStore =
    parsed.hostname === "chromewebstore.google.com" ||
    (parsed.hostname === "chrome.google.com" && parsed.pathname.startsWith("/webstore"));
  if (webStore) {
    return false;
  }
  // The built-in PDF viewer is a plugin frame that takes no content script.
  return !parsed.pathname.toLowerCase().endsWith(".pdf");
}

function openSidePanel(windowId: number): void {
  chrome.sidePanel.open({ windowId }).catch((error: unknown) => {
    console.warn("Live Factcheck: could not open the side panel", error);
  });
}

chrome.action.onClicked.addListener((tab) => {
  const { id: tabId, windowId } = tab;
  if (tabId === undefined) {
    return;
  }
  // `sidePanel.open` needs the user gesture, so decide synchronously, before any await.
  if (!canInject(tab.url)) {
    openSidePanel(windowId);
    return;
  }
  void toggleOverlay(tabId).catch((error: unknown) => {
    console.warn("Live Factcheck: overlay injection failed, falling back to the side panel", error);
    // Best effort: the gesture may have expired by now.
    openSidePanel(windowId);
  });
});

async function toggleOverlay(tabId: number): Promise<void> {
  // A live overlay toggles itself and returns true. A missing or orphaned one returns false.
  const [probe] = await chrome.scripting.executeScript({
    target: { tabId },
    func: () => {
      const overlay = (globalThis as { __liveFactcheckOverlay?: { toggle: () => boolean } }).__liveFactcheckOverlay;
      return overlay ? overlay.toggle() : false;
    },
  });
  if (probe?.result === true) {
    return;
  }
  await chrome.scripting.executeScript({ target: { tabId }, files: ["overlay.js"] });
}

// ---------------------------------------------------------------------------
// Offscreen engine

let enginePort: chrome.runtime.Port | null = null;
let engineOutbox: EngineCommand[] = [];
let creating: Promise<void> | null = null;

async function ensureOffscreen(): Promise<void> {
  const url = chrome.runtime.getURL(OFFSCREEN_PATH);
  const contexts = await chrome.runtime.getContexts({
    contextTypes: [chrome.runtime.ContextType.OFFSCREEN_DOCUMENT],
    documentUrls: [url],
  });
  if (contexts.length > 0) {
    return;
  }
  creating ??= chrome.offscreen
    .createDocument({
      url: OFFSCREEN_PATH,
      reasons: [chrome.offscreen.Reason.USER_MEDIA],
      justification: "Capture tab audio and stream it to the local fact-check server.",
    })
    .finally(() => {
      creating = null;
    });
  await creating;
}

function toEngine(command: EngineCommand): void {
  if (enginePort) {
    enginePort.postMessage(command);
    return;
  }
  engineOutbox.push(command);
  ensureOffscreen().catch((error: unknown) => {
    console.error("Live Factcheck: could not create the offscreen document", error);
  });
}

function onEngineMessage(message: EngineMessage): void {
  if (message.kind === "snapshot" && message.to) {
    views.get(message.to)?.port.postMessage(message satisfies ViewMessage);
    return;
  }
  for (const view of views.values()) {
    view.port.postMessage(message satisfies ViewMessage);
  }
}

function attachEngine(port: chrome.runtime.Port): void {
  enginePort?.disconnect();
  enginePort = port;
  port.onMessage.addListener(onEngineMessage);
  port.onDisconnect.addListener(() => {
    if (enginePort === port) {
      enginePort = null;
    }
  });
  const pending = engineOutbox;
  engineOutbox = [];
  for (const command of pending) {
    port.postMessage(command);
  }
}

// ---------------------------------------------------------------------------
// Views

interface View {
  port: chrome.runtime.Port;
  /** The overlay's tab. Null for the side panel. */
  tabId: number | null;
}

const views = new Map<string, View>();

function attachView(port: chrome.runtime.Port): void {
  const id = crypto.randomUUID();
  const tabId = port.sender?.tab?.id ?? null;
  views.set(id, { port, tabId });
  port.postMessage({ kind: "hello", tabId } satisfies ViewMessage);
  port.onMessage.addListener((command: ViewCommand) => onViewCommand(id, command));
  port.onDisconnect.addListener(() => {
    views.delete(id);
  });
  toEngine({ cmd: "attach", to: id });
}

function onViewCommand(id: string, command: ViewCommand): void {
  const view = views.get(id);
  if (!view) {
    return;
  }
  switch (command.cmd) {
    case "snapshot":
      toEngine({ cmd: "snapshot", to: id });
      return;
    case "capture":
      void requestCapture(view.tabId);
      return;
    case "stop":
    case "replay":
    case "retry":
      toEngine({ cmd: command.cmd });
      return;
    case "url":
      toEngine({ cmd: "url", url: command.url });
      return;
    default:
      return;
  }
}

async function resolveTargetTab(tabId: number | null): Promise<chrome.tabs.Tab | undefined> {
  if (tabId !== null) {
    return chrome.tabs.get(tabId);
  }
  // The side panel has no tab of its own, so use the tab the user is looking at.
  const [active] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  return active;
}

function getStreamId(targetTabId: number): Promise<string> {
  return new Promise((resolve, reject) => {
    chrome.tabCapture.getMediaStreamId({ targetTabId }, (streamId) => {
      const runtimeError = chrome.runtime.lastError;
      if (runtimeError || !streamId) {
        reject(new Error(runtimeError?.message ?? "tabCapture did not return a stream id."));
        return;
      }
      resolve(streamId);
    });
  });
}

async function requestCapture(tabId: number | null): Promise<void> {
  try {
    const tab = await resolveTargetTab(tabId);
    if (tab?.id === undefined) {
      throw new Error("No active tab.");
    }
    // No `consumerTabId`: the id is consumed by the offscreen document, an extension page.
    const streamId = await getStreamId(tab.id);
    toEngine({ cmd: "capture.start", tabId: tab.id, title: tab.title ?? "", streamId });
  } catch (error) {
    toEngine({ cmd: "capture.fail", error: error instanceof Error ? error.message : String(error) });
  }
}

chrome.runtime.onConnect.addListener((port) => {
  if (port.name === ENGINE_PORT) {
    attachEngine(port);
  } else if (port.name === UI_PORT) {
    attachView(port);
  }
});

// Backup for the stream's own `ended` event: a closed captured tab ends the session.
chrome.tabs.onRemoved.addListener((tabId) => {
  if (enginePort) {
    enginePort.postMessage({ cmd: "tab.gone", tabId } satisfies EngineCommand);
  }
});
