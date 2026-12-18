/** App state: the public database (signals) and your local lists (IndexedDB via Dexie). */
import { computed, signal } from '@preact/signals';
import { local } from './db';
import { migrateMarks, mergeMarks, resolveId, roundRating, todayIso, type Backup } from './logic';
import type { Db, Mark, MarkStatus, NowPlaying, Settings, SpinEvent } from './types';
import { DEFAULT_SETTINGS } from './types';

export const data = signal<Db | null>(null);
export const dataError = signal<string | null>(null);
export const refreshing = signal(false);
export const marks = signal<Map<string, Mark>>(new Map());
export const follows = signal<Set<string>>(new Set());
export const spins = signal<SpinEvent[]>([]);
export const settings = signal<Settings>(DEFAULT_SETTINGS);
export const persisted = signal<boolean | null>(null);
/** Up next, in order. Separate from Want to see, and never offered by Spin. */
export const queue = signal<string[]>([]);
export const nowPlaying = signal<NowPlaying | null>(null);
export const ready = signal(false);

export const specialsById = computed(() => new Map((data.value?.specials || []).map((s) => [s.id, s])));

const DATA_URL = `${import.meta.env.BASE_URL}data/db.json`;

export async function init() {
  const [cached, s, ms, fs, sp, q, np] = await Promise.all([
    local.getCachedData(),
    local.getSettings(),
    local.marks.toArray(),
    local.follows.toArray(),
    local.spins.orderBy('at').reverse().limit(500).toArray(),
    local.kv.get('queue'),
    local.kv.get('nowPlaying'),
  ]);
  queue.value = (q?.value as string[]) || [];
  nowPlaying.value = (np?.value as NowPlaying) || null;
  settings.value = { ...DEFAULT_SETTINGS, ...(s || {}), seenComedianExempt: s?.seenComedianExempt || [], weights: { ...DEFAULT_SETTINGS.weights, ...(s?.weights || {}) }, spin: { ...DEFAULT_SETTINGS.spin, ...(s?.spin || {}) } };
  marks.value = new Map(ms.map((m) => [m.id, m]));
  follows.value = new Set(fs.map((f) => f.slug));
  spins.value = sp;
  if (cached) await setData(cached);
  ready.value = true;
  refresh(); // new data loads in the background
  if (navigator.storage?.persisted) persisted.value = await navigator.storage.persisted();
}

async function setData(d: Db) {
  data.value = d;
  // Records merged upstream: move your marks to the surviving ID.
  if (d.redirects && Object.keys(d.redirects).length) {
    const all = [...marks.value.values()];
    const { keep, removed } = migrateMarks(all, d.redirects);
    if (removed.length) {
      await local.transaction('rw', local.marks, async () => {
        await local.marks.bulkDelete(removed);
        await local.marks.bulkPut(keep);
      });
      marks.value = new Map(keep.map((m) => [m.id, m]));
    }
    const moved = [...new Set(queue.value.map((id) => resolveId(id, d.redirects)))];
    if (moved.join() !== queue.value.join()) await saveQueue(moved);
    if (nowPlaying.value && d.redirects[nowPlaying.value.id]) {
      await saveNowPlaying({ ...nowPlaying.value, id: resolveId(nowPlaying.value.id, d.redirects) });
    }
  }
  // First launch on this device: pre-follow the comedians marked followed in comedians.yaml.
  if (!settings.value.initialized) {
    const pre = Object.entries(d.comedians).filter(([, c]) => c.followed).map(([slug]) => slug);
    for (const slug of pre) await local.follows.put({ slug, since: Date.now() });
    follows.value = new Set([...follows.value, ...pre]);
    await saveSettings({ ...settings.value, initialized: true });
  }
}

export async function refresh(): Promise<'updated' | 'same' | 'offline'> {
  refreshing.value = true;
  try {
    const res = await fetch(DATA_URL, { cache: 'no-cache' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = (await res.json()) as Db;
    dataError.value = null;
    if (data.value?.generated === d.generated) return 'same';
    await local.putCachedData(d);
    await setData(d);
    return 'updated';
  } catch (e) {
    if (!data.value) dataError.value = `Couldn't load the specials database (${(e as Error).message}).`;
    return 'offline';
  } finally {
    refreshing.value = false;
  }
}

async function requestPersist() {
  if (persisted.value === false && navigator.storage?.persist) {
    persisted.value = await navigator.storage.persist();
  }
}

export function getMark(id: string): Mark {
  return marks.value.get(id) || { id, status: null, watches: [], updatedAt: 0 };
}

export async function updateMark(id: string, patch: Partial<Mark>) {
  if (patch.rating != null) patch = { ...patch, rating: roundRating(patch.rating) };
  const m: Mark = { ...getMark(id), ...patch, id, updatedAt: Date.now() };
  const empty = !m.status && !m.rating && !m.notes && !m.watches.length;
  const next = new Map(marks.value);
  if (empty) {
    next.delete(id);
    await local.marks.delete(id);
  } else {
    next.set(id, m);
    await local.marks.put(m);
  }
  marks.value = next;
  requestPersist();
}

export async function setStatus(id: string, status: MarkStatus | null) {
  const m = getMark(id);
  const patch: Partial<Mark> = { status: m.status === status ? null : status };
  if (status === 'seen' && m.status !== 'seen' && !m.watches.length) patch.watches = [todayIso()];
  await updateMark(id, patch);
}

export async function addWatch(id: string, date: string) {
  const m = getMark(id);
  await updateMark(id, { watches: [...m.watches, date].sort(), status: 'seen' });
}

export async function removeWatch(id: string, index: number) {
  const m = getMark(id);
  await updateMark(id, { watches: m.watches.filter((_, i) => i !== index) });
}

export async function toggleFollow(slug: string) {
  const next = new Set(follows.value);
  if (next.has(slug)) {
    next.delete(slug);
    await local.follows.delete(slug);
  } else {
    next.add(slug);
    await local.follows.put({ slug, since: Date.now() });
  }
  follows.value = next;
  requestPersist();
}

export async function logSpin(specialId: string, action: SpinEvent['action']) {
  const e: SpinEvent = { specialId, action, at: Date.now() };
  e.id = await local.spins.add(e);
  spins.value = [e, ...spins.value].slice(0, 500);
}

// --- queue & now playing -----------------------------------------------------------

async function saveQueue(q: string[]) {
  queue.value = q;
  await local.kv.put({ key: 'queue', value: q });
}

async function saveNowPlaying(np: NowPlaying | null) {
  nowPlaying.value = np;
  await local.kv.put({ key: 'nowPlaying', value: np });
}

export function inQueue(id: string): boolean {
  return queue.value.includes(id);
}

export async function addToQueue(id: string, front = false) {
  const rest = queue.value.filter((x) => x !== id);
  await saveQueue(front ? [id, ...rest] : [...rest, id]);
  requestPersist();
}

export async function removeFromQueue(id: string) {
  await saveQueue(queue.value.filter((x) => x !== id));
}

export async function moveInQueue(id: string, delta: number) {
  const q = [...queue.value];
  const i = q.indexOf(id);
  const j = i + delta;
  if (i < 0 || j < 0 || j >= q.length) return;
  [q[i], q[j]] = [q[j], q[i]];
  await saveQueue(q);
}

/** Start watching: it leaves the queue and becomes Now playing (one at a time). */
export async function playNow(id: string) {
  await saveQueue(queue.value.filter((x) => x !== id));
  await saveNowPlaying({ id, startedAt: Date.now() });
  requestPersist();
}

/** Done watching: log today's watch (marks it Seen) and clear Now playing. */
export async function finishNowPlaying() {
  const np = nowPlaying.value;
  if (!np) return;
  const m = getMark(np.id);
  const today = todayIso();
  await updateMark(np.id, { status: 'seen', watches: m.watches.includes(today) ? m.watches : [...m.watches, today].sort() });
  await saveNowPlaying(null);
}

/** Stop without marking it seen. Back to the front of the queue if you want to finish later. */
export async function stopNowPlaying(requeue: boolean) {
  const np = nowPlaying.value;
  if (!np) return;
  await saveNowPlaying(null);
  if (requeue) await addToQueue(np.id, true);
}

export async function toggleSeenComedianWeight(slug: string) {
  const s = settings.value;
  const ex = new Set(s.seenComedianExempt || []);
  if (ex.has(slug)) ex.delete(slug);
  else ex.add(slug);
  await saveSettings({ ...s, seenComedianExempt: [...ex] });
}

export async function saveSettings(s: Settings) {
  settings.value = s;
  await local.putSettings(s);
}

// --- backup ---------------------------------------------------------------------

export async function exportBackup(): Promise<Backup> {
  return {
    app: 'specials-tracker',
    version: 2,
    exported: new Date().toISOString(),
    marks: await local.marks.toArray(),
    follows: await local.follows.toArray(),
    spins: await local.spins.toArray(),
    settings: settings.value,
    queue: queue.value,
    nowPlaying: nowPlaying.value,
  };
}

export async function importBackup(b: Backup): Promise<{ marks: number; follows: number }> {
  const redirects = data.value?.redirects || {};
  const current = await local.marks.toArray();
  const byId = new Map(current.map((m) => [m.id, m]));
  for (const m of migrateMarks(b.marks, redirects).keep) {
    const e = byId.get(m.id);
    byId.set(m.id, e ? mergeMarks(e, m) : m);
  }
  await local.transaction('rw', [local.marks, local.follows, local.spins, local.kv], async () => {
    await local.marks.bulkPut([...byId.values()]);
    await local.follows.bulkPut(b.follows || []);
    const spinsNoId = (b.spins || []).map(({ id: _id, ...rest }) => rest);
    if (spinsNoId.length) await local.spins.bulkAdd(spinsNoId as SpinEvent[]);
  });
  if (b.settings) await saveSettings({ ...settings.value, ...b.settings, initialized: true });
  if (b.queue?.length) {
    const merged = [...queue.value, ...b.queue.map((id) => resolveId(id, redirects))];
    await saveQueue([...new Set(merged)]);
  }
  if (b.nowPlaying && !nowPlaying.value) await saveNowPlaying({ ...b.nowPlaying, id: resolveId(b.nowPlaying.id, redirects) });
  marks.value = byId;
  follows.value = new Set([...follows.value, ...(b.follows || []).map((f) => f.slug)]);
  spins.value = await local.spins.orderBy('at').reverse().limit(500).toArray();
  return { marks: b.marks.length, follows: (b.follows || []).length };
}
