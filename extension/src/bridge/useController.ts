import { useCallback, useEffect, useRef, useState } from "react";

import { applyAction } from "./controllerState";
import { UI_PORT, type ControllerState, type ViewCommand, type ViewMessage } from "./messages";

export interface Controller {
  /** Null until the first snapshot arrives. */
  state: ControllerState | null;
  /** The tab this view lives in. Null in the side panel, undefined before the hello. */
  tabId: number | null | undefined;
  /** False after the extension was reloaded or removed under this view. */
  alive: boolean;
  send: (command: ViewCommand) => void;
}

const RECONNECT_MS = 400;

function runtimeAlive(): boolean {
  try {
    return Boolean(chrome.runtime?.id);
  } catch {
    return false;
  }
}

/**
 * A read-only replica of the engine state over a `chrome.runtime` port. The view never
 * touches the network; it renders the replica and sends commands.
 */
export function useController(): Controller {
  const [state, setState] = useState<ControllerState | null>(null);
  const [tabId, setTabId] = useState<number | null | undefined>(undefined);
  const [alive, setAlive] = useState(true);
  const portRef = useRef<chrome.runtime.Port | null>(null);

  useEffect(() => {
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let replica: ControllerState | null = null;
    let seq = 0;

    function connect() {
      if (!runtimeAlive()) {
        setAlive(false);
        return;
      }
      let port: chrome.runtime.Port;
      try {
        port = chrome.runtime.connect({ name: UI_PORT });
      } catch {
        setAlive(false);
        return;
      }
      portRef.current = port;
      // Wait for a snapshot; batches before it have nothing to apply to.
      replica = null;
      port.onMessage.addListener((message: ViewMessage) => {
        switch (message.kind) {
          case "hello":
            setTabId(message.tabId);
            return;
          case "snapshot":
            replica = message.state;
            seq = message.seq;
            setState(replica);
            return;
          case "actions": {
            if (!replica) {
              return;
            }
            if (message.first > seq + 1) {
              // A gap: ask again rather than render a state the engine never had.
              replica = null;
              port.postMessage({ cmd: "snapshot" } satisfies ViewCommand);
              return;
            }
            let next = replica;
            message.actions.forEach((action, index) => {
              if (message.first + index > seq) {
                next = applyAction(next, action);
              }
            });
            seq = Math.max(seq, message.first + message.actions.length - 1);
            if (next !== replica) {
              replica = next;
              setState(next);
            }
            return;
          }
          default:
            return;
        }
      });
      port.onDisconnect.addListener(() => {
        if (portRef.current === port) {
          portRef.current = null;
        }
        if (!disposed) {
          timer = setTimeout(connect, RECONNECT_MS);
        }
      });
    }

    connect();
    return () => {
      disposed = true;
      if (timer !== null) {
        clearTimeout(timer);
      }
      portRef.current?.disconnect();
      portRef.current = null;
    };
  }, []);

  const send = useCallback((command: ViewCommand) => {
    try {
      portRef.current?.postMessage(command);
    } catch {
      // The port died between the check and the call; the reconnect re-syncs state.
    }
  }, []);

  return { state, tabId, alive, send };
}
