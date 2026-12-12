// commentators — caster lineup overlay (bottom bar, 1-4 casters).
//
// Renders the `commentary.{1..12}` state written by the Commentary
// panel (web/src/CommentaryPage / core/CommentaryModel): the slots with
// display > 0 and a non-empty name, left to right by slot order (the
// page's card order — cards are drag-reorderable), capped at 4. Core
// (CommentaryService) enforces the same rule — the client-side filter is a
// second line of defense against hand-edited state. Legacy states carry
// check-order values (1..4) in display; sorting by (display, slot) keeps
// those rendering in their saved order too.

const MAX_DISPLAY = 4;

// ───── Theme colors (colors.commentary, then tournamentInfo) ──────────
//
// The commentary-scoped override is only present in the state when the
// operator set it, so an unset feature falls back to the tournament colors.

function resolveColors(data) {
  const ti = (data && data.tournamentInfo) || {};
  const fc = ((data && data.colors) || {}).commentary || {};
  return {
    themeColor: fc.themeColor || ti.themeColor,
    accentColor: fc.accentColor || ti.accentColor,
  };
}

function applyTournamentColors(colors) {
  if (colors && colors.themeColor) {
    const cardBg = lighten(colors.themeColor, 0.08);
    document.documentElement.style.setProperty(
      "--theme-color", colors.themeColor);
    document.documentElement.style.setProperty(
      "--theme-color-2", darken(colors.themeColor, 0.55));
    document.documentElement.style.setProperty("--card-bg", cardBg);
    // Match the card body text to the card background's luminance.
    document.documentElement.style.setProperty("--card-ink", pickInk(cardBg));
  }
  if (colors && colors.accentColor) {
    document.documentElement.style.setProperty(
      "--accent-color", colors.accentColor);
    document.documentElement.style.setProperty(
      "--accent-ink", pickInk(colors.accentColor));
  }
}

function parseHex(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex);
  if (!m) return null;
  const v = parseInt(m[1], 16);
  return { r: (v >> 16) & 0xff, g: (v >> 8) & 0xff, b: v & 0xff };
}

function toHex(r, g, b) {
  const h = (x) => Math.max(0, Math.min(255, x | 0)).toString(16).padStart(2, "0");
  return `#${h(r)}${h(g)}${h(b)}`;
}

function darken(hex, amount) {
  const rgb = parseHex(hex);
  if (!rgb) return hex;
  return toHex(rgb.r * (1 - amount), rgb.g * (1 - amount), rgb.b * (1 - amount));
}

function lighten(hex, amount) {
  const rgb = parseHex(hex);
  if (!rgb) return hex;
  return toHex(
    rgb.r + (255 - rgb.r) * amount,
    rgb.g + (255 - rgb.g) * amount,
    rgb.b + (255 - rgb.b) * amount);
}

function pickInk(hex) {
  const rgb = parseHex(hex);
  if (!rgb) return "#0a0a0a";
  const luma = 0.2126 * rgb.r + 0.7152 * rgb.g + 0.0722 * rgb.b;
  return luma > 160 ? "#0a0a0a" : "#ffffff";
}

function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// Icon badge glyphs: `icon` holds a stem (core/CommentaryModel.ICONS); the
// glyph is assets/icons/commentary/<stem>.svg painted through a CSS mask so
// it takes the badge's currentColor. The URL is built here and set on the
// element directly (a relative url() in a CSS variable resolves against the
// wrong base), through style.setProperty with a quoted string so a folder
// name holding ' ( ) ; cannot break the declaration.
const ICON_STEM_PATTERN = /^[a-z0-9_]+$/;

function iconUrl(stem) {
  return new URL(
    "../../assets/icons/commentary/" + stem + ".svg", document.baseURI).href;
}

function applyIconMasks(root) {
  for (const glyph of root.querySelectorAll(".role-badge-glyph[data-icon]")) {
    const url = "url(" + JSON.stringify(iconUrl(glyph.dataset.icon)) + ")";
    glyph.style.setProperty("-webkit-mask-image", url);
    glyph.style.setProperty("mask-image", url);
  }
}

// Legacy shapes stored the icon as role text (exact label match).
const LEGACY_ICON_LABELS = {
  "マイク": "mic",
  "拡声器": "megaphone",
  "電話": "phone",
};

function roleBadges(caster) {
  // Current shape: `role` free text + `icon` stem. Legacy fallbacks
  // (second line of defense): a `roles` array, and icon labels typed
  // as role text.
  let iconStem =
    typeof caster.icon === "string" && ICON_STEM_PATTERN.test(caster.icon)
      ? caster.icon : "";
  const list = Array.isArray(caster.roles)
    ? caster.roles
    : (caster.role ? [caster.role] : []);
  const texts = [];
  for (const raw of list) {
    const role = String(raw || "").trim();
    if (!role) continue;
    if (LEGACY_ICON_LABELS[role]) {
      if (!iconStem) iconStem = LEGACY_ICON_LABELS[role];
    } else {
      texts.push(role);
    }
  }
  const badges = [];
  if (iconStem) {
    // The mask is set by applyIconMasks once the card is in the DOM.
    badges.push(
      `<span class="role-badge role-badge-icon">` +
      `<span class="role-badge-glyph" data-icon="${iconStem}"></span></span>`);
  }
  for (const text of texts) {
    badges.push(`<span class="role-badge">${escapeHtml(text)}</span>`);
  }
  return badges.join("");
}

// ───── Rendering ──────────────────────────────────────────────────────

function displayedCasters(commentary) {
  const candidates = [];
  const source = commentary || {};
  for (let i = 1; i <= 12; i++) {
    const caster = source[String(i)];
    if (!caster || typeof caster !== "object") continue;
    // display: 0 = hidden, 1.. = overlay position (legacy true -> 1).
    const order = caster.display === true ? 1 : Number(caster.display) || 0;
    if (order <= 0) continue;
    if (!String(caster.name || "").trim()) continue;
    candidates.push({ order, slot: i, caster });
  }
  candidates.sort((a, b) => a.order - b.order || a.slot - b.slot);
  return candidates.slice(0, MAX_DISPLAY).map((c) => c.caster);
}

async function renderCasters(casters) {
  const bar = document.querySelector(".comms-bar");
  bar.dataset.count = String(casters.length);
  bar.classList.toggle("is-empty", casters.length === 0);
  bar.innerHTML = "";

  for (const caster of casters) {
    const badges = roleBadges(caster);
    const team = String(caster.team || "").trim();
    const twitter = String(caster.twitter || "").trim().replace(/^@/, "");
    const note = String(caster.note || "").trim();

    const card = document.createElement("div");
    card.className = "caster-card";
    // The optional lines go above the main line: the card is pinned to the
    // bar's bottom edge, so a line added below would push every caster's
    // name up (index.css .caster-card).
    card.innerHTML = `
      ${twitter ? `
        <div class="sub-line">
          <span class="twitter">@${escapeHtml(twitter)}</span>
        </div>` : ""}
      ${note ? `<div class="note">${escapeHtml(note)}</div>` : ""}
      <div class="main-line">
        ${badges ? `<span class="role-badges">${badges}</span>` : ""}
        <span class="who">
          ${team ? `<span class="team">${escapeHtml(team)}</span>` : ""}
          <span class="name"></span>
        </span>
      </div>
    `;
    applyIconMasks(card);
    bar.appendChild(card);

    // Transcript adds the romaji reading for JP tags (kuroshiro).
    SetInnerHtml($(card).find(".name"), await Transcript(caster.name));
  }
}

let lastSignature = "";

LoadEverything().then(() => {
  Start = async () => {};

  Update = async (event) => {
    const data = event.data || {};
    const colors = resolveColors(data);

    applyTournamentColors(colors);

    const casters = displayedCasters(data.commentary);
    const signature = JSON.stringify({
      casters,
      theme: colors.themeColor,
      accent: colors.accentColor,
    });
    if (signature === lastSignature) return;
    lastSignature = signature;

    await renderCasters(casters);
  };
});
