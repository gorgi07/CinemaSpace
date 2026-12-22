"use client";

import {useEffect, useState} from 'react';
import type {FormEvent} from 'react';
import {api} from '@/lib/api';

type Dimension = 'result' | 'operation' | 'user_id';
type BusinessEvent = {
  id: string;
  occurred_at: string;
  operation: string;
  user_id: string;
  result: string;
  resource_id: string;
};
type Page = {items: BusinessEvent[]; next_cursor: string | null};

const operations = {
  'notification.send': 'Отправка уведомления',
  'notification.retry': 'Повторная отправка уведомления',
  'notification.read': 'Прочтение уведомления',
  'booking.confirm': 'Подтверждение бронирования',
  'booking.cancel': 'Отмена бронирования',
};
const results: Record<string, string> = {success: 'Успех', failure: 'Ошибка'};
const dayMs = 24 * 60 * 60 * 1000;
const timestamp = new Intl.DateTimeFormat('ru-RU', {
  dateStyle: 'medium', timeStyle: 'medium', timeZone: 'UTC',
});

export default function ScyllaPage() {
  const [dimension, setDimension] = useState<Dimension>('result');
  const [result, setResult] = useState('success');
  const [operation, setOperation] = useState('notification.send');
  const [userId, setUserId] = useState('');
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const [order, setOrder] = useState('desc');
  const [limit, setLimit] = useState('20');
  const [page, setPage] = useState<Page | null>(null);
  const [submittedQuery, setSubmittedQuery] = useState('');
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const upperBound = (Math.floor(Date.now() / 60_000) + 1) * 60_000;
    setStart(new Date(upperBound - dayMs).toISOString().slice(0, 16));
    setEnd(new Date(upperBound).toISOString().slice(0, 16));
  }, []);

  async function load(query: string, history: (string | null)[]) {
    const params = new URLSearchParams(query);
    const cursor = history[history.length - 1];
    if (cursor) params.set('cursor', cursor);
    setBusy(true);
    setError('');
    try {
      const data = await api<Page>('/admin/events?' + params);
      setPage(data);
      setSubmittedQuery(query);
      setCursors(history);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось загрузить события.');
    } finally {
      setBusy(false);
    }
  }

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const lowerBound = new Date(start + 'Z');
    const upperBound = new Date(end + 'Z');
    const duration = upperBound.getTime() - lowerBound.getTime();
    if (!Number.isFinite(duration) || duration <= 0 || duration > 31 * dayMs) {
      setError('Задайте период больше нуля и не длиннее 31 дня.');
      return;
    }
    const value = dimension === 'result' ? result : dimension === 'operation' ? operation : userId;
    const query = new URLSearchParams({
      dimension, value, order, limit, start: lowerBound.toISOString(), end: upperBound.toISOString(),
    });
    setPage(null);
    await load(query.toString(), [null]);
  }

  return <>
    <div className="page-heading">
      <div>
        <span className="eyebrow">АДМИНИСТРИРОВАНИЕ · ЛАБОРАТОРНАЯ №3</span>
        <h1>ScyllaDB Lab</h1>
        <p>Журнал выполнения операций с бронированиями и уведомлениями.</p>
      </div>
    </div>

    <section className="panel pad">
      <h2>Поиск событий</h2>
      <form className="stack" onSubmit={search}>
        <div className="form-row">
          <label>Поиск по
            <select value={dimension} onChange={event => setDimension(event.target.value as Dimension)}>
              <option value="result">Результату</option>
              <option value="operation">Операции</option>
              <option value="user_id">Пользователю</option>
            </select>
          </label>
          {dimension === 'result' && <label>Результат
            <select value={result} onChange={event => setResult(event.target.value)}>
              {Object.entries(results).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
            </select>
          </label>}
          {dimension === 'operation' && <label>Операция
            <select value={operation} onChange={event => setOperation(event.target.value)}>
              {Object.entries(operations).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
            </select>
          </label>}
          {dimension === 'user_id' && <label>ID пользователя
            <input inputMode="numeric" pattern="[1-9][0-9]*" required value={userId} onChange={event => setUserId(event.target.value)}/>
          </label>}
        </div>
        <div className="form-row">
          <label>Начало периода (UTC)
            <input type="datetime-local" max="9999-12-31T23:59" value={start} onChange={event => setStart(event.target.value)} required/>
          </label>
          <label>Конец периода (UTC)
            <input type="datetime-local" max="9999-12-31T23:59" value={end} onChange={event => setEnd(event.target.value)} required/>
          </label>
        </div>
        <div className="form-row">
          <label>Сортировка
            <select value={order} onChange={event => setOrder(event.target.value)}>
              <option value="desc">Сначала новые</option><option value="asc">Сначала старые</option>
            </select>
          </label>
          <label>Событий на странице
            <input type="number" min={1} max={100} required value={limit} onChange={event => setLimit(event.target.value)}/>
          </label>
        </div>
        <button className="button" type="submit" disabled={busy}>Найти события</button>
      </form>
      <p className="hint">Конец периода исключается из поиска. Максимальная длительность — 31 день.</p>
    </section>

    {error && <div className="alert error" role="alert">{error}</div>}
    {busy && <p className="hint" role="status">Загружаем события…</p>}
    {page && <section className="panel pad space-below" aria-busy={busy}>
      <h2>События</h2>
      {page.items.length === 0 ? <p className="hint">За этот период событий с заданным фильтром нет.</p> :
        <div className="table-scroll">
          <table>
            <thead>
              <tr><th>Время (UTC)</th><th>Операция</th><th>Результат</th><th>ID пользователя</th><th>ID объекта</th></tr>
            </thead>
            <tbody>{page.items.map(item => <tr key={item.id}>
              <td><time dateTime={item.occurred_at}>{timestamp.format(new Date(item.occurred_at))}</time></td>
              <td>{operations[item.operation as keyof typeof operations] ?? item.operation}</td>
              <td><span className="tag">{results[item.result] ?? item.result}</span></td>
              <td>{item.user_id}</td>
              <td><code>{item.resource_id || '—'}</code></td>
            </tr>)}</tbody>
          </table>
        </div>}
      {(cursors.length > 1 || page.next_cursor) && <nav className="actions" aria-label="Страницы журнала">
        <button className="button outline small" disabled={busy || cursors.length <= 1}
          onClick={() => load(submittedQuery, cursors.slice(0, -1))}>Назад</button>
        <button className="button outline small" disabled={busy || !page.next_cursor}
          onClick={() => load(submittedQuery, [...cursors, page.next_cursor])}>Далее</button>
        <span className="hint">Страница {cursors.length}</span>
      </nav>}
    </section>}
  </>;
}
