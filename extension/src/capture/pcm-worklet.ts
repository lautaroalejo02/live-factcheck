/**
 * Downsamples tab audio to 16 kHz mono signed-16 PCM.
 * Loaded with audioWorklet.addModule. It has no imports so the esbuild IIFE
 * stays a single classic script.
 */

class PcmCaptureProcessor extends AudioWorkletProcessor {
  private readonly targetRate: number;
  private cursor = 0;

  constructor(options?: AudioWorkletNodeOptions) {
    super(options);
    const requested = options?.processorOptions?.targetSampleRate;
    this.targetRate = typeof requested === "number" && requested > 0 ? requested : 16000;
  }

  process(inputs: Float32Array[][], _outputs: Float32Array[][], _parameters: Record<string, Float32Array>): boolean {
    const channel = inputs[0]?.[0];
    if (!channel || channel.length === 0) {
      return true;
    }
    const ratio = sampleRate / this.targetRate;
    const samples: number[] = [];
    for (let index = 0; index < channel.length; index += 1) {
      this.cursor += 1;
      if (this.cursor < ratio) {
        continue;
      }
      this.cursor -= ratio;
      const raw = channel[index] ?? 0;
      const clamped = Math.max(-1, Math.min(1, raw));
      samples.push(clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff);
    }
    if (samples.length === 0) {
      return true;
    }
    const pcm = new Int16Array(samples.length);
    for (let index = 0; index < samples.length; index += 1) {
      pcm[index] = samples[index] ?? 0;
    }
    this.port.postMessage(pcm.buffer, [pcm.buffer]);
    return true;
  }
}

registerProcessor("pcm-capture", PcmCaptureProcessor);
