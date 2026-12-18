import { useEffect, useRef, useState } from "react";

import { startTabCapture, type CaptureHandle } from "../capture/tabCapture";
import { DEFAULT_BACKEND_URL, type AlertLane } from "../protocol";
import { SessionClient, type ConnectionState } from "../session";
import { AlertList } from "./AlertList";
import { COPY, sessionLabel } from "./copy";
import { INITIAL_PANEL, applyEvent } from "./state";
import { Transcript } from "./Transcript";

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
  const [connection, setConnection] = useState<ConnectionState>("offline");
  const [panel, setPanel] = useState(INITIAL_PANEL);
  const [lane, setLane] = useState<AlertLane>("fact_check");
  const [capturing, setCapturing] = useState(false);
  const clientRef = useRef<SessionClient | null>(null);
  const captureRef = useRef<CaptureHandle | null>(null);

  useEffect(() => {
    const client = new SessionClient(
      url,
      (event) => setPanel((current) => applyEvent(current, event)),
      setConnection,
    );
    clientRef.current = client;
    client.connect();
    return () => {
      captureRef.current?.stop();
      captureRef.current = null;
      client.close();
    };
  }, [url]);

  async function armCapture() {
    setPanel((current) => ({ ...current, error: null }));
    try {
      // Capture first. A live session without audio leaves an idle Scribe socket open.
      const handle = await startTabCapture((pcm, timestampMs) => {
        clientRef.current?.sendPcm(pcm, timestampMs);
      });
      captureRef.current = handle;
      clientRef.current?.startLive();
      setCapturing(true);
    } catch (error) {
      const message = captureErrorMessage(error);
      setPanel((current) => ({ ...current, error: message }));
      setCapturing(false);
    }
  }

  function stopAll() {
    captureRef.current?.stop();
    captureRef.current = null;
    setCapturing(false);
    clientRef.current?.stop();
  }

  return (
    <div className="app">
      <header className="top">
        <div>
          <p className="kicker">{COPY.kicker}</p>
          <h1>{COPY.title}</h1>
        </div>
        <span className={`pill ${connection}`}>{COPY.connection[connection]}</span>
      </header>
      <label className="url">
        {COPY.backend}
        <input
          value={draft}
          spellCheck={false}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={() => {
            const next = draft.trim() || DEFAULT_BACKEND_URL;
            setDraft(next);
            setUrl(next);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.currentTarget.blur();
            }
          }}
        />
      </label>
      <div className="controls">
        <button type="button" onClick={() => clientRef.current?.replay()} disabled={connection !== "open"}>
          {COPY.replay}
        </button>
        <button type="button" onClick={() => void armCapture()} disabled={connection !== "open" || capturing}>
          {COPY.capture}
        </button>
        <button type="button" className="quiet" onClick={stopAll}>
          {COPY.stop}
        </button>
      </div>
      <p className="status">
        {sessionLabel(panel.sessionState)}
        {panel.detail ? ` — ${panel.detail}` : ""}
      </p>
      {panel.error ? <p className="banner">{panel.error}</p> : null}
      <Transcript lines={panel.lines} />
      <AlertList alerts={panel.alerts} lane={lane} onLane={setLane} />
      <footer>{COPY.footer}</footer>
    </div>
  );
}
