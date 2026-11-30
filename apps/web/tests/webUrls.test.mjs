import assert from "node:assert/strict";
import test from "node:test";
import { safeInternalUrl, safeTrailerUrl, safeWebUrl } from "../src/utils/webUrls.js";

test("web URLs preserve HTTPS and root-relative paths with queries and fragments", () => {
  for (const url of [
    "/posters/film.jpg?size=2",
    "https://docs.example.test/book.pdf?edition=2#page=7",
    "/seat-selection/11",
  ]) assert.equal(safeWebUrl(url), url);
});

test("internal URLs allow only root-relative paths", () => {
  assert.equal(safeInternalUrl(" /seat-selection/11 "), "/seat-selection/11");
  assert.equal(safeInternalUrl("/movie/1?tab=showtimes"), "/movie/1?tab=showtimes");
  for (const url of [
    null, "", "https://example.test/seat-selection/11", "//example.test/seat-selection/11",
    "javascript:", "/seat\\selection", "/seat\nselection",
  ]) assert.equal(safeInternalUrl(url), null, String(url));
});

test("web URLs reject unsafe schemes and ambiguous URL forms", () => {
  for (const url of [
    null, "", "javascript:", "data:,fixture", "http://example.test",
    "//example.test/poster.jpg", "/poster\\image.jpg", "/poster\t.jpg",
    "/poster.jpg\n", "https:///example.test", "https://user@example.test",
    "https://@example.test", "https://example.test:65536",
  ]) assert.equal(safeWebUrl(url), null, String(url));
});

test("trailer URLs allow provider embed paths and convert legacy YouTube watch URLs", () => {
  assert.equal(safeTrailerUrl("https://www.youtube.com/watch?v=abcdefghijk"),
    "https://www.youtube.com/embed/abcdefghijk");
  for (const url of [
    "https://www.youtube-nocookie.com/embed/abcdefghijk?start=1",
    "https://player.vimeo.com/video/12345?h=public-test",
  ]) assert.equal(safeTrailerUrl(url), url);
});

test("trailer URLs reject unsupported hosts, routes and invalid video IDs", () => {
  for (const url of [
    "javascript:", "/trailer",
    "https://www.youtube.com.example.test/embed/abcdefghijk",
    "https://video.example.test/embed/abcdefghijk",
    "https://www.youtube.com:8443/embed/abcdefghijk",
    "https://www.youtube.com/other/abcdefghijk",
    "https://www.youtube.com/watch?v=abcdefghijk&v=",
    "https://www.youtube.com/watch?v=short",
    "https://player.vimeo.com/video/not-numeric",
  ]) assert.equal(safeTrailerUrl(url), null, url);
});
