/** The parts of Perkeep's JSON that the app reads. */

export interface Discovery {
  ownerName: string;
  blobRoot: string;
  searchRoot: string;
  uiRoot: string;
  uploadHelper: string;
  signing: { publicKeyBlobRef: string; signHandler: string };
}

export type Attrs = Record<string, string[] | undefined>;

export interface FileInfo {
  fileName?: string;
  size: number;
  mimeType?: string;
  time?: string;
  modTime?: string;
}

export interface DescribedBlob {
  blobRef: string;
  camliType?: string;
  permanode?: { attr: Attrs; modtime?: string };
  file?: FileInfo;
  image?: { width: number; height: number };
}

export type Meta = Record<string, DescribedBlob | undefined>;

export interface SearchQuery {
  expression?: string;
  constraint?: object;
  sort?: '-created' | 'created' | '-mod' | 'mod';
  limit?: number;
  continue?: string;
  describe?: { depth?: number; at?: string; rules?: { attrs: string[] }[] };
}

export interface SearchPage {
  refs: string[];
  meta: Meta;
  /** Pass back as `continue` for the next page. Absent on the last page. */
  next?: string;
}

export interface Claim {
  blobref: string;
  signer: string;
  permanode: string;
  date: string;
  type: ClaimType;
  attr?: string;
  value?: string;
}

export type ClaimType = 'set-attribute' | 'add-attribute' | 'del-attribute';
