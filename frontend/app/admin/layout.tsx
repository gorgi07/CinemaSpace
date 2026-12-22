"use client";

import {useEffect, useState} from 'react';
import type {ReactNode} from 'react';
import {usePathname, useRouter} from 'next/navigation';
import {API, token} from '@/lib/api';
import type {User} from '@/lib/api';

type Access = {path: string; state: 'allowed' | 'unavailable'};

export default function AdminLayout({children}: {children: ReactNode}) {
  const router = useRouter();
  const path = usePathname();
  const [access, setAccess] = useState<Access | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let activeRequest: AbortController | undefined;

    async function checkAccess() {
      activeRequest?.abort();
      const request = new AbortController();
      activeRequest = request;
      setAccess(null);

      const sessionToken = token();
      if (!sessionToken) {
        router.replace('/login');
        return;
      }

      try {
        const response = await fetch(API + '/auth/me', {
          headers: {Authorization: 'Bearer ' + sessionToken},
          cache: 'no-store',
          signal: request.signal,
        });
        if (request.signal.aborted) return;
        if (response.status === 401) {
          router.replace('/login');
          return;
        }
        if (response.status === 403) {
          router.replace('/');
          return;
        }
        if (!response.ok) throw new Error('Role verification failed');

        const user: User = await response.json();
        if (request.signal.aborted) return;
        if (user.role !== 'admin') {
          router.replace('/');
          return;
        }
        setAccess({path, state: 'allowed'});
      } catch {
        if (!request.signal.aborted) setAccess({path, state: 'unavailable'});
      }
    }

    function onStorage(event: StorageEvent) {
      if (event.storageArea === localStorage &&
          (event.key === null || event.key === 'cinema_token' || event.key === 'cinema_user')) {
        void checkAccess();
      }
    }

    window.addEventListener('storage', onStorage);
    void checkAccess();
    return () => {
      window.removeEventListener('storage', onStorage);
      activeRequest?.abort();
    };
  }, [path, router, attempt]);

  if (access?.path === path && access.state === 'allowed') return children;
  if (access?.path === path && access.state === 'unavailable') {
    return (
      <div className="alert error" role="alert">
        <p>Не удалось проверить доступ к разделу.</p>
        <button className="button outline small" type="button" onClick={() => {
          setAccess(null);
          setAttempt(value => value + 1);
        }}>Повторить проверку</button>
      </div>
    );
  }
  return <p className="hint" role="status">Проверяем доступ…</p>;
}
