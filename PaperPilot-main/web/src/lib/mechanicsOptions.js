/**
 * Dropdown choices for Format Mechanics fields.
 * The labels must match machinelearning/app/mechanics_options.py; the checker parses them.
 */

/**
 * Suggested typefaces for Format Fields “Type”.
 * Any font name may be typed — this list is only shortcuts, not a closed allow-list.
 */
export const FONT_FAMILIES = [
  "Times New Roman",
  "Arial",
  "Calibri",
  "Cambria",
  "Georgia",
  "Garamond",
  "Linux Biolinum O",
  "Linux Libertine O",
  "Libertinus Serif",
  "TeXGyreTermes",
  "Palatino Linotype",
  "Book Antiqua",
  "Bookman Old Style",
  "Century",
  "Century Gothic",
  "Century Schoolbook",
  "Arial Black",
  "Arial Narrow",
  "Candara",
  "Comic Sans MS",
  "Consolas",
  "Constantia",
  "Corbel",
  "Courier New",
  "Franklin Gothic Medium",
  "Helvetica",
  "Impact",
  "Lucida Console",
  "Lucida Sans Unicode",
  "Microsoft Sans Serif",
  "Rockwell",
  "Segoe UI",
  "Tahoma",
  "Trebuchet MS",
  "Verdana",
];

export const PAGE_NO_NUMBERS = "No page numbers";
export const PAGE_POSITIONS = [
  "Top left",
  "Top center",
  "Top right",
  "Bottom left",
  "Bottom center",
  "Bottom right",
  PAGE_NO_NUMBERS,
];

export const TITLE_PAGE_OPTIONS = ["Hidden but counted", "Hidden and not counted", "Number shown"];

export const CHAPTER_FIRST_PAGE_OPTIONS = [
  "No page number shown",
  "Same position as other pages",
  ...PAGE_POSITIONS.filter((position) => position !== PAGE_NO_NUMBERS),
];

export const PRELIMINARY_STYLE_OPTIONS = ["Lowercase Roman (i, ii, iii)", "Arabic (1, 2, 3)"];

export const BODY_NUMBERING_OPTIONS = ["Arabic, restart at 1 on Chapter 1", "Arabic, continuous"];

export const CHAPTER_MARKER_OPTIONS = [
  { value: "chapter_roman", label: "CHAPTER I, CHAPTER II…" },
  { value: "chapter_arabic", label: "Chapter 1, Chapter 2…" },
  { value: "back_matter", label: "References, Bibliography, Appendices" },
  { value: "preliminary", label: "Preliminary headings (Abstract, Acknowledgment, Table of Contents…)" },
];

export const WORD_SPACING_OPTIONS = ["One space between words and after periods", "Two spaces after periods"];

export const LANDSCAPE_OPTIONS = ["Allowed for tables and figures", "Allowed on any page"];

/** Word supports Heading 1-9; a format shows as many levels as it defines. */
export const MAX_HEADING_LEVELS = 9;
export const DEFAULT_HEADING_LEVELS = 2;

export const HEADING_STYLE_FIELDS = [
  { key: "bold", label: "Weight", options: [{ value: "Bold", label: "Bold" }, { value: "Not bold", label: "Not bold" }] },
  {
    key: "italic",
    label: "Italic",
    options: [
      { value: "Italic", label: "Italic" },
      { value: "Not italic", label: "Not italic" },
    ],
  },
  { key: "case", label: "Case", options: [{ value: "upper", label: "ALL CAPS" }, { value: "title", label: "Title Case" }] },
  {
    key: "alignment",
    label: "Alignment",
    options: [{ value: "center", label: "Centered" }, { value: "left", label: "Flush left" }],
  },
];

/** Map stored / extracted weight+italic tokens to the Format Fields labels. */
export function canonicalHeadingWeight(value) {
  const text = lower(value);
  if (!text || text === "ignore") return text === "ignore" ? "IGNORE" : "";
  if (["yes", "true", "bold", "y"].includes(text)) return "Bold";
  if (["no", "false", "not bold", "n", "regular", "normal"].includes(text)) return "Not bold";
  return clean(value);
}

export function canonicalHeadingItalic(value) {
  const text = lower(value);
  if (!text || text === "ignore") return text === "ignore" ? "IGNORE" : "";
  if (["yes", "true", "italic", "y"].includes(text)) return "Italic";
  if (["no", "false", "not italic", "n", "roman", "regular", "normal"].includes(text)) return "Not italic";
  return clean(value);
}

function headingFlagIsOn(value, kind) {
  const text = lower(value);
  if (!text || text === "ignore") return null;
  if (kind === "bold") {
    if (["yes", "true", "bold", "y"].includes(text)) return true;
    if (["no", "false", "not bold", "n", "regular", "normal"].includes(text)) return false;
  }
  if (kind === "italic") {
    if (["yes", "true", "italic", "y"].includes(text)) return true;
    if (["no", "false", "not italic", "n", "roman", "regular", "normal"].includes(text)) return false;
  }
  return null;
}

/** Every rule one heading level can carry, in display order. */
export const HEADING_RULE_FIELDS = [{ key: "size", label: "Size (pt)" }, ...HEADING_STYLE_FIELDS];

const clean = (value) => String(value ?? "").replace(/\s+/g, " ").trim();
const lower = (value) => clean(value).toLowerCase();

export function paginationOmitsAllNumbers(value) {
  const text = lower(value);
  if (!text) return false;
  if (text === lower(PAGE_NO_NUMBERS)) return true;
  return (
    /\bno\s+page\s+numbers\b/.test(text) ||
    /\bwithout\s+page\s+numbers?\b/.test(text) ||
    /\bpage\s+numbers?\s+not\s+required\b/.test(text) ||
    /\bunnumbered\s+(?:manuscript|document|paper|thesis)\b/.test(text) ||
    /\bdo\s+not\s+(?:use|include|put|require)\s+page\s+numbers?\b/.test(text) ||
    /\bentire\s+(?:manuscript|document|paper).{0,40}no\s+page\s+numbers?\b/.test(text)
  );
}

export function canonicalPagePosition(value) {
  if (paginationOmitsAllNumbers(value)) return PAGE_NO_NUMBERS;
  const text = lower(value);
  const vertical = /\b(top|upper|header)\b/.test(text) ? "Top" : /\b(bottom|lower|footer)\b/.test(text) ? "Bottom" : "";
  const horizontal = /\bleft\b/.test(text)
    ? "left"
    : /\bright\b/.test(text)
      ? "right"
      : /\b(cent(?:er|re|ered|red)|middle)\b/.test(text)
        ? "center"
        : "";
  return vertical && horizontal ? `${vertical} ${horizontal}` : clean(value);
}

export function canonicalChapterFirstPage(value) {
  const text = lower(value);
  if (!text) return "";
  if (/\b(bottom|lower|footer)\b/.test(text) && /cent(?:er|re)|middle/.test(text)) return "Bottom center";
  if (/\b(no|not|without|hidden|hide|suppress\w*|omit\w*|none)\b/.test(text)) return "No page number shown";
  if (/\b(same|shown|show|numbered|visible|display\w*)\b/.test(text)) return "Same position as other pages";
  return clean(value);
}

export function canonicalTitlePage(value) {
  const text = lower(value);
  if (!text) return "";
  if (/not\s+(?:be\s+)?counted|uncounted|(?:does|do)\s+not\s+count|excluded/.test(text)) return "Hidden and not counted";
  if (/\b(no|not|without|hidden|hide|suppress\w*|omit\w*|none)\b/.test(text)) return "Hidden but counted";
  if (/\b(shown|show|numbered|visible|display\w*)\b/.test(text)) return "Number shown";
  // Keep school-specific wording — Format Fields are not a closed enum.
  return clean(value);
}

export function canonicalPreliminaryStyle(value) {
  const text = lower(value);
  if (/roman|\bi\s*,\s*ii\b/.test(text)) return PRELIMINARY_STYLE_OPTIONS[0];
  if (/arabic|\b1\s*,\s*2\b/.test(text)) return PRELIMINARY_STYLE_OPTIONS[1];
  return clean(value);
}

export function canonicalBodyNumbering(value) {
  const text = lower(value);
  if (/restart|re-start|(?:start|begin)s?\s+(?:again\s+)?(?:at|with|from)\s+(?:1|one)\b/.test(text)) {
    return BODY_NUMBERING_OPTIONS[0];
  }
  if (/continu/.test(text)) return BODY_NUMBERING_OPTIONS[1];
  return "";
}

const MARKER_KEYS = CHAPTER_MARKER_OPTIONS.map((option) => option.value);

export function canonicalChapterMarkers(value) {
  const items = Array.isArray(value) ? value : typeof value === "string" ? value.split(/[\n;]+/) : [];
  const keys = [];
  for (const item of items) {
    const raw = clean(item);
    const text = raw.toLowerCase();
    const found = MARKER_KEYS.includes(raw) ? [raw] : [];
    if (!found.length) {
      if (/chapter\s+(?:i\b|ii\b|roman)/.test(text)) found.push("chapter_roman");
      if (/chapter\s+(?:1\b|2\b|arabic)/.test(text)) found.push("chapter_arabic");
      if (/reference|bibliograph|append/.test(text)) found.push("back_matter");
      if (/prelim|abstract|acknowledg|table of contents|dedication/.test(text)) found.push("preliminary");
    }
    for (const key of found) if (!keys.includes(key)) keys.push(key);
  }
  return keys;
}

export function canonicalWordSpacing(value) {
  const text = lower(value);
  if (/\b(two|2|double)\s+spaces?\b/.test(text)) return WORD_SPACING_OPTIONS[1];
  if (/\b(one|1|single)\s+space\b|no\s+double\s+spac/.test(text)) return WORD_SPACING_OPTIONS[0];
  return clean(value);
}

/** Preset line-spacing multiples shown in Format Fields (not in/pt/cm — those are lengths). */
export const LINE_SPACING_OPTIONS = [
  { value: "1", label: "1" },
  { value: "1.15", label: "1.15" },
  { value: "1.5", label: "1.5" },
  { value: "2", label: "2" },
];

/** True while the user is mid-typing a number (e.g. "2." or "."). Do not snap these. */
export function isIncompleteNumericEntry(value) {
  const text = String(value ?? "").trim().replace(/,/g, ".");
  if (!text) return false;
  return text === "." || /^-?\d+\.$/.test(text) || /^-?\.$/.test(text);
}

/** Map Double / single / exact presets; keep other typed multiples as the user set them. */
export function canonicalLineSpacing(value) {
  const raw = clean(value);
  if (!raw || raw === "IGNORE") return raw;
  // Never rewrite in-progress decimals — Format Fields must stay typeable (2. → 2.4, not 24).
  if (isIncompleteNumericEntry(raw)) return raw;
  const text = lower(raw);
  if (/\bdouble\b/.test(text)) return "2";
  if (/\bsingle\b/.test(text)) return "1";
  if (/one[\s-]+and[\s-]+a[\s-]+half|1\s*½/.test(text)) return "1.5";
  const match = text.replace(/,/g, ".").match(/\d+(?:\.\d+)?/);
  if (!match) return raw;
  const number = Number(match[0]);
  if (!(number >= 0.8 && number <= 3)) return raw;
  // Exact preset match only (e.g. 1.50 → 1.5). Any other typed multiple is kept.
  const tidy = Number(number.toFixed(3));
  for (const option of LINE_SPACING_OPTIONS) {
    if (Number(option.value) === tidy) return option.value;
  }
  return String(tidy);
}

export function canonicalLandscapePages(value) {
  const text = lower(value);
  if (!text) return "";
  // "Not allowed" / prohibit language → NA (no special landscape exception).
  if (/\b(not|never|no)\b.{0,24}\b(allow|landscape|sideways|orient)/.test(text) || /\b(prohibit|forbid|disallow)\b/.test(text)) {
    return "";
  }
  if (/table|figure|chart|wide/.test(text)) return LANDSCAPE_OPTIONS[0];
  if (/\b(any|all|allowed|yes)\b/.test(text)) return LANDSCAPE_OPTIONS[1];
  return clean(value);
}

export function headingLabel(index) {
  return `Heading ${index + 1}`;
}

/** One heading level in the form; `fields` lists the rules shown for it. */
export function emptyHeading() {
  return { size: "", bold: "", italic: "", case: "", alignment: "", fields: [] };
}

/**
 * Rules `font` → one form entry per heading level the format defines
 * (Bold/Not bold, Italic/Not italic, "upper"/"title", "center"/"left", "" = NA).
 */
export function headingsFromRules(font = {}) {
  const styles = font.heading_styles && typeof font.heading_styles === "object" ? font.heading_styles : {};
  // Older formats stored one "Heading 3 and content size" value for both.
  const legacyHeading3 = font.body_size == null ? font.heading3_content_size : null;
  const sizeOf = (n) => {
    const value = font[`heading${n}_size`] ?? (n === 3 ? legacyHeading3 : null);
    return value == null ? "" : String(value);
  };
  const styleOf = (n) => {
    const item = styles[`heading${n}`];
    return item && typeof item === "object" ? item : {};
  };
  let count = Math.min(MAX_HEADING_LEVELS, Math.max(0, Math.floor(Number(font.heading_levels) || 0)));
  for (let n = 1; n <= MAX_HEADING_LEVELS; n += 1) {
    if (sizeOf(n) || Object.keys(styleOf(n)).length) count = Math.max(count, n);
  }
  return Array.from({ length: count }, (_, index) => {
    const item = styleOf(index + 1);
    const heading = { ...emptyHeading(), size: sizeOf(index + 1) };
    if (item.bold === true) heading.bold = "Bold";
    else if (item.bold === false) heading.bold = "Not bold";
    else if (item.bold != null && item.bold !== "") heading.bold = canonicalHeadingWeight(item.bold);
    if (item.italic === true) heading.italic = "Italic";
    else if (item.italic === false) heading.italic = "Not italic";
    else if (item.italic != null && item.italic !== "") heading.italic = canonicalHeadingItalic(item.italic);
    if (["upper", "title"].includes(item.case)) heading.case = item.case;
    if (["center", "left"].includes(item.alignment)) heading.alignment = item.alignment;
    heading.fields = HEADING_RULE_FIELDS.map((field) => field.key).filter((key) => heading[key] !== "");
    return heading;
  });
}

function isIgnoreOrEmpty(value) {
  const text = String(value ?? "").trim();
  return !text || /^ignore$/i.test(text);
}

/** True when the heading card was deleted or has no rules left (same as IGNORE). */
export function headingHasNoRules(heading) {
  if (!heading) return true;
  const fields = Array.isArray(heading.fields) ? heading.fields : null;
  if (fields) {
    if (!fields.length) return true;
    return fields.every((key) => isIgnoreOrEmpty(heading?.[key]));
  }
  return HEADING_RULE_FIELDS.every((field) => isIgnoreOrEmpty(heading?.[field.key]));
}

/** Form headings → `heading{n}_size`, `heading_styles`, and `heading_levels` for `rules.font`. */
export function headingsToRules(headings) {
  const list = (Array.isArray(headings) ? headings : []).slice(0, MAX_HEADING_LEVELS);
  const out = {};
  const styles = {};
  let highest = 0;
  list.forEach((heading, index) => {
    const level = index + 1;
    // Deleted heading or cleared rules → omit this level (no scan check).
    if (headingHasNoRules(heading)) return;
    const enabled = new Set(
      Array.isArray(heading?.fields) && heading.fields.length
        ? heading.fields
        : HEADING_RULE_FIELDS.map((field) => field.key)
    );
    let hasSize = false;
    if (enabled.has("size")) {
      const sizeRaw = String(heading?.size ?? "").trim();
      if (sizeRaw && !/^ignore$/i.test(sizeRaw)) {
        const size = Number(sizeRaw);
        if (!Number.isNaN(size)) {
          out[`heading${level}_size`] = size;
          hasSize = true;
        }
      }
    }
    const style = {};
    for (const flag of ["bold", "italic"]) {
      if (!enabled.has(flag)) continue;
      const parsed = headingFlagIsOn(heading?.[flag], flag);
      if (parsed === true) style[flag] = true;
      else if (parsed === false) style[flag] = false;
      // IGNORE / blank → omit (no style rule for this flag)
    }
    // Never persist IGNORE as a case/alignment value - that faked coverage client-side
    // then disappeared after server normalize and blocked save.
    if (enabled.has("case") && !isIgnoreOrEmpty(heading?.case)) style.case = heading.case;
    if (enabled.has("alignment") && !isIgnoreOrEmpty(heading?.alignment)) {
      style.alignment = heading.alignment;
    }
    if (Object.keys(style).length) styles[`heading${level}`] = style;
    if (hasSize || Object.keys(style).length) highest = level;
  });
  if (Object.keys(styles).length) out.heading_styles = styles;
  if (highest) out.heading_levels = highest;
  return out;
}
