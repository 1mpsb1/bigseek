"""Per-session browser fingerprint and device id.

Every BigSeek profile gets its own stable identity: canvas/WebGL/audio noise,
hardware values and a fake DeepSeek device id. It is generated once per
session and saved next to the profile, so two sessions never look like the
same device while each session keeps its identity across restarts.
"""

from __future__ import annotations

import json
import random
import uuid
from pathlib import Path

# Realistic Windows GPU strings; the index is picked per session.
_GL = (
    ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (AMD)", "ANGLE (AMD, AMD Radeon RX 6600 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (AMD)", "ANGLE (AMD, AMD Radeon RX 7800 XT Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (Intel)", "ANGLE (Intel, Intel(R) UHD Graphics 770 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (Intel)", "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)"),
)
_MEMORY = (4, 8, 8, 12, 16)
_CORES = (4, 6, 8, 8, 12, 16)
_LANGS = (
    "ru-RU,ru",
    "ru-RU,ru,en-US,en",
    "en-US,en",
    "en-US,en,ru;q=0.8",
)


def _generate(rng: random.Random) -> dict:
    vendor, renderer = _GL[rng.randrange(len(_GL))]
    return {
        "device_id": str(uuid.UUID(int=rng.getrandbits(128), version=4)),
        "feature_did": str(uuid.UUID(int=rng.getrandbits(128), version=4)),
        "cores": _CORES[rng.randrange(len(_CORES))],
        "memory": _MEMORY[rng.randrange(len(_MEMORY))],
        "gl_vendor": vendor,
        "gl_renderer": renderer,
        "languages": _LANGS[rng.randrange(len(_LANGS))],
        "canvas_noise": [rng.randint(-2, 2) for _ in range(32)],
        "audio_noise": [rng.uniform(-2e-7, 2e-7) for _ in range(16)],
        "seed": rng.getrandbits(32),
    }


def load_fingerprint(folder: Path, session_id: str) -> dict:
    """Load this profile's identity, creating it on first use."""
    path = Path(folder) / "fingerprint.json"
    data: dict = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        data = {}

    rng = random.Random()
    rng.seed(f"bigseek|{session_id}|{uuid.uuid4()}")
    fresh = _generate(rng)
    changed = False
    for key, value in fresh.items():
        if key not in data or data[key] in (None, ""):
            data[key] = value
            changed = True
    if changed:
        try:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
    return data


_TEMPLATE = r"""
(function () {
  if (window.__dsFp) { return; }
  window.__dsFp = true;
  var FP = __FP__;
  // Keep OAuth providers (Google etc.) on the untouched browser identity.
  try {
    if (location.hostname !== FP.host) { return; }
  } catch (e) { return; }

  function def(obj, name, value) {
    try {
      Object.defineProperty(obj, name, { get: function () { return value; }, configurable: true });
    } catch (e) {}
  }

  def(navigator, "hardwareConcurrency", FP.cores);
  def(navigator, "deviceMemory", FP.memory);
  def(navigator, "maxTouchPoints", 0);
  def(navigator, "platform", "Win32");
  try {
    if (FP.languages) {
      Object.defineProperty(navigator, "languages", {
        get: function () { return FP.languages.split(",").map(function (s) { return s.split(";")[0]; }); },
        configurable: true
      });
    }
  } catch (e) {}

  // ------------------------------------------------------------- canvas
  var origToDataURL = HTMLCanvasElement.prototype.toDataURL;
  var origToBlob = HTMLCanvasElement.prototype.toBlob;
  function noised(canvas) {
    if (!canvas || !canvas.getContext) { return canvas; }
    try {
      var w = canvas.width, h = canvas.height;
      if (!w || !h || w * h > 4000000) { return canvas; }
      var copy = document.createElement("canvas");
      copy.width = w;
      copy.height = h;
      var ctx = copy.getContext("2d");
      ctx.drawImage(canvas, 0, 0);
      var img = ctx.getImageData(0, 0, w, h);
      var px = img.data;
      var noise = FP.canvas_noise || [0];
      for (var i = 0; i < px.length; i += 4) {
        var n = noise[(i >> 2) % noise.length] || 0;
        px[i] = (px[i] + n) & 255;
        px[i + 1] = (px[i + 1] + n) & 255;
      }
      ctx.putImageData(img, 0, 0);
      return copy;
    } catch (e) {
      return canvas;
    }
  }
  HTMLCanvasElement.prototype.toDataURL = function () {
    return origToDataURL.apply(noised(this), arguments);
  };
  if (origToBlob) {
    HTMLCanvasElement.prototype.toBlob = function () {
      return origToBlob.apply(noised(this), arguments);
    };
  }

  // -------------------------------------------------------------- WebGL
  ["WebGLRenderingContext", "WebGL2RenderingContext"].forEach(function (name) {
    var C = window[name];
    if (!C || !C.prototype) { return; }
    var orig = C.prototype.getParameter;
    C.prototype.getParameter = function (p) {
      if (p === 37445 || p === 7936) { return FP.gl_vendor; }
      if (p === 37446 || p === 7937) { return FP.gl_renderer; }
      return orig.apply(this, arguments);
    };
  });

  // -------------------------------------------------------------- audio
  try {
    if (window.AnalyserNode && AnalyserNode.prototype.getFloatFrequencyData) {
      var origAudio = AnalyserNode.prototype.getFloatFrequencyData;
      var audioNoise = FP.audio_noise || [0];
      AnalyserNode.prototype.getFloatFrequencyData = function (arr) {
        origAudio.apply(this, arguments);
        if (!arr) { return; }
        for (var i = 0; i < arr.length; i++) {
          arr[i] += audioNoise[i % audioNoise.length] || 0;
        }
      };
    }
  } catch (e) {}

  // ----------------------------------------------------------- device id
  // DeepSeek keeps its identity in localStorage: "deepseek-device-id:chat"
  // and "__ds_remote_feature_did" (plus generic *device_id keys). Return the
  // profile's own value and ignore the site trying to overwrite it.
  var IDS = {
    "deepseek-device-id:chat": FP.device_id,
    "__ds_remote_feature_did": FP.feature_did
  };
  var DEVICE_RE = /(^|[_:\-\.])device[_\-]?id$/i;
  function fakeId(key) {
    key = String(key);
    if (Object.prototype.hasOwnProperty.call(IDS, key)) { return IDS[key]; }
    if (DEVICE_RE.test(key)) { return FP.device_id; }
    return null;
  }
  try {
    var origGet = Storage.prototype.getItem;
    var origSet = Storage.prototype.setItem;
    Storage.prototype.getItem = function (key) {
      var fake = fakeId(key);
      if (fake !== null) { return fake; }
      return origGet.apply(this, arguments);
    };
    Storage.prototype.setItem = function (key) {
      if (fakeId(key) !== null) { return; }
      return origSet.apply(this, arguments);
    };
    if (!origGet.call(localStorage, "deepseek-device-id:chat")) {
      origSet.call(localStorage, "deepseek-device-id:chat", FP.device_id);
    }
    if (!origGet.call(localStorage, "__ds_remote_feature_did")) {
      origSet.call(localStorage, "__ds_remote_feature_did", FP.feature_did);
    }
  } catch (e) {}
})();
"""


def fingerprint_script(fingerprint: dict, host: str) -> str:
    data = dict(fingerprint)
    data["host"] = (host or "").lower()
    return _TEMPLATE.replace("__FP__", json.dumps(data, ensure_ascii=False))
