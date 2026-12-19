export interface CaptureHandle {
  stop: () => void;
}

/**
 * Open a tab-capture stream id, keep the tab audible, and emit 16 kHz PCM buffers.
 *
 * Runs in the offscreen document. The service worker gets `streamId` from
 * `chrome.tabCapture.getMediaStreamId({ targetTabId })`, because only it can call that.
 * `chrome.tabCapture` mutes the captured tab, so the media stream is connected to
 * `AudioContext.destination` and the listener still hears the video.
 * `onEnded` fires once when Chrome ends the stream (the tab closed or lost capture).
 */
export async function startTabCapture(
  streamId: string,
  onPcm: (pcm: ArrayBuffer, timestampMs: number) => void,
  onEnded: () => void,
): Promise<CaptureHandle> {
  const stream = await navigator.mediaDevices.getUserMedia(tabConstraints(streamId));
  let stopped = false;
  let context: AudioContext | null = null;
  let node: AudioWorkletNode | null = null;
  let source: MediaStreamAudioSourceNode | null = null;

  function release() {
    if (stopped) {
      return;
    }
    stopped = true;
    if (node) {
      node.port.onmessage = null;
      node.disconnect();
    }
    source?.disconnect();
    for (const track of stream.getTracks()) {
      track.onended = null;
      track.stop();
    }
    void context?.close();
  }

  try {
    context = new AudioContext();
    source = context.createMediaStreamSource(stream);
    source.connect(context.destination);
    await context.audioWorklet.addModule(chrome.runtime.getURL("pcm-worklet.js"));
    node = new AudioWorkletNode(context, "pcm-capture", {
      processorOptions: { targetSampleRate: 16000 },
    });
    source.connect(node);
    node.port.onmessage = (event: MessageEvent<ArrayBuffer>) => {
      if (event.data instanceof ArrayBuffer) {
        onPcm(event.data, Math.round(performance.now()));
      }
    };
  } catch (error) {
    release();
    throw error;
  }

  for (const track of stream.getAudioTracks()) {
    track.onended = () => {
      if (!stopped) {
        release();
        onEnded();
      }
    };
  }
  return { stop: release };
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
