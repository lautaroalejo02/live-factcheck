/**
 * Offscreen document (reason USER_MEDIA). Hosts the engine and keeps one port to the
 * service worker. If the worker is restarted the port drops; reconnecting wakes it
 * and the engine re-sends a full snapshot.
 */
import { ENGINE_PORT, type EngineCommand, type EngineMessage } from "../bridge/messages";
import { Engine } from "./engine";

let port: chrome.runtime.Port | null = null;
let outbox: EngineMessage[] = [];

const engine = new Engine((message) => {
  if (port) {
    port.postMessage(message);
  } else {
    outbox.push(message);
  }
});

function connect(): void {
  const next = chrome.runtime.connect({ name: ENGINE_PORT });
  port = next;
  next.onMessage.addListener((command: EngineCommand) => engine.handle(command));
  next.onDisconnect.addListener(() => {
    if (port === next) {
      port = null;
    }
    setTimeout(connect, 250);
  });
  // The views restart from a snapshot; queued batches would arrive out of context.
  outbox = [];
  engine.broadcastSnapshot();
}

engine.start();
connect();
