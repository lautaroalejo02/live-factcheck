// Dev only. A fake `chrome.runtime` and `chrome.storage` so the real overlay bundle
// (host, port replica, shell) runs in a plain page. The page drives the "engine" side.
import { INITIAL_CONTROLLER, applyAction } from "../../extension/src/bridge/controllerState";
import type { Action, ControllerState, ViewCommand, ViewMessage } from "../../extension/src/bridge/messages";

const STORAGE_KEY = "harness.chrome.storage";
const params = new URLSearchParams(location.search);
if (params.has("reset")) {
  localStorage.removeItem(STORAGE_KEY);
}

// The pill scenario starts collapsed, the way the host would have saved it. This has to run
// before the overlay boots, which reads the store as soon as it is imported.
if (params.get("scenario") === "pill" && params.has("reset")) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify({ "overlay.collapsed": true }));
}

function readStore(): Record<string, unknown> {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") as Record<string, unknown>;
  } catch {
    return {};
  }
}

export let engineState: ControllerState = INITIAL_CONTROLLER;
let seq = 0;

class FakePort {
  private message: Array<(m: ViewMessage) => void> = [];
  private disconnectListeners: Array<() => void> = [];
  alive = true;
  readonly onMessage = { addListener: (fn: (m: ViewMessage) => void) => void this.message.push(fn) };
  readonly onDisconnect = { addListener: (fn: () => void) => void this.disconnectListeners.push(fn) };
  constructor(readonly name: string) {}
  postMessage(command: ViewCommand): void {
    commandHandler?.(command, this);
  }
  disconnect(): void {
    this.alive = false;
    ports.delete(this);
  }
  deliver(message: ViewMessage): void {
    if (this.alive) {
      this.message.forEach((fn) => fn(message));
    }
  }
  drop(): void {
    this.alive = false;
    this.disconnectListeners.forEach((fn) => fn());
  }
}

const ports = new Set<FakePort>();
let commandHandler: ((command: ViewCommand, port: FakePort) => void) | null = null;

export function onCommand(handler: (command: ViewCommand, port: FakePort) => void): void {
  commandHandler = handler;
}

export function snapshot(state: ControllerState): void {
  engineState = state;
  seq += 1;
  ports.forEach((port) => port.deliver({ kind: "snapshot", seq, state }));
}

export function dispatch(action: Action): void {
  engineState = applyAction(engineState, action);
  seq += 1;
  const first = seq;
  ports.forEach((port) => port.deliver({ kind: "actions", first, actions: [action] }));
}

export function sendSnapshotTo(port: FakePort): void {
  port.deliver({ kind: "snapshot", seq, state: engineState });
}

export function dropPorts(): void {
  [...ports].forEach((port) => port.drop());
  ports.clear();
}

let tabId: number | null = 1;
export function setTabId(next: number | null): void {
  tabId = next;
}

// The real host attaches a closed shadow root. The harness opens it so scripts can reach in;
// nothing else about the widget changes.
const attachShadow = Element.prototype.attachShadow;
Element.prototype.attachShadow = function (init: ShadowRootInit) {
  return attachShadow.call(this, { ...init, mode: "open" });
};

const chromeShim = {
  runtime: {
    id: "harness",
    connect: ({ name }: { name: string }) => {
      const port = new FakePort(name);
      ports.add(port);
      queueMicrotask(() => {
        port.deliver({ kind: "hello", tabId });
        sendSnapshotTo(port);
      });
      return port;
    },
  },
  storage: {
    local: {
      get: async (keys: string[]) => {
        const store = readStore();
        return Object.fromEntries(keys.filter((key) => key in store).map((key) => [key, store[key]]));
      },
      set: async (values: Record<string, unknown>) => {
        localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...readStore(), ...values }));
      },
    },
  },
};

Object.assign(globalThis, { chrome: chromeShim });
