'use client';

import { useEffect } from 'react';
import { useRouter } from 'next/navigation';

/** 不認得的網址：帶回首頁，不停在 404（還沒登入的人由 AuthGuard 帶去登入頁）。 */
export default function NotFound() {
  const router = useRouter();
  useEffect(() => router.replace('/'), [router]);
  return null;
}
