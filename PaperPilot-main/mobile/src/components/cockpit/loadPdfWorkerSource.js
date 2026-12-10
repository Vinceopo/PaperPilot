import { Asset } from "expo-asset";
import * as FileSystem from "expo-file-system/legacy";

/** pdf.js 3.11.174 worker, loaded as a normal script for main-thread (fake worker) mode. */
// eslint-disable-next-line @typescript-eslint/no-var-requires
const workerAssetModule = require("../../../assets/pdf.worker.min.js.txt");

let cached = null;
let loading = null;

/**
 * Returns the classic pdf.worker.min.js source string (bundled in the app).
 * Cached after the first read so every WebView shares one copy in memory.
 */
export async function loadPdfWorkerSource() {
  if (cached != null) return cached;
  if (loading) return loading;
  loading = (async () => {
    const asset = Asset.fromModule(workerAssetModule);
    await asset.downloadAsync();
    const uri = asset.localUri || asset.uri;
    if (!uri) throw new Error("pdf-worker-asset");
    cached = await FileSystem.readAsStringAsync(uri);
    return cached;
  })();
  try {
    return await loading;
  } finally {
    loading = null;
  }
}
