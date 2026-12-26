// Global variable containing current data red from out/program_state.json
var data = {};

// Global variable containing previous data red from out/program_state.json
// Used for comparing what changed since last update
var oldData = {};

// Global variable that tracks the max revision that has been applied.
// Used as a failsafe to prevent stale or out-of-order state-changes from
// being processed (Design.md §3.2.3 R-Sync-8 / §2.3 R-OBS-3a..b).
var maxAppliedDeltaIdx = -1;

// Whether the last degraded-transport poll failed. Keeps a persistent failure
// from being reported once per 64ms poll (see UpdateData below).
var updateDataFailed = false;

// Pull the canonical revision from a payload, falling back to the legacy
// `delta_index` so older server builds keep working.
function getRevision(payload) {
  if (payload == null) return -1;
  if (typeof payload['revision'] === 'number') return payload['revision'];
  if (typeof payload['delta_index'] === 'number') return payload['delta_index'];
  return -1;
}

// Global variable containing settings red from settings.json
// The settings under /layout/settings.json (global) are merged with /layout/<directory>/settings.json (local),
// where the local settings have priority over global ones
var tsh_settings = {};

// Layouts normally live directly under /layout. Generated custom layouts live
// under /layout/custom/{slug}, so they can override these roots before loading
// globals.js without changing any built-in layout paths.
function TSHLayoutPath(path) {
  const root = window.tshLayoutRootPath || "..";
  return root + "/" + path.replace(/^\/+/, "");
}

function TSHProgramPath(path) {
  const root = window.tshProgramRootPath || "../..";
  return root + "/" + path.replace(/^\/+/, "");
}

// Shared by the standard commentary bar and the overlay kit. Never blank
// the transport's caster: an unmute delta carries only the switches.
function TSHVisibleCaster(caster, muted) {
  if (!muted?.name && !String(caster.name || "").trim()) return null;
  if (!muted) return caster;
  const visible = {...caster};
  const fields = ["name", "team", "role", "icon", "note", "twitter"];
  for (const field of fields) {
    if (muted[field] === true) visible[field] = "";
  }
  if (muted.role) delete visible.roles; // legacy role list
  if (!fields.some(key => String(visible[key] || "").trim()) &&
      !(Array.isArray(visible.roles) && visible.roles.length)) return null;
  return visible;
}

// This is called once after initialization. Layouts should reimplement this function.
var Start = async () => {
  console.log("Start(): Implement me");
};

// This is called each time data changes. Layouts should reimplement this function.
var Update = async (event) => {
  console.log("Update(): Implement me");
};

// Wrapper for the update call
async function UpdateWrapper(event) {
  // Updates are not queued: one that waits for the Japanese dictionary to write
  // its names would write them over those of an update that came later and did
  // not have to wait. Null but for that one load (TSHNeedKuroshiro), so the
  // timing of every other update is as it was.
  if (tshUpdateHold) await tshUpdateHold;

  try {
    await Update(event);
  } catch (e) {
    // A single bad/partial state (e.g. game not selected yet) must not
    // permanently block the first-reveal sequence below, or the overlay
    // stays invisible forever (opacity 0) waiting for a timeScale flip.
    console.error("Update() failed:", e);
  }

  // If initialization wasn't done yet, call Start()
  // We use gsap.globalTimeline.timeScale as 0 for animation to not play before this
  if (gsap.globalTimeline.timeScale() == 0) {
    gsap.globalTimeline.timeScale(1);
    window.requestAnimationFrame(() => {
      $(document).waitForImages(() => {
        $("body").fadeTo(1, 1, () => {
          console.log("Start()")
          Start();
        });
      });
    });
  }
}

// Gets current program state from the on-disk JSON snapshot,
// Dispatch "tsh_update" event if data has changed.
//
// This is the **degraded** transport (Design.md §2.3 R-OBS-3):
// it only kicks in when (a) the page is opened with file:// or
// host=='absolute' (no Socket.IO available), or (b) the Socket.IO
// connection has failed after max retries. The full snapshot is the
// source of truth in this mode, so we just advance maxAppliedDeltaIdx
// from the snapshot's `revision` and don't have to validate gaps.
//
// NOTE: don't hand a state object (or any other per-update value) to the
// console anywhere on the update path. OBS' embedded Chromium (CEF) keeps a
// reference to what it is given, up to its retention limit, so a log call per
// state update pins whole snapshots while the browser source lives and the
// overlay's memory climbs for the length of the stream. Reporting failures
// with console.warn()/console.error() in catch blocks is fine, as long as a
// failure that repeats every poll is only reported once (see below).
async function UpdateData() {
  try {
    oldData = data;
    data = await getData();
    // Recovered: let the next failure be reported again.
    updateDataFailed = false;

    if(data.timestamp <= oldData.timestamp){
      return
    }

    // Track the snapshot's revision so a later switch back to Socket.IO
    // can reason about continuity from the same baseline.
    const snapshotRev = getRevision(data);
    if (snapshotRev >= 0) {
      maxAppliedDeltaIdx = Math.max(maxAppliedDeltaIdx, snapshotRev);
    }

    let event = new CustomEvent("tsh_update");
    event.data = data;
    event.oldData = oldData;

    document.dispatchEvent(event);
  } catch (e) {
    // This is the degraded path: it polls every 64ms, so a failure that
    // persists (web server gone, program_state.json unreadable) would hand the
    // console a fresh Error fifteen times a second. Report the first one and
    // stay quiet until a poll succeeds again.
    if (!updateDataFailed) {
      updateDataFailed = true;
      console.warn('UpdateData() failed; staying quiet until it recovers', e);
    }
  }
}

// Gets current program state using SocketIO,
// Dispatch "tsh_update" event if data has changed
// This function is called in a high frequency.
// Similar to UpdateData() except for SocketIO support
// which requires being on HTTP/HTTPS
async function UpdateData_SocketIO() {
  try {
    // Connect to Socket.io. Valid: websocket, webtransport, polling
    // Python threading with Qt is weird so put in polling method if
    // really absolutely necessary.
    const socket = io(window.location.protocol + '//' + window.location.host + '/', {
      transports: ['websocket', 'webtransport'],
      timeout: 500,
      reconnectionDelay: 500,
      reconnectionDelayMax: 1500
    });
    // Expose this page-local connection so generated layouts can subscribe to
    // Designer lifecycle events without creating a duplicate Socket.IO client.
    window.tshSocket = socket;

    socket.on('connect', () => {
      console.log('socket.io connected');
    });

    socket.on('disconnect', () => {
      // call program_state.json initially in case it's a
      // websocket issue and not with web server being gone
      // e.g. TSH being closed
      console.log('socket.io disconnected');
      UpdateData();
    });

    socket.io.on('reconnect', () => {
      console.log('socket.io reconnected');
    });

    socket.io.on('reconnect_attempt', (attempt_number) => {
      // every 1-2 seconds, it will attempt to reconnect to
      // the websocket. before that happens, call UpdateData
      // in case it's an issue with the websocket and not
      // with the web server being gone
      UpdateData();
    });

    socket.io.on('reconnect_failed', () => {
      // reconnect_failed, if max retries are reached,
      // will fall back to file loading program_state.json.
      // This is the degraded transport per Design.md §2.3 R-OBS-3 —
      // Socket.IO is the standard path; this poll keeps the
      // overlay alive when the websocket truly cannot recover.
      console.warn('socket.io reconnect_failed — falling back to degraded file polling (64ms)');
      setInterval(async () => {
        await UpdateData();
      }, 64);
    });

    socket.on('error', (err) => {
      console.warn(err);
    });

    socket.on('program_state', (message) => {
      oldData = data;
      data = message['state'];

      // Fine to reset the max applied index here, since we know that we've
      // received a complete valid state for a point in time. Adopt the
      // snapshot's revision verbatim — it can move backwards across a
      // server restart (Design.md §3.2.3 R-Sync-7 / R-Sync-9).
      maxAppliedDeltaIdx = getRevision(message);

      let event = new CustomEvent("tsh_update");
      event.data = data;
      event.oldData = oldData;

      document.dispatchEvent(event);
    });

    socket.on('program_state_update', (message) => {
      try {
        HandleTSHStateUpdateMessage(message);
      } catch (e) {
        // We failed to handle the program state, so request a new update.
        socket.emit("program_state", {});
      }
    });
  } catch(e) {
    console.warn(e);
  }
}

// A layout's own loads (the libraries below and the Japanese dictionary) are
// tried this many times, the wait growing by TSH_LOAD_RETRY_MS: a request that
// failed is a passing network error far more often than a missing file, and
// the page cannot start without its libraries. The Web UI tries the reads it
// cannot work without the same way (web/src/PanelShell/requests.ts).
var TSH_LOAD_ATTEMPTS = 3;
var TSH_LOAD_RETRY_MS = 500;

// Runs `load` (a function returning a promise) until it resolves, at most
// `attempts` times, and rejects with the last failure.
async function TSHRetryLoad(load, attempts = TSH_LOAD_ATTEMPTS,
                            retryMs = TSH_LOAD_RETRY_MS) {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return await load();
    } catch (error) {
      if (attempt >= attempts) {
        throw error;
      }
      await new Promise((resolve) => setTimeout(resolve, retryMs * attempt));
    }
  }
}

// Adds the script `src` to the page. A failed load rejects with an Error that
// names the script, not with the element's error event, which says nothing of
// what failed and, left uncaught, is all the browser reports ("Event"). The
// failed element is taken out, so a retry adds a fresh one.
function TSHLoadScript(src) {
  return new Promise((resolve, reject) => {
    const scriptElement = document.createElement("script");
    scriptElement.src = src;
    scriptElement.onload = resolve;
    scriptElement.onerror = (event) => {
      scriptElement.remove();
      const error = new Error(`Could not load the script ${src}`);
      error.cause = event;
      reject(error);
    };
    document.head.appendChild(scriptElement);
  });
}

// Load libraries sequentially (to respect dependencies)
// Then call InitAll
async function LoadEverything() {
  let libPath = TSHLayoutPath("include/");
  let scripts = [
    "jquery-3.7.1.min.js",
    "gsap.min.js",
    "he.js",
    "lodash.min.js",
    "kuroshiro.min.js",
    "kuroshiro-analyzer-kuromoji.min.js",
    "jquery.waitforimages.min.js",
    "color-thief.min.js",
    "assetUtils.js",
    "socket.io.min.js",
  ];

  let urlParams = new URLSearchParams(window.location.search);
  window.scoreboardNumber = 1;
  
  /*
    Read URL params (<url>?var=val&var2=val2...)
    Options:
      scoreboardNumber
  */
  for(let [k, v] of urlParams.entries()){
    window[k] = v;
  }

  for (let i = 0; i < scripts.length; i += 1) {
    const script = scripts[i];
    const src = libPath + script;
    try {
      await TSHRetryLoad(() => TSHLoadScript(src));
      console.log(`Loaded script: ${src}`);
    } catch (error) {
      // Still failing after the retries: the layout cannot start. The
      // rejection is the caller's (the Designer runtime shows it).
      console.error(`Error loading script: ${src}`, error);
      throw error;
    }
  }

  console.log("== Loading complete ==");

  await InitAll();
}

// Initialize libraries
async function InitAll() {
  await LoadSettings();

  if (tsh_settings.automatic_theme) {
    GetLogoColors();
  }

  if(window.location.protocol === 'file:' || window.location.host === 'absolute') {
    setInterval(async () => {
      await UpdateData();
    }, 64);
  } else {
    // Call program_state.json load just in case it takes
    // a bit to start the websocket
    await UpdateData_SocketIO();
  }

  // await UpdateData();

  $(document).ready(()=>{
    console.log("== Init complete ==");
    document.dispatchEvent(new CustomEvent("tsh_init"));
  
    document.addEventListener("tsh_update", UpdateWrapper);
    gsap.globalTimeline.timeScale(0);

    // Set up listener to regrab data and rerun intro animations on OBS scene switch
    initOnBrowserActive(
      () => {
        console.log("Hidden");
        if (window.AutonaDesignerRuntime &&
            typeof window.AutonaDesignerRuntime.hide === "function") {
          window.AutonaDesignerRuntime.hide();
        }
      },
      () => {
        UpdateData().then(() => {
          if (window.AutonaDesignerRuntime &&
              typeof window.AutonaDesignerRuntime.show === "function") {
            window.AutonaDesignerRuntime.show();
          } else {
            Start();
          }
        });
      }
    );
  })
}

// Read program_state.json
function getData() {
  return $.ajax({
    dataType: "json",
    url: TSHProgramPath("out/program_state.json"),
    cache: false,
  });
}

// Loads settings.json from /layout/ and /layout/<folder>/
// /layout/<folder>/settings.json (local) has priority over /layout/settings.json (global)
async function LoadSettings() {
  let global_settings = {};
  try {
    global_settings = await $.ajax({
      dataType: "json",
      url: TSHLayoutPath("settings.json"),
      cache: false,
    });
  } catch (e) {
    console.warn("Could not load global settings.json");
    console.warn(e);
  }

  let file_settings = {};
  try {
    file_settings = await $.ajax({
      dataType: "json",
      url: "./settings.json",
      cache: false,
    });
  } catch (e) {
    console.warn("Could not load local settings.json");
    console.warn(e);
  }

  tsh_settings = _.defaultsDeep(window.settings, file_settings, global_settings);
}

// Registers element for content fitting inside div if the div is resized
function RegisterFit(element) {
  if (!$(element).hasClass("tsh-fit-content")) {
    if ($(element).get(0)) {
      $(element).addClass("tsh-fit-content");
      divResizeObserver.observe($(element).get(0));
    }
  }
}

// Scale content to fit div
function FitText(target) {
  document.fonts.ready.then(() => {
    if (target == null) return;
    if (target.css("font-size") == null) return;
    if (target.css("width") == null) return;

    let textElement = target.find(".text");
    RegisterFit(target);

    if (textElement.text().trim().toLowerCase() == "undefined") {
      textElement.html("");
    }

    textElement.css("transform", "");
    let scaleX = 1;

    if (textElement[0].scrollWidth * scaleX > target.width()) {
      scaleX = target.width() / textElement[0].scrollWidth;
      textElement.css("transform", "scaleX(" + scaleX + ")");
    }
  });
}

// Load Kuroshiro, the Japanese transcription library, with its dictionary (12
// files, 17 MB, read by XMLHttpRequest: a failed one rejects with the request's
// ProgressEvent). Tried again like the libraries; a page that still cannot read
// it shows the names without their reading (window.kuroshiro stays null, and
// Transcript() returns the text as it is). The reading is an extra, not what an
// overlay shows. Called through TSHNeedKuroshiro.
async function LoadKuroshiro() {
  window.kuroshiro = null;
  try {
    const kuroshiro = new Kuroshiro.default();
    // A failed init leaves the instance uninitialised: the next try gives it
    // a fresh analyzer.
    await TSHRetryLoad(() => kuroshiro.init(
      new KuromojiAnalyzer({
        dictPath: TSHLayoutPath("include/kuromoji"),
      })
    ));
    window.kuroshiro = kuroshiro;
  } catch (error) {
    console.warn("Japanese transcription is off: its dictionary could not be loaded", error);
  }
}

// The page's one load of the dictionary, and what holds back the updates that
// come while it runs (UpdateWrapper); both null until a text needs a reading.
let tshKuroshiroLoad = null;
let tshUpdateHold = null;

// Loads the dictionary when the first Japanese text asks for its reading, not
// when the page starts: unpacking it keeps the page's thread busy for most of a
// second, most layouts show no reading at all, and layout/settings.json ships
// with it switched off. One load per page, shared by everything that waits for
// it, and not tried again once it was given up.
function TSHNeedKuroshiro() {
  if (!tshKuroshiroLoad) {
    tshKuroshiroLoad = LoadKuroshiro();
    // Held until the task after the load: the names waiting for it are
    // converted and written in the load's own task. The held updates then go on
    // in the order they came.
    tshUpdateHold = tshKuroshiroLoad
      .then(() => new Promise((resolve) => setTimeout(resolve, 0)))
      .then(() => { tshUpdateHold = null; });
  }
  return tshKuroshiroLoad;
}

// Converted results by text + effective settings. Promises are cached so
// concurrent calls share one conversion; the oldest entries go past the cap.
const TRANSCRIPT_CACHE_MAX = 500;
const transcriptCache = new Map();

// Transcribes Japanese text to Roman characters using Kuroshiro
async function Transcript(text) {
  let settings = _.defaultsDeep(tsh_settings.japanese_transcription, {
    enabled: true,
    to: "romaji",
    mode: "normal",
    romajiSystem: "nippon",
  });

  if (text == null || text.length == 0 || !settings.enabled) return text;

  try {
    if (window.Kuroshiro.default.Util.hasJapanese(text)) {
      if (!window.kuroshiro) await TSHNeedKuroshiro();
      // No reading without the dictionary (LoadKuroshiro).
      if (!window.kuroshiro) return text;

      const convertOptions = {
        mode: settings.mode,
        to: settings.to,
        romajiSystem: settings.romajiSystem,
      };
      const cacheKey = JSON.stringify([text, convertOptions]);
      const cached = transcriptCache.get(cacheKey);
      if (cached) return cached;

      const promise = window.kuroshiro
        .convert(text, convertOptions)
        .then((res) => {
          return `${text}<span class="tsh_transcript">&nbsp;${res}</span>`;
        });
      transcriptCache.set(cacheKey, promise);
      // A failed conversion must not stay cached.
      promise.catch(() => {
        if (transcriptCache.get(cacheKey) === promise) transcriptCache.delete(cacheKey);
      });
      if (transcriptCache.size > TRANSCRIPT_CACHE_MAX) {
        transcriptCache.delete(transcriptCache.keys().next().value);
      }
      return promise;
    } else {
      return text;
    }
  } catch (e) {
    console.warn(e);
    return text;
  }
}

// The HTML SetInnerHtml is fading an element out for, by element ({html}, one
// object per fade), until it is in the DOM: what a new value is compared with
// then. Compared with the DOM, a value that goes back during the fade would
// look like no change, and the fade would leave the one in between.
var tshPendingHtml = new WeakMap();

// Sets an element's inner HTML
// Sequence: runs anim_out > changes content > runs anim_in
// Uses FitText to scale div contents to fit
async function SetInnerHtml(element, html, settings = {}) {
  // Extract settings
  let { force, fadeTime = 0.5, middleFunction } = settings;

  if (element == null) return;
  if (force === false) return;

  // Fade out/in animations
  let anim_in = { autoAlpha: 1, duration: fadeTime, stagger: 0.1, ...settings.anim_in };
  let anim_out = { autoAlpha: 0, duration: fadeTime, stagger: 0.1, overwrite: true, ...settings.anim_out };

  if (html == null || html === undefined) html = "";

  html = String(html);

  let firstRun = element.find(".text").length === 0;

  // First run, no need for smooth fade out
  if (firstRun) {
    // Put any text inside the div just so the font loading is triggered
    element.html("<div class='text' style='opacity: 0;'>&nbsp;</div>");
    force = true;
  }

  // Wait for font to load before calculating sizes
  await document.fonts.ready;

  // Decode the HTML content to compare
  const node = element[0];
  const shownHtml = tshPendingHtml.get(node)?.html ?? element.find(".text").html();
  const currentText = he.decode(String(shownHtml).replace(/'/g, '"'));
  const newText = he.decode(String(html).replace(/'/g, '"'));

  if (force === true || currentText !== newText) {
    const updateElement = (element, html, firstRun) => {
      element.find(".text").html(html);

      if (html.trim().length === 0) {
        element.find(".text").addClass("text_empty");
        element.addClass("text_empty");
      } else {
        element.find(".text").removeClass("text_empty");
        element.removeClass("text_empty");
      }

      FitText(element);

      if (middleFunction) {
        middleFunction();
      }

      if (firstRun) {
        gsap.set(element.find(".text"), anim_in);
      } else {
        anim_out.onComplete = null;
        anim_out.onInterrupt = null;
        gsap.fromTo(element.find(".text"), anim_out, anim_in);
      }
    };

    if (!firstRun) {
      const pending = { html };
      const settled = () => {
        // Not when a later fade took over.
        if (tshPendingHtml.get(node) === pending) tshPendingHtml.delete(node);
      };
      tshPendingHtml.set(node, pending);
      anim_out.onComplete = () => {
        settled();
        updateElement(element, html, firstRun);
      };
      anim_out.onInterrupt = settled;
      await gsap.to(element.find(".text"), anim_out);
    } else {
      anim_out.onComplete = ()=>updateElement(element, html, firstRun)
      await gsap.set(element.find(".text"), anim_out);
    }
  }
}


const degrees_to_radians = (deg) => (deg * Math.PI) / 180.0;

// Given a number of characters, returns an array os positions (0-1) for their eyesights
// Used for "smart" positioning of multiple characters in a container without dividers
function GenerateMulticharacterPositions(
  character_number,
  center = [0.5, 0.5],
  radius = 0.3
) {
  let positions = [];

  // For 1 character, just center it
  if (character_number == 1) radius = 0;

  let angle_rad = degrees_to_radians(90);

  if (character_number == 2) angle_rad = degrees_to_radians(45);

  let pendulum = 1;

  for (let i = 0; i < character_number; i += 1) {
    let j = i;
    if (i > 1) {
      if (i % 2 == 0) {
        pendulum *= -1;
      } else {
        pendulum *= -1;
        pendulum += 1;
      }
      j = pendulum;
    }
    angle = angle_rad + degrees_to_radians(360 / character_number) * j;
    pos = [
      center[0] + Math.cos(angle) * radius,
      center[1] + Math.sin(angle) * radius,
    ];
    positions.push(pos);
  }

  return positions;
}

// Use a HTML canvas to resize an image
// Only needed when downscaling images, to avoid bad image quality
function resizeInCanvas(image, width, height) {
  // Only resize if image is being downscaled
  if (width >= image.width || height >= image.height) {
    return image.src;
  }

  // Initialize the canvas and it's size
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");

  // Set width and height
  canvas.width = width;
  canvas.height = height;

  ctx.imageSmoothingQuality = "medium";
  ctx.imageSmoothingEnabled = true;

  // Draw image and export to a data-uri
  ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
  const dataURI = canvas.toDataURL("image/webp");

  canvas.remove();

  // Do something with the result, like overwrite original
  return dataURI;
}

// Detect div size changes for character images
var imageResizeObserver = new ResizeObserver((entries) => {
  for (const entry of entries) {
    CenterImageDo(entry.target);
  }
});

// Detect div size changes for text elements
var divResizeObserver = new ResizeObserver((entries) => {
  for (const entry of entries) {
    FitText($(entry.target));
  }
});

// Prepare element for character image display
// Call function to center image
async function CenterImage(element, assetData, options = {}) {
  try {
    options = _.defaultsDeep(options, {
      custom_zoom: 1,
      custom_center: [0.5, 0.5],
      scale_based_on_parent: false,
      scale_fill_x: false,
      scale_fill_y: false,
    });

    if (!assetData) {
      reject();
    }

    options.asset_data = assetData;

    $(element).data(options);

    await CenterImageDo($(element)).then(() => {
      if (!$(element).hasClass("tsh-center-image")) {
        $(element).addClass("tsh-center-image");
        imageResizeObserver.observe($(element).get(0));
      }
    });
  } catch (e) {
    console.warn(e);
  }
}

// If the character asset is a video, this is called for setting its content
async function CenterVideo(element, assetData, options = {}) {
  function loadImage() {
    return new Promise((resolve) => {
      var video = $("<video />", {
        src: TSHProgramPath(assetData.asset),
        muted: true,
        autoplay: true,
      });

      $(element).css({
        position: "relative",
      });

      video.css({
        height: "100%",
        "min-width": 0,
        "min-height": 0,
        position: "absolute",
      });

      video.muted = true;
      video.autoplay = true;

      video.appendTo($(element)).unwrap();

      video.on("loadedmetadata", async () => {
        $(video)[0].muted = true;
        await $(video)[0].play();
        resolve();
      });

      video[0].load();
    });
  }

  await loadImage();
}

// Center character images based on settings (div data)
async function CenterImageDo(element) {
  try {
    let data = $(element).data();

    let assetData = data.asset_data;
    let customZoom = data.custom_zoom;
    let customCenter = data.custom_center;
    let scale_based_on_parent = data.scale_based_on_parent;
    let scale_fill_x = data.scale_fill_x;
    let scale_fill_y = data.scale_fill_y;

    let customElement = null;

    if (scale_based_on_parent) {
      customElement = element.parent().parent();
    }

    if (typeof assetData == "string") {
      assetData = JSON.parse(assetData);
    }
    if (!assetData) return;

    let image = 'url("' + TSHProgramPath(assetData.asset) + '")';

    if (image != undefined && image.includes("url(")) {
      function loadImage() {
        return new Promise((resolve) => {
          const img = new Image();
          img.src = TSHProgramPath(assetData.asset);
          img.onload = async () => {
            let eyesight = assetData.eyesight;

            if (!eyesight) {
              eyesight = {
                x: img.naturalWidth / 2,
                y: img.naturalHeight / 2,
              };
            }

            if (!customElement) customElement = element;

            let proportional_zoom = 1;
            if (assetData.average_size) {
              proportional_zoom = 0;
              proportional_zoom = Math.max(
                proportional_zoom,
                ($(customElement).innerWidth() / assetData.average_size.x) * 1.2
              );
              proportional_zoom = Math.max(
                proportional_zoom,
                ($(customElement).innerHeight() / assetData.average_size.y) *
                  1.2
              );
            }

            // For cropped assets, zoom to fill
            // Calculate max zoom
            zoom_x = $(customElement).innerWidth() / img.naturalWidth;
            zoom_y = $(customElement).innerHeight() / img.naturalHeight;

            let minZoom = 1;

            let rescalingFactor = 1;

            if (assetData.rescaling_factor)
              rescalingFactor = assetData.rescaling_factor;

            let uncropped_edge = assetData.uncropped_edge;

            if (
              !uncropped_edge ||
              uncropped_edge == "undefined" ||
              uncropped_edge.length == 0
            ) {
              if (zoom_x > zoom_y) {
                minZoom = zoom_x * rescalingFactor;
              } else {
                minZoom = zoom_y * rescalingFactor;
              }
            } else {
              if (
                uncropped_edge.includes("u") &&
                uncropped_edge.includes("d") &&
                uncropped_edge.includes("l") &&
                uncropped_edge.includes("r")
              ) {
                minZoom = customZoom * proportional_zoom * rescalingFactor;
              } else if (
                !uncropped_edge.includes("l") &&
                !uncropped_edge.includes("r")
              ) {
                minZoom = zoom_x * rescalingFactor;
              } else if (
                !uncropped_edge.includes("u") &&
                !uncropped_edge.includes("d")
              ) {
                minZoom = zoom_y * rescalingFactor;
              } else {
                minZoom = customZoom * proportional_zoom * rescalingFactor;
              }
            }

            if (scale_fill_x && !scale_fill_y) {
              minZoom = zoom_x;
            } else if (scale_fill_y && !scale_fill_x) {
              minZoom = zoom_y;
            } else if (scale_fill_x && scale_fill_y) {
              minZoom = Math.max(zoom_x, zoom_y);
            }

            zoom = Math.max(minZoom, customZoom * minZoom);

            // Cetering
            let xx = 0;
            let yy = 0;

            if (!customCenter) {
              xx = -eyesight.x * zoom + $(element).innerWidth() / 2;
            } else {
              xx =
                -eyesight.x * zoom + $(element).innerWidth() * customCenter[0];
            }

            let maxMoveX = $(element).innerWidth() - img.naturalWidth * zoom;

            if (!uncropped_edge || !uncropped_edge.includes("l")) {
              if (xx > 0) xx = 0;
            }
            if (!uncropped_edge || !uncropped_edge.includes("r")) {
              if (xx < maxMoveX) xx = maxMoveX;
            }

            if (!customCenter) {
              yy = -eyesight.y * zoom + $(element).innerHeight() / 2;
            } else {
              yy =
                -eyesight.y * zoom + $(element).innerHeight() * customCenter[1];
            }

            let maxMoveY = $(element).innerHeight() - img.naturalHeight * zoom;

            if (!uncropped_edge || !uncropped_edge.includes("u")) {
              if (yy > 0) yy = 0;
            }
            if (!uncropped_edge || !uncropped_edge.includes("d")) {
              if (yy < maxMoveY) yy = maxMoveY;
            }

            if (data.use_dividers === false) {
              $(element).parent().css("position", "absolute");
            }

            if (data.z_index) {
              $(element).parent().css("z-index", data.z_index);
            } else {
              $(element).parent().css("z-index", 0);
            }

            $(element)
              .css({
                "background-position": `
              ${xx}px
              ${yy}px
            `,
                "background-size": `
              ${img.naturalWidth * zoom}px
              ${img.naturalHeight * zoom}px
            `,
                "background-repeat": "no-repeat",
                "background-image":
                  "url(" +
                  resizeInCanvas(
                    img,
                    img.naturalWidth * zoom,
                    img.naturalHeight * zoom
                  ) +
                  ")",
              })
              .promise();

            //element.css("background-position", "initial");
            //element.css("position", "fixed");
            //element.css("width", img.naturalWidth * zoom);
            //element.css("height", img.naturalHeight * zoom);
            resolve();
          };
        });
      }

      await loadImage();
    }
  } catch (e) {
    console.warn(e);
  }
}

async function FindImages(folder = "") {
  let flag = true;
  let counter = 1;
  const files = [];

  while (flag) {
    const filename = `${folder}/${counter}.png`;
    try {
      await $.get(filename);
      files.push(filename);
      counter += 1;
    } catch (e) {
      flag = false;
    }
  }

  return files;
}

function powerOf2(v) {
  return v && !(v & (v - 1));
}

function nextPow2(v) {
  var p = 2;
  while ((v >>= 1)) {
    p <<= 1;
  }
  return p;
}

/**
 * Stores content to be added to the DOM with SetInnerHtml later
 */
class ContentResolver {
  constructor () {
      this.list = [];
  }

  add(selector, value){
      this.list.push({s: selector, v: value});
      return ""
  }

  resolve(){
      for (let element of this.list){
          SetInnerHtml($(element.s), element.v);
      }
  }
}

function HandleTSHStateUpdateMessage(message) {
  const rev = getRevision(message);
  const deltas = message['delta'];
  const first = (typeof message.first_revision === 'number' && message.first_revision >= 0)
    ? message.first_revision : rev;

  // Out-of-order arrival (already applied a newer revision). Bailing out
  // to a full snapshot is safer than skipping the delta silently
  // (Design.md §3.2.3 R-Sync-8 / §2.3 R-OBS-3a).
  if (rev <= maxAppliedDeltaIdx) {
    throw Error(`Received stale/out-of-order delta ${rev} (applied: ${maxAppliedDeltaIdx})`);
  }

  // Gap detection: the interval [first_revision, revision] must contain
  // maxApplied + 1 (R-Sync-8; same rule as web/src/redux/autonaState.ts). A
  // flusher batch merges several saves, so first < rev is normal. If it
  // skipped ahead we missed at least one delta — request a full snapshot
  // rather than apply on top of a stale base.
  if (maxAppliedDeltaIdx >= 0 && first > maxAppliedDeltaIdx + 1) {
    throw Error(`Detected revision gap: got ${first}..${rev}, expected ${maxAppliedDeltaIdx + 1}`);
  }

  let event = new CustomEvent("tsh_update")
  // Ancient jutsu to deep-clone an object. We will be modifying
  event.oldData = JSON.parse(JSON.stringify(data));

  applyDeltas(data, deltas);
  event.data = data;
  maxAppliedDeltaIdx = rev;

  // it's fine if this doesn't fire because we threw an exception earlier, because
  // that means state wasn't applied and we've requested new program state.
  document.dispatchEvent(event);
}

/**
 * Takes a single delta operation, and modifies the data object.
 *
 * @param {Object} data
 * @param {Delta} delta
 */
function applyDelta(data, delta) {
  const pathPieces = delta.path;
  /** @type {DeltaOpType} */ const deltaOp = delta.action;
  const newValue = delta.value;
  const lastPiece = pathPieces[pathPieces.length-1];
  // The same rules as web/src/stateDelta.js, which explains them; both are
  // checked against web/src/stateDelta.cases.json.
  const listMayBeMissing = deltaOp === 'iterable_item_added' && typeof lastPiece === 'number';

  let currentData = data;
  for (let i = 0; i < pathPieces.length-1; i += 1) {
    if (!currentData.hasOwnProperty(pathPieces[i])) {
      currentData[pathPieces[i]] = listMayBeMissing && i === pathPieces.length-2 ? [] : {};
    }

    currentData = currentData[pathPieces[i]];
  }

  if (deltaOp === 'dictionary_item_removed') {
    if (currentData.hasOwnProperty(lastPiece)) {
      delete currentData[lastPiece];
    } else {
      console.warn(`Couldn't find data to delete for path: ${pathPieces}`);
    }
  } else if (deltaOp === 'iterable_item_removed') {
    if (Array.isArray(currentData)) {
      currentData.length = Math.min(currentData.length, lastPiece);
    } else {
      console.warn(`Couldn't find a list to shorten for path: ${pathPieces}`);
    }
  } else {
    currentData[lastPiece] = newValue;
  }
}

/**
 * @param {Object} data
 * @param {Delta[]} deltas python deep-diff delta object.
 */
function applyDeltas(data, deltas) {
  for (let delta of deltas) {
    applyDelta(data, delta);
  }

  return data;
}

// taken from https://github.com/Readek/RoA-Stream-Tool/blob/master/Stream%20Tool/Resources/Scripts/Utils/On%20Transition%20Event.mjs

/**
 * Starts an event listener fired every time browser becomes "active"
 * @param {() => {void}} hide - hideElements() function
 * @param {() => {void}} show - showElements() function
 */
function initOnBrowserActive(hide, show) {

    // if browser is on OBS
    if (window.obsstudio) {
        
        // every time the browser source becomes active
        window.addEventListener('obsSourceActiveChanged', (event) => {

            if (event.detail.active) { // when its show time
                show();
            } else { // when browser goes to the backstage
                hide();
            }
        
        })

    } else {
        
        // this is here for regular browsers for better developer experiece
        // this will trigger every time the browser goes out of view (or back to view)
        document.addEventListener("visibilitychange", () => {

            if (document.hidden) { // if lights go out
                hide();
            } else { // when the user comes back
                show();
            }

        });

    }

}

/** Determines if the browser view is currently active/visible */
function isBrowserActive() {
	
	if (window.obsstudio) {
		return true; // theres no way to get active state without the event listener :(
	} else {
		return document.visibilityState;
	}

}
