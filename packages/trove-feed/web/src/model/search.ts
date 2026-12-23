/**
 * The feed's search as Perkeep constraint JSON. Search expressions have no
 * free words, and what the user types must never be read as syntax, so it is
 * only ever a constraint value.
 */
import type { Search } from './route';

export const CHIP_LABELS = {
  all: 'All',
  photos: 'Photos',
  notes: 'Notes',
  links: 'Links',
  documents: 'Documents',
  media: 'Audio and video',
  mine: 'My types',
} as const;

export type Chip = keyof typeof CHIP_LABELS;

const MONTHS = [
  'january',
  'february',
  'march',
  'april',
  'may',
  'june',
  'july',
  'august',
  'september',
  'october',
  'november',
  'december',
];
// A month with no year means that month in any year from this one on.
const FIRST_YEAR = 1970;

type Constraint = object;

function join(op: 'and' | 'or', [first, ...rest]: Constraint[]): Constraint {
  if (!rest.length) return first!;
  // A balanced tree stays shallow for the many months of "may".
  const all = [first!, ...rest];
  const half = Math.ceil(all.length / 2);
  return { logical: { op, a: join(op, all.slice(0, half)), b: join(op, all.slice(half)) } };
}

export const and = (...of: Constraint[]) => join('and', of);
export const or = (...of: Constraint[]) => join('or', of);
const not = (a: Constraint) => ({ logical: { op: 'not', a } });
export const has = (attr: string) => ({ permanode: { attr, numValue: { min: 1 } } });
const file = (match: object) => ({ permanode: { attr: 'camliContent', valueInSet: { file: match } } });
const mime = (match: object) => file({ mimeType: match });

const CHIPS: Record<Exclude<Chip, 'all'>, Constraint> = {
  photos: mime({ hasPrefix: 'image/' }),
  notes: or(
    and(
      or(
        mime({ hasPrefix: 'text/plain' }),
        // A note that starts with a tag. See mimeOf.
        file({ mimeType: { hasPrefix: 'text/html' }, fileName: { hasSuffix: '.txt' } }),
      ),
      not(has('url')),
    ),
    has('content'),
  ),
  links: and(has('url'), not(mime({ hasPrefix: 'image/' }))),
  documents: mime({ equals: 'application/pdf' }),
  media: or(mime({ hasPrefix: 'video/' }), mime({ hasPrefix: 'audio/' })),
  mine: has('camliNodeType'),
};

/** The word in a title, tag, url, caption, content or file name. */
function text(word: string): Constraint {
  const contains = { contains: word, caseInsensitive: true };
  return or(
    ...['title', 'tag', 'url', 'description', 'content'].map((attr) => ({
      permanode: { attr, valueMatches: contains },
    })),
    file({ fileName: contains }),
  );
}

/** A content date in these local months: from `month`, up to `end`. */
function dated(year: number, month: number, end = month + 1): Constraint {
  return {
    permanode: {
      time: {
        // `after` leaves out the instant it names.
        after: new Date(new Date(year, month).getTime() - 1).toISOString(),
        before: new Date(year, end).toISOString(),
      },
    },
  };
}

const monthOf = (word = '') => MONTHS.indexOf(word.toLowerCase());
const yearOf = (word = '') => (/^[12]\d{3}$/.test(word) ? Number(word) : undefined);

/** One constraint for each word, or for a month and its year. */
function words(q: string, now: Date): Constraint[] {
  const all = q.split(/\s+/).filter(Boolean);
  const found: Constraint[] = [];
  for (let index = 0; index < all.length; index++) {
    const word = all[index]!;
    const next = all[index + 1];
    const month = monthOf(word) >= 0 ? monthOf(word) : monthOf(next);
    const year = yearOf(word) ?? yearOf(next);
    const pair = (monthOf(word) >= 0 && yearOf(next)) || (yearOf(word) && monthOf(next) >= 0);
    if (pair) {
      found.push(or(dated(year!, month), and(text(word), text(next!))));
      index++;
    } else if (monthOf(word) >= 0) {
      const years = Array.from({ length: now.getFullYear() + 2 - FIRST_YEAR }, (_, i) => FIRST_YEAR + i);
      found.push(or(text(word), ...years.map((each) => dated(each, month))));
    } else if (yearOf(word)) {
      found.push(or(text(word), dated(year!, 0, 12)));
    } else {
      found.push(text(word));
    }
  }
  return found;
}

/** What the list of hidden records asks for. */
export const HIDDEN = { permanode: { attr: 'camliDefVis', value: 'hide' } };

/** Hidden records are left out of every search. */
export function constraintFor({ q, chip }: Search, now = new Date()): Constraint {
  return and(
    { permanode: { skipHidden: true } },
    ...(chip === 'all' ? [] : [CHIPS[chip]]),
    ...words(q, now),
  );
}
