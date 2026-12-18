export interface CaptureHandle {
  stop: () => void;
}

interface StreamIdResponse {
  ok?: boolean;
  streamId?: string;
  error?: string;
}

/**
 * Capture the active tab, keep it audible, and emit 16 kHz PCM buffers.
 *
 * `chrome.tabCapture` mutes the captured tab. The media stream is connected to
 * `AudioContext.destination` so the listener still hears the video.
 */
export async function startTabCapture(onPcm: (pcm: ArrayBuffer, timestampMs: number) => void): Promise<CaptureHandle> {
  if (typeof chrome === "undefined" || !chrome.runtime?.id) {
    throw new Error("La captura corre en el panel lateral de la extensión, no en una pestaña común.");
  }
  const streamId = await requestStreamId();
  const stream = await navigator.mediaDevices.getUserMedia(tabConstraints(streamId));
  const context = new AudioContext();
  const source = context.createMediaStreamSource(stream);
  source.connect(context.destination);
  await context.audioWorklet.addModule(chrome.runtime.getURL("pcm-worklet.js"));
  const node = new AudioWorkletNode(context, "pcm-capture", {
    processorOptions: { targetSampleRate: 16000 },
  });
  source.connect(node);
  node.port.onmessage = (event: MessageEvent<ArrayBuffer>) => {
    if (event.data instanceof ArrayBuffer) {
      onPcm(event.data, Math.round(performance.now()));
    }
  };
  return {
    stop() {
      node.port.onmessage = null;
      source.disconnect();
      node.disconnect();
      for (const track of stream.getTracks()) {
        track.stop();
      }
      void context.close();
    },
  };
}

function requestStreamId(): Promise<string> {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage({ type: "capture.getStreamId" }, (response: StreamIdResponse) => {
      const runtimeError = chrome.runtime.lastError;
      if (runtimeError) {
        reject(new Error(runtimeError.message));
        return;
      }
      if (!response?.ok || !response.streamId) {
        reject(new Error(response?.error ?? "tabCapture did not return a stream id."));
        return;
      }
      resolve(response.streamId);
    });
  });
}

function tabConstraints(streamId: string): MediaStreamConstraints {
  const audio = {
    mandatory: {
      chromeMediaSource: "tab",
      chromeMediaSourceId: streamId,
    },
  };
  return { audio, video: false } as unknown as MediaStreamConstraints;
}
