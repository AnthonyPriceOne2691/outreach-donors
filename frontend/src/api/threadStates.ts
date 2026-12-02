/**
 * Состояние диалога — значения сервера (`backend/features/outreach/thread_state.py`,
 * `ThreadState`). Считается сервером по событиям, не хранится; сверку держит тест сервера.
 *
 * Своим файлом с 02.12.2026: `types.ts` у потолка длины. Он отдаёт отсюда то же имя, что
 * раньше, и импорты остальных модулей не менялись.
 */

/** Состояние диалога. Считается сервером по событиям, не хранится. */
export type ThreadState =
  | 'queued'
  | 'waiting'
  | 'replied'
  | 'needs_review'
  | 'priced'
  | 'declined'
  | 'free'
  | 'bounced'
  | 'unsubscribed'
  | 'stopped'
  | 'lead'
  | 'lead_taken'
  | 'lead_refused'
  | 'sales_pending'
  | 'recheck';
