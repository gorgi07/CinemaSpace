'use client';

import {useEffect, useState} from 'react';
import {api, post, Movie, Screening, date, money} from '@/lib/api';

type Hall = {id: number; name: string; rows: number; seats_per_row: number};

const clock = new Intl.DateTimeFormat('ru-RU', {timeStyle: 'short'});

function schedule(items: Screening[]) {
  const screenings = items.map(screening => {
    const start = new Date(screening.start_at);
    const end = new Date(start.getTime() + screening.movie.duration_min * 60_000);
    return {screening, start, end};
  }).sort((a, b) => a.start.getTime() - b.start.getTime());
  const conflicts = new Set<number>();
  const latestEndingByHall = new Map<number, typeof screenings[number]>();

  for (const current of screenings) {
    const hallId = current.screening.hall.id;
    const previous = latestEndingByHall.get(hallId);

    if (previous && current.start < previous.end) {
      conflicts.add(previous.screening.id);
      conflicts.add(current.screening.id);
    }
    if (!previous || current.end > previous.end) latestEndingByHall.set(hallId, current);
  }
  return {screenings, conflicts};
}

export default function Sessions() {
  const [movies, setMovies] = useState<Movie[]>([]);
  const [halls, setHalls] = useState<Hall[]>([]);
  const [items, setItems] = useState<Screening[]>([]);
  const [f, setF] = useState({movie_id: 0, hall_id: 0, start_at: ''});
  const [priceRubles, setPriceRubles] = useState('650');
  const [h, setH] = useState({name: '', rows: 5, seats_per_row: 9});
  const [loadError, setLoadError] = useState('');
  const [screeningFeedback, setScreeningFeedback] = useState({error: '', message: ''});
  const [hallFeedback, setHallFeedback] = useState({error: '', message: ''});
  const {screenings, conflicts} = schedule(items);

  async function load() {
    setLoadError('');
    try {
      const [m, hl, sc] = await Promise.all([
        api<Movie[]>('/movies'), api<Hall[]>('/halls'), api<Screening[]>('/screenings'),
      ]);
      setMovies(m);
      setHalls(hl);
      setItems(sc);
      setF(current => ({
        ...current,
        movie_id: current.movie_id || m[0]?.id || 0,
        hall_id: current.hall_id || hl[0]?.id || 0,
      }));
    } catch (error) {
      setLoadError((error as Error).message);
    }
  }

  useEffect(() => { void load(); }, []);

  async function add(event: React.FormEvent) {
    event.preventDefault();
    setScreeningFeedback({error: '', message: ''});
    const [rubles, kopecks = ''] = priceRubles.split(/[,.]/);
    const price_cents = Number(rubles) * 100 + Number(kopecks.padEnd(2, '0'));
    if (!Number.isSafeInteger(price_cents) || price_cents > 2_147_483_647) {
      setScreeningFeedback({error: 'Цена не может превышать 21 474 836,47 ₽', message: ''});
      return;
    }
    try {
      await post('/admin/screenings', {...f, start_at: new Date(f.start_at).toISOString(), price_cents});
      setScreeningFeedback({error: '', message: 'Сеанс добавлен'});
      void load();
    } catch (error) {
      setScreeningFeedback({error: (error as Error).message, message: ''});
    }
  }

  async function hall(event: React.FormEvent) {
    event.preventDefault();
    setHallFeedback({error: '', message: ''});
    try {
      await post('/admin/halls', h);
      setHallFeedback({error: '', message: 'Зал добавлен'});
      setH({name: '', rows: 5, seats_per_row: 9});
      void load();
    } catch (error) {
      setHallFeedback({error: (error as Error).message, message: ''});
    }
  }

  return <>
    <div className="page-heading">
      <div>
        <span className="eyebrow">РАСПИСАНИЕ</span>
        <h1>Сеансы и залы</h1>
        <p>Создавайте расписание и управляйте вместимостью.</p>
      </div>
    </div>
    <div className="two-cols">
      <div className="panel pad">
        <h2>Добавить сеанс</h2>
        <form className="stack" onSubmit={add}>
          <label>Фильм<select value={f.movie_id} onChange={event => setF({...f, movie_id: Number(event.target.value)})}>
            {movies.map(movie => <option value={movie.id} key={movie.id}>{movie.title}</option>)}
          </select></label>
          <label>Зал<select value={f.hall_id} onChange={event => setF({...f, hall_id: Number(event.target.value)})}>
            {halls.map(hall => <option value={hall.id} key={hall.id}>{hall.name}</option>)}
          </select></label>
          <label>Дата и время<input type="datetime-local" max="9999-12-31T23:59" required value={f.start_at} onChange={event => setF({...f, start_at: event.target.value})}/></label>
          <label>Цена (₽)<input type="text" inputMode="decimal" pattern="[0-9]+([.,][0-9]{1,2})?" title="Введите цену в рублях, например 650 или 650,50" required value={priceRubles} onChange={event => setPriceRubles(event.target.value)}/></label>
          <button className="button">Создать сеанс</button>
        </form>
        {screeningFeedback.error && <div className="alert error" role="alert">{screeningFeedback.error}</div>}
        {screeningFeedback.message && <div className="alert success" role="status">{screeningFeedback.message}</div>}
        <hr/>
        <h2>Добавить зал</h2>
        <form className="stack" onSubmit={hall}>
          <label>Название<input required value={h.name} onChange={event => setH({...h, name: event.target.value})}/></label>
          <div className="form-row">
            <label>Ряды<input type="number" min={1} max={26} value={h.rows} onChange={event => setH({...h, rows: Number(event.target.value)})}/></label>
            <label>Мест в ряду<input type="number" min={1} max={40} value={h.seats_per_row} onChange={event => setH({...h, seats_per_row: Number(event.target.value)})}/></label>
          </div>
          <button className="button outline">Создать зал</button>
        </form>
        {hallFeedback.error && <div className="alert error" role="alert">{hallFeedback.error}</div>}
        {hallFeedback.message && <div className="alert success" role="status">{hallFeedback.message}</div>}
      </div>
      <div className="panel pad">
        <h2>Предстоящие показы</h2>
        {loadError && <div className="alert error" role="alert">{loadError}</div>}
        {screenings.map(({screening, start, end}) => <div className="manage-row" key={screening.id}>
          <div className="grow">
            <b>{screening.movie.title}</b>
            <small>
              <time dateTime={screening.start_at}>{date(screening.start_at)}</time>
              {' — '}
              <time dateTime={end.toISOString()}>
                {start.toDateString() === end.toDateString() ? clock.format(end) : date(end.toISOString())}
              </time>
              {' · '}{screening.hall.name}
            </small>
            {conflicts.has(screening.id) && <div className="alert warning">Пересекается с другим сеансом в этом зале</div>}
          </div>
          <span>{money(screening.price_cents)}</span>
        </div>)}
      </div>
    </div>
  </>;
}
