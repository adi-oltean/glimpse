/**
 * Color configuration for Glimpse UI.
 *
 * Tier colors: fixed palette for the 7 tier/screening categories.
 * Score colors: continuous rainbow gradient mapped to the realistic
 *   score range (3–9). Scores outside this range clamp to the
 *   endpoints. The rainbow uses HSL hue rotation: red/orange (low)
 *   → yellow → green → blue → purple (high).
 *
 * Used by: app.js (scatter dots, legends, tier badges, cards).
 * Edit this file to change the color scheme globally.
 */

// ---- tier colors (fixed palette) ----------------------------------------

const TIER_COLORS = {
  top:            { r: 180, g: 130, b: 255 },  // purple
  above_average:  { r: 88,  g: 166, b: 255 },  // blue
  average:        { r: 63,  g: 200, b: 80  },  // green
  below_average:  { r: 230, g: 200, b: 50  },  // yellow
  flagged:        { r: 230, g: 200, b: 50  },  // yellow (same as below_average)
};

// Scatter-only tier categories (screening stages)
const SCATTER_TIER_COLORS = {
  prescreened_out: { r: 220, g: 60,  b: 50, dim: true },  // red
  screened_out:    { r: 230, g: 140, b: 40, dim: true },  // orange
  unscored:        { r: 100, g: 100, b: 100, dim: true }, // gray
};

function tierColorRgb(tier) {
  const t = (tier || '').toLowerCase();
  return TIER_COLORS[t] || { r: 100, g: 100, b: 100 };
}

function tierColorCss(tier) {
  const c = tierColorRgb(tier);
  return `rgb(${c.r},${c.g},${c.b})`;
}


// ---- score rainbow (continuous gradient) --------------------------------

// Default score range (used only when no data range is provided).
// In practice the scatter always passes the actual data min/max.
const SCORE_LO = 3.0;
const SCORE_HI = 9.0;

// Explicit color stops for the score rainbow. Each stop is
// [normalized_position, R, G, B]. The gradient interpolates
// linearly between adjacent stops.
//
// The stops cover: dark red → red → orange → brown/amber →
// yellow → green → teal → blue → purple. This is a richer
// spectrum than a simple HSL hue rotation.
const SCORE_STOPS = [
  [0.00, 140,  30,  30],  // dark red (worst)
  [0.10, 200,  50,  40],  // red
  [0.22, 220, 120,  40],  // orange
  [0.32, 180, 120,  50],  // brown / amber
  [0.42, 210, 190,  50],  // yellow
  [0.55,  63, 200,  80],  // green
  [0.68,  40, 180, 170],  // teal
  [0.80,  88, 166, 255],  // blue
  [1.00, 180, 130, 255],  // purple (best)
];

/**
 * Interpolate between two color stops at a given normalized t.
 */
function _lerpStop(lo, hi, t) {
  return {
    r: Math.round(lo[1] + (hi[1] - lo[1]) * t),
    g: Math.round(lo[2] + (hi[2] - lo[2]) * t),
    b: Math.round(lo[3] + (hi[3] - lo[3]) * t),
  };
}

/**
 * Convert a float score to an RGB object using the multi-stop
 * rainbow gradient. The full spectrum is mapped to [lo, hi].
 * MIN of the data → dark red (stop 0). MAX → purple (stop 1).
 *
 * @param {number} val - the score value
 * @param {number} [lo] - data minimum (default SCORE_LO)
 * @param {number} [hi] - data maximum (default SCORE_HI)
 * @returns {{r,g,b}|null} null for unscored (val=0)
 */
function scoreToRgb(val, dataLo, dataHi) {
  if (!val || val === 0) return null;
  if (dataLo === undefined) dataLo = SCORE_LO;
  if (dataHi === undefined) dataHi = SCORE_HI;
  const range = dataHi - dataLo;
  const norm = range > 0 ? Math.max(0, Math.min((val - dataLo) / range, 1.0)) : 0.5;
  // Find the two surrounding stops
  let sLo = SCORE_STOPS[0];
  let sHi = SCORE_STOPS[SCORE_STOPS.length - 1];
  for (let i = 0; i < SCORE_STOPS.length - 1; i++) {
    if (norm >= SCORE_STOPS[i][0] && norm <= SCORE_STOPS[i + 1][0]) {
      sLo = SCORE_STOPS[i];
      sHi = SCORE_STOPS[i + 1];
      break;
    }
  }
  const span = sHi[0] - sLo[0];
  const t = span > 0 ? (norm - sLo[0]) / span : 0;
  return _lerpStop(sLo, sHi, t);
}

/**
 * CSS color string from a float score. Returns gray for unscored.
 */
function scoreColorCss(val, dataLo, dataHi) {
  const rgb = scoreToRgb(val, dataLo, dataHi);
  if (!rgb) return 'rgb(80,80,80)';
  return `rgb(${rgb.r},${rgb.g},${rgb.b})`;
}

/**
 * Legend items for score-based color mode.
 * Shows ~7 evenly spaced values between dataLo and dataHi,
 * each with the color it maps to. Adapts to the actual data range.
 */
function scoreColorLegend(dimLabel, dataLo, dataHi) {
  if (dataLo === undefined) dataLo = SCORE_LO;
  if (dataHi === undefined) dataHi = SCORE_HI;
  const steps = 7;
  const span = dataHi - dataLo;
  const items = [{ color: '#c9d1d9', label: dimLabel, isTitle: true }];
  for (let i = steps - 1; i >= 0; i--) {
    const val = dataLo + (span * i / (steps - 1));
    const label = val.toFixed(1);
    items.push({ color: scoreColorCss(val, dataLo, dataHi), label: label });
  }
  return items;
}


// ---- confidence → whisker length ----------------------------------------

// Maximum whisker half-length in SCORE UNITS (data coordinates).
// At confidence=0, the whisker extends ±MAX_WHISKER_HALF from the dot.
// At confidence=1, no whisker.
const MAX_WHISKER_HALF = 5.0;

/**
 * Map a confidence value [0, 1] to a whisker half-length in score
 * units. Uses a power curve so high-confidence dots get very short
 * whiskers while low-confidence ones grow aggressively.
 *
 * Adjust the exponent to tune the curve:
 *   1.0 = linear (confidence 0.1 → 90% of max)
 *   1.5 = moderate (confidence 0.1 → 85% of max)
 *   2.0 = aggressive (confidence 0.1 → 81% of max)
 */
const WHISKER_EXPONENT = 1.5;

function confidenceToWhiskerHalf(confidence) {
  if (confidence >= 1.0) return 0;
  if (confidence <= 0) return MAX_WHISKER_HALF;
  return Math.pow(1 - confidence, WHISKER_EXPONENT) * MAX_WHISKER_HALF;
}

/**
 * Given a judge axis key (e.g., 'judge_fit'), return the
 * corresponding confidence key (e.g., 'judge_fit_conf').
 * Returns null if the axis isn't a judge axis.
 */
function judgeConfKey(axisKey) {
  if (axisKey && axisKey.startsWith('judge_') && !axisKey.endsWith('_conf')) {
    return axisKey + '_conf';
  }
  return null;
}
