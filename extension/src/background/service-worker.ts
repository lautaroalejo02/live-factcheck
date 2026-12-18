chrome.runtime.onInstalled.addListener(() => {
  void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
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
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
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
