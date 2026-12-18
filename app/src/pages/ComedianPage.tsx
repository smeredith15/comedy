import { data, follows, marks, toggleFollow } from '../store';
import { route } from '../router';
import { Empty, List, SeenComedianToggle } from '../components/ui';
import { addComedianUrl } from './Settings';

export function ComedianPage() {
  const db = data.value!;
  const slug = route.value.param || '';
  const c = db.comedians[slug];
  const specials = db.specials.filter((s) => s.performers.includes(slug));
  const following = follows.value.has(slug);
  const seen = specials.filter((s) => {
    const m = marks.value.get(s.id);
    return m?.status === 'seen' || (m?.watches.length ?? 0) > 0;
  }).length;

  return (
    <div class="page">
      <div class="comedian-head">
        <div>
          <h1>{c?.name || slug}</h1>
          <p class="muted">{specials.length} special{specials.length === 1 ? '' : 's'}{specials.length ? ` · ${seen} seen` : ''}</p>
        </div>
        <button class={'btn' + (following ? ' on' : ' primary')} aria-pressed={following} onClick={() => toggleFollow(slug)}>
          {following ? 'Following' : 'Follow'}
        </button>
      </div>
      <SeenComedianToggle slugs={[slug]} />
      {!c?.tracked && addComedianUrl([c?.name || slug]) && (
        <p class="card small">
          {c?.name || slug} isn't on the comedian list, so only specials found by chance show up here.{' '}
          <a href={addComedianUrl([c?.name || slug])!} target="_blank" rel="noopener">Track this comedian</a> to
          collect their whole career.
        </p>
      )}
      {specials.length ? <List items={specials} /> : <Empty>No specials in the database yet.</Empty>}
    </div>
  );
}
