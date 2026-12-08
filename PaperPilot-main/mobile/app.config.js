/** Extends app.json. EAS / local env override API + web-wrapper settings. */
function truthyFlag(value, fallback) {
  if (value === undefined || value === null || value === "") return fallback;
  return !["0", "false", "no", "off"].includes(String(value).trim().toLowerCase());
}

module.exports = ({ config }) => {
  const apiUrl = process.env.PAPERPILOT_API_URL || config.extra?.apiUrl;
  const webUrl =
    process.env.PAPERPILOT_WEB_URL ||
    config.extra?.webUrl ||
    (typeof apiUrl === "string" ? apiUrl.replace(/\/api\/?$/, "") : null) ||
    "https://paperpilotphh.vercel.app";

  return {
    ...config,
    extra: {
      ...config.extra,
      apiUrl,
      webUrl,
      useWebWrapper: truthyFlag(
        process.env.PAPERPILOT_USE_WEB_WRAPPER,
        config.extra?.useWebWrapper ?? true
      ),
    },
  };
};
