#!/usr/bin/env node
// Save the watcher state directory to the GitHub Actions cache under a unique key.
// Cache entries are immutable, so each snapshot needs a new key. Restore uses
// restore-keys and GitHub returns the most recently created prefix match.
import { isFeatureAvailable, saveCache } from "@actions/cache";

const cachePath = process.env.CACHE_PATH;
const cacheKey = process.env.CACHE_KEY;

if (!cachePath || !cacheKey) {
  console.error("CACHE_PATH and CACHE_KEY are required");
  process.exit(2);
}

if (!isFeatureAvailable()) {
  console.error("GitHub Actions cache service is unavailable");
  process.exit(1);
}

const cacheId = await saveCache([cachePath], cacheKey);
if (cacheId === -1) {
  console.log(`Cache not saved for key ${cacheKey} (already exists or empty)`);
} else {
  console.log(`Saved cache ${cacheKey} (id=${cacheId})`);
}
