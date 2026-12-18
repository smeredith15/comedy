import type { ComponentChildren } from 'preact';
import { addToQueue, data, finishNowPlaying, getMark, marks, nowPlaying, playNow, queue, removeFromQueue, setStatus,
  settings, specialsById, stopNowPlaying,
  toggleSeenComedianWeight } from '../store';
import { href } from '../router';
import { bestWatch, seenComedians, todayIso } from '../logic';
import type { MarkStatus, Special } from '../types';

export function formatDate(iso?: string): string {
  if (!iso) return 'Date TBA';
  const d = new Date(iso + 'T12:00:00');
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

/** A special's release date; IMDb-only records know just the year. */
export function releaseLabel(s: Special): string {
  if (s.date_precision === 'year' && s.release_date) return s.release_date.slice(0, 4);
  return formatDate(s.release_date);
}

export function runtimeLabel(s: Special): string {
  const parts = [];
  if (s.runtime_min) parts.push(`${s.runtime_min} min`);
  if (s.format === 'half_hour') parts.push('half-hour');
  return parts.join(' · ');
}

export function Performers({ s }: { s: Special }) {
  const db = data.value!;
  return (
    <>
      {s.performers.map((p, i) => (
        <span key={p}>
          {i > 0 && ', '}
          <a href={href.comedian(p)} class="performer">{db.comedians[p]?.name || p}</a>
        </span>
      ))}
    </>
  );
}

export function PlatformChips({ s, links = false }: { s: Special; links?: boolean }) {
  const db = data.value!;
  const services = settings.value.services;
  return (
    <span class="chips">
      {(s.platforms || []).map((p) => {
        const info = db.platforms[p.platform];
        const mine = services.includes(p.platform);
        const label = (info?.name || p.platform) + (p.kind === 'early_access' ? ' (early)' : '');
        return (
          <span key={p.platform + (p.url || '')} class={'chip' + (mine ? ' mine' : '')}
            style={info?.color ? { '--chip': info.color } : undefined}>
            {links && p.url ? <a href={p.url} target="_blank" rel="noopener">{label}</a> : label}
          </span>
        );
      })}
    </span>
  );
}

const STATUS_LABEL: Record<MarkStatus, string> = { want: 'Want', seen: 'Seen', not_interested: 'Not interested' };

export function StatusBadge({ id }: { id: string }) {
  const m = marks.value.get(id);
  if (!m?.status) return null;
  return <span class={`badge badge-${m.status}`}>{STATUS_LABEL[m.status]}</span>;
}

export function SpecialRow({ s }: { s: Special }) {
  const upcoming = !s.release_date || s.release_date > todayIso();
  return (
    <a class="row" href={href.special(s.id)}>
      <div class="row-main">
        <div class="row-title">{s.title} <StatusBadge id={s.id} /> <RatingBadge id={s.id} />
          {nowPlaying.value?.id === s.id && <span class="badge badge-playing">Playing</span>}
          {queue.value.includes(s.id) && <span class="badge badge-queue">Queue</span>}</div>
        <div class="row-sub">
          {s.performers.map((p) => data.value!.comedians[p]?.name || p).join(', ')}
        </div>
        <div class="row-meta">
          <span class={upcoming ? 'upcoming' : ''}>{upcoming ? 'Coming ' : ''}{releaseLabel(s)}</span>
          {runtimeLabel(s) && <span> · {runtimeLabel(s)}</span>}
        </div>
      </div>
      <PlatformChips s={s} />
    </a>
  );
}

export function StatusButtons({ s }: { s: Special }) {
  const m = getMark(s.id);
  const btn = (st: MarkStatus, label: string) => (
    <button class={'seg' + (m.status === st ? ' on' : '')} aria-pressed={m.status === st}
      onClick={() => setStatus(s.id, st)}>{label}</button>
  );
  return (
    <div class="segmented" role="group" aria-label="Your status">
      {btn('want', 'Want to see')}
      {btn('seen', 'Seen')}
      {btn('not_interested', 'Not interested')}
    </div>
  );
}

export function WatchButton({ s, onClick }: { s: Special; onClick?: () => void }) {
  const w = bestWatch(s, data.value!, settings.value.services);
  if (!w) return <span class="muted">No watch link yet</span>;
  return (
    <a class="btn primary" href={w.url} target="_blank" rel="noopener" onClick={onClick}>
      Watch on {w.label}
    </a>
  );
}

export function Section({ title, children, action }: { title: string; children: ComponentChildren; action?: ComponentChildren }) {
  return (
    <section class="section">
      <div class="section-head"><h2>{title}</h2>{action}</div>
      {children}
    </section>
  );
}

export function Empty({ children }: { children: ComponentChildren }) {
  return <p class="empty">{children}</p>;
}

export function List({ items, limit, more }: { items: Special[]; limit?: number; more?: string }) {
  const shown = limit ? items.slice(0, limit) : items;
  return (
    <div class="list">
      {shown.map((s) => <SpecialRow key={s.id} s={s} />)}
      {more && limit && items.length > limit && <a class="more" href={more}>See all {items.length} →</a>}
    </div>
  );
}

/** Half-star rating: tap the left half of a star for x.5, the right half for the whole star. */
export function Stars({ value, onChange }: { value?: number; onChange: (v: number | undefined) => void }) {
  const v = value || 0;
  return (
    <div class="stars" role="radiogroup" aria-label="Rating">
      {[1, 2, 3, 4, 5].map((n) => {
        const fill = v >= n ? 100 : v >= n - 0.5 ? 50 : 0;
        return (
          <span key={n} class="star" style={{ '--fill': `${fill}%` }}>
            <span class="star-glyph" aria-hidden="true">★</span>
            {[n - 0.5, n].map((r) => (
              <button key={r} type="button" role="radio" class={'half ' + (r === n ? 'right' : 'left')}
                aria-checked={v === r} aria-label={`${r} star${r === 1 ? '' : 's'}`}
                onClick={() => onChange(v === r ? undefined : r)} />
            ))}
          </span>
        );
      })}
      <span class="rating-num">{v ? `${v} / 5` : 'Not rated'}</span>
    </div>
  );
}

export function RatingBadge({ id }: { id: string }) {
  const r = marks.value.get(id)?.rating;
  return r ? <span class="rating-badge" aria-label={`Rated ${r} of 5`}>★ {r}</span> : null;
}

/** Play now / queue buttons for one special. */
export function PlayButtons({ s }: { s: Special }) {
  const playing = nowPlaying.value?.id === s.id;
  const queued = queue.value.includes(s.id);
  return (
    <div class="play-row">
      <button class={'btn' + (playing ? ' on' : ' primary')} disabled={playing} onClick={() => playNow(s.id)}>
        {playing ? '▶ Now playing' : '▶ Play now'}
      </button>
      <button class={'btn' + (queued ? ' on' : '')} aria-pressed={queued}
        onClick={() => (queued ? removeFromQueue(s.id) : addToQueue(s.id))}>
        {queued ? `In queue (#${queue.value.indexOf(s.id) + 1}) · remove` : '+ Add to queue'}
      </button>
    </div>
  );
}

/** Per-comedian switch for Spin's "comedian you've seen before" weight. Only shown once you've seen them. */
export function SeenComedianToggle({ slugs }: { slugs: string[] }) {
  const db = data.value!;
  const seen = seenComedians(db, marks.value);
  const weight = settings.value.weights.seenComedian ?? 1;
  const shown = slugs.filter((p) => seen.has(p));
  if (!shown.length || weight === 1) return null;
  const exempt = new Set(settings.value.seenComedianExempt || []);
  return (
    <div class="seen-toggles">
      {shown.map((p) => (
        <label key={p} class="check small">
          <input type="checkbox" checked={!exempt.has(p)} onChange={() => toggleSeenComedianWeight(p)} />
          Spin: weight {db.comedians[p]?.name || p} as a comedian I've seen (×{weight})
        </label>
      ))}
    </div>
  );
}

export function NowPlayingCard() {
  const np = nowPlaying.value;
  const s = np ? specialsById.value.get(np.id) : undefined;
  if (!np || !s) return null;
  const next = queue.value.map((id) => specialsById.value.get(id)).find(Boolean);
  return (
    <section class="card now-playing" aria-label="Now playing">
      <div class="np-label">▶ Now playing</div>
      <a class="np-title" href={href.special(s.id)}>{s.title}</a>
      <div class="row-sub">{s.performers.map((p) => data.value!.comedians[p]?.name || p).join(', ')}
        {runtimeLabel(s) && ` · ${runtimeLabel(s)}`}</div>
      <div class="np-actions">
        <WatchButton s={s} />
        <button class="btn" onClick={() => finishNowPlaying()}>✓ Finished</button>
        <button class="btn" onClick={() => stopNowPlaying(true)}>Stop, keep in queue</button>
        <button class="btn" onClick={() => stopNowPlaying(false)}>Stop</button>
      </div>
      {next && <p class="muted small">Up next: <a href={href.special(next.id)}>{next.title}</a>{' · '}
        <button class="link" onClick={async () => { await finishNowPlaying(); await playNow(next.id); }}>Finish and play next</button></p>}
    </section>
  );
}
