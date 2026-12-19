import { applyAction, INITIAL_CONTROLLER, isActiveSession, pushCoalesced } from "../bridge/controllerState";
import type { Action, ControllerState, EngineCommand, EngineMessage } from "../bridge/messages";
import { startTabCapture, type CaptureHandle } from "../capture/tabCapture";
import { DEFAULT_BACKEND_URL } from "../protocol";
import { SessionClient, type ConnectionState } from "../session";
import { COPY } from "../sidepanel/copy";

type Start = "replay" | "live";

/** Batch window for actions sent to views. Bounds the message rate during a busy session. */
const FLUSH_MS = 100;

function captureErrorMessage(error: unknown): string {
  const raw = error instanceof Error ? error.message : typeof error === "string" ? error : "";
  // Chrome only lets tabCapture run on a tab where the extension icon was clicked.
  if (/activeTab|not been invoked|cannot be captured|Chrome pages/i.test(raw)) {
    return COPY.captureNotInvoked;
  }
  return raw || COPY.captureFailed;
}

/**
 * The single source of truth. Owns the backend socket, the tab capture, and the
 * controller state. Every change goes through `dispatch`, which applies it here and
 * queues the same action for the views.
 */
export class Engine {
  private state: ControllerState = INITIAL_CONTROLLER;
  private seq = 0;
  private queue: Action[] = [];
  private flushTimer: ReturnType<typeof setTimeout> | null = null;
  private client: SessionClient | null = null;
  private capture: CaptureHandle | null = null;
  /** A start waiting for a fresh socket to open. */
  private pending: Start | null = null;
  /** Bumped by every capture start or stop, so a slow `getUserMedia` cannot win a race. */
  private captureToken = 0;

  constructor(private readonly post: (message: EngineMessage) => void) {}

  start(): void {
    this.openClient(this.state.url);
  }

  /** Re-send everything, for example after the service worker restarted. */
  broadcastSnapshot(): void {
    this.sendSnapshot(undefined);
  }

  handle(command: EngineCommand): void {
    switch (command.cmd) {
      case "attach":
        // Opening a view is a fresh attempt, the way opening the old side panel was.
        if (this.state.connection === "offline") {
          this.openClient(this.state.url);
        }
        this.sendSnapshot(command.to);
        return;
      case "snapshot":
        this.sendSnapshot(command.to);
        return;
      case "capture.start":
        void this.armCapture(command.tabId, command.title, command.streamId);
        return;
      case "capture.fail":
        this.dispatch({ type: "panel.error", message: captureErrorMessage(command.error) });
        return;
      case "stop":
        this.stopAll();
        return;
      case "replay":
        this.replay();
        return;
      case "url":
        this.applyUrl(command.url);
        return;
      case "retry":
        if (this.state.connection === "offline") {
          this.openClient(this.state.url);
        }
        return;
      case "tab.gone":
        if (this.state.capture?.tabId === command.tabId) {
          this.endCapturedSession();
        }
        return;
      default:
        return;
    }
  }

  private dispatch(action: Action): void {
    const before = this.state;
    this.state = applyAction(before, action);
    if (!pushCoalesced(this.queue, action)) {
      this.seq += 1;
    }
    this.scheduleFlush();
    this.afterTransition(before, this.state);
  }

  /**
   * Side effects of a state change. A session cannot outlive its socket, so a drop
   * ends the live one locally and keeps what it already found. A session the server
   * ends on its own releases the tab.
   */
  private afterTransition(before: ControllerState, after: ControllerState): void {
    if (before.connection !== "offline" && after.connection === "offline") {
      this.pending = null;
      this.stopCapture();
      if (isActiveSession(this.state.panel.sessionState)) {
        this.dispatch({ type: "event", event: { type: "session.status", state: "stopped" } });
      }
      return;
    }
    if (isActiveSession(before.panel.sessionState) && !isActiveSession(after.panel.sessionState)) {
      this.stopCapture();
    }
  }

  private scheduleFlush(): void {
    if (this.flushTimer === null) {
      this.flushTimer = setTimeout(() => this.flush(), FLUSH_MS);
    }
  }

  private flush(): void {
    if (this.flushTimer !== null) {
      clearTimeout(this.flushTimer);
      this.flushTimer = null;
    }
    if (this.queue.length === 0) {
      return;
    }
    const actions = this.queue;
    this.queue = [];
    this.post({ kind: "actions", first: this.seq - actions.length + 1, actions });
  }

  private sendSnapshot(to: string | undefined): void {
    // Flush first: a queued action may still be replaced by a newer partial under the
    // same seq, and a snapshot must never claim a seq whose content can still change.
    this.flush();
    this.post({ kind: "snapshot", seq: this.seq, state: this.state, ...(to ? { to } : {}) });
  }

  private openClient(target: string): void {
    this.client?.close();
    const client = new SessionClient(
      target,
      (event) => {
        if (this.client !== client || event.type === "audio.ack") {
          return;
        }
        this.dispatch({ type: "event", event });
      },
      (connection) => {
        if (this.client === client) {
          this.onConnection(client, connection);
        }
      },
    );
    this.client = client;
    client.connect();
  }

  private onConnection(client: SessionClient, connection: ConnectionState): void {
    if (connection === "open") {
      const start = this.pending;
      this.pending = null;
      this.dispatch({ type: "connection", state: connection });
      if (start === "replay") {
        client.replay();
      } else if (start === "live") {
        client.startLive();
      }
      return;
    }
    if (connection !== this.state.connection) {
      this.dispatch({ type: "connection", state: connection });
    }
  }

  private applyUrl(raw: string): void {
    const next = raw.trim() || DEFAULT_BACKEND_URL;
    if (next !== this.state.url) {
      this.dispatch({ type: "url", url: next });
      this.openClient(next);
    } else if (this.state.connection === "offline") {
      // Retry on the same URL while offline.
      this.openClient(next);
    }
  }

  /** A socket that already ran a session is spent: the backend refuses a second replay on it. */
  private get spent(): boolean {
    return this.state.panel.sessionState !== "idle";
  }

  private startOnFreshSocket(start: Start): void {
    this.pending = start;
    this.dispatch({ type: "panel.reset" });
    this.openClient(this.state.url);
  }

  private replay(): void {
    if (this.spent) {
      this.startOnFreshSocket("replay");
    } else {
      this.client?.replay();
    }
  }

  private async armCapture(tabId: number, title: string, streamId: string): Promise<void> {
    const token = ++this.captureToken;
    // Moving capture to another tab mid-session swaps the audio source and keeps the session.
    const moving = this.state.panel.sessionState === "listening" && this.capture !== null;
    this.dispatch({ type: "panel.error", message: null });
    this.releaseStream();
    let handle: CaptureHandle;
    try {
      // Capture first. A live session without audio leaves an idle Scribe socket open.
      handle = await startTabCapture(
        streamId,
        (pcm, timestampMs) => this.client?.sendPcm(pcm, timestampMs),
        () => {
          if (this.capture === handle) {
            this.endCapturedSession();
          }
        },
      );
    } catch (error) {
      if (token === this.captureToken) {
        if (moving) {
          // The old stream is already released; a live session without audio is useless.
          this.endCapturedSession();
        } else {
          this.dispatch({ type: "capture", capture: null });
        }
        this.dispatch({ type: "panel.error", message: captureErrorMessage(error) });
      }
      return;
    }
    if (token !== this.captureToken) {
      handle.stop();
      return;
    }
    this.capture = handle;
    this.dispatch({ type: "capture", capture: { tabId, title } });
    if (moving) {
      return;
    }
    if (this.spent) {
      this.startOnFreshSocket("live");
    } else {
      this.client?.startLive();
    }
  }

  /** The captured tab closed or its stream ended: stop the session cleanly. */
  private endCapturedSession(): void {
    this.pending = null;
    this.stopCapture();
    if (isActiveSession(this.state.panel.sessionState)) {
      this.client?.stop();
    }
  }

  private releaseStream(): void {
    this.capture?.stop();
    this.capture = null;
  }

  private stopCapture(): void {
    this.captureToken += 1;
    this.releaseStream();
    if (this.state.capture !== null) {
      this.dispatch({ type: "capture", capture: null });
    }
  }

  private stopAll(): void {
    this.stopCapture();
    this.client?.stop();
  }
}
