/**
 * MediaRecorder voice capture, Canvas image compression, and real audio playback helpers.
 * Zero fake audio playback or simulated uploads.
 */

export const IMAGE_LIMITS = {
  maxBytes: 5 * 1024 * 1024,
  minDimensionPx: 64,
  maxDimensionPx: 8192,
  maxPixels: 25_000_000,
  acceptedMimes: new Set(["image/jpeg", "image/jpg", "image/png", "image/webp"]),
};

export class ImageValidationError extends Error {
  constructor(message, code = "invalid_image") {
    super(message);
    this.name = "ImageValidationError";
    this.code = code;
  }
}

export class AudioRecordingError extends Error {
  constructor(message, code = "start_failed") {
    super(message);
    this.name = "AudioRecordingError";
    this.code = code;
  }
}

export function canRecordAudio() {
  return Boolean(
    typeof window !== "undefined" &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function" &&
      typeof window.MediaRecorder === "function"
  );
}

/**
 * Safely validate and proportionally compress an image for backend vision inspection (P3-12).
 * - Preserves aspect ratio using a single proportional scale (never independently clamps width/height).
 * - Retains compatible originals when within limits and smaller than compressed output.
 * - Rejects invalid MIME types, unsuitable dimensions (< 64 px or > 8192 px), or uncompressible files.
 */
export async function compressImageToJpeg(
  file,
  { maxDim = 1280, quality = 0.82, maxBytes = IMAGE_LIMITS.maxBytes } = {}
) {
  if (!file || typeof file.size !== "number" || file.size <= 0) {
    throw new ImageValidationError("Selected photograph is empty. Choose another image.", "empty_file");
  }
  const origMime = String(file.type || "").split(";")[0].trim().toLowerCase();
  if (origMime && !IMAGE_LIMITS.acceptedMimes.has(origMime)) {
    throw new ImageValidationError(
      "Unsupported image format. Please choose a JPEG, PNG, or WEBP photograph.",
      "unsupported_type"
    );
  }

  let bitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    throw new ImageValidationError(
      "Could not decode photograph. Please choose a valid JPEG, PNG, or WEBP image.",
      "decode_failed"
    );
  }

  const encodeAt = async (w, h, q) => {
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, w, h);
    ctx.drawImage(bitmap, 0, 0, w, h);
    return await new Promise((resolve, reject) => {
      canvas.toBlob(
        (b) => (b ? resolve(b) : reject(new ImageValidationError("Image compression failed.", "compress_failed"))),
        "image/jpeg",
        q
      );
    });
  };

  try {
    const srcW = Number(bitmap.width);
    const srcH = Number(bitmap.height);
    if (
      !Number.isFinite(srcW) ||
      !Number.isFinite(srcH) ||
      srcW < IMAGE_LIMITS.minDimensionPx ||
      srcH < IMAGE_LIMITS.minDimensionPx ||
      srcW > IMAGE_LIMITS.maxDimensionPx ||
      srcH > IMAGE_LIMITS.maxDimensionPx ||
      srcW * srcH > IMAGE_LIMITS.maxPixels
    ) {
      throw new ImageValidationError(
        `Photo dimensions (${srcW}×${srcH} px) are unsuitable. Use a clear photo at least 64×64 px.`,
        "invalid_dimensions"
      );
    }

    const scale = Math.min(1, maxDim / Math.max(srcW, srcH));
    let dstW = Math.round(srcW * scale);
    let dstH = Math.round(srcH * scale);
    if (dstW < IMAGE_LIMITS.minDimensionPx || dstH < IMAGE_LIMITS.minDimensionPx) {
      throw new ImageValidationError(
        "Photo aspect ratio is too narrow to inspect without distortion. Please take another photograph.",
        "invalid_dimensions"
      );
    }

    let blob = await encodeAt(dstW, dstH, quality);
    const origCompatible =
      IMAGE_LIMITS.acceptedMimes.has(origMime) &&
      file.size <= maxBytes &&
      srcW <= maxDim &&
      srcH <= maxDim;

    if (origCompatible && file.size <= blob.size) {
      return {
        imageId: crypto.randomUUID(),
        blob: file,
        filename: file.name || "harvest.jpg",
        width: srcW,
        height: srcH,
        originalBytes: file.size,
        compressedBytes: file.size,
        retainedOriginal: true,
        previewUrl: URL.createObjectURL(file),
      };
    }

    const steps = [
      { dimScale: 1, q: 0.7 },
      { dimScale: 1, q: 0.55 },
      { dimScale: 0.75, q: 0.6 },
      { dimScale: 0.5, q: 0.5 },
    ];
    for (const step of steps) {
      if (blob.size <= maxBytes) break;
      const candW = Math.round(dstW * step.dimScale);
      const candH = Math.round(dstH * step.dimScale);
      if (candW < IMAGE_LIMITS.minDimensionPx || candH < IMAGE_LIMITS.minDimensionPx) continue;
      blob = await encodeAt(candW, candH, step.q);
      dstW = candW;
      dstH = candH;
    }

    if (blob.size > maxBytes) {
      throw new ImageValidationError(
        "Photograph is still too large after compression. Please take a closer, smaller photo.",
        "too_large"
      );
    }

    const safeName = (file.name || "harvest.jpg").replace(/\.[^.]+$/, "") + ".jpg";
    return {
      imageId: crypto.randomUUID(),
      blob,
      filename: safeName,
      width: dstW,
      height: dstH,
      originalBytes: file.size,
      compressedBytes: blob.size,
      retainedOriginal: false,
      previewUrl: URL.createObjectURL(blob),
    };
  } finally {
    if (bitmap && typeof bitmap.close === "function") bitmap.close();
  }
}

/**
 * Generate a tiny session-only JPEG thumbnail data URL (<= 64 KB) for a verified
 * farmer flower inspection photo (UX-04). Never creates public URLs or stock images.
 */
export async function createThumbnailDataUrl(fileOrBlob, { maxDim = 192, quality = 0.65, maxBytes = 64 * 1024 } = {}) {
  if (!fileOrBlob || typeof createImageBitmap !== "function" || typeof document === "undefined") {
    return null;
  }
  let bitmap;
  try {
    bitmap = await createImageBitmap(fileOrBlob);
    const srcW = Number(bitmap.width);
    const srcH = Number(bitmap.height);
    if (!Number.isFinite(srcW) || !Number.isFinite(srcH) || srcW <= 0 || srcH <= 0) {
      return null;
    }
    const scale = Math.min(1, maxDim / Math.max(srcW, srcH));
    const dstW = Math.max(1, Math.round(srcW * scale));
    const dstH = Math.max(1, Math.round(srcH * scale));
    const canvas = document.createElement("canvas");
    canvas.width = dstW;
    canvas.height = dstH;
    const ctx = canvas.getContext("2d");
    if (!ctx || typeof canvas.toDataURL !== "function") return null;
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, dstW, dstH);
    ctx.drawImage(bitmap, 0, 0, dstW, dstH);
    let dataUrl = canvas.toDataURL("image/jpeg", quality);
    if (typeof dataUrl === "string" && dataUrl.startsWith("data:image/jpeg;base64,") && dataUrl.length <= maxBytes) {
      return dataUrl;
    }
    dataUrl = canvas.toDataURL("image/jpeg", 0.45);
    if (typeof dataUrl === "string" && dataUrl.startsWith("data:image/jpeg;base64,") && dataUrl.length <= maxBytes) {
      return dataUrl;
    }
    return null;
  } catch {
    return null;
  } finally {
    if (bitmap && typeof bitmap.close === "function") bitmap.close();
  }
}

let activeAudio = null;
let activeAudioUrl = null;

export function stopActiveAudio() {
  if (activeAudio) {
    try {
      activeAudio.pause();
      activeAudio.currentTime = 0;
    } catch {
      // Ignore audio teardown errors.
    }
    activeAudio = null;
  }
  if (activeAudioUrl) {
    URL.revokeObjectURL(activeAudioUrl);
    activeAudioUrl = null;
  }
}

export async function playBase64Audio(audioPayload) {
  stopActiveAudio();
  if (!audioPayload || !audioPayload.audio_base64) {
    throw new Error("No audio data returned by server.");
  }
  const binary = atob(audioPayload.audio_base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  const mime = audioPayload.mime_type || (audioPayload.container === "wav" ? "audio/wav" : "audio/mpeg");
  const blob = new Blob([bytes], { type: mime });
  activeAudioUrl = URL.createObjectURL(blob);
  activeAudio = new Audio(activeAudioUrl);
  await activeAudio.play();
  return activeAudio;
}

/**
 * Record microphone audio as WebM/OGG/MP4 using MediaRecorder (browser noise suppression enabled).
 * Backend validates actual container magic bytes automatically.
 */
export async function startAudioRecording({
  maxSeconds = 25,
  onTick = null,
  onAutoStop = null,
  isStillValid = null,
} = {}) {
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
    throw new AudioRecordingError("Microphone capture is unavailable on this browser.", "unavailable");
  }

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
  } catch (err) {
    const name = err && err.name ? String(err.name) : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      throw new AudioRecordingError("Microphone permission denied.", "permission_denied");
    }
    throw new AudioRecordingError("Microphone is unavailable on this device.", "unavailable");
  }

  let tracksStopped = false;
  const stopAllTracks = () => {
    if (tracksStopped) return;
    tracksStopped = true;
    try {
      stream.getTracks().forEach((t) => t.stop());
    } catch {
      // Ignore track stop errors.
    }
  };

  if (typeof isStillValid === "function" && !isStillValid()) {
    stopAllTracks();
    return null;
  }

  if (typeof MediaRecorder !== "function") {
    stopAllTracks();
    throw new AudioRecordingError("Audio recording format is unsupported in this browser.", "unsupported_format");
  }

  let recorder;
  let chosenMime = "";
  try {
    const preferredTypes = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/ogg;codecs=opus",
      "audio/mp4",
    ];
    chosenMime =
      typeof MediaRecorder.isTypeSupported === "function"
        ? preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) || ""
        : "";
    recorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
  } catch (err) {
    stopAllTracks();
    const isUnsupported = err && (err.name === "NotSupportedError" || err.name === "TypeError");
    throw new AudioRecordingError(
      isUnsupported ? "Audio recording format is not supported." : "Could not initialize audio recorder.",
      isUnsupported ? "unsupported_format" : "start_failed"
    );
  }

  const chunks = [];
  const startedAt = Date.now();
  let tickTimer = null;
  let stopped = false;
  let cancelled = false;

  const clearTimer = () => {
    if (tickTimer !== null) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
  };

  let stopResolve = null;
  const stoppedPromise = new Promise((resolve) => {
    stopResolve = resolve;
  });

  recorder.ondataavailable = (ev) => {
    if (!cancelled && ev.data && ev.data.size > 0) chunks.push(ev.data);
  };

  recorder.onstop = () => {
    clearTimer();
    stopAllTracks();
    const mimeType = (recorder && recorder.mimeType) || chosenMime || "audio/webm";
    const ext = mimeType.includes("ogg") ? "ogg" : mimeType.includes("mp4") ? "mp4" : "webm";
    const blob = new Blob(chunks, { type: mimeType });
    if (stopResolve) {
      stopResolve({
        blob,
        filename: `voice_harvest.${ext}`,
        mimeType,
        durationSeconds: (Date.now() - startedAt) / 1000,
      });
    }
  };

  try {
    recorder.start(250);
  } catch (err) {
    clearTimer();
    recorder.ondataavailable = null;
    recorder.onstop = null;
    stopAllTracks();
    const isUnsupported = err && err.name === "NotSupportedError";
    throw new AudioRecordingError(
      isUnsupported ? "Audio recording format is not supported." : "Could not start audio recording.",
      isUnsupported ? "unsupported_format" : "start_failed"
    );
  }

  const cancel = () => {
    if (cancelled) return;
    cancelled = true;
    stopped = true;
    clearTimer();
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      try {
        if (recorder.state !== "inactive") recorder.stop();
      } catch {
        // Ignore abort errors.
      }
      recorder = null;
    }
    stopAllTracks();
  };

  tickTimer = setInterval(() => {
    if (cancelled) {
      clearTimer();
      return;
    }
    if (typeof isStillValid === "function" && !isStillValid()) {
      cancel();
      return;
    }
    const elapsed = (Date.now() - startedAt) / 1000;
    if (onTick) onTick(elapsed);
    if (elapsed >= maxSeconds && !stopped) {
      stopped = true;
      if (recorder && recorder.state !== "inactive") recorder.stop();
      if (onAutoStop) onAutoStop();
    }
  }, 250);

  return {
    stop: async () => {
      if (!stopped) {
        stopped = true;
        if (recorder && recorder.state !== "inactive") recorder.stop();
      }
      return stoppedPromise;
    },
    cancel,
  };
}
