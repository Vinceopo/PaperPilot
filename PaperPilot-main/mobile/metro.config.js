const { getDefaultConfig } = require("expo/metro-config");

const config = getDefaultConfig(__dirname);
// Bundled pdf.js worker source (Issue 3) is shipped as a text asset.
if (!config.resolver.assetExts.includes("txt")) {
  config.resolver.assetExts.push("txt");
}
module.exports = config;
