/**
 * What a draft becomes. The same record shape as `capture` in trove-perkeep.
 * It never sets dateCreated, which would override the date inside a photo.
 */

export interface Capture {
  file: Blob;
  fileName: string;
  /** RFC 3339. Perkeep dates a file with no date of its own by this. */
  modtime: string;
  title?: string;
  url?: string;
}

// As in trove_perkeep capture_text.
const TEXT_NAME = 'shared-text.txt';

/** The address, when the text is one http or https URL and nothing else. */
export function linkIn(text: string): string | undefined {
  const value = text.trim();
  if (/\s/.test(value) || !/^https?:\/\/[^/\\]/i.test(value) || !URL.canParse(value)) return undefined;
  return value;
}

/** A link or a note, or nothing for blank text. `at` is when it was written. */
export function textCapture(text: string, title: string, at: Date): Capture | undefined {
  if (!text.trim()) return undefined;
  const url = linkIn(text);
  return {
    file: new Blob([url ?? text]),
    fileName: TEXT_NAME,
    modtime: at.toISOString(),
    title: title.trim() || undefined,
    url,
  };
}

export function photoCapture(photo: File, title: string): Capture {
  return {
    file: photo,
    fileName: photo.name || 'photo',
    modtime: new Date(photo.lastModified).toISOString(),
    title: title.trim() || undefined,
  };
}

/**
 * The attributes to set, in order. camliContent is first, so a record that
 * stops half written still shows what was captured.
 */
export function captureAttrs(fileRef: string, { fileName, title, url }: Capture): [attr: string, value: string][] {
  const attrs: [string, string][] = [
    ['camliContent', fileRef],
    ['trove-consider', 'true'],
    ['fileName', fileName],
  ];
  if (title) attrs.push(['title', title]);
  if (url) attrs.push(['url', url]);
  return attrs;
}
