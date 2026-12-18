import type { AudioChunk, ClientMessage, ServerEvent, SessionStart, SessionStop } from "./protocol";

export type ConnectionState = "offline" | "connecting" | "open";

const AUDIO_QUEUE_LIMIT = 20;

export class SessionClient {
  private socket: WebSocket | null = null;
  private sessionId: string | null = null;
  private seq = 0;
  private acceptAudio = false;
  private queue: AudioChunk[] = [];

  constructor(
    private url: string,
    private onEvent: (event: ServerEvent) => void,
    private onConnection: (state: ConnectionState) => void,
  ) {}

  connect(): void {
    this.close();
    this.acceptAudio = false;
    this.queue = [];
    this.onConnection("connecting");
    const socket = new WebSocket(this.url);
    this.socket = socket;
    socket.addEventListener("open", () => {
      if (this.socket === socket) {
        this.onConnection("open");
      }
    });
    socket.addEventListener("error", () => {
      if (this.socket === socket) {
        this.onConnection("offline");
      }
    });
    socket.addEventListener("close", () => {
      if (this.socket === socket) {
        this.socket = null;
        this.acceptAudio = false;
        this.onConnection("offline");
      }
    });
    socket.addEventListener("message", (message) => {
      let event: ServerEvent;
      try {
        event = JSON.parse(String(message.data)) as ServerEvent;
      } catch {
        this.onEvent({ type: "error", code: "bad_json", message: "Backend sent a non-JSON frame." });
        return;
      }
      if ("session_id" in event && event.session_id) {
        this.sessionId = event.session_id;
      }
      if (event.type === "session.status") {
        this.acceptAudio = event.state === "listening";
        if (this.acceptAudio) {
          this.flushAudio();
        }
      }
      this.onEvent(event);
    });
  }

  close(): void {
    this.socket?.close();
    this.socket = null;
    this.acceptAudio = false;
  }

  replay(): void {
    this.send({ type: "replay.start", fixture: "sample_debate", pace: "instant" });
  }

  startLive(): void {
    const message: SessionStart = {
      type: "session.start",
      mode: "live",
      sample_rate_hz: 16000,
      channels: 1,
      encoding: "pcm_s16le",
      session_id: this.sessionId,
    };
    this.send(message);
  }

  stop(): void {
    const message: SessionStop = { type: "session.stop", session_id: this.sessionId };
    this.send(message);
    this.acceptAudio = false;
    this.queue = [];
  }

  sendPcm(pcm: ArrayBuffer, timestampMs: number): void {
    this.seq += 1;
    const chunk: AudioChunk = {
      type: "audio.chunk",
      session_id: this.sessionId,
      seq: this.seq,
      timestamp_ms: timestampMs,
      pcm_base64: bufferToBase64(pcm),
    };
    if (!this.acceptAudio) {
      this.queue.push(chunk);
      if (this.queue.length > AUDIO_QUEUE_LIMIT) {
        this.queue.shift();
      }
      return;
    }
    this.send(chunk);
  }

  private flushAudio(): void {
    const pending = this.queue;
    this.queue = [];
    for (const chunk of pending) {
      this.send(chunk);
    }
  }

  private send(message: ClientMessage): void {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN) {
      this.onEvent({ type: "error", code: "socket_closed", message: "Backend socket is not open." });
      return;
    }
    this.socket.send(JSON.stringify(message));
  }
}

function bufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const step = 0x8000;
  for (let index = 0; index < bytes.length; index += step) {
    binary += String.fromCharCode(...bytes.subarray(index, index + step));
  }
  return btoa(binary);
}
