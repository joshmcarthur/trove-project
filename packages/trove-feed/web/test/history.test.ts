import { describe, expect, it } from 'vitest';

import { diary } from '../src/model/history';

const claim = (second: number, type: string, attr: string, value = '') => ({
  date: `2026-01-01T00:00:0${second}Z`,
  type: `${type}-attribute`,
  attr,
  value,
});

describe('diary', () => {
  it('tells the claims in date order, knowing what came before each', () => {
    const steps = diary([
      claim(3, 'set', 'title', 'Sea'),
      claim(1, 'set', 'title', 'Beach'),
      claim(2, 'add', 'tag', 'summer'),
      claim(4, 'add', 'trove-seen', 'x'),
    ]);
    expect(steps.map((step) => step.text)).toEqual(['Named “Beach”', 'Tagged “summer”', 'Renamed to “Sea”']);
    expect(steps[0]!.date).toBe('2026-01-01T00:00:01Z');
  });

  it('never tells a removal as an addition', () => {
    const steps = diary([
      claim(1, 'add', 'tag', 'summer'),
      claim(2, 'del', 'tag', 'summer'),
      claim(3, 'del', 'tag'),
      claim(4, 'del', 'camliMember', 'sha224-aa'),
      claim(5, 'set', 'camliDefVis', 'hide'),
      claim(6, 'del', 'camliDefVis'),
      claim(7, 'del', 'mood', 'calm'),
      claim(8, 'del', 'title'),
      claim(9, 'set', 'title', 'Again'),
    ]);
    expect(steps.map((step) => step.text)).toEqual([
      'Tagged “summer”',
      'Removed tag “summer”',
      'Removed all tags',
      'Removed an item',
      'Hid it',
      'Made it visible again',
      'Removed “calm” from mood',
      'Removed the title',
      'Named “Again”',
    ]);
  });
});
