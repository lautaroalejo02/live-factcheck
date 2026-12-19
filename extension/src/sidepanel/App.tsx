import { useEffect, useRef, useState } from "react";

import { startTabCapture, type CaptureHandle } from "../capture/tabCapture";
import { DEFAULT_BACKEND_URL, type AlertLane } from "../protocol";
import { SessionClient, type ConnectionState } from "../session";
import { COPY } from "./copy";
import { isActiveSession } from "./Masthead";
import { PanelView } from "./PanelView";
import { INITIAL_PANEL, applyEvent } from "./state";

type Start = "replay" | "live";

function captureErrorMessage(error: unknown): string {
  const raw = error instanceof Error ? error.message : "";
  // Chrome only lets tabCapture run on the tab where the extension icon was clicked.
  if (/activeTab|not been invoked|cannot be captured/i.test(raw)) {
    return COPY.captureNotInvoked;
  }
  return raw || COPY.captureFailed;
}

export function App() {
  const [url, setUrl] = useState(DEFAULT_BACKEND_URL);
  const [draft, setDraft] = useState(DEFAULT_BACKEND_URL);
  // Never "offline" before the first attempt, so the panel does not flash the failure alert.
  const [connection, setConnection] = useState<ConnectionState>("connecting");
  const [attempt, setAttempt] = useState(0);
  const [serverOpen, setServerOpen] = useState(false);
  const [panel, setPanel] = useState(INITIAL_PANEL);
  const [lane, setLane] = useState<AlertLane>("fact_check");
  const clientRef = useRef<SessionClient | null>(null);
  const captureRef = useRef<CaptureHandle | null>(null);
  // A start waiting for a fresh socket to open.
  const pendingRef = useRef<Start | null>(null);
  const previousSession = useRef(panel.sessionState);

  function stopCapture() {
    captureRef.current?.stop();
    captureRef.current = null;
  }

  function openClient(target: string) {
    clientRef.current?.close();
    const client = new SessionClient(
      target,
      (event) => {
        if (clientRef.current === client) {
          setPanel((current) => applyEvent(current, event));
        }
      },
      (state) => {
        if (clientRef.current !== client) {
          return;
        }
        setConnection(state);
        if (state === "offline") {
          pendingRef.current = null;
        }
        if (state === "open") {
          const start = pendingRef.current;
          pendingRef.current = null;
          if (start === "replay") {
            client.replay();
          } else if (start === "live") {
            client.startLive();
          }
        }
      },
    );
    clientRef.current = client;
    client.connect();
  }

  useEffect(() => {
    openClient(url);
    return () => {
      pendingRef.current = null;
      stopCapture();
      clientRef.current?.close();
      clientRef.current = null;
    };
    // `openClient` only reads refs and state setters, so it stays out of the deps.
  }, [url, attempt]);

  // Connection and session status stay separate. A session cannot outlive its socket,
  // so a drop ends the live one locally and keeps what it already found.
  useEffect(() => {
    if (connection === "offline") {
      stopCapture();
      setServerOpen(true);
      setPanel((current) =>
        isActiveSession(current.sessionState)
          ? applyEvent(current, { type: "session.status", state: "stopped" })
          : current,
      );
    } else if (connection === "open") {
      setServerOpen(false);
    }
  }, [connection]);

  // Release the tab when the server ends a live session on its own.
  useEffect(() => {
    const was = previousSession.current;
    previousSession.current = panel.sessionState;
    if (isActiveSession(was) && !isActiveSession(panel.sessionState)) {
      stopCapture();
    }
  }, [panel.sessionState]);

  function applyUrl() {
    const next = draft.trim() || DEFAULT_BACKEND_URL;
    setDraft(next);
    if (next !== url) {
      setUrl(next);
    } else if (connection === "offline") {
      setAttempt((count) => count + 1);
    }
  }

  // A socket that already ran a session is spent: the backend refuses a second replay on it.
  const spent = panel.sessionState !== "idle";

  function startOnFreshSocket(start: Start) {
    pendingRef.current = start;
    setPanel(INITIAL_PANEL);
    openClient(url);
  }

  function replay() {
    if (spent) {
      startOnFreshSocket("replay");
    } else {
      clientRef.current?.replay();
    }
  }

  async function armCapture() {
    setPanel((current) => ({ ...current, error: null }));
    stopCapture();
    try {
      // Capture first. A live session without audio leaves an idle Scribe socket open.
      captureRef.current = await startTabCapture((pcm, timestampMs) => {
        clientRef.current?.sendPcm(pcm, timestampMs);
      });
      if (spent) {
        startOnFreshSocket("live");
      } else {
        clientRef.current?.startLive();
      }
    } catch (error) {
      const message = captureErrorMessage(error);
      setPanel((current) => ({ ...current, error: message }));
    }
  }

  function stopAll() {
    stopCapture();
    clientRef.current?.stop();
  }

  return (
    <PanelView
      panel={panel}
      connection={connection}
      lane={lane}
      onLane={setLane}
      serverOpen={serverOpen}
      onToggleServer={() => setServerOpen((open) => !open)}
      draft={draft}
      onDraft={setDraft}
      onApplyUrl={applyUrl}
      onCapture={() => void armCapture()}
      onReplay={replay}
      onStop={stopAll}
    />
  );
}
