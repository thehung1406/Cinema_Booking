const HTTPS_AUTHORITY = /^https:\/\/([^/?#]+)/i;
const YOUTUBE_ID = /^[A-Za-z0-9_-]{11}$/;
const YOUTUBE_EMBED_PATH = /^\/embed\/[A-Za-z0-9_-]{11}$/;
const VIMEO_EMBED_PATH = /^\/video\/[0-9]+$/;
const YOUTUBE_HOSTS = new Set(["www.youtube.com", "www.youtube-nocookie.com"]);

function cleanUrl(value) {
  if (typeof value !== "string") return null;
  // Reject characters that URL parsers can strip or interpret as delimiters.
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f-\u009f\\]/u.test(value)) return null;
  return value.replace(/^ +| +$/g, "");
}

function parseHttpsUrl(value) {
  const authority = HTTPS_AUTHORITY.exec(value)?.[1];
  if (!authority || authority.includes("@")) return null;
  try {
    return new URL(value);
  } catch {
    return null;
  }
}

export function safeWebUrl(value) {
  const url = cleanUrl(value);
  if (!url) return null;
  if (url.startsWith("/") && !url.startsWith("//")) return url;
  return parseHttpsUrl(url) ? url : null;
}

export function safeInternalUrl(value) {
  const url = safeWebUrl(value);
  return url?.startsWith("/") ? url : null;
}

export function safeTrailerUrl(value) {
  const candidate = cleanUrl(value);
  const url = candidate && parseHttpsUrl(candidate);
  if (!url || url.port) return null;
  if (YOUTUBE_HOSTS.has(url.hostname) && YOUTUBE_EMBED_PATH.test(url.pathname)) return url.href;
  if (url.hostname === "www.youtube.com" && url.pathname === "/watch") {
    const ids = url.searchParams.getAll("v");
    if (ids.length === 1 && YOUTUBE_ID.test(ids[0])) {
      return "https://www.youtube.com/embed/" + ids[0];
    }
  }
  if (url.hostname === "player.vimeo.com" && VIMEO_EMBED_PATH.test(url.pathname)) return url.href;
  return null;
}
