// Operator command: put a parked outbox delivery back in the queue (decision D-3n: an operator action, not an API).
//
//   npm run outbox:unpark --workspace apps/control -- <consumer> <eventId>
//
// It uses the same settings as the app (chassis/config.ts), so run it where the app's environment is set. Find parked
// deliveries in /healthz/ready/details (outbox) or with:
//   SELECT consumer, event_id, attempts, last_error FROM platform.outbox_deliveries WHERE state = 'parked';

import 'reflect-metadata';
import { loadConfig } from './chassis/config';
import { Db } from './chassis/db';
import { Outbox } from './chassis/outbox';

async function main(): Promise<void> {
  const [consumer, eventId] = process.argv.slice(2);
  if (!consumer || !eventId) {
    console.error('usage: npm run outbox:unpark -- <consumer> <eventId>');
    process.exit(2);
  }
  const config = loadConfig();
  const db = new Db(config);
  try {
    const ok = await new Outbox(db, config).unpark(consumer, eventId);
    console.log(ok ? `unparked ${consumer} / ${eventId}; it will be retried on the next pass` : `no parked delivery ${consumer} / ${eventId}`);
    process.exitCode = ok ? 0 : 1;
  } finally {
    await db.close();
  }
}

void main();
