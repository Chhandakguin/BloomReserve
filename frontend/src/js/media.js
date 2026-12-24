/**
 * MediaRecorder voice capture, Canvas image compression, and real audio playback helpers.
 * Zero fake audio playback or simulated uploads.
 */

export function canRecordAudio() {
  return Boolean(
    typeof window !== "undefined" &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function" &&
      typeof window.MediaRecorder === "function"
  );
}

/**
 * Compress/resize an image file on Canvas for low-bandwidth Bharat phones.
 * Keeps output strictly JPEG within backend bounds (<= maxDim px, >= 64 px).
 */
export async function compressImageToJpeg(file, { maxDim = 1280, quality = 0.82 } = {}) {
  const bitmap = await createImageBitmap(file);
  const srcW = bitmap.width;
  const srcH = bitmap.height;
  const scale = Math.min(1, maxDim / Math.max(srcW, srcH));
  const dstW = Math.max(64, Math.round(srcW * scale));
  const dstH = Math.max(64, Math.round(srcH * scale));

  const canvas = document.createElement("canvas");
  canvas.width = dstW;
  canvas.height = dstH;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#FFFFFF";
  ctx.fillRect(0, 0, dstW, dstH);
  ctx.drawImage(bitmap, 0, 0, dstW, dstH);
  if (typeof bitmap.close === "function") bitmap.close();

  const blob = await new Promise((resolve, reject) => {
    canvas.toBlob(
      (b) => (b ? resolve(b) : reject(new Error("Canvas compression failed"))),
      "image/jpeg",
      quality
    );
  });

  const safeName = (file.name || "harvest.jpg").replace(/\.[^.]+$/, "") + ".jpg";
  return {
    blob,
    filename: safeName,
    width: dstW,
    height: dstH,
    originalBytes: file.size,
    compressedBytes: blob.size,
    previewUrl: URL.createObjectURL(blob),
  };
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
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });

  // P3-03: Revalidate identity & active recording request immediately after permission
  // resolves, BEFORE constructing or starting MediaRecorder.
  if (typeof isStillValid === "function" && !isStillValid()) {
    stream.getTracks().forEach((t) => t.stop());
    return null;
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
    chosenMime = preferredTypes.find((t) => MediaRecorder.isTypeSupported(t)) || "";
    recorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
  } catch (err) {
    stream.getTracks().forEach((t) => t.stop());
    throw err;
  }

  const chunks = [];
  const startedAt = Date.now();

  recorder.ondataavailable = (ev) => {
    if (ev.data && ev.data.size > 0) chunks.push(ev.data);
  };

  let stopResolve = null;
  const stoppedPromise = new Promise((resolve) => {
    stopResolve = resolve;
  });

  let tickTimer = null;
  let stopped = false;

  recorder.onstop = () => {
    if (tickTimer) clearInterval(tickTimer);
    stream.getTracks().forEach((t) => t.stop());
    const mimeType = recorder.mimeType || chosenMime || "audio/webm";
    const ext = mimeType.includes("ogg") ? "ogg" : mimeType.includes("mp4") ? "mp4" : "webm";
    const blob = new Blob(chunks, { type: mimeType });
    stopResolve({ blob, filename: `voice_harvest.${ext}`, mimeType, durationSeconds: (Date.now() - startedAt) / 1000 });
  };

  try {
    recorder.start(250);
  } catch (err) {
    stream.getTracks().forEach((t) => t.stop());
    throw err;
  }

  tickTimer = setInterval(() => {
    if (typeof isStillValid === "function" && !isStillValid()) {
      stopped = true;
      clearInterval(tickTimer);
      if (recorder.state !== "inactive") recorder.stop();
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    const elapsed = (Date.now() - startedAt) / 1000;
    if (onTick) onTick(elapsed);
    if (elapsed >= maxSeconds && !stopped) {
      stopped = true;
      recorder.stop();
      if (onAutoStop) onAutoStop();
    }
  }, 250);

  return {
    stop: async () => {
      if (!stopped) {
        stopped = true;
        if (recorder.state !== "inactive") recorder.stop();
      }
      return stoppedPromise;
    },
    cancel: () => {
      stopped = true;
      if (tickTimer) clearInterval(tickTimer);
      try {
        if (recorder.state !== "inactive") recorder.stop();
      } catch {
        // Ignore abort errors.
      }
      stream.getTracks().forEach((t) => t.stop());
    },
  };
}
