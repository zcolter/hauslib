// Phone/laptop camera as a barcode scanner. Native BarcodeDetector where it exists, bundled zxing-wasm otherwise (iOS Safari).
(function () {
  const modalEl = document.getElementById('scanModal');
  if (!modalEl || !window.hauslib || !window.hauslib.scan) return;
  const wrap = document.getElementById('camWrap');
  const video = document.getElementById('camVideo');
  const statusEl = document.getElementById('camStatus');
  const errorEl = document.getElementById('camError');
  const torchBtn = document.getElementById('camTorch');
  const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
  const VENDOR = '/static/vendor/zxing-wasm/';
  let stream = null, running = false, decode = null, torchOn = false, audio = null;
  let lastCode = '', lastSeen = 0, lastHint = 0;

  const say = (text) => { statusEl.textContent = text; };
  const fail = (text) => { errorEl.textContent = text; errorEl.classList.remove('d-none'); stop(); };

  function toIsbn(text, format) {
    const t = String(text || '').trim();
    if (/^97[89]\d{10}$/.test(t)) return t;
    if (/qr/i.test(format || '')) {
      const m = t.match(/97[89][\d-]{10,16}/) || t.match(/isbn[^\dX]*([\dX-]{10,17})/i);
      if (m) {
        const d = (m[1] || m[0]).replace(/-/g, '');
        if (/^(97[89]\d{10}|\d{9}[\dX])$/i.test(d)) return d;
      }
    }
    return null;
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = src;
      s.onload = resolve;
      s.onerror = () => reject(new Error('Could not load the barcode reader.'));
      document.head.appendChild(s);
    });
  }

  async function makeDecoder() {
    if ('BarcodeDetector' in window) {
      try {
        const supported = await BarcodeDetector.getSupportedFormats();
        if (supported.includes('ean_13')) {
          const detector = new BarcodeDetector({ formats: ['ean_13', 'qr_code'].filter(f => supported.includes(f)) });
          return async (src) => (await detector.detect(src)).map(b => ({ text: b.rawValue, format: b.format }));
        }
      } catch (e) { /* fall through to zxing */ }
    }
    if (!window.ZXingWASM) await loadScript(VENDOR + 'zxing_reader.js');
    await ZXingWASM.prepareZXingModule({
      overrides: { locateFile: (path, prefix) => (path.endsWith('.wasm') ? VENDOR + path : prefix + path) },
      fireImmediately: true,
    });
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    return async (src) => {
      const scale = Math.min(1, 1280 / src.videoWidth);
      canvas.width = Math.round(src.videoWidth * scale);
      canvas.height = Math.round(src.videoHeight * scale);
      ctx.drawImage(src, 0, 0, canvas.width, canvas.height);
      const results = await ZXingWASM.readBarcodes(ctx.getImageData(0, 0, canvas.width, canvas.height), {
        formats: ['EAN13', 'QRCode'], tryHarder: true, maxNumberOfSymbols: 1,
      });
      return results.filter(r => r.isValid).map(r => ({ text: r.text, format: r.format }));
    };
  }

  function beep() {
    try {
      const osc = audio.createOscillator(), gain = audio.createGain();
      osc.frequency.value = 1320;
      gain.gain.setValueAtTime(0.15, audio.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + 0.12);
      osc.connect(gain).connect(audio.destination);
      osc.start();
      osc.stop(audio.currentTime + 0.12);
    } catch (e) {}
    if (navigator.vibrate) navigator.vibrate(80);
  }

  async function tick() {
    if (!running) return;
    if (video.readyState >= 2 && video.videoWidth) {
      try {
        const now = performance.now();
        for (const { text, format } of await decode(video)) {
          const isbn = toIsbn(text, format);
          if (!isbn) {
            if (now - lastHint > 3000) { say("That's not a book barcode. Use the one on the back cover."); lastHint = now; }
            continue;
          }
          // Same code still in view: keep it quiet until it's been gone ~2 s
          const repeat = isbn === lastCode && now - lastSeen < 2000;
          lastSeen = now;
          if (repeat) continue;
          lastCode = isbn;
          beep();
          say(`Read ${isbn}`);
          window.hauslib.scan(isbn);
        }
      } catch (e) { /* bad frame, try the next one */ }
    }
    setTimeout(tick, 150);
  }

  async function start() {
    errorEl.classList.add('d-none');
    if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return fail("The camera needs the https:// address. Open this library at its https:// link (Tailscale or Cloudflare), then try again.");
    }
    if (running) return;
    try { audio = audio || new (window.AudioContext || window.webkitAudioContext)(); audio.resume(); } catch (e) {}
    wrap.classList.remove('d-none');
    say('Starting camera…');
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
      });
    } catch (e) {
      return fail(e.name === 'NotAllowedError'
        ? 'Camera permission was denied. Allow the camera for this site in your browser settings, then try again.'
        : 'No camera found, or it is being used by another app.');
    }
    video.srcObject = stream;
    await video.play().catch(() => {});
    const track = stream.getVideoTracks()[0];
    const caps = track.getCapabilities ? track.getCapabilities() : {};
    torchBtn.classList.toggle('d-none', !caps.torch);
    try {
      decode = decode || await makeDecoder();
    } catch (e) {
      return fail(e.message || 'The barcode reader could not start.');
    }
    running = true;
    lastCode = '';
    say('Point at the barcode on the back of a book.');
    tick();
  }

  function stop() {
    running = false;
    torchOn = false;
    if (stream) stream.getTracks().forEach(t => t.stop());
    stream = null;
    video.srcObject = null;
    wrap.classList.add('d-none');
  }

  torchBtn.addEventListener('click', async () => {
    const track = stream && stream.getVideoTracks()[0];
    if (!track) return;
    torchOn = !torchOn;
    try { await track.applyConstraints({ advanced: [{ torch: torchOn }] }); } catch (e) { torchOn = false; }
    torchBtn.classList.toggle('active', torchOn);
  });
  document.getElementById('camStop').addEventListener('click', stop);
  document.querySelectorAll('[data-camera-open]').forEach(btn => btn.addEventListener('click', () => {
    if (!modalEl.classList.contains('show')) modal.show();
    running ? stop() : start();
  }));
  modalEl.addEventListener('hidden.bs.modal', stop);
  document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });
})();
