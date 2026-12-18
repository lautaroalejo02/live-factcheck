// The panel is opened from `action.onClicked`, not by `openPanelOnActionClick`.
// Chrome grants `activeTab` for a tab only when the click reaches the extension
// as an event, and `tabCapture.getMediaStreamId` refuses a tab without that grant.
void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: false });

chrome.action.onClicked.addListener((tab) => {
  if (tab.windowId === undefined) {
    return;
  }
  // Must run inside the click handler: `sidePanel.open` needs the user gesture.
  void chrome.sidePanel.open({ windowId: tab.windowId });
});

interface CaptureRequest {
  type?: string;
}

interface CaptureResponse {
  ok: boolean;
  streamId?: string;
  tabId?: number;
  error?: string;
}

chrome.runtime.onMessage.addListener((message: CaptureRequest, _sender, sendResponse) => {
  if (message?.type !== "capture.getStreamId") {
    return false;
  }
  // A service worker has no window of its own, so ask for the window the user is in.
  chrome.tabs.query({ active: true, lastFocusedWindow: true }, (tabs) => {
    const tabId = tabs[0]?.id;
    if (tabId === undefined) {
      sendResponse({ ok: false, error: "No hay una pestaña activa." } satisfies CaptureResponse);
      return;
    }
    chrome.tabCapture.getMediaStreamId({ targetTabId: tabId }, (streamId) => {
      const runtimeError = chrome.runtime.lastError;
      if (runtimeError || !streamId) {
        sendResponse({
          ok: false,
          error: runtimeError?.message ?? "tabCapture no devolvió un stream.",
        } satisfies CaptureResponse);
        return;
      }
      sendResponse({ ok: true, streamId, tabId } satisfies CaptureResponse);
    });
  });
  return true;
});
